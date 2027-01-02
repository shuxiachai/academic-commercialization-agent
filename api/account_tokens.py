"""Programmatic access tokens for signed-in accounts, off by default.

An account holder can create up to ten personal access tokens from a signed-in
session (`POST /api/auth/tokens`) so a script or agent can read runs or start
assessments without holding the account's password.

Security boundaries:
- Off unless ``ACCOUNT_TOKENS=1`` (read dynamically, never at import time).
- Fixed ``aca_`` prefix with 32 random bytes; shown once at creation, stored
  only as a SHA-256 hash. An ``aca_`` bearer value is never looked up as a
  session, and a session token is never looked up here.
- Centralized allowlist (``allows``) enforced before routing for every path
  under ``/api/``, so newly added routes stay closed to tokens by default.
- Never grants administrator rights, operator-funded runs, or free trials.
- All tokens of an account end wherever its sessions end, and on password
  change (unlike the calling session) and backup restoration.
"""
from __future__ import annotations

import os
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from api import accounts

TOKEN_PREFIX = "aca_"
TOKEN_BYTES = 32
MAX_TOKENS_PER_ACCOUNT = 10
MAX_NAME_LENGTH = 100
#: Far above any real use; it keeps the number inside what the database can store.
MAX_DAILY_LIMIT = 1_000_000
Permission = Literal["read", "run"]
PERMISSIONS: tuple[Permission, ...] = ("read", "run")

_RUN_ID_SEGMENT = r"[^/]+"
_RUN_READ_RE = re.compile(rf"^/api/runs/{_RUN_ID_SEGMENT}(?:/[^/]+)*$")
_RUN_RESUME_RE = re.compile(rf"^/api/runs/{_RUN_ID_SEGMENT}/resume$")
_RUN_SINGLE_RE = re.compile(rf"^/api/runs/{_RUN_ID_SEGMENT}$")


class TokenLimitReached(ValueError):
    """The account already holds MAX_TOKENS_PER_ACCOUNT active access tokens."""


class InvalidTokenInput(ValueError):
    """Invalid token name, permission, expiry, or daily limit."""


@dataclass(frozen=True)
class TokenRecord:
    """Stored metadata for an access token (never the raw token or its hash)."""

    id: int
    name: str
    last_four: str
    permission: Permission
    created_at: int
    expires_at: int | None
    last_used_at: int | None
    #: Runs it may start or resume per UTC day; None for no limit of its own.
    daily_limit: int | None = None


@dataclass(frozen=True)
class AuthenticatedToken:
    """A validated access token with its owning account and permission scope."""

    user: accounts.User
    permission: Permission
    token_id: int
    name: str
    daily_limit: int | None = None


def enabled() -> bool:
    """Whether account access tokens are turned on right now (read dynamically)."""
    if not accounts.enabled():
        return False
    return (os.getenv("ACCOUNT_TOKENS") or "").strip().lower() in ("1", "true", "yes", "on")


def is_token_value(value: object) -> bool:
    """Whether a bearer string carries the access-token prefix."""
    return isinstance(value, str) and value.startswith(TOKEN_PREFIX)


def is_public_api_path(method: str, path: str) -> bool:
    """Public read-only ``/api/`` paths that need no sign-in and stay open."""
    if method != "GET":
        return False
    return path == "/api/samples" or path.startswith("/api/samples/") or path == "/api/site"


def is_shared_run_read(method: str, path: str) -> bool:
    """Run-capability read paths under ``/api/runs/{run_id}...`` that need no sign-in."""
    return method in ("GET", "HEAD") and bool(_RUN_READ_RE.fullmatch(path))


