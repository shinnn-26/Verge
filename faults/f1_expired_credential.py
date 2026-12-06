"""F1: Worker JWT expired -> credential_expired -> rotate_credential."""

from __future__ import annotations

from runtime.router import ToolRouter
from workers.invoice_worker import InvoiceWorker
from .base import FaultPreset


class F1ExpiredCredential(FaultPreset):
    fault_id = "F1"
    name = "Expired Credential"
    short_label = "F1 · Expired credential"
    description = "Worker presents an expired HS256 JWT when authenticating with the vendor portal."
    expected_category = "credential_expired"
    expected_action_type = "rotate_credential"
    risk = "low"
    blind_validation = False
    invoice_id = "INV-4102"

    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        worker.issue_token(ttl=-120)

    def reference_remediation(self) -> dict:
        return {
            "action_type": "rotate_credential",
            "params": {"worker_id": "worker-ap-01", "ttl": 300},
            "risk": "low",
            "explanation": "Re-issue a fresh signed JWT with a 300-second TTL.",
        }
