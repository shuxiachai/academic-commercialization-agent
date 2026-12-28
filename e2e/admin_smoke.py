"""Admin console tables, controls and refusals in real Chromium.

The console has offline DOM contracts and its server routes have API tests,
but this journey joins the shipped page to its fetch layer: it reads service,
funnel, account, backup and link-probe fixtures, then resets, disables and
re-enables another account. It also opens the console as a non-admin and as a
signed-out visitor, and measures both dialogs at phone and desktop width.

All API replies are fulfilled in the browser. The loopback server exposes only
the shipped static files, so no account changes, provider probe or mail can
leave the browser. English and Chinese each walk the complete journey;
unexpected requests fail the audit.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.request_wait import wait_for_count
from e2e.smoke_report import capture_failure


ADMIN_EMAIL = "ops@example.test"
TARGET_EMAIL = "reader@example.test"
ADMIN_PASSWORD = "the operator's own password"
TEMPORARY_PASSWORD = "temporary-password-from-server"
WIDE = {"width": 1280, "height": 900}
DIALOG_WIDTHS = (320, 1440)
PHONE = {"width": 390, "height": 844}
TABLES = ("funnel", "accounts", "backups", "link")

COPY = {
    "en-US": {
        "active": "active",
        "disabled": "disabled",
        "you": "you",
        "answered": "answered",
        "helper_calls": "Helper calls (site key)",
        "helper_calls_failed": "2 of the last 3 failed",
        "funnel_loading": "Loading…",
        "wrong_password": "That is not your password.",
        "reset_stale_done": (
            "The password for reader@example.test was reset, but its temporary password was not shown. "
            "Reset it again to get a new temporary password."
        ),
        "enabled_done": "reader@example.test can sign in again.",
        "action_timeout": (
            "The server did not answer. The action may have been completed; check the account "
            "before trying again."
        ),
        "reset_timeout": (
            "The server did not answer. The password may have been reset, but its temporary password "
            "was not received. Check the account, then repeat the reset to receive a new temporary password."
        ),
        "non_admin": "This account is not an admin. The console is for the addresses named in ACCOUNTS_ADMIN_EMAILS.",
        "signed_out": "Sign in to the app with an admin account first, then come back here.",
    },
    "zh-CN": {
        "active": "正常",
        "disabled": "已停用",
        "you": "本人",
        "answered": "已应答",
        "helper_calls": "辅助调用（站点密钥）",
        "helper_calls_failed": "最近 3 次中失败 2 次",
        "funnel_loading": "正在加载……",
        "wrong_password": "这不是你的密码。",
        "reset_stale_done": (
            "reader@example.test 的密码已重置，但临时密码未显示。"
            "请再次重置以获取新的临时密码。"
        ),
        "enabled_done": "reader@example.test 可以重新登录了。",
        "action_timeout": "服务器没有答复。操作可能已经完成；重试前请先检查账号状态。",
        "reset_timeout": (
            "服务器没有答复。密码可能已经重置，但没有收到临时密码。"
            "请先检查账号，然后再次重置以获取新的临时密码。"
        ),
        "non_admin": (
            "这个账号不是管理员。管理后台只对 ACCOUNTS_ADMIN_EMAILS 里列出的邮箱开放。"
        ),
        "signed_out": "请先在应用里用管理员账号登录，再回到这里。",
    },
}

BACKUPS = {
    "scheduled": True,
    "every_hours": 24.0,
    "keep": 14,
    "backups": [{
        "name": "accounts-20261205T080000Z.sqlite3",
        "taken_at": 1_796_457_600,
        "size": 2_048,
        "accounts": 2,
        "problem": None,
    }],
}

HEALTH = {
    "status": "ok",
    "active_runs": 1,
    "active_paid_operations": 1,
    "max_concurrent": 5,
    "retention_days": 30,
    "llm_provider": "qwen",
    "llm_model": "qwen-plus",
    "run_minutes": {"low": 7, "high": 12, "runs": 4},
    "contact": None,
    "pipeline_revision": "fixture-admin-revision",
    "source_locator": None,
    "alerts": {"state": "ready", "channel": "feishu", "last_sent_at": None, "last_failed_at": None},
    "mail": {"state": "off", "channel": None, "last_sent_at": None, "last_failed_at": None},
    "maintenance": {"state": "running", "checks": {"timeouts": "ok"}, "observed_at": None,
                    "timings": {}, "cleanup": {}},
}

HELPER_CALLS = {
    "recent_limit": 20,
    "recent_calls": 3,
    "failed_calls": 2,
    "consecutive_failures": 2,
    "alert_after": 5,
    "last_failure_at": "2026-12-05T08:00:00+00:00",
    "last_failure_status": 401,
    "last_failure_outcome": "call_failed",
}

PROBE = {
    "taken_at": "2026-12-05T08:00:00+00:00",
    "timeout_seconds": 30.0,
    "small_bytes": 1_000,
    "large_bytes": 100_000,
    "sizes": [1_000, 10_000, 30_000, 100_000],
    "targets": [{
        "name": "configured",
        "host": "dashscope.aliyuncs.com",
        "readings": [{"body_bytes": 1_000, "connect_ms": 80, "tls_ms": 170, "upload_ms": 171,
                      "first_byte_ms": 400, "total_ms": 401, "status": 401, "error": None}],
    }],
}


def _json(route: Route, value, *, status: int = 200, code: str | None = None) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(value),
        headers={"X-Error-Code": code} if code else {},
    )


def _body(request) -> dict:
    try:
        body = json.loads(request.post_data)
    except (TypeError, ValueError):
        body = None
    return body if isinstance(body, dict) else {"unreadable_body": request.post_data}


def _account_rows(state: dict) -> dict:
    return {"accounts": [
        {
            "id": 1,
            "email": ADMIN_EMAIL,
            "created_at": 1_795_000_000,
            "disabled": False,
            "verified": not state.get("own_unverified", False),
            "admin": True,
            "sessions": 1,
            "last_seen_at": 1_796_457_000,
            "runs": 3,
            "trial_used": 0,
        },
        {
            "id": 2,
            "email": TARGET_EMAIL,
            "created_at": 1_795_100_000,
            "disabled": state["disabled"],
            "verified": True,
            "admin": False,
            "sessions": state["sessions"],
            "last_seen_at": 1_796_456_000 if state["sessions"] else None,
            "runs": 2,
            "trial_used": 1,
        },
    ]}


def _funnel(days: int) -> dict:
    recent = days == 7
    return {
        "window_days": days,
        "since": 1_796_000_000 if recent else 1_794_000_000,
        "accounts": {"created": 2 if recent else 4, "verified": 2 if recent else 3,
                     "ran": 1 if recent else 3, "completed": 1 if recent else 2},
        "runs": {"started": 2 if recent else 6, "completed": 1 if recent else 3,
                 "failed": 1, "cancelled": 0, "timeout": 0, "running": 0, "unknown": 0},
        "failures": [{"code": "provider_unavailable", "runs": 1}],
        "trial": {"started": 1, "completed": 1, "given_back": 0},
        "admin_runs": 1,
        "runs_kept_since": 1_793_000_000,
        "unreadable": 0,
    }


def _routes(context, base: str, audit: dict, state: dict, *, identity: str = "admin") -> None:
    netloc = urlsplit(base).netloc

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.netloc != netloc:
            audit["unexpected"].append(f"External request: {request.method} {request.url}")
            route.abort()
        elif request.method == "GET" and path == "/api/auth/me":
            if identity == "signed_out":
                _json(route, {
                    "detail": "Sign in to use this deployment.",
                    "accounts": {
                        "enabled": True, "signup_open": True, "signup": "open", "access_codes": False,
                        "key_check": False, "contact": None, "plan_preview": False, "daily_quota": False,
                        "password_reset": False, "notices": False, "admin_funded": False, "trial_runs": 0,
                    },
                }, status=401)
            else:
                _json(route, {"email": ADMIN_EMAIL if identity == "admin" else TARGET_EMAIL,
                              "admin": identity == "admin", "verified": True, "notify_done": False,
                              "trial_runs_left": 0, "keys_saved": False})
        elif identity != "admin" and (path == "/health" or path.startswith("/api/admin/")):
            audit["unexpected"].append(f"Denied visitor requested {request.method} {path}")
            route.abort()
        elif request.method == "GET" and path == "/api/admin/accounts":
            audit["accounts"].append(_account_rows(state))
            _json(route, audit["accounts"][-1])
        elif request.method == "GET" and path == "/api/admin/helper-calls":
            audit["helper_calls"].append(1)
            _json(route, HELPER_CALLS)
        elif request.method == "GET" and path == "/api/admin/backups":
            audit["backups"].append(1)
            _json(route, BACKUPS)
        elif request.method == "GET" and path == "/health":
            audit["health"].append(1)
            _json(route, HEALTH)
        elif request.method == "GET" and path == "/api/admin/funnel":
            values = parse_qs(url.query).get("days", [])
            if len(values) != 1 or not values[0].isdigit():
                audit["unexpected"].append(f"Invalid funnel days: {url.query!r}")
                route.abort()
                return
            audit["funnel"].append(values)
            hold_period = state.get("hold_funnel_period")
            if values[0] == hold_period:
                state.pop("hold_funnel_period")
                state["held_funnel"].append(route)
                return
            if int(values[0]) == 7 and state.pop("hold_funnel_7", False):
                state["held_funnel"].append(route)
                return
            _json(route, _funnel(int(values[0])))
        elif request.method == "POST" and path == "/api/admin/link-probe":
            audit["probe"].append({"method": request.method, "body": request.post_data})
            _json(route, PROBE)
        elif request.method == "POST" and path == "/api/admin/accounts/2/password-reset":
            body = _body(request)
            audit["reset"].append({"account_id": 2, "body": body})
            if state.pop("hold_reset", False):
                state["held_actions"].append(("reset", route, body))
                return
            if body == {"password": ADMIN_PASSWORD}:
                state["sessions"] = 0
                _json(route, {"email": TARGET_EMAIL, "temporary_password": TEMPORARY_PASSWORD,
                              "sessions_ended": 2})
            else:
                _json(route, {"detail": "The current password was not accepted."}, status=401,
                      code="invalid_credentials")
        elif request.method == "POST" and path == "/api/admin/accounts/2/disabled":
            body = _body(request)
            audit["disabled"].append({"account_id": 2, "body": body})
            if state.pop("hold_disabled", False):
                state["held_actions"].append(("disabled", route, body))
                return
            state["disabled"] = body.get("disabled") is True
            route.fulfill(status=204, body="")
        elif request.method in {"GET", "HEAD", "OPTIONS"} and (
            path == "/admin" or path.startswith("/static/")
        ):
            route.continue_()
        else:
            audit["unexpected"].append(f"{request.method} {path}")
            route.abort()

    context.route("**/*", intercept)


def _audit() -> dict[str, list]:
    return {name: [] for name in (
        "accounts", "backups", "health", "helper_calls", "funnel", "probe", "reset", "disabled",
        "unexpected", "page_errors"
    )}


def _row(page: Page, email: str):
    return page.locator("#accounts-rows tr").filter(has_text=email)


def _expect_status(page: Page, text: str) -> None:
    status = _row(page, TARGET_EMAIL).locator("td").nth(5)
    expect(status).to_be_visible()
    expect(status).to_contain_text(text)


def _expect_headings_aligned(page: Page) -> None:
    for name in TABLES:
        table = page.locator("table").filter(has=page.locator(f"#{name}-rows"))
        expect(table.locator("tbody tr").first).to_be_visible()
        wrong = table.evaluate("""table => {
            const align = cell => getComputedStyle(cell).textAlign;
            const headings = [...table.tHead.rows[0].cells];
            return [...table.tBodies[0].rows].flatMap(row => [...row.cells]
                .map((cell, i) => ({heading: headings[i].textContent, th: align(headings[i]), td: align(cell)}))
                .filter(column => column.th !== column.td));
        }""")
        assert not wrong, (f"The {name} table has headings not aligned like their cells.", wrong)


def _contrast(element) -> float:
    """WCAG contrast of an element's text against every background painted behind it."""
    return element.evaluate("""el => {
        const parse = color => {
            const [r, g, b, a = 1] = color.match(/[\\d.]+/g).map(Number);
            return {rgb: [r, g, b], a};
        };
        const layers = [];
        for (let node = el; node; node = node.parentElement) {
            const style = getComputedStyle(node);
            const tint = style.backgroundImage.match(/rgba?\\([^)]*\\)/);
            if (tint) layers.push(parse(tint[0]));
            const under = parse(style.backgroundColor);
            layers.push(under);
            if (under.a === 1) break;
        }
        const behind = layers.reduceRight(
            (below, {rgb, a}) => below.map((value, i) => rgb[i] * a + value * (1 - a)), [255, 255, 255]);
        const luminance = rgb => rgb
            .map(v => v / 255)
            .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
            .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
        const [dark, light] = [luminance(parse(getComputedStyle(el).color).rgb), luminance(behind)]
            .sort((a, b) => a - b);
        return (light + 0.05) / (dark + 0.05);
    }""")


