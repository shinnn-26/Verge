"""Single JSON model gateway for Verge with Gemini SDK, deterministic disk cache, and rules fallback."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional


DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / "model_cache.json"
DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")


def strip_code_fences(raw_text: str) -> str:
    """Remove optional ```json ... ``` markdown fences from a model response."""
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def parse_json_strict(raw_text: str) -> dict[str, Any]:
    cleaned = strip_code_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            parsed = json.loads(cleaned[start : end + 1])
        else:
            raise
    if not isinstance(parsed, dict):
        raise ValueError("Model JSON response must be a JSON object.")
    return parsed


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _load_cache(cache_path: Path) -> dict[str, Any]:
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cache(cache_path: Path, data: dict[str, Any]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def resolve_provider(explicit_provider: Optional[str] = None) -> str:
    if explicit_provider:
        return explicit_provider.lower().strip()
    env_provider = os.environ.get("LLM_PROVIDER", "").lower().strip()
    if env_provider in ("gemini", "cached", "rules"):
        return env_provider
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    return "cached"


def _call_gemini(prompt: str) -> dict[str, Any]:
    """Call Google Gen AI SDK for JSON-only output and retry once on malformed JSON."""
    from google import genai
    from google.genai import types

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set for LLM_PROVIDER=gemini.")

    model = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    client = genai.Client(api_key=api_key)

    contents: Any = prompt
    last_err: Optional[Exception] = None
    for attempt in range(2):
        resp = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        raw = resp.text or ""
        try:
            return parse_json_strict(raw)
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                contents = (
                    f"{prompt}\n\n"
                    f"Your previous output was not valid JSON ({exc}). "
                    "Reply with ONLY a valid JSON object matching the schema."
                )
    raise ValueError(f"Gemini returned invalid JSON after retry: {last_err}")


def _extract_input_json(prompt: str) -> dict[str, Any]:
    marker = "INPUT_JSON:\n"
    idx = prompt.find(marker)
    if idx == -1:
        return {}
    try:
        return json.loads(prompt[idx + len(marker) :])
    except Exception:
        return {}


def _rules_fallback(prompt: str) -> dict[str, Any]:
    """Deterministic error_code-to-category/remediation parser used when model/cache is unavailable."""
    data = _extract_input_json(prompt)
    role = data.get("task_role", "analyze")

    if role == "analyze":
        failed_trace = data.get("failed_trace") or []
        err_steps = [s for s in failed_trace if s.get("outcome") == "error"]
        if not err_steps:
            return {
                "category": "unknown",
                "root_cause": "The execution run was flagged for an anomaly without an explicit operation error code.",
                "evidence": [],
                "confidence": 0.4,
            }
        step = err_steps[-1]
        code = str(step.get("error_code") or "unknown")
        msg = str(step.get("error_message") or "")
        step_idx = step.get("step_index")
        evidence = [step_idx] if step_idx is not None else []

        known_categories = {
            "credential_expired",
            "permission_denied",
            "payload_drift",
            "cap_exceeded",
            "selector_drift",
            "upstream_timeout",
            "state_missing",
        }
        category = code if code in known_categories else "unknown"

        explanations = {
            "credential_expired": (
                f"Step {step_idx} ({step.get('operation')}) was rejected by credential verification because the "
                "worker's signed JWT expired before invocation."
            ),
            "permission_denied": (
                f"Step {step_idx} ({step.get('operation')}) was blocked by policy enforcement because a "
                f"required scope is missing ({msg})."
            ),
            "payload_drift": (
                f"Step {step_idx} ({step.get('operation')}) failed schema validation because the upstream endpoint "
                f"renamed a required input field ({msg})."
            ),
            "cap_exceeded": (
                f"Step {step_idx} ({step.get('operation')}) was halted by virtual billing controls because the "
                f"invoice amount exceeds the worker's configured spend cap ({msg})."
            ),
            "selector_drift": (
                f"Step {step_idx} ({step.get('operation')}) failed because the vendor portal changed a DOM selector "
                f"referenced by the router selector map ({msg})."
            ),
            "upstream_timeout": (
                f"Step {step_idx} ({step.get('operation')}) timed out waiting on the upstream service "
                f"under the active timeout and retry thresholds ({msg})."
            ),
            "state_missing": (
                f"Step {step_idx} ({step.get('operation')}) failed because expected workflow state could not be retrieved."
            ),
        }
        return {
            "category": category,
            "root_cause": explanations.get(
                category,
                f"Step {step_idx} ({step.get('operation')}) failed with an unclassified error: {msg or code}.",
            ),
            "evidence": evidence,
            "confidence": 0.93 if category != "unknown" else 0.35,
        }

    # role == "plan_remediation"
    diagnosis = data.get("diagnosis") or {}
    category = diagnosis.get("category", "unknown")
    failed_steps = data.get("failed_steps") or []
    step = failed_steps[-1] if failed_steps else {}
    msg = str(step.get("error_message") or "")
    operation = str(step.get("operation") or "")
    worker_id = str(step.get("worker_id") or "worker-ap-01")
    step_params = step.get("params") or {}

    if category == "credential_expired":
        return {
            "action_type": "rotate_credential",
            "params": {"worker_id": worker_id, "ttl": 300},
            "risk": "low",
            "explanation": f"Issue a fresh signed JWT for '{worker_id}' with a 300-second TTL so portal authentication succeeds.",
        }

    if category == "permission_denied":
        m = re.search(r"missing scope '([^']+)'", msg)
        scope = m.group(1) if m else None
        if not scope:
            return {
                "action_type": None,
                "params": {},
                "risk": "high",
                "explanation": "Could not identify the missing scope from the policy error; escalating.",
            }
        return {
            "action_type": "grant_permission",
            "params": {"worker_id": worker_id, "scope": scope, "operation": operation or "unknown"},
            "risk": "low",
            "explanation": f"Grant the missing '{scope}' scope to '{worker_id}' in runtime policy and reissue credential claims.",
        }

    if category == "payload_drift":
        m_expected = re.search(r"expected field '([^']+)'", msg)
        to_field = m_expected.group(1) if m_expected else None
        if not to_field:
            return {
                "action_type": None,
                "params": {},
                "risk": "high",
                "explanation": "Could not parse the expected field name from the payload mismatch; escalating.",
            }
        from_field = "invoice_id"
        if "invoice_id" not in step_params and step_params:
            for candidate in step_params.keys():
                if "invoice" in candidate.lower() or "id" in candidate.lower():
                    from_field = candidate
                    break
        return {
            "action_type": "map_payload_field",
            "params": {"operation": operation or "fetch_invoice", "from_field": from_field, "to_field": to_field},
            "risk": "low",
            "explanation": f"Configure router field translation from '{from_field}' to '{to_field}' for '{operation}'.",
        }

    if category == "cap_exceeded":
        nums = [float(x) for x in re.findall(r"\$([0-9]+(?:\.[0-9]+)?)", msg)]
        amount_param = step_params.get("amount")
        if isinstance(amount_param, (int, float)):
            nums.append(float(amount_param))
        needed = max(nums) if nums else 0.0
        if needed <= 0:
            return {
                "action_type": None,
                "params": {},
                "risk": "high",
                "explanation": "Could not determine the required spend cap from the billing error; escalating.",
            }
        step_size = 100.0 if needed < 10000 else 500.0
        new_cap = round(((needed + step_size) // step_size) * step_size, 2)
        if new_cap <= needed:
            new_cap = round(needed + step_size, 2)
        return {
            "action_type": "raise_spend_cap",
            "params": {"worker_id": worker_id, "new_cap": new_cap},
            "risk": "high",
            "explanation": (
                f"Increase '{worker_id}' spend cap to ${new_cap:,.2f} to cover the ${needed:,.2f} settlement; "
                "classified HIGH RISK for mandatory operator sign-off."
            ),
        }

    if category == "selector_drift":
        m_el = re.search(r"mismatch for '([^']+)'", msg)
        m_sel = re.search(r"now renders '(.+?)'(?:\.|\s*$)", msg)
        if not m_el or not m_sel:
            return {
                "action_type": None,
                "params": {},
                "risk": "high",
                "explanation": "Could not identify the updated portal selector from the error trace; escalating.",
            }
        element = m_el.group(1)
        selector = m_sel.group(1)
        return {
            "action_type": "remap_selector",
            "params": {"element": element, "selector": selector},
            "risk": "low",
            "explanation": f"Update router selector_map['{element}'] to match the portal's current selector '{selector}'.",
        }

    if category == "upstream_timeout":
        m_lat = re.search(r"latency (\d+)ms|observed (\d+)ms", msg)
        observed = int(m_lat.group(1) or m_lat.group(2)) if m_lat else 0
        if observed <= 0:
            return {
                "action_type": None,
                "params": {},
                "risk": "high",
                "explanation": "Could not determine upstream latency from timeout telemetry; escalating.",
            }
        new_timeout = int(((observed + 1000 + 499) // 500) * 500)
        return {
            "action_type": "adjust_timeout_retry",
            "params": {"timeout_ms": new_timeout, "max_retries": 2},
            "risk": "low",
            "explanation": (
                f"Raise router timeout_ms to {new_timeout}ms (above observed {observed}ms) "
                "and enable 2 automatic retries."
            ),
        }

    return {
        "action_type": None,
        "params": {},
        "risk": "high",
        "explanation": "No catalog remediation applies to this unclassified fault; escalating to an operator.",
    }


def query_json(
    prompt: str,
    *,
    provider: Optional[str] = None,
    cache_path: Path = DEFAULT_CACHE_PATH,
) -> dict[str, Any]:
    """Single entry point for all Verge model calls.

    - 'gemini': calls Google Gen AI SDK, parses JSON (with 1 retry), persists to model_cache.json.
    - 'cached': replays deterministic response from model_cache.json; falls back to 'rules' on miss.
    - 'rules': deterministic structured error parser.
    """
    active = resolve_provider(provider)
    key = prompt_hash(prompt)
    cache = _load_cache(cache_path)

    if active == "gemini":
        result = _call_gemini(prompt)
        cache[key] = {
            "model": os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
            "source": "gemini",
            "response": result,
        }
        _save_cache(cache_path, cache)
        return {**result, "_provider": "gemini", "_cache_key": key[:12]}

    if active == "cached":
        entry = cache.get(key)
        if entry and isinstance(entry.get("response"), dict):
            return {
                **entry["response"],
                "_provider": "cached",
                "_cache_source": entry.get("source", "cached"),
                "_cache_key": key[:12],
            }
        fallback = _rules_fallback(prompt)
        return {**fallback, "_provider": "rules_fallback", "_cache_key": key[:12]}

    if active == "rules":
        return {**_rules_fallback(prompt), "_provider": "rules", "_cache_key": key[:12]}

    raise ValueError(f"Unsupported LLM_PROVIDER: {active}. Choose gemini, cached, or rules.")
