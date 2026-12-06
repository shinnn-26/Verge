"""Core Verge runtime tests: credentials, policy, virtual billing, store, ledger, and baseline worker."""

from __future__ import annotations

import pytest

from runtime.billing import CapExceeded, VirtualBilling
from runtime.ledger import ExecutionLedger
from runtime.policy import PermissionDenied, PolicyEngine
from runtime.portal import VendorPortal
from runtime.router import ToolRouter
from runtime.store import ScopedStore
from runtime.tokens import (
    CredentialExpired,
    InvalidCredential,
    issue_credential,
    verify_credential,
)
from workers.invoice_worker import DEFAULT_WORKER_ID, DEFAULT_WORKFLOW, InvoiceWorker


def _make_runtime(tmp_path):
    db_path = tmp_path / "verge_test.db"
    policy_path = tmp_path / "policy.json"
    ledger = ExecutionLedger(db_path)
    policy = PolicyEngine(policy_path=policy_path)
    portal = VendorPortal()
    billing = VirtualBilling()
    store = ScopedStore(db_path)
    router = ToolRouter(
        ledger=ledger,
        policy=policy,
        portal=portal,
        billing=billing,
        store=store,
    )
    worker = InvoiceWorker(router)
    return router, worker


def test_credential_issue_verify_and_expiry():
    token = issue_credential(
        worker_id="worker-ap-01",
        principal="accounts-payable",
        scopes=["portal:auth", "invoices:read"],
        ttl=120,
    )
    claims = verify_credential(token)
    assert claims["worker_id"] == "worker-ap-01"
    assert claims["principal"] == "accounts-payable"
    assert "portal:auth" in claims["scopes"]

    expired = issue_credential(
        worker_id="worker-ap-01",
        principal="accounts-payable",
        scopes=["portal:auth"],
        ttl=-10,
    )
    with pytest.raises(CredentialExpired):
        verify_credential(expired)

    with pytest.raises(InvalidCredential):
        verify_credential("not-a-valid-jwt")


def test_policy_allow_deny_and_needs_approval(tmp_path):
    policy = PolicyEngine(policy_path=tmp_path / "policy.json")
    assert policy.evaluate(DEFAULT_WORKER_ID, "authenticate", ["portal:auth"]) == "allow"

    policy.revoke_scope(DEFAULT_WORKER_ID, "billing:write")
    assert policy.evaluate(DEFAULT_WORKER_ID, "settle_invoice", ["billing:write"]) == "deny"
    with pytest.raises(PermissionDenied) as exc_info:
        policy.enforce(DEFAULT_WORKER_ID, "settle_invoice", ["billing:write"])
    assert exc_info.value.missing_scope == "billing:write"

    policy.grant_scope(DEFAULT_WORKER_ID, "billing:write", operation="settle_invoice")
    assert policy.evaluate(DEFAULT_WORKER_ID, "settle_invoice", ["billing:write"]) == "allow"

    policy.policy["workers"][DEFAULT_WORKER_ID]["approval_operations"].append("archive_invoice")
    assert policy.evaluate(DEFAULT_WORKER_ID, "archive_invoice", ["invoices:archive"]) == "needs_approval"


def test_virtual_billing_cap_and_signed_receipt():
    billing = VirtualBilling()
    receipt = billing.settle(DEFAULT_WORKER_ID, "INV-4102", 420.0, vendor="Northstar Compute Labs")
    assert receipt["simulated"] is True
    assert VirtualBilling.verify_receipt(receipt)

    tampered = {**receipt, "amount": 9999.0}
    assert not VirtualBilling.verify_receipt(tampered)

    with pytest.raises(CapExceeded):
        billing.settle(DEFAULT_WORKER_ID, "INV-BIG", 900.0)


def test_scoped_store_isolation(tmp_path):
    store = ScopedStore(tmp_path / "store.db")
    store.put("worker-a", "wf-1", "memo", {"text": "alpha"})
    store.put("worker-b", "wf-1", "memo", {"text": "beta"})
    assert store.get("worker-a", "wf-1", "memo") == {"text": "alpha"}
    assert store.get("worker-b", "wf-1", "memo") == {"text": "beta"}
    assert store.get("worker-a", "wf-2", "memo") is None


def test_baseline_invoice_workflow_succeeds_and_emits_six_events(tmp_path):
    router, worker = _make_runtime(tmp_path)
    result = worker.execute_invoice_workflow(invoice_id="INV-4102")
    assert result["ok"] is True
    assert result["receipt"] is not None
    assert VirtualBilling.verify_receipt(result["receipt"])
    assert result["archive"]["status"] == "archived"

    events = router.ledger.get_run(result["run_id"])
    assert len(events) == 6
    assert [e["operation"] for e in events] == [
        "authenticate",
        "fetch_invoice",
        "settle_invoice",
        "write_memo",
        "read_memo",
        "archive_invoice",
    ]
    assert all(e["outcome"] == "ok" for e in events)
    assert all(e["workflow"] == DEFAULT_WORKFLOW for e in events)
