"""What one account may do at once, and in a day.

An account pays for its own tokens, so the deployment's budget never applied
to it, and nothing else did either: one account could hold every concurrent
slot, and a script behind one could run all day. Two caps of the account's
own now apply, counted the way the code caps are counted. These tests drive
them over HTTP with a worker that never exits until told to.
"""
from __future__ import annotations

import json
import os
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from academic_agent.checkpoint_runtime import retrieval_identity
from academic_agent.checkpoints import CheckpointStore
from academic_agent.run_presence import working_on
from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
from api import access, account_tokens, accounts, runs
from api.main import app

PASSWORD = "a sufficiently long password"
BYOK = {"llm_provider": "deepseek", "llm_api_key": "k", "llm_model": "deepseek-chat", "tavily_api_key": "t"}
_ROOT = Path(__file__).resolve().parents[1]


class _Worker:
    """A subprocess that runs until the test ends it."""

    exited: set[int] = set()
    created = 0

    def __init__(self, *args, **kwargs):
        _Worker.created += 1
        self.number = _Worker.created

    def poll(self):
        return 0 if self.number in _Worker.exited else None

    def terminate(self):
        _Worker.exited.add(self.number)

    def kill(self):
        _Worker.exited.add(self.number)

    def wait(self, timeout=None):
        return 0


class _Limits(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)
        self._env = patch.dict("os.environ", {"ACCOUNTS_DB": str(root / "accounts.sqlite3")})
        self._env.start()
        for name in ("ACCOUNTS_SIGNUP", "ACCOUNTS_ADMIN_EMAILS"):
            os.environ.pop(name, None)
        runs._registry.clear()
        _Worker.exited, _Worker.created = set(), 0
        self._patches = [
            patch.object(runs, "DEFAULT_OUTPUT_ROOT", root / "outputs"),
            patch.object(runs, "MAX_CONCURRENT", 5), patch.object(runs, "BYOK_MAX_CONCURRENT", None),
            patch.object(runs, "DAILY_CAP", 0), patch.object(runs, "_daily_counts", {}), patch.object(runs, "_daily_date", None),
            patch.object(runs, "_inline_paid_operations", {}), patch.object(runs, "_inline_owners", {}),
            patch.object(runs, "_stop_claims", {}),
            patch.object(runs, "ACCOUNT_MAX_CONCURRENT", 1), patch.object(runs, "ACCOUNT_DAILY_CAP", 3),
            patch.object(access, "ACCESS_CODE", None), patch.object(access, "ACCESS_CODES", None),
            patch("api.runs.subprocess.Popen", _Worker),
        ]
        for item in self._patches:
            item.start()
        (root / "outputs").mkdir()
        self.client = TestClient(app)
        self.tokens = {}
        for email in ("alice@example.com", "bob@example.com"):
            response = self.client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
            self.assertEqual(response.status_code, 201, response.text)
            self.tokens[email] = response.json()["token"]

    def tearDown(self):
        self.client.close()
        for handle in list(runs._registry.values()):
            if handle.log_file is not None:
                handle.log_file.close()
        runs._registry.clear()
        for item in reversed(self._patches):
            item.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _as(self, email):
        return {"Authorization": f"Bearer {self.tokens[email]}"}

    def _start(self, email="alice@example.com", **extra):
        return self.client.post("/api/runs", json={"topic": "a valid research topic", **BYOK}, headers=self._as(email), **extra)

    def _quota(self, email="alice@example.com"):
        return self.client.get("/api/quota", headers=self._as(email)).json()

    @staticmethod
    def _finish_every_worker():
        _Worker.exited.update(range(1, _Worker.created + 1))


