"""One ZIP file with everything an account's stopped runs have to read.

GET /api/auth/export sends it while it is made: a run is read, compressed and
handed on before the next one is opened, so the server holds about one run at
a time however long the history is. Nothing is written to disk.

What goes in is the list below and nothing else. A run directory also holds
step logs, checkpoints, ownership and charge records, and may hold what a
later version puts there; files are therefore named one by one here, never
taken from a directory listing.

    index.json                     every run of the account, also those left out
    <date>-<topic>/report.md       the text the page's Markdown download gives
    <date>-<topic>/scores.json
    <date>-<topic>/sources.json    the validated sources

The index is written last, so it says what the file really holds: a run that
was deleted, or turned out damaged, while the file was being made is in it as
left out, and a run that has a report but no scores or sources says which are
missing. It carries no run ids, because a run's id is the permission to read
that run and this file may be passed on.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import unicodedata
import zipfile
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from academic_agent.report_display import without_writer_notes
from api import runs

_LOGGER = logging.getLogger(__name__)

INDEX_NAME = "index.json"
#: The artifact's name in api/runs.py, and what it is called in the file.
FILES = (("report", "report.md"), ("scores", "scores.json"), ("sources", "sources.json"))

#: Downloads being made at once: one for each account, this many altogether.
MAX_EXPORTS = 3
#: After this long a download is broken off, so that a reader who has stopped
#: reading cannot keep one of those places. The page waits as long (api.js).
MAX_SECONDS = 15 * 60
#: No file on the list comes near this. One that does is damaged, and reading
#: it whole would undo the bound on memory.
MAX_FILE_BYTES = 16 * 1024 * 1024
#: A folder's topic part. 255 bytes is the usual limit for a name, and the
#: older Windows limit of 260 characters is for the whole path.
_MAX_TOPIC_CHARACTERS = 60
_MAX_TOPIC_BYTES = 180

#: Set in the request's scope when a download did not get to its end.
_BROKEN_KEY = "academic_agent.export_broken"

_lock = threading.Lock()
_exporting: set[str] = set()


class ExportRunning(Exception):
    """This account already has a download being made."""


class ExportsBusy(Exception):
    """Every place for a download is taken by other accounts."""


class SignedOut(Exception):
    """The session that asked has ended, or its account is gone."""


class BrokenOff(Exception):
    """A download that failed after its first byte; raised to cut the connection."""


class _LeftOut(Exception):
    """This run gets no folder; the reason goes in the index."""


@dataclass(frozen=True)
class Owned:
    """The runs of one account, oldest first, as they were when it asked."""

    run_ids: list[str]
    #: Runs on this server whose owner cannot be read. They may be anyone's,
    #: so they are counted and never named.
    owner_unreadable: int


def owned_runs(owner: str) -> Owned:
    """Which runs are `owner`'s. One unreadable marker does not hide the rest."""
    run_ids, unreadable = [], 0
    for directory in reversed(runs.run_directories()):
        try:
            if runs.owner_of(directory.name) == owner:
                run_ids.append(directory.name)
        except (OSError, UnicodeError):
            _LOGGER.warning("Left a run with an unreadable owner out of an account's download")
            unreadable += 1
    return Owned(run_ids, unreadable)


def saved_markdown(saved: bytes, language: str | None) -> bytes:
    """A saved report as its Markdown download gives it: every byte as saved,
    line endings and bytes that are not UTF-8 included, less the writer's
    notes some older reports were saved with above the title."""
    text = saved.decode("utf-8", "surrogateescape")
    return without_writer_notes(text, language).encode("utf-8", "surrogateescape")


def folder_name(date: str, topic: str, taken: set[str]) -> str:
    """A folder name from the date and the topic that every system accepts.

    Letters, digits and the marks that belong to them stay, in any script;
    whatever else is there becomes a hyphen, which removes separators, dots,
    control characters and everything Windows refuses. The date in front
    keeps a topic such as "CON" from being a device name. Names are compared
    without case, as Windows and macOS do, and a second one gets a number.
    """
    kept = "".join(
        c if c.isalnum() or unicodedata.category(c).startswith("M") else " "
        for c in unicodedata.normalize("NFC", topic)
    )
    short = "-".join(kept.split())[:_MAX_TOPIC_CHARACTERS]
    short = short.encode("utf-8")[:_MAX_TOPIC_BYTES].decode("utf-8", "ignore").strip("-")
    base = f"{date or 'undated'}-{short or 'assessment'}"
    name, number = base, 2
    while name.casefold() in taken:
        name, number = f"{base}-{number}", number + 1
    taken.add(name.casefold())
    return name


def _refuse_link(path: Path) -> None:
    """Nothing here makes links in a run. One that is there could lead out of
    it, to a file that is not this account's or nobody's to download."""
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"{path.name} is a link")


def _read(path: Path) -> bytes:
    _refuse_link(path)
    # Closed again at once: on Windows an open file would make deleting the
    # run fail, and the send that follows can take as long as the reader does.
    # O_NOFOLLOW, where there is one, refuses a link put there since the check.
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NOFOLLOW", 0))) as file:
        if os.fstat(file.fileno()).st_size > MAX_FILE_BYTES:
            raise ValueError(f"{path.name} is larger than any such file")
        return file.read()


