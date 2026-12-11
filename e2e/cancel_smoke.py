"""Exercise the shipped cancellation flow in Chromium using only fixture replies."""

from __future__ import annotations

import json
import re
from contextlib import suppress
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Dialog, Error, Locator, Page, Route, expect, sync_playwright

from e2e.landing_reads import answer_landing_read
from e2e.saved_source_smoke import PROJECT_ROOT, _serve
from e2e.smoke_report import capture_failure

ACCESS_CODE = "fixture-cancel-code"
OWN = "owned-running"
SHARED = "shared-running"
TOPIC = "Cancellation fixture"
COPY = {
    "en-US": {
        "cancel": "Cancel", "pending": "Cancelling…", "cancelled": "Cancelled",
        "again": "Run again", "copy": "Copy link", "delete": "Delete",
        "success": "Run cancelled.",
        "confirm": "Cancel this run? It will stop now.",
        "charged": "This run will still count toward today's runs.",
        "conflict": "This run is starting or already stopping. Checking its status.",
        "unavailable": "The run could not be stopped. Checking its status before you try again.",
    },
    "zh-CN": {
        "cancel": "取消", "pending": "正在取消…", "cancelled": "已取消",
        "again": "再跑一次", "copy": "复制链接", "delete": "删除",
        "success": "运行已取消。",
        "confirm": "确定取消本次运行吗？运行将立即停止。",
        "charged": "本次运行仍计入今日运行次数。",
        "conflict": "本次运行正在启动或停止，正在查询其状态。",
        "unavailable": "未能停止本次运行，正在查询其状态，请确认后再试。",
    },
}


def _tab_to_cancel(page: Page, cancel: Locator) -> None:
    for _ in range(40):
        if cancel.evaluate("(button) => document.activeElement === button"):
            return
        page.keyboard.press("Tab")
    raise AssertionError("Tab did not reach Cancel")


