"""F3: Upstream payload field renamed (invoice_id -> invoiceRef) -> payload_drift -> map_payload_field."""

from __future__ import annotations

from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .base import FaultPreset


class F3PayloadDrift(FaultPreset):
    fault_id = "F3"
    name = "Payload Schema Drift"
    short_label = "F3 · Payload drift"
    description = "Upstream vendor endpoint renamed expected key invoice_id to invoiceRef."
    expected_category = "payload_drift"
    expected_action_type = "map_payload_field"
    risk = "low"
    blind_validation = False
    invoice_id = "INV-4102"

    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        router.portal.set_required_invoice_field("invoiceRef")

    def reference_remediation(self) -> dict:
        return {
            "action_type": "map_payload_field",
            "params": {
                "operation": "fetch_invoice",
                "from_field": "invoice_id",
                "to_field": "invoiceRef",
            },
            "risk": "low",
            "explanation": "Configure router payload field translation from invoice_id to invoiceRef.",
        }
