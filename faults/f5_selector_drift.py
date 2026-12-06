"""F5 [BLIND VALIDATION]: Portal DOM selector renamed -> selector_drift -> remap_selector."""

from __future__ import annotations

from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .base import FaultPreset


class F5SelectorDrift(FaultPreset):
    fault_id = "F5"
    name = "DOM Selector Drift"
    short_label = "F5 · Selector drift"
    description = "Vendor portal renamed its archive submit button selector in a frontend rollout."
    expected_category = "selector_drift"
    expected_action_type = "remap_selector"
    risk = "low"
    blind_validation = True
    invoice_id = "INV-4102"

    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        router.portal.rename_selector("archive_submit", "#submit-archive-v2")

    def reference_remediation(self) -> dict:
        return {
            "action_type": "remap_selector",
            "params": {"element": "archive_submit", "selector": "#submit-archive-v2"},
            "risk": "low",
            "explanation": "Update router selector_map archive_submit to #submit-archive-v2.",
        }
