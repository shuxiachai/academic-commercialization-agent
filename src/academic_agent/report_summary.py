"""What the PDF says beside the report: its first-page summary, page header and
footer, document information and file name.

A technology-transfer office or an investor passes the PDF on, not the page.
Until 2026-11-21 the PDF was the report's text alone: no score, no
dimensions, no source counts, no date, model or link back, no page numbers;
its document title read "(anonymous)" and its file name was the run's ID.
The page had all of these. They are put in the PDF from the same files the
page reads them from: the scorecard (/api/runs/{id}/scores), the source
registry (/sources), the run's record (/api/runs/{id}) and its saved request.
Nothing here judges anything, and no model is called.

The words are the page's where the page has them (i18n.js: the dimension
names, the grade words, the brief's labels, the comparison's decision-context
lines, the draft notices; tests/test_report_summary.py holds them equal) and
new only for what the page never says: the "no score" line, the header and
footer, the document information. English and Chinese, chosen by the
report's language as the decision card's are (decision_verdict._CARD_COPY);
any other language gets English.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import quote

from academic_agent.decision_verdict import _CARD_COPY, question_in
from academic_agent.report_brief import PROCEED, band, brief_lines

#: The five dimensions, as result.js DIMENSIONS has them, in its order.
DIMENSIONS: tuple[tuple[str, float, str], ...] = (
    ("trl_score", 9, "dim_trl"),
    ("mrl_score", 10, "dim_mrl"),
    ("patent_strength", 5, "dim_patent"),
    ("market_accessibility", 5, "dim_market"),
    ("evidence_confidence", 5, "dim_evidence"),
)

# Keyed as in i18n.js where the page has the words (the test compares them);
# the rest are the PDF's own.
COPY: dict[str, dict[str, str]] = {
    "English": {
        # i18n.js
        "dim_trl": "Technology readiness",
        "dim_mrl": "Manufacturing readiness",
        "dim_patent": "Patent position",
        "dim_market": "Market accessibility",
        "dim_evidence": "Evidence confidence",
        "band_strong": "Strong",
        "band_moderate": "Moderate",
        "band_early": "Early",
        "band_nascent": "Nascent",
        "readiness": "commercialization readiness",
        "group_academic": "Academic",
        "group_patents": "Patents",
        "group_market": "Market",
        "brief_report_says": "The report's own summary:",
        "brief_risk": "Biggest risk",
        "brief_risk_none": "The scorecard lists no risk.",
        "brief_next": "First recommended step",
        "brief_next_gate": "First thing to settle",
        "brief_next_route": "Preferred route",
        "brief_next_opportunity": "An opportunity on the scorecard",
        "brief_next_none": "The report gives no numbered recommendation.",
        "brief_next_if_proceeding": PROCEED["English"],
        "score_asset_note_shared": "This score rates the technology in the topic, not the asset described for this run.",
        "compare_context": "Decision context",
        "compare_context_orientation": "None given: an orientation brief",
        "compare_context_incomplete": "Incomplete: not all four required fields were given",
        "compare_context_given": "Given: decision support",
        "compare_context_unknown": "Not recorded",
        "trl_why_fraction": "A TRL is a whole level. The scoring agent rates readiness from 10 to 90, divided by "
                            "10, so a score can fall between two levels: {score} / 9 here. The level shown is the "
                            "nearest whole one, {name}.",
        "draft_note": "This is an unreviewed, unscored draft. The run stopped before its report was finished: "
                      "this is what the report writer wrote, before the review that checks its citations and "
                      "claims, and with no score. Do not treat it as the assessment.",
        "draft_reviewed_note": "This is a reviewed draft with no score. The run stopped before its report was "
                               "finished: this is the report after the review that checks its citations and "
                               "claims, before the scoring. Do not treat it as the assessment.",
        # The PDF's own
        "summary_title": "At a glance",
        "score_unit": "/ 100",
        "sources": "Sources",
        "sources_line": "{total} in all · {academic} academic · {patent} patents · {market} market",
        "no_score": "This run stopped before scoring, so it has no score.",
        "score_unreadable": "This run's scorecard could not be read, so no score is shown.",
        "header": "ACA · {topic}",
        "page": "Page {page} of {pages}",
        "generated": "Generated {date} UTC",
        "model": "Model: {model}",
        "run": "Run {run_id}",
        "title": "ACA assessment: {topic}",
        "title_draft": "ACA assessment (draft): {topic}",
        "subject": "A commercialization assessment of “{topic}” made by ACA (Academic Commercialization "
                   "Assessment) on {date} UTC: scores, evidence and recommendations with their sources.",
        "subject_draft": "A draft of a commercialization assessment of “{topic}” by ACA (Academic "
                         "Commercialization Assessment), from a run that stopped on {date} UTC before it "
                         "was finished; it has no score.",
        "author": "Academic Commercialization Assessment",
    },
    "Simplified Chinese": {
        "dim_trl": "技术就绪度",
        "dim_mrl": "制造就绪度",
        "dim_patent": "专利地位",
        "dim_market": "市场可及性",
        "dim_evidence": "证据置信度",
        "band_strong": "较强",
        "band_moderate": "中等",
        "band_early": "早期",
        "band_nascent": "萌芽",
        "readiness": "商业化就绪度",
        "group_academic": "学术",
        "group_patents": "专利",
        "group_market": "市场",
        "brief_report_says": "报告自己的摘要：",
        "brief_risk": "最大风险",
        "brief_risk_none": "评分卡没有列出风险。",
        "brief_next": "建议的第一步",
        "brief_next_gate": "先要确认的事",
        "brief_next_route": "首选路线",
        "brief_next_opportunity": "评分卡列出的一个机会",
        "brief_next_none": "报告没有给出编号的建议。",
        "brief_next_if_proceeding": PROCEED["Simplified Chinese"],
        "score_asset_note_shared": "评分针对课题所指的整个技术方向，不是这次运行所填的资产。",
        "compare_context": "决策场景",
        "compare_context_orientation": "未提供：方向性简报",
        "compare_context_incomplete": "不完整：四个必填项没有填全",
        "compare_context_given": "已提供：决策支持",
        "compare_context_unknown": "未记录",
        "trl_why_fraction": "TRL 按定义是整数级。评分智能体按 10 到 90 打分、再除以 10，所以分数可以落在两级之间，"
                            "这里是 {score} / 9；显示的级别取最接近的整数：{name}。",
        "draft_note": "这是一份未经审稿和打分的草稿。这次运行在报告完成前停下了：下面是报告撰写这一步写出的文字，"
                      "还没有经过核对引用和论断的审查，也没有评分。请不要把它当作评估结论。",
        "draft_reviewed_note": "这是一份已核查、未评分的草稿。这次运行在报告完成前停下了：下面是经过核对引用和论断的审查"
                               "之后的报告，还没有评分。请不要把它当作评估结论。",
        "summary_title": "评估概要",
        "score_unit": "/ 100",
        "sources": "来源",
        "sources_line": "共 {total} 个 · 学术 {academic} · 专利 {patent} · 市场 {market}",
        "no_score": "这次运行在评分前停止，没有分数。",
        "score_unreadable": "这次运行的评分无法读取，因此不显示分数。",
        "header": "ACA · {topic}",
        "page": "第 {page} 页，共 {pages} 页",
        "generated": "生成于 {date}（UTC）",
        "model": "模型：{model}",
        "run": "运行 {run_id}",
        "title": "ACA 评估：{topic}",
        "title_draft": "ACA 评估（草稿）：{topic}",
        "subject": "ACA（学术成果商业化评估）于 {date}（UTC）对“{topic}”所作的商业化评估：评分、证据和建议，均注明来源。",
        "subject_draft": "ACA（学术成果商业化评估）对“{topic}”的商业化评估草稿：这次运行于 {date}（UTC）在完成前停下，没有评分。",
        "author": "学术成果商业化评估",
    },
    "Traditional Chinese": {
        "dim_trl": "技術就緒度",
        "dim_mrl": "製造就緒度",
        "dim_patent": "專利地位",
        "dim_market": "市場可及性",
        "dim_evidence": "證據可信度",
        "band_strong": "較強",
        "band_moderate": "中等",
        "band_early": "早期",
        "band_nascent": "萌芽",
        "readiness": "商業化就緒度",
        "group_academic": "學術",
        "group_patents": "專利",
        "group_market": "市場",
        "brief_report_says": "報告本身的摘要：",
        "brief_risk": "最大風險",
        "brief_risk_none": "評分卡沒有列出風險。",
        "brief_next": "建議的第一步",
        "brief_next_gate": "須先確認的事項",
        "brief_next_route": "首選路線",
        "brief_next_opportunity": "評分卡列出的一個機會",
        "brief_next_none": "報告沒有提出編號的建議。",
        "brief_next_if_proceeding": PROCEED["Traditional Chinese"],
        "score_asset_note_shared": "評分針對主題所指的整體技術，不是這次執行所填的資產。",
        "compare_context": "決策情境",
        "compare_context_orientation": "未提供：方向性簡報",
        "compare_context_incomplete": "不完整：四個必填欄位沒有填齊",
        "compare_context_given": "已提供：決策支援",
        "compare_context_unknown": "未記錄",
        "trl_why_fraction": "TRL 依定義是整數等級。評分代理程式以 10 到 90 評分，再除以 10，所以分數可能落在兩級之間，"
                            "這裡是 {score} / 9；顯示的等級取最接近的整數：{name}。",
        "draft_note": "這是一份未經審稿、也沒有評分的草稿。這次執行在報告完成前就停止了：以下是報告撰寫這一步寫出的文字，"
                      "尚未經過查核引用與論點的審查，也沒有評分。請不要把它當成評估結論。",
        "draft_reviewed_note": "這是一份已審查、未評分的草稿。這次執行在報告完成前就停止了：以下是經過查核引用與論點的審查"
                               "之後的報告，尚未評分。請不要把它當成評估結論。",
        "summary_title": "評估摘要",
        "score_unit": "/ 100",
        "sources": "來源",
        "sources_line": "共 {total} 筆 · 學術 {academic} · 專利 {patent} · 市場 {market}",
        "no_score": "這次執行在評分前停止，沒有分數。",
        "score_unreadable": "無法讀取這次執行的評分，因此不顯示分數。",
        "header": "ACA · {topic}",
        "page": "第 {page} 頁，共 {pages} 頁",
        "generated": "產生於 {date}（UTC）",
        "model": "模型：{model}",
        "run": "執行 {run_id}",
        "title": "ACA 評估：{topic}",
        "title_draft": "ACA 評估（草稿）：{topic}",
        "subject": "ACA（學術成果商業化評估）於 {date}（UTC）對「{topic}」所做的商業化評估：評分、證據與建議，皆註明來源。",
        "subject_draft": "ACA（學術成果商業化評估）對「{topic}」的商業化評估草稿：這次執行於 {date}（UTC）在完成前停止，沒有評分。",
        "author": "學術成果商業化評估",
    },
}

# Each readiness level's sentence, as i18n.js trl_level_N has it. The English
# ones are the scorecard's own labels (evidence._trl_label); a Chinese reader is
# shown the same level in Chinese, as result.js trlText does.
TRL_LEVELS_EN: dict[str, str] = {
    "1": "TRL 1 (basic principles observed)",
    "2": "TRL 2 (technology concept formulated)",
    "3": "TRL 3 (experimental proof of concept)",
    "4": "TRL 4 (component validated in laboratory)",
    "5": "TRL 5 (component validated in relevant environment)",
    "6": "TRL 6 (system prototype demonstrated in relevant environment)",
    "7": "TRL 7 (system prototype in operational environment)",
    "8": "TRL 8 (system complete and qualified)",
    "9": "TRL 9 (actual system proven in operational environment)",
}
TRL_LEVELS_ZH: dict[str, str] = {
    "1": "TRL 1（发现并报告基本原理）",
    "2": "TRL 2（形成技术概念或应用设想）",
    "3": "TRL 3（通过实验完成概念验证）",
    "4": "TRL 4（部件在实验室环境中得到验证）",
    "5": "TRL 5（部件在相关环境中得到验证）",
    "6": "TRL 6（系统原型在相关环境中完成演示）",
    "7": "TRL 7（系统原型在实际运行环境中完成演示）",
    "8": "TRL 8（系统完成研制并通过鉴定）",
    "9": "TRL 9（实际系统已在运行环境中得到验证）",
}
TRL_LEVELS_ZH_TW: dict[str, str] = {
    "1": "TRL 1（觀察到基本原理）",
    "2": "TRL 2（形成技術概念）",
    "3": "TRL 3（以實驗完成概念驗證）",
    "4": "TRL 4（元件在實驗室環境中通過驗證）",
    "5": "TRL 5（元件在相關環境中通過驗證）",
    "6": "TRL 6（系統原型在相關環境中完成展示）",
    "7": "TRL 7（系統原型在實際運作環境中完成展示）",
    "8": "TRL 8（系統完成開發並通過認證）",
    "9": "TRL 9（實際系統已在運作環境中獲得證實）",
}
_TRL_LEVELS = {"Simplified Chinese": TRL_LEVELS_ZH, "Traditional Chinese": TRL_LEVELS_ZH_TW}
_TRL_LABEL = re.compile(r"^TRL ([1-9]) \(.+\)$", re.DOTALL)
_SOURCE_LISTS = (("academic", "academic_sources"), ("patent", "patent_sources"), ("market", "market_sources"))
_STOPPED = frozenset({"failed", "cancelled", "timeout"})
_FAILED_STATUS_COPY = {
    "English": "Run status: Failed.",
    "Simplified Chinese": "运行状态：失败。",
    "Traditional Chinese": "執行狀態：失敗。",
}


def copy_for(language: str | None) -> dict[str, str]:
    return COPY.get(language or "", COPY["English"])


def _score(value: Any, highest: float) -> bool:
    """result.js scoreNumber: a finite number in 0..highest (not a bool)."""
    return (not isinstance(value, bool) and isinstance(value, int | float)
            and value == value and 0 <= value <= highest)  # value == value refuses NaN


def js_number(value: float) -> str:
    """A number as JavaScript's String(number) writes it ("4" for 4.0, "6.5")."""
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