def _table_journey(browser, base: str, locale: str, scheme: str) -> dict[str, float]:
    """Headings over their numbers, and the own row readable yet still set apart (#1446)."""
    audit = _audit()
    context = browser.new_context(locale=locale, viewport=WIDE, color_scheme=scheme)
    _routes(context, base, audit, {"sessions": 2, "disabled": False, "own_unverified": True})
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        response = page.goto(f"{base}/admin", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The admin fixture page did not load."
        page.locator("#link-probe").click()
        _expect_headings_aligned(page)

        pills = _row(page, ADMIN_EMAIL).locator(".pill")
        expect(pills).to_have_count(4)
        ratios = {pills.nth(i).text_content(): round(_contrast(pills.nth(i)), 2) for i in range(4)}
        assert min(ratios.values()) >= 4.5, (scheme, ratios)

        own, other = (_row(page, email).locator("td").first.evaluate(
            "el => getComputedStyle(el).backgroundColor") for email in (ADMIN_EMAIL, TARGET_EMAIL))
        assert own != other, ("The own row looks like the others.", own)

        page.set_viewport_size(PHONE)
        assert page.locator("html").evaluate("el => el.scrollWidth <= el.clientWidth"), "The page scrolls sideways."
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "scheme": scheme, **audit})
        raise
    finally:
        context.close()
    return ratios


