"""The privacy and terms page says what the code does, and stays that way.

A privacy page that drifts from the behaviour it describes is worse than
none. These tests tie the periods, provider names and storage claims on the
page to the constants and modules they come from, so a change to the
behaviour that the page does not follow fails here.
"""
from __future__ import annotations

import os
import re
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import access, accounts, mail, notices, papers, receipts, runs
from api.main import app
from api.models import BYOK_PROVIDERS

_ROOT = Path(__file__).resolve().parent.parent
_PAGE = (_ROOT / "web" / "privacy.html").read_text(encoding="utf-8")
_SCRIPT = (_ROOT / "web" / "static" / "js" / "privacy.js").read_text(encoding="utf-8")


class PageIsPublicTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ")
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("ACCOUNTS_DB", "OPERATOR_CONTACT"):
            os.environ.pop(name, None)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_the_page_and_its_facts_are_readable_without_credentials(self):
        with patch.object(access, "ACCESS_CODE", "code-1"), \
                patch.dict("os.environ", {"ACCOUNTS_DB": str(_ROOT / "unused-accounts.sqlite3")}):
            page = self.client.get("/privacy")
            self.assertEqual(page.status_code, 200)
            self.assertIn("text/html", page.headers["content-type"])
            self.assertEqual(self.client.get("/api/site").status_code, 200)
            # ...while the rest of the API still turns an anonymous visitor away.
            self.assertEqual(self.client.get("/api/runs").status_code, 401)

    def test_site_facts_come_from_the_deployment(self):
        with patch.object(runs, "RUN_RETENTION_DAYS", 30), \
                patch.dict("os.environ", {"OPERATOR_CONTACT": "  ops@example.org  "}):
            self.assertEqual(self.client.get("/api/site").json(),
                             {"retention_days": 30, "contact": "ops@example.org", "accounts": False,
                              "signup_open": False, "account_backup_days": None, "mail": False})
        with patch.object(runs, "RUN_RETENTION_DAYS", 0), patch.dict("os.environ", {}):
            os.environ.pop("OPERATOR_CONTACT", None)
            self.assertEqual(self.client.get("/api/site").json(),
                             {"retention_days": None, "contact": None, "accounts": False,
                              "signup_open": False, "account_backup_days": None, "mail": False})

    def test_the_site_facts_say_whether_new_accounts_are_taken(self):
        """The sample reader's link onward reads it here. It sends no credential,
        so the access check, which says the same, would refuse it."""
        with TemporaryDirectory() as folder:
            for mode, takes in (("open", True), ("invite", True), ("closed", False)):
                settings = {"ACCOUNTS_DB": str(Path(folder) / "accounts.sqlite3"), "ACCOUNTS_SIGNUP": mode,
                            "ACCOUNTS_INVITE_CODE": "an-invite-code"}
                with self.subTest(mode=mode), patch.dict("os.environ", settings):
                    facts = self.client.get("/api/site").json()
                    self.assertIs(facts["accounts"], True)
                    self.assertIs(facts["signup_open"], takes)
                    self.assertIs(facts["signup_open"], accounts.signup_open())
        # Without accounts there is nothing to sign up for, whatever the mode says.
        with patch.dict("os.environ", {"ACCOUNTS_SIGNUP": "open"}):
            self.assertIs(self.client.get("/api/site").json()["signup_open"], False)

    def test_the_site_facts_say_whether_this_deployment_sends_email(self):
        # Only a deployment that hands messages to the delivery service: an outbox
        # directory, the development setting, sends nothing to anyone.
        for mode, sends in (("resend", True), ("outbox", False), ("off", False), ("misconfigured", False)):
            with self.subTest(mode=mode), patch.object(mail, "mode", return_value=mode):
                self.assertIs(self.client.get("/api/site").json()["mail"], sends)

    def test_an_overlong_contact_line_is_cut_not_served_whole(self):
        with patch.dict("os.environ", {"OPERATOR_CONTACT": "x" * 5000}):
            self.assertEqual(len(self.client.get("/api/site").json()["contact"]), 300)

    def test_the_gate_links_to_the_page(self):
        index = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertGreaterEqual(index.count('href="/privacy"'), 2)   # the gate footer and the account form


