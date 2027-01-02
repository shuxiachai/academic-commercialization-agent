"""The report as the page and PDF show it: sentences for codes, a clean reference list.

The saved file is the audit record and is never changed here; what changes is
only what a reader sees. Nothing shown may claim more than the saved gate.
"""

from __future__ import annotations

import ast
import itertools
from pathlib import Path

import pytest

from academic_agent import report_display
from academic_agent.credibility_notes_zh import note_in_chinese
from academic_agent.report_applicability import _MARKER, add_applicability_block
from academic_agent.report_display import HEADING_TRANSLATIONS, report_for_display
from academic_agent.run_spec import DecisionContext

ROOT = Path(__file__).resolve().parents[1]
BODY = "## Executive Summary\n\nEvidence is thin [A1].\n"
REFERENCES = (
    "\n\n## References\n\n*Reference codes: **A** = Academic paper*\n\n"
    "[A1] A title ending in a stop.. Some Journal. Published: 2021-05-01. Accessed: 2026-10-21. "
    "Type: academic_paper. Credibility: high. Rationale: OpenAlex record, 12 citations.. https://doi.org/10.1/x\n\n"
    "[M1] A market page. Yahoo. Published: n.d.. Accessed: 2026-10-21. Type: market_report. "
    "Credibility: medium. Rationale: Commercial market estimate.. https://e.test/m1\n"
)


def _delivered(language="English", **context):
    gate = DecisionContext(**context).gate_snapshot()
    return add_applicability_block("# Report\n\n" + BODY + REFERENCES, decision_gate=gate,
                                   output_language=language)


SUPPORT = {
    "asset_description": "A benchtop nitrate-removal prototype",
    "target_application": "Small municipal water treatment plants",
    "decision_owner": "University technology transfer manager",
    "decision_type": "Whether to fund a six-month field pilot",
}


def test_an_orientation_brief_reads_as_sentences():
    shown = report_for_display(_delivered())
    assert shown.startswith("# Report\n\n**Scope of this assessment:** An orientation brief: no decision "
                            "context was given, so it gives no GO / NO-GO for a particular decision-maker. "
                            "No success criteria were given, so any thresholds in the report are the "
                            "analyst's proposals.\n\n## Executive Summary")
    assert _MARKER not in shown and "`orientation`" not in shown and "`not_established`" not in shown


def test_the_chinese_paragraph_is_chinese():
    shown = report_for_display(_delivered("Simplified Chinese"))
    assert "**评估范围：**方向性简报：没有提供具体决策场景，因此不针对任何决策者给出 GO / NO-GO。" in shown
    assert "未提供成功标准，报告中的决策门槛均为分析者建议。" in shown
    assert "Mode `" not in shown


def test_the_spanish_paragraph_is_spanish():
    shown = report_for_display(_delivered("Spanish"))
    expected = (
        "**Alcance de esta evaluación:** Informe de orientación: no se indicó un contexto de decisión, "
        "por lo que no ofrece un GO / NO-GO para un responsable de decisión concreto. "
        "No se indicaron criterios de éxito, por lo que todos los umbrales del informe son propuestas del analista."
    )
    assert expected in shown
    assert "Mode" not in shown and "`orientation`" not in shown and "`not_established`" not in shown

    support = report_for_display(_delivered("Spanish", **SUPPORT, success_criteria="Nitrato < 10 mg/L",
                                            success_criteria_authority="owner_approved"))
    assert "**Alcance de esta evaluación:** Apoyo a la decisión: el contexto indicado permite un GO / NO-GO" in support
    assert "El responsable de decisión aprobó los criterios de éxito." in support
    assert "un benchmark citado no demuestra esa aprobación." in support


def test_the_french_paragraph_is_french():
    support = report_for_display(_delivered("French", **SUPPORT, success_criteria="Nitrate < 10 mg/L",
                                            success_criteria_authority="owner_approved"))
    assert ("**Portée de cette évaluation :** Aide à la décision : le contexte indiqué permet un GO / NO-GO "
            "pour ce décideur ; les éléments cités restent déterminants.") in support
    assert "Le décideur a approuvé les critères de réussite." in support
    assert "un benchmark cité ne prouve pas cette approbation." in support
    assert "Mode" not in support and "`decision_support`" not in support and "`owner_approved`" not in support

    orientation = report_for_display(_delivered("French"))
    assert ("**Portée de cette évaluation :** Rapport d’orientation : aucun contexte de décision n’a été indiqué ; "
            "il ne donne donc pas de GO / NO-GO pour un décideur particulier. "
            "Aucun critère de réussite n’a été indiqué ; tous les seuils du rapport sont donc des propositions "
            "de l’analyste.") in orientation
    assert "Mode" not in orientation and "`orientation`" not in orientation and "`not_established`" not in orientation


def test_decision_support_says_so_and_keeps_the_caveat():
    shown = report_for_display(_delivered(**SUPPORT, success_criteria="Nitrate below 10 mg/L",
                                          success_criteria_authority="owner_approved"))
    assert "Decision support: the context given allows a GO / NO-GO for this decision-maker" in shown
    assert "The decision-maker approved the success criteria." in shown
    assert "a cited benchmark does not establish owner approval" in shown


def test_a_support_label_without_the_permission_is_not_upgraded():
    delivered = _delivered(**SUPPORT)
    allowed = "Actor-specific `GO/NO_GO` is permitted by context completeness; the conclusion still depends on the cited evidence."
    forged = delivered.replace(allowed, "Actor-specific `GO/NO_GO` is not assessed.")
    assert forged != delivered
    shown = report_for_display(forged)
    assert "No GO / NO-GO is given for a particular decision-maker." in shown
    assert "allows a GO / NO-GO" not in shown and "GO/NO_GO" not in shown


def test_a_permission_the_mode_does_not_carry_keeps_the_saved_words():
    delivered = _delivered()
    forged = delivered.replace("Actor-specific `GO/NO_GO` is not assessed.",
                               "Actor-specific `GO/NO_GO` is permitted by context completeness; "
                               "the conclusion still depends on the cited evidence.")
    shown = report_for_display(forged)
    assert "Mode `orientation`" in shown and "Scope of this assessment" not in shown


def test_a_paragraph_outside_the_preamble_is_left_alone():
    gate = DecisionContext().gate_snapshot()
    block = add_applicability_block("", decision_gate=gate, output_language="English").strip()
    report = "# Report\n\n" + BODY + "\n\n" + block + "\n"
    # Not turned into the scope sentences and still under its marker; only the
    # spelling every line of prose gets: the verdict vocabulary, and the mode
    # code as a word (the provenance code is not one of those and stays).
    assert "`GO/NO_GO`" in report and "Mode `orientation`" in report
    assert report_for_display(report).split("## References")[0] == (
        report.replace("`GO/NO_GO`", "GO / NO-GO").replace("Mode `orientation`", "Mode orientation"))


def _noted(language: str, notes: str) -> tuple[str, str]:
    """A report as delivery saved it with `notes` above its title, and what should be left of it."""
    title, summary = (HEADING_TRANSLATIONS.get(language) or report_display.REPORT_HEADINGS)[:2]
    body = f"{title} Solar paint\n\n{summary}\n\nEvidence is thin [A1].\n"
    saved = add_applicability_block(notes + body, decision_gate=DecisionContext().gate_snapshot(),
                                    output_language=language)
    return saved, saved[:saved.index(notes)] + body


@pytest.mark.parametrize("language", ["English", *HEADING_TRANSLATIONS, "Dutch"])
def test_a_writers_notes_are_left_out_under_the_scope_paragraph_in_every_language(language):
    """Dutch has no entry in the table, so its report was written under the English headings."""
    saved, expected = _noted(language, "Let me plan the report.\n\nNow I start.")
    assert expected.startswith(_MARKER)
    assert report_display.without_writer_notes(saved, language) == expected
    # A run from before the decision context has no scope paragraph.
    start = expected.index("# ")
    assert report_display.without_writer_notes("Let me plan the report.\n\n" + expected[start:], language) == expected[start:]


def test_a_heading_before_the_title_keeps_what_stands_there():
    """It could be the report's own, wherever the scope paragraph was put."""
    under_notes, _ = _noted("English", "Notes.\n\n## Introduction\n\nNow I start.\n\n")
    assert under_notes.startswith(_MARKER)
    opening, _ = _noted("English", "Notes.\n\n")
    opening = "# A plan\n\n" + opening
    assert report_display._delivered_block(opening).start() > 0
    for saved in (under_notes, opening):
        assert report_display.without_writer_notes(saved, "English") == saved


def test_the_committed_reports_have_nothing_to_leave_out():
    reports = sorted((ROOT / "examples").rglob("*.md"))
    assert reports
    for path in reports:
        saved = path.read_bytes().decode("utf-8")
        for language in (None, "Simplified Chinese"):
            assert report_display.without_writer_notes(saved, language) == saved, path.name


def test_the_reference_list_loses_its_doubled_stops():
    shown = report_for_display(_delivered())
    refs = shown.split("## References", 1)[1]
    assert ".." not in refs
    assert ("[A1] A title ending in a stop. Some Journal. Published: 2021-05-01. Accessed: 2026-10-21. "
            "Type: Academic paper. Credibility: high. Rationale: OpenAlex record, 12 citations. "
            "https://doi.org/10.1/x") in refs
    assert "Published: n.d. Accessed:" in refs


def test_a_chinese_report_gets_chinese_reference_labels():
    shown = report_for_display(_delivered("Simplified Chinese"))
    assert "## 参考文献" in shown and "## References" not in shown
    assert ("[A1] A title ending in a stop. Some Journal. 发布：2021-05-01 · 访问：2026-10-21 · 类型：学术论文 · "
            "可信度：高 · 依据：OpenAlex record, 12 citations. https://doi.org/10.1/x") in shown
    assert "发布：未注明" in shown and "类型：市场报告" in shown


def test_an_unrecognised_reference_line_is_kept():
    odd = "# Report\n\nText.\n\n## References\n\n[A1] Something in another shape https://e.test/a\n"
    assert report_for_display(odd) == odd


@pytest.mark.parametrize("name", ["hyperloop.md", "solid-state-batteries-ev-zh.md"])
def test_the_production_samples_keep_every_reference_and_link(name):
    saved = (ROOT / "examples" / name).read_text(encoding="utf-8")
    shown = report_for_display(saved)
    ids = lambda text: [line.split("]")[0] for line in text.splitlines() if line[:2] in ("[A", "[P", "[M")]  # noqa: E731
    links = lambda text: [line.rsplit(" ", 1)[-1] for line in text.splitlines() if line[:2] in ("[A", "[P", "[M")]  # noqa: E731
    assert ids(shown) == ids(saved) and links(shown) == links(saved)
    assert ".." not in shown.split("## ", 999)[-1]
    assert saved == (ROOT / "examples" / name).read_text(encoding="utf-8")


# ── A report with no applicability paragraph ─────────────────────────────
# The paragraph is added on delivery by the web application. A report made
# from the command line has none, and until 2026-11-15 such a report was
# taken for English whatever it was written in: the committed Chinese sample
# (examples/uhvdc-transmission-zh.md) was shown with "References" and
# "Published: ... Type: academic_paper. Credibility: medium" under Chinese
# prose. What does say the language of every delivered report is the legend
# evidence.py writes as the first line under the heading.

ZH_LEGEND = "*文献编码说明：**A** = 学术论文 · **P** = 专利 · **M** = 市场/行业来源*"
EN_LEGEND = "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*"
ENTRIES = (
    "[A1] A title ending in a stop.. Some Journal. Published: 2021-05-01. Accessed: 2026-10-21. "
    "Type: academic_paper. Credibility: high. Rationale: OpenAlex record, 12 citations.. https://doi.org/10.1/x\n\n"
    "[M1] A market page. Yahoo. Published: n.d.. Accessed: 2026-10-21. Type: market_report. "
    "Credibility: medium. Rationale: Commercial market estimate.. https://e.test/m1\n"
)
NOTES = "\n## Reviewer Notes\n\nNo corrections required.\n"


