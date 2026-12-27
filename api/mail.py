"""Outbound email: the one way the service reaches a person who is not on the page.

The service sends email for exactly one reason so far: to prove that whoever
created an account can read the address they typed. Nothing else is sent, and
nothing is sent to anyone who did not just ask for it.

Delivery goes through Resend's HTTPS API (https://resend.com/docs/api-reference/emails/send-email)
with the standard library's connection, for the same reason the alert robots
do: the key is a secret, and a client that logs each request's details would
write it into the service log. The API key travels in one header and is
never part of any message this module produces.

Two settings choose where mail goes; set exactly one of them:

- `MAIL_RESEND_API_KEY`: a Resend sending key for the domain `MAIL_FROM` is
  on. Production.
- `MAIL_OUTBOX`: a directory. Each message is written there as a JSON file
  instead of being sent. Development, where the link in the message is
  opened by hand.

Both need `MAIL_FROM` (the sender, `Name <address>` or a bare address) and
`PUBLIC_URL` (where this deployment is reached, for the links in messages;
read from configuration and never from a request's Host header, since the
link in an email must not be something a request can choose). With neither
setting, mail is `off`: accounts are created verified, as before there was
mail. With a setting that cannot be used, mail is `misconfigured`, which
`/health` shows and which behaves as `off` for accounts.

`MAIL_PER_DAY` (default 100, Resend's free allowance) caps what the
deployment sends in a UTC day, counted in memory like the sign-up caps:
one replica, and a restart forgets, which errs toward sending.
"""
from __future__ import annotations

import html
import http.client
import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Lock

_LOGGER = logging.getLogger(__name__)

RESEND_HOST = "api.resend.com"
_TIMEOUT_SECONDS = 10.0
_REPLY_LIMIT = 4096
_ADDRESS = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
_SENDER = re.compile(r"^(?:(?P<name>[^<>]{1,80})\s*)?<(?P<address>[^<>\s]+)>$")
_SETTINGS = "MAIL_RESEND_API_KEY or MAIL_OUTBOX"

_LOCK = Lock()
_sent_today: list[float] = []
_last_sent_at: float | None = None
_last_failed_at: float | None = None


class MailError(Exception):
    """A message that was not delivered. Its text never names the key or the address."""


# ── Configuration ──────────────────────────────────────────────────────────

def _setting(name: str) -> str:
    return (os.getenv(name) or "").strip()


def sender() -> str | None:
    """`MAIL_FROM` as given, when it is an address or `Name <address>`; otherwise None."""
    value = " ".join(_setting("MAIL_FROM").split())
    if _ADDRESS.fullmatch(value):
        return value
    match = _SENDER.fullmatch(value)
    if match and _ADDRESS.fullmatch(match["address"]):
        return value
    return None


def public_url() -> str | None:
    """`PUBLIC_URL` without its trailing slash, when it is an http(s) origin; otherwise None."""
    value = _setting("PUBLIC_URL").rstrip("/")
    if re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::\d{1,5})?", value):
        return value
    return None


def per_day() -> int:
    try:
        value = int(_setting("MAIL_PER_DAY") or 100)
    except ValueError:
        return 100
    return max(value, 0)


def mode() -> str:
    """off, resend, outbox or misconfigured."""
    key, outbox = _setting("MAIL_RESEND_API_KEY"), _setting("MAIL_OUTBOX")
    if not key and not outbox:
        return "off"
    if (key and outbox) or sender() is None or public_url() is None:
        return "misconfigured"
    return "resend" if key else "outbox"


def configured() -> bool:
    """Mail can be sent: accounts then start unverified and are sent a link."""
    return mode() in ("resend", "outbox")


def reset() -> None:
    """Forget the day's count and the last outcome; tests."""
    global _last_sent_at, _last_failed_at
    with _LOCK:
        _sent_today.clear()
        _last_sent_at = _last_failed_at = None


# ── Messages ───────────────────────────────────────────────────────────────