class OneAtATimeTests(_Limits):
    def test_an_account_may_have_one_assessment_going_and_another_account_is_not_affected(self):
        first = self._start()
        self.assertEqual(first.status_code, 202, first.text)
        second = self._start()
        self.assertEqual((second.status_code, second.headers["X-Error-Code"]), (429, "account_busy"))
        self.assertIn("1 at a time", second.json()["detail"])
        self.assertIn("Wait for it to finish, or cancel it", second.json()["detail"])
        # The global capacity was not the reason: another account starts at once.
        self.assertEqual(self._start("bob@example.com").status_code, 202)
        # Once the first run ends, the account may start again.
        self._finish_every_worker()
        self.assertEqual(self._start().status_code, 202)

    def test_cancelling_the_running_assessment_frees_the_account(self):
        run_id = self._start().json()["run_id"]
        self.assertEqual(self._start().status_code, 429)
        cancelled = self.client.delete(f"/api/runs/{run_id}?intent=cancel", headers=self._as("alice@example.com"))
        self.assertIn(cancelled.status_code, (200, 202, 204), cancelled.text)
        self.assertEqual(self._start().status_code, 202)

    def test_a_pdf_extraction_counts_as_the_accounts_one_operation(self):
        alice = runs.accounts.owner_tag(1)
        with runs.reserve_inline_paid_operation(owner=alice, byok=True):
            refused = self._start()
            self.assertEqual((refused.status_code, refused.headers["X-Error-Code"]), (429, "account_busy"))
            # Bob's extraction is Bob's.
            self.assertEqual(self._start("bob@example.com").status_code, 202)
        self.assertEqual(self._start().status_code, 202)
        self.assertEqual(self._quota()["used"], 2, "the extraction and the run each used one")

    def test_the_cap_is_a_setting_and_zero_turns_it_off(self):
        with patch.object(runs, "ACCOUNT_MAX_CONCURRENT", 2):
            self.assertEqual(self._start().status_code, 202)
            self.assertEqual(self._start().status_code, 202)
            self.assertEqual(self._start().status_code, 429)
        self._finish_every_worker()
        with patch.object(runs, "ACCOUNT_MAX_CONCURRENT", 0), patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            for _ in range(4):
                self.assertEqual(self._start().status_code, 202)
            # The host's own cap still stands.
            fifth = self._start()
            self.assertEqual((fifth.status_code, fifth.headers["X-Error-Code"]), (429, "concurrency_limit"))

    def test_an_admin_account_is_not_exempt(self):
        with patch.dict("os.environ", {"ACCOUNTS_ADMIN_EMAILS": "alice@example.com"}):
            self.assertEqual(self._start().status_code, 202)
            self.assertEqual(self._start().headers.get("X-Error-Code"), "account_busy")

    def test_a_visitor_on_their_own_keys_without_an_account_is_not_an_account(self):
        # Where a deployment admits them (no codes, no accounts), there is no
        # identity to count against: only the host's BYOK share applies.
        held = []
        try:
            for _ in range(4):
                reservation = runs.reserve_inline_paid_operation(owner=None, byok=True)
                reservation.__enter__()
                held.append(reservation)
            with self.assertRaises(runs.ConcurrencyLimitReached) as refused:
                with runs.reserve_inline_paid_operation(owner=None, byok=True):
                    pass
            self.assertNotIsInstance(refused.exception, runs.AccountBusy)
        finally:
            for reservation in held:
                reservation.__exit__(None, None, None)
        self.assertIsNone(runs.daily_quota(None))
        self.assertEqual(runs.daily_cap_for(None), 0)


