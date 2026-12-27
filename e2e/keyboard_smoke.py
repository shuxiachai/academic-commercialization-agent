"""Keyboard-only journeys in real Chromium: no mouse, no element.click().

Every move between controls and every activation is a key press from
``KEYS`` (Tab, Shift+Tab, Enter, Space, Escape, Right and Left along a
run's tabs, which are one Tab stop, and on the landing's language choice, and
Down in the account menu and in the one under More); text goes into fields with
``keyboard.type``. tests/test_keyboard_smoke.py rejects any other way of
driving the page from this file. As in composer_smoke, the server has static
files only and the browser answers every API request, so no paid work can run.

Journeys, each in the light and the dark scheme. The Desktop and filtered-list
journeys also run in each scheme with forced colours active:

- Desktop: the access gate keeps focus inside itself, "No code? Use your own
  API keys instead" opens BYOK, the keys are typed in, and a run is submitted
  (the POST is fulfilled in the browser).
- An account's key form, at three window sizes: its save button and "Add keys
  later" are in view at every stop and cover no control that has focus; Escape
  closes the form that opened by itself (the topic is focused) and the one
  opened from the account menu (the menu's button is), and does nothing while
  a save is running. The layer is a dialog only while the form is shown.
- Phone width: signed in with a code, the closed menu's controls are out of the
  Tab order; opening the menu moves focus into it and keeps it there; Escape
  closes it and focus returns to the menu button, and "New analysis" in it
  closes it and focuses the topic — Enter on its button, or the "n" shortcut
  from a non-editable control, while an "n" typed into a field stays text.
- Collapsed rail resize: signed in at desktop width, the rail is collapsed and
  the page is resized to 480 px; the phone menu remains complete and resizing
  back preserves the collapsed desktop rail.
- A finished run, opened from the sidebar: Right and Left move along its tabs,
  Tab goes through the Report tab and its citations, and Enter on a citation
  opens its card, which Escape closes with focus back on the citation.
- A comparison, opened from More and Compare on that run and a choice in the
  picker: Tab goes through it, Swap exchanges the two runs and "Back to run A"
  opens the first.
- Runs deleted from the list, signed in with a code: Delete on the open run
  in its More menu still opens New analysis with the topic focused; Enter on
  a row's Delete button and the confirmation accepted leave focus on the next
  row's Delete button, on the row above's when the last row went, and on New
  analysis when no row is left. Once more in a list filtered by the search
  box (the browser answers the DELETE as it answers every request).
- The visibility check itself, on small pages made for it: a link over two
  lines, free and with either part covered, and links that are covered, off
  screen or too small.
- The sample reader at /samples/<slug>, a committed sample's own files: Tab
  goes through the sample list, the contents list, the report and every
  citation, and Enter on "Skip to the report" moves focus into the report.
- The landing page's theme button, on a deployment with accounts: Enter on it
  switches the theme, repaints the sidebar's hidden button with it and changes
  the landing's capture; Right on the landing's language choice puts the
  button's name in Chinese; the menu stays on one row at 390 and 320 px in
  both languages; and the choice holds after a reload, on /samples (Enter on
  "Sample reports") and in the workbench after signing in.

At every stop the focused control must be on screen and not covered, and its
focus indicator must be visible: between the unfocused and the focused state,
pixels amounting to at least ``RING_MINIMUM`` of a 1 px ring around the control
change by a contrast ratio of 3:1 or more (WCAG's non-text contrast). Measured
in both themes: base.css's 2 px outline scores 1.8 to 2.9, a 1 px border that
turns to the accent colour (the gate's fields, and the composer around the
topic) 0.93 to 0.97, and the translucent 3 px shadow the composer chips had 0.
So did a citation, whose outline was a translucent tint, and a choice in the
comparison picker, whose outline the scrolling list clipped (#701).
"""

from __future__ import annotations

import base64
import json
import re
import time
from collections import Counter
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from api import samples
from e2e.browser_language import SMOKE_LOCALE
from e2e.browser_smoke import PROJECT_ROOT, _serve
from e2e.landing_reads import answer_landing_read
from e2e.smoke_report import capture_failure

KEYS = frozenset({"Tab", "Shift+Tab", "Enter", "Space", "Escape", "ArrowRight", "ArrowLeft", "ArrowDown", "n", "Alt+n"})
RING_MINIMUM = 0.75
WIDE = {"width": 1280, "height": 900}
# A citation card is appended to the end of the page, so the audit's
# Shift+Tab from its Close button goes to the run page's last control. In a
# 900 px window that scrolls the run's pane, and the card closes when its chip
# scrolls (result.js), taking Close with it. This window holds the whole run
# page, so nothing scrolls.
TALL = {"width": 1280, "height": 1800}
PHONE = {"width": 390, "height": 844}
# The sizes at which the key form's buttons were cut off or out of sight (#1224).
KEY_FORM_SIZES = ({"width": 1440, "height": 900}, {"width": 1366, "height": 650}, PHONE)
NARROW_RESIZE = {"width": 480, "height": 844}
CODE = "fixture-keyboard-code"
# A deployment with accounts, as /api/auth/config describes it: the landing
# stays up for a visitor with nothing stored, and its Sign in opens the card.
ACCOUNTS = {"enabled": True, "signup_open": True, "signup": "open", "access_codes": True, "key_check": False,
            "contact": None, "plan_preview": False, "daily_quota": False, "password_reset": True,
            "notices": True, "admin_funded": False, "trial_runs": 0}
EMAIL = "reader@example.test"
PASSWORD = "fixture-keyboard-password"
SESSION = {"token": "fixture-session-token", "email": EMAIL, "admin": False, "verified": True,
           "trial_runs_left": 0, "keys_saved": True}
# The theme button's two names in each interface language, as theme.js has them.
THEME_NAMES = {
    "English": {"light": "Switch to dark theme", "dark": "Switch to light theme"},
    "Simplified Chinese": {"light": "切换到深色主题", "dark": "切换到浅色主题"},
}
RUN_ID = "20261104T000000Z-ffffffffffffffffffffffffffffffff"
TOPIC = "keyboard-only fixture topic"
# Two finished runs of one topic, newest first as the list gives them, and the
# committed sample the reader journey opens.
RUN_A = "20261103T000000Z-" + "a" * 32
RUN_B = "20261102T000000Z-" + "b" * 32
FINISHED_TOPIC = "keyboard-only finished topic"
SAMPLE = "hyperloop"
# The sample reader's skip link is on screen only while it has focus
# (samples.css), so it is the one control that moves when focus leaves it.
SHOWN_ONLY_FOCUSED = ".samples__skip"

# Which element's box carries the indicator. The composer draws the topic's
# focus on its own border (workbench.css: "Focus is expressed once, by the
# container"), so the textarea is measured by that container.
_INDICATOR = """() => {
  const el = document.activeElement;
  return el && el.matches('.composer__input') ? el.closest('.composer') : el;
}"""

_DESCRIBE = """() => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return null;
  const label = el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '';
  return (el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + String(el.className).split(' ')[0])
    + ' "' + label.trim().replace(/\\s+/g, ' ').slice(0, 40) + '"';
}"""

# On screen, at least 4 x 4 CSS px, and topmost at each part's centre.
_VISIBLE = """() => {
  const el = document.activeElement;
  const r = el.getBoundingClientRect();
  if (r.width < 4 || r.height < 4) return `is ${r.width}x${r.height} px`;
  if (r.right <= 0 || r.bottom <= 0 || r.left >= innerWidth || r.top >= innerHeight) return 'is off screen';
  const parts = [...el.getClientRects()].filter((p) =>
    p.width > 0 && p.height > 0 && p.right > 0 && p.bottom > 0 && p.left < innerWidth && p.top < innerHeight);
  if (!parts.length) return 'is off screen';
  for (const p of parts) {
    const x = Math.min(Math.max(p.left + p.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(p.top + p.height / 2, 0), innerHeight - 1);
    const top = document.elementFromPoint(x, y);
    if (top && top !== el && !el.contains(top)) {
      return `is covered by ${top.id ? '#' + top.id : top.className || top.tagName}`;
    }
  }
  return '';
}"""