def _service_host() -> str:
    url = public_url() or ""
    return url.split("://", 1)[-1]


def mark_url() -> str | None:
    """The brand mark as a PNG on the public URL; mail clients do not all show SVG."""
    base = public_url()
    return f"{base}/static/brand/aca-mark.png" if base else None


def verification_message(link: str, *, hours: int = 24) -> tuple[str, str, str]:
    """(subject, text, html) of the email that proves an address, in both languages.

    The link is the whole content: no name, no greeting, nothing that would
    make a forwarded copy say anything about the person. The two languages
    are both there because the service does not know which one the reader
    uses before they have signed in.

    The HTML is the page's light theme written out by hand (web/static/css/
    tokens.css): mail clients honour inline styles on tables and little
    else, so the colours are literal here and the layout is tables. It asks
    to stay light, since a client's dark-mode inversion of a hand-coloured
    message is worse than a light message in a dark inbox.
    """
    host = _service_host()
    subject = f"验证邮箱 / Verify your email · {host}" if host else "验证邮箱 / Verify your email"
    text = (
        f"{_WORDMARK} · {host}\n\n"
        f"验证你的邮箱 / Verify your email\n\n"
        f"你在 {host} 创建了账号。点击下面的链接验证这个邮箱，之后就可以开始评估。"
        f"链接 {hours} 小时内有效，只能使用一次。\n"
        f"{link}\n\n"
        f"You created an account at {host}. Open the link to verify this address and start "
        f"assessments; it works once, for {hours} hours.\n"
        f"{link}\n\n"
        f"如果不是你创建的，忽略这封邮件即可，不会有任何事情发生。\n"
        f"If this was not you, ignore this message and nothing will happen.\n\n"
        f"— {host} · 自动发送，请勿回复 / Automated message, do not reply\n"
    )
    return subject, text, _verification_html(link, host=host, hours=hours)


def reset_message(link: str, *, minutes: int = 60) -> tuple[str, str, str]:
    """(subject, text, html) of the email that lets an account choose a new password.

    The same card as the verification message, and as silent about the
    person: the link in both languages and the fact that someone asked.
    Anyone can type an address into the form, so the message says plainly
    that ignoring it changes nothing. The password it would replace is not
    in it, and nothing else an inbox thief could use without the link.
    """
    host = _service_host()
    subject = f"重置密码 / Reset your password · {host}" if host else "重置密码 / Reset your password"
    text = (
        f"{_WORDMARK} · {host}\n\n"
        f"重置密码 / Reset your password\n\n"
        f"有人为 {host} 上使用这个邮箱的账号申请了重置密码。点击下面的链接设置新密码。"
        f"链接 {minutes} 分钟内有效，只能使用一次。\n"
        f"{link}\n\n"
        f"Someone asked to reset the password of the account at {host} that uses this address. "
        f"Open the link to choose a new one; it works once, for {minutes} minutes.\n"
        f"{link}\n\n"
        f"如果不是你申请的，忽略这封邮件即可，密码不会改变。\n"
        f"If this was not you, ignore this message and the password stays as it is.\n\n"
        f"— {host} · 自动发送，请勿回复 / Automated message, do not reply\n"
    )
    html_body = _card_html(
        link, host=host, title=("重置密码", "Reset your password"),
        body=(f"有人为 {{host}} 上使用这个邮箱的账号申请了重置密码。点击下面的按钮设置新密码。"
              f"链接 {minutes} 分钟内有效，只能使用一次。",
              f"Someone asked to reset the password of the account at {{host}} that uses this address. "
              f"Open the link to choose a new one; it works once, for {minutes} minutes."),
        button=("设置新密码","Set a new password"),
        note=("如果不是你申请的，忽略这封邮件即可，密码不会改变。",
              "If this was not you, ignore this message and the password stays as it is."))
    return subject, text, html_body


