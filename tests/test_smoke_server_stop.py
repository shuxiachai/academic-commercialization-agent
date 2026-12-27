"""Both smoke _serve() helpers keep stop errors, propagate body errors, and survive resets."""

from __future__ import annotations

import asyncio
import re
import socket
import struct
import sys
import threading
import time
from urllib.parse import urlsplit

import pytest

from e2e import isolated_app, saved_source_smoke

_SERVERS = [
    pytest.param(isolated_app._serve, "The local ASGI server did not stop cleanly.", id="isolated_app"),
    pytest.param(saved_source_smoke._serve, "Isolated saved-source server did not stop", id="saved_source_smoke"),
]


def _make_app(entered=None, release=None, loops=None):
    async def app(scope, receive, send):
        if loops is not None:
            loops.append(asyncio.get_running_loop())
        if scope["type"] == "lifespan":
            while (event := await receive())["type"] != "lifespan.shutdown":
                if event["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})
            return
        if entered is not None:
            entered.set()
            await asyncio.to_thread(release.wait, 60)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok"})
    return app


@pytest.mark.parametrize(("serve", "message"), _SERVERS)
def test_hanging_request_raises_stop_error(monkeypatch, serve, message):
    entered, release = threading.Event(), threading.Event()
    real_join = threading.Thread.join
    threads, waits = [], []

    def short_join(self, timeout=None):
        # Shorten only _serve()'s shutdown wait; leave its 10 s literal untouched.
        if timeout == 10 and not release.is_set() and getattr(self._target, "__name__", None) == "run":
            threads.append(self)
            waits.append(timeout)
            return real_join(self, timeout=0.2)
        return real_join(self, timeout=timeout)

    monkeypatch.setattr(threading.Thread, "join", short_join)
    conn = None
    try:
        with pytest.raises(RuntimeError, match=f"^{re.escape(message)}$"):
            with serve(_make_app(entered, release)) as base:
                conn = socket.create_connection(("127.0.0.1", urlsplit(base).port), timeout=5)
                conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                assert entered.wait(10)
    finally:
        release.set()
        for thread in threads:
            real_join(thread, timeout=10)
        if conn is not None:
            conn.close()
    assert waits == [10] and threads and not any(thread.is_alive() for thread in threads)


@pytest.mark.parametrize(("serve", "_message"), _SERVERS)
def test_body_exception_is_not_masked_when_server_stops(serve, _message):
    class SentinelError(RuntimeError):
        pass

    with pytest.raises(SentinelError, match="^check failed$"), serve(_make_app()):
        raise SentinelError("check failed")


@pytest.mark.parametrize(("serve", "_message"), _SERVERS)
def test_reset_connection_does_not_hang_shutdown(serve, _message):
    loops = []
    with serve(_make_app(loops=loops)) as base:
        with socket.create_connection(("127.0.0.1", urlsplit(base).port), timeout=5) as conn:
            conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            reply = b""
            while b"\r\n\r\nok" not in reply:
                chunk = conn.recv(1024)
                assert chunk, f"connection closed early: {reply!r}"
                reply += chunk
            # Winsock's struct linger holds two unsigned shorts; POSIX uses two ints.
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                            struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0))
        time.sleep(0.05)
    # The reset that hangs a proactor loop has to land while the server closes the
    # socket, which no test can time. So check the loop too.
    if sys.platform == "win32":
        assert loops and all(isinstance(loop, asyncio.SelectorEventLoop) for loop in loops)
