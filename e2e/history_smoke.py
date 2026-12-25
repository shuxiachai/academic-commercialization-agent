"""Real Chromium history paging, search, and retry journey.

Serves the real static client from a loopback FastAPI server with no API
routes, fulfills /api/runs from an in-memory history of 460 finished runs, and
verifies Show more paging + focus transfer, client-side search across pages
without query leakage, and Retry recovery after an offset read failure.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.landing_reads import answer_landing_read
from e2e.saved_source_smoke import PROJECT_ROOT, _serve
from e2e.smoke_report import capture_failure

ACCESS_CODE = "fixture-history-code"
TOTAL_RUNS = 460
PHONE = {"width": 390, "height": 844}
WIDE = {"width": 1440, "height": 900}

HYPERLOOP_PRIMARY_INDEX = 250
HYPERLOOP_OLDER_INDEX = 420
HYPERLOOP_PRIMARY_TOPIC = "Hyperloop for freight"
HYPERLOOP_OLDER_TOPIC = "a much older HYPERLOOP study"

COPY = {
    "en-US": {
        "show_more": "Show more ({left} older)",
        "read_failed": "Your runs could not be read just now.",
        "retry": "Try again",
        "search_one": "1 run matches",
        "search_many": "{count} runs match",
        "no_match": "No run matches",
        "deleted_after": r"Deleted after \d{1,2} [A-Z][a-z]+ \d{4}",
    },
    "zh-CN": {
        "show_more": "显示更多（还有 {left} 条更早的）",
        "read_failed": "暂时读不到你的运行记录。",
        "retry": "重试",
        "search_one": "找到 1 条匹配运行",
        "search_many": "找到 {count} 条匹配运行",
        "no_match": "没有匹配的运行",
        "deleted_after": r"\d{4} 年 \d{1,2} 月 \d{1,2} 日之后删除",
    },
}


def _build_runs(total: int = TOTAL_RUNS) -> list[dict]:
    runs = []
    for idx in range(total):
        if idx == HYPERLOOP_PRIMARY_INDEX:
            topic = HYPERLOOP_PRIMARY_TOPIC
        elif idx == HYPERLOOP_OLDER_INDEX:
            topic = HYPERLOOP_OLDER_TOPIC
        else:
            topic = f"Commercialization assessment {idx:03d}"
        runs.append({
            "run_id": f"run-{idx:03d}",
            "topic": topic,
            "state": "completed",
            "started_at": "2025-11-30T10:00:00Z",
        })
    # The first run is in its last 14 days, the second is not.
    for run, days in zip(runs, (10, 80), strict=False):
        run["deletes_after"] = (datetime.now(UTC) + timedelta(days=days)).isoformat()
    return runs


def _json(route: Route, value: dict, *, status: int = 200, code: str | None = None) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(value),
        headers={"X-Error-Code": code} if code else {},
    )


def _routes(context, base: str, runs: list[dict], audit: dict, state: dict) -> None:
    netloc = urlsplit(base).netloc

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        audit["all_requests"].append((request.method, request.url, request.post_data or ""))
        try:
            if url.netloc != netloc:
                audit["unexpected"].append(f"External request: {request.method} {request.url}")
                route.abort()
            elif request.method == "GET" and path == "/api/access/check":
                if request.headers.get("x-access-code") == ACCESS_CODE:
                    _json(route, {"ok": True, "plan_preview": False, "daily_quota": False})
                else:
                    _json(route, {"detail": "Access code required."}, status=401)
            elif request.method == "GET" and path == "/api/quota":
                if request.headers.get("x-access-code") == ACCESS_CODE:
                    _json(route, {"limit": 10, "used": 0, "remaining": 10})
                else:
                    _json(route, {"detail": "Access code required."}, status=401)
            elif request.method == "GET" and path == "/health":
                _json(route, {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 5})
            elif request.method == "GET" and path == "/api/runs":
                if request.headers.get("x-access-code") != ACCESS_CODE:
                    _json(route, {"detail": "Access code required."}, status=401)
                    return
                query = parse_qs(url.query)
                limit = int(query.get("limit", ["50"])[0])
                offset = int(query.get("offset", ["0"])[0])
                audit["runs_requests"].append((limit, offset))
                fail_from = state["fail_from"]
                if fail_from is not None and offset >= fail_from:
                    _json(route, {"detail": "Transient history failure."}, status=503)
                    return
                slice_runs = runs[offset:offset + limit]
                _json(route, {"runs": slice_runs, "total": len(runs)})
            elif request.method == "GET" and answer_landing_read(route):
                pass
            elif request.method in {"GET", "HEAD", "OPTIONS"} and (
                path == "/" or path.startswith("/static/")
            ):
                route.continue_()
            else:
                audit["unexpected"].append(f"{request.method} {path}")
                route.abort()
        except Exception as exc:  # noqa: BLE001 - prevent Chromium hangs on handler exceptions
            audit["unexpected"].append(f"Route handler failed for {request.method} {path}: {exc!r}")
            try:
                _json(route, {"detail": "Fixture route error."}, status=500)
            except Exception:  # noqa: BLE001 - route may already have been fulfilled
                pass

    context.route("**/*", intercept)


def _open_mobile_sidebar_if_needed(page: Page) -> None:
    mobile_menu = page.locator("#mobile-menu")
    if mobile_menu.is_visible() and mobile_menu.get_attribute("aria-expanded") != "true":
        mobile_menu.click()
        expect(mobile_menu).to_have_attribute("aria-expanded", "true")


def _expect_the_last_days_marked(page: Page, deleted_after: str) -> None:
    """At 390 px the run in its last 14 days says so in its button's name, whole; no other row does."""
    page.set_viewport_size(PHONE)
    _open_mobile_sidebar_if_needed(page)
    marks = page.locator("#runlist .runitem__expiry")
    expect(marks).to_have_count(1)
    expect(page.locator("#runlist").get_by_role("button", name=re.compile(rf"assessment 000.*{deleted_after}"))).to_have_count(1)
    marks.scroll_into_view_if_needed()
    seen = marks.evaluate("""mark => {
      const box = mark.getBoundingClientRect(), list = document.querySelector("#runlist").getBoundingClientRect();
      return [box.left >= list.left && box.right <= list.right, mark.scrollWidth <= mark.clientWidth + 1 || !mark.clientWidth,
        document.documentElement.scrollWidth <= innerWidth];
    }""")
    assert seen == [True, True, True], f"The mark is cut or widens the page at 390 px: {seen}"


