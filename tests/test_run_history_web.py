"""The run list past its first fifty entries, and its search box.

The rail showed the newest fifty runs and nothing else: an older run could
only be reached by a link kept somewhere. These tests drive the shipped
sidebar module against a fake history. The search is done in the page on
purpose, so the words typed are never part of a request; one scenario checks
exactly that.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_web_chrome import _style_rules

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = Path(__file__).with_name("js") / "sidebar_history_contract.mjs"


@pytest.mark.parametrize("scenario", [
    "first_page", "beyond_one_request", "search", "search_folding_and_status", "capped", "short_history", "shifting",
    "search_shrinking", "search_shrinking_incomplete", "reset", "states",
    # A resumed run and the run it continues, shown as one piece of work (sidebar.js grouped).
    "resumed", "chains",
    # Each delete button names the run it removes; repeated topics add their start time.
    "delete_names", "same_topic", "deleting",
    # Before the history answers: loading, never "No runs yet"; a failed read
    # says so with a way to ask again; the boot's early read is used once,
    # for the identity it was asked with (tests/test_boot_loading.py).
    "loading_until_answered", "first_read_fails", "search_read_fails", "prefetched_first_page",
    # Focus after "show more" lands on the runs it added, not on the page.
    "show_more_focus",
    # A row that had focus keeps it when the list is read again; a run gone hands it on.
    "row_focus",
    # A topic is marked with the language its characters settle (topic.js).
    "topic_language",
    # A run in its last 14 days says when it is deleted (run.js deletion).
    "deletion_marks",
    # A run an access token started says which (#1814).
    "started_by_token",
])
def test_the_rail_reads_and_searches_the_whole_history(scenario):
    node = shutil.which("node")
    assert node, "Node is required for the run-history seam"
    result = subprocess.run([node, str(_SCRIPT), scenario], capture_output=True, text=True,
                            encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout


def test_the_search_box_is_in_the_page_and_both_languages_name_everything():
    markup = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    box = markup.index('id="run-search"')
    assert box < markup.index('id="runlist"'), "The box sits above the list it filters"
    assert 'type="search"' in markup[box - 80:box + 300] and " hidden>" in markup[box:box + 300]
    status = markup.index('id="run-search-status"')
    assert box < status < markup.index('id="runlist"')
    assert 'role="status"' in markup[status:status + 160] and 'aria-live="polite"' in markup[status:status + 160]
    strings = (_ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    for key in ("runs_search", "runs_no_match", "runs_search_one", "runs_search_many",
                "runs_show_more", "runs_search_capped",
                "runs_search_incomplete",
                "run_again", "run_again_title", "copy_link", "msg_link_copied", "msg_link_copy_failed"):
        assert strings.count(f"    {key}: ") == 2, key


def test_the_page_never_puts_search_words_in_a_request():
    api = (_ROOT / "web" / "static" / "js" / "api.js").read_text(encoding="utf-8")
    start = api.index("export const listRuns")
    signature = api[start:api.index(";", start)]
    assert "limit" in signature and "offset" in signature
    assert "q=" not in signature and "query" not in signature and "search" not in signature


_TOPIC_LANGUAGE = Path(__file__).with_name("js") / "topic_language_contract.mjs"


@pytest.mark.parametrize("scenario", ["scripts", "latin", "mixed", "empty", "run_id", "marking"])
def test_a_shown_topic_is_marked_with_the_language_its_characters_settle(scenario):
    node = shutil.which("node")
    assert node, "Node is required for the topic language contract"
    result = subprocess.run([node, str(_TOPIC_LANGUAGE), scenario], capture_output=True, text=True,
                            encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout


# The dot before a run's topic, as each state draws it (workbench.css .runitem__state).
_STATES = ("running", "completed", "failed", "cancelled", "timeout", "unknown")
_DOT = re.compile(r'\.runitem__state(?:\[data-state="(\w+)"\])?(::before|::after)?')
_FORCED = "@media (forced-colors: active)"
# The dots before #915: one disc for every state, told apart by its colour alone.
_COLOUR_ONLY = """
.runitem__state { width: 7px; height: 7px; border-radius: var(--radius-full); background: var(--text-disabled); }
.runitem__state[data-state="running"] { background: var(--accent); animation: pulse-dot 1.8s var(--ease) infinite; }
.runitem__state[data-state="completed"] { background: var(--success); }
.runitem__state[data-state="failed"]    { background: var(--danger); }
.runitem__state[data-state="cancelled"] { background: var(--text-disabled); }
.runitem__state[data-state="timeout"]   { background: var(--warning); }
"""


def _marks(css: str, media: tuple[str, ...] = ("",)) -> dict[str, frozenset[tuple[str, str, str]]]:
    """Each state's (box, property, value) declarations for the dot, with every token blanked.

    `media` names the @media blocks whose rules apply, "" being the top level.
    The stylesheets take their colours only from tokens (test_web_chrome.py),
    so once each `var(--...)` is blanked, two states whose rules differ only
    in colour come out the same. A state's own rules apply after the plain
    dot's, as their specificity orders them.
    """
    plain: list[tuple[str, str]] = []
    own: dict[str, list[tuple[str, str]]] = {}
    for where, selectors, body, _ in _style_rules(css):
        for selector in selectors:
            match = _DOT.fullmatch(selector)
            if match and where in media:
                state, box = match.groups()
                (own.setdefault(state, []) if state else plain).append((box or "", body))
    marks = {}
    for state in _STATES:
        drawn: dict[tuple[str, str], str] = {}
        for box, body in plain + own.get(state, []):
            for declaration in body.split(";"):
                name, _, value = declaration.partition(":")
                if name.strip():
                    drawn[box, name.strip()] = " ".join(re.sub(r"var\(--[\w-]+\)", "var()", value).split())
        marks[state] = frozenset((box, name, value) for (box, name), value in drawn.items())
    return marks


def _assert_each_state_draws_its_own_mark(css: str, media: tuple[str, ...] = ("",)) -> dict:
    """Fail when two states draw the same mark in different colours; return the marks."""
    marks = _marks(css, media)
    alike: dict[frozenset, list[str]] = {}
    for state, mark in marks.items():
        alike.setdefault(mark, []).append(state)
    shared = [states for states in alike.values() if len(states) > 1]
    assert not shared, f"These states draw the same mark, only in other colours: {shared}"
    return marks


def test_run_states_differ_in_shape_not_only_in_colour():
    """#915: the dot before a run's topic said its state by colour alone.

    Completed was a green disc and failed a red one, so a reader who cannot
    tell red from green could not tell a failed run from a completed one, and
    a cancelled run's grey disc was the one for a state nobody could read.
    With its colours taken out, each state must still draw a mark of its own.
    """
    css = (_ROOT / "web" / "static" / "css" / "workbench.css").read_text(encoding="utf-8")
    marks = _assert_each_state_draws_its_own_mark(css)
    assert any(box == "" and name == "animation" and "pulse-dot" in value and "infinite" in value
               for box, name, value in marks["running"]), "The running dot keeps its pulse"
    # In forced colours the dot keeps its own colours (#680) and its ::before
    # and ::after inherit that; no rule may turn the adjustment back on for a
    # state there, or flatten its mark.
    for state, mark in _assert_each_state_draws_its_own_mark(css, ("", _FORCED)).items():
        assert {value for _, name, value in mark if name == "forced-color-adjust"} == {"none"}, state
    # A negative control: the colour-only dots fail the same check.
    with pytest.raises(AssertionError, match=r"'completed', 'failed', 'cancelled', 'timeout'"):
        _assert_each_state_draws_its_own_mark(_COLOUR_ONLY)


# The rows before #1278: one line of the topic, with the mark and the button centred on the row.
_ONE_LINE_ROWS = """
.runitem { display: flex; align-items: center; }
.runitem__label { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.runitem-row { display: flex; align-items: center; }
"""


def _assert_topics_take_two_lines(css: str) -> None:
    """Fail unless a topic wraps to two lines at most, beside a mark and a button that stay at the first."""
    drawn: dict[str, dict[str, str]] = {".runitem": {}, ".runitem-row": {}, ".runitem__label": {}}
    for where, selectors, body, _ in _style_rules(css):
        for selector in drawn:
            if where == "" and selector in selectors:
                drawn[selector].update(
                    (name.strip(), value.strip())
                    for name, _, value in (declaration.partition(":") for declaration in body.split(";")))
    label = drawn[".runitem__label"]
    assert label.get("white-space", "normal") == "normal", "The topic may not leave its first line"
    # Without either of these two the browser ignores the line count and the row grows with the topic.
    assert (label.get("display"), label.get("-webkit-box-orient")) == ("-webkit-box", "vertical"), label
    assert (label.get("-webkit-line-clamp"), label.get("overflow")) == ("2", "hidden"), label
    assert label.get("overflow-wrap") == "anywhere", "A long word is cut instead of going on in the second line"
    assert label.get("text-align") == "start", "A right-to-left topic's second line starts on the wrong side"
    for selector in (".runitem", ".runitem-row"):
        assert drawn[selector].get("align-items") == "flex-start", f"{selector} is centred on both lines"


def test_a_topic_takes_up_to_two_lines_in_the_list():
    """#1278: runs whose topics start alike all read the same in the list.

    A row had one line of about 167 px. A search for "route 1" listed eleven
    rows that all read "battery recycling route …", so what was searched for
    was what the row cut off.
    """
    css = (_ROOT / "web" / "static" / "css" / "workbench.css").read_text(encoding="utf-8")
    _assert_topics_take_two_lines(css)
    # A negative control: the rows of one line fail the same check.
    with pytest.raises(AssertionError, match="may not leave its first line"):
        _assert_topics_take_two_lines(_ONE_LINE_ROWS)
