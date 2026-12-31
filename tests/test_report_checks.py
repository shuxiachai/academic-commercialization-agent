"""What the PDF says of the checks is what the page says: report_checks.py against result.js.

The page's headline over the checks is worked out in result.js
(`reliabilityVerdict` over `reliabilityRows`); the PDF is made on the server,
so the rules are ported to Python. These tests run the page's own functions in
Node on the same records, read as both HTTP readers read them
(api/audit_projection.py), and require the same rows and the same sentence.
"""

from __future__ import annotations

import itertools
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from academic_agent.report_checks import COPY, checks_line, outside, rows, verdict
from api.audit_projection import project_audit_metadata

_ROOT = Path(__file__).resolve().parents[1]
_STRINGS = (_ROOT / "web/static/js/i18n.js").read_text(encoding="utf-8")
_LANGUAGES = ("English", "Simplified Chinese")

_HARNESS = """
import { readFileSync } from "node:fs";
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.document = { createElement: () => ({}), querySelectorAll: () => [], documentElement: {} };
const mod = await import("./result.mjs");
const { setLanguage } = await import("./i18n.js");
const inputs = JSON.parse(readFileSync(process.argv[2], "utf-8"));
console.log(JSON.stringify(inputs.map(({ record, language }) => {
  setLanguage(language);
  const rows = record === null ? [] : mod.reliabilityRows(record);
  return {
    rows: rows.map(row => [row.label, row.tone]),
    details: Object.fromEntries(rows.map(row => [row.id, row.detail])),
    label: mod.reliabilityVerdict(rows).label,
  };
})));
"""

# Seven checks that all ran and found nothing.
_CLEAR = {
    "source_counts": {"academic": 8, "patents": 7, "market": 9},
    "consistency": {"status": "completed", "blockers": 0, "warnings": 0},
    "quality_review": {"status": "passed"},
    "claim_grounding": {"status": "completed", "checked": 12, "ungrounded": 0, "unverifiable": 0},
    "report_audit": {"status": "completed", "findings": 0, "citation_scope_checked": 3},
    "authority_coverage": {"status": "complete"},
    "component_coverage": {"status": "complete"},
}

# What the two checks that never read a Spanish report leave in its record.
_SPANISH = {
    "consistency": None,
    "report_audit": {"status": "unavailable", "findings": 0, "reason": "unsupported_report_language"},
    "authority_coverage": {"status": "not_applicable"},
    "component_coverage": {"status": "not_applicable"},
}

# Every state a summary can be in, for each check: absent, each status, and a damaged one.
_STATES: dict[str, list] = {
    "source_counts": [None, {"academic": 0}, {"academic": 8}, {"academic": -1}],
    "consistency": [None, {"blockers": 0}, {"blockers": 2}, {"blockers": "2"}],
    "quality_review": [None, {"status": "passed"}, {"status": "fallback"}, {"status": "unavailable"},
                       {"status": "partial", "unapplied_corrections": 1}, {"status": "excellent"}],
    "claim_grounding": [None, *({"status": status, "checked": checked, "ungrounded": wrong, "unverifiable": left,
                                 "unavailable_domains": []}
                                for status in ("completed", "partial")
                                for checked, wrong, left in ((5, 0, 0), (5, 1, 0), (5, 0, 2), (0, 0, 4), (0, 0, 0))),
                        {"checked": 5, "ungrounded": 0, "unverifiable": 0},
                        {"status": "failed"}, {"status": "unavailable"}, {"status": "not_applicable"},
                        {"status": "completed", "checked": True}],
    "report_audit": [None, {"status": "completed", "findings": 0}, {"status": "completed", "findings": 2},
                     {"status": "partial", "findings": 0}, {"status": "partial", "findings": 1},
                     {"status": "failed"}, {"status": "not_applicable"},
                     {"status": "unavailable", "reason": "unsupported_report_language"}, ["damaged"]],
    "authority_coverage": [None, {"status": "complete"}, {"status": "not_applicable"},
                           {"status": "incomplete", "missing_categories": ["regulatory"]}, {"status": "incomplete"}],
    "component_coverage": [None, {"status": "complete"}, {"status": "not_applicable"},
                           {"status": "incomplete", "missing_components": ["a"]},
                           {"status": "partial", "unchecked_components": ["b"]},
                           {"status": "unchecked", "unchecked_components": ["b"]}, {"status": 1}],
    "failed_domains": [None, [], ["patents"], "patents"],
    "evidence_incomplete": [None, False, True, "yes"],
}


