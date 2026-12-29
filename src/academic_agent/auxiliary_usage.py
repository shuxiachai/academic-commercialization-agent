"""Operation-local helper observations, separate from Crew and terminal v1.

This is accounting, never admission or retry authority. A pending call may
have spent. SDK counters are a lower bound: project and SDK retries are hidden.
Only fixed categories, plain model names from known vendors and validated
numbers cross this boundary. No prompt, response, endpoint, credential or
exception is saved.

Beside the ledger, a process-local watch keeps the newest outcomes of helper
calls made on the deployment's own key, for the operator's console and the
alert channel. It is memory only and is never written anywhere.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import logging
import math
import os
from pathlib import Path
import threading
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from academic_agent.byok_model import BYOK_MODEL_PATTERN
from academic_agent.token_usage import price_for

FILE_NAME = "auxiliary_usage.json"
MAX_BYTES = 256_000
MAX_CALLS = 256
# The operator's view of helper calls made on the deployment's own key. Kept
# in memory only, like api.alerts: a restart forgets it, and so a problem that
# outlives a restart is reported once more. A call made with an account's own
# credentials is not counted; its failure belongs to that account's page.
HELPER_RECENT_CALLS = 20
HELPER_FAILURE_STREAK = 5
# How a settled call ended. The last four are answers that arrived and were
# billed, but not as asked for, and count as failures (record_helper_call):
# - answer_empty: no text, and the model ended the answer itself (or a filter
#   did, or the provider gave no reason);
# - answer_empty_at_limit: no text, stopped at the output limit. What a model
#   that spends the limit on thinking leaves;
# - answer_cut: some text, stopped at the output limit;
# - answer_refused: the model declined to answer (stop reason refusal); any
#   partial text was discarded.
# Before 2026-12-26 the first three were "returned". Records are read by the same
# schema version: old values keep their meaning and only new ones were added.
# A build from before then reads a record holding a new value as unreadable.
Outcome = Literal["returned", "call_failed", "response_invalid",
                  "answer_empty", "answer_empty_at_limit", "answer_cut", "answer_refused"]
Stage = Literal["search_planning", "translation", "heading_translation", "synonyms", "language_helper", "pdf_extraction"]
MODELS = {
    "deepseek-chat": "deepseek", "deepseek-reasoner": "deepseek",
    "deepseek-v4-flash": "deepseek", "qwen3.5-plus": "qwen",
    "qwen3.7-plus": "qwen", "qwen3.8-max": "qwen", "qwen3.8-27b": "qwen",
    "gpt-4o": "openai", "gpt-4o-mini": "openai", "gpt-4.1": "openai",
    "gpt-4.1-mini": "openai", "claude-sonnet-5": "anthropic",
    "claude-opus-4": "anthropic", "claude-sonnet-4": "anthropic", "claude-haiku-4": "anthropic",
}
# The public deployment rotates through Model Studio's free-quota models, so
# an exact list went stale with every switch and helper calls on the new
# model were recorded as unknown with no tokens. A vendor prefix decides the
# token convention (only Anthropic's counters are disjoint), which is all the
# ledger needs from the name. Longest prefix first is not needed: none nests.
_VENDOR_PREFIXES = (
    ("qwen", "qwen"), ("deepseek", "deepseek"), ("gpt-", "openai"), ("claude", "anthropic"),
)


def provider_for(model) -> str | None:
    """Vendor convention for `model`, or None when the name is not admitted.

    A name that is not a plain identifier never reaches the ledger: a raw
    string that failed resolution upstream can carry a path or a secret.
    """
    if not isinstance(model, str) or not BYOK_MODEL_PATTERN.fullmatch(model):
        return None
    if model in MODELS:
        return MODELS[model]
    return next((vendor for prefix, vendor in _VENDOR_PREFIXES if model.startswith(prefix)), None)


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Tokens(_Strict):
    prompt_tokens: int = Field(ge=0, le=10**12)
    completion_tokens: int = Field(ge=0, le=10**12)
    cached_prompt_tokens: int = Field(default=0, ge=0, le=10**12)
    cache_creation_tokens: int = Field(default=0, ge=0, le=10**12)


class Call(_Strict):
    sequence: int = Field(ge=0, lt=MAX_CALLS)
    stage: Stage
    unit: Literal["http_attempt", "llm_invocation"]
    model: str | None = None
    state: Literal["pending", "settled"] = "pending"
    outcome: Outcome | None = None
    # The provider's answer code when there was an answer, and only the
    # number: its message can echo input and is never kept.
    http_status: int | None = Field(default=None, ge=100, le=599)
    tokens: Tokens | None = None

    @model_validator(mode="after")
    def facts(self):
        if self.model is not None and provider_for(self.model) is None:
            raise ValueError("Unknown model identity")
        if (self.state == "pending") != (self.outcome is None):
            raise ValueError("Invalid settlement")
        if self.http_status is not None and self.state != "settled":
            raise ValueError("Invalid HTTP status")
        if (self.stage == "pdf_extraction") != (self.unit == "llm_invocation"):
            raise ValueError("Invalid invocation unit")
        if self.state == "pending" and self.tokens is not None:
            raise ValueError("Pending usage is unavailable")
        if self.tokens is not None:
            if self.model is None:
                raise ValueError("Unknown token convention")
            if provider_for(self.model) != "anthropic" and (
                self.tokens.cached_prompt_tokens > self.tokens.prompt_tokens
                or self.tokens.cache_creation_tokens != 0
            ):
                raise ValueError("Invalid cache counters")
        return self


def unavailable(state="not_recorded") -> dict:
    return {
        "schema_version": 1, "record_state": state, "coverage": "unavailable",
        "accounting_scope": "auxiliary_llm", "end_to_end_cost_complete": False,
        "call_count": None, "provider_attempt_count": None, "total_tokens": None,
        "observed_tokens": None, "observed_cost_usd": None, "cost_complete": False,
        "calls": [], "pdf_reference": None,
    }


class Ledger(_Strict):
    schema_version: int = Field(default=1, ge=1, le=1)
    storage_failed: bool = False
    operation_complete: bool = False
    calls: list[Call] = Field(default_factory=list, max_length=MAX_CALLS)
    # The API freezes only this independent PDF ledger, not the parent's
    # helper calls, before child launch. No paper/run capability is published.
    pdf_reference: dict | None = None

    @model_validator(mode="after")
    def unique_calls(self):
        if [c.sequence for c in self.calls] != list(range(len(self.calls))):
            raise ValueError("Invalid call sequence")
        if self.pdf_reference is not None:
            validate_reference(self.pdf_reference)
        return self


def validate_reference(value: dict) -> dict | None:
    if set(value) != {"relation", "observation"} or value["relation"] != "reference_only":
        raise ValueError("Invalid PDF reference")
    obs = value["observation"]
    if obs is None:
        return None
    # Persist the strict source ledger, not an arbitrary nested public dict.
    if not isinstance(obs, dict) or obs.get("pdf_reference") is not None:
        raise ValueError("Invalid PDF observation")
    ledger = Ledger.model_validate(obs)
    if len(ledger.calls) > 1 or any(c.stage != "pdf_extraction" for c in ledger.calls):
        raise ValueError("Not a PDF observation")
    return ledger.model_dump()


def _cost(call: Call) -> float | None:
    if call.tokens is None or call.model is None:
        return None
    price = price_for(call.model, allow_env_override=False)
    if price is None:
        return None
    t = call.tokens
    prompt = t.prompt_tokens if provider_for(call.model) == "anthropic" else t.prompt_tokens - t.cached_prompt_tokens
    amount = (prompt * price.input + t.cached_prompt_tokens * price.cached
              + t.cache_creation_tokens * price.input * 1.25 + t.completion_tokens * price.output) / 1_000_000
    return round(amount, 6) if math.isfinite(amount) and amount >= 0 else None


def project(ledger: Ledger) -> dict:
    result = unavailable("write_failed" if ledger.storage_failed else "recorded")
    rows = []
    for call in ledger.calls:
        tokens = call.tokens
        total = None if tokens is None else tokens.prompt_tokens + tokens.completion_tokens
        if total is not None and provider_for(call.model) == "anthropic":
            total += tokens.cached_prompt_tokens + tokens.cache_creation_tokens
        price = price_for(call.model, allow_env_override=False) if call.model else None
        rows.append({
            **call.model_dump(), "provider_attempt_count": 1 if call.unit == "http_attempt" else None,
            "total_tokens": total, "observed_cost_usd": _cost(call),
            "price_basis": price.basis if price else None,
        })
    complete = (ledger.operation_complete and not ledger.storage_failed
                and all(c.state == "settled" and c.tokens is not None and c.unit == "http_attempt" for c in ledger.calls))
    observed = [r["total_tokens"] for r in rows if r["total_tokens"] is not None]
    costs = [r["observed_cost_usd"] for r in rows if r["observed_cost_usd"] is not None]
    result.update(
        coverage="complete" if complete else "partial" if ledger.operation_complete else "pending",
        call_count=len(rows),
        provider_attempt_count=len(rows) if all(c.unit == "http_attempt" for c in ledger.calls) else None,
        total_tokens=sum(observed) if complete else None,
        observed_tokens=sum(observed) if observed or complete else None,
        observed_cost_usd=round(sum(costs), 6) if costs or complete and not rows else None,
        cost_complete=complete and len(costs) == len(rows), calls=rows,
    )
    if ledger.pdf_reference is not None:
        saved = validate_reference(ledger.pdf_reference)
        result["pdf_reference"] = {"relation": "reference_only", "observation":
                                   project(Ledger.model_validate(saved)) if saved is not None else unavailable()}
    return result


def read_ledger(path: Path) -> Ledger | None:
    """Bounded read; absence is distinct from malformed/unavailable storage."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_BYTES:
        raise ValueError("Auxiliary record too large")
    raw = json.loads(data)
    if not isinstance(raw, dict) or type(raw.get("schema_version")) is not int:
        raise ValueError("Invalid auxiliary schema")
    return Ledger.model_validate(raw)


