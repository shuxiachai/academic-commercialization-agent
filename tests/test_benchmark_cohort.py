"""Separately registered benchmark cohorts (benchmark.load_cohort, --cohort).

The held-out cohort's ranges are evidence fixed before any run, so the file
that carries them, the protocol that publishes them and the loader that feeds
them to a batch must agree exactly. A drift between them is the failure mode
pre-registration exists to rule out.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import benchmark

_ROOT = Path(__file__).resolve().parents[1]
_COHORT = _ROOT / "evals" / "heldout_trl_v1" / "cohort.json"
_PROTOCOL = _ROOT / "docs" / "prereg-2026-10-18-heldout-trl-v1.md"


def _write(tmp: str, data: object) -> Path:
    path = Path(tmp) / "cohort.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _case(**overrides) -> dict:
    case = {"id": "X01", "topic": "a valid topic", "expected_trl": [3, 5], "industry": "Test"}
    case.update(overrides)
    return case


class HeldOutCohortFileTests(unittest.TestCase):

    def test_committed_cohort_loads_as_ten_held_out_cases(self):
        cases = benchmark.load_cohort(_COHORT)
        self.assertEqual([c[0] for c in cases], [f"H{i:02d}" for i in range(1, 11)])
        self.assertFalse({c[0] for c in cases} & {num for num, *_ in benchmark.TOPICS})

    def test_protocol_table_matches_the_frozen_file(self):
        """The published ranges and the ranges fed to the batch are one set."""
        table = {
            m.group(1): (m.group(2), int(m.group(3)), int(m.group(4)))
            for m in re.finditer(
                r"^\| (H\d{2}) \| (.+?) \| (\d)–(\d) \|", _PROTOCOL.read_text(encoding="utf-8"), re.M)
        }
        loaded = {num: (topic, lo, hi) for num, topic, (lo, hi), _ in benchmark.load_cohort(_COHORT)}
        self.assertEqual(table, loaded)

    def test_every_case_records_evidence_and_sources(self):
        data = json.loads(_COHORT.read_text(encoding="utf-8"))
        self.assertEqual(data["protocol"], "docs/prereg-2026-10-18-heldout-trl-v1.md")
        for case in data["cases"]:
            with self.subTest(case=case["id"]):
                self.assertGreater(len(case["anchor"]), 80)
                self.assertTrue(case["sources"])
                self.assertTrue(all(s.startswith("https://") for s in case["sources"]))

    def test_cohort_covers_the_registered_input_shapes(self):
        data = json.loads(_COHORT.read_text(encoding="utf-8"))
        shapes = {c["id"]: c["input_shape"] for c in data["cases"]}
        self.assertEqual(shapes["H02"], "short")
        self.assertEqual({k for k, v in shapes.items() if v == "chinese"}, {"H06", "H07"})


class LoadCohortValidationTests(unittest.TestCase):

    def _rejects(self, data: object, message: str) -> None:
        with TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, message):
            benchmark.load_cohort(_write(tmp, data))

    def test_schema_version_is_required(self):
        self._rejects({"cases": [_case()]}, "schema_version")

    def test_empty_cohort_is_rejected(self):
        self._rejects({"schema_version": 1, "cases": []}, "at least one case")

    def test_topics_numbers_cannot_be_reused(self):
        self._rejects({"schema_version": 1, "cases": [_case(id="01")]}, "reused")

    def test_duplicate_ids_are_rejected(self):
        self._rejects({"schema_version": 1, "cases": [_case(), _case()]}, "reused")

    def test_ids_must_be_safe_directory_names(self):
        for bad in ("../x", "H 1", "", 7):
            with self.subTest(id=bad):
                self._rejects({"schema_version": 1, "cases": [_case(id=bad)]}, "case id")

    def test_ranges_must_be_ordered_integers_within_one_to_nine(self):
        for bad in ([0, 3], [3, 10], [6, 4], [3.0, 5], [3], "3-5", [True, 5]):
            with self.subTest(expected=bad):
                self._rejects({"schema_version": 1, "cases": [_case(expected_trl=bad)]}, "expected_trl")

    def test_topic_must_be_trimmed_and_non_trivial(self):
        for bad in ("ai", " padded topic", "", None):
            with self.subTest(topic=bad):
                self._rejects({"schema_version": 1, "cases": [_case(topic=bad)]}, "topic")


class CohortCliTests(unittest.TestCase):
    """--cohort through main(), with simulated work only."""

    def _dry_run(self, *extra: str) -> list[dict]:
        captured: list[list[tuple]] = []

        def fake_serial(selected, *args, **kwargs):
            captured.append(selected)
            return []

        argv = ["benchmark.py", "--cohort", str(_COHORT), "--dry-run", *extra]
        with patch.object(sys, "argv", argv), \
             patch.object(benchmark, "_run_serial", fake_serial), \
             patch.object(benchmark, "_log"):
            benchmark.main()
        return captured[0]

    def _usage_error(self, *extra: str, cohort: bool = False) -> str:
        argv = ["benchmark.py", "--dry-run"]
        if cohort:
            argv.extend(("--cohort", str(_COHORT)))
        argv.extend(extra)
        stderr = StringIO()
        with patch.object(sys, "argv", argv), \
             patch.object(benchmark, "_run_serial") as serial, \
             patch.object(benchmark, "_log"), \
             redirect_stderr(stderr), \
             self.assertRaises(SystemExit) as raised:
            benchmark.main()
        self.assertNotEqual(raised.exception.code, 0)
        serial.assert_not_called()
        return stderr.getvalue()

    def test_cohort_replaces_topics_and_repeats_interleave(self):
        selected = self._dry_run("--repeat", "3")
        self.assertEqual(len(selected), 30)
        self.assertEqual([s[0] for s in selected[:10]], [f"H{i:02d}" for i in range(1, 11)])
        self.assertEqual({s[4] for s in selected}, {1, 2, 3})

    def test_only_selects_cohort_ids(self):
        selected = self._dry_run("--only", "H02,H07")
        self.assertEqual([(s[0], s[1]) for s in selected],
                         [("H02", "fusion power"), ("H07", "人工光合作用制备太阳能燃料")])

    def test_unknown_only_is_rejected_before_work(self):
        """--only 99 printed "No topics selected" and exited 0; --only 01,99 ran 01 alone."""
        for value in ("99", "01,99"):
            with self.subTest(value=value):
                stderr = self._usage_error("--only", value)
                self.assertIn("--only: unknown case ID(s) 99 (the built-in topics are 01,", stderr)

    def test_unknown_skip_is_rejected_before_work(self):
        """An unknown --skip ID was ignored, so a mistyped skip ran the case it meant to skip."""
        for extra in (("--skip", "99"), ("--only", "01", "--skip", "99")):
            with self.subTest(extra=extra):
                stderr = self._usage_error(*extra)
                self.assertIn("--skip: unknown case ID(s) 99 (", stderr)

    def test_cohort_rejects_builtin_id(self):
        """With --cohort the IDs are the cohort's: a built-in number names no case there."""
        for option in ("--only", "--skip"):
            with self.subTest(option=option):
                stderr = self._usage_error(option, "01", cohort=True)
                self.assertIn(f"{option}: unknown case ID(s) 01 (cohort {_COHORT} has H01,", stderr)

    def test_builtin_topics_reject_cohort_id(self):
        """Without --cohort a cohort ID names no case."""
        stderr = self._usage_error("--only", "H02")
        self.assertIn("--only: unknown case ID(s) H02 (the built-in topics are", stderr)

    def test_trailing_comma_and_repeated_ids_are_ignored(self):
        """A stray comma or a repeated ID is not an unknown ID; the error names an ID once."""
        self.assertIn("unknown case ID(s) 99 (", self._usage_error("--only", "99,99"))
        captured: list[list[tuple]] = []
        with patch.object(sys, "argv", ["benchmark.py", "--dry-run", "--only", "01,"]), \
             patch.object(benchmark, "_run_serial", lambda sel, *a, **k: captured.append(sel) or []), \
             patch.object(benchmark, "_log"):
            benchmark.main()
        self.assertEqual([s[0] for s in captured[0]], ["01"])

    def test_only_naming_no_id_is_rejected(self):
        """--only "" ran every case and --only , ran none, both with exit 0."""
        for value in ("", ",", " , "):
            with self.subTest(value=value):
                self.assertIn("--only names no case ID", self._usage_error("--only", value))

    def test_invalid_stagger_is_rejected_before_work(self):
        """--stagger=-1 with -c 2 ran the first topic, then died in time.sleep before the second."""
        with patch.object(benchmark, "_run_concurrent") as concurrent:
            for value in ("-1", "nan", "inf"):
                for extra in ((), ("-c", "2")):
                    with self.subTest(value=value, extra=extra):
                        stderr = self._usage_error(f"--stagger={value}", *extra)
                        self.assertIn("error: --stagger must be", stderr)
        concurrent.assert_not_called()

    def test_without_cohort_the_advertised_topics_are_unchanged(self):
        captured: list[list[tuple]] = []
        with patch.object(sys, "argv", ["benchmark.py", "--dry-run"]), \
             patch.object(benchmark, "_run_serial", lambda sel, *a, **k: captured.append(sel) or []), \
             patch.object(benchmark, "_log"):
            benchmark.main()
        self.assertEqual([s[0] for s in captured[0]], [num for num, *_ in benchmark.TOPICS])

    def test_invalid_cohort_is_a_usage_error_before_any_work(self):
        with TemporaryDirectory() as tmp:
            path = _write(tmp, {"schema_version": 1, "cases": [_case(id="01")]})
            with patch.object(sys, "argv", ["benchmark.py", "--cohort", str(path), "--dry-run"]), \
                 patch.object(benchmark, "_run_serial") as serial, \
                 patch.object(benchmark, "_log"), \
                 self.assertRaises(SystemExit):
                benchmark.main()
            serial.assert_not_called()

    def test_fixtures_missing_for_cohort_stops_before_prepare_batch(self):
        """Missing fixtures must fail at CLI validation before any batch folder is written."""
        import benchmark_identity

        with TemporaryDirectory() as tmp:
            path = _write(tmp, {
                "schema_version": 1,
                "cases": [_case(id="X01", topic="first held-out topic"),
                          _case(id="X02", topic="second held-out topic")],
            })
            stderr = StringIO()
            with patch.object(sys, "argv", ["benchmark.py", "--cohort", str(path), "--fixtures"]), \
                 patch.object(benchmark_identity, "prepare_batch", side_effect=AssertionError("prepare_batch should not run")), \
                 patch.object(benchmark, "_run_serial", side_effect=AssertionError("_run_serial should not run")), \
                 patch.object(benchmark, "_log"), \
                 redirect_stderr(stderr), \
                 self.assertRaises(SystemExit) as raised:
                benchmark.main()
            self.assertEqual(raised.exception.code, 2)
            msg = stderr.getvalue()
            self.assertIn("X01, X02", msg)
            self.assertIn("uv run python benchmark.py --freeze --only X01,X02", msg)
            self.assertIn(f"--cohort {path}", msg)

    def test_fixtures_builtin_topic_with_fixture_passes_preflight(self):
        """Built-in topics that already have fixtures still reach prepare_batch and run."""
        import benchmark_identity

        captured: list[list[tuple]] = []
        fake_batch = {"root": "/tmp/fake-batch"}
        with patch.object(sys, "argv", ["benchmark.py", "--fixtures", "--only", "01"]), \
             patch.object(benchmark_identity, "prepare_batch", return_value=fake_batch) as prep, \
             patch.object(benchmark, "_run_serial", lambda sel, *a, **k: captured.append(sel) or []), \
             patch.object(benchmark, "_log"):
            benchmark.main()
        prep.assert_called_once()
        self.assertEqual([s[0] for s in captured[0]], ["01"])

    def test_freeze_replay_line_includes_cohort_and_only(self):
        """After --freeze, the printed replay command reproduces --cohort and --only."""
        from types import SimpleNamespace
        import benchmark_fixtures

        with TemporaryDirectory() as tmp:
            path = _write(tmp, {
                "schema_version": 1,
                "cases": [_case(id="X01", topic="first held-out topic"),
                          _case(id="X02", topic="second held-out topic")],
            })
            logged: list[str] = []
            fake_collection = SimpleNamespace(
                audit=None,
                model_dump_json=lambda indent=2: "{}",
            )
            fake_entry = {"counts": {"academic": 1, "patent": 0, "market": 1}, "file": "X01.json"}
            fake_pipeline = SimpleNamespace(collect_source_collection=lambda topic: fake_collection)
            with patch.object(sys, "argv", ["benchmark.py", "--freeze", "--cohort", str(path), "--only", "X01"]), \
                 patch.dict(sys.modules, {"academic_agent.source_pipeline": fake_pipeline}), \
                 patch.object(benchmark, "_openalex_refusals", return_value=[]), \
                 patch.object(benchmark_fixtures, "freeze", return_value=fake_entry), \
                 patch.object(benchmark, "_log", side_effect=lambda msg="": logged.append(msg)), \
                 patch.dict("os.environ", {"OPENALEX_API_KEY": "test-key"}):
                benchmark.main()
            replay_lines = [line for line in logged if "Replay them with:" in line]
            self.assertEqual(len(replay_lines), 1)
            self.assertIn(f"--cohort {path}", replay_lines[0])
            self.assertIn("--only X01", replay_lines[0])