def _bare(legend, body="## 执行摘要\n\n证据不足 [A1]。\n"):
    """A report as the command line writes it: no applicability paragraph."""
    return "# 报告\n\n" + body + "\n\n## References\n\n" + legend + "\n\n" + ENTRIES + NOTES


def test_a_chinese_report_without_the_paragraph_is_known_by_its_legend():
    shown = report_for_display(_bare(ZH_LEGEND))
    assert "\n## 参考文献\n" in shown and "## References" not in shown
    assert ("[A1] A title ending in a stop. Some Journal. 发布：2021-05-01 · 访问：2026-10-21 · 类型：学术论文 · "
            "可信度：高 · 依据：OpenAlex record, 12 citations. https://doi.org/10.1/x") in shown
    assert "发布：未注明" in shown and "类型：市场报告" in shown
    assert ZH_LEGEND in shown, "The legend is the report's own line and stays"
    for label in ("Published:", "Accessed:", "Type:", "Credibility:", "Rationale:"):
        assert label not in shown, label


def test_an_english_report_without_the_paragraph_is_as_before():
    saved = _bare(EN_LEGEND, "## Executive Summary\n\nEvidence is thin [A1].\n")
    shown = report_for_display(saved)
    assert "\n## References\n" in shown and "参考文献" not in shown
    assert ("[A1] A title ending in a stop. Some Journal. Published: 2021-05-01. Accessed: 2026-10-21. "
            "Type: Academic paper. Credibility: high. Rationale: OpenAlex record, 12 citations. "
            "https://doi.org/10.1/x") in shown
    assert "\n## Reviewer Notes\n" in shown
    # No legend at all (a report older than the legend): English, as before.
    older = saved.replace(EN_LEGEND + "\n\n", "")
    assert "\n## References\n" in report_for_display(older) and "发布：" not in report_for_display(older)


def test_the_paragraph_still_decides_where_there_is_one():
    """The legend is asked only when the paragraph is absent, so a delivered
    report is shown exactly as it was before the legend was read."""
    gate = DecisionContext().gate_snapshot()
    dates = ("Published: 2021-05-01", "发布：2021-05-01", "発行：2021-05-01")
    for block_language, legend, dated in (("English", ZH_LEGEND, dates[0]), ("Simplified Chinese", EN_LEGEND, dates[1]),
                                          ("Japanese", ZH_LEGEND, dates[2])):
        delivered = add_applicability_block(_bare(legend), decision_gate=gate, output_language=block_language)
        shown = report_for_display(delivered)
        assert [date for date in dates if date in shown] == [dated], (block_language, legend)
        if block_language == "English":
            assert "## References" in shown and "## 参考文献" not in shown
        else:
            assert "## 参考文献" in shown


def test_only_the_line_under_the_heading_is_the_legend():
    # The same words quoted in the body of an English report say nothing about it.
    quoted = _bare(EN_LEGEND, "## Executive Summary\n\nA Chinese report would say:\n\n" + ZH_LEGEND + "\n\nEvidence [A1].\n")
    assert "## References" in report_for_display(quoted) and "发布：" not in report_for_display(quoted)
    # ...and neither does a legend further down the list than its first line.
    moved = _bare(EN_LEGEND).replace(ENTRIES, ENTRIES + "\n" + ZH_LEGEND + "\n")
    assert "## References" in report_for_display(moved)


def test_the_other_legends_name_the_language_of_the_list():
    from academic_agent import report_display

    japanese = "*引用コード：**A** = 学術論文 · **P** = 特許 · **M** = 市場/業界情報*"
    assert report_display._report_language(_bare(japanese)) == "Japanese"
    shown = report_for_display(_bare(japanese))
    assert "## 参考文献" in shown and "発行：2021-05-01 · アクセス：2026-10-21 · 種類：学術論文" in shown
    assert "\n## Reviewer Notes\n" in shown


def test_korean_reference_heading_keeps_citation_index_entries():
    import json
    import shutil
    import subprocess
    from pathlib import Path
    from academic_agent import report_display

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    korean_legend = report_display._LEGENDS["Korean"]
    korean_shown = report_for_display(_bare(korean_legend))
    english_shown = report_for_display(_bare(EN_LEGEND))
    assert "\n## 참고문헌\n" in korean_shown and "\n## References\n" not in korean_shown
    result_js = Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "result.js"
    script = (
        f"import {{ citationIndex }} from {json.dumps(result_js.as_uri())};\n"
        "const input = JSON.parse(await new Response(process.stdin).text());\n"
        "const out = Object.fromEntries(Object.entries(input).map(([k, v]) => [k, Object.fromEntries(citationIndex(v))]));\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        input=json.dumps({"ko": korean_shown, "en": english_shown}),
        text=True,
        capture_output=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert parsed["ko"] == parsed["en"] and "A1" in parsed["ko"]


def test_the_english_legend_line_is_shown_in_the_headings_language():
    from academic_agent import report_display

    for language, heading in (("Russian", "## Список источников"), ("Arabic", "## المراجع")):
        saved = _bare(EN_LEGEND, "## Executive Summary\n\nEvidence is thin [A1].\n")
        shown = report_for_display(saved, language)
        assert f"\n{heading}\n\n{report_display._DISPLAY_LEGENDS[language]}\n" in shown, language
        assert EN_LEGEND not in shown, language
    # Every language in the table has a heading to sit under, and none repeats another's line.
    assert set(report_display._DISPLAY_LEGENDS) <= set(report_display.HEADING_TRANSLATIONS)
    assert len(set(report_display._DISPLAY_LEGENDS.values())) == len(report_display._DISPLAY_LEGENDS)


def test_english_and_unrecorded_reports_keep_the_english_legend_line():
    saved = _bare(EN_LEGEND, "## Executive Summary\n\nEvidence is thin [A1].\n")
    for shown in (report_for_display(saved), report_for_display(saved, "English")):
        assert "\n## References\n\n" + EN_LEGEND + "\n" in shown
    # Only the first line under the heading is replaced, and only when it is the English line.
    own = _bare("*A line the writer chose*", "## Executive Summary\n\nEvidence [A1].\n")
    assert "*A line the writer chose*" in report_for_display(own, "Russian")
    quoted = _bare(EN_LEGEND).replace(ENTRIES, ENTRIES + "\n" + EN_LEGEND + "\n")
    assert report_for_display(quoted, "Russian").count(EN_LEGEND) == 1


def test_the_english_legend_copy_is_the_original():
    from academic_agent import evidence, report_display

    assert report_display._LEGEND_EN == evidence._REF_LEGEND_EN


def test_the_legends_are_the_ones_the_pipeline_writes():
    """report_display keeps its own copy, because evidence.py imports CrewAI
    and the display code is read on every page load. This holds the copy to
    the original: a legend reworded there must be reworded here."""
    from academic_agent import evidence, report_display

    assert report_display._LEGENDS == evidence._REF_LEGEND
    assert ZH_LEGEND == evidence._REF_LEGEND["Simplified Chinese"] and EN_LEGEND == evidence._REF_LEGEND_EN
    written = evidence._canonical_reference_section("正文 [A1]。", {}, output_language="Simplified Chinese")
    assert written.split("\n## References\n", 1)[1].lstrip("\n").split("\n", 1)[0] == ZH_LEGEND


def test_a_chinese_report_names_its_proofreading_record_in_chinese():
    """The notes are a record written by code in English and stay as saved;
    their heading is the one word of them a reader of the report sees (the
    page folds the rest under a Chinese line)."""
    shown = report_for_display(_bare(ZH_LEGEND))
    assert shown.endswith("\n## 自动校对记录\n\nNo corrections required.\n") and "Reviewer Notes" not in shown
    # Only the last such heading is the pipeline's; one in the prose is the author's.
    twice = _bare(ZH_LEGEND, "## Reviewer Notes\n\n正文 [A1]。\n")
    shown = report_for_display(twice)
    assert shown.count("## Reviewer Notes") == 1 and shown.count("## 自动校对记录") == 1
    assert shown.index("## Reviewer Notes") < shown.index("## 参考文献") < shown.index("## 自动校对记录")
    # The page's fold finds the section by its heading, in either language.
    script = (ROOT / "web/static/js/result.js").read_text(encoding="utf-8")
    assert "const NOTES_HEADING = /^##\\s+(?:Reviewer Notes|自动校对记录)\\s*$/;" in script


def test_the_committed_chinese_sample_reads_in_chinese_and_is_not_changed():
    path = ROOT / "examples" / "uhvdc-transmission-zh.md"
    saved = path.read_text(encoding="utf-8")
    assert "Decision applicability" not in saved and "决策适用性" not in saved, "The sample has no paragraph"
    shown = report_for_display(saved)
    assert "\n## 参考文献\n" in shown and "\n## References\n" not in shown
    assert "\n## 自动校对记录\n" in shown and "## Reviewer Notes" not in shown
    references = shown.split("\n## 参考文献\n", 1)[1].split("\n## ", 1)[0]
    entries = [line for line in references.splitlines() if line[:2] in ("[A", "[P", "[M")]
    assert len(entries) == 22
    for line in entries:
        assert " 发布：" in line and " · 访问：2026-11-08 · 类型：" in line and " · 可信度：" in line and " · 依据：" in line, line
        for label in ("Published:", "Accessed:", "Type:", "Credibility:", "Rationale:"):
            assert label not in line, line
    ids = lambda text: [line.split("]")[0] for line in text.splitlines() if line[:2] in ("[A", "[P", "[M")]  # noqa: E731
    links = lambda text: [line.rsplit(" ", 1)[-1] for line in text.splitlines() if line[:2] in ("[A", "[P", "[M")]  # noqa: E731
    assert ids(shown) == ids(saved) and links(shown) == links(saved)
    # Everything above the list is as saved.
    assert shown.split("\n## 参考文献\n", 1)[0] == saved.split("\n## References\n", 1)[0]
    assert saved == path.read_text(encoding="utf-8")


# ── The credibility notes in a Chinese report (#950) ─────────────────────
# Each entry's note is its source's credibility_reason, which
# source_pipeline.py writes in English. Until #950 a Chinese report showed it
# in English after the Chinese label "依据：", seen on the live site on
# 2026-12-11.

def _shown_note(note, legend):
    entry = ("[A1] A title. Some Journal. Published: 2021-05-01. Accessed: 2026-10-21. Type: academic_paper. "
             f"Credibility: high. Rationale: {note}. https://doi.org/10.1/x\n")
    shown = report_for_display("# 报告\n\n正文 [A1]。\n\n## References\n\n" + legend + "\n\n" + entry)
    line = next(line for line in shown.splitlines() if line.startswith("[A1]"))
    assert line.endswith(" https://doi.org/10.1/x"), line
    return line.split("依据：" if legend == ZH_LEGEND else "Rationale: ", 1)[1].removesuffix(" https://doi.org/10.1/x")


@pytest.mark.parametrize(("note", "chinese"), [
    # "1 citations" as reports saved before #949 have it, and "1 citation" as written since.
    ("OpenAlex record: DOI resolves; journal record (peer-review status not independently verified), 1 citations",
     "OpenAlex 记录：DOI 可解析；期刊记录（同行评审状态未经独立核实），被引 1 次。"),
    ("OpenAlex record: DOI resolves; journal record (peer-review status not independently verified), 1 citation",
     "OpenAlex 记录：DOI 可解析；期刊记录（同行评审状态未经独立核实），被引 1 次。"),
    ("Secondary patent aggregator record; verify bibliographic and legal status against the issuing office; "
     "publication year: 2016; legal scope still requires claim review. Applicant: as listed by Google Patents, "
     "which notes its list may be inaccurate; not a legal title search",
     "二手专利聚合平台记录；请向授权机构核实著录信息和法律状态；公开年份：2016；法律保护范围仍须经权利要求审查。"
     "申请人：依据 Google Patents 所列，该网站注明其列表可能不准确；并非法律权属检索。"),
    ("Company-style content candidate inferred from URL shape; ownership and first-party attribution are "
     "unverified. Corroborate claims at the original source",
     "根据网址形态推断的公司类内容候选；所有权和第一方归属均未核实。请在原始来源处佐证相关说法。"),
    ("Financial news host finance.yahoo.com; content may be syndicated. Hosting does not establish the original "
     "release author or first-party company provenance. Verify attribution and claims against the original source",
     "财经新闻网站 finance.yahoo.com；内容可能为转载。刊载于该网站既不能确定原始发布者，也不能确定内容出自公司本身。"
     "请对照原始来源核实出处和说法。"),
    ("Official medicines or medical-device regulator record", "药品或医疗器械监管机构的官方记录。"),
])
def test_a_chinese_report_shows_the_notes_in_chinese_and_an_english_one_as_written(note, chinese):
    assert _shown_note(note, ZH_LEGEND) == chinese
    assert _shown_note(note, EN_LEGEND) == note + "."


def test_a_note_the_table_does_not_know_is_shown_as_written():
    # A wording an older run wrote, and a known sentence followed by an unknown one.
    for note in ("PubMed indexed: peer-reviewed biomedical journal (Blood Cancer J)",
                 "Official government source; authoritative within its stated scope. A sentence added later"):
        assert _shown_note(note, ZH_LEGEND) == note + "."


def _notes_source_pipeline_writes():
    """Every note source_pipeline.py can write, with sample values in its fields.

    A note is what is assigned to a credibility_reason, a profile's third
    value (_market_source_profile) or _grade_unreviewed's note (it hands back
    the note it was given otherwise). A field that
    is a name given only text (record_description, age_note, summary_basis)
    takes each of those texts; a note added to (credibility_reason + ...) is
    listed on its own, so it is empty here, and so is a note given a page's
    year (_note_with_page_year), whose year part is listed with the note that
    first had it; any other field is a number.
    """
    tree = ast.parse((ROOT / "src/academic_agent/source_pipeline.py").read_text(encoding="utf-8"))

    def is_text(node):
        return (isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, str))
                or (isinstance(node, ast.IfExp) and is_text(node.body) and is_text(node.orelse)))

    texts = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and is_text(node.value):
            texts.setdefault(node.targets[0].id, []).append(node.value)

    def render(node):
        if isinstance(node, ast.Constant):
            return [str(node.value)]
        if isinstance(node, ast.JoinedStr):
            return ["".join(parts) for parts in itertools.product(*map(render, node.values))]
        if isinstance(node, ast.FormattedValue):
            return render(node.value)
        if isinstance(node, ast.BinOp):
            return [left + right for left in render(node.left) for right in render(node.right)]
        if isinstance(node, ast.IfExp):
            return render(node.body) + render(node.orelse)
        if getattr(node, "id", getattr(node, "attr", None)) == "credibility_reason":
            return [""]
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_note_with_page_year":
            return render(node.args[0])
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_format_citations":
            return ["1 citation", "1,234 citations"]
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_zero_citation_age_clause":
            return [
                "1 year after publication",
                "9 years after publication",
                "200 days after publication",
                "after publication date unknown",
            ]
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_newly_published_age":
            return ["1 day ago", "45 days ago"]
        if isinstance(node, ast.Name) and node.id in texts:
            return [text for value in texts[node.id] for text in render(value)]
        return ["7"]

    def assigned(scope, name):
        return [node.value for node in ast.walk(scope) if isinstance(node, (ast.Assign, ast.AugAssign)) and any(
            getattr(target, "id", getattr(target, "attr", None)) == name
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))]

    written = assigned(tree, "credibility_reason")
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "credibility_reason":
            written.append(node.value)
        elif isinstance(node, ast.Call) and ast.unparse(node.func) == "_grade_unreviewed":
            written.append(node.args[1])
        elif isinstance(node, ast.FunctionDef) and node.name == "_grade_unreviewed":
            written += assigned(node, "note")
        elif isinstance(node, ast.FunctionDef) and node.name == "_market_source_profile":
            written += [ret.value.elts[2] for ret in ast.walk(node)
                        if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)]
    return [note.strip() for value in written for note in render(value) if note.strip()]