def email_change_message(link: str) -> tuple[str, str, str]:
    """Proof goes only to the candidate mailbox; opening the page changes nothing."""
    host = _service_host()
    title = ("确认更换邮箱", "Confirm email change")
    body = ("有人要求将 {host} 上的账号改用这个邮箱。链接 24 小时内有效，只能使用一次。打开页面后，请明确确认；确认前原邮箱仍在使用。",
            "Someone asked to use this email for an account at {host}. The link works once, for 24 hours. "
            "Open the page and explicitly confirm; the old address stays active until then.")
    note = ("如果不是你申请的，忽略这封邮件即可，不会更改邮箱。", "If this was not you, ignore this message; nothing changes.")
    text = f"{title[0]} / {title[1]}\n\n{body[0].replace('{host}', host)}\n{body[1].replace('{host}', host)}\n{link}\n\n{note[0]}\n{note[1]}"
    return (f"{title[0]} / {title[1]} · {host}", text,
            _card_html(link, host=host, title=title, body=body, button=("查看并确认", "Review and confirm"), note=note))


def email_change_notice_message(link: str, *, completed: bool, contact: str | None) -> tuple[str, str, str]:
    """Notify the old mailbox without disclosing the replacement address."""
    host = _service_host()
    if completed:
        title = ("账号邮箱已更换", "Account email changed")
        body = ("你在 {host} 上的账号已更换邮箱，所有设备都已退出登录。",
                "Your account at {host} now uses a different email address. All sessions have ended.")
        operator = contact or "the operator of this service / 本站运营者"
        note = (f"如果不是你操作的，请联系：{operator}。", f"If this was not you, contact {operator}.")
    else:
        title = ("有人申请更换账号邮箱", "Account email change requested")
        body = ("有人申请更换你在 {host} 上的账号邮箱。目前仍使用这个邮箱，直到新邮箱通过确认。",
                "Someone asked to change your account email at {host}. This address stays active until the new mailbox is confirmed.")
        note = ("如果不是你申请的，请登录，在账号面板取消更换，然后修改密码。",
                "If this was not you, sign in, drop the change in the Account panel and change the password.")
    text = f"{title[0]} / {title[1]}\n\n{body[0].replace('{host}', host)}\n{body[1].replace('{host}', host)}\n{link}\n\n{note[0]}\n{note[1]}"
    return (f"{title[0]} / {title[1]} · {host}", text,
            _card_html(link, host=host, title=title, body=body, button=("打开网站", "Open the site"),
                       note=tuple(html.escape(p) for p in note)))