class PerDayTests(_Limits):
    def test_an_account_has_its_own_allowance_shown_before_and_counted_after(self):
        self.assertEqual({k: self._quota()[k] for k in ("limit", "used", "remaining")}, {"limit": 3, "used": 0, "remaining": 3})
        for used in (1, 2, 3):
            self.assertEqual(self._start().status_code, 202)
            self._finish_every_worker()
            self.assertEqual((self._quota()["used"], self._quota()["remaining"]), (used, 3 - used))
        refused = self._start()
        self.assertEqual((refused.status_code, refused.headers["X-Error-Code"]), (429, "account_daily_quota_exceeded"))
        self.assertIn("resets at 00:00 UTC", refused.json()["detail"])
        # Bob's day is Bob's.
        self.assertEqual(self._quota("bob@example.com")["used"], 0)
        self.assertEqual(self._start("bob@example.com").status_code, 202)

    def test_the_count_survives_a_restart_because_it_is_in_the_ledger(self):
        self.assertEqual(self._start().status_code, 202)
        ledger = json.loads((runs.DEFAULT_OUTPUT_ROOT / ".paid-operation-ledger.json").read_text(encoding="utf-8"))
        self.assertIn(runs.accounts.owner_tag(1), json.dumps(ledger))
        # A new process reads the file, not its memory.
        with patch.object(runs, "_daily_counts", {}), patch.object(runs, "_daily_date", None):
            self.assertEqual(self._quota()["used"], 1)

    def test_a_launch_that_fails_before_the_worker_exists_is_refunded(self):
        with patch("api.runs.subprocess.Popen", side_effect=OSError("no interpreter")):
            failed = self._start()
        self.assertGreaterEqual(failed.status_code, 500)
        self.assertEqual(self._quota()["used"], 0)
        self.assertEqual(self._start().status_code, 202, "and the account is not left busy")

    def test_the_operator_budget_and_the_account_allowance_are_separate_numbers(self):
        with patch.object(runs, "DAILY_CAP", 7), patch.object(access, "ACCESS_CODE", "code-1"):
            by_code = self.client.get("/api/quota", headers={"X-Access-Code": "code-1"}).json()
            self.assertEqual(by_code["limit"], 7)
            self.assertEqual(self._quota()["limit"], 3)
            # Neither cap is told about the other's operations.
            self.assertEqual(self._start().status_code, 202)
            self.assertEqual(self.client.get("/api/quota", headers={"X-Access-Code": "code-1"}).json()["used"], 0)
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            self.assertIsNone(self._quota())