def _release_action(state: dict) -> None:
    kind, route, body = state["held_actions"].pop(0)
    if kind == "reset":
        state["sessions"] = 0
        _json(route, {"email": TARGET_EMAIL, "temporary_password": TEMPORARY_PASSWORD,
                      "sessions_ended": 2})
    else:
        state["disabled"] = body.get("disabled") is True
        route.fulfill(status=204, body="")


def _settle_reply(page: Page) -> None:
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def _abort_held_routes(state: dict) -> None:
    routes = state.get("held_funnel", [])
    routes.extend(item[1] for item in state.get("held_actions", []))
    state["held_funnel"] = []
    state["held_actions"] = []
    for route in routes:
        try:
            route.abort()
        except Exception:  # noqa: BLE001 - the page may already have aborted a timed-out request
            pass


def _admin_journey(browser, base: str, locale: str) -> dict:
    copy = COPY[locale]
    audit = _audit()
    state = {"sessions": 2, "disabled": False, "held_funnel": [], "held_actions": []}
    context = browser.new_context(locale=locale, viewport=WIDE)
    context.add_init_script("""
        const realTimeout = AbortSignal.timeout.bind(AbortSignal);
        AbortSignal.timeout = (milliseconds) => realTimeout(
            window.__adminSmokeShortDeadline && milliseconds === 20000 ? 1000 : milliseconds
        );
    """)
    _routes(context, base, audit, state)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        response = page.goto(f"{base}/admin", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The admin fixture page did not load."
        expect(page.locator("#console-body")).to_be_visible()
        # The console's content is the page's one visible main landmark.
        expect(page.locator("main:visible")).to_have_count(1)
        expect(page.locator("main:visible #console-body")).to_have_count(1)

        service = page.locator("#service-facts")
        expect(service).to_be_visible()
        expect(service).to_contain_text("fixture-admin-revision")
        expect(service).to_contain_text("1 / 5")
        expect(service).to_contain_text(copy["helper_calls"])
        expect(service).to_contain_text(copy["helper_calls_failed"])
        expect(service).to_contain_text("401")

        admin_row = _row(page, ADMIN_EMAIL)
        expect(admin_row).to_be_visible()
        expect(admin_row).to_have_class("is-you")
        expect(admin_row.locator("td").nth(5)).to_contain_text(copy["you"])
        expect(admin_row.locator("button")).to_have_count(2)
        for button in (admin_row.locator("button").nth(0), admin_row.locator("button").nth(1)):
            expect(button).to_be_disabled()

        target = _row(page, TARGET_EMAIL)
        expect(target).to_be_visible()
        expect(target.locator("td").nth(3)).to_have_text("2")
        _expect_status(page, copy["active"])

        backup = page.locator("#backups-rows tr")
        expect(backup).to_be_visible()
        expect(backup).to_contain_text("accounts-20261205T080000Z.sqlite3")
        expect(backup).to_contain_text("2 KB")
        expect(backup.locator("td").nth(3)).to_have_text("2")

        initial_funnel = page.locator("#funnel-rows tr").nth(0).locator("td").nth(1)
        expect(initial_funnel).to_have_text("4")
        state["hold_funnel_7"] = True
        page.locator("#funnel-days").select_option("7")
        wait_for_count(page, audit["funnel"], 2, "funnel requests")
        expect(initial_funnel).to_have_text(copy["funnel_loading"])
        expect(page.locator("#funnel-rows")).not_to_contain_text("4")
        page.locator("#funnel-days").select_option("90")
        expect(initial_funnel).to_have_text("4")
        wait_for_count(page, audit["funnel"], 3, "funnel requests")
        assert audit["funnel"] == [["30"], ["7"], ["90"]], audit["funnel"]
        with page.expect_response(lambda response: "/api/admin/funnel?" in response.url):
            _json(state["held_funnel"].pop(), _funnel(7))
        _settle_reply(page)
        expect(page.locator("#funnel-days")).to_have_value("90")
        expect(initial_funnel).to_have_text("4")

        state["hold_funnel_7"] = True
        page.locator("#funnel-days").select_option("7")
        expect(initial_funnel).to_have_text(copy["funnel_loading"])
        wait_for_count(page, audit["funnel"], 4, "held failing funnel request")
        page.locator("#funnel-days").select_option("30")
        expect(initial_funnel).to_have_text("4")
        with page.expect_response(lambda response: "/api/admin/funnel?" in response.url):
            _json(state["held_funnel"].pop(), {"detail": "held failure"}, status=503)
        _settle_reply(page)
        expect(page.locator("#funnel-days")).to_have_value("30")
        expect(initial_funnel).to_have_text("4")
        wait_for_count(page, audit["funnel"], 5, "funnel race requests")
        assert audit["funnel"] == [["30"], ["7"], ["90"], ["7"], ["30"]], audit["funnel"]

        page.locator("#link-probe").click()
        probe_row = page.locator("#link-rows tr")
        expect(probe_row).to_be_visible()
        expect(probe_row).to_contain_text("dashscope.aliyuncs.com")
        expect(probe_row).to_contain_text(copy["answered"])
        wait_for_count(page, audit["probe"], 1, "link-probe requests")
        assert audit["probe"] == [{"method": "POST", "body": None}], audit["probe"]

        reset = _row(page, TARGET_EMAIL).locator("button").nth(0)
        reset.click()
        password = page.locator("#confirm-password")
        expect(password).to_be_focused()
        password.fill("cancelled password")
        page.locator("#confirm-cancel").click()
        expect(page.locator("#confirm-dialog")).to_be_hidden()
        expect(password).to_have_value("")
        expect(reset).to_be_focused()

        reset.click()
        expect(password).to_be_focused()
        password.fill("escaped password")
        password.press("Escape")
        expect(page.locator("#confirm-dialog")).to_be_hidden()
        expect(password).to_have_value("")
        expect(reset).to_be_focused()

        # A held action may finish after Cancel. Its stale answer must not
        # close or otherwise write into the next dialog, whose button works.
        state["hold_reset"] = True
        reset.click()
        password.fill(ADMIN_PASSWORD)
        page.locator("#confirm-go").click()
        wait_for_count(page, audit["reset"], 1, "held reset request")
        expect(page.locator("#confirm-go")).to_be_disabled()
        page.locator("#confirm-cancel").click()
        _row(page, TARGET_EMAIL).locator("button").nth(1).click()
        expect(page.locator("#confirm-go")).to_be_enabled()
        password.fill(ADMIN_PASSWORD)
        with page.expect_response(lambda response: response.url.endswith("/password-reset")):
            _release_action(state)
        _settle_reply(page)
        expect(page.locator("#confirm-dialog")).to_be_visible()
        expect(page.locator("#toasts .toast").last).to_have_text(copy["reset_stale_done"])
        wait_for_count(page, audit["accounts"], 3, "account-list request after stale reset")
        state["hold_funnel_period"] = "30"
        page.locator("#confirm-go").click()
        _expect_status(page, copy["disabled"])
        wait_for_count(page, audit["accounts"], 4, "account-list requests after disable")
        wait_for_count(page, state["held_funnel"], 1, "same-period funnel reload")
        expect(initial_funnel).to_have_text("4")
        with page.expect_response(lambda response: "/api/admin/funnel?" in response.url):
            _json(state["held_funnel"].pop(), _funnel(30))
        _settle_reply(page)

        # Repeat the Cancel boundary with Enter as the next dialog's submit.
        state["hold_disabled"] = True
        _row(page, TARGET_EMAIL).locator("button").nth(1).click()
        password.fill(ADMIN_PASSWORD)
        page.locator("#confirm-go").click()
        wait_for_count(page, audit["disabled"], 2, "held enable request")
        page.locator("#confirm-cancel").click()
        _row(page, TARGET_EMAIL).locator("button").nth(0).click()
        expect(page.locator("#confirm-go")).to_be_enabled()
        password.fill("wrong admin password")
        state["sessions"] = 2
        with page.expect_response(lambda response: response.url.endswith("/disabled")):
            _release_action(state)
        _settle_reply(page)
        expect(page.locator("#confirm-dialog")).to_be_visible()
        expect(page.locator("#toasts .toast").last).to_have_text(copy["enabled_done"])
        wait_for_count(page, audit["accounts"], 5, "account-list request after stale enable")
        expect(_row(page, TARGET_EMAIL).locator("td").nth(3)).to_have_text("2")
        password.press("Enter")
        error = page.locator("#confirm-error")
        expect(error).to_be_visible()
        expect(error).to_have_text(copy["wrong_password"])

        password.fill(ADMIN_PASSWORD)
        password.press("Enter")
        result = page.locator("#result-dialog")
        expect(result).to_be_visible()
        expect(page.locator("#result-password")).to_have_text(TEMPORARY_PASSWORD)
        expect(password).to_have_value("")
        assert audit["reset"] == [
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD}},
            {"account_id": 2, "body": {"password": "wrong admin password"}},
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD}},
        ], audit["reset"]
        page.locator("#result-close").press("Escape")
        expect(result).to_be_hidden()
        expect(page.locator("#result-password")).to_have_text("")

        wait_for_count(page, audit["accounts"], 6, "account-list requests after the reset")
        expect(_row(page, TARGET_EMAIL).locator("td").nth(3)).to_have_text("0")
        assert audit["accounts"][1]["accounts"][1]["sessions"] == 2
        assert audit["accounts"][4]["accounts"][1]["sessions"] == 2
        assert audit["accounts"][5]["accounts"][1]["sessions"] == 0

        # Production waits 20 seconds. This page shortens only that deadline,
        # keeping both uncertain-outcome checks fast without changing api.js.
        page.evaluate("window.__adminSmokeShortDeadline = true")
        state["hold_reset"] = True
        _row(page, TARGET_EMAIL).locator("button").nth(0).click()
        password.fill(ADMIN_PASSWORD)
        password.press("Enter")
        expect(error).to_have_text(copy["reset_timeout"], timeout=3_000)
        expect(error).to_be_visible()
        expect(page.locator("#confirm-go")).to_be_enabled()
        wait_for_count(page, audit["accounts"], 7, "account-list request after reset timeout")
        _abort_held_routes(state)
        page.locator("#confirm-cancel").click()

        state["hold_disabled"] = True
        _row(page, TARGET_EMAIL).locator("button").nth(1).click()
        expect(password).to_be_focused()
        password.fill(ADMIN_PASSWORD)
        password.press("Enter")
        expect(error).to_have_text(copy["action_timeout"], timeout=3_000)
        expect(error).to_be_visible()
        expect(page.locator("#confirm-go")).to_be_enabled()
        wait_for_count(page, audit["accounts"], 8, "account-list request after disable timeout")
        _abort_held_routes(state)
        page.locator("#confirm-cancel").click()
        page.evaluate("window.__adminSmokeShortDeadline = false")

        _row(page, TARGET_EMAIL).locator("button").nth(1).click()
        expect(password).to_be_focused()
        password.fill(ADMIN_PASSWORD)
        page.locator("#confirm-go").click()
        _expect_status(page, copy["disabled"])
        wait_for_count(page, audit["accounts"], 9, "account-list requests after final disable")

        _row(page, TARGET_EMAIL).locator("button").nth(1).click()
        expect(password).to_be_focused()
        password.fill(ADMIN_PASSWORD)
        page.locator("#confirm-go").click()
        _expect_status(page, copy["active"])
        wait_for_count(page, audit["accounts"], 10, "account-list requests after enable")
        assert audit["disabled"] == [
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD, "disabled": True}},
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD, "disabled": False}},
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD, "disabled": True}},
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD, "disabled": True}},
            {"account_id": 2, "body": {"password": ADMIN_PASSWORD, "disabled": False}},
        ], audit["disabled"]
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, **audit})
        raise
    finally:
        _abort_held_routes(state)
        context.close()
    return audit


