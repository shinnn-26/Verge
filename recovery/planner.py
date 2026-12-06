"""Constrained remediation planner operating strictly within Verge's typed action catalog."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from runtime.isolation import ALLOWED_REMEDIATIONS
from .model_client import DEFAULT_CACHE_PATH, query_json
from .prompt_builder import REMEDIATION_CATALOG_SPEC, build_remediation_prompt


REMEDIATION_CATALOG = {item["action_type"]: item for item in REMEDIATION_CATALOG_SPEC}


def plan_remediation(
    diagnosis: dict[str, Any],
    failed_events: list[dict[str, Any]],
    *,
    previous_attempts: Optional[list[dict[str, Any]]] = None,
    provider: Optional[str] = None,
    cache_path: Path = DEFAULT_CACHE_PATH,
) -> dict[str, Any]:
    """Select ONE constrained action from REMEDIATION_CATALOG. Never emits free-form code edits."""
    if diagnosis.get("category") == "unknown":
        return {
            "action_type": None,
            "params": {},
            "risk": "high",
            "explanation": "Root cause is unclassified; escalating instead of proposing an unverified change.",
            "escalate": True,
            "provider": diagnosis.get("provider", "cached"),
        }

    prompt = build_remediation_prompt(
        diagnosis=diagnosis,
        failed_events=failed_events,
        previous_attempts=previous_attempts,
    )
    raw = query_json(prompt, provider=provider, cache_path=cache_path)

    action_type = raw.get("action_type")
    if action_type is None or action_type not in ALLOWED_REMEDIATIONS:
        return {
            "action_type": None,
            "params": {},
            "risk": "high",
            "explanation": str(
                raw.get("explanation")
                or f"Proposed action '{action_type}' is outside the approved catalog; escalating."
            ),
            "escalate": True,
            "provider": raw.get("_provider", "cached"),
        }

    params = raw.get("params")
    if not isinstance(params, dict):
        params = {}

    catalog_risk = REMEDIATION_CATALOG[action_type]["risk"]
    model_risk = str(raw.get("risk") or catalog_risk).lower()
    risk = "high" if (catalog_risk == "high" or model_risk == "high") else "low"

    return {
        "action_type": action_type,
        "params": params,
        "risk": risk,
        "explanation": str(raw.get("explanation") or REMEDIATION_CATALOG[action_type]["purpose"]).strip(),
        "escalate": False,
        "provider": raw.get("_provider", "cached"),
        "cache_key": raw.get("_cache_key"),
    }
