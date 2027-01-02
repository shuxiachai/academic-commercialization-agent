"""The PDF's brief lines are the page's: report_brief.py against result.js.

The page finds the report's own summary sentence and its first recommended
step by rules in result.js; the PDF is made on the server, so the rules are
ported to Python. If the two drift, the PDF a technology-transfer office
forwards says something the page does not. These tests run result.js's own
`decisionBrief` in Node on every public sample and on a set of reports built
to exercise each rule's edge, and require the same five lines from
`brief_lines`. Measured once more widely (2026-11-21, not part of the suite):
the 1,820 reports saved on the maintainer's machine, 0 differences.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from academic_agent.decision_verdict import find_verdict
from academic_agent.report_brief import BAND_THRESHOLDS, band, brief_lines, sentences_of
from academic_agent.report_display import report_for_display
from api import samples

_ROOT = Path(__file__).resolve().parents[1]
_FIELDS = ("summary", "summary_whole", "risk", "next", "next_whole", "next_kind")

_HARNESS = """
import { readFileSync } from "node:fs";
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.document = { createElement: () => ({}), querySelectorAll: () => [], documentElement: {} };
const mod = await import("./result.mjs");
const { setLanguage } = await import("./i18n.js");
const inputs = JSON.parse(readFileSync(process.argv[2], "utf-8"));
console.log(JSON.stringify(inputs.map(({ scores, markdown, verdict = null, lang = "English" }) => {
  setLanguage(lang);
  const unnamed = ["not_stated", "conflicting", "unread"].includes(verdict);
  const d = mod.decisionBrief({ scores, markdown, conclusion: verdict && (unnamed ? { state: verdict } : { state: "stated", verdict }) });
  return d && { summary: d.summary, summary_whole: d.summaryWhole, risk: d.risk,
                next: d.next, next_whole: d.nextWhole, next_kind: d.nextKind, band: d.band.name };
})));
"""


def _page(cases: list[dict]) -> list[dict]:
    """result.js decisionBrief on each {scores, markdown}, in Node; with a
    case's `verdict` (the stated conclusion, or why there is none) and `lang` (the interface's
    language, which the PDF takes from the report's) where it gives them."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = (_ROOT / "web/static/js/result.js").read_text(encoding="utf-8")
        source = source.replace('import * as api from "./api.js";', "const api = {};")
        (work / "result.mjs").write_text(source, encoding="utf-8")
        shutil.copy2(_ROOT / "web/static/js/contents.js", work / "contents.js")
        shutil.copy2(_ROOT / "web/static/js/i18n.js", work / "i18n.js")
        (work / "run.mjs").write_text(_HARNESS, encoding="utf-8")
        (work / "inputs.json").write_text(json.dumps(cases), encoding="utf-8")
        result = subprocess.run([node, str(work / "run.mjs"), str(work / "inputs.json")],
                                capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work)
    assert result.returncode == 0, result.stderr[:600]
    return json.loads(result.stdout)


def _same(cases: list[dict]) -> None:
    for case, page in zip(cases, _page(cases), strict=True):
        ours = brief_lines(case["scores"], case["markdown"], verdict=case.get("verdict"), language=case.get("lang"))
        for field in _FIELDS:
            assert ours[field] == page[field], (field, case["markdown"][:120])


def test_every_public_sample_gives_the_page_s_lines():
    # A sample whose run was given a decision context has its conclusion
    # read, as the sample reader reads it (/api/samples/<slug>/decision).
    cases = [{"scores": samples.read_sample_scores(s.slug),
              "markdown": report_for_display(samples.read_sample(s.slug)),
              "verdict": find_verdict(samples.read_sample(s.slug)).get("verdict") if s.decision else None}
             for s in samples.SAMPLES]
    assert any(case["verdict"] for case in cases)
    pages = _page(cases)
    for case, page in zip(cases, pages, strict=True):
        ours = brief_lines(case["scores"], case["markdown"], verdict=case["verdict"])
        assert {field: ours[field] for field in _FIELDS} == {field: page[field] for field in _FIELDS}
        # Every sample yields all three, so none of this is agreement on nothing.
        assert ours["summary"] and ours["risk"] and ours["next"]


def _report(summary: str = "", recommendations: str = "") -> str:
    return (f"# Academic Commercialization Assessment: x\n\n## Executive Summary\n\n{summary}\n\n"
            f"## 1. Technology Overview & Maturity\n\nBody text [A1].\n\n"
            f"## 5. Commercialization Opportunities & Recommendations\n\n{recommendations}\n\n"
            f"## References\n\n[A1] A paper. https://example.test/a1\n")


_LONG = ("The technology has moved from laboratory demonstrations to early pilot lines across three continents, "
         "with certified efficiencies above thirty percent, independent stability tests in the thousands of hours, "
         "and a growing number of manufacturers announcing capacity plans for the second half of the decade [A1].")
_LONG_NO_CLAUSE = "Word " * 70 + "end."

_CONTEXT_SUMMARY = ("本报告基于公开专利与文献进行评估。评估对象为高校课题组持有的可降解镁合金骨钉专利族及动物实验数据，"
                    "决策方为技术转移办公室，决策事项为是否许可该技术，决策期限为 2027 年 6 月前"
                    "（上述决策背景为委托方提供的未经核实数据）。\n\n主要结论如下：该技术处于动物实验阶段，权属尚待核实 [A1]。")
_CONTEXT_STEPS = ("**评估模式：** 决策支持。\n\n**决策责任人：** 技术转移办公室（由委托方决策背景提供）。\n\n"
                  "**主商业化路线：** 本报告建议的主路线为——以可降解镁合金骨钉/螺钉为许可标的。\n\n"
                  "- 联系骨科器械企业 [A1]。")

_MODE_SUMMARY_ZH = ("本报告基于公开文献与专利进行评估。"
                    "该工艺属于直接再生技术家族中的“补锂—缺陷修复”路线，本报告在决策支持模式下针对决策背景所载的投资决策提供支持性分析。"
                    "该工艺已完成中试验证，再生正极材料的成本低于火法回收 [A1]。")
_MODE_SUMMARY_EN = ("This assessment draws on public papers and patents. "
                    "The process belongs to the direct-recycling family, and this report gives supporting analysis "
                    "for the investment decision in decision-support mode. "
                    "Pilot lines have regenerated cathode material at a lower cost than smelting [A1].")

_FULL_WIDTH = _report("该技术已有中试线（A2），成本数据仍然稀疏（P4，M1）。其后再谈许可 [A1]。",
                      "- 与组件制造商洽谈许可（A2），并开展户外实证（P4，M1）。\n- 第二步 [A1]。")

# Each case is aimed at one rule of result.js; the comment names it.
_EDGE_REPORTS = [
    # A sentence about the report is passed over (ABOUT_THE_REPORT).
    _report("This assessment synthesizes four papers. The cell reached 33% efficiency [A1]."),
    _report("It is written in decision support mode. Pilot lines exist [A1]."),
    _report("本报告综合了公开证据。该技术已进入试点生产阶段 [A1]。"),
    # So is one that names the report's mode after a clause (REPORT_MODE); the decision alone is kept.
    _report(_MODE_SUMMARY_ZH),
    _report(_MODE_SUMMARY_EN),
    _report("该工艺针对决策背景所载的投资决策具有吸引力，本报告引用的中试数据支持这一点 [A1]。其后再谈许可。"),
    # A decimal, an abbreviation and a heading letter do not end a sentence (fullStopEnds).
    _report("Efficiency rose to 33.9% in the U.S. and e.g. Japan. Next sentence here [A1]."),
    _report("A. Pilot lines exist in Europe. They are small [A1]."),
    _report("Costs fell, i.e. modules are cheaper. etc. and more. The end [A1]."),
    # A lower-case word after a full stop goes on with the sentence (LOWERCASE_WORD).
    _report("Prices fell to 3 c. per watt in 2025 across Europe [A1]. A second sentence."),
    # A bold title heads its first sentence (TITLE_LIMIT).
    _report("**Maturity is uneven.** Robotic systems are established in urology [A1]."),
    _report("- **Key finding:** The market is nascent [A1]."),
    # Too long for the brief: cut at a clause, or at a word (quotedAtClause, quoted).
    _report(_LONG),
    _report(_LONG_NO_CLAUSE),
    # A clause that ends too early to leave much is not where it is cut (CLAUSE_MIN).
    _report("In short, " + "the technology moves from laboratory records toward pilot lines " * 4 + "now [A1]."),
    # A comma inside brackets is not a clause's end (the open/closed check).
    _report("The cells reached record efficiencies in several independent laboratories across three continents, "
            "while manufacturers (including long-established crystalline module makers and new entrants alike, "
            "by their own account) announced pilot capacity across Europe and Asia within the same year [A1]."),
    # A length counted in UTF-16 units: an astral character counts twice.
    _report("𝐂" * 125 + " ends here."),
    # The first recommended step: the labelled route wins (ROUTE_LEAD).
    _report("Pilot lines exist [A1].", "- **Assessment Mode**: Orientation.\n- Build a partnership.\n"
            "- **Primary Commercialization Route:** License to a module maker [A1]."),
    # A route named by a sub-heading (ROUTE_HEADING).
    _report("Pilot lines exist [A1].", "### Primary route: Field-limited licence to a manufacturer\n\n- Reason one."),
    _report("Pilot lines exist [A1].", "### 首选商业化路径\n\n以技术许可为主 [A1]。\n"),
    # A bold-only line over a list is a heading, not a step (BOLD_ONLY, headsAList).
    _report("Pilot lines exist [A1].", "**5.1 Strategic opportunities**\n\n- Partner with a utility [A1].\n"),
    # A statement about the section is not a step (SECTION_NOTE, RECOMMENDATION_PREAMBLE).
    _report("Pilot lines exist [A1].", "- **GO/NO_GO Status:** Not assessed.\n- **Decision Owner**: not given.\n"
            "- Run a pilot with a utility [A1]."),
    # A label on a line of its own waits for the next line (BARE_LABEL).
    _report("Pilot lines exist [A1].", "**Primary Commercialization Route:**\n\nA joint venture with an incumbent [A1].\n"),
    # A step too long for the brief keeps its whole sentence.
    _report("Pilot lines exist [A1].", "- " + _LONG),
    # A step cut from behind its label starts with a capital, a name's own case kept (capitalized).
    _report("Pilot lines exist [A1].", "**Primary commercialization route: out-license to a module maker [M1].**"),
    _report("Pilot lines exist [A1].", "- mRNA vaccines licensed to a manufacturer [A1]."),
    _report("Pilot lines exist [A1].", "- e-beam lithography through a foundry [A1]."),
    _report("Pilot lines exist [A1].", "- ǆungla partnership, ꞵeta and ﬀ [A1]."),
    _report("Pilot lines exist [A1].", "- 𐐨ostly a pilot [A1]."),
    # The decision context restated is not the summary; "决策责任人" opens section 5 as "决策负责人" does,
    # and "主商业化路线" labels the route (restatesContext, RECOMMENDATION_PREAMBLE, ROUTE_LABEL).
    _report(_CONTEXT_SUMMARY, _CONTEXT_STEPS),
    _report("评估对象为某专利族（the decision context was supplied by the client and not verified）。该技术已有试点 [A1]。"),
    _report("该技术适合以许可方式转让给骨科器械企业。决策方为技术转移办公室 [A1]。",
            "**决策负责人：** 技术转移办公室。\n\n**主要商业化路线：** 向骨科器械企业许可 [A1]。"),
    _report("决策期限为 2027 年 6 月前，届时需完成大动物实验。其后再谈许可 [A1]。",
            "**决策责任人：** 技术转移办公室。\n\n- 与骨科器械企业洽谈许可 [A1]。"),
    # A citation in full-width brackets is taken off as a half-width one is (CITATION_RUN).
    _FULL_WIDTH,
    _report("该技术已有中试线（A1；A2）。成本数据仍然稀疏。", "**主要商业化路线：** 向组件制造商许可（P4、M1）。"),
    # Nothing to find.
    _report("", ""),
    "No headings at all.",
]


def test_each_rule_s_edge_gives_the_page_s_lines():
    scores = {"overall_score": 61.0, "key_risks": ["  Durability is unproven [A1].  "],
              "key_opportunities": ["A fallback opportunity."]}
    _same([{"scores": scores, "markdown": markdown} for markdown in _EDGE_REPORTS])


def test_a_chinese_brief_passes_over_the_decision_context():
    """A Chinese decision-support report on magnesium-alloy bone implants
    (live site, 2026-12-11) showed the owner line "决策责任人：……" as its
    first step and the restated decision context as its summary (#947)."""
    lines = brief_lines({}, _report(_CONTEXT_SUMMARY, _CONTEXT_STEPS))
    assert lines["summary"] == "主要结论如下：该技术处于动物实验阶段，权属尚待核实。"
    assert lines["next"] == "本报告建议的主路线为——以可降解镁合金骨钉/螺钉为许可标的。"
    kept = brief_lines({}, _report("该技术适合以许可方式转让给骨科器械企业。决策方为技术转移办公室 [A1]。",
                                   "**决策负责人：** 技术转移办公室。\n\n**主要商业化路线：** 向骨科器械企业许可 [A1]。"))
    assert kept["summary"] == "该技术适合以许可方式转让给骨科器械企业。"
    assert kept["next"] == "向骨科器械企业许可。"
    # With no route label, the first step is the line after the owner; one field named is not a restatement.
    unlabelled = brief_lines({}, _report("决策期限为 2027 年 6 月前，届时需完成大动物实验。其后再谈许可 [A1]。",
                                         "**决策责任人：** 技术转移办公室。\n\n- 与骨科器械企业洽谈许可 [A1]。"))
    assert unlabelled["summary"] == "决策期限为 2027 年 6 月前，届时需完成大动物实验。"
    assert unlabelled["next"] == "与骨科器械企业洽谈许可。"


