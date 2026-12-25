"""Graceful shutdown bounds open connections so assessment workers stop in time.

Without `--timeout-graceful-shutdown`, a single stalled download holds uvicorn
in its connection-drain wait indefinitely and prevents lifespan shutdown
(`runs.shutdown_all()`) from ever running before the host kills the container.
These tests guard the `Dockerfile` option, verify uvicorn's cut-connection log
filter, and exercise the real server on loopback under `SIGTERM`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from api import main as api_main

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DOCKERFILE = _REPO_ROOT / "Dockerfile"
_EXPECTED_TIMEOUT_SECONDS = 10
# Generous margin above `--timeout-graceful-shutdown` for server startup/teardown,
# lifespan maintenance drain, and stopping the dummy assessment subprocess on CI.
_SHUTDOWN_MARGIN_SECONDS = 5.0
# Larger than loopback TCP send/receive buffers so a paused reader reliably stalls writes.
_REPORT_BODY_BYTES = 16 * 1024 * 1024
_REPORT_RUN_ID = "20260101T000000Z-0000000001"
_REPORT_END_MARKER = b"\nEND-OF-STALLED-REPORT\n"

# Inline child-process harness that runs the real `api.main:app` under uvicorn
# with isolated temp state, optional dummy assessment worker registered in
# `runs._registry`, and a sentinel written when `runs.shutdown_all()` completes.
_SERVER_HARNESS = textwrap.dedent(
    """
    import os
    import pathlib
    import subprocess
    import sys
    import uvicorn

    from api import access, runs
    from api.main import app

    outputs = pathlib.Path(os.environ["SHUTDOWN_TEST_OUTPUTS"])
    runs.DEFAULT_OUTPUT_ROOT = outputs
    access.ACCESS_CODE = None
    access.ACCESS_CODES = None
    access.ADMIN_CODE = None

    shutdown_marker = pathlib.Path(os.environ["SHUTDOWN_TEST_SHUTDOWN_ALL_MARKER"])
    real_shutdown_all = runs.shutdown_all

    def traced_shutdown_all():
        try:
            real_shutdown_all()
        finally:
            shutdown_marker.write_text("called", encoding="utf-8")

    runs.shutdown_all = traced_shutdown_all

    worker_pid_file = os.environ.get("SHUTDOWN_TEST_WORKER_PID_FILE")
    worker_exit_file = os.environ.get("SHUTDOWN_TEST_WORKER_EXIT_FILE")
    if worker_pid_file and worker_exit_file:
        worker_code = (
            "import pathlib, signal, sys, time\\n"
            f"out = pathlib.Path({worker_exit_file!r})\\n"
            "def _on_term(signum, frame):\\n"
            "    out.write_text('sigterm', encoding='utf-8')\\n"
            "    sys.exit(0)\\n"
            "signal.signal(signal.SIGTERM, _on_term)\\n"
            "time.sleep(120)\\n"
        )
        # Own session so the worker does not die from a shared process-group signal;
        # only `runs.shutdown_all()` calling `handle.terminate()` sends it SIGTERM.
        worker = subprocess.Popen(
            [sys.executable, "-c", worker_code],
            start_new_session=True,
        )
        pathlib.Path(worker_pid_file).write_text(str(worker.pid), encoding="utf-8")
        run_id = "20260101T000000Z-0000000099"
        runs._registry[run_id] = runs._Handle(
            run_id=run_id,
            topic="Synthetic running assessment",
            proc=worker,
        )

    raw_timeout = os.environ.get("SHUTDOWN_TEST_TIMEOUT", "")
    timeout = int(raw_timeout) if raw_timeout else None
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ["SHUTDOWN_TEST_PORT"]),
        timeout_graceful_shutdown=timeout,
    )
    """
)


def _dockerfile_graceful_shutdown_timeout() -> int | None:
    """Parse `--timeout-graceful-shutdown` from the top-level `Dockerfile` CMD."""
    text = _DOCKERFILE.read_text(encoding="utf-8")
    for raw_line in text.splitlines():
        if not raw_line.startswith("CMD "):
            continue
        payload = raw_line[4:].strip()
        if payload.startswith("["):
            cmd_list = json.loads(payload)
            if len(cmd_list) >= 3 and cmd_list[:2] == ["sh", "-c"]:
                tokens = shlex.split(cmd_list[2])
            else:
                tokens = [str(part) for part in cmd_list]
        else:
            tokens = shlex.split(payload)
        for idx, token in enumerate(tokens):
            if token == "--timeout-graceful-shutdown" and idx + 1 < len(tokens):
                return int(tokens[idx + 1])
            if token.startswith("--timeout-graceful-shutdown="):
                return int(token.split("=", 1)[1])
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(port: int, proc: subprocess.Popen[str], *, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _, stderr = proc.communicate(timeout=5)
            raise AssertionError(f"Server exited before becoming healthy (rc={proc.returncode}):\n{stderr}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5) as sock:
                sock.settimeout(1.0)
                sock.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                data = sock.recv(512)
                if data.startswith(b"HTTP/1.1 200"):
                    return
        except OSError:
            time.sleep(0.05)
    raise AssertionError(f"Server on port {port} did not answer /health within {timeout}s")


def _open_stalled_report_reader(port: int, *, timeout: float = 10.0) -> tuple[socket.socket, bytes]:
    """Open a report download with a tiny receive buffer, read initial bytes, and pause."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.settimeout(timeout)
        sock.connect(("127.0.0.1", port))
        sock.sendall(
            f"GET /api/runs/{_REPORT_RUN_ID}/report HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Connection: close\r\n\r\n".encode("ascii")
        )
        initial = sock.recv(256)
        if not initial.startswith(b"HTTP/1.1 200"):
            raise AssertionError(f"Expected 200 OK for report download, got {initial[:80]!r}")
        return sock, initial
    except Exception:
        sock.close()
        raise


