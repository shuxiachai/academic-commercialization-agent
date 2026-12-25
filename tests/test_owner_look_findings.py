"""Nine things the maintainer saw using the live site as an owner, 2026-11-30.

Each was small; each was a place where the page contradicted itself, spoke
English in the Chinese interface, or was hard to read:

1. the run's "Usage & cost" fold opened on two ledgers joined by dots,
   "33.5k tokens · 仅 Crew 节点 · 仅辅助 LLM · 调用次数: 0 · 已观测 token: 0 ·
   已观测估算费用: $0 · 不含 Crew／搜索提供商费用；不是完整账单": 33.5k, then 0;
   "Crew nodes only", then "excludes Crew";
2. an earlier attempt folded under its resume read "失败 · 用时 25m 38s";
3. the Sources tab said "High" and "Medium" in the Chinese interface;
4. the decision brief named patent position the strongest dimension at 3 / 5
   where market access and evidence confidence were 3 / 5 too;
5. the checks' headline read "6 项检查中有 1 项提示了依赖本报告前值得先读的内容";
6. the page for a shared link that no longer opens still said "you are
   reading a shared assessment";
7. a signed-in account with its keys saved was offered the samples as
   "no key needed";
8. at 375 px the shared page's market-size tables were 307 and 301 px in a
   293 px box;
9. a chosen decision-context pick was told from the others by its outline.

The behaviour of 1, 6 and 7 is app.js's, run here through
tests/js/owner_look_contract.mjs; 2 runs sidebar.js with the shipped words.
3, 4 and 5 are beside the tests of the same views in
test_web_result_readability.py, test_web_reliability.py and (the comparison's
rows) compare_contract.mjs `tied`. 8 and 9 are style rules, held here; 8 was
measured in Chromium on the production run's own data before and after.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "web" / "static" / "js"
CSS = ROOT / "web" / "static" / "css"
CONTRACT = Path(__file__).with_name("js") / "owner_look_contract.mjs"

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node must run the page's own modules")


def contract(scenario: str, cases) -> list:
    done = subprocess.run([NODE, str(CONTRACT), scenario, json.dumps(cases)], capture_output=True, text=True,
                          encoding="utf-8", timeout=120, cwd=ROOT)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


# The production run of 2026-11-30, as its read returned it to its owner:
# Crew tokens on record without a price, and a helper ledger with no calls.
_CREW = {"total_tokens": 33_512, "cost_usd": None, "cost_complete": False, "accounting_scope": "crew_nodes",
         "unpriced_models": ["qwen3.8-2.4t-a95b"],
         "agents": [{"role": "Scorer", "model": "qwen3.8-2.4t-a95b", "total_tokens": 33_512, "cost_usd": None}]}
_HELPERS_NONE = {"schema_version": 1, "accounting_scope": "auxiliary_llm", "end_to_end_cost_complete": False,
                 "record_state": "recorded", "coverage": "complete", "cost_complete": True, "call_count": 0,
                 "provider_attempt_count": 0, "total_tokens": 0, "observed_tokens": 0, "observed_cost_usd": 0}
_FINISHED = {"state": "completed", "topic": "solid-state batteries", "usage_accounting": {"state": "complete"},
             "funded_by": "own_keys"}


def _sentences(text: str) -> int:
    """Sentences end at "。", or at "." before a space or the end ("3.4" is a number)."""
    return len([part for part in re.split(r"(?<=。)|(?<=\.)(?=\s|$)", text) if part.strip()])


@needs_node
def test_the_usage_fold_says_what_was_used_in_two_sentences_that_agree():
    """Finding 1. The figures are the same; the fold no longer reads as two
    records glued together. It says what the assessment steps used, then
    what the helper calls used and what neither includes, and never the
    pipeline's own word for its steps."""
    body = {**_FINISHED, "usage": _CREW, "auxiliary_usage": _HELPERS_NONE}
    chinese, english = contract("usage", [{"language": "Simplified Chinese", "body": body},
                                          {"language": "English", "body": body}])
    for shown, words in ((chinese, ("Crew", "仅辅助 LLM", "调用次数", "已观测", ": 0", "$0")),
                         (english, ("Crew", "Auxiliary LLM only", "Invocations", "Observed tokens", ": 0", "$0"))):
        assert not shown["folded"], shown
        for word in words:
            assert word not in shown["text"], (word, shown["text"])
        assert _sentences(shown["text"]) <= 2, shown["text"]
    # The tokens are said as the fold's heading says them, once.
    assert "3.4 万 token" in chinese["label"] and chinese["text"].count("3.4 万 token") == 1, chinese
    assert "33.5k tokens" in english["label"] and english["text"].count("33.5k tokens") == 1, english
    assert chinese["text"] == ("本次评估各步骤共用了 3.4 万 token。"
                               "本次没有规划搜索、翻译或读取 PDF 的辅助调用；检索服务的费用不在这里统计，所以这不是完整账单。")
    assert english["text"] == ("This assessment's steps used 33.5k tokens. "
                               "There were no helper calls for search planning, translation or reading a PDF; "
                               "the search services' charges are not counted here, so this is not a full bill.")


