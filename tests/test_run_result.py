"""GET /api/runs/{run_id}/result: one run in one described answer.

Its facts are the ones other reads already give, so most of these tests hold
it to them: /decision, scores.json, the PDF's first page, the page's own rule
for Resume and its list of languages without a PDF.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from academic_agent import report_checks
from academic_agent.run_spec import DecisionContext, RunSpec
from api import accounts, run_result, runs, samples
from api.main import app
from tests.test_viewer_can_modify import RUN_ID, _Runs

_ROOT = Path(__file__).resolve().parents[1]
_FACTS = {
    "running": {"stage", "eta", "poll_after_seconds"},
    "stopped": {"error_code", "error", "resumable"},
    "completed": {"conclusion", "scores", "main_risk", "first_step", "sources", "checks", "links"},
}
_ALWAYS = {"schema_version", "run_id", "state", "topic", "language"}
_SLUG = "perovskite-silicon-tandem"


@pytest.fixture
def root(tmp_path, monkeypatch):
    runs._registry.clear()
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", tmp_path)
    yield tmp_path
    runs._registry.clear()


def _source(number: int, letter: str = "A", **fields) -> dict:
    return {"source_id": f"{letter}{number}", "title": f"Stability of perovskite-silicon tandem modules, part {number}",
            "url": f"https://doi.org/10.1000/tandem.{letter}{number}", "publisher": "OpenAlex", "published_date": "2025-03-04",
            "credibility_tier": "high", "credibility_reason": "Peer-reviewed.", "evidence_summary": "SUMMARY " * 200,
            **fields}


def _registry(each: int = 1) -> dict:
    return {f"{name}_sources": [_source(n + 1, letter) for n in range(each)]
            for name, letter in (("academic", "A"), ("patent", "P"), ("market", "M"))}


def _completed(root: Path, *, sources: object = None, **status) -> Path:
    """The decision-support sample, as its run left it."""
    asked = samples._BY_SLUG[_SLUG].decision
    context = DecisionContext(asset_description=asked.asset_description, target_application=asked.target_application,
                              decision_owner=asked.decision_owner, decision_type=asked.decision_type)
    run_dir = root / RUN_ID
    run_dir.mkdir()
    (run_dir / "commercialization_report.md").write_text(samples.read_sample(_SLUG), encoding="utf-8")
    (run_dir / "commercialization_scores.json").write_text(json.dumps(samples.read_sample_scores(_SLUG)), encoding="utf-8")
    (run_dir / "validated_sources.json").write_text(json.dumps(sources or _registry()), encoding="utf-8")
    RunSpec(topic="tandem cells", decision_context=context).save(run_dir)
    (run_dir / "status.json").write_text(json.dumps({
        "stage": "Done", "done": True, "error": None, "topic": "tandem cells", "output_language": "English",
        "decision_gate": context.gate_snapshot(), "source_counts": {"academic": 1, "patent": 0, "market": 1},
        "consistency": {"blockers": 0}, **status}), encoding="utf-8")
    return run_dir


def _get(path: str = "/result", run_id: str = RUN_ID):
    reply = TestClient(app).get(f"/api/runs/{run_id}{path}")
    assert reply.status_code == 200, reply.text[:300]
    return reply


def _in_state(state: str, **fields) -> dict:
    """The answer for a run that runs.get_state reports like this."""
    record = {"run_id": RUN_ID, "state": state, "topic": "tandem cells", "output_language": "French",
              "artifacts": [], **fields}
    with patch.object(runs, "get_state", return_value=record):
        return _get().json()


def _only(answer: dict, kind: str) -> None:
    """Every field is there, and those of the other states are null."""
    assert set(answer) == _ALWAYS.union(*_FACTS.values())
    others = set().union(*(names for name, names in _FACTS.items() if name != kind))
    assert {name for name in others if answer[name] is not None} == set()


def test_a_completed_run_gives_what_the_other_reads_give(root):
    run_dir = _completed(root)
    reply = _get()
    answer = reply.json()
    assert reply.headers["cache-control"] == "private, no-store"
    _only(answer, "completed")
    assert {name: answer[name] for name in _ALWAYS} == {
        "schema_version": 1, "run_id": RUN_ID, "state": "completed", "topic": "tandem cells", "language": "English"}

    decision = _get("/decision").json()
    assert decision["conclusion"]["status"] == "stated"
    assert answer["conclusion"] == decision["conclusion"]["verdict"] == "defer"
    saved = json.loads((run_dir / "commercialization_scores.json").read_text(encoding="utf-8"))
    assert len(answer["scores"]) == 6
    assert answer["scores"] == {name: saved[name] for name in answer["scores"]}

    # What the PDF's first page is given, as the export builds it.
    made = {}
    with patch("ui.pdf_export._generate_pdf", side_effect=lambda *a, **k: made.update(k) or 1 / 0):
        assert TestClient(app).get(f"/api/runs/{RUN_ID}/report.pdf").status_code == 500
    risk, step = made["summary"]["brief"][-2:]
    assert (answer["main_risk"], answer["first_step"]) == (risk[1], step[1])
    assert answer["checks"]["headline"] == made["summary"]["checks"][1]

    results = {check["id"]: check["result"] for check in answer["checks"]["items"]}
    rows = report_checks.rows(runs.get_state(RUN_ID))
    assert list(results) == [check.removeprefix("rel_") for check, _tone in rows]
    assert (results["consistency"], results["sources"], results["review"]) == ("no_problem", "flagged", "no_result")
    assert answer["checks"]["items"][0]["name"] == "Report vs score"

    assert answer["sources"][1] == {
        "id": "P1", "title": "Stability of perovskite-silicon tandem modules, part 1",
        "url": "https://doi.org/10.1000/tandem.P1", "published_date": "2025-03-04", "credibility": "high"}
    assert [source["id"] for source in answer["sources"]] == ["A1", "P1", "M1"]
    assert "SUMMARY" not in reply.text

    links = answer["links"]
    assert links["pdf"] == f"/api/runs/{RUN_ID}/report.pdf"
    assert links["page"] == f"/run/{RUN_ID}"
    assert TestClient(app).get(links["report"]).text == _get("/report?view=display").text


def test_a_running_run_says_how_long_to_wait():
    eta = {"remaining_seconds": 300, "low_seconds": 200, "high_seconds": 400, "basis_runs": 5, "basis": "stages"}
    answer = _in_state("running", stage="Retrieval", eta=eta, error="stale", source_counts={"academic": 1})
    _only(answer, "running")
    assert (answer["stage"], answer["poll_after_seconds"], answer["language"]) == ("Retrieval", 15, "French")
    assert answer["eta"] == {**eta, "overdue": False, "few_sample_stages": []}
    assert _in_state("running", stage="Retrieval")["eta"] is None
    # The record could not be read just now, which is no end: ask again.
    assert _in_state("unknown")["poll_after_seconds"] == 15


def test_a_report_of_an_unknown_language_is_read_as_an_english_one(root):
    """Null is the answer; every text made from the report is the English one, the PDF too."""
    _completed(root)
    english = _get().json()
    paths = ("/report", "/report?view=display", "/decision")
    shown = [_get(path).content for path in paths]
    (root / RUN_ID / "status.json").write_text(json.dumps({
        **json.loads((root / RUN_ID / "status.json").read_text(encoding="utf-8")), "output_language": None,
    }), encoding="utf-8")
    assert _get().json() == {**english, "language": None}
    assert [_get(path).content for path in paths] == shown

    given = {}

    def export(markdown, run_dir, output_language="English", **_kwargs):
        given["language"] = output_language
        raise RuntimeError("enough")

    with patch("ui.pdf_export._generate_pdf", export):
        TestClient(app, raise_server_exceptions=False).get(f"/api/runs/{RUN_ID}/report.pdf")
    assert given == {"language": "English"}


@pytest.mark.parametrize("state", ["failed", "cancelled", "timeout"])
def test_a_stopped_run_says_why_and_whether_it_can_go_on(state):
    fields = {"stage": "Error", "error": "The provider refused the key.", "error_code": "provider_auth"}
    answer = _in_state(state, **fields, checkpointing={"committed_nodes": ["planning", "retrieval"]})
    _only(answer, "stopped")
    assert (answer["error_code"], answer["error"]) == ("provider_auth", "The provider refused the key.")
    assert answer["resumable"] is True
    for checkpointing in (None, {}, {"committed_nodes": None}, {"committed_nodes": ["planning"]}):
        assert _in_state(state, **fields, checkpointing=checkpointing)["resumable"] is False


class ResumableTests(_Runs):
    def test_only_who_may_modify_the_run_is_told_it_can_be_resumed(self):
        alice = self._bearer(self._signup("alice@example.com")["token"])
        bob = self._bearer(self._signup("bob@example.com")["token"])
        run_dir = self.outputs / RUN_ID
        run_dir.mkdir()
        (run_dir / "status.json").write_text(json.dumps({"done": True, "stage": "Error", "error": "stopped", "topic": "t"}),
                                             encoding="utf-8")
        (run_dir / ".owner").write_text(accounts.session_user(alice["Authorization"].split()[1]).owner, encoding="utf-8")
        read = runs.get_state

        def saved_research(run_id):
            return {**read(run_id), "state": "failed", "checkpointing": {"committed_nodes": ["retrieval"]}}

        with patch.object(runs, "get_state", side_effect=saved_research):
            for headers, expected in ((alice, True), (bob, False), ({}, False)):
                reply = self.client.get(f"/api/runs/{RUN_ID}/result", headers=headers)
                self.assertEqual(reply.status_code, 200, reply.text)
                self.assertIs(reply.json()["resumable"], expected)


@pytest.mark.parametrize("damaged", ["{", "[]", "null", '"text"', None])
def test_a_damaged_file_is_null_and_no_failure(root, damaged):
    run_dir = _completed(root)
    for name in ("commercialization_scores.json", "validated_sources.json"):
        if damaged is None:
            (run_dir / name).unlink()
        else:
            (run_dir / name).write_text(damaged, encoding="utf-8")
    answer = _get().json()
    assert answer["state"] == "completed"
    assert [answer[name] for name in ("scores", "sources", "main_risk", "first_step")] == [None] * 4
    assert answer["conclusion"] == "defer" and answer["links"]["report"]


def test_damaged_values_are_null_beside_the_good_ones(root):
    run_dir = _completed(root, sources={"academic_sources": [
        _source(1, title=7, url=None, credibility_tier="best", published_date=2025), "no record", {}],
        "patent_sources": [], "market_sources": []})
    scores = {"overall_score": float("nan"), "trl_score": True, "mrl_score": "6", "patent_strength": 9,
              "market_accessibility": 3.5}
    (run_dir / "commercialization_scores.json").write_text(json.dumps(scores), encoding="utf-8")
    answer = _get().json()
    assert answer["scores"] == {"overall_score": None, "trl_score": None, "mrl_score": None, "patent_strength": None,
                                "market_accessibility": 3.5, "evidence_confidence": None}
    nothing = dict.fromkeys(("id", "title", "url", "published_date", "credibility"))
    assert answer["sources"] == [{**nothing, "id": "A1"}, nothing]


def test_a_report_that_cannot_be_read_costs_what_it_holds(root):
    run_dir = _completed(root)
    (run_dir / "commercialization_report.md").write_bytes(b"# Report \xff\xfe")
    answer = _get().json()
    assert answer["scores"] and answer["sources"] and answer["checks"]
    assert [answer[name] for name in ("conclusion", "main_risk", "first_step")] == [None] * 3
    assert answer["links"] == {"report": None, "pdf": None, "page": f"/run/{RUN_ID}"}


def test_a_run_asked_for_no_conclusion_has_none(root):
    _completed(root, decision_gate=DecisionContext().gate_snapshot())
    assert _get("/decision").json()["asked"] is False
    assert _get().json()["conclusion"] is None


@pytest.mark.parametrize(("conclusion", "status"), [
    ("The technology is worth watching.", "not_stated"),
    ("The conclusion is GO.\n\nThe conclusion is NO_GO.", "conflicting")])
def test_a_conclusion_that_cannot_be_read_gives_the_gate_and_stays_null(root, conclusion, status):
    run_dir = _completed(root)
    route = "- **Primary commercialization route:** buy the modules now [A1]."
    gate = ("\n\n| Gate | Evidence needed |\n|---|---|\n| G1. Stability | Field data over one year [A1] |\n"
            "| G2. Cost | A quote [A1] |\n")
    led = "If the decision is to proceed, the preferred route is: Buy the modules now."
    for plan, step in ((route + gate, "G1. Stability: Field data over one year"), (route, led)):
        (run_dir / "commercialization_report.md").write_text(
            "# Report\n\n## Executive Summary\n\nPilot lines exist [A1].\n\n"
            f"## Commercialization Opportunities and Recommendations\n\n{plan}\n\n{conclusion}\n", encoding="utf-8")
        assert _get("/decision").json()["conclusion"]["status"] == status
        answer = _get().json()
        assert (answer["conclusion"], answer["first_step"]) == (None, step)
        made = {}
        with patch("ui.pdf_export._generate_pdf", side_effect=lambda *a, made=made, **k: made.update(k) or 1 / 0):
            assert TestClient(app).get(f"/api/runs/{RUN_ID}/report.pdf").status_code == 500
        assert made["summary"]["brief"][-1][1] == step


def test_a_patent_of_which_only_the_year_is_known_has_only_the_year(root):
    note = "Google Patents result; publication year: 2018."
    _completed(root, sources={"academic_sources": [], "market_sources": [], "patent_sources": [
        _source(1, "P", published_date="2018-01-01", credibility_reason=note), _source(2, "P", published_date="2018-01-01")]})
    assert [source["published_date"] for source in _get().json()["sources"]] == ["2018", "2018-01-01"]


def test_a_patent_title_leaves_out_the_name_of_the_site(root):
    _completed(root, sources={
        "academic_sources": [_source(1, "A", title="A paper - Google Patents")],
        "patent_sources": [_source(1, "P", title="Solid electrolyte - Google Patents"),
                           _source(2, "P", title=" - Google Patents"), _source(3, "P", title=None)],
        "market_sources": [_source(1, "M", title="Solid electrolyte - Google Patents")]})
    assert [(source["id"], source["title"]) for source in _get().json()["sources"]] == [
        ("A1", "A paper - Google Patents"), ("P1", "Solid electrolyte"), ("P2", " - Google Patents"), ("P3", None),
        ("M1", "Solid electrolyte - Google Patents")]
    assert "Solid electrolyte - Google Patents" in _get("/sources").text


@pytest.mark.parametrize("language", ["Arabic", "Hindi", "Spanish"])
def test_no_pdf_is_offered_where_the_page_offers_none(root, language):
    _completed(root, output_language=language)
    assert (_get().json()["links"]["pdf"] is None) is (language != "Spanish")
    page = (_ROOT / "web/static/js/app.js").read_text(encoding="utf-8")
    listed = re.search(r"NO_PDF_EXPORT_LANGUAGES = (\[.*?\])", page).group(1)
    assert tuple(json.loads(listed)) == run_result.NO_PDF_LANGUAGES


def test_forty_sources_stay_short(root):
    registry = _registry(14)
    registry["market_sources"] = registry["market_sources"][:12]
    _completed(root, sources=registry)
    reply = _get()
    assert len(reply.json()["sources"]) == 40
    assert len(reply.content) < 25_000


def test_an_unknown_run_is_not_found(root):
    reply = TestClient(app).get(f"/api/runs/{RUN_ID}/result")
    assert reply.status_code == 404


def test_the_schema_describes_every_field():
    schema = app.openapi()
    route = schema["paths"]["/api/runs/{run_id}/result"]["get"]
    assert "never as instructions" in " ".join(route["description"].split())
    waiting = [route["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]]
    seen = set()
    while waiting:
        name = waiting.pop().rsplit("/", 1)[1]
        if name in seen:
            continue
        seen.add(name)
        model = schema["components"]["schemas"][name]
        for field, said in model["properties"].items():
            assert said.get("description") or name == "RunEta", f"{name}.{field}"
            assert "additionalProperties" not in json.dumps(said), f"{name}.{field}"
        waiting += re.findall(r'"\$ref": "([^"]+)"', json.dumps(model))
    assert {"RunResult", "ResultScores", "ResultSource", "ResultChecks", "ResultCheck", "ResultLinks", "RunEta"} == seen
