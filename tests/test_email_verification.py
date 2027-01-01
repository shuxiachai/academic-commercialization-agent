"""An account proves its address before it may start paid work.

With mail set up (api/mail.py), a new account is sent a one-time link and is
refused its runs with `email_unverified` until the link has been opened; it
may still sign in, save keys and preview. With no mail, accounts are created
verified, as they were before there was mail, and accounts from before the
column existed are marked verified when the database is first opened.
"""
from __future__ import annotations

import json
import os
import re
from html.parser import HTMLParser
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import account_admin, account_backup, account_keys, accounts, admin, mail, papers, runs
from api.main import app

PASSWORD = "a sufficiently long password"
BYOK = {"llm_provider": "deepseek", "llm_api_key": "k", "llm_model": "deepseek-chat", "tavily_api_key": "t"}
_ROOT = Path(__file__).resolve().parents[1]
_MAIL_SETTINGS = ("MAIL_RESEND_API_KEY", "MAIL_OUTBOX", "MAIL_FROM", "PUBLIC_URL", "MAIL_PER_DAY")


class _LanguageParser(HTMLParser):
    """Collect text runs with the language inherited from their HTML ancestors."""

    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.languages = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        inherited = self.stack[-1][1] if self.stack else None
        language = attributes.get("lang", inherited)
        if tag not in self._VOID_TAGS:
            self.stack.append((tag, language))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if data.strip():
            language = self.stack[-1][1] if self.stack else None
            self.languages.append((data, language))


class _Resend:
    """Stands where api.resend.com would, and remembers what it was sent."""

    def __init__(self, status: int = 200, body: bytes = b'{"id":"mail-1"}', fault: BaseException | None = None):
        self.status, self.body, self.fault = status, body, fault
        self.connections: list[tuple[str, object]] = []
        self.requests: list[tuple[str, str, dict, dict]] = []
        self.closed = 0

    def __call__(self, host, timeout=None):
        self.connections.append((host, timeout))
        return self

    def request(self, method, url, body=None, headers=None):
        if self.fault is not None:
            raise self.fault
        self.requests.append((method, url, json.loads(body.decode("utf-8")), dict(headers or {})))

    def getresponse(self):
        return self

    def read(self, _limit=None):
        return self.body

    def close(self):
        self.closed += 1


class _Case(unittest.TestCase):
    """Accounts on, mail to an outbox directory, unless a test says otherwise."""

    mail_env: dict = {"MAIL_OUTBOX": "<outbox>", "MAIL_FROM": "ACA <noreply@example.com>",
                      "PUBLIC_URL": "https://aca.example.com"}

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.outbox = Path(self._tmp.name) / "outbox"
        env = {"ACCOUNTS_DB": str(Path(self._tmp.name) / "accounts.sqlite3")}
        env.update({k: (str(self.outbox) if v == "<outbox>" else v) for k, v in self.mail_env.items()})
        self._env = patch.dict("os.environ", env)
        self._env.start()
        for name in ("ACCOUNTS_SIGNUP", "ACCOUNTS_ADMIN_EMAILS", "OPERATOR_CONTACT", *_MAIL_SETTINGS):
            if name not in env:
                os.environ.pop(name, None)
        mail.reset()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self._env.stop()
        self._tmp.cleanup()
        mail.reset()

    def _signup(self, email="alice@example.com"):
        response = self.client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    @staticmethod
    def _bearer(token):
        return {"Authorization": f"Bearer {token}"}

    def _messages(self) -> list[dict]:
        if not self.outbox.is_dir():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.outbox.iterdir())]

    def _link_token(self, message: dict) -> str:
        prefix = "https://aca.example.com/verify?token="
        start = message["text"].index(prefix) + len(prefix)
        return message["text"][start:].split()[0]


