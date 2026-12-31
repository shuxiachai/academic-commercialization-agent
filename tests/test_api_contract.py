"""The seam between what a run knows and what a client receives.

Two features shipped, were documented, and never worked in the browser: the
per-agent cost and the citation-check counts. `get_state()` returned both,
`status.json` held both, the worker printed both, and the HTTP response
carried neither — `response_model` drops what the model does not declare, and
one of the two endpoints builds its response field by field, so a key added
to `get_state()` reaches one and silently not the other.

948 tests missed it because every one of them stopped at a boundary: the
worker tests read status.json, the client tests called the formatter with a
literal. Nothing asserted the join.

So these do not test cost, or grounding, or any one field. They test that the
join holds — that a field a run produces reaches the client, whichever
endpoint it comes from — because the next field added will be added the same
way this one was.
"""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

import api.runs as runs
from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
from api.audit_projection import project_audit_metadata
from api.main import app
from api.models import RunProgress, RunStatus

#: Keys get_state() produces that a client deliberately never sees. Listing
#: them here is the point: adding a key means either exposing it or writing
#: down why not, and neither can be done by accident.
_INTERNAL_ONLY: set[str] = set()

_STATUS = {
    "stage": "Done",
    "done": True,
    "error": None,
    "pipeline_revision": "git:0123456789abcdef0123456789abcdef01234567",
    "output_language": "English",
    "topic": "solid-state batteries",
    "source_counts": {"academic": 5, "patent": 8, "market": 8},
    "evidence_incomplete": False,
    "failed_domains": [],
    "usage": {"total_tokens": 77819, "total_requests": 6, "cost_usd": 0.0333,
              "cost_complete": True, "agents": []},
    "usage_accounting": {
        "state": "complete", "snapshot_at": "2026-08-14T00:28:30+00:00",
        "through_stage": "Done", "run_complete": True,
        "in_flight_request_may_have_spent": False,
    },
    "runtime_budget": {
        "state": "active", "hard_timeout_seconds": 1800,
        "request_timeout_seconds": 150, "reviewer_reserve_seconds": 240,
        "finalization_reserve_seconds": 60,
    },
    "claim_grounding": {"checked": 2, "ungrounded": 0, "unverifiable": 2,
                        "by_domain": {}},
    "authority_coverage": {
        "status": "incomplete",
        "required_categories": ["regulatory", "clinical_registry"],
        "covered_source_ids": {"regulatory": ["M1"]},
        "missing_categories": ["clinical_registry"],
    },
    "component_coverage": {
        "status": "incomplete",
        "components": ["sensor networks", "edge AI inference"],
        "covered_source_ids": {"sensor networks": ["A1"]},
        "missing_components": ["edge AI inference"],
        "unchecked_components": [],
    },
    "evidence_gap_shadow": {
        "gate_state": "eligible",
        "planner_state": "not_run",
        "checked": True,
        "proposed_call_count": 0,
        "executed_call_count": 0,
        "persistence_state": "written",
    },
    "decision_gate": {
        "status": "checked",
        "mode": "decision_support",
        "provided_fields": ["asset_description", "target_application",
                            "decision_owner", "decision_type"],
        "missing_core_fields": [],
        "go_no_go_allowed": True,
    },
    "quality_review": {"status": "fallback", "failure_type": "RuntimeError"},
    "report_audit": {
        "status": "completed", "findings": 3, "citation_scope_checked": 5,
        "citation_scope_unverifiable": 2,
    },
    "consistency": {"status": "completed", "blockers": 1, "warnings": 2},
    "checkpointing": {
        "state": "partial", "committed_nodes": ["retrieval"], "errors": [],
    },
    "recovery": {
        "state": "reused", "reused_nodes": ["retrieval"], "next_node": "academic",
    },
    "observability": {"state": "active", "backend": "phoenix",
                      "trace_id": "0123456789abcdef0123456789abcdef",
                      "delivery": "attempted", "content_capture": "redacted"},
}


