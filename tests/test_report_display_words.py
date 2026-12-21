"""Codes in a report shown as words: source types, mode codes, the patent site's name.

The PDF review of 2026-11-20 (production 166130d) found the reference list
reading "Type: company_disclosure" and "Type: market_report", patent titles
ending " - Google Patents", and the prose saying "Assessment mode:
decision_support". All three are display rules in report_display.py, so the
page and the PDF show them alike and the saved file keeps every byte.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest

from academic_agent import evidence, report_display
from academic_agent.decision_verdict import find_verdict
from academic_agent.report_applicability import add_applicability_block
from academic_agent.report_display import (
    DATABASE_PUBLISHERS,
    PATENT_SITE_SUFFIX,
    SOURCE_TYPES,
    conclusion_for_display,
    report_for_display,
    text_for_display,
    without_site_name,
)
from academic_agent.run_spec import DecisionContext
from api import samples

_ROOT = Path(__file__).resolve().parents[1]
_RESULT_JS = (_ROOT / "web" / "static" / "js" / "result.js").read_text(encoding="utf-8")


def _entry(source_id: str, title: str, publisher: str, kind: str) -> str:
    return (f"[{source_id}] {title}. {publisher}. Published: 2024-01-02. Accessed: 2026-11-20. "
            f"Type: {kind}. Credibility: medium. Rationale: A reason. https://example.test/{source_id.lower()}")


def _report(*entries: str, legend: str = "*Reference codes: **A** = Academic paper*") -> str:
    return ("# Academic Commercialization Assessment: a topic\n\n## Executive Summary\n\nThe evidence is thin [A1].\n\n"
            "## References\n\n" + legend + "\n\n" + "\n\n".join(entries) + "\n")


# ── Source types ───────────────────────────────────────────────────────────

def test_every_source_type_has_a_phrase_in_both_languages():
    """The table covers evidence.SourceType exactly: a type added there and
    not here would be shown as its code again."""
    codes = set(get_args(evidence.SourceType))
    for language, table in SOURCE_TYPES.items():
        assert set(table) == codes, language
        assert all(phrase and "_" not in phrase for phrase in table.values()), language


@pytest.mark.parametrize(("code", "phrase"), [
    ("academic_paper", "Academic paper"), ("company_disclosure", "Company disclosure"),
    ("market_report", "Market report"), ("reputable_news", "News report"), ("patent", "Patent"),
])
def test_an_english_reference_states_its_type_in_words(code, phrase):
    shown = report_for_display(_report(_entry("M1", "A page", "A publisher", code)))
    assert f"Type: {phrase}. Credibility: medium." in shown
    assert f"Type: {code}." not in shown


def test_a_chinese_reference_states_its_type_in_chinese():
    report = _report(_entry("M1", "某页", "某出版方", "company_disclosure"),
                     legend=report_display._LEGENDS["Simplified Chinese"])
    shown = report_for_display(report)
    assert "类型：公司披露" in shown and "company_disclosure" not in shown


def test_a_type_the_table_does_not_know_is_shown_as_saved():
    shown = report_for_display(_report(_entry("M1", "A page", "A publisher", "trade_press")))
    assert "Type: trade_press." in shown


def test_the_saved_report_keeps_its_codes():
    saved = _report(_entry("M1", "A page", "A publisher", "market_report"))
    before = saved
    report_for_display(saved)
    assert saved == before and "Type: market_report." in saved


# ── The patent site's name ─────────────────────────────────────────────────

def test_the_site_name_rule_is_the_one_result_js_uses():
    """One rule for the Sources tab and the brief (result.js) and for the
    reference list (here): a patent is named alike in both places."""
    js = re.search(r"const PATENT_SITE_SUFFIX = /(.+)/u;", _RESULT_JS)
    assert js is not None
    assert js.group(1) == PATENT_SITE_SUFFIX.pattern


def test_the_database_publishers_are_the_ones_result_js_hides():
    """The reference list (here) and the Sources tab (result.js) leave out the
    same database names when they stand for an academic source's venue (#1090)."""
    js = re.search(r"const DATABASE_PUBLISHERS = \[(.+?)\];", _RESULT_JS)
    assert js is not None
    assert tuple(re.findall(r'"([^"]+)"', js.group(1))) == DATABASE_PUBLISHERS


