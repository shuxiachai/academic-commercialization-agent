"""A run that failed because the provider could not be reached gives its day back.

Until now a daily paid operation was refunded only when the worker never
started: once it ran, "an exception cannot prove that the provider was never
reached", so the attempt stayed charged. That rule protects the operator's
bill and it is kept for every failure a requester can cause or fix. It was
the wrong answer on 2026-11-09 and 2026-11-10, when the path from the host to
the model provider stalled on the report writer's request: eight connections
in a row in one run, and from the host's own probe a 100 KB upload that did
not finish in 30 seconds twice in six tries while the sibling endpoint in the
host's region answered in 40 milliseconds. A visitor who met that lost one of
the day's runs to a failure nothing in their request caused and nothing they
could do would fix.

So one cause is refunded after the worker has run: the provider could not be
reached. It is bounded, three a day for each owner, because a refunded run
still spent what its earlier stages cost, and an unbounded refund would turn
the cap off exactly when the path is worst.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from academic_agent import pipeline_worker
from academic_agent.run_presence import PRESENCE_FILENAME, worker_is_gone, working_on
from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
from api import accounts, main, runs

OWNER, OTHER = "code-owner-a", "code-owner-b"
UNREACHABLE = "Connection error."

# The real worker, up to the first of its large libraries. There it says whether the
# pipeline is loaded, then waits to be killed or fails, whichever the test asks for.
_WORKER_AT_ITS_IMPORTS = """
import sys
from pathlib import Path
from academic_agent import pipeline_worker, run_output

class AtCrewai:
    def find_spec(self, name, path=None, target=None):
        if name == "crewai":
            print("pipeline loaded" if "academic_agent.crew" in sys.modules else "importing", flush=True)
            sys.stdin.readline()
            raise ImportError("crewai is broken")

