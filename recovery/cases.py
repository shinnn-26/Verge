"""Recovery case lifecycle state machine, append-only activity log, and live remediation application."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from runtime.isolation import apply_remediation
from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .diagnostician import analyze_trace
from .model_client import DEFAULT_CACHE_PATH
from .monitor import inspect_run
from .verifier import verify_with_retries


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RecoveryCaseManager:
    """Manages Verge recovery cases, stage transitions, approval gating, and activity log."""

    def __init__(self, *, cache_path: Path = DEFAULT_CACHE_PATH) -> None:
        self.cache_path = cache_path
        self.cases: dict[str, dict[str, Any]] = {}
        self.case_order: list[str] = []
        self.activity_log: list[dict[str, Any]] = []

    def _log_activity(
        self,
        *,
        case_id: Optional[str],
        event: str,
        actor: str,
        details: str,
    ) -> dict[str, Any]:
        entry = {
            "id": len(self.activity_log) + 1,
            "timestamp": _now_iso(),
            "case_id": case_id,
            "event": event,
            "actor": actor,
            "details": details,
        }
        self.activity_log.append(entry)
        return entry

    def log_runtime_event(self, event: str, details: str, actor: str = "verge.runtime") -> dict[str, Any]:
        return self._log_activity(case_id=None, event=event, actor=actor, details=details)

    def get_case(self, case_id: str) -> Optional[dict[str, Any]]:
        return self.cases.get(case_id)

    def get_latest_case(self) -> Optional[dict[str, Any]]:
        if not self.case_order:
            return None
        return self.cases[self.case_order[-1]]

    def list_cases(self, limit: int = 20) -> list[dict[str, Any]]:
        ids = list(reversed(self.case_order[-limit:]))
        return [self.cases[i] for i in ids]

    def get_activity_log(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(reversed(self.activity_log[-limit:]))

    def process_failed_run(
        self,
        *,
        failed_run_id: str,
        live_router: ToolRouter,
        live_worker: InvoiceWorker,
        workflow_fn: Callable[[ToolRouter, InvoiceWorker], dict[str, Any]],
        assertions_fn: Optional[Callable[[dict[str, Any], ToolRouter], tuple[bool, list[str]]]] = None,
        fault_id: Optional[str] = None,
        fault_name: Optional[str] = None,
        blind_validation: bool = False,
        provider: Optional[str] = None,
        stage_delay: float = 0.0,
        on_update: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> Optional[dict[str, Any]]:
        """Run Detect -> Analyze -> Plan -> Verify -> Awaiting Approval (or Escalated)."""
        t_start = time.perf_counter()
        failed_events = live_router.ledger.get_run(failed_run_id)
        if not failed_events:
            return None

        workflow_name = failed_events[0]["workflow"]
        last_healthy_events = live_router.ledger.get_last_healthy_run(
            workflow_name, exclude_run_id=failed_run_id
        )

        detection = inspect_run(failed_events, baseline_events=last_healthy_events or None)
        if not detection["flagged"]:
            return None

        case_id = f"VRG-{len(self.case_order) + 1:03d}-{uuid.uuid4().hex[:4].upper()}"
        case: dict[str, Any] = {
            "id": case_id,
            "fault_id": fault_id,
            "fault_name": fault_name or (fault_id or "Runtime Fault"),
            "blind_validation": blind_validation,
            "failed_run_id": failed_run_id,
            "recovery_run_id": None,
            "workflow": workflow_name,
            "worker_id": detection["worker_id"],
            "status": "detected",
            "active_stage": "detect",
            "stages": {"detected": _now_iso()},
            "detection": detection,
            "diagnosis": None,
            "evidence": [],
            "trace_diff": [],
            "remediation": None,
            "replay_proof": None,
            "attempts": [],
            "created_at": _now_iso(),
            "started_monotonic": t_start,
            "time_to_verified_seconds": None,
            "time_to_recover_seconds": None,
        }
        self.cases[case_id] = case
        self.case_order.append(case_id)
        self._log_activity(
            case_id=case_id,
            event="fault_detected",
            actor="verge.monitor",
            details="; ".join(detection["reasons"]),
        )
        if on_update:
            on_update(case)
        if stage_delay > 0:
            time.sleep(stage_delay)

        # Stage 2: Analyze
        case["active_stage"] = "analyze"
        if on_update:
            on_update(case)
        if stage_delay > 0:
            time.sleep(stage_delay)

        diagnosis = analyze_trace(
            failed_events=failed_events,
            last_healthy_events=last_healthy_events,
            provider=provider,
            cache_path=self.cache_path,
        )
        case["diagnosis"] = {
            "category": diagnosis["category"],
            "root_cause": diagnosis["root_cause"],
            "evidence": diagnosis["evidence"],
            "confidence": diagnosis["confidence"],
            "provider": diagnosis["provider"],
        }
        case["evidence"] = diagnosis["evidence"]
        case["trace_diff"] = diagnosis["trace_diff"]
        case["status"] = "analyzed"
        case["stages"]["analyzed"] = _now_iso()
        self._log_activity(
            case_id=case_id,
            event="root_cause_identified",
            actor=f"verge.diagnostician ({diagnosis['provider']})",
            details=f"Category={diagnosis['category']} ({int(diagnosis['confidence']*100)}%): {diagnosis['root_cause']}",
        )
        if on_update:
            on_update(case)
        if stage_delay > 0:
            time.sleep(stage_delay)

        # Stage 3 & 4: Plan + Isolated Verification
        def _on_plan_proposed(plan_obj: dict[str, Any], attempt_num: int) -> None:
            case["active_stage"] = "plan"
            case["remediation"] = plan_obj
            case["status"] = "planned"
            case["stages"]["planned"] = _now_iso()
            self._log_activity(
                case_id=case_id,
                event="remediation_planned",
                actor="verge.planner",
                details=(
                    f"Attempt {attempt_num}: {plan_obj.get('action_type') or 'escalate'} "
                    f"(risk={plan_obj.get('risk')})"
                ),
            )
            if on_update:
                on_update(case)
            if stage_delay > 0:
                time.sleep(stage_delay)
            case["active_stage"] = "verify"
            if on_update:
                on_update(case)
            if stage_delay > 0:
                time.sleep(stage_delay)

        verification = verify_with_retries(
            diagnosis=diagnosis,
            failed_events=failed_events,
            live_router=live_router,
            live_worker=live_worker,
            workflow_fn=workflow_fn,
            assertions_fn=assertions_fn,
            max_attempts=3,
            provider=provider,
            cache_path=self.cache_path,
            on_plan_proposed=_on_plan_proposed,
        )

        case["remediation"] = verification["remediation"]
        case["replay_proof"] = {
            "passed": verification["proof"]["passed"],
            "summary": verification["proof"]["summary"],
            "run_id": verification["proof"].get("run_id"),
            "steps": [
                {
                    "step_index": e["step_index"],
                    "operation": e["operation"],
                    "outcome": e["outcome"],
                    "latency_ms": e["latency_ms"],
                }
                for e in verification["proof"].get("events", [])
            ],
            "assertion_errors": verification["proof"].get("assertion_errors", []),
        }
        case["attempts"] = verification["attempts"]

        elapsed_verified = round(time.perf_counter() - t_start, 2)
        case["time_to_verified_seconds"] = elapsed_verified

        if verification["verified"]:
            case["stages"]["verified"] = _now_iso()
            case["stages"]["awaiting_approval"] = _now_iso()
            case["status"] = "awaiting_approval"
            case["active_stage"] = "apply"
            self._log_activity(
                case_id=case_id,
                event="isolation_verified",
                actor="verge.verifier",
                details=f"{case['replay_proof']['summary']}. Awaiting operator approval.",
            )
        else:
            case["stages"]["escalated"] = _now_iso()
            case["status"] = "escalated"
            case["active_stage"] = "apply"
            self._log_activity(
                case_id=case_id,
                event="case_escalated",
                actor="verge.verifier",
                details=case["replay_proof"]["summary"],
            )

        if on_update:
            on_update(case)
        return case

    def approve_case(
        self,
        *,
        case_id: str,
        live_router: ToolRouter,
        live_worker: InvoiceWorker,
        workflow_fn: Callable[[ToolRouter, InvoiceWorker], dict[str, Any]],
        approver: str = "operator",
    ) -> dict[str, Any]:
        """Apply verified remediation to live Verge runtime and re-run the workflow live."""
        case = self.cases.get(case_id)
        if not case:
            raise KeyError(f"Recovery case '{case_id}' not found.")
        if case["status"] != "awaiting_approval":
            raise ValueError(f"Recovery case '{case_id}' is in status '{case['status']}', not awaiting_approval.")

        remediation = case["remediation"]
        applied_meta = apply_remediation(live_router, live_worker, remediation)
        self._log_activity(
            case_id=case_id,
            event="remediation_applied",
            actor=approver,
            details=f"Applied {remediation['action_type']} to live runtime: {applied_meta}",
        )

        recovery = workflow_fn(live_router, live_worker)
        case["recovery_run_id"] = recovery["run_id"]
        case["recovery_ok"] = bool(recovery["ok"])
        case["stages"]["applied"] = _now_iso()
        case["status"] = "applied" if recovery["ok"] else "escalated"
        case["active_stage"] = "done"

        total_elapsed = round(time.perf_counter() - case["started_monotonic"], 2)
        case["time_to_recover_seconds"] = total_elapsed

        self._log_activity(
            case_id=case_id,
            event="live_recovery_completed",
            actor="workers.invoice_worker",
            details=(
                f"Live re-run {recovery['run_id']} {'SUCCEEDED' if recovery['ok'] else 'FAILED'} "
                f"(recovered in {total_elapsed:.1f}s via isolated replay)."
            ),
        )
        return {"case": self.serialize_case(case), "recovery": recovery}

    def reject_case(
        self,
        *,
        case_id: str,
        approver: str = "operator",
        reason: str = "Operator rejected proposed remediation",
    ) -> dict[str, Any]:
        case = self.cases.get(case_id)
        if not case:
            raise KeyError(f"Recovery case '{case_id}' not found.")
        case["status"] = "rejected"
        case["active_stage"] = "done"
        case["stages"]["rejected"] = _now_iso()
        self._log_activity(
            case_id=case_id,
            event="remediation_rejected",
            actor=approver,
            details=reason,
        )
        return self.serialize_case(case)

    @staticmethod
    def serialize_case(case: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in case.items() if k != "started_monotonic"}