def test_a_sentence_naming_the_report_s_mode_is_not_the_summary():
    """A Chinese decision-support report (live site, 2026-12-09) showed its
    executive summary's second sentence as its summary: "该工艺属于直接再生技术
    家族中的“补锂—缺陷修复”路线，本报告在决策支持模式下……提供支持性分析。" It
    names the report's mode after a clause, so the sentence-start rule for
    sentences about the report let it through (#917). The page and the PDF
    must both go on to the third sentence; a sentence that names the decision,
    or quotes the report, without its mode is still the summary."""
    cases = [
        (_MODE_SUMMARY_ZH, "该工艺已完成中试验证，再生正极材料的成本低于火法回收。"),
        (_MODE_SUMMARY_EN, "Pilot lines have regenerated cathode material at a lower cost than smelting."),
        (_MODE_SUMMARY_EN.replace("decision-support mode", "orientation mode"),
         "Pilot lines have regenerated cathode material at a lower cost than smelting."),
        (_MODE_SUMMARY_ZH.replace("决策支持模式", "导向模式"), "该工艺已完成中试验证，再生正极材料的成本低于火法回收。"),
        ("该工艺针对决策背景所载的投资决策具有吸引力，本报告引用的中试数据支持这一点 [A1]。其后再谈许可。",
         "该工艺针对决策背景所载的投资决策具有吸引力，本报告引用的中试数据支持这一点。"),
    ]
    scores = {"overall_score": 61.0}
    pages = _page([{"scores": scores, "markdown": _report(summary)} for summary, _ in cases])
    for (summary, lead), page in zip(cases, pages, strict=True):
        assert brief_lines(scores, _report(summary))["summary"] == lead
        assert page["summary"] == lead


def test_multilingual_report_openings_are_not_findings():
    """#1684: the page and PDF skip an introduction but keep the actual finding."""
    spanish = "La célula alcanzó una eficiencia del 24,1 %."
    portuguese = "A célula atingiu eficiência de 24,1 %."
    russian = "Пилотные испытания подтвердили эффективность."
    arabic = "بلغت كفاءة الخلية 24٪."
    hindi = "सेल की दक्षता 24 प्रतिशत रही।"
    german = "Die Zelle erreichte einen Wirkungsgrad von 24 %."
    korean = "전지는 독립 시험에서 24% 효율을 달성했다."
    japanese = "独立試験で効率は24%に達した。"
    chinese = "独立测试显示该涂层达到24.1%。"
    cases = [
        ("Esta evaluación se apoya en tres fuentes. " + spanish, spanish),
        ("El presente informe se basa en tres fuentes. " + spanish, spanish),
        ("Este informe evalúa la tecnología. " + spanish, spanish),
        ("Este análisis reúne tres fuentes. " + spanish, spanish),
        ("ESTA EVALUACIÓN revisa tres fuentes. " + spanish, spanish),
        ("Esta avaliação baseia-se em três fontes. " + portuguese, portuguese),
        ("Este relatório avalia a tecnologia. " + portuguese, portuguese),
        ("Esta análise reúne três fontes. " + portuguese, portuguese),
        ("Настоящий отчёт основан на трёх источниках. " + russian, russian),
        ("Данная оценка рассматривает три источника. " + russian, russian),
        ("ДАННЫЙ АНАЛИЗ рассматривает три источника. " + russian, russian),
        ("يستند هذا التقرير إلى ثلاثة مصادر. " + arabic, arabic),
        ("هذا التحليل يستند إلى ثلاثة مصادر. " + arabic, arabic),
        ("यह रिपोर्ट तीन स्रोतों पर आधारित है। " + hindi, hindi),
        ("यह विश्लेषण तीन स्रोतों पर आधारित है।" + hindi, hindi),
        ("Diese Bewertung stützt sich auf drei Quellen. " + german, german),
        ("Diese Analyse stützt sich auf drei Quellen. " + german, german),
        ("이 보고서는 세 자료를 검토한다. " + korean, korean),
        ("이 평가는 세 자료를 검토한다. " + korean, korean),
        ("評価対象は、三つの資料である。" + japanese, japanese),
        ("この分析では三つの資料を扱う。" + japanese, japanese),
        ("评估仅使用三个来源。" + chinese, chinese),
        ("評估僅使用三個來源。" + chinese, chinese),
        ("评估对象为某项技术。" + chinese, chinese),
        ("評估對象為某項技術。" + chinese, chinese),
        ("评估基于三个来源。" + chinese, chinese),
        ("評估基於三個來源。" + chinese, chinese),
        ("This report uses three sources. Pilot lines exist.", "Pilot lines exist."),
        ("Dieser Bericht nutzt drei Quellen. " + german, german),
        ("본 보고서는 세 자료를 검토한다. " + korean, korean),
        ("评估结果显示该涂层在独立测试中达到24.1%。其后再谈许可。",
         "评估结果显示该涂层在独立测试中达到24.1%。"),
        ("評估結果顯示塗層達到24.1%。其後再談授權。", "評估結果顯示塗層達到24.1%。"),
        (hindi + " इसके बाद उत्पादन शुरू हुआ।", hindi),
    ]
    scores = {"overall_score": 61.0}
    inputs = [{"scores": scores, "markdown": _report(summary)} for summary, _ in cases]
    pages = _page(inputs)
    errors = []
    for case, page, (summary, expected) in zip(inputs, pages, cases, strict=True):
        pdf = brief_lines(scores, case["markdown"])["summary"]
        if pdf != expected or page["summary"] != expected:
            errors.append((summary, expected, pdf, page["summary"]))
    assert not errors, errors


def test_the_summary_skips_a_restatement_of_the_approved_success_criteria():
    """The LK-99 decision brief repeated the investor's criterion ahead of its finding (#1144)."""
    chinese_finding = "核心结论：证据不支持当前投资。"
    english_finding = "Evidence does not support the investment."
    chinese_evaluation = "成功标准尚未满足，证据不支持投资"
    english_evaluation = "Whether the approved success criteria were met is uncertain"
    disapproved = "The disapproved success criteria are immaterial to the investment"
    cases = [
        ("本报告面向一项投资决策。投资人已批准的成功标准为：2028 年底前交付 100 米电缆样品。"
         "\n\n核心结论：证据不支持当前投资 [A1]。", chinese_finding),
        ("The owner-approved success criteria are delivery of a 100 m cable by 2028. "
         "Evidence does not support the investment [A1].", english_finding),
        ("The APPROVED SUCCESS CRITERIA IS an independently verified sample. "
         "Evidence does not support the investment [A1].", english_finding),
        (f"{chinese_evaluation} [A1]。", f"{chinese_evaluation}。"),
        (f"{english_evaluation} [A1].", f"{english_evaluation}."),
        (f"{disapproved} [A1].", f"{disapproved}."),
    ]
    scores = {"overall_score": 61.0}
    inputs = [{"scores": scores, "markdown": _report(summary)} for summary, _ in cases]
    for case, page, (_, expected) in zip(inputs, _page(inputs), cases, strict=True):
        lines = brief_lines(scores, case["markdown"])
        assert lines["summary"] == page["summary"] == expected
        assert lines == {field: page[field] for field in _FIELDS}


def test_full_width_citations_are_taken_off_the_brief_s_lines():
    """A Chinese report cites as "（A2）" and "（P4，M1）". The page takes those
    off its summary and first step (CITATION_RUN in result.js), and the PDF's
    brief has to give the same lines (#872)."""
    lines = brief_lines({}, _FULL_WIDTH)
    assert lines["summary"] == "该技术已有中试线，成本数据仍然稀疏。"
    assert lines["next"] == "与组件制造商洽谈许可，并开展户外实证。"


def test_citations_leave_no_empty_brackets_or_extra_spaces_in_the_brief():
    cases = [
        ("四篇论文（[A1]）较新。", "四篇论文较新。"),
        ("学術側の4件（[A1]）は新しい。", "学術側の4件は新しい。"),
        ("Four papers ([A1]) are new.", "Four papers are new."),
        ("Four papers are new ([A1]).", "Four papers are new."),
        ("Four papers (reviews) are new [A1].", "Four papers (reviews) are new."),
        ("四篇论文（参见[A1]）较新。", "四篇论文（参见）较新。"),
    ]
    scores = {"overall_score": 61.0}
    inputs = [{"scores": scores, "markdown": _report(summary)} for summary, _ in cases]
    for case, page, (_, expected) in zip(inputs, _page(inputs), cases, strict=True):
        assert brief_lines(scores, case["markdown"])["summary"] == page["summary"] == expected


def test_a_group_of_citations_goes_off_in_one_piece():
    """Two codes in a sentence left their separator behind: "([A1]; [P2])" gave
    "(; )", "[A1], [P2]" gave ",", and "（[A1]、[A2]）" gave "（、）". The whole
    group goes at once now, in both the PDF's brief and the page's (#1626)."""
    cases = [
        ("Costs fell ([A1]; [P2]).", "Costs fell."),
        ("Costs fell ([A1] and [P2]).", "Costs fell."),
        ("Costs fell [A1], [P2].", "Costs fell."),
        ("Yields rose [A1], [P2], and costs fell.", "Yields rose, and costs fell."),
        ("Costs fell (10%; [A1]).", "Costs fell (10%)."),
        ("成本下降（[A1]、[A2]）。", "成本下降。"),
        ("成本下降[A1]、[A2]。", "成本下降。"),
        ("Costs fell [A1] and rose [P2] later.", "Costs fell and rose later."),
        # Chinese writes no space before 和 / 与 / 及, and an English list may run
        # "[A1], [A2], and [P3]": both joins are still only between two codes.
        ("成本下降[A1]和[A2]。", "成本下降。"),
        ("成本下降（[A1]和[A2]）。", "成本下降。"),
        ("成本下降[A1]与[A2]。", "成本下降。"),
        ("成本下降[A1]及[A2]。", "成本下降。"),
        ("Costs fell [A1], [A2], and [P3].", "Costs fell."),
        ("Costs fell ([A1], [A2], and [P3]).", "Costs fell."),
        # A word that belongs to the sentence stays.
        ("Yields rose [A1], [P2], and costs fell.", "Yields rose, and costs fell."),
        ("成本下降[A1]和产量上升[A2]。", "成本下降和产量上升。"),
    ]
    scores = {"overall_score": 61.0}
    inputs = [{"scores": scores, "markdown": _report(summary)} for summary, _ in cases]
    for case, page, (_, expected) in zip(inputs, _page(inputs), cases, strict=True):
        assert brief_lines(scores, case["markdown"])["summary"] == page["summary"] == expected


def test_source_id_stays_when_sentence_depends_on_it():
    """#1840: keep source IDs that are part of the sentence, drop others as before."""
    cases = [
        ("只有 [A7] 的黄海浸没提供了地理信号。", "只有 [A7] 的黄海浸没提供了地理信号。"),
        ("仅有[A3]报告了中试数据。", "仅有[A3]报告了中试数据。"),
        ("僅有 [A3] 報告了中試數據。", "僅有 [A3] 報告了中試數據。"),
        ("数据来自 [A2] 的实验室报告。", "数据来自 [A2] 的实验室报告。"),
        ("數據來自 [A2] 的實驗室報告。", "數據來自 [A2] 的實驗室報告。"),
        ("根据 [A4]，该工艺可行。", "根据 [A4]，该工艺可行。"),
        ("根據 [A4]，該工藝可行。", "根據 [A4]，該工藝可行。"),
        ("报告中 [A7] 的数据较新。", "报告中 [A7] 的数据较新。"),
        ("Deployment projections in [A2] are based on pilot lines.", "Deployment projections in [A2] are based on pilot lines."),
        ("Results reported by [A1] and [P2] confirm yield gains.", "Results reported by [A1] and [P2] confirm yield gains."),
        ("Estimates from [M1] show strong demand [A1].", "Estimates from [M1] show strong demand."),
        ("Costs per [M2] remain high.", "Costs per [M2] remain high."),
        ("See [A3] for details.", "See [A3] for details."),
        # End-of-sentence IDs and words outside the short list still drop.
        ("The coating lasts longer [A1].", "The coating lasts longer."),
        ("数据[A1]。", "数据。"),
        ("意见[A1]。", "意见。"),
        ("Results remain within [A1] tolerance.", "Results remain within tolerance."),
    ]
    scores = {"overall_score": 61.0}
    inputs = [{"scores": scores, "markdown": _report(summary)} for summary, _ in cases]
    for case, page, (_, expected) in zip(inputs, _page(inputs), cases, strict=True):
        assert brief_lines(scores, case["markdown"])["summary"] == page["summary"] == expected


def test_a_first_step_cut_from_behind_its_label_starts_with_a_capital():
    """The public sample perovskite-silicon-tandem (2026-11-21) showed its first
    step as "out-license to an established crystalline-silicon module
    manufacturer…": the route's label "Primary commercialization route:" is
    taken off and what is left began in lower case, as if cut from the middle
    of a sentence. Only a word wholly in lower case is capitalised; "mRNA" and
    "iPSC" are written that way on purpose."""
    scores = {"overall_score": 61.0}
    step = lambda recommendations: brief_lines(scores, _report("Pilot lines exist [A1].", recommendations))["next"]  # noqa: E731
    assert step("**Primary commercialization route: out-license to a module maker [M1].**") == (
        "Out-license to a module maker.")
    assert step("- **Recommendation:** partner with a utility [A1].") == "Partner with a utility."
    assert step("- e-beam lithography through a foundry [A1].") == "E-beam lithography through a foundry."
    for kept in ("mRNA vaccines licensed to a manufacturer.", "iPSC-derived cells through a CDMO.",
                 "以技术许可为主。", "License to a module maker."):
        assert step(f"- {kept}") == kept
    sample = brief_lines(samples.read_sample_scores("perovskite-silicon-tandem"),
                         report_for_display(samples.read_sample("perovskite-silicon-tandem")))
    assert sample["next"].startswith("Out-license to an established crystalline-silicon module manufacturer")