def test_every_note_source_pipeline_writes_has_a_chinese_entry():
    """A note added to source_pipeline.py without a Chinese entry fails here."""
    notes = _notes_source_pipeline_writes()
    assert len(set(notes)) > 40, "the walk no longer finds the notes"
    assert [note for note in notes if note_in_chinese(note) is None] == []
    assert [note for note in notes if note_in_chinese(note, "Traditional Chinese") is None] == []


def test_every_simplified_credibility_part_has_a_traditional_translation():
    """Every entry in credibility_notes_zh._PARTS carries a non-empty Traditional translation."""
    from academic_agent import credibility_notes_zh

    assert len(credibility_notes_zh._PARTS) > 40
    for english, simplified, traditional in credibility_notes_zh._PARTS:
        assert simplified.strip() and traditional.strip(), english
        if english != r"\.":
            assert "信息" not in traditional, traditional
            assert "数据" not in traditional, traditional
            assert "网站" not in traditional, traditional
    # Verify Taiwan terminology on representative notes.
    patent_tw = note_in_chinese(
        "Secondary patent aggregator record; verify bibliographic and legal status against the issuing office; "
        "publication year: 2024; legal scope still requires claim review.",
        "Traditional Chinese",
    )
    assert patent_tw is not None and "資訊" in patent_tw
    stale_tw = note_in_chinese(
        "Stale market data (published 2020): commercial market estimates >3 years old have low reliability.",
        "Traditional Chinese",
    )
    assert stale_tw is not None and "資料" in stale_tw
    site_tw = note_in_chinese(
        "News-style page inferred from URL shape; the site is on none of the approved news lists, "
        "and its publisher and ownership are unverified. Corroborate claims at the original source.",
        "Traditional Chinese",
    )
    assert site_tw is not None and "網站" in site_tw
    # An unknown part still falls back to None in Traditional Chinese too.
    assert note_in_chinese("An unknown future rationale.", "Traditional Chinese") is None


def test_paper_age_notes_translate_new_and_legacy_forms_in_chinese():
    cases = (
        (
            "DOI, title, and topic matched; evidence summary uses Crossref abstract. "
            "0 citations 9 years after publication — treat findings conservatively; "
            "independent corroboration recommended.",
            "发表 9 年后被引 0 次——请审慎对待其结论，建议独立佐证。",
        ),
        (
            "DOI, title, and topic matched; evidence summary uses Crossref abstract. "
            "0 citations 200 days after publication — treat findings conservatively; "
            "independent corroboration recommended.",
            "发表 200 天后被引 0 次——请审慎对待其结论，建议独立佐证。",
        ),
        (
            "DOI, title, and topic matched; evidence summary uses Crossref abstract. "
            "0 citations after 3471d since publication — treat findings conservatively; "
            "independent corroboration recommended.",
            "发表 3471 天后被引 0 次——请审慎对待其结论，建议独立佐证。",
        ),
        (
            "OpenAlex record: DOI resolves; journal record (peer-review status not independently verified). "
            "Newly published (45 days ago); 0 citations is expected, not a quality signal.",
            "新近发表（45 天前）；被引 0 次属正常，并非质量信号。",
        ),
        (
            "OpenAlex record: DOI resolves; journal record (peer-review status not independently verified). "
            "Newly published (45d ago); 0 citations is expected, not a quality signal.",
            "新近发表（45 天前）；被引 0 次属正常，并非质量信号。",
        ),
    )
    for note, expected_part in cases:
        shown = _shown_note(note, ZH_LEGEND)
        assert expected_part in shown, shown


def _reference_entry(source_id, title, publisher):
    return (f"[{source_id}] {title}. {publisher}. Published: 2024-02-15. Accessed: 2026-12-13. "
            f"Type: patent. Credibility: high. Rationale: Some rationale. https://e.test/{source_id.lower()}\n")


def _shown_reference_line(entry, legend):
    shown = report_for_display("# 报告\n\n正文 [P4]。\n\n## References\n\n" + legend + "\n\n" + entry)
    return next(line for line in shown.splitlines() if line.startswith("["))


@pytest.mark.parametrize("legend", [ZH_LEGEND, EN_LEGEND])
def test_a_cut_title_keeps_its_ellipsis_in_both_languages(legend):
    # The saved line carries "..." plus the separator full stop ("....");
    # collapsing the run alone showed "and a . Acme AG" (seen live 2026-12-11).
    for title in ("US20240050623A1 - An implant comprising magnesium alloy and a ...",
                  "US20240050623A1 - An implant comprising magnesium alloy and a …"):
        line = _shown_reference_line(_reference_entry("P4", title, "Acme AG"), legend)
        assert "US20240050623A1 - An implant comprising magnesium alloy and a …. Acme AG." in line, line
        assert "..." not in line and "a . Acme" not in line, line


@pytest.mark.parametrize("legend", [ZH_LEGEND, EN_LEGEND])
def test_a_title_ending_in_one_stop_still_shows_one(legend):
    line = _shown_reference_line(_reference_entry("P4", "A title ending in a stop.", "Some Journal"), legend)
    assert "A title ending in a stop. Some Journal." in line, line
    assert ".." not in line and "…." not in line, line


_A5_TITLE = "An Integrated Multi-Sensor UAV System for Early Wildfire Detection and Risk Assessment"


@pytest.mark.parametrize("legend,published", [(EN_LEGEND, "Published:"), (ZH_LEGEND, "发布：")])
@pytest.mark.parametrize("database", ["OpenAlex", "Semantic Scholar"])
def test_an_academic_entry_does_not_name_its_database_as_the_publisher(legend, published, database):
    # Seen live 2026-12-15: "[A5] An Integrated … Risk Assessment. OpenAlex.
    # Published: …", where a reader expects the venue (#1090).
    entry = _reference_entry("A5", _A5_TITLE, database).replace("Type: patent", "Type: academic_paper")
    line = _shown_reference_line(entry, legend)
    assert line.startswith(f"[A5] {_A5_TITLE}. {published}"), line
    assert database not in line, line


@pytest.mark.parametrize("legend", [EN_LEGEND, ZH_LEGEND])
def test_a_journal_and_non_academic_entries_keep_their_publisher(legend):
    journal = _reference_entry("A1", "Wildfire detection", "Remote Sensing").replace(
        "Type: patent", "Type: academic_paper")
    assert "[A1] Wildfire detection. Remote Sensing. " in _shown_reference_line(journal, legend)
    # Only an academic entry's publisher is a venue placeholder; a patent or
    # market row naming the database is shown as saved.
    for source_id in ("P2", "M3"):
        line = _shown_reference_line(_reference_entry(source_id, "A title", "OpenAlex"), legend)
        assert f"[{source_id}] A title. OpenAlex. " in line, line


_PATENT_NOTE = (
    "Secondary patent aggregator record; verify bibliographic and legal status against the issuing office; "
    "publication year: 2017; legal scope still requires claim review."
)
_PATENT_APPLICANT = (
    " Applicant: as listed by Google Patents, which notes its list may be inaccurate; not a legal title search."
)
_PATENT_NOTE_NO_YEAR = (
    "Secondary patent aggregator record; verify bibliographic and legal status against the issuing office; "
    "legal scope still requires claim review."
)


def _dated_entry(source_id: str, published: str, note: str, kind: str = "patent") -> str:
    return (
        f"[{source_id}] A title. Acme AG. Published: {published}. Accessed: 2026-10-21. "
        f"Type: {kind}. Credibility: medium. Rationale: {note}. https://e.test/{source_id.lower()}\n"
    )


