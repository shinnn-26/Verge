"""Isolated clone replay and constrained remediation application for Verge."""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from workers.invoice_worker import InvoiceWorker
from .billing import VirtualBilling
from .ledger import ExecutionLedger
from .policy import PolicyEngine
from .portal import VendorPortal
from .router import ToolRouter
from .store import ScopedStore


ALLOWED_REMEDIATIONS = {
    "rotate_credential",
    "grant_permission",
    "map_payload_field",
    "raise_spend_cap",
    "remap_selector",
    "adjust_timeout_retry",
}


def apply_remediation(
    router: ToolRouter,
    worker: InvoiceWorker,
    remediation: dict[str, Any],
) -> dict[str, Any]:
    """Apply a single constrained catalog remediation to a router + worker pair."""
    action_type = remediation.get("action_type")
    params = dict(remediation.get("params") or {})

    if action_type not in ALLOWED_REMEDIATIONS:
        raise ValueError(
            f"Unsupported remediation '{action_type}'. Must be in {sorted(ALLOWED_REMEDIATIONS)}."
        )

    if action_type == "rotate_credential":
        ttl = int(params.get("ttl", 300))
        router.config["credential_ttl"] = ttl
        worker.issue_token(ttl=ttl)
        return {"applied": action_type, "ttl": ttl}

    if action_type == "grant_permission":
        worker_id = params.get("worker_id", worker.worker_id)
        scope = params.get("scope")
        operation = params.get("operation")
        if not scope:
            raise ValueError("grant_permission requires 'scope' param.")
        router.policy.grant_scope(worker_id, scope, operation=operation)
        worker.issue_token()
        return {"applied": action_type, "worker_id": worker_id, "scope": scope}

    if action_type == "map_payload_field":
        operation = params.get("operation", "*")
        from_field = params.get("from_field", "invoice_id")
        to_field = params.get("to_field")
        if not to_field:
            raise ValueError("map_payload_field requires 'to_field' param.")
        mappings = router.config.setdefault("field_mappings", {})
        portal_invoice_ops = {"fetch_invoice", "archive_invoice"}
        target_ops = list(portal_invoice_ops) if operation in portal_invoice_ops else [operation]
        for op in target_ops:
            mappings.setdefault(op, {})[from_field] = to_field
        return {
            "applied": action_type,
            "operation": operation,
            "from_field": from_field,
            "to_field": to_field,
        }

    if action_type == "raise_spend_cap":
        worker_id = params.get("worker_id", worker.worker_id)
        new_cap = float(params.get("new_cap", 2000.0))
        account = router.billing.set_spend_cap(worker_id, new_cap)
        return {"applied": action_type, "worker_id": worker_id, "new_cap": account["spend_cap"]}

    if action_type == "remap_selector":
        element = params.get("element")
        selector = params.get("selector")
        if not element or not selector:
            raise ValueError("remap_selector requires 'element' and 'selector' params.")
        router.config.setdefault("selector_map", {})[element] = selector
        return {"applied": action_type, "element": element, "selector": selector}

    if action_type == "adjust_timeout_retry":
        timeout_ms = int(params.get("timeout_ms", 3000))
        max_retries = int(params.get("max_retries", 2))
        router.config["timeout_ms"] = timeout_ms
        router.config["max_retries"] = max_retries
        return {"applied": action_type, "timeout_ms": timeout_ms, "max_retries": max_retries}

    raise ValueError(f"Unhandled remediation '{action_type}'.")


def replay_isolated(
    *,
    live_router: ToolRouter,
    live_worker: InvoiceWorker,
    workflow_fn: Callable[[ToolRouter, InvoiceWorker], dict[str, Any]],
    assertions_fn: Optional[Callable[[dict[str, Any], ToolRouter], tuple[bool, list[str]]]] = None,
    remediation: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Replay a workflow in a completely isolated temporary copy of Verge runtime state.

    Live SQLite DB, policy.json, billing account, portal state, and router config are NEVER mutated.
    """
    with tempfile.TemporaryDirectory(prefix="verge_isolation_") as tmpdir:
        tmp = Path(tmpdir)
        iso_db = tmp / "isolated_ledger.db"
        iso_policy_path = tmp / "isolated_policy.json"

        iso_ledger = ExecutionLedger(iso_db)
        iso_store = ScopedStore(iso_db)
        iso_policy = PolicyEngine(
            policy_path=iso_policy_path,
            policy_data=live_router.policy.snapshot(),
        )
        iso_portal = VendorPortal(state=live_router.portal.snapshot())
        iso_billing = VirtualBilling(state=live_router.billing.snapshot())
        # Reset accumulated spend from any partial failed run so isolated replay verifies cleanly
        iso_billing.reset_spent(live_worker.worker_id)
        iso_config = live_router.snapshot_config()

        iso_router = ToolRouter(
            ledger=iso_ledger,
            policy=iso_policy,
            portal=iso_portal,
            billing=iso_billing,
            store=iso_store,
            config=iso_config,
        )
        iso_worker = InvoiceWorker(
            iso_router,
            worker_id=live_worker.worker_id,
            principal=live_worker.principal,
        )
        if live_worker._current_token is not None:
            iso_worker.set_token(copy.copy(live_worker._current_token))

        applied_details = None
        if remediation is not None:
            try:
                applied_details = apply_remediation(iso_router, iso_worker, remediation)
            except Exception as exc:
                return {
                    "passed": False,
                    "run_id": None,
                    "result": None,
                    "events": [],
                    "remediation_applied": None,
                    "error_code": "invalid_remediation",
                    "error_message": str(exc),
                    "assertion_errors": [f"Remediation application failed: {exc}"],
                    "summary": f"Isolation replay rejected remediation: {exc}",
                }

        result = workflow_fn(iso_router, iso_worker)
        iso_trace = iso_ledger.get_run(result["run_id"])

        if assertions_fn is not None:
            passed, assertion_errors = assertions_fn(result, iso_router)
        else:
            passed = bool(result.get("ok"))
            assertion_errors = [] if passed else [str(result.get("error_message") or "Workflow failed")]

        step_count = len(iso_trace)
        ok_steps = sum(1 for e in iso_trace if e["outcome"] == "ok")
        total_ms = round(sum(float(e["latency_ms"]) for e in iso_trace), 1)
        summary = (
            f"Isolated replay {'PASSED' if passed else 'FAILED'}: "
            f"{ok_steps}/{step_count} steps ok ({total_ms}ms total)"
        )

        return {
            "passed": passed,
            "run_id": result.get("run_id"),
            "result": result,
            "events": iso_trace,
            "remediation_applied": applied_details,
            "error_code": result.get("error_code"),
            "error_message": result.get("error_message"),
            "assertion_errors": assertion_errors,
            "summary": summary,
        }
