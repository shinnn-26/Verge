"""Tests for Verge recovery monitor, diagnostician, planner, verifier, cases, and model client."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from faults.catalog import get_fault_preset
from recovery import model_client
from recovery.cases import RecoveryCaseManager
from recovery.monitor import inspect_run
from recovery.prompt_builder import build_analysis_prompt, build_remediation_prompt
from runtime.billing import VirtualBilling
from runtime.ledger import ExecutionLedger
from runtime.policy import PolicyEngine
from runtime.portal import VendorPortal
from runtime.router import ToolRouter
from runtime.store import ScopedStore
from workers.invoice_worker import InvoiceWorker


def _make_live_env(tmp_path):
    db_path = tmp_path / "recovery.db"
    ledger = ExecutionLedger(db_path)
    router = ToolRouter(
        ledger=ledger,
        policy=PolicyEngine(policy_path=tmp_path / "policy.json"),
        portal=VendorPortal(),
        billing=VirtualBilling(),
        store=ScopedStore(db_path),
    )
    worker = InvoiceWorker(router)
    # Seed baseline healthy run
    base_res = worker.execute_invoice_workflow(invoice_id="INV-4102")
    assert base_res["ok"] is True
    return router, worker


@pytest.mark.parametrize("fault_id", ["F1", "F2", "F3", "F4", "F5", "F6"])
def test_recovery_pipeline_verifies_and_recovers_live(tmp_path, fault_id):
    router, worker = _make_live_env(tmp_path)
    preset = get_fault_preset(fault_id)
    preset.setup(router, worker)
    preset.inject(router, worker)

    failed = preset.execute(router, worker)
    assert failed["ok"] is False

    mgr = RecoveryCaseManager(cache_path=tmp_path / "cache.json")
    case = mgr.process_failed_run(
        failed_run_id=failed["run_id"],
        live_router=router,
        live_worker=worker,
        workflow_fn=preset.execute,
        assertions_fn=preset.assertions,
        fault_id=preset.fault_id,
        fault_name=preset.name,
        blind_validation=preset.blind_validation,
        provider="rules",
    )
    assert case is not None
    assert case["status"] == "awaiting_approval"
    assert case["diagnosis"]["category"] == preset.expected_category
    assert case["remediation"]["action_type"] == preset.expected_action_type
    assert case["replay_proof"]["passed"] is True

    if fault_id == "F4":
        assert case["remediation"]["risk"] == "high"
    else:
        assert case["remediation"]["risk"] == "low"

    out = mgr.approve_case(
        case_id=case["id"],
        live_router=router,
        live_worker=worker,
        workflow_fn=preset.execute,
        approver="test-operator",
    )
    assert out["recovery"]["ok"] is True
    assert out["case"]["status"] == "applied"
    assert len(mgr.get_activity_log()) >= 4


def test_unknown_fault_escalates_cleanly(tmp_path):
    router, worker = _make_live_env(tmp_path)
    run_id = "run-unknown-001"
    router.ledger.record(
        run_id=run_id,
        workflow="ap_invoice_settlement",
        worker_id=worker.worker_id,
        subsystem="portal",
        operation="archive_invoice",
        params={"invoice_id": "INV-9999"},
        outcome="error",
        error_code="mystery_hardware_fault",
        error_message="Unclassified upstream hardware anomaly",
        latency_ms=14.0,
        step_index=6,
    )

    mgr = RecoveryCaseManager(cache_path=tmp_path / "cache.json")
    case = mgr.process_failed_run(
        failed_run_id=run_id,
        live_router=router,
        live_worker=worker,
        workflow_fn=lambda rt, wk: {"ok": False, "run_id": "noop", "error_code": "mystery_hardware_fault"},
        fault_id="UNKNOWN",
        provider="rules",
    )
    assert case is not None
    assert case["status"] == "escalated"
    assert case["diagnosis"]["category"] == "unknown"
    assert case["replay_proof"]["passed"] is False


def test_monitor_flags_excess_retries_and_latency_spike():
    retry_events = [
        {
            "run_id": "r1",
            "workflow": "ap_invoice_settlement",
            "worker_id": "worker-ap-01",
            "operation": "fetch_invoice",
            "outcome": "ok",
            "latency_ms": 20.0,
            "step_index": 2,
        }
        for _ in range(4)
    ]
    det = inspect_run(retry_events)
    assert det["flagged"] is True

    baseline = [{"operation": "authenticate", "outcome": "ok", "latency_ms": 25.0, "step_index": 1}]
    slow = [
        {
            "run_id": "r2",
            "workflow": "ap_invoice_settlement",
            "worker_id": "worker-ap-01",
            "operation": "authenticate",
            "outcome": "ok",
            "latency_ms": 1200.0,
            "step_index": 1,
        }
    ]
    det_slow = inspect_run(slow, baseline_events=baseline)
    assert det_slow["flagged"] is True


def test_prompt_builder_has_no_blind_fault_leakage():
    prompt_src = Path("recovery/prompt_builder.py").read_text(encoding="utf-8")
    forbidden = [
        "data-verge-archive",
        "INV-6601",
        "INV-7742",
        "F5",
        "F6",
        "1400ms",
    ]
    for token in forbidden:
        assert token not in prompt_src, f"Blind fault detail leaked into prompt_builder.py: {token}"

    # Verify generic prompt builders return valid strings
    p1 = build_analysis_prompt(failed_events=[], last_healthy_events=[], trace_diff=[])
    p2 = build_remediation_prompt(diagnosis={"category": "unknown"}, failed_events=[])
    assert "INPUT_JSON:" in p1 and "INPUT_JSON:" in p2


def test_model_client_gemini_cache_and_unsupported_provider(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert model_client.resolve_provider() == "cached"

    with pytest.raises(ValueError):
        model_client.query_json("hello", provider="unknown_engine", cache_path=tmp_path / "c.json")

    cache_file = tmp_path / "model_cache.json"
    prompt = "Test prompt for gemini caching"

    with patch.object(
        model_client,
        "_call_gemini",
        return_value={"category": "credential_expired", "root_cause": "Expired", "evidence": [1], "confidence": 0.95},
    ) as mock_gemini:
        first = model_client.query_json(prompt, provider="gemini", cache_path=cache_file)
        assert first["_provider"] == "gemini"
        assert first["category"] == "credential_expired"
        assert mock_gemini.call_count == 1

    # Replay from cache offline
    second = model_client.query_json(prompt, provider="cached", cache_path=cache_file)
    assert second["_provider"] == "cached"
    assert second["category"] == "credential_expired"

    # Fence stripping
    assert model_client.parse_json_strict('```json\n{"ok": true}\n```') == {"ok": True}