@pytest.mark.parametrize(("legend", "shown_date"), [
    (EN_LEGEND, "Published: 2017. Accessed: 2026-10-21."),
    (ZH_LEGEND, "发布：2017 · 访问：2026-10-21"),
    (report_display._LEGENDS["Traditional Chinese"], "發布：2017 · 存取：2026-10-21"),
])
def test_a_patent_known_only_by_year_shows_only_the_year(legend, shown_date):
    saved = "# Report\n\nText [P2].\n\n## References\n\n" + legend + "\n\n" + _dated_entry("P2", "2017-01-01", _PATENT_NOTE)
    shown = report_for_display(saved)
    line = next(line for line in shown.splitlines() if line.startswith("[P2]"))
    assert shown_date in line, line
    assert "2017-01-01" not in shown


@pytest.mark.parametrize(("source_id", "published", "note", "expected"), [
    ("P2", "2017-01-02", _PATENT_NOTE, "Published: 2017-01-02."),
    ("P2", "2017-01-01", _PATENT_NOTE + _PATENT_APPLICANT, "Published: 2017-01-01."),
    ("P2", "2017-01-01", _PATENT_NOTE_NO_YEAR, "Published: 2017-01-01."),
    ("P2", "2017-01-01", _PATENT_NOTE.replace("2017", "2016"), "Published: 2017-01-01."),
    ("A1", "2017-01-01", _PATENT_NOTE, "Published: 2017-01-01."),
    ("M1", "2017-01-01", _PATENT_NOTE, "Published: 2017-01-01."),
])
def test_a_patent_date_stays_whole_unless_the_year_is_the_only_date(source_id, published, note, expected):
    kind = {"A": "academic_paper", "P": "patent", "M": "market_report"}[source_id[0]]
    line = _shown_reference_line(_dated_entry(source_id, published, note, kind), EN_LEGEND)
    assert expected in line, line
    assert published in line


@pytest.mark.parametrize(("legend", "expected"), [
    (EN_LEGEND, "Published: n.d. Accessed:"),
    (ZH_LEGEND, "发布：未注明"),
])
def test_a_patent_without_a_date_keeps_n_d(legend, expected):
    entry = _dated_entry("P2", "n.d.", _PATENT_NOTE_NO_YEAR)
    line = _shown_reference_line(entry, legend)
    assert expected in line, line


def test_the_patent_note_copies_are_the_ones_source_pipeline_writes():
    from academic_agent import source_pipeline

    assert report_display._APPLICANT_NOTE == source_pipeline._APPLICANT_NOTE
    sample = "; publication year: 2017; legal scope still requires claim review."
    assert source_pipeline._NOTE_YEAR.search(sample)
    found = report_display._PUBLICATION_YEAR.search(sample)
    assert found is not None and found.group("year") == "2017"


def test_individual_inventor_is_chinese_in_a_chinese_report_and_as_saved_in_an_english_one():
    named = _reference_entry("P5", "WO2018104965A1 - Something", "Individual inventor: A; B")
    zh = _shown_reference_line(named, ZH_LEGEND)
    assert "个人发明人：A; B. 发布：" in zh and "Individual inventor" not in zh, zh
    tw = _shown_reference_line(named, report_display._LEGENDS["Traditional Chinese"])
    assert "個人發明人：A; B. 發布：" in tw and "Individual inventor" not in tw, tw
    en = _shown_reference_line(named, EN_LEGEND)
    assert "Individual inventor: A; B. Published:" in en, en

    alone = _reference_entry("P5", "WO2018104965A1 - Something", "Individual inventor")
    zh = _shown_reference_line(alone, ZH_LEGEND)
    assert "个人发明人. 发布：" in zh and "个人发明人：" not in zh, zh
    tw = _shown_reference_line(alone, report_display._LEGENDS["Traditional Chinese"])
    assert "個人發明人. 發布：" in tw and "個人發明人：" not in tw, tw
    en = _shown_reference_line(alone, EN_LEGEND)
    assert "Individual inventor. Published:" in en, en


def test_a_traditional_chinese_report_shows_chinese_reference_labels_throughout():
    """#1487: paper, patent and market entries (dated and undated) carry no English labels."""
    entries = (
        "[A1] Solid-state electrolyte study. Nature Energy. Published: 2024-05-02. Accessed: 2026-12-01. "
        "Type: academic_paper. Credibility: high. Rationale: DOI, title, and topic matched; "
        "evidence summary uses Crossref abstract.. https://doi.org/10.1/a1\n\n"
        "[A2] Undated preprint. arXiv. Published: n.d.. Accessed: 2026-12-01. "
        "Type: academic_paper. Credibility: low. Rationale: Unknown future note.. https://arxiv.org/abs/2401.00001\n\n"
        "[P1] US20240050623A1 - Solid separator - Google Patents. Individual inventor: Lin Mei. "
        "Published: 2024-05-02. Accessed: 2026-12-01. Type: patent. Credibility: medium. "
        "Rationale: Secondary patent aggregator record; verify bibliographic and legal status against "
        "the issuing office; publication year: 2024; legal scope still requires claim review.. "
        "https://patents.google.com/patent/US20240050623A1/en\n\n"
        "[P2] WO2020111222A1 - Separator - Google Patents. Individual inventor. "
        "Published: n.d.. Accessed: 2026-12-01. Type: patent. Credibility: medium. "
        "Rationale: Official WIPO or EPO patent database record.. https://patents.google.com/patent/WO2020111222A1/en\n\n"
        "[M1] Battery forecast. Example Firm. Published: 2022-03-10. Accessed: 2026-12-01. "
        "Type: market_report. Credibility: low. Rationale: Stale market data (published 2022): "
        "commercial market estimates >3 years old have low reliability.. https://e.test/m1\n\n"
        "[M2] Market note. Example Firm. Published: n.d.. Accessed: 2026-12-01. "
        "Type: company_disclosure. Credibility: medium. Rationale: Press release wire service; "
        "primary for attributed company announcements.. https://e.test/m2\n"
    )
    saved = (
        "# 報告\n\n正文 [A1][A2][P1][P2][M1][M2]。\n\n## References\n\n"
        + report_display._LEGENDS["Traditional Chinese"]
        + "\n\n"
        + entries
    )
    shown = report_for_display(saved)
    refs = shown.split("## 參考文獻", 1)[1]
    for english_label in ("Published:", "Accessed:", "Type:", "Credibility:", "Rationale:",
                          "Individual inventor", "n.d."):
        assert english_label not in refs, (english_label, refs)
    assert ("發布：2024-05-02 · 存取：2026-12-01 · 類型：學術論文 · 可信度：高 · "
            "依據：DOI、標題與主題皆相符；證據摘要取自 Crossref 摘要。") in refs
    assert ("發布：未註明 · 存取：2026-12-01 · 類型：學術論文 · 可信度：低 · "
            "依據：Unknown future note.") in refs
    assert ("個人發明人：Lin Mei. 發布：2024-05-02 · 存取：2026-12-01 · 類型：專利 · 可信度：中 · "
            "依據：二手專利彙整平台紀錄；請向核發機構核實書目資訊與法律狀態；公開年份：2024；"
            "法律保護範圍須經" in refs or "法律保護範圍仍須經請求項審查。" in refs)
    assert ("個人發明人. 發布：未註明 · 存取：2026-12-01 · 類型：專利 · 可信度：中 · "
            "依據：WIPO 或 EPO 官方專利資料庫紀錄。") in refs
    assert ("發布：2022-03-10 · 存取：2026-12-01 · 類型：市場報告 · 可信度：低 · "
            "依據：市場資料陳舊（發布於 2022 年）：超過 3 年的商業市場估算可靠性較低。") in refs
    assert ("發布：未註明 · 存取：2026-12-01 · 類型：公司揭露資訊 · 可信度：中 · "
            "依據：新聞稿發布平台；對具名的公司公告而言屬一手來源。") in refs

    # Simplified, English and Japanese lists have their own labels.
    zh_shown = report_for_display(saved.replace(report_display._LEGENDS["Traditional Chinese"], ZH_LEGEND))
    assert "发布：2024-05-02 · 访问：2026-12-01 · 类型：学术论文 · 可信度：高 · 依据：" in zh_shown
    assert "个人发明人：Lin Mei." in zh_shown
    en_shown = report_for_display(saved.replace(report_display._LEGENDS["Traditional Chinese"], EN_LEGEND))
    assert "Published: 2024-05-02. Accessed: 2026-12-01. Type: Academic paper. Credibility: high. Rationale:" in en_shown
    ja_shown = report_for_display(
        saved.replace(report_display._LEGENDS["Traditional Chinese"], report_display._LEGENDS["Japanese"])
    )
    assert "発行：2024-05-02 · アクセス：2026-12-01 · 種類：学術論文 · 信頼性：高 · 根拠：" in ja_shown


def test_uploaded_paper_placeholder_doi_is_shown_as_a_phrase_without_link():
    from academic_agent import pdf_extractor

    assert report_display._UPLOAD_PLACEHOLDER_PREFIX == pdf_extractor._PLACEHOLDER_DOI_PREFIX
    note = (
        "Uploaded paper; document identity and claim support have not been independently checked. "
        "The document text carries no DOI or arXiv identifier and arXiv lists no record with this title. "
        "The identifier shown is an upload placeholder, not a registered DOI."
    )
    entries = (
        "[A1] Solid Electrolyte Study. Kim et al.. Published: 2024-05-01. Accessed: 2026-12-27. "
        f"Type: academic_paper. Credibility: medium. Rationale: {note}. "
        "https://doi.org/10.0000/uploaded-a93f17cc55\n\n"
        "[A2] Real DOI Paper. Some Journal. Published: 2024-05-01. Accessed: 2026-12-27. "
        f"Type: academic_paper. Credibility: high. Rationale: {note}. "
        "https://doi.org/10.1234/uploaded-x\n\n"
        "[A3] Other 10.0000 Paper. Some Journal. Published: 2024-05-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: high. Rationale: OpenAlex record. "
        "https://doi.org/10.0000/other-x\n\n"
        "[A4] No Hyphen Paper. Some Journal. Published: 2024-05-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: high. Rationale: OpenAlex record. "
        "https://doi.org/10.0000/uploaded\n\n"
        "[A5] Preprint Paper. arXiv. Published: 2024-05-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: medium. Rationale: arXiv preprint. "
        "https://arxiv.org/abs/2401.12345\n"
    )
    cases = (
        (EN_LEGEND, "Uploaded paper, no public link", "Published: 2024-05-01.", "Type: Academic paper.",
         "Credibility: medium."),
        (ZH_LEGEND, "上传的论文，没有公开链接", "发布：2024-05-01", "类型：学术论文", "可信度：中"),
        (report_display._LEGENDS["Japanese"], "Uploaded paper, no public link", "発行：2024-05-01",
         "種類：学術論文", "信頼性：中"),
    )
    for legend, phrase, date_text, type_text, tier_text in cases:
        shown = report_for_display("# 报告\n\n正文 [A1]。\n\n## References\n\n" + legend + "\n\n" + entries)
        by_id = {line.split("]", 1)[0][1:]: line for line in shown.splitlines() if line.startswith("[A")}
        a1 = by_id["A1"]
        assert a1.endswith(phrase), a1
        assert "10.0000/uploaded-a93f17cc55" not in a1
        assert "upload placeholder" not in a1
        for kept in ("Solid Electrolyte Study", "Kim et al", date_text, type_text, tier_text,
                     "not been independently checked"):
            assert kept in a1, (legend, kept, a1)
        assert by_id["A2"].endswith("https://doi.org/10.1234/uploaded-x")
        assert "upload placeholder" in by_id["A2"]
        assert by_id["A3"].endswith("https://doi.org/10.0000/other-x")
        assert by_id["A4"].endswith("https://doi.org/10.0000/uploaded")
        assert by_id["A5"].endswith("https://arxiv.org/abs/2401.12345")
        for other in ("A2", "A3", "A4", "A5"):
            assert phrase not in by_id[other], (other, by_id[other])