# What is wrong with the foot of the key form: a button not wholly inside the
# card or with something over it, or the foot lying over the focused control.
_KEY_FORM_FOOT = """() => {
  const card = document.querySelector('.gate__card').getBoundingClientRect();
  for (const id of ['byok-submit', 'byok-skip']) {
    const button = document.getElementById(id);
    if (button.hidden) continue;
    const r = button.getBoundingClientRect();
    if (r.height < 4 || r.top < card.top || r.bottom > Math.min(card.bottom, innerHeight)) {
      return `#${id} is out of view (${Math.round(r.top)} to ${Math.round(r.bottom)} px)`;
    }
    for (const y of [r.top + 2, r.bottom - 2]) {
      const top = document.elementFromPoint(r.left + r.width / 2, y);
      if (!button.contains(top)) return `#${id} is covered`;
    }
  }
  const foot = document.querySelector('.gate__foot');
  const el = document.activeElement;
  if (foot.contains(el) || !el.closest('#byok-form')) return '';
  const [a, b] = [el.getBoundingClientRect(), foot.getBoundingClientRect()];
  return a.bottom > b.top + 0.5 && a.top < b.bottom ? 'the foot covers the focused control' : '';
}"""

# The page's first control (the workbench skip link). A Tab that wraps past the
# last control lands on the browser's toolbar (no focused element) and then
# here, before the page's own order starts again; a cycle inside one region
# meets it between the region's end and the region's start (#696).
_FIRST_CONTROL = """() => {
  const el = document.activeElement;
  if (!el) return false;
  const focusables = [...document.querySelectorAll(
    'a[href], button, input, select, textarea, [tabindex]')].filter(
      (n) => n.tabIndex >= 0 && n.getClientRects().length > 0);
  return focusables[0] === el;
}"""

# A focused link's target, so a journey can tell which of a list's links Tab
# reached even where two links read the same.
_HREF = """() => {
  const el = document.activeElement;
  return el && el.matches('a[href]') ? el.getAttribute('href') : null;
}"""

# The landing's header: the brand and what the menu shows, on one row, inside
# the window, none over another, and a page no wider than the window.
_MENU_FITS = """() => {
  const shown = [document.querySelector('.landing .brand'), ...document.querySelectorAll('.landing__nav > *')]
    .filter((node) => node.getClientRects().length > 0);
  const boxes = shown.map((node) => node.getBoundingClientRect());
  const name = (node) => node.id ? '#' + node.id : node.className;
  if (!shown.some((node) => node.id === 'landing-theme-toggle')) return 'the menu has no theme button';
  for (let i = 0; i < boxes.length; i++) {
    const middle = boxes[i].top + boxes[i].height / 2;
    if (Math.abs(middle - (boxes[0].top + boxes[0].height / 2)) > 1) return `${name(shown[i])} is on another row`;
    if (boxes[i].left < 0 || boxes[i].right > innerWidth) return `${name(shown[i])} is cut off`;
    if (i > 0 && boxes[i].left < boxes[i - 1].right) return `${name(shown[i])} overlaps ${name(shown[i - 1])}`;
  }
  const page = document.documentElement;
  if (page.scrollWidth > page.clientWidth || document.body.scrollWidth > page.clientWidth) return 'the page scrolls sideways';
  return '';
}"""

# Decodes two PNG screenshots in a blank page (no CSP) and counts the pixels
# whose relative luminance differs by a ratio of 3:1 or more.
_CONTRAST_PIXELS = """async ([a, b]) => {
  const load = async (data) => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + data;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = img.width;
    canvas.height = img.height;
    const context = canvas.getContext('2d');
    context.drawImage(img, 0, 0);
    return context.getImageData(0, 0, img.width, img.height).data;
  };
  const [x, y] = [await load(a), await load(b)];
  const channel = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  const luminance = (d, i) => 0.2126 * channel(d[i]) + 0.7152 * channel(d[i + 1]) + 0.0722 * channel(d[i + 2]);
  let count = 0;
  for (let i = 0; i < x.length; i += 4) {
    const [p, q] = [luminance(x, i), luminance(y, i)];
    if ((Math.max(p, q) + 0.05) / (Math.min(p, q) + 0.05) >= 3) count++;
  }
  return count;
}"""


class Keyboard:
    """The only way this smoke operates the page."""

    def __init__(self, page: Page):
        self.page = page
        self.presses: Counter[str] = Counter()

    def press(self, key: str) -> None:
        assert key in KEYS, key
        self.presses[key] += 1
        self.page.keyboard.press(key)

    def type(self, text: str) -> None:
        self.page.keyboard.type(text)


def _json(route: Route, value: dict, *, status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(value))


def _finished_runs() -> dict[str, dict]:
    """What the API says of two finished runs: the reads a run page and a comparison make."""
    def source(source_id: str, kind: str) -> dict:
        return {"source_id": source_id, "title": f"Fixture {kind} source {source_id}",
                "url": f"https://example.test/{source_id.lower()}", "publisher": "Fixture publisher",
                "published_date": "2026-09-18", "credibility_tier": "high",
                "evidence_summary": f"Saved fixture excerpt {source_id}."}

    def reference(source_id: str, kind: str) -> str:
        return (f"[{source_id}] Fixture {kind} source {source_id}. Fixture publisher. Published: 2026-09-18. "
                f"Accessed: 2026-10-22. Type: {kind}. Credibility: high. https://example.test/{source_id.lower()}")

    report = "\n\n".join([
        "# Keyboard fixture report",
        "## Executive Summary",
        "The cell keeps its efficiency in the laboratory [A1], one patent family covers the stack [P1] and one "
        "analyst sizes the market [M1]; the paper and the patent are cited together [A1, P1].",
        "## References",
        reference("A1", "academic"), reference("P1", "patent"), reference("M1", "market"),
    ]) + "\n"
    sources = {"academic_sources": [source("A1", "academic")], "patent_sources": [source("P1", "patent")],
               "market_sources": [source("M1", "market")]}
    feedback = {"recorded": False, "changed_view": None, "part": None, "recorded_at": None}
    runs = {}
    for run_id, day, overall, patent in ((RUN_A, "03", 65, 3), (RUN_B, "02", 58.5, 2)):
        status = {"run_id": run_id, "topic": FINISHED_TOPIC, "state": "completed", "stage": "Done", "done": True,
                  "steps": [], "artifacts": ["scores", "report", "sources"], "elapsed_seconds": 420,
                  "viewer_can_modify": True, "output_language": "English",
                  "source_counts": {"academic": 1, "patent": 1, "market": 1}}
        scores = {"overall_score": overall, "trl_score": 6, "mrl_score": 5, "patent_strength": patent,
                  "market_accessibility": 3.5, "evidence_confidence": 4}
        listed = {"run_id": run_id, "topic": FINISHED_TOPIC, "state": "completed",
                  "started_at": f"2026-11-{day}T00:00:00+00:00", "duration": "7m"}
        runs[run_id] = {"progress": status, "report": report, "scores": scores, "sources": sources,
                        "feedback": feedback, "listed": listed}
    return runs


def _deletable_runs(topics: list[str]) -> dict[str, dict]:
    """Finished runs with these topics, newest first, each read as run A is."""
    template = _finished_runs()[RUN_A]
    runs = {}
    for number, topic in enumerate(topics, start=1):
        run_id = f"202611{28 - number:02d}T000000Z-" + f"{number:x}" * 32
        runs[run_id] = {**template, "progress": {**template["progress"], "run_id": run_id, "topic": topic},
                        "listed": {**template["listed"], "run_id": run_id, "topic": topic,
                                   "started_at": f"2026-11-{28 - number:02d}T00:00:00+00:00"}}
    return runs


def _answer_finished_read(route: Route, runs: dict[str, dict], path: str) -> bool:
    """Answer the request if it reads one of the finished runs; say whether it did."""
    match = re.fullmatch(r"/api/runs/([^/]+)(?:/(progress|report|scores|sources|feedback))?", path)
    run = runs.get(match.group(1)) if match else None
    if run is None:
        return False
    answer = run[match.group(2) or "progress"]  # the run itself is read as its progress is
    if isinstance(answer, str):
        route.fulfill(status=200, content_type="text/markdown; charset=utf-8", body=answer)
    else:
        _json(route, answer)
    return True


def _answer_sample_read(route: Route, slug: str, path: str) -> bool:
    """Answer the sample reader's reads with the committed sample's own files (api.samples)."""
    if path == "/api/samples":
        _json(route, samples.list_samples())
    elif path == f"/api/samples/{slug}":
        route.fulfill(status=200, content_type="text/markdown; charset=utf-8", body=samples.read_sample(slug))
    elif path == f"/api/samples/{slug}/scores":
        _json(route, samples.read_sample_scores(slug))
    elif path == f"/api/samples/{slug}/decision":
        _json(route, samples.sample_decision(slug))
    elif path == "/api/site":
        _json(route, {"retention_days": 30, "contact": None, "mail": True, "account_backup_days": 14})
    else:
        return False
    return True