def _read_rest_of_http_response(sock: socket.socket, initial: bytes, *, timeout: float = 20.0) -> tuple[bytes, bytes]:
    """Drain an HTTP/1.1 `Connection: close` response with an explicit overall upper bound."""
    deadline = time.monotonic() + timeout
    chunks = [initial]
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Reading HTTP response exceeded {timeout}s")
        sock.settimeout(remaining)
        chunk = sock.recv(65536)
        if not chunk:
            break
        chunks.append(chunk)
    raw = b"".join(chunks)
    header_block, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        raise AssertionError(f"Malformed HTTP response without header terminator: {raw[:120]!r}")
    return header_block, body


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _write_large_report(outputs: Path) -> bytes:
    run_dir = outputs / _REPORT_RUN_ID
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "status.json").write_text(
        json.dumps({"topic": "Large report", "output_language": "English", "done": True}),
        encoding="utf-8",
    )
    prefix = b"# Large Synthetic Report\n\n"
    filler_len = _REPORT_BODY_BYTES - len(prefix) - len(_REPORT_END_MARKER)
    content = prefix + (b"x" * filler_len) + _REPORT_END_MARKER
    (run_dir / "commercialization_report.md").write_bytes(content)
    return content


class DockerfileGracefulShutdownTests(unittest.TestCase):
    """Static guards and filter unit tests that run on every OS, including Windows."""

    def test_dockerfile_sets_graceful_shutdown_timeout(self):
        timeout = _dockerfile_graceful_shutdown_timeout()
        self.assertIsNotNone(timeout, "Dockerfile CMD must set --timeout-graceful-shutdown")
        self.assertEqual(timeout, _EXPECTED_TIMEOUT_SECONDS)

    def test_shutdown_log_filter_suppresses_only_graceful_shutdown_cancellation(self):
        log_filter = api_main._GracefulShutdownLogFilter()

        def make_record(exc: BaseException | None) -> logging.LogRecord:
            exc_info = (type(exc), exc, None) if exc is not None else None
            return logging.LogRecord(
                name="uvicorn.error",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="Exception in ASGI application\n",
                args=(),
                exc_info=exc_info,
            )

        self.assertFalse(
            log_filter.filter(make_record(asyncio.CancelledError("Task cancelled, timeout graceful shutdown exceeded")))
        )
        self.assertTrue(log_filter.filter(make_record(asyncio.CancelledError("unrelated cancellation"))))
        self.assertTrue(log_filter.filter(make_record(RuntimeError("ordinary application error"))))
        self.assertTrue(
            log_filter.filter(make_record(ExceptionGroup("errors", [RuntimeError("boom")])))
        )
        self.assertTrue(log_filter.filter(make_record(None)))