@needs_node
def test_the_usage_fold_of_a_run_with_nothing_counted_yet_points_at_no_missing_figures():
    """Just after a run starts (production, 2026-12-14), the steps' sentence is
    left out and the helper sentence says there were no helper calls so far.
    The closing caveat then read "以上都不含…" / "none of this includes…",
    pointing at figures that were not there; it now holds with nothing
    counted."""
    body = {**_FINISHED, "state": "running", "usage": None,
            "auxiliary_usage": {**_HELPERS_NONE, "coverage": "pending"}}
    chinese, english = contract("usage", [{"language": "Simplified Chinese", "body": body},
                                          {"language": "English", "body": body}])
    assert chinese["text"] == "至今尚无规划搜索、翻译或读取 PDF 的辅助调用；检索服务的费用不在这里统计，所以这不是完整账单。"
    assert english["text"] == ("No helper calls for search planning, translation or reading a PDF so far; "
                               "the search services' charges are not counted here, so this is not a full bill.")


@needs_node
def test_the_usage_fold_still_tells_unknown_from_none_and_never_adds_the_two_ledgers():
    """Finding 1, the rules the old text kept that the new one must keep: a
    helper ledger that was not recorded or cannot be read is not zero, a
    priced run says its estimate, and the helper calls' cost is said apart
    from the assessment's, never summed into it."""
    helpers = {**_HELPERS_NONE, "call_count": 2, "provider_attempt_count": 2, "total_tokens": 812,
               "observed_tokens": 812, "observed_cost_usd": 0.0004}
    priced = {**_CREW, "cost_usd": 0.0123, "cost_complete": True, "unpriced_models": []}
    cases = [{"language": language, "body": {**_FINISHED, "usage": usage, "auxiliary_usage": aux}}
             for language in ("Simplified Chinese", "English")
             for usage, aux in ((priced, helpers), (_CREW, {"record_state": "not_recorded"}),
                                (_CREW, {**_HELPERS_NONE, "record_state": "unreadable"}))]
    zh_priced, zh_missing, zh_unreadable, en_priced, en_missing, en_unreadable = contract("usage", cases)
    assert zh_priced["text"] == ("本次评估各步骤共用了 3.4 万 token，估算费用 $0.0123。"
                                 "另有 2 次规划搜索、翻译或读取 PDF 的辅助调用，用了 812 token，估算费用 $0.0004；"
                                 "检索服务的费用不在这里统计，所以这不是完整账单。")
    assert en_priced["text"] == ("This assessment's steps used 33.5k tokens, an estimated $0.0123. "
                                 "Helper calls for search planning, translation or reading a PDF made 2 more requests "
                                 "using 812 tokens, an estimated $0.0004; the search services' charges are not "
                                 "counted here, so this is not a full bill.")
    for shown in (zh_missing, zh_unreadable):
        assert "不代表为零" in shown["text"] and "0 token" not in shown["text"], shown
    assert "没有留下用量记录" in zh_missing["text"] and "无法读取" in zh_unreadable["text"]
    for shown in (en_missing, en_unreadable):
        assert "does not mean none" in shown["text"] and " 0 tokens" not in shown["text"], shown
    # The tooltip carries the same helper sentence beside the per-step lines.
    assert "812 token" in zh_priced["title"] and "Scorer" in zh_priced["title"]


