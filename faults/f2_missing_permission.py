"""F2: Missing policy scope -> permission_denied -> grant_permission."""

from __future__ import annotations

from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .base import FaultPreset


class F2MissingPermission(FaultPreset):
    fault_id = "F2"
    name = "Missing Permission"
    short_label = "F2 · Missing permission"
    description = "Worker's invoices:archive scope was revoked in runtime policy prior to archival."
    expected_category = "permission_denied"
    expected_action_type = "grant_permission"
    risk = "low"
    blind_validation = False
    invoice_id = "INV-4102"

    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        router.policy.revoke_scope(worker.worker_id, "invoices:archive")
        worker.issue_token(ttl=300)

    def reference_remediation(self) -> dict:
        return {
            "action_type": "grant_permission",
            "params": {
                "worker_id": "worker-ap-01",
                "scope": "invoices:archive",
                "operation": "archive_invoice",
            },
            "risk": "low",
            "explanation": "Restore invoices:archive in runtime policy and refresh credential claims.",
        }
