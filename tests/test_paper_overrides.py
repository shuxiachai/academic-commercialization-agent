"""Uploader corrections must cross HTTP, paid admission and recovery intact.

Only Popen is substituted. The paper, receipt and run files are real; no
provider is called. The shared fixture also isolates ownership and accounting.
"""

from datetime import date
import json

import pytest

from academic_agent.checkpoint_runtime import retrieval_identity
from academic_agent.checkpoints import CheckpointStore, hash_json
from academic_agent.report_display import paper_corrected_fields, report_for_display
from academic_agent.run_spec import RunSpec
from api import access, papers, runs
from api.models import RunRequest
from tests.test_server_receipts import headers, paid_api  # noqa: F401


READING = {
    "title": "Offline battery paper", "authors": "Fixture Author",
    "doi": "10.1234/offline", "url": "https://example.test/paper",
    "core_contribution": "The model's original reading of the contribution.",
    "application_domain": "Energy storage", "key_metrics": ["12 mS/cm", "1000 h"],
    "delta_from_prior": "The model's original comparison with prior work.",
    "commercialization_topic": "Offline solid-state battery research",
    "search_keywords": ["battery", "storage", "electrolyte"],
}
CORRECTIONS = {
    "core_contribution": "The uploader's corrected account of the contribution.",
    "application_domain": "Industrial backup power",
    "key_metrics": ["8 mS/cm", "500 h"],
    "delta_from_prior": "The uploader's corrected comparison with earlier work.",
}


def _paper(owner="offline-owner-a"):
    paper_id, _ = papers.save_upload(b"%PDF-1.4 fixture", owner=access.owner_id(owner))
    papers.save_extraction(paper_id, READING)
    return paper_id


@pytest.mark.parametrize("changes", [{key: value} for key, value in CORRECTIONS.items()] +
                         [CORRECTIONS, {"key_metrics": []}])
def test_corrections_reach_the_saved_worker_request_without_editing_the_paper(paid_api, changes):
    """A correct internal value is insufficient: POST must save it for the actual worker."""
    client, launch, root = paid_api
    paper_id = _paper()
    path = papers.extraction_path_for_run(paper_id, owner=access.owner_id("offline-owner-a"))
    before = path.read_bytes()
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": paper_id, "paper_overrides": changes,
    })
    assert response.status_code == 202, response.text
    directory = root / response.json()["run_id"]
    saved = RunSpec.load(directory)
    assert saved.paper_contribution == {**READING, **changes}
    assert json.loads((directory / ".run-spec.json").read_text())["paper_overrides"] == changes
    command = launch.call_args.args[0]
    assert command[command.index("--run-spec") + 1] == str(directory / ".run-spec.json")
    assert path.read_bytes() == before
    assert launch.call_count == 1 and sum(runs._daily_counts.values()) == 1


@pytest.mark.parametrize("overrides", [None, {}, {"key_metrics": READING["key_metrics"]}])
def test_unchanged_paper_keeps_the_original_saved_request(paid_api, overrides):
    """No effective edit adds no provenance or new checkpoint input key."""
    client, _, root = paid_api
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(), "paper_overrides": overrides,
    })
    assert response.status_code == 202, response.text
    raw = json.loads((root / response.json()["run_id"] / ".run-spec.json").read_text())
    assert raw == {"schema_version": 3, "topic": "Offline battery research", "language": None,
                   "weight_profile": None, "paper_contribution": READING,
                   "decision_context": None, "search_plan": None}


@pytest.mark.parametrize("version", [1, 2, 3])
def test_old_specs_keep_their_input_identity_without_an_edit(version):
    """Adding a default field must not invalidate every old recovery checkpoint."""
    legacy = {"schema_version": version, "topic": "Offline battery research", "language": None,
              "weight_profile": None, "paper_contribution": READING,
              "decision_context": None, "search_plan": None}
    assert hash_json(RunSpec.model_validate(legacy)) == hash_json(legacy)
    request = RunRequest(topic="Offline battery research")
    assert "paper_overrides" not in request.model_dump(mode="json")


