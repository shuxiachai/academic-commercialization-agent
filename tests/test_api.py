"""Tests for the FastAPI layer.

No worker subprocess is ever started: subprocess.Popen is patched and run
directories are built by hand, so these tests consume no API credits and
need no network.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from datetime import datetime, UTC
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from api import access, runs
from api.main import app
from academic_agent import pipeline_worker
from academic_agent.run_spec import RUN_SPEC_FILENAME, RunSpec


def _run_id(suffix: str = "abcdef0123") -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{suffix}"


class _ApiTestCase(unittest.TestCase):
    """Redirects the output root to a temp dir and clears the run registry.

    Also disables the access-code gate (api/access.py): this file predates
    it and posts to /api/runs directly with no header, which the real
    deployment's ACCESS_CODE — loaded from .env by api/main.py at import
    time — would otherwise reject regardless of what these tests intend to
    exercise. Access-gate behaviour itself is covered in test_access_gate.py.
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self._patcher = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.tmp)
        self._patcher.start()
        self._access_code_patcher = patch.object(access, "ACCESS_CODE", None)
        self._access_code_patcher.start()
        self._access_codes_patcher = patch.object(access, "ACCESS_CODES", None)
        self._access_codes_patcher.start()
        runs._registry.clear()
        # start_run mutates both durable accounting and this per-process cache.
        # DEFAULT_OUTPUT_ROOT is unique per test, so retaining the previous
        # cache date would skip loading that empty ledger and leak another
        # test's paid admissions into this one.
        self._daily_counts = dict(runs._daily_counts)
        self._daily_date = runs._daily_date
        self._inline_paid_operations = dict(runs._inline_paid_operations)
        self._daily_cap = runs.DAILY_CAP
        runs.DAILY_CAP = 0
        runs._daily_counts = {}
        runs._daily_date = None
        runs._inline_paid_operations = {}
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self._patcher.stop()
        self._access_code_patcher.stop()
        self._access_codes_patcher.stop()
        runs._registry.clear()
        runs._daily_counts = self._daily_counts
        runs._daily_date = self._daily_date
        runs._inline_paid_operations = self._inline_paid_operations
        runs.DAILY_CAP = self._daily_cap
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_run(
        self,
        run_id: str | None = None,
        *,
        status: dict | None = None,
        report: str | None = None,
        scores: dict | None = None,
        cancelled: bool = False,
        error_log: str | None = None,
    ) -> str:
        """Create a run directory that looks like a finished worker left it."""
        run_id = run_id or _run_id()
        d = self.tmp / run_id
        d.mkdir(parents=True, exist_ok=True)
        if status is not None:
            (d / "status.json").write_text(json.dumps(status), encoding="utf-8")
        if report is not None:
            (d / "commercialization_report.md").write_text(report, encoding="utf-8")
        if scores is not None:
            (d / "commercialization_scores.json").write_text(json.dumps(scores), encoding="utf-8")
        if cancelled:
            (d / "cancelled.marker").write_text("now", encoding="utf-8")
        if error_log is not None:
            (d / "error.log").write_text(error_log, encoding="utf-8")
        return run_id

    def _live_proc(self) -> MagicMock:
        proc = MagicMock()
        proc.poll.return_value = None      # still running
        return proc


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------