run_output.DEFAULT_OUTPUT_ROOT = Path(sys.argv.pop(1))
sys.meta_path.insert(0, AtCrewai())
pipeline_worker.main()
"""


class _Exited:
    """A worker process that has already ended."""

    def poll(self):
        return 1

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 1


class _Ledger(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "outputs"
        self.root.mkdir()
        self._patches = [
            patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.root),
            patch.object(runs, "MAX_CONCURRENT", 50), patch.object(runs, "BYOK_MAX_CONCURRENT", None),
            patch.object(runs, "DAILY_CAP", 10), patch.object(runs, "ACCOUNT_DAILY_CAP", 10),
            patch.object(runs, "_daily_counts", {}), patch.object(runs, "_daily_date", None),
            patch.object(runs, "_registry", {}), patch.object(runs, "_settled", []),
            patch.object(runs, "_inline_paid_operations", {}), patch.object(runs, "_inline_owners", {}),
            patch.object(runs, "_stop_claims", {}),
            patch.object(runs, "_unreachable_refunds", {}), patch.object(runs, "_unreachable_refund_date", None),
        ]
        for item in self._patches:
            item.start()
        self._number = 0

    def tearDown(self):
        for item in reversed(self._patches):
            item.stop()
        self._tmp.cleanup()

    def _ended_run(self, *, owner=OWNER, error=UNREACHABLE, state="failed", charged=True):
        """A charged run whose worker has exited, still in the registry to be reaped."""
        self._number += 1
        run_id = f"20261111T{self._number:06d}Z-{'ab' * 16}"
        run_dir = self.root / run_id
        run_dir.mkdir()
        (run_dir / ".owner").write_text(owner, encoding="utf-8")
        charged_on = None
        if charged:
            with runs._registry_lock:
                charged_on = runs._admit_paid_operation_locked(owner=owner, byok=False)
        runs._write_daily_charge(run_dir, charged_on)
        status = {"stage": "Error", "done": True}
        if error is not None:
            status["error"] = error
        (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
        now = datetime.now(UTC)
        complete = state == "completed"
        commit_terminal_record(run_dir, TerminalRecord(
            state=state,
            reason_code={"failed": "worker_exception", "completed": "worker_completed",
                         "cancelled": "user_cancelled", "timeout": "hard_timeout"}[state],
            termination_method="worker_exit" if state in ("failed", "completed") else "kill",
            started_at=now - timedelta(seconds=400), ended_at=now, elapsed_seconds=400,
            last_stage="Agent 4", timeout_seconds=1800, usage={"total_tokens": 1} if complete else None,
            usage_accounting=UsageAccounting(
                state="complete" if complete else "lower_bound", snapshot_at=now, through_stage="Agent 4",
                run_complete=complete, in_flight_request_may_have_spent=not complete),
        ))
        runs._registry[run_id] = runs._Handle(run_id=run_id, topic="t", proc=_Exited(), owner=owner)
        return run_id, run_dir

    def _used(self, owner=OWNER):
        return runs.daily_quota(owner)["used"]

    def _marker(self, run_dir):
        return json.loads((run_dir / ".daily_charge").read_text(encoding="utf-8"))


class UnreachableProviderRefundTests(_Ledger):

    def test_a_run_the_provider_could_not_be_reached_for_gives_the_day_back(self):
        run_id, run_dir = self._ended_run()
        self.assertEqual(self._used(), 1)

        runs.active_count()

        self.assertEqual(self._used(), 0)
        self.assertEqual(runs._read_daily_charge(run_dir), "refunded")
        self.assertEqual(self._marker(run_dir)["refund_reason"], "provider_unreachable")
        state = runs.get_state(run_id)
        self.assertEqual((state["daily_charge"], state["daily_charge_reason"]), ("refunded", "provider_unreachable"))
        # A new process reads the file, not its memory.
        with patch.object(runs, "_daily_counts", {}), patch.object(runs, "_daily_date", None):
            self.assertEqual(self._used(), 0)

    def test_a_request_the_transport_cut_is_the_same_cause(self):
        """What the writer's failed attempts raised on 2026-11-09."""
        for error in (
            "Request timed out.",
            "APITimeoutError: Request timed out.",
            "writer has 5.0s remaining; a bounded provider attempt requires 64.2s "
            "(caused by APITimeoutError: Request timed out.)",
            "writer has 5.0s remaining; a bounded provider attempt requires 64.2s "
            "(caused by APIConnectionError: Connection error.)",
        ):
            with self.subTest(error=error):
                _, run_dir = self._ended_run(error=error)
                runs.active_count()
                self.assertEqual(runs._read_daily_charge(run_dir), "refunded")
                runs._unreachable_refunds.clear()

    def test_every_other_ending_stays_charged(self):
        """The rule that protects the operator's bill is kept for anything a
        requester can cause or fix, and for anything ambiguous."""
        cases = {
            "a rejected key": dict(error="Error code: 401 - invalid api key"),
            "the quality checks": dict(error="Guardrail failed: blocking validation errors"),
            "too little evidence": dict(error="SourceCollectionError: retrieval produced 2 validated sources"),
            "a rate limit": dict(error="Error code: 429 - rate limit exceeded"),
            "something nobody has seen": dict(error="ValueError: unexpected"),
            "the run's own time budget": dict(error="writer has 5.0s remaining; a bounded provider attempt requires 300.0s"),
            "no recorded reason": dict(error=None),
            "a cancellation": dict(state="cancelled"),
            "the watchdog": dict(state="timeout"),
            "a completed run": dict(state="completed", error=None),
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                before = self._used() if runs._daily_counts else 0
                _, run_dir = self._ended_run(**kwargs)
                runs.active_count()
                self.assertEqual(self._used(), before + 1, name)
                self.assertEqual(runs._read_daily_charge(run_dir), "charged")
                self.assertNotIn("refund_reason", {k: v for k, v in self._marker(run_dir).items() if v})

    def test_new_provider_causes_keep_the_charge_and_old_unreachable_errors_still_refund(self):
        """Naming a balance, provider fault or content block does not extend or reduce refunds (#1515)."""
        cases = (
            ("Error code: 402 - Insufficient Balance", "provider_billing", False),
            ("Error code: 400 - Your credit balance is too low", "provider_billing", False),
            ("Error code: 402 - billing_error", "provider_billing", False),
            ("Error code: 500 - Internal server error", "provider_error", False),
            ("Error code: 502 - Bad Gateway", "provider_error", False),
            ("Error code: 503 - Server overloaded", "provider_error", False),
            ("Error code: 529 - overloaded_error", "provider_error", False),
            ("Error code: 400 - data_inspection_failed", "provider_content_blocked", False),
            ("DataInspectionFailed", "provider_content_blocked", False),
            ("Error code: 503 - Service Unavailable", "provider_unreachable", True),
            ("Error code: 500 - APIConnectionError", "provider_unreachable", True),
        )
        for error, code, refunded in cases:
            with self.subTest(error=error):
                before = self._used()
                run_id, run_dir = self._ended_run(error=error)
                runs.active_count()
                state = runs.get_state(run_id)
                self.assertEqual(state["error_code"], code)
                self.assertEqual(self._used(), before + (not refunded))
                self.assertEqual(state["daily_charge"], "refunded" if refunded else "charged")
                self.assertEqual(state["daily_charge_reason"], "provider_unreachable" if refunded else None)

    def test_a_run_that_was_never_charged_has_nothing_to_give_back(self):
        _, run_dir = self._ended_run(charged=False)
        self._ended_run(error="ValueError: unexpected")          # another run holds the owner's one unit
        runs.active_count()
        self.assertEqual(self._used(), 1)
        self.assertEqual(runs._read_daily_charge(run_dir), "not_charged")

    def test_a_charge_from_a_day_that_is_over_is_left_alone(self):
        _, run_dir = self._ended_run()
        yesterday = (datetime.now(UTC).date() - timedelta(days=1))
        runs._write_daily_charge(run_dir, yesterday)
        runs.active_count()
        self.assertEqual(self._used(), 1, "today's count is not paid for yesterday's failure")
        self.assertEqual(runs._read_daily_charge(run_dir), "charged")

    def test_it_is_given_once(self):
        run_id, run_dir = self._ended_run()
        self._ended_run(error="ValueError: unexpected")
        runs.active_count()
        self.assertEqual(self._used(), 1)
        # The same exit seen again, as after a restart that re-registers nothing.
        with runs._registry_lock:
            runs._refund_unreachable_failure_locked(run_id, OWNER)
        self.assertEqual(self._used(), 1)


class RefundBoundTests(_Ledger):

    def test_three_a_day_for_each_owner(self):
        """A refunded run still spent what its earlier stages cost. Without a
        bound, a bad afternoon turns the cap off for anyone who keeps trying."""
        self.assertEqual(runs.UNREACHABLE_REFUNDS_PER_DAY, 3)
        dirs = [self._ended_run()[1] for _ in range(5)]
        runs.active_count()
        self.assertEqual([runs._read_daily_charge(d) for d in dirs],
                         ["refunded", "refunded", "refunded", "charged", "charged"])
        self.assertEqual(self._used(), 2)

        _, other = self._ended_run(owner=OTHER)
        runs.active_count()
        self.assertEqual(runs._read_daily_charge(other), "refunded", "one owner's bad day is not another's")

    def test_the_bound_starts_again_with_the_day(self):
        for _ in range(3):
            self._ended_run()
        runs.active_count()
        tomorrow = datetime.now(UTC) + timedelta(days=1)

        class _Tomorrow(datetime):
            @classmethod
            def now(cls, tz=None):
                return tomorrow if tz is not None else tomorrow.replace(tzinfo=None)

        with patch.object(runs, "datetime", _Tomorrow):
            _, run_dir = self._ended_run()
            runs.active_count()
            self.assertEqual(runs._read_daily_charge(run_dir), "refunded")


class RefundNeverBreaksTheReapTests(_Ledger):

    def test_a_ledger_that_cannot_be_written_keeps_the_charge(self):
        _, run_dir = self._ended_run()
        with patch.object(runs, "_write_daily_ledger_locked", side_effect=runs.PaidLedgerUnavailable("disk")):
            self.assertEqual(runs.active_count(), 0)
        self.assertEqual(runs._read_daily_charge(run_dir), "charged")
        self.assertEqual(runs._daily_counts.get(OWNER), 1)
        self.assertEqual(runs._unreachable_refunds.get(OWNER, 0), 0, "a refund that did not happen is not counted")

    def test_damaged_records_keep_the_charge_and_the_reap_goes_on(self):
        for damage in ("status", "terminal", "marker"):
            with self.subTest(damage=damage):
                run_id, run_dir = self._ended_run()
                name = {"status": "status.json", "terminal": "terminal.json", "marker": ".daily_charge"}[damage]
                (run_dir / name).write_text("{not json", encoding="utf-8")
                before = runs._daily_counts.get(OWNER)
                self.assertEqual(runs.active_count(), 0)
                self.assertEqual(runs._daily_counts.get(OWNER), before)
                self.assertNotIn(run_id, runs._registry)

    def test_an_unexpected_error_in_the_refund_does_not_reach_admission(self):
        self._ended_run()
        with patch.object(runs, "_read_terminal", side_effect=RuntimeError("boom")):
            self.assertEqual(runs.active_count(), 0)
        self.assertEqual(self._used(), 1)


class RestartRefundTests(_Ledger):
    """A run stopped by a restart kept the day's unit: its refund needed a
    record of how the run ended, and a restart leaves none (#1317)."""

    def setUp(self):
        super().setUp()
        self._restarted()

    def _restarted(self):
        """The same outputs under a new process: nothing is remembered but the files."""
        runs._registry.clear()
        runs._daily_counts.clear()
        runs._daily_date = None
        started = patch.object(runs, "_SERVER_STARTED_AT", datetime.now(UTC) + timedelta(seconds=2))
        started.start()
        self.addCleanup(started.stop)

    def _going_run(self, *, owner=OWNER, charged=True, status=None, held=True):
        """A charged run whose worker has gone and left no word of its end."""
        self._number += 1
        run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{self._number:032x}"
        run_dir = self.root / run_id
        run_dir.mkdir()
        if owner is not None:
            (run_dir / ".owner").write_text(owner, encoding="utf-8")
        charged_on = None
        if charged:
            with runs._registry_lock:
                charged_on = runs._admit_paid_operation_locked(owner=owner, byok=False)
        runs._write_daily_charge(run_dir, charged_on)
        (run_dir / "status.json").write_text(
            json.dumps(status or {"stage": "Agent 2", "done": False}), encoding="utf-8")
        if held:
            with working_on(run_dir):
                pass
        return run_id, run_dir

    def test_a_stopped_run_is_given_back_once_and_says_why(self):
        run_id, run_dir = self._going_run()
        # What the worker last logged is not why it stopped.
        (run_dir / "process.log").write_text("[search] a source timed out, skipped", encoding="utf-8")
        self._going_run(charged=False)
        self._ended_run(error="ValueError: unexpected")
        self.assertEqual(self._used(), 2)

        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [run_id])
        self.assertEqual(self._used(), 1)
        state = runs.get_state(run_id)
        self.assertEqual((state["state"], state["error_code"]), ("failed", "server_restart"))
        self.assertEqual((state["daily_charge"], state["daily_charge_reason"]), ("refunded", "server_restart"))

        for _ in range(2):
            self._restarted()
            self.assertEqual(runs.refund_restarted_runs(), [])
            self.assertEqual(self._used(), 1)

    def test_a_trial_goes_back_with_it_once(self):
        run_id, run_dir = self._going_run(owner="user-7")
        runs.mark_trial(run_id, user_id=7, day="2026-12-25")
        with patch.object(accounts, "release_trial") as release:
            self._restarted()
            runs.refund_restarted_runs()
            self._restarted()
            runs.refund_restarted_runs()
        release.assert_called_once_with(accounts.TrialClaim(user_id=7, day="2026-12-25"))
        self.assertTrue(json.loads((run_dir / ".trial").read_text(encoding="utf-8"))["released"])

    def test_nothing_else_is_given_back(self):
        yesterday = datetime.now(UTC).date() - timedelta(days=1)
        kept = {
            "yesterday's": lambda d: runs._write_daily_charge(d, yesterday),
            "cancelled, by its marker": lambda d: (d / "cancelled.marker").write_text("", encoding="utf-8"),
            "failed, by its status": lambda d: (d / "status.json").write_text(
                json.dumps({"done": True, "error": "ValueError: x"}), encoding="utf-8"),
            "finished, by its status": lambda d: (d / "status.json").write_text(
                json.dumps({"done": True}), encoding="utf-8"),
            "out of time, by its error log": lambda d: (d / "error.log").write_text(
                "Analysis timed out after 30 minutes.", encoding="utf-8"),
            "damaged status": lambda d: (d / "status.json").write_text("{not json", encoding="utf-8"),
            "damaged end": lambda d: (d / "terminal.json").write_text("{not json", encoding="utf-8"),
            "damaged charge": lambda d: (d / ".daily_charge").write_text("{not json", encoding="utf-8"),
            "damaged owner": lambda d: (d / ".owner").write_text("", encoding="utf-8"),
            "no worker's word": lambda d: (d / PRESENCE_FILENAME).unlink(),
        }
        for number, (name, damage) in enumerate(kept.items(), 1):
            with self.subTest(case=name):
                _, run_dir = self._going_run()
                damage(run_dir)
                before = (run_dir / ".daily_charge").read_text(encoding="utf-8")
                self._restarted()
                self.assertEqual(runs.refund_restarted_runs(), [])
                self.assertEqual(self._used(), number)
                self.assertEqual((run_dir / ".daily_charge").read_text(encoding="utf-8"), before)

    def test_a_recorded_end_or_no_charge_gives_nothing_back(self):
        for state in ("completed", "failed", "cancelled", "timeout"):
            _, run_dir = self._ended_run(state=state, error=None)
            with working_on(run_dir):
                pass
            run_dir.rename(self.root / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{self._number:032x}")
        self._going_run(charged=False)
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._used(), 4)

    def test_a_run_of_this_server_is_not_touched(self):
        run_id, _ = self._going_run()
        with patch.object(runs, "_SERVER_STARTED_AT", datetime.now(UTC) - timedelta(minutes=1)):
            self.assertEqual(runs.refund_restarted_runs(), [])
        runs._registry[run_id] = runs._Handle(run_id=run_id, topic="t", proc=_Exited(), owner=OWNER)
        self.assertEqual(runs.refund_restarted_runs(), [])

    def test_a_run_another_process_works_on_waits_for_it(self):
        """A server killed outright can leave its worker running."""
        run_id, run_dir = self._going_run(held=False)
        worker = subprocess.Popen(
            [sys.executable, "-c",
             "import sys; from pathlib import Path; from academic_agent.run_presence import working_on\n"
             "with working_on(Path(sys.argv[1])):\n    print('working', flush=True); sys.stdin.read()",
             str(run_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(worker.stdout.readline().strip(), "working")
            self.assertFalse(worker_is_gone(run_dir))
            self._restarted()
            self.assertEqual(runs.refund_restarted_runs(), [])
        finally:
            worker.kill()
            worker.communicate(timeout=30)
        self.assertTrue(worker_is_gone(run_dir), "the lock goes with the process, however it ends")
        self.assertEqual(runs.refund_restarted_runs(), [run_id])

    def _worker_at_its_imports(self):
        """A charged run whose worker has started and not written anything yet."""
        run_id, run_dir = self._going_run(held=False)
        (run_dir / "status.json").unlink()
        worker = subprocess.Popen(
            [sys.executable, "-c", _WORKER_AT_ITS_IMPORTS, str(self.root), run_id, "a topic"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(worker.communicate)
        self.addCleanup(worker.kill)
        self.assertEqual(worker.stdout.readline().strip(), "importing")
        return run_id, run_dir, worker

    def test_a_worker_killed_during_its_imports_is_given_back(self):
        """The lock came only after them, so the first seconds stayed charged (#1834)."""
        run_id, run_dir, worker = self._worker_at_its_imports()
        self.assertTrue((run_dir / PRESENCE_FILENAME).exists())
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [], "it is still going")

        worker.kill()
        worker.wait(timeout=30)
        self.assertFalse((run_dir / "status.json").exists())
        self.assertEqual(runs.refund_restarted_runs(), [run_id])
        self.assertEqual(self._used(), 0)

    def test_a_worker_that_fails_during_its_imports_stays_charged(self):
        _, run_dir, worker = self._worker_at_its_imports()
        _, errors = worker.communicate("\n", timeout=30)
        self.assertEqual(worker.returncode, 1)
        self.assertIn("crewai is broken", errors)
        self.assertFalse((run_dir / PRESENCE_FILENAME).exists())
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._used(), 1)

    def test_only_a_stop_from_outside_leaves_the_workers_file(self):
        # SystemExit(0) is what CrewAI's telemetry, when it is on, makes of SIGTERM.
        for error, left in ((ValueError(), False), (SystemExit(1), False),
                            (SystemExit(0), True), (KeyboardInterrupt(), True)):
            with self.subTest(error=repr(error)):
                _, run_dir = self._going_run(held=False)
                with self.assertRaises(type(error)), working_on(run_dir):
                    raise error
                self.assertEqual(worker_is_gone(run_dir), left)

    def test_the_limit_holds_across_restarts_and_owners(self):
        given = []
        for _ in range(5):
            _, run_dir = self._going_run()
            self._restarted()
            runs.refund_restarted_runs()
            given.append(runs._read_daily_charge(run_dir))
        self.assertEqual(given, ["refunded"] * runs.RESTART_REFUNDS_PER_DAY + ["charged"] * 2)
        self.assertEqual(self._used(), 2)
        other_id, _ = self._going_run(owner=OTHER)
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [other_id])

    def test_a_stop_between_the_two_writes_leaves_it_charged(self):
        _, run_dir = self._going_run()
        self._restarted()
        with patch.object(runs, "_refund_daily_charge_locked", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                runs.refund_restarted_runs()
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._used(), 1)

    def test_what_cannot_be_written_keeps_the_charge(self):
        _, run_dir = self._going_run()
        self._restarted()
        with patch.object(runs, "_write_daily_ledger_locked", side_effect=runs.PaidLedgerUnavailable("disk")):
            self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(runs._read_daily_charge(run_dir), "charged")
        with patch.object(runs, "_write_daily_charge", side_effect=OSError("disk")):
            self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._used(), 1)
        (self.root / ".paid-operation-ledger.json").write_text("{not json", encoding="utf-8")
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [])

    def test_the_server_does_it_before_its_first_answer(self):
        run_id, _ = self._going_run()
        self._restarted()

        async def start():
            async with main._lifespan(main.app):
                return runs.get_state(run_id)["daily_charge"]

        self.assertEqual(asyncio.run(start()), "refunded")