class _Run:
    """A finished run on disk, the way the API expects to find one."""

    def __init__(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.run_id = "20260814T002830Z-5642c7d31d"
        directory = self.root / self.run_id
        directory.mkdir()
        (directory / "status.json").write_text(json.dumps(_STATUS), encoding="utf-8")
        (directory / "commercialization_report.md").write_text("# r", encoding="utf-8")
        (directory / "evidence_gap_shadow.json").write_text(
            json.dumps(_STATUS["evidence_gap_shadow"]), encoding="utf-8"
        )
        started = datetime(2026, 8, 14, tzinfo=UTC)
        commit_terminal_record(directory, TerminalRecord(
            state="completed", reason_code="worker_completed",
            termination_method="worker_exit", started_at=started,
            ended_at=started + timedelta(seconds=9), elapsed_seconds=9,
            usage=_STATUS["usage"], checkpointing=_STATUS["checkpointing"],
            recovery=_STATUS["recovery"], usage_accounting=UsageAccounting(
                state="complete", snapshot_at=started, run_complete=True,
                in_flight_request_may_have_spent=False,
            ),
        ))

    def close(self) -> None:
        self._tmp.cleanup()


class StateReachesTheClientTests(unittest.TestCase):

    def setUp(self):
        self.run = _Run()
        self.addCleanup(self.run.close)
        patcher = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.run.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app)
        # Freeze the real disk projection once. The expected values must not
        # pass through either response model, or a shared default can mask a
        # dropped non-default field on both HTTP paths.
        self.frozen_state = deepcopy(runs.get_state(self.run.run_id))

    def _state_keys(self) -> set[str]:
        return set(self.frozen_state) - _INTERNAL_ONLY

    def _response(self, suffix: str) -> dict:
        response = self.client.get(f"/api/runs/{self.run.run_id}{suffix}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _responses(self) -> tuple[dict, dict]:
        return self._response(""), self._response("/progress")

    def _assert_frozen_response(self, body: dict) -> None:
        for key in self._state_keys():
            with self.subTest(field=key):
                self.assertIn(key, body)
                self.assertEqual(body[key], self.frozen_state[key])

    def _assert_frozen_field(self, status: dict, progress: dict, key: str) -> None:
        self.assertIn(key, status)
        self.assertIn(key, progress)
        self.assertEqual(status[key], self.frozen_state[key])
        self.assertEqual(progress[key], self.frozen_state[key])

    def _assert_frozen_projection_directly(self, status: dict, progress: dict) -> None:
        """Negative controls need the same assertion without subTest swallowing it."""
        for key in self._state_keys():
            self._assert_frozen_field(status, progress, key)

    def _progress_from_constructor_without(self, omitted: str) -> dict:
        """Drop one real endpoint constructor argument, then serialize over HTTP."""
        def omit(**values):
            values.pop(omitted)
            return RunProgress(**values)

        with patch("api.main.RunProgress", side_effect=omit):
            return self._response("/progress")

    def test_every_field_a_run_produces_is_declared_by_the_status_model(self):
        missing = self._state_keys() - set(RunStatus.model_fields)
        self.assertFalse(
            missing,
            f"get_state() produces {sorted(missing)}, which RunStatus does not "
            "declare — response_model will drop them before the client sees them",
        )

    def test_every_field_a_run_produces_is_declared_by_the_progress_model(self):
        missing = self._state_keys() - set(RunProgress.model_fields)
        self.assertFalse(
            missing,
            f"get_state() produces {sorted(missing)}, which RunProgress does not "
            "declare",
        )

    def test_fixture_persists_nondefault_runtime_and_audit_projections(self):
        """The seam fixture must not let model defaults impersonate known facts."""
        directory = self.run.root / self.run.run_id
        terminal = json.loads((directory / "terminal.json").read_text(encoding="utf-8"))
        # The immutable file owns these facts, while its nested public summary
        # contains process metadata only. Check their actual top-level delivery.
        for field in ("usage", "checkpointing", "recovery"):
            self.assertEqual(terminal[field], _STATUS[field])
        for field in ("checkpointing", "recovery", "report_audit", "consistency"):
            with self.subTest(field=field):
                self.assertEqual(self.frozen_state[field], _STATUS[field])
                self.assertNotEqual(self.frozen_state[field], {})
        self.assertEqual(self.frozen_state["terminal"]["record_state"], "committed")
        self.assertEqual(terminal["state"], "completed")
        self.assertEqual(self.frozen_state["terminal"]["reason_code"], terminal["reason_code"])
        for body in self._responses():
            self.assertEqual(body["terminal"], self.frozen_state["terminal"])
            for field in ("checkpointing", "recovery"):
                self.assertEqual(body[field], terminal[field])
            for field in ("report_audit", "consistency"):
                self.assertEqual(body[field], _STATUS[field])

    def test_the_status_endpoint_returns_them_with_their_values(self):
        """Declaring the field is half of it. The other half is that the
        endpoint actually passes the value through rather than leaving the
        default in place, which looks identical in the schema."""
        body = self._response("")
        self._assert_frozen_response(body)
        self.assertEqual(body["usage"]["cost_usd"], 0.0333)
        self.assertEqual(body["claim_grounding"]["unverifiable"], 2)
        self.assertEqual(
            body["observability"]["trace_id"], _STATUS["observability"]["trace_id"]
        )
        self.assertEqual(
            body["evidence_gap_shadow"]["gate_state"], "eligible"
        )
        self.assertEqual(body["decision_gate"]["mode"], "decision_support")
        self.assertEqual(body["usage_accounting"]["state"], "complete")
        self.assertEqual(body["runtime_budget"]["request_timeout_seconds"], 150)

    def test_the_progress_endpoint_returns_them_with_their_values(self):
        """This endpoint names each field in its constructor, so it is the one
        that silently drops a newly added key. It is why both are asserted."""
        body = self._response("/progress")
        self._assert_frozen_response(body)
        self.assertEqual(body["usage"]["cost_usd"], 0.0333)
        self.assertEqual(body["claim_grounding"]["unverifiable"], 2)
        self.assertEqual(
            body["observability"]["trace_id"], _STATUS["observability"]["trace_id"]
        )
        self.assertEqual(
            body["evidence_gap_shadow"]["gate_state"], "eligible"
        )
        self.assertEqual(body["decision_gate"]["mode"], "decision_support")
        self.assertEqual(body["usage_accounting"]["state"], "complete")
        self.assertEqual(body["runtime_budget"]["request_timeout_seconds"], 150)

    def test_shadow_state_matches_the_downloadable_artifact(self):
        """A persisted audit must reach the client through its advertised name."""
        status = self.client.get(f"/api/runs/{self.run.run_id}").json()
        artifact = self.client.get(f"/api/runs/{self.run.run_id}/gap-shadow")
        self.assertEqual(artifact.status_code, 200)
        self.assertEqual(artifact.json(), status["evidence_gap_shadow"])
        self.assertIn("gap-shadow", status["artifacts"])

    def test_the_two_endpoints_do_not_disagree(self):
        """They are built differently — one splats get_state(), one names every
        field — so they drift apart rather than break together."""
        status, progress = self._responses()
        for key in self._state_keys():
            with self.subTest(field=key):
                self.assertEqual(status[key], progress[key])

    def test_the_projection_guard_rejects_an_omitted_progress_argument(self):
        """A newly named progress constructor argument must not silently default."""
        status = self._response("")
        progress = self._progress_from_constructor_without("usage")
        self.assertEqual(status["usage"], self.frozen_state["usage"])
        self.assertIsNone(progress["usage"])
        with self.assertRaises(AssertionError):
            self._assert_frozen_projection_directly(status, progress)

    def test_the_projection_guard_rejects_a_shared_default(self):
        """Both response models can default together; the frozen disk view wins."""
        shared_default = deepcopy(self.frozen_state)
        shared_default.pop("claim_grounding")
        with patch.object(runs, "get_state", return_value=shared_default):
            status, progress = self._responses()
        self.assertIsNone(status["claim_grounding"])
        self.assertIsNone(progress["claim_grounding"])
        with self.assertRaises(AssertionError):
            self._assert_frozen_projection_directly(status, progress)

    def test_the_worker_revision_reaches_both_public_endpoints(self):
        """Execution identity must cross the disk/API seam byte-for-byte.

        Reading the current server revision here would mislabel historical runs
        after a deployment, so the only admissible value is the one persisted by
        the worker that actually executed this run.
        """
        for path in (
            f"/api/runs/{self.run.run_id}",
            f"/api/runs/{self.run.run_id}/progress",
        ):
            with self.subTest(path=path):
                body = self.client.get(path).json()
                self.assertEqual(
                    body["pipeline_revision"], _STATUS["pipeline_revision"]
                )

    def test_paper_corrected_fields_reaches_both_endpoints_without_values(self):
        self.assertIn("paper_corrected_fields", RunStatus.model_fields)
        self.assertIn("paper_corrected_fields", RunProgress.model_fields)
        (self.run.root / self.run.run_id / ".run-spec.json").write_text(json.dumps({
            "paper_overrides": {
                "title": "secret-unknown-value",
                "key_metrics": ["secret-metric"],
                "application_domain": "secret-corrected-value",
            },
        }), encoding="utf-8")
        for suffix in ("", "/progress"):
            with self.subTest(suffix=suffix):
                response = self.client.get(f"/api/runs/{self.run.run_id}{suffix}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.json()["paper_corrected_fields"],
                    ["application_domain", "key_metrics"],
                )
                for secret in ("secret-unknown-value", "secret-metric", "secret-corrected-value"):
                    self.assertNotIn(secret, response.text)


class AbsentDataTests(unittest.TestCase):
    """Runs that predate a feature must not break the endpoint that now
    reports it — there are 65 such runs on disk."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.run_id = "20260710T082000Z-aaaaaaaaaa"
        directory = self.root / self.run_id
        directory.mkdir()
        (directory / "status.json").write_text(
            json.dumps({"stage": "Done", "done": True}), encoding="utf-8")
        patcher = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app)

    def test_a_run_without_usage_reports_null_rather_than_failing(self):
        for path in (f"/api/runs/{self.run_id}", f"/api/runs/{self.run_id}/progress"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json()["usage"])

    def test_a_run_before_tracing_reports_unknown_not_disabled(self):
        """Absent instrumentation is not evidence that it was turned off."""
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIsNone(body["observability"])

    def test_a_run_before_authority_coverage_reports_unknown_not_complete(self):
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIsNone(body["authority_coverage"])

    def test_a_run_before_component_coverage_reports_unknown_not_complete(self):
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIsNone(body["component_coverage"])

    def test_a_run_before_gap_shadow_reports_unknown_not_checked(self):
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIsNone(body["evidence_gap_shadow"])
    def test_a_run_before_decision_context_reports_unknown_not_orientation(self):
        """An absent gate means it was not evaluated, not that context was empty."""
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIsNone(body["decision_gate"])

    def test_a_run_before_revision_persistence_reports_unknown(self):
        """Missing historical identity must remain unknown, never be backfilled
        from whichever deployment happens to serve the old run today."""
        for path in (
            f"/api/runs/{self.run_id}",
            f"/api/runs/{self.run_id}/progress",
        ):
            with self.subTest(path=path):
                self.assertIsNone(self.client.get(path).json()["pipeline_revision"])

    def test_null_is_distinguishable_from_zero(self):
        """A run with no usage recorded is not a run that cost nothing. The
        client renders the first as absent and the second as free."""
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIsNone(body["usage"])
        self.assertNotEqual(body["usage"], {})

    def test_a_run_without_run_spec_reports_empty_paper_corrected_fields(self):
        for suffix in ("", "/progress"):
            with self.subTest(suffix=suffix):
                response = self.client.get(f"/api/runs/{self.run_id}{suffix}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["paper_corrected_fields"], [])


class UnreadableStatusTests(unittest.TestCase):
    """A torn or truncated status.json must not be reported as a failed run.

    The worker rewrites this file on every stage transition while the API
    polls it. Before the write became atomic there was a window where the
    reader saw half a document, and an unparseable status was derived as
    "failed" — so a run that finished perfectly could be announced as dead for
    as long as it took to write one line.

    Atomic writes close that window. These cover what happens if it opens
    anyway, from a full disk or anything else: the answer must be "I do not
    know", which a client retries, not "it failed", which it reports.
    """

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.run_id = "20260814T002830Z-bbbbbbbbbb"
        (self.root / self.run_id).mkdir()
        patcher = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app)

    def _write(self, text: str) -> None:
        (self.root / self.run_id / "status.json").write_text(text, encoding="utf-8")

    def test_a_torn_file_is_unknown_not_failed(self):
        self._write('{"stage": "Done", "do')
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertEqual(body["state"], "unknown")

    def test_unknown_is_a_valid_response_state(self):
        """It is a Literal. Returning a value outside it raises at
        serialisation and the client sees a 500 instead of a retryable state."""
        self._write("not json at all")
        for path in (f"/api/runs/{self.run_id}", f"/api/runs/{self.run_id}/progress"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_the_message_says_the_run_may_have_finished(self):
        """A user told "failed" stops waiting. The distinction is the point."""
        self._write("{oops")
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertIn("may have completed", body["error"])

    def test_a_missing_status_file_is_still_treated_as_a_failure(self):
        """Absent is not the same as unreadable: a run whose worker died
        before writing anything really did fail, and saying "unknown" there
        would leave a client polling a corpse."""
        body = self.client.get(f"/api/runs/{self.run_id}").json()
        self.assertNotEqual(body["state"], "unknown")

    def test_a_readable_status_is_unaffected(self):
        self._write(json.dumps({"stage": "Done", "done": True}))
        self.assertEqual(
            self.client.get(f"/api/runs/{self.run_id}").json()["state"], "completed")


class ReportAuditReasonTests(unittest.TestCase):

    def test_the_language_reason_is_read_and_any_other_reason_is_not(self):
        """The reliability row words the language gate from `reason`, so the
        field is checked like the summary's others, as one known code."""
        summary = {"status": "unavailable", "reason": "unsupported_report_language"}
        projected, unreadable = project_audit_metadata({"report_audit": summary})
        self.assertEqual(projected["report_audit"], summary)
        self.assertEqual(unreadable, [])
        for reason in ("timeout", 1, None):
            with self.subTest(reason=reason):
                _, unreadable = project_audit_metadata(
                    {"report_audit": {"status": "unavailable", "reason": reason}})
                self.assertEqual(unreadable, ["report_audit"])


class AtomicWriteTests(unittest.TestCase):

    def test_the_worker_replaces_rather_than_overwrites(self):
        """os.replace is atomic on both platforms this ships to; write_text is
        not, and the reader is polling."""
        import inspect

        from academic_agent import pipeline_worker

        source = inspect.getsource(pipeline_worker._run)
        self.assertIn("os.replace(", source)
        self.assertIn("os.fsync(", source)
        self.assertNotIn('status_path.write_text(', source)
