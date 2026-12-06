"""Autonomous accounts-payable worker operating exclusively through Verge ToolRouter."""

from __future__ import annotations

import uuid
from typing import Any, Callable, Optional

from runtime.router import ToolRouter
from runtime.tokens import issue_credential


DEFAULT_WORKFLOW = "ap_invoice_settlement"
DEFAULT_WORKER_ID = "worker-ap-01"
DEFAULT_PRINCIPAL = "accounts-payable"


class InvoiceWorker:
    """Executes authenticate -> fetch_invoice -> settle_invoice -> write_memo -> read_memo -> archive_invoice."""

    def __init__(
        self,
        router: ToolRouter,
        *,
        worker_id: str = DEFAULT_WORKER_ID,
        principal: str = DEFAULT_PRINCIPAL,
    ) -> None:
        self.router = router
        self.worker_id = worker_id
        self.principal = principal
        self._current_token: Optional[str] = None

    def issue_token(self, ttl: Optional[int] = None, scopes: Optional[list[str]] = None) -> str:
        policy = self.router.policy.get_worker_policy(self.worker_id)
        effective_scopes = (
            list(scopes)
            if scopes is not None
            else list(policy.get("allowed_scopes", []))
        )
        effective_ttl = (
            int(ttl)
            if ttl is not None
            else int(self.router.config.get("credential_ttl", 300))
        )
        self._current_token = issue_credential(
            worker_id=self.worker_id,
            principal=self.principal,
            scopes=effective_scopes,
            ttl=effective_ttl,
        )
        return self._current_token

    def set_token(self, token: str) -> None:
        self._current_token = token

    def execute_invoice_workflow(
        self,
        *,
        invoice_id: str = "INV-4102",
        workflow: str = DEFAULT_WORKFLOW,
        run_id: Optional[str] = None,
        credential: Optional[str] = None,
        step_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        """Execute the 6-step invoice settlement workflow through Verge ToolRouter."""
        rid = run_id or f"run-{uuid.uuid4().hex[:8]}"
        active_token = credential if credential is not None else (self._current_token or self.issue_token())
        selectors = self.router.get_selector_map()
        steps: list[dict[str, Any]] = []

        def _invoke(step_index: int, operation: str, params: dict[str, Any]) -> dict[str, Any]:
            res = self.router.invoke(
                run_id=rid,
                workflow=workflow,
                step_index=step_index,
                credential=active_token,
                operation=operation,
                params=params,
                worker_id_hint=self.worker_id,
            )
            step_record = {
                "step_index": step_index,
                "operation": operation,
                "params": params,
                "ok": res["ok"],
                "latency_ms": res.get("latency_ms", 0.0),
                "error_code": res.get("error_code"),
                "error_message": res.get("error_message"),
                "data": res.get("data"),
            }
            steps.append(step_record)
            if step_callback is not None:
                step_callback(step_record)
            return res

        # Step 1: Authenticate with simulated vendor portal
        r1 = _invoke(1, "authenticate", {"auth_selector": selectors.get("auth_button", "#btn-signin")})
        if not r1["ok"]:
            return self._fail_result(rid, workflow, steps, r1)

        # Step 2: Fetch invoice record
        r2 = _invoke(2, "fetch_invoice", {"invoice_id": invoice_id})
        if not r2["ok"]:
            return self._fail_result(rid, workflow, steps, r2)
        invoice = r2["data"]

        # Step 3: Settle invoice via virtual billing engine
        r3 = _invoke(
            3,
            "settle_invoice",
            {
                "invoice_id": invoice_id,
                "amount": invoice["amount"],
                "vendor": invoice.get("vendor", "Simulated Vendor"),
            },
        )
        if not r3["ok"]:
            return self._fail_result(rid, workflow, steps, r3)
        receipt = r3["data"]

        # Step 4: Write settlement memo to portal & scoped state store
        memo_id = f"memo-{invoice_id}"
        memo_content = (
            f"Settled {invoice_id} (${invoice['amount']:.2f}) to {invoice.get('vendor')} "
            f"via receipt {receipt['receipt_id']}."
        )
        r4 = _invoke(4, "write_memo", {"memo_id": memo_id, "content": memo_content})
        if not r4["ok"]:
            return self._fail_result(rid, workflow, steps, r4)

        # Step 5: Read memo back from scoped store before archival
        r5 = _invoke(5, "read_memo", {"memo_id": memo_id})
        if not r5["ok"]:
            return self._fail_result(rid, workflow, steps, r5)

        # Step 6: Archive invoice using portal submit selector
        r6 = _invoke(
            6,
            "archive_invoice",
            {
                "invoice_id": invoice_id,
                "receipt_id": receipt["receipt_id"],
                "memo_ref": memo_id,
                "submit_selector": selectors.get("archive_submit", "#btn-archive-submit"),
            },
        )
        if not r6["ok"]:
            return self._fail_result(rid, workflow, steps, r6)

        return {
            "ok": True,
            "run_id": rid,
            "workflow": workflow,
            "worker_id": self.worker_id,
            "invoice_id": invoice_id,
            "steps": steps,
            "receipt": receipt,
            "archive": r6["data"],
            "error_code": None,
            "error_message": None,
        }

    def _fail_result(
        self,
        run_id: str,
        workflow: str,
        steps: list[dict[str, Any]],
        res: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "run_id": run_id,
            "workflow": workflow,
            "worker_id": self.worker_id,
            "steps": steps,
            "receipt": None,
            "archive": None,
            "error_code": res.get("error_code"),
            "error_message": res.get("error_message"),
            "details": res.get("details", {}),
        }