def reconcile(first: Ledger | None, second: Ledger | None) -> Ledger | None:
    """Join immutable call facts by sequence, never add duplicate snapshots.

    A status fallback may be newer than a pending sidecar after a failed
    replacement. Conflicting finalized facts are unreadable, not a maximum
    invented from two different observations. No read writes either source.
    """
    if first is None or second is None:
        value = first if first is not None else second
        return value.model_copy(deep=True) if value is not None else None
    result = first.model_copy(deep=True)
    for incoming in second.calls:
        if incoming.sequence == len(result.calls):
            result.calls.append(incoming.model_copy(deep=True))
            continue
        saved = result.calls[incoming.sequence]
        if (saved.stage, saved.unit, saved.model) != (incoming.stage, incoming.unit, incoming.model):
            raise ValueError("Conflicting auxiliary call identity")
        if saved.state == incoming.state == "settled" and saved != incoming:
            raise ValueError("Conflicting auxiliary settlement")
        if saved.state == "pending" and incoming.state == "settled":
            result.calls[incoming.sequence] = incoming.model_copy(deep=True)
    if first.pdf_reference is not None and second.pdf_reference is not None and first.pdf_reference != second.pdf_reference:
        raise ValueError("Conflicting auxiliary PDF association")
    result.pdf_reference = copy.deepcopy(first.pdf_reference if first.pdf_reference is not None else second.pdf_reference)
    result.storage_failed = first.storage_failed or second.storage_failed
    result.operation_complete = any(
        value.operation_complete and len(value.calls) == len(result.calls) for value in (first, second)
    )
    return Ledger.model_validate(result.model_dump())


