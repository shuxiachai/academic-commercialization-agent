"""Tests for the operational report.

Its whole purpose is to not mislead, so these pin the ways earlier versions
silently changed the denominator or grouped the wrong fault.

It reported the guardrail's generic retry hint as the cause, which puts
unrelated faults in one bucket — and reading that bucket sends you to fix
formatting when the real error was a schema minimum no output could satisfy.
That is not hypothetical: it is the mistake this tool was written after
making by hand.

And it counted runs whose status.json predates the topic field as "empty
input", which would send someone to add validation for a submission nobody
ever made. Every such run in the directory turned out to be absent, not
blank.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import ops_report


class CauseExtractionTests(unittest.TestCase):

    def test_the_specific_validation_error_beats_the_generic_hint(self):
        """Every scoring failure opens with the same sentence about Markdown
        fences. Grouping on it hides which fault you actually have."""
        error = (
            "Task failed guardrail validation after 2 retries. Last error: "
            "Return exactly one valid JSON object matching the scoring schema "
            "with no Markdown fences or prose. Validation error: 1 validation "
            "error for CommercializationScore\npatent_source_ids\n  List should "
            "have at least 1 item after validation, not 0 [type=too_short]"
        )
        cause = ops_report._specific_cause(error)
        self.assertIn("CommercializationScore.patent_source_ids", cause)
        self.assertNotIn("Markdown", cause)

    def test_one_fault_with_varying_detail_groups_as_one(self):
        """Two runs failed patent retrieval for different reasons in the tail.
        Split, they read as two rare faults instead of one recurring one."""
        a = "patent retrieval produced 0 validated sources; at least 3 are required. Rejections: non-primary host"
        b = "patent retrieval produced 0 validated sources; at least 3 are required. Rejections: no usable results"
        self.assertEqual(ops_report._specific_cause(a), ops_report._specific_cause(b))

    def test_distinct_faults_stay_distinct(self):
        """The grouping must not be so aggressive that it merges everything."""
        a = "patent retrieval produced 0 validated sources"
        b = "Failed to connect to OpenAI API. Connection error."
        self.assertNotEqual(ops_report._specific_cause(a), ops_report._specific_cause(b))

    def test_a_missing_error_is_labelled_not_guessed(self):
        self.assertIn("no error", ops_report._specific_cause(""))


class TopicClassificationTests(unittest.TestCase):

    def test_an_absent_topic_is_not_reported_as_empty_input(self):
        """The distinction the first version lost. All fourteen 'empty' runs
        in the real directory were runs recorded before the field existed."""
        self.assertEqual(ops_report._classify_topic(None), "not recorded")
        self.assertEqual(ops_report._classify_topic(""), "empty submission")

    def test_cjk_and_latin_are_told_apart(self):
        self.assertEqual(ops_report._classify_topic("铀235制取和储存"), "CJK")
        self.assertEqual(
            ops_report._classify_topic("solid-state batteries for vehicles"), "latin")

    def test_a_trivial_topic_is_its_own_shape(self):
        """'test' is not a research topic and its failure says nothing about
        the pipeline's handling of real ones."""
        self.assertEqual(ops_report._classify_topic("test"), "trivial (<8 chars)")