def run_notice_message(link: str, *, topic: str, state: str, minutes: int | None = None,
                       cause: str | None = None) -> tuple[str, str, str]:
    """(subject, text, html) telling an account that one of its runs has ended.

    The topic is the account's own words, cut to a line and escaped for the
    card; the link is the run's capability, sent to the account's address
    and nowhere else. A finished run gets the report; a failed one gets the
    run page, which says why and offers the checkpoint. For a run that a
    restart of the server stopped (`cause`) the message says so itself. The
    last line says how to stop these, since an opt-in that cannot be undone
    from the message is a complaint waiting to happen.
    """
    host = _service_host()
    shown = " ".join(topic.split()) or "—"
    if len(shown) > 120:
        shown = shown[:119] + "…"
    took_zh = f"，用时约 {minutes} 分钟" if minutes else ""
    took_en = f" after about {minutes} minutes" if minutes else ""
    if state == "completed":
        title = ("评估完成", "Assessment finished")
        subject = f"评估完成 / Assessment finished · {host}" if host else "评估完成 / Assessment finished"
        body_zh = f"你在 {{host}} 发起的评估「{{topic}}」已完成{took_zh}。点击下面的按钮查看报告。"
        body_en = f"Your assessment at {{host}}, “{{topic}}”, has finished{took_en}. Open the report below."
        button = ("查看报告","Open the report")
    else:
        title = ("评估未完成", "Assessment did not finish")
        subject = f"评估未完成 / Assessment did not finish · {host}" if host else "评估未完成 / Assessment did not finish"
        if cause == "server_restart":
            body_zh = ("你在 {host} 发起的评估「{topic}」未能完成：运行期间服务器重启，这次运行被中断。"
                       "这不是你的题目或 Key 的问题。如果有检查点，可以在运行页续跑。")
            body_en = ("Your assessment at {host}, “{topic}”, did not finish: the server restarted while it was "
                       "going, which stopped it. Your topic and keys did not cause this. Where there is a "
                       "checkpoint, you can resume the run from its page.")
        else:
            body_zh = f"你在 {{host}} 发起的评估「{{topic}}」未能完成{took_zh}。打开运行页可以看到原因；如果有检查点，可以从那里续跑。"
            body_en = (f"Your assessment at {{host}}, “{{topic}}”, did not finish{took_en}. The run page says why; "
                       "where there is a checkpoint, it can resume from there.")
        button = ("查看运行", "Open the run")
    note = ("不想再收到这类邮件？在账号面板里关掉“评估结束后发邮件给我”即可。",
            "To stop these messages, turn off the notice in the Account panel.")
    plain = lambda paragraph: paragraph.replace("{host}", host).replace("{topic}", shown)  # noqa: E731
    text = (
        f"{_WORDMARK} · {host}\n\n"
        f"{title[0]} / {title[1]}\n\n"
        f"{plain(body_zh)}\n"
        f"{link}\n\n"
        f"{plain(body_en)}\n"
        f"{link}\n\n"
        f"{note[0]}\n{note[1]}\n\n"
        f"— {host} · 自动发送，请勿回复 / Automated message, do not reply\n"
    )
    safe_topic = f'<span lang="">{html.escape(shown)}</span>'
    html_body = _card_html(link, host=host, title=title,
                           body=(body_zh.replace("{topic}", safe_topic), body_en.replace("{topic}", safe_topic)),
                           button=button, note=note)
    return subject, text, html_body


_WORDMARK = "Academic Commercialization Assessment"
_SANS = ("-apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, Roboto, 'Helvetica Neue', Arial, "
         "'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif")
_SERIF = ("'Iowan Old Style', Charter, 'Bitstream Charter', 'Palatino Linotype', Palatino, Georgia, "
          "'Songti SC', SimSun, serif")
# The page's light palette, by hand: tokens.css names these --bg-base, --bg-raised,
# --border-default (flattened), --text-primary/secondary/tertiary and --accent.
_BG, _CARD, _LINE = "#f5f3ee", "#fdfcf9", "#e3dfd6"
_INK, _INK2, _INK3, _ACCENT = "#1d1b18", "#4a463f", "#6e6962", "#0f6b66"


def _verification_html(link: str, *, host: str, hours: int) -> str:
    return _card_html(
        link, host=host, title=("验证你的邮箱", "Verify your email"),
        body=(f"你在 {{host}} 创建了账号。点击下面的按钮验证这个邮箱，之后就可以开始评估。链接 {hours} 小时内有效，只能使用一次。",
              f"You created an account at {{host}}. Open the link to verify this address and start assessments; "
              f"it works once, for {hours} hours."),
        button=("验证邮箱", "Verify email"),
        note=("如果不是你创建的，忽略这封邮件即可，不会有任何事情发生。",
              "If this was not you, ignore this message and nothing will happen."))


