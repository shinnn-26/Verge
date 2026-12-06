"""Structured Verge ToolRouter enforcing credentials, policy, payloads, retries, and telemetry."""

from __future__ import annotations

import copy
import time
from typing import Any, Optional

from .billing import CapExceeded, VirtualBilling
from .ledger import ExecutionLedger
from .policy import ApprovalRequired, PermissionDenied, PolicyEngine
from .portal import (
    DEFAULT_SELECTOR_MAP,
    PayloadMismatchError,
    SelectorNotFound,
    UpstreamTimeout,
    VendorPortal,
)
from .store import ScopedStore
from .tokens import CredentialExpired, InvalidCredential, verify_credential


OPERATION_SCHEMAS: dict[str, dict[str, Any]] = {
    "authenticate": {
        "type": "object",
        "required": ["auth_selector"],
        "properties": {"auth_selector": {"type": "string"}},
    },
    "fetch_invoice": {
        "type": "object",
        "required": ["invoice_id"],
        "properties": {"invoice_id": {"type": "string"}},
    },
    "settle_invoice": {
        "type": "object",
        "required": ["invoice_id", "amount"],
        "properties": {
            "invoice_id": {"type": "string"},
            "amount": {"type": "number"},
            "vendor": {"type": "string"},
        },
    },
    "write_memo": {
        "type": "object",
        "required": ["memo_id", "content"],
        "properties": {
            "memo_id": {"type": "string"},
            "content": {"type": "string"},
        },
    },
    "read_memo": {
        "type": "object",
        "required": ["memo_id"],
        "properties": {"memo_id": {"type": "string"}},
    },
    "archive_invoice": {
        "type": "object",
        "required": ["invoice_id", "receipt_id", "submit_selector"],
        "properties": {
            "invoice_id": {"type": "string"},
            "receipt_id": {"type": "string"},
            "memo_ref": {"type": "string"},
            "submit_selector": {"type": "string"},
        },
    },
}