def _expect_centred(page: Page, selector: str) -> None:
    dialog = page.locator(selector)
    expect(dialog).to_be_visible()
    space = dialog.evaluate("""el => {
        const box = el.getBoundingClientRect();
        const root = document.documentElement;
        return {left: box.left, right: root.clientWidth - box.right,
                top: box.top, bottom: root.clientHeight - box.bottom};
    }""")
    where = (selector, page.viewport_size, space)
    assert abs(space["left"] - space["right"]) <= 2, ("The dialog is not centred across the window.", where)
    assert abs(space["top"] - space["bottom"]) <= 2, ("The dialog is not centred down the window.", where)
    for scroller in (page.locator("html"), dialog):
        assert scroller.evaluate("el => el.scrollWidth <= el.clientWidth"), ("Something scrolls sideways.", where)
    buttons = dialog.locator("button")
    expect(buttons).to_have_count(2)
    for button in (buttons.nth(0), buttons.nth(1)):
        button.click(trial=True)
        expect(button).to_be_in_viewport(ratio=1)


def _dialog_journey(browser, base: str, locale: str, width: int) -> None:
    """Both dialogs once opened in the top left corner: base.css resets the margins that centre them."""
    audit = _audit()
    context = browser.new_context(locale=locale, viewport={"width": width, "height": 900})
    _routes(context, base, audit, {"sessions": 2, "disabled": False})
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        response = page.goto(f"{base}/admin", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The admin fixture page did not load."
        _row(page, TARGET_EMAIL).locator("button").nth(0).click()
        _expect_centred(page, "#confirm-dialog")
        page.locator("#confirm-password").fill(ADMIN_PASSWORD)
        page.locator("#confirm-go").click()
        expect(page.locator("#result-password")).to_have_text(TEMPORARY_PASSWORD)
        _expect_centred(page, "#result-dialog")
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "width": width, **audit})
        raise
    finally:
        context.close()


