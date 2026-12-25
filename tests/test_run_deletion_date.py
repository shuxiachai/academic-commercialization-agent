"""When a run is deleted, as the reads say it and as the cleanup does it.

A deployment can delete runs after RUN_RETENTION_DAYS, and until #1323 no
page of a run said when: of two runs, 88 and 91 days old under a limit of 90,
one was deleted and the other said nothing about its last two days. The time
is worked out once (runs.deletes_after), so these tests hold the date a reader
is given to what prune_expired_runs() then does.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import access, main, runs

RUN_ID = "20261203T233000Z-0123456789abcdef0123456789abcdef"
STARTED = datetime(2026, 12, 3, 23, 30, tzinfo=UTC)
DELETES_AFTER = STARTED + timedelta(days=90)    # 2027-03-03T23:30Z
OWNER = "owner-tag-nobody-else-may-read"


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(runs, "RUN_RETENTION_DAYS", 90)
    for name in ("ACCESS_CODE", "ACCESS_CODES", "ADMIN_CODE"):
        monkeypatch.setattr(access, name, None)
    directory = tmp_path / RUN_ID
    directory.mkdir()
    (directory / "status.json").write_text(json.dumps({"done": True, "stage": "Done", "topic": "t"}), encoding="utf-8")
    (directory / "commercialization_report.md").write_text("# Report", encoding="utf-8")
    (directory / ".owner").write_text(OWNER, encoding="utf-8")
    return directory


def at(monkeypatch, moment: datetime) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(runs, "datetime", Clock)


def reads() -> dict[str, dict]:
    client = TestClient(main.app)
    said = {"status": client.get(f"/api/runs/{RUN_ID}"), "progress": client.get(f"/api/runs/{RUN_ID}/progress"),
            "list": client.get("/api/runs")}
    assert {name: response.status_code for name, response in said.items()} == dict.fromkeys(said, 200)
    bodies = {name: response.json() for name, response in said.items()}
    bodies["list"] = next(run for run in bodies["list"]["runs"] if run["run_id"] == RUN_ID)
    return bodies


@pytest.mark.parametrize(("moment", "deleted"), [
    (DELETES_AFTER - timedelta(days=1), False),
    (DELETES_AFTER, False),
    (DELETES_AFTER + timedelta(seconds=1), True),
    (DELETES_AFTER + timedelta(days=1), True),
])
def test_every_read_names_the_time_the_cleanup_keeps_to(run_dir, monkeypatch, moment, deleted):
    for name, body in reads().items():
        assert datetime.fromisoformat(body["deletes_after"]) == DELETES_AFTER, name
    at(monkeypatch, moment)
    assert runs.prune_expired_runs() == ([RUN_ID] if deleted else [])
    assert run_dir.exists() is not deleted


def test_the_date_follows_the_operators_number(run_dir, monkeypatch):
    monkeypatch.setattr(runs, "RUN_RETENTION_DAYS", 30)
    for name, body in reads().items():
        assert datetime.fromisoformat(body["deletes_after"]) == STARTED + timedelta(days=30), name


@pytest.mark.parametrize("days", [0, -1, 10_000_000])
def test_where_nothing_is_deleted_the_reads_name_no_time(run_dir, monkeypatch, days):
    """The last is a limit past the last year a date can hold; it must not fail the reads or the cleanup."""
    monkeypatch.setattr(runs, "RUN_RETENTION_DAYS", days)
    assert {name: body["deletes_after"] for name, body in reads().items()} == {
        "status": None, "progress": None, "list": None}
    at(monkeypatch, datetime(2099, 1, 1, tzinfo=UTC))
    assert runs.prune_expired_runs() == []


def test_a_reader_of_the_link_is_told_the_date_and_nothing_about_the_owner(run_dir, monkeypatch):
    monkeypatch.setattr(access, "ACCESS_CODES", "someone-elses-code")
    client = TestClient(main.app)
    for path in ("", "/progress"):
        response = client.get(f"/api/runs/{RUN_ID}{path}")
        assert response.status_code == 200, response.text
        assert datetime.fromisoformat(response.json()["deletes_after"]) == DELETES_AFTER
        assert response.json()["viewer_can_modify"] is False
        assert OWNER not in response.text


@pytest.mark.parametrize(("zone", "english", "chinese"), [
    ("UTC", "3 March 2027", "2027 年 3 月 3 日"),
    ("Asia/Shanghai", "4 March 2027", "2027 年 3 月 4 日"),      # 07:30 there
    ("America/New_York", "3 March 2027", "2027 年 3 月 3 日"),
    ("Pacific/Kiritimati", "4 March 2027", "2027 年 3 月 4 日"),
])
def test_the_day_is_the_readers_own_and_the_notice_begins_fourteen_days_before(zone, english, chinese):
    node = shutil.which("node")
    assert node, "Node is required for the deletion date contract"
    script = Path(__file__).with_name("js") / "run_deletion_contract.mjs"
    result = subprocess.run([node, str(script), english, chinese], capture_output=True, text=True, encoding="utf-8",
                            timeout=30, env={**os.environ, "TZ": zone})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout
