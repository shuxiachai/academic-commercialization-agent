"""Compare two finished runs in real Chromium: the picker, the view and its links.

More -> Compare on a finished run opens a picker of the other finished runs,
and picking one draws /compare/<a>/<b>, with Swap and Back to run A. Its
logic has offline tests (tests/js/compare_contract.mjs and
tests/test_run_comparison.py); this walks it in a browser against the
isolated app the read-only smoke uses (e2e/isolated_app.py), on three
finished fixture runs with scorecards of their own.

The journey signs in with the fixture code and opens run A. The picker must
list B and C and not A, and Cancel and Escape must each close it and give
focus back to More. Picking B draws the comparison: its address, its
heading, both topics, and an overall difference of B minus A. Swap must
change the address and the columns, Back to run A must land on run A, and
the browser's Back and Forward must land on the same views. B is picked, and
Swap and Back to run A pressed, with Enter, in English and in Chinese: focus
must go to the comparison's heading, stay on Swap, and go to the run's title
once the run is read, unless the reader has moved it by then. The same address
opened in a fresh page, as a shared link is, must draw the same comparison;
and at 390 and 320 px, in English and in Chinese, the page may not scroll
sideways, the headings of A, B and B minus A must end where their numbers
end, each on one line, and the words on Swap and Back to run A must stand in
the middle of their buttons. The comparison and its table wrapper may not
scroll sideways either, except in English at 320 px, where the row names are
too long for the wrapper. All of this holds as well against a fourth run that
scores as A does, where every difference is "0".

The browser may only send GET, HEAD and OPTIONS requests to the loopback
server, as in browser_smoke: nothing here can start a run or reach a provider.
"""

from __future__ import annotations

import json
import re
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import pypdfium2 as pdfium
from playwright.sync_api import Page, Route, expect, sync_playwright

from academic_agent.run_output import save_scores
from e2e.browser_language import SMOKE_LOCALE
from e2e.isolated_app import (
    ACCESS_CODE,
    _configure_isolated_app,
    _serve,
    _write_completed_run,
    _write_decision_run,
)
from e2e.smoke_report import capture_failure

# Three topics, so the picker has two runs to offer and one to leave out.
TOPICS = (
    "Compare smoke fixture A: solid-state sodium batteries for grid storage",
    "Compare smoke fixture B: 用于电网储能的固态钠电池",
    "Compare smoke fixture C: perovskite tandem cells for rooftops",
)
# Overall scores whose differences cannot be read the wrong way round:
# B minus A is +12.5, A minus B would be -12.5.
OVERALL = (60.0, 72.5, 48.0)
# A run that scores as A does, written once the picker has been walked. Against
# A every difference is a bare "0", narrower than the heading "B − A", and that
# is when the heading broke in two.
LEVEL_TOPIC = "Compare smoke fixture D: sodium batteries, scored as A"
PHONE = {"width": 390, "height": 844}
SMALL_PHONE = {"width": 320, "height": 568}
WIDE = {"width": 1280, "height": 900}

_NO_SIDEWAYS_SCROLL = """() => {
  const root = document.documentElement;
  const compare = document.querySelector("#compare-body");
  const boxes = [compare, ...compare.querySelectorAll(".table-wrap")];
  return { scroll: root.scrollWidth, client: root.clientWidth,
           body: document.body.scrollWidth,
           wrappers: boxes.length - 1,
           inner: boxes.map(box => ({ id: box.id || box.className,
                                      scroll: box.scrollWidth, client: box.clientWidth })) };
}"""

# Where the text itself is, not its cell or its button: a range around the
# contents is as wide as the words, whatever the padding and the alignment.
_PHONE_ALIGNMENT = """() => {
  const text = node => {
    const range = document.createRange();
    range.selectNodeContents(node);
    const lines = new Set(Array.from(range.getClientRects(), rect => Math.round(rect.top)));
    const box = range.getBoundingClientRect();
    return { left: box.left, right: box.right, lines: lines.size };
  };
  const table = document.querySelector("#compare-body .compare__table");
  const rows = Array.from(table.querySelectorAll("tbody tr:not(.compare__profile-row):not(.compare__profile-note-row)"));
  const headings = Array.from(table.querySelectorAll("thead th"), (th, index) => ({
    name: th.textContent, ...text(th),
    rows: rows.map(row => text(row.children[index])),
  }));
  const buttons = Array.from(document.querySelectorAll("#pane-compare .pane__actions .btn"), button => {
    const box = button.getBoundingClientRect();
    const words = text(button);
    return { name: button.id, before: words.left - box.left, after: box.right - words.right };
  });
  return { headings, buttons };
}"""


def _scores(overall: float) -> str:
    return json.dumps({
        "overall_score": overall, "trl_score": 6, "mrl_score": 5,
        "patent_strength": 3, "market_accessibility": 3.5, "evidence_confidence": 4,
    })


