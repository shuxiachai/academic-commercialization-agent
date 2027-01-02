"""Send a signed request to an account's own address when one of its assessments ends.

The email when a run ends (api/notices.py) is for a person; this is the same
for a program, which would otherwise have to ask again and again. Off unless
``ACCOUNT_WEBHOOKS=1``, and it needs ``PUBLIC_URL`` for the link it sends.

An account keeps one address. Its signing secret is shown once and kept
sealed, like the saved API keys (api/account_keys.py); one that can no longer
be opened sends nothing. The row goes wherever the account's access tokens go.

Every way a run ends is told: completed, failed, cancelled, over the time
limit, and stopped by a restart of the server, which counts as failed. The
request says which run ended and how, links to its result, and nothing else.
It is signed as Standard Webhooks describes, so that receivers can use a
ready-made library.

The address is typed in by a user, and the server calls it. Without the rules
in `_parse` and `_checked` it could be made to call machines inside its own
network. They hold when the address is saved and again before every try, and
the connection goes to the IP address that was checked, never to the name: a
second look-up can give another answer. The certificate is still checked
against the name.

A run is looked for as the email is: a round over the newest run directories,
with a marker file (.webhook) in each that is decided. A run that ended while
the account had no address, or another one, is marked too, so an address set
later is not told about old runs. The marker also counts the tries, and is
written before the request: a server that stops in the middle can lose a try,
and can never make a fourth one.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from cryptography.fernet import Fernet, InvalidToken

from api import account_keys, accounts, mail, notices, runs

_LOGGER = logging.getLogger(__name__)

MAX_ADDRESS_LENGTH = 500
SECRET_PREFIX = "whsec_"
_SECRET_BYTES = 32
# One try, from looking the name up to the answer's status line. A limit for
# each read isn't enough: a server can answer one byte at a time.
TRY_SECONDS = 10
# How long to wait after the first and the second try; there is no fourth.
WAITS = (timedelta(minutes=1), timedelta(minutes=10))
MAX_TRIES = len(WAITS) + 1
MAX_AT_ONCE = 5
_MARKER = ".webhook"
_WAITING = "waiting"
# A look-up cannot be interrupted, so one that outlives its try keeps its
# thread. They get threads of their own: asyncio's default ones also run the
# maintenance stages, the check for runs over their time limit among them.
# More than MAX_AT_ONCE, so that a few stuck ones don't use up the next tries.
_LOOKUPS = ThreadPoolExecutor(max_workers=4 * MAX_AT_ONCE, thread_name_prefix="webhook-lookup")
# Look-ups for an address being saved, apart from those above: whoever saves
# slow names must not use up the tries of other accounts.
_SAVE_LOOKUPS = ThreadPoolExecutor(max_workers=MAX_AT_ONCE, thread_name_prefix="webhook-save")
_saving: set[int] = set()       # the accounts with such a look-up going
_ENDED = runs._STOPPED_STATES | {"completed"}


class LookUpBusy(Exception):
    """The account's last address is still being looked up."""


class AddressRefused(ValueError):
    """The address breaks a rule. The text never says what its name was looked up to."""


@dataclass(frozen=True)
class Webhook:
    """An account's address, and when it was last tried with what result. Never the secret."""

    id: int
    address: str
    created_at: int
    last_tried_at: int | None
    last_result: str | None
    last_status: int | None


@dataclass(frozen=True)
class _Try:
    """One request that may be sent now; the marker counts it already."""

    run_dir: Path
    user_id: int
    webhook: Webhook
    key: bytes
    state: str
    ended: datetime
    number: int


def enabled() -> bool:
    """Whether accounts can have an address right now (read dynamically)."""
    return (accounts.enabled()
            and (os.getenv("ACCOUNT_WEBHOOKS") or "").strip().lower() in ("1", "true", "yes", "on")
            and mail.public_url() is not None)


# ── The address ────────────────────────────────────────────────────────────