def _denial_journey(browser, base: str, locale: str, identity: str) -> None:
    audit = _audit()
    context = browser.new_context(locale=locale, viewport=WIDE)
    _routes(context, base, audit, {"sessions": 2, "disabled": False}, identity=identity)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        response = page.goto(f"{base}/admin", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The denied admin page did not load."
        denial = page.locator("#console-denied")
        expect(denial).to_be_visible()
        expect(denial).to_have_text(COPY[locale]["non_admin" if identity == "non_admin" else "signed_out"])
        expect(page.locator("#console-body")).to_be_hidden()
        # The refusal sits inside the one visible main landmark.
        expect(page.locator("main:visible")).to_have_count(1)
        expect(page.locator("main:visible #console-denied")).to_have_count(1)
        for name in ("accounts", "backups", "health", "helper_calls", "funnel", "probe", "reset", "disabled"):
            assert not audit[name], (name, audit[name])
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "identity": identity, **audit})
        raise
    finally:
        context.close()


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.url.path != "/admin" and not request.url.path.startswith("/static/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "No API exists in the admin fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/admin")
    def admin_page():
        return FileResponse(PROJECT_ROOT / "web/admin.html")

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            audits = [_admin_journey(browser, base, locale) for locale in ("en-US", "zh-CN")]
            own_row_contrast = {
                f"{locale} {scheme}": _table_journey(browser, base, locale, scheme)
                for locale in ("en-US", "zh-CN") for scheme in ("light", "dark")
            }
            for locale in ("en-US", "zh-CN"):
                _denial_journey(browser, base, locale, "non_admin")
                _denial_journey(browser, base, locale, "signed_out")
                for width in DIALOG_WIDTHS:
                    _dialog_journey(browser, base, locale, width)
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({
        "status": "passed",
        "browser": "chromium",
        "languages": ["en-US", "zh-CN"],
        "dialog_widths": DIALOG_WIDTHS,
        "own_row_contrast": own_row_contrast,
        "account_list_reads": sum(len(audit["accounts"]) for audit in audits),
        "reset_attempts": sum(len(audit["reset"]) for audit in audits),
        "disable_changes": sum(len(audit["disabled"]) for audit in audits),
        "api_requests_reaching_server": len(reached_server),
        "paid_provider_requests": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
