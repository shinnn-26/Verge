"""F4: Spend cap exceeded -> cap_exceeded -> raise_spend_cap (HIGH RISK)."""

from __future__ import annotations

from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .base import FaultPreset


class F4CapExceeded(FaultPreset):
    fault_id = "F4"
    name = "Spend Cap Exceeded"
    short_label = "F4 · Spend cap"
    description = "Invoice INV-4188 ($1,350.00 virtual USD) exceeds the worker's $1,000.00 spend limit."
    expected_category = "cap_exceeded"
    expected_action_type = "raise_spend_cap"
    risk = "high"
    blind_validation = False
    invoice_id = "INV-4188"

    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        router.billing.set_spend_cap(worker.worker_id, 1000.00)

    def reference_remediation(self) -> dict:
        return {
            "action_type": "raise_spend_cap",
            "params": {"worker_id": "worker-ap-01", "new_cap": 1500.0},
            "risk": "high",
            "explanation": "Increase worker spend cap from $1,000 to $1,500 after operator authorization.",
        }