# Korean delivery saves an English gate over a Korean reference legend; German
# saves its own gate. Both must read as sentences without altering that record.
_LOCAL_SCOPE = {
    "Korean": {
        "label": "평가 범위",
        "orientation": "방향성 보고서: 의사결정 맥락이 제시되지 않아 특정 의사결정자에 대한 GO / NO-GO 판단은 제시하지 않습니다.",
        "decision_context_incomplete": "의사결정 맥락이 불완전하여 특정 의사결정자에 대한 GO / NO-GO 판단은 제시하지 않습니다.",
        "decision_support": "의사결정 지원: 제시된 맥락에 따라 이 의사결정자에 대한 GO / NO-GO 판단을 제시할 수 있으며, 결론은 인용된 근거에 따릅니다.",
        "not_allowed": "특정 의사결정자에 대한 GO / NO-GO 판단은 제시하지 않습니다.",
        "not_established": "성공 기준이 제시되지 않아 보고서의 판단 기준값은 모두 분석자의 제안입니다.",
        "user_supplied_unapproved": "성공 기준이 제시되었지만 의사결정자의 확인을 받지 않았습니다.",
        "owner_approved": "의사결정자가 성공 기준을 승인했습니다.",
        "caveat": "승인된 기준이라고 명시되지 않은 추가 판단 기준값은 모두 분석자의 제안이며, 인용된 벤치마크는 의사결정자의 승인을 뜻하지 않습니다.",
    },
    "German": {
        "label": "Geltungsbereich dieser Bewertung",
        "orientation": "Orientierungsbericht: Es wurde kein Entscheidungskontext angegeben, daher gibt er kein GO / NO-GO für bestimmte Entscheidungsträger.",
        "decision_context_incomplete": "Der Entscheidungskontext ist unvollständig, daher wird kein GO / NO-GO für bestimmte Entscheidungsträger gegeben.",
        "decision_support": "Entscheidungsunterstützung: Der angegebene Kontext erlaubt ein GO / NO-GO für diese Entscheidungsträger; maßgeblich bleiben die zitierten Belege.",
        "not_allowed": "Es wird kein GO / NO-GO für bestimmte Entscheidungsträger gegeben.",
        "not_established": "Es wurden keine Erfolgskriterien angegeben, daher sind alle Schwellenwerte im Bericht Analystenvorschläge.",
        "user_supplied_unapproved": "Erfolgskriterien wurden angegeben, aber nicht von den Entscheidungsträgern bestätigt.",
        "owner_approved": "Die Entscheidungsträger haben die Erfolgskriterien genehmigt.",
        "caveat": "Jeder zusätzliche Entscheidungsschwellenwert ist ein Analystenvorschlag, sofern er nicht ausdrücklich als genehmigt gekennzeichnet ist; ein zitierter Benchmark belegt keine Genehmigung.",
    },
    "Hindi": {
        "label": "इस आकलन का दायरा",
        "orientation": "अभिमुखीकरण रिपोर्ट: कोई निर्णय-संदर्भ नहीं दिया गया, इसलिए यह किसी विशेष निर्णयकर्ता के लिए GO / NO-GO नहीं देती।",
        "decision_context_incomplete": "निर्णय-संदर्भ अधूरा है, इसलिए किसी विशेष निर्णयकर्ता के लिए GO / NO-GO नहीं दिया जाता।",
        "decision_support": "निर्णय सहायता: दिया गया संदर्भ इस निर्णयकर्ता के लिए GO / NO-GO की अनुमति देता है; उद्धृत साक्ष्य ही इसका आधार बना रहता है।",
        "not_allowed": "किसी विशेष निर्णयकर्ता के लिए GO / NO-GO नहीं दिया जाता।",
        "not_established": "सफलता मानदंड नहीं दिए गए, इसलिए रिपोर्ट के सभी सीमा-मान विश्लेषक के प्रस्ताव हैं।",
        "user_supplied_unapproved": "सफलता मानदंड दिए गए, लेकिन निर्णयकर्ता ने उनकी पुष्टि नहीं की।",
        "owner_approved": "निर्णयकर्ता ने सफलता मानदंडों को स्वीकृति दी है।",
        "caveat": "कोई भी अतिरिक्त निर्णय सीमा-मान विश्लेषक का प्रस्ताव है, जब तक उसे स्पष्ट रूप से निर्णयकर्ता द्वारा स्वीकृत न बताया गया हो; उद्धृत मानक से यह स्वीकृति स्थापित नहीं होती।",
    },
    "Russian": {
        "label": "Рамки этой оценки",
        "orientation": "Ориентировочный обзор: контекст решения не указан, поэтому GO / NO-GO для конкретного лица, принимающего решение, не даётся.",
        "decision_context_incomplete": "Контекст решения неполон, поэтому GO / NO-GO для конкретного лица, принимающего решение, не даётся.",
        "decision_support": "Поддержка решения: указанный контекст позволяет дать GO / NO-GO для этого лица, принимающего решение; определяющими остаются процитированные данные.",
        "not_allowed": "GO / NO-GO для конкретного лица, принимающего решение, не даётся.",
        "not_established": "Критерии успеха не указаны, поэтому все пороговые значения в отчёте — предложения аналитика.",
        "user_supplied_unapproved": "Критерии успеха указаны, но лицо, принимающее решение, их не подтвердило.",
        "owner_approved": "Лицо, принимающее решение, утвердило критерии успеха.",
        "caveat": "Любой дополнительный порог решения — предложение аналитика, если прямо не указано, что он утверждён лицом, принимающим решение; процитированный ориентир такого утверждения не означает.",
    },
    "Arabic": {
        "label": "نطاق هذا التقييم",
        "orientation": "موجز توجيهي: لم يُقدَّم سياق للقرار، لذا لا يقدّم GO / NO-GO لصانع قرار بعينه.",
        "decision_context_incomplete": "سياق القرار غير مكتمل، لذا لا يُقدَّم GO / NO-GO لصانع قرار بعينه.",
        "decision_support": "دعم القرار: يتيح السياق المقدَّم إصدار GO / NO-GO لصانع القرار هذا، ويبقى الحكم للأدلة المستشهد بها.",
        "not_allowed": "لا يُقدَّم GO / NO-GO لصانع قرار بعينه.",
        "not_established": "لم تُقدَّم معايير للنجاح، لذا فإن جميع العتبات الواردة في التقرير مقترحات من المحلل.",
        "user_supplied_unapproved": "قُدِّمت معايير للنجاح، لكن صانع القرار لم يؤكدها.",
        "owner_approved": "وافق صانع القرار على معايير النجاح.",
        "caveat": "أي عتبة قرار إضافية هي اقتراح من المحلل ما لم يُذكر صراحةً أنها معتمدة من صانع القرار، والاستشهاد بمعيار مرجعي لا يعني موافقة صانع القرار.",
    },
}


def _local_report(language, **context):
    report = _delivered(language, **context)
    if language == "Korean":
        report = report.replace("*Reference codes: **A** = Academic paper*", report_display._LEGENDS[language])
        assert "**Assessment applicability (code-derived):**" in report
    return report


@pytest.mark.parametrize("language", ["Korean", "German"])
@pytest.mark.parametrize(("mode", "context", "provenance"), [
    ("orientation", {}, "not_established"),
    ("decision_context_incomplete", {"decision_owner": "An office"}, "not_established"),
    ("decision_context_incomplete", {"decision_owner": "An office"}, "user_supplied_unapproved"),
    ("decision_context_incomplete", {"decision_owner": "An office"}, "owner_approved"),
    ("decision_support", SUPPORT, "not_established"),
    ("decision_support", SUPPORT, "user_supplied_unapproved"),
    ("decision_support", SUPPORT, "owner_approved"),
])
def test_local_scope_delivers_the_saved_gate_in_the_headings_language(language, mode, context, provenance):
    """#1077: a Korean gate used English; German showed mode/provenance codes."""
    criteria = {} if provenance == "not_established" else {
        "success_criteria": "Nitrate below 10 mg/L",
        "success_criteria_authority": "owner_approved" if provenance == "owner_approved" else None,
    }
    saved = _local_report(language, **context, **criteria)
    before = saved.encode()
    copy = _LOCAL_SCOPE[language]
    sentences = [copy[mode], copy[provenance]]
    if provenance != "not_established":
        sentences.append(copy["caveat"])
    expected = f"**{copy['label']}:** " + " ".join(sentences)
    head, rest = report_display.display_parts(saved)
    assert head == "# Report\n\n" + expected
    assert head + rest == report_for_display(saved)
    assert "Scope of this assessment" not in head and "Mode" not in head and "not_established" not in head
    assert HEADING_TRANSLATIONS[language][1] in rest
    assert saved.encode() == before and "`" + mode + "`" in saved


@pytest.mark.parametrize("language", ["Korean", "German"])
def test_local_scope_reads_permission_in_the_saved_paragraphs_language(language):
    """A support code cannot upgrade a gate whose actual permission is absent."""
    saved = _local_report(language, **SUPPORT)
    own = "English" if language == "Korean" else language
    from academic_agent.report_applicability import _COPY
    allowed = _COPY[own]["allowed"]
    assert allowed in saved
    shown = report_for_display(saved.replace(allowed, _COPY[own]["not_allowed"]))
    assert _LOCAL_SCOPE[language]["not_allowed"] in shown
    assert _LOCAL_SCOPE[language]["decision_support"] not in shown


@pytest.mark.parametrize("language", ["Korean", "German"])
@pytest.mark.parametrize("fault", ["unknown_mode", "unknown_provenance", "inconsistent_permission"])
def test_local_scope_preserves_unrecognised_or_inconsistent_saved_words(language, fault):
    """Translation cannot manufacture a trustworthy permission from an odd gate."""
    from academic_agent.report_applicability import _COPY
    saved = _local_report(language)
    own = "English" if language == "Korean" else language
    if fault == "unknown_mode":
        saved = saved.replace("`orientation`", "`future_mode`")
    elif fault == "unknown_provenance":
        saved = saved.replace("`not_established`", "`future_provenance`")
    else:
        saved = saved.replace(_COPY[own]["not_allowed"], _COPY[own]["allowed"])
    head, _rest = report_display.display_parts(saved)
    assert "Mode `" in head and _LOCAL_SCOPE[language]["label"] not in head


def test_korean_scope_and_prose_can_use_the_recorded_output_language():
    """Without a legend the recorded output language supplies the missing signal."""
    saved = _delivered("Korean").replace("Evidence is thin [A1].", "**not established**이다 [A1].")
    shown = report_for_display(saved, "Korean")
    assert "**평가 범위:** 방향성 보고서:" in shown
    assert "**미확정**이다 [A1]." in shown and "## 요약" in shown
    assert "**Scope of this assessment:**" in report_for_display(saved)


def test_hindi_scope_uses_the_recorded_output_language():
    """#1153: a Hindi report showed its English scope paragraph and the mode as English words."""
    saved = _delivered("Hindi", **SUPPORT, success_criteria="Nitrate below 10 mg/L",
                       success_criteria_authority="owner_approved")
    copy = _LOCAL_SCOPE["Hindi"]
    shown = report_for_display(saved, "Hindi")
    assert shown.startswith("# Report\n\n**इस आकलन का दायरा:** " + " ".join(
        [copy["decision_support"], copy["owner_approved"], copy["caveat"]]) + "\n\n")
    assert "Scope of this assessment" not in shown
    assert "**Scope of this assessment:**" in report_for_display(saved)


