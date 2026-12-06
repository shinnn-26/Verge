"""Base fault preset interface for reproducible Verge runtime fault validation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from runtime.billing import VirtualBilling
from runtime.router import ToolRouter
from workers.invoice_worker import DEFAULT_WORKFLOW, InvoiceWorker


class FaultPreset(ABC):
    """Defines clean baseline setup, fault injection, workflow execution, and assertions."""

    fault_id: str = ""
    name: str = ""
    short_label: str = ""
    description: str = ""
    expected_category: str = ""
    expected_action_type: str = ""
    risk: str = "low"
    blind_validation: bool = False
    invoice_id: str = "INV-4102"
    workflow_name: str = DEFAULT_WORKFLOW

    def setup(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        """Reset runtime state to a clean baseline before injecting a fault."""
        router.billing.reset_spent(worker.worker_id)
        router.billing.set_spend_cap(worker.worker_id, 1000.00)
        router.portal.set_required_invoice_field("invoice_id")
        router.config["field_mappings"] = {}
        router.config["timeout_ms"] = 800
        router.config["max_retries"] = 0
        router.config["credential_ttl"] = 300
        router.config["selector_map"] = {
            "auth_button": "#btn-signin",
            "invoice_row": ".invoice-row",
            "archive_submit": "#btn-archive-submit",
        }
        router.portal.rename_selector("auth_button", "#btn-signin")
        router.portal.rename_selector("invoice_row", ".invoice-row")
        router.portal.rename_selector("archive_submit", "#btn-archive-submit")
        router.portal._state["simulated_latency_ms"] = {}
        router.portal._state["transient_failures_remaining"] = {}
        for scope in [
            "portal:auth",
            "invoices:read",
            "billing:write",
            "memos:write",
            "memos:read",
            "invoices:archive",
        ]:
            router.policy.grant_scope(worker.worker_id, scope)
        worker.issue_token(ttl=300)

    @abstractmethod
    def inject(self, router: ToolRouter, worker: InvoiceWorker) -> None:
        """Mutate runtime or upstream portal state to reproduce the target fault."""

    def execute(
        self,
        router: ToolRouter,
        worker: InvoiceWorker,
        step_callback: Any = None,
    ) -> dict[str, Any]:
        """Run the invoice settlement worker workflow."""
        return worker.execute_invoice_workflow(
            invoice_id=self.invoice_id,
            workflow=self.workflow_name,
            step_callback=step_callback,
        )

    def assertions(self, result: dict[str, Any], router: ToolRouter) -> tuple[bool, list[str]]:
        """Verify end-to-end invoice settlement integrity."""
        errors: list[str] = []
        if not result.get("ok"):
            errors.append(
                f"Workflow failed with {result.get('error_code')}: {result.get('error_message')}"
            )
            return False, errors

        receipt = result.get("receipt")
        if not receipt or not VirtualBilling.verify_receipt(receipt):
            errors.append("Missing or invalid HMAC-signed settlement receipt.")

        archive = result.get("archive")
        if not archive or archive.get("status") != "archived":
            errors.append("Invoice was not successfully archived in the vendor portal.")

        if len(result.get("steps", [])) != 6:
            errors.append(f"Expected 6 workflow steps, got {len(result.get('steps', []))}.")

        return len(errors) == 0, errors

    @abstractmethod
    def reference_remediation(self) -> dict[str, Any]:
        """Return the known-good catalog remediation (used only in unit tests)."""

    def to_metadata(self) -> dict[str, Any]:
        return {
            "id": self.fault_id,
            "name": self.name,
            "short_label": self.short_label,
            "description": self.description,
            "expected_category": self.expected_category,
            "expected_action_type": self.expected_action_type,
            "risk": self.risk,
            "blind_validation": self.blind_validation,
            "invoice_id": self.invoice_id,
        }