_SIDEBAR = """
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.document = { querySelectorAll: () => [], documentElement: {} };
const i18n = await import(process.argv[2]);
i18n.setLanguage(process.argv[3]);
const fs = await import("node:fs");
const read = (path) => fs.readFileSync(path, "utf8").replace(/^import .*;\\r?\\n/gm, "").replace(/export /g, "");
// sidebar.js imports markTopicLanguage from topic.js and deletion from run.js, which sit beside it.
const source = `${read(process.argv[4].replace(/sidebar\\.js$/, "run.js"))}\\n${read(process.argv[4].replace(/sidebar\\.js$/, "topic.js"))}\\n${read(process.argv[4])}`;
class Element {
  constructor() { Object.assign(this, { children: [], dataset: {}, hidden: false, textContent: "", listeners: {} }); }
  set innerHTML(_v) { this.children = []; } append(...n) { this.children.push(...n); }
  setAttribute(k, v) { (this.attributes ??= {})[k] = String(v); } removeAttribute() {} addEventListener() {}
}
const document = { createElement: () => new Element(), querySelector: () => null };
const mod = new Function("api", "t", "locale", "document", `${source}; return { render };`)({}, i18n.t, i18n.locale, document);
const run = (n, extra) => ({ run_id: `20261120T13124${n}Z-${"a".repeat(32)}`, topic: "sodium-ion storage",
  started_at: "2026-11-20T13:12:47Z", ...extra });
const durations = JSON.parse(process.argv[5]);
// Each attempt resumed the one before it; the last was resumed by the run that finished.
const parents = durations.map((duration, i) => run(i + 1, { state: "failed", duration }));
for (let i = 1; i < parents.length; i++) parents[i].resumed_from = parents[i - 1].run_id;
const child = run(9, { state: "completed", resumed_from: parents.at(-1).run_id });
const list = new Element();
mod.render(list, [child, ...parents.reverse()], { onSelect() {}, onDelete() {} });
const flat = (node) => [node, ...(node.children ?? []).flatMap(flat)];
const folded = flat(list).filter((n) => n.className === "runitem-row runitem-row--earlier");
console.log(JSON.stringify(folded.map((row) => flat(row).find((n) => n.className === "runitem__label").textContent)));
"""


@needs_node
@pytest.mark.parametrize(("language", "expected"), [
    ("Simplified Chinese", ["失败 · 用时 25 分 38 秒", "失败 · 用时 33 秒", "失败 · 用时 1 分 5 秒"]),
    ("English", ["Failed after 25m 38s", "Failed after 33s", "Failed after 1m 05s"]),
])
def test_an_earlier_attempts_time_is_said_in_the_interfaces_language(tmp_path, language, expected):
    """Finding 2. The run list carries the time as the server writes it
    ("25m 38s", api/runs.py _format_duration); the Chinese interface said it
    that way too. The rail now says it in its own language; English is as it
    was, and a time it cannot read is shown as it came."""
    script = tmp_path / "sidebar.mjs"
    script.write_text(textwrap.dedent(_SIDEBAR), encoding="utf-8")
    done = subprocess.run([NODE, str(script), (JS / "i18n.js").as_uri(), language, str(JS / "sidebar.js"),
                           json.dumps(["25m 38s", "33s", "1m 05s"])],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=tmp_path)
    assert done.returncode == 0, done.stderr[-1200:]
    assert sorted(json.loads(done.stdout)) == sorted(expected)


@needs_node
def test_a_link_that_no_longer_opens_does_not_say_the_reader_is_reading_it():
    """Finding 6. The bar over a shared link said "You are reading a shared
    assessment" above "This assessment can no longer be opened". On that page
    it keeps only the way in; opening another run brings the sentence back."""
    chinese, english = contract("gone", ["Simplified Chinese", "English"])
    for shown, reading, gone in (
        (chinese, "你正在阅读一份分享的评估报告。登录后可以发起自己的评估。", "登录后可以发起自己的评估。"),
        (english, "You are reading a shared assessment. Sign in to run your own.", "Sign in to run an assessment of your own."),
    ):
        steps = {step["step"]: step for step in shown["steps"]}
        assert steps["reading"]["note"] == reading and steps["reading"]["bar"]
        assert steps["gone"]["gone"] and steps["gone"]["bar"], "The way in stays"
        assert steps["gone"]["note"] == gone and steps["gone"]["key"] == "viewer_note_gone"
        assert steps["another run"]["note"] == reading and steps["another run"]["key"] == "viewer_note"


