"""Anomaly and failure monitor for Verge workflow runs."""

from __future__ import annotations

from collections import Counter
from typing import Any, Optional


def inspect_run(
    run_events: list[dict[str, Any]],
    baseline_events: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Flag a run if it ended in error, retried a step >3 times, or spiked far above baseline latency."""
    if not run_events:
        return {
            "flagged": False,
            "reasons": [],
            "failed_steps": [],
            "run_id": None,
            "workflow": None,
            "worker_id": None,
        }

    reasons: list[str] = []
    failed_steps = [e for e in run_events if e.get("outcome") == "error"]
    if failed_steps:
        last_err = failed_steps[-1]
        reasons.append(
            f"Run ended in error at step {last_err['step_index']} ({last_err['operation']}): "
            f"{last_err.get('error_code') or 'error'}"
        )

    step_counts = Counter((e.get("step_index"), e.get("operation")) for e in run_events)
    for (step_idx, operation), count in step_counts.items():
        if count > 3:
            reasons.append(
                f"Step {step_idx} ({operation}) retried {count} times (threshold > 3)."
            )

    total_ms = sum(float(e.get("latency_ms") or 0.0) for e in run_events)
    max_step_ms = max((float(e.get("latency_ms") or 0.0) for e in run_events), default=0.0)
    baseline_total = (
        sum(float(e.get("latency_ms") or 0.0) for e in baseline_events)
        if baseline_events
        else None
    )
    if baseline_total and baseline_total > 0 and total_ms > max(baseline_total * 3.5, 1000.0):
        reasons.append(
            f"Run latency ({total_ms:.0f}ms) far exceeded baseline ({baseline_total:.0f}ms)."
        )
    elif not baseline_total and max_step_ms > 1500.0:
        reasons.append(f"Step latency spike detected ({max_step_ms:.0f}ms > 1500ms).")

    first = run_events[0]
    return {
        "flagged": len(reasons) > 0,
        "reasons": reasons,
        "failed_steps": failed_steps,
        "run_id": first.get("run_id"),
        "workflow": first.get("workflow"),
        "worker_id": first.get("worker_id"),
        "total_latency_ms": round(total_ms, 2),
        "baseline_latency_ms": round(baseline_total, 2) if baseline_total else None,
    }