def allows(
    permission: Permission,
    method: str,
    path: str,
    query_params: Mapping[str, str] | None = None,
) -> bool:
    """Decide in one place whether a token with ``permission`` may call an ``/api/`` route.

    Allowlist only: every route not matched here answers 403 ``token_not_allowed``,
    so a route added later stays closed to tokens until explicitly listed.
    """
    if is_public_api_path(method, path):
        return True
    if method == "GET":
        if path in ("/api/runs", "/api/quota", "/api/receipts"):
            return True
        if _RUN_READ_RE.fullmatch(path):
            return True
        return False
    if permission != "run":
        return False
    if method == "POST":
        if path in ("/api/plan", "/api/runs"):
            return True
        if _RUN_RESUME_RE.fullmatch(path):
            return True
        return False
    if method == "DELETE" and _RUN_SINGLE_RE.fullmatch(path):
        if query_params is None:
            return False
        if hasattr(query_params, "getlist"):
            return query_params.getlist("intent") == ["cancel"]
        return query_params.get("intent") == "cancel"
    return False


def _clean_name(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidTokenInput("Token name must be a non-empty string.")
    name = value.strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        raise InvalidTokenInput(f"Token name must be 1 to {MAX_NAME_LENGTH} characters.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise InvalidTokenInput("Token name may not contain control characters.")
    return name


def _clean_permission(value: object) -> Permission:
    if value not in PERMISSIONS:
        raise InvalidTokenInput("Token permission must be 'read' or 'run'.")
    return value  # type: ignore[return-value]


def _clean_daily_limit(value: object, account_cap: int) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_DAILY_LIMIT:
        raise InvalidTokenInput(f"Token daily limit must be a whole number from 1 to {MAX_DAILY_LIMIT}.")
    if account_cap and value > account_cap:
        raise InvalidTokenInput(f"Token daily limit must not exceed the account's own {account_cap} a day.")
    return value


def _row_to_record(row) -> TokenRecord:
    return TokenRecord(
        id=int(row["id"]),
        name=row["name"],
        last_four=row["last_four"],
        permission=row["permission"],
        created_at=int(row["created_at"]),
        expires_at=int(row["expires_at"]) if row["expires_at"] is not None else None,
        last_used_at=int(row["last_used_at"]) if row["last_used_at"] is not None else None,
        daily_limit=row["daily_limit"],
    )


def create(
    user: accounts.User,
    *,
    name: object,
    permission: object,
    expires_at: int | None = None,
    daily_limit: int | None = None,
    account_daily_cap: int = 0,
    confirmed_password_hash: str | None = None,
    now: float | None = None,
) -> tuple[str, TokenRecord]:
    """Mint one access token for ``user`` and return ``(raw_token, record)``.

    The plaintext token is returned here once and never written to the database.
    When ``confirmed_password_hash`` is given, the insert transaction re-checks
    that the account is still enabled and its password hash has not changed
    since password confirmation. ``daily_limit`` may not exceed
    ``account_daily_cap``, the account's own allowance; 0 means it has none.
    """
    clean_name = _clean_name(name)
    clean_perm = _clean_permission(permission)
    clean_limit = _clean_daily_limit(daily_limit, account_daily_cap)
    stamp = int(now if now is not None else time.time())
    if expires_at is not None:
        if not isinstance(expires_at, int) or isinstance(expires_at, bool) or expires_at <= stamp:
            raise InvalidTokenInput("Token expiry must be in the future.")

    raw = f"{TOKEN_PREFIX}{secrets.token_urlsafe(TOKEN_BYTES)}"
    last_four = raw[-4:]
    hashed = accounts._token_hash(raw)

    with accounts._database() as db, db:
        if confirmed_password_hash is not None:
            account_row = db.execute(
                "SELECT password_hash, disabled FROM users WHERE id = ?",
                (user.id,),
            ).fetchone()
            if (
                account_row is None
                or account_row["disabled"]
                or account_row["password_hash"] != confirmed_password_hash
            ):
                raise accounts.AccountError("invalid_credentials", "The current password was not accepted.")
        db.execute(
            "DELETE FROM account_tokens WHERE user_id = ? AND expires_at IS NOT NULL AND expires_at <= ?",
            (user.id, stamp),
        )
        count = db.execute(
            "SELECT COUNT(*) FROM account_tokens WHERE user_id = ?",
            (user.id,),
        ).fetchone()[0]
        if count >= MAX_TOKENS_PER_ACCOUNT:
            raise TokenLimitReached(f"An account can hold at most {MAX_TOKENS_PER_ACCOUNT} access tokens.")
        cursor = db.execute(
            "INSERT INTO account_tokens (user_id, token_hash, name, last_four, permission, created_at, expires_at, last_used_at, "
            "daily_limit) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
            (user.id, hashed, clean_name, last_four, clean_perm, stamp, expires_at, clean_limit),
        )
        token_id = int(cursor.lastrowid)
    return raw, TokenRecord(
        id=token_id,
        name=clean_name,
        last_four=last_four,
        permission=clean_perm,
        created_at=stamp,
        expires_at=expires_at,
        last_used_at=None,
        daily_limit=clean_limit,
    )


def list_for_user(user: accounts.User, *, now: float | None = None) -> list[TokenRecord]:
    """List active access tokens for ``user`` (newest first), without token secrets."""
    stamp = int(now if now is not None else time.time())
    with accounts._database() as db, db:
        db.execute(
            "DELETE FROM account_tokens WHERE user_id = ? AND expires_at IS NOT NULL AND expires_at <= ?",
            (user.id, stamp),
        )
        rows = db.execute(
            "SELECT id, name, last_four, permission, created_at, expires_at, last_used_at, daily_limit "
            "FROM account_tokens WHERE user_id = ? ORDER BY created_at DESC, id DESC",
            (user.id,),
        ).fetchall()
    return [_row_to_record(row) for row in rows]


def revoke(user: accounts.User, token_id: int) -> bool:
    """Immediately delete one access token belonging to ``user``."""
    with accounts._database() as db, db:
        return db.execute(
            "DELETE FROM account_tokens WHERE id = ? AND user_id = ?",
            (token_id, user.id),
        ).rowcount > 0


def authenticate(token: object, *, now: float | None = None) -> AuthenticatedToken | None:
    """Validate an ``aca_`` bearer token and update its ``last_used_at`` timestamp.

    Returns None when tokens are disabled, the value lacks the ``aca_`` prefix,
    the token is unknown/expired/revoked, or the owning account is disabled.
    """
    if not enabled() or not is_token_value(token) or len(token) > 128:
        return None
    stamp = int(now if now is not None else time.time())
    try:
        with accounts._database() as db:
            row = db.execute(
                "SELECT t.id AS token_id, t.name, t.token_hash, t.permission, t.expires_at, t.last_used_at, t.daily_limit, "
                "u.id, u.email, u.disabled, u.verified_at, u.notify_done "
                "FROM account_tokens t JOIN users u ON u.id = t.user_id "
                "WHERE t.token_hash = ?",
                (accounts._token_hash(token),),
            ).fetchone()
            if row is None or row["disabled"]:
                return None
            if row["expires_at"] is not None and row["expires_at"] <= stamp:
                with db:
                    db.execute("DELETE FROM account_tokens WHERE token_hash = ?", (row["token_hash"],))
                return None
            if row["permission"] not in PERMISSIONS:
                return None
            if row["last_used_at"] != stamp:
                with db:
                    db.execute(
                        "UPDATE account_tokens SET last_used_at = ? WHERE token_hash = ?",
                        (stamp, row["token_hash"]),
                    )
            user = accounts.User(
                id=row["id"],
                email=row["email"],
                verified=row["verified_at"] is not None,
                notify_done=bool(row["notify_done"]),
            )
            return AuthenticatedToken(user=user, permission=row["permission"], token_id=int(row["token_id"]),
                                      name=row["name"], daily_limit=row["daily_limit"])
    except accounts.AccountError:
        return None