def _settle(page: Page) -> None:
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def _slid(page: Page) -> None:
    """Wait for the phone sidebar's slide (a CSS transform transition) to end."""
    page.locator("#sidebar").evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")


def _grid_settled(page: Page) -> None:
    """Wait for the workbench columns to finish changing after a toggle or resize."""
    page.locator("#workbench").evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")


def _focused(page: Page) -> str | None:
    return page.evaluate(_DESCRIBE)


class Audit:
    """Focus checks shared by both journeys, and the numbers they report."""

    def __init__(self, page: Page, scratch: Page, keys: Keyboard, label: str):
        self.page, self.scratch, self.keys, self.label = page, scratch, keys, label
        self.rings: dict[str, float] = {}
        # The links cycle() has stopped on, by their href.
        self.links: set[str] = set()

    def _shot(self, clip: dict) -> str:
        return base64.b64encode(self.page.screenshot(clip=clip, animations="disabled")).decode()

    def inspect(self) -> str:
        """The focused control is visible and shows a focus ring; returns its name."""
        name = _focused(self.page)
        assert name, f"{self.label}: focus is on the page itself"
        problem = self.page.evaluate(_VISIBLE)
        assert not problem, f"{self.label}: focused {name} {problem}"
        if name in self.rings:
            return name
        indicator = self.page.evaluate_handle(_INDICATOR).as_element()
        box = indicator.bounding_box()
        view = self.page.viewport_size
        clip = {"x": max(0.0, box["x"] - 8), "y": max(0.0, box["y"] - 8)}
        clip["width"] = min(view["width"], box["x"] + box["width"] + 8) - clip["x"]
        clip["height"] = min(view["height"], box["y"] + box["height"] + 8) - clip["y"]
        focused = self._shot(clip)
        appears = self.page.evaluate("(selector) => document.activeElement.matches(selector)", SHOWN_ONLY_FOCUSED)
        # The unfocused state is one Shift+Tab away; Tab comes straight back.
        self.keys.press("Shift+Tab")
        _settle(self.page)
        assert appears or indicator.bounding_box() == box, f"{self.label}: {name} moved when it lost focus"
        unfocused = self._shot(clip)
        # From the first control Shift+Tab wraps to the last one, and Tab
        # then stops on the browser's toolbar before the page's start.
        for _ in range(2):
            self.keys.press("Tab")
            _settle(self.page)
            if _focused(self.page) is not None:
                break
        assert _focused(self.page) == name, f"{self.label}: Tab did not return to {name}"
        changed = self.scratch.evaluate(_CONTRAST_PIXELS, [focused, unfocused])
        ring = changed / (2 * (box["width"] + box["height"]))
        assert ring >= RING_MINIMUM, (
            f"{self.label}: {name} shows no visible focus ring "
            f"({changed} pixels change by 3:1, {ring:.2f} of a 1 px ring; needs {RING_MINIMUM})")
        self.rings[name] = round(ring, 2)
        return name

    def cycle(self, *, inside: str, limit: int = 60) -> list[str]:
        """Tab from the focused control until focus comes back to it.

        Every stop must be inside ``inside``. The only other places focus may
        go are the browser's own toolbar between the end of the page and its
        start, which the page sees as no focused element, and the page's first
        control (the workbench skip link) when the page wraps: it is outside
        the region by design, and the next Tab enters the region again.
        """
        start = self.inspect()
        stops = [start]
        self.links.add(self.page.evaluate(_HREF))
        for _ in range(limit):
            self.keys.press("Tab")
            _settle(self.page)
            name = _focused(self.page)
            if name is None:
                continue
            if name == start:
                return stops
            within = self.page.evaluate("(selector) => document.activeElement.closest(selector) !== null", inside)
            if not within:
                at_page_start = inside == "#main" and self.page.evaluate(_FIRST_CONTROL)
                assert at_page_start, f"{self.label}: Tab left {inside} for {name}"
            stops.append(self.inspect())
            self.links.add(self.page.evaluate(_HREF))
        raise AssertionError(f"{self.label}: Tab never came back to {start}: {stops}")

    def tab_to(self, target: str, *, limit: int = 30, audited: bool = False) -> None:
        """Tab until the focused control matches ``target``.

        With ``audited``, every control focus stops on along the way, the
        target included, goes through inspect(), so no stop is passed unseen.
        """
        for _ in range(limit):
            focused = _focused(self.page) is not None
            if focused and audited:
                self.inspect()
            if focused and self.page.evaluate("(s) => document.activeElement.matches(s)", target):
                return
            self.keys.press("Tab")
            _settle(self.page)
        raise AssertionError(f"{self.label}: Tab never reached {target}")


def _context(browser, base: str, scheme: str, viewport: dict, log: dict, *,
             runs: dict[str, dict] | None = None, sample: str | None = None,
             forced_colors: str | None = None, account: dict | None = None, accounts: bool = False):
    """A fresh browser, optionally emulating the `forced_colors` media feature.

    `runs` are finished runs its history lists; `sample` is a sample its reader
    may open. `account` signs it in with an account whose saved keys are
    `account["keys"]`; a save waits in `account["saving"]` to be answered.
    With `accounts` the deployment has accounts: the access check
    refuses a visitor without a session and says so, the landing stays, the
    fixture's email and password sign in, and /samples opens.

    The sample reader scrolls the window, and base.css makes that scroll smooth
    unless the reader asks for reduced motion. A citation far down the report
    is then still on its way into view when the audit looks at it, so the
    reader journey asks for reduced motion. At desktop width the workbench
    scrolls its panes, which base.css does not smooth.
    """
    runs = runs or {}
    context = browser.new_context(locale=SMOKE_LOCALE, color_scheme=scheme, viewport=viewport,
                                  reduced_motion="reduce" if sample else "no-preference",
                                  forced_colors=forced_colors)

    if account is not None:
        context.add_init_script("localStorage.setItem('session-token', 'fixture-session')")

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != urlsplit(base).netloc:
            log["unexpected"].append(f"external {request.method} {request.url}")
            route.abort()
        elif account is not None and url.path == "/api/access/check":
            _json(route, {"ok": True, "accounts": {"enabled": True}, "account": {
                "email": "reader@example.org", "verified": True, "keys_saved": bool(account["keys"])}})
        elif account is not None and url.path == "/api/auth/keys" and request.method == "GET":
            _json(route, account["keys"] or {"saved": False})
        elif account is not None and url.path == "/api/auth/keys" and request.method == "PUT":
            account["saving"].append(route)
        elif accounts and request.method == "POST" and url.path == "/api/auth/login":
            log["logins"].append(request.post_data_json)
            accepted = request.post_data_json == {"email": EMAIL, "password": PASSWORD}
            _json(route, SESSION if accepted else {"detail": "That email and password were not accepted."},
                  status=200 if accepted else 401)
        elif request.method == "POST" and url.path == "/api/runs":
            log["posts"].append(request.post_data_json)
            _json(route, {"run_id": RUN_ID, "topic": TOPIC, "state": "running"}, status=202)
        elif (request.method == "DELETE" and url.query == "intent=delete"
              and url.path.removeprefix("/api/runs/") in runs):
            run_id = url.path.removeprefix("/api/runs/")
            del runs[run_id]  # the next read of the list leaves it out
            log["deletes"].append(run_id)
            _json(route, {"run_id": run_id, "action": "deleted"})
        elif request.method != "GET":
            log["unexpected"].append(f"{request.method} {url.path}")
            route.abort()
        elif url.path == "/api/access/check" and log.get("told_to_wait", 0) > 0:
            # The request limiter's refusal, as api/main.py writes it (_rate_limit).
            log["told_to_wait"] -= 1
            route.fulfill(status=429, content_type="application/json",
                          headers={"Retry-After": "10", "X-Error-Code": "rate_limited"},
                          body=json.dumps({"detail": "Too many requests. Slow down and retry shortly."}))
        elif accounts and url.path == "/api/access/check":
            # As api/main.py refuses a visitor without a session where accounts are on.
            _json(route, {"detail": "Sign in, or provide a valid access code.", "accounts": ACCOUNTS}, status=401)
        elif accounts and url.path == "/api/auth/config":
            _json(route, ACCOUNTS)
        elif accounts and url.path == "/api/site":  # the sample page's read of the deployment's public facts
            _json(route, {"retention_days": 30, "contact": None, "mail": True, "account_backup_days": 14})
        elif url.path == "/api/access/check":
            accepted = request.headers.get("x-access-code") == CODE
            _json(route, {"ok": True} if accepted else {"detail": "Fixture code required"},
                  status=200 if accepted else 401)
        elif url.path == "/api/runs":
            _json(route, {"runs": [run["listed"] for run in runs.values()]})
        elif _answer_finished_read(route, runs, url.path):
            pass
        elif sample and _answer_sample_read(route, sample, url.path):
            pass
        elif url.path == f"/api/runs/{RUN_ID}":  # a BYOK sidebar lists its runs from these
            _json(route, {"run_id": RUN_ID, "topic": TOPIC, "state": "running"})
        elif url.path == f"/api/runs/{RUN_ID}/progress":
            _json(route, {"run_id": RUN_ID, "topic": TOPIC, "state": "running", "stage": "Agent 1",
                          "steps": [], "artifacts": [], "elapsed_seconds": 3})
        elif url.path == "/health":
            _json(route, {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 5,
                          "retention_days": 30})
        elif answer_landing_read(route):
            pass  # the landing, shown before the access check answered (e2e/landing_reads.py)
        elif sample and url.path == f"/samples/{sample}":
            route.continue_()
        elif url.path == "/" or url.path.startswith("/static/") or (accounts and url.path == "/samples"):
            route.continue_()
        else:
            log["unexpected"].append(f"GET {url.path}")
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.on("pageerror", lambda error: log["errors"].append(str(error)))
    return context, page


