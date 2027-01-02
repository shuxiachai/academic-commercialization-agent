from __future__ import annotations

from types import SimpleNamespace
from typing import get_args

import pytest

from academic_agent.check_rejections import CHECK_CODES, CheckRejectionRecorder, check_code
from academic_agent.scoring_contract import make_scoring_guardrail
from api.models import QualityCheckFailure
from tests.test_scoring_guardrail import _KNOWN, _run

UNKNOWN_SOURCE = "Evidence validation failed:\n- Finding F2 references unknown sources: A9."
PLAN_ERROR = (
    "Reviewer patch plan is invalid JSON: bad. Return only a JSON object with a "
    "corrections array; each item needs exact find, replace, and reason strings."
)
NEITHER_PLAN_NOR_REPORT = (
    "Reviewer output is neither a correction plan nor a complete report. Return only "
    "a JSON object with a corrections array; each item needs exact find, replace, and reason strings."
)
TOO_SHORT = (
    "Reviewer output has blocking issues:\n- Report is too short (120 chars). "
    "Return the complete corrected report, not a summary."
)
SHRANK = (
    "Reviewer output has blocking issues:\n- Report shrank too much (1200 chars vs 3000 in draft, "
    "40% retained). Apply corrections in place; do not omit sections."
)
REPORT_UNKNOWN_SOURCES = (
    "Reviewer output has blocking validation errors:\n- Report body cites unknown source IDs: [A99]"
)


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("Return exactly one valid JSON object matching the analysis schema", "analysis_format"),
        ("Evidence validation failed:\n- Finding F1 has no source_ids; cite one", "finding_without_sources"),
        (UNKNOWN_SOURCE, "unknown_source_ids"),
        (REPORT_UNKNOWN_SOURCES, "unknown_source_ids"),
        ("Evidence validation failed:\n- Finding F1 contains duplicate source IDs.", "duplicate_ids"),
        ("Evidence validation failed:\n- Finding ID 'F1' is duplicated.", "duplicate_ids"),
        (
            "Evidence validation failed:\n- Finding F3 is an estimate or inference and must state its limitations.",
            "estimate_without_limitations",
        ),
        (PLAN_ERROR, "correction_plan"),
        (NEITHER_PLAN_NOR_REPORT, "correction_plan"),
        (TOO_SHORT, "report_shortened"),
        (SHRANK, "report_shortened"),
        ("Final report is too short to be usable.", "other"),
        ("Final report validation failed: missing heading", "other"),
        ("", "other"),
    ],
)
def test_check_code_reads_each_marker(message: str, code: str) -> None:
    assert check_code(message) == code


@pytest.mark.parametrize(
    ("wrong", "code"),
    [
        ({"trl_source_ids": ["A9"]}, "score_source_ids"),
        ({"trl_source_ids": ["A1", "paper 1"]}, "score_source_ids"),
        ({"trl_rationale": "Pilot line demonstrated at industrial scale [A9]."}, "score_source_ids"),
        ({"market_source_ids": []}, "score_without_sources"),
        ({"market_source_ids": ["A1"]}, "score_wrong_domain"),
        ({"mrl_source_ids": ["P1"]}, "score_wrong_domain"),
        ({"trl_rationale": "Pilot line demonstrated at industrial scale [source A1]."}, "score_citation_form"),
        ({"patent_rationale": "The patent registry is empty for this topic."}, "score_patent_claim"),
        ({"key_opportunities": ["The search confirms freedom to operate."]}, "score_patent_claim"),
    ],
)
def test_a_rejection_by_the_scorers_guardrail_has_the_code_of_its_check(wrong: dict, code: str) -> None:
    ok, message = _run(make_scoring_guardrail(known_source_ids=_KNOWN), **wrong)
    assert not ok
    assert check_code(message) == code, message


def test_every_check_code_is_known_to_api_model() -> None:
    api_codes = set(get_args(QualityCheckFailure.model_fields["check"].annotation))
    assert CHECK_CODES == api_codes


