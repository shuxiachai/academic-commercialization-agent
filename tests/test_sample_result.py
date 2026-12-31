"""One sample report as one answer (GET /api/samples/{slug}/result)."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from academic_agent.report_brief import brief_lines
from academic_agent.report_display import report_for_display
from api import samples
from api.main import app
from api.models import RunResult, SampleResult

SLUGS = [sample.slug for sample in samples.SAMPLES]


def _get(slug: str, part: str = "/result"):
    return TestClient(app).get(f"/api/samples/{slug}{part}")


@pytest.mark.parametrize("slug", SLUGS)
def test_every_sample_is_answered(slug):
    response = _get(slug)
    assert response.status_code == 200, response.text
    answer, entry = response.json(), samples.sample_summary(slug)
    assert (answer["schema_version"], answer["slug"]) == (1, slug)
    assert (answer["topic"], answer["language"]) == (entry["topic"], entry["language"])
    assert answer["scores"]["overall_score"] == entry["overall_score"]
    assert answer["links"] == {"report": f"/api/samples/{slug}", "pdf": None, "page": f"/samples/{slug}"}

    decision = _get(slug, "/decision").json()
    assert answer["conclusion"] == (decision["conclusion"]["verdict"] if decision["asked"] else None)

    text = samples.read_sample(slug)
    lines = brief_lines(samples.read_sample_scores(slug), report_for_display(text),
                        verdict=answer["conclusion"], language=entry["language"])
    assert answer["main_risk"] == lines["risk"]
    assert answer["first_step"] == (lines["next_whole"] or lines["next"])
    assert answer["main_risk"] and answer["first_step"]

    listed = re.findall(r"^\[([APM]\d+)\] (.*) (\S+)$", text, re.M)
    assert listed
    assert [(source["id"], source["url"]) for source in answer["sources"]] == [(row[0], row[2]) for row in listed]
    for source, row in zip(answer["sources"], listed, strict=True):
        assert row[1].startswith(f"{source['title']} Published: ")
        assert source["published_date"] is None or re.fullmatch(r"\d{4}(-\d\d-\d\d)?", source["published_date"])


def test_only_a_sample_with_a_decision_context_has_a_conclusion():
    concluded = {slug for slug in SLUGS if _get(slug).json()["conclusion"]}
    assert concluded == {sample.slug for sample in samples.SAMPLES if sample.decision}


def test_a_day_that_is_not_known_is_not_given():
    dates = {source["id"]: source["published_date"] for source in _get("hyperloop").json()["sources"]}
    assert (dates["P1"], dates["P2"]) == (None, "2017")


def test_an_unknown_name_is_404():
    assert _get("no-such-sample").status_code == 404


def test_a_missing_file_makes_its_fields_null(monkeypatch):
    def gone(slug):
        raise FileNotFoundError(slug)

    fields = ("scores", "main_risk", "first_step", "sources", "conclusion")
    with monkeypatch.context() as patched:
        patched.setattr(samples, "read_sample_scores", gone)
        answer = _get(SLUGS[0]).json()
        assert [name for name in fields if answer[name] is None] == ["scores", "main_risk", "first_step"]
    monkeypatch.setattr(samples, "read_sample", gone)
    answer = _get(SLUGS[0]).json()
    assert [name for name in fields if answer[name] is None] == ["main_risk", "first_step", "sources", "conclusion"]


def test_every_field_is_described():
    schemas = TestClient(app).get("/openapi.json").json()["components"]["schemas"]
    for name in ("SampleResult", "SampleSource", "SampleLinks"):
        assert schemas[name]["description"]
        for field, schema in schemas[name]["properties"].items():
            assert schema.get("description"), f"{name}.{field}"


def test_the_fields_are_those_of_a_run():
    of_a_run = set(RunResult.model_fields) - {
        "run_id", "state", "stage", "eta", "poll_after_seconds", "error_code", "error", "resumable", "checks"}
    assert set(SampleResult.model_fields) == of_a_run | {"slug"}