def read_observation(path: Path, *, fallback=None) -> Ledger | None:
    failed = False
    try:
        primary = read_ledger(path)
    except (OSError, ValueError, TypeError, RecursionError):
        primary, failed = None, True
    secondary = None
    if fallback is not None:
        try:
            secondary = Ledger.model_validate(fallback)
        except (ValueError, TypeError, RecursionError):
            failed = True
    result = reconcile(primary, secondary)
    if result is None:
        if failed:
            raise ValueError("Auxiliary observations unavailable")
        return None
    if failed or (primary is None and secondary is not None):
        result.storage_failed = True
    return result


def read_summary(path: Path, *, storage_failed=False, fallback=None) -> dict:
    try:
        ledger = read_observation(path, fallback=fallback)
        if ledger is None:
            return unavailable("write_failed" if storage_failed is True else "not_recorded")
        ledger.storage_failed |= storage_failed is True
        return project(ledger)
    except (OSError, ValueError, TypeError, RecursionError):
        return unavailable("unreadable")


def run_reference(directory: Path) -> dict | None:
    """Resume copies only the reconciled association, not the parent's calls."""
    fallback = None
    try:
        with (directory / "status.json").open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) <= MAX_BYTES:
            status = json.loads(raw)
            if isinstance(status, dict):
                fallback = status.get("auxiliary_usage_snapshot")
    except (OSError, ValueError, TypeError, RecursionError):
        pass  # The independent sidecar may still have a valid association.
    try:
        ledger = read_observation(directory / FILE_NAME, fallback=fallback)
        return copy.deepcopy(ledger.pdf_reference) if ledger is not None else None
    except (OSError, ValueError, TypeError, RecursionError):
        return {"relation": "reference_only", "observation": Ledger(storage_failed=True).model_dump()}