@unittest.skipIf(
    sys.platform == "win32",
    "Windows does not deliver POSIX SIGTERM for uvicorn graceful shutdown",
)
class RealServerGracefulShutdownTests(unittest.TestCase):
    """End-to-end tests against the real uvicorn server process on loopback."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.outputs = self.tmp_path / "outputs"
        self.outputs.mkdir()
        self.report_bytes = _write_large_report(self.outputs)
        self._processes: list[subprocess.Popen[str]] = []
        self._worker_pid_files: list[Path] = []
        self.addCleanup(self._cleanup_processes)

    def _cleanup_processes(self) -> None:
        for proc in self._processes:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
        for pid_file in self._worker_pid_files:
            if not pid_file.exists():
                continue
            try:
                pid = int(pid_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                continue
            if _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def _start_server(
        self,
        *,
        timeout_graceful_shutdown: int | None,
        with_running_assessment: bool = False,
    ) -> tuple[subprocess.Popen[str], int, Path, Path | None, Path | None]:
        port = _free_port()
        shutdown_marker = self.tmp_path / f"shutdown-all-{port}.txt"
        worker_pid_file = self.tmp_path / f"worker-pid-{port}.txt" if with_running_assessment else None
        worker_exit_file = self.tmp_path / f"worker-exit-{port}.txt" if with_running_assessment else None
        if worker_pid_file is not None:
            self._worker_pid_files.append(worker_pid_file)

        env = os.environ.copy()
        env["ACCOUNTS_DB"] = str(self.tmp_path / f"accounts-{port}.sqlite3")
        env["SHUTDOWN_TEST_OUTPUTS"] = str(self.outputs)
        env["SHUTDOWN_TEST_PORT"] = str(port)
        env["SHUTDOWN_TEST_SHUTDOWN_ALL_MARKER"] = str(shutdown_marker)
        env["SHUTDOWN_TEST_TIMEOUT"] = "" if timeout_graceful_shutdown is None else str(timeout_graceful_shutdown)
        for key in ("ACCESS_CODE", "ACCESS_CODES", "ACCESS_CODE_ADMIN", "SOURCE_LOCATOR_ENABLED"):
            env.pop(key, None)
        if worker_pid_file is not None and worker_exit_file is not None:
            env["SHUTDOWN_TEST_WORKER_PID_FILE"] = str(worker_pid_file)
            env["SHUTDOWN_TEST_WORKER_EXIT_FILE"] = str(worker_exit_file)

        proc = subprocess.Popen(
            [sys.executable, "-c", _SERVER_HARNESS],
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._processes.append(proc)
        _wait_for_health(port, proc, timeout=15.0)
        return proc, port, shutdown_marker, worker_pid_file, worker_exit_file

    def test_stalled_download_stops_running_assessment_within_limit(self):
        """Uses the Dockerfile timeout directly; fails if that option is removed."""
        limit = _dockerfile_graceful_shutdown_timeout()
        wait_budget = (limit if limit is not None else _EXPECTED_TIMEOUT_SECONDS) + _SHUTDOWN_MARGIN_SECONDS

        proc, port, shutdown_marker, worker_pid_file, worker_exit_file = self._start_server(
            timeout_graceful_shutdown=limit,
            with_running_assessment=True,
        )
        assert worker_pid_file is not None and worker_exit_file is not None
        worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
        self.assertTrue(_pid_alive(worker_pid), "Dummy assessment process must be running before SIGTERM")

        reader, _ = _open_stalled_report_reader(port, timeout=10.0)
        try:
            # Give the server a brief moment to fill loopback buffers and stall on write backpressure.
            time.sleep(0.3)
            started = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            try:
                _, stderr = proc.communicate(timeout=wait_budget)
            except subprocess.TimeoutExpired:
                self.fail(
                    f"Server stayed alive past {wait_budget:.1f}s "
                    f"(Dockerfile timeout={limit!r}, margin={_SHUTDOWN_MARGIN_SECONDS:.1f}s)"
                )
            elapsed = time.monotonic() - started
        finally:
            reader.close()

        self.assertIsNotNone(limit, "Dockerfile must set --timeout-graceful-shutdown")
        self.assertLessEqual(
            elapsed,
            limit + _SHUTDOWN_MARGIN_SECONDS,
            f"Shutdown took {elapsed:.2f}s (limit={limit}s + margin={_SHUTDOWN_MARGIN_SECONDS:.1f}s)",
        )
        self.assertTrue(shutdown_marker.exists(), "runs.shutdown_all() must run during shutdown")
        self.assertFalse(_pid_alive(worker_pid), "Dummy assessment process must be stopped by shutdown_all()")
        self.assertEqual(worker_exit_file.read_text(encoding="utf-8"), "sigterm")

        # Cut connection must produce uvicorn's single summary line, not a traceback per connection.
        self.assertIn("Cancel 1 running task(s), timeout graceful shutdown exceeded", stderr)
        self.assertNotIn("Traceback (most recent call last):", stderr)
        self.assertNotIn("Exception in ASGI application", stderr)

    def test_request_finishing_within_limit_gets_complete_response(self):
        """An open download that completes inside the timeout gets every byte intact."""
        limit = _dockerfile_graceful_shutdown_timeout()
        self.assertIsNotNone(limit)
        proc, port, shutdown_marker, _, _ = self._start_server(timeout_graceful_shutdown=limit)

        reader, initial = _open_stalled_report_reader(port, timeout=10.0)
        try:
            time.sleep(0.2)
            proc.send_signal(signal.SIGTERM)
            # Confirm shutdown has begun while the reader is still paused, then finish reading inside the limit.
            time.sleep(0.3)
            self.assertIsNone(proc.poll(), "Server must wait for the in-flight request within the limit")
            _, body = _read_rest_of_http_response(reader, initial, timeout=15.0)
        finally:
            reader.close()

        _, stderr = proc.communicate(timeout=10.0)
        self.assertEqual(len(body), len(self.report_bytes))
        self.assertEqual(body, self.report_bytes)
        self.assertTrue(shutdown_marker.exists())
        self.assertNotIn("timeout graceful shutdown exceeded", stderr)

    def test_idle_server_stops_promptly_without_open_connections(self):
        """With no open connections, SIGTERM finishes well below the graceful-shutdown limit."""
        limit = _dockerfile_graceful_shutdown_timeout()
        self.assertIsNotNone(limit)
        proc, _, shutdown_marker, _, _ = self._start_server(timeout_graceful_shutdown=limit)

        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        _, stderr = proc.communicate(timeout=min(5.0, float(limit)))
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 4.0, f"Idle shutdown took {elapsed:.2f}s:\n{stderr}")
        self.assertTrue(shutdown_marker.exists())
        self.assertNotIn("timeout graceful shutdown exceeded", stderr)

    def test_slow_download_is_not_cut_off_during_normal_operation(self):
        """A short graceful-shutdown timeout does not interrupt slow downloads while running."""
        short_limit = 1
        proc, port, _, _, _ = self._start_server(timeout_graceful_shutdown=short_limit)

        reader, initial = _open_stalled_report_reader(port, timeout=10.0)
        try:
            # Pause longer than `--timeout-graceful-shutdown` without stopping the server.
            time.sleep(short_limit + 1.5)
            self.assertIsNone(proc.poll(), "Server must keep running during a slow download")
            _, body = _read_rest_of_http_response(reader, initial, timeout=15.0)
        finally:
            reader.close()
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10.0)

        self.assertEqual(len(body), len(self.report_bytes))
        self.assertEqual(body, self.report_bytes)


if __name__ == "__main__":
    unittest.main()