class PageMatchesTheCodeTests(unittest.TestCase):
    def test_both_languages_are_in_the_markup(self):
        self.assertEqual(len(re.findall(r'data-lang-block="en"', _PAGE)), 1)
        self.assertEqual(len(re.findall(r'data-lang-block="zh"', _PAGE)), 1)
        english, chinese = _PAGE.split('data-lang-block="zh"')
        # The same sections on both sides, so one language cannot quietly say less.
        self.assertEqual(english.count("<h2>"), chinese.count("<h2>"))
        self.assertEqual(english.count("<li>"), chinese.count("<li>"))

    def test_the_retention_period_is_never_written_into_the_page(self):
        """It is the deployment's number. The page shows it from /api/site."""
        self.assertEqual(_PAGE.count("data-retention="), 4)          # two per language
        self.assertEqual(_PAGE.count("data-retention-auto"), 2)
        self.assertEqual(len(re.findall(r"<span data-retention-auto hidden>", _PAGE)), 2)
        self.assertIsNone(re.search(r"\b(30|60|90|180|365) (days|天)", _PAGE))
        self.assertIn('fetch("/api/site")', _SCRIPT)
        self.assertIn("site.retention_days === null", _SCRIPT)

    def test_privacy_js_retention_wording_in_both_languages(self):
        """Run privacy.js in Node across loading, error, missing, malformed, integer and null."""
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        assert node, "Node is required; missing execution is not a passing seam"
        contract = Path(__file__).with_name("js") / "privacy_retention_contract.mjs"
        i18n_js = (_ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        for scenario in ("loading", "http_503", "missing", "malformed", "days", "null_forever"):
            with self.subTest(scenario=scenario), TemporaryDirectory() as tmp:
                work = Path(tmp)
                (work / "privacy.js").write_text(_SCRIPT, encoding="utf-8")
                (work / "i18n.js").write_text(i18n_js, encoding="utf-8")
                (work / "input.json").write_text(
                    json.dumps({"html": _PAGE}, ensure_ascii=False), encoding="utf-8"
                )
                result = subprocess.run(
                    [node, str(contract), str(work), scenario],
                    capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"PASS {scenario}", result.stdout)

    def test_the_24_hour_claims_match_the_constants(self):
        self.assertEqual(papers._MAX_AGE_SECONDS, 24 * 3600)         # unused extractions
        self.assertEqual(receipts.RETENTION_SECONDS, 24 * 3600)      # receipts
        self.assertEqual(accounts.VERIFY_SECONDS, 24 * 3600)         # a verification link
        self.assertEqual(accounts.EMAIL_CORRECTION_WINDOW, 24 * 3600)  # address corrections
        self.assertEqual(_PAGE.count("24 hours"), 4)
        self.assertEqual(_PAGE.count("24 小时"), 4)

    def test_every_model_provider_a_visitor_can_choose_is_named(self):
        names = {"deepseek": "DeepSeek", "qwen": "Alibaba Model Studio", "openai": "OpenAI", "anthropic": "Anthropic"}
        self.assertEqual(set(names), set(BYOK_PROVIDERS), "a new provider must be added to the privacy page")
        for name in names.values():
            self.assertIn(name, _PAGE)
        self.assertIn("阿里云百炼", _PAGE)

    def test_the_account_claims_match_the_account_store(self):
        self.assertTrue(accounts.hash_password("a sufficiently long password").startswith("scrypt$"))
        self.assertGreaterEqual(_PAGE.count("scrypt"), 2)

    def test_no_cookies_and_nothing_from_another_site(self):
        for path in list((_ROOT / "api").glob("*.py")) + list((_ROOT / "web" / "static" / "js").glob("*.js")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("set_cookie", text, path.name)
            self.assertNotIn("document.cookie", text, path.name)
        self.assertNotIn("<script src=\"http", _PAGE)
        # Every <link> that makes the browser fetch something fetches it from
        # this site. The canonical link is the one that fetches nothing: it
        # states the page's own public address for a search engine, and is
        # held to that address by tests/test_search_indexing.py.
        self.assertEqual(re.findall(r'<link(?! rel="canonical" href="https://academic-agent\.cc/privacy">)[^>]+href="(?!/static/)', _PAGE), [])
        self.assertEqual(_PAGE.count('<link rel="canonical"'), 1)

    def test_the_contact_line_is_written_as_text_not_markup(self):
        self.assertIn("node.textContent = site.contact.trim()", _SCRIPT)
        self.assertNotIn("innerHTML", _SCRIPT)


def _between(text: str, start: str, end: str) -> str:
    """The part of `text` from `start` up to the next `end`."""
    begin = text.index(start)
    return text[begin:text.index(end, begin + len(start))]


class EmailAndAccountClaimsTests(unittest.TestCase):
    """Until 2026-11-13 the page said the address "is not verified and no email
    is ever sent to it", and that an account was an email, a hash and "nothing
    else". It was written on 5 November. Verification, password reset and the
    finish notice arrived on the 7th and 8th, each with its own tests, and the
    one test here that should have noticed looked for `smtplib` in the account
    store, which sends through an HTTPS API. So the page went on saying it for
    a week on a deployment that was sending all three."""

    def setUp(self):
        self.english, self.chinese = _PAGE.split('data-lang-block="zh"')
        self.email_en = _between(self.english, "<h3>Email sent to you</h3>", "<h3>")
        self.email_zh = _between(self.chinese, "<h3>发给你的邮件</h3>", "<h3>")
        self.controls_en = _between(self.english, "<h2>Your controls</h2>", "</ul>")
        self.controls_zh = _between(self.chinese, "<h2>你可以做的</h2>", "</ul>")

    def test_the_page_no_longer_says_what_stopped_being_true(self):
        for phrase in ("no email is ever sent", "The email is not verified", "Nothing else about you is collected",
                       "不会向它发送任何邮件", "邮箱不做验证", "不收集关于你的其他信息"):
            self.assertNotIn(phrase, _PAGE)

    def test_an_unverified_address_is_not_said_to_preview_a_plan(self):
        """The page asks for a verified address before the preview, not only
        before the start. Until 2026-12-27 this page said otherwise."""
        for stale in ("save keys and preview a plan", "保存密钥和预览计划"):
            self.assertNotIn(stale, _PAGE)
        self.assertIn("the page does not preview a plan or start a paid operation", self.email_en)
        self.assertIn("页面不会预览计划，也不会发起付费操作", self.email_zh)

    def test_the_number_of_address_corrections_is_the_codes(self):
        self.assertEqual(accounts.EMAIL_CORRECTIONS_PER_DAY, 3, "another number must be written on the privacy page")
        self.assertIn("up to three times in 24 hours", self.controls_en)
        self.assertIn("24 小时内最多更正三次", self.controls_zh)

    def test_the_download_of_everything_is_named_as_its_button_is(self):
        strings = (_ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        english, chinese = re.findall(r'^    account_export: "(.+)",$', strings, re.MULTILINE)
        self.assertIn(f"“{english}”", self.controls_en)
        self.assertIn(f'"{chinese}"', self.controls_zh)

    def test_both_kinds_of_run_that_get_no_notice_are_named(self):
        self.assertEqual(runs._STOPPED_STATES - set(notices.ANNOUNCED), {"cancelled", "timeout"},
                         "a run that ends without a notice must be named on the privacy page")
        self.assertIn("nothing is sent for a run you cancel or one that reaches its time limit", self.controls_en)
        self.assertIn("你自己取消的运行和达到时间上限的运行不会发", self.controls_zh)

    def test_every_kind_of_message_the_code_can_send_is_described(self):
        builders = sorted(name for name in vars(mail) if name.endswith("_message") and not name.startswith("_"))
        self.assertEqual(builders, ["email_change_message", "email_change_notice_message", "reset_message", "run_notice_message", "verification_message"],
                         "a new kind of email must be described on the privacy page")
        senders = {path.name for path in (_ROOT / "api").glob("*.py")
                   if path.name != "mail.py" and "mail.send(" in path.read_text(encoding="utf-8")}
        self.assertEqual(senders, {"main.py", "notices.py"}, "a new place that sends email must be described too")
        self.assertIn("sends only the following account messages", self.email_en)
        for words in ("verify the address", "choose a new password", "completes or fails"):
            self.assertIn(words, self.email_en)
        self.assertIn("只发送以下账号邮件", self.email_zh)
        for words in ("验证邮箱", "设置新密码", "完成或失败"):
            self.assertIn(words, self.email_zh)

    def test_pending_mailbox_and_limit_records_are_disclosed_in_both_languages(self):
        """Pending addresses are stored separately from address-free limit records."""
        for words in ("candidate address", "no invite code or code hash", "ten-link", "do not disclose the new address"):
            self.assertIn(words, self.english)
        for words in ("待确认记录保存新邮箱", "不保存邀请码或其哈希", "每天十次", "不透露新邮箱"):
            self.assertIn(words, self.chinese)
        self.assertEqual(accounts.EMAIL_CHANGE_LINKS_PER_DAY, 10)

    def test_the_link_lifetimes_are_the_codes(self):
        self.assertEqual(accounts.VERIFY_SECONDS, 24 * 3600)
        self.assertEqual(accounts.RESET_SECONDS, 60 * 60)
        self.assertIn("24 hours", self.email_en)
        self.assertIn("60 minutes", self.email_en)
        self.assertIn("24 小时", self.email_zh)
        self.assertIn("60 分钟", self.email_zh)

    def test_the_finish_notice_carries_what_the_page_says_and_is_off_until_asked_for(self):
        subject, text, html_body = mail.run_notice_message("https://example.org/run/abc", topic="perovskite cells",
                                                           state="completed")
        for part in (text, html_body):
            self.assertIn("perovskite cells", part)
            self.assertIn("https://example.org/run/abc", part)
        self.assertNotIn("perovskite", subject, "the topic is in the message, not in its subject line")
        self.assertIs(accounts.User(id=1, email="a@example.org").notify_done, False)
        self.assertIn("its topic and its link", self.email_en)
        self.assertIn("only if you turn it on", self.email_en)
        self.assertIn("主题和链接", self.email_zh)
        self.assertIn("只有在你打开", self.email_zh)

    def test_the_other_two_messages_carry_a_link_and_nothing_about_the_person(self):
        for build in (mail.verification_message, mail.reset_message):
            subject, text, html_body = build("https://example.org/verify?token=abc")
            self.assertIn("https://example.org/verify?token=abc", text)
            self.assertNotIn("@", subject + text.replace("https://example.org/verify?token=abc", ""))

    def test_the_delivery_service_is_named_among_those_who_see_content(self):
        self.assertEqual(mail.RESEND_HOST, "api.resend.com", "another delivery service must be named on the privacy page")
        for block, heading, words in (
            (self.english, "<h2>Who else sees your content</h2>", ("Resend", "your email address", "topic", "opens the report")),
            (self.chinese, "<h2>还有谁会看到你的内容</h2>", ("Resend", "你的邮箱地址", "主题", "可以打开报告")),
        ):
            who = _between(block, heading, "<h2>")
            for word in words:
                self.assertIn(word, who)

    def test_links_are_kept_as_hashes_as_the_page_says(self):
        self.assertIn("token_hash TEXT PRIMARY KEY", accounts._SCHEMA)
        self.assertNotRegex(accounts._SCHEMA, r"\btoken TEXT")
        self.assertIn("only as hashes", self.email_en)
        self.assertIn("只保存哈希", self.email_zh)

    def test_what_the_account_store_keeps_is_what_the_page_lists(self):
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"ACCOUNTS_DB": str(Path(folder) / "a.sqlite3")}):
            with accounts._database():
                pass
            with sqlite3.connect(Path(folder) / "a.sqlite3") as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                          if not row[0].startswith("sqlite_")}
                columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
            db.close()
        self.assertEqual(tables, {"users", "sessions", "login_throttle", "email_tokens", "trial_days", "account_keys", "account_tokens", "account_webhooks", "email_corrections", "pending_email_changes", "email_change_issuances"},
                         "a new table in the account store must be described on the privacy page")
        self.assertEqual(columns, {"id", "email", "password_hash", "created_at", "disabled", "verified_at", "notify_done",
                                   "trial_used"},
                         "a new fact kept about an account must be described on the privacy page")
        account_en = _between(self.english, "<h3>Your account</h3>", "<h3>")
        for words in ("when the account was created", "when its address was verified", "finish notice",
                      "free trial assessments it has used", "disabled the account",
                      "when you corrected an unverified email address",
                      "Where this deployment offers access tokens",
                      "The token is shown once and never written down.",
                      "a web address that is told when your assessments end", "an encrypted signing secret",
                      "when it was last tried and with what result", "whoever runs that address can read the report"):
            self.assertIn(words, account_en)
        account_zh = _between(self.chinese, "<h3>你的账号</h3>", "<h3>")
        for words in ("账号的创建时间", "邮箱通过验证的时间", "结束通知", "免费试用评估", "停用",
                      "更正未验证邮箱的时间", "如果本部署提供访问令牌", "令牌本身只显示一次，不会写下来。",
                      "在评估结束时接收通知的网址", "加密的签名密钥", "最近一次发送的时间和结果", "管理这个网址的人可以读到报告"):
            self.assertIn(words, account_zh)

    def test_saved_api_keys_are_described_as_what_they_are(self):
        """The page said "Your API keys are never stored on this server" until
        2026-11-15. They are now saved with the account, sealed; what the page
        says about that is held to what the store keeps."""
        with TemporaryDirectory() as folder, patch.dict("os.environ", {"ACCOUNTS_DB": str(Path(folder) / "a.sqlite3")}):
            with accounts._database():
                pass
            db = sqlite3.connect(Path(folder) / "a.sqlite3")
            try:
                columns = [row[1] for row in db.execute("PRAGMA table_info(account_keys)")]
            finally:
                db.close()
        self.assertEqual(columns, ["user_id", "sealed", "updated_at"],
                         "anything kept about saved keys beyond one sealed record must be described on the page")
        keys_en = _between(self.english, "<h3>Your API keys</h3>", "<h3>")
        for words in ("saved with your account unless you untick", "one encrypted record",
                      "nothing about them can be read in the account store",
                      "kept apart from the account store and is not part of its recovery copies",
                      "never sent back to your browser", "the last four characters of each key",
                      "replace or remove them", "deleting your account removes them",
                      "restored from a recovery copy, saved keys are cleared"):
            self.assertIn(words, keys_en)
        keys_zh = _between(self.chinese, "<h3>你的 API Key</h3>", "<h3>")
        for words in ("除非你取消勾选", "一条加密记录", "账号库里读不出其中任何内容", "与账号库分开存放",
                      "不会再发回你的浏览器", "最后四位", "更换或删除", "注销账号会一并删除", "保存的密钥会被清除"):
            self.assertIn(words, keys_zh)
        # Nothing on the page still says keys are never stored, or that the browser keeps a copy.
        for stale in ("never stored on this server", "不会保存在本服务器上", "or any database", "或任何数据库",
                      "Remember these keys on this device", "在这台设备上记住这些密钥", "kept in local storage, unencrypted"):
            self.assertNotIn(stale, _PAGE, stale)
        self.assertIn("Your API keys in readable form", _between(self.english, "<h2>What is never stored</h2>", "<h2>"))
        self.assertIn("可读形式的 API Key", _between(self.chinese, "<h2>从不保存什么</h2>", "<h2>"))
        # The page's name for the box is the box's.
        strings = (Path(__file__).resolve().parents[1] / "web/static/js/i18n.js").read_text(encoding="utf-8")
        self.assertIn('byok_to_account: "Save these keys to my account"', strings)
        self.assertIn('byok_to_account: "把这些 API Key 保存到我的账号"', strings)
        self.assertEqual(_PAGE.count("Save these keys to my account"), 2)
        self.assertEqual(_PAGE.count("把这些 API Key 保存到我的账号"), 2)

    def test_wrong_passwords_are_counted_against_the_network_address_and_the_page_says_so(self):
        keys = [key for key, _ in accounts._throttle_keys("a@example.org", "203.0.113.9")]
        self.assertTrue(any("203.0.113.9" in key for key in keys))
        self.assertTrue(all("a@example.org" in key for key in keys))
        self.assertIn("counted against the email address tried and the network address they came from",
                      _between(self.english, "<h3>Your account</h3>", "<h3>"))
        self.assertIn("按所尝试的邮箱和请求来源的网络地址计数", _between(self.chinese, "<h3>你的账号</h3>", "<h3>"))

    def test_the_page_says_which_case_this_deployment_is_only_from_its_facts(self):
        for value in ("on", "off"):
            spans = re.findall(rf'<span data-mail="{value}"( hidden)?>', _PAGE)
            self.assertEqual(spans, [" hidden", " hidden"], f"one per language, hidden until /api/site answers ({value})")
        self.assertIn("site.mail", _SCRIPT)
        self.assertIn("node.dataset.mail", _SCRIPT)

    def test_both_languages_carry_the_same_date(self):
        english = re.search(r"Last updated (\d+) (\w+) (\d{4})\.", self.english)
        chinese = re.search(r"最近更新：(\d{4}) 年 (\d+) 月 (\d+) 日。", self.chinese)
        self.assertIsNotNone(english)
        self.assertIsNotNone(chinese)
        months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                  "November", "December"]
        self.assertEqual((int(english[3]), months.index(english[2]) + 1, int(english[1])),
                         (int(chinese[1]), int(chinese[2]), int(chinese[3])))
        self.assertGreaterEqual((int(english[3]), months.index(english[2]) + 1, int(english[1])), (2026, 11, 13))


