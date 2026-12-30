"""One run as one answer: GET /api/runs/{run_id}/result.

A program that wanted a finished assessment had to call six addresses, four
of them without a schema, and had to guess how often to ask while the run was
going. This puts the facts of a run in one short, described answer.

Nothing here decides anything. The verdict is the one /decision gives, the
risk and the first step are the brief's (report_brief), the checks are the
PDF's row (report_checks), and the rule for Resume is the page's
(app.js offersResume). A second rule for any of them would sooner or later
disagree with the page. A file that is missing or cannot be read makes its
field null; it never makes the answer fail.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from academic_agent import report_checks
from academic_agent.report_brief import brief_lines
from academic_agent.report_display import _published_for_display
from academic_agent.report_summary import DIMENSIONS, source_counts
from api.models import (
    ResultCheck,
    ResultChecks,
    ResultLinks,
    ResultScores,
    ResultSource,
    RunDecision,
    RunResult,
)

POLL_AFTER_SECONDS = 15
_STOPPED = frozenset({"failed", "cancelled", "timeout"})
#: The page's NO_PDF_EXPORT_LANGUAGES (app.js): the export does no letter
#: shaping or right-to-left layout. The test holds the two equal.
NO_PDF_LANGUAGES = ("Arabic", "Hindi")
_SOURCE_LISTS = ("academic_sources", "patent_sources", "market_sources")
_CHECK_RESULTS = {"ok": "no_problem", "warn": "flagged", "risk": "conflict", "muted": "no_result"}


def _number(value: object, highest: float) -> float | None:
    """A score the page would show as a number; NaN and the infinities are in no range."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if 0 <= value <= highest else None


def _scores(saved: object) -> ResultScores | None:
    if not isinstance(saved, dict):
        return None
    return ResultScores(
        overall_score=_number(saved.get("overall_score"), 100),
        **{key: _number(saved.get(key), highest) for key, highest, _label in DIMENSIONS},
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _source(row: Mapping[str, Any]) -> ResultSource:
    source_id, published = _text(row.get("source_id")), _text(row.get("published_date"))
    if source_id and published:
        # A patent whose page was not read is saved with 1 January of its year.
        published = _published_for_display(source_id, published, _text(row.get("credibility_reason")) or "")
    tier = row.get("credibility_tier")
    return ResultSource(
        id=source_id, title=_text(row.get("title")), url=_text(row.get("url")), published_date=published,
        credibility=tier if tier in ("high", "medium", "low") else None,
    )


def _sources(saved: object) -> list[ResultSource] | None:
    if source_counts(saved) is None:    # not a registry the PDF would count either
        return None
    return [_source(row) for key in _SOURCE_LISTS for row in saved[key] if isinstance(row, dict)]


def _checks(state: Mapping[str, Any], language: str) -> ResultChecks:
    copy = report_checks.COPY.get(language, report_checks.COPY["English"])
    return ResultChecks(
        headline=report_checks.checks_line(state, language)[1],
        items=[ResultCheck(id=check.removeprefix("rel_"), name=copy[check], result=_CHECK_RESULTS[tone])
               for check, tone in report_checks.rows(state)],
    )


def _links(run_id: str, language: str, has_report: bool) -> ResultLinks:
    run = quote(run_id, safe="")
    return ResultLinks(
        report=f"/api/runs/{run}/report?view=display" if has_report else None,
        pdf=f"/api/runs/{run}/report.pdf" if has_report and language not in NO_PDF_LANGUAGES else None,
        page=f"/run/{run}",
    )


def _resumable(state: Mapping[str, Any], may_modify: bool | None) -> bool:
    """app.js offersResume. `may_modify` is None for a run nobody owns, whose
    Resume the server accepts from whoever holds its id."""
    checkpointing = state.get("checkpointing")
    nodes = checkpointing.get("committed_nodes") if isinstance(checkpointing, dict) else None
    return may_modify is not False and isinstance(nodes, list) and "retrieval" in nodes


def build(run_id: str, state: Mapping[str, Any], *, may_modify: bool | None = None,
          decision: RunDecision | None = None, shown: str | None = None,
          scores: object = None, sources: object = None) -> RunResult:
    """The answer, from what the caller read of the run.

    `state` is runs.get_state; `decision` what /decision answers; `shown` the
    report as displayed; `scores` and `sources` the two saved files, parsed.
    Each of the last four is None where it could not be read, and is used for
    a completed run only: a run that failed after the writer has a report
    whose conclusion nobody reviewed.
    """
    name = state["state"]
    language = state.get("output_language") or "English"
    facts: dict[str, Any] = {}
    if name in _STOPPED:
        facts = {"error_code": state.get("error_code"), "error": state.get("error"),
                 "resumable": _resumable(state, may_modify)}
    elif name != "completed":
        facts = {"stage": state.get("stage") or None, "eta": state.get("eta"), "poll_after_seconds": POLL_AFTER_SECONDS}
    else:
        stated = decision.conclusion if decision and decision.asked else None
        verdict = stated.verdict if stated and stated.status == "stated" else None
        numbers = _scores(scores)
        facts = {"conclusion": verdict, "scores": numbers, "sources": _sources(sources),
                 "checks": _checks(state, language), "links": _links(run_id, language, shown is not None)}
        # The page draws no brief without an overall score, nor does the PDF.
        if numbers and numbers.overall_score is not None and shown is not None:
            lines = brief_lines(scores, shown, verdict=verdict, language=language)
            facts |= {"main_risk": lines["risk"], "first_step": lines["next_whole"] or lines["next"]}
    return RunResult(run_id=run_id, state=name, topic=state.get("topic") or "", language=language, **facts)
