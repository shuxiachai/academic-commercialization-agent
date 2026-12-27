"""Sign in, registration refusals and password recovery in real Chromium.

The account forms have offline DOM contracts, but this journey uses the real
static client and its fetch layer: it switches between sign-in and sign-up,
submits with Enter, checks the four server-coded refusals and their focus,
requests a reset link, and opens a reset-link address. It also visits the
access-code alternative and checks the phone-width sign-in card.

All API replies are fulfilled in the browser. The loopback server exposes only
the shipped static files, so no account is created, no mail is sent and no
provider can be called. English and Chinese each walk the complete journey;
unexpected requests fail the audit.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.field_labels import expect_labels
from e2e.landing_reads import answer_landing_read
from e2e.smoke_report import capture_failure


EMAIL = "reader@example.test"
PASSWORD = "correct-password"
RESET_TOKEN = "fixture-reset-token"
PHONE = {"width": 390, "height": 844}
LANGUAGE = {"en-US": "English", "zh-CN": "Simplified Chinese"}
WIDE = {"width": 1280, "height": 900}

ACCOUNTS = {
    "enabled": True,
    "signup_open": True,
    "signup": "open",
    "access_codes": True,
    "key_check": False,
    "contact": None,
    "plan_preview": False,
    "daily_quota": False,
    "password_reset": True,
    # The server sets both from one switch (mail configured), so they agree here too.
    "notices": True,
    "admin_funded": False,
    "trial_runs": 0,
}

COPY = {
    "en-US": {
        "sign_in": "Sign in",
        "create_title": "Create an account",
        "create": "Create account",
        "credentials": "That email and password were not accepted.",
        "taken": "An account with this email already exists. Sign in instead.",
        "weak": "Use a password of at least 10 characters that is not your email.",
        "invite": "This address needs the invite code to register.",
        "forgot": "Forgot your password?",
        "sent": f"If an account has {EMAIL}, a message is on its way. Check the inbox, and the spam folder.",
        "to_code": "Use an access code instead",
        "code_title": "Access code required",
        "to_account": "Sign in with an account instead",
        "reset_title": "Choose a new password",
        "reset_done": "Password set. Sign in with the new one.",
        "reset_load_failed_title": "Could not open the password-reset page",
        "reset_load_failed_text": "The server could not answer just now. Try again in a moment to open your reset link.",
        "link_missing_title": "Open the link in your email again",
        "link_missing_text": "This page needs the link from the email. Opening it again is safe if you have not finished yet.",
        "link_missing_home": "Go to the start page",
        "retry": "Try again",
        "email_label": "Email",
        "password_label": "Password",
        "choose_password_label": "Password (at least 10 characters)",
        "new_password_label": "New password (at least 10 characters)",
        "invite_label": "Invite code",
        "code_label": "Access code",
    },
    "zh-CN": {
        "sign_in": "登录",
        "create_title": "创建账号",
        "create": "创建账号",
        "credentials": "邮箱或密码不正确。",
        "taken": "该邮箱已注册，请直接登录。",
        "weak": "密码至少 10 个字符，且不能与邮箱相同。",
        "invite": "注册该邮箱需要邀请码。",
        "forgot": "忘记密码？",
        "sent": f"如果 {EMAIL} 有账号，邮件已在路上。请查看收件箱和垃圾邮件文件夹。",
        "to_code": "改用访问口令",
        "code_title": "需要访问口令",
        "to_account": "改用账号登录",
        "reset_title": "设置新密码",
        "reset_done": "密码已设置，请用新密码登录。",
        "reset_load_failed_title": "暂时无法打开重置密码页面",
        "reset_load_failed_text": "服务器暂时没有答复。请稍后重试以打开你的重置链接。",
        "link_missing_title": "请从邮件里重新打开链接",
        "link_missing_text": "这个页面需要邮件里的链接。如果还没有完成操作，可以放心再打开一次。",
        "link_missing_home": "返回首页",
        "retry": "重试",
        "email_label": "邮箱",
        "password_label": "密码",
        "choose_password_label": "密码（至少 10 个字符）",
        "new_password_label": "新密码（至少 10 个字符）",
        "invite_label": "邀请码",
        "code_label": "访问口令",
    },
}


def _json(route: Route, value, *, status: int = 200, code: str | None = None) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(value),
        headers={"X-Error-Code": code} if code else {},
    )


def _session() -> dict:
    return {
        "token": "fixture-session-token",
        "email": EMAIL,
        "admin": False,
        "verified": True,
        "trial_runs_left": 0,
        "keys_saved": True,
    }


def _routes(context, base: str, audit: dict[str, list], *, fail_auth_config: int = 0) -> None:
    netloc = urlsplit(base).netloc
    remaining_config_failures = fail_auth_config

    def intercept(route: Route) -> None:
        nonlocal remaining_config_failures
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.netloc != netloc:
            audit["unexpected"].append(f"External request: {request.method} {request.url}")
            route.abort()
        elif request.method == "GET" and path == "/api/access/check":
            _json(route, {"detail": "Sign in, or provide a valid access code.", "accounts": ACCOUNTS},
                  status=401)
        elif request.method == "GET" and path == "/api/auth/config":
            if remaining_config_failures > 0:
                remaining_config_failures -= 1
                _json(route, {"detail": "Temporarily unavailable."}, status=503)
            else:
                _json(route, ACCOUNTS)
        elif request.method == "GET" and path == "/api/runs":
            _json(route, {"runs": [], "total": 0, "active_runs": [], "at_capacity": False})
        elif request.method == "GET" and path == "/health":
            _json(route, {"active_runs": 0, "active_paid_operations": 0,
                          "max_concurrent": 5, "retention_days": 30})
        elif request.method == "POST" and path == "/api/auth/login":
            body = _body(request)
            audit["login"].append(body)
            if body == {"email": EMAIL, "password": PASSWORD}:
                _json(route, _session())
            else:
                _json(route, {"detail": "That email and password were not accepted."},
                      status=401, code="invalid_credentials")
        elif request.method == "POST" and path == "/api/auth/register":
            body = _body(request)
            audit["register"].append(body)
            refusal = {
                "taken@example.test": (409, "email_taken", "An account with this email already exists."),
                "weak@example.test": (422, "weak_password", "Use a password of at least 10 characters."),
                "invite@example.test": (403, "invite_required",
                                         "Registration needs the invite code for this deployment."),
            }.get(body.get("email"))
            if refusal is None:
                audit["unexpected"].append(f"Unexpected registration body: {body}")
                route.abort()
            else:
                status, code, detail = refusal
                _json(route, {"detail": detail}, status=status, code=code)
        elif request.method == "POST" and path == "/api/auth/password/forgot":
            body = _body(request)
            audit["forgot"].append(body)
            # As api/main.py answers: 202 with no body, whether or not the address has an account.
            route.fulfill(status=202, body="")
        elif request.method == "POST" and path == "/api/auth/password/reset":
            body = _body(request)
            audit["reset"].append(body)
            _json(route, {"email": EMAIL})
        elif request.method == "GET" and answer_landing_read(route):
            pass
        elif request.method in {"GET", "HEAD", "OPTIONS"} and (
            path in {"/", "/reset"} or path.startswith("/static/")
        ):
            route.continue_()
        else:
            audit["unexpected"].append(f"{request.method} {path}")
            route.abort()

    context.route("**/*", intercept)


def _expect_mode(page: Page, copy: dict, *, creating: bool) -> None:
    expect(page.locator("#account-form")).to_be_visible()
    expect(page.locator("#account-title")).to_have_text(copy["create_title"] if creating else copy["sign_in"])
    expect(page.locator("#account-submit")).to_have_text(copy["create"] if creating else copy["sign_in"])
    expect(page.locator("#account-password")).to_have_attribute(
        "autocomplete", "new-password" if creating else "current-password"
    )


def _expect_refusal(page: Page, text: str) -> None:
    # to_have_text alone would pass on a hidden element; the reason must be shown.
    error = page.locator("#account-error")
    expect(error).to_be_visible()
    expect(error).to_have_text(text)


def _body(request) -> dict:
    try:
        body = request.post_data_json
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {"unreadable_body": request.post_data}


def _expect_password_selected(page: Page) -> None:
    password = page.locator("#account-password")
    expect(password).to_be_focused()
    selected = password.evaluate("field => [field.selectionStart, field.selectionEnd, field.value.length]")
    assert selected == [0, selected[2], selected[2]], f"The password was not selected: {selected}"


def _submit_registration(page: Page, email: str, copy: dict, message: str) -> None:
    page.locator("#account-email-input").fill(email)
    page.locator("#account-password").fill("long-enough-password")
    page.locator("#account-submit").click()
    _expect_refusal(page, copy[message])


def _account_journey(browser, base: str, locale: str, *, phone: bool) -> dict:
    copy = COPY[locale]
    audit = {"login": [], "register": [], "forgot": [], "reset": [], "unexpected": [], "page_errors": []}
    context = browser.new_context(locale=locale, viewport=PHONE if phone else WIDE)
    _routes(context, base, audit)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        response = page.goto(f"{base}/#sign-in", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The account fixture page did not load."
        _expect_mode(page, copy, creating=False)

        if phone:
            width = page.evaluate(
                "() => [document.documentElement.scrollWidth, "
                "document.documentElement.clientWidth, document.body.scrollWidth]"
            )
            assert width[0] <= width[1] and width[2] <= width[1], f"The sign-in card scrolls sideways: {width}"

        email = page.locator("#account-email-input")
        password = page.locator("#account-password")
        email.fill(EMAIL)
        password.fill("wrong-password")
        # The names stay when the fields have text, and follow the language.
        expect_labels(page, "#account-form", {
            "account-email-input": copy["email_label"], "account-password": copy["password_label"],
        })
        password.press("Enter")
        _expect_refusal(page, copy["credentials"])
        _expect_password_selected(page)

        page.locator("#account-toggle").click()
        _expect_mode(page, copy, creating=True)
        expect(page.locator("#account-error")).to_be_hidden()
        for language in ("zh-CN" if locale == "en-US" else "en-US", locale):
            page.locator("#landing-lang").select_option(LANGUAGE[language])
            expect_labels(page, "#account-form", {
                "account-email-input": COPY[language]["email_label"],
                "account-password": COPY[language]["choose_password_label"],
            })
        _submit_registration(page, "taken@example.test", copy, "taken")
        _submit_registration(page, "weak@example.test", copy, "weak")
        _submit_registration(page, "invite@example.test", copy, "invite")
        expect(page.locator("#account-invite")).to_be_visible()
        expect(page.locator("#account-invite")).to_be_focused()
        expect_labels(page, "#account-form", {
            "account-email-input": copy["email_label"], "account-password": copy["choose_password_label"],
            "account-invite": copy["invite_label"],
        })

        page.locator("#account-toggle").click()
        _expect_mode(page, copy, creating=False)
        email.fill(EMAIL)
        expect(page.locator("#account-forgot")).to_have_text(copy["forgot"])
        page.locator("#account-forgot").click()
        expect(page.locator("#forgot-email")).to_have_value(EMAIL)
        expect_labels(page, "#forgot-form", {"forgot-email": copy["email_label"]})
        page.locator("#forgot-submit").click()
        expect(page.locator("#forgot-sent")).to_be_visible()
        expect(page.locator("#forgot-sent")).to_have_text(copy["sent"])
        page.locator("#forgot-back").click()
        _expect_mode(page, copy, creating=False)

        expect(page.locator("#account-to-code")).to_have_text(copy["to_code"])
        page.locator("#account-to-code").click()
        expect(page.locator("#gate-form")).to_be_visible()
        expect(page.locator("#gate-form .gate__title")).to_have_text(copy["code_title"])
        expect_labels(page, "#gate-form", {"gate-input": copy["code_label"]})
        expect(page.locator("#gate-to-account")).to_have_text(copy["to_account"])
        page.locator("#gate-to-account").click()
        _expect_mode(page, copy, creating=False)
        page.locator("#account-to-code").click()
        expect(page.locator("#gate-back")).to_be_visible()
        page.locator("#gate-back").click()
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#landing")).to_be_visible()
        page.locator("#landing-sign-in").click()
        _expect_mode(page, copy, creating=False)

        email.fill(EMAIL)
        password.fill(PASSWORD)
        password.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#account-badge")).to_be_visible()
        expect(page.locator("#account-email")).to_have_text(EMAIL)
        expect(page.locator("html")).to_have_attribute("data-boot", "ready")
        # Let the signed-in page send its follow-up reads before the audit is read.
        page.wait_for_load_state("networkidle")

        assert audit["login"] == [
            {"email": EMAIL, "password": "wrong-password"},
            {"email": EMAIL, "password": PASSWORD},
        ], audit["login"]
        assert audit["forgot"] == [{"email": EMAIL}], audit["forgot"]
        assert [body["email"] for body in audit["register"]] == [
            "taken@example.test", "weak@example.test", "invite@example.test"
        ], audit["register"]
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, **audit})
        raise
    finally:
        context.close()
    return audit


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
    expect(page.locator("#reset-form")).to_be_hidden()
    expect(page.locator("#email-change-confirm")).to_be_hidden()
    expect(page.locator("#account-form")).to_be_hidden()
    expect(page.locator("#gate-form")).to_be_hidden()


def _reset_journey(browser, base: str, locale: str) -> dict:
    copy = COPY[locale]
    audit = {"login": [], "register": [], "forgot": [], "reset": [], "unexpected": [], "page_errors": []}
    context = browser.new_context(locale=locale, viewport=WIDE)
    _routes(context, base, audit)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    api_seen: list[str] = []

    def record_api(request) -> None:
        path = urlsplit(request.url).path
        if path.startswith("/api/") or path == "/health":
            api_seen.append(f"{request.method} {path}")

    page.on("request", record_api)
    try:
        response = page.goto(f"{base}/reset?token={RESET_TOKEN}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The reset-link page did not load."
        expect(page.locator("#reset-form")).to_be_visible()
        expect(page.locator("#reset-form .gate__title")).to_have_text(copy["reset_title"])
        expect(page.locator("#reset-password")).to_be_focused()
        expect(page).to_have_url(f"{base}/reset")
        _assert_token_not_kept(page, RESET_TOKEN)

        # Reloading drops into the reopen-link page without sending any request.
        api_seen.clear()
        page.reload(wait_until="domcontentloaded")
        page.wait_for_load_state("networkidle")
        _expect_link_missing(page, copy)
        expect(page).to_have_url(f"{base}/reset")
        assert api_seen == [], api_seen
        assert audit["reset"] == [], audit["reset"]

        page.goto(f"{base}/reset", wait_until="domcontentloaded")
        page.wait_for_load_state("networkidle")
        _expect_link_missing(page, copy)
        assert api_seen == [], api_seen

        # Opening the link again works, and Back to sign in returns to /.
        response = page.goto(f"{base}/reset?token={RESET_TOKEN}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The reset-link page did not load."
        expect(page.locator("#reset-form")).to_be_visible()
        expect(page).to_have_url(f"{base}/reset")
        _assert_token_not_kept(page, RESET_TOKEN)
        page.locator("#reset-back").click()
        _expect_mode(page, copy, creating=False)
        expect(page).to_have_url(f"{base}/")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#landing")).to_be_visible()
        expect(page.locator("#email-link-missing")).to_be_hidden()

        # Opening the link once more and setting the password also returns to /.
        response = page.goto(f"{base}/reset?token={RESET_TOKEN}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The reset-link page did not load."
        expect(page.locator("#reset-form")).to_be_visible()
        new_password = page.locator("#reset-password")
        expect(new_password).to_be_focused()
        new_password.fill("replacement-password")
        expect_labels(page, "#reset-form", {"reset-password": copy["new_password_label"]})
        page.locator("#reset-submit").click()
        expect(page.locator("#toasts")).to_contain_text(copy["reset_done"])
        _expect_mode(page, copy, creating=False)
        expect(page).to_have_url(f"{base}/")
        expect(page.locator("#account-email-input")).to_have_value(EMAIL)
        expect(page.locator("#account-password")).to_be_focused()
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#landing")).to_be_visible()
        expect(page.locator("#email-link-missing")).to_be_hidden()
        page.wait_for_load_state("networkidle")
        assert audit["reset"] == [{"token": RESET_TOKEN, "new_password": "replacement-password"}], audit["reset"]
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, **audit})
        raise
    finally:
        context.close()
    return audit


def _reset_retry_journey(browser, base: str, locale: str) -> dict:
    copy = COPY[locale]
    audit = {"login": [], "register": [], "forgot": [], "reset": [], "unexpected": [], "page_errors": []}
    context = browser.new_context(locale=locale, viewport=WIDE)
    _routes(context, base, audit, fail_auth_config=1)
    page = context.new_page()
    page.on("pageerror", lambda error: audit["page_errors"].append(str(error)))
    try:
        response = page.goto(f"{base}/reset?token={RESET_TOKEN}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The reset-link page did not load."
        expect(page.locator("#boot-failure")).to_be_visible()
        expect(page.locator("#boot-failure-title")).to_have_text(copy["reset_load_failed_title"])
        expect(page.locator("#boot-failure-text")).to_have_text(copy["reset_load_failed_text"])
        expect(page.locator("#boot-failure-retry")).to_have_text(copy["retry"])
        expect(page).to_have_url(f"{base}/reset")
        _assert_token_not_kept(page, RESET_TOKEN)
        expect(page.locator("#reset-form")).to_be_hidden()

        page.locator("#boot-failure-retry").click()
        expect(page.locator("#boot-failure")).to_be_hidden()
        expect(page.locator("#reset-form")).to_be_visible()
        expect(page.locator("#reset-form .gate__title")).to_have_text(copy["reset_title"])
        new_password = page.locator("#reset-password")
        expect(new_password).to_be_focused()
        new_password.fill("replacement-password")
        page.locator("#reset-submit").click()
        expect(page.locator("#toasts")).to_contain_text(copy["reset_done"])
        expect(page).to_have_url(f"{base}/")
        page.wait_for_load_state("networkidle")
        assert audit["reset"] == [{"token": RESET_TOKEN, "new_password": "replacement-password"}], audit["reset"]
        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"locale": locale, **audit})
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
            return JSONResponse({"detail": "No API exists in the account fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    @app.get("/reset")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            account_audits = [
                _account_journey(browser, base, "en-US", phone=True),
                _account_journey(browser, base, "zh-CN", phone=False),
            ]
            reset_audits = [
                journey(browser, base, locale)
                for locale in ("en-US", "zh-CN")
                for journey in (_reset_journey, _reset_retry_journey)
            ]
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({
        "status": "passed",
        "browser": "chromium",
        "languages": ["en-US", "zh-CN"],
        "phone_width": PHONE["width"],
        "login_posts": sum(len(audit["login"]) for audit in account_audits),
        "registration_refusals": sum(len(audit["register"]) for audit in account_audits),
        "reset_posts": sum(len(audit["reset"]) for audit in reset_audits),
        "api_requests_reaching_server": len(reached_server),
        "paid_provider_requests": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
