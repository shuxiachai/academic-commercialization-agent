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

A topic that is only a DOI or an arXiv ID is looked up first
(api/paper_lookup.py), and the model reads the paper's title and abstract.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, date, datetime

from academic_agent.language import plan_topic_search

from api import paper_lookup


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

    A topic that is one DOI or arXiv ID is read from the paper's record
    (`identified_paper`). Without a record there is nothing for the model to
    read, so it is not asked: `paper_not_found`, or `paper_lookup_failed`
    when the record could not be read just now.
    """
    paper = None
    wanted = paper_lookup.identifier(topic)
    if wanted is not None:
        try:
            paper = paper_lookup.look_up(wanted)
        except paper_lookup.LookupFailed as exc:
            print(f"[plan] {wanted.kind} lookup failed: {exc}", flush=True)
            return _no_paper(topic, "paper_lookup_failed")
        if paper is None:
            return _no_paper(topic, "paper_not_found")
    read = topic
    if paper is not None:
        read = f"{paper.title}\n\nAbstract: {paper.abstract}" if paper.abstract else paper.title
    plan = plan_topic_search(read, n=2, credentials=credentials)
    no_plan_reason = (
        None if plan.planned
        else (plan.call_failure_reason or "call_failed") if plan.call_failed
        else "no_search_phrase"
    )
    return {
        "planned": plan.planned,
        "no_plan_reason": no_plan_reason,
        "resolved": plan.resolved,
        # Without a reading the planner hands back what it was given; for a
        # paper that is the title, not the abstract with it.
        "search_topic": paper.title if paper is not None and not plan.planned else plan.search_topic,
        "aliases": list(plan.aliases),
        "components": list(plan.components),
        "identified_paper": None if paper is None else {
            "title": paper.title, "url": paper.url, "source": paper.source},
    }


def _no_paper(topic: str, reason: str) -> dict:
    return {"planned": False, "no_plan_reason": reason, "resolved": False, "search_topic": topic,
            "aliases": [], "components": [], "identified_paper": None}