def _context(browser, refused: list[str], *, viewport: dict = WIDE, language: str | None = None):
    """A browser that may only read from the loopback server, already holding the code."""
    context = browser.new_context(locale=SMOKE_LOCALE, viewport=viewport)
    context.add_init_script(f"localStorage.setItem('access-code', {json.dumps(ACCESS_CODE)})")
    if language is not None:
        context.add_init_script(f"localStorage.setItem('ui-language', {json.dumps(language)})")

    def guard(route: Route) -> None:
        request = route.request
        if urlsplit(request.url).hostname not in {"127.0.0.1", "localhost"} \
                or request.method not in {"GET", "HEAD", "OPTIONS"}:
            refused.append(f"{request.method} {request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)
    return context


def _expect_run(page: Page, base_url: str, run_id: str, topic: str) -> None:
    expect(page).to_have_url(f"{base_url}/run/{run_id}")
    expect(page.locator("#pane-run")).to_be_visible()
    expect(page.locator("#pane-compare")).to_be_hidden()
    expect(page.locator("#run-title")).to_have_text(topic)


def _expect_comparison(page: Page, base_url: str, a: tuple[str, str, float], b: tuple[str, str, float],
                       *, chinese: bool = False) -> None:
    """The view of A against B: its address, heading, topics and B minus A."""
    (a_id, a_topic, a_overall), (b_id, b_topic, b_overall) = a, b
    expect(page).to_have_url(f"{base_url}/compare/{a_id}/{b_id}")
    expect(page.locator("#pane-compare")).to_be_visible()
    expect(page.locator("#pane-run")).to_be_hidden()
    expect(page.locator("#compare-title")).to_have_text("对比两次评估" if chinese else "Compare two runs")
    expect(page.locator("#compare-note")).to_contain_text("差值为 B 减 A" if chinese else "the difference is B minus A")
    body = page.locator("#compare-body")
    expect(body.locator('.compare__run[data-side="a"] .compare__topic')).to_have_text(a_topic)
    expect(body.locator('.compare__run[data-side="b"] .compare__topic')).to_have_text(b_topic)
    expect(body.locator('.compare__run[data-side="a"] .compare__topic')).to_have_attribute("href", f"/run/{a_id}")
    expect(body.locator('.compare__run[data-side="b"] .compare__topic')).to_have_attribute("href", f"/run/{b_id}")
    expect(body.locator(".compare__table thead th")).to_have_text(
        ["分数" if chinese else "Score", "A", "B", "B − A"])
    overall = body.locator(".compare__row--overall")
    expect(overall.locator("td")).to_have_text(
        [f"{a_overall:.1f}", f"{b_overall:.1f}", f"{b_overall - a_overall:+g}"])


def _pick_from(page: Page) -> list[str]:
    """Open More -> Compare and return the runs the picker offers.

    Each opening must find Compare folded away behind More: choosing it closes the menu.
    """
    more = page.locator("#run-more")
    expect(more).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#run-compare")).to_be_hidden()
    more.click()
    page.locator("#run-compare").click()
    dialog = page.locator("#compare-dialog")
    expect(dialog).to_be_visible()
    choices = dialog.locator("#compare-choices button.picker__choice")
    expect(choices).not_to_have_count(0)
    return choices.evaluate_all("nodes => nodes.map(node => node.dataset.runId)")


def _expect_run_title_focused(page: Page) -> None:
    """Focus is on the run's title, and one Tab from there reaches a control beside it."""
    expect(page.locator("#run-title")).to_be_focused()
    page.keyboard.press("Tab")
    assert page.evaluate("() => document.activeElement.tabIndex >= 0 && document.activeElement.closest('#run-head') !== null"), (
        "Tab did not go on from the run's title.")


def _compare_by_keyboard(page: Page, base_url: str, a: tuple[str, str, float], b: tuple[str, str, float],
                         *, chinese: bool = False) -> None:
    """From A's open picker, choose B, then Swap: where focus is after each Enter."""
    page.locator(f'#compare-choices button.picker__choice[data-run-id="{b[0]}"]').press("Enter")
    expect(page.locator("#compare-dialog")).to_be_hidden()
    _expect_comparison(page, base_url, a, b, chinese=chinese)
    expect(page.locator("#compare-title")).to_be_focused()
    page.keyboard.press("Tab")
    swap = page.locator("#compare-swap")
    expect(swap).to_be_focused()
    page.keyboard.press("Enter")
    _expect_comparison(page, base_url, b, a, chinese=chinese)
    expect(swap).to_be_focused()


def _exercise_compare(browser, base_url: str, runs: list[tuple[str, str, float]]) -> dict[str, int]:
    refused: list[str] = []
    errors: list[str] = []
    a, b, c = runs
    context = _context(browser, refused)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    shared = None
    try:
        response = page.goto(base_url, wait_until="domcontentloaded")
        assert response is not None and response.ok, "The compare fixture page did not load."
        expect(page.locator("#gate")).to_be_hidden()
        page.locator(f'button.runitem[data-run-id="{a[0]}"]').click()
        _expect_run(page, base_url, a[0], a[1])

        # The other finished runs, never the open one; Cancel and Escape each
        # close the picker and hand focus back to More, whose menu opened it.
        offered = _pick_from(page)
        assert sorted(offered) == sorted([b[0], c[0]]), f"The picker offered {offered}, not B and C."
        page.keyboard.press("n")
        _expect_run(page, base_url, a[0], a[1])
        expect(page.locator("#compare-dialog")).to_be_visible()
        page.locator("#compare-cancel").click()
        expect(page.locator("#compare-dialog")).to_be_hidden()
        expect(page.locator("#run-more")).to_be_focused()
        _pick_from(page)
        page.keyboard.press("Escape")
        expect(page.locator("#compare-dialog")).to_be_hidden()
        expect(page.locator("#run-more")).to_be_focused()
        _expect_run(page, base_url, a[0], a[1])

        _pick_from(page)
        _compare_by_keyboard(page, base_url, a, b)
        page.keyboard.press("Enter")
        _expect_comparison(page, base_url, a, b)
        drawn = page.locator("#compare-body").inner_text()
        page.locator("#compare-back").press("Enter")
        _expect_run(page, base_url, a[0], a[1])
        _expect_run_title_focused(page)

        # Run A, then A|B, B|A, A|B, run A: Back and Forward walk the same views.
        page.go_back()
        _expect_comparison(page, base_url, a, b)
        page.go_back()
        _expect_comparison(page, base_url, b, a)
        page.go_back()
        _expect_comparison(page, base_url, a, b)
        page.go_back()
        _expect_run(page, base_url, a[0], a[1])
        page.go_forward()
        _expect_comparison(page, base_url, a, b)
        page.go_forward()
        _expect_comparison(page, base_url, b, a)

        # Back and Forward close an open picker.
        page.locator(f'button.runitem[data-run-id="{a[0]}"]').click()
        _expect_run(page, base_url, a[0], a[1])
        page.locator(f'button.runitem[data-run-id="{b[0]}"]').click()
        _expect_run(page, base_url, b[0], b[1])
        _pick_from(page)
        page.go_back()
        expect(page.locator("#compare-dialog")).to_be_hidden()
        _expect_run(page, base_url, a[0], a[1])
        _pick_from(page)
        page.go_forward()
        expect(page.locator("#compare-dialog")).to_be_hidden()
        _expect_run(page, base_url, b[0], b[1])

        # The address alone, in a page that never saw the picker.
        shared = context.new_page()
        shared.on("pageerror", lambda error: errors.append(str(error)))
        response = shared.goto(f"{base_url}/compare/{a[0]}/{b[0]}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "The shared comparison address did not load."
        _expect_comparison(shared, base_url, a, b)
        assert shared.locator("#compare-body").inner_text() == drawn, "A shared link drew another comparison."

        assert not refused, "The compare journey attempted an external or mutating request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the compare journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(shared if shared is not None else page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return {"compare_history_steps": 8, "compare_refused_requests": len(refused)}


def _hold_first_request(held: list[Route]):
    """Hold one request while allowing later reads of the same URL through."""
    first = True

    def handle(route: Route) -> None:
        nonlocal first
        if first:
            first = False
            held.append(route)
        else:
            route.continue_()

    return handle


def _exercise_profiles(browser, base_url: str, runs: list[tuple[str, str, float]], unknown_id: str) -> None:
    """Profiles arrive independently, survive printing, and belong to the current pair."""
    a, b, c = runs
    notice = ("These two scores use different weights, so part of the difference comes from the weights "
              "and not from the ratings. Compare the single dimensions instead.")
    for language in ("English", "Simplified Chinese"):
        chinese = language == "Simplified Chinese"
        for viewport in (PHONE, {"width": 1440, "height": 900}):
            refused: list[str] = []
            held: list[Route] = []
            context = _context(browser, refused, viewport=viewport, language=language)
            page = context.new_page()
            responses = []
            page.on("response", lambda response, collected=responses: collected.append(response))
            context.route(f"**/api/runs/{a[0]}/sources", _hold_first_request(held))
            row = page.locator(".compare__profile-row")
            note = page.locator(".compare__profile-note")
            industrial = "工业制造" if chinese else "Industrial"
            biomedical = "生物医药" if chinese else "Biomedical"
            try:
                page.goto(f"{base_url}/compare/{a[0]}/{b[0]}", wait_until="domcontentloaded")
                expect(page.locator(".compare__row--overall")).to_be_visible()
                expect(row.locator("td").nth(0)).to_have_text("正在读取……" if chinese else "Loading…")
                expect(row.locator("td").nth(1)).to_have_text(biomedical)
                expect(note).to_be_hidden()
                assert len(held) == 1, "The first sources read was not held."

                # Swap before the old sources response arrives. A deliberately
                # different old response must never appear in the new pair.
                page.locator("#compare-swap").click()
                expect(row.locator("td").nth(0)).to_have_text(biomedical)
                expect(row.locator("td").nth(1)).to_have_text(industrial)
                expect(note).to_have_text(
                    "两个总分使用的权重不同，差值有一部分来自权重，而不是评级。请对照各项评级。" if chinese else notice)
                expect(note).to_be_visible()
                expect(note).to_have_css("text-align", "left")
                with page.expect_response(f"**/api/runs/{a[0]}/sources") as response:
                    held.pop().fulfill(status=200, json={"weight_profile": "clean_tech"})
                response.value.body()
                page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                expect(row.locator("td").nth(1)).to_have_text(industrial)
                page.emulate_media(media="print")
                expect(row).to_be_visible()
                expect(note).to_be_visible()
                page.emulate_media(media="screen")

                # A shared profile has no weights warning. Missing and unknown
                # records are each shown without asserting a difference.
                page.goto(f"{base_url}/compare/{a[0]}/{c[0]}", wait_until="domcontentloaded")
                expect(row.locator("td").nth(0)).to_have_text(industrial)
                expect(row.locator("td").nth(1)).to_have_text(industrial)
                expect(note).to_be_hidden()
                page.goto(f"{base_url}/compare/{a[0]}/{unknown_id}", wait_until="domcontentloaded")
                expect(row.locator("td").nth(1)).to_have_text(
                    "无法识别的领域（future_profile）" if chinese else "Unrecognized profile (future_profile)")
                expect(note).to_be_hidden()
                context.route(f"**/api/runs/{c[0]}/sources", lambda route: route.fulfill(
                    status=200, headers={"content-type": "application/json"}, body="{}"))
                page.goto(f"{base_url}/compare/{a[0]}/{c[0]}", wait_until="domcontentloaded")
                expect(row.locator("td").nth(1)).to_have_text("未记录" if chinese else "Not recorded")
                expect(note).to_be_hidden()
                context.route(f"**/api/runs/{c[0]}/sources", lambda route: route.abort())
                page.reload(wait_until="domcontentloaded")
                expect(row.locator("td").nth(1)).to_have_text("无法读取" if chinese else "Could not be read")
                expect(note).to_be_hidden()
                _expect_no_sideways_scroll(page, f"with profiles at {viewport['width']} px", inside=True)
                assert not refused, "The profile journey attempted a refused request: " + ", ".join(refused)
            except Exception as exc:  # noqa: BLE001 - include source response diagnostics
                source_responses = [(response.status, response.url) for response in responses
                                    if response.url.endswith("/sources")]
                raise AssertionError(f"Profile journey failed; source responses: {source_responses}") from exc
            finally:
                context.close()


def _exercise_focus_in_chinese(browser, base_url: str, a: tuple[str, str, float], b: tuple[str, str, float]) -> None:
    """The same keys in Chinese, then Back to run A with the run's read held."""
    refused: list[str] = []
    errors: list[str] = []
    held: list[Route] = []
    context = _context(browser, refused, language="Simplified Chinese")
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    back = page.locator("#compare-back")
    try:
        response = page.goto(f"{base_url}/run/{a[0]}", wait_until="domcontentloaded")
        assert response is not None and response.ok, "Run A did not load in Chinese."
        _expect_run(page, base_url, a[0], a[1])
        _pick_from(page)
        _compare_by_keyboard(page, base_url, a, b, chinese=True)
        back.press("Enter")
        _expect_run(page, base_url, b[0], b[1])
        _expect_run_title_focused(page)

        # The title is hidden until the run's first answer. A reader who has
        # moved on by then keeps their place.
        page.go_back()
        _expect_comparison(page, base_url, b, a, chinese=True)
        page.route(f"**/api/runs/{b[0]}/progress?*", lambda route: held.append(route))
        back.press("Enter")
        expect(page).to_have_url(f"{base_url}/run/{b[0]}")
        expect(page.locator("#run-head")).to_be_hidden()
        elsewhere = page.locator("#new-run-btn")
        elsewhere.focus()
        for _ in range(500):
            if held:
                break
            page.wait_for_timeout(10)  # Pump intercepted browser events until the read is held.
        assert len(held) == 1, f"{len(held)} reads of the run were held, not one."
        held[0].fallback()
        _expect_run(page, base_url, b[0], b[1])
        expect(elsewhere).to_be_focused()

        assert not refused, "The Chinese compare journey attempted a refused request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the Chinese compare journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()


def _expect_phone_alignment(page: Page, where: str) -> None:
    """Headings over the end their numbers keep to, on one line; buttons' words centred."""
    drawn = page.evaluate(_PHONE_ALIGNMENT)
    label, *columns = drawn["headings"]
    assert [column["name"] for column in columns] == ["A", "B", "B − A"], (
        f"The comparison's columns are not A, B and B − A {where}: {drawn['headings']}")
    assert label["rows"] and all(abs(label["left"] - row["left"]) <= 1 for row in label["rows"]), (
        f"The first column's heading does not start where its rows start {where}: {label}")
    for column in columns:
        assert column["lines"] == 1, f"The heading {column['name']!r} is on {column['lines']} lines {where}."
        assert column["rows"], f"The column {column['name']!r} has no numbers {where}."
        off = max(abs(column["right"] - number["right"]) for number in column["rows"])
        assert off <= 1, (
            f"The heading {column['name']!r} ends {off:.1f} px from its numbers {where}: {column}")
    assert [button["name"] for button in drawn["buttons"]] == ["compare-swap", "compare-back"], (
        f"The comparison's buttons are not Swap and Back to run A {where}: {drawn['buttons']}")
    for button in drawn["buttons"]:
        assert abs(button["before"] - button["after"]) <= 2, (
            f"The words on #{button['name']} are not centred {where}: {button}")


def _expect_no_sideways_scroll(page: Page, where: str, *, inside: bool) -> None:
    """The page does not scroll sideways, nor, when asked, the comparison and its table wrapper."""
    width = page.evaluate(_NO_SIDEWAYS_SCROLL)
    assert width["scroll"] <= width["client"] and width["body"] <= width["client"], (
        f"The page scrolls sideways {where}: {width}")
    assert width["wrappers"] >= 1, f"The comparison has no table wrapper {where}."
    assert not inside or all(box["scroll"] <= box["client"] for box in width["inner"]), (
        f"The comparison scrolls sideways inside {where}: {width}")


def _exercise_narrow(browser, base_url: str, a: tuple[str, str, float], b: tuple[str, str, float],
                     level: tuple[str, str, float]) -> list[str]:
    """The view at two phone widths, in English and in Chinese: no sideways scroll, and all lined up."""
    checked = []
    for viewport, language in product((PHONE, SMALL_PHONE), ("English", "Simplified Chinese")):
        where = f"at {viewport['width']} px in {language}"
        # In English at 320 px the row names' longest words, the numbers and
        # the padding are wider than the wrapper, which scrolls its table
        # there, as it is made to. Everywhere else the table must fit.
        fits = (viewport, language) != (SMALL_PHONE, "English")
        refused: list[str] = []
        errors: list[str] = []
        context = _context(browser, refused, viewport=viewport, language=language)
        page = context.new_page()
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        try:
            response = page.goto(f"{base_url}/compare/{a[0]}/{b[0]}", wait_until="domcontentloaded")
            assert response is not None and response.ok, "The comparison did not load at phone width."
            _expect_comparison(page, base_url, a, b, chinese=language != "English")
            _expect_no_sideways_scroll(page, where, inside=fits)
            _expect_phone_alignment(page, where)
            response = page.goto(f"{base_url}/compare/{a[0]}/{level[0]}", wait_until="domcontentloaded")
            assert response is not None and response.ok, "The level comparison did not load at phone width."
            expect(page.locator("#compare-body .compare__row--overall .compare__delta")).to_have_text("0")
            _expect_no_sideways_scroll(page, f"{where}, with no differences", inside=fits)
            _expect_phone_alignment(page, f"{where}, with no differences")
            assert not refused, "The narrow compare view attempted a refused request: " + ", ".join(refused)
            assert not errors, "Uncaught page errors in the narrow compare view: " + "; ".join(errors)
        except Exception:  # noqa: BLE001 - preserve the browser's visible failure
            capture_failure(page, {"width": viewport["width"], "language": language,
                                   "refused": refused, "page_errors": errors})
            raise
        finally:
            context.close()
        checked.append(f"{language} at {viewport['width']} px")
    return checked


def _exercise_no_scores(browser, base_url: str, a: tuple[str, str, float], other_id: str) -> list[int]:
    """Beside a run that is gone, or still going, A is shown as ever, and the note has room on a phone."""
    gone_id = "20260101T000000Z-" + "f" * 32
    checked = []
    for viewport in (WIDE, PHONE):
        refused: list[str] = []
        context = _context(browser, refused, viewport=viewport, language="English")
        page = context.new_page()
        # Only the status is made up: no run is started to have one still going.
        page.route(f"**/api/runs/{other_id}", lambda route: route.fulfill(
            status=200, json={"run_id": other_id, "state": "running", "topic": "Still going"}))
        try:
            for run_id, title, notes in (
                    (gone_id, "This assessment can no longer be opened", []),
                    (other_id, "Still going", ["This run is still running, so it has no scores yet."])):
                page.goto(f"{base_url}/compare/{a[0]}/{run_id}", wait_until="domcontentloaded")
                card = page.locator('#compare-body .compare__run[data-side="b"]')
                expect(card.locator(".compare__topic")).to_have_text(title)
                expect(card.locator("a, .pill")).to_have_count(0 if run_id == gone_id else 2)
                expect(card.locator(".empty-note")).to_have_text(notes)
                expect(card).not_to_contain_text(gone_id)
                expect(page.locator('#compare-body .compare__run[data-side="a"] .compare__topic')).to_have_text(a[1])
                expect(page.locator("#compare-body .compare__row--overall td").first).to_have_text(f"{a[2]:.1f}")
                _expect_no_sideways_scroll(page, f"beside {title!r} at {viewport['width']} px", inside=True)
            # The note may use the card's whole width inside the card's own padding.
            room = card.evaluate("""node => {
              const inner = box => { const s = getComputedStyle(box);
                return box.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight); };
              return { card: inner(node), note: inner(node.querySelector(".empty-note")) }; }""")
            assert room["note"] >= room["card"] - 1, f"The note is narrower than its card: {room}"
            assert not refused, refused
        except Exception:  # noqa: BLE001 - preserve the browser's visible failure
            capture_failure(page, {"width": viewport["width"], "refused": refused})
            raise
        finally:
            context.close()
        checked.append(viewport["width"])
    return checked


def _exercise_asset_note(browser, base_url: str, a_id: str, asset_id: str) -> list[int]:
    """The note about a run's asset starts where the table above it starts, at every width."""
    refused: list[str] = []
    errors: list[str] = []
    lefts = {}
    context = _context(browser, refused)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"{base_url}/compare/{a_id}/{asset_id}", wait_until="domcontentloaded")
        table = page.locator("#compare-body .compare__table")
        note = page.locator("#compare-body .compare__asset-note")
        for width in (390, 1024, 1440, 2560):
            page.set_viewport_size({"width": width, "height": 900})
            expect(table).to_be_visible()
            expect(note).to_be_visible()
            lefts[width] = tuple(part.evaluate("node => node.getBoundingClientRect().left") for part in (table, note))
        off = {width: pair for width, pair in lefts.items() if abs(pair[0] - pair[1]) > 2}
        assert not off, f"The asset note does not start where the table starts (width: table, note): {off}"
        assert not refused, "The asset note journey attempted a refused request: " + ", ".join(refused)
        assert not errors, "Uncaught page errors in the asset note journey: " + "; ".join(errors)
    except Exception:  # noqa: BLE001 - preserve the browser's visible failure
        capture_failure(page, {"lefts": lefts, "refused": refused, "page_errors": errors})
        raise
    finally:
        context.close()
    return list(lefts)


def _assert_compare_paper(document) -> None:
    """Verify physical page margins and page numbers, not screen padding."""
    for index, sheet in enumerate(document, start=1):
        width, height = sheet.get_size()
        text = sheet.get_textpage()
        # The page rule reserves 15/14/16 mm; allow a small rendering tolerance.
        assert not text.get_text_bounded(0, height - 40, width, height).strip()
        assert not text.get_text_bounded(0, 43, 35, height - 40).strip()
        assert not text.get_text_bounded(width - 35, 43, width, height - 40).strip()
        footer = " ".join(text.get_text_bounded(0, 0, width, 43).split())
        assert footer == f"{index} / {len(document)}", footer
        assert text.get_text_bounded(35, 43, width - 35, height - 40).strip(), "Blank paper sheet"


def _exercise_long_score_table(browser, base_url: str, a, b) -> None:
    """A deliberately oversized fixture tests real header repetition when a table must split."""
    for language in ("English", "Simplified Chinese"):
        refused: list[str] = []
        context = _context(browser, refused, viewport={"width": 1440, "height": 900}, language=language)
        page = context.new_page()
        try:
            page.goto(f"{base_url}/compare/{a[0]}/{b[0]}", wait_until="domcontentloaded")
            _expect_comparison(page, base_url, a, b, chinese=language != "English")
            headers = page.locator(".compare__table thead th").all_inner_texts()
            # Isolated synthetic rows: exercise a table taller than the paper,
            # without changing the app, saved records, or its real score schema.
            markers = page.evaluate("""() => {
                const body = document.querySelector('.compare__table tbody');
                const original = body.querySelector('tr');
                return Array.from({length: 45}, (_, i) => {
                    const row = original.cloneNode(true);
                    const marker = 'PRINTROW' + String(i + 1).padStart(2, '0');
                    row.firstElementChild.textContent = marker;
                    body.append(row);
                    return marker;
                });
            }""")
            page.emulate_media(media="print")
            document = pdfium.PdfDocument(page.pdf(format="A4", print_background=False))
            try:
                _assert_compare_paper(document)
                texts = [" ".join(sheet.get_textpage().get_text_range().split()) for sheet in document]
                # PDFium can read a wide-set line as single letters: "P R I N T".
                packed = ["".join(sheet.split()) for sheet in texts]
                table_sheets = [sheet for sheet in packed if any(marker in sheet for marker in markers)]
                assert len(table_sheets) >= 2, "The oversized table must actually split"
                heading = "".join("".join(headers).split())
                assert all(heading in sheet for sheet in table_sheets), texts
                assert heading in packed[0], "A long table should use available first-page space"
                assert all(sum(sheet.count(marker) for sheet in packed) == 1 for marker in markers), texts
                assert page.locator("#compare-body .table-wrap").evaluate(
                    "node => getComputedStyle(node).borderLeftWidth === '0px' && "
                    "getComputedStyle(node).borderRightWidth === '0px'"), "No clipped outer side borders on paper"
            finally:
                document.close()
            assert not refused, refused
        finally:
            context.close()


def _exercise_print(browser, base_url: str, a: tuple[str, str, float],
                    b: tuple[str, str, float]) -> int:
    """A4 paper keeps each side identified without changing the screen."""
    printed = 0
    for language in ("English", "Simplified Chinese"):
        for viewport in (PHONE, {"width": 1440, "height": 900}):
            refused: list[str] = []
            context = _context(browser, refused, viewport=viewport, language=language)
            page = context.new_page()
            try:
                page.goto(f"{base_url}/compare/{a[0]}/{b[0]}", wait_until="domcontentloaded")
                _expect_comparison(page, base_url, a, b, chinese=language != "English")
                actions = page.locator("#pane-compare .pane__actions .btn")
                cells = page.locator(".compare__brief-cell")
                assert cells.count() >= 4
                for action in actions.all():
                    expect(action).to_be_visible()
                screen = cells.evaluate_all(
                    "(nodes) => nodes.map(node => getComputedStyle(node, '::before').content)")
                assert all(value in ("none", "normal") for value in screen), screen

                labels = actions.all_inner_texts()
                page.emulate_media(media="print")
                for action in actions.all():
                    expect(action).to_be_hidden()
                sides = cells.evaluate_all(
                    "(nodes) => nodes.map(node => getComputedStyle(node, '::before').content)")
                assert sides == ['"A: "', '"B: "'] * (len(sides) // 2), sides
                geometry = page.evaluate("""() => {
                    const root = document.querySelector('#compare-body');
                    const heading = root.querySelector('.compare__table thead tr').children;
                    return { bounds: root.getBoundingClientRect().toJSON(),
                        columns: [heading[1].getBoundingClientRect().left, heading[2].getBoundingClientRect().left],
                        cells: [...root.querySelectorAll('.compare__brief-cell')].map(n => n.getBoundingClientRect().toJSON()),
                        scroll: root.scrollWidth, client: root.clientWidth };
                }""")
                assert geometry["scroll"] <= geometry["client"] + 1, geometry
                for i, cell in enumerate(geometry["cells"]):
                    assert abs(cell["left"] - geometry["columns"][i % 2]) < 2, geometry
                    assert cell["right"] <= geometry["bounds"]["right"] + 1, geometry
                score_rows = [" ".join(label.split()) for label in
                              page.locator(".compare__table tbody th").all_inner_texts()]
                assert score_rows
                pdf = page.pdf(format="A4", print_background=False)
                document = pdfium.PdfDocument(pdf)
                try:
                    _assert_compare_paper(document)
                    texts = [" ".join(sheet.get_textpage().get_text_range().split()) for sheet in document]
                    text = " ".join(texts)
                    assert len(texts) >= 2, "The fixture must actually paginate."
                    assert any(all(label in sheet for label in score_rows) for sheet in texts), (
                        "A short score table should remain on one sheet", score_rows, texts)
                    for label in labels:
                        assert label not in text, (language, label, texts)
                    for side in ("A", "B"):
                        assert len(re.findall(rf"\b{side}\s*:", text)) >= len(sides) // 2, (side, texts)
                    assert any(re.search(r"\b[AB]\s*:", sheet) for sheet in texts[1:]), texts
                    assert any(all(len(re.findall(rf"\b{side}\s*:", sheet)) >= len(sides) // 2
                                   for side in ("A", "B")) for sheet in texts), (
                        "A short comparison brief should stay together", texts)
                finally:
                    document.close()
                assert not refused, refused
                page.emulate_media(media="screen")
                for action in actions.all():
                    expect(action).to_be_visible()
                assert cells.evaluate_all(
                    "(nodes) => nodes.map(node => getComputedStyle(node, '::before').content)") == screen
                printed += 1
            finally:
                context.close()
    return printed



def _exercise_folded_print(browser, base_url: str, decision_id: str, other_id: str) -> None:
    """A phone's closed conclusion is still complete on paper."""
    refused: list[str] = []
    context = _context(browser, refused, viewport=PHONE, language="English")
    page = context.new_page()
    # The decision read is a synthetic local response, as in the profile
    # checks above. No service or model is asked to produce this conclusion.
    conditions = [
        "Module-scale data must include a repeatable measurement.",
        "Freedom to operate must be checked for the relevant market.",
        "A buyer must confirm the intended application.",
        "FINAL PRINT CONDITION: confirm the validation budget.",
    ]
    page.route(f"**/api/runs/{decision_id}/decision", lambda route: route.fulfill(
        status=200, json={"asked": True, "question": {}, "conclusion": {
            "status": "stated", "verdict": "defer",
            "statement": "The conclusion is DEFER, on these conditions:",
            "follows": [], "items": conditions, "listed": len(conditions),
        }}))
    try:
        page.goto(f"{base_url}/compare/{decision_id}/{other_id}", wait_until="domcontentloaded")
        rest = page.locator(".compare__brief-rest")
        more = page.locator(".compare__brief-more")
        expect(more).to_be_visible()
        expect(rest).to_be_hidden()
        page.emulate_media(media="print")
        expect(rest).to_be_visible()
        expect(more).to_be_hidden()
        document = pdfium.PdfDocument(page.pdf(format="A4", print_background=False))
        try:
            text = " ".join(" ".join(sheet.get_textpage().get_text_range().split()) for sheet in document)
            for condition in conditions:
                assert condition in text, (condition, text)
        finally:
            document.close()
        page.emulate_media(media="screen")
        expect(more).to_be_visible()
        expect(rest).to_be_hidden()
        assert not refused, refused
    finally:
        context.close()


def main() -> None:
    with TemporaryDirectory(prefix="compare-smoke-") as temp_dir:
        output_root = Path(temp_dir) / "outputs"
        app, access = _configure_isolated_app(output_root)
        # This browser journey deliberately opens many comparisons in one
        # minute. The production request limiter is covered separately.
        from api import main as api_main
        api_main._RATE_LIMIT_REQUESTS = 10_000
        owner = access.owner_id(ACCESS_CODE)
        runs = []
        for topic, overall in zip(TOPICS, OVERALL, strict=True):
            run_id = _write_completed_run(output_root, owner, topic=topic)
            save_scores(_scores(overall), run_id, output_root)
            profile = ("industrial", "biomedical", "industrial")[len(runs)]
            (output_root / run_id / "validated_sources.json").write_text(
                json.dumps({"weight_profile": profile}), encoding="utf-8")
            runs.append((run_id, topic, overall))
        with _serve(app) as base_url, sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                audit = _exercise_compare(browser, base_url, runs)
                _exercise_focus_in_chinese(browser, base_url, runs[0], runs[1])
                level_id = _write_completed_run(output_root, owner, topic=LEVEL_TOPIC)
                save_scores(_scores(OVERALL[0]), level_id, output_root)
                (output_root / level_id / "validated_sources.json").write_text(
                    json.dumps({"weight_profile": "future_profile"}), encoding="utf-8")
                _exercise_profiles(browser, base_url, runs, level_id)
                narrow = _exercise_narrow(browser, base_url, runs[0], runs[1], (level_id, LEVEL_TOPIC, OVERALL[0]))
                no_scores = _exercise_no_scores(browser, base_url, runs[0], runs[2][0])
                asset_id = _write_decision_run(output_root, owner)
                save_scores(_scores(OVERALL[1]), asset_id, output_root)
                asset_note = _exercise_asset_note(browser, base_url, runs[0][0], asset_id)
                # Long topic titles exercise wrapping and push the lower rows
                # onto a second sheet even in a wide desktop view.
                print_runs = []
                for side, overall in zip(("A", "B"), OVERALL[:2], strict=True):
                    topic = (f"Long topic for run {side}. " + "Printed comparison evidence. " * 12)[:300]
                    run_id = _write_completed_run(output_root, owner, topic=topic)
                    save_scores(_scores(overall), run_id, output_root)
                    print_runs.append((run_id, topic, overall))
                printed = _exercise_print(browser, base_url, *print_runs)
                _exercise_long_score_table(browser, base_url, *print_runs)
                _exercise_folded_print(browser, base_url, asset_id, print_runs[1][0])
            finally:
                browser.close()
    print(json.dumps({
        "status": "passed", "browser": "chromium", "paid_provider_requests": 0,
        "finished_runs": len(runs) + 2 + len(print_runs), "narrow_views": narrow,
        "no_scores_widths": no_scores, "asset_note_widths": asset_note,
        "printed_comparisons": printed, "oversized_score_table_languages": 2, **audit,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