class HealthTests(_ApiTestCase):

    def test_returns_ok(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

    def test_reports_capacity(self):
        body = self.client.get("/health").json()
        self.assertEqual(body["active_runs"], 0)
        self.assertEqual(body["active_paid_operations"], 0)
        self.assertEqual(body["max_concurrent"], runs.MAX_CONCURRENT)

    # Patched where api.main looks it up, not where it is defined. The
    # import is at module scope there on purpose: importing llm_config pulls
    # in crewai, which calls load_dotenv() as a side effect, and a lazy import
    # inside the endpoint repopulated os.environ from .env part-way through
    # the checks that read it.
    @patch("api.main._detect_provider", return_value="deepseek")
    def test_reports_resolved_provider(self, _mock):
        self.assertEqual(self.client.get("/health").json()["llm_provider"], "deepseek")

    @patch("api.main.resolve_provider_config")
    def test_reports_resolved_model_name_only(self, mock_resolve):
        """The deployment changes QWEN_MODEL without a code change, so the
        docs point at this field instead of naming a model. Only the name
        crosses: the same resolution also holds the key and endpoint."""
        from academic_agent.llm_config import ProviderConfig
        mock_resolve.return_value = ProviderConfig(
            "qwen", "qwen3.7-max-preview", "https://dashscope.aliyuncs.com/compatible-mode/v1", "sk-SECRET",
        )
        body = self.client.get("/health")
        self.assertEqual(body.json()["llm_model"], "qwen3.7-max-preview")
        self.assertNotIn("sk-SECRET", body.text)
        self.assertNotIn("dashscope", body.text)

    @patch("api.main.resolve_provider_config", side_effect=RuntimeError("No model configured for qwen"))
    def test_missing_model_reports_null_model_not_500(self, _mock):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["llm_model"])

    @patch(
        "api.main._detect_provider",
        side_effect=RuntimeError("No LLM API key found."),
    )
    def test_missing_key_reports_null_provider_not_500(self, _mock):
        """An unconfigured server must still answer /health so it can say why."""
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["llm_provider"])

    @patch("api.runs.subprocess.Popen")
    def test_active_run_counted(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        self.client.post("/api/runs", json={"topic": "counted topic"})
        capacity = self.client.get("/health").json()
        self.assertEqual(capacity["active_runs"], 1)
        self.assertEqual(capacity["active_paid_operations"], 1)


# ---------------------------------------------------------------------------
# POST /api/runs
# ---------------------------------------------------------------------------

class SubmitRunTests(_ApiTestCase):

    @patch("api.runs.subprocess.Popen")
    def test_accepted_returns_202_and_run_id(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        r = self.client.post("/api/runs", json={"topic": "solid state batteries"})
        self.assertEqual(r.status_code, 202)
        self.assertTrue(r.json()["run_id"])
        self.assertEqual(r.json()["state"], "running")
        self.assertEqual(r.json()["assessment_mode"], "orientation")

    @patch("api.runs.subprocess.Popen")
    def test_decision_context_reaches_spec_without_entering_worker_argv(
        self, mock_popen
    ):
        """Persist private context, but keep it out of process listings."""
        mock_popen.return_value = self._live_proc()
        context = {
            "asset_description": "A benchtop nitrate-removal prototype",
            "target_application": "Small municipal water treatment plants",
            "decision_owner": "  University\n technology transfer manager  ",
            "decision_type": "Whether to fund a six-month field pilot",
            "constraints": "Board approval required before capital spend",
        }
        normalized_context = {
            **context,
            "decision_owner": "University technology transfer manager",
        }

        response = self.client.post(
            "/api/runs",
            json={
                "topic": "electrochemical nitrate removal",
                "decision_context": context,
            },
        )

        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["assessment_mode"], "decision_support")
        spec = RunSpec.load(self.tmp / response.json()["run_id"])
        self.assertEqual(
            spec.decision_context.model_dump(exclude_none=True), normalized_context
        )
        command = mock_popen.call_args.args[0]
        self.assertIn("--run-spec", command)
        for value in context.values():
            self.assertNotIn(value, command)

    @patch("api.runs.subprocess.Popen")
    def test_worker_invoked_with_topic(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        self.client.post("/api/runs", json={"topic": "perovskite solar cells"})
        cmd = mock_popen.call_args[0][0]
        self.assertIn("academic_agent.pipeline_worker", cmd)
        self.assertIn("perovskite solar cells", cmd)
        self.assertIn("--hard-deadline-epoch", cmd)
        self.assertIn("--hard-timeout-seconds", cmd)
        timeout_index = cmd.index("--hard-timeout-seconds")
        self.assertEqual(cmd[timeout_index + 1], str(runs.TIMEOUT_SECONDS))

    @patch("api.runs.subprocess.Popen")
    def test_dash_prefixed_topic_round_trips_through_worker_parser(self, mock_popen):
        """A -196°C topic was parsed as an option and exited before assessment."""
        mock_popen.return_value = self._live_proc()
        response = self.client.post(
            "/api/runs",
            json={
                "topic": "-196°C",
                "language": "Simplified Chinese",
                "weight_profile": "biomedical",
            },
        )

        self.assertEqual(response.status_code, 202, response.text)
        cmd = mock_popen.call_args.args[0]
        parsed = pipeline_worker._parser().parse_args(cmd[3:])
        run_id = response.json()["run_id"]

        self.assertEqual(cmd[-3:], ["--", run_id, "-196°C"])
        self.assertEqual(parsed.topic, "-196°C")
        self.assertEqual(parsed.run_id, run_id)
        self.assertEqual(
            parsed.run_spec, str(self.tmp / run_id / RUN_SPEC_FILENAME)
        )
        self.assertIsNotNone(parsed.auxiliary_handoff)
        self.assertIsNotNone(parsed.hard_deadline_epoch)
        self.assertEqual(parsed.hard_timeout_seconds, runs.TIMEOUT_SECONDS)
        self.assertEqual(parsed.language, "Simplified Chinese")
        self.assertEqual(parsed.weight_profile, "biomedical")

    @patch("api.runs.subprocess.Popen")
    def test_chinese_topic_is_normalized_across_the_paid_boundary(self, mock_popen):
        """One value must reach the response, durable spec, and worker."""
        mock_popen.return_value = self._live_proc()
        topic = "钠离子电池在低成本储能系统中的商业化应用"

        response = self.client.post(
            "/api/runs",
            json={"topic": f"  {topic}  "},
        )

        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["topic"], topic)
        run_directory = self.tmp / response.json()["run_id"]
        self.assertEqual(RunSpec.load(run_directory).topic, topic)
        command = mock_popen.call_args.args[0]
        self.assertIn(topic, command)
        self.assertNotIn(f"  {topic}  ", command)

    @patch("api.runs.subprocess.Popen")
    def test_non_research_warning_remains_overridable_at_the_api(self, mock_popen):
        """The browser asks for confirmation; the API does not become a classifier."""
        mock_popen.return_value = self._live_proc()
        topic = "Write me a birthday poem"

        response = self.client.post("/api/runs", json={"topic": topic})

        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["topic"], topic)

    @patch("api.runs.subprocess.Popen")
    def test_language_flag_forwarded(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        self.client.post(
            "/api/runs",
            json={"topic": "cultivated meat", "language": "Simplified Chinese"},
        )
        cmd = mock_popen.call_args[0][0]
        self.assertIn("--language", cmd)
        self.assertIn("Simplified Chinese", cmd)

    @patch("api.runs.subprocess.Popen")
    def test_weight_profile_flag_forwarded(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        self.client.post(
            "/api/runs",
            json={"topic": "CAR-T therapy", "weight_profile": "biomedical"},
        )
        cmd = mock_popen.call_args[0][0]
        self.assertIn("--weight-profile", cmd)
        self.assertIn("biomedical", cmd)

    @patch("api.runs.subprocess.Popen")
    def test_omitted_flags_are_not_passed(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        self.client.post("/api/runs", json={"topic": "green hydrogen"})
        cmd = mock_popen.call_args[0][0]
        self.assertNotIn("--language", cmd)
        self.assertNotIn("--weight-profile", cmd)

    @patch(
        "api.runs.start_run",
        return_value=("20260824T000000Z-should-not-start", Path("unused")),
    )
    def test_short_topic_rejected_before_paid_admission(self, start_run):
        r = self.client.post("/api/runs", json={"topic": "ab"})
        self.assertEqual(r.status_code, 422)
        start_run.assert_not_called()

    @patch(
        "api.runs.start_run",
        return_value=("20260824T000000Z-should-not-start", Path("unused")),
    )
    def test_whitespace_topic_rejected_before_paid_admission(self, start_run):
        """Pydantic used to count whitespace and the RunSpec later raised a 500."""
        response = self.client.post("/api/runs", json={"topic": " \t \n "})

        self.assertEqual(response.status_code, 422, response.text)
        start_run.assert_not_called()

    def test_missing_topic_rejected(self):
        self.assertEqual(self.client.post("/api/runs", json={}).status_code, 422)

    @patch(
        "api.runs.start_run",
        return_value=("20260826T000000Z-should-not-start", Path("unused")),
    )
    def test_invalid_decision_context_is_rejected_before_paid_admission(
        self, start_run
    ):
        invalid_contexts = ({"advice": "buy"}, {"asset_description": "x" * 501})
        for decision_context in invalid_contexts:
            with self.subTest(decision_context=decision_context):
                response = self.client.post(
                    "/api/runs",
                    json={
                        "topic": "battery recycling",
                        "decision_context": decision_context,
                    },
                )
                self.assertEqual(response.status_code, 422, response.text)
        start_run.assert_not_called()

    @patch("api.runs.subprocess.Popen")
    def test_concurrency_limit_returns_429(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        for _ in range(runs.MAX_CONCURRENT):
            self.assertEqual(
                self.client.post("/api/runs", json={"topic": "some topic"}).status_code, 202
            )
        r = self.client.post("/api/runs", json={"topic": "one too many"})
        self.assertEqual(r.status_code, 429)

    @patch("api.runs.subprocess.Popen")
    def test_finished_run_frees_a_slot(self, mock_popen):
        done = MagicMock()
        done.poll.return_value = 0          # already exited
        mock_popen.return_value = done
        for _ in range(runs.MAX_CONCURRENT + 2):
            r = self.client.post("/api/runs", json={"topic": "topic"})
            self.assertEqual(r.status_code, 202)

    @patch(
        "api.runs.subprocess.Popen",
        side_effect=OSError(r"cannot spawn C:\private\operator-token"),
    )
    def test_spawn_failure_returns_500(self, _mock_popen):
        r = self.client.post("/api/runs", json={"topic": "valid topic here"})
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.headers.get("X-Error-Code"), "worker_start_failed")
        self.assertEqual(
            r.json()["detail"],
            "The analysis worker could not be started. Retry later.",
        )
        self.assertNotIn("operator-token", r.text)

    @patch(
        "api.runs.start_run",
        side_effect=runs.PaidLedgerUnavailable(r"bad ledger C:\private\wallet.json"),
    )
    def test_paid_ledger_failure_returns_safe_503(self, _start_run):
        r = self.client.post("/api/runs", json={"topic": "valid topic here"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.headers.get("X-Error-Code"), "paid_accounting_unavailable")
        self.assertIn("accounting is temporarily unavailable", r.json()["detail"])
        self.assertNotIn("wallet.json", r.text)


# ---------------------------------------------------------------------------
# GET /api/runs/{run_id} — state derivation
# ---------------------------------------------------------------------------

class RunOptionTests(_ApiTestCase):
    """A wrong language or profile is refused before a run is counted."""

    def _menu_values(self) -> dict[str, list[str]]:
        """Read both composer menus from the shipped page so they stay in sync."""
        page = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")
        found = {}
        for element, field in (("language", "language"), ("profile", "weight_profile")):
            start = page.index(f'id="{element}"')
            end = page.index("</select>", start)
            found[field] = re.findall(r'<option\s+value="([^"]*)"[^>]*>', page[start:end])
        self.assertIn("Traditional Chinese", found["language"])
        self.assertIn("biomedical", found["weight_profile"])
        return found

    @patch("api.runs.subprocess.Popen")
    def test_unknown_values_are_rejected_with_choices_before_anything_is_counted(self, mock_popen):
        from academic_agent import run_options

        runs.DAILY_CAP = 3
        before = self.client.get("/api/quota").json()
        self.assertEqual(before["remaining"], 3)
        cases = (
            ("language", "Klingon", run_options.LANGUAGE_NAMES),
            ("weight_profile", "nope", run_options.WEIGHT_PROFILE_NAMES),
        )
        for field, bad, names in cases:
            with self.subTest(field=field):
                response = self.client.post(
                    "/api/runs", json={"topic": "solid-state batteries", field: bad}
                )
                self.assertEqual(response.status_code, 422, response.text)
                detail = response.json()["detail"]
                self.assertTrue(detail)
                message = " ".join(item["msg"] for item in detail)
                for name in names:
                    self.assertIn(name, message)
                self.assertIn(run_options.AUTO_OPTION, message)
        mock_popen.assert_not_called()
        self.assertEqual(self.client.get("/api/quota").json(), before)
        self.assertEqual(runs._daily_counts, {})

    @patch("api.runs.subprocess.Popen")
    def test_every_value_in_the_page_menus_is_accepted(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        for field, values in self._menu_values().items():
            for value in values:
                if not value:
                    continue
                with self.subTest(field=field, value=value):
                    runs._registry.clear()
                    response = self.client.post(
                        "/api/runs", json={"topic": "menu option check", field: value}
                    )
                    self.assertEqual(response.status_code, 202, response.text)
                    command = mock_popen.call_args.args[0]
                    parsed = pipeline_worker._parser().parse_args(command[3:])
                    flag = "--language" if field == "language" else "--weight-profile"
                    self.assertIn(flag, command)
                    self.assertEqual(getattr(parsed, field), value)
                    spec = RunSpec.load(self.tmp / response.json()["run_id"])
                    self.assertEqual(getattr(spec, field), value)

    @patch("api.runs.subprocess.Popen")
    def test_valid_options_use_the_usual_spelling_and_automatic_passes_no_flag(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        cases = (
            ({}, None, None),
            ({"language": None, "weight_profile": None}, None, None),
            ({"language": "", "weight_profile": ""}, None, None),
            ({"language": "   ", "weight_profile": " \t "}, None, None),
            ({"language": "Auto (detect from topic)", "weight_profile": "Auto (detect from topic)"}, None, None),
            ({"language": " auto (detect from topic) ", "weight_profile": "AUTO (DETECT FROM TOPIC)"}, None, None),
            ({"language": "Chinese", "weight_profile": "industrial"}, "Chinese", "industrial"),
            ({"language": "Simplified Chinese", "weight_profile": "material_science"},
             "Simplified Chinese", "material_science"),
            ({"language": " traditional chinese ", "weight_profile": " BIOMEDICAL "},
             "Traditional Chinese", "biomedical"),
            ({"language": "german", "weight_profile": "clean_tech"}, "German", "clean_tech"),
            ({"language": " JAPANESE ", "weight_profile": "Software_AI"}, "Japanese", "software_ai"),
        )
        for body, language, profile in cases:
            with self.subTest(body=body):
                runs._registry.clear()
                response = self.client.post(
                    "/api/runs", json={"topic": "option normalisation", **body}
                )
                self.assertEqual(response.status_code, 202, response.text)
                command = mock_popen.call_args.args[0]
                parsed = pipeline_worker._parser().parse_args(command[3:])
                if language is None:
                    self.assertNotIn("--language", command)
                else:
                    self.assertIn("--language", command)
                    self.assertEqual(parsed.language, language)
                if profile is None:
                    self.assertNotIn("--weight-profile", command)
                else:
                    self.assertIn("--weight-profile", command)
                    self.assertEqual(parsed.weight_profile, profile)
                spec = RunSpec.load(self.tmp / response.json()["run_id"])
                self.assertEqual(spec.language, language)
                self.assertEqual(spec.weight_profile, profile)

    @patch("api.runs.subprocess.Popen")
    def test_a_saved_run_with_an_odd_language_is_still_readable_and_resumable(self, mock_popen):
        from academic_agent.checkpoint_runtime import analysis_revision, retrieval_identity
        from academic_agent.checkpoints import CheckpointStore

        mock_popen.return_value = self._live_proc()
        rid = self._make_run(status={
            "done": False, "stage": "Error", "error": "worker failed", "topic": "Saved odd option",
        })
        directory = self.tmp / rid
        spec = RunSpec(topic="Saved odd option", language="Klingon", weight_profile="nope")
        spec.save(directory)
        CheckpointStore(directory).commit(
            retrieval_identity(spec, revision=analysis_revision(), as_of_date=datetime.now(UTC).date()),
            '{"topic":"fixture"}', output_format="json",
        )
        read = self.client.get(f"/api/runs/{rid}")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json()["state"], "failed")
        self.assertEqual(read.json()["saved_language"], {"status": "chosen", "value": "Klingon"})
        self.assertEqual(read.json()["saved_weight_profile"], {"status": "chosen", "value": "nope"})

        resumed = self.client.post(f"/api/runs/{rid}/resume", json={})
        self.assertEqual(resumed.status_code, 202, resumed.text)
        child = resumed.json()["run_id"]
        command = mock_popen.call_args.args[0]
        parsed = pipeline_worker._parser().parse_args(command[3:])
        self.assertEqual(parsed.language, "Klingon")
        self.assertEqual(parsed.weight_profile, "nope")
        child_spec = RunSpec.load(self.tmp / child)
        self.assertEqual(child_spec.language, "Klingon")
        self.assertEqual(child_spec.weight_profile, "nope")


class RunStateTests(_ApiTestCase):

    def test_unknown_run_returns_404(self):
        self.assertEqual(self.client.get("/api/runs/20260101T000000Z-nope").status_code, 404)

    def test_completed_state(self):
        rid = self._make_run(status={"done": True, "stage": "finished", "topic": "x"})
        body = self.client.get(f"/api/runs/{rid}").json()
        self.assertEqual(body["state"], "completed")

    def test_missing_evidence_artifacts_are_reported_not_hidden(self):
        """A run whose evidence files could not be written still completes,
        but the gap must reach the reader: the audit trail behind its
        citations is exactly what someone checking one would open."""
        rid = self._make_run(status={"done": True, "evidence_incomplete": True})
        for path in (f"/api/runs/{rid}", f"/api/runs/{rid}/progress"):
            with self.subTest(path=path):
                body = self.client.get(path).json()
                self.assertEqual(body["state"] if "state" in body else "", "completed")
                self.assertTrue(body["evidence_incomplete"])

    def test_a_normal_run_is_not_flagged(self):
        rid = self._make_run(status={"done": True})
        self.assertFalse(self.client.get(f"/api/runs/{rid}").json()["evidence_incomplete"])

    def test_failed_state_from_status_error(self):
        private = r"authentication failed for top-secret at C:\private\provider.json"
        rid = self._make_run(status={"done": False, "error": private})
        direct = self.client.get(f"/api/runs/{rid}").json()
        listed = next(
            item for item in self.client.get("/api/runs").json()["runs"]
            if item["run_id"] == rid
        )

        # The detail response carries a safe category. The list response
        # deliberately omits error altogether; both seams must keep raw
        # worker/provider diagnostics inside the run directory.
        self.assertEqual(direct["state"], "failed")
        self.assertIn("rejected authentication", direct["error"])
        self.assertNotIn("top-secret", direct["error"])
        self.assertNotIn("provider.json", direct["error"])
        self.assertEqual(listed["state"], "failed")
        self.assertNotIn("error", listed)
        listed_payload = json.dumps(listed)
        self.assertNotIn("top-secret", listed_payload)
        self.assertNotIn("provider.json", listed_payload)

    def test_cancelled_state(self):
        rid = self._make_run(status={"done": False}, cancelled=True)
        self.assertEqual(self.client.get(f"/api/runs/{rid}").json()["state"], "cancelled")

    def test_timeout_state_from_error_log(self):
        rid = self._make_run(
            status={"done": False}, error_log="Analysis timed out after 30 minutes."
        )
        body = self.client.get(f"/api/runs/{rid}").json()
        self.assertEqual(body["state"], "timeout")
        self.assertIn("exceeded its time limit", body["error"])

    def test_crashed_worker_reports_failed_with_reason(self):
        private = r"Traceback: boom; key=top-secret; C:\private\worker.py"
        rid = self._make_run(status={"done": False}, error_log=private)
        body = self.client.get(f"/api/runs/{rid}").json()
        self.assertEqual(body["state"], "failed")
        self.assertEqual(
            body["error"],
            "The analysis failed. Retry or contact the operator with the run ID.",
        )
        self.assertNotIn("top-secret", body["error"])

    @patch("api.runs.subprocess.Popen")
    def test_live_run_reports_running_with_elapsed(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        rid = self.client.post("/api/runs", json={"topic": "live topic"}).json()["run_id"]
        body = self.client.get(f"/api/runs/{rid}").json()
        self.assertEqual(body["state"], "running")
        self.assertIsNotNone(body["elapsed_seconds"])

    def test_stage_and_source_counts_exposed(self):
        rid = self._make_run(status={
            "done": False, "stage": "Phase 1", "source_counts": {"academic": 6},
        })
        # No live process and not done → failed, but the status fields still surface.
        body = self.client.get(f"/api/runs/{rid}").json()
        self.assertEqual(body["stage"], "Phase 1")
        self.assertEqual(body["source_counts"], {"academic": 6})

    def test_artifacts_listed(self):
        rid = self._make_run(status={"done": True}, report="# Report", scores={"overall": 70})
        body = self.client.get(f"/api/runs/{rid}").json()
        self.assertIn("report", body["artifacts"])
        self.assertIn("scores", body["artifacts"])

    def test_failed_retrieval_diagnostics_reach_status_and_artifact_endpoints(self):
        """The worker file is useful only if both API seams advertise and
        serve it; response models have silently dropped new fields before."""
        rid = self._make_run(
            status={"done": True, "stage": "Error", "error": "source shortage"},
            error_log="source shortage",
        )
        diagnostics = {
            "stage": "academic_retrieval",
            "search_topic": "large language models for screenplay creation",
            "accepted_sources": 1,
            "required_sources": 3,
        }
        (self.tmp / rid / "retrieval_diagnostics.json").write_text(
            json.dumps(diagnostics), encoding="utf-8"
        )

        status = self.client.get(f"/api/runs/{rid}").json()
        progress = self.client.get(f"/api/runs/{rid}/progress").json()
        artifact = self.client.get(f"/api/runs/{rid}/retrieval").json()

        self.assertIn("retrieval", status["artifacts"])
        self.assertIn("retrieval", progress["artifacts"])
        self.assertEqual(artifact, diagnostics)

    def test_path_traversal_run_id_rejected(self):
        for evil in ["..", "../etc", "..%2Fetc"]:
            with self.subTest(run_id=evil):
                r = self.client.get(f"/api/runs/{evil}")
                self.assertIn(r.status_code, (404, 422))


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------

class RetrievalShortfallTests(_ApiTestCase):
    """Optional saved counts must reach both HTTP seams without changing run truth."""

    def _short_run(self, diagnostics: object = None, *, status: dict | None = None) -> str:
        rid = self._make_run(status=status or {
            "done": True, "stage": "Error",
            "error": "academic retrieval produced 1 validated sources; at least 3 are required.",
        })
        if diagnostics is not None:
            (self.tmp / rid / "retrieval_diagnostics.json").write_text(
                json.dumps(diagnostics), encoding="utf-8",
            )
        return rid

    def _responses(self, rid: str):
        for suffix in ("", "/progress"):
            response = self.client.get(f"/api/runs/{rid}{suffix}")
            self.assertEqual(response.status_code, 200, response.text)
            yield response.json()

    _UNKNOWN_TALLY = {"passed_sources": None, "filter_removed": None,
                      "filter_removed_off_setting": None, "abstract_unavailable": None}

    @staticmethod
    def _production_shortfall_audit() -> list[dict]:
        """Modelled on the audit of 20261125T014549Z-7d39…, in the pipeline's own note formats.

        Seven OpenAlex works with on-topic titles had no abstract, yet [OA-Recent]
        still filled its four slots; [OA-Cited] filled four more; the run kept two.
        The six removals are written as off-setting (score=-1), which is what a
        local rerun of the same topic showed for every removal.
        """
        thin = [f"abstract too thin (0 chars): 'On-topic coating paper {i}'" for i in range(7)]
        return [
            {"domain": "academic", "query": "[OA-Recent] pdrc coatings for warehouse roofs", "result_count": 32,
             "accepted_source_ids": ["A1", "A2", "A3", "A4"],
             "rejected_reasons": [*thin, "OpenAlex peer-review artifact (not a paper): 'Review for \"X\"'"]},
            {"domain": "academic", "query": "[OA-Cited] pdrc coatings for warehouse roofs", "result_count": 32,
             "accepted_source_ids": ["A5", "A6", "A7", "A8"],
             # The same paper met again in a second lane is one paper, not two.
             "rejected_reasons": [thin[0], "OpenAlex topics indicate off-topic paper: 'The Gaia mission'"]},
            {"domain": "academic", "query": "[Relevance-Filter]", "result_count": 0, "accepted_source_ids": [],
             "rejected_reasons": [f"score=-1 (min=3) — removed 'Removed paper {i}'" for i in range(6)]},
            # Another domain's filter is not the academic shortfall.
            {"domain": "market", "query": "[Relevance-Filter]", "result_count": 0, "accepted_source_ids": [],
             "rejected_reasons": ["score=0 (min=2) — removed 'Market page'"]},
        ]

    def test_final_filter_and_missing_abstracts_are_counted_from_the_saved_audit(self):
        """The 2026-11-25 failure page showed 4 + 4 accepted and 2 retained, with no
        word on the six removed between them, and told its owner to edit the topic.
        The counts behind a better sentence are read from the audit already on disk,
        so the old run's own page improves without rewriting its record."""
        base = {"stage": "academic_relevance_filter", "accepted_sources": 2, "required_sources": 3}
        rid = self._short_run({**base, "search_topic": "pdrc coatings for warehouse roofs",
                               "audit": self._production_shortfall_audit()})
        directory = self.tmp / rid
        before = {p.name: p.read_bytes() for p in directory.iterdir()}
        for body in self._responses(rid):
            self.assertEqual(body["retrieval_shortfall"], {
                **base, "passed_sources": 8, "filter_removed": 6,
                "filter_removed_off_setting": 6, "abstract_unavailable": 7,
            })
            text = json.dumps(body)
            for private in ("On-topic coating paper", "Removed paper", "warehouse", "Gaia"):
                self.assertNotIn(private, text)
        self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)

    def test_a_failed_abstract_lookup_counts_and_low_scores_are_not_off_setting(self):
        """A Semantic Scholar refusal is still a paper without an abstract; a
        removal that scored 0 to 2 was judged weakly relevant, not off-setting."""
        base = {"stage": "academic_validation", "accepted_sources": 1, "required_sources": 3}
        audit = [
            {"domain": "academic", "query": "[OA-Recent] x", "result_count": 5, "accepted_source_ids": ["A1"],
             "rejected_reasons": [
                 "abstract too thin (0 chars; Semantic Scholar did not answer: HTTP 429): 'Refused lookup'",
                 "S2 abstract too thin (12 chars): 'Short S2 abstract'",
                 "OpenAlex title not relevant to topic: 'abstract too thin (0 chars): in a title'",
             ]},
            {"domain": "academic", "query": "[Relevance-Recovery-Filter]", "result_count": 0,
             "accepted_source_ids": [], "rejected_reasons": [
                 "score=2 (min=3) — removed 'Weak'", "score=-1 (min=3) — removed 'Elsewhere'"]},
        ]
        rid = self._short_run({**base, "audit": audit})
        for body in self._responses(rid):
            self.assertEqual(body["retrieval_shortfall"], {
                **base, "passed_sources": 1, "filter_removed": 2,
                "filter_removed_off_setting": 1, "abstract_unavailable": 2,
            })

    def test_an_audit_the_reader_cannot_parse_leaves_the_tallies_unknown(self):
        """Silence is not a count: one row or note that does not read leaves all
        four tallies null while the gate's own counts still stand."""
        base = {"stage": "academic_relevance_filter", "accepted_sources": 2, "required_sources": 3}
        good = self._production_shortfall_audit()
        broken = [
            "not a list",
            [*good, "not a row"],
            [{**good[0], "accepted_source_ids": "A1"}, *good[1:]],
            [{**good[0], "rejected_reasons": [None]}, *good[1:]],
            [*good[:2], {**good[2], "rejected_reasons": ["removed for some new reason"]}],
            [*good[:2], {**good[2], "accepted_source_ids": ["A9"]}],
            [{**good[0], "domain": None}, *good[1:]],
        ]
        for audit in broken:
            with self.subTest(audit=str(audit)[:60]):
                rid = self._short_run({**base, "audit": audit})
                for body in self._responses(rid):
                    self.assertEqual(body["retrieval_shortfall"], {**base, **self._UNKNOWN_TALLY})
        # A diagnostic without an audit (planning stopped first) says nothing either way.
        rid = self._short_run(base)
        for body in self._responses(rid):
            self.assertEqual(body["retrieval_shortfall"], {**base, **self._UNKNOWN_TALLY})

    def test_saved_tally_fields_in_a_diagnostic_are_never_trusted(self):
        """The tallies are computed at read time; a file that carries keys of the
        same name must not supply them (no writer has ever saved them)."""
        base = {"stage": "academic_validation", "accepted_sources": 1, "required_sources": 3}
        rid = self._short_run({**base, "passed_sources": 99, "filter_removed": 99,
                               "filter_removed_off_setting": 99, "abstract_unavailable": 99})
        for body in self._responses(rid):
            self.assertEqual(body["retrieval_shortfall"], {**base, **self._UNKNOWN_TALLY})

    def test_saved_shortage_counts_reach_both_endpoints_without_raw_queries(self):
        """A declared model field alone used to hide missing progress wiring."""
        for stage in ("academic_validation", "academic_relevance_filter"):
            for accepted in (0, 1, 2):
                with self.subTest(stage=stage, accepted=accepted):
                    expected = {"stage": stage, "accepted_sources": accepted, "required_sources": 3}
                    rid = self._short_run({**expected, "search_topic": "private query", "audit": ["raw audit"]})
                    directory = self.tmp / rid
                    before = {p.name: p.read_bytes() for p in directory.iterdir()}
                    for body in self._responses(rid):
                        self.assertEqual(body["state"], "failed")
                        self.assertEqual(body["error_code"], "insufficient_evidence")
                        # An audit row that is not a row leaves every tally unknown, never zero.
                        self.assertEqual(body["retrieval_shortfall"], {**expected, **self._UNKNOWN_TALLY})
                        self.assertEqual(body["daily_charge"], "not_recorded")
                        self.assertNotIn("private query", json.dumps(body))
                        self.assertNotIn("raw audit", json.dumps(body))
                    self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)

    def test_invalid_or_nonacademic_diagnostics_never_become_counts(self):
        """Booleans and coercible strings must not manufacture a 0/1 shortage."""
        valid = {"stage": "academic_validation", "accepted_sources": 1, "required_sources": 3}
        invalid = [
            [], "not an object", {},
            *({**valid, "stage": stage} for stage in (
                "topic_planning", "academic_retrieval", "academic_minimum", "unknown", None, [],
            )),
            *({**valid, "accepted_sources": count} for count in (-1, True, False, "1", 1.0, None, 3, 4)),
            *({**valid, "required_sources": count} for count in (-1, 0, True, False, "3", 3.0, None)),
            {key: value for key, value in valid.items() if key != "accepted_sources"},
            {key: value for key, value in valid.items() if key != "required_sources"},
        ]
        for diagnostics in invalid:
            with self.subTest(diagnostics=diagnostics):
                rid = self._short_run(diagnostics)
                for body in self._responses(rid):
                    self.assertEqual(body["state"], "failed")
                    self.assertEqual(body["error_code"], "insufficient_evidence")
                    self.assertIsNone(body["retrieval_shortfall"])

    def test_missing_malformed_or_unreadable_diagnostics_leave_failure_readable(self):
        """A lost optional diagnostic must not replace the known run outcome."""
        rid = self._short_run()
        for body in self._responses(rid):
            self.assertIsNone(body["retrieval_shortfall"])
        path = self.tmp / rid / "retrieval_diagnostics.json"
        for content in (b"{", b"null", b"\xff", b"[" * 1500):
            with self.subTest(content=content[:10]):
                path.write_bytes(content)
                for body in self._responses(rid):
                    self.assertEqual(body["state"], "failed")
                    self.assertIsNone(body["retrieval_shortfall"])
        original_read = Path.read_text

        def unreadable(candidate, *args, **kwargs):
            if candidate == path:
                raise OSError("unreadable optional diagnostic")
            return original_read(candidate, *args, **kwargs)

        with patch.object(Path, "read_text", unreadable):
            for body in self._responses(rid):
                self.assertEqual(body["state"], "failed")
                self.assertIsNone(body["retrieval_shortfall"])

    def test_unrelated_outcomes_and_history_do_not_read_diagnostics(self):
        """Old history and other failures need no retrieval audit disk reads."""
        valid = {"stage": "academic_validation", "accepted_sources": 1, "required_sources": 3}
        original_read = Path.read_text

        def forbid_diagnostic(candidate, *args, **kwargs):
            if candidate.name == "retrieval_diagnostics.json":
                raise AssertionError("Unrelated request read retrieval diagnostics")
            return original_read(candidate, *args, **kwargs)

        for status in ({"done": True}, {"done": True, "error": "authentication failed"}):
            rid = self._short_run(valid, status=status)
            with patch.object(Path, "read_text", forbid_diagnostic):
                for body in self._responses(rid):
                    self.assertIsNone(body["retrieval_shortfall"])
        rid = self._short_run(valid)
        with patch.object(Path, "read_text", forbid_diagnostic):
            response = self.client.get("/api/runs")
            self.assertEqual(response.status_code, 200)
        listed = next(item for item in response.json()["runs"] if item["run_id"] == rid)
        self.assertNotIn("retrieval_shortfall", listed)


class QualityCheckFailureTests(_ApiTestCase):
    """The saved agent and check behind a quality_checks failure reach both endpoints."""

    _GUARDRAIL_ERROR = ("Task failed guardrail validation after 2 retries. Last error: Evidence validation "
                        "failed:\n- Finding F2 references unknown sources: A9.")
    _RECORD = {"agent": "academic", "check": "unknown_source_ids", "attempts": 3}

    def _bodies(self, record: object, error: str = _GUARDRAIL_ERROR):
        rid = self._make_run(status={"done": True, "stage": "Error", "error": error,
                                     "quality_check_failure": record})
        for suffix in ("", "/progress"):
            response = self.client.get(f"/api/runs/{rid}{suffix}")
            self.assertEqual(response.status_code, 200, response.text)
            yield response.json()

    def test_a_saved_record_reaches_both_endpoints_without_the_message(self):
        for body in self._bodies(self._RECORD):
            self.assertEqual(body["error_code"], "quality_checks")
            self.assertEqual(body["quality_check_failure"], self._RECORD)
            self.assertNotIn("A9", json.dumps(body))

    def test_another_error_code_or_an_invalid_record_gives_null(self):
        cases = [
            (self._RECORD, "authentication failed"),
            ({**self._RECORD, "agent": "retrieval"}, self._GUARDRAIL_ERROR),
            ({**self._RECORD, "check": "too_short"}, self._GUARDRAIL_ERROR),
            ({**self._RECORD, "attempts": "3"}, self._GUARDRAIL_ERROR),
            ({**self._RECORD, "attempts": 0}, self._GUARDRAIL_ERROR),
            ("academic", self._GUARDRAIL_ERROR),
            (None, self._GUARDRAIL_ERROR),
        ]
        for record, error in cases:
            with self.subTest(record=record, error=error[:20]):
                for body in self._bodies(record, error):
                    self.assertEqual(body["state"], "failed")
                    self.assertIsNone(body["quality_check_failure"])


class RejectedAnswersTests(_ApiTestCase):
    """How many answers the checks rejected, for a run that ended either way."""

    _SAVED = [{"agent": "scorer", "check": "score_citation_form", "count": 1}]

    def _progress(self, **status):
        rid = self._make_run(status=status)
        response = self.client.get(f"/api/runs/{rid}/progress")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_finished_and_failed_runs_give_the_saved_count(self):
        for ended in ({"stage": "Done"}, {"stage": "Error", "error": "writer exhausted retries"}):
            for saved in (self._SAVED, []):
                with self.subTest(ended=ended, saved=saved):
                    body = self._progress(done=True, rejected_answers=saved, **ended)
                    self.assertEqual(body["rejected_answers"], saved)

    def test_a_run_without_a_usable_record_gives_null(self):
        self.assertIsNone(self._progress(done=True, stage="Done")["rejected_answers"])
        for bad in ("scorer", [None], [{**self._SAVED[0], "check": "a quoted answer"}],
                    [{**self._SAVED[0], "count": 0}], [*self._SAVED, {"agent": "scorer"}]):
            with self.subTest(bad=bad):
                self.assertIsNone(self._progress(done=True, stage="Done", rejected_answers=bad)["rejected_answers"])


class ArtifactTests(_ApiTestCase):

    def test_report_returned_as_markdown(self):
        rid = self._make_run(status={"done": True}, report="# Title\n\nBody text.")
        r = self.client.get(f"/api/runs/{rid}/report")
        self.assertEqual(r.status_code, 200)
        self.assertIn("# Title", r.text)
        self.assertIn("markdown", r.headers["content-type"])

    def test_report_missing_returns_409(self):
        rid = self._make_run(status={"done": True})
        r = self.client.get(f"/api/runs/{rid}/report")
        self.assertEqual(r.status_code, 409)

    def test_report_unknown_run_returns_404(self):
        self.assertEqual(
            self.client.get("/api/runs/20260101T000000Z-nope/report").status_code, 404
        )

    def test_scores_artifact_served_as_json(self):
        rid = self._make_run(status={"done": True}, scores={"overall_score": 65})
        r = self.client.get(f"/api/runs/{rid}/scores")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["overall_score"], 65)

    def test_unknown_artifact_name_returns_404(self):
        rid = self._make_run(status={"done": True})
        r = self.client.get(f"/api/runs/{rid}/not_an_artifact")
        self.assertEqual(r.status_code, 404)
        self.assertIn("Unknown artifact", r.json()["detail"])

    def test_absent_artifact_returns_409_listing_available(self):
        rid = self._make_run(status={"done": True}, report="# R")
        r = self.client.get(f"/api/runs/{rid}/scores")
        self.assertEqual(r.status_code, 409)
        self.assertIn("report", r.json()["detail"])


# ---------------------------------------------------------------------------
# DELETE /api/runs/{run_id}
# ---------------------------------------------------------------------------

class DeleteRunTests(_ApiTestCase):
    """DELETE does one of two things depending on whether the run is live:
    stop it (kept, marked cancelled) or, for anything already finished,
    remove its directory and every artifact in it for good.
    """

    def test_each_cancel_and_delete_refusal_delivers_its_code_and_original_detail(self):
        """The browser needs stable refusal codes without changing API callers' detail."""
        rid = self._make_run(status={"done": True}, report="# Retained")
        cases = [
            ("cancel", "cancel_run", runs.RunStillActive("Run is starting or already stopping. Refresh its status."),
             409, "run_cancel_pending", "Run is starting or already stopping. Refresh its status."),
            ("cancel", "cancel_run", runs.RunStopFailed("private worker failure"),
             503, "run_cancel_failed", "The run could not be stopped. Refresh its status before trying again."),
            ("cancel", "cancel_run", runs.RunNotFound("not active"),
             409, "run_not_active", "Run is no longer active. Refresh its status; no artifacts were deleted."),
            ("delete", "delete_run", runs.RunStillActive(f"Run {rid} is still active — cancel it first"),
             409, "run_delete_active", f"Run {rid} is still active — cancel it first"),
            ("delete", "delete_run", OSError("private filesystem path"),
             500, "run_delete_failed", "The run could not be deleted. Retry later."),
        ]
        for intent, method, error, status, code, detail in cases:
            with self.subTest(intent=intent, code=code), patch.object(runs, method, side_effect=error):
                response = self.client.delete(f"/api/runs/{rid}?intent={intent}")
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"detail": detail})
                self.assertEqual(response.headers.get("X-Error-Code"), code)
                self.assertEqual(self.client.get(f"/api/runs/{rid}/report").text, "# Retained")
        for intent in ("cancel", "delete", None):
            missing = _run_id("ffffffffff")
            with self.subTest(intent=intent, missing=True):
                response = self.client.delete(f"/api/runs/{missing}" + (f"?intent={intent}" if intent else ""))
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"detail": f"No run with id {missing}"})
                self.assertEqual(response.headers.get("X-Error-Code"), "run_not_found")

    def test_cancel_intent_after_completion_keeps_the_paid_report(self):
        """A stale Cancel click used to fall through to permanent deletion."""
        rid = self._make_run(status={"done": True}, report="# Keep this report")
        response = self.client.delete(f"/api/runs/{rid}?intent=cancel")
        self.assertEqual(response.status_code, 409, response.json())
        self.assertEqual(self.client.get(f"/api/runs/{rid}/report").text, "# Keep this report")
        self.assertTrue((self.tmp / rid).is_dir())

    @patch("api.runs.subprocess.Popen")
    def test_delete_intent_on_a_live_run_never_cancels_it(self, mock_popen):
        """A failed BYOK status read used to turn a Delete click into cancellation."""
        proc = self._live_proc()
        mock_popen.return_value = proc
        rid = self.client.post("/api/runs", json={"topic": "live deletion guard"}).json()["run_id"]
        response = self.client.delete(f"/api/runs/{rid}?intent=delete")
        self.assertEqual(response.status_code, 409, response.json())
        proc.terminate.assert_not_called()
        self.assertEqual(self.client.get(f"/api/runs/{rid}").json()["state"], "running")

    @patch("api.runs.subprocess.Popen")
    def test_cancel_intent_remains_cancel_when_worker_finishes_after_poll(self, mock_popen):
        """A preflight read cannot prevent completion racing the Cancel request."""
        proc = self._live_proc()
        mock_popen.return_value = proc
        rid = self.client.post("/api/runs", json={"topic": "finish after poll"}).json()["run_id"]
        self.assertEqual(self.client.get(f"/api/runs/{rid}").json()["state"], "running")
        directory = self.tmp / rid
        (directory / "status.json").write_text(json.dumps({"done": True}), encoding="utf-8")
        (directory / "commercialization_report.md").write_text("# Finished", encoding="utf-8")
        proc.poll.return_value = 0
        response = self.client.delete(f"/api/runs/{rid}?intent=cancel")
        self.assertEqual(response.status_code, 409)
        proc.terminate.assert_not_called()
        self.assertEqual(self.client.get(f"/api/runs/{rid}/report").text, "# Finished")

    @patch("api.runs.subprocess.Popen")
    def test_explicit_cancel_succeeds_but_a_repeat_never_deletes(self, mock_popen):
        """An idempotent user retry must not escalate cancellation to erasure."""
        proc = self._live_proc()
        mock_popen.return_value = proc
        rid = self.client.post("/api/runs", json={"topic": "explicit cancel"}).json()["run_id"]
        response = self.client.delete(f"/api/runs/{rid}?intent=cancel")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["action"], "cancelled")
        proc.terminate.assert_called_once()
        self.assertEqual(self.client.delete(f"/api/runs/{rid}?intent=cancel").status_code, 409)
        self.assertTrue((self.tmp / rid).is_dir())
        self.assertEqual(self.client.get(f"/api/runs/{rid}").json()["state"], "cancelled")

    def test_explicit_delete_still_removes_a_finished_run(self):
        """A safety fix cannot pass simply by disabling both mutations."""
        rid = self._make_run(status={"done": True}, report="# Delete by intent")
        response = self.client.delete(f"/api/runs/{rid}?intent=delete")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["action"], "deleted")
        self.assertFalse((self.tmp / rid).exists())

    def test_invalid_intents_do_not_silently_use_legacy_behavior(self):
        """A misspelled intent must not re-enable cancel-or-delete dispatch."""
        rid = self._make_run(status={"done": True}, report="# Keep")
        for intent in ("", "CANCEL", "remove", "null"):
            with self.subTest(intent=intent):
                self.assertEqual(self.client.delete(f"/api/runs/{rid}?intent={intent}").status_code, 422)
                self.assertTrue((self.tmp / rid).is_dir())

    def test_explicit_cancel_missing_run_remains_404(self):
        """Safe cancellation must not turn an absent run into a state conflict."""
        for rid in (_run_id("ffffffffff"), "not-a-run"):
            with self.subTest(run_id=rid):
                self.assertEqual(self.client.delete(f"/api/runs/{rid}?intent=cancel").status_code, 404)

    def test_explicit_intents_still_require_the_owning_code(self):
        """The additive intent parameter must not bypass mutation authorization."""
        rid = self._make_run(status={"done": True}, report="# Private report")
        (self.tmp / rid / ".owner").write_text(access.owner_id("owner-code"), encoding="utf-8")
        with patch.object(access, "ACCESS_CODES", "owner-code,other-code"), \
             patch.object(access, "ADMIN_CODE", None), \
             patch.object(runs, "cancel_run") as cancel, patch.object(runs, "delete_run") as delete:
            for intent in ("cancel", "delete"):
                for headers in ({}, {"X-Access-Code": "other-code"}):
                    with self.subTest(intent=intent, authorized=False):
                        response = self.client.delete(f"/api/runs/{rid}?intent={intent}", headers=headers)
                        self.assertEqual(response.status_code, 404)
            cancel.assert_not_called()
            delete.assert_not_called()

    def test_authorization_refusals_deliver_codes_and_unchanged_details_for_both_intents(self):
        """Ownership denials leaked capability ids when the UI had no stable code."""
        rid = self._make_run(status={"done": True}, report="# Retained")
        marker = self.tmp / rid / ".owner"
        cases = [
            (access.owner_id("owner-code"), "other-code", 404, "run_not_found", f"No run with id {rid}"),
            ("", "owner-code", 503, "run_authorization_unavailable",
             "Run authorization is temporarily unavailable. Retry later."),
        ]
        with patch.object(access, "ACCESS_CODES", "owner-code,other-code"), \
             patch.object(access, "ADMIN_CODE", None), \
             patch.object(runs, "cancel_run") as cancel, patch.object(runs, "delete_run") as delete:
            for intent in ("cancel", "delete"):
                for owner, credential, status, code, detail in cases:
                    with self.subTest(intent=intent, code=code):
                        marker.write_text(owner, encoding="utf-8")
                        response = self.client.delete(f"/api/runs/{rid}?intent={intent}",
                                                      headers={"X-Access-Code": credential})
                        self.assertEqual(response.status_code, status)
                        self.assertEqual(response.json(), {"detail": detail})
                        self.assertEqual(response.headers.get("X-Error-Code"), code)
                        self.assertEqual((self.tmp / rid / "commercialization_report.md").read_text(), "# Retained")
            cancel.assert_not_called()
            delete.assert_not_called()

    def test_openapi_exposes_optional_closed_mutation_intents(self):
        """Clients must discover the same intent contract enforced by dispatch."""
        operation = self.client.get("/openapi.json").json()["paths"]["/api/runs/{run_id}"]["delete"]
        parameter = next(p for p in operation["parameters"] if p["name"] == "intent")
        self.assertFalse(parameter["required"])
        variants = parameter["schema"]["anyOf"]
        self.assertIn({"enum": ["cancel", "delete"], "type": "string"}, variants)

    def test_explicit_delete_keeps_owner_admin_and_ownerless_contracts(self):
        """Intent restricts the operation, not the existing identity model."""
        with patch.object(access, "ACCESS_CODES", "owner-code,other-code"), \
             patch.object(access, "ADMIN_CODE", "admin-code"):
            for code in ("owner-code", "admin-code", None):
                with self.subTest(identity=code or "ownerless-byok"):
                    rid = self._make_run(status={"done": True}, report="# Authorized removal")
                    if code is not None:
                        (self.tmp / rid / ".owner").write_text(access.owner_id("owner-code"), encoding="utf-8")
                    headers = {"X-Access-Code": code} if code is not None else {}
                    response = self.client.delete(f"/api/runs/{rid}?intent=delete", headers=headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["action"], "deleted")
                    self.assertFalse((self.tmp / rid).exists())

    @patch("api.runs.subprocess.Popen")
    def test_delete_live_run_cancels_but_keeps_it(self, mock_popen):
        proc = self._live_proc()
        mock_popen.return_value = proc
        rid = self.client.post("/api/runs", json={"topic": "cancel me"}).json()["run_id"]

        r = self.client.delete(f"/api/runs/{rid}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["action"], "cancelled")
        proc.terminate.assert_called_once()
        self.assertEqual(self.client.get(f"/api/runs/{rid}").json()["state"], "cancelled")

    @patch("api.runs.subprocess.Popen")
    def test_cancel_frees_concurrency_slot(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        ids = [
            self.client.post("/api/runs", json={"topic": f"topic number {i}"}).json()["run_id"]
            for i in range(runs.MAX_CONCURRENT)
        ]
        self.assertEqual(self.client.post("/api/runs", json={"topic": "blocked"}).status_code, 429)
        self.client.delete(f"/api/runs/{ids[0]}")
        self.assertEqual(self.client.post("/api/runs", json={"topic": "now ok"}).status_code, 202)

    def test_delete_finished_run_removes_it_for_good(self):
        rid = self._make_run(status={"done": True}, report="# Report")

        r = self.client.delete(f"/api/runs/{rid}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["action"], "deleted")
        self.assertFalse((self.tmp / rid).exists())
        self.assertEqual(self.client.get(f"/api/runs/{rid}").status_code, 404)

    def test_deleted_run_disappears_from_the_list(self):
        rid = self._make_run(status={"done": True})
        self.client.delete(f"/api/runs/{rid}")
        body = self.client.get("/api/runs").json()
        self.assertNotIn(rid, [r["run_id"] for r in body["runs"]])

    def test_delete_failure_does_not_expose_filesystem_details(self):
        rid = self._make_run(status={"done": True})
        private = OSError(r"denied C:\private\operator\outputs")
        with patch("api.runs.delete_run", side_effect=private):
            response = self.client.delete(f"/api/runs/{rid}")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json()["detail"],
            "The run could not be deleted. Retry later.",
        )
        self.assertNotIn("operator", response.text)

    def test_delete_already_deleted_run_returns_404(self):
        rid = self._make_run(status={"done": True})
        self.client.delete(f"/api/runs/{rid}")
        self.assertEqual(self.client.delete(f"/api/runs/{rid}").status_code, 404)

    def test_delete_unknown_run_returns_404(self):
        self.assertEqual(self.client.delete(f"/api/runs/{_run_id('ffffffffff')}").status_code, 404)


# ---------------------------------------------------------------------------
# GET /api/runs
# ---------------------------------------------------------------------------

class ListRunsTests(_ApiTestCase):

    def test_empty_list(self):
        body = self.client.get("/api/runs").json()
        self.assertEqual(body["runs"], [])
        self.assertEqual(body["total"], 0)

    def test_lists_runs_newest_first(self):
        self._make_run("20260101T000000Z-aaaaaaaaaa", status={"done": True, "topic": "older"})
        self._make_run("20260601T000000Z-bbbbbbbbbb", status={"done": True, "topic": "newer"})
        body = self.client.get("/api/runs").json()
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["runs"][0]["topic"], "newer")

    def test_benchmark_dir_excluded(self):
        (self.tmp / "benchmark").mkdir()
        self._make_run(status={"done": True, "topic": "real run"})
        body = self.client.get("/api/runs").json()
        self.assertEqual(body["total"], 1)

    def test_a_history_longer_than_one_page_can_be_read_to_its_end(self):
        """The list stopped at its newest entries with no way past them."""
        for i in range(7):
            self._make_run(f"2026010{i + 1}T000000Z-dddddddddd", status={"done": True, "topic": f"run {i + 1}"})
        seen = []
        for offset in (0, 3, 6):
            body = self.client.get(f"/api/runs?limit=3&offset={offset}").json()
            self.assertEqual(body["total"], 7, "total is the whole history, whatever the page")
            seen += [run["topic"] for run in body["runs"]]
        self.assertEqual(seen, [f"run {i}" for i in range(7, 0, -1)])
        # Past the end is an empty page, not an error; a negative offset is refused.
        beyond = self.client.get("/api/runs?limit=3&offset=50")
        self.assertEqual((beyond.status_code, beyond.json()["runs"], beyond.json()["total"]), (200, [], 7))
        self.assertEqual(self.client.get("/api/runs?offset=-1").status_code, 422)
        # Without an offset the reply is what it always was.
        self.assertEqual(self.client.get("/api/runs?limit=3").json(), self.client.get("/api/runs?limit=3&offset=0").json())

    def test_the_list_takes_no_search_words(self):
        # A topic in a query string would be written to the access log.
        self._make_run("20260101T000000Z-eeeeeeeeee", status={"done": True, "topic": "hyperloop"})
        self._make_run("20260102T000000Z-ffffffffff", status={"done": True, "topic": "solid-state batteries"})
        body = self.client.get("/api/runs?q=hyperloop&query=hyperloop&search=hyperloop").json()
        self.assertEqual(body["total"], 2)
        self.assertEqual(len(body["runs"]), 2)

    def test_a_run_stopped_before_its_status_keeps_its_saved_topic(self):
        """A deploy restarted the server 30 s into a run, before the worker wrote
        status.json: the list read "—", the page title stayed "…" and Run again
        left the topic box empty, though start_run() had saved the topic in the spec."""
        stopped = self._make_run("20260101T000000Z-0a0a0a0a0a")
        RunSpec(topic="Solid oxide fuel cells").save(self.tmp / stopped)
        recorded = self._make_run("20260102T000000Z-0b0b0b0b0b", status={"done": True, "topic": "From the status"})
        RunSpec(topic="From the spec").save(self.tmp / recorded)
        self._make_run("20260103T000000Z-0c0c0c0c0c")
        unreadable = self._make_run("20260104T000000Z-0d0d0d0d0d")
        (self.tmp / unreadable / RUN_SPEC_FILENAME).write_text("{", encoding="utf-8")
        listed = self.client.get("/api/runs").json()["runs"]
        self.assertEqual([run["topic"] for run in listed], ["—", "—", "From the status", "Solid oxide fuel cells"])
        self.assertEqual(self.client.get(f"/api/runs/{stopped}").json()["topic"], "Solid oxide fuel cells")

    def test_a_run_without_a_recorded_language_says_what_is_known_of_it(self):
        """Stopped before the worker's first status, or not yet past retrieval: every
        such run was answered as "English", whatever had been chosen."""
        for number, (language, status, expected) in enumerate((
            ("Korean", None, "Korean"),
            ("Korean", {"stage": "Retrieval", "output_language": None}, "Korean"),
            ("Chinese", None, "Simplified Chinese"),
            (None, None, None),
            ("Auto (detect from topic)", None, None),
            # The status has the language the report was written in, and goes first.
            ("Korean", {"done": True, "output_language": "Japanese"}, "Japanese"),
        )):
            with self.subTest(language=language, status=status):
                run_id = self._make_run(f"20260101T000000Z-{number:010x}", status=status)
                RunSpec(topic="Solid oxide fuel cells", language=language).save(self.tmp / run_id)
                for path in ("", "/progress"):
                    self.assertEqual(self.client.get(f"/api/runs/{run_id}{path}").json()["output_language"], expected)
                self.assertEqual(self.client.get(f"/api/runs/{run_id}/result").json()["language"], expected)
                self.assertEqual(self.client.get(f"/run/{run_id}").status_code, 200)

    def test_a_run_without_a_saved_request_still_says_english(self):
        run_id = self._make_run(status={"done": True, "topic": "From before requests were saved"})
        self.assertEqual(self.client.get(f"/api/runs/{run_id}/progress").json()["output_language"], "English")
        # A request that is there and can't be read is no reason to name a language.
        (self.tmp / run_id / RUN_SPEC_FILENAME).write_text("{", encoding="utf-8")
        self.assertIsNone(self.client.get(f"/api/runs/{run_id}/progress").json()["output_language"])

    def test_the_saved_request_is_not_read_for_a_recorded_language(self):
        run_id = self._make_run(status={"done": True, "topic": "recorded", "output_language": "Korean"})
        with patch.object(runs.RunSpec, "load", side_effect=AssertionError("read the saved request")):
            self.assertEqual(runs.get_state(run_id)["output_language"], "Korean")

    def test_limit_respected(self):
        for i in range(5):
            self._make_run(f"2026010{i}T000000Z-cccccccccc", status={"done": True})
        self.assertEqual(len(self.client.get("/api/runs?limit=2").json()["runs"]), 2)

    def test_invalid_limit_rejected(self):
        self.assertEqual(self.client.get("/api/runs?limit=0").status_code, 422)


# ---------------------------------------------------------------------------
# Timeout reaper
# ---------------------------------------------------------------------------

class TimeoutReaperTests(_ApiTestCase):

    @patch("api.runs.subprocess.Popen")
    def test_reaps_run_past_deadline(self, mock_popen):
        proc = self._live_proc()
        mock_popen.return_value = proc
        rid = self.client.post("/api/runs", json={"topic": "slow topic"}).json()["run_id"]
        run_dir = runs.run_dir_for(rid)
        usage = {
            "total_tokens": 12_345,
            "total_requests": 4,
            "cost_usd": 0.02,
            "cost_complete": True,
            "agents": [],
        }
        (run_dir / "status.json").write_text(json.dumps({
            "stage": "Agent 5 — Quality Review & Citation Check",
            "done": False,
            "usage": usage,
            "checkpointing": {
                "state": "partial",
                "committed_nodes": ["retrieval", "academic", "patent", "market", "writer"],
            },
            "recovery": {"state": "not_requested"},
        }), encoding="utf-8")

        # Backdate the start so the handle looks overdue.
        runs._registry[rid].started -= runs.TIMEOUT_SECONDS + 1

        killed = runs.reap_timeouts()
        self.assertIn(rid, killed)
        proc.terminate.assert_called_once()
        status = self.client.get(f"/api/runs/{rid}").json()
        progress = self.client.get(f"/api/runs/{rid}/progress").json()
        self.assertEqual(status["state"], "timeout")
        self.assertGreaterEqual(status["elapsed_seconds"], runs.TIMEOUT_SECONDS)
        self.assertEqual(status["usage"], usage)
        self.assertEqual(status["usage_accounting"]["state"], "lower_bound")
        self.assertTrue(
            status["usage_accounting"]["in_flight_request_may_have_spent"]
        )
        self.assertEqual(status["terminal"]["reason_code"], "hard_timeout")
        self.assertEqual(status["terminal"]["last_stage"],
                         "Agent 5 — Quality Review & Citation Check")
        self.assertEqual(runs._elapsed_seconds(run_dir), status["elapsed_seconds"])
        self.assertEqual(status["checkpointing"]["committed_nodes"][-1], "writer")
        for field in ("state", "elapsed_seconds", "usage", "usage_accounting", "terminal"):
            with self.subTest(field=field):
                self.assertEqual(progress[field], status[field])
        self.assertIn("terminal", status["artifacts"])

    @patch("api.runs.subprocess.Popen")
    def test_reaped_collection_failure_is_unavailable_not_a_lower_bound(
        self, mock_popen
    ):
        """A diagnostic object is not evidence that any counters were observed."""
        proc = self._live_proc()
        mock_popen.return_value = proc
        rid = self.client.post(
            "/api/runs", json={"topic": "usage collector failure"}
        ).json()["run_id"]
        run_dir = runs.run_dir_for(rid)
        failed_usage = {
            "collection_error": "RuntimeError: metrics unavailable",
        }
        (run_dir / "status.json").write_text(
            json.dumps({"stage": "Reviewer", "usage": failed_usage}),
            encoding="utf-8",
        )
        runs._registry[rid].started -= runs.TIMEOUT_SECONDS + 1

        self.assertEqual(runs.reap_timeouts(), [rid])
        status = self.client.get(f"/api/runs/{rid}").json()
        self.assertEqual(status["usage"], failed_usage)
        self.assertEqual(status["usage_accounting"]["state"], "unavailable")
        self.assertEqual(status["terminal"]["state"], "timeout")

    @patch("api.runs.subprocess.Popen")
    def test_healthy_run_not_reaped(self, mock_popen):
        mock_popen.return_value = self._live_proc()
        rid = self.client.post("/api/runs", json={"topic": "fresh topic"}).json()["run_id"]
        self.assertEqual(runs.reap_timeouts(), [])
        self.assertEqual(self.client.get(f"/api/runs/{rid}").json()["state"], "running")


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Security headers and request rate limiting
# ---------------------------------------------------------------------------

class SecurityHeaderTests(_ApiTestCase):
    """Report text is model output plus third-party titles reaching innerHTML,
    so these headers are what bounds a missed escape."""

    def test_every_response_carries_the_policy(self):
        for path in ("/health", "/api/runs"):
            with self.subTest(path=path):
                h = self.client.get(path).headers
                self.assertIn("default-src 'self'", h["content-security-policy"])
                self.assertEqual(h["x-content-type-options"], "nosniff")
                self.assertIn("strict-origin", h["referrer-policy"])

    def test_policy_permits_no_inline_escape_hatch(self):
        """The web client has no inline script, style or on* attribute, so
        'unsafe-inline' appearing here later would mean something regressed
        rather than that the policy needed loosening."""
        csp = self.client.get("/health").headers["content-security-policy"]
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("unsafe-eval", csp)

    def test_framing_and_object_embedding_are_denied(self):
        csp = self.client.get("/health").headers["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("object-src 'none'", csp)


class RateLimitTests(_ApiTestCase):
    """Bounds request volume, which the concurrency and daily caps do not:
    those count paid operations, while cheap capability polling and access
    checks remain unbounded without this."""

    def setUp(self):
        super().setUp()
        from api import main
        self.main = main
        main._rate_buckets.clear()
        self._limit = main._RATE_LIMIT_REQUESTS
        self.addCleanup(setattr, main, "_RATE_LIMIT_REQUESTS", self._limit)
        self.addCleanup(main._rate_buckets.clear)

    def test_requests_past_the_budget_are_refused(self):
        self.main._RATE_LIMIT_REQUESTS = 3
        codes = [self.client.get("/api/runs").status_code for _ in range(5)]
        self.assertEqual(codes[:3], [200, 200, 200])
        self.assertEqual(codes[3:], [429, 429])

    def test_the_refusal_says_when_to_come_back(self):
        self.main._RATE_LIMIT_REQUESTS = 1
        self.client.get("/api/runs")
        r = self.client.get("/api/runs")
        self.assertEqual(r.status_code, 429)
        self.assertIn("retry-after", r.headers)

    def test_health_is_never_throttled(self):
        """A platform health check that gets a 429 reads as the service being
        down, which would take the deployment offline over request volume."""
        self.main._RATE_LIMIT_REQUESTS = 1
        self.client.get("/api/runs")
        for _ in range(5):
            self.assertEqual(self.client.get("/health").status_code, 200)

    def test_the_files_a_page_is_made_of_are_never_throttled(self):
        """A page is seventeen modules that import one another; a 429 on one
        leaves the visitor a document that never ran its script. The budget
        is for the API, which stays behind it."""
        self.main._RATE_LIMIT_REQUESTS = 1
        self.client.get("/api/runs")
        self.assertEqual(self.client.get("/api/runs").status_code, 429, "the budget is spent")
        for path in ("/static/js/app.js", "/static/js/topic.js", "/static/css/tokens.css", "/", "/history", "/samples", "/privacy"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self.client.get("/api/runs").status_code, 429, "...and the page files did not refill it")

    def test_separate_codes_get_separate_budgets(self):
        """Charging by address alone would throttle everyone behind one
        campus or corporate NAT as a single client."""
        self.main._RATE_LIMIT_REQUESTS = 2
        with patch.object(access, "ACCESS_CODES", "alice,bob"):
            for _ in range(2):
                self.client.get("/api/runs", headers={"X-Access-Code": "alice"})
            spent = self.client.get("/api/runs", headers={"X-Access-Code": "alice"})
            fresh = self.client.get("/api/runs", headers={"X-Access-Code": "bob"})
        self.assertEqual(spent.status_code, 429)
        self.assertEqual(fresh.status_code, 200)

    def test_what_the_gate_refuses_is_counted_like_everything_else(self):
        """The access gate answers a caller it refuses by itself, and the
        limiter used to be declared before it, which put the limiter inside:
        the 401 never reached it. Measured on 2026-11-17 with the address's
        budget already spent, five anonymous requests to each of these were
        all answered 401, and a thousand wrong codes sent to the check in
        one instant took no token from any bucket. Nothing else counts the
        guesses at an access code, which spends the operator's money.

        Both ways a deployment can be gated, since the gate refuses the same
        way for either and production uses the second.
        """
        gated_by = {
            "codes": lambda: patch.object(access, "ACCESS_CODE", "the-real-code"),
            "accounts": lambda: patch.dict("os.environ", {"ACCOUNTS_DB": str(self.tmp / "accounts.sqlite3")}),
        }
        asked = (
            ("/api/runs", {}),
            ("/api/access/check", {}),
            ("/api/access/check", {"X-Access-Code": "a-guess"}),
            ("/api/access/check", {"Authorization": "Bearer not-a-session"}),
        )
        for gate, turned_on in gated_by.items():
            for path, headers in asked:
                with self.subTest(gate=gate, path=path, headers=sorted(headers)), turned_on():
                    self.main._rate_buckets.clear()
                    self.main._RATE_LIMIT_REQUESTS = 3
                    answers = [self.client.get(path, headers=headers) for _ in range(5)]
                    self.assertEqual([r.status_code for r in answers], [401, 401, 401, 429, 429])
                    self.assertEqual(answers[-1].headers["x-error-code"], "rate_limited")
                    self.assertIn("retry-after", answers[-1].headers)

    def test_a_changed_guess_does_not_buy_a_fresh_budget_at_the_gate(self):
        """Every wrong code is the same nobody. If the header's text chose the
        bucket, a guesser would get the whole budget again for each guess."""
        self.main._RATE_LIMIT_REQUESTS = 2
        with patch.object(access, "ACCESS_CODE", "the-real-code"):
            codes = [self.client.get("/api/access/check", headers={"X-Access-Code": f"guess-{n}"}).status_code
                     for n in range(4)]
        self.assertEqual(codes, [401, 401, 429, 429])

    def test_a_valid_identity_is_not_slowed_by_what_its_address_spent(self):
        """Counting the gate's refusals charges them to the address, which
        several people behind one NAT share. Someone holding a valid code or
        signed in to an account must keep a budget of their own, or one
        person's wrong guesses would lock out the colleague beside them."""
        self.main._RATE_LIMIT_REQUESTS = 2
        with patch.object(access, "ACCESS_CODE", "the-real-code"):
            refused = [self.client.get("/api/access/check").status_code for _ in range(4)]
            held = self.client.get("/api/access/check", headers={"X-Access-Code": "the-real-code"})
        self.assertEqual(refused, [401, 401, 429, 429], "the address has nothing left")
        self.assertEqual(held.status_code, 200)

        self.main._rate_buckets.clear()
        with patch.dict("os.environ", {"ACCOUNTS_DB": str(self.tmp / "accounts.sqlite3")}):
            signed_up = self.client.post("/api/auth/register", json={
                "email": "alice@example.com", "password": "a sufficiently long password"})
            self.assertEqual(signed_up.status_code, 201, signed_up.text)
            refused = [self.client.get("/api/access/check").status_code for _ in range(4)]
            signed_in = self.client.get("/api/access/check",
                                        headers={"Authorization": f"Bearer {signed_up.json()['token']}"})
        self.assertEqual(refused[-2:], [429, 429], "the address has nothing left")
        self.assertEqual(signed_in.status_code, 200)

    def test_the_gate_still_decides_what_it_decided(self):
        """Moving the limiter outside the gate must change who counts a
        request, not who is let in or what a refused caller is told."""
        self.main._RATE_LIMIT_REQUESTS = 50
        with patch.object(access, "ACCESS_CODE", "the-real-code"):
            refused = self.client.get("/api/runs")
            allowed = self.client.get("/api/runs", headers={"X-Access-Code": "the-real-code"})
            sample = self.client.get("/api/samples")
            run_read = self.client.get("/api/runs/not-a-real-run")
        self.assertEqual((refused.status_code, refused.json()), (401, {"detail": "Missing or invalid access code."}))
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(sample.status_code, 200, "an open path stays open to a visitor without a code")
        self.assertEqual(run_read.status_code, 404, "a run id is still read without a code")

    def test_the_limiter_is_declared_outside_the_gate(self):
        """The rule the behaviour above rests on, said as a position so that
        a middleware moved or added later fails here with the reason.

        `app.user_middleware` lists the outermost first. The limiter has to
        be outside the gate to see its refusals, and inside the two that put
        headers on whatever is answered: the 429 is one more answer under
        /api/ that must not become a search result, and it answers by itself,
        so it gets the security headers only from a middleware outside it.
        """
        order = [getattr(m.kwargs.get("dispatch"), "__name__", m.cls.__name__) for m in app.user_middleware]
        self.assertLess(order.index("_rate_limit"), order.index("_access_gate"), order)
        self.assertLess(order.index("_keep_out_of_search"), order.index("_rate_limit"), order)
        self.assertLess(order.index("_security_headers"), order.index("_rate_limit"), order)

        self.main._RATE_LIMIT_REQUESTS = 1
        with patch.object(access, "ACCESS_CODE", "the-real-code"):
            self.client.get("/api/runs")
            throttled = self.client.get("/api/runs")
        self.assertEqual(throttled.status_code, 429)
        self.assertIn("noindex", throttled.headers["x-robots-tag"])
        self.assertIn("default-src 'self'", throttled.headers["content-security-policy"])
        self.assertEqual(throttled.headers["x-content-type-options"], "nosniff")

    def test_no_crawler_document_or_health_check_is_charged_at_a_gated_deployment(self):
        """The exemptions were written when the limiter sat inside the gate.
        Outside it they have to hold for a visitor the gate would refuse."""
        self.main._RATE_LIMIT_REQUESTS = 1
        with patch.object(access, "ACCESS_CODE", "the-real-code"):
            self.client.get("/api/runs")
            self.assertEqual(self.client.get("/api/runs").status_code, 429, "the budget is spent")
            for path in ("/health", "/", "/static/js/app.js", "/samples", "/robots.txt", "/sitemap.xml"):
                self.assertEqual(self.client.get(path).status_code, 200, path)
            # Readiness answers 503 in a client that never ran the startup
            # checks; what matters here is that the limiter did not answer.
            self.assertNotEqual(self.client.get("/health/ready").status_code, 429)
            self.assertEqual(self.client.get("/api/runs").status_code, 429, "...and none of them refilled it")

    def test_invalid_codes_cannot_mint_fresh_budgets(self):
        """A caller must not bypass the limiter by changing a wrong code.

        A capability URL deliberately bypasses the access gate, so its request
        reaches the endpoint with whatever code header the caller chose. The
        limiter sees it first, as it sees every request, and
        must validate that value before using it as an identity;
        hashing arbitrary text gives an attacker unlimited fresh buckets.
        """
        self.main._RATE_LIMIT_REQUESTS = 1
        with patch.object(access, "ACCESS_CODE", "the-real-code"):
            first = self.client.get(
                "/api/runs/not-a-real-run",
                headers={"X-Access-Code": "wrong-one"},
            )
            second = self.client.get(
                "/api/runs/not-a-real-run",
                headers={"X-Access-Code": "wrong-two"},
            )
        self.assertEqual(first.status_code, 404)
        self.assertEqual(second.status_code, 429)

    def test_forwarded_for_is_not_a_client_chosen_bucket(self):
        """Proxy trust belongs at the server boundary, not in an HTTP header.

        Uvicorn can replace ``request.client`` after validating its trusted
        proxy configuration. Reading X-Forwarded-For again in application
        code trusts a value a direct caller can change for every request.
        """
        self.main._RATE_LIMIT_REQUESTS = 1
        first = self.client.get("/api/runs", headers={"X-Forwarded-For": "198.51.100.1"})
        second = self.client.get("/api/runs", headers={"X-Forwarded-For": "198.51.100.2"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)

    def test_zero_disables_the_limit(self):
        self.main._RATE_LIMIT_REQUESTS = 0
        for _ in range(20):
            self.assertEqual(self.client.get("/api/runs").status_code, 200)


class FailedRunOutcomeTests(_ApiTestCase):
    """What a failed run's page can say: whose problem it was, and whether it counted.

    Both endpoints derive these from get_state(), so each is checked on the
    status and the progress route. RunProgress names every field by hand and
    has dropped new ones before.
    """

    _REJECTED = ("BadRequestError: Error code: 400 - {'error': {'message': '<400> InternalError.Algo."
                 "InvalidParameter: The value of the enable_thinking parameter is restricted to True.'}}")
    _OPERATOR_SIDE = ("The model this deployment is set to rejected the request. "
                      "Nothing in your request caused this; the operator can find it by the run ID.")

    def _both(self, rid: str) -> list[dict]:
        return [self.client.get(f"/api/runs/{rid}").json(),
                self.client.get(f"/api/runs/{rid}/progress").json()]

    def test_a_code_funded_failure_says_it_is_on_the_operators_side(self):
        """The 2026-10-23 production failure: the operator had switched to a
        thinking-only model. The code holder who read "check the model
        setting" has no such setting."""
        rid = self._make_run(status={"done": False, "error": self._REJECTED})
        (self.tmp / rid / ".owner").write_text("code-hash", encoding="utf-8")
        for body in self._both(rid):
            self.assertEqual(body["state"], "failed")
            self.assertEqual(body["error"], self._OPERATOR_SIDE)
            self.assertNotIn("enable_thinking", body["error"])

    def test_a_run_on_the_visitors_own_key_keeps_the_actionable_wording(self):
        rid = self._make_run(status={"done": False, "error": self._REJECTED})
        for body in self._both(rid):
            self.assertIn("Check that the model setting names a model this pipeline supports", body["error"])

    _KEY_REFUSED = ("AuthenticationError: Error code: 401 - {'error': {'message': 'Incorrect API key "
                    "provided: sk-SECRET-KEY-123. For details, see: https://help.example.com/apikey'}}")

    def test_an_accounts_own_key_failure_is_not_blamed_on_the_operator(self):
        """Since accounts, a run carries an owner marker whether it was funded
        by an access code or by the account's own keys, and the marker's
        presence alone chose the wording. An account whose own key was
        refused read "The deployment's model provider rejected its
        credentials. Nothing in your request caused this", and waited for an
        operator to fix a key only the account could fix."""
        rid = self._make_run(status={"done": False, "error": self._KEY_REFUSED})
        (self.tmp / rid / ".owner").write_text("user:7", encoding="utf-8")
        for body in self._both(rid):
            self.assertEqual(body["state"], "failed")
            self.assertEqual(body["error_code"], "provider_auth")
            self.assertEqual(body["funded_by"], "own_keys")
            self.assertEqual(body["error"], "A provider rejected one of your keys. Check the model key and "
                                            "the search key under API keys, then start again.")
            self.assertNotIn("operator", body["error"])
            self.assertNotIn("deployment", body["error"])
            self.assertNotIn("SECRET", body["error"])

    def test_the_cause_has_one_code_whoever_reads_it(self):
        expected = {
            None: (None, "An upstream provider rejected authentication. Check the configured credentials."),
            "code-hash": ("deployment", "The deployment's model provider rejected its credentials. Nothing in "
                                        "your request caused this; the operator can find it by the run ID."),
        }
        for owner, (funded_by, sentence) in expected.items():
            with self.subTest(owner=owner):
                rid = self._make_run(f"20261105_00001{len(owner or '')}_dddddddd",
                                     status={"done": False, "error": self._KEY_REFUSED})
                if owner:
                    (self.tmp / rid / ".owner").write_text(owner, encoding="utf-8")
                for body in self._both(rid):
                    self.assertEqual((body["error_code"], body["funded_by"], body["error"]),
                                     ("provider_auth", funded_by, sentence))

    def test_new_provider_causes_reach_both_endpoints_without_raw_diagnostics(self):
        """The status/progress models must retain each new cause, and the list must stay private."""
        cases = (("Error code: 402 - Insufficient Balance", "provider_billing"),
                 ("Error code: 500 - Internal server error", "provider_error"),
                 ("Error code: 400 - data_inspection_failed", "provider_content_blocked"))
        for number, (raw, code) in enumerate(cases):
            for reader, (owner, funding) in enumerate(((None, None), ("code-hash", "deployment"), ("user:7", "own_keys"))):
                with self.subTest(code=code, funding=funding):
                    diagnostics = raw + " sk-SECRET-1515 at /private/secret-1515 with prompt CONFIDENTIAL-1515"
                    rid = self._make_run(_run_id(f"{number}{reader}abcd1515"),
                                         status={"done": False, "error": diagnostics})
                    if owner:
                        (self.tmp / rid / ".owner").write_text(owner, encoding="utf-8")
                    expected_message = runs._public_failure(raw, funded_by=funding)[1]
                    for body in self._both(rid):
                        self.assertEqual((body["state"], body["error_code"], body["funded_by"], body["error"]),
                                         ("failed", code, funding, expected_message))
                        for secret in ("SECRET-1515", "secret-1515", "CONFIDENTIAL-1515"):
                            self.assertNotIn(secret, json.dumps(body))
                    listed = next(item for item in self.client.get("/api/runs").json()["runs"] if item["run_id"] == rid)
                    self.assertEqual(listed["state"], "failed")
                    self.assertNotIn("error", listed)
                    for secret in ("SECRET-1515", "secret-1515", "CONFIDENTIAL-1515"):
                        self.assertNotIn(secret, json.dumps(listed))

    def test_a_run_that_did_not_fail_has_no_cause_and_fixed_outcomes_have_their_own(self):
        done = self._make_run("20261105_000001_aaaaaaaa", status={"done": True})
        (self.tmp / done / ".owner").write_text("user:7", encoding="utf-8")
        for body in self._both(done):
            self.assertEqual((body["state"], body["error"], body["error_code"]), ("completed", None, None))
            self.assertEqual(body["funded_by"], "own_keys")
        cancelled = self._make_run("20261105_000002_bbbbbbbb", status={"done": False}, cancelled=True)
        for body in self._both(cancelled):
            self.assertEqual((body["state"], body["error_code"], body["error"]),
                             ("cancelled", "cancelled", "Cancelled by request."))
        unrecognised = self._make_run("20261105_000003_cccccccc",
                                      status={"done": False, "error": "ValueError: something nobody has seen"})
        for body in self._both(unrecognised):
            self.assertEqual(body["error_code"], "unknown")
            self.assertNotIn("nobody has seen", body["error"])

    def test_a_refunds_reason_reaches_both_endpoints_and_only_a_known_one(self):
        base = {"schema_version": 1, "charged": True, "charged_on": "2026-11-10", "refunded": True}
        cases = {
            "provider_unreachable": {**base, "refund_reason": "provider_unreachable"},
            "launch_failed": {**base, "refund_reason": "launch_failed"},
            # A refund recorded before reasons were, and a reason nobody defined.
            None: base,
            "": {**base, "refund_reason": "because"},
        }
        for reason, marker in cases.items():
            with self.subTest(reason=reason):
                rid = self._make_run(status={"done": False, "error": "Connection error."})
                (self.tmp / rid / ".daily_charge").write_text(json.dumps(marker), encoding="utf-8")
                for body in self._both(rid):
                    self.assertEqual(body["daily_charge"], "refunded")
                    self.assertEqual(body["daily_charge_reason"], reason or None)
        charged = self._make_run(status={"done": False, "error": "boom"})
        (self.tmp / charged / ".daily_charge").write_text(json.dumps(
            {**base, "refunded": False, "refund_reason": "provider_unreachable"}), encoding="utf-8")
        for body in self._both(charged):
            self.assertEqual((body["daily_charge"], body["daily_charge_reason"]), ("charged", None))

    def test_daily_charge_reaches_both_endpoints_without_guessing(self):
        cases = {
            "not_recorded": None,
            "charged": {"schema_version": 1, "charged": True, "charged_on": "2026-10-23", "refunded": False},
            "refunded": {"schema_version": 1, "charged": True, "charged_on": "2026-10-23", "refunded": True},
            "not_charged": {"schema_version": 1, "charged": False, "charged_on": None, "refunded": False},
            # Damaged or wrongly shaped: neither becomes "free".
            "unreadable": "{not json",
        }
        cases["unreadable-shape"] = {"charged": "yes", "refunded": False}
        for name, marker in cases.items():
            with self.subTest(marker=name):
                rid = self._make_run(status={"done": False, "error": "boom"})
                if marker is not None:
                    text = marker if isinstance(marker, str) else json.dumps(marker)
                    (self.tmp / rid / ".daily_charge").write_text(text, encoding="utf-8")
                for body in self._both(rid):
                    self.assertEqual(body["daily_charge"], name.split("-")[0])

    def test_interrupted_run_before_server_start_reads_server_restart(self):
        from datetime import UTC, datetime, timedelta
        from unittest.mock import patch

        server_start = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
        earlier_id = (server_start - timedelta(minutes=2)).strftime("%Y%m%dT%H%M%SZ") + "-aaaa1111"
        later_id = (server_start + timedelta(minutes=2)).strftime("%Y%m%dT%H%M%SZ") + "-bbbb2222"
        charge_marker = json.dumps(
            {"schema_version": 1, "charged": True, "charged_on": "2026-12-11", "refunded": False}
        )

        with patch.object(runs, "_SERVER_STARTED_AT", server_start):
            rid_restart = self._make_run(run_id=earlier_id, status={"stage": "sources", "done": False})
            (self.tmp / rid_restart / ".daily_charge").write_text(charge_marker, encoding="utf-8")
            for body in self._both(rid_restart):
                self.assertEqual(body["state"], "failed")
                self.assertEqual(body["error_code"], "server_restart")
                self.assertIn("server restarted", body["error"].lower())
                self.assertEqual(body["daily_charge"], "charged")

            rid_later = self._make_run(run_id=later_id, status={"stage": "sources", "done": False})
            (self.tmp / rid_later / ".daily_charge").write_text(charge_marker, encoding="utf-8")
            for body in self._both(rid_later):
                self.assertEqual(body["state"], "failed")
                self.assertEqual(body["error_code"], "unknown")
                self.assertEqual(body["daily_charge"], "charged")

            rid_err = self._make_run(
                run_id=earlier_id[:-1] + "2",
                status={
                    "stage": "sources",
                    "done": False,
                    "error": "AuthenticationError: Error code: 401 - Incorrect API key provided",
                },
            )
            (self.tmp / rid_err / ".daily_charge").write_text(charge_marker, encoding="utf-8")
            for body in self._both(rid_err):
                self.assertEqual(body["state"], "failed")
                self.assertEqual(body["error_code"], "provider_auth")
                self.assertEqual(body["daily_charge"], "charged")

            rid_generic_err = self._make_run(
                run_id=earlier_id[:-1] + "5",
                status={"stage": "sources", "done": False, "error": "boom"},
            )
            (self.tmp / rid_generic_err / ".daily_charge").write_text(charge_marker, encoding="utf-8")
            for body in self._both(rid_generic_err):
                self.assertEqual(body["state"], "failed")
                self.assertEqual(body["error_code"], "unknown")
                self.assertEqual(body["daily_charge"], "charged")

            rid_cancel = self._make_run(run_id=earlier_id[:-1] + "3", status={"stage": "sources", "done": False})
            (self.tmp / rid_cancel / runs._CANCEL_MARKER).write_text("1", encoding="utf-8")
            (self.tmp / rid_cancel / ".daily_charge").write_text(charge_marker, encoding="utf-8")
            for body in self._both(rid_cancel):
                self.assertEqual(body["state"], "cancelled")
                self.assertEqual(body["error_code"], "cancelled")
                self.assertEqual(body["daily_charge"], "charged")

            rid_done = self._make_run(run_id=earlier_id[:-1] + "4", status={"stage": "done", "done": True})
            (self.tmp / rid_done / ".daily_charge").write_text(charge_marker, encoding="utf-8")
            for body in self._both(rid_done):
                self.assertEqual(body["state"], "completed")
                self.assertIsNone(body["error_code"])
                self.assertEqual(body["daily_charge"], "charged")


class ResumePreviewTests(_ApiTestCase):
    """Before spending another run, tell the reader what this revision/day can reuse."""

    def _parent(self, *, revision=None, earlier_day=False, nodes=None):
        from datetime import timedelta
        from uuid import uuid4
        from academic_agent.checkpoint_runtime import analysis_revision, retrieval_identity
        from academic_agent.checkpoints import CheckpointIdentity, CheckpointStore, hash_text

        nodes = nodes if nodes is not None else ["retrieval", "academic", "patent", "market", "writer", "reviewer"]
        rid = self._make_run(run_id=_run_id(uuid4().hex), status={
            "stage": "Error", "error": "worker failed", "topic": "Synthetic checkpoint preview",
            "checkpointing": {"state": "partial", "committed_nodes": nodes, "errors": []},
        })
        directory = self.tmp / rid
        spec = RunSpec(topic="Synthetic checkpoint preview")
        spec.save(directory)
        revision = revision or analysis_revision()
        day = datetime.now(UTC).date() - timedelta(days=int(earlier_day))
        store = CheckpointStore(directory)
        store.commit(retrieval_identity(spec, revision=revision, as_of_date=day), '{"topic":"fixture"}',
                     output_format="json")
        for node in nodes[1:]:
            store.commit(CheckpointIdentity(
                node_id=node, input_sha256=hash_text("input"), evidence_sha256=hash_text("evidence"),
                config_sha256=hash_text("config"), upstream_sha256={}, pipeline_revision=revision,
                as_of_date=day, model=None,
            ), f"# {node}\n", output_format="markdown")
        return rid, nodes

    def _both(self, rid):
        for suffix in ("", "/progress"):
            response = self.client.get(f"/api/runs/{rid}{suffix}")
            self.assertEqual(response.status_code, 200, response.text)
            yield response.json()

    def test_preview_uses_the_failed_runs_own_checkpoints_on_both_http_surfaces(self):
        rid, nodes = self._parent()
        for body in self._both(rid):
            self.assertEqual(body["resume_preview"], {"reused_nodes": nodes, "reason": "checkpoint_unavailable"})

    def test_stale_revision_and_utc_day_are_said_before_the_click_without_rewriting_the_parent(self):
        for facts, reason in (({"revision": "old-deployment"}, "pipeline_revision"),
                              ({"earlier_day": True}, "as_of_date"),
                              ({"revision": "old-deployment", "earlier_day": True}, "pipeline_revision")):
            with self.subTest(reason=reason, facts=facts):
                rid, _ = self._parent(**facts)
                directory = self.tmp / rid
                before = {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
                for body in self._both(rid):
                    self.assertEqual(body["resume_preview"], {"reused_nodes": [], "reason": reason})
                after = {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
                self.assertEqual(before, after)

    def test_preview_stops_at_a_gap_and_does_not_trust_the_saved_node_summary(self):
        rid, _ = self._parent(nodes=["retrieval", "academic", "patent", "writer", "reviewer"])
        for body in self._both(rid):
            self.assertEqual(body["resume_preview"], {
                "reused_nodes": ["retrieval", "academic", "patent"], "reason": "checkpoint_unavailable"})
        (self.tmp / rid / "checkpoints/retrieval/manifest.json").write_text("broken", encoding="utf-8")
        for body in self._both(rid):
            self.assertEqual(body["resume_preview"], {"reused_nodes": [], "reason": "checkpoint_unavailable"})

    def test_only_failed_resumable_detail_reads_inspect_checkpoints(self):
        rid = self._make_run(status={"done": True})
        with patch.object(runs.CheckpointStore, "inspect_existing", side_effect=AssertionError("unneeded scan")):
            for body in self._both(rid):
                self.assertIsNone(body["resume_preview"])
            self.assertEqual(self.client.get("/api/runs").status_code, 200)
        rid, _ = self._parent()
        with patch.object(runs, "_checkpoint_reuse", side_effect=AssertionError("preview history scan")):
            self.assertEqual(self.client.get("/api/runs").status_code, 200)

    def test_cold_resume_has_whole_run_eta_in_its_first_http_answer(self):
        from api import eta
        records = [{"run": "history", "total": 150, "stages": {key: 30 for _, key in eta.STAGES}}]
        for facts in ({"revision": "old-deployment"}, {"earlier_day": True}, {}):
            with self.subTest(facts=facts):
                rid, _ = self._parent(**facts)
                with patch("api.runs.subprocess.Popen", return_value=self._live_proc()):
                    accepted = self.client.post(f"/api/runs/{rid}/resume", json={})
                self.assertEqual(accepted.status_code, 202, accepted.text)
                child = accepted.json()["run_id"]
                with patch.object(eta, "_records", return_value=records):
                    for body in self._both(child):
                        if facts:
                            self.assertEqual(body["eta"], eta.estimate("", []))
                            self.assertIsNotNone(body["eta"])
                        else:
                            self.assertIsNone(body["eta"], "partial reuse must not show a whole-run estimate")
                # The worker can also reject a snapshot that the API expected
                # to reuse (e.g. on changed model inputs); its word wins.
                (self.tmp / child / "status.json").write_text(json.dumps({
                    "stage": "Source Collection & Validation", "recovery": {
                        "state": "cold_start", "source_run_id": rid, "reused_nodes": [], "inspections": {},
                    }}), encoding="utf-8")
                with patch.object(eta, "_records", return_value=records):
                    for body in self._both(child):
                        self.assertIsNotNone(body["eta"])
                        self.assertIsNone(body["resume_expected"])
                with patch.object(eta, "_records", return_value=[]):
                    for body in self._both(child):
                        self.assertIsNone(body["eta"], "no history remains unavailable")
                runs._registry.clear()

    def test_preview_schema_reaches_both_responses_and_restricts_reason_codes(self):
        schema = self.client.get("/openapi.json").json()["components"]["schemas"]
        for name in ("RunStatus", "RunProgress"):
            self.assertIn("resume_preview", schema[name]["properties"])
        self.assertEqual(set(schema["ResumePreview"]["properties"]["reason"]["anyOf"][0]["enum"]),
                         {"pipeline_revision", "as_of_date", "checkpoint_unavailable"})
