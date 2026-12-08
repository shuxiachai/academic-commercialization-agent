"""Tests for the worker-exit gap where a terminal record exists while the slot is still occupied."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
import api.runs as runs


class _FakeProc:
    def __init__(self, alive: bool = True) -> None:
        self._alive = alive

    def poll(self) -> int | None:
        return None if self._alive else 1


class RunningTerminalGapTests(unittest.TestCase):
    def test_running_state_uses_terminal_elapsed_and_last_real_stage_during_exit_gap(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = "20261208T100000Z-abcdef1234"
            run_dir = root / run_id
            run_dir.mkdir()

            started = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)
            ended = started + timedelta(seconds=132)
            status_payload = {
                "stage": "Error",
                "done": True,
                "error": "worker crashed while writing report",
                "stage_timings": {
                    "Source Collection": {
                        "started_at": started.isoformat(),
                        "ended_at": (started + timedelta(seconds=40)).isoformat(),
                    },
                    "Phase 1: Evidence": {
                        "started_at": (started + timedelta(seconds=40)).isoformat(),
                        "ended_at": (started + timedelta(seconds=95)).isoformat(),
                    },
                    "Agent 4: Writing Report": {
                        "started_at": (started + timedelta(seconds=95)).isoformat(),
                    },
                    "Error": {
                        "started_at": ended.isoformat(),
                    },
                },
            }
            (run_dir / "status.json").write_text(json.dumps(status_payload), encoding="utf-8")
            commit_terminal_record(
                run_dir,
                TerminalRecord(
                    state="failed",
                    reason_code="worker_exception",
                    termination_method="worker_exit",
                    started_at=started,
                    ended_at=ended,
                    elapsed_seconds=132,
                    last_stage="Error",
                    usage_accounting=UsageAccounting(
                        state="lower_bound",
                        snapshot_at=ended,
                        run_complete=False,
                        in_flight_request_may_have_spent=True,
                    ),
                ),
            )

            proc = _FakeProc(alive=True)
            handle = runs._Handle(
                run_id=run_id,
                topic="Solid-state battery separator",
                proc=proc,  # type: ignore[arg-type]
                started=runs.time.monotonic() - 139.0,
                started_at=started,
            )

            with patch.object(runs, "DEFAULT_OUTPUT_ROOT", root):
                with runs._registry_lock:
                    runs._registry[run_id] = handle
                try:
                    during_gap = runs.get_state(run_id)
                    self.assertEqual(during_gap["state"], "running")
                    self.assertEqual(during_gap["elapsed_seconds"], 132)
                    self.assertEqual(during_gap["stage"], "Agent 4: Writing Report")

                    # Once the worker process exits, state settles to failed and elapsed never decreases.
                    proc._alive = False
                    settled = runs.get_state(run_id)
                    self.assertEqual(settled["state"], "failed")
                    self.assertGreaterEqual(settled["elapsed_seconds"], during_gap["elapsed_seconds"])
                    self.assertEqual(settled["elapsed_seconds"], 132)
                finally:
                    with runs._registry_lock:
                        runs._registry.pop(run_id, None)

    def test_header_hides_terminal_reason_while_state_is_running(self) -> None:
        script = """
import { terminalSummary, terminalTitle } from "./web/static/js/run.js";
const terminal = { record_state: "present", reason_code: "worker_exception", termination_method: "worker_exit" };
const out = {
  runningSummary: terminalSummary(terminal, "running"),
  runningTitle: terminalTitle(terminal, "running"),
  failedSummary: terminalSummary(terminal, "failed"),
};
console.log(JSON.stringify(out));
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["runningSummary"], "")
        self.assertEqual(data["runningTitle"], "")
        self.assertEqual(data["failedSummary"], "worker failed")


if __name__ == "__main__":
    unittest.main()