@pytest.mark.parametrize(("title", "shown"), [
    ("US123B2 - Tandem solar cell - Google Patents", "US123B2 - Tandem solar cell"),
    ("Tandem cell - Google Patents.", "Tandem cell."),
    ("A survey of Google Patents data", "A survey of Google Patents data"),
    (" - Google Patents", " - Google Patents"),
])
def test_without_site_name(title, shown):
    assert without_site_name(title) == shown


def test_a_patent_reference_loses_the_site_name_and_keeps_its_publisher():
    entry = _entry("P1", "US123B2 - Tandem solar cell - Google Patents", "Google Patents", "patent")
    shown = report_for_display(_report(entry))
    assert "[P1] US123B2 - Tandem solar cell. Google Patents. Published: 2024-01-02." in shown
    assert " - Google Patents" not in shown


@pytest.mark.parametrize("slug", [s.slug for s in samples.SAMPLES])
def test_no_sample_shows_the_site_name_or_a_type_code(slug):
    saved = samples.read_sample(slug)
    shown = report_for_display(saved)
    assert " - Google Patents" not in shown
    assert not re.search(r"(?:Type: |类型：)[a-z]", shown), slug
    # Each sample's list was rewritten, not skipped: it had codes to replace.
    assert re.search(r"Type: [a-z]", saved), slug


# ── Mode codes ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("saved", "shown"), [
    # The two lines of the 1,820 saved reports that use one (2026-11-21).
    ("**Assessment mode: decision_support.**", "**Assessment mode: decision support.**"),
    ("this is an orientation-mode assessment, not a decision_support verdict.",
     "this is an orientation-mode assessment, not a decision support verdict."),
    # As the production run of 2026-11-18 wrote it.
    ("The report uses decision_support mode.", "The report uses decision support mode."),
    ("决策支持（decision_support）", "决策支持（decision support）"),
    ("Mode `decision_support`.", "Mode decision support."),
    ("Mode `decision_context_incomplete` or decision_context_incomplete.",
     "Mode decision context incomplete or decision context incomplete."),
    ("Mode `orientation`.", "Mode orientation."),
    # "orientation" is a word; only the code is replaced.
    ("An orientation brief.", "An orientation brief."),
    # Not the code: part of a longer name.
    ("decision_support_mode and my_decision_support and decision_supports",
     "decision_support_mode and my_decision_support and decision_supports"),
])
def test_english_prose_says_the_mode_in_words(saved, shown):
    assert text_for_display(saved) == shown
    assert text_for_display(saved, "English") == shown


@pytest.mark.parametrize(("saved", "shown"), [
    ("本报告为 decision_support 模式。", "本报告为决策支持模式。"),
    ("模式：`decision_support`。", "模式：决策支持。"),
    ("评估模式为 `orientation`，", "评估模式为方向性简报，"),
    ("Mode decision_context_incomplete.", "Mode 决策背景不完整."),
    # A Chinese mode followed by its own code should be shown just once (#948).
    ("本节为决策支持（decision_support）模式。", "本节为决策支持模式。"),
    ("本评估采用决策支持模式（decision_support）。", "本评估采用决策支持模式。"),
    ("决策背景不完整(decision_context_incomplete)", "决策背景不完整"),
    ("决策背景不完整模式 (`decision_context_incomplete`)", "决策背景不完整模式"),
    # A different code or a longer explanation still adds information.
    ("决策支持（decision_context_incomplete）", "决策支持（决策背景不完整）"),
    ("决策支持（decision_support，见附录）", "决策支持（决策支持，见附录）"),
    # The model's own gloss after a Chinese term stays (15 of 15 bare uses).
    ("本报告为定位性（orientation）简报。", "本报告为定位性（orientation）简报。"),
])
def test_chinese_prose_says_the_mode_in_chinese(saved, shown):
    assert text_for_display(saved, "Simplified Chinese") == shown


# ── Lone verdict codes and the contract's glosses ─────────────────────────

