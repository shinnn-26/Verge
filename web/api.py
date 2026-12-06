"""FastAPI control plane serving Verge API and single-page studio interface."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from benchmarks.run_benchmarks import run_benchmarks
from faults.catalog import FAULT_PRESETS, get_fault_preset, list_fault_presets
from recovery.cases import RecoveryCaseManager
from recovery.model_client import resolve_provider
from runtime.billing import VirtualBilling
from runtime.extractor import extract_invoice_document
from runtime.ledger import ExecutionLedger
from runtime.policy import OPERATION_REQUIRED_SCOPE, PolicyEngine
from runtime.portal import VendorPortal
from runtime.router import ToolRouter
from runtime.store import ScopedStore
from workers.invoice_worker import DEFAULT_WORKFLOW, InvoiceWorker


class CustomWorkflowRequest(BaseModel):
    invoice_id: str = Field(..., min_length=1, max_length=64)
    vendor: str = Field("Custom Cloud Vendor", min_length=1, max_length=120)
    amount: float = Field(..., gt=0, le=1000000)
    spend_cap: float = Field(1000.0, gt=0, le=1000000)
    credential_ttl: int = Field(300, ge=-3600, le=86400)
    revoked_scope: Optional[str] = Field(None)
    required_invoice_field: str = Field("invoice_id", min_length=1, max_length=64)
    portal_submit_selector: str = Field("#btn-archive-submit", min_length=1, max_length=120)
    service_latency_ms: int = Field(28, ge=0, le=30000)
    router_timeout_ms: int = Field(800, ge=50, le=60000)
    provider: Optional[str] = Field(None)


class BenchmarkRunRequest(BaseModel):
    runs_per_fault: int = Field(3, ge=1, le=10)
    provider: Optional[str] = Field(None)


class ProviderUpdateRequest(BaseModel):
    provider: str = Field(..., min_length=1)


class InvoiceExtractRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    mime_type: str = Field("application/octet-stream", max_length=120)
    content_base64: str = Field(..., min_length=1)


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
BENCHMARK_REPORT_PATH = ROOT_DIR / "benchmarks" / "report.json"
LIVE_DATA_DIR = ROOT_DIR / "data"


class VergeController:
    """Thread-safe controller coordinating Verge live runs, recovery cases, and guided walkthroughs."""

    def __init__(self, data_dir: Path = LIVE_DATA_DIR) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tour_cancel = threading.Event()
        self._tour_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._active_fault_id: Optional[str] = None
        self._init_fresh_state(seed_healthy=False)

    def _init_fresh_state(self, seed_healthy: bool = False) -> None:
        db_path = self.data_dir / "verge_live.db"
        policy_path = self.data_dir / "verge_policy.json"
        if db_path.exists():
            db_path.unlink()
        if policy_path.exists():
            policy_path.unlink()

        self.ledger = ExecutionLedger(db_path)
        self.policy = PolicyEngine(policy_path=policy_path)
        self.portal = VendorPortal()
        self.billing = VirtualBilling()
        self.store = ScopedStore(db_path)
        self.router = ToolRouter(
            ledger=self.ledger,
            policy=self.policy,
            portal=self.portal,
            billing=self.billing,
            store=self.store,
        )
        self.worker = InvoiceWorker(self.router)
        self.cases = RecoveryCaseManager()

        self.health = "nominal"
        self.has_active_input = False
        self.active_provider_override: Optional[str] = None
        self._case_context: dict[str, dict[str, Any]] = {}
        self.session_runs: list[dict[str, Any]] = []
        self.benchmark_status: dict[str, Any] = {
            "running": False,
            "message": "Ready to run live benchmarks",
            "last_error": None,
        }
        self.live_run: dict[str, Any] = {
            "run_id": None,
            "status": "idle",
            "invoice_id": None,
            "vendor": None,
            "amount": None,
            "fault_id": None,
            "steps": [],
            "total_latency_ms": 0.0,
            "receipt": None,
            "archive": None,
            "error_code": None,
            "error_message": None,
        }
        self.recovery_banner: Optional[dict[str, Any]] = None
        self.live_caption = (
            "Verge is ready. Upload an invoice or enter workflow parameters to execute and observe live 3D telemetry."
        )
        self.tour_state: dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "step_label": "",
            "started_at": None,
            "ui_hint_tab": None,
        }
        self._active_fault_id = None

        if seed_healthy:
            self._run_baseline_sync(
                step_delay=0.0,
                log_label="Baseline workflow completed (6/6 steps ok).",
            )

    def _run_baseline_sync(
        self,
        *,
        invoice_id: str = "INV-4102",
        step_delay: float = 0.22,
        log_label: Optional[str] = None,
    ) -> dict[str, Any]:
        FAULT_PRESETS["F1"].setup(self.router, self.worker)
        inv_info = self.portal._state["invoices"].get(invoice_id, {})
        with self._lock:
            self.has_active_input = True
            self.live_run = {
                "run_id": "starting",
                "status": "running",
                "invoice_id": invoice_id,
                "vendor": inv_info.get("vendor", ""),
                "amount": inv_info.get("amount", 0.0),
                "fault_id": None,
                "steps": [],
                "total_latency_ms": 0.0,
                "receipt": None,
                "archive": None,
                "error_code": None,
                "error_message": None,
            }

        def _on_step(step: dict[str, Any]) -> None:
            with self._lock:
                self.live_run["steps"] = [*self.live_run["steps"], step]
                self.live_run["total_latency_ms"] = round(
                    sum(float(s.get("latency_ms") or 0.0) for s in self.live_run["steps"]), 1
                )
            if step_delay > 0:
                time.sleep(step_delay)

        res = self.worker.execute_invoice_workflow(invoice_id=invoice_id, step_callback=_on_step)
        with self._lock:
            self.live_run.update(
                {
                    "run_id": res["run_id"],
                    "status": "ok" if res["ok"] else "error",
                    "receipt": res.get("receipt"),
                    "archive": res.get("archive"),
                    "error_code": res.get("error_code"),
                    "error_message": res.get("error_message"),
                }
            )
            if res["ok"]:
                self.health = "nominal"
            self.cases.log_runtime_event(
                "baseline_run_completed" if res["ok"] else "baseline_run_failed",
                log_label
                or f"Workflow {res['run_id']} ({invoice_id}) completed 6/6 operations cleanly.",
                actor="workers.invoice_worker",
            )
        return res

    def trigger_baseline_run(self, async_mode: bool = True) -> dict[str, Any]:
        if not async_mode:
            return self._run_baseline_sync(step_delay=0.0)
        with self._lock:
            self.recovery_banner = None
            self.live_caption = (
                "Executing baseline accounts-payable workflow through Verge router: authenticate, fetch, settle, memo write/read, and archive."
            )
        t = threading.Thread(target=self._run_baseline_sync, kwargs={"step_delay": 0.24}, daemon=True)
        self._worker_thread = t
        t.start()
        return {"started": True}

    def _run_fault_sync(
        self,
        fault_id: str,
        *,
        step_delay: float = 0.24,
        stage_delay: float = 0.75,
        provider: Optional[str] = None,
    ) -> dict[str, Any]:
        preset = get_fault_preset(fault_id)
        preset.setup(self.router, self.worker)
        preset.inject(self.router, self.worker)

        inv_info = self.portal._state["invoices"].get(preset.invoice_id, {})
        with self._lock:
            self.has_active_input = True
            self._active_fault_id = preset.fault_id
            self.recovery_banner = None
            self.health = "fault_active"
            self.live_run = {
                "run_id": "starting",
                "status": "running",
                "invoice_id": preset.invoice_id,
                "vendor": inv_info.get("vendor", ""),
                "amount": inv_info.get("amount", 0.0),
                "fault_id": preset.fault_id,
                "steps": [],
                "total_latency_ms": 0.0,
                "receipt": None,
                "archive": None,
                "error_code": None,
                "error_message": None,
            }
            tag = " (blind zero-shot validation)" if preset.blind_validation else ""
            self.live_caption = (
                f"Triggered {preset.fault_id}: {preset.name}{tag}. Observing worker failure across the execution rail."
            )
            self.cases.log_runtime_event(
                "fault_injected",
                f"Triggered {preset.fault_id} ({preset.name}): {preset.description}",
                actor="faults.injector",
            )

        def _on_step(step: dict[str, Any]) -> None:
            with self._lock:
                self.live_run["steps"] = [*self.live_run["steps"], step]
                self.live_run["total_latency_ms"] = round(
                    sum(float(s.get("latency_ms") or 0.0) for s in self.live_run["steps"]), 1
                )
            if step_delay > 0:
                time.sleep(step_delay)

        failed_res = preset.execute(self.router, self.worker, step_callback=_on_step)
        with self._lock:
            self.live_run.update(
                {
                    "run_id": failed_res["run_id"],
                    "status": "error" if not failed_res["ok"] else "ok",
                    "error_code": failed_res.get("error_code"),
                    "error_message": failed_res.get("error_message"),
                }
            )
            self.live_caption = (
                f"Fault captured ({failed_res.get('error_code')}). Verge recovery core is executing Detect -> Analyze -> Plan -> Verify."
            )

        def _on_case_update(case: dict[str, Any]) -> None:
            stage = case.get("active_stage")
            captions = {
                "detect": "Stage 01 · Detect: Verge flagged the failed execution trace and retrieved the last healthy baseline.",
                "analyze": "Stage 02 · Analyze: Diffing failed execution trace against baseline to isolate root cause and evidence steps.",
                "plan": "Stage 03 · Plan: Selecting ONE constrained operational action from the typed remediation catalog.",
                "verify": "Stage 04 · Verify: Replaying the complete workflow with the proposed remediation inside an isolated clone.",
                "apply": (
                    "Stage 05 · Apply: Isolated replay PASSED. Ready for operator sign-off before mutating live runtime state."
                    if case.get("status") == "awaiting_approval"
                    else "Stage 05 · Apply: Recovery case escalated for manual review."
                ),
            }
            if stage in captions:
                with self._lock:
                    self.live_caption = captions[stage]

        effective_provider = provider or self.active_provider_override
        case = self.cases.process_failed_run(
            failed_run_id=failed_res["run_id"],
            live_router=self.router,
            live_worker=self.worker,
            workflow_fn=preset.execute,
            assertions_fn=preset.assertions,
            fault_id=preset.fault_id,
            fault_name=preset.name,
            blind_validation=preset.blind_validation,
            provider=effective_provider,
            stage_delay=stage_delay,
            on_update=_on_case_update,
        )
        if case:
            self._case_context[case["id"]] = {
                "invoice_id": preset.invoice_id,
                "label": preset.fault_id,
                "workflow_fn": preset.execute,
            }
            self._record_session_run(
                run_id=failed_res["run_id"],
                invoice_id=preset.invoice_id,
                vendor=self.portal._state["invoices"].get(preset.invoice_id, {}).get("vendor", "Simulated"),
                amount=self.portal._state["invoices"].get(preset.invoice_id, {}).get("amount", 0.0),
                source=preset.fault_id,
                case=case,
            )
        return {
            "failed_run": failed_res,
            "case": RecoveryCaseManager.serialize_case(case) if case else None,
        }

    def _record_session_run(
        self,
        *,
        run_id: str,
        invoice_id: str,
        vendor: str,
        amount: float,
        source: str,
        case: Optional[dict[str, Any]] = None,
        ok: bool = False,
    ) -> None:
        with self._lock:
            entry = {
                "run_id": run_id,
                "invoice_id": invoice_id,
                "vendor": vendor,
                "amount": round(float(amount), 2),
                "source": source,
                "case_id": case["id"] if case else None,
                "status": "ok" if ok else (case["status"] if case else "error"),
                "diagnosed_category": (
                    case["diagnosis"]["category"]
                    if case and case.get("diagnosis")
                    else None
                ),
                "action_type": (
                    case["remediation"]["action_type"]
                    if case and case.get("remediation")
                    else None
                ),
                "isolated_verified": bool(
                    case and (case.get("replay_proof") or {}).get("passed")
                ),
                "live_recovered": bool(ok),
                "time_to_verified_seconds": (
                    case.get("time_to_verified_seconds") if case else 0.0
                ),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            self.session_runs.insert(0, entry)
            self.session_runs = self.session_runs[:30]

    def _run_custom_sync(
        self,
        req: CustomWorkflowRequest,
        *,
        step_delay: float = 0.2,
        stage_delay: float = 0.65,
    ) -> dict[str, Any]:
        """Execute a dynamically parameterized invoice run and invoke recovery automatically on fault."""
        FAULT_PRESETS["F1"].setup(self.router, self.worker)

        inv = self.portal.upsert_invoice(
            invoice_id=req.invoice_id,
            vendor=req.vendor,
            amount=req.amount,
        )
        self.billing.set_spend_cap(self.worker.worker_id, req.spend_cap)
        self.portal.set_required_invoice_field(req.required_invoice_field.strip())
        self.portal.rename_selector("archive_submit", req.portal_submit_selector.strip())
        self.router.config["timeout_ms"] = int(req.router_timeout_ms)
        self.router.config["max_retries"] = 0
        if req.service_latency_ms > 0 and req.service_latency_ms != 28:
            self.portal.set_simulated_latency(
                "archive_invoice", latency_ms=int(req.service_latency_ms), transient_failures=0
            )
        else:
            self.portal.set_simulated_latency("archive_invoice", latency_ms=0)

        if req.revoked_scope and req.revoked_scope in OPERATION_REQUIRED_SCOPE.values():
            self.policy.revoke_scope(self.worker.worker_id, req.revoked_scope)

        self.worker.issue_token(ttl=int(req.credential_ttl))

        with self._lock:
            self.has_active_input = True
            self._active_fault_id = "CUSTOM"
            self.recovery_banner = None
            self.live_run = {
                "run_id": "starting",
                "status": "running",
                "invoice_id": inv["invoice_id"],
                "vendor": inv["vendor"],
                "amount": inv["amount"],
                "fault_id": "CUSTOM",
                "steps": [],
                "total_latency_ms": 0.0,
                "receipt": None,
                "archive": None,
                "error_code": None,
                "error_message": None,
            }
            self.live_caption = (
                f"Executing custom invoice {inv['invoice_id']} (${inv['amount']:,.2f} to {inv['vendor']}) "
                f"against live Verge constraints (cap ${req.spend_cap:,.2f}, timeout {req.router_timeout_ms}ms)..."
            )
            self.cases.log_runtime_event(
                "custom_run_started",
                f"Custom run: {inv['invoice_id']} (${inv['amount']:,.2f}, cap=${req.spend_cap:,.2f}, "
                f"ttl={req.credential_ttl}s, field={req.required_invoice_field}, selector={req.portal_submit_selector}, "
                f"latency={req.service_latency_ms}ms/{req.router_timeout_ms}ms)",
                actor="operator.custom_runner",
            )

        def _on_step(step: dict[str, Any]) -> None:
            with self._lock:
                self.live_run["steps"] = [*self.live_run["steps"], step]
                self.live_run["total_latency_ms"] = round(
                    sum(float(s.get("latency_ms") or 0.0) for s in self.live_run["steps"]), 1
                )
            if step_delay > 0:
                time.sleep(step_delay)

        def _custom_workflow(rt: ToolRouter, wk: InvoiceWorker, step_callback: Any = None) -> dict[str, Any]:
            return wk.execute_invoice_workflow(
                invoice_id=inv["invoice_id"],
                workflow=DEFAULT_WORKFLOW,
                step_callback=step_callback,
            )

        def _custom_assertions(result: dict[str, Any], rt: ToolRouter) -> tuple[bool, list[str]]:
            errors: list[str] = []
            if not result.get("ok"):
                errors.append(f"Workflow failed with {result.get('error_code')}: {result.get('error_message')}")
                return False, errors
            receipt = result.get("receipt")
            if not receipt or not VirtualBilling.verify_receipt(receipt):
                errors.append("Missing or invalid HMAC-signed settlement receipt.")
            if abs(float(receipt.get("amount", 0)) - float(inv["amount"])) > 0.01:
                errors.append("Receipt amount mismatch.")
            archive = result.get("archive")
            if not archive or archive.get("status") != "archived":
                errors.append("Invoice was not archived.")
            return len(errors) == 0, errors

        res = _custom_workflow(self.router, self.worker, step_callback=_on_step)

        with self._lock:
            self.live_run.update(
                {
                    "run_id": res["run_id"],
                    "status": "ok" if res["ok"] else "error",
                    "receipt": res.get("receipt"),
                    "archive": res.get("archive"),
                    "error_code": res.get("error_code"),
                    "error_message": res.get("error_message"),
                }
            )

        if res["ok"]:
            with self._lock:
                self.health = "nominal"
                self.live_caption = (
                    f"Custom invoice {inv['invoice_id']} (${inv['amount']:,.2f}) completed 6/6 operations with zero faults."
                )
            self.cases.log_runtime_event(
                "custom_run_succeeded",
                f"Custom invoice {inv['invoice_id']} (${inv['amount']:,.2f} to {inv['vendor']}) succeeded 6/6 operations.",
                actor="workers.invoice_worker",
            )
            self._record_session_run(
                run_id=res["run_id"],
                invoice_id=inv["invoice_id"],
                vendor=inv["vendor"],
                amount=inv["amount"],
                source="CUSTOM",
                case=None,
                ok=True,
            )
            return {"run": res, "case": None}

        with self._lock:
            self.health = "fault_active"
            self.live_caption = (
                f"Custom run {inv['invoice_id']} hit {res.get('error_code')}. "
                "Verge recovery core is diagnosing and proving a remediation in isolation..."
            )

        def _on_case_update(case: dict[str, Any]) -> None:
            if case.get("active_stage") == "apply":
                with self._lock:
                    self.live_caption = (
                        f"Verge verified remediation ({(case.get('remediation') or {}).get('action_type')}) "
                        f"for {inv['invoice_id']} via isolated replay. Ready for approval."
                        if case.get("status") == "awaiting_approval"
                        else f"Verge escalated {inv['invoice_id']} for manual operator review."
                    )

        req_provider = None if req.provider in (None, "", "auto") else req.provider
        effective_provider = req_provider or self.active_provider_override
        case = self.cases.process_failed_run(
            failed_run_id=res["run_id"],
            live_router=self.router,
            live_worker=self.worker,
            workflow_fn=_custom_workflow,
            assertions_fn=_custom_assertions,
            fault_id="CUSTOM",
            fault_name=f"{inv['invoice_id']} · {inv['vendor']} (${inv['amount']:,.2f})",
            blind_validation=False,
            provider=effective_provider,
            stage_delay=stage_delay,
            on_update=_on_case_update,
        )
        if case:
            self._case_context[case["id"]] = {
                "invoice_id": inv["invoice_id"],
                "vendor": inv["vendor"],
                "amount": inv["amount"],
                "label": f"CUSTOM ({inv['invoice_id']})",
                "workflow_fn": _custom_workflow,
            }
            self._record_session_run(
                run_id=res["run_id"],
                invoice_id=inv["invoice_id"],
                vendor=inv["vendor"],
                amount=inv["amount"],
                source="CUSTOM",
                case=case,
                ok=False,
            )

        return {
            "run": res,
            "case": RecoveryCaseManager.serialize_case(case) if case else None,
        }

    def trigger_custom_run(self, req: CustomWorkflowRequest, *, async_mode: bool = True) -> dict[str, Any]:
        if not async_mode:
            return self._run_custom_sync(req, step_delay=0.0, stage_delay=0.0)
        t = threading.Thread(
            target=self._run_custom_sync,
            kwargs={"req": req, "step_delay": 0.2, "stage_delay": 0.65},
            daemon=True,
        )
        self._worker_thread = t
        t.start()
        return {"started": True, "invoice_id": req.invoice_id}

    def set_provider(self, provider: str) -> dict[str, Any]:
        p = provider.lower().strip()
        if p == "auto":
            self.active_provider_override = None
            return {"provider": resolve_provider()}
        if p not in ("gemini", "cached", "rules"):
            raise ValueError(f"Unsupported provider '{provider}'. Choose auto, gemini, cached, or rules.")
        if p == "gemini" and not os.environ.get("GEMINI_API_KEY"):
            raise ValueError("GEMINI_API_KEY is not configured in the server environment.")
        self.active_provider_override = p
        return {"provider": p}

    def run_benchmarks_live(self, req: BenchmarkRunRequest, *, async_mode: bool = True) -> dict[str, Any]:
        req_provider = None if req.provider in (None, "", "auto") else req.provider.lower().strip()
        if req_provider == "gemini" and not os.environ.get("GEMINI_API_KEY"):
            raise ValueError("GEMINI_API_KEY is not configured in the server environment.")
        if req_provider not in (None, "gemini", "cached", "rules"):
            raise ValueError(f"Unsupported provider '{req_provider}'. Choose auto, gemini, cached, or rules.")

        effective_provider = req_provider or self.active_provider_override

        def _exec() -> dict[str, Any]:
            with self._lock:
                self.benchmark_status = {
                    "running": True,
                    "message": f"Running {req.runs_per_fault * 6} live benchmark trials ({effective_provider or resolve_provider()})...",
                    "last_error": None,
                }
            try:
                report = run_benchmarks(
                    runs_per_fault=req.runs_per_fault,
                    provider=effective_provider,
                    warm_cache=False,
                    output_path=BENCHMARK_REPORT_PATH,
                )
                with self._lock:
                    self.benchmark_status = {
                        "running": False,
                        "message": (
                            f"Completed {report['summary']['total_runs']} benchmark runs "
                            f"({report['summary']['recovery_rate_pct']:.1f}% verified in "
                            f"{report['summary']['avg_time_to_verified_seconds']:.2f}s avg)."
                        ),
                        "last_error": None,
                    }
                    self.cases.log_runtime_event(
                        "benchmarks_completed",
                        self.benchmark_status["message"],
                        actor="benchmarks.runner",
                    )
                return report
            except Exception as exc:
                with self._lock:
                    self.benchmark_status = {
                        "running": False,
                        "message": "Benchmark run failed",
                        "last_error": str(exc),
                    }
                raise

        if not async_mode:
            return _exec()

        t = threading.Thread(target=_exec, daemon=True)
        t.start()
        return {"started": True, "runs_per_fault": req.runs_per_fault}

    def trigger_fault(
        self,
        fault_id: str,
        *,
        async_mode: bool = True,
        step_delay: float = 0.24,
        stage_delay: float = 0.75,
    ) -> dict[str, Any]:
        get_fault_preset(fault_id)
        if not async_mode:
            return self._run_fault_sync(fault_id, step_delay=0.0, stage_delay=0.0)
        t = threading.Thread(
            target=self._run_fault_sync,
            kwargs={
                "fault_id": fault_id,
                "step_delay": step_delay,
                "stage_delay": stage_delay,
            },
            daemon=True,
        )
        self._worker_thread = t
        t.start()
        return {"started": True, "fault_id": fault_id.upper()}

    def approve_case(
        self,
        case_id: str,
        *,
        approver: str = "operator",
        step_delay: float = 0.18,
    ) -> dict[str, Any]:
        case = self.cases.get_case(case_id)
        if not case:
            raise KeyError(f"Recovery case '{case_id}' not found.")

        ctx = self._case_context.get(case_id)
        if ctx is not None:
            invoice_id = ctx["invoice_id"]
            label = ctx["label"]
            base_workflow_fn = ctx["workflow_fn"]
        else:
            fault_id = case.get("fault_id") or self._active_fault_id or "F1"
            preset = get_fault_preset(fault_id)
            invoice_id = preset.invoice_id
            label = preset.fault_id
            base_workflow_fn = preset.execute

        with self._lock:
            self.health = "recovering"
            inv_info = self.portal._state["invoices"].get(invoice_id, {})
            self.live_run = {
                "run_id": "recovering",
                "status": "running",
                "invoice_id": invoice_id,
                "vendor": inv_info.get("vendor", ""),
                "amount": inv_info.get("amount", 0.0),
                "fault_id": case.get("fault_id"),
                "steps": [],
                "total_latency_ms": 0.0,
                "receipt": None,
                "archive": None,
                "error_code": None,
                "error_message": None,
            }
            self.live_caption = (
                f"Remediation approved ({case['remediation']['action_type']}). Applying to live Verge runtime and re-running {invoice_id}..."
            )

        def _on_step(step: dict[str, Any]) -> None:
            with self._lock:
                self.live_run["steps"] = [*self.live_run["steps"], step]
                self.live_run["total_latency_ms"] = round(
                    sum(float(s.get("latency_ms") or 0.0) for s in self.live_run["steps"]), 1
                )
            if step_delay > 0:
                time.sleep(step_delay)

        def _recovery_workflow(rt: ToolRouter, wk: InvoiceWorker) -> dict[str, Any]:
            rt.billing.reset_spent(wk.worker_id)
            return base_workflow_fn(rt, wk, step_callback=_on_step)

        out = self.cases.approve_case(
            case_id=case_id,
            live_router=self.router,
            live_worker=self.worker,
            workflow_fn=_recovery_workflow,
            approver=approver,
        )
        rec = out["recovery"]
        ser_case = out["case"]
        secs = ser_case.get("time_to_recover_seconds") or 0.0

        with self._lock:
            self.live_run.update(
                {
                    "run_id": rec["run_id"],
                    "status": "ok" if rec["ok"] else "error",
                    "receipt": rec.get("receipt"),
                    "archive": rec.get("archive"),
                    "error_code": rec.get("error_code"),
                    "error_message": rec.get("error_message"),
                }
            )
            self.health = "nominal" if rec["ok"] else "fault_active"
            for entry in self.session_runs:
                if entry.get("case_id") == case_id:
                    entry["status"] = ser_case["status"]
                    entry["live_recovered"] = bool(rec["ok"])
                    break
            if rec["ok"]:
                self.recovery_banner = {
                    "message": f"Recovered in {secs:.1f}s via isolated replay",
                    "detail": (
                        f"{label} resolved via {ser_case['remediation']['action_type']} "
                        f"— live run {rec['run_id']} completed 6/6 operations."
                    ),
                    "case_id": case_id,
                    "seconds": secs,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
                self.live_caption = (
                    f"Recovered in {secs:.1f}s via isolated replay before mutating live state. Runtime is nominal."
                )
        return out

    def reject_case(self, case_id: str, reason: str = "Rejected by operator") -> dict[str, Any]:
        out = self.cases.reject_case(case_id=case_id, reason=reason)
        with self._lock:
            self.live_caption = f"Proposed remediation for {case_id} was rejected by the operator. Live runtime left unchanged."
        return out

    def start_walkthrough(self) -> dict[str, Any]:
        with self._lock:
            if self.tour_state["running"]:
                return {"started": False, "message": "Walkthrough already running"}
            self._tour_cancel.clear()
            self.tour_state = {
                "running": True,
                "phase": "baseline_run",
                "step_label": "1/4 · Baseline healthy run",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "ui_hint_tab": "control",
            }

        t = threading.Thread(target=self._run_walkthrough_script, daemon=True)
        self._tour_thread = t
        t.start()
        return {"started": True}

    def stop_walkthrough(self) -> dict[str, Any]:
        self._tour_cancel.set()
        with self._lock:
            self.tour_state["running"] = False
            self.tour_state["phase"] = "stopped"
            self.tour_state["step_label"] = "Walkthrough stopped"
        return {"stopped": True}

    def _sleep_cancelable(self, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._tour_cancel.is_set():
                return True
            time.sleep(0.15)
        return self._tour_cancel.is_set()

    def _run_walkthrough_script(self) -> None:
        """Guided end-to-end sequence: baseline -> F1 recovery -> F5 blind recovery -> benchmarks."""
        try:
            with self._lock:
                self.tour_state.update(
                    {"phase": "baseline_run", "step_label": "1/4 · Baseline healthy run", "ui_hint_tab": "control"}
                )
                self.recovery_banner = None
                self.live_caption = (
                    "Walkthrough 1/4: Running a healthy invoice settlement across all six governed Verge operations."
                )
            self._run_baseline_sync(step_delay=0.35)
            if self._sleep_cancelable(2.5):
                return

            with self._lock:
                self.tour_state.update(
                    {"phase": "fault_f1", "step_label": "2/4 · F1 Expired credential recovery", "ui_hint_tab": "control"}
                )
            f1_out = self._run_fault_sync("F1", step_delay=0.35, stage_delay=1.1)
            if self._sleep_cancelable(3.0):
                return
            c1 = f1_out.get("case")
            if c1 and c1.get("status") == "awaiting_approval":
                with self._lock:
                    self.live_caption = "Approving verified low-risk remediation (rotate_credential) after operator review window..."
                self.approve_case(c1["id"], approver="walkthrough-operator", step_delay=0.28)
            if self._sleep_cancelable(3.5):
                return

            with self._lock:
                self.tour_state.update(
                    {"phase": "fault_f5", "step_label": "3/4 · F5 Blind DOM selector drift recovery", "ui_hint_tab": "control"}
                )
            f5_out = self._run_fault_sync("F5", step_delay=0.35, stage_delay=1.1)
            if self._sleep_cancelable(3.0):
                return
            c5 = f5_out.get("case")
            if c5 and c5.get("status") == "awaiting_approval":
                with self._lock:
                    self.live_caption = "Blind validation preset F5 proven in isolation. Approving remap_selector and re-running live..."
                self.approve_case(c5["id"], approver="walkthrough-operator", step_delay=0.28)
            if self._sleep_cancelable(3.5):
                return

            with self._lock:
                self.tour_state.update(
                    {"phase": "benchmarks", "step_label": "4/4 · Live benchmark breakdown", "ui_hint_tab": "benchmarks"}
                )
                self.live_caption = (
                    "Walkthrough 4/4: Inspecting measured benchmark accuracy across core presets (F1–F4) and blind generalization presets (F5–F6)."
                )
            self._sleep_cancelable(4.0)
        finally:
            with self._lock:
                self.tour_state["running"] = False
                self.tour_state["phase"] = "completed"
                self.tour_state["step_label"] = "Walkthrough complete"

    def reset(self) -> dict[str, Any]:
        self._tour_cancel.set()
        with self._lock:
            self._init_fresh_state(seed_healthy=False)
        return {"reset": True}

    def get_benchmarks(self) -> dict[str, Any]:
        if BENCHMARK_REPORT_PATH.exists():
            try:
                return json.loads(BENCHMARK_REPORT_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "available": False,
            "message": "No benchmark report yet. Click Run live benchmarks or execute 'make benchmark'.",
            "summary": {},
            "core_summary": {},
            "blind_summary": {},
            "faults": [],
        }

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            latest_raw = self.cases.get_latest_case()
            active_case = None
            if latest_raw is not None:
                active_case = RecoveryCaseManager.serialize_case(latest_raw)
                if latest_raw["status"] in ("detected", "analyzed", "planned", "awaiting_approval"):
                    active_case["live_elapsed_seconds"] = round(
                        time.perf_counter() - latest_raw["started_monotonic"], 1
                    )
                else:
                    active_case["live_elapsed_seconds"] = (
                        latest_raw.get("time_to_recover_seconds")
                        or latest_raw.get("time_to_verified_seconds")
                        or 0.0
                    )

            account = self.billing.get_account(self.worker.worker_id)
            worker_pol = self.policy.get_worker_policy(self.worker.worker_id)

            return {
                "server_time": datetime.now(timezone.utc).isoformat(),
                "llm_provider": self.active_provider_override or resolve_provider(),
                "available_keys": {
                    "gemini": bool(os.environ.get("GEMINI_API_KEY")),
                },
                "health": self.health,
                "live_run": self.live_run,
                "active_case": active_case,
                "cases": [
                    RecoveryCaseManager.serialize_case(c)
                    for c in self.cases.list_cases(limit=12)
                ],
                "session_runs": self.session_runs,
                "benchmark_status": self.benchmark_status,
                "activity_log": self.cases.get_activity_log(limit=40),
                "recovery_banner": self.recovery_banner,
                "live_caption": self.live_caption,
                "tour": self.tour_state,
                "fault_presets": list_fault_presets(),
                "runtime_snapshot": {
                    "configured": self.has_active_input,
                    "worker_id": self.worker.worker_id,
                    "account": account,
                    "allowed_scopes": worker_pol.get("allowed_scopes", []),
                    "timeout_ms": self.router.config.get("timeout_ms", 800),
                    "max_retries": self.router.config.get("max_retries", 0),
                    "selector_map": self.router.get_selector_map(),
                    "field_mappings": self.router.config.get("field_mappings", {}),
                },
                "benchmarks": self.get_benchmarks(),
            }


controller = VergeController()
app = FastAPI(title="Verge", version="1.0.0")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
def serve_dashboard():
    if STATIC_INDEX.exists():
        return FileResponse(STATIC_INDEX, media_type="text/html")
    return HTMLResponse("<h1>Verge control room not found</h1>", status_code=404)


@app.get("/api/health")
def api_health():
    return {"ok": True, "health": controller.health}


@app.get("/api/state")
def api_state():
    return JSONResponse(controller.get_state())


@app.get("/api/metrics")
def api_metrics():
    return JSONResponse(controller.get_benchmarks())


@app.post("/api/run-baseline")
def api_run_baseline(sync: bool = False):
    return JSONResponse(controller.trigger_baseline_run(async_mode=not sync))


@app.post("/api/run-custom")
def api_run_custom(req: CustomWorkflowRequest, sync: bool = False):
    try:
        out = controller.trigger_custom_run(req, async_mode=not sync)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/invoices/extract")
def api_extract_invoice(req: InvoiceExtractRequest):
    try:
        out = extract_invoice_document(
            filename=req.filename,
            mime_type=req.mime_type,
            content_base64=req.content_base64,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/benchmarks/run")
def api_benchmarks_run(req: BenchmarkRunRequest, sync: bool = False):
    try:
        out = controller.run_benchmarks_live(req, async_mode=not sync)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/provider")
def api_set_provider(req: ProviderUpdateRequest):
    try:
        out = controller.set_provider(req.provider)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/faults/{fault_id}")
def api_fault(fault_id: str, sync: bool = False):
    try:
        out = controller.trigger_fault(fault_id, async_mode=not sync)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/cases/{case_id}/approve")
def api_approve(case_id: str, sync_fast: bool = False):
    try:
        out = controller.approve_case(
            case_id,
            approver="operator",
            step_delay=0.0 if sync_fast else 0.18,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/cases/{case_id}/reject")
def api_reject(case_id: str):
    try:
        out = controller.reject_case(case_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse(out)


@app.post("/api/tour/start")
def api_tour_start():
    return JSONResponse(controller.start_walkthrough())


@app.post("/api/tour/stop")
def api_tour_stop():
    return JSONResponse(controller.stop_walkthrough())


@app.post("/api/reset")
def api_reset():
    return JSONResponse(controller.reset())
