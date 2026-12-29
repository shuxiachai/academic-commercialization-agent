"""Show how the planner reads a topic before a run is started on that reading.

The planner turns the typed topic into the phrase every backend searches.
When it read a topic wrongly (it renamed "hyperloop", and drifted on
vertical farming), the run spent all its paid stages on off-topic sources
and used one of the code's three daily runs doing so. A preview costs one
small model call, so it does not take a daily run; it has a cap of its own
per code and UTC day instead. The count is kept in memory, so a restart
resets it: the cap bounds spend per process, not exactly per day.

An account has the same preview on its own key. An account's run is where a
wrong reading costs most: the whole run is billed to the person who typed the
topic. The call is made with the account's credentials and can be billed to
nobody else; the same cap applies, counted per account.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, date, datetime

from academic_agent.language import plan_topic_search


def _daily_limit() -> int:
    try:
        return max(0, int(os.getenv("PLAN_PREVIEW_DAILY_LIMIT", "20")))
    except ValueError:
        return 20


# 0 turns previews off; the browser then starts runs as it did before.
DAILY_LIMIT = _daily_limit()

_lock = threading.Lock()
_counts: dict[tuple[date, str | None], int] = {}


class PreviewLimitReached(Exception):
    pass


def enabled() -> bool:
    return DAILY_LIMIT > 0


def admit(owner: str | None) -> None:
    """Count one preview for `owner` today, or raise when the cap is reached."""
    today = datetime.now(UTC).date()
    with _lock:
        for key in [key for key in _counts if key[0] != today]:
            del _counts[key]
        used = _counts.get((today, owner), 0)
        if used >= DAILY_LIMIT:
            raise PreviewLimitReached(f"{DAILY_LIMIT} topic previews already used today")
        _counts[(today, owner)] = used + 1


def preview(topic: str, credentials: dict | None = None) -> dict:
    """The planner's reading of `topic`, on the deployment's key or the caller's.

    `planned` is False when the model gave no answer, or none with a usable
    search topic: what comes back is then the topic as typed (or its plain
    translation), and the caller is told so instead of being shown its own
    words as a reading. `no_plan_reason` says why (#974, #1562, #1636): the
    provider refused the key (`key_refused`), declined the topic
    (`content_blocked`), had an empty account balance (`balance_empty`), had a
    fault/rate-limit/timeout (`provider_fault`), failed otherwise
    (`call_failed`), or answered with no usable search phrase
    (`no_search_phrase`). No provider text goes into it.
    """
    plan = plan_topic_search(topic, n=2, credentials=credentials)
    no_plan_reason = (
        None if plan.planned
        else (plan.call_failure_reason or "call_failed") if plan.call_failed
        else "no_search_phrase"
    )
    return {
        "planned": plan.planned,
        "no_plan_reason": no_plan_reason,
        "resolved": plan.resolved,
        "search_topic": plan.search_topic,
        "aliases": list(plan.aliases),
        "components": list(plan.components),
    }
