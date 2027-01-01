"""Real-browser smoke test for the public web/API seam, with no paid work.

This deliberately is not a pytest module. The ordinary suite is zero-network
and runs in every OS/Python matrix cell; making it discover this file would
either install Chromium four times or turn a missing browser into a skip. A
single dedicated CI job owns this heavier contract instead.

The fixture is a completed run written directly to an isolated output root.
The browser may only issue GET/HEAD/OPTIONS requests to the loopback server.
That makes the zero-provider claim structural: even a future UI regression
that tries to submit a run is aborted and reported, rather than spending a
credential that happened to be present in the CI or developer environment.
"""

from __future__ import annotations

import itertools
import json
import re
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

import pypdfium2 as pdfium
from docx import Document
from playwright.sync_api import Locator, Page, Response, Route, expect, sync_playwright

from academic_agent.checkpoints import CheckpointIdentity, CheckpointStore, hash_text
from academic_agent.run_spec import DecisionContext, RunSpec
from academic_agent.run_output import (
    create_run_id,
    save_retrieval_diagnostics,
    save_scores,
    save_source_collection,
)
from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
from academic_agent.source_pipeline import SearchAudit
from api import samples
from e2e.request_wait import wait_for_count
from e2e.scroll_wait import COMES_TO_REST
from e2e.browser_language import SMOKE_LOCALE
from e2e.smoke_report import capture_failure
from e2e.isolated_app import (
    ACCESS_CODE,
    DECISION_OWNER,
    DECISION_STATEMENT,
    DECISION_TYPE,
    DRAFT_REVIEWED_SENTINEL,
    DRAFT_SENTINEL,
    FIXTURE_TOPIC,
    OPERATOR_CONTACT,
    REPORT_SENTINEL,
    _configure_isolated_app,
    _saved_source_fixture,
    _serve,
    _write_completed_run,
    _write_decision_run,
    _write_resumed_pair,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
# The model of the production resume of 2026-11-20 (131247Z), which has no price on record.
UNPRICED_MODEL = "qwen3.8-2.4t-a95b"
HEADER_UNBROKEN_METADATA = "METADATA_UNBROKEN_TOKEN_" + "x" * 160


class _SmokeLiveProcess:
    """A live-process shape for the API projection, never a child process."""

    def poll(self) -> None:
        return None


@contextmanager
def _live_review_window(run_id: str):
    from api import runs

    # Register only while this page is being exercised. A slow preceding
    # journey must not consume the fixture's time before the first read.
    with runs._registry_lock:
        runs._registry[run_id] = runs._Handle(
            run_id, "Near-deadline review fixture", _SmokeLiveProcess(),
            started=time.monotonic() - 650, started_at=datetime.now(UTC) - timedelta(seconds=650),
            hard_timeout_seconds=780,
        )
    try:
        yield
    finally:
        with runs._registry_lock:
            runs._registry.pop(run_id, None)


def _write_near_deadline_review_run(output_root: Path, owner: str) -> str:
    """Write a live Review fixture with a real writer checkpoint, but no provider.

    The in-memory handle installed by ``main`` is deliberately close to its
    non-default watchdog.  That makes the API, rather than a fixture's wall
    clock, supply the remaining-time observation.  A writer checkpoint is
    committed through the production store: the material warning must not be
    proven by merely placing the expected words in status.json.
    """
    run_id = create_run_id()
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True)
    (run_dir / ".owner").write_text(owner, encoding="utf-8")
    started_at = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=700)
    CheckpointStore(run_dir).commit(
        CheckpointIdentity(
            node_id="writer", input_sha256=hash_text("browser deadline input"),
            evidence_sha256=hash_text("browser deadline evidence"),
            config_sha256=hash_text("browser deadline config"), upstream_sha256={},
            pipeline_revision="browser-smoke", as_of_date=date(2026, 11, 26), model=None,
        ),
        "# Saved browser smoke writer checkpoint\n\nNo provider produced this fixture.\n",
        output_format="markdown",
    )
    stage_offsets = (
        ("Source Collection & Validation", 0),
        ("Phase 1 — Evidence Collection (Academic · Patent · Market)", 50),
        ("Agent 4 — Report Writing", 190),
        ("Agent 5 — Quality Review & Citation Check", 380),
    )
    (run_dir / "status.json").write_text(json.dumps({
        "done": False, "stage": "Agent 5 — Quality Review & Citation Check",
        "topic": "Near-deadline review fixture", "output_language": "English",
        "checkpointing": {"state": "partial", "committed_nodes": ["writer"], "errors": []},
        # This persisted policy does not contain a countdown.  The active
        # handle below is its sole source, just as it is in production.
        "runtime_budget": {
            "state": "active", "hard_timeout_seconds": 780,
            "hard_deadline_at": (started_at + timedelta(seconds=780)).isoformat(),
            "request_timeout_seconds": 150, "writer_request_timeout_seconds": 300,
            "stream_idle_timeout_seconds": 60, "reviewer_reserve_seconds": 240,
            "finalization_reserve_seconds": 60,
        },
        "stage_timings": [
            {"stage": stage, "started_at": (started_at + timedelta(seconds=offset)).isoformat()}
            for stage, offset in stage_offsets
        ],
    }, indent=2), encoding="utf-8")
    return run_id


def _write_retrieval_failed_run(
    output_root: Path, owner: str, *, context: DecisionContext | None,
) -> str:
    """Write a real failed-run shape, optionally retaining its saved request.

    The four variants below distinguish a saved complete request, a partial
    request, an explicit empty request, and the old no-RunSpec shape.  They
    stop at retrieval so no report content can accidentally be used as a
    substitute for the request the visitor originally supplied.
    """
    run_id = create_run_id()
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True)
    (run_dir / ".owner").write_text(owner, encoding="utf-8")
    if context is not None:
        RunSpec(topic=FIXTURE_TOPIC, decision_context=context).save(run_dir)

    decision_gate = (context or DecisionContext()).gate_snapshot()
    (run_dir / "status.json").write_text(json.dumps({
        "done": True,
        "stage": "Error",
        "topic": FIXTURE_TOPIC,
        "output_language": "English",
        "error": "SourceCollectionError: retrieval produced 0 validated sources",
        "decision_gate": decision_gate,
    }, indent=2), encoding="utf-8")
    ended_at = datetime.now(UTC).replace(microsecond=0)
    commit_terminal_record(run_dir, TerminalRecord(
        state="failed", reason_code="worker_exception", termination_method="worker_exit",
        started_at=ended_at, ended_at=ended_at, elapsed_seconds=0,
        last_stage="Source Collection & Validation", timeout_seconds=1800,
        usage={"total_tokens": 0, "cost_usd": None, "cost_complete": False, "agents": []},
        usage_accounting=UsageAccounting(
            state="lower_bound", snapshot_at=ended_at, through_stage="Source Collection & Validation",
            run_complete=False, in_flight_request_may_have_spent=False,
        ),
    ))
    return run_id


def _browser_source_fixture() -> dict:
    """Include three pages and duplicate readable rows in the browser fixture."""
    collection = _saved_source_fixture()
    academic = collection["academic_sources"]
    # Extend this run to 101 rows so the pager has a middle and a last page.
    academic.extend(
        {**academic[1], "source_id": f"A{index}", "title": f"Fixture title A{index}",
         "url": f"https://example.test/a{index}", "evidence_summary": f"Saved fixture excerpt A{index}."}
        for index in range(55, 98)
    )
    market = collection["market_sources"][0]
    collection["market_sources"].extend((
        {**market, "source_id": "M2", "title": "First duplicate market fixture",
         "url": "https://example.test/m2-first", "publisher": "First market fixture publisher",
         "evidence_summary": "First readable M2 excerpt."},
        {**market, "source_id": "M2", "title": "Second duplicate market fixture",
         "url": "https://example.test/m2-second", "publisher": "Second market fixture publisher",
         "evidence_summary": "Second readable M2 excerpt."},
    ))
    return collection


def _expect_open_tab(page: Page, view: str) -> None:
    """The run's tabs have `view` selected, alone, and its panel is the one shown."""
    expect(page.locator('#run-body button.tab[aria-selected="true"]')).to_have_count(1)
    expect(page.locator(f'#run-body button.tab[data-view="{view}"]')).to_have_attribute("aria-selected", "true")
    expect(page.locator(f'#run-body .panels > .panel[data-view="{view}"]')).to_be_visible()
    expect(page.locator("#run-body .panels > .panel:visible")).to_have_count(1)


def _check_reliability_columns(page: Page) -> None:
    """Long check names must not shift the result column or wrap (#1388)."""
    panel = page.locator("#run-body > details.reliability")
    was_open = panel.evaluate("el => { const previous = el.open; el.open = true; return previous; }")
    viewport = page.viewport_size
    try:
        expect(panel.locator('[data-check="review"]')).to_be_visible()
        expect(panel.locator('[data-check="authority"]')).to_be_visible()
        page.evaluate("document.fonts.ready")
        for media, width in (("screen", 1440), ("screen", 1024), ("screen", 820),
                             ("print", 794), ("screen", 640), ("screen", 390)):
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(media=media)
            rows = panel.locator(".reliability__row").evaluate_all("""items => items.map(item => {
                const label = item.querySelector('.reliability__label');
                const detail = item.querySelector('.reliability__detail').getBoundingClientRect();
                const text = document.createRange();
                text.selectNodeContents(label);
                return {left: detail.left, below: detail.top >= label.getBoundingClientRect().bottom,
                        lines: text.getClientRects().length};
            })""")
            if width <= 640:
                assert all(row["below"] for row in rows), (media, width, rows)
            else:
                assert all(not row["below"] and row["lines"] == 1 for row in rows), (media, width, rows)
                starts = [row["left"] for row in rows]
                assert max(starts) - min(starts) <= 1, (media, width, starts)
    finally:
        page.emulate_media(media="screen")
        if viewport is not None:
            page.set_viewport_size(viewport)
        panel.evaluate("(el, open) => el.open = open", was_open)


def _exercise_sources_panel(page: Page, collection: dict, *, chinese: bool) -> None:
    """Assert real DOM, native keyboard behavior and full saved text on both UIs."""
    panel = page.locator('.panel[data-view="sources"]')
    search = panel.locator(".sources__search")
    expect(search).to_be_visible()
    expect(panel.locator(".sources__search-label")).to_have_text(
        "搜索已保存来源" if chinese else "Search saved sources",
    )
    expect(panel.locator(".sources__warning")).to_contain_text(
        "搜索范围不完整" if chinese else "Search scope is incomplete",
    )
    expect(panel.locator(".sources__disclosure")).to_contain_text(
        "清理或截取" if chinese else "cleaned or cut",
    )
    all_ids = [row["source_id"] for group in ("academic_sources", "patent_sources", "market_sources")
               for row in collection[group]]
    expect(panel.locator(".source__id")).to_have_text(all_ids[:50])
    expect(panel.locator(".sources__status")).to_contain_text(f"{len(all_ids)} / {len(all_ids)}")
    expect(panel.locator(".sources__prev")).to_be_disabled()

    # Native details really starts closed and is operated with the keyboard.
    # to_have_text normalizes whitespace, so compare actual textContent below.
    details = panel.locator(".source__excerpt").first
    summary = details.locator("summary")
    text = details.locator(".source__text")
    assert details.evaluate("node => node.tagName") == "DETAILS"
    expect(summary).to_have_text("已保存摘录" if chinese else "Saved excerpt")
    assert details.get_attribute("open") is None
    expect(text).to_be_hidden()
    summary.focus()
    summary.press("Enter")
    expect(details).to_have_attribute("open", "")
    expect(text).to_be_visible()
    assert text.text_content() == collection["academic_sources"][0]["evidence_summary"]
    expect(panel.locator("img, script, iframe, svg")).to_have_count(0)
    expect(panel.locator("a.source__link").first).to_have_attribute("href", "https://example.test/a1")

    # Scope layout checks to Sources: the pre-existing run header has its own
    # narrow-screen layout, unrelated to this saved-text delivery contract.
    page.set_viewport_size({"width": 320, "height": 720})
    assert text.evaluate("""node => {
        const bounds = node.getBoundingClientRect();
        return getComputedStyle(node).whiteSpace === "pre-wrap"
            && node.scrollWidth <= node.clientWidth + 1
            && bounds.left >= 0 && bounds.right <= innerWidth + 1;
    }"""), "Saved long unbroken text must wrap within the narrow Sources panel."
    assert text.text_content() == collection["academic_sources"][0]["evidence_summary"]
    summary.focus()
    summary.press("Space")
    expect(text).to_be_hidden()

    # The observer uses actual rendered height, not a character threshold: the
    # plain CJK fixture is under 160 characters but still clips at phone width.
    # Searching repaints the rows, so this runs after the excerpt checks above.
    page.set_viewport_size({"width": 1280, "height": 720})
    search.fill("[A2]")
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(panel.locator(".source__title-toggle")).to_be_hidden()
    # Narrowing the same painted row, with no repaint, must bring the button in.
    page.set_viewport_size({"width": 320, "height": 720})
    expect(panel.locator(".source__title-toggle")).to_be_visible()
    for source_id, linked in (("A1", True), ("A2", False)):
        search.fill(f"[{source_id}]")
        row = panel.locator(".source").first
        title = row.locator(".source__link")
        toggle = row.locator(".source__title-toggle")
        expect(toggle).to_be_visible()
        expect(toggle).to_have_text("显示完整标题" if chinese else "Show full title")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_have_attribute("aria-controls", title.get_attribute("id"))
        assert (title.evaluate("node => node.tagName") == "A") is linked
        if linked:
            expect(title).to_have_attribute("href", "https://example.test/a1")
            expect(title).to_have_attribute("target", "_blank")
        compact_height = title.evaluate("node => node.clientHeight")
        assert title.evaluate("node => node.scrollHeight > node.clientHeight + 1")
        toggle.focus()
        page.keyboard.press("Tab")
        page.keyboard.press("Shift+Tab")
        expect(toggle).to_be_focused()
        assert toggle.evaluate("node => { const s = getComputedStyle(node); return s.outlineStyle !== 'none' && s.outlineWidth !== '0px'; }")
        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(title).to_have_class(re.compile(r"source__link--expanded"))
        assert title.evaluate("node => node.clientHeight >= node.scrollHeight - 1")
        assert title.evaluate("node => node.clientHeight") > compact_height
        toggle.press("Space")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        assert title.evaluate("node => node.clientHeight") == compact_height

    search.fill("[A3]")
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(panel.locator(".source__title-toggle")).to_be_hidden()
    search.fill("")

    for query, expected_ids in (
        (" A1 ", ["A1"]), ("[a1]", ["A1"]), ("body mentions A1", ["A10"]),
        (".*", ["P1"]), ("市场资料", ["M1"]), ("EXACT_TAIL", ["A1"]),
    ):
        search.fill(query)
        expect(panel.locator(".source__id")).to_have_text(expected_ids)
        expect(panel.locator(".sources__warning")).to_be_visible()
    search.fill("NO_MATCH_ANYWHERE")
    expect(panel.locator(".source")).to_have_count(0)
    expect(panel.locator(".empty-note")).to_have_text(
        "在可搜索的已保存字段中没有匹配项。" if chinese else "No match in searchable saved fields.",
    )
    panel.locator(".sources__clear").click()
    expect(search).to_have_value("")
    expect(search).to_be_focused()
    expect(panel.locator(".source__id")).to_have_text(all_ids[:50])
    previous, next_page = panel.locator(".sources__prev"), panel.locator(".sources__next")
    heading = panel.locator(".sources__title").first
    for control, start, end in (
        (next_page, 50, 100), (next_page, 100, 101), (previous, 50, 100), (previous, 0, 50),
    ):
        control.press("Enter")
        expect(panel.locator(".source__id")).to_have_text(all_ids[start:end])
        expect(panel.locator(".sources__status")).to_contain_text(f"{start + 1}–{end}")
        expect(heading).to_be_focused()
        page.keyboard.press("Tab")
        expect(panel.locator(".source__link").first).to_be_focused()
        if start == 0:
            expect(previous).to_be_disabled()
        elif end == len(all_ids):
            expect(next_page).to_be_disabled()
    # Filtering from page 2 resets the page; all admitted pages are searched.
    next_page.press("Enter")
    search.focus()
    search.fill("[A1]")
    expect(panel.locator(".source__id")).to_have_text(["A1"])
    expect(search).to_be_focused()
    expect(panel.locator(".sources__prev")).to_be_disabled()
    # A one-row typed search remains a plain filter; only a citation handoff opens evidence.
    expect(panel.locator(".source__excerpt")).not_to_have_attribute("open", "")
    expect(panel.locator(".source__text")).to_be_hidden()
    panel.locator(".sources__clear").click()
    next_page.click()
    previous.click()
    expect(panel.locator(".source__id")).to_have_text(all_ids[:50])
    page.set_viewport_size({"width": 1280, "height": 720})


def _exercise_phone_menu(page: Page, run_id: str) -> None:
    """Below 860px the sidebar's own toggle is off-screen with it; the phone bar opens it."""
    workbench, menu = page.locator("#workbench"), page.locator("#mobile-menu")
    scrim, sidebar = page.locator("#sidebar-scrim"), page.locator("#sidebar")
    settled_open = "() => document.querySelector('#sidebar').getBoundingClientRect().left >= 0"
    page.set_viewport_size({"width": 390, "height": 760})
    try:
        expect(menu).to_be_visible()
        expect(menu).to_have_attribute("aria-expanded", "false")
        expect(scrim).to_be_hidden()
        menu.click()
        expect(workbench).to_have_attribute("data-sidebar-open", "true")
        expect(menu).to_have_attribute("aria-expanded", "true")
        expect(scrim).to_be_visible()
        page.wait_for_function(settled_open)
        expect(sidebar.locator(f'button.runitem[data-run-id="{run_id}"]')).to_be_visible()
        # The scrim lies beside the open sidebar; tapping it dismisses the menu.
        scrim.click(position={"x": 375, "y": 380})
        expect(workbench).to_have_attribute("data-sidebar-open", "false")
        expect(scrim).to_be_hidden()
        menu.click()
        expect(scrim).to_be_visible()
        page.keyboard.press("Escape")
        expect(scrim).to_be_hidden()
        expect(menu).to_have_attribute("aria-expanded", "false")
    finally:
        page.set_viewport_size({"width": 1280, "height": 720})
    expect(menu).to_be_hidden()


def _exercise_theme_toggle(page: Page) -> None:
    """#234: the page follows the system until the sidebar toggle is pressed; then the
    reader's choice beats the system, is stored, and is applied when the page loads."""
    toggle = page.locator("#theme-toggle")
    paper, charcoal = "rgb(245, 243, 238)", "rgb(20, 19, 17)"
    body_is = "(want) => getComputedStyle(document.body).backgroundColor === want"
    chosen = "() => document.documentElement.dataset.theme ?? null"
    stored = "() => localStorage.getItem('aca-theme')"
    page.evaluate("() => localStorage.removeItem('aca-theme')")
    try:
        # Nothing stored: nothing set, and the page tracks the system either way.
        page.emulate_media(color_scheme="light")
        page.wait_for_function(body_is, arg=paper)
        assert page.evaluate(chosen) is None and page.evaluate(stored) is None
        expect(toggle).to_have_attribute("aria-label", "Switch to dark theme")
        page.emulate_media(color_scheme="dark")
        page.wait_for_function(body_is, arg=charcoal)
        assert page.evaluate(chosen) is None
        expect(toggle).to_have_attribute("aria-label", "Switch to light theme")

        # On a dark system, choosing light must win over the media query.
        toggle.click()
        page.wait_for_function(body_is, arg=paper)
        assert page.evaluate(chosen) == "light" and page.evaluate(stored) == "light"
        expect(toggle).to_have_attribute("aria-label", "Switch to dark theme")

        # And the other way round, on a light system.
        page.emulate_media(color_scheme="light")
        toggle.click()
        page.wait_for_function(body_is, arg=charcoal)
        assert page.evaluate(chosen) == "dark" and page.evaluate(stored) == "dark"

        # The accessible name follows the interface language.
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(toggle).to_have_attribute("aria-label", "切换到浅色主题")
        page.locator("#ui-lang").select_option("English")
        expect(toggle).to_have_attribute("aria-label", "Switch to light theme")

        # A page that loads later reads the stored choice before any press. The
        # module binds its handlers again, so this stays the last step; the light
        # system would show paper if the stored dark choice were not applied.
        page.evaluate("() => { delete document.documentElement.dataset.theme; }")
        page.wait_for_function(body_is, arg=paper)
        page.evaluate("() => import('/static/js/theme.js?again')")
        page.wait_for_function(body_is, arg=charcoal)
        assert page.evaluate(chosen) == "dark"
    finally:
        page.evaluate("() => { localStorage.removeItem('aca-theme'); delete document.documentElement.dataset.theme; }")
        page.emulate_media(color_scheme="light")
        page.wait_for_function(body_is, arg=paper)


def _assert_theme_icon_before_theme_js(browser, base: str) -> None:
    """#765: the icon follows the page's theme before theme.js runs.

    Block the module on a public page and check the icon for a light system, a
    dark system and a stored dark choice; the sun/moon must already be right.
    """
    cases = (
        ("light", None, ".theme-icon--moon"),
        ("dark", None, ".theme-icon--sun"),
        ("light", "dark", ".theme-icon--sun"),
    )
    for color_scheme, stored, visible in cases:
        context = browser.new_context(locale=SMOKE_LOCALE, color_scheme=color_scheme)
        page = context.new_page()
        page.route("**/static/js/theme.js", lambda route: route.abort())
        try:
            page.goto(base + "/samples", wait_until="domcontentloaded")
            if stored is not None:
                page.evaluate("(value) => localStorage.setItem('aca-theme', value)", stored)
                page.reload(wait_until="domcontentloaded")
            toggle = page.locator("#theme-toggle")
            expect(toggle.locator(visible)).to_be_visible()
            other = ".theme-icon--sun" if visible.endswith("moon") else ".theme-icon--moon"
            expect(toggle.locator(other)).to_be_hidden()
        finally:
            context.close()


def _set_settled_width(page: Page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 720})
    # The workbench and overlay sidebar animate at the breakpoint;
    # measure the settled layout, not a frame midway through resize.
    page.locator(".workbench").evaluate(
        """async node => {
            const animations = [node, node.querySelector('.sidebar')].flatMap(el => el.getAnimations());
            await Promise.all(animations.map(a => a.finished));
        }"""
    )


def _assert_more_menu(page: Page, *, chinese: bool) -> None:
    """More opens a menu over the page, and nothing in the header moves; on a phone it fills the grid (#1230)."""
    title, more = page.locator("#run-title"), page.locator("#run-more")
    items = page.locator("#run-actions").get_by_role("menuitem")
    names = ["Markdown", "再跑一次", "对比", "删除"] if chinese else ["Markdown", "Run again", "Compare", "Delete"]
    places = """() => ['#run-title', '#run-actions', '#run-more', '#run-body .tabs'].map(selector => {
        const {x, y, width, height} = document.querySelector(selector).getBoundingClientRect();
        return [selector, x, y, width, height];
    })"""
    # On screen, and the topmost element at its own centre.
    in_sight = """nodes => nodes.map(node => {
        const {left, top, right, bottom} = node.getBoundingClientRect();
        return left >= 0 && top >= 0 && right <= innerWidth && bottom <= innerHeight && bottom - top >= 44
            && node.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2));
    })"""
    topic = title.text_content()
    try:
        for width in (1440, 800):
            _set_settled_width(page, width)
            heights = []
            for said in ("Short title", topic):
                title.evaluate("(node, text) => { node.textContent = text; }", said)
                page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                before = page.evaluate(places)
                heights.append(before[0][-1])
                more.click()
                expect(items).to_have_text(names)
                assert items.evaluate_all(in_sight) == [True] * 4, f"More's menu is not in sight at {width} px"
                assert page.evaluate(places) == before, f"Opening More moved the header at {width} px"
                title.click()  # a click elsewhere closes it
                expect(more).to_have_attribute("aria-expanded", "false")
            assert heights[1] > heights[0], f"The topic has one line at {width} px"

        more.press("Enter")
        expect(items.first).to_be_focused()
        for key, index in (("ArrowDown", 1), ("ArrowUp", 0), ("ArrowUp", 3), ("Home", 0), ("End", 3), ("ArrowDown", 0)):
            page.keyboard.press(key)
            expect(items.nth(index)).to_be_focused()
        page.keyboard.press("Escape")
        expect(more).to_be_focused()
        expect(more).to_have_attribute("aria-expanded", "false")

        # Deleting still asks first. Refused, the run stays, and focus is on More.
        asked: list[str] = []
        page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
        more.press("Enter")
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        assert len(asked) == 1 and topic in asked[0], asked
        expect(title).to_have_text(topic)
        expect(more).to_be_focused()
        expect(more).to_have_attribute("aria-expanded", "false")

        # On a phone all eight form a grid of three equal columns, which only More closes.
        _set_settled_width(page, 390)
        more.click()
        expect(items).to_have_text(names)
        left, top, width = zip(*page.locator("#run-actions :is(a, button)").evaluate_all(
            "nodes => nodes.map(node => { const box = node.getBoundingClientRect(); return [box.x, box.y, box.width]; })"),
            strict=True)
        assert len(left) == 8 and all(x == left[index % 3] for index, x in enumerate(left)), left
        assert left[0] < left[1] < left[2], left
        assert max(width) - min(width) < 0.1, width
        assert top == (top[0],) * 3 + (top[3],) * 3 + (top[6],) * 2 and top[0] < top[3] < top[6], top
        title.click()
        expect(more).to_have_attribute("aria-expanded", "true")
        more.click()
        expect(items).to_have_count(0)
    finally:
        title.evaluate("(node, text) => { node.textContent = text; }", topic)


def _assert_run_leave_layout(page: Page, *, tablet: bool = False) -> None:
    """The email offer needs a gap beside the note, but no indent below it."""
    note = page.locator("#run-leave")
    expect(note).to_be_visible()
    try:
        for width in ((768,) if tablet else (390, 1440)):
            _set_settled_width(page, width)
            # The access-code fixture has no mail. Show the translated account
            # button just for this measurement, between progress updates.
            layout = note.evaluate("""node => {
                const offer = node.querySelector("button");
                const hidden = offer.hidden;
                offer.hidden = false;
                const text = node.querySelector("span").getBoundingClientRect();
                const link = offer.getBoundingClientRect();
                offer.hidden = hidden;
                return {wrapped: link.top >= text.bottom - 1, indent: link.left - text.left,
                        gap: link.left - text.right, height: link.height,
                        offset: (link.top + link.bottom - text.top - text.bottom) / 2,
                        touch: matchMedia("(pointer: coarse)").matches};
            }""")
            if layout["wrapped"]:
                assert abs(layout["indent"]) <= 1, (width, layout)
            else:
                assert layout["gap"] >= 4, (width, layout)
            if tablet:
                # A 44px target can sit below the text even with the right gap.
                assert layout["touch"] and not layout["wrapped"], layout
                assert abs(layout["offset"]) <= 2, layout
                assert layout["height"] >= 44, (width, layout)
    finally:
        _set_settled_width(page, 1280)


def _assert_run_header_layout(page: Page, *, chinese: bool) -> None:
    """Catch actions squeezing mobile metadata into columns and hiding the report."""
    title = page.locator("#run-title")
    actions = page.locator("#run-actions")
    controls = actions.locator(":is(a, button)")
    expect(title).to_have_text(FIXTURE_TOPIC)
    expect(page.locator("#run-terminal")).to_have_text(
        "· 工作进程已完成" if chinese else "· worker completed",
    )
    # A plain completion is the worker's word for the state pill beside it:
    # it sits with the model and the revision under "Technical details".
    tech = page.locator("#run-tech-details")
    expect(tech.locator("#run-terminal")).to_have_count(1)
    expect(tech.locator("summary")).to_have_text("· 技术信息" if chinese else "· Technical details")
    # PDF, Word and Copy link are out; the rest is behind More, Delete last.
    expect(controls).to_have_text(
        ["PDF", "Word", "复制链接", "更多", "Markdown", "再跑一次", "对比", "删除"] if chinese
        else ["PDF", "Word", "Copy link", "More", "Markdown", "Run again", "Compare", "Delete"])
    more = actions.locator("#run-more")
    expect(more).to_have_attribute("aria-expanded", "false")
    expect(actions.get_by_role("link")).to_have_count(2)
    expect(actions.get_by_role("button")).to_have_count(2)
    expect(actions.get_by_role("menuitem")).to_have_count(0)
    more.click()
    expect(more).to_have_attribute("aria-expanded", "true")
    expect(actions.get_by_role("menuitem")).to_have_count(4)
    more.click()
    expect(actions.get_by_role("menuitem")).to_have_count(0)
    # The owner's own run: nothing says it was shared.
    expect(page.locator("#run-shared")).to_be_hidden()
    # Usage and its accounting caveats are folded by default, one click away.
    usage_details = page.locator("#run-usage-details")
    usage_details.evaluate("details => { details.open = false; }")
    expect(usage_details).to_be_visible()
    expect(usage_details.locator("summary")).to_have_text("· 用量与费用" if chinese else "· Usage & cost")
    expect(page.locator("#run-usage")).to_be_hidden()
    usage_details.locator("summary").click()
    expect(page.locator("#run-usage")).to_be_visible()
    timing_details = page.locator("#run-timing-details")
    timing_details.evaluate("details => { details.open = false; }")
    expect(timing_details.locator("summary")).to_have_text("· 阶段耗时" if chinese else "· Stage timing")
    expect(page.locator("#run-timing")).to_be_hidden()
    timing_details.locator("summary").click()
    expect(page.locator("#run-timing")).to_have_text(
        "来源 0:01 · 证据分析 0:02 · 报告撰写 0:01 · 审查 0:01 · 评分 0:01" if chinese
        else "Sources 0:01 · Evidence 0:02 · Report 0:01 · Review 0:01 · Scoring 0:01")
    run_id = urlsplit(page.url).path.rsplit("/", 1)[-1]
    # Every span of the header's line, and the terminal reason, which sits in
    # the "Technical details" fold when the run simply completed.
    metadata = page.locator("#pane-run .pane__meta > span[id]:not(.run-assessed--print-only, #run-print-elapsed), #pane-run #run-terminal")
    original = dict(metadata.evaluate_all(
        "nodes => nodes.map(node => [node.id, node.textContent])"
    ))
    # Layout-only stress, not simulated server truth. Keep the normal completed
    # fixture as a separate case and restore every field after the warning case.
    warnings = {
        "run-usage": "· 用量下限 12,345 tokens / $0.0123" if chinese else "· usage 12,345 tokens / $0.0123",
        "run-terminal": ("· 终态记录：" if chinese else "· terminal record: ") + HEADER_UNBROKEN_METADATA,
        "run-status-record": "· 进度记录无法读取" if chinese else "· progress record unreadable",
        "run-runtime-record": "· 运行摘要无法读取" if chinese else "· runtime metadata unreadable",
        "run-step-record": "· 步骤日志不完整" if chinese else "· step log incomplete",
        "run-connection": "· 进度观测已过期" if chinese else "· progress observation stale",
        "run-recovery": "· 恢复检查点已保留" if chinese else "· recovery checkpoint retained",
    }
    set_metadata = """values => {
        // Measure with usage, timing and the technical details unfolded: the longest text the header holds.
        for (const id of ['run-usage-details', 'run-timing-details', 'run-tech-details']) {
            const details = document.getElementById(id);
            details.hidden = false;
            details.open = true;
        }
        for (const [id, value] of Object.entries(values)) document.getElementById(id).textContent = value;
    }"""
    try:
        for scenario, values in (("completed", original), ("warnings", original | warnings)):
            page.evaluate(set_metadata, values)
            for width in (320, 390, 640, 861, 1280):
                _set_settled_width(page, width)
                # The report follows the applicability/audit panels in this
                # scroll container. Prove it can be brought into the viewport.
                page.locator("article.prose").scroll_into_view_if_needed()
                layout = page.locator("#pane-run").evaluate("""pane => {
                    const node = selector => pane.querySelector(selector);
                    const rect = element => element.getBoundingClientRect();
                    const inside = (a, b) => a.left >= b.left - 1 && a.right <= b.right + 1
                        && a.top >= b.top - 1 && a.bottom <= b.bottom + 1;
                    const viewport = {left: 0, top: 0, right: innerWidth, bottom: innerHeight};
                    const hit = (element, box) => element.contains(document.elementFromPoint(
                        (box.left + box.right) / 2, (box.top + box.bottom) / 2));
                    // On a phone the header scrolls away with the report (it used to stand
                    // over it for good). Its own checks are made with the pane at its
                    // top; the report's, after the report is brought back into view.
                    const phone = innerWidth <= 640;
                    if (phone) pane.scrollTop = 0;
                    const headNode = node('.pane__head'), head = rect(headNode);
                    const heading = rect(node('.pane__heading')), actions = rect(node('#run-actions'));
                    const style = getComputedStyle(headNode);
                    const contentWidth = head.width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
                    const fields = [...pane.querySelectorAll('.pane__meta > span[id], #run-usage, #run-timing, #run-identity, #run-terminal')]
                        .filter(element => element.textContent && !element.matches('.run-assessed--print-only, #run-print-elapsed'));
                    const textFits = element => {
                        const box = rect(element), range = document.createRange();
                        range.selectNodeContents(element);
                        const lines = [...range.getClientRects()];
                        return box.width > 0 && box.height > 0 && inside(box, heading) && inside(box, head)
                            && inside(box, viewport) && element.scrollWidth <= element.clientWidth + 1
                            && element.scrollHeight <= element.clientHeight + 1 && lines.length > 0
                            && lines.every(line => inside(line, box) && hit(element, line));
                    };
                    const headChecks = {
                        noOverflow: headNode.scrollWidth <= headNode.clientWidth + 1 && inside(head, viewport),
                        metadataFits: fields.every(textFits),
                        clipped: fields.filter(element => !textFits(element)).map(element => element.id),
                        controlsReachable: [...pane.querySelectorAll('#run-actions :is(a, button)')]
                            .filter(element => !element.closest('[hidden]')).every(element => {
                                const box = rect(element);
                                return box.width >= 44 && box.height >= 24 && inside(box, head)
                                    && inside(box, viewport) && hit(element, box);
                            }),
                    };
                    const prose = node('article.prose');
                    if (phone) prose.scrollIntoView({block: 'start'});
                    const headAfter = rect(headNode);
                    const body = rect(node('#run-body')), report = rect(prose);
                    const visibleReport = {
                        left: Math.max(body.left, report.left, 0), right: Math.min(body.right, report.right, innerWidth),
                        top: Math.max(body.top, report.top, 0), bottom: Math.min(body.bottom, report.bottom, innerHeight),
                    };
                    const readable = selector => rect(node(selector)).width >= 4 * parseFloat(getComputedStyle(node(selector)).fontSize);
                    return {
                        checks: {
                            noOverflow: headChecks.noOverflow,
                            arrangement: innerWidth <= 640
                                ? heading.width >= contentWidth - 1 && actions.top >= heading.bottom - 1
                                : actions.left >= heading.right - 1 && Math.abs(actions.top - heading.top) <= 1,
                            metadataFits: headChecks.metadataFits,
                            // A plain completion is folded under "Technical details"; any other
                            // ending keeps its reason in the line, and must be readable there.
                            sourceReadable: readable('#run-sources'),
                            terminalReadable: Boolean(node('#run-terminal').closest('details:not([open])'))
                                || readable('#run-terminal'),
                            // The controls on show: what is behind More is not on the page until asked for.
                            controlsReachable: headChecks.controlsReachable,
                            // At least six ordinary text lines, not merely a nonzero offscreen box.
                            reportUsable: body.top >= headAfter.bottom - 1 && visibleReport.bottom - visibleReport.top >= 120
                                && visibleReport.right - visibleReport.left >= 200 && hit(prose, visibleReport),
                        },
                        headHeight: head.height, headingWidth: heading.width,
                        sourceWidth: rect(node('#run-sources')).width, terminalWidth: rect(node('#run-terminal')).width,
                        visibleReportHeight: visibleReport.bottom - visibleReport.top,
                        clippedFields: headChecks.clipped,
                    };
                }""")
                assert all(layout["checks"].values()), (
                    f"Run header {scenario} at {width}px ({'Chinese' if chinese else 'English'}): {layout!r}"
                )
                for field, expected in values.items():
                    assert page.locator(f"#{field}").text_content() == expected, field
                    if expected:
                        expect(page.locator(f"#{field}")).to_be_visible()
                # The PDF is the first control; the Markdown is the first behind More.
                expected_md_name = f"Browser-smoke-fixture-for-evidence-constrained-{run_id}.md"
                for index, (path, expected_name) in ((0, ("report.pdf", f"{run_id}.pdf")),
                                                     (1, ("report.docx", f"{run_id}.docx")),
                                                     (4, ("report", expected_md_name))):
                    expect(controls.nth(index)).to_have_attribute("href", f"/api/runs/{run_id}/{path}")
                    expect(controls.nth(index)).to_have_attribute("download", expected_name)
                # Seed focus immediately before the actions, then use real Tab
                # traversal through PDF, Word, Copy link and More; never activate them.
                controls.first.focus()
                page.keyboard.press("Shift+Tab")
                for index in range(4):
                    page.keyboard.press("Tab")
                    expect(controls.nth(index)).to_be_focused()
                    expect(controls.nth(index)).to_be_visible()
                    expect(controls.nth(index)).to_be_enabled()
        _assert_more_menu(page, chinese=chinese)
    finally:
        page.evaluate(set_metadata, original)
        page.set_viewport_size({"width": 1280, "height": 720})


def _exercise_run_title_toggle(
    browser, base_url: str, ids: dict[str, str], topics: dict[str, str],
) -> dict[str, int]:
    """Let a reader expand and fold a clipped run title without losing place."""
    refused: list[str] = []
    errors: list[str] = []
    settle = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    def no_extra_gap(page: Page) -> None:
        gap = page.evaluate("""() => {
            const title = document.querySelector('#run-title').getBoundingClientRect();
            const meta = document.querySelector('#run-head .pane__meta');
            return meta.getBoundingClientRect().top - title.bottom - parseFloat(getComputedStyle(meta).marginTop);
        }""")
        assert abs(gap) <= 1, f"Hidden run title toggle left {gap} px of empty space."

    def assert_line_height(node) -> None:
        ratio = node.evaluate("""el => {
            const style = getComputedStyle(el);
            const size = parseFloat(style.fontSize);
            const line = parseFloat(style.lineHeight);
            return Number.isFinite(line) && size > 0 ? line / size : 0;
        }""")
        assert ratio >= 1.4, (
            f"Run title line-height ratio {ratio:.3f} is below 1.4; tall scripts can clip at the top."
        )

    page: Page | None = None
    contexts = []
    try:
        owner = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1440, "height": 900})
        contexts.append(owner)
        owner.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
        owner.route("**/*", guard)
        page = owner.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        title = page.locator("#run-title")
        toggle = page.locator("#run-title-toggle")
        body = page.locator("#run-body")

        # Wide desktop (1440 x 900): mouse, keyboard, language switch, and scroll stability.
        page.goto(f"{base_url}/run/{ids['english_long']}", wait_until="domcontentloaded")
        expect(title).to_have_text(topics["english_long"])
        page.evaluate(settle)
        expect(toggle).to_be_visible()
        expect(toggle).to_have_text("Show full title")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_have_attribute("aria-controls", "run-title")
        compact_height = title.evaluate("node => node.clientHeight")
        assert title.evaluate("node => node.scrollHeight > node.clientHeight + 1")
        assert_line_height(title)

        page.locator('button.tab[data-view="report"]').click()
        expect(page.locator("article.prose")).to_be_visible()
        assert body.evaluate("el => { el.scrollTop = 600; return el.scrollTop; }") == 600

        toggle.click()
        expect(toggle).to_have_text("Show less")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_focused()
        expect(title).to_have_class(re.compile(r"\bpane__title--expanded\b"))
        assert_line_height(title)
        assert title.evaluate("node => node.clientHeight >= node.scrollHeight - 1")
        assert title.evaluate("node => node.clientHeight") > compact_height
        assert body.bounding_box()["height"] >= 900 / 2
        assert body.evaluate("el => el.scrollTop") == 600

        toggle.click()
        expect(toggle).to_have_text("Show full title")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_be_focused()
        assert title.evaluate("node => node.clientHeight") == compact_height
        assert body.evaluate("el => el.scrollTop") == 600

        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_focused()
        toggle.press("Space")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_be_focused()
        assert title.evaluate("node => node.clientHeight") == compact_height

        # Switching language redraws the run in Chinese using the existing Sources labels.
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(toggle).to_be_visible()
        expect(toggle).to_have_text("显示完整标题")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        toggle.focus()
        toggle.press("Enter")
        expect(toggle).to_have_text("收起标题")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_focused()
        toggle.press("Space")
        expect(toggle).to_have_text("显示完整标题")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_be_focused()
        page.locator("#ui-lang").select_option("English")
        expect(toggle).to_have_text("Show full title")

        # Opening another run (short topic) resets the expanded state and leaves no gap.
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        page.locator(f'button.runitem[data-run-id="{ids["short"]}"]').click()
        expect(page).to_have_url(f"{base_url}/run/{ids['short']}")
        expect(title).to_have_text(topics["short"])
        page.evaluate(settle)
        expect(title).not_to_have_class(re.compile(r"\bpane__title--expanded\b"))
        expect(toggle).to_be_hidden()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        no_extra_gap(page)
        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate(settle)
        expect(toggle).to_be_hidden()
        no_extra_gap(page)

        # Widening a title that only overflows on a phone removes the button.
        page.goto(f"{base_url}/run/{ids['mid']}", wait_until="domcontentloaded")
        expect(title).to_have_text(topics["mid"])
        page.evaluate(settle)
        expect(toggle).to_be_visible()
        _set_settled_width(page, 1440)
        page.evaluate(settle)
        expect(toggle).to_be_hidden()
        no_extra_gap(page)

        # Arabic stays right-to-left while collapsed and expanded.
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            page.goto(f"{base_url}/run/{ids['arabic']}", wait_until="domcontentloaded")
            expect(title).to_have_text(topics["arabic"])
            page.evaluate(settle)
            expect(title).to_have_attribute("dir", "auto")
            expect(title).to_have_attribute("lang", "ar")
            assert title.evaluate("node => getComputedStyle(node).direction") == "rtl"
            expect(toggle).to_be_visible()
            toggle.click()
            expect(toggle).to_have_attribute("aria-expanded", "true")
            assert title.evaluate("node => getComputedStyle(node).direction") == "rtl"
            assert title.evaluate("node => node.clientHeight >= node.scrollHeight - 1")
            toggle.click()
            expect(toggle).to_have_attribute("aria-expanded", "false")
            assert title.evaluate("node => getComputedStyle(node).direction") == "rtl"

        # 300 unbroken letters must not make the page scroll sideways at 320 px.
        page.set_viewport_size({"width": 320, "height": 720})
        page.goto(f"{base_url}/run/{ids['unbroken']}", wait_until="domcontentloaded")
        expect(title).to_have_text(topics["unbroken"])
        page.evaluate(settle)
        expect(toggle).to_be_visible()
        for expanded in (False, True):
            if expanded:
                toggle.click()
                expect(toggle).to_have_attribute("aria-expanded", "true")
            no_sideways = page.evaluate("""() => {
                const pane = document.querySelector('#pane-run');
                return document.documentElement.scrollWidth <= window.innerWidth + 1
                    && pane.scrollWidth <= pane.clientWidth + 1;
            }""")
            assert no_sideways, f"Unbroken 300-letter topic scrolled sideways (expanded={expanded})."

        # Phone touch context (390 x 844): tapping expands downwards and keeps focus.
        _refill_request_budget()
        touch = browser.new_context(
            locale=SMOKE_LOCALE, viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True,
        )
        contexts.append(touch)
        touch.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
        touch.route("**/*", guard)
        page = touch.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        t_title = page.locator("#run-title")
        t_toggle = page.locator("#run-title-toggle")
        page.goto(f"{base_url}/run/{ids['english_long']}", wait_until="domcontentloaded")
        expect(t_title).to_have_text(topics["english_long"])
        page.evaluate(settle)
        expect(t_toggle).to_be_visible()
        assert_line_height(t_title)
        compact_h = t_title.evaluate("node => node.clientHeight")
        title_top = t_title.bounding_box()["y"]
        body_top = page.locator("#run-body").bounding_box()["y"]
        t_toggle.tap()
        expect(t_toggle).to_have_text("Show less")
        expect(t_toggle).to_have_attribute("aria-expanded", "true")
        expect(t_toggle).to_be_focused()
        assert t_title.evaluate("node => node.clientHeight >= node.scrollHeight - 1")
        assert t_title.evaluate("node => node.clientHeight") > compact_h
        assert abs(t_title.bounding_box()["y"] - title_top) <= 1
        assert page.locator("#run-body").bounding_box()["y"] > body_top
        assert page.locator("#pane-run").evaluate("el => el.scrollTop") == 0
        t_toggle.tap()
        expect(t_toggle).to_have_text("Show full title")
        expect(t_toggle).to_have_attribute("aria-expanded", "false")
        expect(t_toggle).to_be_focused()
        assert t_title.evaluate("node => node.clientHeight") == compact_h

        # Shared-run visitor has the button too.
        _refill_request_budget()
        visitor = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1440, "height": 900})
        contexts.append(visitor)
        visitor.route("**/*", guard)
        page = visitor.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{base_url}/run/{ids['english_long']}", wait_until="domcontentloaded")
        expect(page.locator("#viewer-bar")).to_be_visible()
        v_title = page.locator("#run-title")
        v_toggle = page.locator("#run-title-toggle")
        page.evaluate(settle)
        expect(v_toggle).to_be_visible()
        v_compact = v_title.evaluate("node => node.clientHeight")
        v_toggle.click()
        expect(v_toggle).to_have_attribute("aria-expanded", "true")
        assert v_title.evaluate("node => node.clientHeight >= node.scrollHeight - 1")
        v_toggle.click()
        expect(v_toggle).to_have_attribute("aria-expanded", "false")
        assert v_title.evaluate("node => node.clientHeight") == v_compact

        # Fallback without ResizeObserver uses the shared character-length threshold.
        _refill_request_budget()
        fallback = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1440, "height": 900})
        contexts.append(fallback)
        fallback.add_init_script("window.ResizeObserver = undefined;")
        fallback.route("**/*", guard)
        page = fallback.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{base_url}/run/{ids['english_long']}", wait_until="domcontentloaded")
        expect(page.locator("#run-title")).to_have_text(topics["english_long"])
        expect(page.locator("#run-title-toggle")).to_be_visible()
        page.goto(f"{base_url}/run/{ids['short']}", wait_until="domcontentloaded")
        expect(page.locator("#run-title")).to_have_text(topics["short"])
        expect(page.locator("#run-title-toggle")).to_be_hidden()

        assert not refused, "The run-title journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the run-title journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        if page is not None:
            capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        for context in contexts:
            context.close()
    return {"run_title_toggle_cases": 6}


def _assert_heading_outline(page: Page, where: str) -> None:
    """No visible heading outside a report's own text is more than one level
    deeper than the heading before it (#699). The report's headings still
    count as the heading before; their own levels are the report's."""
    skips = page.evaluate("""() => {
        const skipped = [];
        let previous = 0;
        for (const heading of document.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
            if (!heading.getClientRects().length || getComputedStyle(heading).visibility === "hidden") continue;
            const level = Number(heading.tagName[1]);
            if (!heading.closest("article.prose") && level > previous + 1) {
                skipped.push(`H${previous} then H${level} "${heading.textContent.trim().slice(0, 60)}"`);
            }
            previous = level;
        }
        return skipped;
    }""")
    assert not skips, f"{where}: a heading skips a level: {skips}"


def _exercise_sample_print(page: Page, base_url: str) -> int:
    """Print every committed sample under dark mode without changing screen layout."""
    page.emulate_media(media="screen", color_scheme="dark")
    response = page.goto(f"{base_url}/samples", wait_until="domcontentloaded")
    assert response is not None and response.ok, "The public sample reader did not load."
    # The catalog is the expected list, so adding a sample cannot silently
    # reduce this contract to a hard-coded count that no longer matches.
    listed = page.request.get(f"{base_url}/api/samples")
    assert listed.status == 200, "The sample catalog did not answer."
    expected = [item["slug"] for item in listed.json()]
    assert expected, "The sample catalog is empty."
    # The samples whose run was given a decision context: their page carries
    # what was asked and the report's conclusion above the brief.
    with_decision = {item["slug"] for item in listed.json() if item.get("decision")}
    assert with_decision, "No committed sample was run with a decision context."
    cards = page.locator(".samples__list .sample-card")
    expect(cards).to_have_count(len(expected))
    slugs = []
    for index in range(cards.count()):
        href = cards.nth(index).get_attribute("href")
        assert href is not None, "A sample card has no deep link."
        slugs.append(urlsplit(href).path.rsplit("/", 1)[-1])
    assert slugs == expected, f"Cards do not match the catalog: {slugs!r} != {expected!r}"

    table_rows = 0
    folded_notes = 0
    card_checked = False
    scroll_checked = False
    download_checked = False
    verdicts_checked = 0
    for slug in slugs:
        response = page.goto(f"{base_url}/samples/{slug}", wait_until="domcontentloaded")
        assert response is not None and response.ok, f"Sample {slug} did not load."
        # The served report has a notice and an article too; wait for the script's.
        expect(page.locator("#sample-reader[data-served]")).to_have_count(0)
        notice = page.locator("#sample-reader > .samples__notice")
        report = page.locator("#sample-reader > article.prose")
        expect(notice).to_be_visible()
        expect(report).to_be_visible()
        page.evaluate("() => document.fonts.ready")
        # With the scorecard's fold open, its headings sit in order (#699).
        scorecard = page.locator("details.samples__scorecard")
        was_open = scorecard.count() > 0 and scorecard.evaluate("fold => fold.open")
        if scorecard.count():
            scorecard.evaluate("fold => { fold.open = true; }")
        _assert_heading_outline(page, f"sample {slug}")
        if scorecard.count():
            scorecard.evaluate("(fold, open) => { fold.open = open; }", was_open)

        if slug == "hyperloop":
            next_label = report.locator("p").filter(has_text="Next Steps:")
            expect(next_label).to_have_count(1)
            next_steps = next_label.locator("xpath=following-sibling::*[1]")
            assert next_steps.evaluate("el => el.tagName") == "OL", (
                "The Hyperloop sample's Next Steps must be an ordered list.")
            items = next_steps.locator(":scope > li")
            expect(items).to_have_count(3)
            expect(items.nth(0)).to_contain_text("Freedom-to-Operate")
            expect(items.nth(1)).to_contain_text("regulatory framework")
            expect(items.nth(2)).to_contain_text("experimental program")
            expect(items.nth(0).locator(".cite")).to_have_count(1)

        # The conclusion card, where the run was asked for one: the run page's
        # card on a committed report, read by the server from that report. Its
        # link marks the quoted paragraph in the report under it.
        verdict = page.locator("#sample-reader > .verdict-card")
        if slug in with_decision:
            verdicts_checked += 1
            # What was asked: the asset and the application; the owner and the
            # decision are the card's, under it (said twice until 2026-11-21).
            context = page.locator("#sample-reader > .samples__context")
            expect(context).to_contain_text("Utility-scale photovoltaic modules")
            expect(context).not_to_contain_text("Technology transfer office")
            expect(verdict).to_be_visible()
            # The four conditions the quoted passage introduces, under it.
            expect(verdict.locator(".verdict-card__items > li")).to_have_count(4)
            expect(verdict.locator(".verdict-card__verdict")).to_have_text("DEFER")
            expect(verdict.locator(".verdict-card__asked")).to_have_text(
                "Decision owner: Technology transfer office · Decision to make: License the technology")
            assert page.evaluate("""() => {
                const top = (selector) => document.querySelector(selector).getBoundingClientRect().top;
                return top(".samples__context") < top(".verdict-card") && top(".verdict-card") < top("#sample-reader > .brief");
            }"""), (slug, "The conclusion sits between what was asked and the brief.")
            verdict.locator(".verdict-card__open").click()
            found = page.locator("#sample-reader article.prose .prose__found")
            expect(found).to_have_count(1)
            expect(found).to_have_text("Decision applicability and conclusion: DEFER.")
            expect(found).to_be_focused()
            expect(found).to_be_in_viewport()
            page.evaluate("() => { document.querySelector('.prose__found')?.classList.remove('prose__found'); window.scrollTo(0, 0); }")
        else:
            expect(verdict).to_have_count(0)

        # One real download in Chromium, on the first sample only: the whole
        # smoke shares one rate-limit bucket. The saved file must be the
        # committed Markdown under the sample's name, not the display text.
        if not download_checked:
            download_checked = True
            link = page.locator("#sample-reader > .samples__download")
            expect(link).to_be_visible()
            with page.expect_download() as pending:
                link.click()
            download = pending.value
            assert download.suggested_filename == f"{slug}.md", (slug, download.suggested_filename)
            saved_path = download.path()
            assert saved_path is not None, (slug, "The download produced no file.")
            assert Path(saved_path).read_bytes().decode("utf-8") == samples.read_sample(slug), (
                slug, "The downloaded file is not the committed sample."
            )

        def screen_state():
            return page.evaluate("""() => {
                const selectors = [".samples__head", ".samples__intro", ".samples__list",
                    ".samples__reader", "#sample-reader .prose"];
                return Object.fromEntries(selectors.map((selector) => {
                    const element = document.querySelector(selector);
                    const style = getComputedStyle(element);
                    const rect = element.getBoundingClientRect();
                    return [selector, {
                        display: style.display, color: style.color,
                        background: style.backgroundColor, maxWidth: style.maxWidth,
                        x: rect.x, y: rect.y + window.scrollY, width: rect.width, height: rect.height,
                    }];
                }));
            }""")

        # The reviewer's notes end the report folded under one line that counts
        # them (result.js). Read here, before anything is printed.
        notes = page.locator("#sample-reader details.reviewer-notes")
        has_notes = notes.count() == 1
        if has_notes:
            folded_notes += 1
            assert notes.get_attribute("open") is None, f"The reviewer's notes of {slug} are not folded."
            expect(notes.locator("summary")).to_have_text(
                re.compile(r"^(Automatic proofreading|自动校对)[:：]? ?.+[.。]$"))
            expect(notes.locator(":scope > :not(summary)").first).to_be_hidden()
            assert page.evaluate(
                "() => document.querySelector('details.reviewer-notes').previousElementSibling.textContent"
            # A Chinese report names the record in Chinese (report_display.py).
            ) == ("自动校对记录" if slug == "uhvdc-transmission-zh" else "Reviewer Notes"), (
                slug, "The heading is not directly above its fold.")
            if slug == "uhvdc-transmission-zh":
                expect(page.locator("#sample-reader .brief__summary q")).to_have_attribute("lang", "zh-CN")
                expect(page.locator("#sample-reader .notes__text").first).to_have_attribute("lang", "zh-CN")
                expect(page.locator("#sample-reader .samples__toc a").first).to_have_attribute("lang", "zh-CN")
            # Registered after the page's own listener, so it sees what that one did.
            page.evaluate("""() => {
                window.__notesAtPrint = [];
                addEventListener("beforeprint", () => window.__notesAtPrint.push(
                    document.querySelector("details.reviewer-notes").open));
            }""")

        before = screen_state()
        # The sample reader updates both responsive folds when its width
        # media query changes. Chromium can deliver that event after the
        # screen media switch returns from a PDF print.
        folds = [page.locator("details.samples__scorecard"), page.locator(".samples__toc details")]
        screen_open = [fold.evaluate("el => el.open") for fold in folds]
        # The citation card is a screen-only popover; printing must not put it
        # on the page. Check it on the first sample that has a citation chip.
        citation = page.locator("#sample-reader .cite[data-cite]").first
        citation_open = not card_checked and citation.count() > 0
        if citation_open:
            card_checked = True
            # base.css scrolls the page smoothly. Click once the chip has come
            # to rest in view: a scroll still under way would carry it away
            # from the card placed beside it, which closes the card (#532).
            citation.scroll_into_view_if_needed()
            page.evaluate(COMES_TO_REST, None)
            citation.click()
            expect(page.locator("body > .cite-card")).to_be_visible()

        page.emulate_media(media="print", color_scheme="dark")
        # The brief and the scorecard are the page's reading of the run; paper
        # carries the report as the pipeline wrote it, as it did before them.
        for selector in (".samples__head", ".samples__intro", ".samples__others", ".samples__list",
                         ".samples__reader > .empty-note", ".samples__toc", ".samples__download",
                         ".samples__context", ".samples__reader > .verdict-card",
                         ".samples__reader > .brief", ".samples__scorecard", ".samples__next",
                         ".samples__neighbours", ".samples__name"):
            expect(page.locator(selector)).to_be_hidden()
        expect(notice).to_be_visible()
        expect(report).to_be_visible()
        if citation_open:
            expect(page.locator("body > .cite-card")).to_be_hidden()

        printed = page.evaluate("""() => {
            const $ = (selector) => document.querySelector(selector);
            const style = (element) => getComputedStyle(element);
            const reader = $("#sample-reader");
            const report = $("#sample-reader .prose");
            const reportElements = [report, ...report.querySelectorAll("*")];
            const badColors = reportElements
                .filter((element) => style(element).color !== "rgb(0, 0, 0)")
                .map((element) => `${element.tagName}.${element.className}: ${style(element).color}`);
            const badBackgrounds = reportElements
                .filter((element) => style(element).backgroundColor !== "rgb(255, 255, 255)")
                .map((element) => `${element.tagName}.${element.className}: ${style(element).backgroundColor}`);
            const headings = [...report.querySelectorAll("h1, h2, h3, h4")];
            const rows = [...report.querySelectorAll("tr")];
            const tableWraps = [...report.querySelectorAll(".table-wrap")];
            const rect = report.getBoundingClientRect();
            const readerRect = reader.getBoundingClientRect();
            return {
                bodyColor: style(document.body).color,
                bodyBackground: style(document.body).backgroundColor,
                sampleMaxWidth: style($(".samples")).maxWidth,
                reportMaxWidth: style(report).maxWidth,
                reportFillsReader: Math.abs(rect.width - readerRect.width) < 1,
                readerChildren: [...reader.children].map((element) => element.className),
                badColors, badBackgrounds,
                headingBreakInside: headings.map((element) => style(element).breakInside),
                headingBreakAfter: headings.map((element) => style(element).breakAfter),
                rowBreakInside: rows.map((element) => style(element).breakInside),
                tableHeaderDisplay: [...report.querySelectorAll("thead")]
                    .map((element) => style(element).display),
                tableWrapOverflow: tableWraps.map((element) => style(element).overflowX),
                tableRows: rows.length,
            };
        }""")
        assert printed["bodyColor"] == "rgb(0, 0, 0)", (slug, printed)
        assert printed["bodyBackground"] == "rgb(255, 255, 255)", (slug, printed)
        assert printed["sampleMaxWidth"] == "none", (slug, printed)
        assert printed["reportMaxWidth"] == "none" and printed["reportFillsReader"], (slug, printed)
        # The download link, the export buttons and contents are screen navigation; print hides them like the list.
        # Every committed sample has its run's scorecard, so every one has both blocks.
        # After the report, the samples either side of this one, then the way
        # to one's own: screen navigation too, and not on paper.
        # A sample run with a decision context has two blocks more above the
        # brief, both hidden on paper above.
        decided = ["samples__context", "verdict-card"] if slug in with_decision else []
        assert printed["readerChildren"] == [
            "samples__notice", "samples__download", "source-export", *decided, "brief", "samples__scorecard", "samples__toc", "prose",
            "samples__neighbours", "samples__next",
        ], (slug, printed)
        assert not printed["badColors"], (slug, printed["badColors"][:5])
        assert not printed["badBackgrounds"], (slug, printed["badBackgrounds"][:5])
        assert printed["headingBreakInside"] and all(
            value == "avoid" for value in printed["headingBreakInside"]
        ), (slug, printed["headingBreakInside"])
        assert all(value in {"avoid", "avoid-page"} for value in printed["headingBreakAfter"]), (
            slug, printed["headingBreakAfter"]
        )
        assert all(value == "avoid" for value in printed["rowBreakInside"]), (slug, printed["rowBreakInside"])
        assert all(value == "table-header-group" for value in printed["tableHeaderDisplay"]), (
            slug, printed["tableHeaderDisplay"]
        )
        assert all(value == "visible" for value in printed["tableWrapOverflow"]), (
            slug, printed["tableWrapOverflow"]
        )
        table_rows += printed["tableRows"]

        pdf = page.pdf(print_background=True)
        assert pdf.startswith(b"%PDF-"), f"Chromium did not produce a PDF for {slug}."
        if has_notes:
            # A folded section prints as its summary alone. Chromium announces
            # the print it makes this PDF from, and the page unfolds the notes
            # for it and folds them again afterwards.
            assert page.evaluate("() => window.__notesAtPrint") == [True], (
                slug, "The reviewer's notes were not unfolded for the print.")
            assert notes.get_attribute("open") is None, (slug, "The notes stayed open after the print.")
            assert page.evaluate(
                "() => Object.keys(document.querySelector('details.reviewer-notes').dataset)"
            ) == [], (slug, "The print left a mark on the notes.")
        page.emulate_media(media="screen", color_scheme="dark")
        for fold, was_open in zip(folds, screen_open, strict=True):
            expect(fold).to_have_js_property("open", was_open)
        if citation_open:
            citation.click()
            expect(page.locator("body > .cite-card")).to_have_count(0)
        after = screen_state()
        assert after == before, f"Print styles changed the screen layout for {slug}: {before!r} -> {after!r}"

        # On a wide screen the card is placed beside its chip. Scrolling inside
        # a long card leaves it open; scrolling the page moves the chip away
        # from it, so the card closes (#532). Checked on the first sample
        # with a chip that cites several sources.
        long_citation = page.locator('#sample-reader .cite[data-cite*=" "]').first
        if not scroll_checked and long_citation.count() > 0:
            scroll_checked = True
            long_citation.scroll_into_view_if_needed()
            page.evaluate(COMES_TO_REST, None)
            long_citation.click()
            long_card = page.locator("body > .cite-card")
            expect(long_card).to_be_visible()
            assert long_card.evaluate("card => card.scrollHeight > card.clientHeight"), (
                slug, "The citation card is too short to scroll inside.")
            long_card.hover()
            page.mouse.wheel(0, 120)
            page.wait_for_function("() => document.querySelector('body > .cite-card')?.scrollTop > 0")
            expect(long_card).to_be_visible()
            expect(long_citation).to_have_attribute("aria-expanded", "true")
            page.evaluate("() => window.scrollBy({ top: 120, behavior: 'instant' })")
            expect(long_card).to_have_count(0)
            expect(long_citation).to_have_attribute("aria-expanded", "false")

    assert table_rows > 0, "No committed sample exercised table-row pagination."
    assert folded_notes > 0, "No committed sample has reviewer's notes to fold."
    assert card_checked, "No committed sample exposed a citation chip to print."
    assert scroll_checked, "No committed sample has a chip citing several sources."
    assert verdicts_checked == len(with_decision), "Not every decision-support sample showed its conclusion."
    page.emulate_media(media="screen", color_scheme="light")
    return len(slugs)


def _exercise_run_print(page: Page, base_url: str, run_id: str) -> int:
    """Print a full run report in both themes and restore its screen layout."""
    report_markdown = samples.read_sample("perovskite-silicon-tandem")
    section_headings = re.findall(r"^##\s+(.+?)\s*$", report_markdown, flags=re.MULTILINE)
    references = re.findall(r"^\[([APM]\d+)\]\s+(.+)$", report_markdown, flags=re.MULTILINE)
    assert section_headings, "The full print fixture has no level-two section heading."
    assert references, "The full print fixture has no reference entry."
    last_section = section_headings[-1]
    reference_id, reference_body = references[-1]
    # The rest of an entry can wrap differently in a PDF. Its label, title and
    # publisher are the stable leading identity before the publication fields.
    last_reference = f"[{reference_id}] {reference_body.split(' Published:', 1)[0]}"

    page.emulate_media(media="screen", color_scheme="light")
    response = page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
    assert response is not None and response.ok, "The full-report run page did not load."
    expect(page.locator("#viewer-bar")).to_be_visible()
    expect(page.locator("#run-pill")).to_have_text("completed")
    open_panel = page.locator(".panel:not([hidden])")
    expect(open_panel).to_have_count(1)
    page.emulate_media(media="print", color_scheme="light")
    assert open_panel.evaluate("element => getComputedStyle(element).display") != "none"
    assert (open_panel.text_content() or "").strip(), "Printing the initially open panel produced a blank page."
    page.emulate_media(media="screen", color_scheme="light")
    page.locator('button.tab[data-view="report"]').click()
    report = page.locator('.panel[data-view="report"] article.prose')
    expect(report).to_be_visible()
    expect(report).to_contain_text(last_section)
    assert page.locator("#run-actions").locator("button, a").count() > 0, (
        "The finished run exposed no actions for the print sheet to omit."
    )
    assert page.locator('.panel:not([data-view="report"])').count() > 0, (
        "The print check needs another tab panel to prove it is omitted."
    )
    expect(page.locator("#run-title")).to_have_text("Perovskite-silicon tandem solar cells")
    expect(page.locator("#run-assessed")).to_have_text(_assessed(run_id, run_id))

    def screen_state() -> dict:
        return page.evaluate("""() => {
            const selectors = [".workbench", ".main", "#pane-run", "#run-body",
                '.panel[data-view="report"] article.prose'];
            return Object.fromEntries(selectors.map((selector) => {
                const element = document.querySelector(selector);
                const style = getComputedStyle(element);
                const rect = element.getBoundingClientRect();
                return [selector, {
                    display: style.display, overflowX: style.overflowX, overflowY: style.overflowY,
                    x: rect.x, y: rect.y + scrollY, width: rect.width, height: rect.height,
                    clientWidth: element.clientWidth, clientHeight: element.clientHeight,
                    scrollWidth: element.scrollWidth, scrollHeight: element.scrollHeight,
                    scrollTop: selector === "#run-body" ? element.scrollTop : null,
                }];
            }));
        }""")

    # The page folds the contents list while Chromium makes the PDF, on a sheet
    # narrower than the window, and opens it again a moment after page.pdf()
    # has returned. If the folded list is on screen for a frame, Chromium's scroll
    # anchoring answers the opening by scrolling the report on by the list's
    # height. Without anchoring, the layout has to return to exactly what it was.
    page.locator("#run-body").evaluate("node => { node.style.overflowAnchor = 'none'; }")
    contents = page.locator('.panel[data-view="report"] > nav.report-toc details')
    page_counts: list[int] = []
    for theme in ("light", "dark"):
        page.emulate_media(media="screen", color_scheme=theme)
        page.evaluate("theme => { document.documentElement.dataset.theme = theme; }", theme)
        citation = report.locator(".cite[data-cite]").first
        expect(citation).to_be_visible()
        citation.click()
        expect(page.locator("body > .cite-card")).to_be_visible()
        before = screen_state()
        contents_open = contents.evaluate("details => details.open")

        page.emulate_media(media="print", color_scheme=theme)
        printed = page.evaluate("""() => {
            const one = (selector) => document.querySelector(selector);
            const style = (selector) => getComputedStyle(one(selector));
            const box = (selector) => {
                const element = one(selector);
                const computed = getComputedStyle(element);
                const height = element.computedStyleMap?.().get("height")?.toString() ?? computed.height;
                return {
                    height, overflowX: computed.overflowX, overflowY: computed.overflowY,
                    clientHeight: element.clientHeight, scrollHeight: element.scrollHeight,
                };
            };
            const hidden = [".sidebar", ".mobilebar", "#run-actions", ".tabs", ".toasts",
                ".cite-card", "#run-notify"];
            const article = '.panel[data-view="report"] article.prose';
            const score = one(".report-score");
            return {
                hidden: Object.fromEntries(hidden.map(selector => [selector, style(selector).display])),
                runUsage: [...document.querySelectorAll("#run-head .run-usage")]
                    .map(element => getComputedStyle(element).display),
                otherPanels: [...document.querySelectorAll('.panel:not([data-view="report"])')]
                    .map(element => getComputedStyle(element).display),
                workbench: box(".workbench"), main: box(".main"), pane: box("#pane-run"),
                body: box("#run-body"),
                rootScheme: style("html").colorScheme,
                bodyColor: style("body").color, bodyBackground: style("body").backgroundColor,
                reportColor: style(article).color, reportBackground: style(article).backgroundColor,
                scoreColor: score ? getComputedStyle(score).color : null,
                scoreBackground: score ? getComputedStyle(score).backgroundColor : null,
                reportPanelDisplay: style('.panel[data-view="report"]').display,
                titleDisplay: style("#run-title").display,
                titleLineClamp: style("#run-title").webkitLineClamp,
                titleOverflow: style("#run-title").overflow,
                assessedDisplay: style("#run-assessed").display,
            };
        }""")
        assert all(value == "none" for value in printed["hidden"].values()), (theme, printed)
        assert printed["runUsage"] and all(value == "none" for value in printed["runUsage"]), (
            theme, printed,
        )
        assert printed["otherPanels"] and all(value == "none" for value in printed["otherPanels"]), (
            theme, printed,
        )
        for name in ("workbench", "main", "pane", "body"):
            box = printed[name]
            assert box["height"] == "auto", (theme, name, box)
            assert (box["overflowX"], box["overflowY"]) == ("visible", "visible"), (theme, name, box)
            assert box["scrollHeight"] <= box["clientHeight"] + 1, (theme, name, box)
        assert printed["bodyColor"] == printed["reportColor"] == "rgb(0, 0, 0)", (theme, printed)
        assert printed["bodyBackground"] == printed["reportBackground"] == "rgb(255, 255, 255)", (
            theme, printed,
        )
        if printed["scoreColor"] is not None:
            assert printed["scoreColor"] == "rgb(0, 0, 0)", (theme, printed)
            assert printed["scoreBackground"] == "rgb(255, 255, 255)", (theme, printed)
        assert printed["rootScheme"] == "light", (theme, printed)
        assert printed["reportPanelDisplay"] != "none", (theme, printed)
        assert printed["titleDisplay"] != "none" and printed["assessedDisplay"] != "none", (theme, printed)
        assert printed["titleLineClamp"] == "none" and printed["titleOverflow"] == "visible", (
            theme, printed,
        )

        pdf = page.pdf(format="A4", print_background=True)
        document = pdfium.PdfDocument(pdf)
        try:
            pages = [document[index].get_textpage().get_text_range() for index in range(len(document))]
        finally:
            document.close()
        assert len(pages) > 1, (theme, "The full run report still printed as one page.")
        pdf_text = " ".join(" ".join(pages).split())
        second_half_text = " ".join(" ".join(pages[len(pages) // 2:]).split())
        assert last_section in second_half_text, (theme, last_section)
        assert last_reference in pdf_text, (theme, last_reference)
        page_counts.append(len(pages))

        page.emulate_media(media="screen", color_scheme=theme)
        if theme == "light":
            # Printing can dispatch a resize, which closes the citation card.
            # Force this path in one theme; leave the other unforced.
            page.evaluate("() => window.dispatchEvent(new Event('resize'))")
            expect(page.locator("body > .cite-card")).to_have_count(0)
        # Escape is idempotent even if a late resize has just closed the card.
        # Clicking the chip would toggle a closed card back open.
        page.keyboard.press("Escape")
        expect(page.locator("body > .cite-card")).to_have_count(0)
        expect(contents, f"The contents list did not return to its state before the {theme} print.").to_have_js_property(
            "open", contents_open)
        after = screen_state()
        assert after == before, f"Run print changed the {theme} screen layout: {before!r} -> {after!r}"

    assert page_counts[0] == page_counts[1], f"The themes printed different page counts: {page_counts!r}"
    page.evaluate("() => { document.documentElement.dataset.theme = 'light'; }")
    page.emulate_media(media="screen", color_scheme="light")
    return page_counts[0]


_CONTENTS_STATE = """() => {
    const reader = document.querySelector("#sample-reader");
    const toc = reader.querySelector(":scope > nav.samples__toc");
    const article = reader.querySelector(":scope > article.prose");
    const box = (element) => {
        const rect = element.getBoundingClientRect();
        return { x: rect.x, y: rect.y, right: rect.right, bottom: rect.bottom };
    };
    const headings = [...article.querySelectorAll("h2")];
    return {
        tocs: document.querySelectorAll(".samples__toc").length,
        label: toc.getAttribute("aria-label"),
        summary: toc.querySelector("summary").textContent,
        open: toc.querySelector("details").open,
        headings: headings.map((heading) => [heading.id, heading.textContent]),
        links: [...toc.querySelectorAll("a")].map((link) => [link.getAttribute("href"), link.textContent]),
        idCounts: headings.map((heading) => document.querySelectorAll(`[id="${heading.id}"]`).length),
        reader: box(reader), toc: box(toc), list: box(toc.querySelector("details")), article: box(article),
        clientWidth: document.documentElement.clientWidth,
        scrollWidth: document.documentElement.scrollWidth,
    };
}"""


_LARGE_TEXT_FIT = """() => {
    const root = document.documentElement;
    const badge = document.querySelector(".brief__badge");
    const card = badge && badge.closest(".brief");
    return {
        clientWidth: root.clientWidth,
        scrollWidth: root.scrollWidth,
        badgeInside: Boolean(
            badge &&
            card &&
            badge.getBoundingClientRect().right <= card.getBoundingClientRect().right + 1 &&
            badge.getBoundingClientRect().left >= card.getBoundingClientRect().left - 1
        ),
    };
}"""


# #720: Tab to a citation chip far into a later section moves the page in one
# step, which carries that section's heading past the contents band (80 px
# below the top of the scrolling area down to 30% of its height) without the
# heading ever being inside it. The chip is a screen or more below its
# heading, so however the browser brings it into view, the heading ends up
# above the band.
_FOCUS_BEFORE_CHIP = """({ article, scroller, section }) => {
    const root = document.querySelector(article);
    const pane = scroller ? document.querySelector(scroller) : null;
    const height = pane ? pane.clientHeight : innerHeight;
    const top = pane ? pane.getBoundingClientRect().top : 0;
    const headings = [...root.querySelectorAll("h2")];
    const heading = headings[section - 1];
    const next = headings[section] ?? null;
    const inSection = (element) => Boolean(heading.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING)
        && (!next || Boolean(next.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_PRECEDING));
    const tabbable = [...root.querySelectorAll('a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])')];
    const chip = tabbable.find((element) => element.matches(".cite") && inSection(element)
        && element.getBoundingClientRect().top - heading.getBoundingClientRect().top >= height);
    if (!chip || tabbable.indexOf(chip) < 1) return null;
    tabbable[tabbable.indexOf(chip) - 1].focus({ preventScroll: true });
    return {
        headingTop: heading.getBoundingClientRect().top - top, height,
        chip: [...root.querySelectorAll(".cite")].indexOf(chip), heading: heading.id,
    };
}"""


def _tab_to_later_chip(page: Page, nav, *, article: str, scroller: str | None, section: int) -> None:
    """Focus the element just before a chip in `section` without scrolling, press Tab,
    and check that the section's link is the one marked (#720)."""
    before = page.evaluate(_FOCUS_BEFORE_CHIP, {"article": article, "scroller": scroller, "section": section})
    assert before is not None, (section, "no citation chip a screen below this section's heading")
    assert before["headingTop"] > 0.3 * before["height"], (section, "the heading is already above the band", before)
    page.keyboard.press("Tab")
    page.wait_for_function(
        "({ article, chip }) => document.activeElement === document.querySelector(article).querySelectorAll('.cite')[chip]",
        arg={"article": article, "chip": before["chip"]},
    )
    after = page.evaluate("""({ scroller, heading }) => {
        const pane = scroller ? document.querySelector(scroller) : null;
        return document.getElementById(heading).getBoundingClientRect().top - (pane ? pane.getBoundingClientRect().top : 0);
    }""", {"scroller": scroller, "heading": before["heading"]})
    assert after < 80, (section, "the jump left the heading inside the band, so it would not test #720", after)
    expect(nav.locator("a").nth(section - 1)).to_have_attribute("aria-current", "location")
    expect(nav.locator('a[aria-current="location"]')).to_have_count(1)


def _exercise_sample_contents(page: Page, base_url: str) -> int:
    """Link every section of every committed sample, beside the report or above it (#285).

    A contents link changes only the URL fragment, and Chromium fires popstate
    for that; the reader used to answer popstate by reading and rendering the
    sample again. So each jump also checks that the article is the same node
    and that no second read of the sample went out.
    """
    listed = page.request.get(f"{base_url}/api/samples")
    assert listed.status == 200, "The sample catalog did not answer."
    catalog = listed.json()
    slugs = [item["slug"] for item in catalog]
    assert len(slugs) >= 2, "The contents journey needs two samples."
    reads: list[str] = []
    others = page.locator("#sample-others")

    def record_read(request) -> None:
        path = urlsplit(request.url).path
        if path.startswith("/api/samples/"):
            reads.append(path.rsplit("/", 1)[-1])

    def shown() -> None:
        expect(page.locator("#sample-reader > nav.samples__toc a").first).to_be_attached()
        page.evaluate("() => { window.__smokeArticle = document.querySelector('#sample-reader > article'); }")

    def load(slug: str, fragment: str = "") -> None:
        response = page.goto(f"{base_url}/samples/{slug}{fragment}", wait_until="domcontentloaded")
        assert response is not None and response.ok, f"Sample {slug} did not load."
        shown()

    def show(index: int) -> str:
        """Open a sample from its card, as a reader does. One read rather than a
        page load: the whole smoke shares one loopback rate-limit bucket
        (API_RATE_LIMIT_PER_MINUTE), and reloading the page per sample spent
        enough of it to turn later steps' requests into 429s. It presses Enter
        on the card and checks focus stays on the redrawn card (#603), or, on a
        phone, on the line the list folds into again (#1277)."""
        slug = slugs[index]
        if others.is_visible() and others.get_attribute("aria-expanded") == "false":
            others.focus()
            page.keyboard.press("Enter")
        # By its address, not its place: the Chinese interface has its own order (#1215).
        card = page.locator(f'.samples__list .sample-card[href="/samples/{slug}"]')
        card.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("(suffix) => location.pathname.endsWith(suffix)", arg=f"/{slug}")
        shown()
        selected = page.locator('.samples__list .sample-card[aria-current="page"]')
        expect(selected).to_have_attribute("href", f"/samples/{slug}")
        if others.is_visible():
            expect(others).to_have_attribute("aria-expanded", "false")
            expect(selected).to_be_hidden()
            expect(others).to_be_focused()
        else:
            expect(selected).to_be_focused()
        return slug

    def state(slug: str, label: str = "Contents") -> dict:
        current = page.evaluate(_CONTENTS_STATE)
        # Ids from a counter, not the heading text: one sample is in Chinese.
        expected = [[f"section-{number}", text] for number, (_, text) in enumerate(current["headings"], start=1)]
        assert current["headings"] and current["headings"] == expected, (slug, current["headings"])
        assert current["links"] == [[f"#{hid}", text] for hid, text in expected], (slug, current["links"])
        assert current["idCounts"] == [1] * len(expected), (slug, current["idCounts"])
        assert (current["tocs"], current["label"], current["summary"]) == (1, label, label), (slug, current)
        assert 0 <= current["toc"]["x"] and current["toc"]["right"] <= current["clientWidth"], (slug, current["toc"])
        return current

    def focus_in_contents(presses: int = 1) -> str | None:
        """Press Tab until focus is inside the contents (at most `presses` times); name what has it.

        Focus scrolls the page smoothly (base.css). Wait for the page to come
        to rest before the next key, as a person's next key press would: Enter
        sent within a few milliseconds of the Tab that focused a link races
        the scroll bringing that link into view, and can leave the page at the
        link instead of at the heading (e2e/scroll_wait.py has the numbers).
        """
        for _ in range(presses):
            page.keyboard.press("Tab")
            page.evaluate(COMES_TO_REST, None)
            focused = page.evaluate("""() => {
                const active = document.activeElement;
                return active.closest(".samples__toc") ? (active.getAttribute("href") ?? active.tagName) : null;
            }""")
            if focused:
                return focused
        return None

    def settle_at(section: str) -> None:
        # base.css scrolls smoothly: wait until the heading has come to rest near the
        # top. A heading missing while a re-rendered report loads is waited for too;
        # arrive() then names the re-read. A failure says where the heading stopped.
        page.evaluate(COMES_TO_REST, section)

    def arrive(slug: str, section: str, before: int) -> None:
        settle_at(section)
        assert urlsplit(page.url).fragment == section, (slug, page.url)
        assert reads[before:] == [], f"Following a contents link read {slug} again: {reads[before:]!r}"
        assert page.evaluate("() => document.querySelector('#sample-reader > article') === window.__smokeArticle"), (
            f"Following a contents link re-rendered {slug}."
        )

    page.on("request", record_read)
    try:
        page.set_viewport_size({"width": 1280, "height": 720})
        load(slugs[0])
        for index in range(len(slugs)):
            slug = show(index)
            wide = state(slug)
            assert wide["open"], (slug, "the contents start open beside the report")
            assert wide["toc"]["x"] >= wide["reader"]["right"], (slug, wide["reader"], wide["toc"])
            # Beside the report, not past the window's edge. (No report scrolls
            # sideways at phone width without contents either; the large-text
            # pass below checks phone widths directly.)
            assert wide["scrollWidth"] <= wide["clientWidth"], (slug, "horizontal scroll", wide)
            # Keyboard only: Tab from the language menu into the contents, then Enter.
            # Up to 80 presses: the decision sample's card quotes the four
            # conditions its passage introduces, each with its citation buttons,
            # and every card of the list and the notice's fold come first.
            page.focus("#ui-lang")
            assert focus_in_contents(80) == "SUMMARY", slug
            for target in ("#section-1", "#section-2", "#section-3"):
                assert focus_in_contents() == target, (slug, target)
            before = len(reads)
            page.keyboard.press("Enter")
            arrive(slug, "section-3", before)
            stuck = page.evaluate(_CONTENTS_STATE)["list"]
            assert 0 <= stuck["y"] <= 32, (slug, "the contents stay in view while reading", stuck)
            page.go_back()
            page.wait_for_function("() => !location.hash")
            assert reads[before:] == [] and page.evaluate(
                "() => document.querySelector('#sample-reader > article') === window.__smokeArticle"
            ), f"Back from a section of {slug} reloaded the sample."

        # #603: Enter on a card or Previous/Next link left focus on body when
        # the list and reader were redrawn. The final check guards against the
        # report arrival taking focus from a control reached while loading.
        neighbour = page.locator(".samples__neighbour").first
        previous_path = urlsplit(neighbour.get_attribute("href") or "").path
        neighbour.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("(path) => location.pathname === path", arg=previous_path)
        shown()
        expect(page.locator("#sample-reader")).to_be_focused()

        delayed = page.locator(f'.samples__neighbour[href="/samples/{slugs[-1]}"]')
        delayed_url = f"{base_url}/api/samples/{slugs[-1]}"
        held_reads: list[Route] = []

        def hold_read(route: Route) -> None:
            held_reads.append(route)
        try:
            page.route(delayed_url, hold_read)
            delayed.focus()
            page.keyboard.press("Enter")
            page.wait_for_function("(slug) => location.pathname.endsWith(slug)", arg=f"/{slugs[-1]}")
            expect(page.locator("#sample-reader")).to_be_focused()
            selected = page.locator('.samples__list .sample-card[aria-current="page"]')
            expect(selected).to_have_attribute("href", f"/samples/{slugs[-1]}")
            selected.focus()
            expect(selected).to_be_focused()
            deadline = time.monotonic() + 2
            while not held_reads and time.monotonic() < deadline:
                page.wait_for_timeout(10)
            assert held_reads, f"The delayed sample read for {slugs[-1]} was not intercepted."
            held_reads.pop().continue_()
            shown()
            expect(selected).to_be_focused()
        finally:
            for held in held_reads:
                held.continue_()
            page.unroute(delayed_url, hold_read)
        first_slug = slugs[0]
        second_slug = slugs[1]
        load(first_slug)
        second_card = page.locator(".samples__list .sample-card").nth(1)
        second_card.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{second_slug}")
        shown()

        page.go_back()
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{first_slug}")
        shown()
        expect(page.locator(f'.samples__list .sample-card[href="/samples/{first_slug}"]')).to_be_focused()

        page.go_forward()
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{second_slug}")
        shown()
        expect(page.locator(f'.samples__list .sample-card[href="/samples/{second_slug}"]')).to_be_focused()

        # A shared link to a section opens the report at that section.
        load(slugs[0], "#section-4")
        settle_at("section-4")
        expect(page.locator("#section-4")).to_be_focused()

        # #720: with reduced motion the page does not scroll smoothly, so Tab to a
        # chip in a later section moves it in one step. From section 2 to a chip in
        # section 3, then on to one in section 5.
        assert "perovskite-silicon-tandem" in slugs, slugs
        page.emulate_media(reduced_motion="reduce")
        if not urlsplit(page.url).path.endswith("/perovskite-silicon-tandem"):
            load("perovskite-silicon-tandem")
        reader_toc = page.locator("#sample-reader > nav.samples__toc")
        second = reader_toc.locator('a[href="#section-2"]')
        second.click()
        settle_at("section-2")
        expect(second).to_have_attribute("aria-current", "location")
        for section in (3, 5):
            _tab_to_later_chip(page, reader_toc, article="#sample-reader > article.prose", scroller=None, section=section)
        page.emulate_media(reduced_motion="no-preference")

        # #1277: a phone that follows a link to one sample gets its brief on the
        # first screen, not the cards of every sample. The list is one line that
        # opens from the keyboard and says whether it is open; /samples has the
        # cards and no line, through Back and Forward too.
        cards = page.locator(".samples__list .sample-card")
        name = page.locator("#sample-name")
        expect(others).to_be_hidden()
        expect(name).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 844})
        load("hyperloop")
        for language, line in (("Simplified Chinese", "其他示例（{}）"), ("English", "Other samples ({})")):
            page.select_option("#ui-lang", language)
            expect(others).to_have_text(line.format(len(slugs) - 1))
            expect(page.locator("#sample-reader > .brief")).to_be_visible()
            brief_top = page.evaluate(
                "() => document.querySelector('#sample-reader > .brief').getBoundingClientRect().top + window.scrollY")
            assert brief_top < 844, f"The brief of a named sample starts at {brief_top} px of a phone's screen in {language}."

        # #1326: that screen no longer said which sample it was. Each says its
        # name, as its card does, in the room the introduction leaves: without
        # the name the introduction is back, and the brief must not have
        # started higher then.
        named_screen = """() => {
            const name = document.querySelector("#sample-name");
            const { top, bottom } = name.getBoundingClientRect();
            const brief = () => document.querySelector("#sample-reader > .brief").getBoundingClientRect().top;
            const named = brief();
            name.hidden = true;
            const introduced = document.querySelector(".samples__intro p").getClientRects().length > 0;
            const unnamed = brief();
            name.hidden = false;
            return { top: top + window.scrollY, bottom: bottom + window.scrollY, named, unnamed, introduced,
                headings: [...document.querySelectorAll("h1")].filter((h1) => !h1.closest("article.prose")).length };
        }"""
        for language, translated in (("Simplified Chinese", True), ("English", False)):
            page.select_option("#ui-lang", language)
            for index, item in enumerate(catalog):
                slug = show(index)
                expect(name).to_have_text((translated and item.get("title_zh")) or item["title"])
                screen = page.evaluate(named_screen)
                assert 0 <= screen["top"] and screen["bottom"] <= 844, (slug, language, screen)
                assert screen["introduced"] and screen["named"] <= screen["unnamed"], (slug, language, screen)
                assert screen["headings"] == 1, (slug, language, screen)
            _assert_heading_outline(page, f"named sample on a phone in {language}")
        # The link to the next sample leads to its name, and Back to this one's.
        show(0)
        page.locator("#sample-reader > .samples__neighbours a").last.click()
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{slugs[1]}")
        shown()
        expect(name).to_have_text(catalog[1]["title"])
        expect(name).to_be_in_viewport(ratio=1)
        page.go_back()
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{slugs[0]}")
        shown()
        expect(name).to_have_text(catalog[0]["title"])
        expect(cards.first).to_be_hidden()
        others.focus()
        for expanded in ("true", "false"):
            page.keyboard.press("Enter")
            expect(others).to_have_attribute("aria-expanded", expanded)
            expect(cards).to_have_count(len(slugs))
            expect(cards.last).to_be_visible(visible=expanded == "true")
        response = page.goto(f"{base_url}/samples", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The sample list did not load."
        shown()
        expect(others).to_be_hidden()
        expect(name).to_be_hidden()
        show(0)
        page.go_back()
        page.wait_for_function("() => location.pathname === '/samples'")
        expect(cards.first).to_be_visible()
        expect(others).to_be_hidden()
        page.go_forward()
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{slugs[0]}")
        expect(cards.first).to_be_hidden()
        page.go_back()
        page.wait_for_function("() => location.pathname === '/samples'")
        expect(cards.first).to_be_visible()

        # Narrow: a closed block above the report, opened from the keyboard,
        # at /samples, which shows the first sample under every card.
        narrow = state(slugs[0])
        assert not narrow["open"], "The contents start closed above a narrow report."
        # Every card on the first screen, none past the edge and nothing that
        # scrolls sideways: until 2026-11-21 the cards were one sideways row
        # here, and at 717 px two and a half showed, the decision sample
        # seventh. The report still begins on the first screen. Each card
        # says its verdict under its title.
        cards_on_screen = """() => {
            const list = document.querySelector(".samples__list");
            const cards = [...list.querySelectorAll(".sample-card")];
            return {
                scrolls: list.scrollWidth > list.clientWidth || document.documentElement.scrollWidth > document.documentElement.clientWidth,
                inside: cards.every((card) => card.getBoundingClientRect().right <= document.documentElement.clientWidth),
                lastBottom: Math.round(Math.max(...cards.map((card) => card.getBoundingClientRect().bottom + window.scrollY))),
                readerTop: Math.round(document.querySelector("#sample-reader").getBoundingClientRect().top + window.scrollY),
                screen: window.innerHeight,
                verdicts: cards.filter((card) => card.querySelector(".sample-card__verdict")?.textContent.includes(" / 100 · ")).length,
                cards: cards.length,
                firstDecided: Boolean(cards[0]?.querySelector(".sample-card__decision")),
                next: document.querySelector("#sample-reader > .samples__next a")?.getAttribute("href") ?? null,
            };
        }"""
        row = page.evaluate(cards_on_screen)
        assert not row["scrolls"] and row["inside"], row
        assert row["lastBottom"] <= row["screen"] and row["readerTop"] < row["screen"], row
        assert row["verdicts"] == row["cards"] == len(slugs), row
        assert row["firstDecided"], "The sample with a decision conclusion is the first card"
        page.set_viewport_size({"width": 717, "height": 800})
        wide_row = page.evaluate(cards_on_screen)
        assert not wide_row["scrolls"] and wide_row["inside"] and wide_row["lastBottom"] <= wide_row["screen"], wide_row
        page.set_viewport_size({"width": 390, "height": 844})
        # The isolated app has no accounts, so the way on is the app itself.
        assert row["next"] == "/", row
        assert narrow["toc"]["bottom"] <= narrow["article"]["y"], (narrow["toc"], narrow["article"])
        assert abs(narrow["toc"]["x"] - narrow["article"]["x"]) < 1, (narrow["toc"], narrow["article"])
        expect(page.locator(".samples__toc a").first).to_be_hidden()
        page.focus("#ui-lang")
        assert focus_in_contents(80) == "SUMMARY"
        page.keyboard.press("Enter")
        expect(page.locator(".samples__toc a").first).to_be_visible()
        assert focus_in_contents() == "#section-1"
        before = len(reads)
        page.keyboard.press("Enter")
        arrive(slugs[0], "section-1", before)
        # Widening moves the contents beside the report, open; narrowing again closes them.
        page.set_viewport_size({"width": 1280, "height": 720})
        expect(page.locator(".samples__toc details")).to_have_attribute("open", "")
        # ...and the cards are the same wrapping grid at this width.
        assert page.evaluate("""() => {
            const list = document.querySelector(".samples__list");
            const tops = new Set([...list.querySelectorAll(".sample-card")].map((card) => Math.round(card.getBoundingClientRect().top)));
            return tops.size > 1 && list.scrollWidth <= list.clientWidth;
        }"""), "The cards are a wrapping grid at every width."
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator(".samples__toc details")).not_to_have_attribute("open", "")

        # A language switch and another sample each rebuild the one list.
        page.set_viewport_size({"width": 1280, "height": 720})
        page.select_option("#ui-lang", "Simplified Chinese")
        expect(page.locator(".samples__toc summary")).to_have_text("目录")
        state(slugs[0], "目录")
        page.select_option("#ui-lang", "English")
        expect(page.locator(".samples__toc summary")).to_have_text("Contents")
        state(show(1))

        # Large text at phone width: WCAG 1.4.4 asks for text at 200% without
        # loss of content, so with the font at 32 px the badge must wrap inside
        # its card and nothing may scroll sideways, in every sample, in English
        # and in Chinese (#705). (At 320 px the top bar is also too wide; that
        # is a separate issue.)
        session = page.context.new_cdp_session(page)
        session.send("Page.setFontSizes", {"fontSizes": {"standard": 32}})
        try:
            for width in (390, 360):
                page.set_viewport_size({"width": width, "height": 844})
                # Every sample in every interface language (#705), not in
                # English with Chinese checked on one sample only: the
                # per-sample loop runs once per language, Chinese first.
                for language, summary in (("Simplified Chinese", "目录"), ("English", "Contents")):
                    page.select_option("#ui-lang", language)
                    expect(page.locator(".samples__toc summary")).to_have_text(summary)
                    for index in range(len(slugs)):
                        slug = show(index)
                        fit = page.evaluate(_LARGE_TEXT_FIT)
                        assert fit["scrollWidth"] <= fit["clientWidth"], (
                            slug, f"horizontal scroll at {width}px and 32px text in {language}", fit)
                        assert fit["badgeInside"], (
                            slug, f"badge past its card at {width}px and 32px text in {language}", fit)
                # Back to English for whatever follows the large-text pass.
                page.select_option("#ui-lang", "English")
                expect(page.locator(".samples__toc summary")).to_have_text("Contents")
        finally:
            session.send("Page.setFontSizes", {"fontSizes": {"standard": 16}})
            session.detach()
    finally:
        page.remove_listener("request", record_read)
        page.set_viewport_size({"width": 1280, "height": 720})
    return len(slugs)


# A reader who has stopped scrolling takes a moment to reach Back or a link.
# Both pages write the position into its history entry within 200 ms of a
# scroll (#698), so the moment is longer than that, and it starts after a
# frame: the page hears of a scroll in the frame that draws it.
_READER_PAUSE = "() => new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 300)))"


def _exercise_sample_reading_position(page: Page, base_url: str) -> int:
    """Back and Forward return to where each sample was left (#698).

    The reader draws a report after its reads answer, and the browser had
    restored the position before that: 4,000 px into a sample, the next sample
    and then Back left the page at 40 px.
    """
    listed = page.request.get(f"{base_url}/api/samples")
    assert listed.status == 200, "The sample catalog did not answer."
    first, second = (item["slug"] for item in listed.json()[:2])
    checked = 0

    def drawn(slug: str) -> None:
        # The report on screen goes as soon as another is asked for, so an
        # article under this address is this sample's.
        page.wait_for_function("(path) => location.pathname === path", arg=f"/samples/{slug}")
        expect(page.locator("#sample-reader[data-served]")).to_have_count(0)
        expect(page.locator("#sample-reader > article.prose")).to_be_visible()

    def read_to(top: int) -> int:
        page.evaluate("(top) => window.scrollTo({ top, behavior: 'instant' })", top)
        rested = page.evaluate(COMES_TO_REST, None)
        page.evaluate(_READER_PAUSE)
        return rested

    def returned(to: int, what: str) -> None:
        nonlocal checked
        rested = page.evaluate(COMES_TO_REST, None)
        assert abs(rested - to) <= 50, f"{what} left the page at {rested} px, not within 50 px of {to} px."
        checked += 1

    page.set_viewport_size({"width": 1280, "height": 720})
    response = page.goto(f"{base_url}/samples/{first}", wait_until="domcontentloaded")
    assert response is not None and response.ok, f"Sample {first} did not load."
    drawn(first)
    left_first = read_to(4000)
    assert left_first == 4000, f"The first sample is too short to leave at 4,000 px: {left_first}"
    # The link is at the foot of the report, and a pointer or a key would
    # bring the page down to it first. The script's click follows it from
    # where the reader is, which is the position #698 names.
    page.locator(f'.samples__neighbour[href="/samples/{second}"]').evaluate("link => link.click()")
    drawn(second)
    page.evaluate(COMES_TO_REST, None)
    reader_top = page.locator("#sample-reader").evaluate("node => node.getBoundingClientRect().top")
    assert 0 <= reader_top < 720, f"A sample opened from a link starts at its top; the reader is at {reader_top} px."
    left_second = read_to(1500)
    page.go_back()
    drawn(first)
    returned(left_first, "Back to the first sample")
    page.go_forward()
    drawn(second)
    returned(left_second, "Forward to the next sample")

    # A section link still lands on its heading, in an entry of its own. It is
    # followed straight away, before the 200 ms write: the click writes it.
    left_second = page.evaluate("""() => {
        window.scrollTo({ top: 4000, behavior: 'instant' });
        const left = window.scrollY;
        document.querySelector('.samples__toc a[href="#section-3"]').click();
        return left;
    }""")
    page.evaluate(COMES_TO_REST, "section-3")
    page.evaluate(_READER_PAUSE)
    page.go_back()
    page.wait_for_function("() => !location.hash")
    returned(left_second, "Back from a section")
    page.go_forward()
    page.wait_for_function("() => location.hash === '#section-3'")
    page.evaluate(COMES_TO_REST, "section-3")
    return checked


def _day(run_id: str) -> str:
    started = datetime.strptime(run_id[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    return f"{started.day} {started:%b} {started.year}"


def _assessed(first_id: str, own_id: str) -> str:
    """The reader's date, as run.js readerHeader writes it in English: in UTC,
    from the day the chain's first run began to the day this one did."""
    first, own = _day(first_id), _day(own_id)
    return f"Assessed {own} (UTC)" if first == own else f"Assessed {first} – {own} (UTC)"


# A run id of the right shape that no run has.
GONE_RUN = "20260101T000000Z-" + "0" * 32


def _assert_shared_reader_controls(browser, base_url: str, run_id: str, other_run_id: str) -> None:
    """Shared-link visitors can change interface language and theme on any width without signing in (#1457)."""
    def make_context(**kwargs):
        context = browser.new_context(locale=SMOKE_LOCALE, **kwargs)
        refused: list[str] = []
        auth_responses: list[tuple[str, int]] = []
        watching = {"on": False}

        def guard(route: Route) -> None:
            request = route.request
            parsed = urlsplit(request.url)
            if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD"}:
                refused.append(f"{request.method} {request.url}")
                route.abort("blockedbyclient")
                return
            if watching["on"] and (
                parsed.path == "/api/runs"
                or parsed.path.startswith("/api/auth/")
                or parsed.path.startswith("/api/access/")
            ):
                auth_responses.append((parsed.path, -1))
            route.continue_()

        def on_response(response) -> None:
            if watching["on"] and response.status in {401, 403}:
                auth_responses.append((urlsplit(response.url).path, response.status))

        context.route("**/*", guard)
        context.on("response", on_response)
        return context, refused, auth_responses, watching

    def bar_fits(page: Page, width: int, *, phone: bool, where: str) -> None:
        info = page.evaluate("""() => {
            const bar = document.querySelector("#mobilebar");
            const barRect = bar.getBoundingClientRect();
            const lang = document.querySelector("#viewer-lang").getBoundingClientRect();
            const theme = document.querySelector("#viewer-theme-toggle").getBoundingClientRect();
            const visibleCount = (selector) => [...document.querySelectorAll(selector)]
                .filter(el => el.getClientRects().length > 0).length;
            return {
                docScroll: document.documentElement.scrollWidth,
                docClient: document.documentElement.clientWidth,
                barScroll: bar.scrollWidth,
                barClient: bar.clientWidth,
                barHeight: barRect.height,
                lang: { left: lang.left, right: lang.right, height: lang.height, inside: lang.right <= barRect.right + 1 && lang.left >= barRect.left - 1 },
                theme: { left: theme.left, right: theme.right, height: theme.height, inside: theme.right <= barRect.right + 1 && theme.left >= barRect.left - 1 },
                langCount: visibleCount("#ui-lang, #landing-lang, #viewer-lang"),
                themeCount: visibleCount("[data-theme-toggle]"),
            };
        }""")
        assert info["docScroll"] <= info["docClient"], f"{where} at {width} px scrolls sideways: {info}"
        assert info["barScroll"] <= info["barClient"], f"{where} bar at {width} px overflows: {info}"
        assert info["lang"]["inside"] and info["theme"]["inside"], f"{where} controls leave bar at {width} px: {info}"
        assert info["lang"]["right"] <= width + 1 and info["theme"]["right"] <= width + 1, info
        assert info["langCount"] == 1 and info["themeCount"] == 1, f"{where} duplicate controls at {width} px: {info}"
        if phone:
            assert info["lang"]["height"] >= 44 and info["theme"]["height"] >= 44, (
                f"{where} controls under 44 px tall at {width} px: {info}"
            )

    def visible_controls(page: Page) -> dict[str, int]:
        return page.evaluate("""() => {
            const count = (selector) => [...document.querySelectorAll(selector)]
                .filter(el => el.getClientRects().length > 0).length;
            return {
                lang: count("#ui-lang, #landing-lang, #viewer-lang"),
                theme: count("[data-theme-toggle]"),
            };
        }""")

    # 1. Anonymous visitor across 320, 390, 1440, low window, keyboard, notice close, print and persistence.
    context, refused, auth_requests, watching = make_context()
    errors: list[str] = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        lang = page.locator("#viewer-lang")
        theme = page.locator("#viewer-theme-toggle")
        for where, url in (
            ("shared run", f"{base_url}/run/{run_id}"),
            ("shared compare", f"{base_url}/compare/{run_id}/{other_run_id}"),
        ):
            page.goto(url, wait_until="domcontentloaded")
            expect(page.locator("html")).to_have_attribute("data-boot", "ready")
            if where == "shared run":
                expect(page.locator("#run-pill")).to_have_text("completed")
            else:
                expect(page.locator(".compare__row--overall")).to_be_visible()
            for width, height in ((320, 568), (390, 844), (1440, 900)):
                page.set_viewport_size({"width": width, "height": height})
                expect(page.locator("#mobilebar")).to_be_visible()
                expect(page.locator("#mobile-menu")).to_be_hidden()
                expect(lang).to_be_visible()
                expect(theme).to_be_visible()
                expect(page.locator("#ui-lang")).to_be_hidden()
                expect(page.locator("#theme-toggle")).to_be_hidden()
                bar_fits(page, width, phone=width <= 390, where=where)
            # English screen-reader names.
            expect(lang).to_have_attribute("aria-label", "Interface language")
            expect(theme).to_have_attribute("aria-label", "Switch to dark theme")
            # Switch at 320 px via keyboard; no auth requests, no overflow, report text unchanged.
            page.set_viewport_size({"width": 320, "height": 568})
            watching["on"] = True
            auth_requests.clear()
            lang.focus()
            lang.select_option("Simplified Chinese")
            expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
            expect(lang).to_be_focused()
            expect(lang).to_have_attribute("aria-label", "界面语言")
            expect(theme).to_have_attribute("aria-label", "切换到深色主题")
            if where == "shared run":
                page.locator('button.tab[data-view="report"]').click()
                expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
            else:
                expect(page.locator("#compare-title")).to_have_text("对比两次评估")
            bar_fits(page, 320, phone=True, where=f"{where} (zh)")
            lang.focus()
            page.keyboard.press("Tab")
            expect(theme).to_be_focused()
            assert theme.evaluate("el => getComputedStyle(el).outlineStyle") != "none", f"{where}: no focus ring"
            page.keyboard.press("Enter")
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            expect(theme).to_have_attribute("aria-label", "切换到浅色主题")
            watching["on"] = False
            assert not auth_requests, f"{where}: using visitor controls hit {auth_requests}"

            # Still work after closing the sign-in notice.
            if where == "shared run":
                page.locator("#viewer-close").click()
                expect(page.locator("#viewer-bar")).to_be_hidden()
                expect(lang).to_be_visible()
                expect(theme).to_be_visible()
                watching["on"] = True
                auth_requests.clear()
                lang.select_option("English")
                expect(page.locator("html")).to_have_attribute("lang", "en")
                theme.click()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                watching["on"] = False
                assert not auth_requests, f"After closing notice, visitor controls hit {auth_requests}"
                # Low window (phone held sideways) takes no more bar height than before (#1271).
                page.set_viewport_size({"width": 844, "height": 390})
                height = page.locator("#mobilebar").bounding_box()["height"]
                assert height <= 48, f"Low-window bar grew to {height} px"
                # Not printed.
                page.emulate_media(media="print")
                assert page.locator("#mobilebar").evaluate("el => getComputedStyle(el).display") == "none"
                page.emulate_media(media="screen")
            else:
                lang.select_option("English")
                theme.click()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")

        # Choice persists to the next page.
        page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
        expect(page.locator("html")).to_have_attribute("data-boot", "ready")
        page.locator("#viewer-lang").select_option("Simplified Chinese")
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
        assert page.evaluate("() => localStorage.getItem('ui-language')") == "Simplified Chinese"
        page.goto(f"{base_url}/samples", wait_until="domcontentloaded")
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
        assert not refused, "Visitor controls made forbidden requests: " + ", ".join(refused)
        assert not errors, "Visitor controls page errors: " + "; ".join(errors)
    finally:
        context.close()

    # 2. Touch phone (has_touch=True) taps theme toggle and switches language on both shared pages.
    touch_ctx, touch_refused, touch_auth, touch_watching = make_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True,
    )
    touch_page = touch_ctx.new_page()
    try:
        for url in (f"{base_url}/run/{run_id}", f"{base_url}/compare/{run_id}/{other_run_id}"):
            touch_page.goto(url, wait_until="domcontentloaded")
            expect(touch_page.locator("html")).to_have_attribute("data-boot", "ready")
            lang = touch_page.locator("#viewer-lang")
            theme = touch_page.locator("#viewer-theme-toggle")
            expect(lang).to_be_visible()
            expect(theme).to_be_visible()
            assert lang.bounding_box()["height"] >= 44 and theme.bounding_box()["height"] >= 44
            touch_watching["on"] = True
            touch_auth.clear()
            before = touch_page.locator("html").get_attribute("data-theme") or "light"
            theme.tap()
            expect(touch_page.locator("html")).to_have_attribute("data-theme", "dark" if before == "light" else "light")
            lang.select_option("Simplified Chinese")
            expect(touch_page.locator("html")).to_have_attribute("lang", "zh-CN")
            touch_watching["on"] = False
            assert not touch_auth, f"Touch controls hit {touch_auth}"
            lang.select_option("English")
        assert not touch_refused, "Touch controls made forbidden requests: " + ", ".join(touch_refused)
    finally:
        touch_ctx.close()

    # 3. Signing in on a shared page hides the bar controls so each control appears once.
    signin_ctx, signin_refused, _, _ = make_context(viewport={"width": 1440, "height": 900})
    signin_page = signin_ctx.new_page()
    try:
        signin_page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
        expect(signin_page.locator("html")).to_have_attribute("data-boot", "ready")
        expect(signin_page.locator("#viewer-lang")).to_be_visible()
        expect(signin_page.locator("#viewer-theme-toggle")).to_be_visible()
        assert visible_controls(signin_page) == {"lang": 1, "theme": 1}
        signin_page.locator("#viewer-sign-in").click()
        signin_page.locator("#gate-input").fill(ACCESS_CODE)
        signin_page.locator("#gate-submit").click()
        expect(signin_page.locator("#workbench")).to_have_attribute("data-viewer", "false")
        expect(signin_page.locator("#viewer-bar")).to_be_hidden()
        expect(signin_page.locator("#mobilebar")).to_be_hidden()
        expect(signin_page.locator("#viewer-lang")).to_be_hidden()
        expect(signin_page.locator("#viewer-theme-toggle")).to_be_hidden()
        expect(signin_page.locator("#ui-lang")).to_be_visible()
        expect(signin_page.locator("#theme-toggle")).to_be_visible()
        assert visible_controls(signin_page) == {"lang": 1, "theme": 1}
        signin_page.set_viewport_size({"width": 390, "height": 844})
        expect(signin_page.locator("#mobilebar")).to_be_visible()
        expect(signin_page.locator("#mobile-menu")).to_be_visible()
        expect(signin_page.locator("#viewer-lang")).to_be_hidden()
        expect(signin_page.locator("#viewer-theme-toggle")).to_be_hidden()
        signin_page.locator("#mobile-menu").click()
        expect(signin_page.locator("#ui-lang")).to_be_visible()
        expect(signin_page.locator("#theme-toggle")).to_be_visible()
        assert visible_controls(signin_page) == {"lang": 1, "theme": 1}
        signin_page.keyboard.press("Escape")
        signin_page.goto(f"{base_url}/compare/{run_id}/{other_run_id}", wait_until="domcontentloaded")
        expect(signin_page.locator("html")).to_have_attribute("data-boot", "ready")
        expect(signin_page.locator("#viewer-lang")).to_be_hidden()
        expect(signin_page.locator("#viewer-theme-toggle")).to_be_hidden()
        signin_page.set_viewport_size({"width": 1440, "height": 900})
        expect(signin_page.locator("#mobilebar")).to_be_hidden()
        assert visible_controls(signin_page) == {"lang": 1, "theme": 1}
        assert not signin_refused, "Sign-in control check made forbidden requests: " + ", ".join(signin_refused)
    finally:
        signin_ctx.close()


def _assert_notice_closes(context, base_url: str, run_id: str, other_run_id: str) -> None:
    """The bar over a shared report closes for the tab, by keyboard, and a new tab has it again."""
    def open_tab() -> Page:
        tab = context.new_page()
        tab.set_viewport_size({"width": 390, "height": 844})
        return tab

    def read(tab: Page, run: str) -> None:
        tab.goto(f"{base_url}/run/{run}", wait_until="domcontentloaded")
        expect(tab.locator("html")).to_have_attribute("data-boot", "ready")
        expect(tab.locator("#run-pill")).to_have_text("completed")

    page = open_tab()
    read(page, run_id)
    bar, close = page.locator("#viewer-bar"), page.get_by_role("button", name="Hide this notice")
    expect(bar).to_be_visible()
    # No menu button, so the site name starts at the bar's left padding.
    expect(page.locator("#mobile-menu")).to_be_hidden()
    left, padding = page.locator("#mobilebar .brand").evaluate(
        "el => [el.getBoundingClientRect().x, parseFloat(getComputedStyle(el.parentElement).paddingLeft)]")
    assert left == padding, f"The site name starts at {left} px, past the bar's {padding} px padding"
    box = close.bounding_box()
    assert box and box["width"] >= 24 and box["height"] >= 24, f"The close button is small: {box}"
    page.locator("#viewer-sign-in").focus()
    page.keyboard.press("Tab")
    expect(close).to_be_focused()
    assert close.evaluate("el => getComputedStyle(el).outlineStyle") != "none", "No focus ring"
    bar_height = bar.bounding_box()["height"]
    before = page.locator("#pane-run").bounding_box()["height"]
    page.keyboard.press("Enter")
    expect(bar).to_be_hidden()
    expect(page.locator("#main")).to_be_focused()
    gained = page.locator("#pane-run").bounding_box()["height"] - before
    assert abs(gained - bar_height) < 1, f"The report gained {gained} px of the bar's {bar_height}"
    for run in (run_id, other_run_id):
        read(page, run)
        expect(bar).to_be_hidden()

    another = open_tab()
    read(another, run_id)
    expect(another.locator("#viewer-bar")).to_be_visible()
    # Storage that cannot be written: closed for this page, back on a reload.
    another.add_init_script("Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };")
    read(another, run_id)
    another.get_by_role("button", name="Hide this notice").click()
    expect(another.locator("#viewer-bar")).to_be_hidden()
    expect(another.locator("#main")).to_be_focused()
    read(another, run_id)
    expect(another.locator("#viewer-bar")).to_be_visible()
    page.close()
    another.close()


def _exercise_shared_link_reader(browser, base_url: str, owned_pair: tuple[str, str],
                                 account_pair: tuple[str, str]) -> dict[str, int]:
    """What someone with no code is shown at a shared link, and where a link leads nowhere.

    A context of its own: no stored code, no session, as the colleague a
    report was forwarded to. Only GET and HEAD to the loopback server; any
    other request is aborted and fails the journey.
    """
    refused: list[str] = []
    errors: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        if urlsplit(request.url).hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Every /health the page asks for. Until 2026-11-28 a reader of a finished
    # report asked for it every second for as long as the tab stayed open.
    health_reads: list[str] = []
    page.on("request", lambda request: health_reads.append(request.url)
            if urlsplit(request.url).path == "/health" else None)
    pages = 0
    health_while_reading = -1
    try:
        # The code holder's resume read above with its owner's header, as the
        # reader of its link sees it (production run 20261120T131247Z had
        # "3:57", the tokens and "see your provider's console" over the report).
        stopped, resumed = owned_pair
        page.goto(f"{base_url}/run/{resumed}", wait_until="domcontentloaded")
        expect(page.locator("#viewer-bar")).to_be_visible()
        expect(page.locator("#run-pill")).to_have_text("completed")
        # The boot's one reading is all a reader's page asks for: none in the
        # next few seconds (main asked for three or four in this time).
        expect(page.locator("html")).to_have_attribute("data-boot", "ready")
        page.wait_for_timeout(500)
        before = len(health_reads)
        page.wait_for_timeout(3500)
        health_while_reading = len(health_reads) - before
        assert health_while_reading == 0, (
            f"A reader of a finished run asked for /health {health_while_reading} times in 3.5 s")
        head = page.locator("#run-head")
        expect(page.locator("#run-assessed")).to_have_text(_assessed(stopped, resumed))
        expect(page.locator("#run-model")).to_have_text(f"· Model: {UNPRICED_MODEL}")
        expect(page.locator("#run-elapsed")).to_have_text("· took 29:19 in all")
        for fold in ("#run-usage-details", "#run-timing-details", "#run-tech-details", "#run-lineage"):
            expect(page.locator(fold)).to_be_hidden()
        expect(page.locator("#run-sources")).to_have_text("")
        for said in ("token", "3:48", "continues an earlier run", "git:"):
            expect(head).not_to_contain_text(said)
        page.locator('button.tab[data-view="report"]').click()
        expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
        pages += 1

        # A run on an account's own keys, on a model with no price: its owner
        # is sent to their provider's console for the amount, a reader is not.
        account_stopped, account_resumed = account_pair
        page.goto(f"{base_url}/run/{account_resumed}", wait_until="domcontentloaded")
        expect(page.locator("#run-pill")).to_have_text("completed")
        expect(page.locator("#run-assessed")).to_have_text(_assessed(account_stopped, account_resumed))
        expect(page.locator("#run-elapsed")).to_have_text("· took 29:19 in all")
        expect(head).not_to_contain_text("provider's console")
        expect(head).not_to_contain_text("token")
        pages += 1

        # A link to a run that is not there, and this run's own link cut
        # short as a chat app may cut it: a page that says so, two ways on,
        # and none of "UNKNOWN", "Usage & cost" or "polling".
        # Age is a reason only where the deployment deletes runs at an age, and is said in its own number.
        kept = page.request.get(f"{base_url}/health").json().get("retention_days")
        for gone in (GONE_RUN, resumed[:26]):
            page.goto(f"{base_url}/run/{gone}", wait_until="domcontentloaded")
            notice = page.locator("#run-gone")
            expect(notice).to_be_visible()
            expect(notice.get_by_role("heading", level=1)).to_have_text("This assessment can no longer be opened")
            if kept:
                expect(page.locator("#run-gone-retention")).to_contain_text(f"keeps an assessment for {kept} days")
            else:
                expect(page.locator("#run-gone-retention")).to_be_hidden()
            expect(notice.get_by_role("link", name="See a sample report")).to_have_attribute("href", "/samples")
            expect(notice.get_by_role("link", name="Assess your own topic")).to_have_attribute("href", "/")
            expect(head).to_be_hidden()
            shown = page.locator("body").inner_text()
            for said in ("unknown", "polling", "usage & cost"):
                assert said not in shown.lower(), f"A gone run's page says {said!r}: {shown!r}"
            pages += 1
        notice.get_by_role("link", name="See a sample report").click()
        expect(page).to_have_url(f"{base_url}/samples")

        # An address that is no page: the site's own 404 page, still a 404,
        # in the reader's language and the other one on a switch.
        response = page.goto(f"{base_url}/pricing", wait_until="domcontentloaded")
        assert response is not None and response.status == 404, "A missing page must still answer 404"
        assert response.headers.get("content-type", "").startswith("text/html")
        assert "noindex" in response.headers.get("x-robots-tag", "")
        expect(page).to_have_title("Page not found · Academic Commercialization Assessment")
        english, chinese = page.locator('[data-lang-block="en"]'), page.locator('[data-lang-block="zh"]')
        expect(english.get_by_role("heading", level=1)).to_have_text("Page not found")
        expect(chinese).to_be_hidden()
        expect(english.get_by_role("link", name="Go to the home page")).to_have_attribute("href", "/")
        expect(english.get_by_role("link", name="Read a sample report")).to_have_attribute("href", "/samples")
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(chinese.get_by_role("heading", level=1)).to_have_text("找不到这个页面")
        expect(page).to_have_title("找不到这个页面 · 学术成果商业化评估")
        expect(english).to_be_hidden()
        page.locator("#ui-lang").select_option("English")
        expect(english.get_by_role("heading", level=1)).to_be_visible()
        pages += 1
        # A script asking for the same address, or for one under /api/, is answered as data.
        data = page.request.get(f"{base_url}/pricing", headers={"Accept": "application/json"})
        assert data.status == 404 and data.json() == {"detail": "Not Found"}
        gated = page.request.get(f"{base_url}/api/pricing", headers={"Accept": "text/html"})
        assert gated.status == 401 and "detail" in gated.json(), "The gate still answers /api/ first"

        _assert_notice_closes(context, base_url, resumed, account_resumed)
        _assert_shared_reader_controls(browser, base_url, resumed, account_resumed)
        pages += 2

        assert not refused, "The reader's journey made a request it must not: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the reader's journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - keep the picture of whatever the reader was shown
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"reader_pages": pages, "reader_refused_requests": len(refused),
            "reader_health_reads_in_3_5_s": health_while_reading}


def _exercise_pdf_downloads(browser, base_url: str, run_id: str, other_run_id: str) -> dict[str, int]:
    """PDF reads stay singular and complete even if the reader changes runs."""
    pdf_routes: list[Route] = []
    refused: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE, accept_downloads=True)
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or route.request.method not in {"GET", "HEAD"}:
            refused.append(f"{route.request.method} {route.request.url}")
            route.abort("blockedbyclient")
        elif parsed.path != f"/api/runs/{run_id}/report.pdf":
            route.continue_()
        else:
            pdf_routes.append(route)
            if len(pdf_routes) == 1:
                route.fulfill(status=500, content_type="application/json", body='{"detail":"fixture failure"}')

    context.route("**/*", intercept)
    page = context.new_page()
    try:
        run_url = f"{base_url}/run/{run_id}"
        page.goto(run_url, wait_until="domcontentloaded")
        page.locator('button.tab[data-view="report"]').click()
        expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
        pdf = page.locator(f'#run-actions a[href="/api/runs/{run_id}/report.pdf"]')
        pdf.focus()
        page.keyboard.press("Enter")
        notice = page.locator("#run-download-error")
        expect(notice).to_contain_text("The PDF could not be downloaded.")
        expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
        assert page.url == run_url
        page.select_option("#ui-lang", "Simplified Chinese")
        expect(notice).to_contain_text("无法下载 PDF。")
        with page.expect_download() as markdown_info:
            notice.get_by_role("link", name="改为下载已保存的 Markdown 报告。").click()
        assert REPORT_SENTINEL in Path(markdown_info.value.path()).read_text(encoding="utf-8")

        with page.expect_download() as pdf_info:
            pdf.press("Enter")
            expect(notice).to_be_hidden()
            wait_for_count(page, pdf_routes, 2, "PDF download requests")
            expect(pdf).to_have_attribute("aria-busy", "true")
            expect(pdf).to_contain_text("正在准备 PDF…")
            pdf.press("Enter")
            assert len(pdf_routes) == 2, "A second press sent another PDF request."
            pdf_routes[-1].fulfill(status=200, headers={
                "Content-Type": "application/pdf",
                "Content-Disposition": "attachment; filename=\"ACA-report.pdf\"; "
                                       "filename*=UTF-8''ACA-%E9%92%99%E9%92%9B%E7%9F%BF.pdf",
            }, body=b"%PDF-1.4\n% fixture\n")
        assert pdf_info.value.suggested_filename == "ACA-钙钛矿.pdf"
        expect(pdf).not_to_have_attribute("aria-busy", "true")

        # The requested PDF remains tied to its run after another run is opened.
        with page.expect_download() as moved_pdf_info:
            pdf.press("Enter")
            wait_for_count(page, pdf_routes, 3, "PDF download requests")
            expect(pdf).to_have_attribute("aria-busy", "true")
            page.locator(f'button.runitem[data-run-id="{other_run_id}"]').click()
            page.locator('button.tab[data-view="report"]').click()
            pdf_routes[-1].fulfill(status=200, headers={
                "Content-Type": "application/pdf",
                "Content-Disposition": "attachment; filename=\"ACA-report.pdf\"; "
                                       "filename*=UTF-8''ACA-%E9%92%99%E9%92%9B%E7%9F%BF.pdf",
            }, body=b"%PDF-1.4\n% fixture\n")
        assert moved_pdf_info.value.suggested_filename == "ACA-钙钛矿.pdf"
        expect(page.locator("#toasts")).to_contain_text(f"“{FIXTURE_TOPIC}”的 PDF 已下载。")

        # A failed read after navigation is reported for the requested run,
        # without replacing the other run's notice or report.
        page.locator(f'button.runitem[data-run-id="{run_id}"]').click()
        page.locator('button.tab[data-view="report"]').click()
        pdf = page.locator(f'#run-actions a[href="/api/runs/{run_id}/report.pdf"]')
        pdf.press("Enter")
        wait_for_count(page, pdf_routes, 4, "PDF download requests")
        expect(pdf).to_have_attribute("aria-busy", "true")
        page.locator(f'button.runitem[data-run-id="{other_run_id}"]').click()
        page.locator('button.tab[data-view="report"]').click()
        pdf_routes[-1].fulfill(status=500, content_type="application/json", body='{"detail":"fixture failure"}')
        expect(page.locator("#toasts")).to_contain_text(f"无法下载“{FIXTURE_TOPIC}”的 PDF。")
        expect(page.locator("#run-download-error")).to_be_hidden()
        expect(page.locator("article.prose")).to_be_visible()
    finally:
        context.close()
    assert not refused, "Requests outside the PDF journey: " + "; ".join(refused)
    return {"pdf_download_200": 2, "pdf_download_500": 2, "pdf_duplicate_requests": 0,
            "pdf_download_after_navigation": 1, "pdf_failure_toast_after_navigation": 1,
            "pdf_markdown_recovery_downloads": 1}


def _exercise_print_instead_of_pdf(browser, base_url: str, runs: dict[str, str]) -> dict[str, int]:
    """Arabic and Hindi readers print from the browser; the PDF export draws their text as black boxes (#1207).

    A browser that can't print says so in the page's language, and the button stays (#1391).
    """
    refused: list[str] = []
    errors: list[str] = []
    held: list[Route] = []
    hold = {"path": None}

    def guard(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or route.request.method not in {"GET", "HEAD"}:
            refused.append(f"{route.request.method} {route.request.url}")
            route.abort("blockedbyclient")
        elif parsed.path == hold["path"]:
            held.append(route)
        else:
            route.continue_()

    printed_after = 0
    print_refusals = 0
    word_downloads = 0
    for reader in (False, True):
        context = browser.new_context(locale=SMOKE_LOCALE)
        if not reader:
            context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
        # What is on screen at each call, in place of the browser's print dialog.
        context.add_init_script("""
            window.printed = [];
            window.print = () => window.printed.push(Boolean(
                document.querySelector('#run-body .panel[data-view="report"]:not([hidden]) .prose')));
        """)
        context.route("**/*", guard)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            for language, run_id in runs.items():
                pdf = page.locator(f'#run-actions a[href="/api/runs/{run_id}/report.pdf"]')
                button = page.locator("#run-actions .run-print")
                report_tab = page.locator('button.tab[data-view="report"]')
                sources_tab = page.locator('button.tab[data-view="checks"]')
                unprintable = language in ("Arabic", "Hindi")
                hold["path"] = f"/api/runs/{run_id}/report" if unprintable else None
                held.clear()
                page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
                expect(page.locator("#run-pill")).to_have_text("completed")
                word = page.locator(f'#run-actions a[href="/api/runs/{run_id}/report.docx"]')
                expect(word).to_have_text("Word")
                expect(word).to_be_visible()
                # A real download in both owner and shared-reader views, even
                # while the report GET is held for the print race below.
                with page.expect_download() as pending_word:
                    word.click()
                download = pending_word.value
                assert download.suggested_filename.endswith(".docx"), download.suggested_filename
                saved = download.path()
                assert saved is not None
                document = Document(BytesIO(Path(saved).read_bytes()))
                assert any(p.style.name == "Heading 1" for p in document.paragraphs), language
                word_downloads += 1
                if not unprintable:
                    expect(pdf).to_be_visible()
                    expect(button).to_have_count(0)
                    continue
                expect(button).to_have_text("Print or save as PDF")
                expect(pdf).to_have_count(0)
                expect(page.locator(f'#run-actions a[href="/api/runs/{run_id}/report"]')).to_have_count(1)

                # Pressed from another tab while the report is still being read.
                wait_for_count(page, held, 1, "report reads")
                sources_tab.click()
                button.press("Enter")
                expect(report_tab).to_have_attribute("aria-selected", "true")
                assert page.evaluate("window.printed") == [], "Printed before the report was drawn."
                hold["path"] = None
                held[0].continue_()
                page.wait_for_function("() => window.printed.length === 1")

                # And once it is drawn, with the other key.
                sources_tab.click()
                button.press("Space")
                expect(report_tab).to_have_attribute("aria-selected", "true")
                page.wait_for_function("() => window.printed.length === 2")
                assert page.evaluate("window.printed") == [True, True], "Printed without the report on screen."
                printed_after += 2
                expect(page.locator("#toasts .toast")).to_have_count(0)

                if not reader:  # the language menu is in the rail, which a reader does not have
                    page.select_option("#ui-lang", "Simplified Chinese")
                    expect(button).to_have_text("打印或另存为 PDF")
                    page.select_option("#ui-lang", "English")
                    expect(button).to_have_text("Print or save as PDF")
                    page.set_viewport_size({"width": 390, "height": 844})
                    assert button.evaluate("node => node.scrollWidth <= node.clientWidth"), "The label leaves its button."
                    page.set_viewport_size({"width": 1280, "height": 720})

                    for broken_print in (
                        "window.print = undefined",
                        "window.print = () => { throw new Error('refused'); }",
                    ):
                        page.evaluate(f"() => {{ {broken_print}; }}")
                        for interface, message in (
                            ("Simplified Chinese",
                             "此浏览器不能打印。请在手机或电脑自带的浏览器中打开本页，或下载 Markdown 版报告。"),
                            ("English",
                             "This browser can't print. Open this page in your phone's or computer's own browser, "
                             "or download the report as Markdown."),
                        ):
                            page.select_option("#ui-lang", interface)
                            page.evaluate("() => document.querySelector('#toasts').replaceChildren()")
                            button.press("Enter")
                            expect(page.locator("#toasts .toast--error")).to_have_text([message])
                            expect(button).to_be_visible()
                            print_refusals += 1
        finally:
            context.close()
    assert not refused, "Requests outside the print journey: " + "; ".join(refused)
    assert not errors, "Page errors in the print journey: " + "; ".join(errors)
    return {"print_instead_of_pdf_calls": printed_after, "print_unavailable_messages": print_refusals,
            "word_downloads": word_downloads}


def _exercise_owner_print_duration(browser, base_url: str, run_id: str, resumed_id: str) -> dict[str, int]:
    """The owner's paper uses the reader's duration without changing the screen clock (#1564)."""
    refused, errors = [], []
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1280, "height": 900})
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
    incomplete = False

    def guard(route: Route) -> None:
        request = route.request
        path = urlsplit(request.url)
        if path.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(request.url)
            route.abort("blockedbyclient")
            return
        if path.path == f"/api/runs/{run_id}/progress" or (incomplete and path.path == f"/api/runs/{resumed_id}/progress"):
            response = route.fetch()
            reply = response.json()
            if path.path == f"/api/runs/{run_id}/progress":
                reply["elapsed_seconds"] = 1264
            else:
                reply["lineage"]["combined"].update(elapsed_seconds=None, elapsed_complete=False)
            route.fulfill(response=response, json=reply)
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    observations = []
    try:
        for target, screen, english, chinese in (
            (run_id, "21:04", "took 21:04", "用时 21:04"),
            (resumed_id, "3:48", "took 29:19 in all", "合计用时 29:19"),
            (resumed_id, "3:48", "", ""),
        ):
            incomplete = not english
            page.goto(f"{base_url}/run/{target}", wait_until="domcontentloaded")
            page.locator('#run-body button.tab[data-view="report"]').click()
            for language, printed in (("English", english), ("Simplified Chinese", chinese)):
                page.locator("#ui-lang").select_option(language)
                expect(page.locator("article.prose")).to_be_visible()
                expect(page.locator("#run-elapsed")).to_have_text(screen)
                expect(page.locator("#run-assessed")).to_contain_text("Assessed" if language == "English" else "评估于")
                expect(page.locator("#run-assessed")).to_be_hidden()
                durations = page.locator("#run-elapsed, #run-print-elapsed")
                visible = "nodes => nodes.filter(n => n.getClientRects().length).map(n => n.textContent.trim())"
                assert durations.evaluate_all(visible) == [screen]
                page.emulate_media(media="print")
                expect(page.locator("#run-assessed")).to_be_visible()
                actual = durations.evaluate_all(visible)
                document = pdfium.PdfDocument(page.pdf(format="A4", print_background=False))
                try:
                    first_page = "".join(document[0].get_textpage().get_text_range().split())
                finally:
                    document.close()
                observations.append((target, language, actual, [f"· {printed}"] if printed else [],
                                     not printed or "".join(printed.split()) in first_page))
                page.emulate_media(media="screen")
                assert durations.evaluate_all(visible) == [screen]
        for target, language, actual, expected, on_paper in observations:
            assert actual == expected and on_paper, (target, language, actual, expected, on_paper)
    finally:
        context.close()
    assert not refused and not errors, (refused, errors)
    return {"owner_print_durations": len(observations)}


def _exercise_run_contents(browser, base_url: str, run_id: str, other_run_id: str) -> dict[str, int]:
    """A run's contents follows its report, language, owner history and scroll pane (#690)."""
    refused: list[str] = []
    errors: list[str] = []
    report_reads: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1280, "height": 900})
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    def record(request) -> None:
        path = urlsplit(request.url).path
        if path in {f"/api/runs/{run_id}/report", f"/api/runs/{other_run_id}/report"}:
            report_reads.append(path)

    context.route("**/*", guard)
    page = context.new_page()
    page.on("request", record)
    page.on("pageerror", lambda error: errors.append(str(error)))

    def contents_state() -> dict:
        return page.locator('.panel[data-view="report"]').evaluate("""panel => {
          const nav = panel.querySelector(':scope > nav.report-toc');
          const headings = [...panel.querySelectorAll(':scope > article.prose h2')];
          return {
            summary: nav.querySelector('summary').textContent,
            open: nav.querySelector('details').open,
            headings: headings.map(heading => [heading.id, heading.textContent]),
            links: [...nav.querySelectorAll('a')].map(link => [link.getAttribute('href'), link.textContent]),
            linkLangs: [...nav.querySelectorAll('a')].map(link => link.getAttribute('lang')),
            idCounts: headings.map(heading => document.querySelectorAll(`[id="${heading.id}"]`).length),
          };
        }""")

    try:
        response = page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The contents run page did not load."
        page.locator('button.tab[data-view="report"]').click()
        nav = page.locator('.panel[data-view="report"] > nav.report-toc')
        expect(nav).to_be_visible()
        state = contents_state()
        assert len(state["headings"]) == len(state["links"]) == 8, state
        # #742: the owner's header hides the assessment date on screen and prints it on paper.
        expected_date = _assessed(run_id, run_id)
        expect(page.locator("#run-assessed")).to_have_text(expected_date)
        assert page.locator("#run-assessed").evaluate("el => getComputedStyle(el).display") == "none"
        page.emulate_media(media="print")
        assert page.locator("#run-assessed").evaluate("el => getComputedStyle(el).display") != "none"
        page.emulate_media(media="screen")
        assert state["open"] is True and state["summary"] == "Contents", state
        assert state["headings"] == [[f"report-section-{index}", text]
                                     for index, (_, text) in enumerate(state["headings"], 1)], state
        assert state["links"] == [[f"#{heading_id}", text] for heading_id, text in state["headings"]]
        assert state["linkLangs"] == ["en"] * 8, state
        assert state["idCounts"] == [1] * 8, state

        before_url = page.url
        reads_before = len(report_reads)
        sixth = nav.locator("a").nth(5)
        sixth_id = (sixth.get_attribute("href") or "").removeprefix("#")
        sixth.click()
        expect(sixth).to_have_attribute("aria-current", "location")
        assert nav.locator('a[aria-current="location"]').count() == 1
        heading = page.locator(f'#{sixth_id}')
        expect(heading).to_be_focused()
        positions = page.evaluate("""id => {
          const pane = document.querySelector('#run-body').getBoundingClientRect();
          const target = document.getElementById(id).getBoundingClientRect();
          return { paneTop: pane.top, paneBottom: pane.bottom, headingTop: target.top };
        }""", sixth_id)
        assert positions["paneTop"] <= positions["headingTop"] < positions["paneBottom"], positions
        assert page.url == before_url and urlsplit(page.url).fragment == "", page.url
        assert len(report_reads) == reads_before, "Following contents re-read the report."

        last = nav.locator("a").nth(7)
        last_id = (last.get_attribute("href") or "").removeprefix("#")
        page.evaluate("""id => {
          const pane = document.querySelector('#run-body');
          const heading = document.getElementById(id);
          pane.scrollTop += heading.getBoundingClientRect().top - pane.getBoundingClientRect().top - 100;
        }""", last_id)
        expect(last).to_have_attribute("aria-current", "location")
        expect(sixth).not_to_have_attribute("aria-current", "location")

        # #720: the pane does not scroll smoothly, so Tab from section 2 to a chip
        # in section 3 moves it in one step.
        second = nav.locator("a").nth(1)
        second.click()
        expect(second).to_have_attribute("aria-current", "location")
        _tab_to_later_chip(page, nav, article='.panel[data-view="report"] > article.prose',
                           scroller="#run-body", section=3)

        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(page.locator('.panel[data-view="report"] .report-toc summary')).to_have_text("目录")
        translated = contents_state()
        assert translated["links"] == [[f"#{heading_id}", text] for heading_id, text in translated["headings"]]
        assert translated["idCounts"] == [1] * len(translated["headings"]), translated
        page.locator("#ui-lang").select_option("English")
        expect(page.locator('.panel[data-view="report"] .report-toc summary')).to_have_text("Contents")

        page.locator(f'button.runitem[data-run-id="{other_run_id}"]').click()
        page.locator('button.tab[data-view="report"]').click()
        expect(page.locator('.panel[data-view="report"] > nav.report-toc a').first).to_be_visible()
        other = contents_state()
        assert other["headings"] == [["report-section-1", "Other section only"]], other
        assert other["links"] == [["#report-section-1", "Other section only"]], other

        page.set_viewport_size({"width": 390, "height": 844})
        details = page.locator('.panel[data-view="report"] > nav.report-toc details')
        expect(details).not_to_have_attribute("open", "")
        details.locator("summary").click()
        phone_link = details.locator("a").first
        phone_id = (phone_link.get_attribute("href") or "").removeprefix("#")
        phone_link.click()
        phone_heading = page.locator(f'#{phone_id}')
        expect(phone_heading).to_be_focused()
        phone_position = page.evaluate("""id => {
          const pane = document.querySelector('#pane-run').getBoundingClientRect();
          const target = document.getElementById(id).getBoundingClientRect();
          return { paneTop: pane.top, paneBottom: pane.bottom, headingTop: target.top };
        }""", phone_id)
        assert phone_position["paneTop"] <= phone_position["headingTop"] < phone_position["paneBottom"], phone_position

        # #747: opening a section fragment in a new page opens its tab, scrolls
        # the heading to the top of the scrolling pane, and moves focus to it.
        for viewport, pane_selector in (({"width": 1280, "height": 900}, "#run-body"), ({"width": 390, "height": 844}, "#pane-run")):
            linked_page = context.new_page()
            try:
                linked_page.set_viewport_size(viewport)
                linked_page.on("pageerror", lambda error: errors.append(str(error)))
                linked_resp = linked_page.goto(f"{base_url}/run/{run_id}#{sixth_id}", wait_until="domcontentloaded")
                assert linked_resp is not None and linked_resp.ok, f"Linked section page did not load at {viewport}."
                expect(linked_page.locator('button.tab[data-view="report"]')).to_have_attribute("aria-selected", "true")
                linked_heading = linked_page.locator(f"#{sixth_id}")
                expect(linked_heading).to_be_focused()
                linked_pos = linked_page.evaluate("""({ id, paneSelector }) => {
                  const pane = document.querySelector(paneSelector).getBoundingClientRect();
                  const target = document.getElementById(id).getBoundingClientRect();
                  return { paneTop: pane.top, paneBottom: pane.bottom, headingTop: target.top };
                }""", {"id": sixth_id, "paneSelector": pane_selector})
                assert linked_pos["paneTop"] <= linked_pos["headingTop"] < linked_pos["paneBottom"], (viewport, linked_pos)

                # Reading on from a linked section, leaving via New analysis, and
                # pressing Back must return to where the reader left off, not jump
                # back to the fragment or focus its heading (#736 + #747).
                if pane_selector == "#run-body":
                    initial_top = linked_page.evaluate("() => document.querySelector('#run-body').scrollTop")
                    left_at = linked_page.evaluate("""() => {
                      const pane = document.querySelector('#run-body');
                      pane.scrollTop = pane.scrollHeight;
                      return pane.scrollTop;
                    }""")
                    assert left_at > initial_top + 100, (initial_top, left_at)
                    linked_page.locator("#new-run-btn").click()
                    expect(linked_page.locator("#pane-compose")).to_be_visible()
                    linked_page.go_back()
                    expect(linked_page.locator('.panel[data-view="report"] > nav.report-toc')).to_be_visible()
                    linked_page.wait_for_function(
                        "target => Math.abs(document.querySelector('#run-body').scrollTop - target) <= 20",
                        arg=left_at,
                    )
                    expect(linked_page.locator(f"#{sixth_id}")).not_to_be_focused()
            finally:
                linked_page.close()

        # Unknown section fragment or a tab the run does not have: open the run as usual at the top.
        for missing_fragment in ("#report-section-99", "#draft-section-1"):
            missing_page = context.new_page()
            try:
                missing_page.on("pageerror", lambda error: errors.append(str(error)))
                missing_resp = missing_page.goto(
                    f"{base_url}/run/{run_id}{missing_fragment}", wait_until="domcontentloaded",
                )
                assert missing_resp is not None and missing_resp.ok, (
                    f"Missing section fragment {missing_fragment} did not load."
                )
                expect(missing_page.locator('.panel[data-view="report"] > nav.report-toc')).to_be_visible()
                expect(missing_page.locator("button.tab").first).to_have_attribute("aria-selected", "true")
                scroll_tops = missing_page.evaluate("""() => ({
                  runBody: document.querySelector('#run-body')?.scrollTop ?? 0,
                  paneRun: document.querySelector('#pane-run')?.scrollTop ?? 0,
                })""")
                assert scroll_tops["runBody"] == 0 and scroll_tops["paneRun"] == 0, (missing_fragment, scroll_tops)
            finally:
                missing_page.close()

        assert not refused, "The run contents journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the run contents journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors, "report_reads": report_reads})
        raise
    finally:
        context.close()
    return {"run_contents_journeys": 1, "run_contents_report_reads": len(report_reads)}


def _write_sample_decision_run(output_root: Path, owner: str) -> str:
    """The decision-support sample as a run: its report, its scorecard and its request.

    _write_decision_run has no scorecard and a one-line conclusion. Here the
    brief is drawn, and the conclusion card pushes it down the page.
    """
    slug = "perovskite-silicon-tandem"
    summary = samples.sample_summary(slug)
    assert summary is not None and summary["decision"], "The decision sample has no decision context."
    run_id = _write_completed_run(
        output_root, owner, topic=summary["title"], report_text=samples.read_sample(slug),
    )
    save_scores(json.dumps(samples.read_sample_scores(slug)), run_id, output_root)
    context = DecisionContext(**summary["decision"])
    RunSpec(topic=summary["title"], decision_context=context).save(output_root / run_id)
    status_path = output_root / run_id / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status["decision_gate"] = context.gate_snapshot()
    status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")
    return run_id


def _exercise_run_page_height(browser, base_url: str, run_id: str) -> dict[str, int]:
    """A run's page is as high as the window: its own pane scrolls, not the document (#1211).

    The brief's sentence for screen readers is absolute and was placed against
    body, so the page could be scrolled on into a blank screen.

    At 1440 px the tabs, the score line, the contents and the report also start
    at one edge, and the score line ends where the report does (#1229).
    """
    refused: list[str] = []
    errors: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 390, "height": 844})

    def guard(route: Route) -> None:
        request = route.request
        if urlsplit(request.url).hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    sizes = ((390, 844), (1366, 650))
    try:
        for width, height in sizes:
            page.set_viewport_size({"width": width, "height": height})
            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            expect(page.locator(".verdict-card")).to_have_attribute("data-state", "stated")
            sentence = page.locator(".brief .brief__verdict")
            expect(sentence).to_have_count(1)
            measured = sentence.evaluate("""node => {
              const box = node.getBoundingClientRect();
              const style = getComputedStyle(node);
              return {
                page: document.documentElement.scrollHeight, window: innerHeight,
                text: node.textContent.trim(), hidden: Boolean(node.closest('[aria-hidden="true"], [hidden]')),
                display: style.display, visibility: style.visibility,
                width: box.width, height: box.height, clip: style.clip,
              };
            }""")
            assert measured["page"] == measured["window"], (
                f"The run page can be scrolled past its end at {width} x {height}: {measured}"
            )
            # Read by a screen reader and not drawn, as before.
            assert measured["text"] and not measured["hidden"], measured
            assert measured["display"] != "none" and measured["visibility"] == "visible", measured
            assert measured["width"] <= 1 and measured["height"] <= 1, measured
            assert measured["clip"] == "rect(0px, 0px, 0px, 0px)", measured
        _set_settled_width(page, 1440)
        page.locator('button.tab[data-view="report"]').click()
        blocks = [page.locator(selector) for selector in (
            "#run-body .tabs", ".report-score", '.panel[data-view="report"] > .report-toc',
            '.panel[data-view="report"] > .prose')]
        for block in blocks:
            expect(block).to_be_visible()
        edges = [block.evaluate("node => { const r = node.getBoundingClientRect(); return [r.left, r.right]; }")
                 for block in blocks]
        lefts = [left for left, _ in edges]
        assert max(lefts) - min(lefts) <= 1, f"Tabs, score line, contents and report start apart: {edges}"
        assert abs(edges[1][1] - edges[3][1]) <= 1, f"Score line and report end apart: {edges}"
        assert not refused, "The page-height journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the page-height journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"run_page_heights": len(sizes)}


def _write_late_brief_runs(output_root: Path, owner: str) -> tuple[str, str]:
    """Two sample reports as runs with a scorecard and sources: one asked for a conclusion, one not.

    The sources carry the titles of the report's own reference list, since the
    brief names one of them and its height goes with the title's length.
    """
    decided = _write_sample_decision_run(output_root, owner)
    summary = samples.sample_summary("hyperloop")
    assert summary is not None and not summary["decision"], "The other sample must have no decision context."
    undecided = _write_completed_run(
        output_root, owner, topic=summary["title"], report_text=samples.read_sample("hyperloop"),
    )
    save_scores(json.dumps(samples.read_sample_scores("hyperloop")), undecided, output_root)
    row = _saved_source_fixture()["market_sources"][0]
    for run_id, slug in ((decided, "perovskite-silicon-tandem"), (undecided, "hyperloop")):
        named = re.findall(r"^\[([APM]\d+)\] (.+?)\. ", samples.read_sample(slug), re.MULTILINE)
        save_source_collection(json.dumps({
            key: [{**row, "source_id": source_id, "title": title} for source_id, title in named if source_id[0] == letter]
            for key, letter in (("academic_sources", "A"), ("patent_sources", "P"), ("market_sources", "M"))
        }, ensure_ascii=False), run_id, output_root)
    return decided, undecided


def _exercise_late_brief(browser, base_url: str, run_ids: tuple[str, str]) -> dict[str, int]:
    """The page keeps still when a run's brief comes after the rest of it, or can't be drawn (#1273).

    The brief went in above the tabs once the scorecard, the report and the
    sources had answered, and the tabs dropped by its whole height, 557 px at
    1440 x 900. Its place is kept from the start now. The browser's own scroll
    anchoring is off, so that what holds a reader's place is the page, as in
    a browser without it.
    """
    decided, undecided = run_ids
    refused: list[str] = []
    errors: list[str] = []
    held: list[Route] = []
    late: dict[str, set[str]] = {"reads": set()}
    page: Page | None = None
    moves: list[int] = []

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
        elif parsed.path.startswith("/api/runs/") and parsed.path.rsplit("/", 1)[1] in late["reads"]:
            held.append(route)
        else:
            route.continue_()

    def answer(*, scores_fail: bool = False) -> None:
        late["reads"] = set()
        while held:
            route = held.pop()
            if scores_fail and urlsplit(route.request.url).path.endswith("/scores"):
                route.fulfill(status=503, content_type="application/json", body='{"detail": "Late brief smoke"}')
            else:
                route.continue_()

    def top(selector: str) -> float:
        return page.locator(selector).evaluate("node => node.getBoundingClientRect().top")

    def no_anchoring() -> None:
        page.evaluate("""() => {
          for (const id of ["pane-run", "run-body"]) document.getElementById(id).style.overflowAnchor = "none";
        }""")

    # The paragraph to the first line of the window; answers where it then stands.
    to_the_top = """(node, scroller) => {
      const pane = document.querySelector(scroller);
      pane.scrollTop += node.getBoundingClientRect().top - pane.getBoundingClientRect().top;
      return node.getBoundingClientRect().top;
    }"""

    def read_to_a_paragraph(scroller: str) -> Locator:
        """Scroll the report so that its tenth paragraph is the first line in the window."""
        page.locator('button.tab[data-view="report"]').click()
        paragraph = page.locator('.panel[data-view="report"] .prose p').nth(9)
        expect(paragraph).to_be_visible()
        paragraph.evaluate(to_the_top, scroller)
        return paragraph

    try:
        for width, height, scroller, locale, reason in (
            (1440, 900, "#run-body", SMOKE_LOCALE, "The scorecard could not be read"),
            (390, 844, "#pane-run", "zh-CN", "读不到评分卡"),
        ):
            _refill_request_budget()
            context = browser.new_context(locale=locale, viewport={"width": width, "height": height})
            context.route("**/*", guard)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            slot = page.locator(".brief-slot")
            where = f"at {width} x {height}, {locale}"

            for run_id in (decided, undecided):
                # The three answers late: the conclusion, the checks and the tabs are there.
                late["reads"] = {"scores", "report", "sources"}
                page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
                expect(page.locator(".tabs")).to_be_visible()
                if run_id == decided:
                    expect(page.locator(".verdict-card")).to_have_attribute("data-state", "stated")
                wait_for_count(page, held, 3, "held late reads")
                expect(slot).to_be_visible()
                no_anchoring()
                before = top(".tabs")
                answer()
                expect(page.locator(".brief")).to_be_visible()
                expect(slot).to_have_count(0)
                moves.append(round(abs(top(".tabs") - before)))
                assert moves[-1] <= 60, f"The late brief moved the tabs by {moves[-1]} px {where}."

                # Read past the place before the brief comes: the line at the top of the window stays.
                late["reads"] = {"sources"}
                page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
                wait_for_count(page, held, 1, "held late reads")
                paragraph = read_to_a_paragraph(scroller)
                expect(slot).to_have_count(1)
                no_anchoring()
                before = paragraph.evaluate("node => node.getBoundingClientRect().top")
                answer()
                expect(page.locator(".brief")).to_have_count(1)
                page.evaluate(_READER_PAUSE)
                after = paragraph.evaluate("node => node.getBoundingClientRect().top")
                assert abs(after - before) <= 2, f"The paragraph being read moved from {before} to {after} px {where}."

                # The position kept for a reload is the one after the brief came, and a late brief keeps it too.
                left = page.locator(scroller).evaluate("node => node.scrollTop")
                late["reads"] = {"scores", "report", "sources"}
                page.reload(wait_until="domcontentloaded")
                wait_for_count(page, held, 3, "held late reads")
                answer()
                expect(page.locator(".brief")).to_have_count(1)
                expect(page.locator('.panel[data-view="report"] .prose')).to_be_visible()
                page.evaluate(_READER_PAUSE)
                back = page.locator(scroller).evaluate("node => node.scrollTop")
                assert abs(back - left) <= 2, f"A reload with the brief late came back to {back} px, not {left} px, {where}."

            # The scorecard can't be read: the reason stands in the place, nothing is left loading,
            # and the tabs in sight do not jump up, also for a reader who has scrolled by less than
            # the place gets lower. The space left under the reason closes when the reader goes on:
            # to the end of the short tab the page opens on, to another tab, or down a long report.
            for leave in ("end", "tab", "past"):
                # In a tab of its own: the same address opened again keeps its entry's position.
                page.close()
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                slot, gap = page.locator(".brief-slot"), page.locator(".brief-gap")
                late["reads"] = {"scores"}
                page.goto(f"{base_url}/run/{undecided}", wait_until="domcontentloaded")
                expect(page.locator(".tabs")).to_be_visible()
                wait_for_count(page, held, 1, "held late reads")
                no_anchoring()
                if leave == "past":
                    page.locator('button.tab[data-view="report"]').click()
                page.locator(scroller).evaluate("node => { node.scrollTop = 40; }")
                before = top(".tabs")
                in_sight = slot.evaluate("node => node.getBoundingClientRect().bottom") <= height
                assert in_sight == (width == 1440), f"The place ends {'in' if in_sight else 'below'} the window {where}."
                answer(scores_fail=True)
                expect(page.locator(".brief-missing")).to_contain_text(reason)
                assert page.evaluate("""() => {
                  const left = (selector) => document.querySelector(selector).getBoundingClientRect().left;
                  return left(".brief-missing") === left(".reliability");
                }"""), f"The reason stands outside the page's column {where}."
                expect(slot).to_have_count(0)
                expect(page.locator(".brief")).to_have_count(0)
                page.evaluate(_READER_PAUSE)
                expect(gap).to_have_count(1 if in_sight else 0)
                assert not in_sight or abs(top(".tabs") - before) <= 2, f"The unread scorecard moved what is in sight {where}."
                if leave == "end":
                    page.locator(scroller).evaluate("node => { node.scrollTop = node.scrollHeight; }")
                elif leave == "tab":
                    page.locator('button.tab[data-view="report"]').click()
                else:
                    # The tab is open already: the scroll alone closes the space, above the window.
                    paragraph = page.locator('.panel[data-view="report"] .prose p').nth(9)
                    expect(paragraph).to_be_visible()
                    before = paragraph.evaluate(to_the_top, scroller)
                    expect(gap).to_have_count(0)
                    after = paragraph.evaluate("node => node.getBoundingClientRect().top")
                    assert abs(after - before) <= 2, f"Closing the space moved the paragraph from {before} to {after} px {where}."
                expect(gap).to_have_count(0)
                below = top(".reliability") - page.locator(".brief-missing").evaluate("node => node.getBoundingClientRect().bottom")
                assert below <= 40, f"{below} px stay empty under the reason ({leave}) {where}."
            context.close()
            page = None
        assert not refused, "The late-brief journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the late-brief journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        if page is not None:
            capture_failure(page, {"refused": refused, "page_errors": errors, "tab_moves": moves})
            page.context.close()
        raise
    return {"late_brief_runs": len(moves), "late_brief_largest_tab_move_px": max(moves)}


def _exercise_way_to_report(browser, base_url: str, own_id: str, shared_ids: tuple[str, str],
                            failed_id: str) -> dict[str, int]:
    """A finished run offers its report on the first screen, above the cards (#1217).

    On a phone the tabs start two screens down. The button opens the Report
    tab, brings the strip of tabs into the window and gives that tab the focus.
    """
    refused: list[str] = []
    errors: list[str] = []
    held: list[Route] = []
    late = False
    page: Page | None = None
    opened = 0

    def guard(route: Route) -> None:
        request = route.request
        if urlsplit(request.url).hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
        elif late and urlsplit(request.url).path.endswith("/report"):
            held.append(route)
        else:
            route.continue_()

    def box(selector: str) -> dict:
        return page.locator(selector).evaluate(
            "node => { const r = node.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left }; }")

    try:
        for width, height, locale, words in (
            (390, 844, "zh-CN", "阅读完整报告"), (390, 844, SMOKE_LOCALE, "Read the full report"),
            (1440, 900, SMOKE_LOCALE, "Read the full report"), (1440, 900, "zh-CN", "阅读完整报告"),
        ):
            for owner in (True, False):
                _refill_request_budget()
                context = browser.new_context(locale=locale, viewport={"width": width, "height": height})
                if owner:
                    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
                context.route("**/*", guard)
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                button = page.locator("#run-body .read-report__button")
                for run_id in ((own_id,) if owner else shared_ids):
                    where = f"at {width} x {height}, {locale}, {'owner' if owner else 'reader'}, {run_id}"
                    # One report answers only after the press.
                    late = run_id == shared_ids[1]
                    page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
                    expect(page.locator("#viewer-bar")).to_be_visible(visible=not owner)
                    expect(button).to_have_text(words)
                    expect(button).to_be_visible()
                    if late:
                        wait_for_count(page, held, 1, "held report reads")
                    else:
                        expect(page.locator(".brief")).to_be_visible()
                    page.emulate_media(media="print")
                    expect(button).to_be_hidden()
                    page.emulate_media(media="screen")
                    seen = box("#run-body .read-report__button")
                    assert 0 <= seen["top"] and seen["bottom"] <= height, f"The button is not on the first screen {where}: {seen}"
                    assert seen["bottom"] - seen["top"] >= 24, f"The button is too low to press {where}: {seen}"
                    assert abs(seen["left"] - box(".reliability")["left"]) <= 1, f"The button is outside the column {where}."
                    # By Enter and by pointer.
                    if locale == "zh-CN":
                        button.focus()
                        page.keyboard.press("Enter")
                    else:
                        button.click()
                    _expect_open_tab(page, "report")
                    expect(page.locator('button.tab[data-view="report"]')).to_be_focused()
                    if late:
                        page.evaluate(_READER_PAUSE)
                        late = False
                        held.pop().continue_()
                    expect(page.locator('.panel[data-view="report"] .prose')).to_be_visible()
                    expect(button).to_be_hidden()
                    page.evaluate(_READER_PAUSE)
                    tabs = box("#run-body .tabs")
                    assert 0 <= tabs["top"] and tabs["bottom"] <= height / 2, f"The tabs are not at the report's head {where}: {tabs}"
                    # Leaving the report brings the button back and moves nothing under it.
                    page.evaluate("() => { for (const id of ['pane-run', 'run-body']) document.getElementById(id).scrollTop = 0; }")
                    before = box("#run-body .tabs")["top"]
                    page.keyboard.press("Home")
                    _expect_open_tab(page, "score")
                    expect(button).to_be_visible()
                    page.evaluate("() => { for (const id of ['pane-run', 'run-body']) document.getElementById(id).scrollTop = 0; }")
                    assert abs(box("#run-body .tabs")["top"] - before) <= 1, f"The change of tab moved the tabs {where}."
                    opened += 1
                if owner:
                    page.goto(f"{base_url}/run/{failed_id}", wait_until="domcontentloaded")
                    expect(page.locator("#run-body .tabs")).to_be_visible()
                    expect(button).to_have_count(0)
                context.close()
                page = None
        assert not refused, "The way-to-the-report journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the way-to-the-report journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        if page is not None:
            capture_failure(page, {"refused": refused, "page_errors": errors})
            page.context.close()
        raise
    return {"reports_opened_from_the_top": opened}


# Sixty letters, as a German compound can have, and a Russian word as long as the line.
LONG_WORDS = {
    "title": "Hochtemperaturfestoxidbrennstoffzellensystemkommerzialisierung"[:60],
    "summary": "Festoxidbrennstoffzellenhochtemperaturdichtungswerkstoffpruefung"[:60],
    "conclusion": "Zulassungsvoraussetzungspruefungsverfahrensdokumentationspflicht"[:60],
    "step": "Brennstoffzellenstapelherstellungslizenzvereinbarungsverhandlung"[:60],
    "russian": "высокотемпературнотвердооксиднотопливноэлементноэнергоустановочный",
}
LONG_ADDRESS = "https://example.test/" + "a1b2c3d4e" * 11


def _write_long_word_run(output_root: Path, owner: str) -> str:
    """A run asked for a conclusion, with a word longer than a phone's line wherever its page quotes the report."""
    words = LONG_WORDS
    report = (
        f"# Bewertung der Kommerzialisierung: {words['title']}\n\n"
        "## Executive Summary\n\n"
        f"The {words['summary']} and the {words['russian']} decide whether the cells can be sold [P1].\n\n"
        f"In sum, the actor-specific conclusion is DEFER because the {words['conclusion']} is missing [P1].\n\n"
        "| Measure | Material | Lifetime | Supplier | Standard | Evidence |\n"
        "|---|---|---|---|---|---|\n"
        f"| {words['title']} | Zirconia | 40000 hours | Fixture supplier | IEC 62282 | [P1] |\n\n"
        "## Commercialization Opportunities\n\n"
        f"- Sign the {words['step']} with one manufacturer [P1].\n\n"
        "## References\n\n"
        "[P1] Fixture patent. Fixture publisher. Published: 2026-09-18. Accessed: 2026-10-22. Type: patent. "
        f"Credibility: high. Rationale: fixture. {LONG_ADDRESS}\n"
    )
    topic = "Solid oxide fuel cells with long words"
    run_id = _write_completed_run(output_root, owner, topic=topic, report_text=report)
    save_scores(json.dumps(samples.read_sample_scores("perovskite-silicon-tandem")), run_id, output_root)
    context = DecisionContext(
        asset_description="Fixture fuel cell results", target_application="Fixture power units",
        decision_owner=DECISION_OWNER, decision_type=DECISION_TYPE,
    )
    RunSpec(topic=topic, decision_context=context).save(output_root / run_id)
    status_path = output_root / run_id / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status["decision_gate"] = context.gate_snapshot()
    status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")
    return run_id


def _exercise_long_words(browser, base_url: str, run_id: str, ordinary_ids: tuple[str, ...]) -> dict[str, int]:
    """A word longer than a phone's line is broken, not cut off at the screen's edge (#1272).

    A German report's title was 484 px wide in a column of 350 px, and the pane
    does not scroll sideways, so the end of the word could not be read. An
    ordinary report's lines must not move: with the rule taken away, every
    block that then fits its column is as high as it was.
    """
    refused: list[str] = []
    errors: list[str] = []
    widths = (390, 320)
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 390, "height": 844})

    def guard(route: Route) -> None:
        request = route.request
        if urlsplit(request.url).hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    prose = page.locator('#run-body .panel[data-view="report"] .prose')
    try:
        page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
        expect(page.locator(".verdict-card")).to_have_attribute("data-state", "stated")
        page.locator('.tab[data-view="report"]').click()
        expect(prose.locator("h1")).to_be_visible()
        for place, word in (
            (prose.locator("h1"), LONG_WORDS["title"]),
            (prose, LONG_WORDS["summary"]),
            (prose, LONG_WORDS["russian"]),
            (prose, LONG_WORDS["step"]),
            (prose, LONG_ADDRESS),
            (page.locator(".brief__summary"), LONG_WORDS["summary"]),
            (page.locator(".brief__summary"), LONG_WORDS["russian"]),
            (page.locator('.brief__card[data-card="next"]'), LONG_WORDS["step"]),
            (page.locator(".verdict-card__says"), LONG_WORDS["conclusion"]),
        ):
            expect(place).to_contain_text(word)
        for width in widths:
            _set_settled_width(page, width)
            measured = page.evaluate("""words => {
              const pane = document.querySelector("#pane-run");
              const edge = pane.getBoundingClientRect();
              const right = edge.left + pane.clientWidth;
              const scrolls = node => ["auto", "scroll"].includes(getComputedStyle(node).overflowX);
              // What scrolls sideways in its own box (a table, the tabs) is read by scrolling it.
              const boxed = node => {
                for (let up = node; up && up !== pane; up = up.parentElement) if (up !== node && scrolls(up)) return true;
                return false;
              };
              const outside = box => box.width > 0 && (box.left < edge.left - 1 || box.right > right + 1);
              const wide = [...pane.querySelectorAll("*")].filter(node => !boxed(node) && outside(node.getBoundingClientRect()))
                .map(node => `${node.tagName}.${node.className} ${Math.round(node.getBoundingClientRect().width)}px`);
              // An element's box can be narrow while its letters run past it, so the letters are measured too.
              const cut = [], seen = {};
              const walk = document.createTreeWalker(pane, NodeFilter.SHOW_TEXT);
              while (walk.nextNode()) {
                const text = walk.currentNode;
                for (const word of words) {
                  const at = text.data.indexOf(word);
                  if (at < 0 || boxed(text.parentElement)) continue;
                  const range = document.createRange();
                  range.setStart(text, at);
                  range.setEnd(text, at + word.length);
                  const boxes = [...range.getClientRects()].filter(box => box.width > 0);
                  if (!boxes.length) continue;
                  seen[word] = (seen[word] || 0) + 1;
                  if (boxes.some(outside)) cut.push(`${word} in ${text.parentElement.className || text.parentElement.tagName}`);
                }
              }
              const table = pane.querySelector(".prose .table-wrap");
              return { wide, cut, seen, pane: pane.clientWidth, across: pane.scrollWidth,
                       table: table.clientWidth, columns: table.scrollWidth };
            }""", [*LONG_WORDS.values(), LONG_ADDRESS])
            assert not measured["wide"], f"Wider than the run's pane at {width} px: {measured}"
            assert not measured["cut"], f"Letters past the edge of the run's pane at {width} px: {measured}"
            assert measured["across"] <= measured["pane"], f"The run's pane is wider than the screen at {width} px: {measured}"
            assert set(measured["seen"]) == {*LONG_WORDS.values(), LONG_ADDRESS}, measured
            assert measured["columns"] > measured["table"], f"The table no longer scrolls in its own box at {width} px: {measured}"

        compared = 0
        for ordinary_id in ordinary_ids:
            page.goto(f"{base_url}/run/{ordinary_id}", wait_until="domcontentloaded")
            page.locator('.tab[data-view="report"]').click()
            expect(prose.locator("h2").first).to_be_visible()
            for width in widths:
                _set_settled_width(page, width)
                lines = page.evaluate("""() => {
                  const blocks = [...document.querySelectorAll(
                    "#run-body .prose :is(h1, h2, h3, h4, p, li, td, th), #run-body .brief :is(p, li), #run-body .verdict-card :is(p, li)")];
                  const height = node => node.getBoundingClientRect().height;
                  const before = blocks.map(height);
                  const sheet = document.createElement("style");
                  sheet.textContent = ".prose, .brief, .verdict-card { overflow-wrap: normal !important; }";
                  document.head.append(sheet);
                  const moved = [];
                  let fits = 0;
                  blocks.forEach((node, index) => {
                    if (!before[index] || node.scrollWidth > node.clientWidth) return;
                    fits += 1;
                    if (Math.abs(height(node) - before[index]) > 0.5) moved.push(node.textContent.slice(0, 80));
                  });
                  sheet.remove();
                  return { fits, moved };
                }""")
                assert lines["fits"] > 50, f"Too few ordinary blocks were compared at {width} px: {lines}"
                assert not lines["moved"], f"An ordinary report wraps differently at {width} px: {lines}"
                compared += lines["fits"]
        assert not refused, "The long-word journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the long-word journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"long_word_widths": len(widths), "ordinary_blocks_compared": compared}


def _printed_bar_lengths(pdf: bytes, values: list[str]) -> list[float]:
    """How much of each score bar is filled on the first page of a PDF, from 0 to 1.

    `values` are the figures beside the bars ("7.3 / 9"). The rendered row at a
    figure's height is dark from the bar's left edge to the end of its fill,
    and dark again at the bar's right edge.
    """
    scale = 3
    document = pdfium.PdfDocument(pdf)
    try:
        sheet = document[0]
        text = sheet.get_textpage()
        image = sheet.render(scale=scale).to_pil().convert("L")
        lengths = []
        for value in values:
            found = text.search(value).get_next()
            assert found is not None, f"The first printed page has no {value!r}."
            left, bottom, _right, top = text.get_charbox(found[0])
            row = round((sheet.get_height() - (bottom + top) / 2) * scale)
            # Left of the figure: the bar, after the dimension's name. The name ends before a third of the page.
            start, end = image.width // 3 - image.width // 50, round(left * scale) - scale
            dark = [x for x in range(start, end) if image.getpixel((x, row)) < 128]
            assert dark, f"No bar was printed beside {value!r}."
            fill_end = next((x for x, after in itertools.pairwise(dark) if after > x + 1), dark[-1])
            lengths.append((fill_end - dark[0]) / (dark[-1] - dark[0]))
        return lengths
    finally:
        document.close()


def _exercise_result_print(browser, base_url: str, run_id: str, undecided_run_id: str) -> dict[str, int]:
    """The conclusion and the line about the checks are printed above the open tab (#1269).

    A scorecard on paper showed its score without the DEFER that goes with it,
    and its bars were empty frames, since a browser prints no backgrounds.

    A run given an asset has the line saying the score is not the asset's once
    on the screen and once on paper, from the scorecard and from the report
    (#1329), with a brief and without one.
    """
    # The run is another visitor's, so the line has the wording for a shared reader.
    asset_line = "This score rates the technology in the topic, not the asset described for this run."
    stopped = {"run": False}
    refused: list[str] = []
    errors: list[str] = []
    unreadable = {"decision": False}
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        if parsed.path == f"/api/runs/{run_id}/decision":
            if unreadable["decision"]:
                route.fulfill(status=503, content_type="application/json", body='{"detail":"fixture unavailable"}')
                return
            # Two more points than the card lists at once, so it has "Show all".
            response = route.fetch()
            reply = response.json()
            reply["conclusion"]["items"] += ["A fifth point.", "A sixth point."]
            reply["conclusion"]["listed"] = len(reply["conclusion"]["items"])
            route.fulfill(response=response, json=reply)
            return
        if stopped["run"] and parsed.path == f"/api/runs/{run_id}/progress":
            # The same run as one that stopped after scoring: it has no brief.
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), "state": "failed"})
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def on_screen(where: str) -> None:
        # Shown once, and once in what a screen reader is given.
        expect(page.get_by_text(asset_line).filter(visible=True)).to_have_count(1)
        read = page.locator("#run-body").aria_snapshot()
        assert read.count(asset_line) == 1, (where, read)

    printed = """() => {
        const shown = (element) => element.getClientRects().length > 0;
        const body = document.querySelector("#run-body");
        const parts = [...body.children].filter(shown);
        return {
            parts: parts.map(element => element.className),
            gap: parts[0].getBoundingClientRect().top - body.getBoundingClientRect().top
                - parseFloat(getComputedStyle(body).paddingTop),
            controls: [...body.querySelectorAll(
                ":scope > :not(.panels) button:not(.cite), .reliability__toggle, .tabs")]
                .map(element => [element.className, shown(element)]),
            ink: parts.filter(element => !element.classList.contains("panels"))
                .flatMap(element => [element, ...element.querySelectorAll("*")])
                .filter(shown).map(element => getComputedStyle(element))
                .map(style => `${style.color} on ${style.backgroundColor}`),
        };
    }"""

    def open_run(which: str, theme: str) -> None:
        page.emulate_media(media="screen", color_scheme=theme)
        page.goto(f"{base_url}/run/{which}", wait_until="domcontentloaded")
        # Opening the same address again brings back the tab that was open.
        page.locator('button.tab[data-view="score"]').click()
        expect(page.locator("#run-body > .brief")).to_be_visible()
        expect(page.locator('.panel[data-view="score"] .dim__fill')).to_have_count(5)

    def on_paper(tab: str, theme: str, above: list[str], lines: int = 0) -> str:
        page.emulate_media(media="screen", color_scheme=theme)
        page.locator(f'button.tab[data-view="{tab}"]').click()
        expect(page.locator(f'.panel[data-view="{tab}"] :is(.dims, article.prose)')).to_be_visible()
        page.emulate_media(media="print", color_scheme=theme)
        seen = page.evaluate(printed)
        assert seen["parts"] == [*above, "panels"], (tab, theme, seen)
        assert abs(seen["gap"]) < 1, (tab, theme, "A gap was printed above the first part.", seen)
        assert seen["controls"] and not any(shown for _name, shown in seen["controls"]), (tab, theme, seen)
        assert set(seen["ink"]) == {"rgb(0, 0, 0) on rgb(255, 255, 255)"}, (tab, theme, seen)
        pdf = page.pdf(format="A4", print_background=False)
        if tab == "score":
            figures = page.locator(".dim__value").all_text_contents()
            wanted = [float(value) / float(most) for value, most in (figure.split(" / ") for figure in figures)]
            assert len(set(wanted)) > 1, "The print check needs scores that differ."
            lengths = _printed_bar_lengths(pdf, figures)
            assert all(abs(length - want) < 0.03 for length, want in zip(lengths, wanted, strict=True)), (
                theme, "The printed bars don't have the scores' lengths.", figures, lengths,
            )
        document = pdfium.PdfDocument(pdf)
        try:
            texts = [" ".join(sheet.get_textpage().get_text_range().split()) for sheet in document]
            assert " ".join(texts).count(asset_line) == lines, (tab, theme, lines, texts)
            return texts[0]
        finally:
            document.close()

    pages = 0
    try:
        for theme in ("light", "dark"):
            unreadable["decision"] = False
            open_run(run_id, theme)
            expect(page.locator(".verdict-card")).to_have_attribute("data-state", "stated")
            expect(page.locator(".verdict-card .verdict-card__all")).to_be_visible()
            on_screen("with a brief")
            for tab in ("score", "report"):
                first = on_paper(tab, theme, ["verdict-card", "reliability"], lines=1)
                for words in ("DEFER", "Showing 4 of the 6 points", "checks found no problem"):
                    assert words in first, (tab, theme, words, first)
                for words in ("Show all", "Each check"):
                    assert words not in first, (tab, theme, words, first)
                pages += 1

            # A conclusion that could not be read is said to be, on paper too.
            unreadable["decision"] = True
            open_run(run_id, theme)
            expect(page.locator(".verdict-card")).to_have_attribute("data-state", "unread")
            first = on_paper("score", theme, ["verdict-card", "reliability"], lines=1)
            assert "The report's conclusion could not be read" in first and "Try again" not in first, (theme, first)

            # No decision context: no card, and nothing in its place.
            open_run(undecided_run_id, theme)
            first = on_paper("score", theme, ["reliability"])
            assert "checks found no problem" in first, (theme, first)
            on_paper("report", theme, ["reliability"])
            pages += 3

        unreadable["decision"] = False
        stopped["run"] = True
        for width in (390, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(media="screen", color_scheme="light")
            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            page.locator('button.tab[data-view="score"]').click()
            expect(page.locator('.panel[data-view="score"] .dim__fill')).to_have_count(5)
            expect(page.locator("#run-body > .brief")).to_have_count(0)
            on_screen(f"without a brief at {width}")
            space = page.evaluate("""() => {
                const panel = document.querySelector('.panel[data-view="score"]');
                const box = (selector) => panel.querySelector(selector).getBoundingClientRect();
                const line = box(".scorecard__asset-note");
                return {
                    above: line.top - box(".scorecard__head").bottom,
                    below: box(".dim").top - line.bottom,
                    dims: parseFloat(getComputedStyle(panel.querySelector(".dims")).rowGap),
                };
            }""")
            assert abs(space["below"] - space["dims"]) < 1, (width, space)
            assert 0 < space["above"] < space["below"], (width, space)
        assert not refused, "The result print journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the result print journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"result_print_first_pages": pages}


def _exercise_run_history(browser, base_url: str, saved: tuple[tuple[str, str, str], tuple[str, str, str]]) -> dict[str, int]:
    """Back and Forward must select saved reports without rewriting their history."""
    refused: list[str] = []
    errors: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    (a_id, a_topic, a_marker), (b_id, b_topic, b_marker) = saved

    def expect_run(run_id: str, topic: str, marker: str, other_marker: str) -> None:
        expect(page).to_have_url(f"{base_url}/run/{run_id}")
        expect(page.locator("#pane-run")).to_be_visible()
        expect(page.locator("#pane-compose")).to_be_hidden()
        expect(page.locator("#run-title")).to_have_text(topic)
        page.locator('button.tab[data-view="report"]').click()
        report = page.locator('.panel[data-view="report"] article.prose')
        expect(report).to_be_visible()
        expect(report).to_contain_text(marker)
        expect(report).not_to_contain_text(other_marker)

    def expect_workbench() -> None:
        expect(page).to_have_url(f"{base_url}/")
        expect(page.locator("#pane-compose")).to_be_visible()
        expect(page.locator("#pane-run")).to_be_hidden()

    try:
        response = page.goto(base_url, wait_until="domcontentloaded")
        assert response is not None and response.ok, "The history fixture page did not load."
        expect(page.locator("#gate")).to_be_visible()
        page.locator("#gate-input").fill(ACCESS_CODE)
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()
        expect_workbench()

        page.locator(f'button.runitem[data-run-id="{a_id}"]').click()
        expect_run(a_id, a_topic, a_marker, b_marker)
        page.locator(f'button.runitem[data-run-id="{b_id}"]').click()
        expect_run(b_id, b_topic, b_marker, a_marker)
        history_length = page.evaluate("history.length")
        page.locator("#ui-lang").select_option("Simplified Chinese")
        page.locator("#ui-lang").select_option("English")
        expect_run(b_id, b_topic, b_marker, a_marker)
        assert page.evaluate("history.length") == history_length, "A language redraw added a history entry."

        page.go_back()
        expect_run(a_id, a_topic, a_marker, b_marker)
        page.go_back()
        expect_workbench()
        page.go_forward()
        expect_run(a_id, a_topic, a_marker, b_marker)
        page.go_forward()
        expect_run(b_id, b_topic, b_marker, a_marker)

        assert not refused, "The history journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the history journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"history_navigation_steps": 7, "history_refused_requests": len(refused)}


# Whether the focused element shows in the run's scrolling pane and the window.
_FOCUS_ON_SCREEN = """() => {
  const at = document.activeElement.getBoundingClientRect();
  const pane = document.querySelector("#run-body").getBoundingClientRect();
  return at.height > 0 && at.bottom > Math.max(pane.top, 0) && at.top < Math.min(pane.bottom, innerHeight);
}"""


def _exercise_run_reading_position(browser, base_url: str, run_id: str, other_run_id: str) -> dict[str, int]:
    """Back and Forward return a run's pane to where it was left; the rail opens a run at its top (#698).

    Both runs carry a full report. One Back holds the report read, so the pane
    is put back while the run is drawn in pieces; a later Next on the Sources
    tab shows that the page's own scroll is not undone. A run left on another
    tab comes back on it, by Back, Forward and a reload, at 1280 and 390 px
    (#766). Each entry keeps its own scrollRestoration: the composer's stays
    the browser's.
    """
    refused: list[str] = []
    errors: list[str] = []
    http_failures: list[tuple[str, str, int]] = []
    held: list[Route] = []
    hold = {"on": False}
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1280, "height": 720})
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
    # Registered before app.js: the mode of the entry Back or Forward arrives in, before the page touches it.
    context.add_init_script("addEventListener('popstate', () => { window.arrivedMode = history.scrollRestoration; })")

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
        elif hold["on"] and parsed.path == f"/api/runs/{run_id}/report":
            held.append(route)
        else:
            route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response",
        lambda response: http_failures.append(
            (response.request.method, urlsplit(response.url).path, response.status)
        ) if response.status >= 400 else None,
    )
    pane = page.locator("#run-body")

    def drawn(opened: str) -> int:
        expect(page).to_have_url(f"{base_url}/run/{opened}")
        expect(page.locator('.panel[data-view="report"] article.prose')).to_be_visible()
        return pane.evaluate("node => node.scrollTop")

    def arrived(mode: str, what: str) -> None:
        got = page.evaluate("window.arrivedMode")
        assert got == mode, f"{what}: the entry came back with scrollRestoration {got!r}, not {mode!r}."

    def near(top: int, to: int, what: str) -> None:
        assert abs(top - to) <= 50, f"{what} left the pane at {top} px, not within 50 px of {to} px."

    try:
        response = page.goto(base_url, wait_until="domcontentloaded")
        assert response is not None and response.ok, "The reading-position page did not load."
        expect(page.locator("#pane-compose")).to_be_visible()
        page.locator(f'button.runitem[data-run-id="{run_id}"]').click()
        assert drawn(run_id) == 0, "A run opened from the rail starts at its top."
        page.go_back()
        expect(page.locator("#pane-compose")).to_be_visible()
        arrived("auto", "Back from a run to the composer")
        page.go_forward()
        arrived("manual", "Forward to a run")
        drawn(run_id)

        # Followed straight away, before the 200 ms write: the click writes it.
        pane.evaluate("node => { node.scrollTop = 450; }")
        page.locator(f'button.runitem[data-run-id="{other_run_id}"]').click()
        assert drawn(other_run_id) == 0, "A run opened from the rail starts at its top."
        pane.evaluate("node => { node.scrollTop = 900; }")
        page.evaluate(_READER_PAUSE)

        hold["on"] = True
        page.go_back()
        expect(page).to_have_url(f"{base_url}/run/{run_id}")
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        assert held, "The held report read was never asked for."
        assert pane.evaluate("node => node.scrollTop") < 450, "The run is not drawn in pieces: nothing to put back late."
        hold["on"] = False
        held.pop().continue_()
        near(drawn(run_id), 450, "Back, with the report read late")
        page.go_forward()
        near(drawn(other_run_id), 900, "Forward")

        page.locator("#new-run-btn").click()
        expect(page.locator("#pane-compose")).to_be_visible()
        page.go_back()
        arrived("manual", "Back from New analysis to a run")
        near(drawn(other_run_id), 900, "Back from New analysis")

        # A scroll the page makes ends the return too. Next on the Sources tab
        # draws its page and focuses its first heading, high above 900 px; with
        # no scroll of the reader's own since Back, it must stay on screen.
        page.locator('button.tab[data-view="sources"]').click()
        page.locator('.panel[data-view="sources"] .sources__next').click()
        expect(page.locator('.panel[data-view="sources"] .sources__results > :first-child')).to_be_focused()
        page.evaluate(_READER_PAUSE)
        assert page.evaluate(_FOCUS_ON_SCREEN), "Next on the Sources tab after Back left its heading off screen."

        # The rail adds an entry: a run opened from it again starts at its top.
        page.locator(f'button.runitem[data-run-id="{run_id}"]').click()
        assert drawn(run_id) == 0, "A run opened from the rail again starts at its top."

        # A run keeps its open tab, next to its position, in its own entry
        # (#766): leave the other run on Sources, scrolled, then come back to
        # it by Back, by Back and Forward, and by a reload. At 390 px the run
        # pane itself scrolls, with the run's header and tab strip in it.
        sources_tab = page.locator('button.tab[data-view="sources"]')
        sources = page.locator('.panel[data-view="sources"] .sources__results')
        menu = page.locator("#mobile-menu")

        def open_from_rail(opened: str) -> None:
            if menu.is_visible() and menu.get_attribute("aria-expanded") == "false":
                menu.click()
                page.wait_for_function("() => document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
            page.locator(f'button.runitem[data-run-id="{opened}"]').click()
            drawn(opened)

        def on_sources(scroller: Locator, left: int, what: str) -> None:
            expect(page).to_have_url(f"{base_url}/run/{other_run_id}")
            expect(sources_tab).to_have_attribute("aria-selected", "true")
            expect(sources).to_be_visible()
            page.evaluate(_READER_PAUSE)
            near(scroller.evaluate("node => node.scrollTop"), left, what)

        for viewport, scroller_selector in (
            ({"width": 1280, "height": 720}, "#run-body"),
            ({"width": 390, "height": 844}, "#pane-run"),
            ({"width": 844, "height": 390}, "#pane-run"),
        ):
            width = viewport["width"]
            height = viewport["height"]
            page.set_viewport_size(viewport)
            scroller = page.locator(scroller_selector)
            open_from_rail(run_id)
            if width == 844 and height == 390:
                # Turning from 390x844 to 844x390 leaves no sideways overflow,
                # scrolling 400px moves the run header off-screen, and a contents
                # link brings its heading into view (#1271).
                no_sideways = page.evaluate("""() => {
                    const pane = document.querySelector('#pane-run');
                    return document.documentElement.scrollWidth <= window.innerWidth + 1
                        && pane.scrollWidth <= pane.clientWidth + 1;
                }""")
                assert no_sideways, "Rotating from 390x844 to 844x390 introduced sideways scrolling."
                scroller.evaluate("node => { node.scrollTop = 400; }")
                head_bottom = page.locator("#pane-run .pane__head").evaluate(
                    "el => el.getBoundingClientRect().bottom"
                )
                assert head_bottom <= 0, (
                    f"Run header stayed on screen at 844x390 after scrolling 400px (bottom={head_bottom})."
                )
                toc_details = page.locator("#pane-run .report-toc details")
                assert toc_details.count() > 0, "Expected report contents list at 844x390."
                scroller.evaluate("node => { node.scrollTop = 0; }")
                toc_details.locator("summary").click()
                toc_link = page.locator("#pane-run .report-toc a").last
                target_id = toc_link.get_attribute("href").lstrip("#")
                toc_link.click()
                heading_box = page.locator(f"#{target_id}").evaluate(
                    "el => el.getBoundingClientRect()"
                )
                assert 0 <= heading_box["top"] < height, (
                    f"Contents link did not show heading at 844x390: {heading_box!r}"
                )
            open_from_rail(other_run_id)
            sources_tab.click()
            expect(sources).to_be_visible()
            scroller.evaluate("node => { node.scrollTop = Math.min(400, node.scrollHeight - node.clientHeight); }")
            page.evaluate(_READER_PAUSE)
            left = scroller.evaluate("node => node.scrollTop")
            assert left > 0, f"The Sources tab of the run did not scroll at {width} px."
            open_from_rail(run_id)
            page.go_back()
            on_sources(scroller, left, f"Back to a run left on its Sources tab, at {width} px,")
            page.go_back()
            drawn(run_id)
            page.go_forward()
            on_sources(scroller, left, f"Forward to a run left on its Sources tab, at {width} px,")
            page.reload(wait_until="domcontentloaded")
            on_sources(scroller, left, f"Reload of a run left on its Sources tab, at {width} px,")

            # A tab the run no longer has opens the run as it opens now, at the top.
            page.evaluate("() => history.replaceState({ ...history.state, tab: 'gone' }, '')")
            page.reload(wait_until="domcontentloaded")
            drawn(other_run_id)
            assert scroller.evaluate("node => node.scrollTop") == 0, (
                f"A tab the run no longer has did not open the run at its top, at {width} px."
            )

        # Crossing the 500 px height boundary (e.g. zooming in on a laptop)
        # preserves the reader's place in both directions, and keeps a reader
        # at the top at the top (#1271).
        page.set_viewport_size({"width": 1366, "height": 650})
        open_from_rail(run_id)
        body_scroller = page.locator("#run-body")
        pane_scroller = page.locator("#pane-run")
        body_scroller.evaluate(
            "node => { node.scrollTop = Math.min(1500, Math.max(400, Math.floor((node.scrollHeight - node.clientHeight) * 0.5))); }"
        )
        page.evaluate(_READER_PAUSE)
        assert body_scroller.evaluate("node => node.scrollTop") > 0, (
            "Report did not scroll at 1366x650."
        )
        passage_idx = page.evaluate("""() => {
            const body = document.querySelector('#run-body');
            const box = body.getBoundingClientRect();
            const blocks = [...body.querySelectorAll('article p, article li, article h2, article h3')];
            const idx = blocks.findIndex(el => {
                const r = el.getBoundingClientRect();
                return r.height > 0 && r.top >= box.top && r.top < box.bottom - 20;
            });
            return idx;
        }""")
        assert passage_idx >= 0, "No visible report passage found after scrolling at 1366x650."

        def passage_on_screen(container_selector: str) -> bool:
            return page.evaluate(
                """([selector, idx]) => {
                    const container = document.querySelector(selector);
                    const box = container.getBoundingClientRect();
                    const blocks = [...document.querySelectorAll('#run-body article p, #run-body article li, #run-body article h2, #run-body article h3')];
                    const r = blocks[idx].getBoundingClientRect();
                    return r.bottom > box.top && r.top < box.bottom;
                }""",
                [container_selector, passage_idx],
            )

        page.set_viewport_size({"width": 1366, "height": 450})
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert pane_scroller.evaluate("node => node.scrollTop") > 0, (
            "Crossing 1366x650 -> 1366x450 reset scroll to the top."
        )
        assert passage_on_screen("#pane-run"), (
            "Crossing 1366x650 -> 1366x450 moved the visible passage off screen."
        )

        page.set_viewport_size({"width": 1366, "height": 650})
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert body_scroller.evaluate("node => node.scrollTop") > 0, (
            "Crossing 1366x450 -> 1366x650 reset scroll to the top."
        )
        assert passage_on_screen("#run-body"), (
            "Crossing 1366x450 -> 1366x650 moved the visible passage off screen."
        )

        # A reader at the top stays at the top across the boundary.
        body_scroller.evaluate("node => { node.scrollTop = 0; }")
        page.evaluate(_READER_PAUSE)
        page.set_viewport_size({"width": 1366, "height": 450})
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert pane_scroller.evaluate("node => node.scrollTop") == 0, (
            "Reader at the top was moved away from the top at 1366x450."
        )

        assert not refused, "The reading-position journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the reading-position journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors, "http_failures": http_failures})
        raise
    finally:
        context.close()
    return {"run_reading_positions": 3, "run_reading_position_modes": 3}


# The passage at the top of the window, as a reader sees it: which one of the
# list it is, its words and how far from the top it stands. `scroller` is null
# where the page itself scrolls.
_PASSAGE_AT_TOP = """([scroller, list]) => {
    const top = scroller ? document.querySelector(scroller).getBoundingClientRect().top : 0;
    const nodes = [...document.querySelectorAll(list)];
    const index = nodes.findIndex((node) => {
        const box = node.getBoundingClientRect();
        return box.height > 0 && box.bottom > top + 1;
    });
    if (index < 0) return null;
    return { index, text: nodes[index].textContent, top: nodes[index].getBoundingClientRect().top - top };
}"""


def _exercise_language_position(browser, base_url: str, run_id: str) -> dict[str, int]:
    """A change of the interface language leaves the reader at the passage they were at (#1456).

    The page was drawn again from its top. The run has a conclusion, a
    scorecard and sources, so all that stands above its report, and is in the
    interface's language, is there; the brief is also let in a second late. The
    browser's own scroll anchoring is off, so that what holds the place is the
    page. A sample report is read the same way.
    """
    refused: list[str] = []
    errors: list[str] = []
    held: list[Route] = []
    late: dict[str, set[str]] = {"reads": set()}
    moves: list[int] = []
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1440, "height": 900})
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
        elif parsed.path.startswith("/api/runs/") and parsed.path.rsplit("/", 1)[1] in late["reads"]:
            held.append(route)
        else:
            route.continue_()

    def answer() -> None:
        late["reads"] = set()
        while held:
            held.pop().continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    prose = "article.prose p, article.prose li, article.prose h2, article.prose h3"
    sources = '.panel[data-view="sources"] .sources__results > *'
    menu = page.locator("#mobile-menu")

    def switch(language: str) -> None:
        """Change the language as a reader does; the focus stays on the control, and no entry is added."""
        entries = page.evaluate("history.length")
        phone = menu.count() > 0 and menu.is_visible()
        if phone:
            menu.click()
            page.wait_for_function("() => document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
        page.locator("#ui-lang").focus()
        page.locator("#ui-lang").select_option(language)
        expect(page.locator("html")).to_have_attribute("lang", "en" if language == "English" else "zh-CN")
        expect(page.locator("#ui-lang")).to_be_focused()
        assert page.evaluate("history.length") == entries, "A change of language added an entry to the history."
        if phone:
            page.keyboard.press("Escape")

    def still_at(before: dict, scroller: str | None, passages: str, what: str, *, words: bool = True) -> None:
        page.evaluate(_READER_PAUSE)
        after = page.evaluate("""([scroller, list, index]) => {
            const node = document.querySelectorAll(list)[index];
            const top = scroller ? document.querySelector(scroller).getBoundingClientRect().top : 0;
            return node ? { text: node.textContent, top: node.getBoundingClientRect().top - top } : null;
        }""", [scroller, passages, before["index"]])
        assert after is not None, f"{what}: the passage is gone."
        if words:
            assert after["text"] == before["text"], f"{what}: another passage, {after['text']!r}."
        moves.append(round(abs(after["top"] - before["top"])))
        assert moves[-1] <= 60, f"{what} moved the passage being read by {moves[-1]} px."

    def read_to(scroller: str | None, passages: str, share: float) -> dict:
        page.evaluate("""([scroller, share]) => {
            const pane = scroller ? document.querySelector(scroller) : document.scrollingElement;
            for (const node of document.querySelectorAll("html, #pane-run, #run-body")) node.style.overflowAnchor = "none";
            pane.scrollTo({ top: (pane.scrollHeight - pane.clientHeight) * share, behavior: "instant" });
        }""", [scroller, share])
        page.evaluate(_READER_PAUSE)
        return page.evaluate(_PASSAGE_AT_TOP, [scroller, passages])

    def brief_drawn() -> None:
        expect(page.locator(".brief-slot")).to_have_count(0)
        expect(page.locator(".brief")).to_have_count(1)
        expect(page.locator("article.prose")).to_be_visible()

    try:
        for width, height, scroller in ((1440, 900, "#run-body"), (390, 844, "#pane-run")):
            _refill_request_budget()
            page.set_viewport_size({"width": width, "height": height})
            pane = page.locator(scroller)
            # A new entry each time, after the composer's.
            page.goto(base_url, wait_until="domcontentloaded")
            expect(page.locator("#pane-compose")).to_be_visible()
            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            page.locator('button.tab[data-view="report"]').click()
            brief_drawn()

            pane.evaluate("node => { node.scrollTop = 0; }")
            page.evaluate(_READER_PAUSE)
            switch("Simplified Chinese")
            brief_drawn()
            page.evaluate(_READER_PAUSE)
            assert pane.evaluate("node => node.scrollTop") == 0, f"A reader at the top was moved at {width} px."
            switch("English")
            brief_drawn()

            for share in (0.5, 0.93):
                for language in ("Simplified Chinese", "English"):
                    where = f"The change to {language} at {share:.0%} of a run, {width} px,"
                    before = read_to(scroller, prose, share)
                    switch(language)
                    brief_drawn()
                    still_at(before, scroller, prose, where)
                    # What the entry keeps is the position in the new language.
                    page.reload(wait_until="domcontentloaded")
                    brief_drawn()
                    still_at(before, scroller, prose, f"A reload after: {where}")
                    page.go_back()
                    expect(page.locator("#pane-compose")).to_be_visible()
                    page.go_forward()
                    expect(page).to_have_url(f"{base_url}/run/{run_id}")
                    brief_drawn()
                    still_at(before, scroller, prose, f"Back and Forward after: {where}")

            # The brief waits for the sources and the report doesn't: a second late, and the language changed back before it is there.
            for languages in (("Simplified Chinese",), ("English",), ("Simplified Chinese", "English")):
                where = f"The change to {' and '.join(languages)} with the brief late, {width} px,"
                before = read_to(scroller, prose, 0.5)
                late["reads"] = {"sources"}
                for language in languages:
                    switch(language)
                wait_for_count(page, held, len(languages), "held source reads")
                expect(page.locator("article.prose")).to_be_visible()
                still_at(before, scroller, prose, f"{where} before it came,")
                page.wait_for_timeout(1000)
                answer()
                brief_drawn()
                still_at(before, scroller, prose, where)

            # A reader who scrolls on while the run is drawn again is not brought back.
            read_to(scroller, prose, 0.5)
            late["reads"] = {"sources"}
            switch("Simplified Chinese")
            wait_for_count(page, held, 1, "held source reads")
            expect(page.locator("article.prose")).to_be_visible()
            page.evaluate(_READER_PAUSE)
            before = read_to(scroller, prose, 0.7)
            answer()
            brief_drawn()
            still_at(before, scroller, prose, f"The late brief, for a reader who had scrolled on, {width} px,")

            # Another tab, and the position in it. Its labels are in the interface's language.
            page.locator('button.tab[data-view="sources"]').click()
            expect(page.locator(sources).first).to_be_visible()
            for language in ("English", "Simplified Chinese", "English"):
                before = read_to(scroller, sources, 0.6)
                switch(language)
                expect(page.locator('button.tab[data-view="sources"]')).to_have_attribute("aria-selected", "true")
                expect(page.locator(sources).first).to_be_visible()
                still_at(before, scroller, sources, f"The change to {language} on Sources, {width} px,", words=False)

            slug = page.request.get(f"{base_url}/api/samples").json()[0]["slug"]
            page.goto(f"{base_url}/samples/{slug}", wait_until="domcontentloaded")
            expect(page.locator("article.prose")).to_be_visible()
            for share in (0.5, 0.93):
                for language in ("Simplified Chinese", "English"):
                    where = f"The change to {language} at {share:.0%} of a sample, {width} px,"
                    before = read_to(None, prose, share)
                    switch(language)
                    expect(page.locator("article.prose")).to_be_visible()
                    still_at(before, None, prose, where)
                    page.reload(wait_until="domcontentloaded")
                    expect(page.locator("article.prose")).to_be_visible()
                    still_at(before, None, prose, f"A reload after: {where}")
            page.evaluate("window.scrollTo({ top: 0, behavior: 'instant' })")
            switch("Simplified Chinese")
            expect(page.locator("article.prose")).to_be_visible()
            page.evaluate(_READER_PAUSE)
            assert page.evaluate("window.scrollY") == 0, f"A reader at the top of a sample was moved at {width} px."
            switch("English")
            expect(page.locator("article.prose")).to_be_visible()
        assert not refused, "The language-position journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the language-position journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors, "passage_moves": moves})
        raise
    finally:
        context.close()
    return {"language_positions": len(moves), "language_largest_passage_move_px": max(moves)}


def _exercise_run_read_error_words(browser, base_url: str, report_id: str, draft_id: str) -> dict[str, int]:
    """Proxy bodies and run capabilities never become a tab's error sentence."""
    def journey(view: str, run_id: str, language: str) -> int:
        observed = 0
        refused: list[str] = []
        errors: list[str] = []
        marker = "RAW_PRIVATE_PAYLOAD"
        cases = [
            (500, "text/plain", f"Internal Server Error {marker}", "msg_run_read_failed"),
            (502, "text/html", f"<h1>{marker}</h1>", "msg_run_read_failed"),
            (503, "text/plain", "", "msg_run_read_failed"),
            (503, "application/json", json.dumps({"detail": f"Authorization unavailable {marker}"}),
             "msg_run_read_failed"),
            (404, "application/json", json.dumps({"detail": f"No run with id {run_id} {marker}"}),
             "msg_run_read_unavailable"),
            (409, "application/json", json.dumps({"detail": f"Not available now {marker}"}),
             "msg_run_read_state_unavailable"),
            (0, "", "", "msg_network"),
        ]
        fault = cases[0]
        reads = 0
        context = browser.new_context(locale=SMOKE_LOCALE)
        context.add_init_script(f"localStorage.setItem('ui-language', {json.dumps(language)})")

        def guard(route: Route) -> None:
            nonlocal reads
            request = route.request
            parsed = urlsplit(request.url)
            if (parsed.hostname not in {"127.0.0.1", "localhost"}
                    or request.method not in {"GET", "HEAD", "OPTIONS"}):
                refused.append(f"{request.method} {request.url}")
                route.abort("blockedbyclient")
                return
            if request.method == "GET" and parsed.path == f"/api/runs/{run_id}/{view}":
                reads += 1
                status, content_type, body, _key = fault
                if status == 0:
                    route.abort("connectionfailed")
                else:
                    route.fulfill(status=status, content_type=content_type, body=body)
                return
            route.continue_()

        context.route("**/*", guard)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            response = page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            assert response is not None and response.ok, "The read-error fixture page did not load."
            page.locator(f'button.tab[data-view="{view}"]').click()
            panel = page.locator(f'.panel[data-view="{view}"]')
            for index, fault in enumerate(cases):
                if index:
                    panel.locator("button.report__retry").click()
                expected = page.evaluate(
                    "async key => (await import('/static/js/i18n.js')).t(key)", fault[3],
                )
                assert expected != fault[3], "The read-error translation is missing."
                expect(panel.locator(".empty-note")).to_have_text(expected)
                assert bool(re.search(r"[\u3400-\u9fff]", expected)) == (language == "Simplified Chinese")
                expect(panel).not_to_contain_text(marker)
                expect(panel).not_to_contain_text(run_id)
                expect(panel).not_to_contain_text("Request failed (")
                observed += 1
            assert reads == len(cases), "A failed tab read issued an implicit extra request."
            assert not refused, "Requests outside the read-error journey: " + "; ".join(refused)
            assert not errors, "Uncaught page errors in the read-error journey: " + "; ".join(errors)
        except Exception:  # noqa: BLE001 - preserve the visible failure and intercepted case
            capture_failure(page, {"refused": refused, "page_errors": errors, "view": view,
                                   "language": language, "status": fault[0], "reads": reads})
            raise
        finally:
            context.close()
        return observed

    return {"run_read_error_cases": sum(
        journey(view, run_id, language)
        for language in ("English", "Simplified Chinese")
        for view, run_id in (("report", report_id), ("draft", draft_id))
    )}


def _exercise_report_retry(browser, base_url: str, run_id: str) -> dict[str, int]:
    """A failed display read can recover in place, including its citation index."""
    refused: list[str] = []
    errors: list[str] = []
    failed_responses: list[tuple[str, str, int]] = []
    held_report: list[Route] = []
    report_reads: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if (parsed.hostname not in {"127.0.0.1", "localhost"}
                or request.method not in {"GET", "HEAD", "OPTIONS"}):
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        if (request.method == "GET" and parsed.path == f"/api/runs/{run_id}/report"
                and parsed.query == "view=display"):
            report_reads.append(request.url)
            if len(report_reads) == 1:
                route.fulfill(
                    status=503, content_type="application/json",
                    body='{"detail":"Fixture report temporarily unavailable"}',
                )
                return
            if len(report_reads) == 3:
                route.fulfill(
                    status=503, content_type="application/json",
                    body='{"detail":"Fixture report temporarily unavailable"}',
                )
                return
            if len(report_reads) == 4:
                held_report.append(route)
                return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response",
        lambda response: failed_responses.append(
            (response.request.method, urlsplit(response.url).path, response.status)
        ) if response.status >= 400 else None,
    )
    try:
        run_url = f"{base_url}/run/{run_id}"
        response = page.goto(run_url, wait_until="domcontentloaded")
        assert response is not None and response.ok, "The retry fixture page did not load."
        expect(page.locator("#run-pill")).to_have_text("completed")
        expect(page.locator('.panel[data-view="score"] .scorecard')).to_be_visible()
        wait_for_count(page, report_reads, 1, "failed display report reads")

        # This first lookup consumes the report rejection and opens an empty
        # card. Recovery must discard that cached index as well as the report.
        why = page.locator('.panel[data-view="score"] details.dim__why').first
        why.locator("summary").click()
        score_citation = why.locator(".cite").first
        score_citation.click()
        expect(page.locator(".cite-card__missing")).to_be_visible()
        page.keyboard.press("Escape")
        expect(score_citation).to_be_focused()

        # A later lookup retries without requiring the Report tab to clear the
        # rejected report and citation-index promises first.
        score_citation.click()
        card = page.locator(".cite-card")
        expect(card).to_be_visible()
        expect(card).to_contain_text("Bilingual literal .* needle patent")
        expect(card.locator(".cite-card__open")).to_have_attribute("href", "https://example.test/p1")
        assert len(report_reads) == 2, "The later citation lookup did not retry exactly once."
        page.keyboard.press("Escape")

        # Reload for the independent Report-tab retry journey.
        page.reload(wait_until="domcontentloaded")
        expect(page.locator('.panel[data-view="score"] .scorecard')).to_be_visible()
        wait_for_count(page, report_reads, 3, "second failed display report reads")

        page.locator('button.tab[data-view="report"]').click()
        report_panel = page.locator('.panel[data-view="report"]')
        expect(report_panel.locator(".empty-note")).to_have_text("This part could not be read just now. Try again.")
        retry = report_panel.locator("button.report__retry")
        expect(retry).to_have_text("Try again")
        expect(retry).to_have_attribute("type", "button")
        expect(retry).to_have_class(re.compile(r"\bbtn\b.*\bbtn--secondary\b"))
        expect(page).to_have_url(run_url)
        assert len(report_reads) == 3, "Showing the cached failure must not make an implicit GET."

        # Enter starts the retry and moves focus to the panel. While that read
        # is held, reopening Report from the tab strip exercises the in-flight
        # guard; a second Enter would land on the panel, not the old button.
        retry.focus()
        retry.press("Enter")
        wait_for_count(page, report_reads, 4, "retried display report reads")
        assert len(held_report) == 1, "The retry did not produce exactly one held display GET."
        expect(report_panel.locator(".empty-note")).to_have_count(0)
        expect(report_panel.locator("button.report__retry")).to_have_count(0)
        expect(report_panel.locator(".skeleton")).to_be_visible()
        expect(report_panel).to_be_focused()
        page.locator('button.tab[data-view="score"]').click()
        page.locator('button.tab[data-view="report"]').click()
        assert len(held_report) == 1, "Reopening Report bypassed the in-flight display GET guard."
        assert len(report_reads) == 4, "Reopening Report sent another display GET."
        expect(report_panel.locator("button.report__retry")).to_have_count(0)
        expect(report_panel.locator(".skeleton")).to_be_visible()
        held_report.pop().continue_()

        report = report_panel.locator("article.prose")
        expect(report).to_contain_text(REPORT_SENTINEL)
        expect(report_panel.locator(".empty-note")).to_have_count(0)
        expect(page).to_have_url(run_url)
        assert len(report_reads) == 4, "Rendering the recovered report sent another display GET."

        report.locator(".cite").first.click()
        card = page.locator(".cite-card")
        expect(card).to_be_visible()
        expect(card).to_contain_text("Bilingual literal .* needle patent")
        expect(card.locator(".cite-card__open")).to_have_attribute("href", "https://example.test/p1")
        # This context stores no access code, so the boot's access check is
        # refused; the only other failed responses are the injected fixtures.
        failed = [item for item in failed_responses if item[1] != "/api/access/check"]
        assert failed == [
            ("GET", f"/api/runs/{run_id}/report", 503),
            ("GET", f"/api/runs/{run_id}/report", 503),
        ], failed_responses
        assert not refused, "Requests outside the retry journey: " + "; ".join(refused)
        assert not errors, "Uncaught page errors in the retry journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - keep the picture of whatever the reader was shown
        capture_failure(page, {
            "refused": refused, "page_errors": errors, "failed_responses": failed_responses,
            "report_reads": report_reads,
        })
        raise
    finally:
        context.close()
    return {"report_retry_gets": len(report_reads), "report_retry_injected_503s": len(failed)}


def _exercise_decision_retry(browser, base_url: str, run_id: str) -> dict[str, int]:
    """A failed decision-conclusion read can be asked again from its card."""
    refused: list[str] = []
    errors: list[str] = []
    failed_responses: list[tuple[str, str, int]] = []
    decision_reads: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if (parsed.hostname not in {"127.0.0.1", "localhost"}
                or request.method not in {"GET", "HEAD", "OPTIONS"}):
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        if request.method == "GET" and parsed.path == f"/api/runs/{run_id}/decision":
            decision_reads.append(request.url)
            # The first read and the first retry fail; the second retry is
            # answered by the saved conclusion.
            if len(decision_reads) <= 2:
                route.fulfill(
                    status=503, content_type="application/json",
                    body='{"detail":"Fixture decision temporarily unavailable"}',
                )
                return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response",
        lambda response: failed_responses.append(
            (response.request.method, urlsplit(response.url).path, response.status)
        ) if response.status >= 400 else None,
    )
    try:
        run_url = f"{base_url}/run/{run_id}"
        response = page.goto(run_url, wait_until="domcontentloaded")
        assert response is not None and response.ok, "The decision retry fixture page did not load."
        expect(page.locator("#run-pill")).to_have_text("completed")
        verdict = page.locator(".verdict-card")
        expect(verdict).to_have_attribute("data-state", "unread")
        expect(verdict.locator(".verdict-card__verdict")).to_have_text("The report's conclusion could not be read")
        retry = verdict.locator("button.verdict-card__retry")
        expect(retry).to_have_text("Try again")
        expect(retry).to_have_attribute("type", "button")
        expect(verdict.locator(".verdict-card__open")).to_have_text("Open the report")
        assert len(decision_reads) == 1, "The unread card was shown after more than one decision GET."

        # A second failure keeps the explanation and a retry that still works.
        retry.click()
        wait_for_count(page, decision_reads, 2, "retried decision reads")
        expect(verdict).to_have_attribute("data-state", "unread")
        expect(verdict.locator(".verdict-card__verdict")).to_have_text("The report's conclusion could not be read")
        expect(retry).to_be_enabled()
        expect(retry).to_be_focused()
        expect(verdict.locator(".verdict-card__open")).to_have_text("Open the report")
        assert len(decision_reads) == 2, "One retry sent more than one decision GET."

        # The next retry reads the saved conclusion into the same place.
        retry.click()
        wait_for_count(page, decision_reads, 3, "second retried decision reads")
        expect(verdict).to_have_attribute("data-state", "stated")
        expect(verdict).to_have_attribute("data-verdict", "defer")
        expect(verdict.locator(".verdict-card__verdict")).to_have_text("DEFER")
        expect(verdict.locator(".verdict-card__quote")).to_contain_text("the actor-specific conclusion is DEFER")
        expect(verdict.locator("button.verdict-card__retry")).to_have_count(0)
        expect(page.locator(".verdict-card")).to_have_count(1)
        expect(page).to_have_url(run_url)
        assert len(decision_reads) == 3, "Showing the recovered conclusion sent another decision GET."

        failed = [item for item in failed_responses if item[1] != "/api/access/check"]
        assert failed == [
            ("GET", f"/api/runs/{run_id}/decision", 503),
            ("GET", f"/api/runs/{run_id}/decision", 503),
        ], failed_responses
        assert not refused, "Requests outside the decision retry journey: " + "; ".join(refused)
        assert not errors, "Uncaught page errors in the decision retry journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - keep the picture of whatever the reader was shown
        capture_failure(page, {
            "refused": refused, "page_errors": errors, "failed_responses": failed_responses,
            "decision_reads": decision_reads,
        })
        raise
    finally:
        context.close()
    return {"decision_retry_gets": len(decision_reads), "decision_retry_injected_503s": len(failed)}


def _exercise_draft_retry(browser, base_url: str, run_id: str) -> dict[str, int]:
    """A failed saved-draft read can recover without disturbing another tab."""
    refused: list[str] = []
    errors: list[str] = []
    failed_responses: list[tuple[str, str, int]] = []
    held_draft: list[Route] = []
    draft_reads: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if (parsed.hostname not in {"127.0.0.1", "localhost"}
                or request.method not in {"GET", "HEAD", "OPTIONS"}):
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        if request.method == "GET" and parsed.path == f"/api/runs/{run_id}/draft":
            draft_reads.append(request.url)
            if len(draft_reads) == 1:
                route.fulfill(
                    status=503, content_type="application/json",
                    body='{"detail":"Fixture draft temporarily unavailable"}',
                )
                return
            if len(draft_reads) == 2:
                held_draft.append(route)
                return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response",
        lambda response: failed_responses.append(
            (response.request.method, urlsplit(response.url).path, response.status)
        ) if response.status >= 400 else None,
    )
    try:
        run_url = f"{base_url}/run/{run_id}"
        response = page.goto(run_url, wait_until="domcontentloaded")
        assert response is not None and response.ok, "The draft-retry fixture page did not load."
        draft_panel = page.locator('.panel[data-view="draft"]')
        expect(draft_panel.locator(".empty-note")).to_have_text("This part could not be read just now. Try again.")
        retry = draft_panel.locator("button.draft__retry")
        expect(retry).to_have_text("Try again")
        expect(retry).to_have_attribute("type", "button")
        assert len(draft_reads) == 1, "The failed draft read was not cached for the retry action."

        retry.focus()
        retry.press("Enter")
        wait_for_count(page, draft_reads, 2, "retried draft reads")
        assert len(held_draft) == 1, "The retry did not produce exactly one held draft GET."
        expect(draft_panel.locator(".skeleton")).to_be_visible()
        expect(draft_panel).to_be_focused()

        page.locator('button.tab[data-view="sources"]').click()
        expect(page.locator('.panel[data-view="sources"] .sources')).to_be_visible()
        page.locator('button.tab[data-view="draft"]').click()
        expect(draft_panel.locator(".skeleton")).to_be_visible()
        assert len(draft_reads) == 2, "Reopening Draft bypassed the in-flight GET guard."

        held_draft.pop().continue_()
        expect(draft_panel.locator(".draft-note")).to_contain_text(
            "This is a reviewed draft with no score.")
        draft = draft_panel.locator("article.prose--draft")
        expect(draft).to_contain_text(DRAFT_SENTINEL)
        expect(draft_panel.locator("button.draft__retry")).to_have_count(0)
        assert len(draft_reads) == 2, "Rendering the recovered draft sent another GET."

        draft.locator(".cite").first.click()
        card = page.locator(".cite-card")
        expect(card).to_be_visible()
        expect(card).to_contain_text("Fixture patent. Fixture publisher")
        expect(card.locator(".cite-card__open")).to_have_attribute("href", "https://example.test/p1")
        failed = [item for item in failed_responses if item[1] != "/api/access/check"]
        assert failed == [("GET", f"/api/runs/{run_id}/draft", 503)], failed_responses
        assert not refused, "Requests outside the draft retry journey: " + "; ".join(refused)
        assert not errors, "Uncaught page errors in the draft retry journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - keep the reader's visible failure
        capture_failure(page, {
            "refused": refused, "page_errors": errors, "failed_responses": failed_responses,
            "draft_reads": draft_reads,
        })
        raise
    finally:
        context.close()
    return {"draft_retry_gets": len(draft_reads), "draft_retry_injected_503s": len(failed)}


def _exercise_score_retry(browser, base_url: str, run_id: str) -> dict[str, int]:
    """A failed scores read can be asked again from the Scorecard tab."""
    refused: list[str] = []
    errors: list[str] = []
    failed_responses: list[tuple[str, str, int]] = []
    held_scores: list[Route] = []
    score_reads: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if (parsed.hostname not in {"127.0.0.1", "localhost"}
                or request.method not in {"GET", "HEAD", "OPTIONS"}):
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        if request.method == "GET" and parsed.path == f"/api/runs/{run_id}/scores":
            score_reads.append(request.url)
            if len(score_reads) == 1:
                route.fulfill(
                    status=503, content_type="application/json",
                    body='{"detail":"Fixture scores temporarily unavailable"}',
                )
                return
            if len(score_reads) == 2:
                held_scores.append(route)
                return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response",
        lambda response: failed_responses.append(
            (response.request.method, urlsplit(response.url).path, response.status)
        ) if response.status >= 400 else None,
    )
    try:
        response = page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The score-retry fixture page did not load."
        score_panel = page.locator('.panel[data-view="score"]')
        retry = score_panel.locator("button.score__retry")
        expect(score_panel.locator(".empty-note")).to_have_text("This part could not be read just now. Try again.")
        expect(retry).to_have_text("Try again")
        expect(retry).to_have_attribute("type", "button")

        # The report shares the failed read and stays readable without it.
        page.locator('button.tab[data-view="report"]').click()
        report_panel = page.locator('.panel[data-view="report"]')
        expect(report_panel.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
        expect(report_panel.locator(".report-score")).to_have_count(0)
        page.locator('button.tab[data-view="score"]').click()
        expect(retry).to_be_visible()
        assert len(score_reads) == 1, "Showing the cached failure must not make an implicit GET."

        retry.focus()
        retry.press("Enter")
        wait_for_count(page, score_reads, 2, "retried score reads")
        assert len(held_scores) == 1, "The retry did not produce exactly one held scores GET."
        expect(score_panel.locator(".skeleton")).to_be_visible()
        expect(score_panel).to_be_focused()
        page.locator('button.tab[data-view="report"]').click()
        page.locator('button.tab[data-view="score"]').click()
        expect(score_panel.locator(".skeleton")).to_be_visible()
        expect(retry).to_have_count(0)
        assert len(score_reads) == 2, "Reopening Scorecard bypassed the in-flight GET guard."

        held_scores.pop().continue_()
        expect(score_panel.locator(".scorecard__value")).to_have_text("65.0")
        expect(score_panel.locator(".empty-note")).to_have_count(0)
        assert len(score_reads) == 2, "Rendering the recovered scorecard sent another GET."
        failed = [item for item in failed_responses if item[1] != "/api/access/check"]
        assert failed == [("GET", f"/api/runs/{run_id}/scores", 503)], failed_responses
        assert not refused, "Requests outside the score retry journey: " + "; ".join(refused)
        assert not errors, "Uncaught page errors in the score retry journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - keep the reader's visible failure
        capture_failure(page, {
            "refused": refused, "page_errors": errors, "failed_responses": failed_responses,
            "score_reads": score_reads,
        })
        raise
    finally:
        context.close()
    return {"score_retry_gets": len(score_reads), "score_retry_injected_503s": len(failed)}


def _exercise_browser(
    base_url: str, run_id: str, print_run_id: str, fault_ids: tuple[str, str, str],
    runtime_ids: tuple[str, str, str], cap_run_id: str, foreign_run_id: str,
    decision_run_id: str, chinese_run_id: str, resumed_pair: tuple[str, str],
    owned_pair: tuple[str, str], account_pair: tuple[str, str],
    failed_decision_ids: tuple[str, str, str, str], near_deadline_id: str,
    retry_run_id: str, draft_retry_run_id: str, focus_run_id: str,
) -> dict[str, int]:
    external_requests: list[str] = []
    mutation_attempts: list[str] = []
    plan_requests: list[str | None] = []
    console_errors: list[str] = []
    unexpected_console_errors: list[str] = []
    http_failures: list[tuple[str, str, int]] = []
    page_errors: list[str] = []
    source_requests = 0
    page: Page | None = None
    held_progress: list[Route] = []
    held_sources: list[Route] = []
    faults = {"hold_progress": False, "scoring_stage": False, "hold_sources": False,
              "fail_sources": False, "history_503": False}
    deadline_api_payload: dict | None = None
    retry_audit: dict[str, int] = {}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale=SMOKE_LOCALE)

        def guard_route(route: Route) -> None:
            nonlocal source_requests, deadline_api_payload
            request = route.request
            parsed = urlsplit(request.url)
            if parsed.hostname not in {"127.0.0.1", "localhost"}:
                external_requests.append(f"{request.method} {request.url}")
                route.abort("blockedbyclient")
                return
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                if request.method == "POST" and parsed.path == f"/api/runs/{run_id}/feedback":
                    # Unpaid and bounded to a closed vocabulary; the one write
                    # this journey makes on purpose, verified on disk below.
                    route.continue_()
                    return
                if request.method == "POST" and parsed.path == "/api/plan":
                    # The topic reading "Retry with the same topic" asks for:
                    # outside the daily quota and never receipted, but a model
                    # call on the server, so answered here and never sent on.
                    plan_requests.append(json.loads(request.post_data or "{}").get("topic"))
                    route.fulfill(status=200, json={
                        "planned": True, "resolved": True, "search_topic": "fixture search topic",
                        "aliases": [], "components": [],
                    })
                    return
                mutation_attempts.append(f"{request.method} {parsed.path}")
                route.abort("blockedbyclient")
                return
            if parsed.path == f"/api/runs/{run_id}/sources":
                source_requests += 1
            if parsed.path == f"/api/runs/{near_deadline_id}/progress":
                # The active handle supplies the deadline data below.  This
                # historical ETA is intercepted because constructing a full
                # six-run record here would obscure the browser seam; api.eta
                # has its own data-driven coverage.  In particular, this must
                # not replace the current run's API-owned remaining seconds.
                response = route.fetch()
                deadline_api_payload = response.json()
                body = dict(deadline_api_payload)
                if faults["scoring_stage"]:
                    # The worker moving on from review: the stage a read names.
                    body["stage"] = "Agent 6 — Scorer"
                body["eta"] = {
                    "remaining_seconds": 150, "low_seconds": 60, "high_seconds": 240,
                    "basis_runs": 6, "basis": "stages", "overdue": True, "few_sample_stages": [],
                }
                route.fulfill(response=response, json=body)
                return
            if faults["hold_progress"] and parsed.path == f"/api/runs/{run_id}/progress":
                held_progress.append(route)
                return
            if parsed.path == f"/api/runs/{focus_run_id}/sources":
                if faults["hold_sources"]:
                    held_sources.append(route)
                    return
                if faults["fail_sources"]:
                    faults["fail_sources"] = False
                    route.fulfill(
                        status=503, content_type="application/json",
                        body='{"detail":"fixture unavailable"}',
                    )
                    return
            if faults["history_503"] and parsed.path == f"/api/runs/{run_id}":
                faults["history_503"] = False
                route.fulfill(status=503, content_type="application/json", body='{"detail":"fixture unavailable"}')
                return
            route.continue_()

        def record_response(response: Response) -> None:
            if response.status >= 400:
                request = response.request
                http_failures.append(
                    (request.method, urlsplit(response.url).path, response.status)
                )

        context.route("**/*", guard_route)
        page = context.new_page()
        page.on(
            "console",
            lambda message: console_errors.append(message.text)
            if message.type == "error"
            else None,
        )
        page.on("response", record_response)
        page.on("pageerror", lambda error: page_errors.append(str(error)))

        try:
            sample_print_reports = _exercise_sample_print(page, base_url)
            run_print_pages = _exercise_run_print(page, base_url, print_run_id)
            sample_contents_reports = _exercise_sample_contents(page, base_url)
            sample_reading_positions = _exercise_sample_reading_position(page, base_url)
            response = page.goto(base_url, wait_until="domcontentloaded")
            assert response is not None and response.ok, "The SPA entry point did not load."
            csp = response.headers.get("content-security-policy", "")
            assert "default-src 'self'" in csp, "The browser response lost its CSP boundary."

            gate = page.locator("#gate")
            expect(gate).to_be_visible()

            page.locator("#gate-input").fill("wrong-browser-smoke-code")
            page.locator("#gate-submit").click()
            expect(page.locator("#gate-error")).to_be_visible()
            expect(gate).to_be_visible()

            page.locator("#gate-input").fill(ACCESS_CODE)
            page.locator("#gate-submit").click()
            expect(gate).to_be_hidden()
            _exercise_phone_menu(page, run_id)
            _exercise_theme_toggle(page)
            _assert_theme_icon_before_theme_js(browser, base_url)

            run_item = page.locator(f'button.runitem[data-run-id="{run_id}"]')
            expect(run_item).to_be_visible()
            expect(run_item).to_contain_text(FIXTURE_TOPIC)

            # Exercise local admission UX without submitting. A two-character
            # value must remain disabled; a scoped topic enables the control.
            # The route guard below would still block the POST if a later UI
            # change accidentally submitted during either assertion.
            run_button = page.locator("#run-btn")
            expect(run_button).to_be_disabled()
            page.locator("#topic").fill("ab")
            expect(run_button).to_be_disabled()
            page.locator("#topic").fill(
                "Quantum sensor arrays for industrial predictive maintenance"
            )
            expect(run_button).to_be_enabled()

            # A live Review close to its non-default runtime limit has an
            # actual API countdown and a saved Writer checkpoint.  The ETA
            # payload is intentionally a separate historical observation: it
            # cannot make the current Review's remaining time known.
            with _live_review_window(near_deadline_id):
                deadline_item = page.locator(f'button.runitem[data-run-id="{near_deadline_id}"]')
                expect(deadline_item).to_be_visible()
                # Watching the stage line starts before the run is opened (#769).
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
                deadline_item.click()
                expect(page).to_have_url(f"{base_url}/run/{near_deadline_id}")
                elapsed = page.locator("#run-elapsed")
                expect(elapsed).to_have_text(re.compile(r"^\d+:\d{2}$"))
                before_tick = elapsed.inner_text()
                expect(elapsed).not_to_have_text(before_tick)
                assert page.locator("#run-elapsed, #run-print-elapsed").evaluate_all(
                    "nodes => nodes.filter(n => n.getClientRects().length).map(n => n.id)") == ["run-elapsed"]
                expect(page.locator("#run-current-step")).to_contain_text("Review")
                # Opened on a running run: the stage is drawn, and nothing is said for it (#769).
                stage_line = page.locator("#run-stage-now")

                def writes() -> list[str]:
                    return page.evaluate("window.__stageWatch.writes")

                def reads_drawn(count: int) -> None:
                    """Wait until `count` more reads have been drawn: each puts a new stage list on the page."""
                    drawn = page.evaluate("window.__stageWatch.redraws")
                    page.wait_for_function(
                        "drawn => window.__stageWatch.redraws >= drawn", arg=drawn + count, timeout=15_000)

                expect(page.locator("#run-body .stages")).to_be_visible()
                assert writes() == [], writes()
                expect(page.locator("#run-deadline")).to_have_text(
                    re.compile(r"Run limit 13:00 · up to [0-2]:[0-5][0-9] remaining"),
                )
                expect(page.locator("#run-deadline-note")).to_contain_text(
                    "If the run times out, the saved writer checkpoint may provide a draft.",
                )
                expect(page.locator("#run-eta")).to_contain_text(
                    "The remaining time for the current step cannot yet be estimated.",
                )
                expect(page.locator("#run-eta")).to_contain_text(
                    "subsequent steps (Scoring) took 1–4 min in total.",
                )
                assert deadline_api_payload is not None, "The live deadline header never read progress."
                budget = deadline_api_payload.get("runtime_budget")
                assert isinstance(budget, dict), deadline_api_payload
                assert budget.get("hard_timeout_seconds") == 780, budget
                remaining = budget.get("remaining_seconds")
                assert isinstance(remaining, int) and 0 <= remaining <= 130, budget
                # The slowest of those earlier runs needed more than the time
                # left, and the limit line says so (2026-11-27: never said).
                expect(page.locator("#run-deadline")).to_contain_text(
                    "· Going by past runs, this run may come close to the 13-minute limit",
                )
                _assert_run_leave_layout(page)
                # The writer's report is saved and the review is under way:
                # the page offers it, closed, and says what it is once opened.
                live_draft = page.locator("#run-body details.live-draft")
                summary = live_draft.locator("summary")
                expect(summary).to_have_text("Read the draft now (in review, not scored)")
                expect(live_draft.locator("article.prose")).to_be_hidden()
                summary.focus()
                expect(summary).to_be_focused()
                with page.expect_response(lambda r: urlsplit(r.url).path == f"/api/runs/{near_deadline_id}/draft"):
                    summary.press("Enter")
                expect(live_draft.locator(".draft-note")).to_contain_text("not the assessment's conclusion")
                expect(live_draft.locator("article.prose")).to_contain_text("Saved browser smoke writer checkpoint")
                # The stage list is redrawn on every read; the open draft, its focus,
                # and any selected text inside it stay (#768).
                reads_drawn(1)
                expect(live_draft).to_have_attribute("open", "")
                expect(summary).to_be_focused()
                expect(live_draft.locator("article.prose")).to_contain_text("Saved browser smoke writer checkpoint")
                expect(live_draft.locator("article.prose")).to_have_attribute("lang", "en")
                selected = page.evaluate("""() => {
                    const el = document.querySelector('#run-body details.live-draft article.prose p');
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(range);
                    return sel.toString();
                }""")
                assert selected.strip(), selected
                reads_drawn(1)
                assert page.evaluate("() => window.getSelection().toString()") == selected
                expect(page.locator("#run-body .stages")).to_be_visible()
                assert writes() == [], writes()  # ...nor for a further read of the same stage
                drawn = page.evaluate("window.__stageWatch.redraws")
                page.locator("#ui-lang").select_option("Simplified Chinese")
                page.wait_for_function("drawn => window.__stageWatch.redraws > drawn", arg=drawn, timeout=15_000)
                _assert_run_leave_layout(page)
                with browser.new_context(
                    locale=SMOKE_LOCALE, storage_state=context.storage_state(),
                    viewport={"width": 768, "height": 720}, has_touch=True, is_mobile=True,
                ) as tablet:
                    tablet.route("**/*", guard_route)
                    touch_page = tablet.new_page()
                    touch_page.goto(f"{base_url}/run/{near_deadline_id}")
                    expect(touch_page.locator("#run-leave")).to_contain_text("历史记录")
                    _assert_run_leave_layout(touch_page, tablet=True)
                expect(page.locator("#run-current-step")).to_contain_text("审查引用与论断")
                expect(page.locator("#run-eta")).to_contain_text("后续步骤（评分）合计用时 1–4 分钟")
                expect(page.locator("#run-deadline")).to_contain_text("本次运行时限 13:00")
                expect(page.locator("#run-deadline")).to_contain_text("按以往的运行估计，可能接近 13 分钟时限")
                expect(live_draft.locator("summary")).to_have_text("先读草稿（审查中、未评分）")
                for selector in ("#run-current-step", "#run-eta", "#run-deadline", "#run-deadline-note"):
                    expect(page.locator(selector)).to_be_in_viewport(ratio=1)
                if live_draft.get_attribute("open") is None:
                    live_draft.locator("summary").click()
                expect(live_draft).to_have_attribute("open", "")
                expect(live_draft.locator("article.prose")).to_have_attribute("lang", "en")
                # Nor for the change of language, whose first read shows the stage the page
                # had. When a read then shows the next stage, the line says it once, in the
                # interface's language, and a further read of that stage leaves it as it was.
                assert writes() == [], writes()
                # When the fold's name changes (review -> scoring) while focus is inside it,
                # the rebuilt fold moves focus to its new summary (#768).
                live_draft.locator("summary").focus()
                expect(live_draft.locator("summary")).to_be_focused()
                faults["scoring_stage"] = True
                expect(stage_line).to_have_text("现在：评估商业化就绪度")
                expect(page.locator("#run-current-step")).to_contain_text("评估商业化就绪度")
                expect(live_draft.locator("summary")).to_be_focused()
                expect(stage_line).to_have_attribute("role", "status")
                expect(stage_line).to_have_attribute("aria-live", "polite")
                reads_drawn(1)
                assert writes() == ["现在：评估商业化就绪度"], writes()
                # The switch back empties the line (a write); scoring is the stage the page had.
                drawn = page.evaluate("window.__stageWatch.redraws")
                page.locator("#ui-lang").select_option("English")
                page.wait_for_function("drawn => window.__stageWatch.redraws > drawn", arg=drawn, timeout=15_000)
                expect(page.locator("#run-current-step")).to_contain_text("Scoring")
                assert writes() == ["现在：评估商业化就绪度", ""], writes()
                faults["scoring_stage"] = False

            # Delay the first state response, not the page or the real worker.
            # Before it arrives the old client invented running and offered a
            # Cancel action which could delete an already completed report.
            faults["hold_progress"] = True
            run_item.click()
            # Have the request in hand before judging the page: the handler that
            # holds it runs only while playwright pumps events, and the request
            # used to arrive 0 to 31 ms before an assertion that did not wait.
            wait_for_count(page, held_progress, 1, "progress requests held")
            expect(page).to_have_url(f"{base_url}/run/{run_id}")
            expect(page.locator("#run-pill")).to_have_text("unknown")
            expect(page.locator("#run-actions button")).to_have_count(0)
            assert len(held_progress) == 1, "A second progress request went out while the first was unanswered."
            faults["hold_progress"] = False
            held_progress.pop().continue_()
            expect(page.locator("#run-title")).to_have_text(FIXTURE_TOPIC)
            expect(page.locator("#run-pill")).to_have_text("completed")
            # Opened already finished, so it is history: no "analysis complete" toast.
            expect(page.locator(".toast--success")).to_have_count(0)
            terminal = page.locator("#run-terminal")
            expect(terminal).to_have_text("· worker completed")
            expect(terminal).to_have_attribute(
                "title",
                "Reason: the worker finished\nTermination: the process exited on its own",
            )

            # With scores present the first visible tab is the scorecard.
            # Select the report explicitly rather than weakening its assertion.
            page.locator('button.tab[data-view="report"]').click()
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
            expect(page.locator("article.prose")).to_have_attribute("lang", "en")
            # The shipped subset renderer deliberately falls back to a <p>
            # for blockquotes. Assert the actual visible paragraph contract,
            # not a blockquote element this renderer has never produced.
            # The page shows the code-derived gate as sentences; the saved
            # file keeps its codes (report_display.py).
            applicability = page.locator("article.prose p").filter(has_text="Scope of this assessment")
            expect(applicability).to_have_count(1)
            expect(applicability).to_be_visible()
            expect(applicability).to_contain_text("An orientation brief")
            # This line is part of the report as shown (report_display.py),
            # which spells it as the interface's own sentences do.
            expect(applicability).to_contain_text("gives no GO / NO-GO for a particular decision-maker.")
            expect(applicability).to_contain_text("No success criteria were given")
            expect(applicability).not_to_contain_text("not_established")
            expect(page.locator("article.prose")).not_to_contain_text("Actor-specific GO is approved.")

            page.locator('button.tab[data-view="score"]').click()
            market_caveat = page.locator(".scorecard__market-caveat")
            expect(market_caveat).to_be_visible()
            expect(market_caveat).to_have_attribute("data-comparability", "not_assessed")
            expect(market_caveat).to_have_attribute("data-legacy-signal", "triggered")
            expect(market_caveat).to_contain_text("does not establish comparable USD estimates")
            expect(page.locator(".scorecard__value")).to_have_text("65.0")
            expect(page.locator(".dim__value").nth(3)).to_have_text("3.5 / 5")
            delivered_scores = page.request.get(f"{base_url}/api/runs/{run_id}/scores").json()
            assert delivered_scores["market_comparison"]["comparability_status"] == "not_assessed"
            assert delivered_scores["market_comparison"]["legacy_cap_signal"] == "triggered"

            # The three checks share one tab; each says its result in a line
            # and keeps its items behind a fold that is read when opened.
            page.locator('button.tab[data-view="checks"]').click()
            checks_panel = page.locator('.panel[data-view="checks"]')
            expect(checks_panel).to_be_visible()
            for old_tab in ("grounding", "consistency", "report-audit"):
                expect(page.locator(f'button.tab[data-view="{old_tab}"]')).to_have_count(0)
            audit_panel = checks_panel.locator('.check[data-check="report-audit"]')
            expect(audit_panel.locator(".check__title")).to_have_text("Report audit")
            expect(audit_panel.locator(".check__verdict")).not_to_be_empty()
            expect(audit_panel.locator(".check__body")).to_be_hidden()
            audit_panel.locator("details.check__details > summary").click()
            expect(audit_panel).to_contain_text("Candidates: 1; checked: 0; unverifiable: 1")
            expect(audit_panel).to_contain_text("Only part of the audit")
            expect(audit_panel).not_to_contain_text("No issue was found")
            # Every tab of a finished run, with its folds open: no heading
            # outside the report's own text skips a level (#699). The folds
            # this opens are closed again for the steps below.
            for view in page.locator("button.tab").evaluate_all("tabs => tabs.map(tab => tab.dataset.view)"):
                page.locator(f'button.tab[data-view="{view}"]').click()
                panel = page.locator(f'.panel[data-view="{view}"]')
                expect(panel.locator(".skeleton")).to_have_count(0)
                opened = panel.evaluate_handle("""panel => {
                    const shut = [...panel.querySelectorAll("details:not([open])")];
                    for (const fold of shut) fold.open = true;
                    return shut;
                }""")
                expect(panel.locator(".skeleton")).to_have_count(0)
                _assert_heading_outline(page, f"the {view} tab")
                opened.evaluate("folds => { for (const fold of folds) fold.open = false; }")
            page.locator('button.tab[data-view="report"]').click()
            expect(page.locator("article.prose")).to_be_visible()

            # Reader feedback: one click crosses the real route to disk, the
            # second question appears, and the recorded answer is what the API
            # reads back under the same code. Neither click is a paid request.
            feedback = page.locator(".feedback")
            expect(feedback).to_be_visible()
            expect(feedback.locator(".feedback__parts")).to_be_hidden()
            status_locator = feedback.locator(".feedback__status")
            expect(status_locator).to_have_attribute("role", "status")
            status_handle = status_locator.element_handle()
            assert status_handle is not None, "The feedback status element was not found."
            answers_group = feedback.get_by_role("group", name="Did this report change how you see the decision?")
            expect(answers_group.get_by_role("button", name="Yes", exact=True)).to_be_visible()
            # Answered from the keyboard: one request, and focus moves on to
            # the part question rather than falling to the page body.
            feedback_posts: list[str] = []
            page.on("request", lambda request: feedback_posts.append(request.url) if (
                request.method == "POST" and urlsplit(request.url).path == f"/api/runs/{run_id}/feedback") else None)
            answers_group.get_by_role("button", name="Yes", exact=True).focus()
            with page.expect_response(
                lambda response: urlsplit(response.url).path == f"/api/runs/{run_id}/feedback"
                and response.request.method == "POST",
            ) as answered:
                page.keyboard.press("Enter")
            assert answered.value.status == 200
            expect(status_locator).to_contain_text("Recorded with this run.")
            assert status_handle.evaluate("el => el.isConnected"), "Feedback status element was replaced on save."
            assert "Recorded with this run." in status_handle.inner_text()
            expect(feedback.locator(".feedback__parts")).to_be_visible()
            parts_group = feedback.get_by_role("group", name="Which part mattered most?")
            expect(parts_group.get_by_role("button", name="Scorecard", exact=True)).to_be_focused()
            assert len(feedback_posts) == 1, feedback_posts
            parts_group.get_by_role("button", name="Report", exact=True).click()
            expect(parts_group.get_by_role("button", name="Report", exact=True)).to_have_attribute("aria-pressed", "true")
            recorded = page.request.get(f"{base_url}/api/runs/{run_id}/feedback",
                                        headers={"X-Access-Code": ACCESS_CODE}).json()
            assert (recorded["recorded"], recorded["changed_view"], recorded["part"]) == (True, "yes", "report")

            # A failed save keeps its message and returns focus to the control
            # used, enabled, so the reader can retry. Answered here, not sent.
            feedback_path = f"{base_url}/api/runs/{run_id}/feedback"
            held_feedback: list[Route] = []

            def fail_feedback(route: Route) -> None:
                if route.request.method != "POST":
                    route.continue_()
                elif hold_feedback:
                    held_feedback.append(route)
                else:
                    route.fulfill(status=500, json={"detail": "fixture failure"})

            hold_feedback = False
            page.route(feedback_path, fail_feedback)
            try:
                no = answers_group.get_by_role("button", name="No", exact=True)
                no.focus()
                page.keyboard.press("Enter")
                expect(status_locator).to_contain_text("Your answer could not be saved.")
                assert status_handle.evaluate("el => el.isConnected"), "Feedback status element was replaced on failure."
                assert "Your answer could not be saved." in status_handle.inner_text()
                expect(no).to_be_focused()
                expect(no).to_be_enabled()

                # Focus the reader moves away while the save is out stays put.
                hold_feedback = True
                unsure = feedback.get_by_role("button", name="Not sure", exact=True)
                unsure.focus()
                page.keyboard.press("Enter")
                deadline = time.monotonic() + 2
                while not held_feedback and time.monotonic() < deadline:
                    page.wait_for_timeout(10)
                assert held_feedback, "The held feedback save was not intercepted."
                report_tab = page.locator('button.tab[data-view="report"]')
                report_tab.focus()
                held_feedback.pop().fulfill(status=500, json={"detail": "fixture failure"})
                expect(feedback.locator(".feedback__status")).to_contain_text("Your answer could not be saved.")
                expect(report_tab).to_be_focused()
            finally:
                for held in held_feedback:
                    held.fulfill(status=500, json={"detail": "fixture failure"})
                page.unroute(feedback_path, fail_feedback)

            # Disk -> real HTTP JSON -> actual Chromium textContent, with one
            # source GET per render. The first render opens the score tab, which
            # reads the sources once for its market figures and shares them with
            # the sources tab; the redraw opens Sources, which reads them once
            # itself. Language switching intentionally re-renders;
            # searching, expanding, paging and revisiting tabs must not re-fetch.
            # The English pass ends on Sources, and the redraw in Chinese stays
            # there, its panel already in Chinese without a click (#589).
            for chinese in (False, True):
                if chinese:
                    with page.expect_response(
                        lambda response: urlsplit(response.url).path == f"/api/runs/{run_id}/sources",
                    ) as source_read:
                        page.locator("#ui-lang").select_option("Simplified Chinese")
                    assert source_read.value.status == 200 and source_read.value.request.method == "GET"
                    expect(page.locator('button.tab[data-view="sources"]')).to_have_text("来源")
                    _expect_open_tab(page, "sources")
                    # The deployment's slots are an administrator's to watch: a code
                    # holder is shown the line only when every slot is taken.
                    expect(page.locator("#capacity")).to_be_hidden()
                    starter = page.locator("#starters .starter").first
                    expect(starter).to_have_text("电动汽车用固态电池")
                    expect(starter).to_have_attribute("data-topic", "电动汽车用固态电池")
                _check_reliability_columns(page)
                before_sources = source_requests
                if not chinese:
                    page.locator('button.tab[data-view="sources"]').click()
                # Outside the page's own network, so it is not counted as a render GET.
                collection = page.request.get(f"{base_url}/api/runs/{run_id}/sources").json()
                assert collection == _browser_source_fixture()
                _exercise_sources_panel(page, collection, chinese=chinese)
                page.locator('button.tab[data-view="report"]').click()
                expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
                expect(page.locator("article.prose")).to_have_attribute("lang", "en")
                _assert_run_header_layout(page, chinese=chinese)
                page.locator('button.tab[data-view="sources"]').click()
                expect(page.locator(".source__id")).to_have_count(50)
                assert source_requests == before_sources, (
                    "Opening, searching, paging and revisiting the sources tab must not re-fetch: "
                    "the render's one GET is shared.")
            assert source_requests == 2, "Two language renders must produce exactly two source GETs."
            # Left on Report, the switch back keeps Report the same way.
            page.locator('button.tab[data-view="report"]').click()
            page.locator("#ui-lang").select_option("English")
            expect(page.locator('button.tab[data-view="sources"]')).to_have_text("Sources")
            _expect_open_tab(page, "report")
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
            expect(page.locator("#capacity")).to_be_hidden()
            expect(page.locator("#starters .starter").first).to_have_attribute(
                "data-topic", "solid-state batteries for electric vehicles")
            # Only a redraw of the same run keeps the tab: another run opens on
            # its own first tab, and so does this run when it is opened again.
            page.locator(f'button.runitem[data-run-id="{cap_run_id}"]').click()
            expect(page).to_have_url(f"{base_url}/run/{cap_run_id}")
            _expect_open_tab(page, "score")
            run_item.click()
            expect(page).to_have_url(f"{base_url}/run/{run_id}")
            _expect_open_tab(page, "score")
            page.locator('button.tab[data-view="report"]').click()
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)

            # Real Chromium download of the completed report: suggested filename
            # carries the sanitized topic and run ID, and bytes match /report.
            more_btn = page.locator("#run-more")
            more_btn.click()
            md_link = page.locator('#run-actions a[download$=".md"]')
            with page.expect_download() as pending_md:
                md_link.click()
            md_download = pending_md.value
            expected_md_name = f"Browser-smoke-fixture-for-evidence-constrained-{run_id}.md"
            assert md_download.suggested_filename == expected_md_name, md_download.suggested_filename
            saved_md = md_download.path()
            assert saved_md is not None, "The Markdown download produced no file."
            expected_md_bytes = page.request.get(f"{base_url}/api/runs/{run_id}/report").body()
            assert Path(saved_md).read_bytes() == expected_md_bytes, "Downloaded Markdown bytes do not match /report."
            expect(more_btn).to_have_attribute("aria-expanded", "false")

            # The existing patent citation journey stays intact; the handoff now
            # also opens its one readable saved excerpt.
            chip = page.locator("article.prose .cite").first
            chip.focus()
            chip.press("Enter")
            card = page.locator(".cite-card")
            expect(card).to_be_visible()
            expect(card).to_contain_text("Bilingual literal .* needle patent")
            expect(card).to_contain_text("Credibility high")
            expect(card.locator(".cite-card__open")).to_have_attribute("href", "https://example.test/p1")
            expect(chip).to_have_attribute("aria-expanded", "true")
            page.keyboard.press("Escape")
            expect(card).to_have_count(0)
            expect(chip).to_be_focused()
            # A run's report scrolls in its own pane, not the page. Moving it
            # under the card closes the card and collapses the chip (#532).
            chip.press("Enter")
            expect(card).to_be_visible()
            assert page.locator("#pane-run .pane__body").evaluate("""pane => {
                const before = pane.scrollTop;
                pane.scrollBy({ top: before > 0 ? -40 : 40, behavior: "instant" });
                return pane.scrollTop !== before;
            }"""), "The run's report pane did not scroll."
            expect(card).to_have_count(0)
            expect(chip).to_have_attribute("aria-expanded", "false")
            chip.press("Enter")
            show_in_sources = page.locator(".cite-card__show")
            show_in_sources.focus()
            show_in_sources.press("Enter")
            expect(page.locator('button.tab[data-view="sources"]')).to_have_attribute("data-active", "true")
            expect(page.locator(".sources__search")).to_have_value("P1")
            expect(page.locator(".source__id")).to_have_count(1)
            expect(page.locator(".source__id")).to_have_text("P1")
            patent_excerpt = page.locator(".source__excerpt")
            expect(patent_excerpt).to_have_attribute("open", "")
            expect(patent_excerpt.locator("summary")).to_be_focused()
            expect(patent_excerpt.locator(".source__text")).to_be_visible()
            assert patent_excerpt.locator(".source__text").text_content() == (
                _saved_source_fixture()["patent_sources"][0]["evidence_summary"]
            )
            page.locator('button.tab[data-view="report"]').click()

            # Select A1 by citation identity rather than position. A10 is also
            # saved, so this covers the exact-ID filter and saved-text handoff.
            a1_chip = page.locator('article.prose .cite[data-cite="A1"]').first
            a1_chip.click()
            page.locator(".cite-card__show").click()
            expect(page.locator(".sources__search")).to_have_value("A1")
            expect(page.locator(".source__id")).to_have_count(1)
            expect(page.locator(".source__id")).to_have_text("A1")
            academic_excerpt = page.locator(".source__excerpt")
            expect(academic_excerpt).to_have_attribute("open", "")
            expect(academic_excerpt.locator(".source__text")).to_be_visible()
            assert academic_excerpt.locator(".source__text").text_content() == (
                _saved_source_fixture()["academic_sources"][0]["evidence_summary"]
            )
            page.locator('button.tab[data-view="report"]').click()

            # Both readable M2 rows remain listed, but duplicate identity means
            # the explicit handoff must not choose either excerpt for the reader.
            page.locator('article.prose .cite[data-cite="M2"]').first.click()
            page.locator(".cite-card__show").click()
            expect(page.locator(".sources__search")).to_have_value("M2")
            expect(page.locator(".sources__status")).to_be_visible()
            expect(page.locator(".sources__results")).to_be_visible()
            expect(page.locator(".source__id")).to_have_text(["M2", "M2"])
            expect(page.locator("details.source__excerpt[open]")).to_have_count(0)
            expect(page.locator(".sources__search")).to_be_focused()
            page.locator('button.tab[data-view="report"]').click()

            # Unreadable and missing saved evidence remain filtered views; the
            # handoff must not choose or open an excerpt for the reader.
            for source_id in ("A54", "A99"):
                page.locator(f'article.prose .cite[data-cite="{source_id}"]').first.click()
                page.locator(".cite-card__show").click()
                expect(page.locator(".sources__search")).to_have_value(source_id)
                expect(page.locator(".sources__status")).to_be_visible()
                expect(page.locator(".sources__results")).to_be_visible()
                expect(page.locator("details.source__excerpt[open]")).to_have_count(0)
                expect(page.locator(".sources__search")).to_be_focused()
                if source_id == "A54":
                    expect(page.locator(".source__id")).to_have_count(1)
                    expect(page.locator(".source__id")).to_have_text("A54")
                else:
                    expect(page.locator(".source")).to_have_count(0)
                    expect(page.locator(".sources__results .empty-note")).to_have_text("No match in searchable saved fields.")
                page.locator('button.tab[data-view="report"]').click()

            # A delayed Sources read cannot override a later tab selection.
            page.goto(f"{base_url}/run/{focus_run_id}", wait_until="domcontentloaded")
            focus_chip = page.locator("article.prose .cite").first
            focus_chip.focus()
            focus_chip.press("Enter")
            delayed_show = page.locator(".cite-card__show")
            delayed_show.focus()
            faults["hold_sources"] = True
            delayed_show.press("Enter")
            wait_for_count(page, held_sources, 1, "source requests held")
            report_tab = page.locator('button.tab[data-view="report"]')
            report_tab.click()
            faults["hold_sources"] = False
            held_sources.pop().continue_()
            expect(page.locator('.panel[data-view="sources"] .sources__search')).to_have_value("P1")
            expect(page.locator('button.tab[data-view="sources"]')).to_have_attribute("data-active", "false")
            expect(report_tab).to_have_attribute("data-active", "true")
            expect(report_tab).to_be_focused()

            # Keeping Sources selected is not permission to replace focus the
            # reader put on another control while the same read was pending.
            page.goto(f"{base_url}/run/{focus_run_id}", wait_until="domcontentloaded")
            focus_chip = page.locator("article.prose .cite").first
            focus_chip.focus()
            focus_chip.press("Enter")
            delayed_show = page.locator(".cite-card__show")
            delayed_show.focus()
            faults["hold_sources"] = True
            delayed_show.press("Enter")
            wait_for_count(page, held_sources, 1, "source requests held")
            sources_tab = page.locator('button.tab[data-view="sources"]')
            sources_tab.focus()
            faults["hold_sources"] = False
            held_sources.pop().continue_()
            expect(page.locator(".sources__search")).to_have_value("P1")
            expect(page.locator(".source__excerpt")).to_have_attribute("open", "")
            expect(sources_tab).to_be_focused()
            # The next block reloads this run and needs the report; a reload
            # keeps the tab the run was left on (#766).
            page.locator('button.tab[data-view="report"]').click()

            # A failed Sources read has no search field, so the visible panel
            # itself receives the handoff instead of leaving focus on <body>.
            page.goto(f"{base_url}/run/{focus_run_id}", wait_until="domcontentloaded")
            focus_chip = page.locator("article.prose .cite").first
            focus_chip.focus()
            focus_chip.press("Enter")
            failed_show = page.locator(".cite-card__show")
            failed_show.focus()
            faults["fail_sources"] = True
            failed_show.press("Enter")
            sources_panel = page.locator('.panel[data-view="sources"]')
            expect(sources_panel.locator(".sources__error")).to_be_visible()
            expect(sources_panel).to_be_focused()

            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")

            # A direct route is a separate seam from client-side navigation.
            # Reloading proves the server returns the SPA at /run/{id}, the
            # stored code re-authorizes, and the report reaches the DOM again.
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#run-terminal")).to_have_text("· worker completed")
            page.locator('button.tab[data-view="report"]').click()
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
            # status.json stage start times -> API durations -> folded header summary.
            expect(page.locator("#run-timing")).to_have_text(
                "Sources 0:01 · Evidence 0:02 · Report 0:01 · Review 0:01 · Scoring 0:01")

            # A new arithmetic receipt is distinct from the legacy unknown
            # above. Verify the same disk bytes over HTTP and actual Chromium;
            # neither a computed field alone nor an old 3.5 score proves this.
            # Someone else's run, opened by its link while signed in: the server
            # says this caller may not change it, so the page says the report
            # was shared and offers nothing that would only be refused. No
            # mutation is attempted here; tests/test_viewer_can_modify.py holds
            # the server to the same answer.
            page.goto(f"{base_url}/run/{foreign_run_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            assert page.request.get(f"{base_url}/api/runs/{foreign_run_id}",
                                    headers={"X-Access-Code": ACCESS_CODE}).json()["viewer_can_modify"] is False
            shared = page.locator("#run-shared")
            expect(shared).to_be_visible()
            expect(shared).to_contain_text("shared with you")
            foreign_controls = page.locator("#run-actions :is(a, button)")
            expect(foreign_controls).to_have_text(["PDF", "Word", "Copy link", "More", "Markdown", "Assess this topic yourself"])
            expect(page.locator("#run-actions").get_by_role("button", name="Delete")).to_have_count(0)
            shared.locator("#run-shared-new").click()
            expect(page.locator("#pane-compose")).to_be_visible()
            # A run that was asked for a conclusion, opened by its link. The
            # saved request and the saved report -> GET /decision -> the card
            # under the scope line -> the passage in the report tab, in a real
            # browser; and the PDF built from the same answer. The fixture has
            # no scorecard, so the card is shown to stand without the brief.
            page.goto(f"{base_url}/run/{decision_run_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            verdict = page.locator(".verdict-card")
            expect(verdict).to_have_attribute("data-state", "stated")
            expect(verdict).to_have_attribute("data-verdict", "defer")
            expect(verdict.locator(".verdict-card__asked")).to_have_text(
                f"Decision owner: {DECISION_OWNER} · Decision to make: {DECISION_TYPE}")
            expect(verdict.locator(".verdict-card__verdict")).to_have_text("DEFER")
            expect(verdict.locator(".verdict-card__quote")).to_contain_text("the actor-specific conclusion is DEFER")
            expect(page.locator(".brief")).to_have_count(0)
            # Above the tabs and under the scope line, where a reader meets it first.
            assert page.evaluate("""() => {
              const top = (selector) => document.querySelector(selector).getBoundingClientRect().top;
              return top(".decision-applicability") < top(".verdict-card") && top(".verdict-card") < top(".tabs");
            }""")
            verdict.locator(".verdict-card__open").click()
            passage = page.locator("article.prose .prose__found")
            expect(passage).to_have_count(1)
            expect(passage).to_contain_text(DECISION_STATEMENT.split(" [")[0])
            expect(passage).to_be_in_viewport()
            exported = page.request.get(f"{base_url}/api/runs/{decision_run_id}/report.pdf")
            assert exported.ok and b"decision-card:v1" in exported.body()
            # Report language is independent of the interface language. Keep
            # this foreign fixture out of the owner's history and count checks.
            page.goto(f"{base_url}/run/{chinese_run_id}", wait_until="domcontentloaded")
            expect(page.locator("html")).to_have_attribute("lang", "en")
            expect(page.locator("article.prose")).to_have_attribute("lang", "zh-CN")
            page.locator("#ui-lang").select_option("Simplified Chinese")
            expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
            expect(page.locator("article.prose")).to_have_attribute("lang", "zh-CN")
            page.locator("#ui-lang").select_option("English")
            # The caller's own run again: the notice is gone and Delete is back behind More.
            page.goto(f"{base_url}/run/{cap_run_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(page.locator("#run-shared")).to_be_hidden()
            expect(page.locator("#run-actions :is(a, button)")).to_have_text(
                ["PDF", "Word", "Copy link", "More", "Markdown", "Run again", "Compare", "Delete"])
            # Folded even though the cap moved the score: the summary says so in
            # plain words, and the receipt is one click away rather than open.
            caveat = page.locator(".scorecard__market-caveat")
            expect(caveat.locator(".scorecard__market-status")).to_have_text(
                "Capped at 3.5 / 5 (was 5): the market figures in the sources differ by more than 5×")
            receipt = page.locator(".scorecard__cap-receipt")
            expect(receipt).to_be_hidden()
            caveat.locator("summary").click()
            expect(receipt).to_be_visible()
            expect(receipt).to_have_attribute("data-applied", "true")
            expect(receipt).to_contain_text("5 → 3.5 / 5")
            expect(receipt).to_contain_text("points): 1.5")
            expect(page.locator(".scorecard__market-caveat")).to_have_attribute("data-comparability", "not_assessed")
            recorded = page.request.get(f"{base_url}/api/runs/{cap_run_id}/scores").json()
            assert recorded["market_cap_audit"]["pre_cap_score"] == 5
            assert recorded["market_cap_audit"]["deduction"] == 1.5
            assert recorded["market_comparison"]["deduction_status"] == "recorded"

            # Real bytes, real endpoints and the shipped DOM must agree even
            # during storage faults. Formatter-only tests previously missed
            # the stale Done stage painting unknown outcomes entirely green.
            damaged_status_id, damaged_terminal_id, damaged_audit_id = fault_ids
            page.goto(f"{base_url}/run/{damaged_status_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(page.locator("#run-status-record")).to_contain_text("progress record unreadable")
            expect(page.locator("#run-terminal")).to_have_text("· worker completed")
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)

            # The fixture's optional event log is corrupt; terminal completion
            # and report delivery must still be visible in actual Chromium.
            expect(page.locator("#run-step-record")).to_contain_text("Step log incomplete")

            page.goto(f"{base_url}/run/{damaged_terminal_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("unknown")
            expect(page.locator("#run-terminal")).to_have_text("· terminal record unreadable")
            expect(page.locator("#run-elapsed")).to_have_text("—")
            # A lower bound is said as one, in the fold's sentence (2026-11-30).
            expect(page.locator("#run-usage")).to_contain_text("used at least 100 tokens")
            expect(page.locator("#run-usage")).to_contain_text("as some requests returned no usage")
            expect(page.locator('.stage[data-state="done"]')).to_have_count(0)
            expect(page.locator('.stage[data-state="pending"]')).to_have_count(5)
            # Recorded durations stay in the header; unverified rows show none.
            expect(page.locator(".stage .stage__meta")).to_have_count(0)
            expect(page.locator("#run-timing")).to_contain_text("Sources 0:01")
            expect(page.locator("#run-actions button")).to_have_count(0)

            # Nested faults are weaker than completion or the report itself.
            # Before projection isolation a scalar failed_domains caused 500;
            # a string unavailable_domains could instead throw before the
            # report tab loaded. An empty consistency object silently passed.
            page.goto(f"{base_url}/run/{damaged_audit_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(page.locator("#run-terminal")).to_have_text("· worker completed")
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
            for check in ("consistency", "grounding", "authority", "components", "report-audit", "sources"):
                row = page.locator(f'.reliability__row[data-check="{check}"]')
                expect(row).to_have_attribute("data-tone", "muted")
                expect(row).to_contain_text("Stored audit summary is unreadable")
            expect(page.locator('.reliability__row[data-check="review"]')).to_have_attribute("data-tone", "ok")
            page.locator('button.tab[data-view="checks"]').click()
            damaged_audit = page.locator('.panel[data-view="checks"] .check[data-check="report-audit"]')
            damaged_audit.locator("details.check__details > summary").click()
            expect(damaged_audit).to_contain_text("missing or unreadable")
            for view in ("grounding", "consistency"):
                damaged = page.locator(f'.panel[data-view="checks"] .check[data-check="{view}"]')
                # Unreadable in the status too: the one line says so, in the muted tone.
                expect(damaged.locator(".check__verdict")).to_have_attribute("data-tone", "muted")
                damaged.locator("details.check__details > summary").click()
                expect(damaged).to_contain_text("no conclusion can be drawn")
                expect(damaged.locator(".consistency__clear")).to_have_count(0)
            page.locator('button.tab[data-view="report"]').click()
            expect(page.locator("article.prose")).to_be_visible()
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)

            # These nested terminal faults previously crashed price/error-list
            # formatting or counted characters as reused nodes. Completion and
            # the report are stronger facts than a malformed display summary.
            damaged_runtime_id, bad_resume_id, valid_resume_id = runtime_ids
            page.goto(f"{base_url}/run/{damaged_runtime_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(page.locator("#run-terminal")).to_have_text("· worker completed")
            expect(page.locator(".scorecard__value")).to_have_text("—")
            expect(page.locator(".scorecard__band")).to_contain_text("no conclusion can be drawn")
            page.locator('button.tab[data-view="report"]').click()
            expect(page.locator("article.prose")).to_contain_text(REPORT_SENTINEL)
            expect(page.locator("#run-usage")).to_contain_text(
                "The usage of this assessment's steps could not be read (which does not mean none)")
            expect(page.locator("#run-usage")).not_to_contain_text("$")
            for label in ("Usage and cost", "Checkpoint persistence", "Recovery"):
                expect(page.locator("#run-runtime-record")).to_contain_text(label)
            expect(page.locator("#run-recovery")).to_have_text("")

            # A malformed string containing 'retrieval' must not expose Resume.
            # The positive control prevents hiding all recovery from passing.
            # Neither journey clicks Resume: the server owns real eligibility.
            for fixture_id, resume_count in ((bad_resume_id, 0), (valid_resume_id, 1)):
                page.goto(f"{base_url}/run/{fixture_id}", wait_until="domcontentloaded")
                expect(page.locator("#run-pill")).to_have_text("failed")
                expect(page.locator("#run-actions").get_by_role("button", name="Resume from checkpoint", exact=True)).to_have_count(resume_count)
                if not resume_count:
                    expect(page.locator("#run-runtime-record")).to_contain_text("Checkpoint persistence")
                else:
                    expect(page.locator("#run-runtime-record")).to_have_text("")

            # The reason stays on the page beside whether the run counted.
            # What resuming means is said in its own line beside the button.
            # The deployment's model refused the request: resuming would send
            # it to the same model, so Resume is offered and is not the main
            # action. The malformed-checkpoint fixture has no charge marker
            # and nothing to resume from: it gets the reason alone, not a
            # guessed quota line, and no note about resuming.
            outcome = page.locator("#run-outcome")
            resume_note = page.locator("#run-resume-note")
            expect(outcome).to_have_text(
                "The model this deployment is set to rejected the request. Nothing in your request "
                "caused this; the operator can find it by the run ID. This run counted toward "
                "today's quota.")
            expect(resume_note).to_be_visible()
            expect(resume_note).to_contain_text("and reuses what was saved before it; on another model")
            expect(page.locator("#run-actions").get_by_role(
                "button", name="Resume from checkpoint", exact=True)).to_have_class("btn btn--secondary")
            expect(page.locator("#run-actions .btn--primary")).to_have_count(0)
            expect(page.locator("#run-fix")).to_have_count(0)
            # A failure only the operator can look into: the sentence above
            # names the run ID, and the line under it now shows that ID, a
            # button that copies it and the contact the deployment publishes.
            run_help = page.locator("#run-help")
            expect(run_help).to_be_visible()
            expect(page.locator("#run-help-id")).to_have_text(valid_resume_id)
            expect(page.locator("#run-help-copy")).to_have_text("Copy")
            contact = page.locator("#run-help-contact a")
            expect(contact).to_have_text(OPERATOR_CONTACT)
            expect(contact).to_have_attribute("href", re.compile(rf"^mailto:{re.escape(OPERATOR_CONTACT)}\?subject=Run%20{valid_resume_id}$"))
            page.goto(f"{base_url}/run/{bad_resume_id}", wait_until="domcontentloaded")
            expect(outcome).to_have_text("The analysis failed. Retry or contact the operator with the run ID.")
            expect(resume_note).to_be_hidden()
            expect(page.locator("#run-help-id")).to_have_text(bad_resume_id)

            # "Run again" deliberately does not start a new paid operation.
            # For a failed retrieval, its owner needs the saved decision
            # request, rather than a blank orientation brief that accidentally
            # changes the assessment question.  These fixtures are all
            # owner-owned, so this is not a shared-link disclosure path.
            complete_failed, partial_failed, empty_failed, legacy_failed = failed_decision_ids
            full_context = {
                "asset_description": "Fixture tandem cell results",
                "target_application": "Fixture modules",
                "decision_owner": DECISION_OWNER,
                "decision_type": DECISION_TYPE,
            }

            page.goto(f"{base_url}/run/{complete_failed}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("failed")
            # A failed final relevance filter says what it retained, why the
            # rest were removed, where it stopped, and whether the launch
            # counted. The counts come from the saved audit, read by the API.
            expect(page.locator("#run-outcome")).to_have_text(
                "Academic sources fell short after final filtering (2 retained, minimum 3). "
                "Of the 2 papers it removed, 1 made no mention of the setting named in the topic. "
                "The assessment stopped before a report was written. This run counted toward "
                "today's quota.")
            # Too few sources is not a wrong topic: retrying it as it was is
            # the main button, and editing it sits beside, not behind More.
            expect(page.locator("#run-retry")).to_have_text("Retry with the same topic")
            expect(page.locator("#run-retry")).to_have_class("btn btn--primary")
            expect(page.locator("#run-again")).to_have_text("Edit the topic")
            expect(page.locator("#run-again")).to_have_class("btn btn--secondary")
            expect(page.locator("#run-actions > #run-retry + #run-again")).to_be_visible()
            # No report: no scope of a conclusion, no note about its sources.
            expect(page.locator(".decision-applicability")).to_have_count(0)
            expect(page.locator(".sources__missing")).to_have_count(0)
            before_again = len(mutation_attempts)

            # The persisted final-filter record is folded, not hidden behind
            # the generic failure. Opening it is read-only and reveals the
            # actual query/audit row that made the shortfall inspectable.
            page.locator('button.tab[data-view="retrieval"]').click()
            retrieval = page.locator('.panel[data-view="retrieval"]')
            # From the papers the queries accepted to the two kept, above the fold.
            expect(retrieval.locator(".retrieval-flow__line").first).to_have_text(
                "The queries passed 4 academic papers; final filtering removed 2; 2 remained (3 needed).")
            expect(retrieval.locator(".retrieval-flow__item")).to_have_text([
                "Fixture final-filter near-match — relevance 2, below 3",
                "Fixture off-setting paper — no mention of the topic's setting (maintenance)",
            ])
            query_audit = retrieval.locator("details")
            query_summary = query_audit.locator("summary")
            expect(query_summary).to_have_text("Query audit")
            expect(query_audit).not_to_have_attribute("open", "")
            query_summary.click()
            expect(query_audit).to_have_attribute("open", "")
            expect(retrieval).to_contain_text("[Relevance-Filter]")
            expect(retrieval).to_contain_text(
                "score=2 (min=3) — removed 'Fixture final-filter near-match'")
            expect(retrieval).to_contain_text("Academic · 32 candidates · 2 accepted")
            expect(retrieval).to_contain_text("Academic · final filtering removed 2")
            assert len(mutation_attempts) == before_again, "Inspecting retrieval diagnostics must not dispatch paid work."

            # Retrying fills in the same topic and decision context and asks
            # for the free topic reading, as the run button does; the run
            # itself waits for that reading's Start.
            page.locator("#run-retry").click()
            expect(page.locator("#pane-compose")).to_be_visible()
            expect(page.locator("#topic")).to_have_value(FIXTURE_TOPIC)
            expect(page.locator("#decision-owner")).to_have_value(full_context["decision_owner"])
            expect(page.locator("#plan-start")).to_be_visible()
            assert plan_requests == [FIXTURE_TOPIC], plan_requests
            assert len(mutation_attempts) == before_again, "Retry must stop at the topic reading; it cannot start a run."

            page.goto(f"{base_url}/run/{complete_failed}", wait_until="domcontentloaded")
            page.locator("#run-again").click()
            expect(page.locator("#pane-compose")).to_be_visible()
            expect(page.locator("#topic")).to_have_value(FIXTURE_TOPIC)
            expect(page.locator("#decision-context")).to_have_attribute("open", "")
            for selector, value in (
                ("#decision-asset", full_context["asset_description"]),
                ("#decision-application", full_context["target_application"]),
                ("#decision-owner", full_context["decision_owner"]),
                ("#decision-type", full_context["decision_type"]),
            ):
                expect(page.locator(selector)).to_have_value(value)
            page.locator("#topic").fill("Edited topic only; retained decision request")
            for selector, value in (
                ("#decision-asset", full_context["asset_description"]),
                ("#decision-application", full_context["target_application"]),
                ("#decision-owner", full_context["decision_owner"]),
                ("#decision-type", full_context["decision_type"]),
            ):
                expect(page.locator(selector)).to_have_value(value)
            # After the topic-only edit, the restored facts outlive an
            # interface-language change; this checks actual Chinese text.
            page.locator("#ui-lang").select_option("Simplified Chinese")
            expect(page.locator("#decision-context-status")).to_have_text(
                "4 个带 * 的字段都已填写：报告可以针对这个决策给出 GO / NO-GO，但仍以证据为限。")
            assert len(mutation_attempts) == before_again, "Run again must only prefill; it cannot dispatch paid work."

            # Known absence is an orientation run and must not inherit fields
            # left in the composer by the preceding complete request.
            page.goto(f"{base_url}/run/{empty_failed}", wait_until="domcontentloaded")
            page.locator("#run-again").click()
            expect(page.locator("#topic")).to_have_value(FIXTURE_TOPIC)
            for selector in ("#decision-asset", "#decision-application", "#decision-owner", "#decision-type"):
                expect(page.locator(selector)).to_have_value("")
            expect(page.locator("#decision-context-status")).to_have_text(
                "尚未填写：报告将是方向性简报，不给出 GO / NO-GO。")
            page.locator("#ui-lang").select_option("English")

            # Partial and legacy records must say which core question remains
            # unknown; collapsing either to the harmless empty-run message
            # would hide the difference between absence and unreadable history.
            for fixture_id, missing in (
                (partial_failed, ("Target application", "Decision to make")),
                (legacy_failed, ("Asset or research output", "Target application", "Decision owner", "Decision to make")),
            ):
                page.goto(f"{base_url}/run/{fixture_id}", wait_until="domcontentloaded")
                page.locator("#run-again").click()
                status = page.locator("#decision-context-status")
                expect(page.locator("#decision-context")).to_have_attribute("open", "")
                for label in missing:
                    expect(status).to_contain_text(label)
                if fixture_id == partial_failed:
                    expect(page.locator("#decision-asset")).to_have_value("Partial fixture asset")
                    expect(page.locator("#decision-owner")).to_have_value(DECISION_OWNER)
            # The completed fixture is nobody's to report.
            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(run_help).to_be_hidden()
            expect(page.locator("#run-lineage")).to_be_hidden()

            # A run that stopped in scoring, after its writer and reviewer had
            # answered: the page shows the report as the review left it, named
            # for what it is before any of it is read, and says "no report"
            # nowhere (production, 2026-11-20: it showed the writer's text and
            # said it came before the review).
            stopped_id, resumed_id = resumed_pair
            page.goto(f"{base_url}/run/{stopped_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("failed")
            draft_tab = page.locator('button.tab[data-view="draft"]')
            expect(draft_tab).to_have_text("Draft (reviewed, not scored)")
            expect(draft_tab).to_have_attribute("aria-selected", "true")
            expect(page.locator('button.tab[data-view="report"]')).to_have_count(0)
            draft_note = page.locator(".draft-note")
            expect(draft_note).to_contain_text("This is a reviewed draft with no score.")
            expect(draft_note).not_to_contain_text("before the review")
            draft_text = page.locator("article.prose--draft")
            expect(draft_text).to_contain_text(DRAFT_SENTINEL)
            expect(draft_text).to_have_attribute("lang", "fr")
            expect(draft_text).to_contain_text(DRAFT_REVIEWED_SENTINEL)
            expect(draft_text).not_to_contain_text("no model wrote it")
            # The reviewer's notes fold as a report's do.
            expect(draft_text.locator("details.reviewer-notes")).to_have_count(1)
            expect(draft_text.locator("details.reviewer-notes > summary")).to_have_attribute("lang", "en")
            page.locator("#ui-lang").select_option("Simplified Chinese")
            expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
            expect(page.locator("article.prose--draft")).to_have_attribute("lang", "fr")
            expect(page.locator("article.prose--draft details.reviewer-notes > summary")).to_have_attribute(
                "lang", "zh-CN")
            page.locator("#ui-lang").select_option("English")
            assert draft_note.bounding_box()["y"] < draft_text.bounding_box()["y"], "The notice is read before the draft"
            expect(page.locator(".reliability-none")).to_contain_text("The report as the review left it is shown below")
            expect(page.locator("#run-body")).not_to_contain_text("produced no report")
            expect(page.locator("#run-help-id")).to_have_text(stopped_id)
            expect(page.locator("#run-lineage")).to_be_hidden()
            # This reader holds someone else's run by its link: they cannot
            # resume it and are not told to, and are not handed the run that
            # continued it either.
            expect(draft_note).not_to_contain_text("Resuming the run")
            expect(page.locator("#run-continued")).to_be_hidden()
            expect(page.locator("#run-continued-open")).to_have_count(0)
            # A draft is read, not exported or compared: no report download is offered for it.
            expect(page.locator(f'#run-actions a[href$="/api/runs/{stopped_id}/report.pdf"]')).to_have_count(0)

            # Its resume, someone else's too: a reader's header, which says
            # when it was assessed and the time both runs took, and nothing
            # about what was reused, the tokens or the stage times.
            page.goto(f"{base_url}/run/{resumed_id}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            expect(page.locator("#run-assessed")).to_have_text(_assessed(stopped_id, resumed_id))
            expect(page.locator("#run-elapsed")).to_have_text("· took 29:19 in all")
            expect(page.locator("#run-lineage")).to_be_hidden()
            expect(page.locator("#run-usage-details")).to_be_hidden()

            # The same shape, the code holder's own: the owner's header, as it
            # was. What was reused and what both runs took, in words under the
            # header, with the earlier run one click away.
            owned_stopped, owned_resumed = owned_pair
            page.goto(f"{base_url}/run/{owned_resumed}", wait_until="domcontentloaded")
            expect(page.locator("#run-pill")).to_have_text("completed")
            lineage = page.locator("#run-lineage")
            expect(lineage).to_have_text(
                "This run continues an earlier run. Reused from it: Sources, Evidence, Report, Review. "
                "Run here: Scoring. In all: 29:19 (3:48 here + 25:31 before) · at least 176.2k tokens "
                "(35.0k here + at least 141.2k before).")
            expect(page.locator("#run-recovery")).to_have_text("")
            expect(page.locator("#run-elapsed")).to_have_text("3:48")
            expect(page.locator("#run-assessed")).to_be_hidden()
            expect(page.locator("#run-usage-label")).to_have_text(
                f"· About 35.0k tokens · no cost shown, as no unit price is on record yet for {UNPRICED_MODEL}")
            page.locator("#run-lineage-earlier").click()
            expect(page).to_have_url(f"{base_url}/run/{owned_stopped}")
            expect(page.locator("#run-pill")).to_have_text("failed")
            expect(page.locator("article.prose--draft")).to_contain_text(DRAFT_SENTINEL)
            # It was resumed later: the run that continued it is the one main
            # button, ahead of another resume (#1526).
            primary = page.locator("#run-actions .btn--primary")
            expect(primary).to_have_count(1)
            expect(primary).to_have_id("run-continued-open")
            expect(page.locator("#run-continued-open")).to_have_count(1)
            expect(page.locator(f'[data-resume-run="{owned_stopped}"]')).to_have_class(re.compile(r"\bbtn--secondary\b"))
            primary.click()
            expect(page).to_have_url(f"{base_url}/run/{owned_resumed}")
            expect(page.locator("#run-continued-open")).to_have_count(0)

            # A BYOK history GET failing transiently is not a failed worker.
            # Keep its capability entry visible, unknown and non-destructive,
            # then prove a successful reload restores the real completed row.
            # These are fake credentials; the unchanged route guard prohibits
            # every submission, cancellation and deletion in this journey.
            page.evaluate("""({runId, topic}) => {
                localStorage.removeItem("access-code");
                sessionStorage.setItem("byok-credentials", JSON.stringify({
                    provider: "deepseek", llmKey: "fixture-not-a-key", serperKey: "fixture-not-a-key"
                }));
                sessionStorage.setItem("byok-runs", JSON.stringify([{run_id: runId, topic}]));
            }""", {"runId": run_id, "topic": FIXTURE_TOPIC})
            faults["history_503"] = True
            page.goto(base_url, wait_until="domcontentloaded")
            expect(page.locator("#byok-badge")).to_be_visible()
            byok_row = page.locator(".runitem-row").filter(has=page.locator(f'[data-run-id="{run_id}"]'))
            # Each row's delete button is named by its run, the topic cut at 60 characters (sidebar.js).
            delete_name = f"Delete: {FIXTURE_TOPIC[:59].rstrip()}…" if len(FIXTURE_TOPIC) > 60 else f"Delete: {FIXTURE_TOPIC}"
            expect(byok_row.locator('.runitem__state[data-state="unknown"]')).to_have_count(1)
            expect(byok_row.locator(".runitem__delete")).to_have_count(0)
            expect(byok_row.locator(".runitem")).to_have_attribute("aria-label", f"{FIXTURE_TOPIC} — Run state unavailable; this does not mean it failed.")
            page.reload(wait_until="domcontentloaded")
            # The page must have booted before its history can be judged. Twice
            # in CI the row never came back and the picture showed a document
            # whose scripts had not run at all; that is a different failure
            # from a row that fails to repaint, and is now said as such.
            expect(page.locator("html")).to_have_attribute("data-boot", "ready", timeout=10_000)
            expect(byok_row.locator('.runitem__state[data-state="completed"]')).to_have_count(1)
            expect(byok_row.get_by_role("button", name=delete_name, exact=True)).to_have_count(1)

            # The same runs, and a run and an address that are not there, as
            # someone with no code who was sent the link opens them.
            reader_audit = _exercise_shared_link_reader(browser, base_url, owned_pair, account_pair)
            pdf_audit = _exercise_pdf_downloads(browser, base_url, run_id, cap_run_id)
            retry_audit = _exercise_report_retry(browser, base_url, retry_run_id)
            retry_audit.update(_exercise_draft_retry(browser, base_url, draft_retry_run_id))
            retry_audit.update(_exercise_score_retry(browser, base_url, retry_run_id))
            retry_audit.update(_exercise_run_read_error_words(browser, base_url, retry_run_id, draft_retry_run_id))
            retry_audit.update(_exercise_decision_retry(browser, base_url, decision_run_id))

            # A page file the server refused is a page that may never boot:
            # the first failure JSON showed two modules answered 429 by the
            # rate limit, and the document that imported them never ran.
            refused_assets = [f for f in http_failures if f[1].startswith("/static/")]
            assert not refused_assets, f"The server refused page files: {refused_assets}"
            assert not external_requests, (
                "The browser attempted non-loopback requests: "
                + ", ".join(external_requests)
            )
            assert not mutation_attempts, (
                "The zero-paid smoke attempted a mutating request: "
                + ", ".join(mutation_attempts)
            )

            # The gate and full-report print visit intentionally exercise three
            # rejected requests: the boot-time probe without a code, the explicit
            # wrong-code attempt, and the print reader's visit without a code.
            # Chromium projects each expected 401 into a generic
            # console error, so classify it against the precise HTTP response
            # instead of either treating the healthy gate as broken or
            # suppressing every browser error indiscriminately. The one-shot
            # history 503 is also matched to its exact route and count; it
            # cannot hide an unrelated failing endpoint or console message.
            expected_auth_failures = [
                ("GET", "/api/access/check", 401),
                ("GET", "/api/access/check", 401),
                ("GET", "/api/access/check", 401),
            ]
            # The two feedback saves the journey fails on purpose (a retry and
            # a reader who moved focus), answered by the page and never sent.
            expected_feedback_failures = [("POST", f"/api/runs/{run_id}/feedback", 500)] * 2
            expected_history_failures = [("GET", f"/api/runs/{run_id}", 503)]
            expected_source_failures = [("GET", f"/api/runs/{focus_run_id}/sources", 503)]
            assert http_failures == (expected_auth_failures + expected_feedback_failures
                                     + expected_source_failures + expected_history_failures), (
                f"Unexpected HTTP failures: {http_failures!r}"
            )
            expected_401_console = (
                "Failed to load resource: the server responded with a status "
                "of 401 (Unauthorized)"
            )
            expected_503_console = (
                "Failed to load resource: the server responded with a status "
                "of 503 (Service Unavailable)"
            )
            expected_500_console = (
                "Failed to load resource: the server responded with a status "
                "of 500 (Internal Server Error)"
            )
            unexpected_console_errors[:] = [
                message for message in console_errors
                if message not in (expected_401_console, expected_503_console, expected_500_console)
            ]
            assert console_errors.count(expected_500_console) == len(expected_feedback_failures)
            assert console_errors.count(expected_401_console) == len(expected_auth_failures)
            assert console_errors.count(expected_503_console) == (
                len(expected_source_failures) + len(expected_history_failures)
            )
            assert not unexpected_console_errors, (
                "Browser console errors: " + "; ".join(unexpected_console_errors)
            )
            assert not page_errors, "Uncaught page errors: " + "; ".join(page_errors)
        except Exception:  # noqa: BLE001 - preserve visual evidence for any browser/assertion failure
            capture_failure(page, {
                "console_errors": console_errors, "page_errors": page_errors, "http_failures": http_failures,
                "external_requests": external_requests, "mutation_attempts": mutation_attempts,
            })
            raise
        finally:
            context.close()
            browser.close()

    return {
        "external_requests": len(external_requests),
        "mutation_attempts": len(mutation_attempts),
        "expected_unauthorized_responses": len(expected_auth_failures),
        "expected_history_unavailable_responses": len(expected_history_failures),
        "expected_source_unavailable_responses": len(expected_source_failures),
        "sample_print_reports": sample_print_reports,
        "run_print_pages": run_print_pages,
        "sample_contents_reports": sample_contents_reports,
        "sample_reading_positions": sample_reading_positions,
        "console_errors": len(unexpected_console_errors),
        "page_errors": len(page_errors),
        **reader_audit,
        **pdf_audit,
        **retry_audit,
    }


# The production run of 2026-11-27 (084855Z): a run on a thinking model that
# finished its review at 25:27 and was stopped before its scorer by the run's
# own time limit. Its topic was Chinese; the search topic is what the worker's
# stage label carries.
TIME_LIMIT_TOPIC = "Phase change thermal energy storage materials for cold chain insulated containers"
_SAVED_BEFORE_SCORING = ("retrieval", "academic", "patent", "market", "writer", "reviewer")


def _write_stopped_before_scoring(output_root: Path, owner: str) -> str:
    """A run the time limit stopped before scoring, with six checkpoints a resume reuses.

    The checkpoints are committed through the production store under today's
    date and this process's pipeline revision, so the API's resume path and
    its expectation of what a resume reuses accept them as a real run's. The
    error is the worker's own record of the refusal, made by the code that
    makes it, with the production numbers: 200.8 s left before the paid-work
    edge, a 300 s window asked for.
    """
    from academic_agent import llm_config, pipeline_worker
    from academic_agent.checkpoint_runtime import analysis_revision, retrieval_identity

    started = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex}"
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True)
    (run_dir / ".owner").write_text(owner, encoding="utf-8")
    spec = RunSpec(topic=TIME_LIMIT_TOPIC)
    spec.save(run_dir)
    revision = analysis_revision()
    today = datetime.now(UTC).date()
    store = CheckpointStore(run_dir)
    store.commit(retrieval_identity(spec, revision=revision, as_of_date=today),
                 '{"topic": "browser smoke time-limit fixture"}', output_format="json")
    for node in _SAVED_BEFORE_SCORING[1:]:
        store.commit(CheckpointIdentity(
            node_id=node, input_sha256=hash_text("time-limit input"), evidence_sha256=hash_text("time-limit evidence"),
            config_sha256=hash_text("time-limit config"), upstream_sha256={}, pipeline_revision=revision,
            as_of_date=today, model=None,
        ), f"# Browser smoke {node} checkpoint\n\nNo provider produced this fixture.\n", output_format="markdown")
    budget = llm_config._CallBudget(
        deadline_monotonic=time.monotonic() + 200.8,
        stage=f"Commercialization Readiness Scorer for {TIME_LIMIT_TOPIC}", request_timeout_seconds=300.0)
    try:
        budget.require_window()
    except llm_config.RunDeadlineExceeded as exc:
        error = pipeline_worker._error_text(exc)
    else:
        raise AssertionError("The run budget let a 300 s attempt start with 200.8 s left.")
    checkpointing = {"state": "partial", "committed_nodes": list(_SAVED_BEFORE_SCORING), "errors": []}
    stage_offsets = (
        ("Source Collection & Validation", 0),
        ("Phase 1 — Evidence Collection (Academic · Patent · Market)", 34),
        ("Agent 4 — Report Writing", 343),
        ("Agent 5 — Quality Review & Citation Check", 990),
        ("Agent 6 — Commercialization Scoring", 1527),
        ("Error", 1538),
    )
    (run_dir / "status.json").write_text(json.dumps({
        "done": True, "stage": "Error", "topic": TIME_LIMIT_TOPIC, "output_language": "English",
        "error": error, "checkpointing": checkpointing,
        "stage_timings": [{"stage": stage, "started_at": (started + timedelta(seconds=offset)).isoformat()}
                          for stage, offset in stage_offsets],
    }, indent=2), encoding="utf-8")
    ended = started + timedelta(seconds=1538)
    commit_terminal_record(run_dir, TerminalRecord(
        state="failed", reason_code="worker_exception", termination_method="worker_exit",
        started_at=started, ended_at=ended, elapsed_seconds=1538, last_stage="Error", timeout_seconds=1800,
        usage={"total_tokens": 0, "cost_usd": None, "cost_complete": False, "agents": []},
        usage_accounting=UsageAccounting(state="lower_bound", snapshot_at=ended, through_stage="Error",
                                         run_complete=False, in_flight_request_may_have_spent=True),
        checkpointing=checkpointing,
    ))
    return run_id


# Every list of stages the page draws in the run view, in order, with the
# path it was drawn under: the first one a resume draws is what is checked.
_RECORD_STAGE_RENDERS = """
window.__stageRenders = [];
new MutationObserver((mutations) => {
  for (const mutation of mutations) {
    for (const node of mutation.addedNodes) {
      if (node.nodeType !== 1 || !node.classList.contains("stages") || !node.closest("#run-body")) continue;
      window.__stageRenders.push({
        path: location.pathname,
        states: [...node.querySelectorAll(".stage")].map((row) => row.dataset.state),
      });
    }
  }
}).observe(document, { childList: true, subtree: true });
"""


def _exercise_resume_before_scoring(browser, base_url: str, parent_id: str, owner: str) -> dict[str, int]:
    """The failed page of a run stopped before scoring, its resume, and the resume's first picture.

    Until 2026-11-27 the page said only that the analysis failed, the toast
    after "Resume from checkpoint" spoke of fresh credentials nobody had
    entered, and the resume showed five stages not started for its first
    ten seconds or so. In Chinese, as the production reader read it.

    The resume POST is answered here and never reaches the server's paid
    endpoint. It is launched by the API's own resume_run, so the child's
    snapshot is the real copy, with the process start replaced by a live
    shape that runs nothing: no worker, no provider.
    """
    from api import runs as api_runs

    launched: list[str] = []
    refused: list[str] = []
    errors: list[str] = []
    context = browser.new_context(locale=SMOKE_LOCALE)
    context.add_init_script(_RECORD_STAGE_RENDERS)

    def no_worker(cmd, **_kwargs):
        assert "academic_agent.pipeline_worker" in cmd, cmd
        return _SmokeLiveProcess()

    def guard(route: Route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.hostname not in {"127.0.0.1", "localhost"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        if request.method == "POST" and parsed.path == f"/api/runs/{parent_id}/resume" and not launched:
            with patch.object(api_runs.subprocess, "Popen", side_effect=no_worker):
                child_id, child_dir = api_runs.resume_run(parent_id, owner=owner)
            launched.append(child_id)
            route.fulfill(status=202, json={
                "run_id": child_id, "state": "running", "topic": RunSpec.load(child_dir).topic,
                "assessment_mode": "topic", "resumed_from": parent_id,
            })
            return
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {parsed.path}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        # Signed in from the workbench, as the main journey does: a run's link
        # opened first is a reader's page, with no gate on it.
        page.goto(base_url, wait_until="domcontentloaded")
        page.locator("#gate-input").fill(ACCESS_CODE)
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()
        page.goto(f"{base_url}/run/{parent_id}", wait_until="domcontentloaded")
        page.locator("#ui-lang").select_option("Simplified Chinese")
        expect(page.locator("#run-pill")).to_have_text("失败")
        # The cause by name, and that it was not the reader's topic or key;
        # nobody needs the run ID sent to them.
        outcome = page.locator("#run-outcome")
        expect(outcome).to_contain_text("本次运行在下一步完成前到了运行时限，这一步被中途停下或没有开始。")
        expect(outcome).to_contain_text("这不是你的课题或 API Key 的问题。")
        expect(outcome).to_contain_text("仍用同一个模型时，从检查点续跑只做剩下的部分；如果换了模型，则只沿用检索结果。")
        expect(outcome).not_to_contain_text("评估失败")
        expect(page.locator("#run-help")).to_be_hidden()
        resume = page.locator(f'[data-resume-run="{parent_id}"]')
        expect(resume).to_have_class(re.compile(r"\bbtn--primary\b"))
        expect(page.locator("#run-resume-note")).to_contain_text("从评分重新开始")

        resume.click()
        expect(page).not_to_have_url(f"{base_url}/run/{parent_id}")
        assert len(launched) == 1, launched
        child_id = launched[0]
        expect(page).to_have_url(f"{base_url}/run/{child_id}")
        toasts = page.locator("#toasts")
        expect(toasts).to_contain_text("如果仍用同一个模型，它从评分重新开始")
        expect(toasts).not_to_contain_text("凭据")
        page.wait_for_function(
            "(path) => window.__stageRenders.some((render) => render.path === path)", arg=f"/run/{child_id}")
        renders = page.evaluate("() => window.__stageRenders")
        first = next(render["states"] for render in renders if render["path"] == f"/run/{child_id}")
        assert first == ["reused"] * 4 + ["pending"], f"The resume's first picture of its stages: {first}"
        expect(page.locator('#run-body .stage[data-state="reused"]')).to_have_count(4)
        assert not refused, "Requests outside the journey: " + "; ".join(refused)
        assert not errors, "Uncaught page errors in the resume journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - keep the picture of whatever the reader was shown
        capture_failure(page, {"refused": refused, "page_errors": errors, "launched": launched})
        raise
    finally:
        context.close()
        with api_runs._registry_lock:
            handles = [api_runs._registry.pop(child, None) for child in launched]
        for handle in handles:
            # The launch opened the child's process.log for a worker that
            # never existed; the temporary root cannot be removed around it.
            if handle is not None and handle.log_file is not None:
                handle.log_file.close()
    return {"time_limit_resumes": len(launched)}


def _refill_request_budget() -> None:
    """Let the next journey start with a full rate-limit bucket.

    Every journey signs in with the same access code, so all of them spend one
    bucket of API_RATE_LIMIT_PER_MINUTE requests. In ten CI runs measured on
    2026-12-14 the reading-position journey found 85 to 117 of the 300 left
    and made 129 requests in some seven seconds. Four of the ten failed, each
    on reads answered 429 (#1012). The limit itself stays the default, so a
    journey that spends more than a full bucket on its own still fails.
    """
    from api import main as api_main  # loaded by _configure_isolated_app()

    with api_main._rate_lock:
        api_main._rate_buckets.clear()


def _exercise_sources_print(browser, base_url: str, run_id: str) -> dict[str, int]:
    """The Sources tab prints each link's address, and none of the search controls (#1452)."""
    refused, errors = [], []
    long_address = "https://example.test/" + "a1b2c3d4e5" * 28
    long_title = "A very long saved title " * 30
    long_excerpt = "\n".join(
        f"Saved line {index:03d}: " + "synthetic evidence text " * 3
        for index in range(100)
    )
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1440, "height": 900})
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")

    def guard(route: Route) -> None:
        request = route.request
        if urlsplit(request.url).hostname not in {"127.0.0.1", "localhost"} or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(request.url)
            route.abort("blockedbyclient")
            return
        if urlsplit(request.url).path == f"/api/runs/{run_id}/sources":
            response = route.fetch()
            reply = response.json()
            rows = [row for group in ("academic_sources", "patent_sources", "market_sources") for row in reply[group]]
            for index, row in enumerate(rows):
                row["title"] = "Synthetic source title " * (1 + index % 7) + f"TitleEnd{index:03d}"
                row["url"] = f"https://example.test/print-{index:03d}"
            rows[0]["url"] = long_address
            rows[0]["title"] = long_title + "TitleEnd000"
            rows[1]["url"] = None
            rows[2]["evidence_summary"] = long_excerpt
            route.fulfill(response=response, json=reply)
            return
        route.continue_()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    languages = 0
    try:
        for language, hint in (("English", "Type a whole ID"), ("Simplified Chinese", "输入完整 ID")):
            page.emulate_media(media="screen")
            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            page.locator("#ui-lang").select_option(language)
            page.locator('button.tab[data-view="sources"]').click()
            panel = page.locator('.panel[data-view="sources"]')
            expect(panel.locator(".sources__search")).to_be_visible()
            # On the screen no address sits under a title.
            assert panel.locator("a.source__link").first.evaluate(
                "node => getComputedStyle(node, '::after').content") in {"none", "normal"}
            assert panel.locator("a.source__link").first.evaluate("node => node.getBoundingClientRect().height") < 300
            status = panel.locator(".sources__status").inner_text()
            listed = panel.locator(".source")
            count = listed.count()
            with_links = panel.locator(".source a.source__link").count()
            assert count == 50, "The pagination check needs a full page of sources."
            assert 0 < with_links < count, "The check needs a source with an address and one without."
            links = panel.locator("a.source__link").evaluate_all(
                "nodes => nodes.map(n => [n.textContent.trim().split(/\\s+/).pop(), n.href])")
            page.emulate_media(media="print")
            for gone in (".sources__controls", ".sources__hint", ".sources__pager", ".source__title-toggle"):
                assert panel.locator(gone).evaluate_all("nodes => nodes.every(n => n.getClientRects().length === 0)"), (
                    language, gone, "is printed")
            assert panel.locator(".sources__status").is_visible()
            printed = panel.locator("a.source__link").evaluate_all(
                "nodes => nodes.map(n => [getComputedStyle(n, '::after').content, "
                "n.getBoundingClientRect().height, n.scrollHeight - n.clientHeight])")
            assert all(after != "none" for after, _height, _hidden in printed), (language, printed)
            assert all(hidden <= 1 for _after, _height, hidden in printed), (language, "A title is cut on paper.", printed)
            document = pdfium.PdfDocument(page.pdf(format="A4", print_background=False))
            try:
                sheets = ["".join(sheet.get_textpage().get_text_range().split()) for sheet in document]
            finally:
                document.close()
            for title_end, address in links:
                address_start = address if address != long_address else address[:40]
                title_pages = [i for i, sheet in enumerate(sheets) if title_end in sheet]
                address_pages = [i for i, sheet in enumerate(sheets) if address_start in sheet]
                assert len(title_pages) == 1 and title_pages == address_pages, (
                    language, title_end, address_start, title_pages, address_pages)

            # One excerpt is opened by the reader; the others stay folded.
            page.emulate_media(media="screen")
            opened = panel.locator("details.source__excerpt").nth(2)
            opened.locator("summary").click()
            saved_text = opened.locator(".source__text").text_content() or ""
            assert saved_text == long_excerpt
            page.emulate_media(media="print")
            shown = panel.locator("details.source__excerpt").evaluate_all("nodes => nodes.map(n => n.open && n.getClientRects().length > 0)")
            assert shown.count(True) == 1 and shown[2], (language, shown)
            pdf = page.pdf(format="A4", print_background=False)
            document = pdfium.PdfDocument(pdf)
            try:
                pages = [" ".join(sheet.get_textpage().get_text_range().split()) for sheet in document]
            finally:
                document.close()
            text = " ".join(pages)
            squeezed = text.replace(" ", "")
            assert long_address.replace(" ", "") in squeezed, (language, "The 300 character address is not printed in full.")
            assert "example.test/a1" in squeezed, (language, "The address of the first fixture source is not printed.")
            assert hint.replace(" ", "") not in squeezed and "Clearsearch" not in squeezed and "清除搜索" not in squeezed, (language, text[:400])
            assert "".join(status.split()) in squeezed, (language, "The line with the number of sources is not printed.")
            assert "".join(saved_text.split()) in squeezed, (language, "The opened excerpt is not printed in full.")
            assert sum("Saved line" in sheet for sheet in pages) > 1, (language, "The excerpt must span pages.")
            assert squeezed.count("Savedexcerpt") + squeezed.count("已保存摘录") == 1, (language, "A folded excerpt left its heading.")
            languages += 1
    finally:
        context.close()
    assert not refused, refused
    assert not errors, errors
    return {"sources_print_languages": languages}


def _exercise_sources_return(browser, base_url: str, run_id: str, other_run_id: str) -> dict[str, int]:
    """Show in Sources returns to the exact citation at its height without new history entries."""
    refused, errors = [], []
    context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": 1440, "height": 900})
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
    context.route("**/*", lambda r: (refused.append(r.request.url), r.abort("blockedbyclient")) if (
        urlsplit(r.request.url).hostname not in {"127.0.0.1", "localhost"} or r.request.method not in {"GET", "HEAD", "OPTIONS"}) else r.continue_())
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    back, search, summary = (page.locator(f'.panel[data-view="sources"] {s}') for s in (".sources__back", ".sources__search", "details.source__excerpt[open] > summary"))
    report_tab, score_tab, sources_tab = (page.locator(f'button.tab[data-view="{v}"]') for v in ("report", "score", "sources"))
    en, zh = "Back to where you were reading ([{id}])", "回到刚才读的地方（[{id}]）"
    def in_view(label: str) -> None:
        expect(back).to_have_text(label)
        assert back.evaluate("n => { const r = n.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth && n.contains(document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2)); }")
    def arrived(label: str, target: Locator) -> None:
        _expect_open_tab(page, "sources")
        expect(target).to_be_focused()
        expect(target).to_have_accessible_description(label)
        in_view(label)
    def place(chip: Locator, scroller: str) -> float:
        return chip.evaluate("(n, s) => { const p = document.querySelector(s); p.scrollTop += n.getBoundingClientRect().top - p.getBoundingClientRect().top - p.clientHeight / 2; return n.getBoundingClientRect().top; }", scroller)
    def show(chip: Locator) -> None:
        # A redraw or a change of tab still scrolls; that would close the card.
        chip.scroll_into_view_if_needed()
        page.evaluate(_READER_PAUSE)
        chip.click()
        page.locator(".cite-card__show").click()
    def set_lang(lang: str, width: int) -> None:
        if width == 390:
            page.locator("#mobile-menu").click()
            page.wait_for_function("() => document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
        page.locator("#ui-lang").select_option(lang)
        if width == 390:
            page.keyboard.press("Escape")
    def no_back() -> None:
        sources_tab.click()
        expect(search).to_be_visible()
        expect(back).to_have_count(0)
    def trip(chip: Locator, scroller: str, tab: str, label: str, target: Locator, *, kb: bool = False) -> None:
        top = place(chip, scroller)
        if kb:
            assert page.locator(scroller).evaluate("el => el.scrollTop") > 500
            history_len = page.evaluate("history.length")
            chip.focus()
            page.keyboard.press("Enter")
            # The card opens on its Close button; "Open source" comes next.
            expect(page.locator(".cite-card__close")).to_be_focused()
            page.keyboard.press("Tab")
            page.keyboard.press("Tab")
            expect(page.locator(".cite-card__show")).to_be_focused()
            page.keyboard.press("Enter")
        else:
            show(chip)
        arrived(label, target)
        if kb:
            assert page.evaluate("history.length") == history_len
            for _ in range(8):
                page.keyboard.press("Shift+Tab")
                if search.evaluate("node => node === document.activeElement"):
                    page.keyboard.press("Shift+Tab")
                    expect(back).to_be_focused()
                    break
            else:
                raise AssertionError("Shift+Tab did not pass Search to reach the back button.")
            page.keyboard.press("Enter")
        else:
            back.click()
        _expect_open_tab(page, tab)
        expect(back).to_have_count(0)
        expect(chip).to_be_focused()
        assert abs(chip.evaluate("el => el.getBoundingClientRect().top") - top) <= 40
        if kb:
            assert page.evaluate("history.length") == history_len
    try:
        for width, height, scroller in ((1440, 900, "#run-body"), (390, 844, "#pane-run")):
            _refill_request_budget()
            page.set_viewport_size({"width": width, "height": height})
            page.goto(base_url, wait_until="domcontentloaded")
            expect(page.locator("#pane-compose")).to_be_visible()
            page.goto(f"{base_url}/run/{run_id}", wait_until="domcontentloaded")
            no_back()
            report_tab.click()
            a3 = page.locator('article.prose .cite[data-cite="A3"]')
            assert a3.count() >= 2
            trip(a3.last, scroller, "report", en.format(id="A3"), summary, kb=True)
            a54 = page.locator('article.prose .cite[data-cite="A54"]').first
            place(a54, scroller)
            show(a54)
            arrived(en.format(id="A54"), search)
            for step in (lambda: search.fill("A"), page.locator(".sources__next").click):
                step()
                expect(back).to_be_visible()
            show(page.locator(".brief .cite").first)
            in_view(en.format(id="P1"))
            score_tab.click()
            expect(back).to_have_count(0)
            why = page.locator('.panel[data-view="score"] details.dim__why').first
            why.locator("summary").click()
            trip(why.locator('.cite[data-cite="A3"]'), scroller, "score", en.format(id="A3"), summary)
            report_tab.click()
            show(a3.last)
            set_lang("Simplified Chinese", width)
            expect(sources_tab).to_have_text("来源")
            no_back()
            report_tab.click()
            trip(a3.last, scroller, "report", zh.format(id="A3"), summary)
            set_lang("English", width)
            expect(sources_tab).to_have_text("Sources")
            show(a3.last)
            expect(back).to_be_visible()
            page.go_back()
            expect(page).to_have_url(f"{base_url}/")
            page.go_forward()
            expect(page).to_have_url(f"{base_url}/run/{run_id}")
            _expect_open_tab(page, "sources")
            page.goto(f"{base_url}/run/{other_run_id}", wait_until="domcontentloaded")
            no_back()
        assert not refused and not errors, f"Unexpected requests/errors: {refused!r} {errors!r}"
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"sources_return_widths": 2}


def _exercise_landing_preview_frame(browser, base_url: str) -> dict[str, int]:
    """The landing's scorecard arrives without moving what is under it (#1327).

    The scores are held back, the frame is measured, then they are let in. The
    Chinese passes change the language while they are held, so the frame has to
    follow it.
    """
    scores_path = "**/api/samples/continuous-glucose-monitoring/scores"
    offset = """() => document.querySelector('#landing-figure-caption').getBoundingClientRect().top
        - document.querySelector('#landing-preview').getBoundingClientRect().top"""
    checked = 0
    held: list[Route] = []
    for width in (320, 390, 441, 768, 1440):
        for language in ("en", "zh"):
            context = browser.new_context(locale=SMOKE_LOCALE, viewport={"width": width, "height": 900})
            try:
                page = context.new_page()
                held.clear()
                # Accounts on and no session: the visitor is shown the landing.
                page.route("**/api/access/check", lambda route: route.fulfill(
                    status=401, json={"detail": "Sign in.", "accounts": {"enabled": True, "signup_open": True}}))
                page.route(scores_path, lambda route: held.append(route))
                page.goto(base_url)
                frame = page.locator("#landing-preview")
                expect(frame.locator(".scorecard")).to_have_count(1)
                if language == "zh":
                    page.locator("#landing-lang").select_option("Simplified Chinese")
                    expect(page.locator("html")).to_have_attribute("lang", re.compile("^zh"))
                deadline = time.monotonic() + 5
                while not held and time.monotonic() < deadline:
                    page.wait_for_timeout(10)
                assert held, "The landing's read of the sample's scores was not intercepted."
                expect(frame).to_have_attribute("data-state", "loading")
                expect(frame.locator(".scorecard")).to_be_hidden()
                assert frame.aria_snapshot().strip() == "", "The waiting frame is read out."
                page.evaluate("document.fonts.ready")
                waiting = page.evaluate(offset)
                held.pop().continue_()
                expect(frame).to_have_attribute("data-state", "shown")
                expect(frame.locator(".scorecard")).to_be_visible()
                moved = abs(page.evaluate(offset) - waiting)
                assert moved <= 2, f"{width} px, {language}: the text under the card moved {moved} px."
                checked += 1
            finally:
                context.close()
    return {"landing_frame_cases": checked}


def main() -> None:
    with TemporaryDirectory(prefix=".browser-smoke-", dir=PROJECT_ROOT) as temp_dir:
        output_root = Path(temp_dir) / "outputs"
        app, access = _configure_isolated_app(output_root)
        from api import runs as api_runs  # configured by the call above
        run_id = _write_completed_run(
            output_root, access.owner_id(ACCESS_CODE), source_handoffs=True,
        )
        print_run_id = _write_completed_run(
            output_root,
            access.owner_id("full-report-print-reader"),
            topic="Perovskite-silicon tandem solar cells",
            report_text=samples.read_sample("perovskite-silicon-tandem"),
        )
        near_deadline_id = _write_near_deadline_review_run(output_root, access.owner_id(ACCESS_CODE))
        retry_run_id = _write_completed_run(
            output_root, access.owner_id("report-retry-reader"), source_handoffs=True,
        )
        save_source_collection(
            json.dumps(_saved_source_fixture(), ensure_ascii=False), retry_run_id, output_root,
        )
        save_scores(json.dumps({
            "overall_score": 65, "trl_score": 8, "mrl_score": 6,
            "patent_strength": 3, "market_accessibility": 3.5, "evidence_confidence": 4,
            "trl_rationale": "Fixture rationale with a saved citation.",
            "trl_source_ids": ["P1"],
        }), retry_run_id, output_root)
        save_source_collection(
            json.dumps(_browser_source_fixture(), ensure_ascii=False), run_id, output_root,
        )
        focus_run_id = _write_completed_run(
            output_root, access.owner_id("focus-reader"), source_handoffs=True,
        )
        save_source_collection(
            json.dumps(_browser_source_fixture(), ensure_ascii=False), focus_run_id, output_root,
        )
        # Keep the legacy cap visible without presenting its mixed-amount flag
        # as a semantic comparison. Only this fixture adds a score tab; other
        # fault journeys retain their original report-first layout. Generated
        # 'verified' metadata must pass through the actual writer, not a fixture
        # pre-populated with the correct disclosure.
        save_scores(json.dumps({
            "overall_score": 65, "trl_score": 6, "mrl_score": 6,
            "patent_strength": 3, "market_accessibility": 3.5, "evidence_confidence": 4,
            "market_uncertainty": "high (2000× spread: 0.01–20 bn USD)",
            "market_comparison": {"comparability_status": "verified"},
        }), run_id, output_root)
        from academic_agent.market_cap_audit import capture_cap

        cap_run_id = _write_completed_run(output_root, access.owner_id(ACCESS_CODE))
        # A finished run that belongs to someone else, to be opened by its link.
        foreign_run_id = _write_completed_run(output_root, access.owner_id("another-visitors-code"))
        # Also someone else's, so the owner's history and counts stay as they were.
        decision_run_id = _write_decision_run(output_root, access.owner_id("another-visitors-code"))
        chinese_run_id = _write_completed_run(
            output_root, access.owner_id("another-visitors-code"),
            output_language="Simplified Chinese",
        )
        resumed_pair = _write_resumed_pair(
            output_root, access.owner_id("another-visitors-code"), output_language="French",
        )
        draft_retry_pair = _write_resumed_pair(
            output_root, access.owner_id("draft-retry-reader"), output_language="English",
        )
        save_source_collection(
            json.dumps(_saved_source_fixture(), ensure_ascii=False), draft_retry_pair[0], output_root,
        )
        # The same shape on a model with no price on record: the code holder's
        # own, and an account's (a run on the account's own keys), each read
        # by its owner and by someone who was sent the link.
        owned_pair = _write_resumed_pair(output_root, access.owner_id(ACCESS_CODE), model=UNPRICED_MODEL)
        account_pair = _write_resumed_pair(output_root, "user:4242", model=UNPRICED_MODEL)
        # Four owner-only retrieval failures cover the saved-request boundary:
        # full input, incomplete input, explicit orientation, and a run made
        # before RunSpec existed.  None has a worker/provider behind it.
        failed_decision_ids = (
            _write_retrieval_failed_run(
                output_root, access.owner_id(ACCESS_CODE), context=DecisionContext(
                    asset_description="Fixture tandem cell results",
                    target_application="Fixture modules",
                    decision_owner=DECISION_OWNER,
                    decision_type=DECISION_TYPE,
                ),
            ),
            _write_retrieval_failed_run(
                output_root, access.owner_id(ACCESS_CODE), context=DecisionContext(
                    asset_description="Partial fixture asset",
                    decision_owner=DECISION_OWNER,
                ),
            ),
            _write_retrieval_failed_run(
                output_root, access.owner_id(ACCESS_CODE), context=DecisionContext(),
            ),
            _write_retrieval_failed_run(
                output_root, access.owner_id(ACCESS_CODE), context=None,
            ),
        )
        # The first retry fixture stopped at source collection's real final
        # relevance-filter stage.  Persist the actual diagnostic shape (and
        # its query audit) through the production writer: a hand-made file
        # would not prove the failed-run browser path reads the same artifact.
        save_retrieval_diagnostics({
            "version": 1,
            "stage": "academic_relevance_filter",
            "input_topic": FIXTURE_TOPIC,
            "search_topic": FIXTURE_TOPIC,
            "aliases": [],
            "accepted_sources": 2,
            "required_sources": 3,
            "setting_terms": ["maintenance"],
            "audit": [audit.model_dump(mode="json") for audit in (
                SearchAudit(
                    domain="academic", query=f"[OA-Recent] {FIXTURE_TOPIC}", result_count=32,
                    accepted_source_ids=["A1", "A2"],
                    rejected_reasons=["abstract too thin (0 chars): 'Fixture paper without an abstract'"],
                ),
                SearchAudit(
                    domain="academic", query=f"[OA-Cited] {FIXTURE_TOPIC}", result_count=32,
                    accepted_source_ids=["A3", "A4"],
                ),
                SearchAudit(
                    domain="academic",
                    query="[Relevance-Filter]",
                    result_count=0,
                    rejected_reasons=[
                        "score=2 (min=3) — removed 'Fixture final-filter near-match'",
                        "score=-1 (min=3) — removed 'Fixture off-setting paper'",
                    ],
                ),
            )],
        }, failed_decision_ids[0], output_root)
        # Mark the fixture through the API's marker writer so the outcome's
        # quota statement follows a durable launch fact, not fixture prose.
        api_runs._write_daily_charge(output_root / failed_decision_ids[0], date.today())
        cap_scores = json.loads((output_root / run_id / "commercialization_scores.json").read_text(encoding="utf-8"))
        cap_scores["market_cap_audit"] = capture_cap(5, cap_scores)
        save_scores(json.dumps(cap_scores), cap_run_id, output_root)
        damaged_status_id = _write_completed_run(output_root, access.owner_id(ACCESS_CODE))
        (output_root / damaged_status_id / "status.json").write_bytes(b"\xff")
        (output_root / damaged_status_id / "steps.jsonl").write_bytes(
            b'{"type":"finish","agent_idx":0}\nnull\n{"type":"finish","agent_idx":1}\n')
        damaged_terminal_id = _write_completed_run(output_root, access.owner_id(ACCESS_CODE))
        # These are isolated mutable test fixtures, not production terminal
        # rewrites. Retain stale done=true beside a damaged immutable record.
        (output_root / damaged_terminal_id / "terminal.json").write_bytes(b"{broken")
        status_path = output_root / damaged_terminal_id / "status.json"
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status["usage"] = {"total_tokens": 100, "cost_usd": 0.01, "cost_complete": True, "agents": []}
        status["usage_accounting"] = {"state": "complete"}
        status_path.write_text(json.dumps(status), encoding="utf-8")
        damaged_audit_id = _write_completed_run(output_root, access.owner_id(ACCESS_CODE))
        audit_path = output_root / damaged_audit_id / "status.json"
        audit_status = json.loads(audit_path.read_text(encoding="utf-8"))
        audit_status.update({
            "consistency": {},
            "claim_grounding": {"status": "partial", "checked": 1, "ungrounded": 0,
                                "unverifiable": 0, "unavailable_domains": "market"},
            "authority_coverage": {"status": "incomplete", "missing_categories": 1},
            "component_coverage": {"status": "unchecked", "unchecked_components": {}},
            "report_audit": {"status": "completed", "findings": "0"},
            "failed_domains": 1, "quality_review": {"status": "passed"},
        })
        audit_path.write_text(json.dumps(audit_status), encoding="utf-8")
        detail_path = output_root / damaged_audit_id / "report_audit.json"
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
        detail.update(findings=[None], findings_count=1)
        detail_path.write_text(json.dumps(detail), encoding="utf-8")
        for name in ("claim_grounding.json", "consistency.json"):
            (output_root / damaged_audit_id / name).write_text("{}", encoding="utf-8")
        runtime_ids = tuple(_write_completed_run(output_root, access.owner_id(ACCESS_CODE)) for _ in range(3))
        for index, runtime_id in enumerate(runtime_ids):
            # Corrupt only isolated fixture bytes, never a real write-once run.
            terminal_path = output_root / runtime_id / "terminal.json"
            record = json.loads(terminal_path.read_text(encoding="utf-8"))
            if index == 0:
                (output_root / runtime_id / "commercialization_scores.json").write_text("{}", encoding="utf-8")
                record["usage"]["total_tokens"] = 100
                record["usage"]["cost_usd"] = "bad-price"
                record["checkpointing"] = {"state": "degraded", "errors": 1}
                record["recovery"] = {"state": "reused", "reused_nodes": "academic"}
            else:
                record.update(state="failed", reason_code="worker_failed")
                record["usage_accounting"].update(state="lower_bound", run_complete=False)
                record["checkpointing"] = {
                    "state": "partial",
                    "committed_nodes": "not_retrieval" if index == 1 else ["retrieval"],
                }
                if index == 2:
                    # The 2026-10-23 production failure as a code-funded run
                    # that launched: its page must say whose problem it was
                    # and that the run spent one of the day's slots. The
                    # marker is the one the API writes, not a hand-made copy.
                    status_path = output_root / runtime_id / "status.json"
                    status = json.loads(status_path.read_text(encoding="utf-8"))
                    status["error"] = ("BadRequestError: Error code: 400 - InvalidParameter: The value "
                                       "of the enable_thinking parameter is restricted to True.")
                    status_path.write_text(json.dumps(status), encoding="utf-8")
                    # The positive resume control must save an actual current
                    # checkpoint: a committed-node summary alone says nothing
                    # about whether any saved step can be reused (#945).
                    from academic_agent.checkpoint_runtime import analysis_revision, retrieval_identity

                    spec = RunSpec(topic=status["topic"])
                    spec.save(output_root / runtime_id)
                    CheckpointStore(output_root / runtime_id).commit(
                        retrieval_identity(spec, revision=analysis_revision(), as_of_date=datetime.now(UTC).date()),
                        json.dumps({"topic": status["topic"]}), output_format="json",
                    )
                    api_runs._write_daily_charge(output_root / runtime_id, date.today())
            terminal_path.write_text(json.dumps(record), encoding="utf-8")
        with _serve(app) as base_url:
            audit = _exercise_browser(
                base_url, run_id, print_run_id,
                (damaged_status_id, damaged_terminal_id, damaged_audit_id),
                runtime_ids, cap_run_id, foreign_run_id, decision_run_id, chinese_run_id,
                resumed_pair, owned_pair, account_pair, failed_decision_ids, near_deadline_id,
                retry_run_id, draft_retry_pair[0], focus_run_id,
            )
            # Create these only after the other journeys have counted the owner's history.
            history_saved = (
                (_write_completed_run(output_root, access.owner_id(ACCESS_CODE),
                                      topic="History fixture A", report_marker="History report A body"),
                 "History fixture A", "History report A body"),
                (_write_completed_run(output_root, access.owner_id(ACCESS_CODE),
                                      topic="History fixture B", report_marker="History report B body"),
                 "History fixture B", "History report B body"),
            )
            # Written only now: the journeys above count the code holder's runs.
            time_limit_id = _write_stopped_before_scoring(output_root, access.owner_id(ACCESS_CODE))
            contents_run_id = _write_completed_run(
                output_root,
                access.owner_id(ACCESS_CODE),
                topic="Perovskite-silicon tandem contents fixture",
                report_text=samples.read_sample("perovskite-silicon-tandem"),
            )
            other_contents_run_id = _write_completed_run(
                output_root,
                access.owner_id(ACCESS_CODE),
                topic="Other contents fixture",
                report_text="# Other report\n\n## Other section only\n\nThis heading belongs only to the other run.\n",
            )
            # A second run with a full report: the reading-position journey leaves each one part-way down.
            reading_run_id = _write_completed_run(
                output_root,
                access.owner_id(ACCESS_CODE),
                topic="Reading position fixture",
                report_text=samples.read_sample("perovskite-silicon-tandem"),
            )
            # Its Sources tab has a second page: Next after Back.
            save_source_collection(
                json.dumps(_browser_source_fixture(), ensure_ascii=False), reading_run_id, output_root,
            )
            sources_return_run_id = _write_completed_run(
                output_root, access.owner_id(ACCESS_CODE), topic="Sources return fixture",
                report_text="\n\n".join(["# R", "Early [A3] and [A54].", *[f"Filler {i} " + "text " * 18 for i in range(50)], "Later [A3].", *["Tail " * 20] * 6, "## References", "[A3] Title A3. Pub. Published: 2026-09-18. Credibility: high. https://example.test/a3", "[A54] Title A54. Pub. Published: 2026-09-18. Credibility: high. https://example.test/a54", "[P1] Patent. Pub. Published: 2026-09-18. Credibility: high. https://example.test/p1"]))
            save_source_collection(json.dumps(_browser_source_fixture(), ensure_ascii=False), sources_return_run_id, output_root)
            save_scores(json.dumps({"overall_score": 68, "trl_score": 4, "mrl_score": 4, "patent_strength": 4.5, "market_accessibility": 2, "evidence_confidence": 2, "trl_rationale": "Outside.", "trl_source_ids": ["A3"], "patent_source_ids": ["P1"]}), sources_return_run_id, output_root)
            sample_decision_id = _write_sample_decision_run(
                output_root, access.owner_id("another-visitors-code"),
            )
            late_brief_ids = _write_late_brief_runs(output_root, access.owner_id("another-visitors-code"))
            # The same report as the code holder's own run, who has the language control on a phone too.
            language_position_id, _ = _write_late_brief_runs(output_root, access.owner_id(ACCESS_CODE))
            language_run_ids = {
                language: _write_completed_run(
                    output_root, access.owner_id(ACCESS_CODE), output_language=language,
                    report_text=f"# {title}\n\n## {title}\n\n{body} [P1].\n",
                )
                for language, title, body in (
                    ("Arabic", "تقرير التقييم", "هذا تقرير تجريبي محلي ولم ينتجه أي نموذج"),
                    ("Hindi", "मूल्यांकन रिपोर्ट", "यह एक स्थानीय परीक्षण रिपोर्ट है"),
                    ("English", "Assessment report", "A local fixture report"),
                    ("Simplified Chinese", "评估报告", "这是一份本地测试报告"),
                    ("Russian", "Отчёт об оценке", "Это локальный тестовый отчёт"),
                )
            }
            long_word_id = _write_long_word_run(output_root, access.owner_id("another-visitors-code"))
            title_topics = {
                "english_long": ("Solid-state battery commercialization for electric vehicles " * 5)[:-1] + ".",
                "mid": (
                    "Solid-state battery commercialization for electric vehicles "
                    "with sulfide electrolytes and dry-electrode manufacturing"
                ),
                "short": "Solid-state batteries for EVs.",
                "arabic": (
                    "تطوير خلايا شمسية من البيروفسكايت والسيليكون ذات كفاءة عالية واستقرار طويل الأمد "
                    "للتطبيقات التجارية والصناعية في محطات الطاقة الكهربائية واسعة النطاق "
                    "مع خفض تكاليف التصنيع والتشغيل في المناطق الصحراوية الحارة. "
                ) * 2,
                "unbroken": "a" * 300,
            }
            title_run_ids = {
                "english_long": _write_completed_run(
                    output_root, access.owner_id(ACCESS_CODE), topic=title_topics["english_long"],
                    report_text=samples.read_sample("perovskite-silicon-tandem"),
                ),
                "short": _write_completed_run(
                    output_root, access.owner_id(ACCESS_CODE), topic=title_topics["short"],
                ),
                "mid": _write_completed_run(
                    output_root, access.owner_id("another-visitors-code"), topic=title_topics["mid"],
                ),
                "arabic": _write_completed_run(
                    output_root, access.owner_id("another-visitors-code"), topic=title_topics["arabic"],
                ),
                "unbroken": _write_completed_run(
                    output_root, access.owner_id("another-visitors-code"), topic=title_topics["unbroken"],
                ),
            }
            chinese_report_id = _write_completed_run(
                output_root, access.owner_id("another-visitors-code"), output_language="Simplified Chinese",
                topic="特高压直流输电", report_text=samples.read_sample("uhvdc-transmission-zh"),
            )
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)

                def late(journey, *args) -> None:
                    _refill_request_budget()
                    audit.update(journey(browser, base_url, *args))

                try:
                    late(_exercise_landing_preview_frame)
                    late(_exercise_print_instead_of_pdf, language_run_ids)
                    late(_exercise_owner_print_duration, contents_run_id, owned_pair[1])
                    late(_exercise_run_contents, contents_run_id, other_contents_run_id)
                    late(_exercise_run_page_height, sample_decision_id)
                    late(_exercise_late_brief, late_brief_ids)
                    late(_exercise_way_to_report, run_id, late_brief_ids, failed_decision_ids[0])
                    late(_exercise_long_words, long_word_id, (sample_decision_id, chinese_report_id))
                    late(_exercise_run_title_toggle, title_run_ids, title_topics)
                    late(_exercise_result_print, sample_decision_id, retry_run_id)
                    late(_exercise_run_history, history_saved)
                    late(_exercise_run_reading_position, contents_run_id, reading_run_id)
                    late(_exercise_language_position, language_position_id)
                    late(_exercise_sources_return, sources_return_run_id, reading_run_id)
                    late(_exercise_sources_print, sources_return_run_id)
                    late(_exercise_resume_before_scoring, time_limit_id, access.owner_id(ACCESS_CODE))
                finally:
                    browser.close()

    print(
        json.dumps(
            {
                "status": "passed",
                "browser": "chromium",
                "paid_provider_requests": 0,
                **audit,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
