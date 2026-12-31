"""What the automated checks found, as the run page's headline says it.

The page says above its tabs what the checks found: "1 of 6 checks flagged
something to read before relying on this report". The PDF is what is passed
on to people who never open the page, and it said nothing about them. It is
made on the server, so the page's rules (result.js `reliabilityRows` and
`reliabilityVerdict`) are ported here. tests/test_report_checks.py runs both
on the same records, in Node, and requires the same sentence.

The record is the run's state as `api.runs.get_state` returns it, which has
already put unreadable check summaries aside and named them in
`audit_metadata_unreadable`. Nothing here judges the report: a check that
could not run is counted as one without a result, never as a passed one.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

#: (the check's key in COPY, its tone), as the page's rows have them:
#: "risk" a conflict, "warn" something flagged, "muted" no result, "ok" no problem.
Row = tuple[str, str]

# Keyed as in i18n.js; the test holds the page's two languages equal to it.
COPY: dict[str, dict[str, str]] = {
    "English": {
        "rel_title": "Automated checks",
        "rel_consistency": "Report vs score",
        "rel_review": "Independent quality review",
        "rel_review_fallback": "The reviewer did not complete; the validated writer draft was delivered unchanged",
        "rel_grounding": "Citation check",
        "rel_report_audit": "Report audit",
        "rel_sources": "Source coverage",
        "rel_authority": "Clinical authority coverage",
        "rel_components": "Combined-system evidence coverage",
        "rel_trail": "Audit trail",
        "rel_verdict_risk": "{count} of {total} checks found a conflict in this report",
        "rel_verdict_review": "{count} of {total} checks flagged something to read before relying on this report",
        "rel_verdict_clear": "All {total} checks found no problem",
        "rel_verdict_clear_one": "The only check found no problem",
        "rel_verdict_unknown": "{ok} of {total} checks found no problem; {muted} could not give a result",
        "rel_verdict_outside": "{ok} of {total} checks found no problem; {muted} could not give a result; {out} don't cover this report",
        "rel_verdict_outside_one": "{ok} of {total} checks found no problem; {muted} could not give a result; 1 doesn't cover this report",
        "rel_verdict_outside_only": "{ok} of {total} checks found no problem; {out} don't cover this report",
        "rel_verdict_outside_only_one": "{ok} of {total} checks found no problem; 1 doesn't cover this report",
        "rel_verdict_none": "No automated check ran for this run",
        "list_sep": ", ",
    },
    "Simplified Chinese": {
        "rel_title": "自动检查",
        "rel_consistency": "报告与评分",
        "rel_review": "独立质量审查",
        "rel_review_fallback": "审查智能体未完成；本次交付的是原样保留的已校验撰写草稿",
        "rel_grounding": "引用核查",
        "rel_report_audit": "报告审计",
        "rel_sources": "来源覆盖",
        "rel_authority": "临床权威来源覆盖",
        "rel_components": "复合系统证据覆盖",
        "rel_trail": "审计记录",
        "rel_verdict_risk": "{total} 项检查中有 {count} 项发现报告存在冲突",
        "rel_verdict_review": "{total} 项检查中有 {count} 项提出了提醒，使用本报告前建议先看一下",
        "rel_verdict_clear": "{total} 项检查都未发现问题",
        "rel_verdict_clear_one": "唯一一项检查未发现问题",
        "rel_verdict_unknown": "{total} 项检查中 {ok} 项未发现问题，{muted} 项无法给出结论",
        "rel_verdict_outside": "{total} 项检查中 {ok} 项未发现问题，{muted} 项无法给出结论，{out} 项不适用于本报告",
        "rel_verdict_outside_one": "{total} 项检查中 {ok} 项未发现问题，{muted} 项无法给出结论，{out} 项不适用于本报告",
        "rel_verdict_outside_only": "{total} 项检查中 {ok} 项未发现问题，{out} 项不适用于本报告",
        "rel_verdict_outside_only_one": "{total} 项检查中 {ok} 项未发现问题，{out} 项不适用于本报告",
        "rel_verdict_none": "本次运行没有执行自动检查",
        "list_sep": "、",
    },
    # For the PDF only: the page has no Traditional Chinese interface.
    "Traditional Chinese": {
        "rel_title": "自動檢查",
        "rel_consistency": "報告與評分",
        "rel_review": "獨立品質審查",
        "rel_review_fallback": "審查智能體未完成；本次交付的是原樣保留的已校驗撰寫草稿",
        "rel_grounding": "引用查核",
        "rel_report_audit": "報告稽核",
        "rel_sources": "來源涵蓋範圍",
        "rel_authority": "臨床權威來源涵蓋範圍",
        "rel_components": "複合系統證據涵蓋範圍",
        "rel_trail": "稽核紀錄",
        "rel_verdict_risk": "{total} 項檢查中有 {count} 項發現報告內容互相矛盾",
        "rel_verdict_review": "{total} 項檢查中有 {count} 項提出提醒，使用本報告前建議先閱讀",
        "rel_verdict_clear": "{total} 項檢查都未發現問題",
        "rel_verdict_clear_one": "唯一一項檢查未發現問題",
        "rel_verdict_unknown": "{total} 項檢查中有 {ok} 項未發現問題，{muted} 項無法得出結果",
        "rel_verdict_outside": "{total} 項檢查中有 {ok} 項未發現問題，{muted} 項無法得出結果，{out} 項不適用於本報告",
        "rel_verdict_outside_one": "{total} 項檢查中有 {ok} 項未發現問題，{muted} 項無法得出結果，{out} 項不適用於本報告",
        "rel_verdict_outside_only": "{total} 項檢查中有 {ok} 項未發現問題，{out} 項不適用於本報告",
        "rel_verdict_outside_only_one": "{total} 項檢查中有 {ok} 項未發現問題，{out} 項不適用於本報告",
        "rel_verdict_none": "這次執行沒有進行自動檢查",
        "list_sep": "、",
    },
}

#: The row an unreadable field belongs to, as result.js `faultRows`.
_FAULT_ROWS = {
    "consistency": "rel_consistency",
    "quality_review": "rel_review",
    "claim_grounding": "rel_grounding",
    "report_audit": "rel_report_audit",
    "authority_coverage": "rel_authority",
    "component_coverage": "rel_components",
    "source_counts": "rel_sources",
    "failed_domains": "rel_sources",
    "evidence_incomplete": "rel_trail",
}


def _grounding(found: Mapping[str, Any]) -> str:
    if found.get("status") in ("failed", "unavailable", "not_applicable"):
        return "muted"
    if found.get("ungrounded"):
        return "warn"
    # Zero unsupported of zero checked, or some left unchecked, is no pass.
    if found.get("status") == "partial" or not found.get("checked") or found.get("unverifiable"):
        return "muted"
    return "ok"


def _report_audit(found: Mapping[str, Any]) -> str | None:
    status = found.get("status")
    if status in ("failed", "unavailable"):
        return "muted"
    if found.get("findings"):
        return "warn"
    return {"partial": "muted", "not_applicable": "muted", "completed": "ok"}.get(status)


def rows(record: Mapping[str, Any]) -> list[Row]:
    """The checks of a run and how each came out, in the page's order.

    A check the record does not mention has a row only where the page gives it
    one: a run that retrieved sources should have had it, so its absence is a
    missing result.
    """
    # A recorded count, not a number of sources: the page asks whether it is there.
    source_counts = record.get("source_counts")
    retrieved = source_counts is not None
    empty_domains = (
        [domain for domain, count in source_counts.items() if not isinstance(count, bool) and count == 0]
        if isinstance(source_counts, Mapping)
        else []
    )
    absent = "muted" if retrieved else None

    consistency = record.get("consistency")
    review = record.get("quality_review")
    grounding = record.get("claim_grounding")
    audit = record.get("report_audit")
    authority = record.get("authority_coverage")
    components = record.get("component_coverage")
    found: list[tuple[str, str | None]] = [
        ("rel_consistency", "muted" if consistency is None else "risk" if consistency.get("blockers") else "ok"),
        ("rel_review", {"fallback": "warn", "partial": "warn", "passed": "ok", "unavailable": "muted"}.get(
            (review or {}).get("status"), absent)),
        ("rel_grounding", absent if grounding is None else _grounding(grounding)),
        ("rel_report_audit", absent if audit is None else _report_audit(audit)),
        ("rel_sources", "warn" if (record.get("failed_domains") or empty_domains) else "ok" if retrieved else None),
        ("rel_authority", absent if authority is None else {"incomplete": "warn", "complete": "ok"}.get(
            authority.get("status"))),
        ("rel_components", {"incomplete": "warn", "complete": "ok", "partial": "muted", "unchecked": "muted"}.get(
            (components or {}).get("status"))),
        ("rel_trail", "warn" if record.get("evidence_incomplete") else None),
    ]
    tones = {check: tone for check, tone in found if tone is not None}
    # An unreadable summary was replaced by an empty one, which is no
    # measurement: it takes a pass back, and leaves a finding as it is.
    for field in record.get("audit_metadata_unreadable") or ():
        check = _FAULT_ROWS.get(field)
        if check is not None and tones.get(check) not in ("warn", "risk"):
            tones[check] = "muted"
    return list(tones.items())


def outside(record: Mapping[str, Any]) -> set[str]:
    """The checks that never read a report like this one, as the page's `outside` rows.

    Their rows stay "muted", which is no pass; only the headline names them
    apart from a check that had something it could not decide. An unreadable
    summary doesn't say why it has no result, so it isn't one of these. Both
    callers have a report: without one the page says that no check ran.
    """
    grounding = record.get("claim_grounding") or {}
    audit = record.get("report_audit") or {}
    found = {
        "rel_consistency": record.get("consistency") is None,
        "rel_grounding": grounding.get("status") == "not_applicable",
        "rel_report_audit": audit.get("status") == "not_applicable"
        or (audit.get("status"), audit.get("reason")) == ("unavailable", "unsupported_report_language"),
    }
    unreadable = {_FAULT_ROWS.get(field) for field in record.get("audit_metadata_unreadable") or ()}
    return {check for check, its in found.items() if its} - unreadable


def verdict(found: Sequence[Row], language: str | None, outside: Collection[str] = ()) -> str:
    """The page's headline over these rows: the worst of them decides which."""
    copy = COPY.get(language or "", COPY["English"])
    if not found:
        return copy["rel_verdict_none"]
    total = len(found)
    count = {tone: sum(1 for _, its in found if its == tone) for tone in ("risk", "warn", "muted", "ok")}
    if count["risk"]:
        return copy["rel_verdict_risk"].format(count=count["risk"], total=total)
    if count["warn"]:
        return copy["rel_verdict_review"].format(count=count["warn"], total=total)
    if out := sum(1 for check, _ in found if check in outside):
        muted = count["muted"] - out
        key = "rel_verdict_outside" + ("" if muted else "_only") + ("_one" if out == 1 else "")
        return copy[key].format(ok=count["ok"], muted=muted, out=out, total=total)
    if count["muted"]:
        return copy["rel_verdict_unknown"].format(ok=count["ok"], muted=count["muted"], total=total)
    return copy["rel_verdict_clear_one"] if total == 1 else copy["rel_verdict_clear"].format(total=total)