class TokenLimitTests(_Limits):
    """An access token may have a daily limit of its own (#1815).

    Its runs count for it and for the account, in one write of one ledger.
    """

    def setUp(self):
        super().setUp()
        os.environ["ACCOUNT_TOKENS"] = "1"  # undone with the rest of the environment in tearDown
        for item in (patch.object(runs, "_unreachable_refunds", {}), patch.object(runs, "_unreachable_refund_date", None)):
            item.start()
            self.addCleanup(item.stop)
        self.alice = accounts.session_user(self.tokens["alice@example.com"])
        self.number = self._token("script", daily_limit=2)
        self._token("other")

    def _token(self, name, **extra):
        """Make a token `_as` can send, and return its number."""
        self.tokens[name], record = account_tokens.create(self.alice, name=name, permission="run", **extra)
        return record.id

    def _run(self, name="script"):
        """Start a run, let its worker end, and return its id."""
        response = self._start(name)
        self.assertEqual(response.status_code, 202, response.text)
        self._finish_every_worker()
        return response.json()["run_id"]

    def _resume(self, run_id, name):
        return self.client.post(f"/api/runs/{run_id}/resume", json=BYOK, headers=self._as(name))

    def _failed_run(self, name="script", *, error="ValueError: unexpected"):
        """A run with a saved first step whose worker recorded a failure; not read yet."""
        response = self._start(name)
        self.assertEqual(response.status_code, 202, response.text)
        run_id = response.json()["run_id"]
        run_dir = runs.DEFAULT_OUTPUT_ROOT / run_id
        spec = runs.RunSpec.load(run_dir)
        CheckpointStore(run_dir).commit(retrieval_identity(spec, revision="offline", as_of_date=date(2026, 12, 31)),
                                        json.dumps({"topic": spec.topic}), output_format="json")
        (run_dir / "status.json").write_text(json.dumps({"stage": "Error", "done": True, "error": error}), encoding="utf-8")
        now = datetime.now(UTC)
        commit_terminal_record(run_dir, TerminalRecord(
            state="failed", reason_code="worker_exception", termination_method="worker_exit",
            started_at=now - timedelta(seconds=400), ended_at=now, elapsed_seconds=400, last_stage="Agent 4",
            timeout_seconds=1800, usage=None, usage_accounting=UsageAccounting(
                state="lower_bound", snapshot_at=now, through_stage="Agent 4", run_complete=False,
                in_flight_request_may_have_spent=True)))
        self._finish_every_worker()
        return run_id

    def _ledger(self):
        """What the file says, not the memory of this process: (the account's count, the token's)."""
        counts = json.loads((runs.DEFAULT_OUTPUT_ROOT / ".paid-operation-ledger.json").read_text(encoding="utf-8"))["counts"]
        return counts.get(self.alice.owner, 0), counts.get(f"token:{self.number}", 0)

    def _restarted(self):
        """The same files under a new process, which remembers nothing else."""
        for handle in runs._registry.values():
            handle.log_file.close()
        runs._registry.clear()
        runs._daily_counts.clear()
        runs._daily_date = None
        started = patch.object(runs, "_SERVER_STARTED_AT", datetime.now(UTC) + timedelta(seconds=2))
        started.start()
        self.addCleanup(started.stop)

    def _assert_refused(self, response, code="token_daily_limit"):
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (429, code), response.text)

    def test_the_third_start_is_refused_and_the_account_and_its_other_token_go_on(self):
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 10):
            self._run()
            self._run()
            refused = self._start("script")
            self._assert_refused(refused)
            self.assertIn("may start 2 assessment(s) a day", refused.json()["detail"])
            self.assertIn("resets at 00:00 UTC", refused.json()["detail"])
            self.assertEqual(self._ledger(), (2, 2), "a refusal counts for neither")
            self._run("alice@example.com")
            self._run("other")
            self.assertEqual(self._ledger(), (4, 2))

    def test_a_resume_counts_for_the_token_that_asks_for_it(self):
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 10):
            stopped = self._failed_run("other")
            for _ in range(2):
                self.assertEqual(self._resume(stopped, "script").status_code, 202)
                self._finish_every_worker()
            self.assertEqual(self._ledger(), (3, 2))
            self._assert_refused(self._resume(stopped, "script"))
            self._assert_refused(self._start("script"))
            for name in ("alice@example.com", "other"):
                self.assertEqual(self._resume(stopped, name).status_code, 202)
                self._finish_every_worker()
            self.assertEqual(self._ledger(), (5, 2))

    def test_the_accounts_own_refusal_comes_first(self):
        for name in ("script", "script", "alice@example.com"):
            self._run(name)
        # Both are used up now, and waiting for the token's would not help.
        self._assert_refused(self._start("script"), "account_daily_quota_exceeded")
        self._assert_refused(self._start("other"), "account_daily_quota_exceeded")

    def test_a_refusal_is_given_again_from_its_receipt(self):
        self._run()
        self._run()
        key = {"Idempotency-Key": f"v1.{int(datetime.now(UTC).timestamp())}.{'ab' * 32}", **self._as("script")}
        body = {"topic": "a valid research topic", **BYOK}
        first = self.client.post("/api/runs", json=body, headers=key)
        self._assert_refused(first)
        self._assert_refused(self.client.post("/api/runs", json=body, headers=key))
        receipt = self.client.get("/api/receipts", headers=key)
        self.assertEqual(receipt.status_code, 200, receipt.text)
        self.assertEqual(receipt.json()["response"]["error_code"], "token_daily_limit")

    def test_a_run_that_could_not_be_launched_is_given_back_to_both(self):
        self._run()
        with patch("api.runs.subprocess.Popen", side_effect=OSError("no interpreter")):
            self.assertEqual(self._start("script").status_code, 500)
        self.assertEqual(self._ledger(), (1, 1))
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._ledger(), (1, 1))
        self._run()
        self._assert_refused(self._start("script"))

    def test_an_unreachable_provider_gives_the_run_back_to_both_once(self):
        for forgotten in (False, True):
            with self.subTest(forgotten=forgotten):
                run_id = self._failed_run(error="Connection error.")
                self.assertEqual(self._ledger(), (1, 1))
                if forgotten:
                    # The refund takes both counts and the token from the files, not from memory.
                    # The worker's handle stays: without one this refund is never made, for any run.
                    runs._daily_counts.clear()
                    runs._daily_date = None
                for _ in range(2):
                    state = self.client.get(f"/api/runs/{run_id}").json()
                    self.assertEqual((state["daily_charge"], state["daily_charge_reason"]), ("refunded", "provider_unreachable"))
                    self.assertEqual(self._ledger(), (0, 0))
        self._restarted()
        self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._ledger(), (0, 0))

    def test_a_run_a_restart_stopped_is_given_back_to_both_once(self):
        self._run()
        stopped = self._start("script").json()["run_id"]
        run_dir = runs.DEFAULT_OUTPUT_ROOT / stopped
        (run_dir / "status.json").write_text(json.dumps({"stage": "Agent 2", "done": False}), encoding="utf-8")
        with working_on(run_dir):
            pass
        self.assertEqual(self._ledger(), (2, 2))
        # A ledger that can't be written keeps both counts, and the note its token for the next start.
        self._restarted()
        with patch.object(runs, "_write_daily_ledger_locked", side_effect=runs.PaidLedgerUnavailable("disk")):
            self.assertEqual(runs.refund_restarted_runs(), [])
        self.assertEqual(self._ledger(), (2, 2))
        for given_back in ([stopped], [], []):
            self._restarted()
            self.assertEqual(runs.refund_restarted_runs(), given_back)
            self.assertEqual(self._ledger(), (1, 1))

    def test_a_restart_gives_back_where_accounts_have_no_allowance_too(self):
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            self.test_a_run_a_restart_stopped_is_given_back_to_both_once()

    def test_a_ledger_that_cannot_be_written_counts_neither(self):
        self._run()
        with patch("api.runs.os.replace", side_effect=OSError("disk full")):
            refused = self._start("script")
        self.assertEqual((refused.status_code, refused.headers["X-Error-Code"]), (503, "paid_accounting_unavailable"))
        self.assertEqual(self._ledger(), (1, 1))
        quota = self.client.get("/api/quota", headers=self._as("script")).json()
        self.assertEqual((quota["used"], quota["token"]["used"]), (1, 1))

    def test_the_limit_holds_where_accounts_have_no_allowance(self):
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            self._run()
            with patch("api.runs.subprocess.Popen", side_effect=OSError("no interpreter")):
                self.assertEqual(self._start("script").status_code, 500)
            unreachable = self._failed_run(error="Connection error.")
            self.assertEqual(self._quota("script")["token"], {"limit": 2, "used": 2, "remaining": 0})
            self.assertEqual(self.client.get(f"/api/runs/{unreachable}").json()["daily_charge"], "refunded")
            self._run()
            self._assert_refused(self._start("script"))
            for _ in range(4):
                self._run("alice@example.com")

    def test_the_quota_says_what_the_token_has_left(self):
        self._run()
        quota = self._quota("script")
        self.assertEqual({key: quota[key] for key in ("limit", "used", "remaining", "token")},
                         {"limit": 3, "used": 1, "remaining": 2, "token": {"limit": 2, "used": 1, "remaining": 1}})
        for name in ("alice@example.com", "other"):
            quota = self._quota(name)
            self.assertEqual((quota["used"], quota["token"]), (1, None), name)
        with patch.object(runs, "ACCOUNT_DAILY_CAP", 0):
            quota = self._quota("script")
            self.assertEqual({key: quota[key] for key in ("limit", "used", "remaining", "token")},
                             {"limit": None, "used": None, "remaining": None, "token": {"limit": 2, "used": 1, "remaining": 1}})
            self.assertIsNone(self._quota("other"))


class ThePageTests(unittest.TestCase):
    def test_the_sign_in_answer_carries_the_flag_and_the_page_asks_for_the_allowance(self):
        app_js = (_ROOT / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("quotaEnabled = authConfig?.daily_quota === true;", app_js)
        self.assertIn("if (!quotaEnabled || (byokMode && !accountMode)) {", app_js)
        for code in ("account_busy", "account_daily_quota_exceeded"):
            self.assertIn(f"{code}: \"msg_", app_js)
        strings = (_ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        for key in ("msg_account_busy", "msg_account_daily_quota"):
            self.assertEqual(strings.count(f"    {key}: "), 2, key)


if __name__ == "__main__":
    unittest.main()