def _parse(address: object) -> tuple[str, bytes]:
    """The host name and the path of an allowed address; AddressRefused for any other.

    Read by the library that sends the request, and the request is built from
    these parts, so there is no second reading that could see another host.
    """
    if not isinstance(address, str) or len(address) > MAX_ADDRESS_LENGTH:
        raise AddressRefused(f"The address may have at most {MAX_ADDRESS_LENGTH} characters.")
    try:
        url = httpx.URL(address)
        # Reading the name decodes it, which fails for one that is not valid Punycode.
        host = url.host
    except (httpx.InvalidURL, UnicodeError):
        raise AddressRefused("This is not a web address.") from None
    if url.scheme != "https" or not host:
        raise AddressRefused("The address has to start with https://.")
    if url.port not in (None, 443):
        raise AddressRefused("The address has to use port 443.")
    if url.userinfo:
        raise AddressRefused("The address may not contain a user name or password.")
    return url.raw_host.decode("ascii"), url.raw_path


def _look_up(host: str) -> list[str]:
    """The IPv4 addresses `host` leads to. IPv6 is left out: some of its
    addresses stand for an internal IPv4 address and `is_global` still says yes."""
    try:
        found = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    return list(dict.fromkeys(entry[4][0] for entry in found))


def _checked(found: list[str]) -> str:
    """The IP address to connect to, when every one the name leads to is public."""
    parsed = [ipaddress.IPv4Address(value) for value in found]
    if not parsed or not all(ip.is_global and not ip.is_multicast for ip in parsed):
        raise AddressRefused("The address has to lead to public IPv4 addresses only.")
    return found[0]


async def check_address(user: accounts.User, address: object) -> None:
    """Raise AddressRefused unless requests may be sent to `address`.

    One look-up at a time for each account, counted until its thread is free
    and not only until this gives up waiting: LookUpBusy otherwise.
    """
    host, _ = _parse(address)
    if user.id in _saving:
        raise LookUpBusy
    _saving.add(user.id)
    look_up = _SAVE_LOOKUPS.submit(_look_up, host)
    look_up.add_done_callback(lambda _: _saving.discard(user.id))
    try:
        async with asyncio.timeout(TRY_SECONDS):
            found = await asyncio.wrap_future(look_up)
    except TimeoutError:
        found = []
    _checked(found)


# ── What is kept ───────────────────────────────────────────────────────────

def save(user: accounts.User, address: str, *, confirmed_password_hash: str, now: float | None = None) -> str:
    """Keep `address` for `user` instead of any earlier one; return its new secret, this once.

    The caller has checked the address and the password. The account is read
    again in the same step, because a look-up takes time: a password or an
    email address that changed meanwhile has just removed the old row, and
    must not find a new one.
    """
    key = secrets.token_bytes(_SECRET_BYTES)
    sealed = Fernet(account_keys._secret()).encrypt(key).decode("ascii")
    with accounts._email_database() as db:
        row = db.execute("SELECT email, password_hash, disabled, verified_at FROM users WHERE id = ?",
                         (user.id,)).fetchone()
        if (row is None or row["disabled"] or row["verified_at"] is None or row["email"] != user.email
                or row["password_hash"] != confirmed_password_hash):
            raise accounts.AccountError("invalid_credentials", "The current password was not accepted.")
        # A new row, not a changed one: its number tells a run's marker that the address is another one.
        db.execute("DELETE FROM account_webhooks WHERE user_id = ?", (user.id,))
        db.execute("INSERT INTO account_webhooks (user_id, address, sealed_secret, created_at) VALUES (?, ?, ?, ?)",
                   (user.id, address, sealed, int(time.time() if now is None else now)))
    return SECRET_PREFIX + base64.b64encode(key).decode("ascii")


def _row(user_id: int):
    with accounts._database() as db:
        return db.execute("SELECT * FROM account_webhooks WHERE user_id = ?", (user_id,)).fetchone()


def _webhook(row) -> Webhook:
    return Webhook(id=row["id"], address=row["address"], created_at=row["created_at"],
                   last_tried_at=row["last_tried_at"], last_result=row["last_result"], last_status=row["last_status"])


def load(user: accounts.User) -> Webhook | None:
    """`user`'s address, or None."""
    row = _row(user.id)
    return None if row is None else _webhook(row)


def remove(user: accounts.User) -> bool:
    """Forget `user`'s address and secret. True if there was one."""
    with accounts._database() as db, db:
        return db.execute("DELETE FROM account_webhooks WHERE user_id = ?", (user.id,)).rowcount > 0


def _opened(row) -> bytes | None:
    """The signing key, or None when the sealing secret was changed or lost."""
    try:
        return Fernet(account_keys._secret()).decrypt(row["sealed_secret"].encode("ascii"))
    except (InvalidToken, UnicodeError, ValueError):
        return None


