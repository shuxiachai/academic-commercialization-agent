"""A report in Traditional Chinese has its own words, not Simplified or English ones (#1315)."""

from __future__ import annotations

import re

import pytest

from academic_agent import decision_verdict, report_applicability, report_checks, report_display, report_summary
from academic_agent.report_brief import PROCEED
from academic_agent.run_spec import DecisionContext

TRADITIONAL, SIMPLIFIED = "Traditional Chinese", "Simplified Chinese"
TABLES = {
    "applicability": report_applicability._COPY,
    "scope": report_display._SCOPE,
    "source types": report_display.SOURCE_TYPES,
    "modes": report_display._MODE_WORDS,
    "summary": report_summary.COPY,
    "levels": report_summary._TRL_LEVELS,
    "checks": report_checks.COPY,
    "conclusion card": decision_verdict._CARD_COPY,
}
SINGLE = {
    "not established": report_display._NOT_ESTABLISHED_WORDS[TRADITIONAL],
    "upload": report_display._UPLOAD_PLACEHOLDER_TEXT[TRADITIONAL],
    "failed": report_summary._FAILED_STATUS_COPY[TRADITIONAL],
    "proceed": PROCEED[TRADITIONAL],
}


def _simplified_only(text: str) -> set[str]:
    """Characters Big5, the Traditional character set, doesn't have."""
    return {char for char in text if "\u4e00" <= char <= "\u9fff" and not char.encode("big5", errors="ignore")}


def test_the_check_sees_simplified_characters():
    assert _simplified_only("专利、市场、证据、技术") == set("专场证术")
    assert _simplified_only("專利、市場、證據、技術") == set()


@pytest.mark.parametrize("name", TABLES)
def test_each_table_has_its_own_traditional_entry(name):
    table = TABLES[name]
    simplified, traditional = table[SIMPLIFIED], table[TRADITIONAL]
    assert traditional.keys() == simplified.keys()
    for key, text in traditional.items():
        assert _simplified_only(text) == set(), key
        assert sorted(re.findall(r"{\w+}", text)) == sorted(re.findall(r"{\w+}", simplified[key])), key
        assert text != table.get("English", {}).get(key) or text == simplified[key], key


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [text for part in (value.values() if isinstance(value, dict) else value or ()) for text in _strings(part)]


@pytest.mark.parametrize("record", [
    {}, {"consistency": {"blockers": 1}, "failed_domains": {"market": "timeout"}},
    {"source_counts": {"academic": 8}, "claim_grounding": {"status": "failed"}},
    {"source_counts": {"academic": 8}, "consistency": {"blockers": 0}, "quality_review": {"status": "passed"},
     "report_audit": {"status": "completed", "findings": 2}},
])
@pytest.mark.parametrize("mode", ["orientation", "decision_support", "decision_context_incomplete", None])
def test_every_label_of_the_summary_is_traditional(record, mode):
    shown = report_summary.summary(
        state="completed", sources={"academic_sources": [{}], "patent_sources": [], "market_sources": []}, mode=mode,
        scores={"overall_score": 60, "trl_score": 7.3, "mrl_score": 6, "patent_strength": 2, "market_accessibility": 3,
                "evidence_confidence": 4, "trl_label": "TRL 7 (system prototype)", "key_risks": ["耐久性尚未證實。"]},
        question={"decision_owner": "技轉中心", "decision_type": "是否授權"}, markdown="", language=TRADITIONAL,
        asset_given=True, checks=report_checks.checks_line(record, TRADITIONAL),
    )
    texts = _strings({key: value for key, value in shown.items() if key != "band_key"})
    assert len(texts) > 20
    for text in texts:
        assert _simplified_only(text) == set() and set(re.findall("[A-Za-z]{2,}", text)) <= {"TRL"}, text


def test_the_checks_line_names_what_was_found():
    found = {"consistency": {"blockers": 1}, "failed_domains": {"market": "timeout"}}
    assert report_checks.checks_line(found, TRADITIONAL) == (
        "自動檢查", "2 項檢查中有 1 項發現報告內容互相矛盾（報告與評分）；"
        "2 項檢查中有 1 項提出提醒，使用本報告前建議先閱讀（來源涵蓋範圍）")


def test_the_conclusion_card_is_in_traditional_chinese():
    report = "# 評估\n\n## 5. 商業化機會與建議\n\n**結論：DEFER（暫緩）。**\n"
    found = decision_verdict.find_verdict(report)
    assert found["bare"] is True  # The gloss says the verdict again and gives no reason.
    card = decision_verdict.card_text({"decision_owner": "技轉中心", "decision_type": "是否授權"}, found, TRADITIONAL)
    assert (card["title"], card["headline"], card["where"]) == (
        "決策結論", "暫緩", "出自報告「5. 商業化機會與建議」一節。")
    assert card["asked"] == ["決策者：技轉中心", "待決事項：是否授權"]
    both = decision_verdict.find_verdict("結論：NO_GO。\n\n" + report)
    card = decision_verdict.card_text(None, both, TRADITIONAL)
    assert [lead for lead, _ in card["quotes"]] == ["NO-GO：", "暫緩，出自「5. 商業化機會與建議」："]


@pytest.mark.parametrize("name", SINGLE)
def test_single_words_are_traditional(name):
    assert SINGLE[name] and _simplified_only(SINGLE[name]) == set()


def test_a_made_up_report_is_shown_in_traditional_chinese():
    report = report_applicability.add_applicability_block(
        "# 學術成果商業化評估：薄膜\n\n## 執行摘要\n\n評估模式：`orientation`，依據為 not established 的資料。\n",
        decision_gate=DecisionContext().gate_snapshot(), output_language=TRADITIONAL,
    )
    assert "**評估適用範圍（由程式判定）" in report
    shown = report_display.report_for_display(report, TRADITIONAL)
    assert "**評估範圍：**方向性簡報：未提供具體的決策情境，因此不針對任何決策者提出 GO / NO-GO。未提供成功標準" in shown
    assert "評估模式：方向性簡報，依據為未確立的資料。" in shown
    assert _simplified_only(shown) == set()


@pytest.mark.parametrize(("written", "shown"), [
    ("這是 decision_support 的結論", "這是決策支援的結論"),
    ("這是 `orientation` 報告", "這是方向性簡報報告"),
    ("本項 not established 時", "本項未確立時"),
    ("TRL 7 not established", "TRL 7 未確立"),
    ("則轉為 CONDITIONAL_GO。", "則轉為 有條件 GO。"),
])
def test_a_translated_term_closes_up_with_the_chinese_around_it(written, shown):
    assert report_display.text_for_display(written, TRADITIONAL) == shown


def test_the_same_report_in_simplified_chinese_is_as_before():
    report = report_applicability.add_applicability_block(
        "# 学术成果商业化评估：薄膜\n\n## 执行摘要\n\n评估模式：`orientation`，依据为 not established 的资料。\n",
        decision_gate=DecisionContext().gate_snapshot(), output_language=SIMPLIFIED,
    )
    assert report_display.report_for_display(report, SIMPLIFIED) == (
        "# 学术成果商业化评估：薄膜\n\n"
        "**评估范围：**方向性简报：没有提供具体决策场景，因此不针对任何决策者给出 GO / NO-GO。"
        "未提供成功标准，报告中的决策门槛均为分析者建议。\n\n"
        "## 执行摘要\n\n评估模式：方向性简报，依据为未确立的资料。\n"
    )