_ROUTE = "- **Primary commercialization route:** out-license to a module maker [M1]."
_GATED = (_ROUTE + "\n\n**Gated action plan.**\n\n"
          "| Gate | Evidence needed | Proposed decision criterion | Source |\n|---|---|---|---|\n"
          "| **G1. Asset performance** | Certified efficiency of the asset [A3][A5] | A pass | [A3] |\n"
          "| G2. Stability | Stability data | A pass | [A1] |\n")
_ZH_ROUTE = "**主要商业化路线：** 向骨科器械企业许可 [A1]。"
_ZH_GATED = (_ZH_ROUTE + "\n\n**分阶段行动计划：**\n\n| 阶段 | 行动项 | 所需证据 |\n| :--- | :--- | :--- |\n"
             "| **1. 技术验证** | 复现数据 | 第三方实验室测试报告 [A5]。 |\n")


def test_a_deferred_conclusion_gives_the_first_gate_or_the_route_as_conditional():
    """The public sample perovskite-silicon-tandem concludes DEFER, and its
    brief gave "Out-license to an established crystalline-silicon module
    manufacturer…" as the first step (live site, 2026-12-13): a reader saw
    "Defer" and then "first step: license it" (#977). Under a DEFER or NO_GO
    conclusion the first step is the gated plan's first gate, its name and
    the evidence it needs; with no gated plan, the route, led by words that
    say it is the route if the decision is to proceed. A GO, a conditional
    GO and a run that was not asked give the step as before."""
    report = samples.read_sample("perovskite-silicon-tandem")
    assert find_verdict(report)["verdict"] == "defer"
    case = {"scores": samples.read_sample_scores("perovskite-silicon-tandem"),
            "markdown": report_for_display(report), "verdict": "defer"}
    gate = ("G1. Asset definition and performance: "
            "Device area, architecture and independently certified efficiency of the asset")
    assert brief_lines(case["scores"], case["markdown"], verdict="defer")["next"] == gate
    assert _page([case])[0]["next"] == gate

    scores = {"overall_score": 61.0, "key_opportunities": ["A fallback opportunity."]}
    english, chinese = _report("Pilot lines exist [A1].", _ROUTE), _report("该技术已有试点 [A1]。", _ZH_ROUTE)
    expected = [
        # No gated plan: the route, after the lead in the reader's language.
        (english, "defer", "English",
         "If the decision is to proceed, the preferred route is: Out-license to a module maker."),
        (english, "no_go", "English",
         "If the decision is to proceed, the preferred route is: Out-license to a module maker."),
        (chinese, "defer", "Simplified Chinese", "如果决定推进，首选路线是：向骨科器械企业许可。"),
        # A gated plan: its first gate.
        (_report("Pilot lines exist [A1].", _GATED), "defer", "English",
         "G1. Asset performance: Certified efficiency of the asset"),
        (_report("Pilot lines exist [A1].", _GATED), "no_go", "English",
         "G1. Asset performance: Certified efficiency of the asset"),
        (_report("该技术已有试点 [A1]。", _ZH_GATED), "defer", "Simplified Chinese", "1. 技术验证：第三方实验室测试报告。"),
        # GO, a conditional GO and no conclusion: the step as before, gated plan or not.
        (english, "go", "English", "Out-license to a module maker."),
        (_report("Pilot lines exist [A1].", _GATED), "go", "English", "Out-license to a module maker."),
        (_report("Pilot lines exist [A1].", _GATED), "conditional_go", "English", "Out-license to a module maker."),
        (_report("Pilot lines exist [A1].", _GATED), None, "English", "Out-license to a module maker."),
        (chinese, None, "Simplified Chinese", "向骨科器械企业许可。"),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": lang}
             for markdown, verdict, lang, _ in expected]
    for case, page, (*_, step) in zip(cases, _page(cases), expected, strict=True):
        assert brief_lines(scores, case["markdown"], verdict=case["verdict"], language=case["lang"])["next"] == step
        assert page["next"] == step
    _same(cases)


def test_brief_skips_english_and_japanese_report_openings():
    """#1893: mode and missing-context openings hid the actual technology finding."""
    english = ("The academic evidence describes a technology that has moved from hindcast "
               "capability claims toward operational-trust questions.")
    japanese = "技術成熟度：定性評価では、研究室検証からパイロット実証へ移行中の段階にある。"
    expected = [
        (f"No decision {word}, budget, schedule, jurisdiction, or owner-approved success "
         f"criteria were supplied, so the assessment is provisional. {english}", english)
        for word in ("owner", "context")
    ]
    expected += [
        ("評価は意思決定支援モード（意思決定支援）で行い、提供された意思決定コンテキストである投資を対象とする。"
         + japanese, japanese),
        (f"NO DECISION OWNER was supplied. {english}", english),
        (f"No decision ownership has changed. {english}", "No decision ownership has changed."),
    ]
    # The twelve-character bound counts Unicode code points, as the page's /u does.
    for between in ("", "判" * 12, "判" * 13, "𠮷" * 12, "𠮷" * 13):
        opening = f"評価は{between}モードで行う。"
        expected.append((opening + japanese, japanese if len(between) <= 12 else opening))
    cases = [{"scores": {"overall_score": 50.0}, "markdown": _report(summary)} for summary, _ in expected]
    for case, page, (_, finding) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(case["scores"], case["markdown"])
        assert ours["summary"] == page["summary"] == finding, case["markdown"]
        assert {field: ours[field] for field in _FIELDS} == {field: page[field] for field in _FIELDS}


def test_brief_skips_japanese_decision_owner_labels():
    """#1893: an owner label is neither the summary finding nor the first action."""
    finding = "技術成熟度：定性評価では、研究室検証からパイロット実証へ移行中の段階にある。"
    step = "ゲート0（即時）：投資前に公表された技術経済分析を確認する。"
    cases = []
    for prefix in ("", "責任ある", "最終"):
        for owner in ("意思決定主体", "意思決定者", "意思決定責任者", "意思決定権者"):
            for colon in (":", "："):
                label = f"**{prefix}{owner}{colon}** 食品企業の新規事業責任者。"
                cases.append({"scores": {"overall_score": 50.0},
                              "markdown": _report(f"{label}\n\n{finding}", f"{label}\n\n- {step}")})
    for case, page in zip(cases, _page(cases), strict=True):
        ours = brief_lines(case["scores"], case["markdown"])
        assert (ours["summary"], ours["next"]) == (finding, step), case["markdown"]
        assert (page["summary"], page["next"]) == (finding, step), case["markdown"]
        assert {field: ours[field] for field in _FIELDS} == {field: page[field] for field in _FIELDS}


def test_brief_keeps_japanese_decision_owner_sentences_without_a_colon():
    """#1893: a recommendation addressed to the decision maker is substantive text."""
    sentences = [f"{prefix}{owner}は最初に費用を確認するべきである。"
                 for prefix in ("", "責任ある", "最終")
                 for owner in ("意思決定主体", "意思決定者", "意思決定責任者", "意思決定権者")]
    cases = [{"scores": {"overall_score": 50.0},
              "markdown": _report(sentence, f"- {sentence}\n- 次の段階を確認する。")}
             for sentence in sentences]
    for case, page, sentence in zip(cases, _page(cases), sentences, strict=True):
        ours = brief_lines(case["scores"], case["markdown"])
        assert (ours["summary"], ours["next"]) == (sentence, sentence)
        assert (page["summary"], page["next"]) == (sentence, sentence)
        assert {field: ours[field] for field in _FIELDS} == {field: page[field] for field in _FIELDS}


def test_brief_reads_japanese_evidence_column():
    """#1893: a katakana evidence heading must yield the gate, not a conditional route."""
    route = "食品企業に技術を許諾する。"
    gate = "ゲート0（即時）：投資前に公表された技術経済分析を確認する。"
    cases = []
    for header in ("必要なエビデンス", "必要なエビデンスと作業", "必要な証拠", "必要証拠"):
        for verdict in ("defer", "no_go", None):
            markdown = _report("技術はパイロット実証へ移行中である。",
                               f"**主たる事業化ルート：** {route}\n\n"
                               f"| ゲート | {header} |\n| --- | --- |\n"
                               "| ゲート0（即時） | 投資前に公表された技術経済分析を確認する。 |\n")
            cases.append({"scores": {"overall_score": 50.0}, "markdown": markdown, "verdict": verdict})
    for case, page in zip(cases, _page(cases), strict=True):
        expected = (gate, "gate") if case["verdict"] else (route, "route")
        ours = brief_lines(case["scores"], case["markdown"], verdict=case["verdict"])
        assert (ours["next"], ours["next_kind"]) == expected, case["markdown"]
        assert (page["next"], page["next_kind"]) == expected, case["markdown"]
        assert {field: ours[field] for field in _FIELDS} == {field: page[field] for field in _FIELDS}


def test_a_conclusion_that_cannot_be_read_does_not_turn_the_route_into_advice():
    """Two live reports concluded NO-GO and DEFER in words the page did not
    know, and the brief said to buy (#1921). What was asked for and can't be
    read, or contradicts itself, gives the first step as DEFER does. A run
    that was not asked, and a conclusion the page could not load, do not."""
    scores = {"overall_score": 61.0}
    gated, ungated = _report("Pilot lines exist [A1].", _GATED), _report("Pilot lines exist [A1].", _ROUTE)
    gate = "G1. Asset performance: Certified efficiency of the asset"
    route = "Out-license to a module maker."
    led = "If the decision is to proceed, the preferred route is: " + route
    expected = [(gated, "not_stated", gate), (gated, "conflicting", gate),
                (ungated, "not_stated", led), (ungated, "conflicting", led),
                (gated, None, route), (ungated, None, route), (gated, "unread", route)]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict} for markdown, verdict, _ in expected]
    assert [page["next"] for page in _page(cases)] == [step for *_, step in expected]
    _same(cases)


def test_a_route_that_declines_to_proceed_is_already_a_first_step():
    """The LK-99 brief prefixed its recommendation to decline with 'if proceeding' (#1144)."""
    zh = "Simplified Chinese"
    en = "English"
    zh_lead = "如果决定推进，首选路线是："
    en_lead = "If the decision is to proceed, the preferred route is: "
    zh_label = "**主要商业化路线：** "
    en_label = "- **Primary commercialization route:** "
    zh_decline = f"{zh_label}暂不进入电缆制造投资，转向独立验证 [A1]。"
    en_decline = f"{en_label}do not invest now; fund an independent replication first [A1]."
    expected = [
        (zh_decline, "no_go", zh, "暂不进入电缆制造投资，转向独立验证。"),
        (zh_decline, "defer", zh, "暂不进入电缆制造投资，转向独立验证。"),
        (en_decline, "no_go", en, "Do not invest now; fund an independent replication first."),
        (_GATED.replace(_ROUTE, en_decline), "no_go", en,
         "G1. Asset performance: Certified efficiency of the asset"),
        (zh_decline + "\n\n**第一阶段：技术核实**\n- 所需证据：第三方测试报告。",
         "defer", zh, "第一阶段：技术核实：第三方测试报告。"),
        (_ROUTE, "no_go", en, en_lead + "Out-license to a module maker."),
    ]
    for route in ("暂缓投资", "不进入电缆制造", "放弃当前路线", "停止投产", "终止试点", "拒绝追加投资"):
        expected.append((f"{zh_label}{route} [A1]。", "no_go", zh, f"{route}。"))
    for route in ("不仅许可，还提供技术支持", "不只考虑许可，也考虑合资",
                  "不但投资，还推进试点", "不单提供样品，也提供数据"):
        expected.append((f"{zh_label}{route} [A1]。", "no_go", zh, f"{zh_lead}{route}。"))
    for route in ("Don't invest now", "Decline the offer", "HALT investment", "Stop the pilot",
                  "No investment this year", "No entry into the market", "Not invest this year",
                  "Not to proceed with the pilot", "Not enter the market", "Not to pursue a licence"):
        expected.append((f"{en_label}{route} [A1].", "defer", en, f"{route}."))
    for route in ("Stopwatch suppliers should be contacted", "Not investment but licensing is advised",
                  "Review why we should not invest"):
        expected.append((f"{en_label}{route} [A1].", "no_go", en, f"{en_lead}{route}."))

    scores = {"overall_score": 61.0}
    cases = [{"scores": scores, "markdown": _report("Pilot lines exist.", recommendation),
              "verdict": verdict, "lang": language}
             for recommendation, verdict, language, _ in expected]
    for case, page, (*_, step) in zip(cases, _page(cases), expected, strict=True):
        lines = brief_lines(scores, case["markdown"], verdict=case["verdict"], language=case["lang"])
        assert lines["next"] == page["next"] == step
        assert lines == {field: page[field] for field in _FIELDS}