def _read(record: dict) -> dict:
    """The record as both HTTP readers get it: unreadable summaries set aside and named."""
    projected, unreadable = project_audit_metadata(record)
    return {**projected, "audit_metadata_unreadable": unreadable}


def _page(cases: list[tuple[dict | None, str]], work: Path) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    source = (_ROOT / "web/static/js/result.js").read_text(encoding="utf-8")
    source = source.replace('import * as api from "./api.js";', "const api = {};")
    (work / "result.mjs").write_text(source, encoding="utf-8")
    shutil.copy2(_ROOT / "web/static/js/contents.js", work / "contents.js")
    shutil.copy2(_ROOT / "web/static/js/i18n.js", work / "i18n.js")
    (work / "run.mjs").write_text(_HARNESS, encoding="utf-8")
    (work / "inputs.json").write_text(
        json.dumps([{"record": record, "language": language} for record, language in cases]), encoding="utf-8")
    result = subprocess.run([node, str(work / "run.mjs"), str(work / "inputs.json")],
                            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work)
    assert result.returncode == 0, result.stderr[:600]
    return json.loads(result.stdout)


def test_the_words_are_the_page_s():
    assert set(COPY["English"]) == set(COPY["Simplified Chinese"])
    for key in COPY["English"]:
        said = re.findall(rf'^    {key}: (".*"),$', _STRINGS, re.MULTILINE)
        assert [json.loads(text) for text in said] == [COPY[language][key] for language in _LANGUAGES], key


