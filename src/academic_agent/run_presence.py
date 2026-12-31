"""Whether a worker process is still working on a run, asked from outside it.

The API knows its own workers by their handles. After a restart it has none,
and a run directory without a record of its end looks the same whether the
restart stopped its worker or another process is still working on it. So the
worker holds an operating-system lock on a file in the run directory for as
long as it works. The system drops the lock when the process ends, however it
ends; a pid in a file would outlive its process and be given to another one.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

PRESENCE_FILENAME = ".worker"


def _lock(fd: int, *, lock: bool = True) -> None:
    """Take or drop the lock without waiting; OSError when another process has it."""
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if lock else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if lock else fcntl.LOCK_UN)


@contextmanager
def working_on(run_dir: Path) -> Iterator[None]:
    """Hold the run's lock inside the block. Never a reason for the run to fail.

    Where the lock cannot be taken the file is removed again: a file nobody
    holds says that the worker is gone. It is removed as well when the block
    fails, because a worker that fails was not stopped from outside. One that
    is killed cannot remove it. Ctrl+C and an exit with code 0 leave it, since
    those are stops too: CrewAI's telemetry, where an operator turned it on,
    answers SIGTERM with SystemExit(0).
    """
    path = run_dir / PRESENCE_FILENAME
    fd = None
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        _lock(fd)
    except OSError:
        if fd is not None:
            os.close(fd)
            fd = None
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    failed = False
    try:
        yield
    except SystemExit as stop:
        failed = bool(stop.code)
        raise
    except Exception:
        failed = True
        raise
    finally:
        if fd is not None:
            os.close(fd)  # which drops the lock
        if failed:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def worker_is_gone(run_dir: Path) -> bool:
    """True only when a worker held this run's lock and no process holds it now."""
    try:
        fd = os.open(run_dir / PRESENCE_FILENAME, os.O_RDWR)
    except OSError:
        return False  # No worker got that far, or it could not say so.
    try:
        _lock(fd)
        _lock(fd, lock=False)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