def _card_html(link: str, *, host: str, title: tuple[str, str], body: tuple[str, str], button: tuple[str, str],
               note: tuple[str, str]) -> str:
    """One card, two languages: wordmark, title, a paragraph each, the button, the
    address as text for a client that drops links, and the note for the reader
    who did not ask. `{host}` in a paragraph becomes the deployment's host in
    bold; the paragraphs are this module's own words, the host is escaped."""
    safe_link, safe_host = html.escape(link, quote=True), html.escape(host)
    strong_host = f'<strong lang="" style="color:{_INK};font-weight:600;">{safe_host}</strong>'
    body_zh, body_en = (paragraph.replace("{host}", strong_host) for paragraph in body)
    mark = mark_url()
    mark_cell = (f'<td style="padding-right:10px;vertical-align:middle;"><img src="{html.escape(mark, quote=True)}" '
                 f'width="28" height="28" alt="" style="display:block;width:28px;height:28px;border-radius:7px;"></td>'
                 if mark else "")
    cell = f"padding:0 32px;font-family:{_SANS};"
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">'
        f'<title lang="en">{html.escape(_WORDMARK)}</title></head>'
        f'<body style="margin:0;padding:0;background:{_BG};">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{_BG};">'
        '<tr><td align="center" style="padding:32px 16px;">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="max-width:520px;background:{_CARD};border:1px solid {_LINE};border-radius:16px;">'
        # Wordmark
        f'<tr><td style="{cell}padding-top:28px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'{mark_cell}<td lang="en" style="font-family:{_SANS};font-size:14px;font-weight:600;color:{_INK};'
        f'letter-spacing:-0.01em;vertical-align:middle;">{html.escape(_WORDMARK)}</td>'
        "</tr></table></td></tr>"
        # Title
        f'<tr><td style="padding:28px 32px 0;font-family:{_SERIF};font-size:26px;font-weight:600;color:{_INK};'
        f'letter-spacing:-0.018em;line-height:1.25;">{title[0]}'
        f'<br><span lang="en" style="font-size:19px;font-weight:500;color:{_INK2};">{title[1]}</span></td></tr>'
        # Body
        f'<tr><td style="{cell}padding-top:18px;font-size:15px;line-height:1.65;color:{_INK2};">{body_zh}</td></tr>'
        f'<tr><td lang="en" style="{cell}padding-top:10px;font-size:15px;line-height:1.65;color:{_INK2};">{body_en}</td></tr>'
        # Button
        f'<tr><td style="{cell}padding-top:26px;">'
        f'<a href="{safe_link}" style="display:inline-block;background:{_ACCENT};color:#ffffff;text-decoration:none;'
        f'font-family:{_SANS};font-size:15px;font-weight:600;line-height:1;padding:14px 24px;border-radius:8px;">'
        f'<span>{button[0]}</span> · <span lang="en">{button[1]}</span></a></td></tr>'
        # Fallback link
        f'<tr><td style="{cell}padding-top:22px;font-size:12px;line-height:1.6;color:{_INK3};">'
        '按钮打不开？把这个地址复制到浏览器 / <span lang="en">If the button does not open, paste this address into your browser:</span><br>'
        f'<a href="{safe_link}" style="color:{_ACCENT};word-break:break-all;">{safe_link}</a></td></tr>'
        # Footer inside the card
        f'<tr><td style="padding:26px 32px 28px;">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td style="border-top:1px solid {_LINE};padding-top:16px;font-family:{_SANS};font-size:12px;'
        f'line-height:1.6;color:{_INK3};">{note[0]}<br>'
        f'<span lang="en">{note[1]}</span></td></tr></table></td></tr>'
        "</table>"
        # Below the card
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:520px;">'
        f'<tr><td align="center" style="padding:16px 8px 0;font-family:{_SANS};font-size:12px;line-height:1.6;'
        f'color:{_INK3};">{safe_host} · 自动发送，请勿回复 / <span lang="en">Automated message, do not reply</span></td></tr></table>'
        "</td></tr></table></body></html>"
    )


# ── Delivery ────────────────────────────────────────────────────────────────

# Replaced in tests. Nothing else may choose where a message goes.
_connect: Callable[..., http.client.HTTPConnection] = http.client.HTTPSConnection


def _allow(now: float) -> None:
    """Take one place in the day's allowance or refuse; caller holds _LOCK."""
    cap = per_day()
    if not cap:
        return
    _sent_today[:] = [t for t in _sent_today if t > now - 86400]
    if len(_sent_today) >= cap:
        raise MailError("This deployment has reached today's limit on outgoing email.")
    _sent_today.append(now)


