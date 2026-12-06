"""Virtual wallet, per-worker spend caps, and HMAC-signed settlement receipts."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional


RECEIPT_SECRET = os.environ.get(
    "VERGE_RECEIPT_SECRET", "verge-virtual-billing-local-secret"
)


class CapExceeded(Exception):
    """Raised when a settlement exceeds the worker's configured spend cap."""

    error_code = "cap_exceeded"

    def __init__(
        self,
        message: str,
        *,
        requested_amount: float,
        spent: float,
        spend_cap: float,
    ) -> None:
        super().__init__(message)
        self.requested_amount = requested_amount
        self.spent = spent
        self.spend_cap = spend_cap


class VirtualBilling:
    """Simulated virtual ledger and per-worker spend cap enforcement."""

    def __init__(self, state: Optional[dict[str, Any]] = None) -> None:
        if state is not None:
            self._state = copy.deepcopy(state)
        else:
            self._state = {
                "accounts": {
                    "worker-ap-01": {
                        "balance": 5000.00,
                        "spent": 0.00,
                        "spend_cap": 1000.00,
                        "currency": "USD",
                    }
                },
                "receipts": [],
            }

    def get_account(self, worker_id: str) -> dict[str, Any]:
        accounts = self._state.setdefault("accounts", {})
        if worker_id not in accounts:
            accounts[worker_id] = {
                "balance": 5000.00,
                "spent": 0.00,
                "spend_cap": 1000.00,
                "currency": "USD",
            }
        return accounts[worker_id]

    def set_spend_cap(self, worker_id: str, new_cap: float) -> dict[str, Any]:
        account = self.get_account(worker_id)
        cap = round(float(new_cap), 2)
        account["spend_cap"] = cap
        if account["balance"] < cap:
            account["balance"] = round(cap * 1.5, 2)
        return copy.deepcopy(account)

    def reset_spent(self, worker_id: str) -> None:
        account = self.get_account(worker_id)
        account["spent"] = 0.00

    def settle(
        self,
        worker_id: str,
        invoice_id: str,
        amount: float,
        vendor: str = "Simulated Cloud Vendor",
        currency: str = "USD",
    ) -> dict[str, Any]:
        """Execute a virtual settlement and return an HMAC-signed receipt."""
        account = self.get_account(worker_id)
        amt = round(float(amount), 2)
        projected = round(account["spent"] + amt, 2)
        if projected > account["spend_cap"]:
            raise CapExceeded(
                f"Settlement of ${amt:.2f} for {invoice_id} would bring spent to "
                f"${projected:.2f}, exceeding spend_cap ${account['spend_cap']:.2f}.",
                requested_amount=amt,
                spent=account["spent"],
                spend_cap=account["spend_cap"],
            )
        if amt > account["balance"]:
            raise CapExceeded(
                f"Insufficient virtual balance (${account['balance']:.2f}) for ${amt:.2f}.",
                requested_amount=amt,
                spent=account["spent"],
                spend_cap=account["spend_cap"],
            )

        account["balance"] = round(account["balance"] - amt, 2)
        account["spent"] = projected

        receipt_core = {
            "receipt_id": f"rcpt-{uuid.uuid4().hex[:10]}",
            "worker_id": worker_id,
            "invoice_id": invoice_id,
            "vendor": vendor,
            "amount": amt,
            "currency": currency,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "simulated": True,
        }
        canonical = json.dumps(receipt_core, sort_keys=True).encode("utf-8")
        sig = hmac.new(RECEIPT_SECRET.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        receipt = {**receipt_core, "signature": sig}
        self._state.setdefault("receipts", []).append(receipt)
        return receipt

    @staticmethod
    def verify_receipt(receipt: dict[str, Any]) -> bool:
        sig = receipt.get("signature", "")
        core = {k: v for k, v in receipt.items() if k != "signature"}
        canonical = json.dumps(core, sort_keys=True).encode("utf-8")
        expected = hmac.new(
            RECEIPT_SECRET.encode("utf-8"), canonical, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(sig, expected)

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._state)
