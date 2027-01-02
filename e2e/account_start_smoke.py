"""Account start gates, verification links and resend replies in real Chromium.

The account and key forms have offline DOM contracts, but this journey joins
the shipped page to its fetch layer: it presses Start before verification,
attaches a paper before verification, starts without keys and on a trial,
saves keys in the Start-opened dialog, opens verification links and resends one,
and starts from a tab whose address was verified in another one. It also opens
a run, a comparison and the start page with a session the server no longer accepts,
and verification links in a browser without a session, where the sign-in card keeps
what came of the link.

All API replies are fulfilled in the browser. The loopback server exposes only
the shipped static files, so no account or run is created, no mail is sent and
no provider can be called. English and Chinese each walk every case;
unexpected requests fail the audit.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.account_smoke import ACCOUNTS, _json, _session
from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.landing_reads import answer_landing_read
from e2e.request_wait import wait_for_count
from e2e.smoke_report import capture_failure


SESSION_TOKEN = _session()["token"]
EMAIL = _session()["email"]
GOOD_TOKEN = "fixture-good-verification-token"
EXPIRED_TOKEN = "fixture-expired-verification-token"
BAD_TOKEN = "fixture-bad-verification-token"
RUN_ID = "20261206T120000Z-78778778778778778778778778778778"
TOPIC = "Sodium-ion batteries for grid storage"
PAPER_ID = "paper-" + "a" * 32
PAPER_CORRECTIONS = {"application_domain": "Grid storage deployment"}
LLM_KEY = "sk-fixture-model-start-9AbC"
SEARCH_KEY = "tvly-fixture-search-start-7XyZ"
MODEL = "qwen3.8-27b"
PHONE = {"width": 390, "height": 844}
WIDE = {"width": 1280, "height": 900}
DESKTOP = {"width": 1440, "height": 900}
OTHER_RUN_ID = "20261207T120000Z-89889889889889889889889889889889"
REPORT_SENTENCE = "Sodium-ion cells are close to a first grid pilot."
REPORT = f"# {TOPIC}\n\n## Summary\n\n{REPORT_SENTENCE}\n"

COPY = {
    "en-US": {
        "unverified": "Verify your email address first: open the link we sent, or press Send again.",
        "keys_title": "Use your own API keys",
        "ask_button": "Continue with this topic",
        "ask_hint": "Nothing starts yet. Once you have created an account or signed in, the topic is in the form.",
        "ask_label": "What should we assess?",
        "ask_title_create": "Create an account",
        "ask_title_sign_in": "Sign in",
        "ask_short": (
            "Write at least 3 characters, and be specific: for example, "
            "“solid-state batteries for electric vehicles”."
        ),
        "keys_required": "Add your API keys before starting: accounts run on their own keys.",
        "notice": f"Verify your email: a link was sent to {EMAIL}. Assessments start once it is opened.",
        "resend": "Send again",
        "correct": "Wrong address? Change it",
        "verified_sign_in": (
            "Email verified. Sign in to continue. If you signed up in another browser "
            "or on another device, you can also go back there."
        ),
        "expired": "This verification link has expired. Sign in and send a new one.",
        "invalid": "This verification link is not valid. Sign in and send a new one.",
        "invalid_after_retry": (
            "This verification link is not valid — it may already have been used. "
            "Sign in to see whether your address is confirmed, or send a new one."
        ),
        "sent": "Sent. Check your inbox, and the spam folder.",
        "cooldown": "A message was sent moments ago. Give it a minute.",
        "verified": "Email verified. You can start assessments now.",
        "verified_signed_in": (
            "Email verified. You can start assessments now. "
            "If you had entered a topic, it is in the tab where you signed up."
        ),
        "topic_kept": "Your topic is kept for the form: “{topic}”",
        "web_address": (
            "This is a web address, and the page behind it is not opened here. Type the title of the paper "
            "or the name of the technology instead. You can attach a PDF in the form."
        ),
        "verify_retry_title": "Could not confirm your email link",
        "verify_retry_text": (
            "The server could not answer just now, so your link may not have been checked yet "
            "or may already have been used. Try again to confirm."
        ),
        "retry": "Try again",
        "session_ended": "Your sign-in has ended. Sign in again to continue.",
        "sign_in": "Sign in",
        "shared": "You are reading a shared assessment. Sign in to run your own.",
        "delete": "Delete",
    },
    "zh-CN": {
        "unverified": "请先验证邮箱：打开我们发给你的链接，或点“重新发送”。",
        "keys_title": "使用自己的 API Key",
        "ask_button": "用这个课题继续",
        "ask_hint": "现在不会开始评估。创建账号或登录后，课题已经填在表单里。",
        "ask_label": "要评估什么技术？",
        "ask_title_create": "创建账号",
        "ask_title_sign_in": "登录",
        "ask_short": "请至少输入 3 个字符，并写得具体一点，例如“固态电池用于电动车”。",
        "keys_required": "开始前请先添加你的 API Key：账号运行需使用自己的 Key。",
        "notice": f"请验证邮箱：验证链接已发到 {EMAIL}，打开后即可开始评估。",
        "resend": "重新发送",
        "correct": "邮箱写错了？修改",
        "verified_sign_in": "邮箱已验证，请登录后继续。如果你是在另一个浏览器或设备上注册的，也可以直接回到那里继续。",
        "expired": "这个验证链接已过期。请登录后重新发送。",
        "invalid": "这个验证链接无效。请登录后重新发送。",
        "invalid_after_retry": "这个验证链接无效，可能已经使用过了。请登录查看邮箱是否已确认，或重新发送验证链接。",
        "sent": "已发送。请查看收件箱和垃圾邮件文件夹。",
        "cooldown": "刚刚已发过一封，请一分钟后再试。",
        "verified": "邮箱已验证，现在可以开始评估了。",
        "verified_signed_in": "邮箱已验证，现在可以开始评估了。如果你之前填过课题，它在你注册时的那个标签页里。",
        "topic_kept": "你的课题已保留，之后会填进表单：“{topic}”",
        "web_address": "这是一个网址，这里不会打开它指向的网页。请改填论文标题或技术名称。PDF 可以在表单里附加。",
        "verify_retry_title": "暂时无法确认验证链接",
        "verify_retry_text": "服务器暂时没有答复，你的链接可能尚未完成验证，也可能已经验证过了。请重试以确认。",
        "retry": "重试",
        "session_ended": "你的登录已失效，请重新登录后继续。",
        "sign_in": "登录",
        "shared": "你正在阅读一份分享的评估报告。登录后可以发起自己的评估。",
        "delete": "删除",
    },
}


def _body(request, audit: dict) -> dict | None:
    raw = request.post_data or ""
    try:
        body = json.loads(raw)
    except ValueError:
        audit["unexpected"].append(
            f"Unreadable body for {request.method} {urlsplit(request.url).path}: {raw!r}"
        )
        return None
    if not isinstance(body, dict):
        audit["unexpected"].append(
            f"Non-object body for {request.method} {urlsplit(request.url).path}: {body!r}"
        )
        return None
    return body


def _account(state: dict) -> dict:
    return {
        "email": state.get("email", EMAIL),
        "admin": False,
        "verified": state["verified"],
        "notify_done": False,
        "trial_runs_left": state["trial_runs_left"],
        "keys_saved": state["keys_saved"],
    }


def _accounts(state: dict) -> dict:
    return {
        **ACCOUNTS,
        "notices": state.get("notices", True),
        "trial_runs": 1 if state["trial_runs_left"] else 0,
    }


def _access(state: dict) -> dict:
    if state.get("no_accounts"):
        return {
            "ok": True,
            "plan_preview": False,
            "daily_quota": False,
            "accounts": None,
            "account": None,
        }
    return {
        "ok": True,
        "plan_preview": False,
        "daily_quota": False,
        "accounts": _accounts(state),
        "account": _account(state),
    }


def _saved_keys(state: dict) -> dict:
    if not state["keys_saved"]:
        return {"saved": False}
    return {
        "saved": True,
        "llm_provider": "qwen",
        "llm_model": MODEL,
        "llm_key_hint": f"…{LLM_KEY[-4:]}",
        "search": "tavily",
        "search_key_hint": f"…{SEARCH_KEY[-4:]}",
        "saved_at": "2026-12-06T12:00:00Z",
    }


def _routes(context, base: str, audit: dict, state: dict) -> None:
    netloc = urlsplit(base).netloc

    def require_session(route: Route, *, paid: bool = False) -> bool:
        request = route.request
        if request.headers.get("authorization") == f"Bearer {SESSION_TOKEN}":
            return True
        path = urlsplit(request.url).path
        audit["unexpected"].append(
            f"Missing or invalid account session for {request.method} {path}"
        )
        body = {"detail": "Sign in to use this deployment."}
        if not paid:
            body["accounts"] = _accounts(state)
        _json(route, body, status=401, code="sign_in_required" if paid else None)
        return False

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        try:
            # Every request as the page sent it, for a case that has to show
            # that no request carried something the visitor typed (#1817).
            if "seen" in audit:
                audit["seen"].append(f"{request.method} {path} {request.post_data or ''}")
            if url.netloc != netloc:
                audit["unexpected"].append(f"External request: {request.method} {request.url}")
                route.abort()
            elif request.method == "GET" and path == "/api/access/check":
                if state.get("no_accounts") or request.headers.get("authorization") == f"Bearer {SESSION_TOKEN}":
                    _json(route, _access(state))
                else:
                    _json(route, {
                        "detail": "Sign in, or provide a valid access code.",
                        "accounts": _accounts(state),
                    }, status=401)
            elif request.method == "GET" and path == "/api/auth/config":
                _json(route, _accounts(state))
            elif request.method == "GET" and path == "/api/auth/me":
                if require_session(route):
                    audit["me"] += 1
                    _json(route, _account(state))
            elif request.method == "GET" and path == "/api/auth/keys":
                if require_session(route):
                    _json(route, _saved_keys(state))
            elif request.method == "GET" and path == "/api/runs":
                if state.get("no_accounts") or require_session(route):
                    _json(route, {
                        "runs": [], "total": 0, "active_runs": [], "at_capacity": False,
                    })
            elif request.method == "GET" and path == "/health":
                _json(route, {
                    "active_runs": 0,
                    "active_paid_operations": 0,
                    "max_concurrent": 5,
                    "retention_days": 30,
                })
            elif request.method == "GET" and path == f"/api/runs/{RUN_ID}/progress":
                if require_session(route):
                    _json(route, {
                        "run_id": RUN_ID,
                        "topic": TOPIC,
                        "state": "running",
                        "stage": "Agent 1 — Research",
                        "steps": [],
                        "steps_next_cursor": 0,
                        "artifacts": [],
                        "elapsed_seconds": 0,
                    })
            elif request.method == "POST" and path == "/api/auth/verify":
                body = _body(request, audit)
                audit["requests"].append({"method": request.method, "path": path, "body": body})
                token = body.get("token") if body else None
                if state.get("verify_failures", 0) > 0:
                    state["verify_failures"] -= 1
                    _json(route, {"detail": "Temporarily unavailable."}, status=503)
                elif token == GOOD_TOKEN:
                    state["verified"] = True
                    _json(route, {"email": EMAIL, "verified": True})
                elif token == EXPIRED_TOKEN:
                    _json(route, {"detail": "This verification link has expired."}, status=410,
                          code="verification_expired")
                elif token == BAD_TOKEN:
                    _json(route, {"detail": "This verification link is not valid."}, status=400,
                          code="verification_invalid")
                else:
                    audit["unexpected"].append(f"Unexpected verification token: {token!r}")
                    _json(route, {"detail": "Fixture token did not match."}, status=400,
                          code="verification_invalid")
            elif request.method == "POST" and path == "/api/auth/verify/resend":
                if not require_session(route):
                    return
                audit["requests"].append({"method": request.method, "path": path, "body": None})
                outcome = state["resend"]
                if outcome == "sent":
                    route.fulfill(status=202, body="")
                elif outcome == "cooldown":
                    _json(
                        route,
                        {"detail": "A verification email was sent moments ago. Wait 60 seconds "
                                   "before asking for another."},
                        status=429,
                        code="verification_cooldown",
                    )
                elif outcome == "verified":
                    state["verified"] = True
                    _json(route, {"detail": "This address is already verified."}, status=409,
                          code="already_verified")
                else:
                    audit["unexpected"].append(f"Unexpected resend outcome: {outcome!r}")
                    _json(route, {"detail": "Fixture resend outcome did not match."}, status=500)
            elif request.method == "POST" and path == "/api/auth/email/correct":
                if not require_session(route):
                    return
                body = _body(request, audit)
                audit["requests"].append({"method": request.method, "path": path, "body": body})
                if body and isinstance(body.get("new_email"), str):
                    state["email"] = body["new_email"]
                    _json(route, _account(state), status=202)
                else:
                    _json(route, {"detail": "Fixture correction body did not match."}, status=422)
            elif request.method == "PUT" and path == "/api/auth/keys":
                if not require_session(route):
                    return
                body = _body(request, audit)
                audit["requests"].append({"method": request.method, "path": path, "body": body})
                expected = {
                    "llm_provider": "qwen",
                    "llm_api_key": LLM_KEY,
                    "llm_model": MODEL,
                    "tavily_api_key": SEARCH_KEY,
                }
                if body != expected:
                    audit["unexpected"].append(f"Unexpected saved-key body: {body!r}")
                    _json(route, {"detail": "Fixture key body did not match."}, status=422)
                else:
                    state["keys_saved"] = True
                    _json(route, _saved_keys(state))
            elif request.method == "POST" and path == "/api/auth/login":
                body = _body(request, audit)
                audit["requests"].append({"method": request.method, "path": path, "body": {"email": (body or {}).get("email")}})
                state["expired_session"] = False
                if state.get("paper_case"):
                    state["email"] = body["email"]
                    state["keep_paper"] = state["email"] == EMAIL
                _json(route, {
                    "token": SESSION_TOKEN,
                    **_account(state),
                })
            elif request.method == "POST" and path == "/api/auth/register":
                body = _body(request, audit)
                audit["requests"].append({"method": request.method, "path": path,
                                          "body": {"email": (body or {}).get("email")}})
                state["verified"] = True
                _json(route, {
                    "token": SESSION_TOKEN,
                    **_account(state),
                })
            elif request.method == "POST" and path == "/api/papers" and state.get("paper_case"):
                if not require_session(route, paid=True):
                    return
                audit["requests"].append({"method": "POST", "path": path})
                _json(route, {
                    "paper_id": PAPER_ID, "title": "Reauthentication fixture paper",
                    "commercialization_topic": TOPIC,
                    "core_contribution": "The original model reading of this paper's contribution.",
                    "application_domain": "Energy storage", "key_metrics": ["12 mS/cm"],
                    "delta_from_prior": "The original model comparison with prior work.",
                })
            elif request.method == "POST" and path == "/api/runs":
                if state.get("expired_session"):
                    _json(route, {"detail": "Sign in, or provide a valid access code."}, status=401)
                    return
                if not require_session(route, paid=True):
                    return
                body = _body(request, audit)
                audit["requests"].append({"method": request.method, "path": path, "body": body})
                expected = {
                    "topic": TOPIC,
                    "language": None,
                    "weight_profile": None,
                    "paper_id": PAPER_ID if state.get("keep_paper") else None,
                    "decision_context": None,
                }
                if state.get("keep_paper"):
                    expected["paper_overrides"] = PAPER_CORRECTIONS
                if body != expected:
                    audit["unexpected"].append(f"Unexpected run body: {body!r}")
                    _json(route, {"detail": "Fixture run body did not match."}, status=422)
                else:
                    _json(route, {
                        "run_id": RUN_ID,
                        "state": "running",
                        "topic": TOPIC,
                        "assessment_mode": "orientation",
                        "resumed_from": None,
                    }, status=202)
            elif request.method == "GET" and answer_landing_read(route):
                pass
            elif request.method in {"GET", "HEAD", "OPTIONS"} and (
                path in {"/", "/verify"} or path.startswith(("/static/", "/run/", "/compare/"))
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


def _context(browser, base: str, locale: str, *, signed_in: bool):
    storage_state = None
    if signed_in:
        storage_state = {"cookies": [], "origins": [{
            "origin": base,
            "localStorage": [{"name": "session-token", "value": SESSION_TOKEN}],
        }]}
    return browser.new_context(
        locale=locale,
        viewport=PHONE if locale == "en-US" else WIDE,
        storage_state=storage_state,
    )


def _toast(page: Page, text: str):
    message = page.locator("#toasts .toast", has_text=text).last
    expect(message).to_be_visible()
    expect(message).to_have_text(text)
    return message


def _open(page: Page, base: str, path: str = "/") -> None:
    response = page.goto(f"{base}{path}", wait_until="domcontentloaded")
    assert response is not None and response.ok, f"The account-start fixture page did not load: {path}"


def _open_phone_sidebar(page: Page) -> None:
    if page.viewport_size["width"] != PHONE["width"]:
        return
    mobile_menu = page.locator("#mobile-menu")
    expect(mobile_menu).to_be_visible()
    if mobile_menu.get_attribute("aria-expanded") != "true":
        mobile_menu.click()
    expect(mobile_menu).to_have_attribute("aria-expanded", "true")


def _close_initial_key_dialog(page: Page, copy: dict) -> None:
    title = page.locator("#byok-title")
    expect(title).to_be_visible()
    expect(title).to_have_text(copy["keys_title"])
    page.locator("#byok-skip").click()
    expect(page.locator("#gate")).to_be_hidden()


def _set_hidden(page: Page, hidden: bool) -> None:
    """Put the tab away or show it; headless Chromium calls every tab visible."""
    page.evaluate(
        """(hidden) => {
          Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
          document.dispatchEvent(new Event("visibilitychange"));
        }""",
        hidden,
    )


def _start(page: Page) -> None:
    page.locator("#topic").fill(TOPIC)
    expect(page.locator("#run-btn")).to_be_enabled()
    page.locator("#run-btn").click()


def _expect_run(page: Page, base: str) -> None:
    expect(page).to_have_url(f"{base}/run/{RUN_ID}")
    expect(page.locator("#run-head")).to_be_visible()
    expect(page.locator("#run-title")).to_have_text(TOPIC)


def _case(browser, base: str, locale: str, name: str) -> dict:
    copy = COPY[locale]
    state = {
        "verified": name not in {"unverified", "unverified_upload", "verified_other_tab",
                                 "verified_elsewhere", "resend_sent",
                                 "resend_cooldown", "resend_verified", "verify_stored"},
        "keys_saved": name in {"unverified", "unverified_upload", "verified_other_tab",
                                "verified_elsewhere", "resend_sent",
                                "resend_cooldown", "resend_verified", "session_ended",
                                "verify_stored_used"},
        "trial_runs_left": 1 if name == "trial" else 0,
        "resend": name.removeprefix("resend_"),
        "expired_session": name == "session_ended",
        "paper_case": name.startswith("session_ended_paper_"),
    }
    if state["paper_case"]:
        state["keys_saved"] = True
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": []}
    context = _context(browser, base, locale, signed_in=True)
    _routes(context, base, audit, state)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        if name == "unverified":
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            before = len(audit["requests"])
            _start(page)
            _toast(page, copy["unverified"])
            assert len(audit["requests"]) == before, audit["requests"]
            assert audit["me"] == 1, "The server is asked once before the refusal"
            expect(page.locator("#topic")).to_have_value(TOPIC)
        elif name == "verified_other_tab":
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            page.locator("#topic").fill(TOPIC)
            _set_hidden(page, True)
            other = context.new_page()
            other.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
            _open(other, base, f"/verify?token={GOOD_TOKEN}")
            _toast(other, copy["verified_signed_in"])
            expect(other.locator("html")).to_have_attribute("data-boot", "ready")
            assert audit["me"] == 0, "A hidden tab asks nothing"
            _open_phone_sidebar(page)
            expect(page.locator("#verify-notice")).to_be_visible()
            _set_hidden(page, False)
            expect(page.locator("#verify-notice")).to_be_hidden()
            if page.viewport_size["width"] == PHONE["width"]:
                page.keyboard.press("Escape")
            expect(page.locator("#topic")).to_have_value(TOPIC)
            page.locator("#run-btn").click()
            wait_for_count(page, audit["requests"], 2, "verification and run requests")
            _expect_run(page, base)
            assert audit["me"] == 1, audit["me"]
        elif name == "verified_elsewhere":
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            state["verified"] = True  # The link was opened on another device.
            _start(page)
            wait_for_count(page, audit["requests"], 1, "run requests")
            _expect_run(page, base)
            assert audit["me"] == 1, audit["me"]
        elif name == "unverified_upload":
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            before = len(audit["requests"])
            # This reaches performPaidRequest directly; Start's submit check does not cover it.
            page.locator("#pdf-input").set_input_files({
                "name": "unverified.pdf",
                "mimeType": "application/pdf",
                "buffer": b"%PDF-1.4\n%%EOF\n",
            })
            _toast(page, copy["unverified"])
            expect(page.locator("#attachment")).to_be_hidden()
            expect(page.locator("#attachment")).not_to_have_attribute("data-loading", "true")
            assert len(audit["requests"]) == before, audit["requests"]
        elif name == "keys_close":
            _open(page, base)
            _close_initial_key_dialog(page, copy)
            before = len(audit["requests"])
            _start(page)
            expect(page.locator("#byok-title")).to_be_visible()
            expect(page.locator("#byok-title")).to_have_text(copy["keys_title"])
            page.locator("#byok-skip").click()
            _toast(page, copy["keys_required"])
            assert len(audit["requests"]) == before, audit["requests"]
        elif name == "keys_save":
            _open(page, base)
            _close_initial_key_dialog(page, copy)
            _start(page)
            expect(page.locator("#byok-title")).to_be_visible()
            expect(page.locator("#byok-title")).to_have_text(copy["keys_title"])
            page.locator("#byok-provider").select_option("qwen")
            page.locator("#byok-llm-key").fill(LLM_KEY)
            page.locator("#byok-model").fill(MODEL)
            page.locator("#byok-search").select_option("tavily")
            page.locator("#byok-search-key").fill(SEARCH_KEY)
            expect(page.locator("#byok-save")).to_be_checked()
            page.locator("#byok-submit").click()
            wait_for_count(page, audit["requests"], 2, "key-save and run requests")
            _expect_run(page, base)
        elif name == "trial":
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            expect(page.locator("#gate")).to_be_hidden()
            _start(page)
            wait_for_count(page, audit["requests"], 1, "trial run requests")
            _expect_run(page, base)
        elif state["paper_case"]:
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            page.locator("#pdf-input").set_input_files({
                "name": "fixture.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4 offline fixture",
            })
            expect(page.locator("#attachment")).to_contain_text("Reauthentication fixture paper")
            page.locator("#attachment details summary").first.click()
            page.locator("#paper-edit-toggle").click()
            field = page.locator("#paper-edit-application_domain")
            field.fill(PAPER_CORRECTIONS["application_domain"])
            state["expired_session"] = True
            _start(page)
            _toast(page, copy["session_ended"])
            expect(page.locator("#gate")).to_be_visible()
            expect(page.locator("#topic")).to_have_value(TOPIC)
            expect(field).to_have_value(PAPER_CORRECTIONS["application_domain"])
            email = EMAIL if name.endswith("_same") else "another@example.test"
            page.locator("#account-email-input").fill(email)
            page.locator("#account-password").fill("secret-pass-123")
            page.locator("#account-submit").click()
            expect(page.locator("#gate")).to_be_hidden()
            if name.endswith("_same"):
                expect(page.locator("#topic")).to_have_value(TOPIC)
                expect(page.locator("#attachment")).to_contain_text("Reauthentication fixture paper")
                expect(field).to_have_value(PAPER_CORRECTIONS["application_domain"])
            else:
                expect(page.locator("#topic")).to_have_value("")
                expect(page.locator("#attachment")).to_be_hidden()
                expect(field).to_have_count(0)
            _start(page)
            _expect_run(page, base)
        elif name == "session_ended":
            _open(page, base)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            expect(page.locator("#gate")).to_be_hidden()
            _start(page)
            _toast(page, copy["session_ended"])
            expect(page.locator("#account-badge")).to_be_hidden()
            expect(page.locator("#gate")).to_be_visible()
            expect(page.locator("#topic")).to_have_value(TOPIC)
            page.locator("#account-email-input").fill(EMAIL)
            page.locator("#account-password").fill("secret-pass-123")
            page.locator("#account-submit").click()
            expect(page.locator("#gate")).to_be_hidden()
            expect(page.locator("#topic")).to_have_value(TOPIC)
            page.locator("#run-btn").click()
            wait_for_count(page, audit["requests"], 2, "sign-in and run requests")
            _expect_run(page, base)
        elif name == "verify_stored_used":
            _open(page, base, f"/verify?token={BAD_TOKEN}")
            _toast(page, copy["invalid"])
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            expect(page.locator("#gate")).to_be_hidden()
            expect(page.locator("#topic")).to_be_visible()
        elif name.startswith("resend_"):
            _open(page, base)
            _open_phone_sidebar(page)
            notice = page.locator("#verify-notice")
            expect(notice).to_be_visible()
            expect(notice).to_be_in_viewport()
            expect(page.locator("#verify-text")).to_have_text(copy["notice"])
            page.locator("#verify-resend").click()
            _toast(page, {
                "resend_sent": copy["sent"],
                "resend_cooldown": copy["cooldown"],
                "resend_verified": copy["verified"],
            }[name])
            if name == "resend_verified":
                expect(notice).to_be_hidden()
            else:
                expect(notice).to_be_visible()
                expect(notice).to_be_in_viewport()
        elif name == "verify_stored":
            _open(page, base, f"/verify?token={GOOD_TOKEN}")
            # The keys dialog opens once the access check has answered, and the
            # boot waits on it, so the notice is checked while it is open.
            expect(page.locator("#byok-title")).to_be_visible()
            expect(page.locator("#verify-notice")).to_be_hidden()
            _close_initial_key_dialog(page, copy)
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            expect(page.locator("#verify-notice")).to_be_hidden()
            _start(page)
            expect(page.locator("#byok-title")).to_be_visible()
            expect(page.locator("#byok-title")).to_have_text(copy["keys_title"])
        else:
            raise AssertionError(f"Unknown account-start case: {name}")

        expected = {
            "unverified": [],
            "unverified_upload": [],
            "verified_other_tab": [
                {"method": "POST", "path": "/api/auth/verify", "body": {"token": GOOD_TOKEN}},
                {"method": "POST", "path": "/api/runs", "body": {
                    "topic": TOPIC, "language": None, "weight_profile": None,
                    "paper_id": None, "decision_context": None,
                }},
            ],
            "verified_elsewhere": [{"method": "POST", "path": "/api/runs", "body": {
                "topic": TOPIC, "language": None, "weight_profile": None,
                "paper_id": None, "decision_context": None,
            }}],
            "keys_close": [],
            "keys_save": [
                {"method": "PUT", "path": "/api/auth/keys", "body": {
                    "llm_provider": "qwen", "llm_api_key": LLM_KEY, "llm_model": MODEL,
                    "tavily_api_key": SEARCH_KEY,
                }},
                {"method": "POST", "path": "/api/runs", "body": {
                    "topic": TOPIC, "language": None, "weight_profile": None,
                    "paper_id": None, "decision_context": None,
                }},
            ],
            "trial": [{"method": "POST", "path": "/api/runs", "body": {
                "topic": TOPIC, "language": None, "weight_profile": None,
                "paper_id": None, "decision_context": None,
            }}],
            "session_ended": [
                {"method": "POST", "path": "/api/auth/login", "body": {"email": EMAIL}},
                {"method": "POST", "path": "/api/runs", "body": {
                    "topic": TOPIC, "language": None, "weight_profile": None,
                    "paper_id": None, "decision_context": None,
                }},
            ],
            "verify_stored_used": [{"method": "POST", "path": "/api/auth/verify",
                                    "body": {"token": BAD_TOKEN}}],
            "resend_sent": [{"method": "POST", "path": "/api/auth/verify/resend", "body": None}],
            "resend_cooldown": [{"method": "POST", "path": "/api/auth/verify/resend", "body": None}],
            "resend_verified": [{"method": "POST", "path": "/api/auth/verify/resend", "body": None}],
            "verify_stored": [{"method": "POST", "path": "/api/auth/verify",
                               "body": {"token": GOOD_TOKEN}}],
        }.get(name)
        if state["paper_case"]:
            body = {"topic": TOPIC, "language": None, "weight_profile": None,
                    "paper_id": PAPER_ID if state["keep_paper"] else None, "decision_context": None}
            if state["keep_paper"]:
                body["paper_overrides"] = PAPER_CORRECTIONS
            expected = [
                {"method": "POST", "path": "/api/papers"},
                {"method": "POST", "path": "/api/auth/login", "body": {"email": state["email"]}},
                {"method": "POST", "path": "/api/runs", "body": body},
            ]
        assert audit["requests"] == expected, (name, audit["requests"])
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": name, "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


# The early read of the list of runs is refused first, and its body arrives
# only when the test lets it, after the page was drawn on the access check.
HOLD_FIRST_REFUSAL = """
(() => {
  let reading, release;
  const beingRead = new Promise((resolve) => { reading = resolve; });
  const released = new Promise((resolve) => { release = resolve; });
  window.releaseFirstRefusal = release;
  const at = (url, path) => new URL(url, location.href).pathname === path;
  const json = Response.prototype.json;
  Response.prototype.json = async function () {
    if (this.status === 401 && at(this.url, "/api/runs")) {
      reading();
      await released;
      window.firstRefusalRead = true;
    }
    return json.call(this);
  };
  const send = window.fetch;
  window.fetch = async (url, options) => {
    const response = await send(url, options);
    if (response.status === 401 && at(response.url, "/api/access/check")) await beingRead;
    return response;
  };
})();
"""

ENDED_CASES = (
    "run", "run_notice_closed", "run_body_late", "compare", "start",
    "verify", "visitor_run", "visitor_start", "signed_out", "unavailable", "unreachable",
)


def _ended_routes(context, state: dict, asked: list[str]) -> None:
    """Answers in front of the ones above: a server that may refuse the stored session."""

    def intercept(route: Route) -> None:
        request = route.request
        path = urlsplit(request.url).path
        signed_in = request.headers.get("authorization") == f"Bearer {SESSION_TOKEN}"
        if signed_in and path.startswith("/api/"):
            asked.append(path)
        if path == "/api/access/check" and state["outage"] == "unavailable":
            _json(route, {"detail": "Temporarily unavailable."}, status=503)
        elif path == "/api/access/check" and state["outage"] == "unreachable":
            route.abort()
        elif path == "/api/auth/login":
            state["refused"] = False
            route.fallback()
        elif path == "/api/auth/logout":
            route.fulfill(status=204, body="")
        elif request.method == "GET" and path.startswith("/api/runs/"):
            # A run is read by whoever holds its link; the reply says whose it is.
            run_id, _, part = path.removeprefix("/api/runs/").partition("/")
            if part in {"", "progress"}:
                _json(route, {
                    "run_id": run_id, "topic": TOPIC, "state": "completed", "stage": "Done",
                    "steps": [], "steps_next_cursor": 0, "elapsed_seconds": 60,
                    "artifacts": ["report"],
                    "viewer_can_modify": signed_in and not state["refused"],
                })
            elif part == "report":
                route.fulfill(status=200, content_type="text/markdown", body=REPORT)
            else:
                _json(route, {"detail": "Not in this fixture."}, status=404)
        elif signed_in and state["refused"] and path.startswith("/api/") and path != "/api/auth/verify":
            body = {"detail": "Sign in, or provide a valid access code."}
            if path == "/api/access/check":
                body["accounts"] = _accounts(state)
            _json(route, body, status=401)
        elif signed_in and path == "/api/runs" and request.method == "GET":
            _json(route, {
                "runs": [{"run_id": RUN_ID, "topic": TOPIC, "state": "completed", "stage": "Done"}],
                "total": 1, "active_runs": [], "at_capacity": False,
            })
        else:
            route.fallback()

    context.route("**/*", intercept)


def _ended_case(browser, base: str, locale: str, viewport: dict, name: str) -> dict:
    """The stored session is refused (or is not), and the page says which."""
    copy = COPY[locale]
    kind = {"run_notice_closed": "run", "run_body_late": "run", "visitor_run": "run", "visitor_start": "start",
            "signed_out": "start"}.get(name, name)
    path = {"run": f"/run/{RUN_ID}", "compare": f"/compare/{RUN_ID}/{OTHER_RUN_ID}",
            "verify": f"/verify?token={GOOD_TOKEN}"}.get(kind, "/")
    stored = not name.startswith("visitor_")
    ended = name in {"run", "run_notice_closed", "run_body_late", "compare", "start"}
    state = {
        "verified": True, "keys_saved": True, "trial_runs_left": 0, "expired_session": False,
        "refused": ended or name == "verify",
        "outage": name if name in {"unavailable", "unreachable"} else None,
    }
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": []}
    asked: list[str] = []
    context = _context(browser, base, locale, signed_in=stored)
    _routes(context, base, audit, state)
    _ended_routes(context, state, asked)
    page = context.new_page()
    page.set_viewport_size(viewport)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    bar, sentence = page.locator("#viewer-bar"), page.get_by_text(copy["session_ended"], exact=True)
    gate, note = page.locator("#gate"), page.locator("#account-note")

    def sign_in() -> None:
        page.locator("#account-email-input").fill(EMAIL)
        page.locator("#account-password").fill("secret-pass-123")
        page.locator("#account-submit").click()
        expect(gate).to_be_hidden()

    try:
        if name == "run_notice_closed":
            page.add_init_script("sessionStorage.setItem('viewer-notice-hidden', '1')")
        elif name == "run_body_late":
            page.add_init_script(HOLD_FIRST_REFUSAL)
        _open(page, base, path)
        if kind in {"run", "compare"}:
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            expect(bar).to_be_visible()
            expect(gate).to_be_hidden()
            if kind == "run":
                report = page.get_by_text(REPORT_SENTENCE)
                expect(report).to_be_visible()
                report.click(trial=True)  # Nothing lies over it.
                expect(page.locator("#run-actions")).not_to_contain_text(copy["delete"])
            else:
                expect(page.locator("#compare-body")).to_contain_text(TOPIC)
            expect(page.locator("#viewer-note")).to_have_text(copy["session_ended"] if ended else copy["shared"])
            expect(page.locator("#viewer-create")).to_be_visible(visible=not ended)
            expect(sentence).to_have_count(1 if ended else 0)
            if name == "run_body_late":
                assert not page.evaluate("window.firstRefusalRead"), "The page was drawn before the body came"
                page.evaluate("window.releaseFirstRefusal()")
                page.wait_for_function("window.firstRefusalRead")
                expect(sentence).to_have_count(1)
            if ended:
                expect(page.locator("#viewer-sign-in")).to_have_class("btn btn--primary")
                page.locator("#viewer-sign-in").click()
                expect(page.locator("#account-title")).to_be_visible()
                sign_in()
                expect(page).to_have_url(f"{base}{path}")
                expect(bar).to_be_hidden()
                expect(page.locator("#account-badge")).to_have_js_property("hidden", False)
                _open_phone_sidebar(page)
                expect(page.locator("#sidebar").get_by_text(TOPIC)).to_be_visible()
                if viewport == PHONE:
                    page.keyboard.press("Escape")
                if kind == "run":
                    expect(page.locator("#run-actions")).to_contain_text(copy["delete"])
        elif name == "start":
            expect(gate).to_be_visible()
            expect(note).to_have_text(copy["session_ended"])
            expect(note).to_be_in_viewport()
            expect(page.locator("#account-email-input")).to_be_focused()
            expect(page.locator("#account-email-input")).to_have_accessible_description(copy["session_ended"])
            assert {"/api/access/check", "/api/runs"} <= set(asked), "Two requests were refused..."
            expect(sentence).to_have_count(1)  # ...and it is said once.
            page.wait_for_timeout(6000)
            expect(note).to_be_visible()  # A toast would be gone by now.
            page.locator("#gate-back").click()
            expect(page.locator("#landing-sign-in")).to_be_visible()
            page.locator("#landing-sign-in").click()
            expect(gate).to_be_visible()
            expect(note).to_be_hidden()
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#landing-create")).to_be_visible()
            expect(gate).to_be_hidden()
            page.locator("#landing-sign-in").click()
            sign_in()
            expect(page.locator("#topic")).to_be_visible()
            expect(page).to_have_url(f"{base}/")
        elif name == "verify":
            # Refused after the link was used: nobody is signed in here after all.
            _toast(page, copy["verified_signed_in"])
            expect(gate).to_be_visible()
            expect(note).to_have_text(copy["verified_sign_in"])
            expect(sentence).to_have_count(0)
        elif name in {"visitor_start", "signed_out"}:
            if name == "signed_out":
                expect(page.locator("html")).to_have_attribute("data-boot", "ready")
                page.evaluate("document.querySelector('#account-exit').click()")
            expect(page.locator("#landing-create")).to_be_visible()
            expect(gate).to_be_hidden()
            expect(sentence).to_have_count(0)
        else:
            expect(page.locator("#boot-failure")).to_be_visible()
            expect(sentence).to_have_count(0)
            assert page.evaluate("localStorage.getItem('session-token')") == SESSION_TOKEN
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": f"ended_{name}", "viewport": viewport,
                               "asked": asked, "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


# A verification link opened without a session: the token, the result's text and tone.
LINK_CASES = {
    "good": (GOOD_TOKEN, "verified_sign_in", "success"),
    "expired": (EXPIRED_TOKEN, "expired", "error"),
    "bad": (BAD_TOKEN, "invalid", "error"),
    "missing": (None, "invalid", "error"),
    "retry_good": (GOOD_TOKEN, "verified_sign_in", "success"),
    "retry_expired": (EXPIRED_TOKEN, "expired", "error"),
    "retry_bad": (BAD_TOKEN, "invalid_after_retry", "error"),
    "code": (GOOD_TOKEN, "verified_sign_in", "success"),
}


def _code_routes(context, state: dict) -> None:
    """Answers in front of the ones above: a stored access code lets the visit in."""

    def intercept(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if "authorization" in route.request.headers:
            route.fallback()
        elif path == "/api/access/check":
            _json(route, {"ok": True, "plan_preview": False, "daily_quota": False,
                          "accounts": {**_accounts(state), "access_codes": True}})
        elif path == "/api/runs":
            _json(route, {"runs": [], "total": 0, "active_runs": [], "at_capacity": False})
        else:
            route.fallback()

    context.route("**/*", intercept)


def _link_case(browser, base: str, locale: str, viewport: dict, name: str) -> dict:
    """Without a session, the sign-in card holds what came of the link."""
    copy = COPY[locale]
    token, text, tone = LINK_CASES[name]
    retried = name.startswith("retry_")
    state = {
        "verified": False, "keys_saved": True, "trial_runs_left": 0, "expired_session": False,
        "refused": False, "outage": None, "verify_failures": 1 if retried else 0,
    }
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": []}
    context = _context(browser, base, locale, signed_in=False)
    _routes(context, base, audit, state)
    _ended_routes(context, state, [])
    page = context.new_page()
    page.set_viewport_size(viewport)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    gate, note, email = page.locator("#gate"), page.locator("#account-note"), page.locator("#account-email-input")

    def expect_result() -> None:
        expect(gate).to_be_visible()
        expect(note).to_have_text(copy[text])
        expect(note).to_have_attribute("data-tone", tone)
        expect(note).to_be_in_viewport()
        expect(page.locator("#toasts .toast")).to_have_count(0)
        main_button = page.locator("#gate .btn--primary:visible")
        expect(main_button).to_have_count(1)
        expect(main_button).to_have_text(copy["sign_in"])

    def expect_gone_after_reload() -> None:
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("html")).not_to_have_attribute("data-boot", "loading")
        expect(page.get_by_text(copy[text], exact=True)).to_have_count(0)

    try:
        page.clock.install()
        if name == "code":
            _code_routes(context, state)
            page.add_init_script("localStorage.setItem('access-code', 'fixture-code')")
        _open(page, base, "/verify" if token is None else f"/verify?token={token}")
        if retried:
            expect(page.locator("#boot-failure")).to_be_visible()
            expect(page.locator("#boot-failure-title")).to_have_text(copy["verify_retry_title"])
            expect(page.locator("#boot-failure-text")).to_have_text(copy["verify_retry_text"])
            expect(page.locator("#boot-failure-retry")).to_have_text(copy["retry"])
            page.locator("#boot-failure-retry").click()
            expect(page.locator("#boot-failure")).to_be_hidden()
        expect(page).to_have_url(f"{base}/")
        expect_result()
        # What a screen reader reads as the card opens: the field in focus, and this with it.
        expect(email).to_be_focused()
        expect(email).to_have_accessible_description(copy[text])
        page.clock.run_for(15_000)  # A short message leaves within these.
        expect_result()

        if name in {"bad", "missing", "code"}:
            page.locator("#account-toggle").click()  # The form for a new account does not say it...
            expect(note).to_be_hidden()
            page.locator("#account-toggle").click()  # ...and the way back to signing in does.
            expect_result()
            page.locator("#gate-back").click()
            expect(gate).to_be_hidden()
            if name == "code":
                expect(page.locator("#topic")).to_be_visible()
            else:
                expect(page.locator("#landing-create")).to_be_visible()
                page.locator("#landing-sign-in").click()
                expect(gate).to_be_visible()
                expect(note).to_be_hidden()
                expect(email).to_have_accessible_description("")
                expect_gone_after_reload()
                expect(page.locator("#landing-create")).to_be_visible()
                expect(gate).to_be_hidden()
        else:
            email.fill(EMAIL)
            page.locator("#account-password").fill("secret-pass-123")
            page.locator("#account-submit").click()
            expect(gate).to_be_hidden()
            expect(page.locator("#topic")).to_be_visible()
            expect(note).to_be_hidden()
            expect_gone_after_reload()
            expect(page.locator("#topic")).to_be_visible()
            expect(gate).to_be_hidden()
            page.evaluate("document.querySelector('#account-exit').click()")
            page.locator("#landing-sign-in").click()
            expect(gate).to_be_visible()
            expect(note).to_be_hidden()

        sent = [request for request in audit["requests"] if request["path"] == "/api/auth/verify"]
        assert [request["body"] for request in sent] == [{"token": token}] * (
            0 if token is None else 2 if retried else 1), sent
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": f"link_{name}", "viewport": viewport,
                               "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


LANDING_CASES = ("create", "sign_in")
# What a link that fills in the form left in this tab, before the landing is shown.
LINK_TOPIC = "A topic the visitor opened from a link"


def _landing_topic_case(browser, base: str, locale: str, viewport: dict, name: str) -> dict:
    """Issue #1817: the topic typed in the box above the landing's buttons waits
    in the tab the way a link's values do, and is in the form after signing up
    or in. Before that, no request carries it and nothing is previewed."""
    copy = COPY[locale]
    state = {
        # Verified, and this deployment checks no keys: the journey is the
        # topic, not the two gates that would otherwise stand in the way.
        "verified": True, "keys_saved": False, "trial_runs_left": 1, "expired_session": False,
        "refused": False, "outage": None,
    }
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": [], "seen": []}
    context = _context(browser, base, locale, signed_in=False)
    _routes(context, base, audit, state)
    _ended_routes(context, state, [])
    page = context.new_page()
    page.set_viewport_size(viewport)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    box, short = page.locator("#landing-topic"), page.locator("#landing-ask-short")
    gate, landing = page.locator("#gate"), page.locator("#landing")
    kept = "() => { const kept = sessionStorage.getItem('form-link'); return kept && JSON.parse(kept); }"

    def expect_in_form() -> None:
        expect(gate).to_be_hidden()
        expect(page.locator("#topic")).to_have_value(TOPIC)
        # A topic typed on the home page is not a link's: nothing says it was.
        expect(page.locator("#rerun-note")).to_be_hidden()
        expect(page.locator("#rerun-note")).to_have_text("")
        expect(page.locator("#plan-panel")).to_be_hidden()

    try:
        # The tab already holds a link's topic when the landing opens.
        page.add_init_script(
            "sessionStorage.setItem('form-link', '"
            + json.dumps({"topic": LINK_TOPIC}).replace("'", "\\u0027")
            + "');"
        )
        _open(page, base)
        expect(landing).to_be_visible()
        expect(box).to_be_visible()
        expect(page.locator("#landing-ask-label")).to_have_text(copy["ask_label"])
        expect(page.locator("#landing-ask-button")).to_have_text(copy["ask_button"])
        expect(page.locator("#landing-ask-hint")).to_have_text(copy["ask_hint"])
        expect(short).to_be_hidden()
        # The field is described by the hint, and by the reason when there is one.
        expect(box).to_have_accessible_description(copy["ask_hint"])
        assert box.get_attribute("aria-describedby") == "landing-ask-hint"
        # Both themes hold at this width: the page scrolls sideways for nothing,
        # and the main button is still on the first screen (390 × 844).
        for theme in ("dark", "light"):
            page.locator("#landing-theme-toggle").click()
            expect(page.locator("html")).to_have_attribute("data-theme", theme)
            assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), theme
            expect(page.locator("#landing-create")).to_be_in_viewport()

        # An empty box leaves the link's topic where it is.
        page.locator("#landing-sign-in").click()
        expect(gate).to_be_visible()
        assert page.evaluate(kept) == {"topic": LINK_TOPIC}, page.evaluate(kept)
        expect(page.locator("#account-topic")).to_have_text(copy["topic_kept"].replace("{topic}", LINK_TOPIC))
        expect(box).to_have_value("")
        page.locator("#gate-back").click()
        expect(gate).to_be_hidden()

        # One or two characters open nothing, and the composer's sentence says why.
        box.fill("ab")
        box.press("Enter")
        expect(gate).to_be_hidden()
        expect(short).to_be_visible()
        expect(short).to_have_text(copy["ask_short"])
        expect(short).to_have_attribute("role", "status")
        expect(box).to_have_accessible_description(f'{copy["ask_hint"]} {copy["ask_short"]}')
        assert box.get_attribute("aria-describedby") == "landing-ask-hint landing-ask-short"
        # Nothing typed so far has left the page.
        assert [line for line in audit["seen"] if TOPIC in line] == [], audit["seen"]

        # A topic: Enter does what the button does and opens the card for a new account.
        box.fill(TOPIC)
        box.press("Enter")
        expect(short).to_be_hidden()
        assert box.get_attribute("aria-describedby") == "landing-ask-hint", "the reason goes with the note"
        expect(gate).to_be_visible()
        expect(page.locator("#account-title")).to_have_text(copy["ask_title_create"])
        assert page.evaluate(kept) == {"topic": TOPIC, "origin": "landing"}, page.evaluate(kept)

        # Back, an emptied box forgets the topic the box kept.
        page.locator("#gate-back").click()
        expect(gate).to_be_hidden()
        box.fill("   ")
        page.locator("#landing-sign-in").click()
        expect(gate).to_be_visible()
        assert page.evaluate(kept) is None, page.evaluate(kept)
        page.locator("#gate-back").click()
        expect(gate).to_be_hidden()

        # The topic again, and the account: created here, or signed into.
        box.fill(TOPIC)
        if name == "create":
            box.press("Enter")
            expect(page.locator("#account-title")).to_have_text(copy["ask_title_create"])
        else:
            page.locator("#landing-sign-in").click()
            expect(page.locator("#account-title")).to_have_text(copy["ask_title_sign_in"])
        expect(gate).to_be_visible()
        page.locator("#account-email-input").fill(EMAIL)
        page.locator("#account-password").fill("secret-pass-123")
        page.locator("#account-submit").click()
        # This deployment checks no keys (ACCOUNTS.key_check is false), so the
        # workbench is what follows the card.
        expect_in_form()

        path = "/api/auth/register" if name == "create" else "/api/auth/login"
        sent = [request for request in audit["requests"] if request["path"] == path]
        assert [request["body"] for request in sent] == [{"email": EMAIL}], sent
        # The topic never left the page, before the account or after it.
        leaked = [line for line in audit["seen"] if TOPIC in line]
        assert leaked == [], leaked
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": f"landing_topic_{name}", "viewport": viewport,
                               "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


def _landing_kept_case(browser, base: str, locale: str) -> dict:
    """Issue #1868: the topic is back in the box after a reload, the sign-in card
    shows it, and the address of a web page is refused before the card opens."""
    copy = COPY[locale]
    state = {
        "verified": True, "keys_saved": False, "trial_runs_left": 1, "expired_session": False,
        "refused": False, "outage": None,
    }
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": [], "seen": []}
    context = _context(browser, base, locale, signed_in=False)
    _routes(context, base, audit, state)
    _ended_routes(context, state, [])
    page = context.new_page()
    page.set_viewport_size(PHONE)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    box, note = page.locator("#landing-topic"), page.locator("#landing-ask-short")
    gate, line = page.locator("#gate"), page.locator("#account-topic")

    def expect_on_card(topic: str) -> None:
        expect(gate).to_be_visible()
        expect(line).to_be_visible()
        expect(line).to_have_text(copy["topic_kept"].replace("{topic}", topic))

    def put_card_down() -> None:
        page.locator("#gate-back").click()
        expect(gate).to_be_hidden()

    try:
        _open(page, base)
        page.locator("#landing-sign-in").click()
        expect(gate).to_be_visible()
        expect(line).to_be_hidden()
        put_card_down()

        # A web page is not opened: Enter and the button say so, until the next edit.
        for press in (lambda: box.press("Enter"), lambda: page.locator("#landing-ask-button").click()):
            box.fill("https://www.nature.com/articles/x")
            press()
            expect(note).to_be_visible()
            expect(note).to_have_text(copy["web_address"])
            expect(box).to_have_accessible_description(f'{copy["ask_hint"]} {copy["web_address"]}')
            expect(gate).to_be_hidden()
            box.press("End")
            box.press("Backspace")
            expect(note).to_be_hidden()
        # The preview looks a paper up by these, so they are topics.
        for topic in ("https://doi.org/10.1038/x", "https://arxiv.org/abs/2401.00001", "<b>x</b>"):
            box.fill(topic)
            box.press("Enter")
            expect(note).to_be_hidden()
            expect_on_card(topic)
            put_card_down()

        # The longest topic the box takes, without a space to break at: nothing
        # is cut off sideways, and the card scrolls to its button.
        box.fill("x" * 300)
        box.press("Enter")
        expect_on_card("x" * 300)
        assert page.evaluate("""() => ["#account-topic", "#gate .gate__card"].every((selector) => {
            const node = document.querySelector(selector);
            return node.scrollWidth <= node.clientWidth;
        })""")
        page.locator("#account-submit").scroll_into_view_if_needed()
        expect(page.locator("#account-submit")).to_be_in_viewport(ratio=1)
        put_card_down()

        # Reloaded, the box has the topic again, and "Create account" keeps it.
        box.fill(TOPIC)
        box.press("Enter")
        expect_on_card(TOPIC)
        page.reload(wait_until="domcontentloaded")
        expect(gate).to_be_hidden()
        expect(box).to_have_value(TOPIC)
        page.locator("#landing-create").click()
        expect_on_card(TOPIC)
        page.locator("#account-toggle").click()  # Signing in shows it as well.
        expect(page.locator("#account-title")).to_have_text(copy["ask_title_sign_in"])
        expect_on_card(TOPIC)
        page.locator("#account-toggle").click()
        page.locator("#account-email-input").fill(EMAIL)
        page.locator("#account-password").fill("secret-pass-123")
        page.locator("#account-submit").click()
        expect(gate).to_be_hidden()
        expect(page.locator("#topic")).to_have_value(TOPIC)

        assert [request["path"] for request in audit["requests"]] == ["/api/auth/register"], audit["requests"]
        leaked = [entry for entry in audit["seen"] if TOPIC in entry]
        assert leaked == [], leaked
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": "landing_kept", "viewport": PHONE, "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


def _verify_notice_case(browser, base: str, locale: str) -> dict:
    """Issue #1384: start-page verify notice on phone and collapsed desktop."""
    copy = COPY[locale]
    corrected = "fixed@example.test"
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": []}
    state = {"verified": False, "keys_saved": True, "trial_runs_left": 0, "resend": "sent", "notices": True}

    def expect_single_notice(page: Page, where: str, email: str, *, can_correct: bool = True) -> None:
        sidebar_notice = page.locator("#verify-notice")
        compose_notice = page.locator("#compose-verify-notice")
        expected_text = copy["notice"].replace(EMAIL, email)
        if where == "compose":
            expect(compose_notice).to_be_visible()
            expect(compose_notice).to_be_in_viewport()
            expect(sidebar_notice).to_be_hidden()
            expect(page.locator("#compose-verify-text")).to_have_text(expected_text)
            expect(page.locator("#compose-verify-resend")).to_have_text(copy["resend"])
            if can_correct:
                expect(page.locator("#compose-verify-correct")).to_be_visible()
                expect(page.locator("#compose-verify-correct")).to_have_text(copy["correct"])
            else:
                expect(page.locator("#compose-verify-correct")).to_be_hidden()
        elif where == "sidebar":
            expect(sidebar_notice).to_be_visible()
            expect(sidebar_notice).to_be_in_viewport()
            expect(compose_notice).to_be_hidden()
            expect(page.locator("#verify-text")).to_have_text(expected_text)
            expect(page.locator("#verify-resend")).to_have_text(copy["resend"])
            if can_correct:
                expect(page.locator("#verify-correct")).to_be_visible()
                expect(page.locator("#verify-correct")).to_have_text(copy["correct"])
            else:
                expect(page.locator("#verify-correct")).to_be_hidden()
        else:
            expect(sidebar_notice).to_be_hidden()
            expect(compose_notice).to_be_hidden()
        expect(page.get_by_role("status").filter(has_text=email)).to_have_count(0 if where == "none" else 1)

    # 1. Phone (390x844): visible on start page without opening the menu, fits first screen,
    #    Send again sends one request, Wrong address? Change it opens the correction form,
    #    and opening/closing the menu keeps strictly one notice in the a11y tree.
    context = _context(browser, base, locale, signed_in=True)
    _routes(context, base, audit, state)
    page = context.new_page()
    page.set_viewport_size(PHONE)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        _open(page, base)
        expect(page.locator("html")).to_have_attribute("data-boot", "ready")
        expect_single_notice(page, "compose", EMAIL)

        topic_box = page.locator("#topic").bounding_box()
        run_box = page.locator("#run-btn").bounding_box()
        assert topic_box is not None and run_box is not None
        assert topic_box["y"] + topic_box["height"] <= PHONE["height"], (locale, topic_box)
        assert run_box["y"] + run_box["height"] <= PHONE["height"], (locale, run_box)
        overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert overflow <= 1, (locale, overflow)

        page.locator("#compose-verify-resend").click()
        _toast(page, copy["sent"])
        assert audit["requests"] == [{"method": "POST", "path": "/api/auth/verify/resend", "body": None}]

        page.locator("#compose-verify-correct").click()
        expect(page.locator("#account-settings")).to_be_visible()
        expect(page.locator("#settings-email")).to_have_value(EMAIL)
        expect(page.locator("#settings-email")).to_be_focused()
        page.locator("#settings-email").fill(corrected)
        page.locator("#settings-email-password").fill("secret-pass-123")
        page.locator("#settings-email-submit").click()
        wait_for_count(page, audit["requests"], 2, "resend and email correction")
        page.locator("#settings-close").click()
        expect(page.locator("#gate")).to_be_hidden()
        expect_single_notice(page, "compose", corrected)

        _open_phone_sidebar(page)
        expect_single_notice(page, "sidebar", corrected)
        page.keyboard.press("Escape")
        expect_single_notice(page, "compose", corrected)

        _set_hidden(page, True)
        state["verified"] = True
        _set_hidden(page, False)
        expect_single_notice(page, "none", corrected)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": "verify_notice_phone", "state": state, **audit})
        raise
    finally:
        context.close()

    # 2. Phone with mail notices disabled: Wrong address? Change it stays hidden.
    no_mail_state = {"verified": False, "keys_saved": True, "trial_runs_left": 0, "resend": "sent", "notices": False}
    context = _context(browser, base, locale, signed_in=True)
    _routes(context, base, audit, no_mail_state)
    page = context.new_page()
    page.set_viewport_size(PHONE)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        _open(page, base)
        expect(page.locator("html")).to_have_attribute("data-boot", "ready")
        expect_single_notice(page, "compose", EMAIL, can_correct=False)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": "verify_notice_no_mail", **audit})
        raise
    finally:
        context.close()

    # 3. Desktop (1440x900): sidebar open -> sidebar notice; collapsed -> start-page notice.
    desktop_state = {"verified": False, "keys_saved": True, "trial_runs_left": 0, "resend": "sent", "notices": True}
    context = _context(browser, base, locale, signed_in=True)
    _routes(context, base, audit, desktop_state)
    page = context.new_page()
    page.set_viewport_size(DESKTOP)
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        _open(page, base)
        expect(page.locator("html")).to_have_attribute("data-boot", "ready")
        expect_single_notice(page, "sidebar", EMAIL)
        page.locator("#collapse-btn").click()
        expect_single_notice(page, "compose", EMAIL)
        page.locator("#collapse-btn").click()
        expect_single_notice(page, "sidebar", EMAIL)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "case": "verify_notice_desktop", **audit})
        raise
    finally:
        context.close()

    # 4. Verified account and no-account deployment show neither notice at phone or desktop width.
    for variant, extra in (("verified", {"verified": True}), ("no_accounts", {"verified": True, "no_accounts": True})):
        for viewport in (PHONE, DESKTOP):
            vstate = {"verified": True, "keys_saved": True, "trial_runs_left": 0, "resend": "sent", **extra}
            context = _context(browser, base, locale, signed_in=not vstate.get("no_accounts"))
            _routes(context, base, audit, vstate)
            page = context.new_page()
            page.set_viewport_size(viewport)
            page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
            try:
                _open(page, base)
                expect(page.locator("html")).to_have_attribute("data-boot", "ready")
                expect(page.locator("#verify-notice")).to_be_hidden()
                expect(page.locator("#compose-verify-notice")).to_be_hidden()
            except Exception:  # noqa: BLE001 - preserve the browser's visible failure
                capture_failure(page, {"locale": locale, "case": f"verify_notice_{variant}", "viewport": viewport})
                raise
            finally:
                context.close()

    assert not audit["unexpected"], audit["unexpected"]
    assert not audit["page_errors"], audit["page_errors"]
    return audit