def send(to: str, subject: str, text: str, html_body: str | None = None, *, now: float | None = None) -> None:
    """Deliver one message, or raise MailError. Never logs or names the address or the key."""
    global _last_sent_at, _last_failed_at
    stamp = time.time() if now is None else now
    current = mode()
    if current not in ("resend", "outbox"):
        raise MailError(f"Email is not set up: set exactly one of {_SETTINGS}, with MAIL_FROM and PUBLIC_URL."
                        if current == "misconfigured" else f"Email is not set up: set {_SETTINGS}.")
    message = {"from": sender(), "to": [to], "subject": subject, "text": text}
    if html_body:
        message["html"] = html_body
    with _LOCK:
        try:
            _allow(stamp)
            if current == "outbox":
                _write_to_outbox(message, stamp)
            else:
                _post_to_resend(message)
        except MailError:
            _last_failed_at = stamp
            raise
        _last_sent_at = stamp


def _write_to_outbox(message: dict, stamp: float) -> None:
    directory = _setting("MAIL_OUTBOX")
    try:
        os.makedirs(directory, exist_ok=True)
        name = f"{int(stamp * 1000)}-{len(os.listdir(directory)) + 1:04d}.json"
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            json.dump(message, handle, ensure_ascii=False, indent=2)
    except OSError as exc:
        raise MailError(f"The outbox directory could not be written ({type(exc).__name__}).") from None


def _post_to_resend(message: dict) -> None:
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    connection = _connect(RESEND_HOST, timeout=_TIMEOUT_SECONDS)
    try:
        connection.request("POST", "/emails", body=body, headers={
            "Authorization": f"Bearer {_setting('MAIL_RESEND_API_KEY')}",
            "Content-Type": "application/json; charset=utf-8",
        })
        reply = connection.getresponse()
        status, raw = reply.status, reply.read(_REPLY_LIMIT)
    except (OSError, http.client.HTTPException) as exc:
        # The type and nothing more: an exception's text is not ours to vouch for.
        raise MailError(f"The email service could not be reached ({type(exc).__name__}).") from None
    finally:
        connection.close()
    if status == 200:
        return
    try:
        name = json.loads(raw.decode("utf-8")).get("name")
    except (ValueError, AttributeError):
        name = None
    # Resend names its refusals (validation_error, missing_api_key, daily_quota_exceeded,
    # rate_limit_exceeded ...). The name is a token from a fixed list; the message beside
    # it is the vendor's text and can quote what was sent, so it is not repeated.
    detail = f" ({name})" if isinstance(name, str) and re.fullmatch(r"[a-z_]{1,40}", name) else ""
    raise MailError(f"The email service answered HTTP {status}{detail}.")


# ── Reporting ──────────────────────────────────────────────────────────────

def _when(stamp: float | None) -> datetime | None:
    return datetime.fromtimestamp(stamp, tz=UTC) if stamp is not None else None


def status() -> dict:
    """For /health: whether a message could be sent, not whether one was needed."""
    current = mode()
    if current == "off":
        state = "off"
    elif current == "misconfigured":
        state = "misconfigured"
    elif _last_failed_at is not None and (_last_sent_at is None or _last_failed_at > _last_sent_at):
        state = "failing"
    else:
        state = "ready"
    return {"state": state, "channel": current if current in ("resend", "outbox") else None,
            "last_sent_at": _when(_last_sent_at), "last_failed_at": _when(_last_failed_at)}


def _test(argv: list[str]) -> int:
    """`python -m api.mail test someone@example.com`: send one message and report."""
    if len(argv) != 2 or argv[0] != "test" or not _ADDRESS.fullmatch(argv[1]):
        print("Usage: python -m api.mail test <address>", file=sys.stderr)
        return 2
    subject, text, body = verification_message(f"{public_url() or 'https://example.invalid'}/verify?token=test-only")
    try:
        send(argv[1], f"[test] {subject}", text, body)
    except MailError as exc:
        print(f"Not sent: {exc}")
        return 1
    print(f"Sent through {mode()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_test(sys.argv[1:]))