def fixed1(value: float) -> str:
    """Number.prototype.toFixed(1): the nearer tenth, the larger on a tie."""
    return str(Decimal(float(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _trl_text(label: str, language: str | None) -> str:
    level = _TRL_LABEL.match(label)
    if language in _TRL_LEVELS and level:
        return _TRL_LEVELS[language][level.group(1)]
    return label


def trl_level(score: Any, label: Any) -> int | None:
    """result.js trlLevel: the scorecard label's level where it has one of the
    code's shape, else the score rounded as evidence._trl_label rounds it
    (Python's round, the even level on a tie); None for neither."""
    named = _TRL_LABEL.match(label.strip()) if isinstance(label, str) else None
    if named:
        return int(named.group(1))
    return min(9, max(1, round(score))) if _score(score, 9) and score >= 1 else None


def _trl_row(scores: dict, copy: dict[str, str], language: str | None) -> tuple[str, str]:
    """The TRL row's label and its note, as the page's scorecard says them: the
    level beside the dimension, and where a score between levels comes from
    (result.js trlWhy) or, for a whole one, the level's sentence."""
    value, label = scores.get("trl_score"), scores.get("trl_label")
    level = trl_level(value, label) if _score(value, 9) and value >= 1 else None
    saved = _trl_text(label.strip(), language) if isinstance(label, str) and label.strip() else ""
    if level is None:
        return copy["dim_trl"], saved
    name = _TRL_LEVELS.get(language or "", TRL_LEVELS_EN)[str(level)]
    if float(value).is_integer():
        return f"{copy['dim_trl']} · TRL {level}", saved or name
    return f"{copy['dim_trl']} · TRL {level}", copy["trl_why_fraction"].format(score=js_number(value), name=name)


def source_counts(sources: Any) -> dict[str, int] | None:
    """How many sources the registry holds, per domain; None when it cannot be read as one."""
    if not isinstance(sources, dict):
        return None
    counts = {}
    for domain, key in _SOURCE_LISTS:
        rows = sources.get(key)
        if not isinstance(rows, list):
            return None
        counts[domain] = len(rows)
    return counts


def _context_line(mode: Any, copy: dict[str, str]) -> str:
    return copy[{
        "decision_support": "compare_context_given",
        "orientation": "compare_context_orientation",
        "decision_context_incomplete": "compare_context_incomplete",
    }.get(mode, "compare_context_unknown")]


def summary(*, state: str, scores: Any, sources: Any, mode: Any, question: dict[str, Any] | None,
            markdown: str, language: str | None, verdict: str | None = None,
            checks: tuple[str, str] | None = None, asset_given: bool = False) -> dict[str, Any]:
    """The first page's summary block, as lines of text.

    `scores` and `sources` are the run's scorecard and source registry as
    parsed JSON, or None where the file is missing or unreadable; `mode` is
    the gate's mode from the run's record; `question` the decision owner
    and the decision from its saved request; `markdown` the report as
    displayed; `verdict` the conclusion it states, for a run that was asked
    for one, or "not_stated" or "conflicting" where none can be read, which
    the brief's first step depends on; `checks` what the
    automated checks found (report_checks.checks_line), or None for a draft,
    which the page shows no checks for either; `asset_given` whether the
    run was given an asset (its gate's provided_fields), beside whose score
    the summary says the score is not that asset's. Without a readable
    overall score there is no block, only a sentence saying why (`note`): a
    run that stopped before scoring, or a scorecard that cannot be read.
    """
    copy = copy_for(language)
    overall = scores.get("overall_score") if isinstance(scores, dict) else None
    if not _score(overall, 100):
        return {"note": copy["no_score" if state in _STOPPED else "score_unreadable"]}
    rows = []
    for key, highest, label in DIMENSIONS:
        value = scores.get(key)
        valid = _score(value, highest) and value >= 1
        named, note = _trl_row(scores, copy, language) if key == "trl_score" else (copy[label], "")
        rows.append((named, f"{js_number(value)} / {js_number(highest)}" if valid else "—", note))
    counts = source_counts(sources)
    chinese = language in ("Simplified Chinese", "Traditional Chinese")
    card = _CARD_COPY.get(language or "", _CARD_COPY["English"])
    asked = []
    # A quick pick's label in the report's language (#1029).
    question = question_in(question, language)
    for key, field in (("owner", "decision_owner"), ("decision", "decision_type")):
        value = (question or {}).get(field)
        if isinstance(value, str) and value.strip():
            asked.append(f"{card[key]}{'：' if chinese else ': '}{value.strip()}")
    context = (copy["compare_context"], _context_line(mode, copy), asked)
    lines = brief_lines(scores, markdown, verdict=verdict, language=language)
    # As the page's brief: the summary line only where the report yields
    # one, the risk and the step always, saying so when there is none.
    # Uncut: a PDF has no "Show the whole sentence" button.
    # Each line is (label, text, whether the text is a quotation of the report).
    brief = [(copy["brief_report_says"], lines["summary_whole"] or lines["summary"], True)] if lines["summary"] else []
    brief.append((copy["brief_risk"], lines["risk"] or copy["brief_risk_none"], False))
    next_label = {"gate": "brief_next_gate", "route": "brief_next_route",
                  "opportunity": "brief_next_opportunity", "step": "brief_next"}.get(
        lines["next_kind"], "brief_next"
    )
    brief.append((copy[next_label], lines["next_whole"] or lines["next"] or copy["brief_next_none"], False))
    return {
        "title": copy["summary_title"],
        "score": fixed1(overall),
        "unit": copy["score_unit"],
        "band": copy["band_" + band(overall)],
        "band_key": band(overall),
        "asset_note": copy["score_asset_note_shared"] if asset_given else None,
        "readiness": copy["readiness"],
        "rows": rows,
        "sources": None if counts is None else (
            copy["sources"], copy["sources_line"].format(total=sum(counts.values()), **counts),
        ),
        "checks": checks,
        "context": context,
        "brief": brief,
    }


def report_date(run_id: str, ended_at: Any = None) -> str:
    """The day (UTC) the report was made: when the run ended, else when it started."""
    if isinstance(ended_at, str):
        try:
            ended = datetime.fromisoformat(ended_at)
        except ValueError:
            ended = None
        if ended is not None and ended.tzinfo is not None:
            return ended.astimezone(UTC).date().isoformat()
    try:
        return datetime.strptime(run_id.split("-")[0], "%Y%m%dT%H%M%SZ").date().isoformat()
    except ValueError:
        return ""


def page_text(*, topic: str, run_id: str, run_link: str | None, date: str, model: str | None,
              language: str | None, draft: bool = False) -> dict[str, Any]:
    """The words around every page, and the document information."""
    copy = copy_for(language)
    topic = " ".join(str(topic or "").split()) or run_id
    footer = [copy["generated"].format(date=date)] if date else []
    if model:
        footer.append(copy["model"].format(model=model))
    return {
        "header": copy["header"].format(topic=topic),
        "page": copy["page"],
        "link": run_link,
        "link_text": run_link if run_link else copy["run"].format(run_id=run_id),
        "footer": " · ".join(footer),
        "title": copy["title_draft" if draft else "title"].format(topic=topic),
        "subject": copy["subject_draft" if draft else "subject"].format(topic=topic, date=date),
        "author": copy["author"],
    }


def draft_note(stage: str, language: str | None) -> str:
    """What the page says above a draft (result.js draftWording), to a reader who cannot resume it."""
    copy = copy_for(language)
    return copy["draft_reviewed_note" if stage == "reviewer" else "draft_note"]


def failed_status_note(language: str | None) -> str:
    """State only the recorded failed outcome, without inferring its cause."""
    return _FAILED_STATUS_COPY.get(language or "", _FAILED_STATUS_COPY["English"])


# Characters a file name cannot carry on Windows, and control characters.
_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f]')
_NAME_LIMIT = 60


def _cut(name: str) -> str:
    """At most _NAME_LIMIT characters, at a hyphen where one is near the end."""
    if len(name) <= _NAME_LIMIT:
        return name
    head = name[:_NAME_LIMIT]
    at = head.rfind("-")
    return (head[:at] if at >= _NAME_LIMIT // 2 else head).strip("-.")


def download_names(topic: str, date: str, *, draft: bool = False, extension: str = "pdf") -> tuple[str, str]:
    """(ASCII name, UTF-8 name) for a PDF or Word download.

    "ACA-perovskite-silicon-tandem-solar-cells-2026-11-18.pdf". The UTF-8
    name keeps the topic's own letters ("ACA-特高压直流输电-2026-11-08.pdf")
    and goes in filename*; the ASCII one is the fallback for a client that
    reads only filename, and is the same name for an English topic.
    """
    if extension not in {"pdf", "docx"}:
        raise ValueError("Unsupported report download format")
    ascii_topic = unicodedata.normalize("NFKD", str(topic or "")).encode("ascii", "ignore").decode("ascii")
    slug = _cut(re.sub(r"[^a-z0-9]+", "-", ascii_topic.lower()).strip("-"))
    words = _cut(re.sub(r"\s+", "-", _UNSAFE.sub("", str(topic or "")).strip()).strip("-."))
    tail = "-".join(part for part in (date, "draft" if draft else "") if part)

    def named(middle: str) -> str:
        return "-".join(part for part in ("ACA", middle, tail) if part) + "." + extension

    fallback = named(slug or "report")
    return fallback, (named(words) if words and not words.isascii() else fallback)


def content_disposition(topic: str, date: str, *, draft: bool = False, extension: str = "pdf") -> str:
    """The header for the download: an ASCII filename and an RFC 5987 filename*."""
    fallback, name = download_names(topic, date, draft=draft, extension=extension)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"
