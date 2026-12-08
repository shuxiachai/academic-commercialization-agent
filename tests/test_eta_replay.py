"""The production run of 2026-11-27 on qwen3.8-2.4t-a95b, replayed through api/eta.py.

Its page's time-left line read, at 0:12, 1:37, 4:57, 5:58, 10:23, 10:43,
14:48, 16:08, 16:48 and 25:18: 4-25, 8-24, 8-9, 3-21, 1-16, 11-16, 7-8, 5-6,
1-13 and 3-4 minutes, every one "going by runs on other models". The low end
went from 1 to 11 in twenty seconds; the range closed to one minute four
times and opened again; at 16:08 it said 5-6 minutes when the review alone
then took nine. The model had three earlier runs on record, one completed,
one failed in scoring, one a resume that only scored, and none of them was
asked: only completed whole runs were history, three of one model were
needed, and each range was drawn from whichever runs had stayed in the
current stage at least as long as this one had, which near the end of a
stage was one run.

The fixture (tests/fixtures/eta_replay/run-2026-11-27.json) holds the run's
own stage record, the readable records of the model's earlier runs, and
five stand-in runs of another model fitted so that the code at main 102346f
gives every one of the ten values above from the same inputs. Its notes say
which is which.

Since 2026-11-28 the range is every model's recent runs, whichever model
this run is on (the user asked that a model change not move it). So the
stand-ins, which stand for the other models' runs production then held,
are now half the range: the sequence below shows the method on these
inputs, not what production would have said, which this fixture cannot
know.
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
from api import eta, runs

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "eta_replay" / "run-2026-11-27.json")
                     .read_text(encoding="utf-8"))
STAGES = [timing["stage"] for timing in FIXTURE["run"]["stage_timings"]]


def _write(root: Path, serial: int, entry: dict) -> None:
    if entry.get("stand_in"):
        started = datetime.fromisoformat(entry["day"] + "T09:00:00+00:00")
        at = started + timedelta(seconds=10)
        timings = []
        for stage, seconds in zip(STAGES, entry["stages"], strict=True):
            timings.append({"stage": stage, "started_at": at.isoformat()})
            at += timedelta(seconds=seconds)
        timings.append({"stage": "Done", "started_at": at.isoformat()})
        ended = at
    else:
        timings = entry["stage_timings"]
        started, ended = (datetime.fromisoformat(entry[key]) for key in ("started_at", "ended_at"))
    run_dir = root / (started.strftime("%Y%m%dT%H%M%SZ-") + f"{serial:032x}")
    run_dir.mkdir()
    status = {"stage": "Done" if entry["state"] == "completed" else "Error", "done": True,
              "llm_model": entry["model"], "stage_timings": timings}
    if entry.get("recovery"):
        status["recovery"] = entry["recovery"]
    (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    commit_terminal_record(run_dir, TerminalRecord(
        state=entry["state"], reason_code="worker_completed" if entry["state"] == "completed" else "worker_exception",
        termination_method="worker_exit", started_at=started, ended_at=ended,
        elapsed_seconds=int((ended - started).total_seconds()), last_stage=status["stage"], timeout_seconds=1800,
        usage=None, recovery=entry.get("recovery"),
        usage_accounting=UsageAccounting(state="unavailable", snapshot_at=ended,
                                         run_complete=entry["state"] == "completed",
                                         in_flight_request_may_have_spent=False),
    ))


def _clock(shown: str) -> int:
    minutes, seconds = shown.split(":")
    return int(minutes) * 60 + int(seconds)


def replay() -> list[dict]:
    """The estimate at each moment the page was read, with where the run was then."""
    root = Path(tempfile.mkdtemp())
    try:
        for serial, entry in enumerate(FIXTURE["history"], 1):
            _write(root, serial, entry)
        run = FIXTURE["run"]
        start = datetime.fromisoformat(run["started_at"])
        began = [(timing["stage"], (datetime.fromisoformat(timing["started_at"]) - start).total_seconds())
                 for timing in run["stage_timings"]]
        points = []
        with patch.object(runs, "DEFAULT_OUTPUT_ROOT", root), patch.object(eta, "_cache", {}):
            for shown, page in FIXTURE["observed"]:
                elapsed = _clock(shown)
                stage, since = [entry for entry in began if entry[1] <= elapsed][-1]
                in_stage = int(elapsed - since)
                timings = [{"stage": stage, "started_at": "", "duration_seconds": in_stage, "active": True}]
                points.append({
                    "shown": shown, "page": page, "elapsed": elapsed, "stage": eta.stage_key(stage),
                    "estimate": eta.estimate(stage, timings),
                })
        return points
    finally:
        shutil.rmtree(root, ignore_errors=True)


def new_run() -> tuple[dict, list[dict]]:
    """A new run's estimate and the records behind it, from the replay fixture."""
    root = Path(tempfile.mkdtemp())
    try:
        for serial, entry in enumerate(FIXTURE["history"], 1):
            _write(root, serial, entry)
        with patch.object(runs, "DEFAULT_OUTPUT_ROOT", root), patch.object(eta, "_cache", {}):
            return eta.for_new_run(), eta._records()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def staggered_stage_windows() -> list[dict]:
    """Records whose per-stage sample windows do not describe one synthetic run."""
    first_four = {key: 100 for _marker, key in eta.STAGES[:-1]}
    newer = [
        {"run": f"failed-{serial}", "total": 401, "stages": first_four,
         "completed": False, "resumed": False}
        for serial in range(10)
    ]
    older = {"run": "complete", "total": 104,
             "stages": dict(zip((key for _marker, key in eta.STAGES), (1, 1, 1, 1, 100), strict=True)),
             "completed": True, "resumed": False}
    return [*newer, older]