@needs_node
def test_the_composers_samples_link_offers_no_key_only_to_an_account_that_needs_one():
    """Finding 7. "Browse sample reports — no key needed" was meant for
    someone without a key, and was shown above the composer of an account
    whose keys were saved. It says "no key needed" where the composer itself
    says keys are needed, and is a plain link to the samples otherwise."""
    states = [
        {"account": True, "keysSaved": True},                      # keys saved with the account
        {"account": True, "keysSaved": False, "tabKeys": True},    # keys held in this tab
        {"account": True, "keysSaved": False, "trialLeft": 1},     # a trial run left
        {"account": True, "keysSaved": False, "admin": True, "funded": True},
        {"account": True, "keysSaved": False},                     # nothing to run on
    ]
    cases = [{"language": language, **state} for language in ("Simplified Chinese", "English") for state in states]
    shown = contract("samples", cases)
    plain = {"Simplified Chinese": "看看示例报告", "English": "Browse sample reports"}
    needed = {"Simplified Chinese": "无需 Key，先看示例报告", "English": "Browse sample reports — no key needed"}
    for case, seen in zip(cases, shown, strict=True):
        nothing = not (case.get("keysSaved") or case.get("tabKeys") or case.get("trialLeft") or case.get("funded"))
        assert seen["keysNeeded"] is nothing, (case, seen)
        assert seen["text"] == (needed if nothing else plain)[case["language"]], (case, seen)
        assert seen["key"] == ("compose_samples_no_key" if nothing else "compose_samples"), (case, seen)
    index = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    link = re.search(r'<p class="compose__samples">(.*?)</p>', index, re.S)[1]
    assert 'id="compose-samples"' in link and 'data-i18n="compose_samples_no_key"' in link
    assert "data-samples-i18n" not in link, "One table writes it, or a language switch writes the other word back"


def _rule(sheet: str, selector: str) -> str:
    found = re.search(rf"^{re.escape(selector)} \{{([^}}]*)\}}", sheet, re.M)
    assert found, selector
    return found[1]


def test_a_market_size_table_fits_a_phone_wide_box():
    """Finding 8. Measured on production at 375 px: the tables were 307 and
    301 px in a 293 px box, the firm column holding "Grandviewresearch" and
    "Mordorintelligence" whole beside a figure that may not wrap, and every
    column, the last too, padded on its right. The last column has no right
    padding now, a firm's name may break where nothing else fits, and below
    480 px the columns sit closer. With these rules the same three tables
    measured 293 px in that box, every name on one line; at 320 px, 238 in
    238, the two longest names on two lines."""
    sheet = (CSS / "result.css").read_text(encoding="utf-8")
    last = _rule(sheet, ".market-estimates__table th:last-child,\n.market-estimates__table td:last-child")
    assert "padding-right: 0;" in last
    assert "overflow-wrap: anywhere;" in _rule(sheet, ".market-estimates__firm")
    narrow = re.search(r"@media \(max-width: 480px\) \{\n(.*?)\n\}", sheet, re.S)
    assert narrow and re.search(r"\.market-estimates__table th,\s*\.market-estimates__table td \{\s*"
                                r"padding-right: var\(--space-2\);", narrow[1]), "closer columns on a phone"
    result = (JS / "result.js").read_text(encoding="utf-8")
    assert 'el("td", "market-estimates__firm", row.firm ?? "—")' in result


def test_a_chosen_decision_pick_is_filled_and_marked():
    """Finding 9. A chosen pick had a 9% (dark: 12%) tint of the accent, its
    outline and accent text: beside three unchosen ones it read as a hover.
    It is filled with the accent now, in the accent's own text colour, with a
    tick before its words; the tick is drawn, not read (aria-pressed says it)."""
    sheet = (CSS / "workbench.css").read_text(encoding="utf-8")
    chosen = _rule(sheet, '.decision-pick[aria-pressed="true"]')
    for said in ("background: var(--accent);", "border-color: var(--accent);", "color: var(--on-accent);",
                 "font-weight: 600;"):
        assert said in chosen, said
    tick = _rule(sheet, '.decision-pick[aria-pressed="true"]::before')
    assert 'content: "✓" / "";' in tick
    hover = _rule(sheet, '.decision-pick[aria-pressed="true"]:hover')
    assert "background: var(--accent-hover);" in hover and "color: var(--on-accent);" in hover