def test_a_deferred_conclusion_without_a_step_keeps_the_fallback():
    """With neither a gate nor a route there is nothing to lead: the
    scorecard's first opportunity stands in, as it does without a conclusion,
    and a table without an evidence column is not a gated plan."""
    scores = {"overall_score": 61.0, "key_opportunities": ["A fallback opportunity."]}
    no_evidence = "| Gate | Decision |\n|---|---|\n| G1 | Pass |\n"
    cases = [{"scores": scores, "markdown": _report("Pilot lines exist [A1].", ""), "verdict": "defer"},
             {"scores": scores, "markdown": _report("Pilot lines exist [A1].", _ROUTE + "\n\n" + no_evidence),
              "verdict": "defer"}]
    _same(cases)
    assert brief_lines(scores, cases[0]["markdown"], verdict="defer")["next"] == "A fallback opportunity."
    assert brief_lines(scores, cases[1]["markdown"], verdict="defer")["next"] == (
        "If the decision is to proceed, the preferred route is: Out-license to a module maker.")


def test_the_scorecard_opportunity_that_stands_in_is_not_called_a_step():
    """With no step in the report, the first opportunity of the scorecard is
    shown under its own kind, on the page and in Python, under any conclusion
    (#1521). A report with a step or a route keeps its kind."""
    scores = {"overall_score": 61.0, "key_opportunities": ["Premium roofs are an early market."]}
    nothing = _report("Pilot lines exist [A1].", "")
    with_step = _report("Pilot lines exist [A1].", "1. **Build a pilot line.** Semi-solid cells first.")
    with_route = _report("Pilot lines exist [A1].", _ROUTE)
    cases = [{"scores": scores, "markdown": nothing, "verdict": verdict}
             for verdict in (None, "go", "defer", "no_go")]
    cases += [{"scores": scores, "markdown": nothing, "verdict": "defer", "lang": "Simplified Chinese"},
              {"scores": scores, "markdown": with_step},
              {"scores": scores, "markdown": with_route, "verdict": "defer"},
              {"scores": {"overall_score": 61.0}, "markdown": nothing}]
    _same(cases)
    kinds = [brief_lines(c["scores"], c["markdown"], verdict=c.get("verdict"), language=c.get("lang"))
             for c in cases]
    assert [k["next_kind"] for k in kinds] == ["opportunity"] * 5 + ["step", "step", "step"]
    assert kinds[0]["next"] == "Premium roofs are an early market."
    assert kinds[-1]["next"] is None


def test_a_deferred_conclusion_reads_a_listed_first_gate():
    """When the gated plan is a list rather than a table, DEFER and NO_GO still
    give the first gate and its evidence, matching on the page and in Python (#1094)."""
    scores = {"overall_score": 61.0, "key_opportunities": ["A fallback opportunity."]}
    en_list = (
        _ROUTE + "\n\n"
        "1. **Gate 1: Technical Validation.**\n"
        "   * *Action:* Run the pilot.\n"
        "   * *Evidence Needed:* Independent cycle-life data over 1,000 cycles. Anything less fails.\n"
    )
    fr_list = (
        _ROUTE + "\n\n"
        "- **Jalon 1 — Qualification de l'actif (avant signature).** Preuves requises : titularité du code.\n"
    )
    es_list = (
        _ROUTE + "\n\n"
        "- **Puerta 0 — Diligencia de evidencia y derechos.** Evidencia requerida: titularidad de las patentes.\n"
    )
    zh_list = (
        _ZH_ROUTE + "\n\n"
        "**第一阶段：技术核实**\n"
        "- 所需证据：第三方测试报告。\n"
    )
    en_no_evidence = (
        _ROUTE + "\n\n"
        "1. **Gate 1: Technical Validation.**\n"
        "   * *Action:* Run the pilot.\n"
    )
    phase_bare = (
        _ROUTE + "\n\n"
        "1. **Phase 1 (2026–2028)**\n"
        "   * Run the pilot.\n"
    )
    de_list = (
        _ROUTE + "\n\n"
        "- **Stufe 1 – Evidenzprüfung vor jeder Pilotfreigabe**\n"
        "- Herstellernachweise beschaffen [M7].\n"
        "- **Messbare Freigabebedingung:** Beide Kriterien sind erfüllt.\n"
        "- **Stufe 2 – Pilotdefinition**\n"
    )
    hi_report = (
        "# Academic Commercialization Assessment: x\n\n"
        "## Executive Summary\n\n"
        "यह तकनीक अस्पताल में पायलट के लिए तैयार है [A1]।\n\n"
        "## 5. व्यावसायीकरण के अवसर और सिफ़ारिशें\n\n"
        "### एकमात्र प्राथमिक व्यावसायीकरण मार्ग\n\n"
        "**प्राथमिक मार्ग:** प्रमाणित उत्पाद की खरीद।[M1]\n\n"
        "### गेटेड कार्ययोजना\n\n"
        "1. **गेट 1—उत्पाद की पहचान सत्यापित करें।**\n"
        "   विक्रेता से अनुमोदन दस्तावेज़ प्राप्त करें।\n"
        "2. **गेट 2—अध्ययन की समीक्षा करें।**\n\n"
        "## References\n\n[A1] A paper. https://example.test/a1\n"
    )
    phase_prose = (
        _ROUTE + "\n\n"
        "**Phase 3 trial data** show promising results. Evidence needed: confirmation.\n"
    )
    expected = [
        (_report("Pilot lines exist [A1].", en_list), "defer", "English",
         "Gate 1: Technical Validation: Independent cycle-life data over 1,000 cycles."),
        (_report("Pilot lines exist [A1].", fr_list), "defer", "English",
         "Jalon 1 — Qualification de l'actif (avant signature): titularité du code."),
        (_report("Pilot lines exist [A1].", es_list), "defer", "English",
         "Puerta 0 — Diligencia de evidencia y derechos: titularidad de las patentes."),
        (_report("该技术已有试点 [A1]。", zh_list), "defer", "Simplified Chinese",
         "第一阶段：技术核实：第三方测试报告。"),
        (_report("Pilot lines exist [A1].", en_no_evidence), "defer", "English",
         "Gate 1: Technical Validation"),
        (_report("Pilot lines exist [A1].", phase_bare), "defer", "English",
         "If the decision is to proceed, the preferred route is: Out-license to a module maker."),
        (_report("Pilot lines exist [A1].", de_list), "defer", "English",
         "Stufe 1 – Evidenzprüfung vor jeder Pilotfreigabe"),
        (hi_report, None, "English", "प्रमाणित उत्पाद की खरीद।"),
        (hi_report, "defer", "English", "गेट 1—उत्पाद की पहचान सत्यापित करें।"),
        (_report("Pilot lines exist [A1].", phase_prose), "defer", "English",
         "If the decision is to proceed, the preferred route is: Out-license to a module maker."),
        (_report("Pilot lines exist [A1].", en_list), None, "English",
         "Out-license to a module maker."),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": lang}
             for markdown, verdict, lang, _ in expected]
    for case, page, (*_, step) in zip(cases, _page(cases), expected, strict=True):
        assert brief_lines(scores, case["markdown"], verdict=case["verdict"], language=case["lang"])["next"] == step
        assert page["next"] == step
    _same(cases)


def test_first_gate_in_japanese_and_chinese_and_the_step_after_a_bold_name():
    """#1587: the brief should name the first gate, even if only its label is bold."""
    scores = {"overall_score": 61.0}
    summary = "試作品は第三者による性能評価を終えた。"
    expected = [
        ("- **フェーズ0：特許調査。** 必要証拠：調査報告書。", "フェーズ0：特許調査：調査報告書。"),
        ("- **ステージ1：特許調査。** 必要証拠：調査報告書。", "ステージ1：特許調査：調査報告書。"),
        ("- **段階1：特許調査。** 必要証拠：調査報告書。", "段階1：特許調査：調査報告書。"),
        ("- **门槛 0：专利检索**", "门槛 0：专利检索"),
        ("- **关口 0（拨款前）：** 完成专利检索。再作决定。", "关口 0（拨款前）：完成专利检索。"),
        ("- **Gate 0:** complete the patent search. Then decide.", "Gate 0: complete the patent search."),
        ("- **Gate 0**: file a patent. Then decide.", "Gate 0: file a patent."),
        ("- **Gate 1: Pilot.** Evidence needed: field data.", "Gate 1: Pilot: field data."),
        ("- **Phase 1 (2026–2028)**", "If the decision is to proceed, the preferred route is: "
         "Out-license to a module maker."),
    ]
    for label in ("门槛", "フェーズ", "ステージ"):
        expected.append((f"- **第 0 {label}：調査**", f"第 0 {label}：調査"))
    for label in ("门槛", "フェーズ", "ステージ", "ゲート"):
        expected.append((f"| {label} | 必要証拠 |\n|---|---|\n| 特許調査 | 調査報告書。 |", "特許調査：調査報告書。"))
    cases = [{"scores": scores, "verdict": "defer", "markdown": _report(
        "本レポートは意思決定支援モードで作成した。" + summary, _ROUTE + "\n\n" + plan)} for plan, _ in expected]
    for case, page, (plan, step) in zip(cases, _page(cases), expected, strict=True):
        pdf = brief_lines(scores, case["markdown"], verdict="defer")
        assert pdf["next"] == page["next"] == step, plan
        assert pdf["summary"] == page["summary"] == summary, plan
    _same(cases)


def test_first_gate_brackets_separators_and_multilingual_names():
    """#1683: keep trailing brackets on bold gate labels, strip separators, and recognize more names."""
    scores = {"overall_score": 55.0}
    fallback = "If the decision is to proceed, the preferred route is: Out-license to a module maker."
    expected = [
        ("- **Phase 1** (2026–2028): Build a pilot line.", "Phase 1 (2026–2028): Build a pilot line."),
        ("- **Phase 1** – Build a pilot line.", "Phase 1: Build a pilot line."),
        ("- **Phase 1 –** Build a pilot line.", "Phase 1: Build a pilot line."),
        ("- **Phase 1** → Build a pilot line.", "Phase 1: Build a pilot line."),
        ("- **Phase 1:** Build a pilot line.", "Phase 1: Build a pilot line."),
        ("- **阶段1**（2026–2028年）：建设中试线。", "阶段1（2026–2028年）：建设中试线。"),
        ("- **Phase 1** (2026–2028)", fallback),
        ("- **Phase 1** (2026–2028)\n  - Evidence needed: independent pilot data.",
         "Phase 1 (2026–2028): independent pilot data."),
        ("- **Milestone 1:** Validate pilot yield.", "Milestone 1: Validate pilot yield."),
        ("- **Meilenstein 1:** Pilotanlage aufbauen.", "Meilenstein 1: Pilotanlage aufbauen."),
        ("- **Hito 1:** Construir línea piloto.", "Hito 1: Construir línea piloto."),
        ("- **Marco 1:** Construir linha piloto.", "Marco 1: Construir linha piloto."),
        ("- **Этап 1:** Построить пилотную линию.", "Этап 1: Построить пилотную линию."),
        ("- **المرحلة 1:** بناء خط تجريبي.", "المرحلة 1: بناء خط تجريبي."),
        ("- **1단계:** 파일럿 라인 구축.", "1단계: 파일럿 라인 구축."),
        ("- **里程碑1：** 建设中试线。", "里程碑1：建设中试线。"),
        ("- **Milestone 1** (Q1–Q2) — Validate pilot yield.", "Milestone 1 (Q1–Q2): Validate pilot yield."),
        ("- **1단계** (2026–2028): 파일럿 라인 구축.", "1단계 (2026–2028): 파일럿 라인 구축."),
        ("- **Gate 1:** –20 °C cold start is shown.", "Gate 1: –20 °C cold start is shown."),
        ("- **Gate 1:** -20 °C cold start is shown.", "Gate 1: -20 °C cold start is shown."),
        ("- **ЭТАП 1:** Построить линию.", "ЭТАП 1: Построить линию."),
        ("- **Phase 1** (Build a pilot line).", fallback),
    ]
    cases = [{"scores": scores, "verdict": "defer", "markdown": _report("Pilot lines exist [A1].", _ROUTE + "\n\n" + plan)}
             for plan, _ in expected]
    for case, page, (plan, step) in zip(cases, _page(cases), expected, strict=True):
        pdf = brief_lines(scores, case["markdown"], verdict="defer")
        assert pdf["next"] == page["next"] == step, plan
    _same(cases)


def test_a_scorecard_without_risks_or_opportunities():
    _same([
        {"scores": {"overall_score": 50, "key_risks": [], "key_opportunities": []}, "markdown": _report("", "")},
        {"scores": {"overall_score": 50, "key_risks": "not a list"}, "markdown": _report("A line [A1].", "")},
        {"scores": {"overall_score": 50, "key_risks": ["   "], "key_opportunities": ["  An opportunity. "]},
         "markdown": _report("A line [A1].", "")},
    ])


def test_the_grade_thresholds_are_result_js_s():
    """One set of thresholds, so the PDF and the page never grade a run differently."""
    source = (_ROOT / "web/static/js/result.js").read_text(encoding="utf-8")
    body = re.search(r"export function band\(score\) \{(.+?)\n\}", source, re.DOTALL).group(1)
    page = [(float(floor), name) for floor, name in re.findall(r"score >= (\d+)\) return \{ name: t\(\"band_(\w+)\"", body)]
    assert tuple(page) == tuple((float(f), n) for f, n in BAND_THRESHOLDS)
    assert 'name: t("band_nascent")' in body


@pytest.mark.parametrize(("score", "name"), [
    (100, "strong"), (70, "strong"), (69.9, "moderate"), (55, "moderate"), (54.9, "early"),
    (40, "early"), (39.9, "nascent"), (0, "nascent"),
])
def test_band(score, name):
    assert band(score) == name


