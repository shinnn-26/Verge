"""Verge self-healing recovery engine: monitor, diagnostician, planner, verifier, cases, model client."""

from .cases import RecoveryCaseManager
from .diagnostician import analyze_trace, compute_trace_diff
from .model_client import DEFAULT_CACHE_PATH, query_json, resolve_provider
from .monitor import inspect_run
from .planner import REMEDIATION_CATALOG, plan_remediation
from .verifier import verify_with_retries

__all__ = [
    "DEFAULT_CACHE_PATH",
    "query_json",
    "resolve_provider",
    "inspect_run",
    "analyze_trace",
    "compute_trace_diff",
    "plan_remediation",
    "REMEDIATION_CATALOG",
    "verify_with_retries",
    "RecoveryCaseManager",
]
