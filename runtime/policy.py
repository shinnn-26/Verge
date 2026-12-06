"""Policy-driven access control per worker_id."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Iterable, Optional


OPERATION_REQUIRED_SCOPE: dict[str, str] = {
    "authenticate": "portal:auth",
    "fetch_invoice": "invoices:read",
    "settle_invoice": "billing:write",
    "write_memo": "memos:write",
    "read_memo": "memos:read",
    "archive_invoice": "invoices:archive",
}

DEFAULT_POLICY: dict[str, Any] = {
    "workers": {
        "worker-ap-01": {
            "principal": "accounts-payable",
            "allowed_scopes": [
                "portal:auth",
                "invoices:read",
                "billing:write",
                "memos:write",
                "memos:read",
                "invoices:archive",
            ],
            "allowed_operations": [
                "authenticate",
                "fetch_invoice",
                "settle_invoice",
                "write_memo",
                "read_memo",
                "archive_invoice",
            ],
            "approval_operations": [],
        }
    }
}


class PermissionDenied(Exception):
    """Raised when a worker lacks the policy or credential scope for an operation."""

    error_code = "permission_denied"

    def __init__(self, message: str, missing_scope: Optional[str] = None) -> None:
        super().__init__(message)
        self.missing_scope = missing_scope


class ApprovalRequired(Exception):
    """Raised when policy requires explicit human approval for an operation."""

    error_code = "needs_approval"


class PolicyEngine:
    """Evaluates policy.json rules per worker_id and operation."""

    def __init__(
        self,
        policy_path: Optional[str | Path] = None,
        policy_data: Optional[dict[str, Any]] = None,
    ) -> None:
        self.policy_path = Path(policy_path) if policy_path is not None else None
        if policy_data is not None:
            self.policy = copy.deepcopy(policy_data)
        elif self.policy_path is not None and self.policy_path.exists():
            self.policy = json.loads(self.policy_path.read_text(encoding="utf-8"))
        else:
            self.policy = copy.deepcopy(DEFAULT_POLICY)
            if self.policy_path is not None:
                self.save()

    def save(self) -> None:
        if self.policy_path is None:
            return
        self.policy_path.parent.mkdir(parents=True, exist_ok=True)
        self.policy_path.write_text(
            json.dumps(self.policy, indent=2, sort_keys=True), encoding="utf-8"
        )

    def get_worker_policy(self, worker_id: str) -> dict[str, Any]:
        return self.policy.get("workers", {}).get(worker_id, {})

    def required_scope_for(self, operation: str) -> Optional[str]:
        return OPERATION_REQUIRED_SCOPE.get(operation)

    def evaluate(
        self,
        worker_id: str,
        operation: str,
        token_scopes: Optional[Iterable[str]] = None,
    ) -> str:
        """Return 'allow', 'deny', or 'needs_approval'."""
        worker_pol = self.get_worker_policy(worker_id)
        if not worker_pol:
            return "deny"

        if operation in worker_pol.get("approval_operations", []):
            return "needs_approval"

        if operation not in worker_pol.get("allowed_operations", []):
            return "deny"

        req_scope = self.required_scope_for(operation)
        allowed_scopes = set(worker_pol.get("allowed_scopes", []))
        if req_scope and req_scope not in allowed_scopes:
            return "deny"

        if token_scopes is not None and req_scope:
            if req_scope not in set(token_scopes):
                return "deny"

        return "allow"

    def enforce(
        self,
        worker_id: str,
        operation: str,
        token_scopes: Optional[Iterable[str]] = None,
    ) -> str:
        """Check policy and raise PermissionDenied on deny."""
        decision = self.evaluate(worker_id, operation, token_scopes=token_scopes)
        req_scope = self.required_scope_for(operation)
        if decision == "deny":
            raise PermissionDenied(
                f"Worker '{worker_id}' is denied operation '{operation}': missing scope '{req_scope}'.",
                missing_scope=req_scope,
            )
        return decision

    def revoke_scope(self, worker_id: str, scope: str) -> None:
        worker_pol = self.policy.setdefault("workers", {}).setdefault(worker_id, {})
        scopes = list(worker_pol.get("allowed_scopes", []))
        if scope in scopes:
            scopes.remove(scope)
        worker_pol["allowed_scopes"] = scopes
        self.save()

    def grant_scope(self, worker_id: str, scope: str, operation: Optional[str] = None) -> None:
        worker_pol = self.policy.setdefault("workers", {}).setdefault(
            worker_id,
            {"allowed_scopes": [], "allowed_operations": [], "approval_operations": []},
        )
        scopes = list(worker_pol.get("allowed_scopes", []))
        if scope not in scopes:
            scopes.append(scope)
        worker_pol["allowed_scopes"] = scopes

        operations = list(worker_pol.get("allowed_operations", []))
        if operation and operation not in operations:
            operations.append(operation)
        else:
            for op, req in OPERATION_REQUIRED_SCOPE.items():
                if req == scope and op not in operations:
                    operations.append(op)
        worker_pol["allowed_operations"] = operations
        self.save()

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self.policy)
