from __future__ import annotations

from types import SimpleNamespace

import pytest

from academic_agent.check_rejections import CheckRejectionRecorder, check_code

UNKNOWN_SOURCE = "Evidence validation failed:\n- Finding F2 references unknown sources: A9."


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("Return exactly one valid JSON object matching the analysis schema", "analysis_format"),
        ("Evidence validation failed:\n- Finding F1 has no source_ids; cite one", "finding_without_sources"),
        (UNKNOWN_SOURCE, "unknown_source_ids"),
        ("Evidence validation failed:\n- Finding F1 contains duplicate source IDs.", "duplicate_ids"),
        ("Evidence validation failed:\n- Finding ID 'F1' is duplicated.", "duplicate_ids"),
        (
            "Evidence validation failed:\n- Finding F3 is an estimate or inference and must state its limitations.",
            "estimate_without_limitations",
        ),
        ("Final report validation failed: missing heading", "other"),
        ("", "other"),
    ],
)
def test_check_code_reads_each_marker(message: str, code: str) -> None:
    assert check_code(message) == code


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


def test_a_guardrail_that_passes_on_retry_keeps_nothing() -> None:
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


def test_both_guardrail_slots_are_the_wrapper() -> None:
    def guardrail(output):  # noqa: ANN001
        return True, output

    tasks = _tasks(guardrail)
    CheckRejectionRecorder().instrument(tasks)

    for task in tasks:
        assert task.guardrail is task._guardrail
        assert task.guardrail is not guardrail