def test_take_failure_removes_only_matching_agent_and_allows_later_record() -> None:
    def reject(message: str):  # noqa: ANN202
        return lambda _output: (False, message)

    tasks = [
        SimpleNamespace(name=f"task_{index}", guardrail=lambda o: (True, o), _guardrail=lambda o: (True, o),
                        guardrail_max_retries=2)
        for index in range(6)
    ]
    tasks[4].guardrail = tasks[4]._guardrail = reject(PLAN_ERROR)
    tasks[4].guardrail_max_retries = 1
    tasks[5].guardrail = tasks[5]._guardrail = reject("Return exactly one valid JSON object")
    tasks[5].guardrail_max_retries = 2

    recorder = CheckRejectionRecorder()
    recorder.instrument(tasks)
    for _ in range(2):
        tasks[4]._guardrail(SimpleNamespace(raw="{}"))

    assert recorder.take_failure("writer") is None
    assert recorder.failure == {"agent": "reviewer", "check": "correction_plan", "attempts": 2}
    assert recorder.take_failure("reviewer") == {"agent": "reviewer", "check": "correction_plan", "attempts": 2}
    assert recorder.failure is None

    for _ in range(3):
        tasks[5]._guardrail(SimpleNamespace(raw="{}"))
    assert recorder.failure == {"agent": "scorer", "check": "analysis_format", "attempts": 3}


def test_check_code_takes_the_earliest_marker() -> None:
    both = "- Finding F1 has no source_ids.\n- Finding F2 references unknown sources: A9."
    assert check_code(both) == "finding_without_sources"
    assert check_code("\n".join(reversed(both.split("\n")))) == "unknown_source_ids"


def _tasks(guardrail):  # noqa: ANN001
    return [
        SimpleNamespace(name=f"task_{index}", guardrail=guardrail, _guardrail=guardrail, guardrail_max_retries=2)
        for index in range(6)
    ]


def test_a_guardrail_rejecting_every_attempt_is_kept_without_its_message() -> None:
    def guardrail(output):  # noqa: ANN001
        return False, UNKNOWN_SOURCE

    tasks = _tasks(guardrail)
    recorder = CheckRejectionRecorder()
    recorder.instrument(tasks)
    for _ in range(3):
        assert tasks[0]._guardrail(SimpleNamespace(raw="{}")) == (False, UNKNOWN_SOURCE)

    assert recorder.failure == {"agent": "academic", "check": "unknown_source_ids", "attempts": 3}


def test_a_guardrail_that_passes_on_retry_keeps_only_the_count() -> None:
    calls = 0

    def guardrail(output):  # noqa: ANN001
        nonlocal calls
        calls += 1
        return (False, UNKNOWN_SOURCE) if calls == 1 else (True, output)

    tasks = _tasks(guardrail)
    recorder = CheckRejectionRecorder()
    recorder.instrument(tasks)
    first, second = SimpleNamespace(raw="draft"), SimpleNamespace(raw="fixed")

    assert tasks[3]._guardrail(first) == (False, UNKNOWN_SOURCE)
    assert tasks[3]._guardrail(second) == (True, second)
    assert recorder.failure is None
    assert recorder.calls == {"writer": 2}
    assert recorder.rejected_answers() == [{"agent": "writer", "check": "unknown_source_ids", "count": 1}]


def test_rejected_answers_are_counted_by_agent_and_check() -> None:
    messages = iter([UNKNOWN_SOURCE, "", UNKNOWN_SOURCE])
    tasks = _tasks(lambda _output: (False, next(messages)))
    recorder = CheckRejectionRecorder()
    recorder.instrument(tasks)
    assert recorder.rejected_answers() == []
    for _ in range(3):
        tasks[0]._guardrail(SimpleNamespace(raw="{}"))

    assert recorder.rejected_answers() == [
        {"agent": "academic", "check": "unknown_source_ids", "count": 2},
        {"agent": "academic", "check": "other", "count": 1},
    ]


def test_both_guardrail_slots_are_the_wrapper() -> None:
    def guardrail(output):  # noqa: ANN001
        return True, output

    tasks = _tasks(guardrail)
    CheckRejectionRecorder().instrument(tasks)

    for task in tasks:
        assert task.guardrail is task._guardrail
        assert task.guardrail is not guardrail