def test_arabic_orientation_scope_uses_the_recorded_output_language():
    """#1132: an Arabic report with no decision context showed its scope paragraph in English."""
    saved = _delivered("Arabic")
    shown = report_for_display(saved, "Arabic")
    assert shown.startswith(
        "# Report\n\n**نطاق هذا التقييم:** موجز توجيهي: لم يُقدَّم سياق للقرار، لذا لا يقدّم GO / NO-GO "
        "لصانع قرار بعينه. لم تُقدَّم معايير للنجاح، لذا فإن جميع العتبات الواردة في التقرير مقترحات من المحلل.\n\n"
    ), shown
    assert "Scope of this assessment" not in shown
    assert "**Scope of this assessment:**" in report_for_display(saved)


def test_russian_owner_approved_scope_uses_the_recorded_output_language():
    """#1132: a Russian decision-support report showed its scope paragraph in English."""
    saved = _delivered("Russian", **SUPPORT, success_criteria="Nitrate below 10 mg/L",
                       success_criteria_authority="owner_approved")
    copy = _LOCAL_SCOPE["Russian"]
    shown = report_for_display(saved, "Russian")
    assert shown.startswith("# Report\n\n**Рамки этой оценки:** " + " ".join(
        [copy["decision_support"], copy["owner_approved"], copy["caveat"]]) + "\n\n"), shown
    assert "Scope of this assessment" not in shown
    assert "**Scope of this assessment:**" in report_for_display(saved)


def test_portuguese_scope_mode_and_not_established():
    """#1142: Portuguese reports show their scope, mode words and not established in Portuguese."""
    saved = _delivered(
        "Portuguese",
        **SUPPORT,
        success_criteria="Nitrato < 10 mg/L",
        success_criteria_authority="owner_approved",
    )
    shown = report_for_display(saved, "Portuguese")
    expected = (
        "**Escopo desta avaliação:** Apoio à decisão: o contexto informado permite um "
        "GO / NO-GO para este tomador de decisão; a evidência citada continua sendo o que decide. "
        "O tomador de decisão aprovou os critérios de sucesso. "
        "Qualquer limiar de decisão adicional é uma proposta do analista, salvo indicação "
        "expressa de que foi aprovado pelo tomador de decisão; uma referência citada não "
        "estabelece essa aprovação."
    )
    assert expected in shown
    assert "**Scope of this assessment:**" not in shown
    assert "**Scope of this assessment:**" in report_for_display(saved)


def _market_entry(source_id: str, source_type: str, note: str) -> str:
    return (f"[{source_id}] Some page. Example. Published: 2026-04-22. Accessed: 2026-11-08. "
            f"Type: {source_type}. Credibility: medium. Rationale: {note}. "
            f"https://example.test/{source_id.lower()}")


def test_url_shape_source_types_match_source_pipeline_constants():
    from academic_agent import source_pipeline

    assert report_display._URL_SHAPE_NOTES == {
        "reputable_news": source_pipeline._NEWS_URL_SHAPE_NOTE,
        "company_disclosure": source_pipeline._URL_SHAPE_CANDIDATE_NOTE,
        "other": source_pipeline._ORG_URL_SHAPE_NOTE,
    }


@pytest.mark.parametrize(("legend", "guessed", "kept"), [
    (
        EN_LEGEND,
        {
            "reputable_news": "Type: News-style page (unverified). Credibility: medium.",
            "company_disclosure": "Type: Company-style page (unverified). Credibility: medium.",
            "other": "Type: Organisation site (unverified). Credibility: medium.",
        },
        {
            "reputable_news": "Type: News report. Credibility: medium.",
            "company_disclosure": "Type: Company disclosure. Credibility: medium.",
            "market_report": "Type: Market report. Credibility: medium.",
            "other": "Type: Other. Credibility: medium.",
        },
    ),
    (
        ZH_LEGEND,
        {
            "reputable_news": "类型：新闻类网页（未核实） · 可信度：中",
            "company_disclosure": "类型：公司类网页（未核实） · 可信度：中",
            "other": "类型：机构网站（未核实） · 可信度：中",
        },
        {
            "reputable_news": "类型：新闻报道 · 可信度：中",
            "company_disclosure": "类型：公司披露 · 可信度：中",
            "market_report": "类型：市场报告 · 可信度：中",
            "other": "类型：其他 · 可信度：中",
        },
    ),
    (
        report_display._LEGENDS["Traditional Chinese"],
        {
            "reputable_news": "類型：新聞類網頁（未核實） · 可信度：中",
            "company_disclosure": "類型：公司類網頁（未核實） · 可信度：中",
            "other": "類型：機構網站（未核實） · 可信度：中",
        },
        {
            "reputable_news": "類型：新聞報導 · 可信度：中",
            "company_disclosure": "類型：公司揭露資訊 · 可信度：中",
            "market_report": "類型：市場報告 · 可信度：中",
            "other": "類型：其他 · 可信度：中",
        },
    ),
    (
        report_display._LEGENDS["Japanese"],
        {
            "reputable_news": "種類：ニュース形式のページ（未確認） · 信頼性：中",
            "company_disclosure": "種類：企業サイト形式のページ（未確認） · 信頼性：中",
            "other": "種類：団体のサイト（未確認） · 信頼性：中",
        },
        {
            "reputable_news": "種類：報道記事 · 信頼性：中",
            "company_disclosure": "種類：企業の開示情報 · 信頼性：中",
            "market_report": "種類：市場レポート · 信頼性：中",
            "other": "種類：その他 · 信頼性：中",
        },
    ),
])
def test_url_shape_source_types_change_only_when_type_and_note_match(legend, guessed, kept):
    from academic_agent import source_pipeline

    notes = {
        "reputable_news": source_pipeline._NEWS_URL_SHAPE_NOTE,
        "company_disclosure": source_pipeline._URL_SHAPE_CANDIDATE_NOTE,
        "other": source_pipeline._ORG_URL_SHAPE_NOTE,
    }
    for source_type, note in notes.items():
        entry = _market_entry("M1", source_type, note)
        line = _shown_reference_line(entry, legend)
        assert guessed[source_type] in line, line
        assert kept[source_type] not in line, line
        limited = _market_entry(
            "M1",
            source_type,
            f"{note} The site limited the rate of requests (HTTP 429) when the address was checked, "
            "so the address was not confirmed.",
        )
        assert guessed[source_type] in _shown_reference_line(limited, legend)

    for source_type, note in (
        ("reputable_news", "Editorial source on the approved general-news list; verify primary claims."),
        ("company_disclosure", "Press release wire service; primary for attributed company announcements."),
        ("company_disclosure", "Company page checked directly."),
        ("other", "Encyclopedia entry (tertiary source): useful for named operators and deployment history; "
                  "verify each claim against the primary sources it cites."),
    ):
        line = _shown_reference_line(_market_entry("M1", source_type, note), legend)
        assert kept[source_type] in line, line

    for source_type, note in (
        ("market_report", notes["company_disclosure"]),
        ("market_report", notes["reputable_news"]),
        ("company_disclosure", notes["other"]),
        ("company_disclosure", notes["reputable_news"]),
        ("reputable_news", notes["company_disclosure"]),
        ("other", notes["reputable_news"]),
    ):
        line = _shown_reference_line(_market_entry("M1", source_type, note), legend)
        assert kept[source_type] in line, line
        assert guessed["reputable_news"] not in line and guessed["company_disclosure"] not in line
        assert guessed["other"] not in line


# The entries of a list in the other ten languages (#1828), written out from
# the issue rather than read from the module, so that a word changed there by
# mistake fails here: a paper, a market page without a date, and a page known
# only by its address.
_TRANSLATED_ENTRIES = {
    "Japanese": (
        "発行：2021-05-01 · アクセス：2026-10-21 · 種類：学術論文 · 信頼性：高 · 根拠：",
        "発行：記載なし · アクセス：2026-10-21 · 種類：市場レポート · 信頼性：中 · 根拠：",
        "発行：2026-04-22 · アクセス：2026-11-08 · 種類：ニュース形式のページ（未確認） · 信頼性：低 · 根拠：",
    ),
    "Korean": (
        "발행: 2021-05-01 · 접속: 2026-10-21 · 유형: 학술 논문 · 신뢰도: 높음 · 근거: ",
        "발행: 날짜 없음 · 접속: 2026-10-21 · 유형: 시장 보고서 · 신뢰도: 중간 · 근거: ",
        "발행: 2026-04-22 · 접속: 2026-11-08 · 유형: 뉴스 형식 페이지(미확인) · 신뢰도: 낮음 · 근거: ",
    ),
    "German": (
        "Veröffentlicht: 2021-05-01 · Abgerufen: 2026-10-21 · Art: Wissenschaftliche Arbeit · Glaubwürdigkeit: hoch · Begründung: ",
        "Veröffentlicht: o. D. · Abgerufen: 2026-10-21 · Art: Marktbericht · Glaubwürdigkeit: mittel · Begründung: ",
        "Veröffentlicht: 2026-04-22 · Abgerufen: 2026-11-08 · Art: Nachrichtenartige Seite (ungeprüft) · Glaubwürdigkeit: gering · Begründung: ",
    ),
    "French": (
        "Publié : 2021-05-01 · Consulté : 2026-10-21 · Type : Article scientifique · Fiabilité : élevée · Justification : ",
        "Publié : s. d. · Consulté : 2026-10-21 · Type : Étude de marché · Fiabilité : moyenne · Justification : ",
        "Publié : 2026-04-22 · Consulté : 2026-11-08 · Type : Page de type actualité (non vérifiée) · Fiabilité : faible · Justification : ",
    ),
    "Spanish": (
        "Publicado: 2021-05-01 · Consultado: 2026-10-21 · Tipo: Artículo académico · Fiabilidad: alta · Justificación: ",
        "Publicado: s. f. · Consultado: 2026-10-21 · Tipo: Informe de mercado · Fiabilidad: media · Justificación: ",
        "Publicado: 2026-04-22 · Consultado: 2026-11-08 · Tipo: Página de tipo noticia (sin verificar) · Fiabilidad: baja · Justificación: ",
    ),
    "Italian": (
        "Pubblicato: 2021-05-01 · Consultato: 2026-10-21 · Tipo: Articolo scientifico · Affidabilità: alta · Motivazione: ",
        "Pubblicato: s.d. · Consultato: 2026-10-21 · Tipo: Rapporto di mercato · Affidabilità: media · Motivazione: ",
        "Pubblicato: 2026-04-22 · Consultato: 2026-11-08 · Tipo: Pagina di tipo notizia (non verificata) · Affidabilità: bassa · Motivazione: ",
    ),
    "Portuguese": (
        "Publicado: 2021-05-01 · Acessado: 2026-10-21 · Tipo: Artigo acadêmico · Credibilidade: alta · Justificativa: ",
        "Publicado: s.d. · Acessado: 2026-10-21 · Tipo: Relatório de mercado · Credibilidade: média · Justificativa: ",
        "Publicado: 2026-04-22 · Acessado: 2026-11-08 · Tipo: Página de tipo notícia (não verificada) · Credibilidade: baixa · Justificativa: ",
    ),
    "Russian": (
        "Опубликовано: 2021-05-01 · Дата обращения: 2026-10-21 · Тип: Научная статья · Достоверность: высокая · Обоснование: ",
        "Опубликовано: б. д. · Дата обращения: 2026-10-21 · Тип: Отчёт о рынке · Достоверность: средняя · Обоснование: ",
        "Опубликовано: 2026-04-22 · Дата обращения: 2026-11-08 · Тип: Страница новостного типа (не проверено) · Достоверность: низкая · Обоснование: ",
    ),
    "Arabic": (
        "النشر: 2021-05-01 · الاطلاع: 2026-10-21 · النوع: ورقة أكاديمية · الموثوقية: عالية · الأساس: ",
        "النشر: دون تاريخ · الاطلاع: 2026-10-21 · النوع: تقرير سوق · الموثوقية: متوسطة · الأساس: ",
        "النشر: 2026-04-22 · الاطلاع: 2026-11-08 · النوع: صفحة إخبارية الطابع (غير متحقق منها) · الموثوقية: منخفضة · الأساس: ",
    ),
    "Hindi": (
        "प्रकाशित: 2021-05-01 · देखा गया: 2026-10-21 · प्रकार: शोध पत्र · विश्वसनीयता: उच्च · आधार: ",
        "प्रकाशित: तिथि नहीं · देखा गया: 2026-10-21 · प्रकार: बाज़ार रिपोर्ट · विश्वसनीयता: मध्यम · आधार: ",
        "प्रकाशित: 2026-04-22 · देखा गया: 2026-11-08 · प्रकार: समाचार जैसा पेज (असत्यापित) · विश्वसनीयता: निम्न · आधार: ",
    ),
}