def encode_handoff(snapshot: dict) -> str:
    """Bounded parent-to-worker facts, not credentials or a new billing input.

    API launch has no helper calls yet and at most one PDF invocation reference.
    Keeping this tiny strict envelope in argv survives failure of the *first*
    auxiliary publication without adding another required disk write or gate.
    """
    ledger = Ledger.model_validate(snapshot)
    if ledger.calls:
        raise ValueError("Initial auxiliary handoff contains worker calls")
    value = json.dumps(ledger.model_dump(), ensure_ascii=True, separators=(",", ":"))
    if len(value) > 8192:
        raise ValueError("Auxiliary handoff too large")
    return value


def decode_handoff(value: str | None) -> dict | None:
    if value is None:
        return None
    try:
        if len(value) > 8192:
            raise ValueError("Auxiliary handoff too large")
        data = json.loads(value)
        encode_handoff(data)
        return data
    except (ValueError, TypeError, RecursionError):
        return Ledger(storage_failed=True).model_dump()


@dataclass
class _HelperCallWatch:
    failures: deque = field(default_factory=lambda: deque(maxlen=HELPER_RECENT_CALLS))
    streak: int = 0
    alerting: bool = False
    last_failure_at: datetime | None = None
    last_failure_status: int | None = None
    last_failure_outcome: str | None = None


_helper_watch = _HelperCallWatch()
_helper_watch_lock = threading.Lock()


def _valid_status(value) -> int | None:
    return value if type(value) is int and 100 <= value <= 599 else None


def record_helper_call(outcome: Outcome, http_status=None) -> None:
    """Remember one helper call made on the deployment's own key.

    `outcome` is the ledger's word; `returned` succeeded and anything else did
    not, an empty or cut answer included. A planner that answers UNRESOLVED
    returned: it said the topic names nothing to search. A refused parameter
    is one failure and the resend that follows it is a call of its own, so a
    model that needs adapting ends the streak at its first answer. `http_status` is the provider's answer code when there was one; only
    the number is kept. No prompt, model, key or provider message is stored.
    """
    failed = outcome != "returned"
    status = _valid_status(http_status)
    with _helper_watch_lock:
        _helper_watch.failures.append(failed)
        if failed:
            _helper_watch.streak += 1
            _helper_watch.last_failure_at = datetime.now(UTC)
            _helper_watch.last_failure_status = status
            _helper_watch.last_failure_outcome = outcome
            if _helper_watch.streak >= HELPER_FAILURE_STREAK:
                _helper_watch.alerting = True
        else:
            _helper_watch.streak = 0
            _helper_watch.alerting = False


def helper_call_status() -> dict:
    """The recent window and the last failure, for the admin console.

    Process-local by design: a run's helper calls happen in its worker
    process, so this process only counts the calls it made itself.
    """
    with _helper_watch_lock:
        failures = list(_helper_watch.failures)
        return {
            "recent_limit": HELPER_RECENT_CALLS,
            "recent_calls": len(failures),
            "failed_calls": sum(failures),
            "consecutive_failures": _helper_watch.streak,
            "alert_after": HELPER_FAILURE_STREAK,
            "last_failure_at": _helper_watch.last_failure_at,
            "last_failure_status": _helper_watch.last_failure_status,
            "last_failure_outcome": _helper_watch.last_failure_outcome,
        }


def helper_calls_failing() -> bool:
    """Whether a run of failures reached the alert threshold and has not recovered."""
    with _helper_watch_lock:
        return _helper_watch.alerting


def reset_helper_calls() -> None:
    """Forget the in-memory window. For a new process lifetime, and for tests."""
    global _helper_watch
    with _helper_watch_lock:
        _helper_watch = _HelperCallWatch()


