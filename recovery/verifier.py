"""Isolated replay verification loop with feedback retries (max 3 attempts -> escalated)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from runtime.isolation import replay_isolated
from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .model_client import DEFAULT_CACHE_PATH
from .planner import plan_remediation


def verify_with_retries(
    *,
    diagnosis: dict[str, Any],
    failed_events: list[dict[str, Any]],
    live_router: ToolRouter,
    live_worker: InvoiceWorker,
    workflow_fn: Callable[[ToolRouter, InvoiceWorker], dict[str, Any]],
    assertions_fn: Optional[Callable[[dict[str, Any], ToolRouter], tuple[bool, list[str]]]] = None,
    max_attempts: int = 3,
    provider: Optional[str] = None,
    cache_path: Path = DEFAULT_CACHE_PATH,
    on_plan_proposed: Optional[Callable[[dict[str, Any], int], None]] = None,
) -> dict[str, Any]:
    """Propose a catalog remediation and prove it via isolated clone replay. Max 3 attempts then escalate."""
    attempts: list[dict[str, Any]] = []
    previous_feedback: list[dict[str, Any]] = []

    for attempt_num in range(1, max_attempts + 1):
        plan = plan_remediation(
            diagnosis=diagnosis,
            failed_events=failed_events,
            previous_attempts=previous_feedback or None,
            provider=provider,
            cache_path=cache_path,
        )
        if on_plan_proposed is not None:
            on_plan_proposed(plan, attempt_num)

        if plan.get("escalate") or not plan.get("action_type"):
            attempts.append(
                {
                    "attempt": attempt_num,
                    "remediation": plan,
                    "passed": False,
                    "summary": "No valid catalog remediation proposed; escalating.",
                }
            )
            return {
                "verified": False,
                "status": "escalated",
                "remediation": plan,
                "proof": {
                    "passed": False,
                    "summary": "Escalated to operator: no constrained catalog remediation applies.",
                    "events": [],
                    "assertion_errors": [plan.get("explanation", "Unclassified fault")],
                },
                "attempts": attempts,
            }

        proof = replay_isolated(
            live_router=live_router,
            live_worker=live_worker,
            workflow_fn=workflow_fn,
            assertions_fn=assertions_fn,
            remediation=plan,
        )
        attempts.append(
            {
                "attempt": attempt_num,
                "remediation": plan,
                "passed": proof["passed"],
                "summary": proof["summary"],
                "error_code": proof.get("error_code"),
                "error_message": proof.get("error_message"),
            }
        )

        if proof["passed"]:
            return {
                "verified": True,
                "status": "verified",
                "remediation": plan,
                "proof": proof,
                "attempts": attempts,
            }

        previous_feedback.append(
            {
                "attempt": attempt_num,
                "tried_action": plan["action_type"],
                "tried_params": plan["params"],
                "isolated_error_code": proof.get("error_code"),
                "isolated_error_message": proof.get("error_message"),
                "assertion_errors": proof.get("assertion_errors", []),
            }
        )

    last = attempts[-1] if attempts else {}
    return {
        "verified": False,
        "status": "escalated",
        "remediation": last.get("remediation"),
        "proof": {
            "passed": False,
            "summary": f"Escalated after {max_attempts} failed isolated replay attempts.",
            "events": [],
            "assertion_errors": [last.get("error_message") or "Isolated replay assertions failed."],
        },
        "attempts": attempts,
    }
