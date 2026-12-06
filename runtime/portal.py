"""Simulated vendor invoice portal, memos service, and selector configuration."""

from __future__ import annotations

import copy
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional


DEFAULT_SELECTOR_MAP: dict[str, str] = {
    "auth_button": "#btn-signin",
    "invoice_row": ".invoice-row",
    "archive_submit": "#btn-archive-submit",
}

DEFAULT_INVOICES: dict[str, dict[str, Any]] = {
    "INV-4102": {
        "invoice_id": "INV-4102",
        "vendor": "Northstar Compute Labs",
        "amount": 420.00,
        "currency": "USD",
        "due_date": "2026-12-15",
        "status": "unpaid",
        "line_items": [
            {"description": "Compute Cluster Capacity", "amount": 360.00},
            {"description": "Object Storage & Transfer", "amount": 60.00},
        ],
    },
    "INV-4188": {
        "invoice_id": "INV-4188",
        "vendor": "Helios Data Warehouse",
        "amount": 1350.00,
        "currency": "USD",
        "due_date": "2026-12-20",
        "status": "unpaid",
        "line_items": [
            {"description": "Annual Analytics Seat Allocation", "amount": 1350.00},
        ],
    },
}


class SelectorNotFound(Exception):
    """Raised when a worker references a stale selector not present in the portal DOM."""

    error_code = "selector_drift"

    def __init__(
        self,
        message: str,
        *,
        element_name: str,
        attempted_selector: str,
        expected_selector: str,
    ) -> None:
        super().__init__(message)
        self.element_name = element_name
        self.attempted_selector = attempted_selector
        self.expected_selector = expected_selector


class UpstreamTimeout(Exception):
    """Raised when a simulated upstream endpoint exceeds the router timeout."""

    error_code = "upstream_timeout"

    def __init__(
        self,
        message: str,
        *,
        service: str,
        timeout_ms: int,
        observed_latency_ms: int,
    ) -> None:
        super().__init__(message)
        self.service = service
        self.timeout_ms = timeout_ms
        self.observed_latency_ms = observed_latency_ms


class PayloadMismatchError(Exception):
    """Raised when an upstream endpoint expects a renamed payload field."""

    error_code = "payload_drift"

    def __init__(
        self,
        message: str,
        *,
        operation: str,
        expected_field: str,
        received_fields: list[str],
    ) -> None:
        super().__init__(message)
        self.operation = operation
        self.expected_field = expected_field
        self.received_fields = received_fields