class ChargeMarkerReasonTests(unittest.TestCase):

    def test_the_marker_says_why_a_charge_was_given_back(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            runs._write_daily_charge(run_dir, date(2026, 11, 11), refunded=True, refund_reason="launch_failed")
            self.assertEqual(runs._read_daily_charge(run_dir), "refunded")
            self.assertEqual(runs._read_refund_reason(run_dir), "launch_failed")

    def test_a_marker_from_before_reasons_has_none(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / ".daily_charge").write_text(json.dumps(
                {"schema_version": 1, "charged": True, "charged_on": "2026-10-23", "refunded": True}), encoding="utf-8")
            self.assertEqual(runs._read_daily_charge(run_dir), "refunded")
            self.assertIsNone(runs._read_refund_reason(run_dir))

    def test_only_a_known_reason_on_a_refunded_charge_is_reported(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            for record in (
                {"schema_version": 1, "charged": True, "charged_on": "2026-10-23", "refunded": False,
                 "refund_reason": "provider_unreachable"},
                {"schema_version": 1, "charged": True, "charged_on": "2026-10-23", "refunded": True,
                 "refund_reason": "<script>"},
            ):
                (run_dir / ".daily_charge").write_text(json.dumps(record), encoding="utf-8")
                self.assertIsNone(runs._read_refund_reason(run_dir))
            (run_dir / ".daily_charge").write_text("{not json", encoding="utf-8")
            self.assertIsNone(runs._read_refund_reason(run_dir))


class FailureWordingTests(unittest.TestCase):
    """A request the transport cut was told to "retry with a narrower topic"."""

    def test_a_cut_provider_request_is_unreachable_not_the_time_limit(self):
        for raw in ("Request timed out.", "APITimeoutError: Request timed out.",
                    "openai.APIConnectionError: Connection error.",
                    "writer has 5.0s remaining; a bounded provider attempt requires 64.2s "
                    "(caused by APITimeoutError: Request timed out.)"):
            with self.subTest(raw=raw):
                code, message = runs._public_failure(raw)
                self.assertEqual(code, "provider_unreachable")
                self.assertNotIn("narrower topic", message)

    def test_the_runs_own_time_limit_keeps_its_code(self):
        for raw in ("the run timed out before the report was written", "deadline exceeded while waiting for sources",
                    "hard timeout after 1800 seconds"):
            with self.subTest(raw=raw):
                self.assertEqual(runs._public_failure(raw)[0], "timeout")

    def test_a_retrieval_timeout_is_not_called_an_unreachable_provider(self):
        """A search service that timed out is a different failure with its own
        wording; only what the model SDK raises is read as this one."""
        raw = "SourceCollectionError: retrieval produced 2 validated sources (Tavily: Read timed out.)"
        self.assertNotEqual(runs._public_failure(raw)[0], "provider_unreachable")


class WorkerErrorTextTests(unittest.TestCase):
    """The budget's refusal used to hide the transport failure that led to it."""

    def test_the_cause_is_kept_beside_the_error(self):
        try:
            try:
                raise ConnectionError("Connection error.")
            except ConnectionError as cause:
                raise TimeoutError("writer has 5.0s remaining; a bounded provider attempt requires 64.2s") from cause
        except TimeoutError as exc:
            text = pipeline_worker._error_text(exc)
        self.assertEqual(text, "writer has 5.0s remaining; a bounded provider attempt requires 64.2s "
                               "(caused by ConnectionError: Connection error.)")
        self.assertEqual(runs._public_failure(text)[0], "provider_unreachable")

    def test_an_error_without_a_cause_is_its_own_text(self):
        self.assertEqual(pipeline_worker._error_text(ValueError("bad input")), "bad input")

    def test_the_text_stays_bounded(self):
        try:
            try:
                raise ConnectionError("c" * 900)
            except ConnectionError as cause:
                raise RuntimeError("e" * 900) from cause
        except RuntimeError as exc:
            self.assertEqual(len(pipeline_worker._error_text(exc)), 400)


if __name__ == "__main__":
    unittest.main()
