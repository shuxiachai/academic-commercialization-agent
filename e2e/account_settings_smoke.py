"""Saved keys and account self-service in real Chromium.

The settings forms have offline DOM contracts and their server routes have API
tests, but this journey joins the shipped page to its fetch layer: it saves,
changes, checks, removes and tab-holds API keys, keeps the notice preference,
downloads every assessment, changes the password and deletes the account.

All API replies are fulfilled in the browser. The loopback server exposes only
the shipped static files, so no account changes, provider request or mail can
leave the browser. English and Chinese each walk the complete journey, with
the email-correction journey at phone width; unexpected requests fail the audit.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.field_labels import expect_labels
from e2e.landing_reads import answer_landing_read
from e2e.request_wait import wait_for_count
from e2e.smoke_report import capture_failure


EMAIL = "reader@example.test"
OLD_PASSWORD = "correct-password"
NEW_PASSWORD = "replacement-password"
SESSION_TOKEN = "fixture-session-token"
LLM_KEY = "sk-fixture-model-FULL-9AbC"
SEARCH_KEY = "tvly-fixture-search-FULL-7XyZ"
MODEL = "qwen3.8-27b"
NEW_MODEL = "qwen3.8-max"
PHONE = {"width": 390, "height": 844}
WIDE = {"width": 1280, "height": 900}
RESULT_WIDE = {"width": 1440, "height": 900}

ACCOUNTS = {
    "enabled": True,
    "signup_open": True,
    "signup": "open",
    "access_codes": True,
    "key_check": True,
    "contact": None,
    "plan_preview": False,
    "daily_quota": False,
    "password_reset": True,
    "notices": True,
    "admin_funded": False,
    "trial_runs": 0,
}

COPY = {
    "en-US": {
        "settings": "Account",
        "notify": "Notifications",
        "saved": "Saved with your account",
        "checked": "Checked at",
        "tab": "In this tab only, not saved",
        "wrong_password": "The current password was not accepted.",
        "weak_password": ("Choose a new password of at least 10 characters that differs from "
                          "both your current password and your email."),
        "credentials": "That email and password were not accepted.",
        "network": "Cannot reach the server. Check your connection and try again.",
        "delete_unknown": "No answer came back, so the account may already be deleted. Reload the page to see whether it was.",
        "export": "Download all my assessments",
        "export_running": "Making the file.",
        "export_failed": "The download failed, and no file was saved. Try again.",
        "export_already": "A download of your assessments is already running.",
        "delete_confirm": "Delete this account and everything in it? This cannot be undone.",
        "link_missing_title": "Open the link in your email again",
        "link_missing_text": "This page needs the link from the email. Opening it again is safe if you have not finished yet.",
        "link_missing_home": "Go to the start page",
        "key_labels": {
            "byok-provider": "LLM provider", "byok-llm-key": "Model API key", "byok-model": "Model name",
            "byok-search": "Web search service", "byok-search-key": "Search API key",
        },
        "settings_labels": {
            "settings-change-email": "New email address",
            "settings-change-password": "Current password",
            "settings-current-password": "Current password",
            "settings-new-password": "New password (at least 10 characters)",
            "settings-delete-password": "Password, to confirm",
        },
    },
    "zh-CN": {
        "settings": "账号",
        "notify": "通知",
        "saved": "保存到你的账号",
        "checked": "校验",
        "tab": "仅在当前标签页、未保存",
        "wrong_password": "当前密码不正确。",
        "weak_password": "新密码至少 10 个字符，且不能与当前密码或邮箱相同。",
        "credentials": "邮箱或密码不正确。",
        "network": "连接不上服务器，请检查网络后重试。",
        "delete_unknown": "没有收到回复，账号可能已经被注销。刷新页面即可确认是否已注销。",
        "export": "下载我的全部评估",
        "export_running": "正在生成文件",
        "export_failed": "下载失败，没有保存任何文件，请重试。",
        "export_already": "你的评估正在下载中",
        "delete_confirm": "确定注销此账号并删除全部数据吗？此操作无法恢复。",
        "link_missing_title": "请从邮件里重新打开链接",
        "link_missing_text": "这个页面需要邮件里的链接。如果还没有完成操作，可以放心再打开一次。",
        "link_missing_home": "返回首页",
        "key_labels": {
            "byok-provider": "模型服务商", "byok-llm-key": "模型 API Key", "byok-model": "模型名称",
            "byok-search": "联网检索服务", "byok-search-key": "检索 API Key",
        },
        "settings_labels": {
            "settings-change-email": "新邮箱地址",
            "settings-change-password": "当前密码",
            "settings-current-password": "当前密码",
            "settings-new-password": "新密码（至少 10 个字符）",
            "settings-delete-password": "输入密码以确认",
        },
    },
}


def _export_file() -> bytes:
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("2026-12-05-Fixture/report.md", "# Fixture")
        archive.writestr("index.json", "{}")
    return content.getvalue()


EXPORT_FILE = _export_file()
EXPORT_NAME = "assessments-2026-12-25.zip"
EXPORT_HEADERS = {
    "Content-Type": "application/zip",
    "Content-Disposition": f'attachment; filename="{EXPORT_NAME}"',
}


def _json(route: Route, value, *, status: int = 200, code: str | None = None,
          headers: dict[str, str] | None = None) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(value),
        headers={**({"X-Error-Code": code} if code else {}), **(headers or {})},
    )


def _body(request, audit: dict) -> dict | None:
    raw = request.post_data or ""
    try:
        body = json.loads(raw)
    except ValueError:
        audit["unexpected"].append(f"Unreadable body for {request.method} {urlsplit(request.url).path}: {raw!r}")
        return None
    if not isinstance(body, dict):
        audit["unexpected"].append(
            f"Non-object body for {request.method} {urlsplit(request.url).path}: {body!r}"
        )
        return None
    return body


def _saved(state: dict) -> dict:
    if not state["saved"]:
        return {"saved": False}
    return {
        "saved": True,
        "llm_provider": "qwen",
        "llm_model": state["model"],
        # api/main.py::_saved_keys_view returns account_keys.hint(), never a key.
        "llm_key_hint": f"…{LLM_KEY[-4:]}",
        "search": "tavily",
        "search_key_hint": f"…{SEARCH_KEY[-4:]}",
        "saved_at": "2026-12-05T08:00:00Z",
    }


def _session(state: dict) -> dict:
    return {
        "token": SESSION_TOKEN,
        "email": state.get("email", EMAIL),
        "admin": False,
        "verified": state.get("verified", True),
        "trial_runs_left": 0,
        "keys_saved": state["saved"],
    }


def _refusal(route: Route) -> None:
    _json(
        route,
        {"detail": "The current password was not accepted."},
        status=401,
        code="invalid_credentials",
    )


def _audit() -> dict[str, list]:
    return {name: [] for name in (
        "login", "logout", "save", "model", "typed_check", "check", "remove", "notify",
        "correction", "resend", "me", "password", "password_held", "export", "delete", "delete_held", "dialogs", "unexpected", "page_errors",
    )}


def _routes(context, base: str, audit: dict, state: dict) -> None:
    netloc = urlsplit(base).netloc

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        try:
            if url.netloc != netloc:
                audit["unexpected"].append(f"External request: {request.method} {request.url}")
                route.abort()
            elif request.method == "GET" and path == "/api/access/check":
                authorization = request.headers.get("authorization")
                if authorization == f"Bearer {SESSION_TOKEN}" and state["session_active"]:
                    _json(route, {
                        "ok": True,
                        "plan_preview": False,
                        "daily_quota": False,
                        "accounts": ACCOUNTS,
                        "account": {
                            "email": state.get("email", EMAIL),
                            "admin": False,
                            "verified": state.get("verified", True),
                            "notify_done": state["notify"],
                            "trial_runs_left": 0,
                            "keys_saved": state["saved"],
                        },
                    })
                else:
                    if authorization:
                        audit["unexpected"].append(
                            f"Refused invalid session for {request.method} {path}"
                        )
                    # api/main.py::_access_gate: no X-Error-Code for an anonymous session.
                    _json(route, {
                        "detail": "Sign in, or provide a valid access code.",
                        "accounts": ACCOUNTS,
                    }, status=401)
            elif request.method == "GET" and path == "/api/auth/config":
                _json(route, ACCOUNTS)
            elif request.method == "POST" and path == "/api/auth/login":
                body = _body(request, audit)
                audit["login"].append(body)
                if body == {"email": state.get("email", EMAIL), "password": state["password"]} and not state["deleted"]:
                    state["session_active"] = True
                    _json(route, _session(state))
                else:
                    _json(
                        route,
                        {"detail": "That email and password were not accepted."},
                        status=401,
                        code="invalid_credentials",
                    )
            elif path in {
                "/api/auth/logout", "/api/auth/me", "/api/auth/keys",
                "/api/auth/keys/check", "/api/auth/notify", "/api/auth/password",
                "/api/auth/delete-account", "/api/auth/export", "/api/auth/email/correct", "/api/auth/verify/resend", "/api/keys/check", "/api/runs",
            } and (
                request.headers.get("authorization") != f"Bearer {SESSION_TOKEN}"
                or not state["session_active"]
            ):
                audit["unexpected"].append(f"Refused invalid session for {request.method} {path}")
                _json(route, {
                    "detail": "Sign in, or provide a valid access code.",
                    "accounts": ACCOUNTS,
                }, status=401)
            elif request.method == "GET" and path == "/api/auth/me":
                audit["me"].append(state.get("email", EMAIL))
                _json(route, {
                    "email": state.get("email", EMAIL),
                    "admin": False,
                    "verified": state.get("verified", True),
                    "notify_done": state["notify"],
                    "trial_runs_left": 0,
                    "keys_saved": state["saved"],
                })
            elif request.method == "POST" and path == "/api/auth/email/correct":
                body = _body(request, audit)
                audit["correction"].append(body)
                fault = state.get("correction_fault")
                if body.get("current_password") != state["password"]:
                    _refusal(route)
                elif body.get("new_email") == "taken@example.test":
                    _json(route, {"detail": "Address taken"}, status=409, code="email_taken")
                elif fault == "cooldown":
                    wait = state.get("retry_after")
                    _json(route, {"detail": "Wait"}, status=429, code="verification_cooldown",
                          headers={"Retry-After": wait} if wait else None)
                elif fault == "reserved":
                    _json(route, {"detail": "Address reserved"}, status=403, code="address_reserved")
                elif body["new_email"].strip().lower() == state["email"]:
                    _json(route, {"detail": "Address unchanged"}, status=422, code="email_unchanged")
                elif state.get("hold_correction"):
                    state["held_correction"] = route
                else:
                    state["email"] = body["new_email"].strip().lower()
                    state["verified"] = False
                    if fault == "network":
                        route.abort("failed")
                    else:
                        _json(route, {**{key: value for key, value in _session(state).items() if key != "token"},
                                      "verification_sent": fault != "mail"}, status=202)
            elif request.method == "POST" and path == "/api/auth/verify/resend":
                audit["resend"].append(state.get("email", EMAIL))
                route.fulfill(status=202, body="")
            elif request.method == "GET" and path == "/api/runs":
                _json(route, {"runs": [], "total": 0, "active_runs": [], "at_capacity": False})
            elif request.method == "GET" and path == "/health":
                _json(route, {
                    "active_runs": 0,
                    "active_paid_operations": 0,
                    "max_concurrent": 5,
                    "retention_days": 30,
                })
            elif request.method == "POST" and path == "/api/auth/logout":
                audit["logout"].append(1)
                state["session_active"] = False
                route.fulfill(status=204, body="")
            elif request.method == "GET" and path == "/api/auth/keys":
                _json(route, _saved(state))
            elif request.method == "PUT" and path == "/api/auth/keys":
                body = _body(request, audit)
                audit["save"].append(body)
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
                    state["saved"] = True
                    state["model"] = MODEL
                    _json(route, _saved(state))
            elif request.method == "PATCH" and path == "/api/auth/keys":
                body = _body(request, audit)
                audit["model"].append(body)
                if body != {"llm_model": NEW_MODEL}:
                    audit["unexpected"].append(f"Unexpected saved-model body: {body!r}")
                    _json(route, {"detail": "Fixture model body did not match."}, status=422)
                elif not state["saved"]:
                    _json(route, {"detail": "No keys are saved with this account."}, status=409,
                          code="no_saved_keys")
                else:
                    state["model"] = NEW_MODEL
                    _json(route, _saved(state))
            elif request.method == "POST" and path == "/api/keys/check":
                body = _body(request, audit)
                audit["typed_check"].append(body)
                expected = {
                    "llm_provider": "qwen",
                    "llm_api_key": LLM_KEY,
                    "llm_model": MODEL,
                    "tavily_api_key": SEARCH_KEY,
                }
                if body != expected:
                    audit["unexpected"].append(f"Unexpected typed-key check body: {body!r}")
                    _json(route, {"detail": "Fixture key-check body did not match."}, status=422)
                else:
                    _json(route, {
                        "checked": True, "llm": "accepted", "model": "listed", "search": "accepted",
                    })
            elif request.method == "POST" and path == "/api/auth/keys/check":
                audit["check"].append(request.post_data)
                if not state["saved"]:
                    _json(route, {"detail": "No keys are saved with this account."}, status=409,
                          code="no_saved_keys")
                else:
                    _json(route, {"checked": True, "llm": "accepted", "model": "listed", "search": "accepted"})
            elif request.method == "DELETE" and path == "/api/auth/keys":
                audit["remove"].append(1)
                state["saved"] = False
                route.fulfill(status=204, body="")
            elif request.method == "POST" and path == "/api/auth/notify":
                body = _body(request, audit)
                audit["notify"].append(body)
                if body is None or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
                    audit["unexpected"].append(f"Unexpected notify body: {body!r}")
                    _json(route, {"detail": "Invalid notice preference."}, status=422)
                else:
                    state["notify"] = body["enabled"]
                    route.fulfill(status=204, body="")
            elif request.method == "POST" and path == "/api/auth/password" and state["hold_password"]:
                # Stands in for a request that ran out: the page ends it after 20 s as a lost connection.
                audit["password_held"].append(_body(request, audit))
                route.abort()
            elif request.method == "POST" and path == "/api/auth/password":
                body = _body(request, audit)
                audit["password"].append(body)
                if body is None or body.get("current_password") != state["password"]:
                    _refusal(route)
                elif body["new_password"] == EMAIL:
                    _json(route, {"detail": "The password must differ from the email address."}, status=422,
                          code="weak_password")
                elif body != {"current_password": state["password"], "new_password": NEW_PASSWORD}:
                    audit["unexpected"].append(f"Unexpected password body: {body!r}")
                    _json(route, {"detail": "The new password was not accepted."}, status=422,
                          code="weak_password")
                else:
                    state["password"] = NEW_PASSWORD
                    route.fulfill(status=204, body="")
            elif request.method == "GET" and path == "/api/auth/export":
                audit["export"].append(state["export"])
                if state["export"] == "refused":
                    _json(route, {"detail": "A download is already running."}, status=409, code="export_running")
                elif state["export"] == "held":
                    state["held_export"] = route      # answered by the journey
                else:
                    # "cut": what the page receives when the server breaks off a file it has begun.
                    whole = state["export"] == "whole"
                    route.fulfill(status=200, body=EXPORT_FILE if whole else EXPORT_FILE[:40], headers=EXPORT_HEADERS)
            elif request.method == "POST" and path == "/api/auth/delete-account" and state["hold_delete"]:
                audit["delete_held"].append(_body(request, audit))
                route.abort()
            elif request.method == "POST" and path == "/api/auth/delete-account":
                body = _body(request, audit)
                audit["delete"].append(body)
                if body != {"password": state["password"]}:
                    _refusal(route)
                else:
                    state["deleted"] = True
                    state["saved"] = False
                    state["session_active"] = False
                    _json(route, {"runs": 2, "uploads": 1})
            elif request.method == "GET" and answer_landing_read(route):
                pass
            elif request.method in {"GET", "HEAD", "OPTIONS"} and (
                path in {"/", "/email-change"} or path.startswith("/static/")
            ):
                route.continue_()
            else:
                audit["unexpected"].append(f"{request.method} {path}")
                route.abort()
        except Exception as exc:  # noqa: BLE001 - a route must answer so Chromium cannot hang
            audit["unexpected"].append(f"Route handler failed for {request.method} {path}: {exc!r}")
            try:
                _json(route, {"detail": "The browser fixture could not answer this request."}, status=500)
            except Exception:  # noqa: BLE001 - the route may already have been answered
                pass

    context.route("**/*", intercept)


def _open_menu_item(page: Page, selector: str) -> None:
    account_button = page.locator("#account-menu-button")
    # At phone width the account menu sits in the off-screen sidebar drawer,
    # which stays "visible" to Playwright, so open the drawer first.
    mobile_menu = page.locator("#mobile-menu")
    if mobile_menu.is_visible() and mobile_menu.get_attribute("aria-expanded") != "true":
        mobile_menu.click()
        expect(mobile_menu).to_have_attribute("aria-expanded", "true")
    expect(account_button).to_be_visible()
    account_button.click()
    item = page.locator(selector)
    expect(item).to_be_visible()
    item.click()


def _sign_in(page: Page, password: str) -> None:
    expect(page.locator("#account-form")).to_be_visible()
    page.locator("#account-email-input").fill(EMAIL)
    page.locator("#account-password").fill(password)
    page.locator("#account-submit").click()


def _visible_text(locator, text: str) -> None:
    expect(locator).to_be_visible()
    expect(locator).to_contain_text(text)


def _assert_token_not_kept(page: Page, token: str) -> None:
    assert token not in page.url and "token=" not in page.url, page.url
    kept = page.evaluate("""token => {
        const has = store => {
            for (let i = 0; i < store.length; i++) {
                const key = store.key(i);
                if (key.includes(token) || String(store.getItem(key)).includes(token)) return true;
            }
            return false;
        };
        return {
            local: has(localStorage),
            session: has(sessionStorage),
            state: JSON.stringify(history.state).includes(token),
        };
    }""", token)
    assert kept == {"local": False, "session": False, "state": False}, kept


def _expect_link_missing(page: Page, copy: dict) -> None:
    missing = page.locator("#email-link-missing")
    expect(missing).to_be_visible()
    expect(page.locator("#email-link-missing-title")).to_have_text(copy["link_missing_title"])
    expect(page.locator("#email-link-missing-title")).to_be_focused()
    expect(missing).to_contain_text(copy["link_missing_text"])
    home = page.locator("#email-link-missing-home")
    expect(home).to_have_text(copy["link_missing_home"])
    expect(home).to_have_attribute("href", "/")
    expect(missing.locator("form, button")).to_have_count(0)
    expect(page.locator("#email-change-confirm")).to_be_hidden()
    expect(page.locator("#reset-form")).to_be_hidden()
    expect(page.locator("#account-form")).to_be_hidden()
    expect(page.locator("#gate-form")).to_be_hidden()


def _email_evidence(page: Page, name: str) -> None:
    """Optional review evidence from the real 390px browser, outside the repo."""
    directory = os.getenv("E2E_ARTIFACT_DIR")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(path / f"{name}.png"))


def _assert_keys_absent(page: Page) -> None:
    page_text = page.locator("body").inner_text()
    page_html = page.content()
    input_values = page.locator("input").evaluate_all("fields => fields.map(field => field.value)")
    textarea_values = page.locator("textarea").evaluate_all("fields => fields.map(field => field.value)")
    for key in (LLM_KEY, SEARCH_KEY):
        assert key not in page_text, f"A full key was rendered in page text: {key}"
        assert key not in page_html, f"A full key remained in the page DOM: {key}"
        assert all(key not in value for value in input_values), f"A full key remained in an input: {key}"
        assert all(key not in value for value in textarea_values), f"A full key remained in a textarea: {key}"


def _download_everything(page: Page, audit: dict, state: dict, copy: dict) -> None:
    """Both buttons of the Account panel: refused, broken off, and a file saved."""
    main, beside_deletion = page.locator("#settings-export"), page.locator("#settings-delete-export")
    for button in (main, beside_deletion):
        _visible_text(button, copy["export"])
    main.click()
    error = page.locator("#settings-export-error")
    _visible_text(error, copy["export_already"])
    state["export"] = "cut"
    main.click()
    _visible_text(error, copy["export_failed"])
    expect(main).to_be_enabled()

    state["export"] = "held"
    beside_deletion.click()
    _visible_text(page.locator("#settings-delete-export-status"), copy["export_running"])
    expect(main).to_be_disabled()
    expect(beside_deletion).to_be_disabled()
    expect(error).to_be_hidden()
    wait_for_count(page, audit["export"], 3, "download requests")
    with page.expect_download() as download:
        state["held_export"].fulfill(status=200, body=EXPORT_FILE, headers=EXPORT_HEADERS)
    assert download.value.suggested_filename == EXPORT_NAME, download.value.suggested_filename
    with open(download.value.path(), "rb") as saved:
        assert saved.read() == EXPORT_FILE, "The saved file must be the one that was sent."
    expect(page.locator("#settings-delete-export-status")).to_be_hidden()

    state["export"] = "whole"
    with page.expect_download():
        main.click()
    expect(main).to_be_enabled()
    assert audit["export"] == ["refused", "cut", "held", "whole"], audit["export"]


def _journey(browser, base: str, locale: str, *, phone: bool) -> dict:
    copy = COPY[locale]
    audit = _audit()
    state = {
        "saved": False,
        "model": MODEL,
        "notify": False,
        "password": OLD_PASSWORD,
        "deleted": False,
        "session_active": False,
        "hold_password": False,
        "hold_delete": False,
        "export": "refused",
        "held_export": None,
    }
    context = browser.new_context(locale=locale, viewport=PHONE if phone else WIDE)
    _routes(context, base, audit, state)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))

    def accept_dialog(dialog) -> None:
        audit["dialogs"].append({"type": dialog.type, "message": dialog.message})
        dialog.accept()

    page.on("dialog", accept_dialog)
    try:
        response = page.goto(f"{base}/#sign-in", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The account-settings fixture page did not load."
        _sign_in(page, OLD_PASSWORD)

        # An account without saved keys opens this form immediately after sign-in.
        expect(page.locator("#byok-form")).to_be_visible()
        save_box = page.locator("#byok-save")
        expect(save_box).to_be_checked()
        page.locator("#byok-provider").select_option("qwen")
        page.locator("#byok-llm-key").fill(LLM_KEY)
        page.locator("#byok-model").fill(MODEL)
        page.locator("#byok-search").select_option("tavily")
        page.locator("#byok-search-key").fill(SEARCH_KEY)
        expect_labels(page, "#byok-form", copy["key_labels"])
        page.locator("#byok-submit").click()
        wait_for_count(page, audit["typed_check"], 1, "typed-key checks")
        wait_for_count(page, audit["save"], 1, "saved-key requests")
        expect(page.locator("#gate")).to_be_hidden()

        _open_menu_item(page, "#account-keys")
        saved = page.locator("#byok-saved-text")
        _visible_text(saved, copy["saved"])
        expect(saved).to_contain_text("Qwen")
        expect(saved).to_contain_text(MODEL)
        expect(saved).to_contain_text(LLM_KEY[-4:])
        expect(saved).to_contain_text(SEARCH_KEY[-4:])
        _assert_keys_absent(page)

        page.locator("#byok-saved-model").fill(NEW_MODEL)
        page.locator("#byok-saved-model-save").click()
        wait_for_count(page, audit["model"], 1, "saved-model requests")
        wait_for_count(page, audit["check"], 1, "automatic saved-key checks")
        expect(saved).to_contain_text(NEW_MODEL)
        expect(saved).to_contain_text(LLM_KEY[-4:])
        expect(saved).to_contain_text(SEARCH_KEY[-4:])
        _assert_keys_absent(page)

        page.locator("#byok-saved-check-now").click()
        wait_for_count(page, audit["check"], 2, "saved-key checks")
        checked = page.locator("#byok-saved-check")
        _visible_text(checked, copy["checked"])
        expect(checked).to_contain_text("Alibaba Model Studio")
        expect(checked).to_contain_text("Tavily")

        page.locator("#byok-saved-remove").click()
        wait_for_count(page, audit["remove"], 1, "saved-key removals")
        expect(page.locator("#byok-saved")).to_be_hidden()
        expect(page.locator("#byok-new")).to_be_visible()
        expect(page.locator("#byok-llm-key")).to_be_visible()
        expect(page.locator("#byok-search-key")).to_be_visible()

        expect(save_box).to_be_checked()
        save_box.uncheck()
        page.locator("#byok-provider").select_option("qwen")
        page.locator("#byok-llm-key").fill(LLM_KEY)
        page.locator("#byok-model").fill(MODEL)
        page.locator("#byok-search").select_option("tavily")
        page.locator("#byok-search-key").fill(SEARCH_KEY)
        page.locator("#byok-submit").click()
        wait_for_count(page, audit["typed_check"], 2, "typed-key checks")
        page.wait_for_load_state("networkidle")
        expect(page.locator("#gate")).to_be_hidden()
        assert len(audit["save"]) == 1, "Tab-only keys must not be saved with the account."

        _open_menu_item(page, "#account-keys")
        tab = page.locator("#byok-tab-text")
        _visible_text(tab, copy["tab"])
        expect(tab).to_contain_text(MODEL)
        expect(tab).to_contain_text(LLM_KEY[-4:])
        expect(tab).to_contain_text(SEARCH_KEY[-4:])
        _assert_keys_absent(page)
        page.locator("#byok-tab-clear").click()
        expect(page.locator("#byok-tab")).to_be_hidden()
        expect(page.locator("#byok-new")).to_be_visible()
        page.locator("#byok-skip").click()

        _open_menu_item(page, "#account-manage")
        _visible_text(page.locator("#account-settings-title"), copy["settings"])
        _visible_text(page.locator("#settings-notify-title"), copy["notify"])
        notify = page.locator("#settings-notify")
        expect(notify).not_to_be_checked()
        notify.check()
        wait_for_count(page, audit["notify"], 1, "notice changes")
        expect(notify).to_be_checked()
        page.locator("#settings-close").click()
        _open_menu_item(page, "#account-manage")
        expect(page.locator("#settings-notify")).to_be_checked()
        notify.uncheck()
        wait_for_count(page, audit["notify"], 2, "notice changes")
        expect(notify).not_to_be_checked()
        notify.check()
        wait_for_count(page, audit["notify"], 3, "notice changes")
        expect(notify).to_be_checked()

        _download_everything(page, audit, state, copy)

        state["hold_password"] = True
        page.locator("#settings-current-password").fill(OLD_PASSWORD)
        page.locator("#settings-new-password").fill(NEW_PASSWORD)
        expect_labels(page, "#account-settings", copy["settings_labels"])
        page.locator("#settings-password-submit").click()
        wait_for_count(page, audit["password_held"], 1, "held password-change attempts")
        password_error = page.locator("#settings-password-error")
        _visible_text(password_error, copy["network"])
        expect(page.locator("#settings-password-submit")).to_be_enabled()
        state["hold_password"] = False

        page.locator("#settings-current-password").fill("wrong-password")
        page.locator("#settings-new-password").fill(NEW_PASSWORD)
        page.locator("#settings-password-submit").click()
        _visible_text(password_error, copy["wrong_password"])
        page.locator("#settings-current-password").fill(OLD_PASSWORD)
        page.locator("#settings-new-password").fill(EMAIL)
        page.locator("#settings-password-submit").click()
        _visible_text(password_error, copy["weak_password"])
        page.locator("#settings-current-password").fill(OLD_PASSWORD)
        page.locator("#settings-new-password").fill(NEW_PASSWORD)
        page.locator("#settings-password-submit").click()
        wait_for_count(page, audit["password"], 3, "password-change attempts")
        expect(page.locator("#account-settings")).to_be_hidden()

        _open_menu_item(page, "#account-exit")
        wait_for_count(page, audit["logout"], 1, "sign-out requests")
        assert not state["session_active"], "Signing out must invalidate the presented bearer token."
        expect(page.locator("#landing")).to_be_visible()
        page.locator("#landing-sign-in").click()
        _sign_in(page, OLD_PASSWORD)
        _visible_text(page.locator("#account-error"), copy["credentials"])
        _sign_in(page, NEW_PASSWORD)
        expect(page.locator("#byok-form")).to_be_visible()
        page.locator("#byok-skip").click()
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#account-badge")).to_be_visible()

        # A real subsequent page load learns the persisted notice setting from
        # the signed-in account reply, rather than retaining an in-page value.
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#byok-form")).to_be_visible()
        page.locator("#byok-skip").click()
        expect(page.locator("#gate")).to_be_hidden()

        _open_menu_item(page, "#account-manage")
        expect(page.locator("#settings-notify")).to_be_checked()
        state["hold_delete"] = True
        page.locator("#settings-delete-password").fill(NEW_PASSWORD)
        page.locator("#settings-delete-submit").click()
        wait_for_count(page, audit["dialogs"], 1, "delete confirmations")
        wait_for_count(page, audit["delete_held"], 1, "held account-deletion attempts")
        delete_error = page.locator("#settings-delete-error")
        _visible_text(delete_error, copy["delete_unknown"])
        expect(page.locator("#settings-delete-submit")).to_be_enabled()
        state["hold_delete"] = False

        page.locator("#settings-delete-password").fill("wrong-password")
        page.locator("#settings-delete-submit").click()
        wait_for_count(page, audit["dialogs"], 2, "delete confirmations")
        assert audit["dialogs"][-1] == {"type": "confirm", "message": copy["delete_confirm"]}
        _visible_text(delete_error, copy["wrong_password"])
        page.locator("#settings-delete-password").fill(NEW_PASSWORD)
        page.locator("#settings-delete-submit").click()
        wait_for_count(page, audit["dialogs"], 3, "delete confirmations")
        assert audit["dialogs"][-1] == {"type": "confirm", "message": copy["delete_confirm"]}
        wait_for_count(page, audit["delete"], 2, "account-deletion attempts")
        expect(page.locator("#landing")).to_be_visible()
        expect(page.locator("#account-badge")).to_be_hidden()

        page.locator("#landing-sign-in").click()
        _sign_in(page, NEW_PASSWORD)
        _visible_text(page.locator("#account-error"), copy["credentials"])

        assert audit["save"] == [{
            "llm_provider": "qwen",
            "llm_api_key": LLM_KEY,
            "llm_model": MODEL,
            "tavily_api_key": SEARCH_KEY,
        }], audit["save"]
        assert audit["model"] == [{"llm_model": NEW_MODEL}], audit["model"]
        assert audit["typed_check"] == [audit["save"][0], audit["save"][0]], audit["typed_check"]
        assert audit["check"] == [None, None], audit["check"]
        assert audit["remove"] == [1], audit["remove"]
        assert audit["notify"] == [
            {"enabled": True}, {"enabled": False}, {"enabled": True},
        ], audit["notify"]
        assert audit["password"] == [
            {"current_password": "wrong-password", "new_password": NEW_PASSWORD},
            {"current_password": OLD_PASSWORD, "new_password": EMAIL},
            {"current_password": OLD_PASSWORD, "new_password": NEW_PASSWORD},
        ], audit["password"]
        assert audit["password_held"] == [
            {"current_password": OLD_PASSWORD, "new_password": NEW_PASSWORD},
        ], audit["password_held"]
        assert audit["delete_held"] == [{"password": NEW_PASSWORD}], audit["delete_held"]
        assert audit["delete"] == [
            {"password": "wrong-password"},
            {"password": NEW_PASSWORD},
        ], audit["delete"]
        assert audit["dialogs"] == [
            {"type": "confirm", "message": copy["delete_confirm"]},
            {"type": "confirm", "message": copy["delete_confirm"]},
            {"type": "confirm", "message": copy["delete_confirm"]},
        ], audit["dialogs"]
        assert audit["login"] == [
            {"email": EMAIL, "password": OLD_PASSWORD},
            {"email": EMAIL, "password": OLD_PASSWORD},
            {"email": EMAIL, "password": NEW_PASSWORD},
            {"email": EMAIL, "password": NEW_PASSWORD},
        ], audit["login"]
        assert audit["logout"] == [1], audit["logout"]
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, "phone": phone, "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


def _tab_to(page: Page, selector: str) -> None:
    """Reach the correction controls by keyboard, without scripted focus."""
    for _ in range(45):
        page.keyboard.press("Tab")
        if page.locator(selector).evaluate("element => element === document.activeElement"):
            return
    raise AssertionError(f"Keyboard could not reach {selector}")


def _correction_journey(browser, base: str, locale: str) -> dict:
    """The shipped form corrects and reconciles an unverified address at 390px."""
    chinese = locale == "zh-CN"
    copy = COPY[locale]
    audit = _audit()
    state = {"saved": True, "model": MODEL, "notify": False, "password": OLD_PASSWORD,
             "deleted": False, "session_active": False, "verified": False, "email": EMAIL}
    context = browser.new_context(locale=locale, viewport=PHONE)
    _routes(context, base, audit, state)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        page.goto(f"{base}/#sign-in", wait_until="domcontentloaded")
        _sign_in(page, OLD_PASSWORD)
        expect(page.locator("#gate")).to_be_hidden()
        page.locator("#topic").fill("A topic kept while correcting an address")
        _tab_to(page, "#mobile-menu")
        page.keyboard.press("Enter")
        link = page.locator("#verify-correct")
        expect(link).to_have_text("邮箱写错了？修改" if chinese else "Wrong address? Change it")
        _tab_to(page, "#verify-correct")
        page.keyboard.press("Enter")
        expect(page.locator("#settings-email")).to_be_focused()
        _email_evidence(page, f"email-correction-{locale}-390")
        page.keyboard.press("ControlOrMeta+A")
        page.keyboard.type("correct@example.test")
        page.keyboard.press("Tab")
        expect(page.locator("#settings-email-password")).to_be_focused()
        page.keyboard.type("wrong-password")
        page.keyboard.press("Enter")
        error = page.locator("#settings-email-error")
        _visible_text(error, copy["wrong_password"])
        expect(page.locator("#settings-email-password")).to_have_value("")
        expect(page.locator("#account-settings-email")).to_contain_text(EMAIL)
        # Too soon after the last message: nothing was changed, and for how long to wait (#1385).
        resend = page.locator("#settings-email-resend")
        state["correction_fault"] = "cooldown"
        for retry_after, wait in (("58", "请在 58 秒后再试。" if chinese else "Try again in 58 seconds."),
                                  (None, "请一分钟后再试。" if chinese else "Try again in a minute.")):
            state["retry_after"] = retry_after
            _tab_to(page, "#settings-email-password")
            page.keyboard.type(OLD_PASSWORD)
            page.keyboard.press("Enter")
            _visible_text(error, wait)
            expect(error).to_contain_text("邮箱没有更正" if chinese else "Your address was not changed")
            expect(page.locator("#settings-email")).to_have_value("correct@example.test")
            expect(page.locator("#settings-email-password")).to_have_value("")
            expect(page.locator("#account-settings-email")).to_contain_text(EMAIL)
            expect(resend).to_be_hidden()
            assert page.locator("#account-settings").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        state["correction_fault"] = None
        # The address it already has: the button the message names is there, for the keyboard too.
        _tab_to(page, "#settings-email")
        page.keyboard.press("ControlOrMeta+A")
        page.keyboard.type(EMAIL)
        page.keyboard.press("Tab")
        page.keyboard.type(OLD_PASSWORD)
        page.keyboard.press("Enter")
        _visible_text(error, "这已经是当前邮箱" if chinese else "This is already your address")
        expect(resend).to_be_visible()
        _tab_to(page, "#settings-email-resend")
        page.keyboard.press("Enter")
        wait_for_count(page, audit["resend"], 1, "verification resends for the same address")
        _visible_text(page.locator("#settings-email-status"), "已发送" if chinese else "Sent.")
        expect(error).to_be_hidden()
        # Correct credentials, entirely from the keyboard.
        _tab_to(page, "#settings-email")
        page.keyboard.press("ControlOrMeta+A")
        page.keyboard.type("correct@example.test")
        page.keyboard.press("Tab")
        page.keyboard.type(OLD_PASSWORD)
        page.keyboard.press("Enter")
        _visible_text(page.locator("#settings-email-status"),
                      "邮箱已更正" if chinese else "Address corrected")
        expect(page.locator("#account-settings-email")).to_contain_text("correct@example.test")
        expect(page.locator("#settings-email-submit")).to_be_enabled()
        # No horizontal overflow from either translation's inputs/actions.
        assert page.locator("#account-settings").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.keyboard.press("Escape")
        expect(page.locator("#mobile-menu")).to_have_attribute("aria-expanded", "false")
        expect(page.locator("#gate")).to_be_visible()
        _tab_to(page, "#settings-close")
        page.keyboard.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#topic")).to_have_value("A topic kept while correcting an address")
        with page.expect_response(f"{base}/api/auth/me"):
            _open_menu_item(page, "#account-manage")
        account_reads = len(audit["me"])
        state["correction_fault"] = "mail"
        page.locator("#settings-email").fill("mail-failed@example.test")
        page.locator("#settings-email-password").fill(OLD_PASSWORD)
        page.locator("#settings-email-submit").click()
        _visible_text(page.locator("#settings-email-status"), "验证链接未能发出" if chinese else "verification link could not be sent")
        expect(page.locator("#account-settings-email")).to_contain_text("mail-failed@example.test")
        assert len(audit["me"]) == account_reads, "A 202 mail failure already gives the committed account state"
        resend.click()
        wait_for_count(page, audit["resend"], 2, "verification resends after correction")
        _tab_to(page, "#settings-close")
        page.keyboard.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        assert audit["resend"] == [EMAIL, "mail-failed@example.test"], audit
        assert [body["new_email"] for body in audit["correction"]] == [
            *["correct@example.test"] * 3, EMAIL, "correct@example.test", "mail-failed@example.test"], audit
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - capture the real browser before closing it
        capture_failure(page, {"locale": locale, "state": state, **audit})
        raise
    finally:
        context.close()
    return audit


def _email_change_journey(browser, base: str, locale: str) -> dict:
    """Verified change, resend/cancel, and explicit anonymous confirmation at 390px."""
    copy = COPY[locale]
    audit = _audit()
    state = {"saved": True, "model": MODEL, "notify": False, "password": OLD_PASSWORD,
             "deleted": False, "session_active": False, "pending": None}
    context = browser.new_context(locale=locale, viewport=PHONE)
    _routes(context, base, audit, state)
    changes, confirmations = [], []
    def view():
        return {"email": EMAIL, "admin": True, "verified": True, "notify_done": False,
                "trial_runs_left": 0, "keys_saved": True, "pending_email": state["pending"],
                "pending_email_expires_at": 1900086400 if state["pending"] else None}
    def change_route(route: Route):
        path, method = urlsplit(route.request.url).path, route.request.method
        if path == "/api/auth/me":
            _json(route, view())
        elif path == "/api/auth/email-change/confirm":
            if method == "GET":
                _json(route, {"email": "new@example.test"})
            else:
                confirmations.append(_body(route.request, audit))
                _json(route, {"email": "new@example.test", "notice_sent": True})
        elif path == "/api/auth/email-change":
            if method == "DELETE":
                changes.append("cancel")
                state["pending"] = None
                route.fulfill(status=204)
            else:
                body = _body(route.request, audit)
                changes.append(body)
                if body["current_password"] != OLD_PASSWORD:
                    _refusal(route)
                elif body["new_email"] == "reserved@example.test" and not body["invite"]:
                    _json(route, {"detail": "Reserved"}, status=403, code="invite_required")
                else:
                    state["pending"] = body["new_email"]
                    _json(route, {**view(), "verification_sent": True, "notice_sent": True}, status=202)
        elif path == "/api/auth/email-change/resend":
            changes.append("resend")
            _json(route, {**view(), "verification_sent": False, "notice_sent": None}, status=202)
        else:
            route.fallback()
    context.route("**/api/**", change_route)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        page.goto(f"{base}/#sign-in", wait_until="domcontentloaded")
        _sign_in(page, OLD_PASSWORD)
        expect(page.locator("#gate")).to_be_hidden()
        page.locator("#topic").fill("Keep this topic during email change")
        _open_menu_item(page, "#account-manage")
        expect(page.locator("#settings-change-row")).to_be_visible()
        expect(page.locator("#settings-change-admin")).to_be_visible()
        expect(page.locator("#settings-email-row")).to_be_hidden()
        page.locator("#settings-change-email").fill("reserved@example.test")
        page.locator("#settings-change-password").fill(OLD_PASSWORD)
        page.locator("#settings-change-submit").click()
        expect(page.locator("#settings-change-invite-row")).to_be_visible()
        expect(page.locator("#settings-change-password")).to_have_value("")
        expect_labels(page, "#settings-change-form", {
            "settings-change-email": "新邮箱地址" if locale == "zh-CN" else "New email address",
            "settings-change-password": "当前密码" if locale == "zh-CN" else "Current password",
            "settings-change-invite": "邀请码" if locale == "zh-CN" else "Invite code",
        })
        page.locator("#settings-change-email").fill("new@example.test")
        _tab_to(page, "#settings-change-password")
        page.keyboard.type(OLD_PASSWORD)
        page.keyboard.press("Enter")
        expect(page.locator("#settings-change-pending-text")).to_contain_text("new@example.test")
        expect(page.locator("#account-settings-email")).to_contain_text(EMAIL)
        page.locator("#settings-change-title").scroll_into_view_if_needed()
        _email_evidence(page, f"email-change-{locale}-390")
        assert page.locator("#account-settings").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        _tab_to(page, "#settings-change-resend")
        page.keyboard.press("Enter")
        _visible_text(page.locator("#settings-change-status"), "未能发出" if locale == "zh-CN" else "could not be sent")
        _tab_to(page, "#settings-change-cancel")
        page.keyboard.press("Enter")
        expect(page.locator("#settings-change-pending")).to_be_hidden()
        expect(page.locator("#topic")).to_have_value("Keep this topic during email change")
        assert changes[0]["invite"] is None
        assert changes[-2:] == ["resend", "cancel"]
        # An unsigned browser previews the token. A scanner-like page load
        # must never emit the mutating POST, including after the preview reply.
        anonymous = browser.new_context(locale=locale, viewport=PHONE)
        _routes(anonymous, base, audit, state)
        anonymous.route("**/api/**", change_route)
        try:
            confirm = anonymous.new_page()
            confirm.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
            api_seen: list[str] = []

            def record_api(request) -> None:
                path = urlsplit(request.url).path
                if path.startswith("/api/") or path == "/health":
                    api_seen.append(f"{request.method} {path}")

            confirm.on("request", record_api)
            confirm.goto(f"{base}/email-change?token=fixture-proof", wait_until="domcontentloaded")
            expect(confirm.locator("#email-change-confirm-submit")).to_be_enabled()
            expect(confirm.locator("#email-change-confirm-address")).to_contain_text("new@example.test")
            expect(confirm.locator("#email-change-confirm")).to_contain_text("所有设备" if locale == "zh-CN" else "every device")
            assert confirmations == [], confirmations
            _assert_token_not_kept(confirm, "fixture-proof")
            _email_evidence(confirm, f"email-change-confirm-{locale}-390")

            # Reloading drops into the reopen-link page without sending any request.
            api_seen.clear()
            confirm.reload(wait_until="domcontentloaded")
            confirm.wait_for_load_state("networkidle")
            _expect_link_missing(confirm, copy)
            expect(confirm).to_have_url(f"{base}/email-change")
            assert api_seen == [], api_seen
            assert confirmations == [], confirmations

            confirm.goto(f"{base}/email-change", wait_until="domcontentloaded")
            confirm.wait_for_load_state("networkidle")
            _expect_link_missing(confirm, copy)
            assert api_seen == [], api_seen

            # Opening the email link again still previews and confirms normally.
            confirm.goto(f"{base}/email-change?token=fixture-proof", wait_until="domcontentloaded")
            expect(confirm.locator("#email-change-confirm-submit")).to_be_enabled()
            expect(confirm.locator("#email-link-missing")).to_be_hidden()
            expect(confirm.locator("#email-change-confirm-address")).to_contain_text("new@example.test")
            _assert_token_not_kept(confirm, "fixture-proof")
            _tab_to(confirm, "#email-change-confirm-submit")
            confirm.keyboard.press("Enter")
            expect(confirm.locator("#email-change-confirm-status")).to_be_visible()
            expect(confirm.locator("#email-change-confirm-submit")).to_be_hidden()
            assert confirmations == [{"token": "fixture-proof"}]
        finally:
            anonymous.close()
        signed_api: list[str] = []

        def record_signed_api(request) -> None:
            path = urlsplit(request.url).path
            if urlsplit(page.url).path == "/email-change" and (path.startswith("/api/") or path == "/health"):
                signed_api.append(f"{request.method} {path}")

        page.on("request", record_signed_api)
        page.goto(f"{base}/email-change", wait_until="domcontentloaded")
        page.wait_for_load_state("networkidle")
        _expect_link_missing(page, copy)
        assert signed_api == [], signed_api
        page.locator("#email-link-missing-home").click()
        expect(page).to_have_url(f"{base}/")
        expect(page.locator("#account-badge")).to_be_visible()
        expect(page.locator("#account-email")).to_have_text(EMAIL)
        page.wait_for_load_state("networkidle")
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - retain visible evidence for a broken account journey
        capture_failure(page, {"locale": locale, "changes": changes, **audit})
        raise
    finally:
        context.close()
    return audit


# What the page of an email-change link says once there is a result: the
# heading and a part of the text, in English and in Chinese.
EMAIL_CHANGE_RESULTS = {
    "done": {"en-US": ("Email changed", "All previous sessions and email links"),
             "zh-CN": ("邮箱已更换", "所有旧会话和邮件链接均已失效")},
    "done_mail": {"en-US": ("Email changed", "the notice to the old address could not be sent"),
                  "zh-CN": ("邮箱已更换", "发给旧邮箱的通知未能送达")},
    "invalid": {"en-US": ("This link can't be used", "This link is invalid or no longer active."),
                "zh-CN": ("这个链接不能使用", "链接无效或已失效。")},
    "expired": {"en-US": ("This link can't be used", "This link has expired."),
                "zh-CN": ("这个链接不能使用", "链接已过期。")},
    "unknown": {"en-US": ("The result is not known", "The change may have completed."),
                "zh-CN": ("暂时不知道结果", "更换可能已经完成。")},
}


def _email_change_result(browser, base: str, locale: str, viewport: dict, outcome: str, *, signed_in: bool = False) -> dict:
    """The result replaces the question, and its one button leads to the sign-in card."""
    audit = _audit()
    state = {"saved": True, "model": MODEL, "notify": False, "password": OLD_PASSWORD,
             "deleted": False, "session_active": False}
    context = browser.new_context(locale=locale, viewport=viewport)
    _routes(context, base, audit, state)
    confirmations = []

    def confirm_route(route: Route) -> None:
        if route.request.method == "GET":
            # A dropped change is refused when the page opens; the others at the button.
            if outcome == "invalid":
                _json(route, {"detail": "Invalid"}, status=400, code="email_change_invalid")
            else:
                _json(route, {"email": "new@example.test"})
            return
        confirmations.append(_body(route.request, audit))
        if outcome == "expired":
            _json(route, {"detail": "Expired"}, status=400, code="email_change_expired")
        elif outcome == "unknown":
            route.abort()
        else:
            _json(route, {"email": "new@example.test", "notice_sent": outcome == "done"})

    context.route("**/api/auth/email-change/confirm*", confirm_route)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    title = page.locator("#email-change-confirm-title")
    submit = page.locator("#email-change-confirm-submit")
    card = page.locator("#email-change-confirm")
    try:
        if signed_in:
            page.goto(f"{base}/#sign-in", wait_until="domcontentloaded")
            _sign_in(page, OLD_PASSWORD)
            expect(page.locator("#gate")).to_be_hidden()
        page.goto(f"{base}/email-change?token=fixture-proof", wait_until="domcontentloaded")
        if outcome != "invalid":
            expect(submit).to_be_enabled()
            expect(page.locator("#email-change-confirm-sign-in")).to_be_hidden()
            submit.click()

        def expect_result(language: str) -> None:
            heading, text = EMAIL_CHANGE_RESULTS[outcome][language]
            expect(title).to_have_text(heading)
            expect(card).to_contain_text(text)
            expect(page.locator("#email-change-confirm-sign-in")).to_have_text("登录" if language == "zh-CN" else "Sign in")

        expect_result(locale)
        expect(title).to_be_focused()
        for gone in ("address", "sessions", "submit", "home"):
            expect(page.locator(f"#email-change-confirm-{gone}")).to_be_hidden()
        expect(card.locator("a:visible, button:visible")).to_have_count(1)
        assert card.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        _email_evidence(page, f"email-change-{outcome}-{locale}-{viewport['width']}")
        # The first stop of the keyboard after the heading is the one button left.
        page.keyboard.press("Tab")
        expect(page.locator("#email-change-confirm-sign-in")).to_be_focused()
        # The page offers no language switch, but the result is written for one.
        other = "en-US" if locale == "zh-CN" else "zh-CN"
        for language in (other, locale):
            page.evaluate("async name => (await import('/static/js/i18n.js')).setLanguage(name)",
                          "Simplified Chinese" if language == "zh-CN" else "English")
            expect_result(language)

        page.keyboard.press("Enter")
        if signed_in:
            expect(page.locator("#account-badge")).to_have_js_property("hidden", False)
            expect(page.locator("#account-email")).to_have_text(EMAIL)
            expect(page.locator("#gate")).to_be_hidden()
            assert not audit["logout"], audit["logout"]
        else:
            expect(page.locator("#account-form")).to_be_visible()
            expect(page.locator("#account-title")).to_have_text("登录" if locale == "zh-CN" else "Sign in")
            expect(card).to_be_hidden()
        assert confirmations == ([] if outcome == "invalid" else [{"token": "fixture-proof"}]), confirmations
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - keep what the browser showed
        capture_failure(page, {"locale": locale, "viewport": viewport, "outcome": outcome,
                               "signed_in": signed_in, **audit})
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
            return JSONResponse({"detail": "No API exists in the account-settings fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    @app.get("/email-change")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            audits = [
                _journey(browser, base, "en-US", phone=True),
                _journey(browser, base, "zh-CN", phone=False),
                _correction_journey(browser, base, "en-US"),
                _correction_journey(browser, base, "zh-CN"),
                _email_change_journey(browser, base, "en-US"),
                _email_change_journey(browser, base, "zh-CN"),
            ] + [
                _email_change_result(browser, base, locale, viewport, outcome)
                for locale in ("en-US", "zh-CN")
                for viewport in (PHONE, RESULT_WIDE)
                for outcome in EMAIL_CHANGE_RESULTS
            ] + [
                _email_change_result(browser, base, locale, PHONE, "done", signed_in=True)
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
        "saved_key_sets": sum(len(audit["save"]) for audit in audits),
        "account_downloads": sum(len(audit["export"]) for audit in audits),
        "password_attempts": sum(len(audit["password"]) for audit in audits),
        "deletion_attempts": sum(len(audit["delete"]) for audit in audits),
        "email_correction_attempts": sum(len(audit["correction"]) for audit in audits),
        "api_requests_reaching_server": len(reached_server),
        "paid_provider_requests": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
