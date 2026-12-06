"""Generic structured prompts for Verge fault analysis and constrained remediation planning.

Prompts list only generic failure categories and typed remediation catalog schemas;
no blind-validation fault details or few-shot examples are embedded.
"""

from __future__ import annotations

import json
from typing import Any, Optional


FAULT_CATEGORIES = [
    "credential_expired",
    "permission_denied",
    "payload_drift",
    "cap_exceeded",
    "selector_drift",
    "upstream_timeout",
    "state_missing",
    "unknown",
]

REMEDIATION_CATALOG_SPEC = [
    {
        "action_type": "rotate_credential",
        "risk": "low",
        "params": {"worker_id": "string", "ttl": "integer seconds"},
        "purpose": "Re-issue an expired worker identity JWT.",
    },
    {
        "action_type": "grant_permission",
        "risk": "low",
        "params": {"worker_id": "string", "scope": "string", "operation": "string"},
        "purpose": "Restore a missing policy scope and refresh credential claims.",
    },
    {
        "action_type": "map_payload_field",
        "risk": "low",
        "params": {"operation": "string", "from_field": "string", "to_field": "string"},
        "purpose": "Translate a renamed operation payload field at the router boundary.",
    },
    {
        "action_type": "raise_spend_cap",
        "risk": "high",
        "params": {"worker_id": "string", "new_cap": "number"},
        "purpose": "Increase a worker's virtual spend cap (HIGH RISK, requires operator sign-off).",
    },
    {
        "action_type": "remap_selector",
        "risk": "low",
        "params": {"element": "string", "selector": "string"},
        "purpose": "Update a stale portal element selector in the router selector map.",
    },
    {
        "action_type": "adjust_timeout_retry",
        "risk": "low",
        "params": {"timeout_ms": "integer", "max_retries": "integer"},
        "purpose": "Raise router operation timeout threshold and automatic retry count.",
    },
]


def _canonical_step(ev: dict[str, Any]) -> dict[str, Any]:
    """Strip ephemeral IDs so identical failure patterns hash deterministically."""
    params = dict(ev.get("params") or {})
    if "receipt_id" in params:
        params["receipt_id"] = "<receipt_id>"
    if "content" in params and "rcpt-" in str(params["content"]):
        params["content"] = "<settlement_memo>"
    return {
        "step_index": ev.get("step_index"),
        "worker_id": ev.get("worker_id"),
        "subsystem": ev.get("subsystem"),
        "operation": ev.get("operation"),
        "params": params,
        "outcome": ev.get("outcome"),
        "error_code": ev.get("error_code"),
        "error_message": ev.get("error_message"),
    }


def build_analysis_prompt(
    *,
    failed_events: list[dict[str, Any]],
    last_healthy_events: list[dict[str, Any]],
    trace_diff: list[dict[str, Any]],
) -> str:
    """Build a strictly generic root-cause analysis prompt requiring JSON output."""
    payload = {
        "task_role": "analyze",
        "allowed_categories": FAULT_CATEGORIES,
        "last_healthy_trace": [_canonical_step(e) for e in last_healthy_events],
        "failed_trace": [_canonical_step(e) for e in failed_events],
        "step_diff": [
            {
                "step_index": row["step_index"],
                "operation": row["operation"],
                "status": row["status"],
                "healthy_outcome": row.get("healthy_outcome"),
                "failed_outcome": row.get("failed_outcome"),
                "error_code": row.get("error_code"),
                "error_message": row.get("error_message"),
            }
            for row in trace_diff
        ],
    }
    return (
        "You are Verge's automated reliability engine diagnosing a workflow execution failure.\n"
        "Compare the failed trace, the last healthy trace of the same workflow, and the step diff.\n"
        "Respond ONLY with a single JSON object (no markdown fences) matching:\n"
        '{"category": "<one of allowed_categories>", '
        '"root_cause": "<plain English, 1-2 sentences>", '
        '"evidence": [<integer step_index values>], '
        '"confidence": <float between 0.0 and 1.0>}\n\n'
        f"INPUT_JSON:\n{json.dumps(payload, sort_keys=True, indent=2)}"
    )


def build_remediation_prompt(
    *,
    diagnosis: dict[str, Any],
    failed_events: list[dict[str, Any]],
    previous_attempts: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Build a strictly generic constrained-remediation prompt requiring JSON output."""
    payload = {
        "task_role": "plan_remediation",
        "diagnosis": {
            "category": diagnosis.get("category"),
            "root_cause": diagnosis.get("root_cause"),
            "evidence": diagnosis.get("evidence", []),
        },
        "failed_steps": [_canonical_step(e) for e in failed_events if e.get("outcome") == "error"],
        "remediation_catalog": REMEDIATION_CATALOG_SPEC,
        "previous_failed_attempts": previous_attempts or [],
    }
    return (
        "You are Verge selecting ONE constrained operational remediation from remediation_catalog.\n"
        "NEVER invent arbitrary code changes or action types outside remediation_catalog.\n"
        "If no catalog action can safely resolve the fault (e.g. category is 'unknown'), set action_type to null.\n"
        "Respond ONLY with a single JSON object (no markdown fences) matching:\n"
        '{"action_type": "<one of remediation_catalog action_type values or null>", '
        '"params": {<parameters matching the chosen action_type>}, '
        '"risk": "low" | "high", '
        '"explanation": "<plain English explanation of why this action resolves the fault>"}\n\n'
        f"INPUT_JSON:\n{json.dumps(payload, sort_keys=True, indent=2)}"
    )
