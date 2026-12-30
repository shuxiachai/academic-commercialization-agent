"""Tests for the JSON-array rejection hint wrapper on analyst guardrails."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

from crewai import TaskOutput

from academic_agent.crew import AcademicAgent
from academic_agent.evidence import (
    EvidenceAnalysis,
    EvidenceFinding,
    EvidenceSource,
    make_evidence_guardrail,
)
from academic_agent.evidence_answer_hint import name_json_array
from academic_agent.source_pipeline import SourceCollection


def _sources(prefix: str) -> list[EvidenceSource]:
    return [
        EvidenceSource(
            source_id=f"{prefix}{index}",
            title=f"Validated source {prefix}{index}",
            url=f"https://sources.example.edu/{prefix.lower()}{index}",
            publisher="Validated Publisher",
            published_date=date(2025, 1, index),
            accessed_date=date.today(),
            source_type="other",
            evidence_summary="Prevalidated evidence supplied by deterministic pipeline code for unit testing.",
        )
        for index in range(1, 4)
    ]


def _make_collection() -> SourceCollection:
    return SourceCollection(
        topic="Test commercialization topic",
        collected_at=datetime.now(UTC),
        academic_sources=_sources("A"),
        patent_sources=_sources("P"),
        market_sources=_sources("M"),
        academic_queries=["academic query"],
        patent_queries=["patent query"],
        market_queries=["market query"],
    )


def _valid_analysis_json(prefix: str) -> str:
    analysis = EvidenceAnalysis(
        scope_summary="Valid scope summary for the test analysis.",
        findings=[
            EvidenceFinding(
                finding_id=f"{prefix}F{index}",
                category="technical",
                claim=f"A valid observed finding {index} supported by a validated source.",
                claim_type="observed_fact",
                source_ids=[f"{prefix}{index}"],
                confidence="high",
                commercial_implication="Supports test validation of the evidence guardrail.",
            )
            for index in range(1, 4)
        ],
        limitations=["Test limitation."],
    )
    return analysis.model_dump_json()


def _task_output(raw: str) -> TaskOutput:
    return TaskOutput(description="test analyst task", raw=raw, agent="test analyst")


def test_rejected_three_item_json_array_gets_exact_hint() -> None:
    base = make_evidence_guardrail("A", "Topic", _sources("A"), ["query"])
    guardrail = name_json_array(base)
    raw = json.dumps([{"claim": "a"}, {"claim": "b"}, {"claim": "c"}])

    base_ok, base_message = base(_task_output(raw))
    ok, message = guardrail(_task_output(raw))

    expected_hint = (
        "Your answer was a JSON array of 3 items, not one object. "
        'Return one JSON object with three keys: "scope_summary" (a string), '
        '"findings" (the array of findings) and "limitations" (a list of strings).'
    )
    assert base_ok is False
    assert ok is False
    assert isinstance(message, str)
    assert message.startswith("Return exactly one valid JSON object")
    assert message.endswith(f" {expected_hint}")
    assert message == f"{base_message} {expected_hint}"


def test_rejected_json_array_reports_actual_item_count() -> None:
    guardrail = name_json_array(
        make_evidence_guardrail("A", "Topic", _sources("A"), ["query"])
    )
    for count in (0, 1, 5):
        raw = json.dumps([{"id": i} for i in range(count)])
        ok, message = guardrail(_task_output(raw))
        assert ok is False
        assert f"Your answer was a JSON array of {count} items, not one object." in message


def test_valid_json_object_passes_without_hint() -> None:
    guardrail = name_json_array(
        make_evidence_guardrail("A", "Topic", _sources("A"), ["query"])
    )
    output = _task_output(_valid_analysis_json("A"))

    ok, result = guardrail(output)

    assert ok is True
    assert result is output
    assert "Your answer was a JSON array" not in result.raw


def test_invalid_json_object_does_not_receive_hint() -> None:
    base = make_evidence_guardrail("A", "Topic", _sources("A"), ["query"])
    wrapped = name_json_array(base)
    raw = json.dumps({"scope_summary": "missing findings and limitations"})

    base_ok, base_msg = base(_task_output(raw))
    wrapped_ok, wrapped_msg = wrapped(_task_output(raw))

    assert wrapped_ok is base_ok is False
    assert wrapped_msg == base_msg
    assert "Your answer was a JSON array" not in wrapped_msg


def test_non_json_output_does_not_receive_hint() -> None:
    base = make_evidence_guardrail("A", "Topic", _sources("A"), ["query"])
    wrapped = name_json_array(base)
    raw = "Here are my findings in plain prose."

    base_ok, base_msg = base(_task_output(raw))
    wrapped_ok, wrapped_msg = wrapped(_task_output(raw))

    assert wrapped_ok is base_ok is False
    assert wrapped_msg == base_msg
    assert "Your answer was a JSON array" not in wrapped_msg


def test_original_guardrail_other_return_values_preserved() -> None:
    sentinel = object()

    def custom_guardrail(output: TaskOutput) -> tuple[bool, object]:
        if output.raw == "pass":
            return True, sentinel
        return False, sentinel

    wrapped = name_json_array(custom_guardrail)

    assert wrapped(_task_output("pass")) == (True, sentinel)
    assert wrapped(_task_output("[1, 2]")) == (False, sentinel)


def test_crew_analyst_tasks_append_json_array_hint(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-chat")
    crew = AcademicAgent(_make_collection()).crew()

    expected_hint = (
        "Your answer was a JSON array of 2 items, not one object. "
        'Return one JSON object with three keys: "scope_summary" (a string), '
        '"findings" (the array of findings) and "limitations" (a list of strings).'
    )

    for task, prefix in zip(crew.tasks[:3], ("A", "P", "M"), strict=True):
        assert task.guardrail is not None
        ok, message = task.guardrail(_task_output(json.dumps([{"a": 1}, {"b": 2}])))
        assert ok is False
        assert isinstance(message, str)
        assert message.endswith(f" {expected_hint}")

        valid_output = _task_output(_valid_analysis_json(prefix))
        ok_valid, result_valid = task.guardrail(valid_output)
        assert ok_valid is True
        assert result_valid is valid_output