CROSS_TAB_CASES = (
    "form", "verified_link", "completed", "running", "delete", "unanswered", "upload", "upload_unanswered",
    "password", "code_form", "code_report", "blocked_storage",
)


def _cross_tab_case(browser, base: str, locale: str, name: str) -> dict:
    """A real peer storage event clears only the account that explicitly left."""
    state = {"verified": True, "keys_saved": True, "trial_runs_left": 1,
             "refused": False, "outage": None}
    audit = {"requests": [], "me": 0, "unexpected": [], "page_errors": []}
    uploading = name.startswith("upload")
    context = _context(browser, base, locale, signed_in=name != "blocked_storage")
    _routes(context, base, audit, state)
    _ended_routes(context, state, [])
    held_uploads: list[Route] = []
    mutations: list[str] = []
    progress_reads: list[str] = []
    reads_after_exit: list[str] = []
    other_token = "fixture-second-account-session"
    other_email = "another@example.test"
    code = "fixture-independent-payer"

    def intercept(route: Route) -> None:
        request = route.request
        path = urlsplit(request.url).path
        method = request.method
        if urlsplit(request.url).netloc != urlsplit(base).netloc:
            audit["unexpected"].append(f"External request: {method} {request.url}")
            route.abort()
            return
        if path in {"/api/auth/logout", "/api/auth/delete-account", "/api/auth/password"} and method == "POST":
            assert request.headers.get("authorization") == f"Bearer {SESSION_TOKEN}"
            mutations.append(path)
            audit["requests"].append({"method": method, "path": path})
            if path != "/api/auth/password":
                state["refused"] = True
            if name == "unanswered":
                route.abort()
            else:
                route.fulfill(status=204, body="")
        elif method == "POST" and path == "/api/papers" and uploading:
            audit["requests"].append({"method": method, "path": path})
            held_uploads.append(route)
        elif method == "GET" and path == "/api/quota":
            if state["refused"] and request.headers.get("authorization") == f"Bearer {SESSION_TOKEN}":
                reads_after_exit.append(path)
                _json(route, {"detail": "Sign in again."}, status=401)
            else:
                _json(route, {"limit": 2, "used": 0, "remaining": 2})
        elif (uploading and path == "/api/access/check"
              and request.headers.get("authorization") == f"Bearer {SESSION_TOKEN}" and not state["refused"]):
            _json(route, {**_access(state), "daily_quota": True})
        elif name.startswith("code_") and path == "/api/access/check" and request.headers.get("x-access-code") == code:
            _json(route, {"ok": True, "plan_preview": False, "daily_quota": False, "accounts": _accounts(state)})
        elif method == "POST" and path == "/api/auth/login" and name != "blocked_storage":
            body = json.loads(request.post_data)
            assert body["email"] == other_email
            audit["requests"].append({"method": method, "path": path})
            state["email"] = other_email
            _json(route, {"token": other_token, **_account(state)})
        elif request.headers.get("authorization") == f"Bearer {other_token}":
            if path == "/api/access/check":
                _json(route, _access(state))
            elif path == "/api/auth/me":
                _json(route, _account(state))
            elif path == "/api/runs":
                _json(route, {"runs": [], "total": 0, "active_runs": [], "at_capacity": False})
            elif path == "/api/auth/keys":
                _json(route, _saved_keys(state))
            elif path == "/health":
                route.fallback()
            else:
                audit["unexpected"].append(f"New account: {method} {path}")
                route.abort()
        elif name == "running" and method == "GET" and path in {f"/api/runs/{RUN_ID}", f"/api/runs/{RUN_ID}/progress"}:
            if path.endswith("/progress"):
                progress_reads.append(path)
            _json(route, {"run_id": RUN_ID, "topic": TOPIC, "state": "running", "stage": "Research",
                          "steps": [], "steps_next_cursor": 0, "elapsed_seconds": 5,
                          "artifacts": [], "viewer_can_modify": True})
        else:
            route.fallback()

    context.route("**/*", intercept)
    if name == "blocked_storage":
        context.add_init_script("Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('Blocked', 'SecurityError'); } })")
    a, b = context.new_page(), context.new_page()

    def menu_item(page: Page, selector: str) -> None:
        _open_phone_sidebar(page)
        page.locator("#account-menu-button").click()
        page.locator(selector).click()

    def sign_in(page: Page, email: str) -> None:
        page.locator("#landing-sign-in").click()
        page.locator("#account-email-input").fill(email)
        page.locator("#account-password").fill("secret-pass-123")
        page.locator("#account-submit").click()
        expect(page.locator("#account-badge")).to_be_visible()
        expect(page.locator("#gate")).to_be_hidden()

    try:
        for page in (a, b):
            page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
        _open(a, base)
        if name == "blocked_storage":
            sign_in(a, EMAIL)
        expect(a.locator("html")).to_have_attribute("data-boot", "ready")
        if name.startswith("code_"):
            a.evaluate("code => localStorage.setItem('access-code', code)", code)
        path = f"/run/{RUN_ID}" if name in {"completed", "running", "code_report"} else "/"
        if name == "verified_link":
            path = f"/verify?token={GOOD_TOKEN}"
        _open(b, base, path)
        if name == "blocked_storage":
            sign_in(b, EMAIL)
        expect(b.locator("html")).to_have_attribute("data-boot", "ready")
        if name.startswith("code_"):
            expect(b.locator("#code-badge")).to_be_visible()
        else:
            expect(b.locator("#account-badge")).to_be_visible()
        if name in {"completed", "code_report"}:
            expect(b.locator("#pane-run")).to_contain_text(REPORT_SENTENCE)
        elif name == "running":
            expect(b.locator("#pane-run")).to_be_visible()
            wait_for_count(b, progress_reads, 1, "first progress read")
        else:
            b.locator("#topic").fill(TOPIC)
        b.evaluate("window.signOutEvents = []; addEventListener('storage', e => window.signOutEvents.push(e.key))")
        if uploading:
            # The next quota read would refuse the old session. Drain must win it.
            b.locator("#pdf-input").set_input_files({"name": "fixture.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-fixture"})
            wait_for_count(b, held_uploads, 1, "held paper upload")
            expect(b.locator("#attachment")).to_have_attribute("data-loading", "true")
        if name in {"delete", "password"}:
            menu_item(a, "#account-manage")
            if name == "delete":
                a.locator("#settings-delete-password").fill("secret-pass-123")
                a.once("dialog", lambda dialog: dialog.accept())
                a.locator("#settings-delete-submit").click()
            else:
                a.locator("#settings-current-password").fill("secret-pass-123")
                a.locator("#settings-new-password").fill("new-secret-pass-456")
                a.locator("#settings-password-submit").click()
                expect(a.locator("#gate")).to_be_hidden()
        else:
            menu_item(a, "#account-exit")
        if name in {"password", "blocked_storage", "code_form", "code_report"}:
            b.wait_for_timeout(300)
            if name.startswith("code_"):
                expect(b.locator("#code-badge")).to_be_visible()
                if name == "code_report":
                    expect(b.locator("#pane-run")).to_contain_text(REPORT_SENTENCE)
                    expect(b).to_have_url(f"{base}/run/{RUN_ID}")
                else:
                    expect(b.locator("#topic")).to_have_value(TOPIC)
                assert b.evaluate("localStorage.getItem('access-code')") == code
            else:
                expect(b.locator("#account-badge")).to_be_visible()
                expect(b.locator("#topic")).to_have_value(TOPIC)
                assert b.evaluate("window.signOutEvents") == []
        else:
            expect(a.locator("#account-badge")).to_be_hidden()
            if uploading:
                b.wait_for_function("window.signOutEvents.includes('signed-out')")
                expect(b.locator("#topic")).to_have_value(TOPIC)
                expect(b.locator("#account-badge")).to_be_visible()
                expect(b.locator("#attachment")).to_have_attribute("data-loading", "true")
                # Re-sign-in before the old paid reply arrives: B must not adopt it.
                sign_in(a, other_email)
                if name == "upload_unanswered":
                    held_uploads.pop().abort()
                else:
                    _json(held_uploads.pop(), {"paper_id": PAPER_ID, "title": "Waiting paper", "commercialization_topic": TOPIC})
            expect(b).to_have_url(f"{base}/")
            expect(b.locator("#landing")).to_be_visible()
            expect(b.locator("#account-badge")).to_be_hidden()
            expect(b.locator("#gate")).to_be_hidden()
            expect(b.locator("#topic")).to_have_value("")
            expect(b.locator("#attachment")).to_be_hidden()
            expect(b.locator("#paid-receipt-notice")).to_be_hidden()
            expect(b.locator("#runlist")).to_be_empty()
            expect(b.locator("#pane-run")).to_be_hidden()
            assert not b.locator("#toasts").filter(has_text=COPY[locale]["session_ended"]).count()
            if not uploading:
                sign_in(a, other_email)
            expect(a.locator("#account-email")).to_have_text(other_email)
            b.wait_for_timeout(300)
            expect(b.locator("#landing")).to_be_visible()
            expect(b.locator("#account-badge")).to_be_hidden()
            assert b.evaluate("localStorage.getItem('session-token')") == other_token
            if name == "running":
                before = len(progress_reads)
                b.wait_for_timeout(1600)
                assert len(progress_reads) == before, "The signed-out tab kept polling the run"
            if name in {"form", "upload_unanswered"}:
                # Signing in here must be explicit; the in-document landing is reusable.
                sign_in(b, other_email)
                expect(b.locator("#account-email")).to_have_text(other_email)
                expect(b.locator("#topic")).to_have_value("")
                expect(b.locator("#landing")).to_be_hidden()
                b.locator("#topic").fill(TOPIC)
                expect(b.locator("#run-btn")).to_be_enabled()
        assert mutations == ["/api/auth/delete-account" if name == "delete" else
                             "/api/auth/password" if name == "password" else "/api/auth/logout"], mutations
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
        assert not reads_after_exit, reads_after_exit
    except Exception:  # noqa: BLE001 - save the real browser state before propagating the failure
        capture_failure(b, {"case": f"account-peer-{name}", "locale": locale})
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
            return JSONResponse({"detail": "No API exists in the account-start fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    @app.get("/verify")
    @app.get("/run/{run_id}")
    @app.get("/compare/{run_a}/{run_b}")
    def index(run_id: str = "", run_a: str = "", run_b: str = ""):
        return FileResponse(PROJECT_ROOT / "web/index.html")

    cases = (
        "unverified", "unverified_upload", "verified_other_tab", "verified_elsewhere",
        "keys_close", "keys_save", "trial", "session_ended",
        "session_ended_paper_same", "session_ended_paper_other",
        "resend_sent", "resend_cooldown", "resend_verified", "verify_stored", "verify_stored_used",
    )
    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            audits = [
                _case(browser, base, locale, name)
                for locale in ("en-US", "zh-CN")
                for name in cases
            ] + [
                _verify_notice_case(browser, base, locale)
                for locale in ("en-US", "zh-CN")
            ] + [
                _ended_case(browser, base, locale, viewport, name)
                for locale in ("en-US", "zh-CN")
                for viewport in (PHONE, DESKTOP)
                for name in ENDED_CASES
            ] + [
                _link_case(browser, base, locale, viewport, name)
                for locale in ("en-US", "zh-CN")
                for viewport in (PHONE, DESKTOP)
                for name in LINK_CASES
            ] + [
                _cross_tab_case(browser, base, locale, name)
                for locale in ("en-US", "zh-CN")
                for name in CROSS_TAB_CASES
            ] + [
                # The home page's box, at a phone's width in both languages (#1817).
                _landing_topic_case(browser, base, locale, PHONE, name)
                for locale in ("en-US", "zh-CN")
                for name in LANDING_CASES
            ] + [
                _landing_kept_case(browser, base, locale)
                for locale in ("en-US", "zh-CN")
            ]
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({
        "status": "passed",
        "browser": "chromium",
        "languages": ["en-US", "zh-CN"],
        "phone_width": PHONE["width"],
        "cases_per_language": len(cases),
        "ended_session_cases_per_language_and_width": len(ENDED_CASES),
        "link_cases_per_language_and_width": len(LINK_CASES),
        "cross_tab_cases_per_language": len(CROSS_TAB_CASES),
        "landing_topic_cases_per_language": len(LANDING_CASES),
        "account_mutations": sum(len(audit["requests"]) for audit in audits),
        "api_requests_reaching_server": len(reached_server),
        "paid_provider_requests": 0,
        "mail_sent": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