def test_a_lone_verdict_code_is_shown_in_the_cards_words():
    """As the live report of 2026-12-08 wrote it (#876)."""
    saved = "触发转为 NO_GO 的证据条件；GO/NO_GO 决策。CONDITIONAL_GO"
    assert text_for_display(saved, "Simplified Chinese") == "触发转为 NO-GO 的证据条件；GO / NO-GO 决策。有条件 GO"
    assert text_for_display("Then NO_GO; else `CONDITIONAL_GO`.") == "Then NO-GO; else Conditional GO."


def test_a_longer_name_keeps_its_verdict_code():
    saved = "NO_GO_RULE and IS_CONDITIONAL_GO and NO-GO"
    assert text_for_display(saved, "Simplified Chinese") == saved


def test_a_chinese_report_drops_the_contracts_english_glosses():
    saved = ("负责人未确立（not established）；带门控的行动计划 (gated action plan)；"
             "门槛为分析师提议（analyst proposal）。")
    assert text_for_display(saved, "Simplified Chinese") == "负责人未确立；带门控的行动计划；门槛为分析师提议。"


@pytest.mark.parametrize("saved", [
    "自由实施（FTO）分析；光伏建筑一体化（BIPV）。",       # an abbreviation a reader may need
    "owner（not established）",                           # not after a Chinese word
    "未确立（not established yet）",                       # not exactly the term
    "结论为 not established yet。",
    "原文：The owner is not established。",
    "原文：“Owner: not established.”",
    "决策责任主体为not established（未建立）。",
    "负责人为 not established (未确立)。",
    "原文：**Owner:** not established [M8]",
    "原文：The owner is **not established**.",
    "结论为 **not established** yet。",
    "预算为 **not established**（未建立）。",
    "状态为 not established_flag；另有 gated action plan 和 analyst proposal。",
])
def test_a_chinese_report_keeps_every_other_gloss(saved):
    assert text_for_display(saved, "Simplified Chinese") == saved


@pytest.mark.parametrize(("saved", "shown"), [
    ("not established", "未确立"),
    ("上述项目均为 not established", "上述项目均为未确立"),
    ("相关细节为 not established（见附录）", "相关细节为未确立（见附录）"),
    ("预算为 not established（尚未披露）[M8]", "预算为未确立（尚未披露）[M8]"),
    ("预算为 not established (M8)。", "预算为未确立 (M8)。"),
    ("负责人: not established [M8]", "负责人: 未确立 [M8]"),
    ("(证据缺口, not established)", "(证据缺口, 未确立)"),
    ("**负责人：** not established [M8]", "**负责人：** 未确立 [M8]"),
    ("**负责人**: not established [M8]", "**负责人**: 未确立 [M8]"),
    ("相关细节为 **not established** [M8]", "相关细节为**未确立** [M8]"),
    ("结论为 *not established* 。", "结论为*未确立*。"),
    ("条件为not established，时限为 not established 。", "条件为未确立，时限为未确立。"),
    ("not established 的依据", "未确立的依据"),
    ("未确立（not established）；证据为 not established [A2]", "未确立；证据为未确立 [A2]"),
])
def test_a_chinese_report_translates_standalone_not_established(saved, shown):
    assert text_for_display(saved, "Simplified Chinese") == shown
    assert text_for_display(saved, "English") == saved


def test_chinese_report_shows_the_mode_and_missing_evidence_together():
    """The report in #948 used the term both in prose and inside a longer parenthesis."""
    saved = "本节为决策支持（decision_support）模式；相关细节为 not established [M8]；（证据缺口，not established）"
    report = _report(_entry("M8", "A title", "A publisher", "market_report"),
                     legend=report_display._LEGENDS["Simplified Chinese"])
    shown = report_for_display(report.replace("The evidence is thin [A1].", saved))
    assert "本节为决策支持模式；相关细节为未确立 [M8]；（证据缺口，未确立）" in shown


def test_an_english_report_keeps_the_contracts_terms():
    saved = "Owner: not established (not established); a gated action plan (gated action plan)."
    assert text_for_display(saved) == saved
    assert text_for_display(saved, "English") == saved