class VendorPortal:
    """Simulated external vendor portal + memo service with configurable drift/faults."""

    def __init__(self, state: Optional[dict[str, Any]] = None) -> None:
        if state is not None:
            self._state = copy.deepcopy(state)
        else:
            self._state = {
                "invoices": copy.deepcopy(DEFAULT_INVOICES),
                "portal_selectors": copy.deepcopy(DEFAULT_SELECTOR_MAP),
                "sessions": {},
                "archived_invoices": {},
                "memos": {},
                "required_invoice_field": "invoice_id",
                "simulated_latency_ms": {},
                "transient_failures_remaining": {},
            }

    @property
    def portal_selectors(self) -> dict[str, str]:
        return self._state["portal_selectors"]

    def _simulate_latency(self, operation: str, timeout_ms: int) -> float:
        configured_ms = int(self._state.get("simulated_latency_ms", {}).get(operation, 0))
        if configured_ms <= 0:
            time.sleep(0.012)
            return 28.0

        time.sleep(min(0.06, configured_ms / 20000.0))

        transient = self._state.get("transient_failures_remaining", {})
        if transient.get(operation, 0) > 0:
            transient[operation] -= 1
            raise UpstreamTimeout(
                f"Upstream vendor portal timed out on '{operation}' after {timeout_ms}ms "
                f"(observed {configured_ms}ms).",
                service="vendor_portal",
                timeout_ms=timeout_ms,
                observed_latency_ms=configured_ms,
            )

        if configured_ms > timeout_ms:
            raise UpstreamTimeout(
                f"Upstream vendor portal timed out on '{operation}': exceeded configured "
                f"timeout_ms={timeout_ms}ms (service latency {configured_ms}ms).",
                service="vendor_portal",
                timeout_ms=timeout_ms,
                observed_latency_ms=configured_ms,
            )
        return float(configured_ms)

    def _check_selector(self, element_name: str, selector: Optional[str]) -> None:
        expected = self._state["portal_selectors"].get(element_name)
        if expected and selector != expected:
            raise SelectorNotFound(
                f"Portal selector mismatch for '{element_name}': "
                f"attempted '{selector}', portal now renders '{expected}'.",
                element_name=element_name,
                attempted_selector=str(selector),
                expected_selector=expected,
            )

    def authenticate(
        self,
        *,
        worker_id: str,
        principal: str,
        auth_selector: str,
        timeout_ms: int = 1000,
    ) -> tuple[dict[str, Any], float]:
        latency = self._simulate_latency("authenticate", timeout_ms)
        self._check_selector("auth_button", auth_selector)
        session_id = f"sess-{uuid.uuid4().hex[:8]}"
        self._state["sessions"][session_id] = {
            "worker_id": worker_id,
            "principal": principal,
            "authenticated_at": datetime.now(timezone.utc).isoformat(),
        }
        return {"session_id": session_id, "status": "authenticated", "simulated": True}, latency

    def fetch_invoice(
        self,
        params: dict[str, Any],
        timeout_ms: int = 1000,
    ) -> tuple[dict[str, Any], float]:
        latency = self._simulate_latency("fetch_invoice", timeout_ms)
        req_field = self._state.get("required_invoice_field", "invoice_id")
        if req_field not in params:
            raise PayloadMismatchError(
                f"Operation 'fetch_invoice' expected field '{req_field}', "
                f"but received keys {sorted(params.keys())}.",
                operation="fetch_invoice",
                expected_field=req_field,
                received_fields=sorted(params.keys()),
            )
        inv_id = params[req_field]
        inv = self._state["invoices"].get(inv_id)
        if not inv:
            raise ValueError(f"Invoice '{inv_id}' not found in simulated portal.")
        return copy.deepcopy(inv), latency

    def archive_invoice(
        self,
        params: dict[str, Any],
        timeout_ms: int = 1000,
    ) -> tuple[dict[str, Any], float]:
        latency = self._simulate_latency("archive_invoice", timeout_ms)
        req_field = self._state.get("required_invoice_field", "invoice_id")
        if req_field not in params:
            raise PayloadMismatchError(
                f"Operation 'archive_invoice' expected field '{req_field}', "
                f"but received keys {sorted(params.keys())}.",
                operation="archive_invoice",
                expected_field=req_field,
                received_fields=sorted(params.keys()),
            )
        selector = params.get("submit_selector")
        self._check_selector("archive_submit", selector)
        inv_id = params[req_field]
        receipt_id = params.get("receipt_id", "")
        memo_ref = params.get("memo_ref", "")
        if inv_id in self._state["invoices"]:
            self._state["invoices"][inv_id]["status"] = "archived"
        record = {
            "archive_id": f"arch-{uuid.uuid4().hex[:8]}",
            "invoice_id": inv_id,
            "receipt_id": receipt_id,
            "memo_ref": memo_ref,
            "archived_at": datetime.now(timezone.utc).isoformat(),
            "status": "archived",
            "simulated": True,
        }
        self._state["archived_invoices"][inv_id] = record
        return record, latency

    def write_memo(self, memo_id: str, content: str, timeout_ms: int = 1000) -> tuple[dict[str, Any], float]:
        latency = self._simulate_latency("write_memo", timeout_ms)
        self._state["memos"][memo_id] = {
            "memo_id": memo_id,
            "content": content,
            "saved_at": datetime.now(timezone.utc).isoformat(),
        }
        return copy.deepcopy(self._state["memos"][memo_id]), latency

    def read_memo(self, memo_id: str, timeout_ms: int = 1000) -> tuple[dict[str, Any], float]:
        latency = self._simulate_latency("read_memo", timeout_ms)
        memo = self._state["memos"].get(memo_id)
        if memo is None:
            return {"memo_id": memo_id, "found": False, "content": None}, latency
        return {**copy.deepcopy(memo), "found": True}, latency

    def upsert_invoice(
        self,
        *,
        invoice_id: str,
        vendor: str,
        amount: float,
        currency: str = "USD",
        due_date: str = "2026-12-31",
    ) -> dict[str, Any]:
        """Register or update any operator-provided invoice dynamically."""
        inv = {
            "invoice_id": invoice_id.strip(),
            "vendor": vendor.strip() or "Custom Vendor",
            "amount": round(float(amount), 2),
            "currency": currency.strip().upper() or "USD",
            "due_date": due_date,
            "status": "unpaid",
            "line_items": [
                {
                    "description": f"Invoice {invoice_id.strip()} — {vendor.strip() or 'Custom Vendor'}",
                    "amount": round(float(amount), 2),
                }
            ],
        }
        self._state["invoices"][inv["invoice_id"]] = inv
        return copy.deepcopy(inv)

    def set_required_invoice_field(self, field_name: str) -> None:
        self._state["required_invoice_field"] = field_name

    def rename_selector(self, element_name: str, new_selector: str) -> None:
        self._state["portal_selectors"][element_name] = new_selector

    def set_simulated_latency(
        self, operation: str, latency_ms: int, transient_failures: int = 0
    ) -> None:
        if latency_ms <= 0:
            self._state.setdefault("simulated_latency_ms", {}).pop(operation, None)
            self._state.setdefault("transient_failures_remaining", {}).pop(operation, None)
            return
        self._state.setdefault("simulated_latency_ms", {})[operation] = int(latency_ms)
        if transient_failures > 0:
            self._state.setdefault("transient_failures_remaining", {})[operation] = int(
                transient_failures
            )
        else:
            self._state.setdefault("transient_failures_remaining", {}).pop(operation, None)

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._state)