class BrowserStorageClaimsTests(unittest.TestCase):
    # api.js credentialSlot writes whichever key its callers pass in.
    _SLOT_HELPER_WRITE = ("api.js", "storage", "key")
    _CLAIMS = {
        "ui-language": ("your language choice", "语言选择"),
        "session-token": ("your sign-in session", "登录会话"),
        "signed-out": ("a signal in local storage to clear the same sign-in from other tabs of this browser",
                       "一个本地存储信号，用来清除本浏览器其他标签页中的同一登录"),
        "byok-remember-off": ("that choice is remembered in local storage as a mark that holds no key",
                              "这个选择会记在本地存储里，只是一个不含密钥的标记"),
        "aca-theme": ("the light or dark theme if you chose one", "你选过的浅色或深色主题"),
        "sidebar-collapsed": ("whether the sidebar is collapsed", "侧栏是否收起"),
        "aca-shortcut-n": ("whether the N shortcut is on", "N 快捷键是否开启"),
        "access-code": ("where a deployment uses access codes, the code you entered", "在使用访问码的部署上你输入的访问码"),
        "byok-credentials": ("API keys you chose not to save", "你选择不保存的 API Key"),
        "byok-runs": ("if you use the service with keys alone and no account, the list of assessments you started "
                      "in that tab, with their topics", "如果你只用密钥、没有账号，还有你在这个标签页里发起的评估列表及其主题"),
        "paid-receipt-keys-v1": ("a random code for each operation you started whose reply has not arrived",
                                 "你发起后尚未收到回复的每项操作的一个随机代码"),
        "paid-request-unconfirmed-v1": ("a mark that there is one, so that a lost reply can be found again",
                                        "表示存在这种操作的标记，用于找回丢失的回复"),
        "viewer-notice-hidden": ("that you closed the sign-in notice on a shared assessment",
                                 "你关闭过共享评估上的登录提示这一选择"),
        "composer-draft": ("your unsent new-assessment form (topic, report language, scoring profile, decision context "
                           "and whether a paper was attached, never the paper file itself), tied to the signed-in "
                           "account and cleared when an assessment starts, when you sign out, when another account "
                           "signs in or when you close the tab",
                           "你尚未提交的新评估表单（课题、报告语言、评分领域、决策场景以及是否附带过论文，不含论文文件本身），绑定到当前登录账号，并在评估开始、退出登录、切换其他账号或关闭标签页时清除"),
        "form-link": ("the topic you typed in the box on the home page, until the form is filled in after you "
                      "sign in or register in that tab; and the values of a link that fills in the new-assessment "
                      "form while signed out — the topic, the report language, the scoring profile, and the "
                      "decision context's asset description, target application, decision owner and decision "
                      "type — until the form is filled in after you sign in or register in that tab",
                      "你在首页输入框里输入的课题，直到你在这个标签页登录或注册、表单填好为止；以及你在未登录时打开"
                      "用来填写新评估表单的链接带来的内容——课题、报告语言、评分领域，以及决策场景中的资产或科研成果、"
                      "目标应用、决策负责人和待作决策——直到你在这个标签页登录或注册、表单填好为止"),
    }

    # Every value a form link carries, in the words the page uses for it: what a
    # link keeps in this tab is declared value by value, not called "the link's
    # values" in one breath (review of #1857 — the topic was added and the rest
    # stopped being named).
    _FORM_LINK_VALUES = {
        "topic": ("the topic", "课题"),
        "language": ("the report language", "报告语言"),
        "profile": ("the scoring profile", "评分领域"),
        "asset_description": ("asset description", "资产或科研成果"),
        "target_application": ("target application", "目标应用"),
        "decision_owner": ("decision owner", "决策负责人"),
        "decision_type": ("decision type", "待作决策"),
    }

    def setUp(self):
        self.english, self.chinese = _PAGE.split('data-lang-block="zh"')
        self.browser_en = _between(self.english, "<h2>Your browser</h2>", "<h2>")
        self.browser_zh = _between(self.chinese, "<h2>你的浏览器</h2>", "<h2>")

    def test_every_browser_storage_key_written_by_a_script_is_on_the_page(self):
        js_root = _ROOT / "web" / "static" / "js"
        scripts = sorted(js_root.rglob("*.js"))
        self.assertTrue(scripts, f"no JavaScript files found under {js_root}")
        found, unresolved = set(), []
        for path in scripts:
            rel = path.relative_to(js_root).as_posix()
            text = path.read_text(encoding="utf-8")
            consts = {n: v for n, _, v in re.findall(
                r'\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*(["\'])([^"\'\\]*)\2(?=\s*(?:[;,]|//|/\*|$))', text, re.M)}
            args = [arg.strip() for rcv, arg in re.findall(r"(\w+)?\.setItem\(\s*([^,)]*)", text)
                    if (rel, rcv, arg.strip()) != self._SLOT_HELPER_WRITE]
            args += [arg.strip() for _, arg in re.findall(
                r'\bcredentialSlot\(\s*(["\'])(?:localStorage|sessionStorage)\1\s*,\s*([^,)]*)', text)]
            for arg in args:
                lit = re.fullmatch(r'(["\'])([^"\'\\]*)\1', arg)
                key = lit[2] if lit else consts.get(arg)
                if key is None:
                    unresolved.append(f"{rel}: {arg}")
                else:
                    found.add(key)
        self.assertEqual(unresolved, [], f"unresolved storage keys: {unresolved}")
        expected = set(self._CLAIMS)
        extra, missing = sorted(found - expected), sorted(expected - found)
        self.assertEqual(found, expected, f"unlisted: {extra}; not written: {missing}")
        for key, (english, chinese) in self._CLAIMS.items():
            self.assertIn(english, self.browser_en, key)
            self.assertIn(chinese, self.browser_zh, key)

    def test_every_value_a_form_link_carries_is_declared_in_both_languages(self):
        """A value form_link.js reads is a value the page has to name.

        The storage-key check above only sees the key. The page said "the values
        of that link" until #1857 added the topic typed on the home page and the
        rest of the values stopped being named, so each one is held here against
        the list the script actually reads."""
        source = (_ROOT / "web" / "static" / "js" / "form_link.js").read_text(encoding="utf-8")
        listed = re.search(r"const NAMES = \[(.*?)\];", source, re.S)
        self.assertIsNotNone(listed, "form_link.js still names the values it reads")
        carried = re.findall(r'"([a-z_]+)"', listed[1])
        self.assertEqual(sorted(carried), sorted(self._FORM_LINK_VALUES),
                         "a value a link reads was added or removed: name it on the page too")
        for name in carried:
            english, chinese = self._FORM_LINK_VALUES[name]
            self.assertIn(english, self.browser_en, name)
            self.assertIn(chinese, self.browser_zh, name)


if __name__ == "__main__":
    unittest.main()