class Collector:
    """One operation owner; each logical call replaces its own final state."""

    def __init__(self, path: Path, *, pdf_reference=None, initial=None):
        self.path = path
        self.lock = threading.RLock()
        try:
            self.ledger = read_observation(path, fallback=initial) or Ledger(pdf_reference=pdf_reference)
        except (OSError, ValueError, TypeError, RecursionError):
            # Never overwrite corrupt history with a convincing empty ledger.
            self.ledger = Ledger(storage_failed=True)
            self.path = None
        self.ledger.operation_complete = False
        self._save()

    def _save(self):
        if self.path is None:
            return
        temporary = self.path.with_suffix(".json.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(self.ledger.model_dump(), handle, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            # Sticky even if later publication works: a pre-call reservation
            # may have been lost. Accounting faults cannot retry paid work.
            self.ledger.storage_failed = True
            logging.getLogger(__name__).warning("Auxiliary usage storage unavailable; paid work was not retried")

    def begin(self, stage: Stage, unit: str, model) -> int | None:
        with self.lock:
            if len(self.ledger.calls) >= MAX_CALLS:
                self.ledger.storage_failed = True
                self._save()
                return None
            model = model if provider_for(model) is not None else None
            sequence = len(self.ledger.calls)
            self.ledger.calls.append(Call(sequence=sequence, stage=stage, unit=unit, model=model))
            self._save()  # Before HTTP/SDK dispatch, not after a returned body.
            return sequence

    def settle(self, sequence, tokens, outcome, http_status=None):
        if sequence is None:
            return
        with self.lock:
            old = self.ledger.calls[sequence]
            if old.state == "settled":
                return  # A duplicate finalizer is not another charge.
            self.ledger.calls[sequence] = Call(
                sequence=sequence, stage=old.stage, unit=old.unit, model=old.model,
                state="settled", tokens=tokens, outcome=outcome,
                http_status=_valid_status(http_status),
            )
            self._save()

    def finish(self):
        with self.lock:
            if self.ledger.operation_complete:
                return
            self.ledger.operation_complete = True
            self._save()

    def summary(self):
        with self.lock:
            return project(self.ledger)

    def snapshot(self):
        with self.lock:
            return self.ledger.model_dump()  # Detached, strictly whitelisted facts.


_CURRENT: ContextVar[Collector | None] = ContextVar("auxiliary_usage", default=None)


@contextmanager
def bind(collector):
    token = _CURRENT.set(collector)
    try:
        yield collector
    finally:
        _CURRENT.reset(token)


def current():
    return _CURRENT.get()


def parse_usage(data, model, *, sdk=False) -> Tokens | None:
    """Defaults in a nonempty SDK summary do not prove a free invocation."""
    vendor = provider_for(model)
    if vendor is None or not isinstance(data, dict):
        return None
    anthropic = vendor == "anthropic"
    try:
        if sdk or not anthropic:
            values = {"prompt_tokens": data.get("prompt_tokens"), "completion_tokens": data.get("completion_tokens")}
            details = data.get("prompt_tokens_details", {})
            if not isinstance(details, dict):
                return None
            values["cached_prompt_tokens"] = data.get("cached_prompt_tokens", data.get("prompt_cache_hit_tokens", details.get("cached_tokens", 0)))
            values["cache_creation_tokens"] = data.get("cache_creation_tokens", 0)
        else:
            values = {"prompt_tokens": data.get("input_tokens"), "completion_tokens": data.get("output_tokens"),
                      "cached_prompt_tokens": data.get("cache_read_input_tokens", 0),
                      "cache_creation_tokens": data.get("cache_creation_input_tokens", 0)}
        result = Tokens.model_validate(values)
        total = result.prompt_tokens + result.completion_tokens
        if "total_tokens" in data and (type(data["total_tokens"]) is not int or data["total_tokens"] != total):
            return None
        if not anthropic and (result.cached_prompt_tokens > result.prompt_tokens or result.cache_creation_tokens):
            return None
        if sdk and (total == 0 or type(data.get("successful_requests")) is not int or data["successful_requests"] < 1):
            return None
        return result
    except (ValidationError, TypeError, ValueError, OverflowError):
        return None


def pdf_reference(path: Path) -> dict | None:
    """Snapshot once after existing authorization, without a new extraction."""
    try:
        ledger = read_ledger(path)
        if ledger is None:
            return {"relation": "reference_only", "observation": None}
        value = {"relation": "reference_only", "observation": ledger.model_dump()}
        validate_reference(value)
        return copy.deepcopy(value)
    except (OSError, ValueError, TypeError, RecursionError):
        return {"relation": "reference_only", "observation": Ledger(storage_failed=True).model_dump()}