@pytest.mark.parametrize("reading,changes", [
    (None, {"application_domain": "Backup power"}),
    (READING, {"application_domain": "Backup power"}),
    (READING, {"application_domain": None}),
])
def test_saved_provenance_cannot_describe_a_different_reading(reading, changes):
    """A malformed saved correction must not silently change attribution on resume."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RunSpec(topic="Offline battery research", paper_contribution=reading, paper_overrides=changes)


BAD_CHANGES = [
    {"title": "Another title"}, {"authors": "Other author"}, {"doi": "10.1234/other"},
    {"url": "https://example.test/other"}, {"search_keywords": ["other"]},
    {"core_contribution": "x" * 4001}, {"core_contribution": "x" * 19},
    {"application_domain": "x" * 201}, {"application_domain": "  "},
    {"application_domain": "🙂" * 201},
    {"delta_from_prior": "x" * 4001}, {"delta_from_prior": "x" * 9},
    {"key_metrics": ["x" * 501]}, {"key_metrics": ["metric"] * 51},
    {"key_metrics": [""]}, {"key_metrics": [123]}, {"key_metrics": "one figure"},
    *({field: None} for field in CORRECTIONS),
    {"application_domain": 123},
]


@pytest.mark.parametrize("changes", BAD_CHANGES)
def test_invalid_corrections_are_refused_before_paid_admission(paid_api, changes):
    """Invalid or identity-changing edits must never launch or consume a run."""
    client, launch, _ = paid_api
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(), "paper_overrides": changes,
    })
    assert response.status_code == 422, response.text
    assert launch.call_count == 0 and sum(runs._daily_counts.values()) == 0


@pytest.mark.parametrize("kind", ["absent", "empty_object_without_paper", "missing", "other_owner"])
def test_corrections_require_an_accessible_paper_before_paid_admission(paid_api, kind):
    """The optional object cannot bypass the paper's existing ownership boundary."""
    client, launch, _ = paid_api
    payload = {"topic": "Offline battery research", "paper_overrides": CORRECTIONS}
    if kind == "empty_object_without_paper":
        payload["paper_overrides"] = {}
    elif kind == "missing":
        payload["paper_id"] = "paper-" + "0" * 32
    elif kind == "other_owner":
        payload["paper_id"] = _paper("offline-owner-b")
    response = client.post("/api/runs", headers=headers(), json=payload)
    assert response.status_code == (422 if kind in {"absent", "empty_object_without_paper"} else 404)
    assert launch.call_count == 0 and sum(runs._daily_counts.values()) == 0


def test_boundaries_and_whitespace_normalization_reach_the_saved_request(paid_api):
    """Limits admit their exact boundary and use the same trimmed text at storage."""
    client, _, root = paid_api
    changes = {"core_contribution": "x" * 4000, "application_domain": "x" * 200,
               "delta_from_prior": "x" * 4000, "key_metrics": ["x" * 500] * 50}
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(), "paper_overrides": changes,
    })
    assert response.status_code == 202, response.text
    assert RunSpec.load(root / response.json()["run_id"]).paper_contribution == {**READING, **changes}
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(),
        "paper_overrides": {"application_domain": "  Backup power  ", "key_metrics": ["  8 mS/cm  "]},
    })
    saved = RunSpec.load(root / response.json()["run_id"])
    assert saved.paper_contribution["application_domain"] == "Backup power"
    assert saved.paper_contribution["key_metrics"] == ["8 mS/cm"]
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(),
        "paper_overrides": {"application_domain": "🙂" * 200},
    })
    assert response.status_code == 202, response.text
    assert RunSpec.load(root / response.json()["run_id"]).paper_contribution["application_domain"] == "🙂" * 200


def test_receipts_bind_corrections_and_never_repeat_paid_work(paid_api):
    """A different reading with the same key must conflict, even on a replay."""
    client, launch, _ = paid_api
    auth = headers()
    payload = {"topic": "Offline battery research", "paper_id": _paper(), "paper_overrides": CORRECTIONS}
    first = client.post("/api/runs", headers=auth, json=payload)
    assert first.status_code == 202, first.text
    same = client.post("/api/runs", headers=auth, json={**payload, "paper_overrides": dict(reversed(list(CORRECTIONS.items())))})
    assert same.status_code == 202 and same.json() == first.json()
    for changes in ({**CORRECTIONS, "application_domain": "Another domain"}, {}, None):
        changed = client.post("/api/runs", headers=auth, json={**payload, "paper_overrides": changes})
        assert changed.status_code == 409 and changed.headers["x-error-code"] == "receipt_conflict"
    assert launch.call_count == 1 and sum(runs._daily_counts.values()) == 1


