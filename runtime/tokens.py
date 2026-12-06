"""Signed JWT credentials for Verge workflow workers."""

from __future__ import annotations

import os
import time
from typing import Any, Iterable, Optional

import jwt


DEFAULT_JWT_SECRET = os.environ.get(
    "VERGE_JWT_SECRET", "verge-local-signing-key-dev-only"
)
JWT_ALGORITHM = "HS256"


class CredentialExpired(Exception):
    """Raised when a worker's signed JWT has passed its expiry timestamp."""

    error_code = "credential_expired"


class InvalidCredential(Exception):
    """Raised when a worker's JWT signature or payload is invalid."""

    error_code = "invalid_credential"


def issue_credential(
    worker_id: str,
    principal: str,
    scopes: Iterable[str],
    ttl: int = 300,
    secret: str = DEFAULT_JWT_SECRET,
    issued_at: Optional[int] = None,
) -> str:
    """Issue a signed HS256 JWT encoding worker identity, principal delegation, and scopes."""
    now = int(time.time()) if issued_at is None else int(issued_at)
    payload: dict[str, Any] = {
        "sub": worker_id,
        "worker_id": worker_id,
        "principal": principal,
        "scopes": list(scopes),
        "iat": now,
        "exp": now + int(ttl),
    }
    token = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)
    return token if isinstance(token, str) else token.decode("utf-8")


def verify_credential(token: str, secret: str = DEFAULT_JWT_SECRET) -> dict[str, Any]:
    """Verify JWT signature and expiry; raise typed CredentialExpired or InvalidCredential."""
    if not token or not isinstance(token, str):
        raise InvalidCredential("Missing or malformed worker credential.")
    try:
        claims = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise CredentialExpired(
            "Worker identity JWT has expired; rotate_credential is required."
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise InvalidCredential(f"Worker identity JWT is invalid: {exc}") from exc

    if "worker_id" not in claims or "scopes" not in claims:
        raise InvalidCredential("Worker credential missing required worker_id or scopes claims.")
    return claims