class ToolRouter:
    """Single governed execution boundary for all Verge worker operations."""

    def __init__(
        self,
        *,
        ledger: ExecutionLedger,
        policy: PolicyEngine,
        portal: VendorPortal,
        billing: VirtualBilling,
        store: ScopedStore,
        config: Optional[dict[str, Any]] = None,
    ) -> None:
        self.ledger = ledger
        self.policy = policy
        self.portal = portal
        self.billing = billing
        self.store = store
        self.config: dict[str, Any] = copy.deepcopy(config) if config is not None else {
            "selector_map": copy.deepcopy(DEFAULT_SELECTOR_MAP),
            "field_mappings": {},
            "timeout_ms": 800,
            "max_retries": 0,
            "credential_ttl": 300,
        }

    def get_selector_map(self) -> dict[str, str]:
        return copy.deepcopy(self.config.get("selector_map", DEFAULT_SELECTOR_MAP))

    def _apply_field_mapping(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        mapped = dict(params)
        op_map = self.config.get("field_mappings", {}).get(operation, {})
        global_map = self.config.get("field_mappings", {}).get("*", {})
        combined = {**global_map, **op_map}
        for src_key, dst_key in combined.items():
            if src_key in mapped and dst_key not in mapped:
                mapped[dst_key] = mapped.pop(src_key)
        return mapped

    def invoke(
        self,
        *,
        run_id: str,
        workflow: str,
        step_index: int,
        credential: str,
        operation: str,
        params: Optional[dict[str, Any]] = None,
        worker_id_hint: str = "worker-ap-01",
    ) -> dict[str, Any]:
        """Verify credential, enforce policy, invoke operation, and record structured telemetry."""
        raw_params = dict(params or {})
        t0 = time.perf_counter()

        # 1. Verify signed JWT credential
        try:
            claims = verify_credential(credential)
            worker_id = claims["worker_id"]
            principal = claims.get("principal", "unknown")
            token_scopes = claims.get("scopes", [])
        except (CredentialExpired, InvalidCredential) as exc:
            elapsed = (time.perf_counter() - t0) * 1000.0 + 4.0
            self.ledger.record(
                run_id=run_id,
                workflow=workflow,
                worker_id=worker_id_hint,
                subsystem="credentials",
                operation=operation,
                params=raw_params,
                outcome="error",
                error_code=exc.error_code,
                error_message=str(exc),
                latency_ms=elapsed,
                step_index=step_index,
            )
            return {
                "ok": False,
                "error_code": exc.error_code,
                "error_message": str(exc),
                "latency_ms": round(elapsed, 2),
            }

        # 2. Enforce policy permissions
        try:
            decision = self.policy.enforce(worker_id, operation, token_scopes=token_scopes)
            if decision == "needs_approval":
                raise ApprovalRequired(f"Operation '{operation}' requires explicit approval.")
        except (PermissionDenied, ApprovalRequired) as exc:
            elapsed = (time.perf_counter() - t0) * 1000.0 + 5.0
            self.ledger.record(
                run_id=run_id,
                workflow=workflow,
                worker_id=worker_id,
                subsystem="policy",
                operation=operation,
                params=raw_params,
                outcome="error",
                error_code=exc.error_code,
                error_message=str(exc),
                latency_ms=elapsed,
                step_index=step_index,
            )
            return {
                "ok": False,
                "error_code": exc.error_code,
                "error_message": str(exc),
                "latency_ms": round(elapsed, 2),
                "details": {"missing_scope": getattr(exc, "missing_scope", None)},
            }

        if operation not in OPERATION_SCHEMAS:
            elapsed = (time.perf_counter() - t0) * 1000.0
            msg = f"Unknown operation '{operation}'."
            self.ledger.record(
                run_id=run_id,
                workflow=workflow,
                worker_id=worker_id,
                subsystem="router",
                operation=operation,
                params=raw_params,
                outcome="error",
                error_code="unknown_operation",
                error_message=msg,
                latency_ms=elapsed,
                step_index=step_index,
            )
            return {
                "ok": False,
                "error_code": "unknown_operation",
                "error_message": msg,
                "latency_ms": round(elapsed, 2),
            }

        # 3. Execute with configured timeout and retry policy
        mapped_params = self._apply_field_mapping(operation, raw_params)
        timeout_ms = int(self.config.get("timeout_ms", 800))
        max_retries = int(self.config.get("max_retries", 0))
        attempts = max(1, max_retries + 1)

        last_exc: Optional[Exception] = None
        for attempt in range(attempts):
            try:
                data, sim_latency_ms = self._dispatch(
                    operation=operation,
                    params=mapped_params,
                    worker_id=worker_id,
                    principal=principal,
                    workflow=workflow,
                    timeout_ms=timeout_ms,
                )
                self.ledger.record(
                    run_id=run_id,
                    workflow=workflow,
                    worker_id=worker_id,
                    subsystem=self._subsystem_for(operation),
                    operation=operation,
                    params=mapped_params,
                    outcome="ok",
                    latency_ms=sim_latency_ms,
                    step_index=step_index,
                )
                return {"ok": True, "data": data, "latency_ms": sim_latency_ms}
            except UpstreamTimeout as exc:
                last_exc = exc
                self.ledger.record(
                    run_id=run_id,
                    workflow=workflow,
                    worker_id=worker_id,
                    subsystem="portal",
                    operation=operation,
                    params={**mapped_params, "_attempt": attempt + 1, "_timeout_ms": timeout_ms},
                    outcome="error",
                    error_code=exc.error_code,
                    error_message=str(exc),
                    latency_ms=float(exc.observed_latency_ms),
                    step_index=step_index,
                )
                if attempt + 1 < attempts:
                    continue
                return {
                    "ok": False,
                    "error_code": exc.error_code,
                    "error_message": str(exc),
                    "latency_ms": float(exc.observed_latency_ms),
                    "details": {
                        "timeout_ms": exc.timeout_ms,
                        "observed_latency_ms": exc.observed_latency_ms,
                    },
                }
            except (PayloadMismatchError, SelectorNotFound, CapExceeded) as exc:
                elapsed = (time.perf_counter() - t0) * 1000.0 + 18.0
                details: dict[str, Any] = {}
                if isinstance(exc, PayloadMismatchError):
                    details = {
                        "operation": exc.operation,
                        "expected_field": exc.expected_field,
                        "received_fields": exc.received_fields,
                    }
                elif isinstance(exc, SelectorNotFound):
                    details = {
                        "element_name": exc.element_name,
                        "attempted_selector": exc.attempted_selector,
                        "expected_selector": exc.expected_selector,
                    }
                elif isinstance(exc, CapExceeded):
                    details = {
                        "requested_amount": exc.requested_amount,
                        "spent": exc.spent,
                        "spend_cap": exc.spend_cap,
                    }

                self.ledger.record(
                    run_id=run_id,
                    workflow=workflow,
                    worker_id=worker_id,
                    subsystem=self._subsystem_for(operation),
                    operation=operation,
                    params=mapped_params,
                    outcome="error",
                    error_code=exc.error_code,
                    error_message=str(exc),
                    latency_ms=elapsed,
                    step_index=step_index,
                )
                return {
                    "ok": False,
                    "error_code": exc.error_code,
                    "error_message": str(exc),
                    "latency_ms": round(elapsed, 2),
                    "details": details,
                }
            except Exception as exc:
                elapsed = (time.perf_counter() - t0) * 1000.0 + 10.0
                self.ledger.record(
                    run_id=run_id,
                    workflow=workflow,
                    worker_id=worker_id,
                    subsystem=self._subsystem_for(operation),
                    operation=operation,
                    params=mapped_params,
                    outcome="error",
                    error_code="unknown_error",
                    error_message=str(exc),
                    latency_ms=elapsed,
                    step_index=step_index,
                )
                return {
                    "ok": False,
                    "error_code": "unknown_error",
                    "error_message": str(exc),
                    "latency_ms": round(elapsed, 2),
                }

        return {
            "ok": False,
            "error_code": getattr(last_exc, "error_code", "unknown_error"),
            "error_message": str(last_exc),
        }

    def _subsystem_for(self, operation: str) -> str:
        if operation == "settle_invoice":
            return "billing"
        if operation in ("write_memo", "read_memo"):
            return "store"
        return "portal"

    def _dispatch(
        self,
        *,
        operation: str,
        params: dict[str, Any],
        worker_id: str,
        principal: str,
        workflow: str,
        timeout_ms: int,
    ) -> tuple[dict[str, Any], float]:
        if operation == "authenticate":
            return self.portal.authenticate(
                worker_id=worker_id,
                principal=principal,
                auth_selector=params.get("auth_selector", ""),
                timeout_ms=timeout_ms,
            )
        if operation == "fetch_invoice":
            return self.portal.fetch_invoice(params, timeout_ms=timeout_ms)
        if operation == "settle_invoice":
            receipt = self.billing.settle(
                worker_id=worker_id,
                invoice_id=params["invoice_id"],
                amount=float(params["amount"]),
                vendor=params.get("vendor", "Simulated Vendor"),
            )
            return receipt, 34.0
        if operation == "write_memo":
            memo_id = params["memo_id"]
            content = params["content"]
            memo, lat = self.portal.write_memo(memo_id, content, timeout_ms=timeout_ms)
            self.store.put(worker_id, workflow, memo_id, {"content": content, "memo_id": memo_id})
            return memo, lat
        if operation == "read_memo":
            memo_id = params["memo_id"]
            store_val = self.store.get(worker_id, workflow, memo_id)
            svc_val, lat = self.portal.read_memo(memo_id, timeout_ms=timeout_ms)
            return {"store": store_val, "portal": svc_val, "found": bool(store_val or svc_val.get("found"))}, lat
        if operation == "archive_invoice":
            return self.portal.archive_invoice(params, timeout_ms=timeout_ms)
        raise ValueError(f"Unsupported operation: {operation}")

    def snapshot_config(self) -> dict[str, Any]:
        return copy.deepcopy(self.config)
