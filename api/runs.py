"""Run lifecycle management for the HTTP API.

Owns the registry of live worker processes, enforces the concurrency cap,
and derives run state from the artifacts on disk.

State is projected through durable files by design:
  • status.json — mutable worker progress and the latest completed-node usage
  • terminal.json — immutable worker/API join for the actual process outcome
  • legacy error/cancellation markers — compatibility for historical readers

The HTTP API, browser and CLI therefore observe the same run without sharing
process memory. The API writes terminal truth only after an externally stopped
worker can no longer write it itself.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from stat import S_ISDIR

from academic_agent.byok_model import BYOK_MODEL_PATTERN, MODEL_ENV_NAMES
from academic_agent.checkpoints import CheckpointStore, hash_json
from academic_agent.run_options import AUTO_OPTION
from academic_agent.run_output import DEFAULT_OUTPUT_ROOT, create_run_id
from academic_agent.run_presence import worker_is_gone
from academic_agent.run_spec import (
    RESUME_SNAPSHOT_DIRECTORY,
    DecisionContext,
    PaperOverrides,
    RunSpec,
    SearchPlan,
)
from academic_agent.run_terminal import (
    TERMINAL_FILENAME,
    TerminalRecord,
    TerminalRecordUnreadable,
    UsageAccounting,
    commit_terminal_record,
    load_terminal_record,
)
from api import accounts
from api.audit_projection import project_audit_metadata
from api.cleanup import CleanupAudit
from api.models import QualityCheckFailure, RejectedAnswers, ResumePreview, RetrievalShortfall, StepEvent
from api.runtime_projection import project_runtime_metadata

# A run is killed after this long. The bound belongs to the worker contract,
# not to whichever client submitted or polls the run.
TIMEOUT_SECONDS = 1800
# A model that cannot turn thinking off is killed after this long instead.
# Measured on the production runs of qwen3.8-2.4t-a95b, which refuses
# non-thinking mode (docs/results-2026-11-28-thinking-model-time-limit.md):
# its stage medians add up to 27.7 minutes, and of the six runs that reached
# the writer one delivered a reviewed and scored report inside 30 minutes.
# Its reviews took 459-544 seconds against a 300-second window, so scoring
# was refused twice with 200 seconds left before the closeout reserve, a
# review was skipped once, and a run timed out once in its review. Replayed
# under the rules below, 40 minutes lets three more of the six finish with
# their review and makes none worse. 35 would have turned the run that
# finished without its review into a failure at scoring: the review would
# have started and left the scorer too little. Every other model's runs
# there ended at least 15 minutes inside 30 and keep it. The reviewer
# reserve, the windows and the closeout reserve are unchanged.
THINKING_TIMEOUT_SECONDS = 2400
#: The newest run directories read for a model's thinking_required mark.
_THINKING_SCAN_RUNS = 100
_thinking_models: set[str] = set()
_thinking_lock = threading.Lock()

# Concurrent paid operations, not merely worker processes. A full assessment
# occupies a subprocess; PDF contribution extraction calls the same upstream
# LLM inline, so both paths draw from this one host/provider ceiling.
MAX_CONCURRENT = int(os.getenv("API_MAX_CONCURRENT", "2"))

# How many paid-operation slots visitors bringing their own key may hold at
# once, across worker runs and inline PDF extraction. They are exempt from the
# daily wallet cap because they pay for their own tokens, but not from finite
# host/provider capacity. Defaults to leaving one slot that only an
# access-code holder can take.
_BYOK_MAX_CONCURRENT_ENV = os.getenv("API_BYOK_MAX_CONCURRENT")
BYOK_MAX_CONCURRENT: int | None = (
    int(_BYOK_MAX_CONCURRENT_ENV) if _BYOK_MAX_CONCURRENT_ENV else None
)


def byok_limit() -> int:
    """Effective BYOK cap: the configured value, or one below the global cap.

    Derived when unset rather than frozen at import, so the default tracks
    MAX_CONCURRENT instead of silently keeping whatever that was the moment
    this module loaded. Freezing it made raising MAX_CONCURRENT stop meaning
    "allow more runs" — the global cap moved and this one did not, which is
    the sort of coupling that shows up as a test failing for a reason
    unrelated to what it tests.
    """
    if BYOK_MAX_CONCURRENT is not None:
        return BYOK_MAX_CONCURRENT
    return max(1, MAX_CONCURRENT - 1)

# Operator-funded paid operations admitted per UTC day, applied separately to
# each access code. Both a full run and PDF contribution extraction reach a
# paid provider, so counting only runs left an unmetered endpoint beside the
# cap. BYOK operations remain exempt because the visitor pays.
#
# API_DAILY_RUN_CAP is retained as a deployment-compatible fallback. The new
# name describes the boundary accurately; existing Railway environments do
# not have to change atomically with this release. 0 disables the cap.
_DAILY_CAP_ENV = os.getenv("API_DAILY_PAID_OPERATION_CAP")
if _DAILY_CAP_ENV is None:
    _DAILY_CAP_ENV = os.getenv("API_DAILY_RUN_CAP", "0")
DAILY_CAP = int(_DAILY_CAP_ENV)
# An account pays for its own tokens, so the deployment's wallet cap does not
# apply to it. The host's capacity does: one account could otherwise hold every
# concurrent slot, and a script behind one could run all day. These two caps
# apply to each account separately, counted the same way as the code caps (a
# run, a resume and a PDF extraction are each one paid operation). 0 turns a
# cap off. Admin accounts are not exempt: the operator raises the number.
ACCOUNT_MAX_CONCURRENT = int(os.getenv("API_ACCOUNT_MAX_CONCURRENT", "1"))
ACCOUNT_DAILY_CAP = int(os.getenv("API_ACCOUNT_DAILY_CAP", "10"))
_DAILY_LEDGER_SCHEMA_VERSION = 1
_DAILY_LEDGER_FILENAME = ".paid-operation-ledger.json"
_DAILY_LEDGER_OWNERLESS_KEY = "__ownerless__"

# Days a finished run is kept before it is deleted automatically. 0 (the
# default) keeps runs forever, which is right for local development where the
# outputs directory is the developer's own.
#
# A public deployment is a different situation. Reading a run needs only its
# id — that is the deliberate report-sharing model — so a link stays live for
# as long as the run does. An uploaded paper's bounded extraction is copied
# into that run contract, while the raw PDF is deleted immediately after
# successful extraction. Retention bounds the durable extraction and resulting
# assessment, and matters more once links are shareable rather than less.
RUN_RETENTION_DAYS = int(os.getenv("RUN_RETENTION_DAYS", "0"))

# Run directories are named <UTC timestamp>-<hex>; see create_run_id().
_RUN_ID_PATTERN = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]+")

_CANCEL_MARKER = "cancelled.marker"

# Which access.owner_id() created this run, so list_runs() can scope the
# history each code holder sees to their own runs. Absent for BYOK runs and
# for any deployment with no code configured — both cases mean "no owner",
# not "everyone's owner", so those runs never appear in a filtered list.
_OWNER_FILE = ".owner"
# Whose keys an account's run used. Absent for every run before this marker
# and for an account's run on its own keys; "deployment" for an administrator's
# run on the operator's keys. Read by _funded_by, which chooses the wording of
# a failure, never an authorization.
_FUNDED_FILE = ".funded"

# A run that spent one of its account's trial assessments (api.accounts): whose,
# and against which day's number, so the trial can be given back with the day's
# unit when the provider could not be reached. Written by the API after launch.
_TRIAL_FILE = ".trial"


def mark_trial(run_id: str, *, user_id: int, day: str) -> None:
    """Record that `run_id` was started on an account's trial. Never raises."""
    try:
        run_dir = run_dir_for(run_id)
        if run_dir.is_dir():
            (run_dir / _TRIAL_FILE).write_text(
                json.dumps({"user_id": user_id, "day": day, "released": False}, sort_keys=True), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"[api] trial marker not written for {run_id}: {type(exc).__name__}", file=sys.stderr)


def _release_trial_locked(run_dir: Path) -> bool:
    """Give back the trial a run was started on, once; False when there is none to give."""
    path = run_dir / _TRIAL_FILE
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("released") is not False:
            return False
        user_id, day = record.get("user_id"), record.get("day")
        if not isinstance(user_id, int) or isinstance(user_id, bool) or not isinstance(day, str):
            return False
        # The marker first: if the account's count cannot then be changed the
        # trial stays spent, which costs a visitor one assessment; the other
        # order could give the same trial back on every reap.
        path.write_text(json.dumps({**record, "released": True}, sort_keys=True), encoding="utf-8")
        accounts.release_trial(accounts.TrialClaim(user_id=user_id, day=day))
        return True
    except (OSError, ValueError):
        return False
    except Exception as exc:  # noqa: BLE001 - the account store's failure is not the reap's
        print(f"[api] trial not released for {run_dir.name}: {type(exc).__name__}", file=sys.stderr)
        return False


# Whether this run spent one of its owner's daily paid operations. Written by
# the API at launch and rewritten on a refund, so the run page can say
# whether a run that later failed already counted toward the day, and when
# it did not, why. The marker informs the page only: admission and refunds
# read the daily ledger.
_CHARGE_FILE = ".daily_charge"
_CHARGE_SCHEMA_VERSION = 1
# Why a charge was given back. The first is as old as the marker: no worker
# existed, so no provider could have been reached. The second is the one
# failure refunded after a worker ran; see _refund_unreachable_failure_locked.
# The third is not a failure of the run at all: refund_restarted_runs.
_REFUND_LAUNCH_FAILED, _REFUND_UNREACHABLE = "launch_failed", "provider_unreachable"
_REFUND_RESTART = "server_restart"
_REFUND_REASONS = frozenset({_REFUND_LAUNCH_FAILED, _REFUND_UNREACHABLE, _REFUND_RESTART})
# Whether the run was started with the search plan of a preview (POST /api/plan),
# decided from the spec the API has just saved. Every status read takes it from
# here, so a running poll never opens the spec (#908).
_SEARCH_PLAN_FILE = ".search_plan"
# The model a resume was launched on, by name only, written when the API
# starts the worker. Until the worker's first status names it too, no other
# record does, and the first reads of a resume compare it with the model that
# made the saved steps (_expected_reuse).
_LAUNCH_MODEL_FILE = ".launch_model"
# The name, at that moment, of the access token that started or resumed the
# run, so it is still right once the token has ended. Only the account's own
# history shows it: a run's page can be read by anyone with the link.
_TOKEN_FILE = ".token"


def _write_token_name(run_dir: Path, name: str) -> None:
    # It only informs, so a write that fails does not stop the launch.
    try:
        (run_dir / _TOKEN_FILE).write_text(name, encoding="utf-8")
    except OSError:
        print("[api] access-token name could not be written", file=sys.stderr)


def _read_token_name(run_dir: Path) -> str | None:
    try:
        return (run_dir / _TOKEN_FILE).read_text(encoding="utf-8") or None
    except (OSError, ValueError):
        return None


def _write_search_plan(run_dir: Path, spec: RunSpec) -> None:
    # Only the usage line reads it, and a missing marker reads as unknown, so a
    # write that fails does not stop the launch.
    try:
        (run_dir / _SEARCH_PLAN_FILE).write_text(
            json.dumps({"search_plan": spec.search_plan is not None}), encoding="utf-8")
    except OSError:
        print("[api] search-plan marker could not be written", file=sys.stderr)


