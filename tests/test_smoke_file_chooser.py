"""A smoke that waits for a file chooser listens for one from the moment its page exists.

`page.expect_file_chooser()` adds the page's first "filechooser" listener, and
adding it is what asks Chromium to intercept file choosers. Playwright's Python
client sends that request without waiting for its answer (updateSubscription
through send_no_reply, playwright/_impl/_connection.py in 1.62.0), and the
driver handles it beside the key press that follows. When the press won, the
page did everything right: Enter on #attach-btn, then a click on #pdf-input
with user activation. Headless Chromium opened a real chooser, nobody was
intercepting it, and it cancelled it within 5 ms ("cancel" on #pdf-input). The
paper smoke then waited 30 s for an event that had already been missed:
`Timeout 30000ms exceeded while waiting for event "filechooser"` at the first
step of e2e/paper_smoke.py. That was at least 13 of the 17 browser-smoke
failures in 45 CI runs on 2026-12-19, on code that passed elsewhere.

Measured on 2026-12-20 on that first step, with Chromium's CPU slowed 4x:
without an earlier listener, 11 of 20 journeys lost the chooser this way. With
a listener added when the page is made, 0 of 30, and 0 of 20 at 8x. The page
was the same in every run; only the listener's timing changed.
"""
from __future__ import annotations

import re
from pathlib import Path

_E2E = Path(__file__).resolve().parents[1] / "e2e"
_CHOOSER_WAIT = re.compile(r"\.expect_file_chooser\(")
_NEW_PAGE = re.compile(r"\.new_page\(\)")
_EARLY_LISTENER = re.compile(r"\.on\(\s*[\"']filechooser[\"']")
_FIRST_LOAD = re.compile(r"\.goto\(")


def _scripts_waiting_for_a_chooser():
    return sorted(
        path for path in _E2E.glob("*.py")
        if _CHOOSER_WAIT.search(path.read_text(encoding="utf-8"))
    )


def test_some_smoke_still_picks_a_file_with_the_keyboard():
    # Without this the test below would pass by finding nothing to check.
    assert [path.name for path in _scripts_waiting_for_a_chooser()] == ["paper_smoke.py"]


def test_each_page_listens_for_file_choosers_before_it_loads():
    for path in _scripts_waiting_for_a_chooser():
        source = path.read_text(encoding="utf-8")
        pages = list(_NEW_PAGE.finditer(source))
        assert pages, f"{path.name} waits for a file chooser but makes no page"
        for made in pages:
            load = _FIRST_LOAD.search(source, made.end())
            assert load, f"{path.name}: a page made at offset {made.start()} is never loaded"
            between = source[made.end():load.start()]
            assert _EARLY_LISTENER.search(between), (
                f"{path.name}: the page made at offset {made.start()} has no "
                '"filechooser" listener before it loads, so expect_file_chooser '
                "turns interception on only beside the key press it waits for"
            )
