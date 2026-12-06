"""Root-cause diagnostician and side-by-side trace diff generator for Verge."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from .model_client import DEFAULT_CACHE_PATH, query_json
from .prompt_builder import FAULT_CATEGORIES, build_analysis_prompt


def compute_trace_diff(
    last_healthy_events: list[dict[str, Any]],
    failed_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build a step-by-step comparison between the last healthy run and failed run."""
    healthy_by_step: dict[int, dict[str, Any]] = {}
    for ev in last_healthy_events:
        healthy_by_step[int(ev["step_index"])] = ev

    failed_by_step: dict[int, list[dict[str, Any]]] = {}
    for ev in failed_events:
        failed_by_step.setdefault(int(ev["step_index"]), []).append(ev)

    all_indices = sorted(set(healthy_by_step.keys()) | set(failed_by_step.keys()))
    diff_rows: list[dict[str, Any]] = []

    for idx in all_indices:
        g = healthy_by_step.get(idx)
        f_list = failed_by_step.get(idx, [])
        f = f_list[-1] if f_list else None

        if g and f:
            if f["outcome"] == "error":
                status = "failed"
            elif g["operation"] != f["operation"] or g["params"] != f["params"]:
                status = "changed"
            else:
                status = "same"
        elif g and not f:
            status = "not_reached"
        else:
            status = "failed" if (f and f["outcome"] == "error") else "added"

        diff_rows.append(
            {
                "step_index": idx,
                "operation": (f or g)["operation"],
                "subsystem": (f or g)["subsystem"],
                "status": status,
                "healthy_outcome": g["outcome"] if g else None,
                "healthy_latency_ms": g["latency_ms"] if g else None,
                "healthy_params": g["params"] if g else None,
                "failed_outcome": f["outcome"] if f else None,
                "failed_latency_ms": f["latency_ms"] if f else None,
                "failed_params": f["params"] if f else None,
                "attempts": len(f_list),
                "error_code": f.get("error_code") if f else None,
                "error_message": f.get("error_message") if f else None,
            }
        )
    return diff_rows


def analyze_trace(
    failed_events: list[dict[str, Any]],
    last_healthy_events: list[dict[str, Any]],
    *,
    provider: Optional[str] = None,
    cache_path: Path = DEFAULT_CACHE_PATH,
) -> dict[str, Any]:
    """Compare failed trace against last healthy run and return structured root-cause diagnosis."""
    trace_diff = compute_trace_diff(last_healthy_events, failed_events)
    prompt = build_analysis_prompt(
        failed_events=failed_events,
        last_healthy_events=last_healthy_events,
        trace_diff=trace_diff,
    )
    raw = query_json(prompt, provider=provider, cache_path=cache_path)

    category = str(raw.get("category") or "unknown").strip()
    if category not in FAULT_CATEGORIES:
        category = "unknown"

    root_cause = str(raw.get("root_cause") or "Unable to determine root cause.").strip()
    evidence = raw.get("evidence")
    if not isinstance(evidence, list):
        evidence = []
    evidence_clean = [int(x) for x in evidence if isinstance(x, (int, float)) or str(x).isdigit()]

    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5

    return {
        "category": category,
        "root_cause": root_cause,
        "evidence": evidence_clean,
        "confidence": round(confidence, 3),
        "trace_diff": trace_diff,
        "provider": raw.get("_provider", "cached"),
        "cache_key": raw.get("_cache_key"),
    }