@pytest.mark.parametrize(("change", "english", "chinese"), [
    ({}, "All 7 checks found no problem", "7 项检查都未发现问题"),
    ({"claim_grounding": {"status": "completed", "checked": 12, "ungrounded": 2, "unverifiable": 0}},
     "1 of 7 checks flagged something to read before relying on this report (Citation check)",
     "7 项检查中有 1 项提出了提醒，使用本报告前建议先看一下（引用核查）"),
    ({"quality_review": {"status": "fallback"}, "failed_domains": ["patents"]},
     "2 of 7 checks flagged something to read before relying on this report "
     "(Independent quality review, Source coverage). "
     "The reviewer did not complete; the validated writer draft was delivered unchanged.",
     "7 项检查中有 2 项提出了提醒，使用本报告前建议先看一下（独立质量审查、来源覆盖）。"
     "审查智能体未完成；本次交付的是原样保留的已校验撰写草稿。"),
    ({"consistency": {"blockers": 1}},
     "1 of 7 checks found a conflict in this report (Report vs score)",
     "7 项检查中有 1 项发现报告存在冲突（报告与评分）"),
    # Only the conflict is in the page's headline; what was flagged is not called one.
    ({"consistency": {"blockers": 1}, "report_audit": {"status": "completed", "findings": 1}},
     "1 of 7 checks found a conflict in this report (Report vs score); "
     "1 of 7 checks flagged something to read before relying on this report (Report audit)",
     "7 项检查中有 1 项发现报告存在冲突（报告与评分）；"
     "7 项检查中有 1 项提出了提醒，使用本报告前建议先看一下（报告审计）"),
    # Some without a result: never counted among those that passed.
    ({"claim_grounding": {"status": "failed"}, "report_audit": None},
     "5 of 7 checks found no problem; 2 could not give a result",
     "7 项检查中 5 项未发现问题，2 项无法给出结论"),
    # An unreadable summary is a check without a result.
    ({"claim_grounding": {"status": "completed", "checked": "twelve"}},
     "6 of 7 checks found no problem; 1 could not give a result",
     "7 项检查中 6 项未发现问题，1 项无法给出结论"),
    # #1778: a check that never reads such a report is not one that gave no result.
    ({**_SPANISH, "claim_grounding": {"status": "partial", "checked": 5, "ungrounded": 0, "unverifiable": 0}},
     "2 of 5 checks found no problem; 1 could not give a result; 2 don't cover this report",
     "5 项检查中 2 项未发现问题，1 项无法给出结论，2 项不适用于本报告"),
    (_SPANISH, "3 of 5 checks found no problem; 2 don't cover this report", "5 项检查中 3 项未发现问题，2 项不适用于本报告"),
    ({"report_audit": {"status": "not_applicable", "findings": 0}},
     "6 of 7 checks found no problem; 1 doesn't cover this report", "7 项检查中 6 项未发现问题，1 项不适用于本报告"),
    ({"report_audit": {"status": "failed"}, "claim_grounding": {"status": "not_applicable"}},
     "5 of 7 checks found no problem; 1 could not give a result; 1 doesn't cover this report",
     "7 项检查中 5 项未发现问题，1 项无法给出结论，1 项不适用于本报告"),
    # A summary that can't be read doesn't say that the check left the report out.
    ({**_SPANISH, "consistency": {"blockers": "none"}},
     "3 of 5 checks found no problem; 1 could not give a result; 1 doesn't cover this report",
     "5 项检查中 3 项未发现问题，1 项无法给出结论，1 项不适用于本报告"),
    # Something was flagged: the line is about that alone.
    ({**_SPANISH, "failed_domains": ["patents"]},
     "1 of 5 checks flagged something to read before relying on this report (Source coverage)",
     "5 项检查中有 1 项提出了提醒，使用本报告前建议先看一下（来源覆盖）"),
])
def test_the_line_says_what_the_page_says_and_names_what_was_found(tmp_path, change, english, chinese):
    record = _read({**_CLEAR, **change})
    pages = _page([(record, language) for language in _LANGUAGES], tmp_path)
    for language, page, expected, title in zip(
            _LANGUAGES, pages, (english, chinese), ("Automated checks", "自动检查"), strict=True):
        assert verdict(rows(record), language, outside(record)) == page["label"]
        assert expected.startswith(page["label"])
        assert checks_line(record, language) == (title, expected)


def test_every_state_of_every_check_reads_as_on_the_page(tmp_path):
    """Each state alone, beside clear checks, and beside every state of each other check."""
    records = [{}, _CLEAR]
    for field, states in _STATES.items():
        records += [{field: state} for state in states] + [{**_CLEAR, field: state} for state in states]
    for (one, its), (other, others) in itertools.combinations(_STATES.items(), 2):
        records += [{**_CLEAR, one: a, other: b} for a, b in itertools.product(its, others)]
    cases = [(_read(record), language) for record in records for language in _LANGUAGES]
    assert len(cases) > 1500
    for (record, language), page in zip(cases, _page(cases, tmp_path), strict=True):
        found = rows(record)
        assert sorted([COPY[language][check], tone] for check, tone in found) == sorted(page["rows"]), record
        assert verdict(found, language, outside(record)) == page["label"], record


def test_a_traditional_chinese_pdf_names_the_checks_that_do_not_cover_the_report():
    record = _read({**_CLEAR, **_SPANISH})
    assert checks_line(record, "Traditional Chinese")[1] == "5 項檢查中有 3 項未發現問題，2 項不適用於本報告"
    # Their rows say what they said: no result, which is no pass.
    assert {check for check, tone in rows(record) if tone == "muted"} == outside(record) == {
        "rel_consistency", "rel_report_audit"}
    record = _read({**_CLEAR, **_SPANISH, "claim_grounding": {"status": "failed"}})
    assert checks_line(record, "Traditional Chinese")[1] == (
        "5 項檢查中有 2 項未發現問題，1 項無法得出結果，2 項不適用於本報告")