def _run_files(run_id: str, state: dict) -> list[tuple[str, bytes]]:
    """The listed files a stopped run has, all read before any is sent."""
    files = []
    for artifact, name in FILES:
        path = runs.artifact_path(run_id, artifact)
        if path is None:
            continue
        data = _read(path)
        if artifact == "report":
            data = saved_markdown(data, state["output_language"])
            if not data.strip():
                raise ValueError("The saved report is empty")
        else:
            json.loads(data)
        files.append((name, data))
    return files


def _collect(run_id: str, owner: str, entry: dict) -> list[tuple[str, bytes]]:
    """Fill in the run's index entry and return its files, or raise _LeftOut."""
    try:
        directory = runs.run_dir_for(run_id)
        if directory.exists():
            _refuse_link(directory)
        state = runs.get_state(run_id)
        entry["state"] = state["state"]
        for field, key in (("topic", "topic"), ("language", "output_language")):
            if isinstance(state[key], str):
                entry[field] = state[key]
        if state["state"] == "running":
            raise _LeftOut("still_running")
        if state["state"] == "unknown":
            raise _LeftOut("damaged")
        files = _run_files(run_id, state)
        # Asked again after the reads: a deletion that began meanwhile may
        # have left only some of the files to read.
        if runs.owner_of(run_id) != owner:
            raise _LeftOut("deleted")
    except _LeftOut:
        raise
    except runs.RunNotFound:
        raise _LeftOut("deleted") from None
    except Exception:  # noqa: BLE001 - whatever is wrong with one run must not spoil the file
        _LOGGER.warning("Run %s could not be read for its account's download", run_id, exc_info=True)
        raise _LeftOut("damaged") from None
    if not any(name == "report.md" for name, _ in files):
        raise _LeftOut("damaged" if state["state"] == "completed" else "no_report")
    return files


class _Sink:
    """What zipfile writes to: it keeps only what has not been sent yet."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


def _add(archive: zipfile.ZipFile, name: str, data: bytes, when: datetime | None) -> None:
    info = zipfile.ZipInfo(name, when.timetuple()[:6] if when and when.year >= 1980 else (1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    archive.writestr(info, data)


def _started(run_id: str) -> datetime | None:
    try:
        return datetime.strptime(run_id.split("-")[0], "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None


def archive(owner: str, owned: Owned, now: datetime, signed_in: Callable[[], bool]) -> Iterator[bytes]:
    """The bytes of the ZIP file, a run at a time.

    `signed_in` is asked before each run and before the index. Once it says
    no, SignedOut stops the file there, without the end that makes it whole.
    """
    sink = _Sink()
    index: list[dict] = []
    taken: set[str] = set()
    with zipfile.ZipFile(sink, "w") as target:
        for run_id in owned.run_ids:
            if not signed_in():
                raise SignedOut
            when = _started(run_id)
            date = when.strftime("%Y-%m-%d") if when else ""
            entry = {"topic": "", "date": date, "language": "", "state": "unknown", "folder": None}
            index.append(entry)
            try:
                files = _collect(run_id, owner, entry)
            except _LeftOut as reason:
                entry["left_out"] = str(reason)
                continue
            entry["folder"] = folder_name(date, entry["topic"], taken)
            entry["files"] = [name for name, _ in files]
            missing = [name for _, name in FILES if name not in entry["files"]]
            if missing:
                entry["missing"] = missing
            for name, data in files:
                _add(target, f"{entry['folder']}/{name}", data, when)
            yield sink.take()
        if not signed_in():
            raise SignedOut
        content = {"made_at": now.isoformat(timespec="seconds"), "runs": index}
        if owned.owner_unreadable:
            content["runs_on_this_server_with_unreadable_owner"] = owned.owner_unreadable
        _add(target, INDEX_NAME, json.dumps(content, ensure_ascii=False, indent=2).encode("utf-8", "replace"), now)
    yield sink.take()


class ExportResponse(StreamingResponse):
    """The download, holding the account's place from here until it has ended.

    Raises ExportRunning or ExportsBusy instead when there is no place. The
    place is given back in __call__, which ends for every way a download can:
    sent, failed, broken off by the reader, or out of time.
    """

    def __init__(self, owner: str, owned: Owned, now: datetime, signed_in: Callable[[], bool]) -> None:
        super().__init__(archive(owner, owned, now, signed_in), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="assessments-{now:%Y-%m-%d}.zip"',
            "Cache-Control": "no-store",
        })
        self._owner = owner
        with _lock:
            if owner in _exporting:
                raise ExportRunning
            if len(_exporting) >= MAX_EXPORTS:
                raise ExportsBusy
            _exporting.add(owner)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope[_BROKEN_KEY] = True
        try:
            with anyio.fail_after(MAX_SECONDS):
                await super().__call__(scope, receive, send)
            scope[_BROKEN_KEY] = False
        finally:
            with _lock:
                _exporting.discard(self._owner)


async def cut_if_broken(scope: Scope, body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """`body` as it is, but failing at its end when the download in it failed.

    Starlette's HTTP middlewares end a response that failed behind them as if
    it were whole. The outermost one passes a download through here, so that
    the server cuts the connection instead and the reader sees the failure.
    """
    async for part in body:
        yield part
    if scope[_BROKEN_KEY]:
        raise BrokenOff


def is_download(scope: Scope) -> bool:
    return _BROKEN_KEY in scope