def test_the_page_grades_the_same_scores_alike():
    scores = [100, 70, 69.9, 55, 54.9, 40, 39.9, 0]
    pages = _page([{"scores": {"overall_score": s}, "markdown": ""} for s in scores])
    english = {"strong": "Strong", "moderate": "Moderate", "early": "Early", "nascent": "Nascent"}
    assert [page["band"] for page in pages] == [english[band(s)] for s in scores]


def test_sentences_of_keeps_a_decimal_and_drops_citations():
    assert sentences_of("It rose to 33.9% [A1, A2]. Then it fell (M3).") == ["It rose to 33.9%.", "Then it fell."]


# #1040: excerpts of two live reports (2026-12-14), a Chinese one concluding
# DEFER and a Japanese one on a Chinese topic, shortened.
_ZH_DEFER_REPORT = """# 学术成果商业化评估：血液外泌体检测
## 执行摘要
本评估针对血液外泌体检测用于胰腺癌早筛。现有证据支持继续尽调，但尚不足以支持投资。
## 5. 商业化机遇与建议
### 5.1 评估模式与决策责任
评估模式：决策支持。
### 5.2 唯一主要商业化路线
**主要路线：以自研外泌体蛋白标志物试剂盒为核心，围绕中国高风险人群辅助早期检测开展产品化、前瞻性临床验证和 NMPA 注册，并以临床中心及具备质量体系的医学实验室作为主要验证与未来交付节点。**
### 5.3 分阶段行动计划与决策门槛
| 阶段 | 必要工作与所需证据 | 决策标准及性质 | 停止或终止条件 |
|---|---|---|---|
| 第一阶段：投资前技术与数据尽调 | 获取 300 例回顾性验证的完整方案、样本流转和原始结果。当前证据库没有这些信息。 | 分析师建议，需投资人确认。 | 若原始数据不可获得，则停止。 |
## 证据局限性
略。
"""
_JA_REPORT = """# 学术成果商业化评估：産業用ロボット向けハーモニック減速機の国産化
## 执行摘要
本報告は、産業用ロボット向けハーモニック減速機の国産化に関する検証済みエビデンスを統合したオリエンテーション評価である。学術エビデンスには本テーマを直接扱う資料がなく、特許エビデンスも無関係な1件のみであるため、国別の製造成熟度を確定的に評価することはできない[A1, A2][P1]。
## 5. 商业化机遇与建议
**評価モード：オリエンテーション。** 本節は、特定の投資家、大学、製造企業、政策機関に対する最終投資判断ではなく、証拠に連結した事業化論点の整理である。
### 主たる事業化ルート
主たるルートは、**国内ロボットOEMとの共同開発・共同検証を通じ、協働ロボットおよび輸出市場向け軸への設計採用を目指すこと**である。
### 証拠ゲート付き行動計画
| 段階 | 必要な証拠と行動 | 通過基準の性質 | 停止・見送り条件 |
|---|---|---|---|
| 1. 一次情報確認 | 688017の取引所開示を用いて、企業同一性、出荷台数、平均価格を照合する[M4][M7] | 数値の照合完了を通過条件とする | 主要数値を確認できない場合、停止する |
## 证据局限性
略。
"""


def test_chinese_and_japanese_gate_tables_routes_and_report_sentences_are_found():
    """#1040: the gate table's evidence column was missed when its header did
    not start with "所需证据" (or was Japanese), the route kept its "主要路线："
    label, and the Japanese "本報告は…" and "評価モード：…" were taken as the
    summary and the first step."""
    scores = {"overall_score": 50.0}
    route_zh = ("以自研外泌体蛋白标志物试剂盒为核心，围绕中国高风险人群辅助早期检测开展产品化、前瞻性临床验证和 "
                "NMPA 注册，并以临床中心及具备质量体系的医学实验室作为主要验证与未来交付节点。")
    summary_ja = ("学術エビデンスには本テーマを直接扱う資料がなく、特許エビデンスも無関係な1件のみであるため、"
                  "国別の製造成熟度を確定的に評価することはできない。")
    route_ja = "国内ロボットOEMとの共同開発・共同検証を通じ、協働ロボットおよび輸出市場向け軸への設計採用を目指すことである。"
    gate_ja = "1. 一次情報確認：688017の取引所開示を用いて、企業同一性、出荷台数、平均価格を照合する"
    japanese_headings = _JA_REPORT.replace("## 执行摘要", "## エグゼクティブサマリー").replace(
        "## 5. 商业化机遇与建议", "## 5. 商業化の機会と推奨事項")
    expected = [
        (_ZH_DEFER_REPORT, "defer", None,
         "第一阶段：投资前技术与数据尽调：获取 300 例回顾性验证的完整方案、样本流转和原始结果。当前证据库没有这些信息。"),
        (_ZH_DEFER_REPORT, None, None, route_zh),
        (_JA_REPORT, None, summary_ja, route_ja),
        (_JA_REPORT, "defer", summary_ja, gate_ja),
        (japanese_headings, None, summary_ja, route_ja),
        (japanese_headings, "defer", summary_ja, gate_ja),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict} for markdown, verdict, _, _ in expected]
    for case, page, (_, _, summary, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=case["verdict"])
        assert ours["next"] == step and page["next"] == step
        if summary:
            assert ours["summary"] == summary and page["summary"] == summary
    _same(cases)


# #1316: a made-up report as one would be written in Taiwan, under
# HEADING_TRANSLATIONS' headings.
_TW_REPORT = """# 學術成果商業化評估：可降解鎂合金骨釘
## 執行摘要
**評估模式：** 決策支援。

本報告彙整八篇論文與四件專利。需要說明的是，本報告以決策支援模式撰寫。該技術已完成動物實驗，但量產品質仍缺乏佐證 [A1]。
## 5. 商業化機會與建議
### 5.1 評估模式與決策者
評估模式：決策支援。

- **決策者：** 技術移轉辦公室。
### 5.2 唯一主要商業化路線
**主要路線：授權給骨科器材廠商，由廠商負責查驗登記 [P1]。**
### 5.3 分階段行動計畫
| 階段 | 必要工作與所需證據 | 通過標準 |
|---|---|---|
| 第一階段：資料查核 | 取得完整的動物實驗資料與軟體驗證紀錄 [A2]。目前沒有這些資料。 | 由決策者確認 |
## 證據侷限性
- 只有八篇論文，且僅讀取摘要 [A1]。
"""


def test_a_traditional_chinese_report_gives_its_summary_route_and_first_gate():
    """#1316: the rules knew only Simplified words, so the scope line stood as
    the summary and the scorecard's opportunity as the first step."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    summary = "該技術已完成動物實驗，但量產品質仍缺乏佐證。"
    route = "授權給骨科器材廠商，由廠商負責查驗登記。"
    gate = "第一階段：資料查核：取得完整的動物實驗資料與軟體驗證紀錄。目前沒有這些資料。"
    ungated = _TW_REPORT[:_TW_REPORT.index("### 5.3")] + _TW_REPORT[_TW_REPORT.index("## 證據"):]
    expected = [(_TW_REPORT, None, route, "route"), (_TW_REPORT, "go", route, "route"),
                (_TW_REPORT, "defer", gate, "gate"), (_TW_REPORT, "no_go", gate, "gate"),
                (_TW_REPORT.replace("商業化機會與建議", "商業化機遇與建議"), "defer", gate, "gate"),
                (ungated, "defer", "If the decision is to proceed, the preferred route is: " + route, "step")]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict} for markdown, verdict, _, _ in expected]
    for case, page, (_, verdict, step, kind) in zip(cases, _page(cases), expected, strict=True):
        for lines in (brief_lines(scores, case["markdown"], verdict=verdict), page):
            assert (lines["summary"], lines["next"], lines["next_kind"]) == (summary, step, kind)
    _same(cases)
    # The PDF says whose route it is in the report's language; the page, in the reader's.
    assert brief_lines(scores, ungated, verdict="defer", language="Traditional Chinese")["next"] == (
        "如果決定推進，首選路線是：" + route)


def test_each_traditional_chinese_wording_is_read_as_its_simplified_one_is():
    """#1316: every word the rules know in Traditional Chinese, on the page and in Python."""
    license_it, step = "授權給骨科器材廠商。", "- 與骨科器材廠商洽談授權 [A1]。"
    talks = "與骨科器材廠商洽談授權。"
    steps = [(f"**{label}：** 授權給骨科器材廠商 [A1]。", None, license_it)
             for label in ("首選路線", "首要路徑", "主要途徑", "主導路線", "主路線", "唯一主要路線",
                           "首選商業化路線", "首選商品化路徑", "主要事業化途徑", "建議")]
    steps += [(f"**{label}**\n\n授權給骨科器材廠商 [A1]。", None, license_it)
              for label in ("首選商業化路線", "主要商品化路徑", "主要事業化途徑")]
    steps += [("### 5.2 首選路徑\n\n授權給骨科器材廠商 [A1]。", None, license_it),
              ("### 首選路徑：授權給骨科器材廠商。", None, license_it)]
    # What the section says about itself is passed over; a step for the decision maker is a step.
    steps += [(f"- **{label}：** 技術移轉辦公室。\n{step}", None, talks)
              for label in ("評估模式", "決策主體", "決策所有者", "決策負責人", "決策責任人", "決策背景", "決策情境",
                            "決策者", "責任決策者", "負責決策人", "證據基礎", "推薦理由", "建議理由")]
    steps += [("- 決策者應先取得授權 [A1]。", None, "決策者應先取得授權。")]
    steps += [(f"**{title}**\n\n- 已有三家廠商投入。", None, title)
              for title in ("機會一：無鉛鈣鈦礦", "機遇 2：無鉛鈣鈦礦", "路徑一：無鉛鈣鈦礦", "途徑一：無鉛鈣鈦礦")]
    steps += [(f"| {gate} | {evidence} |\n|---|---|\n| 資料查核 | 第三方測試報告 [A5] |", "defer", "資料查核：第三方測試報告")
              for gate, evidence in (("階段", "所需證據"), ("門控", "所需佐證"), ("關口", "證據需求"),
                                     ("關卡", "必要工作與所需證據"))]
    steps += [(f"**{name}：技術查證**\n- {evidence}：第三方測試報告。", "no_go", f"{name}：技術查證：第三方測試報告。")
              for name, evidence in (("第一階段", "所需證據"), ("第二關", "所需佐證"), ("第 1 關口", "證據需求"),
                                     ("第一關卡", "所需證據"), ("階段一", "所需證據"), ("門控 1", "所需證據"),
                                     ("關口 1", "所需證據"), ("關卡 1", "所需證據"))]
    steps += [(f"**首選路線：** {route} [A1]。", "defer", f"{route}。")
              for route in ("暫不投入量產", "暫緩投資", "切勿投入量產", "放棄此路線", "終止試產", "拒絕追加投資")]
    steps += [(f"**首選路線：** {route} [A1]。", "defer",
               f"If the decision is to proceed, the preferred route is: {route}。")
              for route in ("不僅授權，也提供技術支援", "不單提供樣品，也提供資料")]

    finding = "該技術已完成動物實驗。"
    summaries = [(f"{sentence}{finding}", finding) for sentence in (
        "本報告彙整八篇論文。", "本報告書彙整八篇論文。", "本評估彙整八篇論文。", "本報告彙整論文。評估模式為方向性評估。",
        "需要明確的是，資料有限。", "需要說明的是，資料有限。", "需要釐清的是，資料有限。",
        "就鎂合金骨釘而言，本報告採決策支援模式。", "就鎂合金骨釘而言，本報告採決策支持模式。",
        "就鎂合金骨釘而言，本報告採導向模式。", "就鎂合金骨釘而言，本報告採方向性模式。",
        "評估對象為骨釘（上述決策背景為委託方提供的未經核實資料）。",
        "評估對象為骨釘（上述決策情境為委托方提供的未經查證數據）。",
        "門檻如下：已核准的成功標準為良率九成。", "門檻如下：已批准的成功標準為良率九成。",
        "評估對象為骨釘，決策方為廠商，決策事項為是否授權。", "評估對象為骨釘，決策者為廠商，決策期限為六月。")]
    summaries += [(f"{sentence}後續再談授權。", sentence) for sentence in (
        "決策期限為六月，屆時須完成動物實驗。", "如本報告引用的資料所示，良率已達九成。",
        # Japanese, which shares these characters, is read as before.
        "本報告で扱う技術は動物実験を完了した。", "本報告書の対象技術は動物実験を完了した。")]

    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    cases = [{"scores": scores, "markdown": _report("Pilot lines exist.", text), "verdict": verdict}
             for text, verdict, _ in steps]
    cases += [{"scores": scores, "markdown": _report(text), "verdict": None} for text, _ in summaries]
    want = [("next", line) for *_, line in steps] + [("summary", line) for _, line in summaries]
    for case, page, (field, line) in zip(cases, _page(cases), want, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=case["verdict"])
        assert (ours[field], page[field]) == (line, line), case["markdown"]