class SignUpTests(_Case):
    def test_a_new_account_is_unverified_and_is_sent_one_link(self):
        session = self._signup()
        self.assertFalse(session["verified"])
        self.assertEqual(self.client.get("/api/auth/me", headers=self._bearer(session["token"])).json(),
                         {"email": "alice@example.com", "admin": False, "verified": False, "notify_done": False,
                          "trial_runs_left": 0, "keys_saved": False, "pending_email": None, "pending_email_expires_at": None})
        self.assertFalse(self.client.get("/api/access/check", headers=self._bearer(session["token"])).json()["account"]["verified"])
        messages = self._messages()
        self.assertEqual(len(messages), 1)
        (message,) = messages
        self.assertEqual((message["from"], message["to"]), ("ACA <noreply@example.com>", ["alice@example.com"]))
        token = self._link_token(message)
        self.assertGreaterEqual(len(token), 32)
        # The same link in the text and the html, and the deployment named, in both languages.
        self.assertIn(f"https://aca.example.com/verify?token={token}", message["html"])
        self.assertIn("aca.example.com", message["subject"])
        for word in ("验证", "Open the link", "24"):
            self.assertIn(word, message["text"])
        # Nothing about the person beyond the address it is sent to.
        self.assertNotIn(PASSWORD, message["text"])
        self.assertNotIn("alice", message["text"] + message["html"] + message["subject"])

    def test_the_message_wears_the_sites_colours_and_mark(self):
        subject, text, body = mail.verification_message("https://aca.example.com/verify?token=t-1")
        # The mark is a PNG on the public URL: mail clients do not all show SVG.
        self.assertIn('src="https://aca.example.com/static/brand/aca-mark.png"', body)
        self.assertTrue((_ROOT / "web" / "static" / "brand" / "aca-mark.png").is_file())
        # The page's light palette, and a request to stay light in a dark inbox.
        for colour in ("#f5f3ee", "#fdfcf9", "#0f6b66", "#1d1b18"):
            self.assertIn(colour, body)
        self.assertIn('<meta name="color-scheme" content="light">', body)
        # Both languages, the wordmark, and the link exactly twice (button and fallback).
        for word in ("Academic Commercialization Assessment", "验证你的邮箱", "Verify your email", "请勿回复", "do not reply"):
            self.assertIn(word, body)
            self.assertIn(word, text)
        self.assertEqual(body.count('href="https://aca.example.com/verify?token=t-1"'), 2)
        # The fallback shows the address itself, for the reader who has to copy it.
        self.assertIn(">https://aca.example.com/verify?token=t-1</a>", body)
        # No mark and no broken image when the deployment has no public URL.
        with patch.dict("os.environ", {"PUBLIC_URL": ""}):
            self.assertNotIn("<img", mail.verification_message("https://x.example/verify?token=t")[2])

    def test_english_email_text_is_marked_with_lang_en(self):
        messages = [
            (mail.verification_message("https://example.com/verify")[2], "Verify email"),
            (mail.reset_message("https://example.com/reset")[2], "Set a new password"),
            (
                mail.run_notice_message(
                    "https://example.com/report",
                    topic="研究 topic",
                    state="completed",
                )[2],
                "Open the report",
            ),
            (
                mail.run_notice_message(
                    "https://example.com/report",
                    topic="研究 topic",
                    state="failed",
                )[2],
                "Open the run",
            ),
        ]

        for html_body, expected_english in messages:
            with self.subTest(expected_english=expected_english):
                parser = _LanguageParser()
                parser.feed(html_body)

                english_text = " ".join(
                    text for text, language in parser.languages
                    if language == "en"
                )

                self.assertIn(expected_english, english_text)
                for text, language in parser.languages:
                    if any(char.isascii() and char.isalpha() for char in text):
                        value = text.strip()

                        # Host, link, and user-generated topic are exceptions.
                        if (
                            value == "example.com"
                            or "aca.example.com" in value
                            or value == "研究 topic"
                            or value.startswith("https://")
                        ):
                            continue

                        self.assertEqual(
                            language,
                            "en",
                            f"English text is missing lang='en': {text!r}",
                        )

                for text, language in parser.languages:
                    if language == "en":
                        self.assertFalse(
                            any("\u4e00" <= char <= "\u9fff" for char in text),
                            f"Chinese text incorrectly marked as English: {text!r}",
                        )

    def test_mail_palette_matches_light_tokens_and_below_card_line_uses_tertiary_ink(self):
        css = (_ROOT / "web" / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        root_block = re.search(r":root\s*\{([^}]*)\}", css)
        self.assertIsNotNone(root_block)
        tokens = dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;", root_block.group(1)))
        for attr, token in (
            ("_BG", "--bg-base"),
            ("_CARD", "--bg-raised"),
            ("_INK", "--text-primary"),
            ("_INK2", "--text-secondary"),
            ("_INK3", "--text-tertiary"),
            ("_ACCENT", "--accent"),
        ):
            with self.subTest(constant=attr, token=token):
                self.assertEqual(getattr(mail, attr), tokens[token])

        messages = (
            mail.verification_message("https://aca.example.com/verify?token=t-1"),
            mail.reset_message("https://aca.example.com/reset?token=t-2"),
            mail.run_notice_message(
                "https://aca.example.com/runs/r-1",
                topic="Solid-state batteries",
                state="completed",
            ),
        )
        for _subject, _text, body in messages:
            self.assertNotIn("#a39e94", body)
            self.assertRegex(
                body,
                rf'color:{re.escape(mail._INK3)};">[^<]*自动发送，请勿回复 / <span lang="en">Automated message, do not reply</span></td>',
            )

    def test_paid_work_is_refused_until_the_link_is_opened_and_previews_are_not(self):
        session = self._signup()
        headers = self._bearer(session["token"])
        # With or without keys: the address comes first, so the page can say one thing.
        for body in ({"topic": "a valid research topic"}, {"topic": "a valid research topic", **BYOK}):
            response = self.client.post("/api/runs", json=body, headers=headers)
            self.assertEqual((response.status_code, response.headers["X-Error-Code"]), (403, "email_unverified"), body)
        # Signed in all the same: history and the account's own settings work.
        self.assertEqual(self.client.get("/api/runs", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/quota", headers=headers).status_code, 200)

    def test_opening_the_link_verifies_once(self):
        session = self._signup()
        headers = self._bearer(session["token"])
        token = self._link_token(self._messages()[0])
        # The link itself is a page, and fetching it proves nothing: a mail
        # client's preview must not be what verifies an address.
        page = self.client.get(f"/verify?token={token}")
        self.assertEqual((page.status_code, page.headers["content-type"].split(";")[0]), (200, "text/html"))
        self.assertFalse(self.client.get("/api/auth/me", headers=headers).json()["verified"])
        # The page posts the token; no session is needed for that.
        verified = self.client.post("/api/auth/verify", json={"token": token})
        self.assertEqual((verified.status_code, verified.json()), (200, {"email": "alice@example.com", "verified": True}))
        self.assertTrue(self.client.get("/api/auth/me", headers=headers).json()["verified"])
        # Spent: a second visit says invalid, not verified again.
        again = self.client.post("/api/auth/verify", json={"token": token})
        self.assertEqual((again.status_code, again.headers["X-Error-Code"]), (400, "verification_invalid"))
        # And the account is past the check: without keys the next refusal is the keys.
        response = self.client.post("/api/runs", json={"topic": "a valid research topic"}, headers=headers)
        self.assertEqual((response.status_code, response.headers["X-Error-Code"]), (401, "byok_required"))

    def test_an_unknown_or_expired_link_says_which(self):
        self._signup()
        for bad in ("", "x" * 129, "not-a-token"):
            with self.subTest(token=bad):
                with self.assertRaises(accounts.AccountError) as refused:
                    accounts.verify_email(bad)
                self.assertEqual(refused.exception.code, "verification_invalid")
        token = self._link_token(self._messages()[0])
        with self.assertRaises(accounts.AccountError) as refused:
            accounts.verify_email(token, now=accounts.VERIFY_SECONDS + 10 ** 10)
        self.assertEqual(refused.exception.code, "verification_expired")
        # Expired is gone: the same link is now unknown.
        with self.assertRaises(accounts.AccountError) as refused:
            accounts.verify_email(token)
        self.assertEqual(refused.exception.code, "verification_invalid")
        response = self.client.post("/api/auth/verify", json={"token": "nope"})
        self.assertEqual((response.status_code, response.headers["X-Error-Code"]), (400, "verification_invalid"))

    def test_a_sign_up_still_succeeds_when_the_message_cannot_leave(self):
        with patch.object(mail, "_write_to_outbox", side_effect=mail.MailError("down")), \
                self.assertLogs("api.main", level="WARNING") as logged:
            session = self._signup()
        self.assertFalse(session["verified"])
        self.assertEqual(self._messages(), [])
        # The log says a message was not sent and for which account id, never the address.
        self.assertEqual(len(logged.output), 1)
        self.assertNotIn("alice", logged.output[0])
        self.assertIn("not sent", logged.output[0])


class ResendTests(_Case):
    def test_send_again_replaces_the_link_and_is_paced(self):
        # Retry-After is the seconds really left, so the clock is held: a tick between two requests would shorten it.
        clock = patch("api.accounts.time.time", return_value=1_900_000_000)
        clock.start()
        self.addCleanup(clock.stop)
        session = self._signup()
        headers = self._bearer(session["token"])
        first = self._link_token(self._messages()[0])
        with patch.object(accounts, "VERIFY_RESEND_SECONDS", 0):
            response = self.client.post("/api/auth/verify/resend", headers=headers)
        self.assertEqual(response.status_code, 202)
        second = self._link_token(self._messages()[1])
        self.assertNotEqual(first, second)
        refused = self.client.post("/api/auth/verify", json={"token": first})
        self.assertEqual((refused.status_code, refused.headers["X-Error-Code"]), (400, "verification_invalid"))
        # Straight after a message, another is refused with when to retry, and nothing is sent.
        paced = self.client.post("/api/auth/verify/resend", headers=headers)
        self.assertEqual((paced.status_code, paced.headers["X-Error-Code"], paced.headers["Retry-After"]),
                         (429, "verification_cooldown", str(accounts.VERIFY_RESEND_SECONDS)))
        self.assertEqual(len(self._messages()), 2)
        # The newest link still works.
        self.assertEqual(self.client.post("/api/auth/verify", json={"token": second}).status_code, 200)
        done = self.client.post("/api/auth/verify/resend", headers=headers)
        self.assertEqual((done.status_code, done.headers["X-Error-Code"]), (409, "already_verified"))

    def test_the_cooldown_is_measured_from_the_last_message(self):
        user = accounts.register("bob@example.com", PASSWORD, now=1_000)
        accounts.issue_verification(user, now=1_000, cooldown=False)
        with self.assertRaises(accounts.AccountError) as refused:
            accounts.issue_verification(user, now=1_000 + accounts.VERIFY_RESEND_SECONDS - 1)
        self.assertEqual(refused.exception.code, "verification_cooldown")
        self.assertTrue(accounts.issue_verification(user, now=1_000 + accounts.VERIFY_RESEND_SECONDS))

    def test_send_again_needs_a_session_and_working_mail(self):
        session = self._signup()
        self.assertEqual(self.client.post("/api/auth/verify/resend").status_code, 401)
        with patch.object(accounts, "VERIFY_RESEND_SECONDS", 0), \
                patch.object(mail, "_write_to_outbox", side_effect=mail.MailError("down")), \
                self.assertLogs("api.main", level="WARNING"):
            response = self.client.post("/api/auth/verify/resend", headers=self._bearer(session["token"]))
        self.assertEqual((response.status_code, response.headers["X-Error-Code"]), (503, "mail_unavailable"))
        with patch.dict("os.environ", {"MAIL_OUTBOX": ""}):
            response = self.client.post("/api/auth/verify/resend", headers=self._bearer(session["token"]))
        self.assertEqual((response.status_code, response.headers["X-Error-Code"]), (503, "mail_unavailable"))


class WithoutMailTests(_Case):
    mail_env = {}

    def test_accounts_are_created_verified_and_health_says_mail_is_off(self):
        session = self._signup()
        self.assertTrue(session["verified"])
        self.assertEqual(self.client.get("/health").json()["mail"],
                         {"state": "off", "channel": None, "last_sent_at": None, "last_failed_at": None})
        response = self.client.post("/api/runs", json={"topic": "a valid research topic"},
                                    headers=self._bearer(session["token"]))
        self.assertEqual(response.headers["X-Error-Code"], "byok_required")

    def test_an_unusable_setting_is_misconfigured_and_behaves_as_off(self):
        cases = {
            "both": {"MAIL_RESEND_API_KEY": "re_x", "MAIL_OUTBOX": self._tmp.name, "MAIL_FROM": "a@b.co", "PUBLIC_URL": "https://a.b"},
            "no sender": {"MAIL_RESEND_API_KEY": "re_x", "PUBLIC_URL": "https://a.b"},
            "bad sender": {"MAIL_RESEND_API_KEY": "re_x", "MAIL_FROM": "ACA", "PUBLIC_URL": "https://a.b"},
            "no url": {"MAIL_RESEND_API_KEY": "re_x", "MAIL_FROM": "a@b.co"},
            "url with path": {"MAIL_RESEND_API_KEY": "re_x", "MAIL_FROM": "a@b.co", "PUBLIC_URL": "https://a.b/app/"},
        }
        for name, env in cases.items():
            with self.subTest(name), patch.dict("os.environ", env):
                self.assertEqual(mail.mode(), "misconfigured")
                self.assertFalse(accounts.verification_required())
                self.assertEqual(self.client.get("/health").json()["mail"]["state"], "misconfigured")
        with patch.dict("os.environ", {"MAIL_RESEND_API_KEY": "re_x", "MAIL_FROM": "ACA <a@b.co>", "PUBLIC_URL": "https://a.b/"}):
            self.assertEqual((mail.mode(), mail.public_url(), mail.sender()), ("resend", "https://a.b", "ACA <a@b.co>"))
            self.assertTrue(accounts.verification_required())
            self.assertEqual(self.client.get("/health").json()["mail"]["state"], "ready")

    def test_accounts_from_before_the_column_are_marked_verified_once(self):
        path = Path(os.environ["ACCOUNTS_DB"])
        old = sqlite3.connect(str(path))
        with old:
            old.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, "
                              "password_hash TEXT NOT NULL, created_at INTEGER NOT NULL, disabled INTEGER NOT NULL DEFAULT 0);")
            old.execute("INSERT INTO users (email, password_hash, created_at) VALUES ('old@example.com', 'x', 1)")
        old.close()
        self.assertTrue(accounts.user_by_id(1).verified)
        with patch.dict("os.environ", {"MAIL_OUTBOX": str(self.outbox), "MAIL_FROM": "a@b.co", "PUBLIC_URL": "https://a.b"}):
            new = accounts.register("new@example.com", PASSWORD)
            self.assertFalse(new.verified)
            # Opening the database again does not sweep the new account up.
            self.assertFalse(accounts.user_by_id(new.id).verified)
            self.assertTrue(accounts.user_by_id(1).verified)


class DeliveryTests(_Case):
    mail_env = {"MAIL_RESEND_API_KEY": "re_secret_key", "MAIL_FROM": "ACA <noreply@example.com>",
                "PUBLIC_URL": "https://aca.example.com"}

    def test_a_message_goes_to_resend_with_the_key_in_one_header(self):
        resend = _Resend()
        with patch.object(mail, "_connect", resend):
            mail.send("to@example.com", "Subject", "Body", "<p>Body</p>")
        self.assertEqual(resend.connections, [(mail.RESEND_HOST, mail._TIMEOUT_SECONDS)])
        ((method, path, body, headers),) = resend.requests
        self.assertEqual((method, path), ("POST", "/emails"))
        self.assertEqual(body, {"from": "ACA <noreply@example.com>", "to": ["to@example.com"], "subject": "Subject",
                                "text": "Body", "html": "<p>Body</p>"})
        self.assertEqual(headers["Authorization"], "Bearer re_secret_key")
        self.assertEqual(resend.closed, 1)
        self.assertEqual(mail.status()["state"], "ready")

    def test_a_refusal_names_resends_code_and_never_the_key_or_the_address(self):
        cases = [
            (_Resend(status=422, body=b'{"statusCode":422,"name":"validation_error","message":"to@example.com is bad"}'),
             "HTTP 422 (validation_error)"),
            (_Resend(status=429, body=b'{"name":"rate_limit_exceeded"}'), "HTTP 429 (rate_limit_exceeded)"),
            (_Resend(status=500, body=b"not json"), "HTTP 500."),
            (_Resend(status=401, body=b'{"name":"<script>"}'), "HTTP 401."),
            (_Resend(fault=OSError("connect to re_secret_key failed")), "(OSError)"),
        ]
        for resend, expected in cases:
            with self.subTest(expected=expected), patch.object(mail, "_connect", resend), \
                    self.assertRaises(mail.MailError) as refused:
                mail.send("to@example.com", "S", "B")
            text = str(refused.exception)
            self.assertIn(expected, text)
            self.assertNotIn("re_secret_key", text)
            self.assertNotIn("to@example.com", text)
            self.assertEqual(resend.closed, 1)
        self.assertEqual(mail.status()["state"], "failing")

    def test_the_day_has_an_allowance(self):
        resend = _Resend()
        with patch.dict("os.environ", {"MAIL_PER_DAY": "2"}), patch.object(mail, "_connect", resend):
            mail.send("a@example.com", "S", "B", now=1_000)
            mail.send("b@example.com", "S", "B", now=1_001)
            with self.assertRaises(mail.MailError) as refused:
                mail.send("c@example.com", "S", "B", now=1_002)
            self.assertIn("limit", str(refused.exception))
            self.assertEqual(len(resend.requests), 2)
            mail.send("c@example.com", "S", "B", now=1_000 + 86401)
        with patch.dict("os.environ", {"MAIL_PER_DAY": "0"}), patch.object(mail, "_connect", resend):
            for n in range(5):
                mail.send(f"{n}@example.com", "S", "B", now=2_000)
        self.assertEqual(len(resend.requests), 8)

    def test_health_reports_the_channel_and_the_last_outcome(self):
        with patch.object(mail, "_connect", _Resend()):
            mail.send("a@example.com", "S", "B")
        reported = self.client.get("/health").json()["mail"]
        self.assertEqual((reported["state"], reported["channel"], reported["last_failed_at"]), ("ready", "resend", None))
        self.assertIsNotNone(reported["last_sent_at"])


class OperatorTests(_Case):
    def test_the_console_and_the_shell_see_and_set_the_mark(self):
        self._signup("alice@example.com")
        (row,) = admin.list_accounts()
        self.assertFalse(row.verified)
        with patch("sys.stdout"), patch("sys.stderr"):
            self.assertEqual(account_admin.main(["verify", "Alice@Example.com"]), 0)
            self.assertEqual(account_admin.main(["verify", "alice@example.com"]), 0)   # already: still fine
            self.assertEqual(account_admin.main(["verify", "nobody@example.com"]), 2)
        (row,) = admin.list_accounts()
        self.assertTrue(row.verified)
        # The spent link is gone with the mark.
        token = self._link_token(self._messages()[0])
        with self.assertRaises(accounts.AccountError):
            accounts.verify_email(token)

    def test_the_page_has_the_notice_and_the_words_in_both_languages(self):
        index = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="verify-notice"', index)
        self.assertIn('id="verify-resend"', index)
        app_js = (_ROOT / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('err.code === "email_unverified"', app_js)
        self.assertIn('location.pathname === "/verify"', app_js)
        self.assertIn("accountMode && !accountVerified", app_js)
        strings = (_ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        for key in ("msg_email_unverified", "verify_notice", "verify_resend", "verify_sent", "verify_cooldown",
                    "verify_failed", "verify_done", "verify_done_signed_in", "verify_done_sign_in", "verify_invalid",
                    "verify_expired"):
            self.assertEqual(strings.count(f"    {key}: "), 2, key)
        admin_js = (_ROOT / "web" / "static" / "js" / "admin.js").read_text(encoding="utf-8")
        self.assertEqual(admin_js.count("unverified: "), 2)


class EmailCorrectionTests(_Case):
    """A typo must not strand an account or let an old mailbox prove a new one."""

    def setUp(self):
        super().setUp()
        self.clock = patch("api.accounts.time.time", return_value=1_900_000_000)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.session = self._signup()
        self.headers = self._bearer(self.session["token"])
        self.user = accounts.session_user(self.session["token"])
        self.old_verify = self._link_token(self._messages()[0])
        self.now.return_value += 60

    def _correct(self, email="correct@example.com", password=PASSWORD, **extra):
        return self.client.post("/api/auth/email/correct", headers=self.headers,
                                json={"new_email": email, "current_password": password, **extra})

    def _unchanged(self, response, status, code):
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")),
                         (status, code), response.text)
        self.assertEqual(accounts.session_user(self.session["token"]).email, "alice@example.com")
        self.assertEqual(len(self._messages()), 1)
        self.assertTrue(accounts.verify_email(self.old_verify).verified)

    def test_correction_keeps_sessions_keys_runs_settings_and_consumed_trial(self):
        """The real HTTP boundary keeps ownership and saved data, rather than a new account."""
        other, _ = accounts.login(self.user.email, PASSWORD)
        account_keys.save(self.user, provider="deepseek", model="deepseek-chat", llm_api_key="fixture-llm",
                          search="tavily", search_api_key="fixture-search")
        accounts.set_notify_done(self.user, True)
        with accounts._database() as db, db:
            db.execute("UPDATE users SET trial_used = 1 WHERE id = ?", (self.user.id,))
        output = Path(self._tmp.name) / "runs"
        run_id = "20260101T000000Z-aaaaaaaaaa"
        directory = output / run_id
        directory.mkdir(parents=True)
        (directory / ".owner").write_text(self.user.owner)
        (directory / "commercialization_report.md").write_text("# Synthetic report\n")
        with patch.object(runs, "DEFAULT_OUTPUT_ROOT", output), patch.dict(os.environ, {"ACCOUNTS_TRIAL_RUNS": "3"}), \
                patch("api.main._deployment_can_fund", return_value=True):
            before = self.client.get("/api/runs", headers=self.headers).json()
            self.assertEqual([row["run_id"] for row in before["runs"]], [run_id])
            response = self._correct(" Correct@Example.COM ")
            self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json(), {"email": "correct@example.com", "admin": False, "verified": False,
                                             "notify_done": True, "trial_runs_left": 0, "keys_saved": True,
                                             "verification_sent": True, "pending_email": None, "pending_email_expires_at": None})
            self.assertNotIn("token", response.json())
            for token in (self.session["token"], other):
                me = self.client.get("/api/auth/me", headers=self._bearer(token))
                self.assertEqual(me.json(), {key: value for key, value in response.json().items() if key != "verification_sent"})
                self.assertEqual(accounts.session_user(token).owner, self.user.owner)
            after = self.client.get("/api/runs", headers=self.headers).json()
            self.assertEqual([row["run_id"] for row in after["runs"]], [run_id])
            keys = account_keys.load(accounts.session_user(other))
            self.assertEqual((keys.llm_api_key, keys.search_api_key), ("fixture-llm", "fixture-search"))
            self.assertEqual(self.client.get("/api/auth/keys", headers=self.headers).json()["saved"], True)
            self.assertEqual(self.client.post("/api/auth/login", json={"email": self.user.email, "password": PASSWORD}).status_code, 401)
            signed_in = self.client.post("/api/auth/login", json={"email": "correct@example.com", "password": PASSWORD})
            self.assertEqual(signed_in.status_code, 200)
            message = self._messages()[-1]
            self.assertEqual(message["to"], ["correct@example.com"])
            self.assertIn("验证", message["text"])
            self.assertIn("Verify", message["text"])
            self.assertEqual(self.client.post("/api/auth/verify", json={"token": self.old_verify}).status_code, 400)
            self.assertEqual(self.client.post("/api/auth/verify", json={"token": self._link_token(message)}).status_code, 200)
            self.assertEqual(self.client.get("/api/auth/me", headers=self.headers).json()["trial_runs_left"], 2)

    def test_old_reset_link_and_replaced_or_resent_verification_links_are_invalid(self):
        """Every old-mail capability retires; the last new-address link alone works."""
        reset = accounts.issue_password_reset(self.user.email)[1]
        self.assertEqual(self._correct().status_code, 202)
        first = self._link_token(self._messages()[-1])
        self.now.return_value += 60
        self.assertEqual(self._correct("second@example.com").status_code, 202)
        second = self._link_token(self._messages()[-1])
        for token in (self.old_verify, first):
            self.assertEqual(self.client.post("/api/auth/verify", json={"token": token}).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/password/reset", json={"token": reset, "new_password": PASSWORD + "new"}).status_code, 400)
        self.now.return_value += 60
        self.assertEqual(self.client.post("/api/auth/verify/resend", headers=self.headers).status_code, 202)
        self.assertEqual(self.client.post("/api/auth/verify", json={"token": second}).status_code, 400)
        latest = self._link_token(self._messages()[-1])
        self.assertEqual(self._messages()[-1]["to"], ["second@example.com"])
        self.assertEqual(self.client.post("/api/auth/verify", json={"token": latest}).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/verify", json={"token": latest}).status_code, 400)

    def test_wrong_password_preserves_address_and_link(self):
        self._unchanged(self._correct(password="wrong password"), 401, "invalid_credentials")

    def test_corrected_address_leaves_no_old_lockout_rows_after_account_deletion(self):
        """A corrected typo must not leave its address and source in a deleted account's lockout rows."""
        accounts.register("other@example.com", PASSWORD)
        for email in (self.user.email, "other@example.com"):
            response = self.client.post("/api/auth/login", json={"email": email, "password": "wrong password"})
            self.assertEqual(response.status_code, 401)
        with accounts._database() as db:
            before = {row["key"]: (row["failures"], row["locked_until"])
                      for row in db.execute("SELECT key, failures, locked_until FROM login_throttle")}
        old_keys = {f"email:{self.user.email}", f"source:{self.user.email}|testclient"}
        other_keys = {"email:other@example.com", "source:other@example.com|testclient"}
        self.assertTrue(old_keys <= set(before), before)
        self.assertTrue(other_keys <= set(before), before)
        self.assertEqual(self._correct().status_code, 202)
        response = self.client.post("/api/auth/login", json={"email": "correct@example.com", "password": "wrong password"})
        self.assertEqual(response.status_code, 401)
        output = Path(self._tmp.name) / "deletion-outputs"
        uploads = output / "_papers"
        uploads.mkdir(parents=True)
        with patch.object(runs, "DEFAULT_OUTPUT_ROOT", output), patch.object(papers, "PAPERS_ROOT", uploads):
            deleted = self.client.post("/api/auth/delete-account", headers=self.headers, json={"password": PASSWORD})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertIsNone(accounts.session_user(self.session["token"]))
        with accounts._database() as db:
            remaining = {row["key"]: (row["failures"], row["locked_until"])
                         for row in db.execute("SELECT key, failures, locked_until FROM login_throttle")}
            self.assertIsNone(db.execute("SELECT id FROM users WHERE id = ?", (self.user.id,)).fetchone())
            self.assertIsNotNone(db.execute("SELECT id FROM users WHERE email = ?", ("other@example.com",)).fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM email_corrections WHERE user_id = ?", (self.user.id,)).fetchone()[0], 0)
        self.assertEqual(remaining, {key: before[key] for key in other_keys})

    def test_bad_unchanged_and_taken_addresses_preserve_the_old_link(self):
        for email, status, code in (("bad address", 422, "invalid_email"),
                                    (" ALICE@EXAMPLE.COM ", 422, "email_unchanged"),
                                    ("taken@example.com", 409, "email_taken")):
            with self.subTest(email=email):
                if email == "taken@example.com":
                    accounts.register(email, PASSWORD)
                response = self._correct(email)
                self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (status, code), response.text)
                self.assertEqual(accounts.session_user(self.session["token"]).email, self.user.email)
        self.assertEqual(len(self._messages()), 1)
        self.assertTrue(accounts.verify_email(self.old_verify).verified)

    def test_reserved_address_is_always_refused_even_with_a_valid_invite(self):
        with patch.dict(os.environ, {"ACCOUNTS_ADMIN_EMAILS": "reserved@example.com", "ACCOUNTS_INVITE_CODE": "fixture-invite"}):
            for invite in (None, "wrong", "fixture-invite"):
                response = self._correct("reserved@example.com", invite=invite)
                self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (403, "address_reserved"))
            self.assertEqual(accounts.session_user(self.session["token"]).email, self.user.email)
            self.assertEqual(len(self._messages()), 1)
            self.assertTrue(accounts.verify_email(self.old_verify).verified)
            schema = app.openapi()["components"]["schemas"]["EmailCorrection"]["properties"]
            self.assertEqual(set(schema), {"new_email", "current_password"})

    def test_limits_precede_every_new_address_check(self):
        """Over-limit requests reveal neither reserved/taken addresses nor their form."""
        accounts.register("taken@example.com", PASSWORD)
        candidates = ("bad address", "reserved@example.com", "alice@example.com", "taken@example.com", "x" * 255)
        with patch.dict(os.environ, {"ACCOUNTS_ADMIN_EMAILS": "reserved@example.com"}):
            self.now.return_value -= 1
            for email in candidates:
                with self.subTest(limit="cooldown", email=email):
                    response = self._correct(email)
                    self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (429, "verification_cooldown"), response.text)
            self.now.return_value += 1
            for index in range(3):
                self.assertEqual(self._correct(f"address{index}@example.com").status_code, 202)
                self.now.return_value += 60
            latest = self._link_token(self._messages()[-1])
            for email in (*candidates, "address2@example.com"):
                with self.subTest(limit="daily", email=email):
                    response = self._correct(email)
                    self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (429, "email_change_limit"), response.text)
            self.assertEqual(accounts.session_user(self.session["token"]).email, "address2@example.com")
            self.assertEqual(len(self._messages()), 4)
            self.assertEqual(accounts.verify_email(latest).email, "address2@example.com")

    def test_password_is_checked_before_already_verified(self):
        accounts.verify_email(self.old_verify)
        response = self._correct(password="wrong password")
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (401, "invalid_credentials"))
        response = self._correct()
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (409, "already_verified"))

    def test_new_address_cannot_equal_the_current_password(self):
        password = "new-address@example.com"
        with accounts._database() as db, db:
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (accounts.hash_password(password), self.user.id))
        self._unchanged(self._correct(" New-Address@Example.COM ", password=password), 422, "weak_password")

    def test_verified_account_and_mail_off_are_refused(self):
        with patch.object(mail, "configured", return_value=False):
            response = self._correct()
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (503, "mail_unavailable"))
        accounts.verify_email(self.old_verify)
        response = self._correct()
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (409, "already_verified"))
        self.assertEqual(accounts.session_user(self.session["token"]).email, self.user.email)

    def test_current_password_attempts_share_the_existing_lockout(self):
        for _ in range(accounts.LOCKOUT_FAILURES):
            self.assertEqual(self._correct(password="wrong password").status_code, 401)
        response = self._correct()
        self._unchanged(response, 429, "locked")
        self.assertIn("Retry-After", response.headers)

    def test_cooldown_and_persisted_rolling_budget_do_not_follow_the_email(self):
        self.now.return_value -= 1
        response = self._correct()
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (429, "verification_cooldown"))
        self.now.return_value += 1
        for index in range(3):
            response = self._correct(f"address{index}@example.com")
            self.assertEqual(response.status_code, 202, response.text)
            self.now.return_value += 60
        kept = self._link_token(self._messages()[-1])
        response = self._correct("fourth@example.com")
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (429, "email_change_limit"))
        self.assertGreater(int(response.headers["Retry-After"]), 60)
        self.assertEqual(accounts.session_user(self.session["token"]).email, "address2@example.com")
        with accounts._database() as db:
            self.assertIsNotNone(db.execute("SELECT token_hash FROM email_tokens WHERE token_hash = ?", (accounts._token_hash(kept),)).fetchone())
        # A new connection and a full rolling day, not a midnight/reset of the address.
        self.now.return_value = 1_900_000_060 + 86400
        self.assertEqual(self._correct("tomorrow@example.com").status_code, 202)

    def test_delivery_failure_returns_the_committed_state_with_an_unsent_link(self):
        with patch.object(mail, "send", side_effect=mail.MailError("synthetic failure")):
            response = self._correct()
        self.assertEqual(response.status_code, 202, response.text)
        self.assertIs(response.json()["verification_sent"], False)
        self.assertEqual(response.json()["email"], "correct@example.com")
        self.assertFalse(response.json()["verified"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        me = self.client.get("/api/auth/me", headers=self.headers)
        self.assertEqual(me.json()["email"], "correct@example.com")
        self.assertEqual(self.client.post("/api/auth/verify", json={"token": self.old_verify}).status_code, 400)
        self.now.return_value += 60
        self.assertEqual(self.client.post("/api/auth/verify/resend", headers=self.headers).status_code, 202)
        self.assertEqual(self._messages()[-1]["to"], ["correct@example.com"])

    def test_two_independent_corrections_leave_one_address_and_one_working_link(self):
        """Concurrent connections cannot both spend the same cooldown or retain stale tokens."""
        barrier = Barrier(2)

        def correct(email):
            barrier.wait(timeout=5)
            try:
                return accounts.correct_email(self.user, email, PASSWORD)
            except accounts.AccountError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(correct, ("first@example.com", "second@example.com")))
        accepted = [result for result in results if isinstance(result, tuple)]
        self.assertEqual(len(accepted), 1, results)
        self.assertIn("verification_cooldown", results)
        user, token = accepted[0]
        self.assertEqual(accounts.session_user(self.session["token"]).email, user.email)
        with self.assertRaises(accounts.AccountError):
            accounts.verify_email(self.old_verify)
        self.assertEqual(accounts.verify_email(token).email, user.email)

    def test_verification_racing_correction_cannot_prove_the_new_mailbox(self):
        """An old token either wins before correction or is invalid afterwards."""
        barrier = Barrier(2)

        def act(correction):
            barrier.wait(timeout=5)
            try:
                return (accounts.correct_email(self.user, "racing@example.com", PASSWORD) if correction
                        else accounts.verify_email(self.old_verify))
            except accounts.AccountError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            corrected, verified = list(pool.map(act, (True, False)))
        current = accounts.session_user(self.session["token"])
        if isinstance(corrected, tuple):
            self.assertEqual(verified, "verification_invalid")
            self.assertFalse(current.verified)
            self.assertEqual(accounts.verify_email(corrected[1]).email, "racing@example.com")
        else:
            self.assertEqual(corrected, "already_verified")
            self.assertEqual(verified.email, self.user.email)
            self.assertEqual(current.email, self.user.email)

    def test_reset_racing_correction_never_authenticates_the_replacement(self):
        reset = accounts.issue_password_reset(self.user.email)[1]
        barrier = Barrier(2)

        def act(correction):
            barrier.wait(timeout=5)
            try:
                return (accounts.correct_email(self.user, "racing@example.com", PASSWORD) if correction
                        else accounts.redeem_reset_link(reset, PASSWORD + "new"))
            except accounts.AccountError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            corrected, redeemed = list(pool.map(act, (True, False)))
        if isinstance(corrected, tuple):
            self.assertEqual(redeemed, "reset_invalid")
            self.assertFalse(accounts.session_user(self.session["token"]).verified)
        else:
            self.assertEqual(corrected, "invalid_credentials")
            self.assertEqual(redeemed.email, self.user.email)
            self.assertIsNone(accounts.session_user(self.session["token"]))

    def test_old_link_cannot_slip_between_password_check_and_address_update(self):
        """Force the formerly unsafe read/update window while a real correction is open."""
        checked, release, redeemed = Event(), Event(), Event()
        original = accounts._confirm_password

        def pause_after_password(*args):
            original(*args)
            checked.set()
            if not release.wait(timeout=5):
                raise AssertionError("correction was never released")

        def verify():
            try:
                return accounts.verify_email(self.old_verify)
            except accounts.AccountError as exc:
                return exc.code
            finally:
                redeemed.set()

        with patch.object(accounts, "_confirm_password", side_effect=pause_after_password), ThreadPoolExecutor(max_workers=2) as pool:
            correction = pool.submit(accounts.correct_email, self.user, "racing@example.com", PASSWORD)
            try:
                self.assertTrue(checked.wait(timeout=5), "the correction did not reach its password check")
                old_link = pool.submit(verify)
                # Without the transaction, this read and redemption finish now;
                # with it, they wait until correction invalidates the old link.
                redeemed.wait(timeout=1)
            finally:
                release.set()
            corrected, _ = correction.result(timeout=5)
            self.assertEqual(old_link.result(timeout=5), "verification_invalid")
        self.assertEqual(corrected.email, "racing@example.com")
        self.assertFalse(accounts.session_user(self.session["token"]).verified)

    def test_stale_resend_cannot_issue_a_new_address_token_to_the_old_mailbox(self):
        self.assertEqual(self._correct().status_code, 202)
        latest = self._link_token(self._messages()[-1])
        self.now.return_value += 60
        with self.assertRaises(accounts.AccountError) as refused:
            accounts.issue_verification(self.user)
        self.assertEqual(refused.exception.code, "email_changed")
        self.assertEqual(accounts.verify_email(latest).email, "correct@example.com")

    def test_disabled_and_expired_link_boundaries(self):
        accounts.set_disabled(self.user.email, True)
        with self.assertRaises(accounts.AccountError) as refused:
            accounts.correct_email(self.user, "correct@example.com", PASSWORD)
        self.assertEqual(refused.exception.code, "disabled")
        with accounts._database() as db:
            self.assertEqual(db.execute("SELECT email FROM users WHERE id = ?", (self.user.id,)).fetchone()["email"], self.user.email)
        accounts.set_disabled(self.user.email, False)
        token, _ = accounts.login(self.user.email, PASSWORD)
        self.headers = self._bearer(token)
        self.assertEqual(self._correct().status_code, 202)
        latest = self._link_token(self._messages()[-1])
        self.now.return_value += accounts.VERIFY_SECONDS
        response = self.client.post("/api/auth/verify", json={"token": latest})
        self.assertEqual((response.status_code, response.headers.get("X-Error-Code")), (410, "verification_expired"))
        self.assertEqual(self.client.get("/api/auth/me", headers=self.headers).json()["email"], "correct@example.com")
        self.assertFalse(accounts.session_user(token).verified)

    def test_mail_budget_is_enforced_and_the_committed_address_remains_recoverable(self):
        with patch.dict(os.environ, {"MAIL_PER_DAY": "1"}):
            response = self._correct()
        self.assertEqual(response.status_code, 202, response.text)
        self.assertIs(response.json()["verification_sent"], False)
        self.assertEqual(len(self._messages()), 1)
        self.assertEqual(accounts.session_user(self.session["token"]).email, "correct@example.com")

    def test_correction_budget_survives_a_fresh_interpreter(self):
        for index in range(3):
            self.assertEqual(self._correct(f"address{index}@example.com").status_code, 202)
            self.now.return_value += 60
        script = """
import json, sys
from api import accounts
token, stamp, password = json.loads(sys.stdin.read())
user = accounts.session_user(token, now=stamp)
try:
    accounts.correct_email(user, 'fourth@example.com', password, now=stamp)
except accounts.AccountError as exc:
    print(exc.code)
else:
    raise AssertionError('a restarted server forgot the correction budget')
"""
        result = subprocess.run([sys.executable, "-c", script],
                                input=json.dumps([self.session["token"], self.now.return_value, PASSWORD]),
                                text=True, capture_output=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "email_change_limit")


class VerifiedEmailChangeTests(_Case):
    """A pending mailbox must never become an identity before its own proof."""

    def setUp(self):
        super().setUp()
        clock = patch.object(accounts.time, "time", return_value=1900000000)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.user = accounts.register("old@example.com", PASSWORD)
        accounts.mark_verified(self.user.email)
        self.user = accounts.User(self.user.id, self.user.email)
        self.token, _ = accounts.login(self.user.email, PASSWORD)
        self.headers = self._bearer(self.token)

    def _ask(self, email="new@example.com", **extra):
        return self.client.post("/api/auth/email-change", headers=self.headers,
                                json={"new_email": email, "current_password": PASSWORD, **extra})

    def _change_token(self):
        message = next(m for m in reversed(self._messages()) if "/email-change?token=" in m["text"])
        return message["text"].split("/email-change?token=", 1)[1].split()[0]

    def _confirm(self, token=None, **kwargs):
        return self.client.post("/api/auth/email-change/confirm", json={"token": token or self._change_token()}, **kwargs)

    def _code(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("x-error-code"), code)

    def test_login_reset_and_private_state_follow_only_the_proven_address(self):
        """The pending address cannot log in or receive resets; the old one loses both after confirmation."""
        response = self._ask()
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["email"], self.user.email)
        self.assertEqual(response.json()["pending_email"], "new@example.com")
        self.assertEqual(response.headers["cache-control"], "no-store")
        me = self.client.get("/api/auth/me", headers=self.headers).json()
        boot = self.client.get("/api/access/check", headers=self.headers).json()["account"]
        self.assertEqual(me, boot)
        self.assertEqual(me["pending_email"], "new@example.com")
        self.assertEqual(self.client.post("/api/auth/login", json={"email": self.user.email, "password": PASSWORD}).status_code, 200)
        self._code(self.client.post("/api/auth/login", json={"email": "new@example.com", "password": PASSWORD}), 401, "invalid_credentials")
        self.assertIsNone(accounts.issue_password_reset("new@example.com"))
        _, reset = accounts.issue_password_reset(self.user.email)
        self.assertEqual(self._confirm().status_code, 200)
        self.assertIsNone(accounts.session_user(self.token))
        self.assertIsNone(accounts.issue_password_reset(self.user.email))
        self.assertIsNotNone(accounts.issue_password_reset("new@example.com"))
        self._code(self.client.post("/api/auth/login", json={"email": self.user.email, "password": PASSWORD}), 401, "invalid_credentials")
        self.assertEqual(self.client.post("/api/auth/login", json={"email": "new@example.com", "password": PASSWORD}).status_code, 200)
        with self.assertRaises(accounts.AccountError):
            accounts.redeem_reset_link(reset, "a replacement password")
        with accounts._database() as db:
            self.assertIsNone(db.execute("SELECT key FROM login_throttle WHERE key = ?", (f"source:{self.user.email}|unknown",)).fetchone())

    def test_get_only_previews_and_another_signed_in_account_cannot_be_changed(self):
        """Mail scanners and unrelated signed-in browsers cannot accidentally spend the link."""
        self.assertEqual(self._ask().status_code, 202)
        token = self._change_token()
        other = accounts.register("other@example.com", PASSWORD)
        other_token, _ = accounts.login(other.email, PASSWORD)
        for headers in ({}, self._bearer(other_token)):
            preview = self.client.get("/api/auth/email-change/confirm", params={"token": token}, headers=headers)
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertEqual(preview.json()["email"], "new@example.com")
            self.assertEqual(preview.headers["cache-control"], "no-store")
        self.assertEqual(accounts.session_user(self.token).email, self.user.email)
        self.assertEqual(self._confirm(token, headers=self._bearer(other_token)).status_code, 200)
        self.assertEqual(accounts.session_user(other_token).id, other.id)
        self._code(self._confirm(token), 400, "email_change_invalid")

    def test_replacement_resend_cancel_and_expiry_do_not_accept_obsolete_links(self):
        """Each state transition retires earlier proof without changing the active address."""
        self.assertEqual(self._ask().status_code, 202)
        first = self._change_token()
        self.now.return_value += 60
        self.assertEqual(self._ask("second@example.com").status_code, 202)
        second = self._change_token()
        self._code(self._confirm(first), 400, "email_change_invalid")
        self.now.return_value += 60
        resent = self.client.post("/api/auth/email-change/resend", headers=self.headers)
        self.assertEqual(resent.status_code, 202, resent.text)
        third = self._change_token()
        self._code(self._confirm(second), 400, "email_change_invalid")
        self.assertEqual(self.client.delete("/api/auth/email-change", headers=self.headers).status_code, 204)
        self._code(self._confirm(third), 400, "email_change_invalid")
        self.now.return_value += 60
        self.assertEqual(self._ask().status_code, 202)
        self.now.return_value += 86400
        self._code(self._confirm(), 410, "email_change_expired")
        self.assertEqual(accounts.session_user(self.token).email, self.user.email)

    def test_taken_address_is_checked_at_request_and_again_at_confirmation(self):
        """Pending state does not reserve an address against a later sign-up."""
        accounts.register("taken@example.com", PASSWORD)
        self._code(self._ask("taken@example.com"), 409, "email_taken")
        self.assertEqual(self._ask().status_code, 202)
        accounts.register("new@example.com", PASSWORD)
        self._code(self._confirm(), 409, "email_taken")
        self.assertEqual(accounts.session_user(self.token).email, self.user.email)

    def test_shared_correction_budget_and_cooldown_precede_address_checks(self):
        """Verification cannot turn the correction budget into a second daily allowance."""
        with accounts._database() as db, db:
            db.executemany("INSERT INTO email_corrections VALUES (?, ?)", [(self.user.id, self.now.return_value - 100)] * 3)
        self._code(self._ask("bad"), 429, "email_change_limit")
        self._code(self._ask("bad", current_password="wrong"), 401, "invalid_credentials")
        self.now.return_value += 86400
        self.assertEqual(self._ask().status_code, 202)
        self._code(self._ask("bad"), 429, "verification_cooldown")
        self.client.delete("/api/auth/email-change", headers=self.headers)
        self._code(self._ask("bad"), 429, "verification_cooldown")

    def test_reserved_approval_is_boolean_and_admin_rights_follow_the_completed_address(self):
        """Neither a pending reservation nor an old admin address grants post-transition rights."""
        with patch.dict(os.environ, {"ACCOUNTS_ADMIN_EMAILS": "boss@example.com", "ACCOUNTS_INVITE_CODE": "secret-code",
                                     "ACCOUNTS_SIGNUP": "closed"}):
            self._code(self._ask("boss@example.com"), 403, "invite_required")
            self.assertEqual(self._ask("boss@example.com", invite="secret-code").status_code, 202)
            self.assertFalse(accounts.session_user(self.token).admin)
            with accounts._database() as db:
                pending = dict(db.execute("SELECT * FROM pending_email_changes").fetchone())
            self.assertEqual(pending["invite_accepted"], 1)
            self.assertNotIn("secret-code", str(pending))
            # Accepted proof survives invite rotation: no code or code hash is retained.
            os.environ["ACCOUNTS_INVITE_CODE"] = "rotated-code"
            self.assertEqual(self._confirm().status_code, 200)
            token, user = accounts.login("boss@example.com", PASSWORD)
            self.assertTrue(user.admin)
            self.headers = self._bearer(token)
            self.now.return_value += 60
            self.assertEqual(self._ask("ordinary@example.com").status_code, 202)
            self.assertTrue(accounts.session_user(token).admin)
            self.assertEqual(self._confirm().status_code, 200)
            self.assertFalse(accounts.login("ordinary@example.com", PASSWORD)[1].admin)

    def test_newly_reserved_target_and_disabled_account_are_refused(self):
        """Live policy and account status must be read under the confirmation lock."""
        self.assertEqual(self._ask().status_code, 202)
        with patch.dict(os.environ, {"ACCOUNTS_ADMIN_EMAILS": "new@example.com"}):
            self._code(self._confirm(), 403, "invite_required")
        with accounts._database() as db, db:
            db.execute("UPDATE users SET disabled=1 WHERE id=?", (self.user.id,))
        self._code(self._confirm(), 403, "disabled")

    def test_password_transitions_cancel_pending_but_asking_for_reset_does_not(self):
        """Every actual password replacement retires pending mailbox proof in its own transaction."""
        for operation in ("change", "operator", "redeem"):
            with self.subTest(operation=operation):
                self.now.return_value += 86401
                self.user = accounts.User(self.user.id, self.user.email)
                self.assertEqual(self._ask().status_code, 202)
                token = self._change_token()
                _, reset = accounts.issue_password_reset(self.user.email)
                self.assertEqual(self.client.get("/api/auth/email-change/confirm", params={"token": token}).status_code, 200)
                if operation == "change":
                    accounts.change_password(self.user, PASSWORD, "replacement password", keep_token=self.token)
                elif operation == "operator":
                    accounts.reset_password(self.user.email, "replacement password")
                else:
                    accounts.redeem_reset_link(reset, "replacement password")
                self._code(self._confirm(token), 400, "email_change_invalid")
                accounts.reset_password(self.user.email, PASSWORD)
                self.token, _ = accounts.login(self.user.email, PASSWORD)
                self.headers = self._bearer(self.token)

    def test_both_old_address_notices_are_bilingual_and_never_name_the_new_address(self):
        """An old employer's mailbox must not learn the researcher's replacement address."""
        self.assertEqual(self._ask().status_code, 202)
        self.now.return_value += 60
        self.client.post("/api/auth/email-change/resend", headers=self.headers)
        self.assertEqual(len([m for m in self._messages() if m["to"] == [self.user.email]]), 1)
        self.assertEqual(self._confirm().status_code, 200)
        notices_to_old = [m for m in self._messages() if m["to"] == [self.user.email]]
        self.assertEqual(len(notices_to_old), 2)
        for message in notices_to_old:
            self.assertNotIn("new@example.com", json.dumps(message))
            self.assertIn('lang="en"', message["html"])
            self.assertRegex(message["text"], r"[\u4e00-\u9fff]")
        self.assertIn("change the password", notices_to_old[0]["text"])
        self.assertIn("contact", notices_to_old[1]["text"])

    def test_partial_mail_failure_reports_committed_state_and_confirmation_is_not_rolled_back(self):
        """A lost delivery must never make the client retry an already committed mutation."""
        with patch.object(mail, "send", side_effect=mail.MailError("fixture failure")):
            response = self._ask()
        self.assertEqual(response.status_code, 202, response.text)
        self.assertFalse(response.json()["verification_sent"])
        self.assertFalse(response.json()["notice_sent"])
        self.assertEqual(response.json()["pending_email"], "new@example.com")
        self.now.return_value += 60
        self.client.post("/api/auth/email-change/resend", headers=self.headers)
        with patch.object(mail, "send", side_effect=mail.MailError("fixture failure")):
            done = self._confirm()
        self.assertEqual(done.status_code, 200, done.text)
        self.assertFalse(done.json()["notice_sent"])
        self.assertEqual(accounts.login("new@example.com", PASSWORD)[1].id, self.user.id)

    def test_saved_runs_keys_preferences_and_trial_remain_with_the_same_account(self):
        """Switching the address must not create an empty account or move its secrets."""
        with patch.dict(os.environ, {"ACCOUNT_KEYS_SECRET": "a" * 40}):
            account_keys.save(self.user, provider="deepseek", model="deepseek-chat", llm_api_key="fixture-key",
                              search="tavily", search_api_key="fixture-search")
            accounts.set_notify_done(self.user, True)
            with accounts._database() as db, db:
                db.execute("UPDATE users SET trial_used=1 WHERE id=?", (self.user.id,))
            output = Path(self._tmp.name) / "runs"
            run_id = "20260101T000000Z-aaaaaaaaaa"
            directory = output / run_id
            directory.mkdir(parents=True)
            (directory / ".owner").write_text(self.user.owner)
            (directory / "commercialization_report.md").write_text("# Synthetic report\n")
            with patch.object(runs, "DEFAULT_OUTPUT_ROOT", output):
                self.assertEqual(self._ask().status_code, 202)
                self.assertEqual(self._confirm().status_code, 200)
                session, user = accounts.login("new@example.com", PASSWORD)
                self.assertEqual(user.owner, self.user.owner)
                self.assertTrue(user.notify_done)
                self.assertEqual(account_keys.load(user).llm_api_key, "fixture-key")
                history = self.client.get("/api/runs", headers=self._bearer(session)).json()
                self.assertIn(run_id, [r["run_id"] for r in history["runs"]])
                with accounts._database() as db:
                    self.assertEqual(db.execute("SELECT trial_used FROM users WHERE id=?", (user.id,)).fetchone()[0], 1)

    def test_restore_and_deletion_do_not_resurrect_pending_mailbox_proof(self):
        """Backups and cascading deletion must retire candidate addresses and tokens."""
        self.assertEqual(self._ask().status_code, 202)
        token = self._change_token()
        destination = Path(self._tmp.name) / "backup.sqlite3"
        account_backup.backup(destination)
        account_backup.restore(destination)
        self._code(self._confirm(token), 400, "email_change_invalid")
        self.token, _ = accounts.login(self.user.email, PASSWORD)
        self.headers = self._bearer(self.token)
        self.now.return_value += 60
        self.assertEqual(self._ask().status_code, 202)
        token = self._change_token()
        accounts.delete_account(self.user, PASSWORD)
        self._code(self._confirm(token), 400, "email_change_invalid")
        with accounts._database() as db:
            for table in ("pending_email_changes", "email_change_issuances", "email_corrections"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_two_concurrent_confirmations_have_exactly_one_winner(self):
        """Independent connections must not spend the same mailbox proof twice."""
        self.assertEqual(self._ask().status_code, 202)
        token = self._change_token()
        barrier = Barrier(2)
        def confirm():
            barrier.wait(timeout=5)
            try:
                accounts.confirm_email_change(token)
                return "confirmed"
            except accounts.AccountError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: confirm(), range(2)))
        self.assertCountEqual(results, ["confirmed", "email_change_invalid"])

    def test_confirmation_serializes_with_cancellation_and_password_change(self):
        """A write lock keeps competing account transitions from accepting stale reads."""
        from concurrent.futures import TimeoutError as FutureTimeout
        for operation in ("cancel", "password"):
            with self.subTest(operation=operation):
                self.now.return_value += 86401
                self.assertEqual(self._ask().status_code, 202)
                token = self._change_token()
                acquired, release, started = Event(), Event(), Event()
                original = accounts._email_change_proof
                def paused(*args, original=original, acquired=acquired, release=release):
                    row = original(*args)
                    acquired.set()
                    self.assertTrue(release.wait(timeout=5))
                    return row
                def competing(started=started, operation=operation):
                    started.set()
                    try:
                        if operation == "cancel":
                            accounts.cancel_email_change(self.user)
                        else:
                            accounts.change_password(self.user, PASSWORD, "replacement password")
                        return "done"
                    except accounts.AccountError as exc:
                        return exc.code
                with patch.object(accounts, "_email_change_proof", side_effect=paused), ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(accounts.confirm_email_change, token)
                    self.assertTrue(acquired.wait(timeout=5))
                    second = pool.submit(competing)
                    self.assertTrue(started.wait(timeout=5))
                    try:
                        with self.assertRaises(FutureTimeout):
                            second.result(timeout=0.1)
                    finally:
                        release.set()
                    self.assertEqual(first.result(timeout=5)[0].email, "new@example.com")
                    self.assertEqual(second.result(timeout=5), "done" if operation == "cancel" else "email_changed")
                # Start the next race from another proven current address.
                self.token, self.user = accounts.login("new@example.com", PASSWORD)
                self.headers = self._bearer(self.token)
                accounts.reset_password(self.user.email, PASSWORD)
                with accounts._database() as db, db:
                    db.execute("UPDATE users SET email='old@example.com' WHERE id=?", (self.user.id,))
                self.token, self.user = accounts.login("old@example.com", PASSWORD)
                self.headers = self._bearer(self.token)

    def test_cancel_and_password_change_winning_first_invalidate_confirmation(self):
        """Both competing transitions must retire proof, not just lose to a confirmation."""
        for operation in ("cancel", "password"):
            with self.subTest(operation=operation):
                self.now.return_value += 86401
                self.assertEqual(self._ask().status_code, 202)
                token = self._change_token()
                if operation == "cancel":
                    accounts.cancel_email_change(self.user)
                else:
                    accounts.change_password(self.user, PASSWORD, "replacement password", keep_token=self.token)
                self._code(self._confirm(token), 400, "email_change_invalid")
                self.assertEqual(accounts.session_user(self.token).email, self.user.email)

    def test_link_cap_survives_cancellation_and_a_fresh_process(self):
        """Resending consumes a persistent budget instead of allowing unlimited mail."""
        self.assertEqual(self._ask().status_code, 202)
        for _ in range(9):
            self.now.return_value += 60
            self.assertEqual(self.client.post("/api/auth/email-change/resend", headers=self.headers).status_code, 202)
        self.now.return_value += 60
        self.client.delete("/api/auth/email-change", headers=self.headers)
        self._code(self._ask(), 429, "email_link_limit")
        script = """import json,sys
from api import accounts
token,stamp=json.load(sys.stdin)
try:
    accounts.request_email_change(accounts.session_user(token, now=stamp), 'later@example.com', 'a sufficiently long password', now=stamp)
except accounts.AccountError as exc:
    print(exc.code)
"""
        result = subprocess.run([sys.executable, "-c", script], input=json.dumps([self.token, self.now.return_value]),
                                text=True, capture_output=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "email_link_limit")

    def test_rejections_preserve_pending_proof_and_both_budgets(self):
        """Bad passwords, invalid destinations and disabled mail must not replace accepted proof."""
        self.assertEqual(self._ask().status_code, 202)
        token = self._change_token()
        self.now.return_value += 60
        for address, extra, status, code in (("bad", {}, 422, "invalid_email"),
                (self.user.email, {}, 422, "email_unchanged"),
                ("different@example.com", {"current_password": "wrong"}, 401, "invalid_credentials")):
            self._code(self._ask(address, **extra), status, code)
        with patch.object(mail, "configured", return_value=False):
            self._code(self._ask(), 503, "mail_unavailable")
        with accounts._database() as db:
            for table in ("email_corrections", "email_change_issuances"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1)
        self.assertEqual(self._confirm(token).status_code, 200)

    def test_wrong_password_lockout_cannot_be_bypassed_with_a_different_target(self):
        """Failed confirmation passwords use the existing sign-in lockout."""
        for _ in range(accounts.LOCKOUT_FAILURES):
            self._code(self._ask("bad", current_password="wrong"), 401, "invalid_credentials")
        response = self._ask()
        self._code(response, 429, "locked")
        self.assertIn("retry-after", response.headers)
        self.assertEqual(self._messages(), [])

    def test_mail_quota_can_fail_only_one_delivery_without_undoing_pending_state(self):
        """The global allowance must report each attempted delivery separately."""
        with patch.dict(os.environ, {"MAIL_PER_DAY": "1"}):
            response = self._ask()
        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.json()["notice_sent"])
        self.assertFalse(response.json()["verification_sent"])
        self.assertEqual(response.json()["pending_email"], "new@example.com")
        self.assertEqual([m["to"] for m in self._messages()], [[self.user.email]])

    def test_confirmation_removes_old_lockout_records_but_preserves_other_accounts(self):
        """The former address/source must not survive a later deletion or affect another account."""
        for email in (self.user.email, "other@example.com"):
            with self.assertRaises(accounts.AccountError):
                accounts.login(email, "wrong", client="fixture-source")
        with accounts._database() as db:
            before = {row["key"]: row["failures"] for row in db.execute("SELECT key, failures FROM login_throttle")}
        old = {f"email:{self.user.email}", f"source:{self.user.email}|fixture-source"}
        self.assertTrue(old <= before.keys())
        self.assertEqual(self._ask().status_code, 202)
        self.assertEqual(self._confirm().status_code, 200)
        with accounts._database() as db:
            after = {row["key"]: row["failures"] for row in db.execute("SELECT key, failures FROM login_throttle")}
        self.assertEqual(after, {key: value for key, value in before.items() if key not in old})

    def test_private_state_and_scanner_page_are_never_cached_even_on_refusal(self):
        """A pending destination or token validation error must not enter shared caches."""
        for path, headers in (("/api/auth/me", self.headers), ("/api/access/check", self.headers),
                              ("/api/auth/email-change/confirm", {}), ("/email-change?token=scanner", {})):
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.headers.get("cache-control"), "no-store", path)
        self.assertEqual(self.client.get("/email-change").status_code, 200)
        self.assertEqual(self.client.get("/email-change").headers["x-robots-tag"], "noindex, nofollow")


if __name__ == "__main__":
    unittest.main()
