"""Fault preset registry and isolated preset runner for Verge."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Optional

from runtime.billing import VirtualBilling
from runtime.isolation import apply_remediation
from runtime.ledger import ExecutionLedger
from runtime.policy import PolicyEngine
from runtime.portal import VendorPortal
from runtime.router import ToolRouter
from runtime.store import ScopedStore
from workers.invoice_worker import InvoiceWorker

from .base import FaultPreset
from .f1_expired_credential import F1ExpiredCredential
from .f2_missing_permission import F2MissingPermission
from .f3_payload_drift import F3PayloadDrift
from .f4_cap_exceeded import F4CapExceeded
from .f5_selector_drift import F5SelectorDrift
from .f6_upstream_timeout import F6UpstreamTimeout


FAULT_PRESETS: dict[str, FaultPreset] = {
    "F1": F1ExpiredCredential(),
    "F2": F2MissingPermission(),
    "F3": F3PayloadDrift(),
    "F4": F4CapExceeded(),
    "F5": F5SelectorDrift(),
    "F6": F6UpstreamTimeout(),
}


def get_fault_preset(fault_id: str) -> FaultPreset:
    key = fault_id.upper()
    if key not in FAULT_PRESETS:
        raise KeyError(f"Unknown fault preset '{fault_id}'. Valid: {list(FAULT_PRESETS.keys())}")
    return FAULT_PRESETS[key]


def list_fault_presets() -> list[dict[str, Any]]:
    return [f.to_metadata() for f in FAULT_PRESETS.values()]


def run_fault_preset(
    fault_id: str,
    *,
    remediation: Optional[dict[str, Any]] = None,
    db_path: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Run a fault preset from scratch in an isolated environment; return pass/fail & run_id."""
    preset = get_fault_preset(fault_id)

    def _exec(base_dir: Path) -> dict[str, Any]:
        db = Path(db_path) if db_path else base_dir / "fault.db"
        ledger = ExecutionLedger(db)
        router = ToolRouter(
            ledger=ledger,
            policy=PolicyEngine(policy_path=base_dir / "policy.json"),
            portal=VendorPortal(),
            billing=VirtualBilling(),
            store=ScopedStore(db),
        )
        worker = InvoiceWorker(router)
        preset.setup(router, worker)
        preset.inject(router, worker)
        if remediation is not None:
            apply_remediation(router, worker, remediation)
        result = preset.execute(router, worker)
        passed, assertion_errors = preset.assertions(result, router)
        return {
            "fault_id": preset.fault_id,
            "passed": passed,
            "run_id": result["run_id"],
            "result": result,
            "events": ledger.get_run(result["run_id"]),
            "assertion_errors": assertion_errors,
        }

    with tempfile.TemporaryDirectory(prefix=f"verge_fault_{preset.fault_id}_") as td:
        return _exec(Path(td))