def test_no_corrections_replay_with_the_legacy_request_shape(paid_api):
    """Omitting the new object and sending null/empty retain the same paid intent."""
    client, launch, _ = paid_api
    auth = headers()
    payload = {"topic": "Offline battery research", "paper_id": _paper()}
    first = client.post("/api/runs", headers=auth, json=payload)
    for changes in (None, {}):
        replay = client.post("/api/runs", headers=auth, json={**payload, "paper_overrides": changes})
        assert replay.status_code == 202 and replay.json() == first.json()
    assert launch.call_count == 1 and sum(runs._daily_counts.values()) == 1


def test_resume_keeps_corrected_text_and_provenance_after_the_upload_is_gone(paid_api):
    """A child must use its frozen parent reading, never the pending upload store."""
    client, launch, root = paid_api
    paper_id = _paper()
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": paper_id, "paper_overrides": CORRECTIONS,
    })
    assert response.status_code == 202, response.text
    parent = response.json()["run_id"]
    directory = root / parent
    saved = RunSpec.load(directory)
    before = (directory / ".run-spec.json").read_bytes()
    assert saved.model_dump()["paper_overrides"] == CORRECTIONS
    handle = runs._registry.pop(parent)
    handle.log_file.close()
    (directory / "status.json").write_text(json.dumps({"done": True, "error": "offline failure"}))
    CheckpointStore(directory).commit(
        retrieval_identity(saved, revision="offline-revision", as_of_date=date(2026, 9, 10)),
        json.dumps({"topic": saved.topic}), output_format="json",
    )
    papers.discard(paper_id)
    resumed = client.post(f"/api/runs/{parent}/resume", headers=headers(), json={})
    assert resumed.status_code == 202, resumed.text
    child = root / resumed.json()["run_id"]
    assert RunSpec.load(child).model_dump() == saved.model_dump()
    assert (child / ".run-spec.json").read_bytes() == before
    assert (directory / ".run-spec.json").read_bytes() == before
    assert launch.call_count == 2 and sum(runs._daily_counts.values()) == 2


def test_paper_corrected_fields_helper_filters_and_never_returns_values(tmp_path):
    assert paper_corrected_fields(tmp_path) == []
    spec = tmp_path / ".run-spec.json"
    for broken in ("{not json", "[]", json.dumps({"paper_overrides": "bad"}), json.dumps({"paper_overrides": []})):
        spec.write_text(broken, encoding="utf-8")
        assert paper_corrected_fields(tmp_path) == []
    spec.write_text(json.dumps({
        "paper_overrides": {
            "title": "secret-unknown-title",
            "delta_from_prior": "secret-delta",
            "key_metrics": [],
            "application_domain": None,
            "core_contribution": "secret-contribution",
        },
    }), encoding="utf-8")
    assert paper_corrected_fields(tmp_path) == ["core_contribution", "key_metrics", "delta_from_prior"]


def _finish_with_report(directory, language="English"):
    handle = runs._registry.pop(directory.name, None)
    if handle is not None and handle.log_file:
        handle.log_file.close()
    report = (
        "# Academic Commercialization Assessment: offline battery\n\n"
        "## Executive Summary\n\n"
        "Evidence summary [A1].\n\n"
        "## References\n\n"
        "*Reference codes: **A** = Academic paper*\n\n"
        "[A1] Offline battery paper. Fixture Author. Published: 2024-01-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: medium. Rationale: Uploaded paper. "
        "https://doi.org/10.1234/offline\n"
    )
    report_path = directory / "commercialization_report.md"
    report_path.write_text(report, encoding="utf-8")
    (directory / "status.json").write_text(
        json.dumps({"stage": "Done", "done": True, "output_language": language}),
        encoding="utf-8",
    )
    return report, report_path.read_bytes()


_PRIVATE_TEXT = (
    READING["title"],
    READING["core_contribution"],
    READING["application_domain"],
    *READING["key_metrics"],
    READING["delta_from_prior"],
    CORRECTIONS["core_contribution"],
    CORRECTIONS["application_domain"],
    *CORRECTIONS["key_metrics"],
    CORRECTIONS["delta_from_prior"],
)
_FIELD_ORDER = ("core_contribution", "application_domain", "key_metrics", "delta_from_prior")
_FIELD_LABELS_EN = {
    "core_contribution": "Core contribution",
    "application_domain": "Field of application",
    "key_metrics": "Key figures",
    "delta_from_prior": "What is new compared with earlier work",
}