def slowest_basis_terminal(records: list[dict]) -> int:
    basis_runs = {run for _marker, key in eta.STAGES for run, _seconds in eta._times(key, records)}
    return max(record["total"] for record in records if record["run"] in basis_runs)


def said(estimate: dict) -> str:
    """The range as run.js minutesRange says it: low end down, high end up, never under 1."""
    low = max(1, math.floor(estimate["low_seconds"] / 60))
    high = max(low, math.ceil(estimate["high_seconds"] / 60))
    return f"{low}–{high}"


class ReplayOfTheRunOf20261127(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.points = replay()

    def test_every_reading_goes_by_the_runs_of_every_model_and_names_none(self):
        """Its model's three runs and the five of another model all count, every stage seen at
        least three times, so nothing is widened and no model is named."""
        for point in self.points:
            estimate = point["estimate"]
            self.assertIsNotNone(estimate, point["shown"])
            self.assertEqual((estimate["basis_runs"], estimate["few_sample_stages"]), (8, []), point["shown"])
            self.assertFalse({"model", "same_model", "other_model_stages"} & set(estimate), point["shown"])

    def test_within_a_stage_the_range_only_closes_in_as_time_passes(self):
        """Neither end rises, and neither falls faster than the clock: 1-16 then 11-16 twenty
        seconds later, or 8-24 then 8-9, cannot happen."""
        for before, after in zip(self.points, self.points[1:], strict=False):
            if before["stage"] != after["stage"]:
                continue
            passed = after["elapsed"] - before["elapsed"]
            for end in ("low_seconds", "high_seconds"):
                was, now = before["estimate"][end], after["estimate"][end]
                self.assertLessEqual(now, was, (before["shown"], after["shown"], end))
                self.assertLessEqual(was - now, passed + 1, (before["shown"], after["shown"], end))

    def test_every_reading_is_an_ordered_nonnegative_range(self):
        for point in self.points:
            low, high = point["estimate"]["low_seconds"], point["estimate"]["high_seconds"]
            self.assertLessEqual(0, low, point["shown"])
            self.assertLessEqual(low, high, point["shown"])

    def test_no_reading_is_a_one_minute_range(self):
        for point in self.points:
            low, high = (int(part) for part in said(point["estimate"]).split("–"))
            self.assertGreaterEqual(high - low, 2, (point["shown"], said(point["estimate"])))

    def test_what_the_run_had_left_is_inside_every_range_except_the_new_terminal_cap(self):
        """At 16:08 the page said 5-6 minutes; the review then took nine and the scorer, when the
        resume ran it, 3 min 38 s. The new terminal-run cap is a bound on history, not a promise;
        this run eventually exceeded that history at the readings listed below."""
        run = FIXTURE["run"]
        outside = []
        for point in self.points:
            left = run["review_ended_seconds"] + run["resume_scoring_seconds"] - point["elapsed"]
            estimate = point["estimate"]
            self.assertLessEqual(estimate["low_seconds"], left, point["shown"])
            if left > estimate["high_seconds"]:
                outside.append((point["shown"], left - estimate["high_seconds"]))
        self.assertEqual(outside, [
            ("0:12", 213), ("1:37", 205), ("4:57", 5), ("5:58", 162), ("16:48", 5),
        ])

    def test_the_warning_waits_until_the_middle_passes_the_time_left(self):
        """The slow end alone no longer warns; this close run is warned once its last observed
        middle passes the countdown near the limit."""
        limit = FIXTURE["run"]["hard_timeout_seconds"]
        warned = [point["estimate"]["remaining_seconds"] > limit - point["elapsed"] for point in self.points]
        self.assertEqual(warned, [False] * 9 + [True])
        # At 16:08 only the high end passes the 13:52 left, so it is not warned.
        high_only = self.points[7]
        self.assertGreater(high_only["estimate"]["high_seconds"], limit - high_only["elapsed"])
        self.assertLessEqual(high_only["estimate"]["remaining_seconds"], limit - high_only["elapsed"])
        # At 25:18 the known work later completed with only 44 seconds to spare;
        # the conservative midpoint passes the 4:42 then left and does warn.
        last = self.points[-1]
        actual_end = FIXTURE["run"]["review_ended_seconds"] + FIXTURE["run"]["resume_scoring_seconds"]
        self.assertEqual(limit - actual_end, 44)
        self.assertGreater(last["estimate"]["remaining_seconds"], limit - last["elapsed"])

    def test_a_new_runs_high_end_does_not_exceed_the_slowest_whole_basis_run(self):
        estimate, records = new_run()
        basis_runs = {run for _marker, key in eta.STAGES for run, _seconds in eta._times(key, records)}
        whole_runs = [record["total"] for record in records
                      if record["run"] in basis_runs and not record["resumed"]]
        self.assertLessEqual(estimate["high_seconds"], max(whole_runs))

    def test_staggered_stage_windows_cap_a_new_runs_whole_range(self):
        records = staggered_stage_windows()
        cap = slowest_basis_terminal(records)
        with patch.object(eta, "_records", return_value=records):
            estimate = eta.for_new_run()
        self.assertEqual(cap, 401)
        self.assertLessEqual(0, estimate["low_seconds"])
        self.assertLessEqual(estimate["low_seconds"], estimate["high_seconds"])
        self.assertLessEqual(estimate["high_seconds"], cap)

    def test_staggered_stage_windows_cap_a_running_runs_whole_range(self):
        records = staggered_stage_windows()
        cap = slowest_basis_terminal(records)
        readings = []
        with patch.object(eta, "_records", return_value=records):
            for elapsed in (0, 1, 99, 100, 101):
                estimate = eta.estimate(
                    "Source Collection",
                    [{"active": True, "duration_seconds": elapsed}],
                )
                readings.append(estimate)
        self.assertEqual(cap, 401)
        for estimate in readings:
            self.assertLessEqual(0, estimate["low_seconds"])
            self.assertLessEqual(estimate["low_seconds"], estimate["high_seconds"])
            self.assertLessEqual(estimate["high_seconds"], cap)
        for before, after in zip(readings, readings[1:], strict=False):
            self.assertLessEqual(after["low_seconds"], before["low_seconds"])
            self.assertLessEqual(after["high_seconds"], before["high_seconds"])

    def test_a_failed_terminal_run_can_raise_the_cap(self):
        estimate, records = new_run()
        completed = max(record["total"] for record in records if record["completed"] and not record["resumed"])
        failed = max(record["total"] for record in records if not record["completed"] and not record["resumed"])
        self.assertGreater(failed, completed)
        self.assertEqual(estimate["high_seconds"], failed)

    def test_a_partial_resume_cannot_raise_a_new_whole_runs_cap(self):
        complete = {"run": "complete", "total": 300,
                    "stages": {key: 60 for _marker, key in eta.STAGES},
                    "completed": True, "resumed": False}
        resume = {"run": "resume", "total": 900, "stages": {"scoring": 900},
                  "completed": True, "resumed": True}
        with patch.object(eta, "_records", return_value=[resume, complete]):
            estimate = eta.for_new_run()
        self.assertEqual(estimate["high_seconds"], 300)

    def test_without_a_whole_run_the_high_end_falls_back_to_the_stage_sum(self):
        record = {"run": "unreadable-total", "stages": {key: 60 for _marker, key in eta.STAGES},
                  "completed": False, "resumed": False}
        with patch.object(eta, "_records", return_value=[record]):
            estimate = eta.for_new_run()
        # One sample is widened by 1.5: five 60-second stages total 450 seconds.
        self.assertEqual(estimate["high_seconds"], 450)

    def test_the_replayed_readings(self):
        """The sequence the change gives on these inputs, beside the one production showed."""
        self.assertEqual([page for _shown, page in FIXTURE["observed"]],
                         ["4–25", "8–24", "8–9", "3–21", "1–16", "11–16", "7–8", "5–6", "1–13", "3–4"])
        # By this model's own runs (#512) it read 18-38, 17-36, 15-32, 15-32, 10-27, 10-27, 8-23,
        # 8-22, 8-16, 2-8: narrower and higher, as long as the model stays the same.
        self.assertEqual([said(point["estimate"]) for point in self.points],
                         ["4–26", "3–25", "3–25", "2–21", "1–21", "1–21", "1–21", "1–21", "1–13", "1–13"])


if __name__ == "__main__":
    unittest.main()