def _byok_journey(browser, scratch: Page, base: str, scheme: str, log: dict, *,
                  forced_colors: str | None = None) -> dict:
    """Gate, BYOK and a submitted run at desktop width, keyboard only."""
    context, page = _context(browser, base, scheme, WIDE, log, forced_colors=forced_colors)
    keys = Keyboard(page)
    mode = "/forced" if forced_colors else ""
    audit = Audit(page, scratch, keys, f"desktop/{scheme}{mode}")
    try:
        page.goto(base)
        expect(page.locator("#gate")).to_be_visible()
        expect(page.locator("#gate-input")).to_be_focused()
        gate_stops = audit.cycle(inside="#gate")

        # The code form is not a dialog; the key form is, and is named by its heading.
        dialog = page.get_by_role("dialog", name="Use your own API keys")
        expect(page.locator("#gate[role]")).to_have_count(0)
        audit.tab_to("#gate-to-byok")
        keys.press("Space")
        expect(page.locator("#byok-form")).to_be_visible()
        expect(page.locator("#byok-llm-key")).to_be_focused()
        expect(dialog).to_have_count(1)
        # A visitor with no account has no "Add keys later", so Escape does nothing.
        keys.press("Escape")
        _settle(page)
        expect(page.locator("#byok-llm-key")).to_be_focused()
        expect(dialog).to_have_count(1)
        # Nothing arrives after the form opens to move the fields down: the
        # retention sentence that used to, from /health, is the landing's now.
        byok_stops = audit.cycle(inside="#gate")
        keys.type("fixture-llm-key")
        keys.press("Tab")
        expect(page.locator("#byok-model")).to_be_focused()
        # The model buttons come next, one stop each; the default provider
        # offers one. Space presses it, as it does any button, and the choice
        # lands in the field with the focus.
        keys.press("Tab")
        chips = page.locator("#byok-model-chips button")
        expect(chips).to_have_count(1)
        expect(chips.first).to_be_focused()
        keys.press("Space")
        expect(page.locator("#byok-model")).to_be_focused()
        expect(page.locator("#byok-model")).to_have_value("deepseek-chat")
        expect(chips.first).to_have_attribute("aria-pressed", "true")
        # Typing goes on from the end of the chosen name, and a name that is
        # no longer the chip's is no longer marked as it.
        keys.type("-kb")
        expect(page.locator("#byok-model")).to_have_value("deepseek-chat-kb")
        expect(chips.first).to_have_attribute("aria-pressed", "false")
        keys.press("Tab")
        expect(chips.first).to_be_focused()
        keys.press("Tab")
        expect(page.locator("#byok-search")).to_be_focused()
        keys.press("Tab")
        expect(page.locator("#byok-search-key")).to_be_focused()
        keys.type("fixture-search-key")
        keys.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#byok-badge")).to_be_visible()
        expect(page.locator("#topic")).to_be_focused()

        keys.type(TOPIC)
        # Once the gate is gone the whole page is in play: sidebar, composer,
        # decision context and starters.
        page_stops = audit.cycle(inside="body")
        audit.tab_to("#run-btn")
        keys.press("Enter")
        deadline = time.monotonic() + 5
        while not log["posts"] and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert len(log["posts"]) == 1, log["posts"]
        body = log["posts"].pop()
        log["submitted"] += 1
        assert body["topic"] == TOPIC, body
        assert body["llm_api_key"] == "fixture-llm-key" and body["llm_model"] == "deepseek-chat-kb", body
        assert body["tavily_api_key"] == "fixture-search-key", body
        expect(page.locator("#pane-run")).to_be_visible()
        expect(page.locator("#run-title")).to_have_text(TOPIC)
        expect(page.locator("#runlist")).to_contain_text(TOPIC)
        return {"gate_stops": len(gate_stops), "byok_stops": len(byok_stops), "page_stops": len(page_stops),
                "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page, {"journey": audit.label})
        raise
    finally:
        context.close()


def _key_form_stops(page: Page, keys: Keyboard, label: str, *, limit: int = 60) -> int:
    """Tab once round the open key form; its buttons stay in view and off the focused control."""
    def check() -> None:
        problem = page.evaluate(_KEY_FORM_FOOT) or page.evaluate(_VISIBLE)
        assert not problem, f"{label}: at {_focused(page)}: {problem}"

    start = _focused(page)
    check()
    for stop in range(1, limit):
        keys.press("Tab")
        _settle(page)
        name = _focused(page)
        if name is None:  # the browser's own toolbar
            continue
        if name == start:
            return stop
        check()
    raise AssertionError(f"{label}: Tab never came back to {start}")


def _key_form_journey(browser, scratch: Page, base: str, scheme: str, log: dict, *, size: dict) -> dict:
    """An account's key form: its buttons in view, and Escape as "Add keys later"."""
    account = {"keys": None, "saving": []}
    context, page = _context(browser, base, scheme, size, log, account=account)
    keys = Keyboard(page)
    label = f"key form/{scheme}/{size['width']}x{size['height']}"
    audit = Audit(page, scratch, keys, label)
    gate, menu = page.locator("#gate"), page.locator("#account-menu-button")
    dialog = page.get_by_role("dialog", name="Use your own API keys")

    def open_from_menu() -> None:
        """Down opens the account menu on its first item; API keys is the next."""
        audit.tab_to("#account-menu-button")
        keys.press("ArrowDown")
        keys.press("ArrowDown")
        expect(page.locator("#account-keys")).to_be_focused()
        keys.press("Enter")
        expect(dialog).to_have_count(1)

    try:
        # An account with no keys: the form opens by itself.
        page.goto(base)
        expect(page.locator("#byok-llm-key")).to_be_focused()
        expect(dialog).to_have_count(1)
        stops = _key_form_stops(page, keys, label)
        keys.press("Escape")
        expect(gate).to_be_hidden()
        expect(page.locator("#gate[role], #gate[aria-modal], #gate[aria-labelledby]")).to_have_count(0)
        expect(page.locator("#topic")).to_be_focused()

        if size is PHONE:
            audit.tab_to("#mobile-menu")
            keys.press("Enter")
            _slid(page)
        open_from_menu()
        keys.press("Escape")
        expect(gate).to_be_hidden()
        expect(menu).to_be_focused()

        # Escape does not leave a save that is running.
        open_from_menu()
        expect(page.locator("#byok-llm-key")).to_be_focused()
        keys.type("fixture-llm-key")
        keys.press("Tab")
        keys.type("deepseek-chat")
        audit.tab_to("#byok-search-key")
        keys.type("fixture-search-key")
        keys.press("Enter")
        expect(page.locator("#byok-submit")).to_be_disabled()
        keys.press("Escape")
        _settle(page)
        expect(dialog).to_have_count(1)
        deadline = time.monotonic() + 5
        while not account["saving"] and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert len(account["saving"]) == 1, account["saving"]
        account["keys"] = {"saved": True, "llm_provider": "deepseek", "llm_model": "deepseek-chat",
                           "llm_key_hint": "…-key", "search": "tavily", "search_key_hint": "…-key",
                           "saved_at": "2026-12-23T00:00:00Z"}
        _json(account["saving"].pop(), account["keys"])
        expect(gate).to_be_hidden()
        expect(menu).to_be_focused()

        # With keys saved the fields are folded away, and the save button with them.
        open_from_menu()
        expect(page.locator("#byok-saved")).to_be_visible()
        expect(page.locator("#byok-submit")).to_be_hidden()
        expect(page.locator("#byok-title")).to_be_focused()
        keys.press("Tab")  # the heading is not a Tab stop
        saved_stops = _key_form_stops(page, keys, label)
        keys.press("Escape")
        expect(gate).to_be_hidden()
        expect(menu).to_be_focused()
        return {"form_stops": stops, "saved_form_stops": saved_stops, "rings": audit.rings,
                "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page, {"journey": label})
        raise
    finally:
        context.close()


def _phone_menu_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """The phone menu at 390 px: out of the Tab order when closed, and Escape returns focus."""
    context, page = _context(browser, base, scheme, PHONE, log)
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"phone/{scheme}")
    menu = page.locator("#mobile-menu")
    workbench = page.locator("#workbench")
    try:
        page.goto(base)
        expect(page.locator("#gate-input")).to_be_focused()
        keys.type(CODE)
        keys.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#topic")).to_be_focused()
        closed_stops = audit.cycle(inside="#main")

        # The closed menu ends at the screen's left edge, so its shadow would
        # fall on the page as a grey strip (#1228).
        for width in (768, 860, PHONE["width"]):
            page.set_viewport_size({**PHONE, "width": width})
            expect(page.locator("#sidebar")).to_have_css("box-shadow", "none")

        audit.tab_to("#mobile-menu")
        keys.press("Enter")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        _slid(page)
        expect(menu).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#collapse-btn")).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#sidebar")).not_to_have_css("box-shadow", "none")
        assert page.evaluate("() => document.activeElement.closest('#sidebar') !== null"), (
            f"phone/{scheme}: opening the menu left focus on {_focused(page) or 'the page itself'}")
        open_stops = audit.cycle(inside="#sidebar")

        keys.press("Escape")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")
        expect(menu).to_have_attribute("aria-expanded", "false")
        expect(page.locator("#collapse-btn")).to_have_attribute("aria-expanded", "false")
        expect(menu).to_be_focused()
        audit.inspect()

        # The sidebar's own toggle closes it too, and focus must not be lost
        # with the sidebar it was in.
        keys.press("Space")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        _slid(page)
        audit.tab_to("#collapse-btn")
        keys.press("Enter")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")
        expect(menu).to_be_focused()

        # "New analysis" closes the menu and puts focus in the topic, as it
        # does at desktop width.
        keys.press("Enter")
        _slid(page)
        audit.tab_to("#new-run-btn")
        keys.press("Enter")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")
        expect(page.locator("#topic")).to_be_focused()

        # The "n" shortcut makes the same trip from a non-editable control
        # while the menu is open (#652): the menu closes and the topic takes
        # the focus, exactly as Enter on the button did. Alt+n does nothing
        # (#838).
        audit.tab_to("#mobile-menu")
        keys.press("Enter")
        _slid(page)
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        expect(page.locator("#shortcut-toggle")).to_have_attribute("aria-checked", "true")
        audit.tab_to("#new-run-btn")
        keys.press("Alt+n")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        expect(page.locator("#new-run-btn")).to_be_focused()
        keys.press("n")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")
        expect(page.locator("#topic")).to_be_focused()

        # An "n" typed into the topic is text entry, not the shortcut: the
        # field keeps the letter and nothing navigates.
        keys.type("n")
        expect(page.locator("#topic")).to_have_value("n")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")

        # With the menu open, an "n" into its one editable control here, the
        # language select (the run search needs more history than this fixture
        # gives), leaves the menu open.
        audit.tab_to("#mobile-menu")
        keys.press("Enter")
        _slid(page)
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        audit.tab_to("#ui-lang")
        keys.press("n")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")

        # Turning the N shortcut switch off with the keyboard hides the hint,
        # stops N and Alt+N from leaving or closing the menu, and survives a
        # reload (#838).
        audit.tab_to("#shortcut-toggle")
        keys.press("Enter")
        expect(page.locator("#shortcut-toggle")).to_have_attribute("aria-checked", "false")
        expect(page.locator("#new-run-btn .kbd")).to_have_attribute("hidden", "")
        keys.press("n")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        expect(page.locator("#shortcut-toggle")).to_be_focused()
        keys.press("Alt+n")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        expect(page.locator("#shortcut-toggle")).to_be_focused()

        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#shortcut-toggle")).to_have_attribute("aria-checked", "false")
        expect(page.locator("#new-run-btn .kbd")).to_have_attribute("hidden", "")
        audit.tab_to("#mobile-menu")
        keys.press("Enter")
        _slid(page)
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        audit.tab_to("#new-run-btn")
        keys.press("n")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        expect(page.locator("#new-run-btn")).to_be_focused()
        return {"closed_stops": len(closed_stops), "open_stops": len(open_stops),
                "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _collapsed_rail_resize_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """A desktop collapse carried to 480 px put the main pane in the 52 px rail column and hid the menu's run list and language switch (#636)."""
    context, page = _context(browser, base, scheme, WIDE, log)
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"resize/{scheme}")
    menu = page.locator("#mobile-menu")
    workbench = page.locator("#workbench")
    try:
        page.goto(base)
        expect(page.locator("#gate-input")).to_be_focused()
        keys.type(CODE)
        keys.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#topic")).to_be_focused()

        audit.tab_to("#collapse-btn")
        keys.press("Enter")
        expect(workbench).to_have_attribute("data-collapsed", "true")
        _grid_settled(page)
        assert abs(page.locator("#sidebar").bounding_box()["width"] - 52) <= 1, (
            f"resize/{scheme}: the desktop collapse button did not leave a 52 px rail")
        audit.tab_to("#topic")

        page.set_viewport_size(NARROW_RESIZE)
        _grid_settled(page)
        main_box = page.locator("#main").bounding_box()
        assert abs(main_box["x"]) <= 1 and abs(main_box["width"] - NARROW_RESIZE["width"]) <= 1, (
            f"resize/{scheme}: the {main_box['width']} px main pane did not fill "
            f"the {NARROW_RESIZE['width']} px viewport after a desktop collapse")

        audit.tab_to("#mobile-menu")
        keys.press("Enter")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        _slid(page)
        expect(menu).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#runlist")).to_be_visible()
        expect(page.locator("#ui-lang")).to_be_visible()
        assert page.evaluate("() => document.activeElement.closest('#sidebar') !== null"), (
            f"resize/{scheme}: opening the menu left focus on {_focused(page) or 'the page itself'}")
        open_stops = audit.cycle(inside="#sidebar")

        keys.press("Escape")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")
        expect(menu).to_have_attribute("aria-expanded", "false")
        expect(menu).to_be_focused()
        audit.inspect()

        page.set_viewport_size(WIDE)
        _grid_settled(page)
        expect(workbench).to_have_attribute("data-collapsed", "true")
        assert abs(page.locator("#sidebar").bounding_box()["width"] - 52) <= 1, (
            f"resize/{scheme}: resizing back did not restore the collapsed 52 px rail")

        # A page that loads at phone width must still remember the collapse (#750).
        page.set_viewport_size(NARROW_RESIZE)
        _grid_settled(page)
        page.reload()
        if page.locator("#gate").is_visible():
            keys.type(CODE)
            keys.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        _grid_settled(page)
        main_box = page.locator("#main").bounding_box()
        assert abs(main_box["x"]) <= 1 and abs(main_box["width"] - NARROW_RESIZE["width"]) <= 1, (
            f"resize/{scheme}: after a reload at {NARROW_RESIZE['width']} px the "
            f"{main_box['width']} px main pane did not fill the viewport")

        audit.tab_to("#mobile-menu")
        keys.press("Enter")
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        _slid(page)
        expect(page.locator("#runlist")).to_be_visible()
        keys.press("Escape")
        expect(workbench).to_have_attribute("data-sidebar-open", "false")

        page.set_viewport_size(WIDE)
        _grid_settled(page)
        expect(workbench).to_have_attribute("data-collapsed", "true")
        assert abs(page.locator("#sidebar").bounding_box()["width"] - 52) <= 1, (
            f"resize/{scheme}: a page loaded at {NARROW_RESIZE['width']} px and then "
            f"widened did not show the collapsed 52 px rail")
        return {"open_stops": len(open_stops), "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _told_to_wait_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """A boot the request limiter told to wait: the notice alone, and Enter loads the page again."""
    context, page = _context(browser, base, scheme, WIDE, log)
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"waiting/{scheme}")
    log["told_to_wait"] = 1
    try:
        page.goto(base)
        expect(page.locator("#boot-failure")).to_be_visible()
        expect(page.locator("#boot-failure-text")).to_contain_text("Try again in a few seconds")
        # Nothing else is offered to someone the server has not answered about.
        expect(page.locator("#workbench")).to_be_hidden()
        expect(page.locator("#landing")).to_be_hidden()
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("html")).to_have_attribute("data-boot", "failed")
        expect(page.locator("#boot-failure-retry")).to_be_focused()
        audit.inspect()
        stops = audit.cycle(inside="#boot-failure")

        # The limiter has tokens again: the same page, loaded again, boots as usual.
        keys.press("Enter")
        expect(page.locator("#gate-input")).to_be_focused()
        expect(page.locator("#boot-failure")).to_be_hidden()
        assert log["told_to_wait"] == 0, "the boot asked once before the notice and once after"
        return {"notice_stops": len(stops), "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _expect_one_main(page: Page, selector: str) -> None:
    """Exactly one main landmark can be seen, and it is the one named by `selector`."""
    expect(page.locator("main:visible")).to_have_count(1)
    expect(page.locator(f"{selector}:visible")).to_have_count(1)


def _open_finished_run(page: Page, base: str, keys: Keyboard, audit: Audit) -> None:
    """Sign in with the code and open run A from its row in the sidebar."""
    page.goto(base)
    expect(page.locator("#gate-input")).to_be_focused()
    keys.type(CODE)
    keys.press("Enter")
    expect(page.locator("#gate")).to_be_hidden()
    expect(page.locator("#topic")).to_be_focused()
    _expect_one_main(page, "main#main")
    audit.tab_to(f'.runitem[data-run-id="{RUN_A}"]', audited=True)
    keys.press("Enter")
    expect(page).to_have_url(f"{base}/run/{RUN_A}")
    expect(page.locator("#run-title")).to_have_text(FINISHED_TOPIC)
    expect(page.locator('#run-body .tab[aria-selected="true"]')).to_be_visible()
    _expect_one_main(page, "main#main")


def _finished_run_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """A finished run: its tabs by the arrow keys, its Report tab by Tab, and a citation card and back."""
    context, page = _context(browser, base, scheme, TALL, log, runs=_finished_runs())
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"report/{scheme}")
    tab = {view: page.locator(f'#run-body .tab[data-view="{view}"]') for view in ("score", "report", "sources")}
    panel = {view: page.locator(f'#run-body .panel[data-view="{view}"]') for view in tab}

    def selected(view: str, shown: str) -> str:
        """The tab has focus and is the selected one, and its panel shows; returns the tab's name."""
        expect(tab[view]).to_be_focused()
        expect(tab[view]).to_have_attribute("aria-selected", "true")
        expect(panel[view].locator(shown)).to_be_visible()
        return audit.inspect()

    try:
        _open_finished_run(page, base, keys, audit)
        # The strip is one Tab stop; Right and Left move along it and the panel follows.
        audit.tab_to('#run-body .tab[aria-selected="true"]', audited=True)
        tab_stops = [selected("score", ".scorecard")]
        keys.press("ArrowRight")
        tab_stops.append(selected("report", ".prose"))
        keys.press("ArrowRight")
        tab_stops.append(selected("sources", ".sources__search"))
        keys.press("ArrowLeft")
        tab_stops.append(selected("report", ".prose"))

        # The whole page with the Report tab open: the report, its contents
        # list and citations, then round by the sidebar and the run's header.
        report_stops = audit.cycle(inside="body")
        citation_stops = [name for name in report_stops if name.startswith("button.cite ")]
        cited = panel["report"].locator(".prose .cite").count()
        assert len(citation_stops) >= cited > 0, (
            f"report/{scheme}: Tab met {len(citation_stops)} citations, and the report has {cited}")

        chip = panel["report"].locator(".cite").first
        audit.tab_to('#run-body .panel[data-view="report"] .cite', audited=True)
        expect(chip).to_be_focused()
        keys.press("Enter")
        card = page.locator(".cite-card")
        expect(card).to_be_visible()
        expect(chip).to_have_attribute("aria-expanded", "true")
        assert page.evaluate("() => document.activeElement.closest('.cite-card') !== null"), (
            f"report/{scheme}: opening a citation left focus on {_focused(page) or 'the page itself'}")
        controls = card.locator("a, button").count()
        card_stops = []
        for index in range(controls):
            card_stops.append(audit.inspect())
            if index < controls - 1:
                keys.press("Tab")
                _settle(page)
        keys.press("Escape")
        expect(card).to_have_count(0)
        expect(chip).to_be_focused()
        expect(chip).to_have_attribute("aria-expanded", "false")
        audit.inspect()
        return {"tab_stops": len(tab_stops), "report_stops": len(report_stops), "citation_stops": len(citation_stops),
                "card_stops": len(card_stops), "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _open_more(page: Page, keys: Keyboard) -> None:
    """Enter on More opens its menu with focus on the first item."""
    keys.press("Enter")
    expect(page.locator("#run-more")).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_role("menuitem", name="Markdown")).to_be_focused()


def _comparison_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """A comparison: More, Compare and the picker from run A, the view by Tab, then Swap and Back to run A."""
    context, page = _context(browser, base, scheme, WIDE, log, runs=_finished_runs())
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"compare/{scheme}")
    dialog = page.locator("#compare-dialog")
    side_a = page.locator('#compare-body .compare__run[data-side="a"] .compare__topic')
    try:
        _open_finished_run(page, base, keys, audit)
        audit.tab_to("#run-more", audited=True)
        _open_more(page, keys)
        keys.press("Escape")
        expect(page.locator("#run-more")).to_be_focused()
        expect(page.locator("#run-more")).to_have_attribute("aria-expanded", "false")
        _open_more(page, keys)
        keys.press("ArrowDown")
        keys.press("ArrowDown")
        expect(page.locator("#run-compare")).to_be_focused()
        keys.press("Enter")
        expect(dialog).to_be_visible()
        choice = dialog.locator(f'.picker__choice[data-run-id="{RUN_B}"]')
        expect(choice).to_be_visible()
        assert page.evaluate("() => document.activeElement.closest('#compare-dialog') !== null"), (
            f"compare/{scheme}: opening the picker left focus on {_focused(page) or 'the page itself'}")
        picker_stops = audit.cycle(inside="#compare-dialog")
        audit.tab_to(f'.picker__choice[data-run-id="{RUN_B}"]', audited=True)
        keys.press("Enter")
        expect(dialog).to_be_hidden()
        expect(page).to_have_url(f"{base}/compare/{RUN_A}/{RUN_B}")
        expect(side_a).to_have_attribute("href", f"/run/{RUN_A}")

        # The button that opened the picker went with the run page, so the
        # comparison's heading has focus and Tab goes on from there. The
        # heading is no Tab stop: inspect() could not leave it and come back.
        expect(page.locator("#compare-title")).to_be_focused()
        keys.press("Tab")
        audit.tab_to("#compare-swap", audited=True)
        compare_stops = audit.cycle(inside="body")
        keys.press("Enter")
        expect(page).to_have_url(f"{base}/compare/{RUN_B}/{RUN_A}")
        expect(side_a).to_have_attribute("href", f"/run/{RUN_B}")
        expect(page.locator("#compare-swap")).to_be_focused()
        audit.inspect()
        audit.tab_to("#compare-back", audited=True)
        keys.press("Enter")
        expect(page).to_have_url(f"{base}/run/{RUN_B}")
        expect(page.locator("#pane-run")).to_be_visible()
        expect(page.locator("#run-title")).to_have_text(FINISHED_TOPIC)
        expect(page.locator("#run-title")).to_be_focused()
        return {"picker_stops": len(picker_stops), "compare_stops": len(compare_stops),
                "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _signed_in(page: Page, base: str, keys: Keyboard) -> None:
    page.goto(base)
    expect(page.locator("#gate-input")).to_be_focused()
    keys.type(CODE)
    keys.press("Enter")
    expect(page.locator("#gate")).to_be_hidden()
    expect(page.locator("#topic")).to_be_focused()
    _expect_one_main(page, "main#main")


def _row_delete(run_id: str) -> str:
    return f'.runitem[data-run-id="{run_id}"] + .runitem__delete'


def _delete_three(page: Page, keys: Keyboard, audit: Audit, rows: list[str]) -> list[str]:
    """Delete the middle, then the last, then the only row of `rows`, each from its own Delete button.

    The button that had focus goes with its row when the list is drawn
    again, so each check also says focus did not fall to the page.
    """
    first, second, third = rows
    audit.tab_to(_row_delete(second), audited=True)
    keys.press("Enter")  # the confirmation is accepted by the dialog handler
    expect(page.locator(f'.runitem[data-run-id="{second}"]')).to_have_count(0)
    expect(page.locator(_row_delete(third))).to_be_focused()
    landed = [audit.inspect()]
    keys.press("Enter")  # the last row: up to the row above
    expect(page.locator(f'.runitem[data-run-id="{third}"]')).to_have_count(0)
    expect(page.locator(_row_delete(first))).to_be_focused()
    landed.append(audit.inspect())
    keys.press("Enter")  # the only row: New analysis
    expect(page.locator(".runitem")).to_have_count(0)
    expect(page.locator(".runlist__empty")).to_be_visible()
    expect(page.locator("#new-run-btn")).to_be_focused()
    landed.append(audit.inspect())
    return landed


def _delete_from_list_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """The open run deleted from More, then three runs deleted from their rows in the list."""
    runs = _deletable_runs([f"keyboard delete {name}" for name in ("open", "first", "second", "third")])
    opened, *rows = runs
    context, page = _context(browser, base, scheme, WIDE, log, runs=runs)
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"delete/{scheme}")
    page.on("dialog", lambda dialog: dialog.accept())
    start = len(log["deletes"])
    try:
        _signed_in(page, base, keys)
        audit.tab_to(f'.runitem[data-run-id="{opened}"]', audited=True)
        keys.press("Enter")
        expect(page).to_have_url(f"{base}/run/{opened}")
        expect(page.locator("#run-title")).to_have_text("keyboard delete open")
        audit.tab_to("#run-more", audited=True)
        _open_more(page, keys)
        for _ in range(3):
            keys.press("ArrowDown")
        expect(page.locator("#run-actions .btn--danger")).to_be_focused()
        keys.press("Enter")
        expect(page).to_have_url(f"{base}/")
        expect(page.locator("#pane-compose")).to_be_visible()
        expect(page.locator("#topic")).to_be_focused()
        expect(page.locator(".runitem")).to_have_count(3)
        landed = _delete_three(page, keys, audit, rows)
        deleted = log["deletes"][start:]
        assert deleted == [opened, rows[1], rows[2], rows[0]], f"delete/{scheme}: deleted {deleted}"
        return {"delete_stops": len(landed), "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _delete_while_filtered_journey(browser, scratch: Page, base: str, scheme: str, log: dict, *,
                                   forced_colors: str | None = None) -> dict:
    """Three runs deleted from a list the search box has filtered to them.

    The search box is offered from eight runs (sidebar.js SEARCH_FROM). The
    rows the filter hides sit between the ones it shows, so a position counted
    in the whole history would land on the wrong row.
    """
    topics = ["kept topic one", "other topic a", "kept topic two", "other topic b",
              "kept topic three", "other topic c", "other topic d", "other topic e"]
    runs = _deletable_runs(topics)
    rows = [run_id for run_id, run in runs.items() if run["listed"]["topic"].startswith("kept")]
    context, page = _context(
        browser, base, scheme, WIDE, log, runs=runs, forced_colors=forced_colors)
    keys = Keyboard(page)
    mode = "/forced" if forced_colors else ""
    audit = Audit(page, scratch, keys, f"delete-filtered/{scheme}{mode}")
    page.on("dialog", lambda dialog: dialog.accept())
    start = len(log["deletes"])
    try:
        _signed_in(page, base, keys)
        expect(page.locator(".runitem")).to_have_count(8)
        audit.tab_to("#run-search", audited=True)
        keys.type("kept")
        expect(page.locator(".runitem")).to_have_count(3)
        landed = _delete_three(page, keys, audit, rows)
        deleted = log["deletes"][start:]
        assert deleted == [rows[1], rows[2], rows[0]], f"delete-filtered/{scheme}: deleted {deleted}"
        return {"delete_stops": len(landed), "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page, {"journey": audit.label})
        raise
    finally:
        context.close()


def _focus_check_journey(browser) -> dict:
    """Check _VISIBLE on small pages: two-line links, covers, off screen and tiny boxes."""
    two_line = (
        "<!doctype html><style>body,p{margin:0}p{text-indent:300px;line-height:40px}</style>"
        '<p><a href="#">one<br>two</a></p>'
    )
    # Covers stay off y=40 so the bounding-rect centre stays on the paragraph.
    cover_first = '<div id="cover" style="position:absolute;left:300px;top:0;width:400px;height:38px"></div>'
    cover_second = '<div id="cover" style="position:absolute;left:0;top:42px;width:300px;height:38px"></div>'
    cases = [
        ("two-line free", two_line, ""),
        ("two-line first covered", two_line + cover_first, "is covered by #cover"),
        ("two-line second covered", two_line + cover_second, "is covered by #cover"),
        ("one-line covered", '<!doctype html><style>body{margin:0}</style><a href="#">one</a>'
         '<div id="cover" style="position:absolute;left:0;top:0;width:300px;height:40px"></div>',
         "is covered by #cover"),
        ("off screen", '<!doctype html><a href="#" style="position:absolute;left:-500px">one</a>', "is off screen"),
        ("tiny", '<!doctype html><a href="#" style="display:block;width:2px;height:2px;overflow:hidden">one</a>',
         "is 2x2 px"),
    ]
    context = browser.new_context(locale=SMOKE_LOCALE, viewport=WIDE)
    page = context.new_page()
    keys = Keyboard(page)
    try:
        for name, html, expected in cases:
            page.set_content(html)
            keys.press("Tab")
            expect(page.locator("a")).to_be_focused()
            if name == "two-line free":
                not_on_link = page.evaluate("""() => {
                  const el = document.activeElement;
                  const r = el.getBoundingClientRect();
                  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                  return Boolean(top) && top !== el && !el.contains(top);
                }""")
                assert not_on_link, f"{name}: bounding-rect centre hit the link or nothing"
            got = page.evaluate(_VISIBLE)
            assert got == expected, f"{name}: got {got!r}, expected {expected!r}"
        return {"rings": {}, "presses": dict(keys.presses)}
    finally:
        context.close()


def _sample_reader_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """The sample reader: every control from the skip link round to it, then the skip link itself."""
    context, page = _context(browser, base, scheme, WIDE, log, sample=SAMPLE)
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"sample/{scheme}")
    skip = page.locator(".samples__skip")
    try:
        page.goto(f"{base}/samples/{SAMPLE}")
        expect(page.locator("#sample-reader .prose .cite").first).to_be_attached()
        expect(page.locator("#sample-reader .samples__toc a").first).to_be_visible()
        keys.press("Tab")
        expect(skip).to_be_focused()
        # The header, the sample list, the contents list, the report and its citations.
        reader_stops = audit.cycle(inside="body", limit=400)
        citation_stops = [name for name in reader_stops if name.startswith("button.cite ")]
        cited = page.locator("#sample-reader .prose .cite").count()
        assert len(citation_stops) >= cited > 0, (
            f"sample/{scheme}: Tab met {len(citation_stops)} citations, and the report has {cited}")
        # Every contents link on screen is a stop of that cycle.
        contents = page.evaluate("""() => [...document.querySelectorAll('#sample-reader .samples__toc a[href]')]
          .filter((a) => a.getClientRects().length > 0).map((a) => a.getAttribute('href'))""")
        missed = [href for href in contents if href not in audit.links]
        assert contents and not missed, (
            f"sample/{scheme}: Tab never reached the contents links {missed} of {len(contents)}")

        # Back on the skip link: Enter moves to the report, and the next Tab is inside it.
        expect(skip).to_be_focused()
        keys.press("Enter")
        expect(page.locator("#sample-reader")).to_be_focused()
        keys.press("Tab")
        _settle(page)
        assert page.evaluate("() => document.activeElement.closest('#sample-reader') !== null"), (
            f"sample/{scheme}: Tab after the skip link went to {_focused(page) or 'the page itself'}")
        audit.inspect()
        return {"reader_stops": len(reader_stops), "citation_stops": len(citation_stops),
                "contents_stops": len(contents), "rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page)
        raise
    finally:
        context.close()


def _expect_theme(page: Page, theme: str, language: str, *buttons: str) -> None:
    """The page is in `theme`, and each of `buttons` says so and offers the other one."""
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    for button in buttons:
        expect(page.locator(button)).to_have_attribute("data-theme-now", theme)
        expect(page.locator(button)).to_have_attribute("aria-label", THEME_NAMES[language][theme])
        expect(page.locator(button)).to_have_attribute("title", THEME_NAMES[language][theme])


def _landing_theme_journey(browser, scratch: Page, base: str, scheme: str, log: dict) -> dict:
    """The landing page's theme button: pressed, renamed with the language, and the choice kept (#1240)."""
    context, page = _context(browser, base, scheme, WIDE, log, accounts=True)
    keys = Keyboard(page)
    audit = Audit(page, scratch, keys, f"landing-theme/{scheme}")
    chosen = "light" if scheme == "dark" else "dark"
    landing_button, sidebar_button = "#landing-theme-toggle", "#theme-toggle"
    shot = page.locator("#landing-shot")
    try:
        page.goto(base)
        expect(page.locator("#landing")).to_be_visible()
        # The start page's content is its one visible main landmark (#1448).
        _expect_one_main(page, "main.landing__main")
        # The access check has answered and the landing stays: its capture is named.
        expect(shot).to_have_attribute("data-file", re.compile(rf"-desktop-{scheme}-en\.png$"))
        # Nothing is chosen yet, so the page follows the system and both buttons say so.
        assert page.evaluate("() => document.documentElement.dataset.theme") is None
        assert page.evaluate("() => localStorage.getItem('aca-theme')") is None
        for button in (landing_button, sidebar_button):
            expect(page.locator(button)).to_have_attribute("data-theme-now", scheme)
            expect(page.locator(button)).to_have_attribute("aria-label", THEME_NAMES["English"][scheme])

        # The menu's order: the samples, the language, the theme, then Sign in.
        audit.tab_to("#landing-lang")
        keys.press("Tab")
        expect(page.locator(landing_button)).to_be_focused()
        audit.inspect()
        keys.press("Enter")
        # One press: the page, the button pressed, the sidebar's button behind
        # the landing and the landing's capture all change.
        _expect_theme(page, chosen, "English", landing_button, sidebar_button)
        expect(shot).to_have_attribute("data-file", re.compile(rf"-desktop-{chosen}-en\.png$"))
        assert page.evaluate("() => localStorage.getItem('aca-theme')") == chosen
        expect(page.locator(landing_button)).to_be_focused()
        # Its focus ring shows in the theme just chosen too. The button has a
        # new name there, so the audit measures it again.
        audit.inspect()
        assert len(audit.rings) == 2, audit.rings

        # The button's name follows the landing's own language choice. Right
        # and Left change a closed select in Chromium on Linux and Windows,
        # where CI runs this; on macOS they open its list instead.
        keys.press("Shift+Tab")
        expect(page.locator("#landing-lang")).to_be_focused()
        keys.press("ArrowRight")
        expect(page.locator("#landing-lang")).to_have_value("Simplified Chinese")
        _expect_theme(page, chosen, "Simplified Chinese", landing_button, sidebar_button)
        keys.press("ArrowLeft")
        expect(page.locator("#landing-lang")).to_have_value("English")
        _expect_theme(page, chosen, "English", landing_button, sidebar_button)

        # With the button in it the menu is still one row beside the brand on a
        # phone, and nothing scrolls sideways, in either language.
        def menu_fits(width: int, language: str) -> None:
            expect(page.locator("#landing-lang")).to_have_value(language)
            _settle(page)
            problem = page.evaluate(_MENU_FITS)
            assert not problem, f"{audit.label}: at {width} px in {language} {problem}"

        for width in (390, 320):
            page.set_viewport_size({"width": width, "height": 844})
            menu_fits(width, "English")
            keys.press("ArrowRight")
            menu_fits(width, "Simplified Chinese")
            keys.press("ArrowLeft")
        page.set_viewport_size(WIDE)
        expect(page.locator("#landing-lang")).to_have_value("English")

        # The choice holds after a reload...
        page.reload()
        expect(page.locator("#landing")).to_be_visible()
        _expect_theme(page, chosen, "English", landing_button, sidebar_button)
        expect(shot).to_have_attribute("data-file", re.compile(rf"-desktop-{chosen}-en\.png$"))

        # ...on the sample page, reached from the menu...
        audit.tab_to(".landing__nav > a")
        keys.press("Enter")
        page.wait_for_url(f"{base}/samples")
        _expect_theme(page, chosen, "English", sidebar_button)

        # ...and in the workbench after signing in from the landing.
        page.goto(base)
        expect(page.locator("#landing")).to_be_visible()
        audit.tab_to("#landing-sign-in-top")
        keys.press("Enter")
        expect(page.locator("#account-email-input")).to_be_focused()
        keys.type(EMAIL)
        keys.press("Tab")
        expect(page.locator("#account-password")).to_be_focused()
        keys.type(PASSWORD)
        keys.press("Enter")
        expect(page.locator("#gate")).to_be_hidden()
        expect(page.locator("#landing")).to_be_hidden()
        expect(page.locator("#account-badge")).to_be_visible()
        expect(page.locator(sidebar_button)).to_be_visible()
        _expect_theme(page, chosen, "English", sidebar_button, landing_button)
        assert log["logins"] and log["logins"].pop() == {"email": EMAIL, "password": PASSWORD}, log["logins"]
        # Let the signed-in page send its follow-up reads before the audit is read.
        page.wait_for_load_state("networkidle")
        return {"rings": audit.rings, "presses": dict(keys.presses)}
    except Exception:  # noqa: BLE001 - keep one inspectable artifact, then propagate the real assertion
        capture_failure(page, {"journey": audit.label})
        raise
    finally:
        context.close()


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path.startswith("/api/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "No API exists in the keyboard fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    @app.get("/samples")
    @app.get("/samples/{slug}")
    def sample_reader(slug: str | None = None):
        return FileResponse(PROJECT_ROOT / "web/samples.html")

    log = {"posts": [], "submitted": 0, "deletes": [], "logins": [], "unexpected": [], "errors": []}
    results = {}
    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        scratch_context = browser.new_context(locale=SMOKE_LOCALE)
        scratch = scratch_context.new_page()
        try:
            results["focus_check"] = _focus_check_journey(browser)
            for scheme in ("light", "dark"):
                results[f"desktop_{scheme}"] = _byok_journey(browser, scratch, base, scheme, log)
                for size in KEY_FORM_SIZES:
                    results[f"key_form_{size['width']}_{scheme}"] = _key_form_journey(
                        browser, scratch, base, scheme, log, size=size)
                results[f"phone_{scheme}"] = _phone_menu_journey(browser, scratch, base, scheme, log)
                results[f"resize_{scheme}"] = _collapsed_rail_resize_journey(
                    browser, scratch, base, scheme, log)
                results[f"waiting_{scheme}"] = _told_to_wait_journey(browser, scratch, base, scheme, log)
                results[f"report_{scheme}"] = _finished_run_journey(browser, scratch, base, scheme, log)
                results[f"compare_{scheme}"] = _comparison_journey(browser, scratch, base, scheme, log)
                results[f"delete_{scheme}"] = _delete_from_list_journey(browser, scratch, base, scheme, log)
                results[f"delete_filtered_{scheme}"] = _delete_while_filtered_journey(
                    browser, scratch, base, scheme, log)
                results[f"sample_{scheme}"] = _sample_reader_journey(browser, scratch, base, scheme, log)
                results[f"landing_theme_{scheme}"] = _landing_theme_journey(browser, scratch, base, scheme, log)
                results[f"desktop_forced_colors_{scheme}"] = _byok_journey(
                    browser, scratch, base, scheme, log, forced_colors="active")
                results[f"delete_filtered_forced_colors_{scheme}"] = _delete_while_filtered_journey(
                    browser, scratch, base, scheme, log, forced_colors="active")
        finally:
            scratch_context.close()
            browser.close()
    assert not log["unexpected"], log["unexpected"]
    assert not reached_server, reached_server
    assert not log["errors"], log["errors"]
    rings = [ring for result in results.values() for ring in result["rings"].values()]
    presses = Counter()
    for result in results.values():
        presses.update(result["presses"])
    assert set(presses) <= KEYS, presses
    print(json.dumps({
        "status": "passed", "browser": "chromium", "schemes": ["light", "dark"],
        "forced_colors": ["light", "dark"],
        "stops": {name: {key: value for key, value in result.items() if key.endswith("_stops")}
                  for name, result in results.items()},
        "focus_rings_checked": len(rings), "weakest_ring": min(rings), "ring_minimum": RING_MINIMUM,
        "key_presses": dict(sorted(presses.items())), "submitted_runs": log["submitted"],
        "deleted_runs": len(log["deletes"]),
        "api_requests_reaching_server": len(reached_server), "unexpected_requests": len(log["unexpected"]),
        "paid_provider_requests": 0, "page_errors": len(log["errors"]),
    }))


if __name__ == "__main__":
    main()