def _journey(browser, base: str, locale: str, *, charged: bool) -> None:
    copy = COPY[locale]
    state = "running"
    requests: list[Route] = []
    held: list[Route] = []
    unexpected: list[str] = []
    page_errors: list[str] = []
    confirmations: list[str] = []
    accept_cancel = False
    context = browser.new_context(locale=locale, service_workers="block")
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")

    def progress(run_id: str) -> dict:
        return {
            "run_id": run_id, "topic": TOPIC,
            "state": state if run_id == OWN else "running",
            "viewer_can_modify": run_id == OWN,
            "daily_charge": "charged" if charged else "not_charged",
            "elapsed_seconds": 3, "steps": [], "artifacts": [],
        }

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.netloc == urlsplit(base).netloc:
            if request.method == "DELETE" and path == f"/api/runs/{OWN}" and url.query == "intent=cancel":
                requests.append(route)
                held.append(route)
                return  # Hold the acknowledgement until the keyboard assertions finish.
            if request.method == "GET":
                if path == "/api/access/check" and request.headers.get("x-access-code") == ACCESS_CODE:
                    route.fulfill(json={"ok": True, "plan_preview": False, "daily_quota": False})
                    return
                if path == "/api/quota":
                    route.fulfill(json={"limit": 10, "used": 1, "remaining": 9})
                    return
                if path == "/health":
                    route.fulfill(json={"active_runs": 1, "active_paid_operations": 0, "max_concurrent": 5})
                    return
                if path == "/api/runs":
                    route.fulfill(json={"runs": [progress(OWN)], "total": 1})
                    return
                for run_id in (OWN, SHARED):
                    if path in {f"/api/runs/{run_id}", f"/api/runs/{run_id}/progress"}:
                        route.fulfill(json=progress(run_id))
                        return
                if answer_landing_read(route):
                    return
                if path in {"/", f"/run/{OWN}", f"/run/{SHARED}"} or path.startswith("/static/"):
                    route.continue_()
                    return
        unexpected.append(f"{request.method} {request.url}")
        route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.on("pageerror", lambda error: page_errors.append(str(error)))

    def answer_cancel(dialog: Dialog) -> None:
        assert dialog.type == "confirm"
        assert TOPIC in dialog.message
        assert copy["confirm"] in dialog.message
        assert (copy["charged"] in dialog.message) == charged
        confirmations.append(dialog.message)
        dialog.accept() if accept_cancel else dialog.dismiss()

    page.on("dialog", answer_cancel)
    actions = page.locator("#run-actions")
    cancel = actions.get_by_role("button", name=re.compile(f"^(?:{re.escape(copy['cancel'])}|{re.escape(copy['pending'])})$"))
    toasts = page.locator("#toasts")

    def press_cancel(expected_requests: int) -> Route:
        with page.expect_request(lambda request: request.method == "DELETE", timeout=5000) as sent:
            page.keyboard.press("Enter")
        assert sent.value.url == f"{base}/api/runs/{OWN}?intent=cancel", f"Unexpected cancel request: {sent.value.url}"
        expect(cancel).to_have_text(copy["pending"])
        expect(cancel).to_be_disabled()
        expect(cancel).to_be_focused()
        # Playwright's request callbacks are dispatched while processing browser events.
        assert not unexpected, unexpected
        assert len(requests) == expected_requests, f"Expected {expected_requests} cancel request(s), got {len(requests)}"
        assert len(confirmations) == expected_requests + 1, "Ask once per intentional cancel, plus the declined click"
        return requests[-1]

    try:
        page.goto(f"{base}/run/{OWN}", wait_until="domcontentloaded")
        expect(cancel).to_have_text(copy["cancel"])
        _tab_to_cancel(page, cancel)

        # Refusing the native question keeps the keyboard user on an unchanged control.
        page.keyboard.press("Enter")
        expect(cancel).to_have_text(copy["cancel"])
        expect(cancel).to_be_enabled()
        expect(cancel).to_be_focused()
        assert len(confirmations) == 1
        assert not requests, "Declining sent a cancel request"
        accept_cancel = True

        for count, status, code, key in (
            (1, 409, "run_cancel_pending", "conflict"),
            (2, 503, "run_cancel_failed", "unavailable"),
        ):
            pending = press_cancel(count)
            pending.fulfill(status=status, headers={"X-Error-Code": code}, json={"detail": "fixture refusal"})
            held.remove(pending)
            expect(toasts.get_by_text(copy[key], exact=True)).to_be_visible()
            expect(cancel).to_have_text(copy["cancel"])
            expect(cancel).to_be_enabled()
            expect(cancel).to_be_focused()

        pending = press_cancel(3)
        page.keyboard.press("Enter")
        expect(cancel).to_have_text(copy["pending"])
        expect(cancel).to_be_disabled()
        assert len(confirmations) == 4, "A pending cancel asked again"
        state = "cancelled"
        pending.fulfill(json={"run_id": OWN, "action": "cancelled"})
        held.remove(pending)
        expect(page.locator("#run-pill")).to_have_text(copy["cancelled"], ignore_case=True)
        expect(toasts.get_by_text(copy["success"], exact=True)).to_have_count(1)
        expect(cancel).to_have_count(0)
        expect(actions.get_by_role("button", name=copy["again"], exact=True)).to_be_visible()
        expect(actions.get_by_role("button", name=copy["copy"], exact=True)).to_be_visible()
        expect(actions.locator("button").filter(has_text=re.compile(f"^{re.escape(copy['delete'])}$"))).to_be_visible()
        assert len(requests) == 3, "The pending Cancel sent an extra request"

        page.goto(f"{base}/run/{SHARED}", wait_until="domcontentloaded")
        expect(actions.get_by_role("button", name=copy["copy"], exact=True)).to_be_visible()
        expect(cancel).to_have_count(0)
        expect(actions.get_by_role("button")).to_have_count(1)
        assert len(requests) == 3, "A read-only run sent a cancel request"
        assert not unexpected, unexpected
        assert not page_errors, page_errors
    except Exception:  # noqa: BLE001 - preserve the original failure with a screenshot
        capture_failure(page, {"locale": locale, "charged": charged, "unexpected": unexpected, "page_errors": page_errors})
        raise
    finally:
        for pending in held:
            with suppress(Error):
                pending.abort()
        context.unroute_all(behavior="ignoreErrors")
        context.close()


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD"} or request.url.path.startswith("/api/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "The cancellation fixture has no API"}, status_code=500)
        return await call_next(request)

    @app.get("/")
    @app.get("/run/{run_id}")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    with _serve(app) as base, sync_playwright() as playwright:
        expect.set_options(timeout=5000)
        browser = playwright.chromium.launch(headless=True)
        try:
            for locale in COPY:
                for charged in (True, False):
                    _journey(browser, base, locale, charged=charged)
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({"status": "passed", "languages": list(COPY), "charge_states": ["charged", "not_charged"],
                      "api_requests_reaching_server": 0}))


if __name__ == "__main__":
    main()
