"""F6 [BLIND VALIDATION]: Upstream timeout -> upstream_timeout -> adjust_timeout_retry."""

from __future__ import annotations

from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .base import FaultPreset


class F6UpstreamTimeout(FaultPreset):
    fault_id = "F6"
    name = "Upstream Timeout"
    short_label = "F6 · Upstream timeout"
    description = "Portal archival endpoint latency spikes to 1,850ms with a transient dropped request."
    expected_category = "upstream_timeout"
    expected_action_type = "adjust_timeout_retry"
    risk = "low"
    blind_validation = True
    invoice_id = "INV-4102"

    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        router.config["timeout_ms"] = 800
        router.config["max_retries"] = 0
        router.portal.set_simulated_latency(
            "archive_invoice", latency_ms=1850, transient_failures=1
        )

    def reference_remediation(self) -> dict:
        return {
            "action_type": "adjust_timeout_retry",
            "params": {"timeout_ms": 3000, "max_retries": 2},
            "risk": "low",
            "explanation": "Increase router timeout_ms to 3000ms and allow 2 automatic retries.",
        }
