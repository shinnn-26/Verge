"""Fault preset and isolated replay tests for Verge (F1–F6)."""

from __future__ import annotations

import pytest

from faults.catalog import FAULT_PRESETS, get_fault_preset, run_fault_preset
from runtime.billing import VirtualBilling
from runtime.isolation import replay_isolated
from runtime.ledger import ExecutionLedger
from runtime.policy import PolicyEngine
from runtime.portal import VendorPortal
from runtime.router import ToolRouter
from runtime.store import ScopedStore
from workers.invoice_worker import InvoiceWorker


@pytest.mark.parametrize("fault_id", ["F1", "F2", "F3", "F4", "F5", "F6"])
def test_fault_preset_fails_without_remediation_and_passes_with_reference(fault_id):
    preset = get_fault_preset(fault_id)

    unfixed = run_fault_preset(fault_id)
    assert unfixed["passed"] is False
    assert unfixed["result"]["ok"] is False
    assert unfixed["result"]["error_code"] == preset.expected_category

    fixed = run_fault_preset(fault_id, remediation=preset.reference_remediation())
    assert fixed["passed"] is True, f"{fault_id} failed with reference remediation: {fixed['assertion_errors']}"
    assert fixed["result"]["ok"] is True
    assert len(fixed["result"]["steps"]) == 6
    assert len(fixed["events"]) >= 6


def test_blind_validation_tags_on_f5_and_f6():
    for fid in ("F1", "F2", "F3", "F4"):
        assert FAULT_PRESETS[fid].blind_validation is False
    for fid in ("F5", "F6"):
        assert FAULT_PRESETS[fid].blind_validation is True


def test_isolated_replay_never_mutates_live_runtime_state(tmp_path):
    db_path = tmp_path / "live.db"
    policy_path = tmp_path / "live_policy.json"
    ledger = ExecutionLedger(db_path)
    router = ToolRouter(
        ledger=ledger,
        policy=PolicyEngine(policy_path=policy_path),
        portal=VendorPortal(),
        billing=VirtualBilling(),
        store=ScopedStore(db_path),
    )
    worker = InvoiceWorker(router)

    preset = get_fault_preset("F4")
    preset.setup(router, worker)
    preset.inject(router, worker)

    before_runs = ledger.get_recent_runs(limit=20)
    before_policy = router.policy.snapshot()
    before_billing = router.billing.snapshot()
    before_portal = router.portal.snapshot()
    before_config = router.snapshot_config()

    proof = replay_isolated(
        live_router=router,
        live_worker=worker,
        workflow_fn=preset.execute,
        assertions_fn=preset.assertions,
        remediation=preset.reference_remediation(),
    )

    assert proof["passed"] is True
    assert ledger.get_recent_runs(limit=20) == before_runs
    assert router.policy.snapshot() == before_policy
    assert router.billing.snapshot() == before_billing
    assert router.portal.snapshot() == before_portal
    assert router.snapshot_config() == before_config