def _expect_only_the_list_to_scroll(page: Page) -> None:
    """The page is as high as the window however many runs are listed, and
    turning the wheel past the end of the list doesn't move it (#1267)."""
    page.locator("#runlist").hover()
    page.locator("#runlist").evaluate("list => { list.scrollTop = list.scrollHeight; }")
    page.mouse.wheel(0, 2000)
    page.wait_for_timeout(300)
    seen = page.evaluate("() => [document.documentElement.scrollHeight - innerHeight, scrollY]")
    assert seen == [0, 0], f"The page is {seen[0]} px higher than the window and has moved by {seen[1]} px"


def _journey(browser, base: str, locale: str, *, phone: bool) -> dict:
    copy = COPY[locale]
    runs = _build_runs()
    audit: dict[str, list] = {
        "runs_requests": [],
        "all_requests": [],
        "unexpected": [],
        "page_errors": [],
    }
    state: dict[str, int | None] = {"fail_from": None}
    context = browser.new_context(locale=locale, viewport=PHONE if phone else WIDE)
    _routes(context, base, runs, audit, state)
    page = context.new_page()
    page.on("pageerror", lambda err: audit["page_errors"].append(str(err)))
    try:
        response = page.goto(base, wait_until="domcontentloaded")
        assert response is not None and response.ok, "Failed to load fixture page"
        page.locator("#gate-input").fill(ACCESS_CODE)
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()

        if phone:
            _open_mobile_sidebar_if_needed(page)

        run_items = page.locator("#runlist .runitem")
        more_btn = page.locator("#runlist .runlist__more")
        expect(run_items).to_have_count(50)
        expect(more_btn).to_have_text(copy["show_more"].format(left=410))
        assert audit["runs_requests"][-1] == (50, 0), audit["runs_requests"]
        _expect_only_the_list_to_scroll(page)

        # 1st Show more: 100 rows, button updates to 360 older, focus moves to first new row (run-050).
        audit["runs_requests"].clear()
        more_btn.click()
        expect(run_items).to_have_count(100)
        expect(more_btn).to_have_text(copy["show_more"].format(left=360))
        assert audit["runs_requests"] == [(100, 0)], audit["runs_requests"]
        expect(page.locator('#runlist .runitem[data-run-id="run-050"]')).to_be_focused()
        _expect_only_the_list_to_scroll(page)

        # 2nd Show more: 150 rows, button updates to 310 older, focus moves to first new row (run-100).
        audit["runs_requests"].clear()
        more_btn.click()
        expect(run_items).to_have_count(150)
        expect(more_btn).to_have_text(copy["show_more"].format(left=310))
        assert audit["runs_requests"] == [(150, 0)], audit["runs_requests"]
        expect(page.locator('#runlist .runitem[data-run-id="run-100"]')).to_be_focused()

        # Search for "  hyperloop " (only past offset 200): loads 200,0 -> 200,200 -> 200,400.
        search = page.locator("#run-search")
        search_status = page.locator("#run-search-status")
        expect(search).to_be_visible()
        audit["runs_requests"].clear()
        search.fill("  hyperloop ")
        expect(run_items).to_have_count(2)
        expect(search_status).to_have_text(copy["search_many"].format(count=2))
        assert audit["runs_requests"] == [(200, 0), (200, 200), (200, 400)], audit["runs_requests"]
        expect(run_items.nth(0)).to_contain_text(HYPERLOOP_PRIMARY_TOPIC)
        expect(run_items.nth(1)).to_contain_text(HYPERLOOP_OLDER_TOPIC)

        # Full-width letters and doubled spaces find the same topics, and no-match announces cleanly.
        search.fill("ｈｙｐｅｒｌｏｏｐ")
        expect(run_items).to_have_count(2)
        expect(search_status).to_have_text(copy["search_many"].format(count=2))

        search.fill("hyperloop  for")
        expect(run_items).to_have_count(1)
        expect(search_status).to_have_text(copy["search_one"])

        search.fill("zzz-nothing")
        expect(run_items).to_have_count(0)
        expect(search_status).to_have_text(copy["no_match"])

        # Pressing Escape in the search box clears it and restores the 150 rows previously shown.
        audit["runs_requests"].clear()
        search.press("Escape")
        expect(search).to_have_value("")
        expect(run_items).to_have_count(150)
        expect(search_status).to_have_text("")
        expect(more_btn).to_have_text(copy["show_more"].format(left=310))
        assert audit["runs_requests"] == [(150, 0)], audit["runs_requests"]

        # Fail reads from offset 200 during search "older": 200,0 + 200,200 (503) -> error + Try again.
        audit["runs_requests"].clear()
        state["fail_from"] = 200
        search.fill("older")
        failed = page.locator("#runlist .runlist__failed")
        retry_btn = page.locator("#runlist .runlist__retry")
        expect(failed).to_be_visible()
        expect(failed).to_contain_text(copy["read_failed"])
        expect(retry_btn).to_have_text(copy["retry"])
        assert audit["runs_requests"] == [(200, 0), (200, 200)], audit["runs_requests"]

        # Let reads succeed again and click Try again -> loads all 3 pages and shows the 1 match.
        audit["runs_requests"].clear()
        state["fail_from"] = None
        retry_btn.click()
        expect(run_items).to_have_count(1)
        expect(run_items.first).to_contain_text(HYPERLOOP_OLDER_TOPIC)
        expect(failed).to_be_hidden()
        assert audit["runs_requests"] == [(200, 0), (200, 200), (200, 400)], audit["runs_requests"]

        search.press("Escape")
        expect(run_items).to_have_count(150)
        _expect_the_last_days_marked(page, copy["deleted_after"])

        # Search terms never leak into any request URL, query string, or body.
        leaked = [
            (method, req_url)
            for method, req_url, body in audit["all_requests"]
            if re.search(r"hyperloop|older", f"{req_url}\n{body}", re.IGNORECASE)
        ]
        assert not leaked, f"Search words leaked into requests: {leaked!r}"
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - capture diagnostic screenshot before propagating assertion failure
        capture_failure(page, {"locale": locale, "phone": phone, "audit": audit})
        raise
    finally:
        context.close()
    return audit


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path.startswith("/api/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "No API exists in the history fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            _journey(browser, base, "en-US", phone=False)
            _journey(browser, base, "zh-CN", phone=True)
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({
        "status": "passed",
        "browser": "chromium",
        "languages": ["en-US", "zh-CN"],
        "history_total": TOTAL_RUNS,
        "phone_width": PHONE["width"],
        "api_requests_reaching_server": len(reached_server),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