@pytest.mark.parametrize("language", _TRANSLATED_ENTRIES)
def test_an_entry_has_the_labels_of_the_language_its_list_is_headed_in(language):
    from academic_agent import source_pipeline

    note = source_pipeline._NEWS_URL_SHAPE_NOTE
    page = _market_entry("M2", "reputable_news", note).replace("Credibility: medium", "Credibility: low")
    saved = _bare(EN_LEGEND, "## Executive Summary\n\nEvidence is thin [A1].\n").replace(ENTRIES, f"{ENTRIES}\n{page}\n")
    shown = report_for_display(saved, language)
    dated, undated, by_address = _TRANSLATED_ENTRIES[language]
    assert f"\n{HEADING_TRANSLATIONS[language][-1]}\n" in shown
    assert [line for line in shown.splitlines() if line.startswith("[")] == [
        f"[A1] A title ending in a stop. Some Journal. {dated}OpenAlex record, 12 citations. https://doi.org/10.1/x",
        f"[M1] A market page. Yahoo. {undated}Commercial market estimate. https://e.test/m1",
        f"[M2] Some page. Example. {by_address}{note} https://example.test/m2",
    ]


def test_url_shape_source_types_keep_citation_index_fields():
    import json
    import shutil
    import subprocess
    from academic_agent import source_pipeline

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    entries = "\n\n".join([
        _market_entry("M1", "reputable_news", source_pipeline._NEWS_URL_SHAPE_NOTE),
        _market_entry("M2", "company_disclosure", source_pipeline._URL_SHAPE_CANDIDATE_NOTE),
        _market_entry("M3", "other", source_pipeline._ORG_URL_SHAPE_NOTE),
    ])
    expected_labels = {
        "en": ("News-style page (unverified)", "Company-style page (unverified)", "Organisation site (unverified)"),
        "zh": ("新闻类网页（未核实）", "公司类网页（未核实）", "机构网站（未核实）"),
        "tw": ("新聞類網頁（未核實）", "公司類網頁（未核實）", "機構網站（未核實）"),
        "ja": ("ニュース形式のページ（未確認）", "企業サイト形式のページ（未確認）", "団体のサイト（未確認）"),
    }
    legends = {
        "en": EN_LEGEND,
        "zh": ZH_LEGEND,
        "tw": report_display._LEGENDS["Traditional Chinese"],
        "ja": report_display._LEGENDS["Japanese"],
    }
    docs = {"saved": "# Report\n\nText [M1][M2][M3].\n\n## References\n\n" + EN_LEGEND + "\n\n" + entries + "\n"}
    for key, legend in legends.items():
        shown = report_for_display(
            "# Report\n\nText [M1][M2][M3].\n\n## References\n\n" + legend + "\n\n" + entries + "\n"
        )
        for source_id, label in zip(("M1", "M2", "M3"), expected_labels[key], strict=True):
            line = next(line for line in shown.splitlines() if line.startswith(f"[{source_id}]"))
            expected = (
                f"类型：{label} ·" if key == "zh"
                else f"類型：{label} ·" if key == "tw"
                else f"種類：{label} ·" if key == "ja"
                else f"Type: {label}."
            )
            assert expected in line, (key, source_id, line)
        docs[key] = shown
    result_js = ROOT / "web" / "static" / "js" / "result.js"
    script = (
        f"import {{ citationIndex }} from {json.dumps(result_js.as_uri())};\n"
        "const input = JSON.parse(await new Response(process.stdin).text());\n"
        "const out = Object.fromEntries(Object.entries(input).map(([k, v]) => [k, Object.fromEntries(citationIndex(v))]));\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        input=json.dumps(docs),
        text=True,
        capture_output=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    for key in legends:
        assert parsed[key] == parsed["saved"], key
        for source_id in ("M1", "M2", "M3"):
            entry = parsed[key][source_id]
            assert entry["label"] == "Some page. Example"
            assert entry["published"] == "2026-04-22"
            assert entry["credibility"] == "medium"


def test_unread_patent_pages_note_is_added_to_references_by_language():
    saved_en = _delivered("English")
    assert report_for_display(saved_en, "English", unread_patent_pages=((), 0)) == report_for_display(saved_en, "English")
    assert report_for_display(saved_en, "English", unread_patent_pages=([], 3)) == report_for_display(saved_en, "English")

    one = report_for_display(saved_en, "English", unread_patent_pages=(("P2",), 3))
    assert (
        "\n\n1 of 3 patent pages could not be read this time. "
        "Applicants and dates may be missing for: P2.\n\n[A1]"
    ) in one
    head, rest = report_display.display_parts(saved_en, "English", unread_patent_pages=(("P2",), 3))
    assert head + rest == one

    all_three = report_for_display(saved_en, "English", unread_patent_pages=(("P1", "P2", "P3"), 3))
    assert (
        "3 of 3 patent pages could not be read this time. "
        "Applicants and dates may be missing for: P1, P2, P3."
    ) in all_three

    zh = report_for_display(_delivered("Simplified Chinese"), "Simplified Chinese",
                            unread_patent_pages=(("P1", "P3"), 4))
    assert "这次有 2 个专利页面没有读到（共 4 个），以下专利可能缺少申请人和日期：P1, P3。" in zh

    zh_tw = report_for_display(_delivered("Traditional Chinese"), "Traditional Chinese",
                               unread_patent_pages=(("P1", "P3"), 4))
    assert "這次有 2 個專利頁面沒有讀到（共 4 個），以下專利可能缺少申請人和日期：P1, P3。" in zh_tw

    # Two pages of five, so that a text with the two numbers swapped fails.
    expected = {
        "Spanish": (
            "Esta vez no se pudieron leer 2 de 5 páginas de patentes. "
            "Pueden faltar solicitantes y fechas en: P1, P3."
        ),
        "Portuguese": (
            "Desta vez não foi possível ler 2 de 5 páginas de patentes. "
            "Podem faltar requerentes e datas em: P1, P3."
        ),
        "French": (
            "Cette fois, 2 pages de brevets sur 5 n'ont pas pu être lues. "
            "Des déposants et des dates peuvent manquer pour : P1, P3."
        ),
        "German": (
            "Diesmal konnten 2 von 5 Patentseiten nicht gelesen werden. "
            "Anmelder und Daten können fehlen bei: P1, P3."
        ),
        "Italian": (
            "Questa volta non è stato possibile leggere 2 pagine di brevetti su 5. "
            "Potrebbero mancare richiedenti e date per: P1, P3."
        ),
        "Japanese": (
            "今回は特許ページ 5 件のうち 2 件を読み取れませんでした。"
            "次の特許では出願人と日付が欠けている可能性があります：P1, P3。"
        ),
        "Korean": (
            "이번에는 특허 페이지 5개 중 2개를 읽지 못했습니다. "
            "다음 특허에는 출원인과 날짜가 빠져 있을 수 있습니다: P1, P3."
        ),
        "Russian": (
            "В этот раз не удалось прочитать страницы патентов: 2 из 5. "
            "Заявители и даты могут отсутствовать для: P1, P3."
        ),
        "Arabic": (
            "تعذّرت هذه المرة قراءة 2 من أصل 5 من صفحات براءات الاختراع. "
            "قد تكون أسماء مقدّمي الطلبات والتواريخ ناقصة في: P1, P3."
        ),
        "Hindi": (
            "इस बार 5 में से 2 पेटेंट पृष्ठ पढ़े नहीं जा सके। "
            "इन पेटेंटों में आवेदक और तिथियाँ छूटी हो सकती हैं: P1, P3।"
        ),
    }
    for language, sentence in expected.items():
        shown = report_for_display(_delivered(language), language, unread_patent_pages=(("P1", "P3"), 5))
        assert sentence in shown, language
        assert "patent pages could not be read" not in shown, language

    # A language without a text still gets the English one.
    assert report_display.unread_patent_pages_note(("P2",), 5, "Dutch") == (
        "1 of 5 patent pages could not be read this time. "
        "Applicants and dates may be missing for: P2."
    )

    no_legend = "# Report\n\n## References\n\n[P1] Title. Google. Published: 2024-01-01. Accessed: 2026-10-21. Type: patent. Credibility: high. Rationale: Note. https://patents.google.com/patent/US1/en\n"
    shown_no_legend = report_for_display(no_legend, "English", unread_patent_pages=(("P1",), 1))
    assert (
        "## References\n\n1 of 1 patent pages could not be read this time. "
        "Applicants and dates may be missing for: P1.\n\n[P1]"
    ) in shown_no_legend


def test_paper_override_labels_and_sentence_match_i18n_js():
    import re

    text = (ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    _, _, rest = text.partition("\n  English: {\n")
    assert rest
    en_block, _, zh_rest = rest.partition('\n  "Simplified Chinese": {\n')
    assert zh_rest
    zh_block, _, _ = zh_rest.partition("\n};\n")
    pair = re.compile(r'^\s*([a-z0-9_]+):\s*"([^"]*)",\s*$', re.MULTILINE)
    tables = {
        "English": dict(pair.findall(en_block)),
        "Simplified Chinese": dict(pair.findall(zh_block)),
    }
    for lang, table in tables.items():
        assert report_display.PAPER_OVERRIDE_LABELS[lang] == {
            field: table[f"paper_{field}"] for field in report_display.PAPER_OVERRIDE_FIELDS
        }
        assert report_display._PAPER_CORRECTED_COPY[lang] == (
            table["sources_a1_corrected"], table["list_sep"],
        )
    assert report_display.PAPER_OVERRIDE_LABELS["Traditional Chinese"] == {
        "core_contribution": "核心貢獻",
        "application_domain": "應用領域",
        "key_metrics": "關鍵數據",
        "delta_from_prior": "與既有研究相比的新意",
    }
    assert report_display._PAPER_CORRECTED_COPY["Traditional Chinese"] == (
        "A1 保存的內容裡，以下各項由上傳者修改過：{fields}。", "、",
    )


@pytest.mark.parametrize(("language", "one_sentence", "all_sentence", "notes_heading"), [
    (
        "English",
        "Of the text saved for A1, the uploader corrected: Key figures.",
        "Of the text saved for A1, the uploader corrected: Core contribution, Field of application, "
        "Key figures, What is new compared with earlier work.",
        "## Reviewer Notes",
    ),
    (
        "Simplified Chinese",
        "A1 保存的内容里，以下各项由上传者修改过：关键数据。",
        "A1 保存的内容里，以下各项由上传者修改过：核心贡献、应用领域、关键数据、与已有工作相比的新意。",
        "## 自动校对记录",
    ),
    (
        "Traditional Chinese",
        "A1 保存的內容裡，以下各項由上傳者修改過：關鍵數據。",
        "A1 保存的內容裡，以下各項由上傳者修改過：核心貢獻、應用領域、關鍵數據、與既有研究相比的新意。",
        "## Reviewer Notes",
    ),
    (
        "Japanese",
        "Of the text saved for A1, the uploader corrected: Key figures.",
        "Of the text saved for A1, the uploader corrected: Core contribution, Field of application, "
        "Key figures, What is new compared with earlier work.",
        "## Reviewer Notes",
    ),
])
def test_corrected_fields_sentence_in_report_languages_and_placement(
    language, one_sentence, all_sentence, notes_heading,
):
    saved = _delivered(language) + "\n## Reviewer Notes\n\n- Proofreading note.\n"
    baseline = report_for_display(saved, language)
    assert report_for_display(saved, language, corrected_fields=()) == baseline
    assert report_for_display(saved, language, corrected_fields=["title"]) == baseline
    assert one_sentence not in baseline

    one = report_for_display(saved, language, corrected_fields=["key_metrics"])
    assert one_sentence in one
    assert one.index("https://e.test/m1") < one.index(one_sentence) < one.index(notes_heading)

    reversed_all = list(reversed(report_display.PAPER_OVERRIDE_FIELDS))
    all_shown = report_for_display(saved, language, corrected_fields=reversed_all)
    assert all_sentence in all_shown
    head, rest = report_display.display_parts(saved, language, corrected_fields=reversed_all)
    assert head + rest == all_shown

    no_refs = "# Report\n\n## Executive Summary\n\nText.\n"
    assert report_for_display(
        no_refs, language, corrected_fields=report_display.PAPER_OVERRIDE_FIELDS,
    ) == report_for_display(no_refs, language)

    if language == "Traditional Chinese":
        bare_tw = "# Report\n\n" + BODY + REFERENCES
        assert all_sentence in report_for_display(
            bare_tw, "Traditional Chinese", corrected_fields=reversed_all,
        )


def test_sources_page_shows_corrected_fields_only_on_a1_in_english_and_chinese():
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    sources = {
        "academic_sources": [
            {"source_id": "A1", "title": "Uploaded paper", "publisher": "Author",
             "published_date": "2024-05-01", "accessed_date": "2026-12-27",
             "credibility_tier": "medium", "url": "https://doi.org/10.1234/a1",
             "evidence_summary": "Saved summary.", "summary_source": "abstract"},
            {"source_id": "A2", "title": "Other paper", "publisher": "Journal",
             "published_date": "2024-05-01", "accessed_date": "2026-12-27",
             "credibility_tier": "high", "url": "https://doi.org/10.1234/a2",
             "evidence_summary": "Other summary.", "summary_source": "abstract"},
        ],
        "patent_sources": [
            {"source_id": "P1", "title": "Patent", "publisher": "Firm",
             "published_date": "2023-01-01", "accessed_date": "2026-12-27",
             "credibility_tier": "medium", "url": "https://patents.google.com/patent/US1",
             "evidence_summary": "Patent summary.", "summary_source": "abstract"},
        ],
        "market_sources": [
            {"source_id": "M1", "title": "Market page", "publisher": "Firm",
             "published_date": "2025-01-01", "accessed_date": "2026-12-27",
             "credibility_tier": "medium", "url": "https://example.test/m1",
             "evidence_summary": "Market summary.", "summary_source": "search_snippet"},
        ],
    }
    saved_doc = _delivered("English")
    shown_doc = report_for_display(
        saved_doc, "English", corrected_fields=report_display.PAPER_OVERRIDE_FIELDS,
    )
    i18n_js = ROOT / "web" / "static" / "js" / "i18n.js"
    result_js = ROOT / "web" / "static" / "js" / "result.js"
    script = (
        "function makeNode(tag) {\n"
        "  return {\n"
        "    tagName: tag.toUpperCase(), className: '', textContent: '', children: [],\n"
        "    dataset: {}, attributes: {}, hidden: false, disabled: false, open: false, value: '',\n"
        "    classList: { add() {}, remove() {} },\n"
        "    append(...items) {\n"
        "      for (const item of items) {\n"
        "        this.children.push(typeof item === 'string' ? { tagName: '#TEXT', textContent: item, children: [] } : item);\n"
        "      }\n"
        "    },\n"
        "    replaceChildren(...items) { this.children = []; this.append(...items); },\n"
        "    setAttribute(k, v) { this.attributes[k] = String(v); },\n"
        "    addEventListener() {}, focus() {},\n"
        "  };\n"
        "}\n"
        "globalThis.document = { documentElement: { lang: 'en' }, activeElement: null, "
        "querySelectorAll: () => [], createElement: makeNode };\n"
        f"const {{ setLanguage }} = await import({json.dumps(i18n_js.as_uri())});\n"
        f"const {{ renderSources, citationIndex }} = await import({json.dumps(result_js.as_uri())});\n"
        "const input = JSON.parse(await new Response(process.stdin).text());\n"
        "const findAll = (node, cls, out = []) => {\n"
        "  if (String(node.className ?? '').split(/\\s+/).includes(cls)) out.push(node);\n"
        "  for (const child of node.children ?? []) findAll(child, cls, out);\n"
        "  return out;\n"
        "};\n"
        "const runCase = (lang, fields) => {\n"
        "  setLanguage(lang);\n"
        "  const tree = renderSources(input.sources, fields);\n"
        "  return Object.fromEntries(findAll(tree, 'source').map((li) => [\n"
        "    findAll(li, 'source__id')[0].textContent,\n"
        "    findAll(li, 'source__corrected').map((p) => p.textContent),\n"
        "  ]));\n"
        "};\n"
        "const allFields = ['delta_from_prior', 'key_metrics', 'application_domain', 'core_contribution', 'title'];\n"
        "process.stdout.write(JSON.stringify({\n"
        "  enOne: runCase('English', ['key_metrics']),\n"
        "  enAll: runCase('English', allFields),\n"
        "  enEmpty: runCase('English', []),\n"
        "  enUnknown: runCase('English', ['title']),\n"
        "  zhOne: runCase('Simplified Chinese', ['key_metrics']),\n"
        "  zhAll: runCase('Simplified Chinese', allFields),\n"
        "  zhEmpty: runCase('Simplified Chinese', []),\n"
        "  indexSaved: Object.fromEntries(citationIndex(input.savedDoc)),\n"
        "  indexShown: Object.fromEntries(citationIndex(input.shownDoc)),\n"
        "}));\n"
    )
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        input=json.dumps({
            "sources": sources, "savedDoc": report_for_display(saved_doc, "English"), "shownDoc": shown_doc,
        }),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["enOne"] == {
        "A1": ["Of the text saved for A1, the uploader corrected: Key figures."],
        "A2": [], "P1": [], "M1": [],
    }
    assert out["enAll"] == {
        "A1": ["Of the text saved for A1, the uploader corrected: Core contribution, Field of application, "
               "Key figures, What is new compared with earlier work."],
        "A2": [], "P1": [], "M1": [],
    }
    assert out["enEmpty"] == {"A1": [], "A2": [], "P1": [], "M1": []}
    assert out["enUnknown"] == {"A1": [], "A2": [], "P1": [], "M1": []}
    assert out["zhOne"] == {
        "A1": ["A1 保存的内容里，以下各项由上传者修改过：关键数据。"],
        "A2": [], "P1": [], "M1": [],
    }
    assert out["zhAll"] == {
        "A1": ["A1 保存的内容里，以下各项由上传者修改过：核心贡献、应用领域、关键数据、与已有工作相比的新意。"],
        "A2": [], "P1": [], "M1": [],
    }
    assert out["zhEmpty"] == {"A1": [], "A2": [], "P1": [], "M1": []}
    assert out["indexShown"] == out["indexSaved"]


_EN_PATENT_DISCLAIMER = (
    "Patent analysis is preliminary research, not legal advice or a freedom-to-operate opinion."
)
_HI_PATENT_DISCLAIMER = (
    "पेटेंट विश्लेषण केवल प्रारंभिक शोध है; यह न तो कानूनी सलाह है और न ही स्वतंत्र संचालन (Freedom-to-Operate) संबंधी राय।"
)


def test_the_english_patent_disclaimer_copy_is_the_original():
    from academic_agent import evidence

    assert report_display._PATENT_DISCLAIMER_EN == evidence._PATENT_DISCLAIMERS["English"]["text"]
    assert set(report_display._DISPLAY_PATENT_DISCLAIMERS) <= set(HEADING_TRANSLATIONS)
    assert not (set(report_display._DISPLAY_PATENT_DISCLAIMERS) & set(evidence._PATENT_DISCLAIMERS))


def test_hindi_report_shows_patent_disclaimer_in_hindi():
    saved = _delivered("Hindi").replace(
        BODY,
        BODY + "\n" + _EN_PATENT_DISCLAIMER + "\n\n## साक्ष्य की सीमाएँ\n\nकुछ सीमाएँ।\n",
    )
    before = saved
    shown = report_for_display(saved, "Hindi")
    assert shown.count(_HI_PATENT_DISCLAIMER) == 1
    assert _EN_PATENT_DISCLAIMER not in shown
    head, rest = report_display.display_parts(saved, "Hindi")
    assert head + rest == shown
    assert saved == before and _EN_PATENT_DISCLAIMER in saved


def test_patent_disclaimer_leaves_english_and_non_exact_lines_and_references_unchanged():
    saved_en = _delivered("English").replace(BODY, BODY + "\n" + _EN_PATENT_DISCLAIMER + "\n")
    shown_en = report_for_display(saved_en, "English")
    assert shown_en.count(_EN_PATENT_DISCLAIMER) == 1
    assert _HI_PATENT_DISCLAIMER not in shown_en

    saved_unrecorded = _delivered("Hindi").replace(BODY, BODY + "\n" + _EN_PATENT_DISCLAIMER + "\n")
    assert _EN_PATENT_DISCLAIMER in report_for_display(saved_unrecorded)
    assert _HI_PATENT_DISCLAIMER not in report_for_display(saved_unrecorded)

    longer_prefix = f"नोट: {_EN_PATENT_DISCLAIMER}"
    longer_suffix = f"{_EN_PATENT_DISCLAIMER} अधिक जानकारी के लिए वकील से सलाह लें।"
    indented = f"  {_EN_PATENT_DISCLAIMER}"
    saved_hindi = (
        _delivered("Hindi")
        .replace(BODY, BODY + f"\n{longer_prefix}\n\n{longer_suffix}\n\n{indented}\n")
        .replace(REFERENCES, REFERENCES + f"\n{_EN_PATENT_DISCLAIMER}\n")
        + f"\n## Reviewer Notes\n\n{_EN_PATENT_DISCLAIMER}\n"
    )
    shown_hindi = report_for_display(saved_hindi, "Hindi")
    assert _HI_PATENT_DISCLAIMER not in shown_hindi
    assert longer_prefix in shown_hindi
    assert longer_suffix in shown_hindi
    assert indented in shown_hindi
    refs_section = shown_hindi.split("\n## संदर्भ\n", 1)[1].split("\n## Reviewer Notes\n", 1)[0]
    assert refs_section.count(_EN_PATENT_DISCLAIMER) == 1
    notes_section = shown_hindi.split("\n## Reviewer Notes\n", 1)[1]
    assert notes_section.count(_EN_PATENT_DISCLAIMER) == 1


def test_simplified_chinese_mode_drops_repeated_bracket_and_keeps_distinct_bracket():
    saved_repeat = _delivered("Simplified Chinese").replace(
        BODY,
        "## 执行摘要\n\n本次评估模式为 decision_support（决策支持），依据证据 [A1]。\n",
    )
    shown_repeat = report_for_display(saved_repeat, "Simplified Chinese")
    assert "决策支持（决策支持）" not in shown_repeat
    assert "本次评估模式为决策支持，依据证据 [A1]。" in shown_repeat

    saved_distinct = _delivered("Simplified Chinese").replace(
        BODY,
        "## 执行摘要\n\n本次评估模式为 decision_support（用于试点决策），依据证据 [A1]。\n",
    )
    shown_distinct = report_for_display(saved_distinct, "Simplified Chinese")
    assert "决策支持（用于试点决策）" in shown_distinct