def test_a_chinese_report_says_its_mode_in_chinese_on_the_page():
    """Through report_for_display, as the page and the PDF read it, not only text_for_display."""
    report = _report(_entry("A1", "某论文", "某期刊", "academic_paper"),
                     legend=report_display._LEGENDS["Simplified Chinese"])
    report = report.replace("The evidence is thin [A1].", "本报告为 decision_support 模式，证据有限 [A1]。")
    assert "本报告为决策支持模式，证据有限 [A1]。" in report_for_display(report)


def test_the_reference_list_keeps_a_code_in_a_title():
    """A source's title is the source's: a code in it is not respelt."""
    entry = _entry("A1", "On decision_support systems", "A journal", "academic_paper")
    shown = report_for_display(_report(entry))
    assert "[A1] On decision_support systems. A journal." in shown


def test_a_delivered_report_says_its_mode_in_words_and_keeps_the_gate_paragraph():
    gate = DecisionContext(asset_description="An asset", target_application="An application",
                           decision_owner="An office", decision_type="License it").gate_snapshot()
    body = ("# Academic Commercialization Assessment: a topic\n\n## Executive Summary\n\n"
            "This report uses decision_support mode. Conclusion: DEFER [A1].\n\n## References\n\n"
            + _entry("A1", "A paper", "A journal", "academic_paper") + "\n")
    saved = add_applicability_block(body, decision_gate=gate, output_language="English")
    shown = report_for_display(saved)
    assert "This report uses decision support mode." in shown
    assert "Scope of this assessment:" in shown and "decision_support" not in shown


def test_the_conclusion_card_quotes_the_words_the_report_shows():
    """The page finds the quoted sentence in the report it drew; both say the
    mode in words, or the card's link would find nothing."""
    saved = ("# Report\n\n## 5. Commercialization Opportunities & Recommendations\n\n"
             "In decision_support mode the conclusion is DEFER [A1].\n")
    card = conclusion_for_display(find_verdict(saved), saved)
    assert card["statement"].startswith("In decision support mode the conclusion is DEFER")
    assert card["needle"] in report_for_display(saved)


@pytest.mark.parametrize(("language", "saved", "shown"), [
    ("Spanish", "el propietario de la decisión es **not established** (no establecido)",
     "el propietario de la decisión es **no establecido**"),
    ("Spanish", "**Propietario de la decisión:** not established.",
     "**Propietario de la decisión:** no establecido."),
    ("Spanish", "Modo: decision_support (`orientation`), decision_context_incomplete.",
     "Modo: apoyo a la decisión (orientación), contexto de decisión incompleto."),
    ("Spanish", "Modo **decision support** (apoyo a la decisión).",
     "Modo **apoyo a la decisión**."),
    ("Spanish", "xnot established y not establishedx",
     "xnot established y not establishedx"),
    ("French", "**Mode d'évaluation : decision support.**",
     "**Mode d'évaluation : aide à la décision.**"),
    ("French", "Critères **not established** (non établi) ; mode `orientation` et decision context incomplete.",
     "Critères **non établi** ; mode orientation et contexte de décision incomplet."),
    ("French", "Les seuils internes sont not established ; tout seuil",
     "Les seuils internes sont à établir ; tout seuil"),
    ("French", "les seuils sont not established (non établis)",
     "les seuils sont non établis"),
    ("French", "l'échéance est non établie (not established).",
     "l'échéance est non établie."),
    ("French", "l'échéance est **non établie** (`not established`).",
     "l'échéance est **non établie**."),
    ("Japanese", "**not established**", "**未確定**"),
    ("Japanese", "意思決定者はnot established（未確定）である。", "意思決定者は未確定である。"),
    ("Japanese", "評価モード：`decision_support`、`decision_context_incomplete`、`orientation`。",
     "評価モード：意思決定支援、意思決定の文脈が不完全、オリエンテーション評価。"),
    ("Japanese", "評価モード：decision support（意思決定支援）。",
     "評価モード：意思決定支援。"),
    ("English", "Owner: not established; mode: decision support.",
     "Owner: not established; mode: decision support."),
])
def test_spanish_french_and_japanese_mode_words_and_not_established(language, saved, shown):
    assert text_for_display(saved, language) == shown