def test_spanish_french_and_japanese_routes_are_found_without_their_labels():
    """#1093: Spanish and French section 5 headings and route labels are read,
    and Japanese 主ルートは、 is stripped before the route text."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    es_report = (
        "# Evaluación de comercialización académica: x\n\n"
        "## 5. Oportunidades de comercialización y recomendaciones\n\n"
        "**Modo de evaluación:** Orientación.\n\n"
        "**Ruta primaria de comercialización (una).** La ruta primaria propuesta es licenciar el módulo.\n"
    )
    es_principal = (
        "# Evaluación de comercialización académica: x\n\n"
        "## 5. Oportunidades de comercialización y recomendaciones\n\n"
        "**Ruta principal:** Licenciar el módulo a fabricantes europeos.\n"
    )
    fr_report = (
        "# Évaluation de commercialisation académique : x\n\n"
        "## 5. Opportunités de commercialisation et recommandations\n\n"
        "**Mode d'évaluation :** Orientation.\n\n"
        "**Voie de commercialisation principale recommandée.** La voie proposée est une licence non exclusive.\n"
    )
    fr_alt = (
        "# Évaluation de commercialisation académique : x\n\n"
        "## 5. Opportunités de commercialisation et recommandations\n\n"
        "**Voie principale de commercialisation :** Partenariat industriel avec un équipementier.\n"
    )
    ja_report = (
        "# 学術成果商業化評価：x\n\n"
        "## 5. 商業化の機会と推奨事項\n\n"
        "**評価モード：意思決定支援。**\n\n"
        "**主ルートは、自社でワクチン製品を開発するルートである。**\n"
    )
    expected = [
        (es_report, None, "English", "La ruta primaria propuesta es licenciar el módulo."),
        (es_principal, None, "English", "Licenciar el módulo a fabricantes europeos."),
        (fr_report, None, "English", "La voie proposée est une licence non exclusive."),
        (fr_alt, None, "English", "Partenariat industriel avec un équipementier."),
        (ja_report, None, "English", "自社でワクチン製品を開発するルートである。"),
        (ja_report, "defer", "English",
         "If the decision is to proceed, the preferred route is: 自社でワクチン製品を開発するルートである。"),
        (ja_report, "defer", "Simplified Chinese",
         "如果决定推进，首选路线是：自社でワクチン製品を開発するルートである。"),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": lang}
             for markdown, verdict, lang, _ in expected]
    for case, page, (_, _, _, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=case["verdict"], language=case["lang"])
        assert ours["next"] == step and page["next"] == step
    _same(cases)


# #1076: a Korean and a German report written under HEADING_TRANSLATIONS'
# headings, with the lines quoted in the issue, and the Chinese 5.1 route.
_KO_REPORT = """# 학술 성과 상업화 평가: 고체 전해질
## 요약
본 보고서는 의사결정 맥락이 없는 오리엔테이션 평가이다. 현재 증거는 실험실 수준의 성능을 보여 주지만 양산 데이터는 없다.
## 5. 상업화 기회 및 권장 사항
**평가 방식:** 의사결정 지원.

**책임 의사결정자:** 기술이전 사무소.
### 5.2 유일한 주 상업화 경로
배터리 제조사와의 공동 개발 계약을 통해 파일럿 라인에서 전해질을 검증한다.
### 5.3 증거 기반 실행 계획
| 단계 | 필요한 증거와 활동 | 판단 기준 | 중단 조건 |
|---|---|---|---|
| 1. 자산·권리 확정 | 특허 출원인과 발명자 지분을 확인한다. | 분석가 제안 | 권리가 불명확하면 중단한다. |
## 증거의 한계
- 시장 자료가 부족하다.
"""
_DE_REPORT = """# Bewertung der Kommerzialisierung akademischer Forschung: Festelektrolyt
## Zusammenfassung
Dieser Bericht ist eine Orientierungsbewertung ohne Entscheidungskontext. Die vorliegende Evidenz zeigt eine frühe Laborreife mit zwei Patentfamilien.
## 5. Kommerzialisierungschancen und Empfehlungen
**Bewertungsmodus:** Orientierung.

**Verantwortlicher Entscheidungsträger:** Transferstelle der Universität.

**Primärer Kommerzialisierungsweg:** Lizenzierung an einen Hersteller von Leistungselektronik.
### 5.3 Evidenzbasierter Aktionsplan
| Phase | Benötigte Evidenz und Aktivitäten | Entscheidungskriterium | Abbruchbedingung |
|---|---|---|---|
| 1. Evidenz- und Rechteprüfung | Patentstatus und Erfinderanteile klären. | Vorschlag des Analysten | Abbruch bei unklaren Rechten. |
## Grenzen der Evidenz
- Marktdaten fehlen.
"""
_ZH_SOLE_ROUTE = """# 学术成果商业化评估：电池回收
## 执行摘要
现有证据显示该工艺已完成实验室验证，但尚无中试数据。
## 5. 商业化机遇与建议
**责任决策人：技术转移办公室。**
### 5.1 唯一主要商业化路径
以非独占许可方式将工艺授权给国内电池回收企业，并由技术转移办公室牵头开展中试验证。
## 证据局限性
略。
"""


def test_korean_and_german_reports_give_their_summary_route_and_first_gate():
    """#1076: Korean and German reports had no summary line, and the first
    opportunity stood in for the first step; a Chinese route under
    "唯一主要商业化路径" gave its 责任决策人 line as the step."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    summary_ko = "현재 증거는 실험실 수준의 성능을 보여 주지만 양산 데이터는 없다."
    route_ko = "배터리 제조사와의 공동 개발 계약을 통해 파일럿 라인에서 전해질을 검증한다."
    summary_de = "Die vorliegende Evidenz zeigt eine frühe Laborreife mit zwei Patentfamilien."
    route_de = "Lizenzierung an einen Hersteller von Leistungselektronik."
    route_zh = "以非独占许可方式将工艺授权给国内电池回收企业，并由技术转移办公室牵头开展中试验证。"
    expected = [
        (_KO_REPORT, None, "Korean", summary_ko, route_ko),
        (_KO_REPORT, "defer", "Korean", summary_ko, "1. 자산·권리 확정: 특허 출원인과 발명자 지분을 확인한다."),
        (_DE_REPORT, None, "German", summary_de, route_de),
        (_DE_REPORT, "defer", "German", summary_de,
         "1. Evidenz- und Rechteprüfung: Patentstatus und Erfinderanteile klären."),
        (_ZH_SOLE_ROUTE, "defer", "Simplified Chinese", None, "如果决定推进，首选路线是：" + route_zh),
        # With no route label, the mode and owner lines are passed over for the next item.
        (_KO_REPORT.replace("### 5.2 유일한 주 상업화 경로\n", "### 5.2 권장 사항\n1. "), None, "Korean", summary_ko, route_ko),
        (_DE_REPORT.replace("**Primärer Kommerzialisierungsweg:** ", "1. "), None, "German", summary_de, route_de),
        # With no route heading, the 责任决策人 line is a section note, not the step.
        (_ZH_SOLE_ROUTE.replace("### 5.1 唯一主要商业化路径\n", "### 5.1 行动建议\n1. "), None,
         "Simplified Chinese", None, route_zh),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": lang}
             for markdown, verdict, lang, _, _ in expected]
    for case, page, (_, verdict, _, summary, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict, language=case["lang"])
        assert ours["next"] == step and page["next"] == step, ours["next"]
        if summary:
            assert ours["summary"] == summary and page["summary"] == summary, ours["summary"]
    _same(cases)


def test_french_and_korean_reports_give_their_summary_route_and_first_gate():
    """#1161: French report context displaced the finding, and French and
    Korean route labels left the assessment mode as the first step."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    fr_report = (
        "# Évaluation de commercialisation académique : thérapie\n\n"
        "## Résumé exécutif\n\n"
        "Cette évaluation porte sur la décision de lancer ou non un programme pilote. "
        "Le contexte décisionnel précise que le centre achèterait un produit autorisé.\n\n"
        "Le socle clinique est solide pour établir que la thérapie est utilisable [A1].\n\n"
        "## 5. Opportunités de commercialisation et recommandations\n\n"
        "**Mode d’évaluation : aide à la décision.** L’analyse répond à la décision de lancer le pilote.\n\n"
        "**Voie principale de commercialisation et de mise en œuvre : un programme pilote hospitalier conditionnel.** "
        "Cette voie est préférée [A1].\n"
    )
    ko_report = """# 학술 성과 상업화 평가: 파일럿 셀
## 요약
파일럿 셀의 적합성은 추가 검증이 필요하다.
## 5. 상업화 기회 및 권장 사항
**평가 모드: 의사결정 지원.** 본 절은 파일럿 도입 여부를 다룬다.

**단일 주요 상업화 경로.** 주요 경로는 독립형 파일럿 셀을 구매하여 검증하는 방식이다[M2].

| 단계 | 필요한 증거와 활동 | 의사결정 기준 |
|---|---|---|
| 0. 도입 전 적합성 확인 | 대상 제품의 나사 종류를 기록한다[A4]. | 책임자 승인 |
"""
    summary_fr = "Le socle clinique est solide pour établir que la thérapie est utilisable."
    summary_ko = "파일럿 셀의 적합성은 추가 검증이 필요하다."
    expected = [
        (fr_report, None, "English", summary_fr, "Un programme pilote hospitalier conditionnel."),
        (ko_report, None, "Korean", summary_ko, "주요 경로는 독립형 파일럿 셀을 구매하여 검증하는 방식이다."),
        (ko_report, "defer", "Korean", summary_ko, "0. 도입 전 적합성 확인: 대상 제품의 나사 종류를 기록한다."),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": lang}
             for markdown, verdict, lang, _, _ in expected]
    for case, page, (_, verdict, _, summary, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict, language=case["lang"])
        assert ours["summary"] == page["summary"] == summary
        assert ours["next"] == page["next"] == step
    _same(cases)


def test_every_translated_summary_heading_is_read():
    """#1076: the summary under each language's heading from
    HEADING_TRANSLATIONS is the brief's summary, on the page and in the PDF."""
    from academic_agent.report_display import HEADING_TRANSLATIONS

    scores = {"overall_score": 50.0}
    finding = "The incumbent device is already sold in three markets."
    cases = []
    for language, headings in HEADING_TRANSLATIONS.items():
        title, summary, *_, opportunities, limits, references = headings
        cases.append({"scores": scores, "lang": language, "markdown": (
            f"{title} x\n\n{summary}\n\n{finding}\n\n{opportunities}\n\n{limits}\n\n- Sparse.\n\n{references}\n")})
    for case, page in zip(cases, _page(cases), strict=True):
        ours = brief_lines(scores, case["markdown"], language=case["lang"])
        assert ours["summary"] == finding and page["summary"] == finding, case["lang"]
    _same(cases)


# #1143: a Portuguese report under HEADING_TRANSLATIONS' headings, with the
# route label and the gate table the issue quotes from the live site.
_PT_REPORT = """# Avaliação da comercialização da pesquisa acadêmica: baterias residenciais
## Resumo executivo
As evidências atuais mostram desempenho de laboratório, mas ainda não há dados de produção.
## 5. Oportunidades de comercialização e recomendações
**Rota primária única proposta:** atuar como integrador do sistema [M1].
### 5.2 Plano de ação
| Etapa | Evidência e trabalho necessários | Critério de passagem |
|---|---|---|
| **Porta 1 — verificação dos critérios** | Levantar fornecedores e certificados | Critérios comprovados |
## Limitações das evidências
- Faltam dados de mercado.
"""


def test_a_portuguese_report_gives_its_route_and_first_gate():
    """#1143: a Portuguese report's section 5 was not read, so the scorecard's
    first opportunity stood in for the route and for the first gate."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    summary = "As evidências atuais mostram desempenho de laboratório, mas ainda não há dados de produção."
    route = "Atuar como integrador do sistema."
    gate = "Porta 1 — verificação dos critérios: Levantar fornecedores e certificados"
    expected = [
        (_PT_REPORT, None, route),
        (_PT_REPORT, "defer", gate),
        (_PT_REPORT, "no_go", gate),
        # The other wording the label allows, as the Spanish "ruta principal de comercialización".
        (_PT_REPORT.replace("Rota primária única proposta", "Rota principal de comercialização"), None, route),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": "Portuguese"}
             for markdown, verdict, _ in expected]
    for case, page, (_, verdict, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict, language=case["lang"])
        assert ours["next"] == step and page["next"] == step, (ours["next"], page["next"])
        assert ours["summary"] == summary and page["summary"] == summary, ours["summary"]
    _same(cases)


# #1134: a Russian and an Arabic report under HEADING_TRANSLATIONS' headings,
# with the mode lines, route labels and gate table the issue quotes.
_RU_REPORT = """# Оценка коммерциализации академических исследований: токамак
## Краткое резюме
**Режим оценки: decision support.** Предмет решения — инвестировать или нет.

Доказательная база характеризует технологию как предкоммерческую.
## 5. Возможности коммерциализации и рекомендации
**Режим оценки:** поддержка решения.
### 5.2. Единственный основной маршрут коммерциализации
**Основной маршрут: поэтапная демонстрация собственной установки.**
### 5.3. План действий
| Этап | Необходимые доказательства | Критерий перехода |
|---|---|---|
| 0. Проверка актива | Полный пакет конструкции магнита | Пакет получен |
## Ограничения доказательной базы
- Нет рыночных данных.
"""
_AR_REPORT = """# تقييم تسويق البحث الأكاديمي: أنظمة التحكم
## الملخص التنفيذي
تُظهر الأدلة الحالية أداءً مخبريًا دون بيانات إنتاج.
## 5. فرص التسويق التجاري والتوصيات
**نمط التقييم:** هذا التقييم موجّه.

