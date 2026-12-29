"""An account's number is never given to a second account.

Assessments, uploads, paid receipts and the day's count are all kept under
`user:<number>`. Whoever holds a number therefore holds what is recorded
under it, so a number that has been used must stay used after the account
database is replaced by an older one, whatever became of the newer one.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from academic_agent import report_feedback
from api import account_backup, account_numbers, accounts, papers, receipts, runs
from api.main import app

PASSWORD = "a long enough password"
RUN = "20261105T080000Z-" + "a" * 32


def _register(name: str) -> accounts.User:
    return accounts.register(f"{name}@example.com", PASSWORD)


def _run_of(owner: str, run_id: str = RUN) -> Path:
    directory = runs.DEFAULT_OUTPUT_ROOT / run_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".owner").write_text(owner, encoding="utf-8")
    (directory / "status.json").write_text(json.dumps({"state": "succeeded", "topic": "t"}), encoding="utf-8")
    return directory


def _sequence(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'users'").fetchone()[0]


@pytest.fixture
def volume(tmp_path, monkeypatch):
    """Two accounts, then a backup of them. Returns (live, backup)."""
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    live = outputs / "accounts.sqlite3"
    for name in ("ACCOUNTS_SIGNUP", "ACCOUNTS_ADMIN_EMAILS", "ACCOUNTS_BACKUP_HOURS",
                 "ACCOUNTS_BACKUP_KEEP", "ACCOUNTS_BACKUP_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ACCOUNTS_DB", str(live))
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", outputs)
    monkeypatch.setattr(papers, "PAPERS_ROOT", outputs / "_papers")
    assert [_register("one").id, _register("two").id] == [1, 2]
    backup = tmp_path / "offsite.sqlite3"
    account_backup.backup(backup)
    return live, backup


def _damage(path: Path) -> None:
    path.write_bytes(b"\x00" * 64 + b"\xff" * (path.stat().st_size - 64))


# ── The reported case, through the interface ───────────────────────────────

def test_an_account_made_after_a_restore_does_not_see_an_earlier_accounts_assessment(volume):
    _, backup = volume
    earlier = _register("three")
    _run_of(earlier.owner)
    account_backup.restore(backup)
    later = _register("four")
    token, _ = accounts.login(later.email, PASSWORD)
    # No lifespan: the restore alone must be enough, without the check at start.
    listed = TestClient(app).get("/api/runs", headers={"Authorization": f"Bearer {token}"})
    assert listed.status_code == 200, listed.text
    assert listed.json()["runs"] == []
    assert later.id > earlier.id


# ── Restore ────────────────────────────────────────────────────────────────

def test_a_number_used_and_deleted_since_the_backup_stays_used(volume):
    _, backup = volume
    gone = _register("three")
    accounts.delete_account(gone, PASSWORD)
    account_backup.restore(backup)
    assert _register("four").id == gone.id + 1


def test_undoing_a_restore_keeps_the_numbers_given_out_in_between(volume):
    live, backup = volume
    _register("three")
    aside = account_backup.restore(backup).set_aside
    between = _register("four")
    account_backup.restore(aside)
    assert between.id == 4
    assert _register("five").id == 5
    assert _sequence(live) == 5


def test_a_file_set_aside_by_an_earlier_restore_still_counts(volume):
    live, backup = volume
    for name in ("three", "four", "five"):
        _register(name)
    shutil.copy2(live, live.with_name(live.name + ".before-restore-20261101T000000Z"))
    shutil.copy2(backup, live)   # as an earlier version of the command left it
    account_backup.restore(backup)
    assert _register("six").id == 6


def test_a_newer_scheduled_backup_counts_when_the_live_file_is_gone(volume):
    live, backup = volume
    _register("three")
    assert account_backup.run_schedule() == 1
    live.unlink()
    account_backup.restore(backup)
    assert _register("four").id == 4


def _owned_run(owner):
    _run_of(owner)


def _owned_upload(owner):
    papers.save_upload(b"%PDF-1.7\n", owner=owner)


def _owned_receipt(owner):
    import time
    receipts.claim(runs.DEFAULT_OUTPUT_ROOT, f"v1.{int(time.time())}.{'0' * 64}", owner, "run", {})


def _counted_today(owner):
    with patch.dict(runs._daily_counts, {owner: 1}, clear=True):
        runs._write_daily_ledger_locked(runs.datetime.now(runs.UTC).date())


def _answered_feedback(owner):
    report_feedback.record(_run_of("user:1"), owner, "yes", None)


@pytest.mark.parametrize("record", [_owned_run, _owned_upload, _owned_receipt, _counted_today, _answered_feedback])
@pytest.mark.parametrize("lose", [_damage, Path.unlink])
def test_every_kind_of_record_counts_when_the_replaced_file_cannot_be_read(volume, record, lose):
    live, backup = volume
    record("user:41")
    lose(live)
    done = account_backup.restore(backup)
    assert done.highest_number == 41
    assert _register("later").id == 42


def test_a_replaced_file_that_cannot_be_read_is_said_and_so_is_finding_nothing_else(volume, capsys):
    live, backup = volume
    _damage(live)
    assert account_backup.main(["restore", str(backup), "--replace-live"]) == 0
    out = capsys.readouterr().out
    assert "could not be read" in out and str(live) in out
    assert "Nothing else names a number above the backup's own" in out
    assert "numbered from 3" in out


def test_a_readable_restore_says_the_next_number_and_warns_of_nothing(volume, capsys):
    _, backup = volume
    _register("three")
    assert account_backup.main(["restore", str(backup), "--replace-live"]) == 0
    out = capsys.readouterr().out
    assert "numbered from 4" in out and "could not be read" not in out


def test_an_owner_marker_that_cannot_be_read_is_said(volume):
    _, backup = volume
    (_run_of("user:9") / ".owner").write_bytes(b"\xff\xfe")
    (_run_of("user:9", RUN[:-1] + "b") / ".owner").write_text("", encoding="utf-8")
    assert len(account_backup.restore(backup).unread) == 2


def test_an_owner_that_is_not_an_account_is_not_a_number(volume):
    _, backup = volume
    for index, owner in enumerate(("0123456789abcdef", "user:", "user:-7", "user:x9", "user:" + "9" * 30)):
        _run_of(owner, f"{RUN[:-1]}{index}")
    assert account_backup.restore(backup).highest_number == 2


def test_the_restored_file_is_complete_when_it_goes_live(volume):
    """The service keeps running, so the live file must never hold the old start point or old sessions."""
    live, backup = volume
    accounts.login("one@example.com", PASSWORD)
    backup = backup.with_name("with-session.sqlite3")
    account_backup.backup(backup)
    _register("three")
    real, seen = account_backup._copy, []

    def copy(source, destination):
        real(source, destination)
        if destination == live:
            with closing(sqlite3.connect(live)) as db:
                seen.append(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            seen.append(_sequence(live))

    with patch.object(account_backup, "_copy", copy):
        done = account_backup.restore(backup)
    assert seen == [0, 3]
    assert done.sessions_ended == 1
    assert sorted(p.name for p in live.parent.iterdir() if "restoring" in p.name) == []


# ── At start ───────────────────────────────────────────────────────────────

def test_a_file_put_back_by_hand_is_corrected_when_the_service_starts(volume):
    live, backup = volume
    _run_of(_register("three").owner)
    shutil.copy2(backup, live)
    with TestClient(app):
        assert _register("four").id == 4


def test_a_file_removed_by_hand_does_not_start_again_from_one(volume):
    live, _ = volume
    _run_of("user:2")
    live.unlink()
    account_numbers.settle()
    assert _register("later").id == 3


def test_starting_again_changes_nothing(volume):
    live, _ = volume
    _run_of("user:7")
    account_numbers.settle()
    before = live.read_bytes()
    account_numbers.settle()
    assert live.read_bytes() == before
    assert _sequence(live) == 7


def test_the_start_point_is_never_lowered(volume):
    live, _ = volume
    with closing(accounts.sqlite3.connect(live)) as db, db:
        accounts.keep_numbers_above(db, 50)
        accounts.keep_numbers_above(db, 3)
    account_numbers.settle()
    assert _sequence(live) == 50


def test_nothing_is_created_where_there_is_nothing_to_settle(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(papers, "PAPERS_ROOT", tmp_path / "_papers")
    monkeypatch.setenv("ACCOUNTS_DB", str(tmp_path / "accounts.sqlite3"))
    account_numbers.settle()
    monkeypatch.delenv("ACCOUNTS_DB")
    account_numbers.settle()
    assert list(tmp_path.iterdir()) == []


def test_a_damaged_file_does_not_stop_the_service_from_starting(volume, caplog):
    live, _ = volume
    _run_of("user:2")
    _damage(live)
    with TestClient(app) as client:
        assert client.get("/health").status_code in (200, 503)
    assert "account numbers could not be checked" in caplog.text