def test_no_checks_at_all_is_said_as_the_page_says_it(tmp_path):
    english, chinese = _page([(None, language) for language in _LANGUAGES], tmp_path)
    assert verdict([], "English") == english["label"] == "No automated check ran for this run"
    assert verdict([], "Simplified Chinese") == chinese["label"] == "本次运行没有执行自动检查"


def test_a_report_in_another_language_gets_the_english_line():
    assert checks_line(_read(_CLEAR), "Japanese") == checks_line(_read(_CLEAR), None) == (
        "Automated checks", "All 7 checks found no problem")


def test_review_fallback_note_in_all_languages_and_beside_conflict():
    fallback = _read({**_CLEAR, "quality_review": {"status": "fallback"}})
    for language in ("English", "Simplified Chinese", "Traditional Chinese"):
        _, line = checks_line(fallback, language)
        sentence = COPY[language]["rel_review_fallback"]
        ending = f"。{sentence}。" if language != "English" else f". {sentence}."
        assert line.endswith(ending), (language, line)

    for status in ("partial", "passed", "unavailable"):
        record = _read({**_CLEAR, "quality_review": {"status": status}})
        for language in ("English", "Simplified Chinese", "Traditional Chinese"):
            _, line = checks_line(record, language)
            assert COPY[language]["rel_review_fallback"] not in line, (status, language, line)

    both = _read({**_CLEAR, "consistency": {"blockers": 1}, "quality_review": {"status": "fallback"}})
    _, en_line = checks_line(both, "English")
    assert "found a conflict in this report" in en_line
    assert "flagged something to read before relying on this report" in en_line
    assert en_line.endswith(f". {COPY['English']['rel_review_fallback']}.")
    _, zh_line = checks_line(both, "Simplified Chinese")
    assert "发现报告存在冲突" in zh_line
    assert zh_line.endswith(f"。{COPY['Simplified Chinese']['rel_review_fallback']}。")


def test_zero_sources_in_one_domain_flags_source_coverage_on_page_and_pdf(tmp_path):
    empty_patent = _read({**_CLEAR, "source_counts": {"academic": 12, "patent": 0, "market": 6}})
    all_present = _read({**_CLEAR, "source_counts": {"academic": 12, "patent": 5, "market": 6}})
    failed_patent = _read({
        **_CLEAR,
        "source_counts": {"academic": 12, "patent": 0, "market": 6},
        "failed_domains": ["patent"],
    })
    pages = _page(
        [
            (empty_patent, "English"),
            (empty_patent, "Simplified Chinese"),
            (all_present, "English"),
            (all_present, "Simplified Chinese"),
            (failed_patent, "English"),
        ],
        tmp_path,
    )

    assert dict(rows(empty_patent))["rel_sources"] == "warn"
    assert checks_line(empty_patent, "English") == (
        "Automated checks",
        "1 of 7 checks flagged something to read before relying on this report (Source coverage)",
    )
    assert checks_line(empty_patent, "Simplified Chinese") == (
        "自动检查",
        "7 项检查中有 1 项提出了提醒，使用本报告前建议先看一下（来源覆盖）",
    )
    assert pages[0]["details"]["sources"] == "Patents returned no sources"
    assert "failed" not in pages[0]["details"]["sources"].lower()
    assert pages[1]["details"]["sources"] == "专利未返回来源"
    assert "失败" not in pages[1]["details"]["sources"]

    assert dict(rows(all_present))["rel_sources"] == "ok"
    assert checks_line(all_present, "English") == ("Automated checks", "All 7 checks found no problem")
    assert checks_line(all_present, "Simplified Chinese") == ("自动检查", "7 项检查都未发现问题")
    assert pages[2]["label"] == "All 7 checks found no problem"
    assert pages[3]["label"] == "7 项检查都未发现问题"

    # A real search failure still takes precedence over the zero-source message.
    assert "failed" in pages[4]["details"]["sources"].lower()
