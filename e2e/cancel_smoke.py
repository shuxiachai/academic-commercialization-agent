"""Cancel owned runs, retry refusals and protect shared runs in real Chromium.

The offline composer contract checks the Cancel handler against a fake DOM.
This journey joins the shipped page to its fetch layer: it holds cancellation
replies while inspecting the current pending Cancel paint, answers success and refusal
responses, and checks the actions drawn from the next progress read.

All API replies are fulfilled in the browser. The loopback server exposes only
the shipped static files, so no run is changed and no provider can be called.
English and Chinese each walk every case; unexpected requests fail the audit.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.request_wait import wait_for_count
from e2e.smoke_report import capture_failure


ACCESS_CODE = "fixture-cancel-code"
OWN_SUCCESS = "20261206T120000Z-11111111111111111111111111111111"
OWN_RETRY = "20261206T120100Z-22222222222222222222222222222222"
SHARED = "20261206T120200Z-33333333333333333333333333333333"
WIDE = {"width": 1280, "height": 900}

TOPICS = {
    OWN_SUCCESS: "Owned cancellation fixture",
    OWN_RETRY: "Refused cancellation fixture",
    SHARED: "Shared running fixture",
}

COPY = {
    "en-US": {
        "running": "running",
        "cancelled": "cancelled",
        "cancel": "Cancel",
        "cancelling": "Cancelling…",
        "again": "Run again",
        "copy": "Copy link",
        "delete": "Delete",
    },
    "zh-CN": {
        "running": "运行中",
        "cancelled": "已取消",
        "cancel": "取消",
        "cancelling": "正在取消…",
        "again": "再跑一次",
        "copy": "复制链接",
        "delete": "删除",
    },
}


def _json(route: Route, value, *, status: int = 200, code: str | None = None) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(value),
        headers={"X-Error-Code": code} if code else {},
    )


def _progress(run_id: str, state: str) -> dict:
    return {
        "run_id": run_id,
        "topic": TOPICS[run_id],
        "state": state,
        "stage": "Agent 1 — Research" if state == "running" else "Cancelled",
        "steps": [],
        "steps_next_cursor": 0,
        "artifacts": [],
        "elapsed_seconds": 3,
        "viewer_can_modify": run_id != SHARED,
    }


def _listed(run_id: str, state: str) -> dict:
    return {
        "run_id": run_id,
        "topic": TOPICS[run_id],
        "state": state,
        "started_at": "2026-12-06T12:00:00+00:00",
        "duration": "0m",
    }


def _routes(context, base: str, audit: dict, states: dict[str, str]) -> None:
    netloc = urlsplit(base).netloc

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        try:
            if url.netloc != netloc:
                audit["unexpected"].append(f"External request: {request.method} {request.url}")
                route.abort()
            elif path.startswith("/api/") and request.headers.get("x-access-code") != ACCESS_CODE:
                audit["unexpected"].append(
                    f"Missing or invalid access code for {request.method} {path}"
                )
                _json(route, {"detail": "Fixture code required."}, status=401)
            elif request.method == "GET" and path == "/api/access/check":
                _json(route, {"ok": True})
            elif request.method == "GET" and path == "/api/runs":
                _json(route, {
                    "runs": [_listed(run_id, states[run_id]) for run_id in TOPICS],
                    "total": len(TOPICS),
                    "active_runs": [],
                    "at_capacity": False,
                })
            elif request.method == "GET" and path == "/health":
                _json(route, {
                    "active_runs": 0,
                    "active_paid_operations": 0,
                    "max_concurrent": 5,
                    "retention_days": 30,
                })
            elif request.method == "GET" and path.startswith("/api/runs/") \
                    and path.endswith("/progress"):
                run_id = path.removeprefix("/api/runs/").removesuffix("/progress")
                if run_id not in states:
                    audit["unexpected"].append(f"Unknown progress run: {run_id}")
                    route.abort()
                    return
                audit["progress"].append({"run_id": run_id, "state": states[run_id]})
                _json(route, _progress(run_id, states[run_id]))
            elif request.method == "DELETE" and path.startswith("/api/runs/"):
                run_id = path.removeprefix("/api/runs/")
                if run_id not in {OWN_SUCCESS, OWN_RETRY} or url.query != "intent=cancel":
                    audit["unexpected"].append(f"Unexpected cancellation: {request.method} {path}?{url.query}")
                    route.abort()
                    return
                audit["cancels"].append({"run_id": run_id, "query": url.query, "route": route})
                # Intentionally held. The journey checks the current Cancel
                # paint and tries Enter again before answering this request.
            elif request.method in {"GET", "HEAD", "OPTIONS"} and (
                path == "/" or path.startswith("/run/") or path.startswith("/static/")
            ):
                route.continue_()
            else:
                audit["unexpected"].append(f"{request.method} {path}")
                route.abort()
        except Exception as exc:  # noqa: BLE001 - a route must answer so Chromium cannot hang
            audit["unexpected"].append(
                f"Route handler failed for {request.method} {path}: {exc!r}"
            )
            try:
                _json(route, {"detail": "The browser fixture could not answer this request."}, status=500)
            except Exception:  # noqa: BLE001 - the route may already have been answered
                pass

    context.route("**/*", intercept)


def _open(page: Page, base: str, run_id: str, copy: dict) -> None:
    response = page.goto(f"{base}/run/{run_id}", wait_until="domcontentloaded")
    assert response is not None and response.ok, f"The cancel fixture did not load run {run_id}."
    expect(page.locator("html")).to_have_attribute("data-boot", "ready")
    expect(page.locator("#run-title")).to_have_text(TOPICS[run_id])
    expect(page.locator("#run-pill")).to_have_text(copy["running"])


def _press_cancel(page: Page, audit: dict, copy: dict, expected: int) -> Route:
    cancel = page.get_by_role("button", name=copy["cancel"], exact=True)
    expect(cancel).to_be_visible()
    expect(cancel).to_be_enabled()
    cancel.focus()
    page.keyboard.press("Enter")
    wait_for_count(page, audit["cancels"], expected, "cancellation requests")
    request = audit["cancels"][-1]
    assert request["query"] == "intent=cancel", request
    # Press again at once while the reply is held. Chromium ignores Enter on
    # the disabled current button, and no second DELETE may arrive.
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    assert len(audit["cancels"]) == expected, (
        f"A pressed Cancel sent {len(audit['cancels']) - expected + 1} requests before its reply."
    )
    # Progress polling may repaint #run-actions, so locate the current danger
    # button by its place and check that it retains the pending presentation.
    pressed = page.locator("#run-actions button.btn--danger")
    expect(pressed).to_have_count(1)
    expect(pressed).to_be_disabled()
    expect(pressed).to_have_text(copy["cancelling"])
    return request["route"]


def _journey(browser, base: str, locale: str) -> dict:
    copy = COPY[locale]
    audit = {"cancels": [], "progress": [], "unexpected": [], "page_errors": []}
    states = {run_id: "running" for run_id in TOPICS}
    context = browser.new_context(locale=locale, viewport=WIDE)
    context.add_init_script(
        f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})"
    )
    _routes(context, base, audit, states)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        # One owned run succeeds. While its reply is held, the current Cancel
        # stays disabled with pending text and another Enter sends no DELETE.
        _open(page, base, OWN_SUCCESS, copy)
        held = _press_cancel(page, audit, copy, 1)

        before = len(audit["progress"])
        states[OWN_SUCCESS] = "cancelled"
        _json(held, {"run_id": OWN_SUCCESS, "action": "cancelled"})
        expect(page.locator("#run-pill")).to_have_text(copy["cancelled"])
        assert audit["progress"][before:] == [{"run_id": OWN_SUCCESS, "state": "cancelled"}], (
            "The first read after the successful DELETE was not the cancelled state: "
            f"{audit['progress'][before:]}"
        )
        expect(page.get_by_role("button", name=copy["cancel"], exact=True)).to_have_count(0)
        finished = page.locator("#run-actions button")
        expect(finished).to_have_text([copy["again"], copy["copy"], copy["delete"]])
        for index in range(3):
            expect(finished.nth(index)).to_be_visible()

        # The same running run can be tried again after each server refusal.
        _open(page, base, OWN_RETRY, copy)
        refused = _press_cancel(page, audit, copy, 2)
        # The server returns this conflict when another cancellation already
        # owns the stop; a progress poll may still report the run as running.
        _json(
            refused,
            {"detail": "Run is starting or already stopping. Refresh its status."},
            status=409,
            code="run_state_conflict",
        )
        retry = page.get_by_role("button", name=copy["cancel"], exact=True)
        expect(retry).to_be_visible()
        expect(retry).to_be_enabled()

        refused = _press_cancel(page, audit, copy, 3)
        _json(refused, {"detail": "Cancellation is temporarily unavailable."}, status=503)
        expect(page.get_by_role("button", name=copy["cancel"], exact=True)).to_be_visible()
        expect(page.get_by_role("button", name=copy["cancel"], exact=True)).to_be_enabled()
        assert [request["run_id"] for request in audit["cancels"]] == [
            OWN_SUCCESS, OWN_RETRY, OWN_RETRY,
        ], audit["cancels"]

        # A reader the server says may not modify the run gets only the
        # non-mutating action and the shared-run note while it remains active.
        _open(page, base, SHARED, copy)
        expect(page.locator("#run-shared")).to_be_visible()
        actions = page.locator("#run-actions button")
        expect(actions).to_have_count(1)
        expect(actions).to_have_text([copy["copy"]])
        expect(page.get_by_role("button", name=copy["cancel"], exact=True)).to_have_count(0)

        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, **audit})
        raise
    finally:
        # A failed assertion must not leave intercepted requests hanging.
        for request in audit["cancels"]:
            try:
                request["route"].abort()
            except Exception:  # noqa: BLE001 - answered routes cannot be aborted
                pass
        context.close()
    return audit


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path.startswith("/api/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "No API exists in the cancel fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    @app.get("/run/{run_id}")
    def index(run_id: str | None = None):
        del run_id
        return FileResponse(PROJECT_ROOT / "web/index.html")

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            audits = [_journey(browser, base, locale) for locale in ("en-US", "zh-CN")]
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({
        "status": "passed",
        "browser": "chromium",
        "languages": ["en-US", "zh-CN"],
        "cancel_deletes": sum(len(audit["cancels"]) for audit in audits),
        "cancelled_progress_reads": sum(
            reading["state"] == "cancelled"
            for audit in audits for reading in audit["progress"]
        ),
        "api_requests_reaching_server": len(reached_server),
        "paid_provider_requests": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
