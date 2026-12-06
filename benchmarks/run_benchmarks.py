"""Live end-to-end Verge benchmark harness (F1-F6 -> benchmarks/report.json & model_cache.json)."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from faults.catalog import FAULT_PRESETS
from recovery.cases import RecoveryCaseManager
from recovery.diagnostician import compute_trace_diff
from recovery.model_client import DEFAULT_CACHE_PATH, prompt_hash, query_json, resolve_provider
from recovery.prompt_builder import build_analysis_prompt, build_remediation_prompt
from runtime.billing import VirtualBilling
from runtime.ledger import ExecutionLedger
from runtime.policy import PolicyEngine
from runtime.portal import VendorPortal
from runtime.router import ToolRouter
from runtime.store import ScopedStore
from workers.invoice_worker import InvoiceWorker


REPORT_PATH = Path(__file__).resolve().parent / "report.json"


def _store_seed_cache(cache_path: Path, prompt: str, response: dict[str, Any]) -> None:
    clean_resp = {k: v for k, v in response.items() if not k.startswith("_")}
    data: dict[str, Any] = {}
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[prompt_hash(prompt)] = {
        "model": "deterministic-rules-seed",
        "source": "offline_seed_cache",
        "response": clean_resp,
    }
    cache_path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def _seed_cache_for_run(
    *,
    failed_events: list[dict[str, Any]],
    last_healthy_events: list[dict[str, Any]],
    provider: str,
    cache_path: Path,
) -> None:
    trace_diff = compute_trace_diff(last_healthy_events, failed_events)
    diag_prompt = build_analysis_prompt(
        failed_events=failed_events,
        last_healthy_events=last_healthy_events,
        trace_diff=trace_diff,
    )
    if provider == "gemini":
        diag = query_json(diag_prompt, provider="gemini", cache_path=cache_path)
    else:
        diag = query_json(diag_prompt, provider="rules", cache_path=cache_path)
        _store_seed_cache(cache_path, diag_prompt, diag)

    plan_prompt = build_remediation_prompt(diagnosis=diag, failed_events=failed_events)
    if provider == "gemini":
        query_json(plan_prompt, provider="gemini", cache_path=cache_path)
    else:
        plan = query_json(plan_prompt, provider="rules", cache_path=cache_path)
        _store_seed_cache(cache_path, plan_prompt, plan)


def run_benchmarks(
    *,
    runs_per_fault: int = 3,
    provider: Optional[str] = None,
    warm_cache: bool = False,
    cache_path: Path = DEFAULT_CACHE_PATH,
    output_path: Path = REPORT_PATH,
) -> dict[str, Any]:
    """Execute F1-F6 `runs_per_fault` times through the live Verge recovery loop and write report.json."""
    active_provider = resolve_provider(provider)
    if warm_cache and active_provider == "gemini" and not os.environ.get("GEMINI_API_KEY"):
        print(
            "[warm-cache] GEMINI_API_KEY not set; populating model_cache.json with deterministic entries "
            "(set GEMINI_API_KEY and re-run `make warm-cache` to record live Gemini responses)."
        )
        active_provider = "rules"

    fault_reports: list[dict[str, Any]] = []
    all_runs: list[dict[str, Any]] = []

    for fid, preset in FAULT_PRESETS.items():
        diag_correct = 0
        plan_verified = 0
        live_recovered = 0
        times: list[float] = []
        run_details: list[dict[str, Any]] = []

        for run_idx in range(1, runs_per_fault + 1):
            with tempfile.TemporaryDirectory(prefix=f"verge_bench_{fid}_{run_idx}_") as td:
                tmp = Path(td)
                db = tmp / "bench.db"
                ledger = ExecutionLedger(db)
                router = ToolRouter(
                    ledger=ledger,
                    policy=PolicyEngine(policy_path=tmp / "policy.json"),
                    portal=VendorPortal(),
                    billing=VirtualBilling(),
                    store=ScopedStore(db),
                )
                worker = InvoiceWorker(router)

                # Seed 1 healthy baseline run
                preset.setup(router, worker)
                baseline = worker.execute_invoice_workflow(invoice_id="INV-4102")
                assert baseline["ok"] is True

                # Inject target fault and execute
                preset.setup(router, worker)
                preset.inject(router, worker)
                failed_res = preset.execute(router, worker)

                if warm_cache:
                    _seed_cache_for_run(
                        failed_events=ledger.get_run(failed_res["run_id"]),
                        last_healthy_events=ledger.get_run(baseline["run_id"]),
                        provider=active_provider,
                        cache_path=cache_path,
                    )

                eval_provider = "cached" if warm_cache and active_provider != "gemini" else active_provider
                mgr = RecoveryCaseManager(cache_path=cache_path)
                t0 = time.perf_counter()
                case = mgr.process_failed_run(
                    failed_run_id=failed_res["run_id"],
                    live_router=router,
                    live_worker=worker,
                    workflow_fn=preset.execute,
                    assertions_fn=preset.assertions,
                    fault_id=preset.fault_id,
                    fault_name=preset.name,
                    blind_validation=preset.blind_validation,
                    provider=eval_provider,
                )
                elapsed = round(time.perf_counter() - t0, 4)
                times.append(elapsed)

                got_cat = case["diagnosis"]["category"] if case and case.get("diagnosis") else "none"
                got_action = case["remediation"]["action_type"] if case and case.get("remediation") else None
                is_diag_ok = got_cat == preset.expected_category
                is_verified = bool(case and case.get("replay_proof", {}).get("passed"))

                is_recovered = False
                if is_verified and case:
                    def _recovery(rt: ToolRouter, wk: InvoiceWorker) -> dict[str, Any]:
                        rt.billing.reset_spent(wk.worker_id)
                        return preset.execute(rt, wk)

                    approved = mgr.approve_case(
                        case_id=case["id"],
                        live_router=router,
                        live_worker=worker,
                        workflow_fn=_recovery,
                        approver="benchmark-runner",
                    )
                    is_recovered = bool(approved["recovery"]["ok"])

                if is_diag_ok:
                    diag_correct += 1
                if is_verified:
                    plan_verified += 1
                if is_recovered:
                    live_recovered += 1

                rec = {
                    "fault_id": fid,
                    "blind_validation": preset.blind_validation,
                    "run_index": run_idx,
                    "expected_category": preset.expected_category,
                    "diagnosed_category": got_cat,
                    "diagnosis_correct": is_diag_ok,
                    "expected_action": preset.expected_action_type,
                    "proposed_action": got_action,
                    "isolated_verified": is_verified,
                    "live_recovered": is_recovered,
                    "time_to_verified_seconds": elapsed,
                }
                run_details.append(rec)
                all_runs.append(rec)

        avg_t = round(sum(times) / len(times), 4) if times else 0.0
        fault_reports.append(
            {
                "fault_id": fid,
                "name": preset.name,
                "blind_validation": preset.blind_validation,
                "risk": preset.risk,
                "expected_category": preset.expected_category,
                "expected_action_type": preset.expected_action_type,
                "runs": runs_per_fault,
                "diagnosis_correct": diag_correct,
                "diagnosis_accuracy_pct": round((diag_correct / runs_per_fault) * 100.0, 1),
                "verified_remediations": plan_verified,
                "recovery_rate_pct": round((plan_verified / runs_per_fault) * 100.0, 1),
                "live_recovered": live_recovered,
                "avg_time_to_verified_seconds": avg_t,
                "run_details": run_details,
            }
        )

    def _summarize(subset: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(subset)
        if total == 0:
            return {
                "total_runs": 0,
                "diagnosis_correct": 0,
                "diagnosis_accuracy_pct": 0.0,
                "verified_remediations": 0,
                "recovery_rate_pct": 0.0,
                "live_recovered": 0,
                "avg_time_to_verified_seconds": 0.0,
            }
        dc = sum(1 for r in subset if r["diagnosis_correct"])
        vf = sum(1 for r in subset if r["isolated_verified"])
        lr = sum(1 for r in subset if r["live_recovered"])
        avg_s = round(sum(r["time_to_verified_seconds"] for r in subset) / total, 4)
        return {
            "total_runs": total,
            "diagnosis_correct": dc,
            "diagnosis_accuracy_pct": round((dc / total) * 100.0, 1),
            "verified_remediations": vf,
            "recovery_rate_pct": round((vf / total) * 100.0, 1),
            "live_recovered": lr,
            "avg_time_to_verified_seconds": avg_s,
        }

    core_runs = [r for r in all_runs if not r["blind_validation"]]
    blind_runs = [r for r in all_runs if r["blind_validation"]]

    report = {
        "available": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "cached" if warm_cache and active_provider != "gemini" else active_provider,
        "runs_per_fault": runs_per_fault,
        "summary": _summarize(all_runs),
        "core_summary": _summarize(core_runs),
        "blind_summary": _summarize(blind_runs),
        "faults": fault_reports,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def print_table(report: dict[str, Any]) -> None:
    print("\n=== Verge Recovery Benchmark Report ===")
    print(f"Provider: {report['provider']} | Runs/Preset: {report['runs_per_fault']}")
    print("-" * 82)
    print(f"{'Fault Preset':<28} {'Suite':<10} {'Diagnosis':<14} {'Verified':<14} {'Avg Time':>10}")
    print("-" * 82)
    for f in report["faults"]:
        suite = "BLIND" if f["blind_validation"] else "core"
        diag = f"{f['diagnosis_correct']}/{f['runs']} ({f['diagnosis_accuracy_pct']:.0f}%)"
        fix = f"{f['verified_remediations']}/{f['runs']} ({f['recovery_rate_pct']:.0f}%)"
        print(
            f"{f['fault_id'] + ' ' + f['name']:<28} {suite:<10} {diag:<14} {fix:<14} "
            f"{f['avg_time_to_verified_seconds']:>8.3f}s"
        )
    print("-" * 82)
    for label, key in [
        ("Core Suite (F1-F4)", "core_summary"),
        ("Blind Suite (F5-F6)", "blind_summary"),
        ("Overall (F1-F6)", "summary"),
    ]:
        st = report[key]
        print(
            f"{label:<28} {'':<10} "
            f"{st['diagnosis_correct']}/{st['total_runs']} ({st['diagnosis_accuracy_pct']:.1f}%)   "
            f"{st['verified_remediations']}/{st['total_runs']} ({st['recovery_rate_pct']:.1f}%)   "
            f"{st['avg_time_to_verified_seconds']:>8.3f}s"
        )
    print("-" * 82)
    print(f"Saved: {REPORT_PATH}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Verge recovery benchmarks.")
    parser.add_argument("--runs", type=int, default=3, help="Runs per fault preset (default: 3)")
    parser.add_argument("--provider", type=str, default=None, help="Override LLM_PROVIDER (gemini|cached|rules)")
    parser.add_argument("--warm-cache", action="store_true", help="Populate model_cache.json")
    args = parser.parse_args()

    report = run_benchmarks(
        runs_per_fault=args.runs,
        provider=args.provider,
        warm_cache=args.warm_cache,
    )
    print_table(report)


if __name__ == "__main__":
    main()