**المسار التجاري الرئيسي المقترح:** يُقترح ترخيص أنظمة التحكم الذكية.
## حدود الأدلة
- لا توجد بيانات سوقية.
"""


def test_russian_and_arabic_reports_give_their_summary_route_and_first_gate():
    """#1134: Russian and Arabic section 5 headings, route labels, gate
    columns and mode lines were not read, so the mode line was the summary and
    the scorecard's first opportunity stood in for the first step."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    summary_ru = "Доказательная база характеризует технологию как предкоммерческую."
    expected = [
        (_RU_REPORT, None, "Russian", summary_ru, "Поэтапная демонстрация собственной установки."),
        (_RU_REPORT, "defer", "Russian", summary_ru, "0. Проверка актива: Полный пакет конструкции магнита"),
        # The heading alone names the route; the text under it is the step.
        (_RU_REPORT.replace("**Основной маршрут: поэтапная", "Поэтапная").replace("установки.**", "установки."),
         None, "Russian", summary_ru, "Поэтапная демонстрация собственной установки."),
        (_AR_REPORT, None, "Arabic", "تُظهر الأدلة الحالية أداءً مخبريًا دون بيانات إنتاج.",
         "يُقترح ترخيص أنظمة التحكم الذكية."),
        (_AR_REPORT.replace("المسار التجاري الرئيسي المقترح", "المسار الرئيسي"), None, "Arabic", None,
         "يُقترح ترخيص أنظمة التحكم الذكية."),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": lang}
             for markdown, verdict, lang, _, _ in expected]
    for case, page, (_, verdict, _, summary, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict, language=case["lang"])
        assert ours["next"] == step and page["next"] == step, (ours["next"], page["next"])
        if summary:
            assert ours["summary"] == summary and page["summary"] == summary, (ours["summary"], page["summary"])
    _same(cases)


def test_french_spanish_and_hindi_lines_about_the_report_are_not_in_the_brief():
    """#1731: the brief gave the size of the corpus and "assessment mode" as its two lines."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    french = "La maturité de la thérapie anti-CD19 est élevée: deux produits sont autorisés."
    spanish = "La célula alcanzó una eficiencia del 24,1 %."
    hindi = "साक्ष्य-आधार का सार यह है कि तकनीक प्रारंभिक चरण में है।"
    hindi_route = "प्राथमिक व्यावसायीकरण मार्ग है — सेल निर्माता को लाइसेंस देना।"
    vitreous = "Le corpus vitré du patient est accessible par injection."
    expected = [
        ("Le corpus validé compte 24 enregistrements: huit publications académiques, huit brevets. " + french,
         "**Itinéraire de commercialisation principal (unique): adoption hospitalière d'un produit autorisé.**",
         french, "Adoption hospitalière d'un produit autorisé."),
        ("LE CORPUS ÉTUDIÉ réunit huit brevets. " + french,
         "**Itinéraire principal :** adoption hospitalière d'un produit autorisé.",
         french, "Adoption hospitalière d'un produit autorisé."),
        ("Ninguna de las tres bases contiene datos de campo. " + spanish, "**Ruta principal:** licencia al fabricante.",
         spanish, "Licencia al fabricante."),
        ("आकलन का प्रकार निर्णय-सहायता (निर्णय सहायता) है, और निर्णय-मालिक निवेशक है।\n\n" + hindi,
         "- **आकलन प्रकार।** निर्णय-सहायता।\n- **जिम्मेदार निर्णय-मालिक।** निवेशक।\n- " + hindi_route,
         hindi, hindi_route),
        ("जिम्मेदार निर्णय-मालिक निवेशक है।\n\n" + hindi, "**प्राथमिक मार्ग।** सेल निर्माता को लाइसेंस देना।",
         hindi, "सेल निर्माता को लाइसेंस देना।"),
        (vitreous, "**Itinéraire principal:** licence au fabricant.", vitreous, "Licence au fabricant."),
    ]
    cases = [{"scores": scores, "markdown": _report(summary, step)} for summary, step, _, _ in expected]
    for case, page, (_, _, summary, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"])
        assert (ours["summary"], ours["next"]) == (summary, step)
        assert (page["summary"], page["next"]) == (summary, step)
    _same(cases)


def test_a_spanish_and_an_arabic_section_that_open_with_mode_and_owner_give_the_route_or_the_gate():
    """#1773: "Modo de evaluación", "Propietario de la decisión" and "مالك القرار"
    were the first step, and "البوابة 1" was not read as a gate."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    spanish = (
        "## 5. Oportunidades de comercialización y recomendaciones\n\n"
        "**Modo de evaluación:** apoyo a la decisión.\n\n"
        "**Propietario de la decisión:** la oficina de transferencia.\n\n"
        "**Ruta de comercialización primaria (única):** licenciar el sensor a un fabricante.\n\n"
        "- **Puerta 1 — Evidencia de campo:** ensayo en dos parcelas.\n"
    )
    spanish_gate = "Puerta 1 — Evidencia de campo: ensayo en dos parcelas."
    route = "Licenciar el sensor a un fabricante."
    arabic = (
        "## 5. فرص التسويق التجاري والتوصيات\n\n"
        "**مالك القرار:** مكتب نقل التقنية.\n\n"
        "**المسار التجاري الأساسي الواحد:** ترخيص المستشعر لشركة مصنّعة.\n\n"
        "- **البوابة 1 — أدلة ميدانية:** اختبار في موقعين.\n"
    )
    arabic_gate = "البوابة 1 — أدلة ميدانية: اختبار في موقعين."
    arabic_route = "ترخيص المستشعر لشركة مصنّعة."
    expected = [(spanish, None, route), (spanish, "defer", spanish_gate),
                (arabic, None, arabic_route), (arabic, "defer", arabic_gate)]
    expected += [(spanish.replace("Propietario de la decisión", owner), None, route)
                 for owner in ("Responsable de la decisión", "Titular responsable de la decisión")]
    expected += [(spanish.replace("comercialización primaria (única)", "comercialización principal"), None, route)]
    expected += [(arabic.replace("الأساسي الواحد", name), None, arabic_route)
                 for name in ("الأساسي", "الرئيسي الواحد", "الأساسي المقترح")]
    # Without a route or a gate the introductions alone are not a step.
    intro = "\n\n".join(spanish.split("\n\n")[:3])
    expected += [(intro, None, "Fallback opportunity")]
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict} for markdown, verdict, _ in expected]
    for case, page, (_, verdict, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict)
        assert (ours["next"], page["next"]) == (step, step)
    _same(cases)


def test_a_gate_named_with_a_letter_is_the_first_step():
    """#1825: a Korean report named its gates "게이트 A", so its route was shown instead."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    korean = (
        "## 5. 상업화 기회 및 권장 사항\n\n"
        "결론: DEFER.\n\n"
        "**상업화 경로:** 기존 공급업체에서 설비 전체를 구매한다.\n\n"
        "- **게이트 A — 사업주체 승인 기준 1**: 처리 비용을 확인한다.\n"
        "- **게이트 B — 사업주체 승인 기준 2**: 운전 기록을 확인한다.\n"
    )
    gate = "게이트 A — 사업주체 승인 기준 1: 처리 비용을 확인한다."
    english = (
        "## 5. Commercialization Opportunities & Recommendations\n\n"
        "**Primary route:** License the coating to a pump maker.\n\n"
        "- **{}**: run one field test.\n"
    )
    route = "If the decision is to proceed, the preferred route is: License the coating to a pump maker."
    assert find_verdict(korean)["verdict"] == "defer"
    expected = [
        (korean, gate),
        (korean.replace("게이트 A", "게이트 1"), gate.replace("A", "1")),
        (korean.replace("게이트 A", "게이트A"), gate.replace(" A", "A")),
        (english.format("Gate B — field data"), "Gate B — field data: run one field test."),
        # A letter alone is a bare label, which takes its step from the line.
        (english.format("Phase A"), "Phase A: run one field test."),
        (english.format("阶段A"), "阶段A：run one field test."),
        # A word that starts with such a letter, or ends in one, is no gate.
        *((english.format(name), route) for name in (
            "Gate Automation", "Phase Change Materials", "Stage Design — field data", "Staged", "Gated", "Phased")),
    ]
    cases = [{"scores": scores, "markdown": markdown, "verdict": "defer"} for markdown, _ in expected]
    for case, page, (_, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict="defer")
        assert (ours["next"], page["next"]) == (step, step)
    _same(cases)


def test_a_sentence_that_repeats_the_input_gives_way_to_the_first_cited_one():
    """#1774: the brief gave the reader's own asset or decision back as the main result."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}
    english = ("The asset under assessment is a coating patent. The buyer wants a licence.",
               "The coating halved corrosion in a field test.")
    openings = [
        english,
        ("The asset under review is a coating patent. The buyer wants a licence.", english[1]),
        ("L’actif évalué est un brevet de revêtement. L'acheteur veut une licence.",
         "Le revêtement a réduit la corrosion de moitié."),
        ("L'ACTIF ÉVALUÉ EST un brevet. L'acheteur veut une licence.", "La corrosion a baissé de moitié."),
        ("拟许可资产为一项涂层专利。买方希望取得许可。", "该涂层在现场试验中将腐蚀减半。"),
        ("擬授權的資產為一項塗層專利。買方希望取得授權。", "該塗層在現場試驗中將腐蝕減半。"),
        ("対象資産は塗膜の特許である。買い手はライセンスを求めている。", "この塗膜は現場試験で腐食を半減させた。"),
        ("評価対象資産は塗膜の特許である。買い手はライセンスを求めている。", "この塗膜は現場試験で腐食を半減させた。"),
        ("A decisão fornecida é licenciar a patente. O comprador quer uma licença.",
         "O revestimento reduziu a corrosão pela metade."),
        ("يُقيّم هذا التقرير براءة طلاء. يريد المشتري ترخيصًا.", "خفّض الطلاء التآكل إلى النصف."),
        ("يقيم هذا التقرير براءة طلاء. يريد المشتري ترخيصًا.", "خفّض الطلاء التآكل إلى النصف."),
    ]
    expected = []
    for repeated, finding in openings:
        inside, after = finding[:-1] + " [A1]" + finding[-1], finding + " [A1]"
        expected += [(f"{repeated} {text}", finding) for text in (inside, after, after + " Market data are thin.")]
        # In a paragraph of its own, or in a list.
        expected += [(f"{repeated}\n\n{inside}", finding), (f"{repeated}\n\n- {after}\n- Two more [P1].", finding)]
    repeated, finding = english
    first = "The asset under assessment is a coating patent."
    expected += [
        # No citation at all: as before.
        (f"{repeated} {finding}", first),
        (f"{repeated}\n\n{finding}", first),
        # A finding first: as before, with a citation further on.
        (f"{finding} {repeated} Two rivals sell one [M1].", finding),
        # A citation after a full stop is that sentence's, not the next one's.
        (f"{repeated} [A1] {finding}", "The buyer wants a licence."),
        # What is skipped today stays skipped, cited or not.
        (f"{repeated} This report rests on 24 sources [A1].\n\n{finding} [A2]", finding),
        (f"{repeated} This report rests on 24 sources [A1].", first),
    ]
    cases = [{"scores": scores, "markdown": _report(summary)} for summary, _ in expected]
    for case, page, (summary, lead) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"])
        assert (ours["summary"], page["summary"]) == (lead, lead), summary
    _same(cases)