def _read_search_plan(run_dir: Path) -> bool | None:
    """Whether the run was started with a preview's search plan; None when unknown.

    A run launched before the marker existed has none, and a damaged or
    malformed one says nothing: both are unknown, never "no".
    """
    try:
        record = json.loads((run_dir / _SEARCH_PLAN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = record.get("search_plan") if isinstance(record, dict) else None
    return value if isinstance(value, bool) else None


def _charged_token(run_dir: Path) -> int | None:
    """The number of the access token a run's saved charge also counted for; None when there is none."""
    try:
        record = json.loads((run_dir / _CHARGE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    number = record.get("token_id") if isinstance(record, dict) else None
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def _write_daily_charge(run_dir: Path, charged_on: date | None, *, refunded: bool = False,
                        refund_reason: str | None = None, token_id: int | None = None) -> None:
    """Write the marker anew. A token number it already has is kept when none is given."""
    if token_id is None:
        token_id = _charged_token(run_dir)
    payload = {
        "schema_version": _CHARGE_SCHEMA_VERSION,
        "charged": charged_on is not None,
        "charged_on": charged_on.isoformat() if charged_on is not None else None,
        "refunded": refunded,
    }
    if refunded and refund_reason is not None:
        # An optional key: a marker written before reasons existed has none,
        # and its reader says "refunded" without guessing why.
        payload["refund_reason"] = refund_reason
    if token_id is not None:
        # The charge was also counted for this access token, and a refund made
        # later, even after a restart, has to find it.
        payload["token_id"] = token_id
    (run_dir / _CHARGE_FILE).write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _read_refund_reason(run_dir: Path) -> str | None:
    """Why a refunded charge was given back, when the marker says; None otherwise."""
    try:
        record = json.loads((run_dir / _CHARGE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("charged") is not True or record.get("refunded") is not True:
        return None
    reason = record.get("refund_reason")
    return reason if isinstance(reason, str) and reason in _REFUND_REASONS else None


def _read_daily_charge(run_dir: Path) -> str:
    """One of charged, refunded, not_charged, not_recorded or unreadable.

    A run from before the marker existed is "not_recorded", a damaged marker
    "unreadable": neither is collapsed into "not_charged", which would tell a
    code holder that a run was free when nothing says so.
    """
    path = run_dir / _CHARGE_FILE
    if not path.exists():
        return "not_recorded"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable"
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("charged"), bool)
        or not isinstance(record.get("refunded"), bool)
    ):
        return "unreadable"
    if not record["charged"]:
        return "not_charged"
    return "refunded" if record["refunded"] else "charged"

_ARTIFACTS = {
    "report":  "commercialization_report.md",
    "scores":  "commercialization_scores.json",
    "sources": "validated_sources.json",
    "notes":   "reviewer_notes.md",
    "steps":   "steps.jsonl",
    # Downloadable so a reader can see *which* claims the screen could not
    # check, not only how many. The counts alone invite the wrong reading —
    # a low ungrounded count next to a high unverifiable one means the check
    # mostly could not run, which is a different thing from mostly passing.
    "grounding": "claim_grounding.json",
    "consistency": "consistency.json",
    # Present only when collection failed before validated_sources.json could
    # exist; preserves the search plan, candidate counts, and rejection audit.
    "retrieval": "retrieval_diagnostics.json",
    "gap-shadow": "evidence_gap_shadow.json",
    "report-audit": "report_audit.json",
    "terminal": "terminal.json",
}


# Environment variables that spend the operator's money or point a key at a
# host the visitor did not choose. Every one is neutralized before a BYOK
# subprocess starts, and only the visitor's own values are put back. Explicit
# empty sentinels prevent an import-time dotenv load from restoring a secret.
#
# Overriding the three keys was not enough, because none of these three
# mechanisms goes through the key that was overridden:
#
#   TAVILY_API_KEY   default_web_search_client() prefers Tavily whenever it is
#                    set, so the visitor's Serper key was never once used and
#                    every BYOK search came out of the operator's Tavily quota.
#   OPENAI_API_BASE  create_llm() reads the base URL from the environment while
#                    taking the api_key from the visitor. llm_config documents
#                    a supported setup where this points at DeepSeek — under
#                    which a visitor choosing "openai" had their own OpenAI key
#                    sent to api.deepseek.com. That is not a quota question.
#   *_MODEL          the visitor pays for whichever model the operator named.
#
#: Neutralized for a BYOK run: billed to the operator, or able to redirect
#: the visitor's key somewhere they did not choose. Empty sentinels are kept
#: so provider imports cannot repopulate them from the project's .env file.
_OPERATOR_BILLED_ENV: frozenset[str] = frozenset({
    "LLM_PROVIDER",
    "DEEPSEEK_API_KEY", "DEEPSEEK_API_BASE", "DEEPSEEK_MODEL",
    "OPENAI_API_KEY", "OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_MODEL_NAME",
    "DASHSCOPE_API_KEY", "QWEN_API_BASE", "QWEN_MODEL",
    "ANTHROPIC_API_KEY", "ANTHROPIC_API_BASE", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL",
    "SERPER_API_KEY", "TAVILY_API_KEY",
    "LENS_API_KEY", "OPENALEX_API_KEY",
})

#: Kept for a BYOK run. These are free-tier keys that raise a rate limit
#: rather than incur a charge, and the visitor has no way to supply their own —
#: stripping them would make BYOK runs measurably worse (PubMed drops from 10
#: to 3 requests/second) to honour a promise about cost that they do not cost
#: anything against. Listed explicitly, not by omission, so the distinction is
#: a decision on the record rather than an oversight.
_FREE_TO_SHARE_ENV: frozenset[str] = frozenset({
    "NCBI_API_KEY",             # PubMed rate limit; free to obtain
    "SEMANTIC_SCHOLAR_API_KEY", # same, for Semantic Scholar
})


@dataclass(frozen=True)
class BYOKCredentials:
    """A visitor's own LLM + Serper keys, for a run billed to them, not us.

    Scoped to a single subprocess via an explicit `env=` dict passed to
    Popen — never written to disk, never merged into this process's own
    os.environ, so one BYOK run cannot leak its key to another concurrent
    run (BYOK or not) and does not persist past the subprocess it was built
    for.
    """

    llm_provider: str
    llm_api_key: str
    serper_api_key: str | None = None
    #: The model for the visitor's own key. The API boundary requires it
    #: (api/models.py); without it the worker has no model to resolve and
    #: fails before any request, since there is no default.
    llm_model: str | None = None
    #: Tavily is offered because Serper refuses requests from some hosts,
    #: including this deployment's. Exactly one search key is required.
    tavily_api_key: str | None = None

    def __post_init__(self) -> None:
        if bool(self.serper_api_key) == bool(self.tavily_api_key):
            raise ValueError("BYOK needs exactly one search key: Tavily or Serper.")
        if self.llm_model is not None and not BYOK_MODEL_PATTERN.fullmatch(self.llm_model):
            raise ValueError("BYOK model must be a plain model identifier.")

    def as_env(self, base: dict[str, str]) -> dict[str, str]:
        """The subprocess environment for this run: scrubbed, then filled in.

        Scrubbed first and injected second, deliberately. Copying the operator's
        environment and overriding three names left every other paid credential
        in place, and the search client, the LLM base URL and the model name are
        all chosen from names that were not among the three — see
        _OPERATOR_BILLED_ENV. Empty sentinels keep dotenv from restoring those
        names inside the child; a provider added later is therefore excluded by
        default rather than included by default.
        """
        # Keep an empty sentinel for every scrubbed name. CrewAI imports
        # python-dotenv as a side effect in the child process; deleting a name
        # would let that import repopulate the operator's real .env value after
        # this boundary had apparently removed it.
        env = dict(base)
        for name in _OPERATOR_BILLED_ENV:
            env[name] = ""
        env["LLM_PROVIDER"] = self.llm_provider

        # Most providers use PROVIDER_API_KEY, but Alibaba's public contract
        # names the credential DASHSCOPE_API_KEY. An explicit map keeps a new
        # provider fail-closed instead of inventing a name that create_llm
        # never reads and silently falling back to operator state.
        key_names = {
            "deepseek": "DEEPSEEK_API_KEY",
            "qwen": "DASHSCOPE_API_KEY",
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
        }
        try:
            key_name = key_names[self.llm_provider]
        except KeyError as exc:
            raise ValueError(
                f"Unsupported BYOK LLM provider: {self.llm_provider!r}"
            ) from exc
        env[key_name] = self.llm_api_key
        # Only the selected provider's own model variable is filled, after
        # every operator model name was scrubbed above. The endpoint is not
        # visitor-controlled: it stays the provider's fixed default.
        if self.llm_model:
            env[MODEL_ENV_NAMES[self.llm_provider]] = self.llm_model
        if self.tavily_api_key:
            env["TAVILY_API_KEY"] = self.tavily_api_key
        else:
            env["SERPER_API_KEY"] = self.serper_api_key
        return env


class _PendingProcess:
    """Stands in for a subprocess that is being launched.

    Occupies a concurrency slot from the moment it is reserved until the real
    Popen replaces it, so a burst of submissions cannot all pass the cap check
    while their processes are still starting. Reports itself as alive for that
    reason; terminate() is a no-op because there is nothing to signal yet.
    """

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        return None

    def kill(self) -> None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        return 0


@dataclass
class _Handle:
    """A live worker process tracked by the API."""

    run_id: str
    topic: str
    proc: subprocess.Popen
    started: float = field(default_factory=time.monotonic)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    log_file: object = None
    #: Billed to the visitor rather than the operator, and therefore capped
    #: separately -- see BYOK_MAX_CONCURRENT.
    byok: bool = False
    #: The owner tag the run is recorded under; an account's runs are counted
    #: against that account's own concurrency cap.
    owner: str | None = None
    #: The duration passed to this worker at launch. A pending reservation
    #: has no watchdog yet; never infer its countdown from a saved status.
    hard_timeout_seconds: int | None = None

    @property
    def elapsed(self) -> int:
        return int(time.monotonic() - self.started)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def terminate(self) -> str:
        """Terminate, then kill if needed, returning the observed method."""
        method = "already_exited"
        if self.proc.poll() is None:
            method = "terminate"
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                method = "kill"
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.log_file is not None:
            try:
                self.log_file.close()
            except OSError:
                pass
        return method


class ConcurrencyLimitReached(Exception):
    """Raised when the active-run cap would be exceeded."""


class DailyCapReached(Exception):
    """Raised when the day's operator-funded paid-operation budget is exhausted."""


class AccountBusy(ConcurrencyLimitReached):
    """Raised when the account already has as many paid operations going as it may."""


class AccountDailyCapReached(DailyCapReached):
    """Raised when the account has used its own day's allowance."""


class TokenDailyLimitReached(DailyCapReached):
    """Raised when the access token has used its own day's limit."""


class PaidLedgerUnavailable(OSError):
    """Raised when the daily wallet ledger cannot be read or committed safely."""


class OwnerMarkerUnreadable(OSError):
    """Raised when persisted ownership cannot be distinguished from ownerless."""


class RunNotFound(Exception):
    """Raised for an unknown run_id."""


class RunStillActive(Exception):
    """A mutation conflicts with live, launching or already-stopping work."""


class RunStopFailed(Exception):
    """Process termination could not be confirmed; ownership is retained."""


class RunNotResumable(Exception):
    """Raised when a run has no safe checkpoint recovery contract."""

    def __init__(self, detail: str, code: str) -> None:
        super().__init__(detail)
        self.code = code


_registry: dict[str, _Handle] = {}

# Workers that exited by themselves, with whether the requester's own keys
# paid: what `drain_operator_failures` reads. Bounded, because it is filled
# whether or not anything ever reads it. A stopped run never enters it: a
# cancellation or a timeout is not the deployment's key failing.
_settled: deque[tuple[str, bool]] = deque(maxlen=256)

# A stop claim is not a released admission slot. Keep the handle registered
# through wait/kill AND terminal publication, so health cannot reap it between
# those steps and a second mutation cannot remove its files. Identity checks
# make claim release apply only to the original registration. This is local
# ownership, not distributed locking or provider-level cancellation.
_stop_claims: dict[str, _Handle] = {}

# Inline paid operations live in the API process rather than a subprocess, so
# they cannot be represented by _Handle without making cancellation, polling
# and run history lie. The opaque token exists only for the duration of the
# context manager; the bool records whether it consumes the BYOK share.
_inline_paid_operations: dict[object, bool] = {}
# The owner behind each inline token, for the per-account count. Read only
# for tokens still in _inline_paid_operations, so a stale entry counts nothing.
_inline_owners: dict[object, str | None] = {}


@dataclass(frozen=True)
class _ThreadPaidToken:
    """A dedicated thread, not its target or an asyncio waiter, owns this slot."""

    thread: threading.Thread


def _prune_thread_paid_operations_locked() -> None:
    # Ordinary inline tokens retain their existing context-manager lifetime.
    # A thread's target can return before Thread.run actually exits; only an
    # observed physical exit permits reuse of its paid-operation capacity.
    for token in tuple(_inline_paid_operations):
        if isinstance(token, _ThreadPaidToken) and not token.thread.is_alive():
            del _inline_paid_operations[token]
            _inline_owners.pop(token, None)

# In-process cache of the durable UTC-day ledger. The atomic file survives an
# application restart, closing the easiest way to reset a leaked code's wallet
# cap. _registry_lock makes read/check/write one decision inside this process;
# it is deliberately not described as a distributed lock. Multiple replicas
# still need one external transactional store. Keys are already one-way owner
# ids, and BYOK is exempt before this ledger is consulted.
_daily_counts: dict[str | None, int] = {}
_daily_date: date | None = None

# Guards the worker registry, inline reservations, and daily accounting as one
# admission decision. FastAPI executes sync endpoints in a thread pool and PDF
# extraction in asyncio.to_thread, so check-and-reserve must be atomic across
# both paths. Reentrant because admission reaps finished worker handles.
_registry_lock = threading.RLock()


def active_count() -> int:
    """Occupied run slots, including stop finalization; reap unowned exits."""
    with _registry_lock:
        for run_id in [rid for rid, h in _registry.items() if not _occupies_slot(rid, h)]:
            _reap_locked(run_id)
        return len(_registry)


def _reap_locked(run_id: str) -> None:
    """Release the handle of a worker that has exited; caller holds the lock and has seen it unoccupied.

    Popping the handle is what makes everything below happen once per worker:
    a second reap of the same run finds nothing to pop. That includes the
    unreachable-provider refund, whose marker may fail to record it.
    """
    h = _registry.pop(run_id, None)
    if h is None:
        return
    _settled.append((run_id, h.byok))
    _refund_unreachable_failure_locked(run_id, h.owner)
    if h.log_file is not None:
        try:
            h.log_file.close()
        except OSError:
            pass


def _occupies_slot(run_id: str, handle: _Handle) -> bool:
    """Caller holds the registry lock; a terminal write still owns its slot."""
    return _stop_claims.get(run_id) is handle or handle.alive()


def active_byok_count() -> int:
    """BYOK run slots, including launch/stop finalization; reap settled exits."""
    active_count()
    with _registry_lock:
        return sum(1 for h in _registry.values() if h.byok)


def _active_paid_operation_count_locked() -> int:
    """Live worker runs plus inline LLM calls; caller holds _registry_lock."""
    _prune_thread_paid_operations_locked()
    return active_count() + len(_inline_paid_operations)


def _active_byok_paid_operation_count_locked() -> int:
    """The BYOK share across both execution paths; caller holds the lock."""
    _prune_thread_paid_operations_locked()
    return active_byok_count() + sum(_inline_paid_operations.values())


def _account_active_locked(owner: str) -> int:
    """Paid operations this account has going: worker runs plus inline calls.

    Caller holds the lock and has counted the host's capacity first, which
    reaps exited workers; what is left in the registry is occupied.
    """
    inline = sum(1 for token in _inline_paid_operations if _inline_owners.get(token) == owner)
    return sum(1 for handle in _registry.values() if handle.owner == owner) + inline


def account_activity(owner: str | None) -> dict | None:
    """What an account has going right now, for that account's own page.

    An account runs one assessment at a time (`API_ACCOUNT_MAX_CONCURRENT`),
    and the refusal used to be the first the page heard of it: a second
    topic went through its plan preview, one small request on the account's
    key, and was told "already has an assessment in progress" only when
    Start was pressed (production, 2026-11-18). This is the same count the
    admission makes (`_admit_paid_operation_locked`), read without admitting
    anything, so the page can say so before either request is made.

    `active_runs` are the account's live worker runs, newest first, each with
    its topic; `at_capacity` is whether one more paid operation would be
    refused as `account_busy`. The two can differ: an upload being read
    holds the slot without being a run. None for a caller that is not an
    account: a code holder and a keys-only visitor have no such limit.
    """
    if not accounts.is_user_owner(owner):
        return None
    with _registry_lock:
        # Counted first, as the admission does: this reaps workers that have exited.
        _active_paid_operation_count_locked()
        going = _account_active_locked(owner)
        live = sorted(((run_id, handle.topic) for run_id, handle in _registry.items() if handle.owner == owner),
                      reverse=True)
    return {
        "active_runs": [{"run_id": run_id, "topic": topic or ""} for run_id, topic in live],
        "at_capacity": bool(ACCOUNT_MAX_CONCURRENT) and going >= ACCOUNT_MAX_CONCURRENT,
    }


def capacity_counts() -> tuple[int, int]:
    """Atomic (worker runs, all paid operations) capacity snapshot."""
    with _registry_lock:
        _prune_thread_paid_operations_locked()
        active_runs = active_count()
        return active_runs, active_runs + len(_inline_paid_operations)


def active_paid_operation_count() -> int:
    """Current worker runs plus inline provider calls sharing the host cap."""
    return capacity_counts()[1]


def _daily_ledger_path() -> Path:
    """Location follows DEFAULT_OUTPUT_ROOT so tests and deployments share policy."""
    return DEFAULT_OUTPUT_ROOT / _DAILY_LEDGER_FILENAME


def _read_daily_ledger_locked(today: date) -> dict[str | None, int]:
    """Load the active counts; malformed state fails closed before a paid call."""
    path = _daily_ledger_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise PaidLedgerUnavailable(
            "The paid-operation ledger is unreadable."
        ) from exc

    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != _DAILY_LEDGER_SCHEMA_VERSION
        or not isinstance(payload.get("date"), str)
    ):
        raise PaidLedgerUnavailable(
            "The paid-operation ledger has an unsupported format."
        )
    if payload["date"] != today.isoformat():
        return {}

    encoded_counts = payload.get("counts")
    if not isinstance(encoded_counts, dict):
        raise PaidLedgerUnavailable("The paid-operation ledger counts are invalid.")

    counts: dict[str | None, int] = {}
    for encoded_owner, count in encoded_counts.items():
        if (
            not isinstance(encoded_owner, str)
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count < 0
        ):
            raise PaidLedgerUnavailable(
                "The paid-operation ledger contains an invalid entry."
            )
        owner = (
            None
            if encoded_owner == _DAILY_LEDGER_OWNERLESS_KEY
            else encoded_owner
        )
        counts[owner] = count
    return counts


def validate_paid_ledger() -> None:
    """Validate enabled accounting state without changing admission caches.

    Readiness must consult the file directly even after this process cached a
    valid day. Otherwise an operator could replace or corrupt the ledger and
    the deployment would keep claiming it can admit paid work until restart.
    A missing ledger is the expected first-boot state and therefore valid.
    """
    if not DAILY_CAP:
        return
    with _registry_lock:
        _read_daily_ledger_locked(datetime.now(UTC).date())


def _write_daily_ledger_locked(today: date) -> None:
    """Atomically commit the cached counts before provider work is admitted."""
    path = _daily_ledger_path()
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    encoded_counts = {
        (_DAILY_LEDGER_OWNERLESS_KEY if owner is None else owner): count
        for owner, count in _daily_counts.items()
        if count > 0
    }
    payload = {
        "schema_version": _DAILY_LEDGER_SCHEMA_VERSION,
        "date": today.isoformat(),
        "counts": encoded_counts,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        raise PaidLedgerUnavailable(
            "The paid-operation ledger could not be committed."
        ) from exc
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # A committed ledger or the admission failure above is the useful
            # outcome; an unreferenced temporary file must not replace it.
            pass


@dataclass(frozen=True)
class TokenLimit:
    """The access token that asks for a run, when it has a daily limit of its own."""

    token_id: int
    daily_limit: int


def _token_key(token_id: int) -> str:
    # An owner is "user:<id>" or 16 hex digits, so this is never one. The number
    # of an ended token is not given out again (AUTOINCREMENT), except after the
    # account database was restored: then a new token can start with a count
    # from earlier the same day.
    return f"token:{token_id}"


def _change_daily_counts_locked(keys: list[str | None], step: int, day: date) -> None:
    """Change every count by `step` in one durable write, rolling memory back when it fails."""
    previous = {key: _daily_counts.get(key, 0) for key in keys}

    def put(counts: dict[str | None, int]) -> None:
        for key, count in counts.items():
            if count > 0:
                _daily_counts[key] = count
            else:
                _daily_counts.pop(key, None)

    put({key: count + step for key, count in previous.items()})
    try:
        _write_daily_ledger_locked(day)
    except PaidLedgerUnavailable:
        put(previous)
        raise


def _charge_daily_ledger_locked(owner: str | None, charged_on: date, token_id: int | None = None) -> None:
    """Count one operation for its owner, and in the same write for the token that started it."""
    _change_daily_counts_locked([owner, *([] if token_id is None else [_token_key(token_id)])], 1, charged_on)


def _daily_window_locked() -> date:
    """Load today's durable ledger once per process; caller holds the lock."""
    global _daily_date
    today = datetime.now(UTC).date()
    if _daily_date != today:
        counts = _read_daily_ledger_locked(today)
        _daily_counts.clear()
        _daily_counts.update(counts)
        # Publish the cache date only after a successful read. A corrupt
        # ledger must be retried and remain fail-closed on every admission.
        _daily_date = today
    return today


def daily_cap_for(owner: str | None) -> int:
    """The day's cap that applies to `owner`: an account's own, or the deployment's. 0 is none."""
    return ACCOUNT_DAILY_CAP if accounts.is_user_owner(owner) else DAILY_CAP


def daily_quota(owner: str | None) -> dict | None:
    """Today's paid operations for `owner` against its cap; None when uncapped.

    For an access code that is the operator-funded budget; for an account it
    is the account's own allowance. Raises PaidLedgerUnavailable when the
    ledger cannot be read, the same state that blocks admission.
    """
    cap = daily_cap_for(owner)
    if not cap:
        return None
    with _registry_lock:
        today = _daily_window_locked()
        used = _daily_counts.get(owner, 0)
    return {
        "limit": cap,
        "used": used,
        "remaining": max(0, cap - used),
        "resets_at": _day_end(today).isoformat(),
    }


def _day_end(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)


def uncapped_quota() -> dict:
    """`daily_quota` for an owner without a cap, to give a token's own limit beside it."""
    return {"limit": None, "used": None, "remaining": None, "resets_at": _day_end(datetime.now(UTC).date()).isoformat()}


def token_quota(token: TokenLimit) -> dict:
    """Today's runs of an access token against its own limit, as `daily_quota` gives its owner's."""
    with _registry_lock:
        _daily_window_locked()
        used = _daily_counts.get(_token_key(token.token_id), 0)
    return {"limit": token.daily_limit, "used": used, "remaining": max(0, token.daily_limit - used)}


def _check_daily_allowance_locked(*, owner: str | None, byok: bool, token: TokenLimit | None = None) -> date | None:
    charged_on: date | None = None
    if not byok and DAILY_CAP:
        charged_on = _daily_window_locked()
        owner_count = _daily_counts.get(owner, 0)
        if owner_count >= DAILY_CAP:
            raise DailyCapReached(
                f"Daily limit reached: {DAILY_CAP} operator-funded paid "
                "operations already admitted today"
            )
    account = accounts.is_user_owner(owner)
    if account and ACCOUNT_DAILY_CAP:
        # The same ledger, under the account's own key: it pays for its
        # tokens, and this counts what it asks the host to do for it.
        charged_on = charged_on or _daily_window_locked()
        if _daily_counts.get(owner, 0) >= ACCOUNT_DAILY_CAP:
            raise AccountDailyCapReached(
                f"Daily limit reached: {ACCOUNT_DAILY_CAP} paid operations already "
                "admitted for this account today"
            )
    if token is not None:
        # After the account's: with its day used up, no token can start a run.
        charged_on = charged_on or _daily_window_locked()
        if _daily_counts.get(_token_key(token.token_id), 0) >= token.daily_limit:
            raise TokenDailyLimitReached(
                f"Daily limit reached: this access token may start {token.daily_limit} "
                "assessment(s) a day"
            )

    return charged_on


def _check_paid_admission_locked(*, owner: str | None, byok: bool, token: TokenLimit | None = None) -> date | None:
    charged_on = _check_daily_allowance_locked(owner=owner, byok=byok, token=token)
    account = accounts.is_user_owner(owner)
    active = _active_paid_operation_count_locked()
    # The account's own cap before the host's: when one account's run is
    # what fills the shared capacity, the refusal should say so, not send
    # the account to wait for someone else.
    if account and ACCOUNT_MAX_CONCURRENT:
        going = _account_active_locked(owner)
        if going >= ACCOUNT_MAX_CONCURRENT:
            raise AccountBusy(
                f"This account already has {going} paid operation(s) in progress; "
                f"{ACCOUNT_MAX_CONCURRENT} at a time is the limit"
            )
    if active >= MAX_CONCURRENT:
        raise ConcurrencyLimitReached(
            f"{active} of {MAX_CONCURRENT} concurrent paid operations in use"
        )

    if byok:
        active_byok = _active_byok_paid_operation_count_locked()
        if active_byok >= byok_limit():
            raise ConcurrencyLimitReached(
                f"{active_byok} of {byok_limit()} concurrent bring-your-own-key "
                "paid operations in use; the remaining capacity is reserved "
                "for access-code holders"
            )

    return charged_on


def _admit_paid_operation_locked(*, owner: str | None, byok: bool, token: TokenLimit | None = None) -> date | None:
    """Check every limit and charge atomically. The date identifies the ledger entry.

    What counts for a token counts for its owner too, also where accounts have
    no allowance, so one date says for both whether there is a charge.
    """
    charged_on = _check_paid_admission_locked(owner=owner, byok=byok, token=token)
    if charged_on is not None:
        _charge_daily_ledger_locked(owner, charged_on, token.token_id if token is not None else None)
    return charged_on


def _refund_daily_charge_locked(
    owner: str | None, charged_on: date | None, token_id: int | None = None
) -> bool:
    """Persist a safe pre-provider refund; False means the charge remains.

    `token_id` is the access token the run was also counted for, if any.
    """
    if charged_on is None or _daily_date != charged_on:
        return True
    keys = [owner, *([] if token_id is None else [_token_key(token_id)])]
    charged = [key for key in keys if _daily_counts.get(key, 0) > 0]
    if not charged:
        return True
    try:
        _change_daily_counts_locked(charged, -1, charged_on)
    except PaidLedgerUnavailable:
        # Do not replace the worker-launch exception with a refund error.
        # Memory is back at the still-charged durable state; tell the caller
        # to emit an operator-visible diagnostic.
        return False
    return True


# The one failure refunded after a worker has run: the model provider could
# not be reached. Everything else keeps the rule above, that a launched
# attempt stays charged because nothing proves the provider was not reached
# and billed. That rule was the wrong answer on 2026-11-09 and 2026-11-10,
# when the path from the host to the provider stalled on the report writer's
# request: eight new connections in a row in one run, and from the host's own
# probe a 100 KB upload that did not finish in 30 seconds twice in six tries
# while the sibling endpoint in the host's region answered in 40 ms. A
# requester who met that lost one of the day's runs to a failure nothing in
# their request caused and nothing they could do would fix.
#
# Bounded, because a refunded run still spent what its earlier stages cost
# (the cancelled run of 2026-11-09 had 19,066 tokens recorded before the
# writer began): unbounded, the refund would turn the cap off exactly when
# the path is worst, for anyone who keeps pressing Start. The count lives in
# memory; a restart resets it, which can add at most this many again.
UNREACHABLE_REFUNDS_PER_DAY = 3
_unreachable_refunds: dict[str | None, int] = {}
_unreachable_refund_date: date | None = None


def _refund_unreachable_failure_locked(run_id: str, owner: str | None) -> None:
    """Give back the day's unit of a run that failed because the provider was unreachable.

    Called once, when the exited worker's handle is reaped (`_reap_locked`):
    by admission, the health check, the run list, the alert loop, or the
    run's own first read after the exit (`get_state`). Every condition
    that is not plainly met leaves the charge in place: no marker, a marker
    that is damaged or already refunded, a charge from a day that is over, no
    terminal record, any ending but a failure, any cause but this one, a
    status that cannot be read, a ledger that cannot be written. Nothing here
    may raise: the callers are the admission path, the health check and reads.
    """
    global _unreachable_refund_date
    try:
        run_dir = run_dir_for(run_id)
        try:
            record = json.loads((run_dir / _CHARGE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (not isinstance(record, dict) or record.get("charged") is not True
                or record.get("refunded") is not False):
            return
        try:
            charged_on = date.fromisoformat(record.get("charged_on"))
        except (TypeError, ValueError):
            return
        if _daily_window_locked() != charged_on:
            return
        terminal, _projection = _read_terminal(run_dir)
        if terminal is None or terminal.state != "failed":
            return
        try:
            status = _read_status(run_dir)
        except StatusUnreadable:
            return
        code, _message = _public_failure(status.get("error") or _failure_reason(run_dir))
        if code != _REFUND_UNREACHABLE:
            return
        if _unreachable_refund_date != charged_on:
            _unreachable_refunds.clear()
            _unreachable_refund_date = charged_on
        given = _unreachable_refunds.get(owner, 0)
        if given >= UNREACHABLE_REFUNDS_PER_DAY:
            return
        if _daily_counts.get(owner, 0) <= 0:
            return
        if not _refund_daily_charge_locked(owner, charged_on, _charged_token(run_dir)):
            print("[api] unreachable-provider refund could not be persisted; charge retained",
                  file=sys.stderr)
            return
        _unreachable_refunds[owner] = given + 1
        print(f"[api] run {run_id}: provider unreachable, daily unit refunded "
              f"({given + 1} of {UNREACHABLE_REFUNDS_PER_DAY} today for its owner)", file=sys.stderr)
        # A trial assessment lost the same way goes back with it, under the
        # same bound: a newcomer's one run is not what a dead path should cost.
        if _release_trial_locked(run_dir):
            print(f"[api] run {run_id}: its account's trial assessment was given back", file=sys.stderr)
        try:
            _write_daily_charge(run_dir, charged_on, refunded=True, refund_reason=_REFUND_UNREACHABLE)
        except OSError:
            # The ledger refund above is what reopens the day; the marker only
            # tells the page.
            print("[api] daily-charge marker could not record the refund", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - a refund never fails an admission or a health check
        print(f"[api] unreachable-provider refund skipped for {run_id}: {type(exc).__name__}",
              file=sys.stderr)


# Runs a restart stopped (#1317). A refund of its own beside the one above, with
# a count of its own: this one is taken from the saved charges, because it is
# made when the server starts, where a count in memory is always zero.
RESTART_REFUNDS_PER_DAY = 3


def _charge_record(run_dir: Path, day: date) -> dict | None:
    """The run's saved charge if it was taken on `day` and can be read; None otherwise."""
    try:
        record = json.loads((run_dir / _CHARGE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(record, dict) or record.get("charged") is not True
            or not isinstance(record.get("refunded"), bool) or record.get("charged_on") != day.isoformat()):
        return None
    return record


# Asking takes the worker's lock for a moment, so two threads that ask about one
# run at the same time would each hear that a worker still has it.
_presence_lock = threading.Lock()


def _stopped_by_restart(run_dir: Path) -> bool:
    """Whether the run was going until a restart: no process works on it, and nothing says how it ended.

    The worker is asked about first. It records the end before it lets go of
    its lock, so a run that had just finished is read with its record in place.
    The refund, the run's page and the email (api/notices.py) all ask here.
    """
    if run_dir.name in _registry or not _started_before_server(run_dir.name):
        return False
    with _presence_lock:
        if not worker_is_gone(run_dir):
            return False
    if any((run_dir / name).exists() for name in (TERMINAL_FILENAME, _CANCEL_MARKER, "error.log")):
        return False
    try:
        status = _read_status(run_dir)
    except StatusUnreadable:
        return False
    return not status.get("done") and not status.get("error")


def refund_restarted_runs() -> list[str]:
    """Give back today's runs that a restart stopped; returns their ids. Never raises.

    Called once, when the server starts and before it answers anything. The
    run is marked as given back before the ledger is changed: a stop between
    the two leaves it charged, where the other order would give it back again
    at the next start. Whatever cannot be read or written leaves the charge.
    """
    refunded: list[str] = []
    try:
        with _registry_lock:
            today = _daily_window_locked()
            # A run id is the time of its launch; one from just before midnight
            # can have been charged after it.
            days = {(today - timedelta(days=back)).strftime("%Y%m%d") for back in (0, 1)}
            candidates: list[tuple[str | None, Path]] = []
            given: dict[str | None, int] = {}
            for run_dir in sorted(DEFAULT_OUTPUT_ROOT.iterdir()) if DEFAULT_OUTPUT_ROOT.is_dir() else ():
                if run_dir.name[:8] not in days or not _RUN_ID_PATTERN.fullmatch(run_dir.name):
                    continue
                record = _charge_record(run_dir, today)
                if record is None:
                    continue
                try:
                    owner = _read_owner(run_dir)
                except OwnerMarkerUnreadable:
                    continue
                if not record["refunded"]:
                    candidates.append((owner, run_dir))
                elif record.get("refund_reason") == _REFUND_RESTART:
                    given[owner] = given.get(owner, 0) + 1
            for owner, run_dir in candidates:
                if given.get(owner, 0) >= RESTART_REFUNDS_PER_DAY:
                    continue
                if _refund_restarted_run_locked(run_dir, owner, today):
                    given[owner] = given.get(owner, 0) + 1
                    refunded.append(run_dir.name)
    except Exception as exc:  # noqa: BLE001 - a refund never stops the server from starting
        print(f"[api] restart refunds stopped early: {type(exc).__name__}", file=sys.stderr)
    return refunded


def _refund_restarted_run_locked(run_dir: Path, owner: str | None, today: date) -> bool:
    try:
        if _daily_counts.get(owner, 0) <= 0 or not _stopped_by_restart(run_dir):
            return False
        _write_daily_charge(run_dir, today, refunded=True, refund_reason=_REFUND_RESTART)
        if not _refund_daily_charge_locked(owner, today, _charged_token(run_dir)):
            # Still charged, so the page must not say otherwise.
            _write_daily_charge(run_dir, today)
            print("[api] restart refund could not be persisted; charge retained", file=sys.stderr)
            return False
        trial = _release_trial_locked(run_dir)
        print(f"[api] run {run_dir.name}: stopped by a restart, daily unit refunded"
              f"{' with its trial assessment' if trial else ''}", file=sys.stderr)
        return True
    except Exception as exc:  # noqa: BLE001 - one damaged run must not keep the others charged
        print(f"[api] restart refund skipped for {run_dir.name}: {type(exc).__name__}", file=sys.stderr)
        return False


@contextmanager
def reserve_inline_paid_operation(
    *, owner: str | None, byok: bool
) -> Iterator[None]:
    """Reserve one shared slot for an in-process provider call.

    Concurrency is released in finally on success, cancellation, or failure.
    Daily accounting deliberately is not: after the extractor starts, this
    layer cannot know whether a failed provider request was billed.
    """
    with _reserve_inline_operation(owner=owner, byok=byok, admit=_admit_paid_operation_locked):
        yield


@contextmanager
def _reserve_inline_operation(*, owner: str | None, byok: bool, admit) -> Iterator[None]:
    token = object()
    with _registry_lock:
        admit(owner=owner, byok=byok)
        _inline_paid_operations[token] = byok
        _inline_owners[token] = owner
    try:
        yield
    finally:
        with _registry_lock:
            _inline_paid_operations.pop(token, None)
            _inline_owners.pop(token, None)


@contextmanager
def reserve_inline_preflight(
    *, owner: str | None, byok: bool,
) -> Iterator[Callable[[Callable[[], bool]], bool]]:
    """Hold shared capacity while reading. Charge at most once, just before dispatch."""
    with _reserve_inline_operation(owner=owner, byok=byok, admit=_check_paid_admission_locked):
        charged = False

        def charge(is_abandoned: Callable[[], bool]) -> bool:
            nonlocal charged
            with _registry_lock:
                if charged:
                    raise RuntimeError("The preflight operation has already been charged")
                if is_abandoned():
                    return False
                # Re-read today's allowance without counting the slot we own twice.
                charged_on = _check_daily_allowance_locked(owner=owner, byok=byok)
                if is_abandoned():
                    return False
                if charged_on is not None:
                    _charge_daily_ledger_locked(owner, charged_on)
                charged = True
                return True

        yield charge


def reserve_thread_paid_operation(*, owner: str | None, byok: bool) -> None:
    """Charge at selector entry; reserve until the calling thread physically exits.

    Call only inside a dedicated, already-started thread, never a reusable
    executor worker. There is intentionally no release/context-manager API:
    serialization, durable finalization and post-target exit still own capacity.
    Failure after admission cannot establish a free provider attempt and does
    not refund the daily ledger.
    """
    thread = threading.current_thread()
    if thread is threading.main_thread() or not thread.is_alive():
        raise RuntimeError("A live dedicated thread must own paid admission")
    token = _ThreadPaidToken(thread)
    with _registry_lock:
        if token in _inline_paid_operations:
            raise RuntimeError("This thread already owns paid admission")
        _admit_paid_operation_locked(owner=owner, byok=byok)
        _inline_paid_operations[token] = byok
        _inline_owners[token] = owner


def run_dir_for(run_id: str) -> Path:
    return DEFAULT_OUTPUT_ROOT / run_id


def _is_valid_run_id(run_id: str) -> bool:
    """Reject anything that could escape the outputs directory."""
    return (
        bool(run_id)
        and "/" not in run_id
        and "\\" not in run_id
        and ".." not in run_id
        and run_id == Path(run_id).name
    )


def _launch_model(byok: BYOKCredentials | None) -> str | None:
    """The model the worker will run, resolved as the worker resolves it; None when it cannot be."""
    from academic_agent.llm_config import resolve_provider_config

    try:
        if byok is not None:
            return resolve_provider_config(
                provider=byok.llm_provider, api_key=byok.llm_api_key, model=byok.llm_model,
            ).model
        return resolve_provider_config().model
    except (RuntimeError, ValueError):
        # A configuration the worker cannot use fails there, by name, as it
        # did before this limit existed; it is not the launch's to refuse.
        return None


def _write_launch_model(run_dir: Path, model: str | None) -> None:
    # Only a resume's first reads use it, and a missing record reads as
    # unknown, so a write that fails does not stop the launch. The name
    # alone: the key it was resolved with is never written.
    if model is None:
        return
    try:
        (run_dir / _LAUNCH_MODEL_FILE).write_text(json.dumps({"model": model}), encoding="utf-8")
    except OSError:
        print("[api] launch-model record could not be written", file=sys.stderr)


def _read_launch_model(run_dir: Path) -> str | None:
    """The model a resume was launched on; None when no record says."""
    try:
        record = json.loads((run_dir / _LAUNCH_MODEL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    model = record.get("model") if isinstance(record, dict) else None
    return model if isinstance(model, str) else None


def _model_key(name: object) -> str | None:
    """A model's name in the form two names are compared in; None for no name.

    A saved step keeps the name its LLM object carried and a status the
    configured one, so the same model can read "deepseek/deepseek-chat" in
    one and "deepseek-chat" in the other. The provider in front and the case
    are dropped, as token_usage drops them to find a price.
    """
    if not isinstance(name, str):
        return None
    return name.strip().lower().rsplit("/", 1)[-1] or None


def _thinking_required(model: str) -> bool:
    """Whether `model` is known to run only in thinking mode.

    Known one of two ways, both learned from the model's own refusal of
    non-thinking mode (llm_parameter_fallback): this process saw it, which a
    topic preview does on its first request, or the worker of an earlier run
    of the model did and marked its status.json (pipeline_worker
    write_status). Not a list of model names: such a list would be wrong with
    the next model, as llm_parameter_fallback explains. The first run of a
    new model with no preview before it is not known yet and keeps 30
    minutes; its worker marks the record for the runs after it.
    """
    from academic_agent import llm_parameter_fallback as parameter_fallback

    with _thinking_lock:
        if model in _thinking_models:
            return True
    if parameter_fallback.requires_thinking(model):
        return True
    try:
        recent = run_directories()[:_THINKING_SCAN_RUNS]
    except OSError:
        # An unreadable output root does not stop a launch over its limit.
        return False
    for run_dir in recent:
        try:
            status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(status, dict) and status.get("llm_model") == model
                and status.get("thinking_required") is True):
            # A model does not start accepting non-thinking mode, so the
            # answer is kept for the life of the process.
            with _thinking_lock:
                _thinking_models.add(model)
            return True
    return False


def _hard_timeout_seconds(byok: BYOKCredentials | None) -> int:
    """This run's limit: longer for a model known to run only in thinking mode."""
    model = _launch_model(byok)
    if model is not None and _thinking_required(model):
        return THINKING_TIMEOUT_SECONDS
    return TIMEOUT_SECONDS


def time_limit_for(byok: BYOKCredentials | None) -> int:
    """The limit a run launched now on `byok` (None: the deployment's keys) would be given.

    POST /api/plan says it beside the button that starts the run. The preview
    has just made its request to the same model, and a refusal of
    non-thinking mode is learned there, so a thinking-only model met for the
    first time is already known when this is asked.
    """
    return _hard_timeout_seconds(byok)


def _start_run_from_spec(
    spec: RunSpec,
    *,
    byok: BYOKCredentials | None = None,
    owner: str | None = None,
    resume_from: str | None = None,
    auxiliary_pdf_reference: dict | None = None,
    token_name: str | None = None,
    token_limit: TokenLimit | None = None,
) -> tuple[str, Path]:
    """Launch a worker subprocess. Returns (run_id, run_dir).

    `byok`, if given, is billed to the requester, not the deployment — so it
    is exempt from the daily cap, which exists only to bound the operator's
    own bill. The concurrency cap still applies to every run regardless of
    who is paying: it protects host resources, not a wallet.

    BYOK runs are additionally bounded by BYOK_MAX_CONCURRENT. Being exempt
    from the daily cap otherwise let anonymous traffic hold every slot — and
    a submission with a wrong key holds one while it fails — so the visitors
    who cost the operator nothing could shut out the code holders the
    deployment exists for.

    `owner` is the access.owner_id() of whichever code authorized this run —
    None for BYOK (and for a deployment with no code configured at all). Also
    what DAILY_CAP is scoped by: each owner gets their own budget, not one
    pool every code holder draws from together. Written to the run directory
    so list_runs() can show each code holder only the runs made under their
    own code.

    `token_limit` is the access token that asked, when it has a daily limit of
    its own: the run then counts for the token as well as for `owner`.
    """
    # Claim the wallet budget and the shared provider/host slot in one atomic
    # step. The placeholder remains visible while the slow filesystem and
    # subprocess launch happen outside the lock, so a concurrent PDF
    # extraction cannot slip through the same slot.
    run_id = create_run_id()
    # The receipt reservation predates admission and this resource binding
    # predates Popen. A crash cannot erase both the key and the intended run
    # identity, but binding alone deliberately does not assert launch success.
    from api.receipts import bind_resource
    bind_resource(run_id)
    charged_on: date | None = None
    token_id = token_limit.token_id if token_limit is not None else None
    with _registry_lock:
        charged_on = _admit_paid_operation_locked(
            owner=owner, byok=byok is not None, token=token_limit
        )
        try:
            _registry[run_id] = _Handle(
                run_id=run_id, topic=spec.topic, proc=_PendingProcess(), log_file=None,
                byok=byok is not None, owner=owner,
            )
        except BaseException:
            if not _refund_daily_charge_locked(owner, charged_on, token_id):
                print(
                    "[api] paid-operation refund could not be persisted; charge retained",
                    file=sys.stderr,
                )
            raise

    run_dir = run_dir_for(run_id)

    # Any failure from here on must release the reserved slot, or the cap
    # leaks permanently: a placeholder counts as alive and nothing else
    # removes it. This has to start at run_dir.mkdir, not just the Popen
    # call below — a mkdir failure (e.g. an unwritable outputs volume) is
    # exactly the kind of failure this guards against, and one that left
    # outside the boundary leaked a slot per attempt with no way to clear
    # it short of restarting the process.
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        spec_path = spec.save(run_dir)
        if owner is not None:
            (run_dir / _OWNER_FILE).write_text(owner, encoding="utf-8")
        _record_funding(run_dir, owner=owner, byok=byok)
        _write_daily_charge(run_dir, charged_on, token_id=token_id)
        # A resume launches here too, from its parent's spec, so it gets the marker as well.
        _write_search_plan(run_dir, spec)
        if token_name is not None:
            _write_token_name(run_dir, token_name)
        if resume_from is not None:
            # Snapshot before Popen. The source can be deleted manually or by
            # retention while the child is starting; making the worker read
            # it later would turn a valid recovery request into a race. The
            # child copy contains only manifests and non-secret outputs.
            if not _is_valid_run_id(resume_from):
                raise RunNotFound(f"Invalid run id: {resume_from!r}")
            source_directory = run_dir_for(resume_from).resolve(strict=True)
            output_root = DEFAULT_OUTPUT_ROOT.resolve()
            if source_directory.parent != output_root:
                raise RunNotFound(f"No run with id {resume_from}")
            source_checkpoints = (source_directory / "checkpoints").resolve(strict=True)
            if source_checkpoints.parent != source_directory:
                raise OSError("Source checkpoint directory escaped its run directory.")
            snapshot_root = run_dir / RESUME_SNAPSHOT_DIRECTORY
            shutil.copytree(source_checkpoints, snapshot_root / "checkpoints")
            _write_launch_model(run_dir, _launch_model(byok))

            from academic_agent.auxiliary_usage import run_reference
            auxiliary_pdf_reference = run_reference(source_directory)

        # Freeze only the authorized PDF association, not parent helper costs.
        from academic_agent.auxiliary_usage import Collector, FILE_NAME, encode_handoff
        initial_auxiliary = Collector(run_dir / FILE_NAME, pdf_reference=auxiliary_pdf_reference)
        auxiliary_handoff = encode_handoff(initial_auxiliary.snapshot())


        # One deadline travels to both the worker and the parent reaper. The
        # monotonic handle remains authoritative here; the wall value is
        # converted once by the child so clock changes cannot extend it.
        # Decided before the clock starts: the record scan reads files.
        hard_timeout_seconds = _hard_timeout_seconds(byok)
        worker_started = time.monotonic()
        worker_started_at = datetime.now(UTC)
        hard_deadline_epoch = time.time() + hard_timeout_seconds
        cmd = [
            sys.executable, "-m", "academic_agent.pipeline_worker",
            "--run-spec", str(spec_path),
            "--auxiliary-handoff", auxiliary_handoff,
            "--hard-deadline-epoch", repr(hard_deadline_epoch),
            "--hard-timeout-seconds", str(hard_timeout_seconds),
        ]
        # Keep the explicit flags for CLI/process introspection and backwards
        # compatibility, while RunSpec remains the worker's authoritative
        # contract. The worker verifies and then overwrites these values from
        # the frozen spec, so duplicated argv cannot cause identity drift.
        if spec.language is not None:
            cmd += ["--language", spec.language]
        if spec.weight_profile is not None:
            cmd += ["--weight-profile", spec.weight_profile]

        if resume_from is not None:
            # The id remains provenance; the worker reads the immutable local
            # snapshot above rather than racing the source directory.
            cmd += ["--resume-from", resume_from]

        # Keep option-shaped topics on the positional side of argparse's boundary.
        cmd += ["--", run_id, spec.topic]

        # BYOK credentials travel as env, never as argv: command-line arguments
        # are visible to any other process on the same host via `ps`/the process
        # list, which a shared or multi-tenant deployment cannot rule out.
        env = byok.as_env(os.environ) if byok is not None else None

        log_file = open(run_dir / "process.log", "w", encoding="utf-8")
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_file, env=env)
        except BaseException:
            log_file.close()
            raise
    except BaseException:
        with _registry_lock:
            _registry.pop(run_id, None)
            # No worker exists, so no LLM/search provider could have been
            # reached. Unlike a failed running worker, this attempt is safe
            # to refund rather than silently consuming the user's day.
            refunded = _refund_daily_charge_locked(owner, charged_on, token_id)
            if not refunded:
                print(
                    "[api] paid-operation refund could not be persisted; charge retained",
                    file=sys.stderr,
                )
        if refunded and charged_on is not None and run_dir.is_dir():
            # The ledger refund above is what reopens the day. The marker only
            # tells the page, so its failure must not replace the launch error.
            try:
                _write_daily_charge(run_dir, charged_on, refunded=True, refund_reason=_REFUND_LAUNCH_FAILED,
                                    token_id=token_id)
            except OSError:
                print("[api] daily-charge marker could not record the refund", file=sys.stderr)
        raise

    with _registry_lock:
        # byok has to be carried across: this replaces the placeholder handle
        # reserved above, and dropping the flag here would clear it the moment
        # the process actually started — so the limit would only ever see runs
        # that had not launched yet, which is to say none of them.
        _registry[run_id] = _Handle(
            run_id=run_id, topic=spec.topic, proc=proc, log_file=log_file,
            started=worker_started,
            started_at=worker_started_at,
            byok=byok is not None, owner=owner,
            hard_timeout_seconds=hard_timeout_seconds,
        )
    return run_id, run_dir

def _spec_from_submission(
    topic: str,
    language: str | None,
    weight_profile: str | None,
    paper_json_path: str | None,
    decision_context: DecisionContext | None,
    search_plan: SearchPlan | None = None,
    paper_overrides: PaperOverrides | None = None,
) -> RunSpec:
    """Freeze a submission before reserving money or starting its worker."""

    paper_contribution = None
    if paper_json_path is not None:
        path = Path(paper_json_path)
        if not path.is_file():
            raise OSError(f"Paper contribution no longer exists: {path.name}")
        try:
            candidate = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OSError(f"Could not read paper contribution: {exc}") from exc
        if not isinstance(candidate, dict):
            raise OSError("Paper contribution must be a JSON object.")
        paper_contribution = candidate

    # Work on a run-owned copy. Never write corrections into the pending paper
    # store: another assessment may intentionally use its original reading.
    changes = paper_overrides.model_dump() if paper_overrides is not None else {}
    if changes and paper_contribution is None:
        raise ValueError("Paper corrections require a stored reading")
    changes = {key: value for key, value in changes.items() if paper_contribution.get(key) != value}
    if changes:
        paper_contribution = {**paper_contribution, **changes}

    return RunSpec(
        topic=topic,
        language=language,
        weight_profile=weight_profile,
        paper_contribution=paper_contribution,
        paper_overrides=PaperOverrides(**changes) if changes else None,
        decision_context=decision_context,
        search_plan=search_plan,
    )


def start_run(
    topic: str,
    language: str | None = None,
    weight_profile: str | None = None,
    paper_json_path: str | None = None,
    decision_context: DecisionContext | None = None,
    byok: BYOKCredentials | None = None,
    owner: str | None = None,
    auxiliary_pdf_reference: dict | None = None,
    search_plan: SearchPlan | None = None,
    paper_overrides: PaperOverrides | None = None,
    token_name: str | None = None,
    token_limit: TokenLimit | None = None,
) -> tuple[str, Path]:
    """Launch a new worker from a durable, non-secret input contract."""

    spec = _spec_from_submission(
        topic,
        language,
        weight_profile,
        paper_json_path,
        decision_context,
        search_plan,
        paper_overrides,
    )
    return _start_run_from_spec(spec, byok=byok, owner=owner,
                                auxiliary_pdf_reference=auxiliary_pdf_reference, token_name=token_name,
                                token_limit=token_limit)


def resume_run(
    source_run_id: str,
    *,
    byok: BYOKCredentials | None = None,
    owner: str | None = None,
    token_name: str | None = None,
    token_limit: TokenLimit | None = None,
) -> tuple[str, Path]:
    """Launch an immutable child run that may reuse the source's checkpoints.

    The failed source directory is never rewritten.  That preserves the crash
    evidence and avoids a restarted worker racing a reader of the original
    capability URL.  The child receives fresh credentials through the normal
    subprocess boundary and copies each reused checkpoint into its own run.
    """

    if not _is_valid_run_id(source_run_id):
        raise RunNotFound(f"Invalid run id: {source_run_id!r}")
    source_directory = run_dir_for(source_run_id)
    if not source_directory.is_dir():
        raise RunNotFound(f"No run with id {source_run_id}")

    state = get_state(source_run_id)["state"]
    if state not in {"failed", "cancelled", "timeout"}:
        if state == "running":
            raise RunNotResumable(
                "A running assessment cannot be resumed.",
                "run_still_running",
            )
        if state == "completed":
            raise RunNotResumable(
                "A completed assessment has no unfinished work to resume.",
                "run_already_completed",
            )
        raise RunNotResumable(
            "An assessment with unreadable state cannot be resumed safely.",
            "run_progress_unusable",
        )

    try:
        spec = RunSpec.load(source_directory)
    except (OSError, ValueError) as exc:
        raise RunNotResumable(
            "This run predates durable input contracts or its contract is unreadable.",
            "run_progress_unusable",
        ) from exc

    # Retrieval is the root of every task identity.  Starting a paid child
    # without an intact commit could only produce a full rerun while claiming
    # to be recovery. Existence alone is insufficient: a truncated manifest or
    # missing content-addressed payload used to pass this endpoint, consume a
    # daily charge, and reach the worker before being discovered as corrupt.
    retrieval = CheckpointStore(source_directory).inspect_existing("retrieval")
    if retrieval.state != "reusable" or retrieval.manifest is None:
        raise RunNotResumable(
            "This run has no intact retrieval checkpoint to resume.",
            "run_progress_unusable",
        )

    # Bind the root checkpoint to the durable input contract before admitting
    # paid work. Revision and date are intentionally left to the worker: a
    # valid-but-stale checkpoint is an explicit cold start, while a checkpoint
    # copied from another input is not evidence that this run can be resumed.
    if retrieval.manifest.identity.input_sha256 != hash_json(spec):
        raise RunNotResumable(
            "The retrieval checkpoint does not match this run's input contract.",
            "run_progress_unusable",
        )

    return _start_run_from_spec(
        spec,
        byok=byok,
        owner=owner,
        resume_from=source_run_id,
        token_name=token_name,
        token_limit=token_limit,
    )


@contextmanager
def _stop_worker(run_id: str) -> Iterator[tuple[_Handle, str]]:
    """Own a stop until the caller has finished publishing its outcome.

    Do not hold the global lock during wait/kill or filesystem writes: doing
    so would stall health, polling and unrelated admissions for up to ten
    seconds. Claim under the lock, then retain that claim across slow work.
    Launch reservations are not processes; rejecting them is safer than
    acknowledging a no-op stop followed by Popen installing a live worker.
    """
    with _registry_lock:
        handle = _registry.get(run_id)
        if handle is None:
            raise RunNotFound(f"No live run with id {run_id}")
        if _stop_claims.get(run_id) is handle or isinstance(handle.proc, _PendingProcess):
            raise RunStillActive("Run is starting or already stopping. Refresh its status.")
        _stop_claims[run_id] = handle
    stopped = False
    try:
        try:
            method = handle.terminate()
        except (OSError, subprocess.SubprocessError) as exc:
            raise RunStopFailed("Worker stop could not be confirmed.") from exc
        stopped = True
        yield handle, method
    finally:
        with _registry_lock:
            if stopped and _registry.get(run_id) is handle:
                _registry.pop(run_id)
            if _stop_claims.get(run_id) is handle:
                _stop_claims.pop(run_id)


def cancel_run(run_id: str) -> None:
    """Stop a live process without reporting a natural exit as cancellation."""
    with _stop_worker(run_id) as (handle, method):
        if method == "already_exited":
            raise RunNotFound(f"No live run with id {run_id}")
        try:
            (run_dir_for(run_id) / _CANCEL_MARKER).write_text(
                datetime.now(UTC).isoformat(), encoding="utf-8"
            )
        except OSError:
            # A storage fault may lose the legacy marker; the independent
            # immutable publication below is still attempted. API deletion
            # and retention cannot remove the directory while we own it.
            pass
        try:
            _commit_external_terminal(
                handle,
                state="cancelled",
                reason_code="user_cancelled",
                termination_method=method,
                timeout_seconds=_watchdog_timeout_seconds(handle),
            )
        except (OSError, ValueError) as exc:
            # Keep the historical best-effort audit boundary separate from
            # failure to stop a process. The worker has physically stopped.
            print(f"[api] terminal record failed for {run_id}: {exc}", file=sys.stderr)



def delete_run(run_id: str) -> None:
    """Permanently remove a finished run's directory and every artifact in it.

    Refuses a run that is still active — cancel_run() first — so a delete
    can never pull the filesystem out from under a subprocess still writing
    to it. The registry check and the active-run rejection happen under the
    lock together so a run that starts finishing mid-call cannot slip
    through between the two.
    """
    if not _is_valid_run_id(run_id):
        raise RunNotFound(f"Invalid run id: {run_id!r}")

    run_dir = run_dir_for(run_id)
    if not run_dir.is_dir():
        raise RunNotFound(f"No run with id {run_id}")

    with _registry_lock:
        handle = _registry.get(run_id)
        if handle is not None and _occupies_slot(run_id, handle):
            raise RunStillActive(f"Run {run_id} is still active — cancel it first")
        _registry.pop(run_id, None)

    shutil.rmtree(run_dir)


def _watchdog_timeout_seconds(handle: _Handle) -> int:
    """Use the launch duration; older/manual handles retain the old policy."""
    timeout = getattr(handle, "hard_timeout_seconds", None)
    return timeout if type(timeout) is int and timeout > 0 else TIMEOUT_SECONDS


def reap_timeouts() -> list[str]:
    """Kill runs past the deadline. Returns the run_ids that were killed."""
    killed: list[str] = []
    # Snapshot candidates only. Each is claimed just before its stop, allowing
    # concurrent cancellation to win without releasing capacity prematurely.
    with _registry_lock:
        expired = [
            rid for rid, h in _registry.items()
            # A launch thread can replace an old reservation with a fresh
            # process before claim. Never carry the reservation's age into
            # the new worker's deadline merely because their run id matches.
            if not isinstance(h.proc, _PendingProcess) and h.alive()
            and h.elapsed > _watchdog_timeout_seconds(h)
        ]

    failures = []
    for run_id in expired:
        try:
            with _stop_worker(run_id) as (handle, method):
                if method == "already_exited":
                    # It won the race with the watchdog; do not relabel it.
                    continue
                timeout_seconds = _watchdog_timeout_seconds(handle)
                try:
                    (run_dir_for(run_id) / "error.log").write_text(
                        f"Analysis timed out after {timeout_seconds // 60} minutes.",
                        encoding="utf-8",
                    )
                except OSError:
                    # The immutable record below is authoritative; this text
                    # file is retained only for historical readers.
                    pass
                try:
                    _commit_external_terminal(
                        handle,
                        state="timeout",
                        reason_code="hard_timeout",
                        termination_method=method,
                        timeout_seconds=timeout_seconds,
                    )
                except (OSError, ValueError) as exc:
                    print(f"[api] terminal record failed for {run_id}: {exc}", file=sys.stderr)
                killed.append(run_id)
        except (RunNotFound, RunStillActive):
            # A pending launch has no process deadline yet; a concurrent
            # stopper owns its exit. Neither is a second watchdog stop.
            continue
        except RunStopFailed as exc:
            # The failed claim was released, but the handle never left the
            # registry. Later admission still counts it and reaping can retry.
            failures.append(run_id)
            # Preserve the actual OS/wait diagnostic in operator logs only;
            # the HTTP cancellation path emits a stable, non-secret message.
            print(f"[api] timeout termination failed for {run_id}: {exc.__cause__ or exc}", file=sys.stderr)
    if failures:
        raise RuntimeError(f"Timeout termination failed for {len(failures)} run(s)")
    return killed


def shutdown_all() -> None:
    """Terminate every live run. Called on application shutdown."""
    with _registry_lock:
        run_ids = list(_registry)
    failures = []
    for run_id in run_ids:
        try:
            with _stop_worker(run_id):
                pass
        except RunNotFound:
            continue
        except (RunStopFailed, RunStillActive) as exc:
            # One inaccessible process must not prevent stopping the rest.
            # ASGI normally drains requests before shutdown; if a launch or
            # stop is still outstanding, retain it and report incomplete
            # shutdown rather than clearing ownership or stopping it twice.
            failures.append(exc)
    if failures:
        raise RuntimeError(f"Shutdown could not stop {len(failures)} worker(s)") from failures[0]


class StatusUnreadable(Exception):
    """status.json exists but cannot be read as a usable progress object.

    Distinct from "not written yet", which is an empty dict and means the run
    has only just started. Conflating them made a torn read look like a run
    that had produced no status at all, which get_state() derives as failed.
    """


def _read_status(run_dir: Path) -> dict:
    """The run's status, or {} when it has not been written yet.

    Raises StatusUnreadable for a file that is present but unparseable. The
    worker now writes atomically so this should not happen from a torn read,
    but a truncated file on a full disk still must not be reported as a
    failed run — the run may have finished perfectly.
    """
    return _read_status_snapshot(run_dir)[0]


def _read_status_snapshot(run_dir: Path) -> tuple[dict, str]:
    """Classify absence during the read, not with a racy second exists() call.

    Keep legacy optional fields optional. This validates the container and
    outcome flags, not every historical nested audit schema. In particular,
    JSON null/arrays are parseable but cannot support .get(), and the string
    "false" must not become a truthy completion flag. Do not repair stored
    bytes while serving a capability URL.
    """
    path = run_dir / "status.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, "absent"
    except (OSError, UnicodeError):
        raise StatusUnreadable(str(path)) from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StatusUnreadable(f"{path}: {exc}") from exc
    if (
        not isinstance(data, dict)
        or ("done" in data and not isinstance(data["done"], bool))
        or (data.get("error") is not None and not isinstance(data["error"], str))
    ):
        raise StatusUnreadable(f"{path}: invalid progress container or outcome flags")
    return data, "readable"


def _external_usage_accounting(
    status: dict,
    *,
    ended_at: datetime,
) -> UsageAccounting:
    """Classify the last worker snapshot after an external process stop.

    Even a durable snapshot is only a lower bound: the killed request may
    have reached the provider before its usage counters returned. No snapshot
    is reported as unavailable, never as zero.
    """

    usage = status.get("usage")
    has_trustworthy_snapshot = (
        isinstance(usage, dict) and not usage.get("collection_error")
    )
    return UsageAccounting(
        state="lower_bound" if has_trustworthy_snapshot else "unavailable",
        snapshot_at=ended_at,
        through_stage=str(status.get("stage") or ""),
        run_complete=False,
        in_flight_request_may_have_spent=True,
    )


def _commit_external_terminal(
    handle: _Handle,
    *,
    state: str,
    reason_code: str,
    termination_method: str,
    timeout_seconds: int | None,
) -> None:
    """Persist facts the stopped worker can no longer record itself."""

    run_dir = run_dir_for(handle.run_id)
    try:
        status = _read_status(run_dir)
    except StatusUnreadable:
        # Terminal state remains knowable even when the last live projection
        # is damaged. Its missing stage/usage must stay unavailable rather
        # than preventing the stronger process outcome from being committed.
        status = {}
    ended_at = datetime.now(UTC)
    accounting = _external_usage_accounting(status, ended_at=ended_at)
    record = TerminalRecord(
        state=state,
        reason_code=reason_code,
        termination_method=termination_method,
        started_at=handle.started_at,
        ended_at=ended_at,
        elapsed_seconds=handle.elapsed,
        last_stage=str(status.get("stage") or ""),
        timeout_seconds=timeout_seconds,
        usage=status.get("usage"),
        usage_accounting=accounting,
        checkpointing=status.get("checkpointing"),
        recovery=status.get("recovery"),
    )
    commit_terminal_record(run_dir, record)


def _read_terminal(run_dir: Path) -> tuple[TerminalRecord | None, dict | None]:
    """Return a valid record and its projection, or an explicit unreadable state."""

    try:
        record = load_terminal_record(run_dir)
    except TerminalRecordUnreadable:
        return None, {"record_state": "unreadable"}
    if record is None:
        return None, None
    return record, record.public_projection()


def read_steps(run_id: str, since: int = 0) -> list[dict]:
    """Compatibility wrapper; `since` counts physical lines, not valid events."""
    return [event.model_dump() for event in read_step_page(run_id, since)["steps"]]


def read_step_page(run_id: str, since: int = 0) -> dict:
    """Read an append-only log without making its availability own run truth.

    Count complete physical lines even when rejected. Counting returned events
    instead duplicates later good rows forever after a bad row. Re-scan the
    prefix for advisory loss counts, but deliver only the suffix. Never consume
    a non-newline-terminated tail: even valid JSON may still be being appended.
    Binary iteration isolates one invalid UTF-8 line from its healthy neighbours.
    No raw file errors or rejected event content cross this public boundary.
    """
    if not _is_valid_run_id(run_id):
        raise RunNotFound(f"Invalid run id: {run_id!r}")

    path = run_dir_for(run_id) / "steps.jsonl"
    page = {"steps": [], "steps_next_cursor": since,
            "steps_read_state": "readable", "steps_rejected": 0}
    try:
        with path.open("rb") as handle:
            for index, line in enumerate(handle):
                if not line.endswith(b"\n"):
                    page["steps_read_state"] = "partial"
                    break
                page["steps_next_cursor"] = max(since, index + 1)
                try:
                    event = StepEvent.model_validate(json.loads(line.decode("utf-8")), strict=True)
                    if not event.type or (event.ts is not None and not math.isfinite(event.ts)):
                        raise ValueError("Invalid event identity or timestamp")
                except (ValueError, RecursionError):
                    page["steps_rejected"] += 1
                    page["steps_read_state"] = "partial"
                    continue
                if index >= since:
                    page["steps"].append(event)
    except FileNotFoundError:
        page["steps_read_state"] = "absent"
    except OSError:
        page["steps_read_state"] = "unavailable"
    return page


def _failure_reason(run_dir: Path) -> str:
    """Best internal explanation for a run that did not complete.

    This text comes from provider responses and worker stderr. It stays in
    the run directory for operators and must pass through
    _public_failure_reason() before crossing an HTTP response boundary.
    """
    try:
        msg = (run_dir / "error.log").read_text(encoding="utf-8", errors="replace").strip()
        if msg:
            return msg[:800]
    except OSError:
        pass
    try:
        log = (run_dir / "process.log").read_text(encoding="utf-8", errors="replace").strip()
        if log:
            return log[-800:]
    except OSError:
        pass
    return ""


_TIMEOUT_FAILURE_MARKERS = ("timed out", "timeout", "deadline exceeded")
# A gateway in front of the provider gave up waiting for it. Its text often
# says "timeout", which is not the run's time limit.
_GATEWAY_TIMEOUT = re.compile(r"error code: 504(?!\d)")
# The line pipeline_worker._error_text puts before a text that lacked its status.
_RECORDED_STATUS = re.compile(r"error code: \d{3}\n")
# Three readers, three wordings. A code-funded run's reader did not configure
# the model or the key; the operator did, and telling them to "check the
# model setting" sends them to a setting they cannot see (`deployment`). An
# account's run uses keys the account typed in, so the same failure is theirs
# to fix and the message says where (`own_keys`). A run with no owner keeps
# the wording written for whoever configured the deployment (`message`).
# None means the one message serves that reader too.
_OPERATOR_SIDE = " Nothing in your request caused this; the operator can find it by the run ID."
_OWN_KEYS, _DEPLOYMENT = "own_keys", "deployment"
_UNKNOWN_FAILURE = ("unknown", "The analysis failed. Retry or contact the operator with the run ID.")
_SERVER_RESTART_FAILURE = (
    "server_restart",
    "The server restarted while this run was going (for example, for an update), "
    "which stopped it. This is not a problem with your topic or key.",
)
_SERVER_STARTED_AT = datetime.now(UTC)


def _run_started_at(run_id: str) -> datetime | None:
    """Parse the UTC timestamp prefix of a run ID (`YYYYMMDDTHHMMSSZ-<hex>`)."""
    prefix = run_id.split("-", 1)[0]
    try:
        return datetime.strptime(prefix, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def deletes_after(run_id: str, retention_days: int | None = None) -> datetime | None:
    """The time after which prune_expired_runs() deletes this run, or None.

    None where runs are not deleted. The reads and the cleanup both take the
    time from here, so a page cannot name a day the cleanup does not keep to.
    It is a "not before": the run goes with the first cleanup after it.
    """
    days = RUN_RETENTION_DAYS if retention_days is None else retention_days
    started = _run_started_at(run_id)
    if days <= 0 or started is None:
        return None
    try:
        return started + timedelta(days=days)
    except OverflowError:
        # A limit that ends after the last year a date can hold deletes nothing.
        return None


def _started_before_server(run_id: str) -> bool:
    started = _run_started_at(run_id)
    return started is not None and started < _SERVER_STARTED_AT


@dataclass(frozen=True)
class _FailureCategory:
    """One recognised cause: a stable code for clients, and what each reader is told."""

    code: str
    markers: tuple[str, ...]
    message: str
    deployment: str | None = None
    own_keys: str | None = None
    # Newly recognised provider phrases run after existing causes, so naming
    # them cannot take a run into or out of the unreachable-provider refund.
    late_markers: tuple[str, ...] = ()

    def matches(self, lowered: str, *, late: bool = False) -> bool:
        for marker in self.late_markers if late else self.markers:
            if marker.startswith("error code: "):
                # A status phrase, never a prefix of a longer number such as
                # "error code: 5000". Other markers keep their literal matching.
                if re.search(re.escape(marker) + r"(?!\d)", lowered):
                    return True
            elif marker in lowered:
                return True
        return False

    def wording(self, funded_by: str | None) -> str:
        if funded_by == _DEPLOYMENT and self.deployment:
            return self.deployment
        if funded_by == _OWN_KEYS and self.own_keys:
            return self.own_keys
        return self.message


# Said in every cause that is the server's: the path to a provider, the run's
# own time limit. The owner of the 2026-11-27 run that stopped before scoring
# was told "The analysis failed" and suspected their key and their topic.
_NOT_YOURS = " Nothing in your topic or keys caused this."
_UNREACHABLE_MESSAGE = "An upstream service could not be reached." + _NOT_YOURS + " Retry later."

# Read ahead of every category, "timeout" above all: a provider request the
# transport cut says "Request timed out.", and that category would answer it
# with "retry with a narrower topic", advice about a limit this failure never
# reached. These three are what the OpenAI-compatible SDK raises and says; the
# worker records a budget refusal's cause beside it
# (pipeline_worker._error_text), so a run that ran out of attempts on a dead
# path is read the same way. Not a category of its own: the code is the one
# "provider_unreachable" below, and a code appears in the table once.
_TRANSPORT_CUT_MARKERS = ("request timed out", "apitimeouterror", "apiconnectionerror")

_PUBLIC_FAILURE_CATEGORIES: tuple[_FailureCategory, ...] = (
    # First, so that nothing written around it is read instead: the marker is
    # the worker's own sentence (llm_config.AnswerRefusedError) when Claude
    # ends an answer with stop_reason "refusal". Provider inspection phrases
    # wait until existing causes have been checked. No deployment wording:
    # content blocks are not operator-alertable deployment faults (#1515/#1574).
    _FailureCategory(
        "provider_content_blocked",
        ("the model declined to answer; nothing it sent was used",),
        "The model provider's content check blocked this request. Reword the topic, then start again.",
        own_keys="Your model provider's content check blocked this request. Reword the topic, "
                 "or name another model under API keys, then start again.",
        late_markers=("data_inspection_failed", "datainspectionfailed"),
    ),
    # Before other markers, so nothing written around it is read instead: the
    # marker is the worker's own sentence (llm_config.AnswerCutError), which begins with
    # the node's name and can sit inside a framework message. Before
    # 2026-11-12 a cut answer was not a failure at all; where it did fail a
    # run, it was as "quality_checks" or "provider_response_format", after
    # the cut answer had been paid for two or three times.
    _FailureCategory(
        "provider_output_limit",
        ("answer was cut at the model's output limit",),
        "The model stopped at its output limit before finishing an answer, so the analysis "
        "could not be completed. Use a model with a larger output limit, then retry.",
        deployment="The model this deployment uses stopped at its output limit before finishing "
                   "an answer." + _OPERATOR_SIDE,
        own_keys="The model you named stopped at its output limit before finishing an answer. "
                 "The report writer's answer is the whole report: of 436 measured, the median "
                 "was 5,868 tokens and the longest 13,506. Name a model with a larger output "
                 "limit under API keys, then press Resume from checkpoint.",
    ),
    # The second marker is CrewAI's own sentence for it: what a run made
    # before the wrapper named this recorded, and what any path without the
    # wrapper still raises. No operator-side wording: an empty answer can be
    # the model's response to what it was asked, so nobody is told that
    # nothing in their request caused it.
    _FailureCategory(
        "provider_empty_answer",
        ("returned an answer with no text", "invalid response from llm call - none or empty"),
        "The model returned no text for a step, three times in a row, so the analysis could not be "
        "completed. Retry, or use another model.",
        own_keys="The model you named returned no text for a step, three times in a row. Start again, "
                 "or name another model under API keys.",
    ),
    _FailureCategory(
        "timeout",
        _TIMEOUT_FAILURE_MARKERS,
        "The analysis exceeded its time limit. Retry with a narrower topic.",
    ),
    _FailureCategory(
        "provider_auth",
        (
            "invalid api key",
            "incorrect api key",
            "authentication failed",
            "authentication error",
            "unauthorized",
            "error code: 401",
        ),
        "An upstream provider rejected authentication. "
        "Check the configured credentials.",
        deployment="The deployment's model provider rejected its credentials." + _OPERATOR_SIDE,
        # The raw text does not reliably say which service refused, so this
        # names both keys rather than guess.
        own_keys="A provider rejected one of your keys. Check the model key and the search key "
                 "under API keys, then start again.",
    ),
    # A model switch can leave the deployment pointing at a model its key
    # cannot use. Each case says what the operator has to change; the provider
    # body itself stays in the run's error artifact.
    _FailureCategory(
        "provider_free_quota",
        ("freetieronly", "free tier", "free quota"),
        "The configured model's free quota is used up. "
        "Switch to another model or enable paid use, then retry.",
        deployment="The free quota of the model this deployment uses is used up." + _OPERATOR_SIDE,
        own_keys="The free quota of the model you named is used up. Name another model under "
                 "API keys, or enable paid use with your provider, then start again.",
    ),
    _FailureCategory(
        "provider_billing",
        ("arrearage", "good standing", "overdue payment"),
        "The model provider account cannot be billed. "
        "Check its balance, then retry.",
        deployment="The deployment's model provider account cannot be billed." + _OPERATOR_SIDE,
        own_keys="Your model provider account cannot be billed. Check its balance with the "
                 "provider, then start again.",
        late_markers=("insufficient balance", "credit balance is too low", "billing_error", "error code: 402"),
    ),
    # Not "provider_auth": the key can be a good one that may not use this
    # model, and some providers answer a whole region this way.
    _FailureCategory(
        "provider_access_refused",
        (),
        "The model provider refused access. The configured key may not be allowed to use this model, "
        "or the provider may not serve this region. Check both with the provider, then retry.",
        deployment="The model provider refused access to this deployment." + _OPERATOR_SIDE,
        own_keys="Your model provider refused access. Your key may not be allowed to use this model, "
                 "or the provider may not serve your region. Check both with the provider, then start again.",
        late_markers=("error code: 403",),
    ),
    _FailureCategory(
        "provider_model_unavailable",
        ("model_not_found", "does not exist or you do not have access", "model not exist"),
        "The configured model is not available to this deployment's key. "
        "Check the model setting.",
        deployment="The model this deployment is set to is not available to its key." + _OPERATOR_SIDE,
        own_keys="Your key cannot use the model you named. Check the model name under API keys, "
                 "then start again.",
    ),
    _FailureCategory(
        "provider_request_rejected",
        ("invalid_parameter_error", "invalidparameter"),
        "The configured model rejected the request. "
        "Check that the model setting names a model this pipeline supports.",
        deployment="The model this deployment is set to rejected the request." + _OPERATOR_SIDE,
        own_keys="The model you named rejected the request. Name a model that supports JSON "
                 "output under API keys, then start again.",
    ),
    _FailureCategory(
        "provider_rate_limited",
        (
            "rate limit",
            "rate_limit",
            "insufficient_quota",
            "quota exceeded",
            "error code: 429",
        ),
        "An upstream provider rate or quota limit was reached. Retry later.",
        own_keys="One of your providers reached its rate or quota limit. Retry later, or check "
                 "your quota with the provider.",
    ),
    # source_pipeline.UNTRANSLATED_TOPIC_ERROR: a topic the model never turned
    # into English stops before any search. Four production runs (2026-11-23)
    # searched a Chinese topic as typed, kept unrelated papers and failed later
    # as "unknown". Not "insufficient_evidence": nothing was looked for, so a
    # count of papers found would say the wrong thing. No operator wording:
    # the reading can also be one the reader confirmed in another language.
    _FailureCategory(
        "topic_not_translated",
        ("no english search phrase",),
        "The topic was not turned into an English search phrase, so nothing was searched.",
        own_keys="The topic was not turned into an English search phrase, so nothing was searched. "
                 "If your model did not answer, check its key and name under API keys, then start again.",
    ),
    _FailureCategory(
        "insufficient_evidence",
        (
            "validated sources",
            "sourcecollectionerror",
            "source collection",
            "retrieval produced",
        ),
        "The system could not collect enough validated evidence for this topic. "
        "Retry later or refine the topic.",
    ),
    _FailureCategory(
        "provider_response_format",
        (
            "response_format",
            "failed to convert text into a pydantic model",
            "not json serializable",
            "jsondecodeerror",
            "invalid json",
        ),
        # Said as what happened. It ended "Retry the analysis.", which after a
        # failure the model caused sends the reader back to the same failure;
        # what to do next is the page's (run.js FAILURE_NEXT). No wording for
        # the deployment's keys: that would make it a cause the operator is
        # alerted for (OPERATOR_FAILURE_CODES), and which causes those are
        # is not a matter of wording.
        "The model's answer did not come back in the form the analysis requires (structured JSON), "
        "so it could not be read.",
        own_keys="The answer of the model you named did not come back in the form the analysis requires "
                 "(structured JSON), so it could not be read. If it happens again, name another model "
                 "under API keys.",
    ),
    _FailureCategory(
        "quality_checks",
        (
            "guardrail",
            "blocking validation errors",
            "evidence validation failed",
            "final report validation failed",
        ),
        "The model's answers did not come back in the form the analysis requires, so they did not "
        "pass its checks.",
        own_keys="The answers of the model you named did not come back in the form the analysis requires, "
                 "so they did not pass its checks. If it happens again, name another model under API keys.",
    ),
    _FailureCategory(
        "provider_unreachable",
        (
            "connection error",
            "connection refused",
            "connection reset",
            "network error",
            "name resolution",
            "temporarily unavailable",
            "service unavailable",
        ),
        _UNREACHABLE_MESSAGE,
    ),
    # After unreachable: "503 - Service Unavailable" keeps that cause and its
    # refund. A 5xx alone says the provider answered with a fault, not that it
    # could not be reached; it must not acquire a refund by being named here.
    _FailureCategory(
        "provider_error",
        ("error code: 500", "error code: 502", "error code: 503", "error code: 504", "error code: 529",
         "overloaded_error"),
        "The model provider had a fault of its own." + _NOT_YOURS + " Retry later.",
        own_keys="Your model provider had a fault of its own." + _NOT_YOURS + " Retry later.",
    ),
    # The run's own time budget refused a model call before sending it
    # (llm_config._CallBudget.require_window, whose sentence the marker is):
    # what is left before the run's limit is shorter than the window one
    # attempt is planned for. Production 2026-11-27 and 2026-11-18: a model
    # that cannot turn thinking off asks for 300 s, the reviewer came back
    # 25:31 and 25:38 into a 30-minute run, the scorer had 200 s and was not
    # started, and the page said "The analysis failed", the sentence for a
    # cause nobody could name. The resumes, on a fresh limit, scored in about
    # 3:35. Last on purpose: a refusal after a dead connection carries its
    # cause and is read above as the unreachable provider, whose refund is
    # decided by this same reading, and the scorer's role in the sentence
    # carries the topic. So whatever an earlier marker matches keeps the code
    # it had; only text that matched nothing (and read "unknown") moves.
    # Since 2026-11-28 the same budget also cuts a streamed call still going
    # at its node's deadline (llm_config._CutAtDeadline, same marker), which
    # until then ran on until the watchdog killed the run. A cut review is
    # not a failure (the draft is delivered unreviewed); a cut writer or
    # scorer is, and the sentence says a step can be stopped as well as not begun.
    _FailureCategory(
        "run_time_limit",
        ("a bounded provider attempt requires",),
        "The run reached its time limit before the next step could finish, so that step was stopped "
        "or not begun." + _NOT_YOURS
        + " The finished steps are saved. On the same model, resuming from the checkpoint does only "
        "what is left; on another model, only the search results are reused.",
    ),
)


# The causes whose wording tells an access-code reader that nothing in their
# request was at fault. Those are the ones only the operator can remove.
OPERATOR_FAILURE_CODES = frozenset(
    category.code for category in _PUBLIC_FAILURE_CATEGORIES if category.deployment)

# One quality_checks failure can come from the topic or from one bad answer,
# so its code is not among those above. This many in a row on one model whose
# answers did not have the required form are the model's, and only the
# operator can change it.
FORMAT_FAILURE_STREAK = 3
# Model -> such failures in a row on the deployment's keys. A restart forgets it.
_format_failures: dict[str, int] = {}


def drain_operator_failures() -> dict[str, int]:
    """Runs on the deployment's keys that failed for an operator's reason, since the last call.

    Counted by failure code, for the operator alert. A run on the requester's
    own keys is never counted: its failure is theirs to act on and the page
    tells them. The count carries no run ID; each one is written to the
    service log here, where only the operator reads it.

    What has ended can be read once, so the same reading keeps the count
    behind `models_failing_the_format`.
    """
    active_count()
    with _registry_lock:
        settled = list(_settled)
        _settled.clear()
    ended = []
    for run_id, byok in settled:
        if byok:
            continue
        try:
            ended.append((run_id, get_state(run_id)))
        except RunNotFound:
            continue
    # Exits found together are listed in the order the runs started.
    ended.sort(key=lambda run: (run[1].get("terminal") or {}).get("ended_at") or "")
    failures: dict[str, int] = {}
    for run_id, state in ended:
        code, model = state.get("error_code"), state.get("llm_model")
        rejected = read_quality_check_failure(run_id, state)
        if state.get("state") == "completed":
            _format_failures.pop(model, None)
        elif state.get("state") == "failed" and code in OPERATOR_FAILURE_CODES:
            failures[code] = failures.get(code, 0) + 1
            print(f"[api] run {run_id} on the deployment's keys failed: {code}", file=sys.stderr)
        elif model and rejected is not None and rejected.check == "analysis_format":
            _format_failures[model] = _format_failures.get(model, 0) + 1
            print(f"[api] run {run_id} on the deployment's keys failed: {code} ({rejected.check})", file=sys.stderr)
    return failures


def models_failing_the_format() -> list[str]:
    """Models with FORMAT_FAILURE_STREAK such failures or more, and no completed run since."""
    return [model for model, count in _format_failures.items() if count >= FORMAT_FAILURE_STREAK]


def _is_timeout_failure(raw_reason: object) -> bool:
    lowered = str(raw_reason).lower()
    return (any(marker in lowered for marker in _TIMEOUT_FAILURE_MARKERS)
            and not _GATEWAY_TIMEOUT.search(lowered))


def _public_failure(raw_reason: object, *, funded_by: str | None = None) -> tuple[str, str]:
    """Map untrusted diagnostics to a stable client-safe (code, message).

    Error artifacts remain untouched for operator debugging. Returning only
    allowlisted prose here prevents provider bodies, credentials, prompts,
    and host paths from being reflected by status and list endpoints.

    `funded_by` selects the wording: a run under an access code cannot act on
    the deployment's settings, and a run on an account's own keys can act on
    nothing else. The code is the same for every reader, so a client can say
    the same thing in its own language.
    """
    lowered = str(raw_reason).lower()
    if any(marker in lowered for marker in _TRANSPORT_CUT_MARKERS):
        unreachable = next(c for c in _PUBLIC_FAILURE_CATEGORIES if c.code == _REFUND_UNREACHABLE)
        return unreachable.code, unreachable.wording(funded_by)
    recorded = _RECORDED_STATUS.match(lowered)
    if recorded:
        # The status names what the text alone leaves open. It must not take a
        # refund away from a text that says the provider could not be reached.
        by_text = _public_failure(lowered[recorded.end():], funded_by=funded_by)
        if by_text[0] == _REFUND_UNREACHABLE:
            return by_text
    for category in _PUBLIC_FAILURE_CATEGORIES:
        if category.code == "provider_error":
            # Keep every earlier cause, especially the refund-bearing one.
            # Only previously unrecognised provider text reaches these new
            # phrases; the run's own time limit remains the final fallback.
            for extended in _PUBLIC_FAILURE_CATEGORIES:
                if extended.matches(lowered, late=True):
                    return extended.code, extended.wording(funded_by)
        if category.matches(lowered):
            if category.code == "timeout" and _GATEWAY_TIMEOUT.search(lowered):
                category = next(c for c in _PUBLIC_FAILURE_CATEGORIES if c.code == "provider_error")
            return category.code, category.wording(funded_by)
    return _UNKNOWN_FAILURE


def _public_failure_reason(raw_reason: object, *, code_funded: bool = False) -> str:
    """The message alone, in the wording for a code-funded reader or for none."""
    return _public_failure(raw_reason, funded_by=_DEPLOYMENT if code_funded else None)[1]


def _record_funding(run_dir: Path, *, owner: str | None, byok: object) -> None:
    """Note an account's run that the deployment paid for.

    Only an administrator reaches this (api.main._paid_owner); for every
    other account the absence of the marker means, as it always has, the
    account's own keys. Written before the worker starts, beside the owner.
    """
    if owner is not None and byok is None and accounts.is_user_owner(owner):
        (run_dir / _FUNDED_FILE).write_text(_DEPLOYMENT, encoding="utf-8")


def _funded_by(run_dir: Path) -> str | None:
    """Whose keys a run used, as far as its markers say.

    An account's run is on the account's own keys unless the funding marker
    says the deployment paid, which only an administrator's run can say.
    Any other owner is an access code, funded by the deployment. No owner
    marker is a run nobody owns, a local run or a visitor without an
    account, and says nothing either way.

    An unreadable marker still exists, so it keeps the wording an owned run
    had before accounts: this chooses a sentence, not an authorization, and
    the authorization paths handle that case themselves.
    """
    marker = run_dir / _OWNER_FILE
    if not marker.exists():
        return None
    try:
        owner = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return _DEPLOYMENT
    if not accounts.is_user_owner(owner):
        return _DEPLOYMENT
    funded = run_dir / _FUNDED_FILE
    if not funded.exists():
        return _OWN_KEYS
    try:
        return _DEPLOYMENT if funded.read_text(encoding="utf-8").strip() == _DEPLOYMENT else _OWN_KEYS
    except OSError:
        return _DEPLOYMENT


def artifact_names() -> list[str]:
    """Every artifact name the API can serve, whether or not a given run has it."""
    return sorted([*_ARTIFACTS, DRAFT_ARTIFACT])


def available_artifacts(run_dir: Path) -> list[str]:
    return [name for name, fname in _ARTIFACTS.items() if (run_dir / fname).exists()]


#: The name the draft is advertised and fetched under. Not a file of its own:
#: the text is a committed checkpoint of the report's steps (see draft_report).
DRAFT_ARTIFACT = "draft"
_STOPPED_STATES = frozenset({"failed", "cancelled", "timeout"})
#: The checkpoints a draft is read from, the later step first.
_DRAFT_NODES = ("reviewer", "writer")


@dataclass(frozen=True)
class Draft:
    """The saved report text of a run that stopped without one, and which step's it is."""

    #: "reviewer": the report after the review; "writer": before it.
    stage: str
    text: str


def draft_report(run_id: str, state: str) -> Draft | None:
    """The report as far as it got, for a run that stopped before it had one.

    The report file is written once, after the reviewer and the scorer have
    both returned. A run that failed in scoring (production, 2026-11-18: 25
    minutes and 141,000 tokens in, writer and reviewer both done) therefore
    had no report file, and its page said the run "produced no report". The
    text was on disk the whole time, as the checkpoints a resume would reuse.

    The reviewer's checkpoint comes first when it is there. It is not the
    reviewer's correction plan but the report after it: the guardrail
    (evidence.make_reviewer_guardrail) applies the plan to the writer's
    text, checks the result again and appends the Reviewer Notes, and the
    checkpoint holds what the guardrail returned. Measured on the run the
    README demo was recorded on (local, 2026-11-20): its report is that
    checkpoint with its Reviewer Notes moved to reviewer_notes.md and the
    code's applicability paragraph put in after the title, and nothing else
    differs. Until then
    the page showed the writer's text, and said it came before the review,
    for runs whose review was done (production, 2026-11-20). Without a
    usable reviewer's checkpoint the writer's is shown, as before.

    Either way the scorecard and the applicability paragraph belong to steps
    the run did not finish, and the page says which text it is above it
    (`stage`). Only for a run that has stopped and has no report; a finished
    run shows its report, and a running one is draft_in_review's. A checkpoint
    is checked against its own manifest, so a truncated or replaced file is
    passed over. Readable by whoever can read the run, like the report it
    stands in for.
    """
    if not _is_valid_run_id(run_id) or state not in _STOPPED_STATES:
        return None
    return _checkpoint_draft(run_dir_for(run_id))


#: The stages of a running run in which its draft can be read: the review,
#: which starts from the writer's saved report, and the scoring after it.
_REVIEWED_FROM_STAGES = frozenset({"review", "scoring"})


def draft_in_review(run_id: str, state: str, stage: object) -> Draft | None:
    """The report as far as it has got, for a run still going whose review has begun.

    The run of 2026-11-27 spent 8 min 57 s in its review, and the writer's
    report it was reviewing had been saved, as a checkpoint, the whole time.
    Its page showed that text only after the run had failed. Once the review
    has begun the same text is offered while the run goes on; during the
    scoring that follows, the reviewed report (the reviewer's checkpoint). A
    checkpoint is committed whole, its output before its manifest, and read
    against that manifest, so a reader meets either the saved text or none.

    Not before the review: a writer's checkpoint is the run's own text only
    once its writer has finished, which the stage line says. Not a source for
    the PDF either (get_report_pdf asks draft_report alone): an export is
    cached for good, and this text changes when the review returns.
    """
    from api.eta import stage_key

    if not _is_valid_run_id(run_id) or state != "running" or stage_key(stage) not in _REVIEWED_FROM_STAGES:
        return None
    return _checkpoint_draft(run_dir_for(run_id))


def readable_draft(run_id: str, state: str, stage: object) -> Draft | None:
    """The draft the run's reads list and its `draft` artifact serves: a stopped run's, else one in review."""
    return draft_report(run_id, state) or draft_in_review(run_id, state, stage)


def _checkpoint_draft(run_dir: Path) -> Draft | None:
    if (run_dir / _ARTIFACTS["report"]).exists():
        return None
    store = CheckpointStore(run_dir)
    for node in _DRAFT_NODES:
        inspection = store.inspect_existing(node)
        if inspection.state != "reusable":
            continue
        try:
            text = inspection.text()
        except (RuntimeError, UnicodeDecodeError):
            continue
        if text.strip():
            return Draft(stage=node, text=text)
    return None


def artifact_path(run_id: str, name: str) -> Path | None:
    """Resolve an artifact name to a path, or None if unknown/missing.

    Validates run_id itself rather than trusting the caller. Both current
    callers happen to call get_state() first, which rejects a traversing id —
    so this function was safe by call order rather than by construction, and a
    new endpoint that resolved an artifact directly would have reintroduced the
    traversal. The filename is already confined by the _ARTIFACTS allowlist.
    """
    if not _is_valid_run_id(run_id):
        return None
    fname = _ARTIFACTS.get(name)
    if fname is None:
        return None
    path = run_dir_for(run_id) / fname
    return path if path.exists() else None


def read_retrieval_shortfall(run_id: str, state: dict) -> RetrievalShortfall | None:
    """Read only saved shortage counts, without turning a missing audit into zero.

    Called at the detail/progress boundary, not by get_state(): listing old
    runs must not read their full retrieval audits. The earlier validation
    gate precedes final relevance filtering, so its stage travels with the
    counts. Topic-planning failures have not searched and are excluded.
    """
    if (not _is_valid_run_id(run_id) or state.get("state") != "failed"
            or state.get("error_code") != "insufficient_evidence"):
        return None
    try:
        data = json.loads((run_dir_for(run_id) / _ARTIFACTS["retrieval"]).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        # The public model admits only the two observed academic gates and
        # strict shortfall integers. Queries, aliases and audit text stay in
        # the existing artifact rather than becoming UI facts by inference;
        # the tallies are counts of its rows and notes, computed here.
        gate = {key: data[key] for key in ("stage", "accepted_sources", "required_sources") if key in data}
        return RetrievalShortfall.model_validate({**gate, **_academic_tally(data.get("audit"))})
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None


def read_quality_check_failure(run_id: str, state: dict) -> QualityCheckFailure | None:
    """The saved agent, check and attempt count behind a quality_checks failure."""
    if (not _is_valid_run_id(run_id) or state.get("state") != "failed"
            or state.get("error_code") != "quality_checks"):
        return None
    try:
        saved = _read_status(run_dir_for(run_id)).get("quality_check_failure")
        return QualityCheckFailure.model_validate(saved) if isinstance(saved, dict) else None
    except (StatusUnreadable, ValueError):
        return None


def read_rejected_answers(run_id: str, state: dict) -> list[RejectedAnswers] | None:
    """The saved count of rejected answers, or None for a run without a usable record."""
    if not _is_valid_run_id(run_id) or state.get("state") not in {"completed", "failed"}:
        return None
    try:
        saved = _read_status(run_dir_for(run_id)).get("rejected_answers")
        return [RejectedAnswers.model_validate(item) for item in saved] if isinstance(saved, list) else None
    except (StatusUnreadable, ValueError):
        return None


# Rows of the query audit that record the final relevance filter rather than a
# search (source_pipeline._record_relevance_filter), and the note each removal
# leaves there. A score of -1 is the filter's "names none of the setting's words".
_FILTER_ROWS = frozenset({"[Relevance-Filter]", "[Relevance-Recovery-Filter]"})
_FILTER_REMOVAL = re.compile(r"score=(-?\d+(?:\.\d+)?) \(min=-?\d+(?:\.\d+)?\) — removed '.*'", re.S)
# A candidate whose title passed the gate but whose abstract was missing or
# under 60 characters, from any academic converter; since 2026-11-27 the
# OpenAlex note also says when Semantic Scholar did not answer its lookup.
_THIN_ABSTRACT = re.compile(
    r"(?:(?:S2|arXiv|PubMed) )?abstract too thin \(\d+ chars(?:; [^)]*)?\): (.+)", re.S,
)
_UNKNOWN_TALLY = {
    "passed_sources": None, "filter_removed": None,
    "filter_removed_off_setting": None, "abstract_unavailable": None,
}


def _academic_tally(audit: object) -> dict[str, int | None]:
    """Count what a failed run's academic audit says between its queries and its minimum.

    The page's reason and the retrieval tab both need to say how many papers
    the queries accepted, how many the final filter took back and why, and how
    many on-topic candidates had no abstract. Every academic row and every note
    of a filter row has to read; otherwise all four are unknown, never zero.
    A paper met in two queries is one paper, so abstracts count distinct titles.
    """
    if not isinstance(audit, list):
        return dict(_UNKNOWN_TALLY)
    passed = removed = off_setting = 0
    thin: set[str] = set()
    for row in audit:
        if not isinstance(row, dict) or not isinstance(row.get("domain"), str):
            return dict(_UNKNOWN_TALLY)
        if row["domain"] != "academic":
            continue
        query = row.get("query")
        accepted = row.get("accepted_source_ids", [])
        notes = row.get("rejected_reasons", [])
        if (not isinstance(query, str) or not isinstance(accepted, list) or not isinstance(notes, list)
                or not all(isinstance(item, str) for item in (*accepted, *notes))):
            return dict(_UNKNOWN_TALLY)
        if query in _FILTER_ROWS:
            if accepted:
                return dict(_UNKNOWN_TALLY)
            for note in notes:
                match = _FILTER_REMOVAL.fullmatch(note)
                if match is None:
                    return dict(_UNKNOWN_TALLY)
                removed += 1
                off_setting += float(match.group(1)) < 0
            continue
        passed += len(accepted)
        for note in notes:
            match = _THIN_ABSTRACT.fullmatch(note)
            if match is not None:
                thin.add(match.group(1))
    return {
        "passed_sources": passed, "filter_removed": removed,
        "filter_removed_off_setting": off_setting, "abstract_unavailable": len(thin),
    }


def _checkpoint_reuse(run_dir: Path) -> ResumePreview:
    """Inspect an intact prefix by the analysis-revision/day rule shared with the worker.

    The caller chooses either the stopped run itself or its child's immutable
    launch snapshot. This is still an expectation: only the worker compares
    inputs, task configuration and model identity. Keep the first refusal,
    rather than confusing an empty prefix with an absent observation.
    """
    from academic_agent.checkpoint_runtime import TASK_NODES, analysis_revision

    store = CheckpointStore(run_dir)
    revision = analysis_revision()
    today = datetime.now(UTC).date()
    nodes: list[str] = []
    for node in ("retrieval", *TASK_NODES):
        inspection = store.inspect_existing(node)
        identity = inspection.manifest.identity if inspection.manifest is not None else None
        if inspection.state != "reusable" or identity is None:
            return ResumePreview(reused_nodes=nodes, reason="checkpoint_unavailable")
        if identity.pipeline_revision != revision:
            return ResumePreview(reused_nodes=nodes, reason="pipeline_revision")
        if identity.as_of_date != today:
            return ResumePreview(reused_nodes=nodes, reason="as_of_date")
        nodes.append(node)
    return ResumePreview(reused_nodes=nodes)


def read_resume_preview(run_id: str, state: dict) -> ResumePreview | None:
    """Read a stopped run's own prefix only on detail/progress, never history.

    Match the browser's Resume affordance. These reads neither admit paid
    work nor change the parent or the checkpoint reuse policy.
    """
    if not _is_valid_run_id(run_id) or state.get("state") not in {"failed", "cancelled", "timeout"}:
        return None
    checkpointing = state.get("checkpointing")
    nodes = checkpointing.get("committed_nodes") if isinstance(checkpointing, dict) else None
    if not isinstance(nodes, list) or "retrieval" not in nodes:
        return None
    return _checkpoint_reuse(run_dir_for(run_id))


def _expected_reuse(run_dir: Path, status: dict) -> dict[str, list[str]] | None:
    """The parent's prefix expected from the snapshot, until the worker says.

    Preserve the running-stage contract: only a nonempty prefix marks stages
    as expected to be reused. The stopped run's preview retains refusal
    reasons separately, and an empty snapshot prefix permits a whole-run ETA.

    A saved step is reused only by the model that made it, so the prefix
    ends before the first step another model made. After a change of model
    that leaves the search results, which no model made. Until 2026-12-26
    the model was not compared: a run with only scoring left, resumed on
    another model, showed four stages reused and took three back when the
    worker refused them (`identity.model`). This run's model is its worker's
    word once the first status is written, and the launch record before.
    A step is kept when either name is unknown (a saved step that names no
    model, a resume without a launch record): nothing then says the model
    changed.
    """
    snapshot = run_dir / RESUME_SNAPSHOT_DIRECTORY
    nodes = _checkpoint_reuse(snapshot).reused_nodes
    model = _model_key(status.get("llm_model")) or _model_key(_read_launch_model(run_dir))
    if model is not None:
        store = CheckpointStore(snapshot)
        same: list[str] = []
        for node in nodes:
            manifest = store.inspect_existing(node).manifest
            made_by = manifest.identity.model if manifest is not None else None
            saved = _model_key(made_by.model) if made_by is not None else None
            if saved is not None and saved != model:
                break
            same.append(node)
        nodes = same
    return {"reused_nodes": nodes} if nodes else None


#: How many earlier runs a resumed run's totals look back through. A resume
#: of a resume of a resume is rare; this only bounds a damaged record.
_LINEAGE_DEPTH = 8


def resumed_from(recovery: object, run_id: str) -> str | None:
    """The run this one was resumed from, as its own record names it.

    None for a run that was not a resume, and for a name that cannot be one:
    a run id starts with its start time, so a source that does not sort
    before its child is a damaged record, not a parent, and following it
    could go round in a circle.
    """
    source = recovery.get("source_run_id") if isinstance(recovery, dict) else None
    if not isinstance(source, str) or not _is_valid_run_id(source) or source >= run_id:
        return None
    return source


def continued_by(run_id: str) -> str | None:
    """The newest run that was resumed from this one, or None.

    A resume names its parent; nothing told the parent's page that it had
    been resumed, so the failed run of 2026-11-18 went on offering "Resume
    from checkpoint" as if nobody had, beside a report that existed one
    click away in the history.

    Found by looking, newest first, at the runs started after this one that
    carry the snapshot the API takes for a resume, and reading which run
    each says it continues. Only among runs recorded under the same owner:
    a run an administrator resumed for someone is the administrator's.

    Whoever is told this can open that run, so it is not part of the run's
    state: the caller decides who is told (api.main: whoever may modify
    this run, never a reader holding only its link).
    """
    if not _is_valid_run_id(run_id):
        return None
    try:
        owner = _read_owner(run_dir_for(run_id))
    except OwnerMarkerUnreadable:
        return None
    for directory in run_directories():
        if directory.name <= run_id:
            break
        if not (directory / RESUME_SNAPSHOT_DIRECTORY).is_dir():
            continue
        try:
            recovery = _read_status(directory).get("recovery")
            same_owner = _read_owner(directory) == owner
        except (StatusUnreadable, OwnerMarkerUnreadable):
            continue
        if same_owner and resumed_from(recovery, directory.name) == run_id:
            return directory.name
    return None


def _spend(state: dict) -> dict:
    """One run's time and usage, in the terms the totals are added up in."""
    usage = state.get("usage") if isinstance(state.get("usage"), dict) else None
    accounting = state.get("usage_accounting") if isinstance(state.get("usage_accounting"), dict) else None
    tokens = usage.get("total_tokens") if usage else None
    counted = type(tokens) is int and tokens >= 0 and not (usage or {}).get("collection_error")
    # No accounting beside a count is an old record: the count is what was
    # seen, and nothing says it was everything.
    usage_state = accounting.get("state") if accounting else ("lower_bound" if counted else "unavailable")
    if not counted:
        usage_state = "unavailable"
    cost = usage.get("cost_usd") if counted else None
    cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0 else None
    elapsed = state.get("elapsed_seconds")
    return {
        "elapsed_seconds": elapsed if type(elapsed) is int and elapsed >= 0 else None,
        "total_tokens": tokens if counted else None,
        "usage_state": usage_state,
        "cost_usd": cost,
        "cost_complete": cost is not None and usage.get("cost_complete") is True,
    }


def _lineage(run_id: str, state: dict, *, depth: int) -> dict | None:
    """The runs a resumed run continues, and what all of them took together.

    A resumed run's own record covers only what it ran: the page of the
    production resume of 2026-11-18 read 3:48 and about 35,000 tokens for a
    report that had taken 29 minutes and at least 176,000. The earlier runs'
    figures are read from their own records each time, never copied, so they
    cannot drift from what those pages say.

    The total follows the usage rule: it is `complete` only when every run in
    the chain is; one run whose count is a floor makes the sum a floor (a
    failed run's nearly always is: an interrupted request is not free), and a
    run whose record is gone or has no count is left out of the sum, which is
    then a floor too. `unavailable` only when no run has a count. Time is
    summed the same way, with `elapsed_complete` saying whether every run's
    time was known.
    """
    source = resumed_from(state.get("recovery"), run_id)
    if source is None or depth <= 0:
        return None
    earlier: list[dict] = []
    try:
        parent = get_state(source, _depth=depth - 1)
    except RunNotFound:
        # Deleted by its owner or by retention. Said, not guessed at.
        earlier.append({"run_id": source, "record": "missing"})
    else:
        earlier.append({
            "run_id": source, "record": "available", "state": parent["state"],
            "model": run_model(parent, parent.get("usage")), **_spend(parent),
        })
        earlier.extend((parent.get("lineage") or {}).get("earlier", []))

    own = _spend(state)
    chain = [own, *earlier]
    known_time = [row["elapsed_seconds"] for row in chain if row.get("elapsed_seconds") is not None]
    counted = [row for row in chain if row.get("total_tokens") is not None]
    priced = [row for row in chain if row.get("cost_usd") is not None]
    if not counted:
        usage_state = "unavailable"
    elif len(counted) == len(chain) and all(row["usage_state"] == "complete" for row in chain):
        usage_state = "complete"
    else:
        usage_state = "lower_bound"
    return {
        "earlier": earlier,
        "combined": {
            "runs": len(chain),
            "elapsed_seconds": sum(known_time) if known_time else None,
            "elapsed_complete": len(known_time) == len(chain),
            "total_tokens": sum(row["total_tokens"] for row in counted) if counted else None,
            "usage_state": usage_state,
            "cost_usd": round(sum(row["cost_usd"] for row in priced), 6) if priced else None,
            "cost_complete": len(priced) == len(chain) and all(row.get("cost_complete") for row in chain),
        },
    }


def run_model(status: dict, usage: object) -> str | None:
    """The model a run was configured with: its worker's word, else its usage record's."""
    named = status.get("llm_model")
    if isinstance(named, str) and named.strip():
        return named.strip()[:200]
    for agent in (usage.get("agents") if isinstance(usage, dict) else None) or []:
        model = agent.get("model") if isinstance(agent, dict) else None
        if isinstance(model, str) and model.strip():
            return model.strip()[:200]
    return None


def _runtime_budget_projection(
    saved: object, handle: _Handle | None, *, running: bool, elapsed_seconds: int | None,
) -> dict | None:
    """Add a live countdown from the same monotonic origin as elapsed time.

    Saved wall deadlines cannot establish how much time a live process has
    left after a clock correction, and a resume owns a new launch budget.
    A terminal, pending or untracked run therefore has no live countdown.
    Reaching zero says the watchdog window elapsed, not that process exit or
    terminal publication has already completed.
    """
    budget = dict(saved) if isinstance(saved, dict) else None
    if budget is not None:
        # A countdown is a current observation, never a persisted fact that
        # can survive process loss or be resurrected from stale status bytes.
        budget["remaining_seconds"] = None
    timeout = getattr(handle, "hard_timeout_seconds", None)
    if (
        running and handle is not None and type(timeout) is int and timeout > 0
        and not isinstance(handle.proc, _PendingProcess)
        and type(elapsed_seconds) is int and elapsed_seconds >= 0
    ):
        budget = budget or {}
        budget.update(
            state="active",
            hard_timeout_seconds=timeout,
            remaining_seconds=max(0, timeout - elapsed_seconds),
        )
    return budget


def _saved_topic(run_dir: Path) -> str:
    """The topic start_run() saved in the run's spec; "" when it is missing or unreadable.

    A worker that stopped before its first status write, and a restarted server
    holding no handle for it, leave the spec as the only record of the topic.
    get_state() reads it only then: the run list calls get_state() for every run.
    """
    try:
        return RunSpec.load(run_dir).topic
    except (OSError, ValueError):
        return ""


def _saved_language(run_dir: Path) -> str | None:
    """The report language start_run() saved in the run's spec, for a status that names none.

    None when it was left on automatic, which the worker settles later, and
    when the spec is there but can't be read: both are unknown, not English.
    A run from before specs were saved keeps "English", its answer until now.
    Read only then, as _saved_topic is.
    """
    try:
        language = RunSpec.load(run_dir).language
    except FileNotFoundError:
        return "English"
    except (OSError, ValueError):
        return None
    if language is None or language.casefold() == AUTO_OPTION.casefold():
        return None
    # The form's name for it; the worker writes the same one to the status.
    return "Simplified Chinese" if language == "Chinese" else language


def get_state(run_id: str, *, _depth: int = _LINEAGE_DEPTH) -> dict:
    """Derive the full state of a run from disk plus the live registry."""
    if not _is_valid_run_id(run_id):
        raise RunNotFound(f"Invalid run id: {run_id!r}")

    run_dir = run_dir_for(run_id)
    if not run_dir.is_dir():
        raise RunNotFound(f"No run with id {run_id}")

    # Snapshot ownership before disk reads. Releasing a stop after these reads
    # cannot turn an earlier, incomplete terminal snapshot into a failed run.
    # Returning Running for a request begun during finalization is conservative
    # and keeps recovery/deletion unavailable until a later settled read.
    with _registry_lock:
        handle = _registry.get(run_id)
        occupied = handle is not None and _occupies_slot(run_id, handle)
        if handle is not None and not occupied:
            # The worker has exited and nothing has reaped it yet. The answer
            # below says "failed" from this moment, and the page stops polling
            # at the first answer that does; the unreachable-provider refund,
            # though, was decided only by a reap, which only admission, the
            # health check, the run list and the alert loop made. On
            # 2026-11-20 a page open through such a run read "counted toward
            # today's quota" between the exit and the reap, and kept it. Reap
            # this one worker here, so a read that says "failed" carries the
            # charge as it will stay. It is the reap /health makes for anyone
            # without credentials: the reader's identity plays no part, the
            # refund goes to the run's owner under the same rule and bound,
            # and the pop under this lock keeps it to once per worker.
            _reap_locked(run_id)
    try:
        status, status_record_state = _read_status_snapshot(run_dir)
    except StatusUnreadable:
        # Report what is known rather than guessing. "unknown" is a state a
        # client can retry; "failed" is one it reports to the user.
        status, status_record_state = {}, "unreadable"
    status, audit_metadata_unreadable = project_audit_metadata(status)
    terminal_record, terminal_projection = _read_terminal(run_dir)
    # The owner marker chooses the wording only; an unreadable marker is
    # handled by the authorization paths, which must not be collapsed into
    # "ownerless".
    funded_by = _funded_by(run_dir)
    error_code: str | None = None

    if occupied:
        state = "running"
        error = None
        elapsed = terminal_record.elapsed_seconds if terminal_record is not None else handle.elapsed
    else:
        if terminal_record is not None:
            elapsed = terminal_record.elapsed_seconds
            state = terminal_record.state
            if state == "cancelled":
                error_code, error = "cancelled", "Cancelled by request."
            elif state == "timeout":
                error_code = "timeout_resumable"
                error = (
                    "The analysis exceeded its time limit." + _NOT_YOURS + " Resume from the "
                    "last validated checkpoint or start a new run."
                )
            elif state == "failed":
                error_code, error = _public_failure(status.get("error") or _failure_reason(run_dir),
                                                    funded_by=funded_by)
            else:
                error = None
        elif terminal_projection is not None:
            # A damaged write-once outcome is not a historical run that never
            # had one. Falling through to done/error/cancel markers invents a
            # definitive result from the weaker mutable projection.
            state, elapsed = "unknown", None
            error = "Run terminal record is unreadable; the outcome cannot be verified."
        else:
            # Historical runs have no terminal record. Preserve their legacy
            # derivation without mistaking status mtime for new-run truth.
            elapsed = _elapsed_seconds(run_dir)
            if (run_dir / _CANCEL_MARKER).exists():
                state, error_code, error = "cancelled", "cancelled", "Cancelled by request."
            elif status.get("error"):
                state = "failed"
                error_code, error = _public_failure(status["error"], funded_by=funded_by)
            elif status.get("done"):
                state, error = "completed", None
            elif status_record_state == "unreadable":
                state = "unknown"
                elapsed = None
                error = ("Run status is temporarily unreadable; the run itself may "
                         "have completed. Retry in a moment.")
            elif _read_refund_reason(run_dir) == _REFUND_RESTART or _stopped_by_restart(run_dir):
                # The end of the worker's log is not a cause: any warning in
                # it could name another one.
                state = "failed"
                error_code, error = _SERVER_RESTART_FAILURE
            else:
                reason = _failure_reason(run_dir)
                state = "timeout" if _is_timeout_failure(reason) else "failed"
                error_code, error = _public_failure(reason, funded_by=funded_by)
                if state == "failed" and error_code == _UNKNOWN_FAILURE[0] and _started_before_server(run_id):
                    error_code, error = _SERVER_RESTART_FAILURE

    usage = status.get("usage")
    usage_accounting = status.get("usage_accounting")
    checkpointing = status.get("checkpointing")
    recovery = status.get("recovery")
    if terminal_record is not None:
        # None is an authoritative unavailable observation too. Rehydrating
        # it from a mutable live file would silently resurrect stale counters.
        usage = terminal_record.usage
        usage_accounting = terminal_record.usage_accounting.model_dump(mode="json")
        # None means the optional terminal snapshot was not recorded. A
        # present empty/broken object is NOT permission to resurrect stale
        # mutable claims about checkpoint persistence or successful reuse.
        if terminal_record.checkpointing is not None:
            checkpointing = terminal_record.checkpointing
        if terminal_record.recovery is not None:
            recovery = terminal_record.recovery
    elif terminal_projection is not None or status_record_state == "unreadable":
        # A readable node snapshot is still useful, but a damaged outcome
        # cannot certify its completeness. Keep the observation and its known
        # timestamp; never fabricate an end time from the reader's wall clock.
        # An unreadable projection supplies no measurement, not a zero bill.
        usage = usage if isinstance(usage, dict) and not usage.get("collection_error") else None
        usage_accounting = {
            "state": "lower_bound" if usage is not None else "unavailable",
            "snapshot_at": usage_accounting.get("snapshot_at") if isinstance(usage_accounting, dict) else None,
            "through_stage": str(status.get("stage") or ""),
            "run_complete": False,
            "in_flight_request_may_have_spent": True,
        }
    # Validate only the selected runtime view: a valid immutable snapshot can
    # legitimately shadow a damaged live one. This does not rewrite either
    # record or change the process outcome derived above.
    runtime, runtime_metadata_unreadable = project_runtime_metadata({
        "usage": usage, "usage_accounting": usage_accounting,
        "checkpointing": checkpointing, "recovery": recovery,
    })

    from api.eta import estimate, stage_key  # api.eta reads run history through this module

    stage = status.get("stage") or (terminal_record.last_stage if terminal_record else "")
    if occupied and terminal_record is not None and stage_key(stage) is None:
        raw_timings = status.get("stage_timings")
        real_stage = ""
        if isinstance(raw_timings, dict):
            for name in raw_timings:
                if stage_key(str(name)) is not None:
                    real_stage = str(name)
        if not real_stage and stage_key(terminal_record.last_stage) is not None:
            real_stage = terminal_record.last_stage
        if real_stage:
            stage = real_stage
    timings = stage_timings(
        status.get("stage_timings"),
        running=state == "running" and terminal_record is None,
        ended_at=terminal_record.ended_at if terminal_record is not None else None,
    )

    # A resumed run sits in its first stage for a few seconds, until its
    # worker has inspected the checkpoints and knows where it really starts.
    # A whole-run estimate is misleading when only scoring is left, so wait
    # for the real stage if reuse is expected. When the snapshot predicts no
    # reuse, or the worker confirms a cold start, the whole run is ahead and
    # its estimate is useful immediately. The snapshot taken at launch is what
    # says, from the first second, that this run is a resume.
    awaiting_resume_stage = (run_dir / RESUME_SNAPSHOT_DIRECTORY).is_dir() and stage_key(stage) in (None, "sources")
    # In those seconds the page drew all five stages as not started, and only
    # then marked four of them reused (production, 2026-11-27: 9.4 s from the
    # launch to the worker's first word). What the parent saved is known from
    # the launch, in the snapshot the worker will read. It is said as an
    # expectation, apart from `recovery`, which stays the worker's validated
    # word and replaces it once the stage is the one the run starts in. The
    # worker's first `recovery`, written while its stage is still the first
    # one, names only the retrieval it has checked, so the expectation stands
    # beside it until then; a worker that has said it starts cold is not
    # contradicted.
    worker_recovery = runtime["recovery"]
    resume_expected = (
        _expected_reuse(run_dir, status)
        if state == "running" and awaiting_resume_stage
        and (worker_recovery is None or worker_recovery.get("state") == "reused")
        else None
    )

    cold_resume = awaiting_resume_stage and (
        (worker_recovery is not None and worker_recovery.get("state") == "cold_start")
        or (resume_expected is None and (worker_recovery is None or worker_recovery.get("state") == "reused"))
    )

    from academic_agent.auxiliary_usage import FILE_NAME, read_summary
    auxiliary = read_summary(run_dir / FILE_NAME,
        storage_failed=status.get("auxiliary_usage_storage_failed") is True,
        fallback=status.get("auxiliary_usage_snapshot"))
    llm_model = run_model(status, runtime["usage"])
    artifacts = available_artifacts(run_dir)
    draft = readable_draft(run_id, state, stage)
    if draft is not None:
        artifacts.append(DRAFT_ARTIFACT)
    projection = {
        "run_id": run_id,
        "state": state,
        "status_record_state": status_record_state,
        "auxiliary_usage": auxiliary,
        "started_with_search_plan": _read_search_plan(run_dir),
        "audit_metadata_unreadable": audit_metadata_unreadable,
        "runtime_metadata_unreadable": runtime_metadata_unreadable,
        "stage": stage,
        "topic": status.get("topic") or (handle.topic if handle else "") or _saved_topic(run_dir),
        "output_language": status.get("output_language") or _saved_language(run_dir),
        # This is the immutable identity persisted by the executing worker.
        # Never backfill it from the live API process: an old run served after
        # a deploy would otherwise be attributed to code that never executed it.
        # None therefore means unknown (principally historical runs), not the
        # current deployment.
        "pipeline_revision": status.get("pipeline_revision"),
        # The model the worker was configured with, known from its first
        # second; the usage record names it only once an agent has answered.
        "llm_model": llm_model,
        "decision_gate": status.get("decision_gate"),
        "error": error,
        # The recognised cause behind `error`, the same for every reader, so
        # a client can word it in its own language; None when the run did not
        # fail or the state carries its own fixed sentence. `funded_by` is
        # whose keys the run used, which decides who can act on that cause.
        "error_code": error_code,
        "funded_by": funded_by,
        # Whether this run spent one of its owner's daily paid operations, so
        # a failed run's page can say so beside the reason. Read from the
        # launch-time marker, never inferred from the state or the ledger.
        "daily_charge": _read_daily_charge(run_dir),
        "daily_charge_reason": _read_refund_reason(run_dir),
        "elapsed_seconds": elapsed,
        "stage_timings": timings,
        # What earlier runs of any model took from this stage on, stage by stage, for a running run only.
        "eta": (estimate(stage, timings)
                if state == "running" and (not awaiting_resume_stage or cold_resume) else None),
        # For a resume whose worker has not yet said where it starts: the
        # checkpoints of its parent that it is expected to reuse. None after.
        "resume_expected": resume_expected,
        "source_counts": status.get("source_counts"),
        # True when the run finished but its per-agent evidence files could not
        # be written. The report is still valid; what is missing is the record
        # of how sources became findings — which is precisely what someone
        # checking a citation would open. Surfaced rather than logged so that
        # gap is visible to whoever reads the report, not only to whoever reads
        # the server's stderr.
        "evidence_incomplete": bool(status.get("evidence_incomplete")),
        # Domains whose retrieval backend failed, so the assessment was made
        # without them. An empty domain otherwise reads as a finding about the
        # technology rather than an outage.
        "failed_domains": list(status.get("failed_domains") or []),
        # Tokens and estimated cost, per agent and in total. Present once the
        # crew has run, including on failed runs — a run that died halfway
        # still spent whatever it spent, and that is the case where the number
        # is least guessable and most worth showing.
        "usage": runtime["usage"],
        # Temporal completeness is independent of price completeness. A
        # lower-bound token total can still have a complete price table.
        "usage_accounting": runtime["usage_accounting"],
        "runtime_budget": _runtime_budget_projection(
            status.get("runtime_budget"), handle,
            running=state == "running", elapsed_seconds=elapsed,
        ),
        "terminal": terminal_projection,
        # Counts from the claim-grounding screen: how many quantitative claims
        # could be checked against the text of the sources they cite, how many
        # cited a figure absent from it, and how many could not be checked at
        # all because the retrieved source text is a fragment. The third
        # number is the honest one to read first — it bounds what the other
        # two can mean.
        "claim_grounding": status.get("claim_grounding"),
        # Applicable clinical topics need both regulator and trial-registry
        # evidence. Missing coverage is distinct from a search-domain outage:
        # the search ran, but its bounded accepted set lacks an authority class.
        # It is deliberately advisory so a temporary registry gap does not
        # discard a paid report.
        "authority_coverage": status.get("authority_coverage"),
        # A combined topic can retrieve abundant evidence for one component
        # while silently missing another. This advisory field exposes that
        # bounded-set coverage without turning it into an absence claim.
        "component_coverage": status.get("component_coverage"),
        # Zero-call phase-1 eligibility audit. None means the run predates the
        # feature; disabled, checked, and failed states remain explicit inside
        # the object so an unperformed planner never reads as a passing check.
        "evidence_gap_shadow": status.get("evidence_gap_shadow"),
        # A narrow, advisory post-generation screen. Its status distinguishes
        # no applicable segment, partial coverage, failure, and a completed
        # check; absence is reserved for historical runs.
        "report_audit": status.get("report_audit"),

        # Review is a separate model pass after the draft's deterministic
        # validation. A fallback remains a completed run, but it must not look
        # indistinguishable from an inspection that actually happened.
        "quality_review": status.get("quality_review"),

        # Where the report's own advice disagrees with its own
        # scorecard. Nothing in the pipeline compares them: the
        # reviewer never sees the scorecard, the scorer never sees
        # the reviewed report.
        "consistency": status.get("consistency"),
        # Optional OTLP projection. Its state distinguishes disabled, active,
        # and degraded; delivery="attempted" deliberately does not claim the
        # collector persisted a span because OTLP gives this process no such
        # acknowledgement.
        "observability": status.get("observability"),
        # Persisting a node and reusing it are different claims. Both remain
        # explicit so a failed auxiliary write cannot look like successful
        # recovery, and a cold start cannot look like a cache hit simply
        # because checkpointing itself was healthy.
        "checkpointing": runtime["checkpointing"],
        "recovery": runtime["recovery"],
        "artifacts": artifacts,
        # Which step's saved text the `draft` artifact is, so the page names
        # it for what it is; None when there is no draft (draft_report).
        "draft_stage": draft.stage if draft is not None else None,
    }
    # After the rest: the totals are added up from this run's own figures
    # above and the earlier runs' own projections.
    projection["lineage"] = _lineage(run_id, projection, depth=_depth)
    return projection


# Stage strings that mark the end of the run rather than a stage of it.
_END_STAGES = frozenset({"Done", "Error"})


def stage_timings(
    raw: object, *, running: bool, ended_at: datetime | None,
) -> list[dict]:
    """Each stage's start and duration, from the worker's stage_timings.

    A stage lasts until the next one starts; the last one until the run's
    terminal record, or until now while the run is still going (`active`).
    A run without a terminal record and no later stage has no end to measure
    against, so its last duration is None. Malformed entries are skipped.
    """
    entries: list[tuple[str, datetime]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        stage, started = item.get("stage"), item.get("started_at")
        if not isinstance(stage, str) or not stage or not isinstance(started, str):
            continue
        try:
            started_at = datetime.fromisoformat(started)
        except ValueError:
            continue
        if started_at.tzinfo is not None:
            entries.append((stage[:200], started_at))
    timings = []
    for index, (stage, started_at) in enumerate(entries[:32]):
        if stage in _END_STAGES:
            continue
        active = False
        if index + 1 < len(entries):
            end: datetime | None = entries[index + 1][1]
        elif running:
            end, active = datetime.now(UTC), True
        else:
            end = ended_at
        timings.append({
            "stage": stage,
            "started_at": started_at.isoformat(),
            "duration_seconds": (
                max(0, int((end - started_at).total_seconds())) if end is not None else None
            ),
            "active": active,
        })
    return timings


def _started_at(run_id: str) -> str:
    try:
        stamp = run_id.split("-")[0]
        dt = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        return dt.isoformat()
    except ValueError:
        return ""


def _elapsed_seconds(run_dir: Path) -> int | None:
    """Wall-clock seconds for a finished run, from what is on disk.

    The run_id encodes the start; status.json's mtime is the last thing the
    worker wrote. Used for runs whose handle is gone, where the in-memory
    timer is no longer available.
    """
    terminal_record, projection = _read_terminal(run_dir)
    if terminal_record is not None:
        return terminal_record.elapsed_seconds
    if projection is not None:
        return None

    # Historical runs fall back to the last live-status write timestamp.
    try:
        stamp = run_dir.name.split("-")[0]
        start = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        status_path = run_dir / "status.json"
        if not status_path.exists():
            return None
        end = datetime.fromtimestamp(os.path.getmtime(status_path), tz=UTC)
        secs = int((end - start).total_seconds())
        return secs if secs >= 0 else None
    except (ValueError, OSError):
        return None


def _duration(run_dir: Path) -> str:
    try:
        return _format_duration(_elapsed_seconds(run_dir))
    except (ValueError, OSError):
        return "—"


def _format_duration(secs: int | None) -> str:
    if secs is None:
        return "—"
    return f"{secs}s" if secs < 60 else f"{secs // 60}m {secs % 60:02d}s"


def prune_expired_runs(retention_days: int | None = None, *, cleanup: CleanupAudit | None = None) -> list[str]:
    """Delete runs older than the retention window. Returns the ids removed.

    Age is taken from the run id's own timestamp rather than the directory's
    mtime: reading a run rewrites nothing, but generating its PDF on first
    download does, and mtime would silently grant an extension to exactly the
    runs someone had been opening.

    Never touches a live run: a worker is still writing into that directory,
    and its id is in the registry regardless of how old the id looks — which
    matters for a run that outlived the window while executing.

    Best-effort: individual failures are counted but peer cleanup continues.
    Keep the historical removed-ID return value; the optional observer exposes
    only safe counts, never paths/IDs, through the maintenance HTTP snapshot.
    Root failures still reach the supervisor's per-stage boundary.
    """
    days = RUN_RETENTION_DAYS if retention_days is None else retention_days
    audit = cleanup if cleanup is not None else CleanupAudit()
    if days <= 0:
        audit.state = "disabled"
        return []

    now = datetime.now(UTC)
    with _registry_lock:
        live = {rid for rid, h in _registry.items() if _occupies_slot(rid, h)}

    removed: list[str] = []
    for directory in audit.entries(DEFAULT_OUTPUT_ROOT):
        if not _RUN_ID_PATTERN.fullmatch(directory.name):
            audit.skip("unrelated")
            continue
        if directory.name in live:
            audit.skip("live")
            continue
        try:
            metadata = directory.stat()
        except OSError:
            audit.fail("metadata")
            continue
        if not S_ISDIR(metadata.st_mode):
            audit.skip("unrelated")
            continue
        if _run_started_at(directory.name) is None:
            audit.skip("unrelated")
            continue
        expires = deletes_after(directory.name, days)
        if expires is None or now <= expires:
            audit.skip("fresh")
            continue
        try:
            shutil.rmtree(directory)
        except OSError:
            audit.fail("delete")
            continue
        removed.append(directory.name)
        audit.deleted += 1
    return removed


def _read_owner(run_dir: Path) -> str | None:
    marker = run_dir / _OWNER_FILE
    if not marker.exists():
        return None
    try:
        owner = marker.read_text(encoding="utf-8").strip()
    except OSError as exc:
        # The absence of a marker deliberately means an ownerless BYOK/local
        # run. An unreadable marker says ownership could not be established;
        # collapsing those cases lets a storage fault erase authorization.
        raise OwnerMarkerUnreadable("Run ownership metadata is unreadable") from exc
    if not owner:
        # A partially written or externally damaged marker is not evidence
        # that the original run was ownerless. Fail closed for the same reason
        # as a read error instead of converting corruption into permission.
        raise OwnerMarkerUnreadable("Run ownership metadata is empty")
    return owner


def owner_of(run_id: str) -> str | None:
    """The access.owner_id() that created this run, or None if it has no owner.

    None covers a BYOK/local run (deliberately untagged) and a run directory
    that does not exist. Callers deciding authorization still check existence
    separately. A marker that exists but cannot be read raises instead of
    becoming None, because that conversion would fail open at mutation routes.
    """
    if not _is_valid_run_id(run_id):
        return None
    return _read_owner(run_dir_for(run_id))


def terminal_record(run_id: str) -> TerminalRecord | None:
    """The run's terminal record once the worker, or an external stop, has written one.

    None while the run is still going, for a run from before terminal
    records, and for a record that cannot be read; a caller that must tell
    those apart (get_state) reads the projection too.
    """
    if not _is_valid_run_id(run_id):
        return None
    return _read_terminal(run_dir_for(run_id))[0]


def restart_failure(run_id: str) -> str | None:
    """The cause the run's page gives when a restart stopped the run; None for every other run.

    None also while a process still works on it, and for a run whose worker
    left no sign of itself: nothing then tells a stopped run from a going one.
    """
    if not _is_valid_run_id(run_id) or not _stopped_by_restart(run_dir_for(run_id)):
        return None
    return _SERVER_RESTART_FAILURE[0]


def topic_of(run_id: str) -> str:
    """What the run is about, as the worker recorded it, or as it was asked for until then."""
    if not _is_valid_run_id(run_id):
        return ""
    run_dir = run_dir_for(run_id)
    try:
        topic = _read_status(run_dir).get("topic")
    except StatusUnreadable:
        return ""
    return topic if isinstance(topic, str) and topic else _saved_topic(run_dir)


def active_run_ids(owner: str) -> list[str]:
    """Runs of `owner` that are live, launching or stopping right now.

    Account deletion asks this first: a run that is still writing cannot be
    deleted, and deleting everything else around it would leave an orphan.
    """
    with _registry_lock:
        live = [run_id for run_id, handle in _registry.items() if _occupies_slot(run_id, handle)]
    return [run_id for run_id in live if _read_owner(run_dir_for(run_id)) == owner]


def run_directories(owner: str | None = None) -> list[Path]:
    """Run directories, newest first, scoped to `owner` as list_runs is.

    Raises OwnerMarkerUnreadable when scoping meets a marker it cannot read.
    """
    if not DEFAULT_OUTPUT_ROOT.is_dir():
        return []

    # Match the run_id shape rather than excluding known non-runs one at a
    # time. The old rule skipped only "benchmark", so adding outputs/_papers
    # for uploads immediately put a storage directory in the run list, where
    # it rendered as a run with no topic and no status.
    dirs = sorted(
        (d for d in DEFAULT_OUTPUT_ROOT.iterdir()
         if d.is_dir() and _RUN_ID_PATTERN.fullmatch(d.name)),
        key=lambda d: d.name,
        reverse=True,
    )
    if owner is not None:
        dirs = [d for d in dirs if _read_owner(d) == owner]
    return dirs


def list_runs(limit: int = 50, owner: str | None = None, offset: int = 0) -> tuple[list[dict], int]:
    """Return (summaries, total) for finished and running runs, newest first.

    `owner`, when given, scopes the result to runs created under that same
    access.owner_id() — a code holder sees only their own history, not
    every code's combined. None means no filter: every run, the behaviour
    for a deployment with no access code configured at all.

    `offset` skips that many of the newest runs, so a history longer than
    one page can be read to its end. `total` is always the whole history's
    size, which is how a caller knows there is more.
    """
    dirs = run_directories(owner)
    summaries = []
    for d in dirs[offset:offset + limit]:
        try:
            projection = get_state(d.name)
        except RunNotFound:
            continue
        summaries.append({
            "run_id": d.name,
            "state": projection["state"],
            "topic": projection["topic"] or "—",
            "started_at": _started_at(d.name),
            "deletes_after": deletes_after(d.name),
            # Do not re-read the raw status after get_state handled a storage
            # fault: that second read used to turn one bad row into HTTP 500
            # for the entire owner's history. The same snapshot owns duration.
            "duration": _format_duration(projection["elapsed_seconds"]),
            # The run this one continues, so the list can show the pair as
            # one piece of work instead of two rows with one name.
            "resumed_from": resumed_from(projection["recovery"], d.name),
            # Not part of RunSummary — the API layer strips this back out
            # for everyone except an admin request, which resolves it to a
            # readable code via access.label_for_owner() first. Included
            # unconditionally here because this function has no notion of
            # "admin"; that decision belongs to the caller, not this layer.
            "_owner": _read_owner(d),
            # The API layer clears this on the runs of other accounts.
            "started_by_token": _read_token_name(d),
        })
    return summaries, len(dirs)