def checks_line(record: Mapping[str, Any], language: str | None) -> tuple[str, str]:
    """The PDF's row: its label, and the headline with the checks behind it.

    The page lists its rows under the headline; the PDF names the ones that
    found something in brackets. A conflict is the page's headline even when
    other checks flagged something, so those get their own sentence here:
    in one bracket they would read as conflicts too.
    """
    chinese = language in ("Simplified Chinese", "Traditional Chinese")
    copy = COPY.get(language or "", COPY["English"])
    found = rows(record)

    def named(sentence: str, tone: str) -> str:
        names = copy["list_sep"].join(copy[check] for check, its in found if its == tone)
        return f"{sentence}（{names}）" if chinese else f"{sentence} ({names})"

    tones = {tone for _, tone in found}
    line = verdict(found, language, outside(record))
    if "risk" in tones:
        line = named(line, "risk")
        if "warn" in tones:
            flagged = copy["rel_verdict_review"].format(
                count=sum(1 for _, tone in found if tone == "warn"), total=len(found))
            line += ("；" if chinese else "; ") + named(flagged, "warn")
    elif "warn" in tones:
        line = named(line, "warn")
    if (record.get("quality_review") or {}).get("status") == "fallback":
        note = copy["rel_review_fallback"]
        line += f"。{note}。" if chinese else f". {note}."
    return copy["rel_title"], line