@pytest.mark.parametrize("changes", [{"key_metrics": ["8 mS/cm"]}, CORRECTIONS, {"key_metrics": []}])
def test_run_endpoints_and_display_report_name_corrected_fields_for_owner_and_shared_visitor(paid_api, changes):
    client, _, root = paid_api
    started = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(), "paper_overrides": changes,
    })
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    _, saved_bytes = _finish_with_report(root / run_id)
    expected_fields = [field for field in _FIELD_ORDER if field in changes]
    expected_sentence = (
        "Of the text saved for A1, the uploader corrected: "
        + ", ".join(_FIELD_LABELS_EN[field] for field in expected_fields)
        + "."
    )
    for code in ("offline-owner-a", "offline-owner-b", None):
        auth = {"X-Access-Code": code} if code else {}
        for suffix in ("", "/progress"):
            reply = client.get(f"/api/runs/{run_id}{suffix}", headers=auth)
            assert reply.status_code == 200, reply.text
            assert reply.json()["paper_corrected_fields"] == expected_fields
            for secret in _PRIVATE_TEXT:
                assert secret not in reply.text
        display = client.get(f"/api/runs/{run_id}/report?view=display", headers=auth)
        assert display.status_code == 200
        assert expected_sentence in display.text
        saved = client.get(f"/api/runs/{run_id}/report", headers=auth)
        assert saved.status_code == 200
        assert saved.content == saved_bytes
        assert "uploader corrected" not in saved.text


def test_resumed_run_keeps_corrected_fields_on_endpoints_and_display_report(paid_api):
    client, _, root = paid_api
    paper_id = _paper()
    response = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": paper_id, "paper_overrides": CORRECTIONS,
    })
    assert response.status_code == 202, response.text
    parent = response.json()["run_id"]
    directory = root / parent
    saved = RunSpec.load(directory)
    handle = runs._registry.pop(parent)
    handle.log_file.close()
    (directory / "status.json").write_text(json.dumps({"done": True, "error": "offline failure"}))
    CheckpointStore(directory).commit(
        retrieval_identity(saved, revision="offline-revision", as_of_date=date(2026, 9, 10)),
        json.dumps({"topic": saved.topic}), output_format="json",
    )
    papers.discard(paper_id)
    resumed = client.post(f"/api/runs/{parent}/resume", headers=headers(), json={})
    assert resumed.status_code == 202, resumed.text
    child_id = resumed.json()["run_id"]
    _finish_with_report(root / child_id)
    expected_sentence = (
        "Of the text saved for A1, the uploader corrected: Core contribution, Field of application, "
        "Key figures, What is new compared with earlier work."
    )
    for code in ("offline-owner-a", None):
        auth = {"X-Access-Code": code} if code else {}
        for suffix in ("", "/progress"):
            reply = client.get(f"/api/runs/{child_id}{suffix}", headers=auth)
            assert reply.status_code == 200
            assert reply.json()["paper_corrected_fields"] == list(_FIELD_ORDER)
            for secret in _PRIVATE_TEXT:
                assert secret not in reply.text
        display = client.get(f"/api/runs/{child_id}/report?view=display", headers=auth)
        assert display.status_code == 200
        assert expected_sentence in display.text


def test_run_without_corrections_keeps_empty_list_and_unchanged_report(paid_api):
    client, _, root = paid_api
    started = client.post("/api/runs", headers=headers(), json={
        "topic": "Offline battery research", "paper_id": _paper(),
    })
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    report, saved_bytes = _finish_with_report(root / run_id)
    for suffix in ("", "/progress"):
        reply = client.get(f"/api/runs/{run_id}{suffix}")
        assert reply.status_code == 200
        assert reply.json()["paper_corrected_fields"] == []
    display = client.get(f"/api/runs/{run_id}/report?view=display")
    assert display.status_code == 200
    assert display.text == report_for_display(report, "English")
    assert "uploader corrected" not in display.text
    saved = client.get(f"/api/runs/{run_id}/report")
    assert saved.status_code == 200
    assert saved.content == saved_bytes