def _note_result(webhook: Webhook, result: str, status: int | None) -> None:
    """Say on the account when its address was tried. An address replaced meanwhile is another row."""
    with accounts._database() as db, db:
        db.execute("UPDATE account_webhooks SET last_tried_at = ?, last_result = ?, last_status = ? WHERE id = ?",
                   (int(time.time()), result, status, webhook.id))


# ── The marker ─────────────────────────────────────────────────────────────

def _read_marker(run_dir: Path) -> dict | None:
    """The run's marker; None without one. One that cannot be read counts as decided."""
    try:
        marker = json.loads((run_dir / _MARKER).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return marker if isinstance(marker, dict) else {}


def _mark(run_dir: Path, outcome: str, **facts: object) -> bool:
    """Write the marker, whole or not at all. False, and logged, when it cannot be written."""
    path = run_dir / _MARKER
    partial = run_dir / f"{_MARKER}.partial"
    try:
        partial.write_text(json.dumps({"outcome": outcome, "at": datetime.now(UTC).isoformat(), **facts}),
                           encoding="utf-8")
        os.replace(partial, path)
    except OSError as exc:
        _LOGGER.warning("Webhook marker for %s not written: %s", run_dir.name, type(exc).__name__)
        return False
    return True


# ── Which runs, and when ───────────────────────────────────────────────────

def _candidates(now: datetime) -> list[Path]:
    """Recent runs that are not decided, or whose next try is due; newest first."""
    found = []
    for run_dir in runs.run_directories():
        started = notices._started(run_dir.name)
        if started is not None and now - started > notices._LOOKBACK:
            break
        marker = _read_marker(run_dir)
        if marker is None or (marker.get("outcome") == _WAITING and now.timestamp() >= marker["next_at"]):
            found.append(run_dir)
    return found


def _end_of(run_id: str, now: datetime) -> tuple[str, datetime, datetime] | None:
    """How a run ended, when, and the time its age counts from. None while it is going.

    Two kinds of run leave no record of their end. One that a restart stopped
    ended by the server's start, the nearest time known. Its age counts from
    its own start, as for the email, so that another restart doesn't make it
    young again. One whose worker was killed while this server ran has ended
    since the last round, and its page says failed.
    """
    started = notices._started(run_id)
    if started is None:
        return None
    # The page's state first: a worker writes its record before it exits.
    state = None if runs._started_before_server(run_id) else runs.get_state(run_id)["state"]
    record = runs.terminal_record(run_id)
    if record is not None:
        return record.state, record.ended_at, record.ended_at
    if state in _ENDED:
        return state, now, now
    if state is None and runs.restart_failure(run_id) is not None:
        return "failed", runs._SERVER_STARTED_AT, started
    return None


def _claim(run_dir: Path, now: datetime) -> _Try | None:
    """Decide about one run: a try, already counted in the marker, or None.

    Everything is read again here, just before the request: the address may
    have been removed or replaced since the last try, or since this round began.
    """
    run_id = run_dir.name
    try:
        owner = runs.owner_of(run_id)
    except runs.OwnerMarkerUnreadable:
        return None
    user_id = notices._user_id(owner) if accounts.is_user_owner(owner) else None
    if user_id is None:
        return None
    marker = _read_marker(run_dir)
    if marker is None:
        end = _end_of(run_id, now)
        if end is None:
            return None
        state, ended, since = end
        tries, webhook_id = 0, None
    else:
        state, ended = marker["state"], datetime.fromisoformat(marker["ended_at"])
        since, tries, webhook_id = ended, marker["tries"], marker["webhook"]
    if now - since > notices.WINDOW:
        _mark(run_dir, "stale", state=state)
        return None
    row = _row(user_id)
    if row is None or row["created_at"] > ended.timestamp() or webhook_id not in (None, row["id"]):
        _mark(run_dir, "no_address", state=state)
        return None
    if tries >= MAX_TRIES:
        _mark(run_dir, "failed", state=state)
        return None
    key = _opened(row)
    if key is None:
        _LOGGER.warning("Webhook secret of account %d cannot be opened; nothing sent for %s", user_id, run_id)
        _mark(run_dir, "no_secret", state=state)
        return None
    wait = WAITS[tries] if tries < len(WAITS) else timedelta()
    next_at = now + timedelta(seconds=TRY_SECONDS) + wait
    if not _mark(run_dir, _WAITING, state=state, ended_at=ended.isoformat(), webhook=row["id"], tries=tries + 1,
                 next_at=next_at.timestamp()):
        return None
    return _Try(run_dir=run_dir, user_id=user_id, webhook=_webhook(row), key=key, state=state, ended=ended,
                number=tries + 1)


# ── The request ────────────────────────────────────────────────────────────

def _body(run_id: str, state: str, ended: datetime) -> bytes:
    return json.dumps({
        "type": "assessment.ended",
        "timestamp": ended.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data": {"run_id": run_id, "state": state, "result_url": f"{mail.public_url()}/api/runs/{run_id}/result"},
    }, separators=(",", ":")).encode("utf-8")


def _signature(key: bytes, message_id: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(key, f"{message_id}.{timestamp}.".encode("ascii") + body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")


@functools.lru_cache(maxsize=1)
def _tls() -> ssl.SSLContext:
    return httpx.create_ssl_context(trust_env=False)


async def _post(address: str, key: bytes, message_id: str, body: bytes) -> int:
    """Check the address, send one request to what was checked, and return the answer's status.

    The transport is used without httpx's client, and a new one each time.
    The client logs the whole address of every request, and it is what would
    follow redirects and read proxy settings. A connection kept for the next
    request would be found by its IP address, and so could serve another name
    whose certificate nobody checked.
    """
    host, path = _parse(address)
    address_ip = _checked(await asyncio.wrap_future(_LOOKUPS.submit(_look_up, host)))
    timestamp = str(int(time.time()))
    request = httpx.Request(
        "POST", httpx.URL(scheme="https", host=address_ip, raw_path=path), content=body,
        headers={"Host": host, "Content-Type": "application/json", "Connection": "close",
                 "webhook-id": message_id, "webhook-timestamp": timestamp,
                 "webhook-signature": _signature(key, message_id, timestamp, body)},
        extensions={"sni_hostname": host})
    async with httpx.AsyncHTTPTransport(verify=_tls(), trust_env=False) as transport:
        response = await transport.handle_async_request(request)
        await response.aclose()         # the body is not read
        return response.status_code


async def _result(attempt: _Try) -> tuple[str, int | None]:
    """Make one try and name its result: a word for the account and the log, and the status if there is one."""
    body = _body(attempt.run_dir.name, attempt.state, attempt.ended)
    try:
        async with asyncio.timeout(TRY_SECONDS):
            status = await _post(attempt.webhook.address, attempt.key, attempt.run_dir.name, body)
    except AddressRefused:
        return "address_refused", None
    except TimeoutError:
        return "timed_out", None
    except (httpx.HTTPError, OSError):
        return "no_connection", None
    return ("received" if 200 <= status <= 299 else "not_accepted"), status


def _finish(attempt: _Try, result: str, status: int | None) -> None:
    if result == "received":
        _mark(attempt.run_dir, "sent", state=attempt.state)
    # Warnings are what the service's log shows unless the operator sets it up for more.
    _LOGGER.log(logging.INFO if result == "received" else logging.WARNING,
                "Webhook of account %d for %s, try %d: %s%s", attempt.user_id, attempt.run_dir.name,
                attempt.number, result, "" if status is None else f" ({status})")
    _note_result(attempt.webhook, result, status)


async def send_round(*, now: datetime | None = None) -> None:
    """Tell every address what is due for it now, at most MAX_AT_ONCE requests at a time.

    `now` stands in for the clock, in tests.
    """
    if not enabled():
        return
    gate = asyncio.Semaphore(MAX_AT_ONCE)

    async def handle(run_dir: Path) -> None:
        async with gate:
            try:
                attempt = await asyncio.to_thread(_claim, run_dir, now or datetime.now(UTC))
                if attempt is not None:
                    await asyncio.to_thread(_finish, attempt, *await _result(attempt))
            except Exception:  # noqa: BLE001 - one run's fault must not cost the others their request
                _LOGGER.exception("Webhook for %s failed", run_dir.name)

    await asyncio.gather(*map(handle, await asyncio.to_thread(_candidates, now or datetime.now(UTC))))