@pytest.mark.parametrize(("language", "sentence", "expected"), [
    ("Spanish",
     "**Conclusion:** DEFER en modo decision support porque el criterio es **not established** (no establecido) [A1].",
     "**Conclusion:** DEFER en modo apoyo a la decisión porque el criterio es **no establecido** [A1]."),
    ("French",
     "**Conclusion:** DEFER en mode decision support car le critère est not established [A1].",
     "**Conclusion:** DEFER en mode aide à la décision car le critère est à établir [A1]."),
    ("Japanese",
     "**Conclusion:** DEFER（decision_supportモード、基準はnot established）[A1]。",
     "**Conclusion:** DEFER（意思決定支援モード、基準は未確定）[A1]。"),
])
def test_conclusion_card_matches_localized_spanish_french_japanese_report(language, sentence, expected):
    gate = DecisionContext(asset_description="x", target_application="y",
                           decision_owner="z", decision_type="w").gate_snapshot()
    saved = add_applicability_block(
        f"# Report\n\n## 5. Commercialization Opportunities & Recommendations\n\n{sentence}\n",
        decision_gate=gate,
        output_language=language,
    )
    shown = report_for_display(saved)
    card = conclusion_for_display(find_verdict(saved), saved)
    plain = re.sub(r"\*\*|`", "", shown)
    assert expected in shown
    assert card["needle"] in plain
    assert "not established" not in card["statement"] and "decision support" not in card["statement"]
    assert "decision_support" not in card["statement"]


@pytest.mark.parametrize(("language", "saved", "shown"), [
    ("Korean", "**decision_support(의사결정 지원)** 보고서", "**의사결정 지원** 보고서"),
    ("Korean", "평가 방식: decision_support.", "평가 방식: 의사결정 지원."),
    ("Korean", "의사결정 지원（`decision_support`）", "의사결정 지원"),
    ("Korean", "decision_context_incomplete(의사결정 맥락 불완전)", "의사결정 맥락 불완전"),
    ("Korean", "방식: `orientation`(방향성 보고서)", "방식: 방향성 보고서"),
    ("Korean", "달성 가능성은 **not established**이다 [M8].", "달성 가능성은 **미확정**이다 [M8]."),
    ("Korean", "（근거 부족，not established）", "（근거 부족，미확정）"),
    ("Korean", "미확정(not established)", "미확정"),
    ("Korean", "**Not established**이다.", "**미확정**이다."),
    ("German", "Not established. Weitere Prüfung nötig.", "Nicht festgestellt. Weitere Prüfung nötig."),
    ("German", "| Status | **Not established** |", "| Status | **Nicht festgestellt** |"),
    ("German", "decision_support(Entscheidungsunterstützung)", "Entscheidungsunterstützung"),
    ("German", "Entscheidungsunterstützung (`decision_support`)", "Entscheidungsunterstützung"),
    ("German", "Modus: decision_context_incomplete.", "Modus: Entscheidungskontext unvollständig."),
    ("German", "Modus: `orientation`.", "Modus: Orientierung."),
    ("German", "Entscheidungsträger: **not established**.", "Entscheidungsträger: **nicht festgestellt**."),
    ("German", "(Lücke, not established) [M1]", "(Lücke, nicht festgestellt) [M1]"),
    ("Hindi", "**मूल्यांकन विधा: decision support।**", "**मूल्यांकन विधा: निर्णय सहायता।**"),
    ("Hindi", "विधा: decision_context_incomplete।", "विधा: निर्णय-संदर्भ अधूरा।"),
    ("Hindi", "विधा: `orientation`।", "विधा: अभिमुखीकरण।"),
    ("Hindi", "स्थिति: **not established**।", "स्थिति: **स्थापित नहीं**।"),
    ("Hindi", "उत्पाद होना **not established** है।", "उत्पाद होना **स्थापित नहीं** है।"),
    ("Portuguese", "**Modo de avaliação: `decision_support` (apoio à decisão).**", "**Modo de avaliação: apoio à decisão.**"),
    ("Portuguese", "Modo: decision_context_incomplete.", "Modo: contexto de decisão incompleto."),
    ("Portuguese", "Modo: `orientation`.", "Modo: orientação."),
    ("Portuguese", "Responsável: **not established**.", "Responsável: **não estabelecido**."),
    ("Russian", "**Режим оценки: decision_support.**", "**Режим оценки: поддержка решения.**"),
    ("Russian", "Режим: decision_context_incomplete.", "Режим: контекст решения неполон."),
    ("Russian", "Режим: `orientation`.", "Режим: ориентировочный обзор."),
    ("Russian", "патентная чистота проекта магнита 20 Тл по представленным материалам **not established**.",
     "патентная чистота проекта магнита 20 Тл по представленным материалам **не установлено**."),
    ("Arabic", "**مالك القرار المسؤول:** **not established**", "**مالك القرار المسؤول:** **غير محدد**"),
    ("Arabic", "**التكلفة والوقت:** **not established**", "**التكلفة والوقت:** **غير محدد**"),
    ("Arabic", "الوضع: decision_support.", "الوضع: دعم القرار."),
    ("Arabic", "الوضع: `orientation`.", "الوضع: موجز توجيهي."),
])
def test_korean_and_german_prose_uses_its_own_mode_and_contract_words(language, saved, shown):
    """#1077: both languages kept the writer's mode codes and English contract term."""
    assert text_for_display(saved, language) == shown