class CollectionTests(unittest.TestCase):

    def _run_dir(self, root: Path, run_id: str, status: dict) -> None:
        directory = root / run_id
        directory.mkdir()
        (directory / "status.json").write_text(
            json.dumps(status), encoding="utf-8")

    def test_benchmark_runs_are_not_counted_as_real_ones(self):
        """outputs/benchmark holds curated topics run deliberately; mixing them
        in would drown the handful of real runs this exists to look at."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run_dir(root, "20260810T041910Z-abc123def0", {"topic": "x", "done": True})
            (root / "benchmark").mkdir()
            self.assertEqual(len(ops_report.collect(root)), 1)

    def test_a_run_is_failed_when_it_carries_an_error(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run_dir(root, "20260810T041910Z-abc123def0",
                          {"topic": "x", "error": "boom", "stage": "Error"})
            self.assertTrue(ops_report.collect(root)[0]["failed"])

    def test_unreadable_status_files_are_unknown_not_silently_skipped(self):
        """A half-written status must remain visible without becoming a pass.

        The first collector skipped it, which made the reported denominator
        depend on whether the system could inspect its own failures.
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "20260810T041910Z-abc123def0"
            directory.mkdir()
            (directory / "status.json").write_text("{not json", encoding="utf-8")
            self._run_dir(root, "20260811T041910Z-abc123def1", {"topic": "y", "done": True})
            collected = ops_report.collect(root)
            self.assertEqual(len(collected), 2)
            self.assertEqual(collected[0]["outcome"], "unknown")
            self.assertEqual(collected[0]["outcome_basis"], "unreadable status.json")

    def test_legacy_terminal_artifacts_are_included(self):
        """Forty-two real directories predate status.json.

        A report and an error log are strong, mutually exclusive terminal
        evidence in that legacy layout; dropping both erased 36 known outcomes
        from the operational history on disk.
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            completed = root / "20260705T041910Z-abc123def0"
            completed.mkdir()
            (completed / "commercialization_report.md").write_text(
                "report", encoding="utf-8"
            )
            failed = root / "20260706T041910Z-abc123def1"
            failed.mkdir()
            (failed / "error.log").write_text("provider failed", encoding="utf-8")

            outcomes = [run["outcome"] for run in ops_report.collect(root)]
            self.assertEqual(outcomes, ["completed", "failed"])

    def test_a_directory_without_terminal_evidence_is_unknown(self):
        """No error found is not equivalent to a successful run."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "20260705T041910Z-abc123def0").mkdir()
            [run] = ops_report.collect(root)
            self.assertEqual(run["outcome"], "unknown")
            self.assertFalse(run["failed"])

    def test_timeout_and_user_cancellation_are_not_ordinary_failures(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            timeout = root / "20260705T041910Z-abc123def0"
            timeout.mkdir()
            (timeout / "error.log").write_text(
                "Analysis timed out after 20 minutes.", encoding="utf-8"
            )
            cancelled = root / "20260706T041910Z-abc123def1"
            cancelled.mkdir()
            (cancelled / "cancelled.marker").write_text("now", encoding="utf-8")

            outcomes = [run["outcome"] for run in ops_report.collect(root)]
            self.assertEqual(outcomes, ["timeout", "cancelled"])

    def test_missing_quality_telemetry_is_not_reported_as_passed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run_dir(root, "20260810T041910Z-abc123def0", {
                "topic": "x", "done": True,
                "claim_grounding": {"status": "partial"},
                "checkpointing": {"state": "healthy"},
            })
            self._run_dir(root, "20260811T041910Z-abc123def1", {
                "topic": "y", "done": True,
            })

            checks = [run["checks"] for run in ops_report.collect(root)]
            self.assertEqual(checks[0]["claim grounding"], "partial")
            self.assertEqual(checks[0]["checkpointing"], "healthy")
            self.assertEqual(checks[1]["claim grounding"], "not recorded")
            self.assertEqual(checks[1]["checkpointing"], "not recorded")

            output = io.StringIO()
            with redirect_stdout(output):
                ops_report._print_check_coverage(ops_report.collect(root))
            rendered = output.getvalue()
            self.assertIn("partial=1", rendered)
            self.assertIn("not recorded=1", rendered)

    def test_success_rate_excludes_cancelled_and_unknown_runs(self):
        """Assert the CLI seam, not only the correctly classified fields.

        One completed and one failed run is a 50% resolved completion rate.
        The cancelled and unknown directories must remain visible in their own
        columns without moving that rate to 25%.
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run_dir(root, "20260810T041910Z-abc123def0", {
                "topic": "complete", "done": True,
            })
            self._run_dir(root, "20260811T041910Z-abc123def1", {
                "topic": "failed", "done": True, "error": "provider failed",
            })
            unknown = root / "20260812T041910Z-abc123def2"
            unknown.mkdir()
            cancelled = root / "20260813T041910Z-abc123def3"
            cancelled.mkdir()
            (cancelled / "cancelled.marker").write_text("now", encoding="utf-8")

            output = io.StringIO()
            with redirect_stdout(output):
                ops_report._print_outcomes(ops_report.collect(root))
            rendered = output.getvalue()

            week = next(line for line in rendered.splitlines()
                        if line.startswith("2026-W33"))
            self.assertIn("50%", week)
            self.assertIn("unknown directories", rendered)

    def test_failure_heading_names_timeouts_in_its_denominator(self):
        output = io.StringIO()
        with redirect_stdout(output):
            ops_report._print_causes([{
                "outcome": "timeout",
                "cause": "deadline exceeded",
                "date": "2026-08-24",
            }])
        self.assertIn("failed or timed-out runs", output.getvalue())

    def test_missing_cost_is_not_assumed_to_mean_legacy(self):
        """A current run can fail before usage exists; its age is unknowable."""
        runs = [
            {"usage": {"cost_usd": 0.01}},
            {"usage": None},
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            ops_report._print_cost(runs)
        rendered = output.getvalue()
        self.assertIn("without recorded cost", rendered)
        self.assertIn("failures before usage accounting", rendered)
        self.assertNotIn("predate cost accounting", rendered)



    def test_the_date_comes_from_the_run_id(self):
        """Not from the file's mtime, which a later PDF render would move."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._run_dir(root, "20260714T041910Z-abc123def0", {"topic": "x", "done": True})
            self.assertEqual(ops_report.collect(root)[0]["date"], "2026-07-14")


class CommandLineTests(unittest.TestCase):

    _PROJECT_ROOT = Path(__file__).resolve().parent.parent
    _SCRIPT = _PROJECT_ROOT / "scripts" / "ops_report.py"

    def _environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment["PYTHON_DOTENV_DISABLED"] = "1"
        return environment

    def _write_run(self, root: Path) -> None:
        directory = root / "20260810T041910Z-abc123def0"
        directory.mkdir(parents=True)
        (directory / "status.json").write_text(
            json.dumps({"topic": "synthetic test topic", "done": True}),
            encoding="utf-8",
        )

    def test_since_rejects_invalid_dates(self):
        invalid_dates = (
            "2026-1-5",
            "2026/01/05",
            "20260105",
            "2026-03",
            "2026-02-30",
            "yesterday",
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "missing-runs"
            for value in invalid_dates:
                with self.subTest(value=value):
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(self._SCRIPT),
                            "--root",
                            str(root),
                            "--since",
                            value,
                        ],
                        cwd=self._PROJECT_ROOT,
                        env=self._environment(),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=30,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("--since", result.stderr)
                    self.assertIn("YYYY-MM-DD", result.stderr)

    def test_since_filters_valid_dates_and_no_since_keeps_all_runs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_ids = [
                "20260105T041910Z-abc123def0",
                "20260302T041910Z-abc123def1",
                "20261110T041910Z-abc123def2",
            ]

            for run_id in run_ids:
                folder = root / run_id
                folder.mkdir()
                (folder / "status.json").write_text(
                    json.dumps({"topic": "synthetic test topic", "done": True}),
                    encoding="utf-8",
                )

            def run_report(*extra_args):
                return subprocess.run(
                    [
                        sys.executable,
                        str(self._SCRIPT),
                        "--root",
                        str(root),
                        *extra_args,
                    ],
                    cwd=self._PROJECT_ROOT,
                    env=self._environment(),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )

            all_runs = run_report()
            from_january = run_report("--since", "2026-01-05")
            from_march = run_report("--since", "2026-03-02")

        self.assertEqual(all_runs.returncode, 0, all_runs.stderr)
        self.assertIn("3 run(s)", all_runs.stdout)
        self.assertEqual(from_january.returncode, 0, from_january.stderr)
        self.assertIn("3 run(s)", from_january.stdout)
        self.assertEqual(from_march.returncode, 0, from_march.stderr)
        self.assertIn("2 run(s)", from_march.stdout)

    def test_default_root_is_the_project_outputs_directory(self):
        """The moved script must not resolve its default against scripts/."""
        with patch.object(ops_report, "collect", return_value=[]) as collect:
            with patch.object(sys, "argv", ["ops_report.py"]):
                ops_report.main()
        self.assertEqual(collect.call_args.args[0], self._PROJECT_ROOT / "outputs")

    def _run_main_with_root(self, root: Path) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = 0
        with patch.object(sys, "argv", ["ops_report.py", "--root", str(root)]):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                try:
                    ops_report.main()
                except SystemExit as exit_:
                    code = exit_.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_missing_root_stops_with_usage_error(self):
        """A mistyped --root used to read as an empty folder and exit 0."""
        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "no-such-folder"
            code, stdout, stderr = self._run_main_with_root(missing)
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn(str(missing), stderr)
        self.assertNotIn("Traceback", stderr)

    def test_file_root_stops_with_usage_error(self):
        """A --root naming a file used to crash with NotADirectoryError."""
        with TemporaryDirectory() as tmp:
            not_a_folder = Path(tmp) / "status.json"
            not_a_folder.write_text("{}", encoding="utf-8")
            code, stdout, stderr = self._run_main_with_root(not_a_folder)
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn(str(not_a_folder), stderr)
        self.assertNotIn("Traceback", stderr)

    def test_unreadable_root_path_stops_with_usage_error(self):
        """A name too long to stat raised OSError instead of a usage error."""
        with TemporaryDirectory() as tmp:
            too_long = Path(tmp) / ("x" * 256)
            code, stdout, stderr = self._run_main_with_root(too_long)
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn(str(too_long), stderr)

    def test_empty_root_folder_still_reports_no_runs(self):
        """An existing folder without runs is a real answer, not a usage error."""
        with TemporaryDirectory() as tmp:
            code, stdout, stderr = self._run_main_with_root(Path(tmp))
        self.assertEqual(code, 0)
        self.assertIn("No runs found.", stdout)
        self.assertEqual(stderr, "")

    def test_direct_script_keeps_benchmark_comparison_from_root_and_other_cwds(self):
        """The CLI needs both project root and src even outside the repository."""
        with TemporaryDirectory() as tmp:
            temporary = Path(tmp)
            root_runs = temporary / "root-runs"
            other_cwd = temporary / "other-cwd"
            relative_runs = other_cwd / "relative-runs"
            other_cwd.mkdir()
            self._write_run(root_runs)
            self._write_run(relative_runs)

            root_result = subprocess.run(
                [sys.executable, str(self._SCRIPT), "--root", str(root_runs)],
                cwd=self._PROJECT_ROOT,
                env=self._environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            other_result = subprocess.run(
                [sys.executable, str(self._SCRIPT), "--root", "relative-runs"],
                cwd=other_cwd,
                env=self._environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
        for result in (root_result, other_result):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("1 run(s)", result.stdout)
            self.assertIn("Benchmark covers:", result.stdout)

    def test_missing_project_root_injection_loses_the_benchmark_comparison(self):
        """Defect control: removing ROOT from sys.path must lose the comparison."""
        with TemporaryDirectory() as tmp:
            temporary = Path(tmp)
            runs = temporary / "runs"
            other_cwd = temporary / "other-cwd"
            other_cwd.mkdir()
            self._write_run(runs)
            child = """
import pathlib
import sys
script = pathlib.Path(sys.argv[1])
source = script.read_text(encoding=\"utf-8\")
source = source.replace(\"sys.path.insert(0, str(ROOT))\\n\", \"\")
sys.argv = [str(script), \"--root\", sys.argv[2]]
namespace = {\"__name__\": \"__main__\", \"__file__\": str(script)}
exec(compile(source, str(script), \"exec\"), namespace)
"""
            result = subprocess.run(
                [sys.executable, "-c", child, str(self._SCRIPT), str(runs)],
                cwd=other_cwd,
                env=self._environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1 run(s)", result.stdout)
        self.assertNotIn("Benchmark covers:", result.stdout)