def test_a_route_line_that_introduces_its_reasons_keeps_the_route():
    scores = {"overall_score": 50.0}
    en_reason = "- The industry has entered mass production."
    zh_reason = "- 行业已进入量产。"
    en_route = "License the material to a cell maker."
    zh_route = "将技术许可给电芯制造商。"
    long_route = "License the material to an established automotive battery cell manufacturer in Europe."
    expected = [
        (f"**Preferred route: license the material to a cell maker.** Reasons:\n{en_reason}", en_route),
        (f"**Preferred route:** license the material to a cell maker. Reasons:\n{en_reason}", en_route),
        (f"**首选商业化路径：将技术许可给电芯制造商。** 理由：\n{zh_reason}", zh_route),
        (f"**首选商业化路径：** 将技术许可给电芯制造商。理由：\n{zh_reason}", zh_route),
        (f"**Preferred route: license the material to a cell maker.**\n\nReasons:\n{en_reason}", en_route),
        (f"**Preferred route:**\n{en_reason}", "The industry has entered mass production."),
        (f"**Preferred route: license the material to a cell maker.** Why this route:\n{en_reason}", en_route),
        (f"**Preferred route:** {long_route} Reasons:\n{en_reason}", long_route),
        (f"**Preferred route:** license the material. Focus on Europe. Reasons:\n{en_reason}",
         "License the material."),
        (f"**Preferred route:** license the material to a cell maker [M1]. Reasons:\n{en_reason}", en_route),
        (f"**Preferred route: license the material to a cell maker. [M1]** Reasons:\n{en_reason}", en_route),
        (f"**Preferred route, for these reasons:**\n{en_reason}", "The industry has entered mass production."),
        (f"**Preferred route: for these reasons:**\n{en_reason}", "The industry has entered mass production."),
        (f"**Recommendation:** license the material to a cell maker. Reasons:\n{en_reason}",
         "The industry has entered mass production."),
    ]
    cases = [{"scores": scores, "markdown": _report("Pilot lines exist [A1].", recommendations)}
             for recommendations, _ in expected]
    for case, page, (_, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"])
        assert ours["next"] == page["next"] == step, (case["markdown"], ours["next"], page["next"])
    _same(cases)


def test_german_portuguese_russian_and_chinese_opening_lines_are_skipped_in_brief():
    """#1864: skip opening lines across DE/PT/RU/ZH, include inline gate steps and italic gates."""
    scores = {"overall_score": 50.0, "key_opportunities": ["Fallback opportunity"]}

    german = (
        "## 1. Zusammenfassung\n\n"
        "Gegenstand dieser Bewertung ist die Kommerzialisierung von synthetischem Kerosin. "
        "Die Bewertung stützt sich auf 12 validierte Quellen.\n\n"
        "Die Kernroute kombiniert CO2 aus Direct Air Capture (DAC) mit grünem Wasserstoff [A1].\n\n"
        "## 5. Kommerzialisierungschancen und Empfehlungen\n\n"
        "**Entscheider:** Investmentleiter eines Infrastrukturfonds (20 Mio. EUR).\n\n"
        "**Primäre Kommerzialisierungsroute:** Partnerschaft mit einem Flughafenbetreiber.\n\n"
        "- **G1 — Owner-approved Gate (Abbruchkriterium):** Vor der Investition muss eine "
        "veröffentlichte Produktionskostenangabe vorliegen. Zweiter Satz.\n"
    )
    german_no_colon = (
        "## 5. Kommerzialisierungschancen und Empfehlungen\n\n"
        "- Entscheider sollten zuerst die Kosten prüfen.\n"
    )
    german_evidence_wins = (
        "## 5. Kommerzialisierungschancen und Empfehlungen\n\n"
        "- **G2: Pilotprüfung:** Vorab-Prüfung durchführen.\n"
        "  - Evidence needed: Unabhängiger Testbericht.\n"
    )
    portuguese = (
        "## 1. Resumo Executivo\n\n"
        "**Modo de avaliação:** apoio à decisão.\n\n"
        "**Proprietário da decisão:** diretoria de P&D.\n\n"
        "Conclusão: GO, condicionada à confirmação de que o orçamento comporta o piloto.\n\n"
        "## 5. Oportunidades de Comercialização e Recomendações\n\n"
        "**Modo de avaliação:** apoio à decisão.\n\n"
        "**Responsável pela decisão:** comitê técnico.\n\n"
        "**Rota primária de comercialização:** licenciar o catalisador.\n"
    )
    russian = (
        "## 1. Краткое резюме\n\n"
        "Оценка построена исключительно на трёх валидированных массивах доказательств: 4 статьи.\n\n"
        "Качество выборки существенно ограничено: отсутствуют полевые испытания.\n\n"
        "## 5. Возможности коммерциализации и рекомендации\n\n"
        "**Ответственный за решение.** Руководитель R&D.\n\n"
        "**Стоимость и сроки.** Не установлены.\n\n"
        "**Предпочтительный маршрут коммерциализации:** Лицензирование и поставка "
        "измерительно-калибровочного комплекса наведения луча.\n\n"
        "- *Этап 0 — верификация исходных данных.* Необходимые доказательства: "
        "Подтвердить калибровку на стенде.\n"
    )
    chinese = (
        "## 1. 执行摘要\n\n"
        "评估采用决策支持模式，决策主体为产业基金投资负责人（预算上限5000万元）。\n\n"
        "技术仍处于实验室至小试验证阶段。商业化路径需先完成中试。\n"
    )
    trad_chinese = (
        "## 1. 執行摘要\n\n"
        "評估採用決策支援模式，決策主體為產業基金投資負責人。\n\n"
        "技術仍處於實驗室至小試驗證階段。\n"
    )

    expected = [
        (
            german,
            "defer",
            "Die Kernroute kombiniert CO2 aus Direct Air Capture (DAC) mit grünem Wasserstoff.",
            "G1 — Owner-approved Gate (Abbruchkriterium): Vor der Investition muss eine "
            "veröffentlichte Produktionskostenangabe vorliegen.",
        ),
        (
            german,
            None,
            "Die Kernroute kombiniert CO2 aus Direct Air Capture (DAC) mit grünem Wasserstoff.",
            "Partnerschaft mit einem Flughafenbetreiber.",
        ),
        (
            german_no_colon,
            None,
            None,
            "Entscheider sollten zuerst die Kosten prüfen.",
        ),
        (
            german_evidence_wins,
            "defer",
            None,
            "G2: Pilotprüfung: Unabhängiger Testbericht.",
        ),
        (
            portuguese,
            None,
            "Conclusão: GO, condicionada à confirmação de que o orçamento comporta o piloto.",
            "Licenciar o catalisador.",
        ),
        (
            russian,
            None,
            "Качество выборки существенно ограничено: отсутствуют полевые испытания.",
            "Лицензирование и поставка измерительно-калибровочного комплекса наведения луча.",
        ),
        (
            russian,
            "defer",
            "Качество выборки существенно ограничено: отсутствуют полевые испытания.",
            "Этап 0 — верификация исходных данных: Подтвердить калибровку на стенде.",
        ),
        (
            (
                "## 5. Возможности коммерциализации и рекомендации\n\n"
                "**ОТВЕТСТВЕННЫЙ ЗА РЕШЕНИЕ.** Руководитель.\n\n"
                "**СТОИМОСТЬ И СРОКИ.** Не установлены.\n\n"
                "**ПРЕДПОЧТИТЕЛЬНЫЙ МАРШРУТ КОММЕРЦИАЛИЗАЦИИ:** Лицензирование.\n\n"
                "- *Этап 0 — верификация.* НЕОБХОДИМЫЕ ДОКАЗАТЕЛЬСТВА: Подтвердить калибровку.\n"
            ),
            "defer",
            None,
            "Этап 0 — верификация: Подтвердить калибровку.",
        ),
        (
            (
                "## 5. Возможности коммерциализации и рекомендации\n\n"
                "**ОТВЕТСТВЕННЫЙ ЗА РЕШЕНИЕ.** Руководитель.\n\n"
                "**ПРЕДПОЧТИТЕЛЬНЫЙ МАРШРУТ КОММЕРЦИАЛИЗАЦИИ:** Лицензирование.\n"
            ),
            None,
            None,
            "Лицензирование.",
        ),
        (
            chinese,
            None,
            "技术仍处于实验室至小试验证阶段。",
            "Fallback opportunity",
        ),
        (
            trad_chinese,
            None,
            "技術仍處於實驗室至小試驗證階段。",
            "Fallback opportunity",
        ),
    ]
    cases = [{"scores": scores, "markdown": md, "verdict": verdict} for md, verdict, _, _ in expected]
    for case, page, (_, verdict, summary, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict)
        assert (ours["summary"], ours["next"]) == (summary, step)
        assert (page["summary"], page["next"]) == (summary, step)
    _same(cases)


_FR_CONDITION = ("Au moins une opération de logements sociaux imprimés en 3D est déjà construite "
                 "et habitée en France")
_FR_ROUTE = ("### 5.2 Route de commercialisation primaire\n\n"
             "**Route primaire retenue : l'achat d'une prestation de murs en béton imprimés auprès d'un "
             "constructeur établi.** Cette route limite l'investissement [A1].\n\n")
_FR_GATES = ("### 5.3 Jalons\n\n"
             "| Jalon | Nature | Élément probant requis | Critère de passage | Critère d'arrêt |\n"
             "|---|---|---|---|---|\n"
             "| J1 — Référence française construite et habitée | Externe | Documentation publique d'une "
             "opération de logements sociaux [M1] | Opération habitée | Aucune opération |\n"
             "| J2 — Coût | Interne | Devis comparatif | Coût égal | Coût supérieur |\n")
_FR_GATE_STEP = ("J1 — Référence française construite et habitée: "
                 "Documentation publique d'une opération de logements sociaux")
_FR_ROUTE_STEP = "L'achat d'une prestation de murs en béton imprimés auprès d'un constructeur établi."
_FR_FALLBACK = "Fallback opportunity"


def _french_report(route: str = "", gates: str = "") -> str:
    """Section 5 as the live French report has it (#1961): the reader's two conditions are quoted first."""
    return ("# Évaluation de commercialisation académique : murs imprimés\n\n"
            "## Résumé exécutif\n\nLes murs imprimés sont démontrés à l'échelle du bâtiment [A1].\n\n"
            "## 5. Opportunités de commercialisation et recommandations\n\n"
            "### 5.1 Conditions de succès\n\n"
            f"- « {_FR_CONDITION} » [M1].\n"
            "- « Le coût du mur ne dépasse pas celui d'un mur coulé. »\n\n"
            f"{route}{gates}")


def _steps_are(expected: list[tuple[str, str | None, str | None]]) -> None:
    """Each (markdown, verdict, first step): that step from the page's script and from Python."""
    scores = {"overall_score": 50.0, "key_opportunities": [_FR_FALLBACK]}
    cases = [{"scores": scores, "markdown": markdown, "verdict": verdict, "lang": "English"}
             for markdown, verdict, _ in expected]
    for case, page, (_, verdict, step) in zip(cases, _page(cases), expected, strict=True):
        ours = brief_lines(scores, case["markdown"], verdict=verdict, language="English")
        assert (ours["next"], page["next"]) == (step, step), case["markdown"]
    _same(cases)


def test_a_french_report_gives_its_route_or_first_gate_and_never_a_quoted_condition():
    """#1961: "Route primaire" and "Jalon" were unknown, so a condition the reader had typed in,
    which the report only quoted, was shown as the preferred route."""
    _steps_are([
        (_french_report(_FR_ROUTE, _FR_GATES), "defer", _FR_GATE_STEP),
        (_french_report(_FR_ROUTE, _FR_GATES), "go", _FR_ROUTE_STEP),
        (_french_report(_FR_ROUTE), "defer", "If the decision is to proceed, the preferred route is: "
         + _FR_ROUTE_STEP),
        (_french_report(), "defer", _FR_FALLBACK),
        (_french_report(), "go", _FR_FALLBACK),
        (_french_report() + "- Demander un devis à un constructeur.\n", "go", "Demander un devis à un constructeur."),
    ])


def test_every_french_route_name_and_gate_column_is_read():
    names = [f"route {name}" for name in (
        "primaire", "principale", "de commercialisation primaire", "de commercialisation principale",
        "primaire de commercialisation", "principale de commercialisation")]
    routes = [f"- **{(name + remark).capitalize()} :** céder la licence." for name in names
              for remark in ("", " retenue", " recommandée")]
    headings = [f"### 5.2 {name.capitalize()}\n\nCéder la licence." for name in names]
    evidence = ("Élément probant requis", "Éléments probants requis", "Preuve requise", "preuves requises")
    tables = [f"| {gate} | {needed} |\n|---|---|\n| J1 | Un devis signé |"
              for gate in ("Jalon", "Porte") for needed in evidence]
    _steps_are([(_report("x", "- Premier point.\n\n" + text), None, "Céder la licence.") for text in routes + headings]
               + [(_report("x", text), "defer", "J1: Un devis signé") for text in tables]
               # A route of another kind, or a column that only begins with the word, is not one of these.
               + [(_report("x", "- Premier point.\n\n- **Route secondaire :** céder la licence."), None, "Premier point."),
                  (_report("x", "| Porteur | Preuve requise |\n|---|---|\n| Mairie | Un devis signé |"), "defer",
                   _FR_FALLBACK)])


@pytest.mark.parametrize("quotation", [
    "« The wall is certified »", "“The wall is certified”", "„The wall is certified“",
    "「The wall is certified」", "『The wall is certified』", '"The wall is certified"',
])
def test_a_list_entry_that_is_only_a_quotation_is_not_a_step(quotation):
    step = "Ask the supplier for a quote."
    bare = quotation[:-1].rstrip()
    passed_over = [
        quotation, quotation + ".", quotation + "。", quotation + " [A1]", quotation + " [A1].",
        quotation + ". [A1]", quotation + " [A1][M2].", quotation + " [A1] and [P2].", f"**{quotation}** [A1, M2].",
        bare + "." + quotation[-1],
    ]
    kept = [
        (f"Ask the supplier for its {quotation}", f"Ask the supplier for its {quotation}"),
        (f"{quotation} is the first thing to prove [A1].", f"{quotation} is the first thing to prove."),
        (f"{quotation} and {quotation}", f"{quotation} and {quotation}"),
    ]
    _steps_are(
        [(_report("x", f"{marker} {entry}\n{marker} {step}"), None, step)
         for entry in passed_over for marker in ("-", "*", "1.", "2)")]
        + [(_report("x", f"- {entry}\n- {step}"), None, text) for entry, text in kept]
        # A labelled route that is or holds a quotation is still the route.
        + [(_report("x", f"- First entry.\n- **Primary route:** {quotation}"), None, quotation),
           (_report("x", f"- First entry.\n- **Primary route:** Sell the {quotation} label."), None,
            f"Sell the {quotation} label."),
           # The text after the quoted conditions isn't what their label announced.
           (_report("x", f"**Success conditions:**\n- {quotation}\n\nBoth were supplied by the client."), None,
            _FR_FALLBACK)])


@pytest.mark.parametrize("label", ["### 5.2 Route de commercialisation primaire", "**Primary route:**"])
def test_the_route_under_its_label_is_read_past_a_quotation(label):
    quotation = "- « The wall is certified » [M1].\n"
    _steps_are([
        (_report("x", f"- First entry.\n\n{label}\n\n{quotation}{quotation}\nLicense the process.\n\n- Another."), None,
         "License the process."),
        (_report("x", f"- First entry.\n\n{label}\n\n{quotation}\n- License the process."), None, "License the process."),
        # The text of the next sub-heading is not the route.
        (_report("x", f"- First entry.\n\n{label}\n\n{quotation}\n### 5.3 Risks\n\nThe main risk is cost."), None,
         "First entry."),
    ])


def test_a_step_that_only_contains_a_quotation_is_still_a_step():
    step = 'Ask the supplier for its "declaration of performance"'
    _steps_are([(_report("x", f"- {step}"), verdict, text) for verdict, text in (
        (None, step), ("go", step), ("defer", f"If the decision is to proceed, the preferred route is: {step}"))])