@pytest.mark.parametrize("language", ["Korean", "German", "Hindi"])
@pytest.mark.parametrize("saved", [
    "my_decision_support decision_support_mode decision_supports",
    "xnot established; not establishedx; anot establishedz",
    "An orientation brief; orientation_mode.",
    "FTO (freedom to operate); BIPV.",
])
def test_local_word_rewrites_keep_longer_names_and_other_glosses(language, saved):
    """Word boundaries and the exact repeated-mode rule protect unrelated prose."""
    assert text_for_display(saved, language) == saved


@pytest.mark.parametrize(("language", "saved", "shown"), [
    ("Korean", "decision_support(다른 뜻)", "의사결정 지원(다른 뜻)"),
    ("German", "decision_support(Orientierung)", "Entscheidungsunterstützung(Orientierung)"),
])
def test_a_different_bracketed_mode_is_not_silently_dropped(language, saved, shown):
    """Only a repeated translation is redundant; distinct content stays."""
    assert text_for_display(saved, language) == shown


@pytest.mark.parametrize("language", ["Korean", "German"])
@pytest.mark.parametrize("delivered", [False, True])
def test_local_report_and_every_card_quote_use_the_same_displayed_words(language, delivered):
    """The card's find-in-report link must find all rewritten quotes, including follow-ons."""
    mode = "의사결정 지원" if language == "Korean" else "Entscheidungsunterstützung"
    missing = "미확정" if language == "Korean" else "nicht festgestellt"
    statement = f"**decision_support({mode})**: **not established** [A1]."
    follow = "decision_context_incomplete; **not established** [A1]."
    saved = _report(_entry("A1", "On decision_support: not established", "A journal", "academic_paper"),
                    legend=report_display._LEGENDS.get(language, "*Reference codes: **A** = Academic paper*"))
    saved = saved.replace("The evidence is thin [A1].", statement + "\n\n" + follow)
    if delivered:
        saved = add_applicability_block(saved, decision_gate=DecisionContext().gate_snapshot(), output_language=language)
    original = saved.encode()
    conclusion = {"statement": statement, "needle": statement, "follows": [follow],
                  "items": [follow], "section": "Executive Summary", "status": "available", "verdict": "defer"}
    conclusion["statements"] = [dict(conclusion)]
    card = conclusion_for_display(conclusion, saved, language)
    shown = report_for_display(saved, language)
    for quote in (card, *card["statements"]):
        assert quote["statement"] == f"**{mode}**: **{missing}** [A1]."
        assert quote["needle"] == f"{mode}: {missing}"
        assert quote["needle"] in re.sub(r"\*\*|`", "", shown) and quote["follows"][0] in shown
        assert quote["items"] == quote["follows"]
        assert "not established" not in quote["follows"][0]
        assert quote["section"] == report_display.HEADING_TRANSLATIONS[language][1].lstrip("# ")
        assert quote["status"] == "available" and quote["verdict"] == "defer"
    assert conclusion["statement"] == statement and conclusion["needle"] == statement
    assert "[A1] On decision_support: not established. A journal." in shown
    assert saved.encode() == original
