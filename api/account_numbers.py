"""An account's number, once used, is never given to another account.

Assessments, uploads, paid receipts, the day's count and feedback are kept
under `user:<number>`, the row id in the account database. SQLite counts
those ids up and does not reuse one after an account is deleted, but it keeps
the count inside the database file. Replace that file with an older one, or
lose it, and the count goes back: the next account would get a number that
already has records under it.

So the count is raised to the highest number anything on the volume still
names: the account database, the files earlier restores set aside, the
scheduled backups, and every record kept under an owner. A restore does this
before the restored file goes live (api/account_backup.py). The service does
it once at start as well, for a file restored before this existed, copied
into place by hand, or removed.

Once at start is enough, and not at each registration: while a file stays in
place SQLite's own count holds, and a restore through the command brings its
own correction. A file copied into place by hand under a running service is
the one case that waits for the next start. The check costs one small read for each run and upload directory,
and writes only when the count is too low, so a second start changes nothing.

A number that nothing names any more can be given out again if the database
that held it cannot be read. There is then nothing recorded under it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from academic_agent import report_feedback
from api import account_backup, accounts, papers, runs

_LOGGER = logging.getLogger(__name__)
# Nine digits at most. A longer one is damage, not an account.
_TAG = re.compile(re.escape(accounts.owner_tag(0)[:-1]) + r"([0-9]{1,9})")
_HIGHEST = 10 ** 9 - 1


@dataclass(frozen=True)
class Used:
    """The highest number found, and what could not be read while looking."""

    highest: int
    unread: tuple[Path, ...] = ()

    def __or__(self, other: "Used") -> "Used":
        return Used(max(self.highest, other.highest), tuple(dict.fromkeys(self.unread + other.unread)))


def _number(owner: object) -> int:
    match = _TAG.fullmatch(owner) if isinstance(owner, str) else None
    return int(match[1]) if match else 0


def _rows(path: Path, *queries: str) -> tuple[list[object], bool]:
    """First column of each query, read-only, and whether all of it could be read."""
    found: list[object] = []
    whole = True
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            for query in queries:
                try:
                    found += [row[0] for row in db.execute(query)]
                except sqlite3.Error:
                    whole = False
    except (sqlite3.Error, OSError):
        whole = False
    return found, whole


def in_database(path: Path) -> Used:
    """What one account database has given out. A damaged one still tells what it can."""
    if not path.exists():
        return Used(0)
    found, whole = _rows(path, "SELECT MAX(id) FROM users", "SELECT seq FROM sqlite_sequence WHERE name = 'users'")
    # Damage need not raise: a page can read as a smaller number than it held.
    verdict, checked = _rows(path, "PRAGMA quick_check")
    numbers = [value for value in found if isinstance(value, int) and 0 < value <= _HIGHEST]
    return Used(max(numbers, default=0), () if whole and checked and verdict == ["ok"] else (path,))


def _directories(root: Path) -> Iterator[Path]:
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    yield Path(entry.path)
    except FileNotFoundError:
        return


def _marker(path: Path) -> Used:
    try:
        owner = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return Used(0)
    except (OSError, ValueError):
        return Used(0, (path,))
    return Used(_number(owner)) if owner else Used(0, (path,))


def _keys(path: Path, field: str) -> Used:
    """Owners used as the keys of one object inside a JSON file."""
    try:
        owners = json.loads(path.read_text(encoding="utf-8"))[field]
        return Used(max(map(_number, owners), default=0))
    except FileNotFoundError:
        return Used(0)
    except (OSError, ValueError, KeyError, TypeError):
        return Used(0, (path,))


def in_records() -> Used:
    """What the outputs name: runs, uploads, feedback, paid receipts and the day's count.

    The saved-source ledgers are not read. They accept only an access code's
    id as an owner, so no account number can be in them.
    """
    used = Used(0)
    for root in (runs.DEFAULT_OUTPUT_ROOT, papers.PAPERS_ROOT):
        try:
            for directory in _directories(root):
                used |= _marker(directory / runs._OWNER_FILE)
                used |= _keys(directory / report_feedback.FILE_NAME, "responses")
        except OSError:
            used |= Used(0, (root,))
    used |= _keys(runs.DEFAULT_OUTPUT_ROOT / runs._DAILY_LEDGER_FILENAME, "counts")
    paid = runs.DEFAULT_OUTPUT_ROOT / ".paid-receipts.sqlite3"
    if paid.exists():
        owners, whole = _rows(paid, "SELECT DISTINCT owner FROM receipts")
        used |= Used(max(map(_number, owners), default=0), () if whole else (paid,))
    return used


def everywhere(live: Path) -> Used:
    """Every place a number is still named. The live database is read last, nearest to its use."""
    used = in_records()
    for path in (*live.parent.glob(f"{live.name}.before-restore-*"), *account_backup.scheduled_backups(), live):
        used |= in_database(path)
    return used


def settle() -> None:
    """Raise the live database's count where it is too low. Run at start; safe to repeat."""
    live = accounts.database_path()
    if live is None:
        return
    used = everywhere(live)
    if used.unread:
        _LOGGER.warning("%d file(s) could not be read while checking which account numbers are used; the first is %s",
                        len(used.unread), used.unread[0].name)
    # With no database and no number used, the first registration creates it.
    if used.highest and accounts.reserve_numbers(used.highest):
        _LOGGER.warning("New accounts are now numbered from %d: the account database would have given out "
                        "numbers that are already used", used.highest + 1)


def settle_at_start() -> None:
    """As `settle`. A database that cannot be opened is reported and must not keep the service down."""
    try:
        settle()
    except (accounts.AccountError, sqlite3.Error, OSError):
        _LOGGER.exception("The account numbers could not be checked")
