"""Real Chromium composer journey with browser-fulfilled paid-operation stubs.

The server exposes static assets only, never the production paid endpoints.
Every API request is intercepted, every unexpected request fails the audit,
and delayed responses exercise the actual DOM, fetch client and event handlers.
This complements, rather than relaxes, the read-only browser_smoke contract.
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.browser_language import SMOKE_LOCALE
from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.landing_reads import answer_landing_read
from e2e.smoke_report import capture_failure
from e2e.receipt_journey import AUXILIARY_FIXTURE, receipt_journey


def _wait_requests(page: Page, requests: list[Route], count: int) -> None:
    deadline = time.monotonic() + 5
    while len(requests) < count and time.monotonic() < deadline:
        page.wait_for_timeout(10)  # Pump intercepted browser events until the condition holds.
    assert len(requests) == count, f"Expected {count} requests, observed {len(requests)}"


def _json(route: Route, value: dict, *, status: int = 200, code: str | None = None) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(value),
                  headers={"X-Error-Code": code} if code else {})


def _check_one_paper_button(page: Page, name: str) -> None:
    """The browser's accessibility tree has one button for a paper (#1389).

    The file control behind it was a second one, with the browser's own words
    ("Choose File") instead of a name in the language of the page.
    """
    session = page.context.new_cdp_session(page)
    try:
        def node(selector: str) -> str:
            found = session.send("Runtime.evaluate", {"expression": f"document.querySelector('{selector}')"})
            return found["result"]["objectId"]

        form = session.send("Accessibility.queryAXTree", {"objectId": node("#compose-form"), "role": "button"})
        control = session.send(
            "Accessibility.getPartialAXTree", {"objectId": node("#pdf-input"), "fetchRelatives": False},
        )
    finally:
        session.detach()
    names = [button["name"]["value"] for button in form["nodes"] if not button["ignored"]]
    # Its name goes on with the hint inside the button, so only the start is compared.
    assert sum(label.startswith(name) for label in names) == 1, f"Buttons in the form: {names}"
    assert control["nodes"][0]["ignored"], f"The file control is a button of its own: {names}"


def _history_generation_journey(browser, base: str) -> int:
    """Late successful history replies cannot cross login or view generations."""
    context = browser.new_context(locale=SMOKE_LOCALE)
    held, unexpected, errors = [], [], []
    hold = False
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def history(label):
        return {"runs": [{"run_id": label, "topic": label, "state": "completed"}]}

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc or request.method != "GET":
            unexpected.append(request.url)
            route.abort()
        elif url.path == "/api/access/check":
            accepted = request.headers.get("x-access-code") in {"fixture-A", "fixture-B"}
            _json(route, {"ok": accepted}, status=200 if accepted else 401)
        elif url.path == "/api/runs":
            if hold and request.headers.get("x-access-code") == "fixture-A":
                held.append(route)
            else:
                _json(route, history(request.headers.get("x-access-code", "none")))
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "max_concurrent": 5})
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            unexpected.append(url.path)
            route.abort()

    def fulfill(index, label):
        # Response.finished() in the installed Playwright leaves a losing
        # target-close task alive. The request-finished event proves receipt
        # without orphaning that task or ignoring its later close warning.
        with page.expect_request_finished(lambda request: request.url == held[index].request.url):
            _json(held[index], history(label))
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    context.route("**/*", intercept)
    try:
        page.goto(base)
        page.locator("#gate-input").fill("fixture-A")
        page.locator("#gate-submit").click()
        expect(page.locator("#runlist")).to_contain_text("fixture-A")
        hold = True
        for count in (1, 2):
            page.locator("#new-run-btn").click()
            _wait_requests(page, held, count)
        fulfill(1, "current-view")
        expect(page.locator("#runlist")).to_contain_text("current-view")
        fulfill(0, "obsolete-view")
        expect(page.locator("#runlist")).to_contain_text("current-view")
        expect(page.locator("#runlist")).not_to_contain_text("obsolete-view")

        page.locator("#new-run-btn").click()
        _wait_requests(page, held, 3)
        # Model another tab's selection, forcing the shipped same-page logout
        # fallback instead of relying on reload to destroy old async callbacks.
        page.evaluate("localStorage.setItem('access-code','fixture-B')")
        page.locator("#code-exit").click()
        expect(page.locator("#gate")).to_be_visible()
        expect(page.locator("#runlist .runitem")).to_have_count(0)
        page.locator("#gate-input").fill("fixture-B")
        page.locator("#gate-submit").click()
        expect(page.locator("#runlist")).to_contain_text("fixture-B")
        fulfill(2, "old-identity-capability")
        expect(page.locator("#runlist")).to_contain_text("fixture-B")
        expect(page.locator("#runlist")).not_to_contain_text("old-identity-capability")
        assert not errors, errors
        assert not unexpected, unexpected
        return len(held)
    finally:
        context.close()


def _access_identity_journey(browser, base: str) -> int:
    """A real second tab cannot relabel a PDF/run/resume or erase a newer login."""
    context = browser.new_context(locale=SMOKE_LOCALE)
    posts, held_reads, unexpected, errors = [], [], [], []
    hold_history = False
    run_id = "20260908T000000Z-cccccccccccccccccccccccccccccccc"
    child_id = "20260908T000001Z-dddddddddddddddddddddddddddddddd"

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            unexpected.append(request.url)
            route.abort()
        elif request.method == "POST" and url.path in {
            "/api/papers", "/api/runs", f"/api/runs/{run_id}/resume",
        }:
            posts.append(route)
        elif request.method != "GET":
            unexpected.append(f"{request.method} {url.path}")
            route.abort()
        elif url.path == "/api/access/check":
            accepted = request.headers.get("x-access-code") in {"fixture-A", "fixture-B"}
            _json(route, {"ok": accepted}, status=200 if accepted else 401)
        elif url.path == "/api/runs":
            if hold_history and request.headers.get("x-access-code") == "fixture-A":
                held_reads.append(route)
            else:
                _json(route, {"runs": []})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "max_concurrent": 5})
        elif url.path in {f"/api/runs/{run_id}/progress", f"/api/runs/{child_id}/progress"}:
            parent = url.path == f"/api/runs/{run_id}/progress"
            _json(route, {"run_id": run_id if parent else child_id, "topic": "Identity fixture",
                          "state": "failed" if parent else "completed", "stage": "Done",
                          "steps": [], "artifacts": [], "elapsed_seconds": 0,
                          "checkpointing": {"committed_nodes": ["retrieval"]} if parent else None})
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            unexpected.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    a, b = context.new_page(), context.new_page()
    for tab in (a, b):
        tab.on("pageerror", lambda error: errors.append(str(error)))

    def login(tab: Page, code: str) -> None:
        expect(tab.locator("#gate")).to_be_visible()
        tab.locator("#gate-input").fill(code)
        tab.locator("#gate-submit").click()
        expect(tab.locator("#gate")).to_be_hidden()
        expect(tab.locator("#code-badge")).to_be_visible()

    try:
        a.goto(base)
        login(a, "fixture-A")
        a.locator("#topic").fill("Identity A attached topic")
        a.locator("#pdf-input").set_input_files({
            "name": "identity.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-fixture",
        })
        _wait_requests(a, posts, 1)
        assert posts[0].request.headers["x-access-code"] == "fixture-A"
        b.goto(base)
        expect(b.locator("#code-badge")).to_be_visible()
        b.locator("#code-exit").click()
        login(b, "fixture-B")
        _json(posts[0], {"paper_id": "paper-A", "title": "Paper owned by A"})
        expect(a.locator("#attachment")).to_contain_text("Paper owned by A")
        a.locator("#run-btn").click()
        _wait_requests(a, posts, 2)
        assert posts[1].request.headers["x-access-code"] == "fixture-A"
        assert posts[1].request.post_data_json["paper_id"] == "paper-A"
        assert "llm_api_key" not in posts[1].request.post_data_json
        _json(posts[1], {"run_id": run_id, "topic": "Identity fixture"}, status=202)
        expect(a.locator("#run-pill")).to_have_text("failed")
        a.locator(f'[data-resume-run="{run_id}"]').click()
        _wait_requests(a, posts, 3)
        assert posts[2].request.headers["x-access-code"] == "fixture-A"
        _json(posts[2], {"run_id": child_id, "topic": "Identity fixture"}, status=202)
        expect(a.locator("#run-pill")).to_have_text("completed")

        # Hold an actual shipped-client read, then deliver a 401 after B's
        # login. A's logout must not reload and accidentally adopt B either.
        hold_history = True
        a.evaluate("""() => { window.rejectedRead = false;
            import('/static/js/api.js').then(api => api.listRuns())
                .catch(() => { window.rejectedRead = true; }); }""")
        _wait_requests(a, held_reads, 1)
        _json(held_reads[0], {"detail": "Fixture expired A"}, status=401)
        a.wait_for_function("window.rejectedRead === true")
        assert b.evaluate("localStorage.getItem('access-code') === 'fixture-B'")
        a.locator("#code-exit").click()
        expect(a.locator("#gate")).to_be_visible()
        expect(a.locator("#storage-notice")).to_contain_text("Another tab changed")
        expect(a.locator("#topic")).to_have_value("")
        expect(a.locator("#attachment")).to_be_hidden()
        hold_history = False
        login(a, "fixture-A")
        a.locator("#topic").fill("Explicit new A selection")
        a.locator("#run-btn").click()
        _wait_requests(a, posts, 4)
        assert posts[3].request.headers["x-access-code"] == "fixture-A"
        assert posts[3].request.post_data_json["paper_id"] is None
        _json(posts[3], {"detail": "Fixture rejection"}, status=422)
        expect(a.locator("#run-btn")).to_be_enabled()
        b.locator("#topic").fill("B remains B despite the new A login")
        b.locator("#run-btn").click()
        _wait_requests(b, posts, 5)
        assert posts[4].request.headers["x-access-code"] == "fixture-B"
        _json(posts[4], {"detail": "Fixture rejection"}, status=422)
        expect(b.locator("#run-btn")).to_be_enabled()
        assert not unexpected, unexpected
        assert not errors, errors
        return len(posts)
    finally:
        context.close()


def _paid_refresh_journey(browser, base: str) -> int:
    """Exercise each operation in an isolated tab session, without providers."""
    return sum(_paid_refresh_case(browser, base, operation) for operation in ("run", "pdf", "resume"))


def _paid_refresh_case(browser, base: str, operation: str) -> int:
    """Forced reload loses JS locks, not the warning; all POSTs are intercepted."""
    context = browser.new_context(locale=SMOKE_LOCALE)
    posts: list[Route] = []
    faults: list[str] = []
    run_id = "20260908T000000Z-cccccccccccccccccccccccccccccccc"
    accept_confirmation = True

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            faults.append("External request")
            route.abort()
        elif request.method == "POST" and url.path in {
            "/api/runs", "/api/papers", f"/api/runs/{run_id}/resume",
        }:
            posts.append(route)  # Held across refresh; never sent to the server.
        elif request.method != "GET":
            faults.append(f"Unexpected method: {request.method}")
            route.abort()
        elif url.path == "/api/access/check":
            _json(route, {"ok": True})
        elif url.path == "/api/runs":
            _json(route, {"runs": []})
        elif url.path == f"/api/runs/{run_id}/progress":
            _json(route, {"run_id": run_id, "topic": "Refresh parent", "state": "failed",
                "stage": "Failed", "steps": [], "artifacts": [], "elapsed_seconds": 0,
                "checkpointing": {"committed_nodes": ["retrieval"]}})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 5})
        elif url.path == f"/run/{run_id}":
            route.fulfill(path=str(PROJECT_ROOT / "web/index.html"), content_type="text/html")
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            faults.append(f"Unexpected path: {url.path}")
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.on("pageerror", lambda error: faults.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept() if accept_confirmation else dialog.dismiss())
    try:
        page.goto(f"{base}/run/{run_id}" if operation == "resume" else base)
        if operation == "resume":
            page.locator("[data-resume-run]").click()
        elif operation == "pdf":
            page.locator("#pdf-input").set_input_files({
                "name": "refresh.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-refresh"})
        else:
            page.locator("#topic").fill("Offline forced reload assessment")
            page.locator("#run-btn").click()
        _wait_requests(page, posts, 1)
        assert page.evaluate("sessionStorage.getItem('paid-request-unconfirmed-v1')") == "unconfirmed"
        page.reload()  # Accept beforeunload; the original fetch is still unacknowledged.
        posts[0].abort()  # Drain the orphaned interception after the document was replaced.
        expect(page.locator("#paid-receipt-message")).to_contain_text("unconfirmed outcome")
        if operation == "resume":
            expect(page.locator("[data-resume-run]")).to_be_disabled()
            page.locator("[data-resume-run]").evaluate("el => el.dispatchEvent(new Event('click'))")
        page.locator("#new-run-btn").click()
        page.locator("#topic").fill("Repeated after refresh")
        expect(page.locator("#run-btn")).to_be_disabled()
        expect(page.locator("#attach-btn")).to_be_disabled()
        page.locator("#compose-form").evaluate("form => form.requestSubmit()")
        page.locator("#pdf-input").set_input_files({
            "name": "repeat.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-repeat"})
        expect(page.locator("#toasts")).to_contain_text("unconfirmed outcome")
        assert len(posts) == 1, "Reload/programmatic events cannot silently repeat paid work"
        accept_confirmation = False
        page.locator("#paid-receipt-ack").click()
        expect(page.locator("#run-btn")).to_be_disabled()
        accept_confirmation = True
        page.locator("#paid-receipt-ack").click()
        expect(page.locator("#run-btn")).to_be_enabled()
        assert len(posts) == 1, "Acknowledgement is not a retry or cancellation"
        page.locator("#run-btn").click()
        _wait_requests(page, posts, 2)
        _json(posts[1], {"detail": "Explicit fixture rejection"}, status=422)
        # Acknowledging the risk clears the warning, not the prior request's
        # recoverable identity. Keep read-only lookup available after reload.
        expect(page.locator("#paid-receipt-message")).to_have_text("")
        expect(page.locator("#paid-receipt-lookup")).to_be_visible()
        page.reload()
        expect(page.locator("#paid-receipt-message")).to_have_text("")
        expect(page.locator("#paid-receipt-lookup")).to_be_visible()
        assert not faults, faults
        return len(posts)
    finally:
        context.close()


def _offline_paid_journey(browser, base: str) -> int:
    """Offline before dispatch sends nothing, leaves no mark, and works once online."""
    return sum(
        _offline_paid_case(browser, base, operation, language)
        for operation, language in (
            ("run", "English"),
            ("pdf", "Simplified Chinese"),
            ("resume", "English"),
        )
    )


def _offline_paid_case(browser, base: str, operation: str, language: str) -> int:
    """Exercise navigator.onLine === false across all three paid actions."""
    context = browser.new_context(locale=SMOKE_LOCALE)
    posts: list[Route] = []
    faults: list[str] = []
    run_id = "20260908T000000Z-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    expected = (
        "Cannot reach the server. Check your connection and try again."
        if language == "English"
        else "连接不上服务器，请检查网络后重试。"
    )

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            faults.append("External request")
            route.abort()
        elif request.method == "POST" and url.path in {
            "/api/runs", "/api/papers", f"/api/runs/{run_id}/resume",
        }:
            posts.append(route)
        elif request.method != "GET":
            faults.append(f"Unexpected method: {request.method}")
            route.abort()
        elif url.path == "/api/access/check":
            _json(route, {"ok": True})
        elif url.path == "/api/runs":
            _json(route, {"runs": []})
        elif url.path == f"/api/runs/{run_id}/progress":
            _json(route, {"run_id": run_id, "topic": "Offline parent", "state": "failed",
                "stage": "Failed", "steps": [], "artifacts": [], "elapsed_seconds": 0,
                "checkpointing": {"committed_nodes": ["retrieval"]}})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 5})
        elif url.path == f"/run/{run_id}":
            route.fulfill(path=str(PROJECT_ROOT / "web/index.html"), content_type="text/html")
        elif answer_landing_read(route):
            pass
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            faults.append(f"Unexpected path: {url.path}")
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.on("pageerror", lambda error: faults.append(str(error)))
    pdf = {"name": "offline.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-offline"}
    try:
        page.goto(f"{base}/run/{run_id}" if operation == "resume" else base)
        if language != "English":
            page.locator("#ui-lang").select_option(language)
        if operation == "run":
            page.locator("#topic").fill("Offline assessment topic")
            page.locator("#language").select_option("French")
            page.locator("#profile").select_option("clean_tech")
            page.locator("#pdf-input").set_input_files({
                "name": "keep.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-keep",
            })
            _wait_requests(page, posts, 1)
            _json(posts[0], {"paper_id": "keep-paper", "title": "Keep this paper"})
            expect(page.locator("#attachment")).to_contain_text("Keep this paper")
        elif operation == "pdf":
            page.locator("#topic").fill("Offline paper topic")
            page.locator("#language").select_option("French")
            page.locator("#profile").select_option("clean_tech")
        else:
            expect(page.locator(f'[data-resume-run="{run_id}"]')).to_be_enabled()

        before = len(posts)
        context.set_offline(True)
        page.wait_for_function("() => navigator.onLine === false")
        if operation == "resume":
            page.locator(f'[data-resume-run="{run_id}"]').click()
        elif operation == "pdf":
            page.locator("#pdf-input").set_input_files(pdf)
        else:
            page.locator("#run-btn").click()

        expect(page.locator("#toasts .toast").last).to_have_text(expected)
        expect(page.locator("#paid-receipt-notice")).to_be_hidden()
        expect(page.locator("#paid-receipt-message")).to_have_text("")
        assert page.evaluate(
            "() => [sessionStorage.getItem('paid-request-unconfirmed-v1'), sessionStorage.getItem('paid-receipt-keys-v1')]"
        ) == [None, None]
        page.wait_for_timeout(30)
        assert len(posts) == before, "Offline attempt must not send a request"
        if operation == "run":
            expect(page.locator("#run-btn")).to_be_enabled()
            expect(page.locator("#topic")).to_have_value("Offline assessment topic")
            expect(page.locator("#language")).to_have_value("French")
            expect(page.locator("#profile")).to_have_value("clean_tech")
            expect(page.locator("#attachment")).to_contain_text("Keep this paper")
        elif operation == "pdf":
            expect(page.locator("#attach-btn")).to_be_enabled()
            expect(page.locator("#attach-btn")).not_to_have_attribute("aria-disabled", "true")
            expect(page.locator("#topic")).to_have_value("Offline paper topic")
            expect(page.locator("#language")).to_have_value("French")
            expect(page.locator("#profile")).to_have_value("clean_tech")
            expect(page.locator("#attachment")).to_be_hidden()
        else:
            expect(page.locator(f'[data-resume-run="{run_id}"]')).to_be_enabled()

        context.set_offline(False)
        page.wait_for_function("() => navigator.onLine === true")
        if operation == "resume":
            page.locator(f'[data-resume-run="{run_id}"]').click()
        elif operation == "pdf":
            page.locator("#pdf-input").set_input_files(pdf)
        else:
            page.locator("#run-btn").click()
        _wait_requests(page, posts, before + 1)
        expected_path = (
            "/api/runs" if operation == "run"
            else "/api/papers" if operation == "pdf"
            else f"/api/runs/{run_id}/resume"
        )
        assert urlsplit(posts[-1].request.url).path == expected_path
        _json(posts[-1], {"detail": "Explicit fixture rejection"}, status=422)
        if operation == "resume":
            expect(page.locator(f'[data-resume-run="{run_id}"]')).to_be_enabled()
        elif operation == "pdf":
            expect(page.locator("#attach-btn")).to_be_enabled()
        else:
            expect(page.locator("#run-btn")).to_be_enabled()
        assert len(posts) == before + 1
        assert not faults, faults
        return len(posts)
    finally:
        context.close()


def _plan_preview_journey(browser, base: str) -> int:
    """A code holder confirms or edits the planner's reading before a run.

    The run POST carries exactly the confirmed plan; an unresolved topic
    never reaches it; a refused preview falls back to a plain run.
    """
    context = browser.new_context(locale=SMOKE_LOCALE)
    previews, posts, unexpected, errors = [], [], [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            unexpected.append(request.url)
            route.abort()
        elif request.method == "POST" and url.path == "/api/plan":
            previews.append(route)
        elif request.method == "POST" and url.path == "/api/runs":
            posts.append(route)  # Never continue to an ASGI paid endpoint.
        elif request.method != "GET":
            unexpected.append(f"{request.method} {url.path}")
            route.abort()
        elif url.path == "/api/access/check":
            accepted = request.headers.get("x-access-code") == "fixture-A"
            _json(route, {"ok": True, "plan_preview": True} if accepted else {"detail": "code required"},
                  status=200 if accepted else 401)
        elif url.path == "/api/runs":
            _json(route, {"runs": []})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "max_concurrent": 5})
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            unexpected.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    try:
        page.goto(base)
        page.locator("#gate-input").fill("fixture-A")
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()
        topic, run, panel = page.locator("#topic"), page.locator("#run-btn"), page.locator("#plan-panel")

        # Confirm an edited reading: the POST carries exactly what was shown.
        topic.fill("we want to assess hyperloop commercial potential")
        run.click()
        _wait_requests(page, previews, 1)
        assert previews[0].request.post_data_json == {"topic": "we want to assess hyperloop commercial potential"}
        expect(run).to_be_disabled()
        _json(previews[0], {"resolved": True, "search_topic": "hyperloop transportation system",
                            "aliases": ["vacuum tube maglev train", "evacuated tube transport"],
                            "components": []})
        expect(panel).to_be_visible()
        expect(page.locator("#plan-topic")).to_have_value("hyperloop transportation system")
        assert not posts, "Previewing must not start a run"
        topic.press("Enter")  # Same topic: focus the panel, do not read it again.
        page.wait_for_timeout(30)
        assert len(previews) == 1
        panel.locator(".plan-chip").first.locator("button").click()
        expect(panel.locator(".plan-chip")).to_have_text(["evacuated tube transport×"])
        # The lists follow the phrase as it is edited, as Start will read it, and
        # the field is not redrawn: it is the same node, still focused, and typing
        # and an input method's composition go on in it from where the caret was.
        field = page.locator("#plan-topic")
        field.evaluate("(el) => { el.dataset.sameNode = 'yes'; }")
        scroll = page.evaluate("() => [scrollX, scrollY]")
        field.fill("evacuated tube transport")  # equal to the alias that is left
        expect(panel.locator(".plan-chip")).to_have_count(0)
        expect(panel.locator("[data-plan-group=aliases]")).to_have_count(0)
        field.evaluate("(el) => el.setSelectionRange(8, 8)")
        page.keyboard.type("s")  # "evacuatesd tube transport": no longer equal
        expect(panel.locator(".plan-chip")).to_have_text(["evacuated tube transport×"])
        assert field.evaluate("(el) => [el.selectionStart, el.selectionEnd]") == [9, 9]
        page.keyboard.press("Backspace")
        expect(panel.locator(".plan-chip")).to_have_count(0)
        assert field.evaluate("(el) => [el.selectionStart, el.selectionEnd]") == [8, 8]
        field.fill("evacuated tube")
        expect(panel.locator(".plan-chip")).to_have_text(["evacuated tube transport×"])
        # Composing the rest, as an input method does: the phrase equals the alias
        # while the text is only composed, and the composition is not cut short.
        ime = context.new_cdp_session(page)
        ime.send("Input.imeSetComposition", {"text": " transport", "selectionStart": 10, "selectionEnd": 10})
        expect(field).to_have_value("evacuated tube transport")
        expect(panel.locator(".plan-chip")).to_have_count(0)
        ime.send("Input.imeSetComposition", {"text": " transports", "selectionStart": 11, "selectionEnd": 11})
        expect(panel.locator(".plan-chip")).to_have_text(["evacuated tube transport×"])
        ime.send("Input.imeSetComposition", {"text": " transport", "selectionStart": 10, "selectionEnd": 10})
        expect(panel.locator(".plan-chip")).to_have_count(0)
        ime.send("Input.insertText", {"text": " transport"})  # commits the composition
        expect(field).to_have_value("evacuated tube transport")
        expect(panel.locator(".plan-chip")).to_have_count(0)
        assert field.evaluate("(el) => el.dataset.sameNode") == "yes", "The phrase field was redrawn"
        assert field.evaluate("(el) => el === document.activeElement"), "The phrase field lost focus"
        assert page.evaluate("() => [scrollX, scrollY]") == scroll, "The page scrolled while typing"
        field.fill("hyperloop transportation system")
        expect(panel.locator(".plan-chip")).to_have_text(["evacuated tube transport×"])
        # A phrase the run would not search starts nothing: the worker stops
        # on it (topic_not_translated), and the stop counts as the day's run.
        page.locator("#plan-topic").fill("超级高铁")
        page.locator("#plan-start").click()
        expect(page.locator("#toasts .toast").last).to_contain_text("a phrase in another script is not searched")
        assert not posts, "A search phrase in another script must not start a run"
        page.locator("#plan-topic").fill("  hyperloop   ")
        page.locator("#plan-start").click()
        _wait_requests(page, posts, 1)
        assert posts[0].request.post_data_json["search_plan"] == {
            "search_topic": "hyperloop", "aliases": ["evacuated tube transport"], "components": []}
        assert posts[0].request.post_data_json["topic"] == "we want to assess hyperloop commercial potential"
        _json(posts[0], {"detail": "Fixture rejection"}, status=422)
        expect(page.locator("#plan-start")).to_be_enabled()

        # Editing the topic retires the old reading; an unresolved one cannot start.
        topic.fill("the thing our team is working on")
        expect(panel).to_be_hidden()
        run.click()
        _wait_requests(page, previews, 2)
        _json(previews[1], {"resolved": False, "search_topic": "", "aliases": [], "components": []})
        expect(panel).to_contain_text("No technology or research subject")
        expect(page.locator("#plan-start")).to_have_count(0)
        page.locator("#plan-edit").click()
        expect(panel).to_be_hidden()

        # A refused preview falls back to a run that plans for itself.
        topic.fill("sodium-ion batteries for grid storage")
        run.click()
        _wait_requests(page, previews, 3)
        _json(previews[2], {"detail": "20 topic previews already used today"}, status=429,
              code="plan_preview_limit")
        expect(panel).to_contain_text("previews are used up")
        page.locator("#plan-start").click()
        _wait_requests(page, posts, 2)
        assert "search_plan" not in posts[1].request.post_data_json
        _json(posts[1], {"detail": "Fixture rejection"}, status=422)
        expect(run).to_be_enabled()
        assert not errors, errors
        assert not unexpected, unexpected
        return len(posts)
    finally:
        context.close()


def _plan_wait_journey(browser, base: str) -> int:
    """The preview's wait is counted each second; past the usual range it can be cancelled.

    On 2026-11-27 a preview took 55-60 s and said only "Reading the topic…".
    The page's clock is Playwright's, paused, so a minute passes when the
    journey says so. Cancel must abort the request itself, leave a start
    without the preview, and ask for nothing paid. A reading that comes back
    puts beside the start button how long a run takes and the day's run it
    uses, with the server's count; and on a phone the note fits the width.
    """
    context = browser.new_context(locale=SMOKE_LOCALE)
    previews, posts, unexpected, errors, aborted = [], [], [], [], []
    quota_reads = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("requestfailed", lambda request: aborted.append(request.failure)
            if urlsplit(request.url).path == "/api/plan" else None)

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            unexpected.append(request.url)
            route.abort()
        elif request.method == "POST" and url.path == "/api/plan":
            previews.append(route)
        elif request.method == "POST" and url.path == "/api/runs":
            posts.append(route)  # Never continue to an ASGI paid endpoint.
        elif request.method != "GET":
            unexpected.append(f"{request.method} {url.path}")
            route.abort()
        elif url.path == "/api/access/check":
            _json(route, {"ok": True, "plan_preview": True, "daily_quota": True}
                  if request.headers.get("x-access-code") == "fixture-A" else {"detail": "code required"},
                  status=200 if request.headers.get("x-access-code") == "fixture-A" else 401)
        elif url.path == "/api/quota":
            quota_reads.append(url.path)
            _json(route, {"limit": 3, "used": 1, "remaining": 2, "resets_at": "2026-12-01T00:00:00+00:00"})
        elif url.path == "/api/runs":
            _json(route, {"runs": []})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "max_concurrent": 5})
        elif answer_landing_read(route):
            pass
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            unexpected.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    try:
        page.clock.install()
        page.goto(base)
        page.locator("#gate-input").fill("fixture-A")
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()
        # From here the page's clock moves only when the journey moves it.
        page.clock.pause_at(page.evaluate("Date.now()") + 1000)
        topic, run, wait = page.locator("#topic"), page.locator("#run-btn"), page.locator("#plan-wait")
        topic.fill("hyperloop for regional freight")
        run.click()
        _wait_requests(page, previews, 1)
        expect(wait).to_have_text("Waiting 0 s · usually within 60 s")
        for seconds in (1, 2, 3):
            page.clock.run_for(1000)
            expect(wait).to_have_text(f"Waiting {seconds} s · usually within 60 s")
        expect(page.locator("#plan-cancel")).to_have_count(0)
        page.clock.run_for(57_000)
        expect(wait).to_have_text("Waiting 60 s · usually within 60 s")
        expect(page.locator("#plan-cancel")).to_have_count(0)
        page.clock.run_for(1000)
        expect(wait).to_have_text("Waiting 61 s, longer than the usual 60 s. "
                                  "The topic is still being read: keep waiting, or cancel.")
        page.locator("#plan-cancel").click()
        expect(page.locator("#plan-panel")).to_contain_text("Preview cancelled; it uses none of today's runs.")
        expect(wait).to_have_count(0)
        deadline = time.monotonic() + 5
        while not aborted and time.monotonic() < deadline:
            page.wait_for_timeout(10)
        assert aborted and "ABORTED" in aborted[0].upper(), f"the preview request was not aborted: {aborted}"
        try:
            previews[0].abort()  # Drain the interception the page has walked away from.
        except PlaywrightError:
            pass
        expect(page.locator("#plan-start")).to_have_text("Start without a preview")
        expect(page.locator("#plan-start-quota")).to_have_text("Uses 1 of today's runs (2 left now)")
        expect(page.locator("#plan-start-time")).to_have_count(0)
        expect(run).to_be_enabled()
        assert not posts, "Cancelling a preview starts nothing"

        # Asked again, the topic is read again, and this time it answers.
        run.click()
        _wait_requests(page, previews, 2)
        expect(wait).to_have_text("Waiting 0 s · usually within 60 s")
        # In Chinese too, said again at once when the language changes. Until
        # 2026-11-30 it gave a usual range of 10-60 s; production answered in 2 s.
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(wait).to_have_text("已等待 0 秒 · 通常 60 秒内")
        page.clock.run_for(61_000)
        expect(wait).to_have_text("已等待 61 秒，超过通常的 60 秒。仍在处理，可以继续等，也可以取消。")
        expect(page.locator("#plan-cancel")).to_have_text("取消预览")
        page.locator("#ui-lang").select_option("English")
        expect(wait).to_have_text("Waiting 61 s, longer than the usual 60 s. "
                                  "The topic is still being read: keep waiting, or cancel.")
        _json(previews[1], {
            "planned": True, "resolved": True, "search_topic": "hyperloop freight transport",
            "aliases": ["vacuum tube cargo transport"], "components": [],
            # The midpoint (1,845 s), not only the upper end, exceeds the limit.
            "run_eta": {"remaining_seconds": 1845, "low_seconds": 1700, "high_seconds": 1990, "basis_runs": 19,
                        "basis": "stages", "overdue": False, "few_sample_stages": ["review"]},
            "time_limit_seconds": 1800, "report_language": "English"})
        expect(page.locator("#plan-topic")).to_have_value("hyperloop freight transport")
        # The report's language, before the start: one press reaches the menu, and
        # what is chosen there is named without another preview (#1314).
        said = page.locator("#plan-language > span")
        expect(said).to_have_text("The report will be written in English.")
        page.locator("#plan-language-change").click()
        expect(page.locator("#language")).to_be_focused()
        page.keyboard.press("Escape")
        page.locator("#language").select_option("German")
        expect(said).to_have_text("The report will be written in German.")
        # No decision context: an orientation brief, and one press reaches the first starred field (#1781).
        expect(page.locator("#plan-decision > span")).to_have_text(
            "The report will be an orientation brief, with no GO / NO-GO.")
        page.locator("#plan-decision-add").click()
        expect(page.locator("#decision-asset")).to_be_focused()
        page.locator("#decision-asset").fill("a")
        page.locator("#decision-application").fill("b")
        page.locator("#decision-owner").fill("c")
        page.locator("#decision-type").fill("d")
        expect(page.locator("#plan-decision > span")).to_have_text(
            "The report may give a GO / NO-GO for your decision, bounded by its evidence.")
        expect(page.locator("#plan-decision-add")).to_have_count(0)
        expect(wait).to_have_count(0)
        expect(page.locator("#plan-start-time")).to_have_text(
            "Takes about 28–34 min (few runs here have finished these steps yet, so the range is widened)"
            " · Going by past runs, this run may come close to the 30-minute limit")
        expect(page.locator("#plan-start-quota")).to_have_text("Uses 1 of today's runs (2 left now)")
        assert len(quota_reads) >= 3, f"each preview reads the day's count again: {quota_reads}"
        # The same words in Chinese, from the same reply.
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(page.locator("#plan-start-time")).to_have_text(
            "预计用时约 28–34 分钟（本站完成过这些步骤的运行还少，区间已放宽） · 按以往的运行估计，可能接近 30 分钟时限")
        expect(page.locator("#plan-start-quota")).to_have_text("使用 1 次今日额度（当前剩 2 次）")
        expect(said).to_have_text("报告将用德文撰写。")
        # A phone: the note goes under the buttons, and nothing is wider than the screen.
        page.set_viewport_size({"width": 375, "height": 812})
        note, start = page.locator("#plan-start-note").bounding_box(), page.locator("#plan-start").bounding_box()
        assert note["y"] >= start["y"] + start["height"] - 1, (note, start)
        widths = page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]")
        assert widths[0] <= widths[1], f"the page scrolls sideways at phone width: {widths}"
        assert not posts, "Nothing was started"
        assert len(previews) == 2, "Another language asks for no new preview"
        assert not errors, errors
        assert not unexpected, unexpected
        return len(previews)
    finally:
        context.close()


# Each field of the decision context as it is drawn: where it starts, how wide
# it is, and how far its top is below the end of its label's words.
_CONTEXT_FIELDS = """() => [...document.querySelectorAll("#decision-context .decision-context__grid label")]
    .map((label) => {
        const field = label.querySelector("input, textarea, select");
        const box = field.getBoundingClientRect();
        return { id: field.id, left: box.left, width: box.width,
                 below: box.top - label.querySelector("span").getBoundingClientRect().bottom };
    })"""


def _check_context_fields(page: Page, state: str, widths: tuple[int, ...]) -> None:
    """Fields stand under their labels, in one column up to 640 px (#1418).

    The counters under the fields share a class with the counter in the bar
    below the topic. A phone rule for that one gave each label columns of its
    own, and the fields stood beside the labels.
    """
    for width in widths:
        page.set_viewport_size({"width": width, "height": 844})
        fields = page.evaluate(_CONTEXT_FIELDS)
        where = f"{state}, {width} px: {fields}"
        assert len(fields) == 9 and all(field["width"] > 0 for field in fields), f"All fields are shown: {where}"
        assert all(field["below"] >= 0 for field in fields), f"Each field is under its label: {where}"
        for side in ("left", "width"):
            sizes = [field[side] for field in fields]
            assert max(sizes) - min(sizes) < 1, f"The fields have the same {side}: {where}"


def _decision_context_journey(browser, base: str) -> int:
    """Picks fill the starred fields, the line says when a GO/NO_GO is possible,
    and the folded details still reach the run request. On a phone the fields
    stand under their labels."""
    context = browser.new_context(locale=SMOKE_LOCALE)
    posts, unexpected, errors = [], [], []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            unexpected.append(request.url)
            route.abort()
        elif request.method == "POST" and url.path == "/api/runs":
            posts.append(route)  # Never continue to an ASGI paid endpoint.
        elif request.method != "GET":
            unexpected.append(f"{request.method} {url.path}")
            route.abort()
        elif url.path == "/api/access/check":
            accepted = request.headers.get("x-access-code") == "fixture-A"
            _json(route, {"ok": True} if accepted else {"detail": "code required"},
                  status=200 if accepted else 401)
        elif url.path == "/api/runs":
            _json(route, {"runs": []})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "max_concurrent": 5})
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            unexpected.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    try:
        page.goto(base)
        page.locator("#gate-input").fill("fixture-A")
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()
        page.locator("#decision-context > summary").click()
        status = page.locator("#decision-context-status")
        expect(status).to_have_text("No context yet: the report will be an orientation brief, with no GO / NO-GO.")
        expect(page.locator("#decision-horizon")).to_be_hidden()

        page.locator("#decision-asset").fill("Lab-scale sulfide solid electrolyte")
        page.locator("#decision-application").fill("Battery packs for passenger EVs")
        expect(status).to_have_text("2 of the 4 starred fields filled. A GO / NO-GO for this decision needs all four.")
        page.get_by_role("button", name="Investor", exact=True).click()
        expect(page.locator("#decision-owner")).to_have_value("Investor")
        page.get_by_role("button", name="Invest or pass", exact=True).click()
        expect(page.locator("#decision-type")).to_have_value("Invest or pass")
        expect(status).to_contain_text("All 4 starred fields filled")
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(status).to_contain_text("4 个带 * 的字段都已填写")
        expect(page.get_by_role("button", name="投资人", exact=True)).to_be_visible()
        page.locator("#ui-lang").select_option("English")

        page.locator(".decision-context__more > summary").click()
        page.locator("#decision-horizon").fill("12 months")
        page.locator("#topic").fill("solid-state batteries for electric vehicles")
        page.locator("#run-btn").click()
        _wait_requests(page, posts, 1)
        assert posts[0].request.post_data_json["decision_context"] == {
            "asset_description": "Lab-scale sulfide solid electrolyte",
            "target_application": "Battery packs for passenger EVs",
            "decision_owner": "Investor",
            "decision_type": "Invest or pass",
            "time_horizon": "12 months",
        }
        _json(posts[0], {"detail": "Fixture rejection"}, status=422)
        expect(page.locator("#run-btn")).to_be_enabled()

        for language in ("English", "Simplified Chinese"):
            page.locator("#ui-lang").select_option(language)
            _check_context_fields(page, language, (320, 390, 440, 640))
        page.set_viewport_size({"width": 390, "height": 844})
        before = page.evaluate(_CONTEXT_FIELDS)
        fields = page.locator("#decision-context [data-context-field][maxlength]")
        for index in range(fields.count()):
            fields.nth(index).fill("x" * int(fields.nth(index).get_attribute("maxlength")))
        counters = page.locator("#decision-context .composer__count")
        for index in range(counters.count()):
            expect(counters.nth(index)).not_to_be_empty()
        _check_context_fields(page, "at the limit", (390,))
        after = page.evaluate(_CONTEXT_FIELDS)
        assert [field["width"] for field in after] == [field["width"] for field in before], (
            f"A counter does not narrow its field: {before} then {after}")
        assert not errors, errors
        assert not unexpected, unexpected
        return len(posts)
    finally:
        context.close()


_FAKE_NOTIFICATIONS = """
window.__notices = [];
window.__hidden = false;
Object.defineProperty(document, "hidden", { configurable: true, get: () => window.__hidden });
class FakeNotification {
  static permission = "default";
  static requestPermission() { FakeNotification.permission = "granted"; return Promise.resolve("granted"); }
  constructor(title, options) { window.__notices.push([title, options?.body ?? ""]); }
  close() {}
}
window.Notification = FakeNotification;
"""


def _waiting_journey(browser, base: str) -> int:
    """Runs left today, time left, and a finish notice for a background tab."""
    context = browser.new_context(locale=SMOKE_LOCALE)
    context.add_init_script(_FAKE_NOTIFICATIONS)
    posts, unexpected, errors = [], [], []
    quota = {"limit": 3, "used": 1, "remaining": 2, "resets_at": "2026-10-22T00:00:00+00:00"}
    run_id = "20261021T000000Z-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    progress_available = True
    progress = {"run_id": run_id, "topic": "Sodium-ion batteries", "state": "running",
                "stage": "Agent 4 — Report Writing", "steps": [], "artifacts": [], "elapsed_seconds": 420,
                "runtime_budget": {"state": "active", "hard_timeout_seconds": 900, "remaining_seconds": 480},
                # The range twelve recent runs took from here on, whatever their model (api/eta.py).
                "eta": {"remaining_seconds": 490, "low_seconds": 280, "high_seconds": 700, "basis_runs": 12,
                        "basis": "stages", "overdue": False, "few_sample_stages": []}}
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            unexpected.append(request.url)
            route.abort()
        elif request.method == "POST" and url.path == "/api/runs":
            posts.append(route)  # Never continue to an ASGI paid endpoint.
        elif request.method != "GET":
            unexpected.append(f"{request.method} {url.path}")
            route.abort()
        elif url.path == "/api/access/check":
            accepted = request.headers.get("x-access-code") == "fixture-A"
            _json(route, {"ok": True, "daily_quota": True} if accepted else {"detail": "code required"},
                  status=200 if accepted else 401)
        elif url.path == "/api/quota":
            _json(route, quota)
        elif url.path == "/api/runs":
            _json(route, {"runs": []})
        elif url.path == f"/api/runs/{run_id}/progress":
            if progress_available:
                _json(route, progress)
            else:
                _json(route, {"detail": "Progress read interrupted"}, status=503)
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "max_concurrent": 5})
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif url.path == "/" or url.path.startswith("/static/"):
            route.continue_()
        else:
            unexpected.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    try:
        page.goto(base)
        page.locator("#gate-input").fill("fixture-A")
        page.locator("#gate-submit").click()
        expect(page.locator("#quota")).to_have_text("2 of 3 runs left today")
        expect(page.locator("#quota")).to_have_attribute("title", re.compile("PDF extraction uses one"))

        # Without a preview advertised, the run button submits as before.
        page.locator("#topic").fill("sodium-ion batteries for grid storage")
        quota.update(used=2, remaining=1)
        # Watching the stage line starts here, before any stage has changed (#769).
        page.evaluate("""() => {
                    // Every write to the line is a record, whatever text it leaves, and every
                    // read the page draws is a new stage list in the run's body (#769).
                    const line = document.querySelector('#run-stage-now');
                    const watch = window.__stageWatch = { writes: [], redraws: 0 };
                    new MutationObserver((records) => {
                        for (const record of records) {
                            watch.writes.push(record.addedNodes.length ? record.addedNodes[0].textContent : "");
                        }
                    }).observe(line, { childList: true, characterData: true, subtree: true });
                    new MutationObserver((records) => {
                        for (const record of records) {
                            for (const node of record.addedNodes) {
                                if (node.classList && node.classList.contains("stages")) watch.redraws += 1;
                            }
                        }
                    }).observe(document.querySelector('#run-body'), { childList: true });
                }""")
        page.locator("#run-btn").click()
        _wait_requests(page, posts, 1)
        assert "search_plan" not in posts[0].request.post_data_json
        _json(posts[0], {"run_id": run_id, "topic": progress["topic"], "state": "running"}, status=202)
        expect(page.locator("#run-eta")).to_have_text("Historical estimate · about 4–12 min left")
        expect(page.locator("#run-eta")).to_have_attribute(
            "title", re.compile("Going by recent runs here, whatever model they ran on.*from 12 runs"))

        # Losing a progress read cannot change the known 15-minute launch limit.
        # The estimate and remaining time need a fresh observation to resume.
        progress_available = False
        expect(page.locator("#run-connection")).to_contain_text("Connection interrupted")
        expect(page.locator("#run-deadline")).to_have_text(
            "Run limit 15:00 (min:sec). Remaining time until the limit is unavailable.")
        expect(page.locator("#run-current-step")).to_have_text("Last confirmed step · Writing the report")
        expect(page.locator("#run-eta")).to_be_hidden()
        progress["runtime_budget"]["remaining_seconds"] = 120
        progress["stage"] = "Agent 5 — Quality Review & Citation Check"
        progress_available = True
        expect(page.locator("#run-current-step")).to_have_text("Current step · Reviewing citations and claims")
        expect(page.locator("#run-deadline")).to_contain_text(re.compile(r"up to (2:00|1:59) remaining"))
        expect(page.locator("#run-eta")).to_be_visible()
        # The slowest of the recent runs needed more than two minutes from here.
        expect(page.locator("#run-deadline")).to_contain_text(
            "· Going by past runs, this run may come close to the 15-minute limit")

        # A screen reader is told the new stage once (#769). Every write to the line
        # is recorded, from before the run was submitted, so a line set again with the
        # same text counts, and so does the write that empties it.
        stage_line = page.locator("#run-stage-now")
        expect(stage_line).to_have_attribute("role", "status")
        expect(stage_line).to_have_attribute("aria-live", "polite")
        expect(stage_line).to_have_text("Now: Reviewing citations and claims")

        def writes() -> list[str]:
            return page.evaluate("window.__stageWatch.writes")

        def reads_drawn(count: int) -> None:
            """Wait until `count` more reads have been drawn: each puts a new stage list on the page."""
            drawn = page.evaluate("window.__stageWatch.redraws")
            page.wait_for_function(
                "drawn => window.__stageWatch.redraws >= drawn", arg=drawn + count, timeout=15_000)

        # The page opened on the writing stage said nothing; the read of review said it once.
        assert writes() == ["Now: Reviewing citations and claims"], writes()
        reads_drawn(2)  # reads of the same stage: the line is not written
        assert writes() == ["Now: Reviewing citations and claims"], writes()
        # A change of language draws the run again: the line is emptied (a write), and
        # the stage the page had seen is carried, so the read of it says nothing.
        drawn = page.evaluate("window.__stageWatch.redraws")
        page.locator("#ui-lang").select_option("Simplified Chinese")
        page.wait_for_function("drawn => window.__stageWatch.redraws > drawn", arg=drawn, timeout=15_000)
        expect(page.locator("#run-current-step")).to_have_text("当前阶段 · 审查引用与论断")
        assert writes() == ["Now: Reviewing citations and claims", ""], writes()
        expect(stage_line).to_have_text("")
        progress["stage"] = "Agent 6 — Scorer"
        expect(stage_line).to_have_text("现在：评估商业化就绪度")
        reads_drawn(1)  # a further read of scoring: not said again
        assert writes() == ["Now: Reviewing citations and claims", "", "现在：评估商业化就绪度"], writes()
        drawn = page.evaluate("window.__stageWatch.redraws")
        page.locator("#ui-lang").select_option("English")
        page.wait_for_function("drawn => window.__stageWatch.redraws > drawn", arg=drawn, timeout=15_000)
        expect(page.locator("#run-current-step")).to_have_text("Current step · Scoring commercialization readiness")
        assert writes() == ["Now: Reviewing citations and claims", "", "现在：评估商业化就绪度", ""], writes()

        # Asked only from the button; once granted, the button goes away.
        notify = page.locator("#run-notify")
        expect(notify).to_have_text("· Notify me when done")
        notify.click()
        expect(notify).to_be_hidden()

        # The tab is in the background when the run finishes.
        page.evaluate("window.__hidden = true")
        progress.update(state="completed", stage="Done", eta=None)
        expect(page).to_have_title(re.compile("^✓ Assessment complete"), timeout=8000)
        assert page.evaluate("window.__notices") == [["Assessment complete", "Sodium-ion batteries"]]
        expect(page.locator("#run-eta")).to_have_text("")
        page.evaluate("window.__hidden = false; document.dispatchEvent(new Event('visibilitychange'))")
        # Seen again, the tab goes back to the run's name, not the product's (#688).
        expect(page).to_have_title("Sodium-ion batteries · Academic Commercialization Assessment")

        # Back in the composer the count is fresh; an exhausted day says when it resets.
        quota.update(used=3, remaining=0)
        page.locator("#new-run-btn").click()
        expect(page.locator("#quota")).to_contain_text("No runs left today")
        expect(page.locator("#quota")).to_have_class(re.compile("composer__quota--empty"))
        assert not errors, errors
        assert not unexpected, unexpected
        return len(posts)
    finally:
        context.close()


# The composer's row of controls as it is drawn: the controls on each line, top
# to bottom. The allowance and the character count are text, not controls.
_PHONE_BAR = """() => {
    const lines = [];
    for (const id of ["attach-btn", "language", "profile", "run-btn"]) {
        const box = document.getElementById(id).getBoundingClientRect();
        const middle = box.top + box.height / 2;
        const line = lines.find((one) => Math.abs(one.middle - middle) < 8);
        if (line) line.ids.push(id); else lines.push({ middle, ids: [id] });
    }
    const box = (id) => document.getElementById(id).getBoundingClientRect().toJSON();
    return { lines: lines.sort((a, b) => a.middle - b.middle).map((line) => line.ids),
             run: box("run-btn"), quota: box("quota"), count: box("topic-count"),
             card: box("composer"), sideways: document.documentElement.scrollWidth - window.innerWidth };
}"""


def _check_phone_bar(page: Page, state: str) -> None:
    for width in (320, 360, 375, 390, 412, 430):
        page.set_viewport_size({"width": width, "height": 844})
        bar = page.evaluate(_PHONE_BAR)
        where = f"{state}, {width} px: {bar}"
        assert bar["sideways"] <= 0, f"Nothing scrolls sideways: {where}"
        assert len(bar["lines"]) <= 2, f"Two lines of controls at most: {where}"
        assert len(bar["lines"][-1]) > 1, f"The run button is not alone: {where}"
        assert min(bar["run"]["width"], bar["run"]["height"]) >= 44, where
        for part in ("run", "quota", "count"):
            assert bar["card"]["left"] <= bar[part]["left"], where
            assert bar[part]["right"] <= bar["card"]["right"], where


def _phone_bar_journey(browser, base: str) -> int:
    """On a phone the run button shares its line, and the controls take two (#1279).

    In English at 375 to 412 px, and in Chinese at 360 and 375, the day's
    allowance left no room for the button, which stood alone on a third line.
    With the allowance merely gone from the row, Chinese at 430 px puts the
    three choices on one line and the button alone on the next, so the rule is
    about what the button shares its line with, not only the number of lines.
    """
    unexpected, errors, papers = [], [], 0
    for locale, said in ((SMOKE_LOCALE, "{} of 10 runs left today"), ("zh-CN", "今日剩余 {}/10 次")):
        for remaining in (10, 9):
            # A phone's pointer: the button is 44 px and the choices' text 16 px only there.
            context = browser.new_context(locale=locale, has_touch=True, viewport={"width": 390, "height": 844})
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            quota = {"limit": 10, "used": 10 - remaining, "remaining": remaining,
                     "resets_at": "2026-10-22T00:00:00+00:00"}

            def intercept(route: Route, *, quota: dict = quota) -> None:
                request = route.request
                url = urlsplit(request.url)
                if url.netloc != urlsplit(base).netloc:
                    unexpected.append(request.url)
                    route.abort()
                elif request.method == "POST" and url.path == "/api/papers":
                    _json(route, {"paper_id": "phone-paper", "title": "Phone paper"})
                elif request.method != "GET":
                    unexpected.append(f"{request.method} {url.path}")
                    route.abort()
                elif url.path == "/api/access/check":
                    accepted = request.headers.get("x-access-code") == "fixture-A"
                    _json(route, {"ok": True, "daily_quota": True} if accepted else {"detail": "code required"},
                          status=200 if accepted else 401)
                elif url.path == "/api/quota":
                    _json(route, quota)
                elif url.path == "/api/runs":
                    _json(route, {"runs": []})
                elif url.path == "/health":
                    _json(route, {"active_runs": 0, "max_concurrent": 5})
                elif answer_landing_read(route):
                    pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
                elif url.path == "/" or url.path.startswith("/static/"):
                    route.continue_()
                else:
                    unexpected.append(url.path)
                    route.abort()

            context.route("**/*", intercept)
            try:
                page.goto(base)
                page.locator("#gate-input").fill("fixture-A")
                page.locator("#gate-submit").click()
                expect(page.locator("#quota")).to_have_text(said.format(remaining))
                _check_phone_bar(page, f"{locale}, {remaining} left, empty")
                page.locator("#topic").fill("x" * 290)
                expect(page.locator("#topic-count")).to_have_text("290 / 300")
                _check_phone_bar(page, f"{locale}, {remaining} left, near the limit")
                page.locator("#pdf-input").set_input_files(
                    {"name": "phone.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4 fixture"})
                expect(page.locator("#attachment")).to_contain_text("Phone paper")
                papers += 1
                _check_phone_bar(page, f"{locale}, {remaining} left, a paper and near the limit")
                page.locator("#topic").fill("")
                expect(page.locator("#topic-count")).to_have_text("")
                _check_phone_bar(page, f"{locale}, {remaining} left, a paper")

                # The allowance is drawn above the controls; the Tab order is the markup's.
                page.locator("#topic").fill("solid-state batteries")
                page.locator("#attach-btn").focus()
                for following in ("#language", "#profile", "#run-btn"):
                    page.keyboard.press("Tab")
                    expect(page.locator(following)).to_be_focused()
            finally:
                context.close()
    assert not errors, errors
    assert not unexpected, unexpected
    return papers


# Every painted frame of a page: what it showed that it could not have known.
# A rAF callback runs before each paint, so a state shown for one frame is
# caught. The journey reads it only on pages whose history is not empty.
_FAKE_STATE_RECORDER = """
(() => {
  const seen = [];
  window.__fakeStates = seen;
  const visible = (node) => !!node && node.getClientRects().length > 0
    && (!node.checkVisibility || node.checkVisibility({ checkVisibilityCSS: true }));
  const note = (what) => { if (!seen.includes(what)) seen.push(what); };
  const look = () => {
    if (document.body) {
      const rail = document.querySelector("#runlist");
      if (visible(rail) && /No runs yet|暂无运行记录/.test(rail.innerText)) note("no runs");
      // The composer is the page of someone the boot has let in; before the
      // boot has decided who is visiting (app.js markBoot) it is a guess.
      const decided = document.documentElement.dataset.boot === "ready";
      if (!decided && visible(document.querySelector("#topic"))) note("composer");
      if (visible(document.querySelector("#run-pill")) && /unknown|未知/i.test(document.querySelector("#run-pill").textContent)) {
        note("unknown run state");
      }
    }
    requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
})();
"""


def _loading_journey(browser, base: str) -> int:
    """Each read held in turn: the page says it is loading, never the composer or "No runs yet".

    The two pages reported from production on 2026-11-27 (tests/test_boot_loading.py):
    a shared link opened anonymously, and the home of an account with seven
    runs, one of them going. Then what must still appear when it is true (an
    empty history, a run that is gone, the landing), what a read that fails
    says, and the shared link at phone width in Chinese.
    """
    netloc = urlsplit(base).netloc
    run_id = "20261120T131247Z-" + "5" * 32
    run_api = f"/api/runs/{run_id}"
    accounts = {"enabled": True, "signup_open": True, "signup": "open", "access_codes": False,
                "password_reset": True, "notices": True, "key_check": False, "contact": None}
    account = {"email": "reader@example.test", "admin": False, "verified": True, "keys_saved": True}
    signed_in = {"ok": True, "account": account, "accounts": accounts}
    refused = {"detail": "Sign in.", "accounts": accounts}
    health = {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 5, "retention_days": 30}
    finished = {"run_id": run_id, "topic": "Solid oxide fuel cells", "state": "completed", "stage": "Done",
                "steps": [], "artifacts": ["report"], "elapsed_seconds": 237, "viewer_can_modify": False}
    going = "20261127T000000Z-" + "b" * 32
    history = {"runs": [{"run_id": f"2026112{index}T100000Z-" + "a" * 32, "topic": f"Assessment {index}",
                         "state": "completed", "started_at": f"2026-11-2{index}T10:00:00Z"} for index in range(7)],
               "total": 7, "active_runs": [{"run_id": going, "topic": "Going now"}], "at_capacity": True}
    asked: list[str] = []
    errors: list[str] = []
    unexpected: list[str] = []

    def report(route: Route) -> None:
        route.fulfill(status=200, content_type="text/markdown; charset=utf-8",
                      body="# Fixture report\n\nLOADING_JOURNEY_REPORT_REACHED")

    def visit(path: str, answers: dict, *, session: bool = False, locale: str = SMOKE_LOCALE,
              viewport: dict | None = None):
        """A fresh browser at `path`: answers map an API path to a reply, "hold", or a callable."""
        context = browser.new_context(locale=locale, **({"viewport": viewport} if viewport else {}))
        if session:
            context.add_init_script("try { if (!localStorage.getItem('session-token')) "
                                    "localStorage.setItem('session-token', 'fixture-session'); } catch {}")
        context.add_init_script(_FAKE_STATE_RECORDER)
        holds: dict[str, list[Route]] = {}

        def intercept(route: Route) -> None:
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != netloc or request.method != "GET":
                unexpected.append(f"{request.method} {request.url}")
                route.abort()
                return
            asked.append(url.path)
            answer = answers.get(url.path)
            if answer == "hold":
                holds.setdefault(url.path, []).append(route)
            elif callable(answer):
                answer(route)
            elif isinstance(answer, tuple):
                _json(route, answer[1], status=answer[0])
            elif answer is not None:
                _json(route, answer)
            elif answer_landing_read(route):
                pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
            elif url.path == "/" or url.path.startswith(("/static/", "/run/")):
                route.continue_()
            else:
                unexpected.append(url.path)
                route.abort()

        context.route("**/*", intercept)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{base}{path}", wait_until="commit")
        return context, page, holds

    def wait_held(page: Page, holds: dict, path: str) -> Route:
        deadline = time.monotonic() + 15
        while not holds.get(path) and time.monotonic() < deadline:
            page.wait_for_timeout(10)  # Pump intercepted browser events until the request is held.
        assert holds.get(path), f"{path} was not asked for"
        return holds[path].pop(0)

    def fake_states(page: Page) -> list:
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        return page.evaluate("window.__fakeStates")

    # 1. A shared link, opened by someone with nothing stored.
    answers = {"/api/access/check": "hold", f"{run_api}/progress": "hold", f"{run_api}/report": report, "/health": health}
    context, page, holds = visit(f"/run/{run_id}", answers)
    try:
        check = wait_held(page, holds, "/api/access/check")
        progress = wait_held(page, holds, f"{run_api}/progress")
        # Both are out at once: the run is not asked for after the check.
        expect(page.locator("#pane-loading")).to_be_visible()
        expect(page.locator("#runlist .runlist__loading")).to_be_visible()
        expect(page.locator("#topic")).to_be_hidden()
        _json(check, refused, status=401)
        expect(page.locator("#viewer-bar")).to_be_visible()
        expect(page.locator("#run-body .loading-view")).to_be_visible()
        expect(page.locator("#run-head")).to_be_hidden()
        _json(progress, finished)
        expect(page.locator("#run-title")).to_have_text("Solid oxide fuel cells")
        expect(page.locator("#run-body .prose")).to_contain_text("LOADING_JOURNEY_REPORT_REACHED")
        expect(page.locator("#run-body .loading-view")).to_have_count(0)
        assert fake_states(page) == [], fake_states(page)
        assert asked.count(f"{run_api}/progress") == 1, "The early read is the run's first poll"
    finally:
        context.close()

    # 2. The home of a signed-in account with seven runs, one of them going.
    asked.clear()
    answers = {"/api/access/check": "hold", "/api/runs": "hold", "/health": health}
    context, page, holds = visit("/", answers, session=True)
    try:
        check = wait_held(page, holds, "/api/access/check")
        listed = wait_held(page, holds, "/api/runs")
        expect(page.locator("#pane-loading")).to_be_visible()
        expect(page.locator("#runlist .runlist__loading")).to_be_visible()
        expect(page.locator("#identity-loading")).to_be_visible()
        expect(page.locator("#account-badge")).to_be_hidden()
        _json(check, signed_in)
        expect(page.locator("#account-badge")).to_be_visible()
        expect(page.locator("#identity-loading")).to_be_hidden()
        expect(page.locator("#topic")).to_be_visible()  # the home of a signed-in reader is the composer
        expect(page.locator("#runlist .runlist__loading")).to_be_visible()
        _json(listed, history)
        expect(page.locator("#runlist .runitem")).to_have_count(7)
        expect(page.locator("#active-run")).to_be_visible()
        expect(page.locator("#runlist .runlist__loading")).to_have_count(0)
        assert fake_states(page) == [], fake_states(page)
        assert asked.count("/api/runs") == 1, "The early read is the rail's first page, not a second request"
    finally:
        context.close()

    # 3. What is true still shows: an empty history, a run that is gone, the landing.
    context, page, holds = visit("/", {"/api/access/check": signed_in, "/api/runs": {"runs": [], "total": 0},
                                       "/health": health}, session=True)
    try:
        expect(page.locator("#runlist")).to_contain_text("No runs yet")
        expect(page.locator("#runlist .runlist__loading")).to_have_count(0)
    finally:
        context.close()
    context, page, holds = visit(f"/run/{run_id}", {"/api/access/check": (401, refused), "/health": health,
                                                     f"{run_api}/progress": (404, {"detail": "No such run."})})
    try:
        expect(page.locator("#run-gone")).to_be_visible()
        expect(page.locator("#run-body .loading-view")).to_have_count(0)
        assert fake_states(page) == [], fake_states(page)
    finally:
        context.close()
    context, page, holds = visit("/", {"/api/access/check": (401, refused), "/health": health})
    try:
        expect(page.locator("#landing")).to_be_visible()
        expect(page.locator("#workbench")).to_be_hidden()
    finally:
        context.close()

    # 4. A read that fails says so, and the page recovers when it answers.
    answers = {"/api/access/check": signed_in, "/api/runs": (503, {"detail": "Service Unavailable"}), "/health": health}
    context, page, holds = visit("/", answers, session=True)
    try:
        failed = page.locator("#runlist .runlist__failed")
        expect(failed).to_contain_text("could not be read")
        answers["/api/runs"] = history
        failed.locator(".runlist__retry").click()
        expect(page.locator("#runlist .runitem")).to_have_count(7)
        assert fake_states(page) == [], fake_states(page)
    finally:
        context.close()
    answers = {"/api/access/check": (401, refused), "/health": health, f"{run_api}/report": report,
               f"{run_api}/progress": lambda route: route.abort()}
    context, page, holds = visit(f"/run/{run_id}", answers)
    try:
        expect(page.locator("#run-body .run-loading-failed")).to_contain_text("retrying")
        expect(page.locator("#run-head")).to_be_hidden()
        answers[f"{run_api}/progress"] = finished
        expect(page.locator("#run-title")).to_have_text("Solid oxide fuel cells", timeout=8000)
        expect(page.locator("#run-body .run-loading-failed")).to_have_count(0)
    finally:
        context.close()

    # 5. The shared link at phone width, in Chinese.
    answers = {"/api/access/check": "hold", f"{run_api}/progress": "hold", f"{run_api}/report": report, "/health": health}
    context, page, holds = visit(f"/run/{run_id}", answers, locale="zh-CN", viewport={"width": 375, "height": 812})
    try:
        check = wait_held(page, holds, "/api/access/check")
        progress = wait_held(page, holds, f"{run_api}/progress")
        expect(page.locator("#pane-loading")).to_be_visible()
        expect(page.locator("#pane-loading .visually-hidden")).to_have_text(re.compile("[一-鿿]"))
        _json(check, refused, status=401)
        loading = page.locator("#run-body .loading-view")
        expect(loading).to_be_visible()
        expect(loading.locator(".visually-hidden")).to_have_text(re.compile("[一-鿿]"))
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Nothing wider than the phone"
        box = loading.bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= 375, box
        _json(progress, finished)
        expect(page.locator("#run-title")).to_have_text("Solid oxide fuel cells")
        assert fake_states(page) == [], fake_states(page)
    finally:
        context.close()

    # Reuse the signed-in fixture for the account panel's keyboard handoff.
    answers = {"/api/access/check": signed_in, "/api/auth/me": {**account, "pending_email": None,
               "pending_email_expires_at": None}, "/api/runs": {"runs": [], "total": 0}, "/health": health}
    for viewport in ({"width": 1280, "height": 900}, {"width": 390, "height": 844}):
        context, page, _ = visit("/", answers, session=True, viewport=viewport)
        try:
            expect(page.locator("#pane-compose")).to_be_visible()
            phone_menu = page.locator("#mobile-menu")
            mobile = viewport["width"] == 390
            if mobile:
                expect(phone_menu).to_be_visible()
                phone_menu.press("Enter")
                expect(phone_menu).to_have_attribute("aria-expanded", "true")
            account_button = page.locator("#account-menu-button")
            expect(account_button).to_be_visible()
            account_button.press("ArrowDown")
            expect(page.locator("#account-manage")).to_be_focused()
            page.keyboard.press("Enter")
            expect(page.locator("#account-settings-title")).to_be_focused()
            if mobile:
                # The phone drawer can close while the panel stays open.
                page.keyboard.press("Escape")
                expect(phone_menu).to_have_attribute("aria-expanded", "false")
            page.keyboard.press("Tab")
            expect(page.locator("#settings-close")).to_be_focused()
            page.keyboard.press("Enter")
            expect(page.locator("#account-settings")).to_be_hidden()
            return_target = phone_menu if mobile else account_button
            expect(return_target).to_be_visible()
            expect(return_target).to_be_focused()
        finally:
            context.close()

    assert not errors, errors
    assert not unexpected, unexpected
    return 0  # no paid request exists in this journey


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path.startswith("/api/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "No API exists in the composer fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    # The same document at a run's address, as api/main.py serves it (_loading_journey).
    @app.get("/run/{run_id}")
    def run_page(run_id: str):
        return FileResponse(PROJECT_ROOT / "web/index.html")

    requests: list[Route] = []
    unexpected: list[str] = []
    page_errors: list[str] = []
    storage_gate = False
    progress_read_failure = False
    run_id = "20260906T000000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    child_id = "20260906T000001Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    progress = {"run_id": run_id, "topic": "Accepted fixture assessment", "state": "completed",
                "stage": "Done", "steps": [], "artifacts": [], "elapsed_seconds": 0}

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale=SMOKE_LOCALE)
        code_checks = []

        def route_request(route: Route) -> None:
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != urlsplit(base).netloc:
                unexpected.append(f"External request: {request.method} {request.url}")
                route.abort()
            elif request.method == "POST" and url.path in {
                "/api/papers", "/api/runs", f"/api/runs/{run_id}/resume",
            }:
                requests.append(route)  # Never continue to an ASGI paid endpoint.
            elif request.method != "GET":
                unexpected.append(f"Unexpected method: {request.method} {url.path}")
                route.abort()
            elif url.path == "/api/access/check":
                if storage_gate and request.headers.get("x-access-code") == "storage-fixture-code":
                    code_checks.append(request.url)
                if storage_gate and request.headers.get("x-access-code") != "storage-fixture-code":
                    _json(route, {"detail": "Fixture authentication required"}, status=401)
                else:
                    _json(route, {"ok": True})
            elif url.path == "/api/runs":
                _json(route, {"runs": []})
            elif url.path == f"/api/runs/{run_id}/progress":
                if progress_read_failure:
                    route.abort()
                else:
                    _json(route, progress)
            elif url.path == f"/api/runs/{child_id}/progress":
                _json(route, {**progress, "run_id": child_id, "state": "completed", "topic": "Accepted child"})
            elif url.path == "/health":
                _json(route, {"active_runs": 0, "active_paid_operations": 0,
                              "max_concurrent": 5, "retention_days": 30})
            elif answer_landing_read(route):
                pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
            elif url.path == "/" or url.path.startswith("/static/"):
                route.continue_()
            else:
                unexpected.append(f"Unexpected path: {url.path}")
                route.abort()

        context.route("**/*", route_request)
        page = context.new_page()
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            page.goto(base)
            topic = page.locator("#topic")
            run = page.locator("#run-btn")
            expect(page.locator(".compose__sub")).to_contain_text("evidence gaps")
            expect(page.locator(".compose__sub")).not_to_contain_text("Every claim")
            _check_one_paper_button(page, "Paper")
            topic.fill("Existing paper assessment topic")
            pdf = {"name": "first.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-fixture"}
            page.locator("#pdf-input").set_input_files(pdf)
            _wait_requests(page, requests, 1)
            expect(run).to_be_disabled()
            expect(page.locator("#attach-btn")).to_be_disabled()
            # Native drop/change and form events can arrive despite a disabled
            # button. Assert their network effect, not only its CSS/attribute.
            page.locator("#pdf-input").set_input_files({**pdf, "name": "overlapping.pdf"})
            page.locator("#compose-form").evaluate("form => form.requestSubmit()")
            page.wait_for_timeout(30)
            assert len(requests) == 1
            _json(requests[0], {"paper_id": "selected-paper", "title": "Selected paper",
                                "auxiliary_usage": AUXILIARY_FIXTURE,
                                "commercialization_topic": "Do not replace the existing topic"})
            expect(run).to_be_enabled()
            expect(topic).to_have_value("Existing paper assessment topic")
            expect(page.locator("#attachment")).to_contain_text("Selected paper")
            expect(page.locator("#attachment")).to_contain_text("Observed tokens: 12")
            expect(page.locator("#attachment")).to_contain_text("$0.000013")
            expect(page.locator("#attachment")).to_contain_text("not a full invoice")
            run.click()
            _wait_requests(page, requests, 2)
            assert requests[1].request.post_data_json["paper_id"] == "selected-paper"
            assert requests[1].request.post_data_json["topic"] == "Existing paper assessment topic"
            expect(topic).to_be_disabled()
            # Simulate already queued events, including the original input
            # event that used to overwrite the in-flight disabled state.
            topic.evaluate("el => { el.value = 'Queued input'; el.dispatchEvent(new Event('input')); }")
            page.locator("#compose-form").evaluate("form => form.requestSubmit()")
            run.evaluate("button => button.click()")
            page.wait_for_timeout(30)
            assert len(requests) == 2
            _json(requests[1], {"detail": "Daily fixture limit"}, status=429, code="daily_quota_exceeded")
            # No quota reading here: the reset is the next 00:00 UTC, named
            # in the browser's own clock as the quota line names it.
            reset = page.evaluate("""() => { const at = new Date(); at.setUTCHours(24, 0, 0, 0);
                return at.toLocaleTimeString("en", { hour: "2-digit", minute: "2-digit" }); }""")
            expect(page.locator("#toasts .toast").last).to_contain_text(f"It resets at {reset};")
            expect(page.locator("#toasts .toast").last).not_to_contain_text("UTC")
            expect(run).to_be_enabled()
            run.click()
            _wait_requests(page, requests, 3)
            progress["state"] = "running"
            _json(requests[2], {"run_id": run_id, "topic": progress["topic"], "state": "running"}, status=202)
            expect(page.locator("#run-title")).to_have_text(progress["topic"])
            expect(page.locator("#run-pill")).to_have_text("running")
            progress_read_failure = True
            expect(page.locator("#run-connection")).to_contain_text("last confirmed state")
            expect(page.locator("#run-pill")).to_have_text("running")
            progress_read_failure = False
            progress["state"] = "completed"
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(page.locator("#run-connection")).to_have_text("")
            assert requests[2].request.post_data_json["paper_id"] == "selected-paper"

            # A fresh compose document covers auto-fill, extraction failure,
            # translated copy, and correct operation-specific error feedback.
            page.goto(base)
            page.locator("#ui-lang").select_option("Simplified Chinese")
            expect(page.locator(".compose__sub")).to_contain_text("证据缺口")
            expect(page.locator(".compose__sub")).not_to_contain_text("每条结论")
            _check_one_paper_button(page, "论文")
            page.locator("#pdf-input").set_input_files(pdf)
            _wait_requests(page, requests, 4)
            _json(requests[3], {"paper_id": "autofilled", "title": "Auto-filled paper",
                                "commercialization_topic": "Auto-filled topic"})
            expect(topic).to_have_value("Auto-filled topic")
            expect(page.locator("#attachment")).to_contain_text("辅助 LLM 用量未记录（并非零费用）")
            expect(run).to_be_enabled()
            page.locator("#attach-btn").click()
            page.locator("#pdf-input").set_input_files(pdf)
            _wait_requests(page, requests, 5)
            _json(requests[4], {"detail": "Daily fixture limit"}, status=429, code="daily_quota_exceeded")
            expect(page.locator("#toasts .toast").last).to_contain_text("每日付费操作额度")
            # A refused replacement keeps the paid reading and any uploader
            # corrections (#1275); losing them would require another upload.
            expect(page.locator("#attachment")).to_be_visible()
            expect(page.locator("#attachment")).to_contain_text("Auto-filled paper")
            expect(run).to_be_enabled()
            for code, expected in [("concurrency_limit", "并发已满"), ("rate_limited", "请求过于频繁")]:
                count = len(requests)
                run.click()
                _wait_requests(page, requests, count + 1)
                _json(requests[-1], {"detail": "Fixture limit"}, status=429, code=code)
                expect(page.locator("#toasts .toast").last).to_contain_text(expected)
                expect(run).to_be_enabled()

            # A real browser storage exception happens AFTER paid acceptance.
            # Stub keys never leave this static-only/intercepted browser; no
            # model is reachable. Only the optional history write is denied.
            page.evaluate("""() => sessionStorage.setItem('byok-credentials', JSON.stringify({
                provider: 'qwen', llmKey: 'fixture-only', serperKey: 'fixture-only'
            }))""")
            page.goto(base)
            expect(page.locator("#byok-badge")).to_be_visible()
            page.evaluate("""() => {
                const original = Storage.prototype.setItem;
                Storage.prototype.setItem = function(key, value) {
                    if (this === sessionStorage && key === 'byok-runs')
                        throw new DOMException('Fixture storage quota', 'QuotaExceededError');
                    return original.call(this, key, value);
                };
            }""")
            progress.update(state="failed", checkpointing={"committed_nodes": ["retrieval"]})
            topic.fill("Accepted despite browser history quota")
            run.click()
            _wait_requests(page, requests, 8)
            page.locator("#byok-exit").click()
            expect(page.locator("#toasts")).to_contain_text("回包后再退出")
            expect(page.locator("#byok-badge")).to_be_visible()
            _json(requests[7], {"run_id": run_id, "topic": progress["topic"], "state": "running"}, status=202)
            expect(page).to_have_url(f"{base}/run/{run_id}")
            expect(page.locator("#run-pill")).to_have_text("失败")  # Chinese interface since above
            expect(page.locator("#toasts")).to_contain_text("任务已被接受")
            resume = page.locator(f'[data-resume-run="{run_id}"]')
            resume.click()
            _wait_requests(page, requests, 9)
            page.locator("#byok-exit").click()
            expect(page.locator("#byok-badge")).to_be_visible()
            expect(resume).to_be_disabled()
            page.locator("#ui-lang").select_option("English")
            expect(page.locator("#run-pill")).to_have_text("failed")
            expect(resume).to_be_disabled()
            resume.dispatch_event("click")  # Queued synthetic event bypasses native disabled behavior.
            page.wait_for_timeout(30)
            assert len(requests) == 9
            _json(requests[8], {"run_id": child_id, "topic": "Accepted child", "state": "running"}, status=202)
            expect(page).to_have_url(f"{base}/run/{child_id}")
            expect(page.locator("#run-title")).to_have_text("Accepted child")
            expect(page.locator("#toasts")).to_contain_text("run was accepted")

            page.goto(base)
            topic.fill("Public fixture topic with lost acknowledgement")
            run.click()
            _wait_requests(page, requests, 10)
            requests[9].abort()
            expect(page.locator("#toasts")).to_contain_text("may already have started")
            assert len(requests) == 10
            # A valid leftover code must not silently replace corrupted BYOK.
            # Even a programmatic submit behind the gate cannot emit a POST.
            page.evaluate("""() => {
                sessionStorage.setItem('byok-credentials', '{}');
                localStorage.setItem('access-code', 'storage-fixture-code');
            }""")
            page.goto(base)
            expect(page.locator("#gate")).to_be_visible()
            expect(page.locator("#gate-error")).to_contain_text("The API keys saved in this browser can't be read")
            page.locator("#topic").evaluate("el => { el.value = 'Corrupt identity fixture'; el.dispatchEvent(new Event('input')); }")
            page.locator("#compose-form").evaluate("form => form.requestSubmit()")
            expect(page.locator("#toasts")).to_contain_text("Nothing was started or charged")
            assert len(requests) == 10
            page.locator("#gate-input").fill("storage-fixture-code")
            page.locator("#gate-submit").click()
            expect(page.locator("#gate")).to_be_hidden()
            expect(page.locator("#code-badge")).to_be_visible()
            # The lost acknowledgement survives the credential gate and a
            # real reload. Explicit confirmation permits a new intent only.
            expect(page.locator("#paid-receipt-message")).to_contain_text("unconfirmed outcome")
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#paid-receipt-ack").click()
            assert len(requests) == 10
            # Deny access to the Storage objects themselves before boot, not
            # just a particular history write after acceptance. Authentication
            # still requires the exact fixture code; only persistence degrades.
            storage_gate = True
            page.add_init_script("""
                for (const name of ['localStorage', 'sessionStorage']) {
                    Object.defineProperty(window, name, {get() {
                        throw new DOMException('Fixture storage denied', 'SecurityError');
                    }});
                }
            """)
            page.goto(base)
            expect(page.locator("#gate")).to_be_visible()
            page.locator("#gate-input").fill("storage-fixture-code")
            page.locator("#gate-submit").click()
            expect(page.locator("#gate")).to_be_hidden()
            expect(page.locator("#code-badge")).to_be_visible()
            expect(page.locator("#storage-notice")).to_contain_text("Credentials last only on this page")
            page.locator("#ui-lang").select_option("Simplified Chinese")
            expect(page.locator("#storage-notice")).to_contain_text("当前页面临时保留")
            page.locator("#code-exit").click()
            expect(page.locator("#gate")).to_be_visible()
            expect(page.locator("#storage-notice")).to_contain_text("无法删除")
            # Repeated same-document login must replace gate handlers. Assert
            # the network effect; a hidden gate alone misses duplicate calls.
            for _ in range(2):
                expect(page.locator("#gate-input")).to_have_value("")
                before = len(code_checks)
                page.locator("#gate-input").fill("storage-fixture-code")
                page.locator("#gate-submit").click()
                expect(page.locator("#gate")).to_be_hidden()
                expect(page.locator("#pane-compose")).to_be_visible()
                page.wait_for_timeout(30)
                assert len(code_checks) == before + 1
                page.locator("#code-exit").click()
                expect(page.locator("#gate")).to_be_visible()
            page.locator("#gate-to-byok").click()
            page.locator("#byok-provider").select_option("qwen")
            page.locator("#byok-llm-key").fill("fixture-memory-key")
            page.locator("#byok-search-key").fill("fixture-memory-search")
            # There is no default model: without one the form does not submit.
            page.locator("#byok-form").evaluate("form => form.requestSubmit()")
            expect(page.locator("#gate")).to_be_visible()
            expect(page.locator("#byok-badge")).to_be_hidden()
            page.locator("#byok-model").fill("qwen3.8-27b")
            page.locator("#byok-form").evaluate("form => form.requestSubmit()")
            expect(page.locator("#gate")).to_be_hidden()
            expect(page.locator("#byok-badge")).to_be_visible()
            assert fixture_credentials_match(page)
            # A delayed extraction cannot follow a same-page logout into the
            # next payer. Logout waits, then clears the acknowledged attachment.
            topic.fill("Identity A paper topic")
            page.locator("#pdf-input").set_input_files(pdf)
            _wait_requests(page, requests, 11)
            page.locator("#byok-exit").click()
            expect(page.locator("#toasts")).to_contain_text("回包后再退出")
            expect(page.locator("#gate")).to_be_hidden()
            _json(requests[10], {"paper_id": "identity-A-paper", "title": "Identity A paper"})
            expect(page.locator("#attachment")).to_contain_text("Identity A paper")
            page.locator("#byok-exit").click()
            expect(page.locator("#gate")).to_be_visible()
            expect(page.locator("#attachment")).to_be_hidden()
            expect(topic).to_have_value("")
            expect(page.locator("#byok-llm-key")).to_have_value("")
            expect(page.locator("#byok-search-key")).to_have_value("")
            expect(page.locator("#byok-model")).to_have_value("")
            page.locator("#gate-to-byok").click()
            page.locator("#byok-provider").select_option("qwen")
            # The placeholder only suggests a model (the field is required),
            # and follows the provider. The search key has a label and no example.
            expect(page.locator("#byok-model")).to_have_attribute("placeholder", "模型（必填），例如 qwen3.8-27b")
            page.locator("#byok-search").select_option("serper")
            expect(page.locator('label[for="byok-search-key"]')).to_have_text("检索 API Key")
            assert page.locator("#byok-search-key").get_attribute("placeholder") is None
            page.locator("#byok-llm-key").fill("fixture-B")
            page.locator("#byok-model").fill("qwen3.8-max")
            page.locator("#byok-search-key").fill("fixture-search-B")
            page.locator("#byok-form").evaluate("form => form.requestSubmit()")
            expect(page.locator("#gate")).to_be_hidden()
            topic.fill("Identity B topic")
            run.click()
            _wait_requests(page, requests, 12)
            body = requests[11].request.post_data_json
            assert body["llm_api_key"] == "fixture-B" and body["paper_id"] is None
            assert body["llm_model"] == "qwen3.8-max" and body["serper_api_key"] == "fixture-search-B"
            assert "tavily_api_key" not in body
            _json(requests[11], {"detail": "Fixture rejection"}, status=422)
            expect(run).to_be_enabled()
            assert len(requests) == 12
            identity_posts = _access_identity_journey(browser, base)
            plan_posts = _plan_preview_journey(browser, base)
            plan_wait_previews = _plan_wait_journey(browser, base)
            context_posts = _decision_context_journey(browser, base)
            wait_posts = _waiting_journey(browser, base)
            refresh_posts = _paid_refresh_journey(browser, base)
            offline_posts = _offline_paid_journey(browser, base)
            history_reads = _history_generation_journey(browser, base)
            loading_posts = _loading_journey(browser, base)
            phone_bar_posts = _phone_bar_journey(browser, base)
            draft_posts = _composer_draft_journey(browser, base)
            recovered_posts = sum(receipt_journey(browser, base, operation, _json)
                                  for operation in ("run", "paper", "resume"))
            assert not unexpected, unexpected
            assert not reached_server, reached_server
            assert not page_errors, page_errors
        except Exception:  # noqa: BLE001 - preserve diagnostic artifact, then propagate the real assertion
            capture_failure(page)
            raise
        finally:
            context.close()
            browser.close()
    print(json.dumps({"status": "passed", "browser": "chromium", "stubbed_posts": len(requests),
                      "identity_stubbed_posts": identity_posts,
                      "plan_preview_stubbed_posts": plan_posts,
                      "plan_wait_previews": plan_wait_previews,
                      "decision_context_stubbed_posts": context_posts,
                      "waiting_stubbed_posts": wait_posts,
                      "refresh_stubbed_posts": refresh_posts,
                      "offline_stubbed_posts": offline_posts,
                      "history_held_reads": history_reads,
                      "loading_journey_posts": loading_posts,
                      "phone_bar_stubbed_posts": phone_bar_posts,
                      "composer_draft_stubbed_posts": draft_posts,
                      "receipt_recovered_stubbed_posts": recovered_posts,
                      "api_requests_reaching_server": len(reached_server), "unexpected_requests": len(unexpected),
                      "paid_provider_requests": 0, "page_errors": len(page_errors)}))


def _composer_draft_journey(browser, base: str) -> int:
    """Unsent composer fields survive a reload in sessionStorage, clear on
    accepted start, sign-out or account switch, and work when storage throws (#1276).
    A link fills in the same form, signed in or after registering in its tab (#1713)."""
    def run_with_accounts(initial_email: str, *, throwing_storage: bool = False):
        context = browser.new_context(locale=SMOKE_LOCALE)
        posts, unexpected, errors = [], [], []
        current_email = [initial_email]
        signed_in = [True]
        next_start_status = [422]
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        if throwing_storage:
            page.add_init_script("""() => {
                Object.defineProperty(window, 'sessionStorage', {
                    configurable: true,
                    get() {
                        return {
                            getItem() { throw new DOMException('blocked', 'SecurityError'); },
                            setItem() { throw new DOMException('blocked', 'QuotaExceededError'); },
                            removeItem() { throw new DOMException('blocked', 'SecurityError'); },
                        };
                    },
                });
            }""")

        def intercept(route: Route) -> None:
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != urlsplit(base).netloc:
                unexpected.append(request.url)
                route.abort()
                return
            if url.path == "/api/access/check":
                if signed_in[0]:
                    _json(route, {
                        "required": True, "ok": True, "plan_preview": False,
                        "accounts": {"enabled": True, "signup": "open", "notices": False},
                        "account": {"email": current_email[0], "verified": True, "keys_saved": True, "admin": False},
                    })
                else:
                    _json(route, {
                        "detail": "Sign in required.",
                        "accounts": {"enabled": True, "signup": "open", "signup_open": True, "notices": False},
                    }, status=401)
                return
            if url.path == "/api/auth/config":
                _json(route, {"enabled": True, "signup": "open", "notices": False})
                return
            if url.path == "/api/auth/logout":
                signed_in[0] = False
                _json(route, {"ok": True})
                return
            if url.path in {"/api/auth/login", "/api/auth/register"} and request.method == "POST":
                body = request.post_data_json or {}
                current_email[0] = body.get("email", "other@example.com")
                signed_in[0] = True
                _json(route, {
                    "token": "tok-b",
                    "email": current_email[0],
                    "verified": True,
                    "keys_saved": True,
                    "admin": False,
                })
                return
            if url.path == "/health":
                _json(route, {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 2, "retention_days": 14})
                return
            if url.path == "/api/quota":
                _json(route, {"enabled": False})
                return
            if url.path == "/api/auth/keys" and request.method == "GET":
                _json(route, {"saved": True, "provider": "deepseek", "model": "deepseek-chat"})
                return
            if url.path == "/api/runs" and request.method == "GET":
                _json(route, {"runs": []})
                return
            if url.path == "/api/runs" and request.method == "POST":
                posts.append(request.post_data_json)
                if next_start_status[0] != 202:
                    _json(route, {"detail": "Temporary failure"}, status=next_start_status[0])
                else:
                    _json(route, {"run_id": "draft-run-1", "topic": request.post_data_json["topic"], "state": "queued"}, status=202)
                return
            if url.path == "/api/runs/draft-run-1":
                _json(route, {"run_id": "draft-run-1", "topic": "Persisted topic", "state": "completed", "report": "# ok"})
                return
            if url.path == "/api/runs/draft-run-1/progress":
                _json(route, {"run_id": "draft-run-1", "state": "completed", "events": []})
                return
            if answer_landing_read(route):
                return
            if url.path.startswith("/api/"):
                unexpected.append(f"{request.method} {url.path}")
                route.abort()
                return
            route.continue_()

        context.route("**/*", intercept)
        return context, page, posts, unexpected, errors, current_email, signed_in, next_start_status

    # 1. Reload keeps topic, language, profile, and all 8 decision fields; refused start keeps; accepted clears.
    ctx, page, posts, unexpected, errors, current_email, signed_in, next_status = run_with_accounts("alice@example.com")
    try:
        page.goto(base, wait_until="domcontentloaded")
        expect(page.locator("#topic")).to_be_visible()
        page.locator("#topic").fill("Persisted perovskite topic")
        page.locator("#language").select_option("English")
        page.locator("#profile").select_option("clean_tech")
        page.locator("#decision-context > summary").click()
        fields = {
            "#decision-asset": "Perovskite tandem cell film",
            "#decision-application": "Utility-scale solar modules",
            "#decision-owner": "VP of R&D",
            "#decision-type": "Seed investment",
        }
        for sel, val in fields.items():
            page.locator(sel).fill(val)
        page.locator(".decision-context__more > summary").click()
        more_fields = {
            "#decision-jurisdiction": "EU and US",
            "#decision-horizon": "24 months",
            "#decision-constraints": "No lead leaching",
            "#decision-success-criteria": ">28% efficiency at <$0.20/W",
        }
        for sel, val in more_fields.items():
            page.locator(sel).fill(val)
        status_before = page.locator("#decision-context-status").inner_text()
        assert status_before.strip(), "expected non-empty decision context status line"

        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#topic")).to_have_value("Persisted perovskite topic")
        expect(page.locator("#language")).to_have_value("English")
        expect(page.locator("#profile")).to_have_value("clean_tech")
        for sel, val in {**fields, **more_fields}.items():
            expect(page.locator(sel)).to_have_value(val)
        expect(page.locator("#decision-context-status")).to_have_text(status_before)
        assert len(posts) == 0, "reload must not submit the form"

        # Refused start keeps the form and draft intact.
        next_status[0] = 422
        page.locator("#run-btn").click()
        expect(page.locator("#toasts")).to_be_visible()
        expect(page.locator("#run-btn")).to_be_enabled()
        expect(page.locator("#topic")).to_have_value("Persisted perovskite topic")
        assert page.evaluate("() => sessionStorage.getItem('composer-draft') !== null")

        # Accepted start clears the form and sessionStorage.
        next_status[0] = 202
        page.locator("#run-btn").click()
        expect(page.locator("#pane-run")).to_be_visible()
        assert page.evaluate("() => sessionStorage.getItem('composer-draft') === null")
        page.locator("#new-run-btn").click()
        expect(page.locator("#topic")).to_have_value("")
        expect(page.locator("#decision-asset")).to_have_value("")

        # Sign out clears the form and sessionStorage.
        page.locator("#topic").fill("Draft before sign out")
        assert page.evaluate("() => sessionStorage.getItem('composer-draft') !== null")
        page.locator("#account-menu-button").click()
        page.locator("#account-exit").click()
        expect(page.locator("#landing-sign-in")).to_be_visible()
        assert page.evaluate("() => sessionStorage.getItem('composer-draft') === null")

        # Account switch clears A's draft so B starts with an empty form and empty storage.
        page.evaluate("""() => sessionStorage.setItem('composer-draft', JSON.stringify({
            owner: 'account:alice@example.com', topic: 'Alice secret topic',
            language: 'English', profile: 'clean_tech', decision_context: { asset_description: 'Secret' }, had_paper: false,
        }))""")
        page.locator("#landing-sign-in").click()
        expect(page.locator("#account-email-input")).to_be_visible()
        page.locator("#account-email-input").fill("bob@example.com")
        page.locator("#account-password").fill("password1234")
        page.locator("#account-form").evaluate("form => form.requestSubmit()")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#topic")).to_have_value("")
        expect(page.locator("#decision-asset")).to_have_value("")
        assert page.evaluate("() => sessionStorage.getItem('composer-draft') === null")

        assert not unexpected, unexpected
        assert not errors, errors
        total_posts = len(posts)
    finally:
        ctx.close()

    # 2. Throwing sessionStorage leaves the form usable with no error shown.
    ctx2, page2, _, unexpected2, errors2, _, _, _ = run_with_accounts("alice@example.com", throwing_storage=True)
    try:
        page2.goto(base, wait_until="domcontentloaded")
        expect(page2.locator("#topic")).to_be_visible()
        page2.locator("#topic").fill("Topic with blocked storage")
        expect(page2.locator("#topic")).to_have_value("Topic with blocked storage")
        expect(page2.locator("#run-btn")).to_be_enabled()
        assert page2.locator("#toasts .toast").count() == 0
        assert not unexpected2, unexpected2
        assert not errors2, errors2
    finally:
        ctx2.close()

    # 3. A link fills in all seven fields, at once or once its reader has registered, and starts nothing.
    # An unexpected request here would be a preview: /api/plan is not one of the answered paths.
    linked = {
        "#topic": ("topic", "Hydrogen storage in <b>salt</b> caverns"), "#language": ("language", "French"),
        "#profile": ("profile", "clean_tech"), "#decision-asset": ("asset_description", "Cavern & brine model"),
        "#decision-application": ("target_application", "Seasonal storage"),
        "#decision-owner": ("decision_owner", "TTO manager"), "#decision-type": ("decision_type", "License"),
    }
    link = f"{base}/#assess?{urlencode(dict(linked.values()))}"
    for registers in (False, True):
        ctx3, page3, posts3, unexpected3, errors3, _, signed_in3, _ = run_with_accounts("alice@example.com")
        signed_in3[0] = not registers
        try:
            page3.goto(link, wait_until="domcontentloaded")
            if registers:
                expect(page3).to_have_url(f"{base}/")
                page3.locator("#landing-create").click()
                page3.locator("#account-email-input").fill("new@example.com")
                page3.locator("#account-password").fill("password1234")
                page3.locator("#account-form").evaluate("form => form.requestSubmit()")
                expect(page3.locator("#gate")).to_be_hidden()
            for selector, (_, value) in linked.items():
                expect(page3.locator(selector)).to_have_value(value)
            expect(page3.locator("#decision-asset")).to_be_visible()
            expect(page3.locator("#rerun-note")).to_have_text("Filled in from a link. Check it before you start.")
            expect(page3).to_have_url(f"{base}/")
            assert page3.evaluate("() => sessionStorage.getItem('form-link') === null")
            # A second link does not write over what the form holds by now.
            page3.goto("about:blank")
            page3.goto(f"{base}/#assess?topic=Another+topic", wait_until="domcontentloaded")
            expect(page3.locator("#rerun-note")).to_have_text(
                "The link's topic was not filled in, because this form already has text.")
            expect(page3.locator("#topic")).to_have_value(linked["#topic"][1])
            assert not posts3, posts3
            assert not unexpected3, unexpected3
            assert not errors3, errors3
        finally:
            ctx3.close()
    return total_posts


def fixture_credentials_match(page: Page) -> bool:
    """Inspect only fake fixture identity; never log actual visitor credentials."""
    return page.evaluate("""async () => {
        const api = await import('/static/js/api.js');
        return api.getAccessCode() === null && api.getByok()?.provider === 'qwen'
            && api.getByok()?.llmKey === 'fixture-memory-key';
    }""")


if __name__ == "__main__":
    main()
