"""The run page's decision brief, as far as a PDF can carry it.

The page's brief (web/static/js/result.js `decisionBrief`) puts three lines
above the report: the report's own summary sentence, the biggest risk and the
first recommended step. The risk is the scorecard's first `key_risks` entry.
The other two are sentences the page finds in the displayed report by a set of
rules written against the saved reports (each rule's comment in result.js says
what it was measured on). A PDF is made on the server, so those rules are
ported here, rule for rule; nothing is summarised, rewritten or judged, and
no model is called.

The two must agree, or a reader of the PDF and a reader of the page are told
different things about the same report. tests/test_report_brief.py runs
result.js's own functions in Node on every public sample and on the reports
saved on the maintainer's machine, and requires the same sentences here.

A port of JavaScript regular expressions needs care in four places, kept
exact on purpose rather than approximately:

- `\\s`, `\\b` and `\\w`. JavaScript's `\\b` and `\\w` are ASCII; Python's are
  Unicode ("report" followed by a Chinese character has a word boundary in
  JavaScript and none in Python). Every pattern here is compiled with
  re.ASCII, and `\\s` is spelt out as JavaScript's set (_WS), which re.ASCII
  would otherwise narrow to six characters.
- `.`, which in JavaScript stops at U+2028 and U+2029 as well (_DOT).
- `\\p{Ll}`, which Python's re lacks: tested with unicodedata instead.
- Lengths. JavaScript counts UTF-16 code units; the limits (240 characters
  for a quoted sentence, 80 for a label) are applied in those units.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# JavaScript's \s (as the inside of a class, and as a class), and its `.`.
_WS_IN = "\\t\\n\\v\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"
_WS = "[" + _WS_IN + "]"
_WS_CHARS = "\t\n\v\f\r              " \
            "    　﻿"
_DOT = "[^\\n\\r\\u2028\\u2029]"
_A = re.ASCII
_AI = re.ASCII | re.IGNORECASE


def _js(pattern: str) -> str:
    """A JavaScript pattern's \\s as JavaScript means it, in a class or out of one."""
    out: list[str] = []
    in_class = False
    at = 0
    while at < len(pattern):
        char = pattern[at]
        if char == "\\" and at + 1 < len(pattern):
            pair = pattern[at:at + 2]
            out.append((_WS_IN if in_class else _WS) if pair == "\\s" else pair)
            at += 2
            continue
        if char == "[" and not in_class:
            in_class = True
        elif char == "]" and in_class:
            in_class = False
        out.append(char)
        at += 1
    return "".join(out)


def _trim(text: str) -> str:
    return text.strip(_WS_CHARS)


def _trim_end(text: str) -> str:
    return text.rstrip(_WS_CHARS)


def _units(text: str) -> bytes:
    return text.encode("utf-16-le", "surrogatepass")


def _length(text: str) -> int:
    """String.prototype.length: UTF-16 code units."""
    return len(_units(text)) // 2


def _head(text: str, units: int) -> str:
    """String.prototype.slice(0, units)."""
    return _units(text)[:2 * units].decode("utf-16-le", "surrogatepass")


# ── result.js, in its order ──────────────────────────────────────────────

BAND_THRESHOLDS: tuple[tuple[float, str], ...] = ((70, "strong"), (55, "moderate"), (40, "early"))


def band(score: float) -> str:
    """result.js band(): the grade word's key (band_strong ...) for an overall score."""
    for floor, name in BAND_THRESHOLDS:
        if score >= floor:
            return name
    return "nascent"


# One code, bracketed: "[A1]", "(A2)" or "（P4）".
_CITATION_CODE = r"[\[(（]\s*[APM]\d+\s*[\])）]"
# What ties the codes of a group together: ",", ";", "/", "、", "and", "和", "与" or "及".
# Chinese writes no space there ("[A1]和[A2]"), and a list may run "[A1], [A2], and [P3]".
_CITATION_JOIN = r"(?:\s*[,;，；、/]\s*|[,，]?\s*(?:and|和|与|及)\s*)"
# A whole group of codes goes at once, so that no sign is left between them: one
# bracket pair around the group ("([A1]; [P2])", "（[A1]、[A2]）"), codes tied
# together in the open ("[A1] and [P2]", "[A1], [P2]"), or — as before — a single
# code or a plain list inside one bracket pair ("[A1]", "[A1, A2]") (#1626).
_CITATION_RUN = re.compile(
    _js(r"(?:[\(（]\s*" + _CITATION_CODE + r"(?:" + _CITATION_JOIN + _CITATION_CODE + r")*\s*[\)）]"
        + r"|" + _CITATION_CODE + r"(?:" + _CITATION_JOIN + _CITATION_CODE + r")+"
        + r"|[\[(（]\s*[APM]\d+(?:\s*[,;，；、]\s*[APM]\d+)*\s*[\])）])"),
    _A,
)
# The summary heading in English and in every language of report_display.HEADING_TRANSLATIONS.
_SUMMARY_HEADINGS = re.compile(
    r"executive summary|执行摘要|執行摘要|エグゼクティブサマリー|요약|zusammenfassung|résumé exécutif"
    r"|resumen ejecutivo|sintesi esecutiva|resumo executivo|Краткое резюме|الملخص التنفيذي|कार्यकारी सारांश",
    _AI,
)
# Section 5's heading in English, Chinese, Japanese, Spanish, Portuguese, French, Korean, German,
# Hindi, Russian and Arabic (#1134). re.ASCII does not fold Cyrillic case, which the page's `i` flag
# does, so the Russian words of the rules below write their first letter in both cases ("[Ээ]тап").
_RECOMMENDATION_HEADINGS = re.compile(
    r"commercialization opportunities|商业化机遇|商业化机会|商業化機遇|商業化機會|商業化の機会"
    r"|oportunidades de comercialización|oportunidades de comercialização|opportunités de commercialisation"
    r"|상업화 기회|kommerzialisierungschancen|व्यावसायीकरण के अवसर|[Вв]озможности коммерциализации|فرص التسويق التجاري",
    _AI,
)
BRIEF_SENTENCE_LIMIT = 240

_REPORT_QUALIFIER = _js(r"(?:(?:orientation(?:-mode)?|evidence-linked|commerciali[sz]ation|present|current)\s+)")
_ABOUT_THE_REPORT = re.compile(_js(
    "^(?:"
    + r"(?:this|the)\s+" + _REPORT_QUALIFIER + r"{0,2}(?:assessment|report|analysis|document|evaluation)\b"
    + r"|this\s+" + _REPORT_QUALIFIER + r"{0,2}brief\b"
    + r"|(?:this|it) is an?\s+(?:[\w-]+\s+){0,3}(?:assessment|report|analysis|evaluation|brief)\b"
    + r"|it is written in (?:orientation|decision[- ]support)\b"
    + r"|assessment mode\b|no actor-specific\b|actor-specific go\s*\/\s*no[_-]go\b"
    + r"|no decision (?:owner|context)\b|評価は" + _DOT + r"{0,12}モード"
    + r"|(?:all )?(?:conclusions|findings) (?:are|remain) (?:provisional|preliminary|tentative)\b"
    + r"|本(?:报告|评估|分析|文)|本(?:報告書?(?![\u3040-\u30ff書])|評估)|本(?:報告|評価|分析)書?は|本レポートは"
    + r"|需要(?:明确|说明|指出|明確|說明|釐清)的是|评估模式|評估模式|評価モード"
    + r"|본\s*(?:보고서는|평가는|분석은)|dieser\s+bericht\b|der\s+vorliegende\s+bericht\b"
    + r"|die\s+vorliegende\s+(?:bewertung|analyse)\b"
    + r"|cette\s+(?:[éÉ]valuation|analyse)\b|(?:ce|le\s+pr[éÉ]sent)\s+rapport\b"
    + r"|la\s+pr[éÉ]sente\s+(?:[éÉ]valuation|analyse)\b"
    # New report openings use Unicode case folding (including Cyrillic and accented capitals),
    # with an explicit boundary instead of a Unicode \b that would differ from result.js.
    + r"|(?u:(?:(?:este|el\s+presente)\s+(?:informe|análisis)|(?:esta|la\s+presente)\s+evaluación"
    + r"|(?:este|o\s+presente)\s+relatório|(?:esta|a\s+presente)\s+(?:avaliação|análise)"
    + r"|diese\s+(?:bewertung|analyse)"
    + r"|die\s+bewertung\s+(?:st[üÜ]tzt\s+sich|beruht|basiert)"
    + r"|(?:настоящий|данный|этот)\s+(?:отч[её]т|анализ)|(?:настоящая|данная|эта)\s+оценка"
    + r"|[Оо]ценка\s+(?:построена|основана|опирается)"
    + r"|(?:(?:يستند|يعتمد)\s+)?هذا\s+(?:التقرير|التقييم|التحليل)"
    + r"|le\s+corpus\s+(?:(?:validé|analysé|étudié|retenu)\s+)?(?:compte|comprend|contient|réunit|rassemble)"
    + r"|ninguna\s+de\s+las\s+(?:tres\s+)?bases"
    + r"|आकलन\s+(?:का\s+)?प्रकार|(?:जिम्मेदार\s+)?निर्णय-मालिक"
    + r"|(?:यह|इस)\s+(?:रिपोर्ट|आकलन|मूल्यांकन|विश्लेषण))(?=\s|[.,;:!?…—–،؛؟।]|$))"
    + r"|이\s*(?:보고서는|평가는|분석은)|評価対象は|この(?:報告書?|評価|分析|レポート)(?:は|では)"
    + r"|评估(?:仅(?:使用|基于)|基于|对象|采用" + _DOT + r"{0,8}模式)|評估(?:僅(?:使用|基於)|基於|對象|採用" + _DOT + r"{0,8}模式)"
    + ")"), _AI)
_REPORT_MODE = re.compile(_js(
    "本报告" + _DOT + "*(?:决策支持|导向)模式"
    + "|本報告" + _DOT + "*(?:決策支[援持]|導向|方向性)模式"
    + r"|\bthis\s+report\b" + _DOT + r"*\b(?:decision[- ]support|orientation)[\s-]mode\b"), _AI)
_TITLE_LIMIT = 60
# A summary sentence that restates the decision context the reader typed in
# ("评估对象为……，决策方为……，决策事项为……（上述决策背景为委托方提供的未经核实数据）。")
# carries the writer's note on where the context came from, repeats the
# approved success criteria, or names two or more context fields.
_CONTEXT_NOTE = re.compile(
    r"上述决策背景为委托方提供的未经核实数据|supplied by the client and not verified"
    r"|上述決策(?:背景|情境)為委[託托]方提供的未經(?:核實|查證)(?:資料|數據)"
    r"|已批准的成功标准为|已(?:批准|核准)的成功標準為|\bapproved success criteria (?:are|is)\b"
    r"|\ble contexte d[éÉ]cisionnel (?:pr[éÉ]cise|indique)\b", _AI)
_CONTEXT_FIELD = re.compile(r"决策(?:方|事项|期限)为|決策(?:方|者|事項|期限)為", _A)


def _restates_context(sentence: str) -> bool:
    return bool(_CONTEXT_NOTE.search(sentence)) or len(set(_CONTEXT_FIELD.findall(sentence))) >= 2


# A sentence that repeats the asset or the decision the reader typed in, by its
# opening words (#1774). The next one often does too, so what stands in for it
# is a sentence that names its source.
_RESTATES_INPUT = re.compile(
    r"^(?:the asset under (?:assessment|review) is\b|l['’]actif [éÉ]valu[éÉ] est\b"
    r"|gegenstand (?:dieser|der vorliegenden) (?:bewertung|analyse) ist\b"
    r"|(?:拟|擬)(?:许可|投资|评估|授權|投資|評估)的?(?:资产|資產)(?:为|是|為)|(?:評価)?対象資産は"
    r"|a decis[ãÃ]o fornecida [éÉ]|يقيم هذا التقرير)", _AI)
_ARABIC_VOWEL_MARKS = re.compile(r"[\u064b-\u0652]")


def _restates_input(sentence: str) -> bool:
    return bool(_RESTATES_INPUT.search(_ARABIC_VOWEL_MARKS.sub("", sentence)))


_NEVER_ENDS = re.compile(_js(
    r"(?:^|[\s(\[“\"'‘/—-])(?:e\.g|i\.e|vs|cf|et al|approx|ca|Dr|Inc|Ltd|Corp|Co|Nos?|Figs?|U\.S|U\.K)\Z"), _A)
_LEADING_ENUMERATOR = re.compile(r"^\(?(?:\d{1,2}|[A-Za-z])\Z", _A)
_SENTENCE_CLOSERS = re.compile(r"^[)\]\"'”’」』）]+", _A)
_STOPS = re.compile(r"[.!?。！？।]+", _A)
_SPACE_BEFORE_MARK = re.compile(_js(r"\s+([,.;:!?，。；：！？、।])"), _A)
# A mark left between the bracket and nothing: "(; )", "（、）", "(10%; )" (#1626).
_MARK_AFTER_OPEN = re.compile(_js(r"([\[(（])\s*[,;，；、]\s*"), _A)
_MARK_BEFORE_CLOSE = re.compile(_js(r"\s*[,;，；、]\s*([\])）])"), _A)
_EMPTY_BRACKETS = re.compile(_js(r"\(\s*\)|（\s*）"), _A)
_RUN_OF_SPACE = re.compile(_js(r"\s+"), _A)


def _lowercase_word(after: str) -> bool:
    """/^\\p{Ll}[\\p{Ll}'’-]*[,;:]?(?:\\s|$)/u: a word wholly in lower case."""
    if not after or unicodedata.category(after[0]) != "Ll":
        return False
    at = 1
    while at < len(after) and (unicodedata.category(after[at]) == "Ll" or after[at] in "'’-"):
        at += 1
    if at < len(after) and after[at] in ",;:":
        at += 1
    return at == len(after) or after[at] in _WS_CHARS


def _full_stop_ends(before: str, after: str) -> bool:
    if _LEADING_ENUMERATOR.search(_trim(before)):
        return False
    if not after or after[0] not in _WS_CHARS:
        return False
    return not _lowercase_word(after.lstrip(_WS_CHARS)) and not _NEVER_ENDS.search(before)


_NEEDED_BEFORE = re.compile(
    _js(r"(?:只有|仅有|僅有|来自|來自|根据|根據|\b(?:by|from|in|per|see))\s*\Z"),
    _AI,
)
_NEEDED_AFTER = re.compile(_js(r"^\s*的"), _A)


def _cleaned(text: str) -> str:
    """result.js cleaned(): citations, bold marks and spare spaces taken out."""
    clean = _CITATION_RUN.sub(
        lambda m: (
            m.group()
            if _NEEDED_BEFORE.search(text[:m.start()]) or _NEEDED_AFTER.match(text[m.end():])
            else ""
        ),
        text,
    ).replace("**", "")
    clean = _MARK_AFTER_OPEN.sub(r"\1", clean)
    clean = _MARK_BEFORE_CLOSE.sub(r"\1", clean)
    clean = _EMPTY_BRACKETS.sub("", clean)
    clean = _RUN_OF_SPACE.sub(" ", clean)
    clean = _SPACE_BEFORE_MARK.sub(r"\1", clean)
    return _trim(clean)


def sentences_of(text: str) -> list[str]:
    """result.js sentencesOf."""
    clean = _cleaned(text)
    sentences: list[str] = []
    start = 0
    for match in _STOPS.finditer(clean):
        end = match.end()
        closers = _SENTENCE_CLOSERS.match(clean[end:])
        end += len(closers.group()) if closers else 0
        if match.group() == "." and not _full_stop_ends(clean[start:match.start()], clean[end:]):
            continue
        sentences.append(_trim(clean[start:end]))
        start = end
    sentences.append(_trim(clean[start:]))
    return [s for s in sentences if s]


def _solid(text: str) -> int:
    return len(_RUN_OF_SPACE.sub("", text))


def _cited_sentences(block: str, sentences: list[str]) -> list[bool]:
    """result.js citedSentences(): which sentences carry a citation, in them or directly after."""
    places = [_solid(_cleaned(block[:match.start()])) for match in _CITATION_RUN.finditer(block)]
    cited: list[bool] = []
    end = 0
    for sentence in sentences:
        start, end = end, end + _solid(sentence)
        cited.append(any(start < place <= end for place in places))
    return cited


def _says_something(sentence: str) -> bool:
    """Whether a summary sentence is about the technology, not the report, the mode or the context."""
    return (not _ABOUT_THE_REPORT.search(sentence) and not _REPORT_MODE.search(sentence)
            and not _restates_context(sentence)
            and not (_length(sentence) <= _LABEL_LIMIT and re.search(r"[:：]\Z", sentence)))


def _quoted(sentence: str) -> str | None:
    """result.js quoted(): whole, or cut at a word with an ellipsis."""
    if _length(sentence) > BRIEF_SENTENCE_LIMIT:
        cut = _head(sentence, BRIEF_SENTENCE_LIMIT - 1)
        space = cut.rfind(" ")
        kept = cut[:space] if space != -1 and _length(cut[:space]) > BRIEF_SENTENCE_LIMIT - 40 else cut
        sentence = re.sub(_js(r"[\s,;:]+\Z"), "", kept, flags=_A) + "…"
    return sentence or None


_CLAUSE_END = re.compile(_js(r"[,;:]\s|[，；：、]|\s[—–]\s"), _A)
_CLAUSE_MIN = 80


def _quoted_at_clause(sentence: str) -> str | None:
    """result.js quotedAtClause(): cut where a clause ends, if one ends in the room."""
    if _length(sentence) <= BRIEF_SENTENCE_LIMIT:
        return sentence or None
    room = _head(sentence, BRIEF_SENTENCE_LIMIT - 1)
    at = -1
    for match in _CLAUSE_END.finditer(room):
        before = room[:match.start()]
        opened = max(before.rfind("["), before.rfind("("), before.rfind("（"))
        closed = max(before.rfind("]"), before.rfind(")"), before.rfind("）"))
        if _length(before) >= _CLAUSE_MIN and opened <= closed:
            at = match.start()
    return _quoted(sentence) if at == -1 else _trim_end(room[:at]) + "…"


_RECOMMENDATION_PREAMBLE = re.compile(
    r"^(?:assessment mode|(?:responsible )?decision (?:owner|context)|评估模式|决策(?:主体|所有者|负责人|责任人|背景)"
    r"|評估模式|決策(?:主體|所有者|負責人|責任人|背景|情境|者[:：])|評価モード"
    # A colon distinguishes an owner label from advice addressed to the owner (#1893).
    r"|(?:責任ある|最終)?意思決定(?:主体|者|責任者|権者)[:：]"
    r"|평가 (?:방식|모드)|(?:책임 )?의사결정자[:：]|bewertungsmodus|verantwortlicher entscheidungsträger"
    r"|(?u:entscheid(?:er|ungsträger):)"
    r"|mode d['’][éÉ]valuation|(?:propri[éÉ]taire|responsable)(?: responsable)? de la d[éÉ]cision|d[éÉ]cideur responsable"
    r"|[Рр]ежим оценки|(?u:[Оо]тветственный за решение|[Сс]тоимость и сроки)"
    r"|نمط التقييم|مالك القرار|modo de evaluaci[óÓ]n"
    r"|(?u:modo de avaliação|(?:proprietário|responsável) (?:pela|da) decisão)"
    r"|(?:propietario|responsable|titular)(?: responsable)? de la decisi[óÓ]n|आकलन (?:का )?प्रकार|(?:जिम्मेदार )?निर्णय-मालिक)", _AI)
_BARE_LABEL = re.compile(
    r"[:：]\Z|^(?:primary|preferred)(?: commercialization)? route\Z|^(?:首选|主要)商业化(?:路线|路径)\Z"
    r"|^(?:首選|主要)(?:商業化|商品化|事業化)(?:路線|路徑|途徑)\Z", _AI)
_LABEL_LIMIT = 80
_SECTION_NOTE = re.compile(_js(
    r"^(?:mode|go\s*\/\s*no[_-]go status|note|evidence bas(?:is|es|e)|rationale|cost, capital and time"
    r"|provenance legend|责任决策(?:者|人)|证据基础|推荐理由"
    r"|(?:責任|負責)決策(?:者|人)|證據基礎|(?:推薦|建議)理由)\s*[:：.。]"), _AI)
_ROUTE_LABEL = (
    r"(?:primary|preferred)(?: commerciali[sz]ation)? route|(?:唯一)?(?:首选|首要|主要|主导|主)(?:商业化)?(?:路线|路径)"
    r"|(?:唯一)?(?:首選|首要|主要|主導|主)(?:商業化|商品化|事業化)?(?:路線|路徑|途徑)"
    r"|(?:(?:유일한|단일)\s*)?주요?\s*(?:상업화\s*)?경로|(?u:primärer? kommerzialisierungs(?:weg|route|pfad))"
    r"|主(?:たる)?(?:事業化|商業化)?ルート"
    r"|ruta (?:(?:primaria|principal)(?: de comercialización)?|de comercialización (?:primaria|principal))"
    r"|rota (?:primária|principal)(?: única)?(?: de comercialização)?(?: proposta)?"
    r"|voie (?:de commercialisation principale|principale(?: de commercialisation(?: et de mise en [œŒ]uvre)?)?)(?: recommandée)?"
    r"|itin[éÉ]raire (?:de commercialisation )?principal"
    r"|route (?:de commercialisation (?:primaire|principale)|(?:primaire|principale)(?: de commercialisation)?)"
    r"(?: (?:retenue|recommand[éÉ]e))?"
    r"|(?:एकमात्र )?प्राथमिक(?: व्यावसायीकरण)? मार्ग"
    r"|(?:[Ее]динственный )?(?:[Оо]сновной|(?u:[Пп]редпочтительный)) (?u:маршрут(?: коммерциализации)?)"
    r"|المسار(?: التجاري)? (?:الرئيسي|الأساسي)(?: (?:المقترح|الواحد))?"
)
_LABEL_REMARK = _js(r"(?:\s*[（(][^（()）]*[）)])?")
_LEADING_LABEL = re.compile(_js(
    "^(?:" + _ROUTE_LABEL + "|route|recommendations?|analyst inference|建议|建議)"
    + _LABEL_REMARK + r"\s*(?:[:：.。।]|は、)\s*"), _AI)
_ROUTE_LEAD = re.compile(_js("^(?:" + _ROUTE_LABEL + ")" + _LABEL_REMARK + r"\s*(?:[:：.。।]|は、)"), _AI)
_ROUTE_HEADING = re.compile(_js(
    r"^#{3,}\s+(?:\d+(?:\.\d+)*[.)]?\s+)?(?:" + _ROUTE_LABEL + ")" + _LABEL_REMARK
    + r"\s*(?:[:：]\s*(" + _DOT + r"*))?\Z"), _AI)
_BOLD_ONLY = re.compile(r"^\*\*[^*]+\*\*\Z", _A)
_LIST_ENTRY = re.compile(_js(r"^(?:[-*]\s|\d+[.)]\s|\*[^*\s])"), _A)
_NUMBERED_OPPORTUNITY = re.compile(_js(
    r"^(?:opportunity|机遇|机会|路径|機遇|機會|路徑|途徑)\s*[\d一二三四五六七八九十]+\s*[:：.]"), _AI)
_H2 = re.compile(_js(r"^##\s"), _A)
_H1 = re.compile(_js(r"^#\s"), _A)
_SUMMARY_ITEM = re.compile(_js(r"^(?:[-*]|\d+[.)])\s+(" + _DOT + r"+)\Z"), _A)
_STEP_ITEM = re.compile(_js(r"^\s*(?:[-*]|\d+[.)])\s+(" + _DOT + r"+)\Z"), _A)
_BOLD_LEAD = re.compile(_js(r"^\s*(\*\*" + _DOT + r"+)\Z"), _A)
_LEADING_BOLD = re.compile(r"^\*\*[^*]+\*\*", _A)
# A list entry that is only a quotation ("- « … » [M1].") repeats a condition the reader typed in (#1961).
_ONLY_A_QUOTATION = re.compile(
    r"^(?:«[^«»]+»|“[^“”]+”|„[^„“]+“|「[^「」]+」|『[^『』]+』|\"[^\"]+\")[.。।]?\Z", _A)
_LINES = re.compile(r"\r?\n")


def _lines(markdown: str) -> list[str]:
    return _LINES.split(markdown)


def _executive_summary_lead(markdown: str) -> str | None:
    """result.js executiveSummaryLead."""
    inside = False
    first: str | None = None
    restated: str | None = None
    for line in _lines(markdown):
        if _H2.search(line):
            inside = bool(_SUMMARY_HEADINGS.search(line))
            continue
        if _H1.search(line) or not inside:
            continue
        text = _trim(line)
        if not text or text.startswith("###") or text[0] in ">|":
            continue
        item = _SUMMARY_ITEM.search(text)
        block = item.group(1) if item else text
        if _RECOMMENDATION_PREAMBLE.search(_trim(re.sub(r"\*+", "", block))):
            continue
        sentences = sentences_of(block)
        if not item and first is None:
            first = sentences[0] if sentences else None
        at = next((i for i, s in enumerate(sentences) if _says_something(s)), -1)
        if at < 0:
            continue
        if restated is not None or _restates_input(sentences[at]):
            restated = restated or sentences[at]
            cited = _cited_sentences(block, sentences)
            finding = next((s for s, its in zip(sentences, cited, strict=True) if its and _says_something(s)), None)
            if finding:
                return finding
            continue
        title = _LEADING_BOLD.search(block) if at == 0 else None
        heads = (title is not None and len(sentences) > 1 and _length(sentences[0]) <= _TITLE_LIMIT
                 and (sentences_of(title.group()) or [None])[0] == sentences[0])
        gap = "" if re.search(r"[。！？]\Z", sentences[0]) else " "
        return sentences[0] + gap + sentences[1] if heads else sentences[at]
    return restated or first


def _heads_a_list(lines: list[str], index: int) -> bool:
    for line in lines[index + 1:]:
        text = _trim(line)
        if text:
            return bool(_LIST_ENTRY.search(text))
    return False


def _recommendation_in(lines: list[str], route_only: bool) -> str | None:
    """result.js recommendationIn."""
    inside = False
    labelled = False
    under_route = False  # the label names the route: quotations under it don't end it
    quoted = False  # a quotation stood under that label
    for index, line in enumerate(lines):
        if _H2.search(line):
            inside = bool(_RECOMMENDATION_HEADINGS.search(line))
            labelled = False
            continue
        text = _trim(line)
        if not inside or not text or text[0] in ">|":
            continue
        if text.startswith("#"):
            route = _ROUTE_HEADING.search(re.sub(r"\*+", "", text))
            if route:
                name = _trim(route.group(1) or "")
                if name:
                    return (sentences_of(name) or [None])[0] or None
                labelled = under_route = True
                quoted = False
            elif quoted:
                labelled = quoted = False
            continue
        entry = _STEP_ITEM.search(line)
        item = entry or _BOLD_LEAD.search(line)
        candidate = item.group(1) if item else text if labelled else None
        if not candidate:
            continue
        whole = _trim(re.sub(r"\*+", "", candidate))
        if entry and _ONLY_A_QUOTATION.search(_cleaned(whole)):
            labelled = quoted = labelled and under_route
            continue
        names_route = bool(_ROUTE_LEAD.search(whole))
        if route_only and not labelled and not names_route:
            continue
        if _RECOMMENDATION_PREAMBLE.search(whole) or _SECTION_NOTE.search(whole):
            labelled = False
            continue
        plain = _LEADING_LABEL.sub("", whole, count=1)
        if not plain or (_length(plain) <= _LABEL_LIMIT and _BARE_LABEL.search(plain)):
            # "Preferred route: license it to a cell maker. Reasons:" states the route before its colon.
            sentences = sentences_of(plain) if names_route else []
            if len(sentences) > 1 and not re.search(r"[:：]\Z", sentences[0]):
                return sentences[0]
            labelled = True
            under_route = names_route
            quoted = False
            continue
        if (_BOLD_ONLY.search(text) and not names_route and not _NUMBERED_OPPORTUNITY.search(plain)
                and _heads_a_list(lines, index)):
            labelled = True
            under_route = quoted = False
            continue
        return (sentences_of(plain) or [None])[0] or None
    return None


def _capitalized(sentence: str | None) -> str | None:
    r"""result.js capitalized(): a first word wholly in lower case gets a capital.

    /^\p{Ll}[\p{Ll}'’-]*(?![\p{L}'’-])/u, then the first code point upper-cased.
    """
    if not sentence or unicodedata.category(sentence[0]) != "Ll":
        return sentence
    at = 1
    while at < len(sentence) and (unicodedata.category(sentence[at]) == "Ll" or sentence[at] in "'’-"):
        at += 1
    if at < len(sentence) and unicodedata.category(sentence[at]).startswith("L"):
        return sentence
    return sentence[0].upper() + sentence[1:]


def _first_recommendation(markdown: str) -> tuple[str | None, str]:
    lines = _lines(markdown)
    route = _capitalized(_recommendation_in(lines, True))
    if route:
        return route, "route"
    item = _capitalized(_recommendation_in(lines, False))
    return (item, "step") if item else (None, "step")


_GATE_COLUMN = re.compile(
    r"^(?:gates?|stages?|phase|etapa|jalon|porte|[Ээ]тап|门控|关口|阶段|門控|關口|關卡|階段|段階|门槛|フェーズ|ステージ|ゲート|단계)\Z", _AI)
_EVIDENCE_COLUMN = re.compile(
    r"^(?:evidence (?:needed|required)|evidência e trabalho necessários|证据需求|證據需求|필요한 증거|benötigte evidenz"
    r"|[éÉ]l[éÉ]ment probant requis|[éÉ]l[éÉ]ments probants requis|preuve requise|preuves requises"
    r"|[Нн]еобходимые доказательства)|所需证据|所需(?:證據|佐證)|必要な?証拠|必要なエビデンス", _AI)
_LISTED_GATE_LINE = re.compile(
    _js(r"^\s*(?:(?:[-*]|\d+[.)])\s+)?(\*\*|\*)([^*\s](?:[^*]*[^*\s])?)\1(" + _DOT + r"*)\Z"), _A)
# The number can be a letter ("Gate A"). \b keeps "Staged:" from being a stage
# "d": the match ignores case.
_LISTED_GATE_NAME = re.compile(_js(
    r"^(?:(?:(?:gate|stage|phase|milestone|meilenstein|hito|marco|jalon|[éÉ]tape|puerta|etapa|fase|stufe"
    r"|[Ээ][Тт][Аа][Пп]|المرحلة|البوابة|गेट|게이트|门控|关口|阶段|里程碑|門控|關口|關卡|階段|段階|ゲート|门槛|フェーズ|ステージ)"
    r"\s*(?:[\d一二三四五六七八九十]+|\b[A-H](?![A-Za-z]))"
    r"|[\d一二三四五六七八九十]+\s*단계"
    r"|第\s*[\d一二三四五六七八九十]+\s*(?:阶段|段階|关口|階段|關[口卡]?|里程碑|ゲート|门槛|フェーズ|ステージ))"
    + _LABEL_REMARK + r"\s*(?:[:：.。\-–—→]|\Z)"
    r"|g\d+" + _LABEL_REMARK + r"\s*[:：.。\-–—→])"), _AI)
_LISTED_EVIDENCE = re.compile(_js(
    r"(?:^|[\s.。])(?:evidence\s+(?:needed|required)|所需证据|证据需求|所需(?:證據|佐證)|證據需求|必要な?証拠"
    r"|evidencia\s+(?:requerida|necesaria)|preuves\s+(?:requises|n[éÉ]cessaires)"
    r"|(?u:[Нн]еобходимые\s+доказательства))"
    r"[^:：\n]{0,20}[:：]\s*(" + _DOT + r"+)\Z"), _AI)
_LIST_MARKER = re.compile(_js(r"^\s*(?:[-*]|\d+[.)])\s+"), _A)
_CLOSING_PUNCT = re.compile(_js(r"[:：.。\-–—→\s]+\Z"), _A)
_LEADING_REMARK = re.compile(_js(r"^\s*[（(][^（()）]*[）)]"), _A)
_LEADING_STEP_SEP = re.compile(_js(r"^(?:->|[:：—→\s]|[-–.。](?!\d))+"), _A)
_TABLE_RULE = re.compile(_js(r"^\|?\s*:?-{3,}"), _A)
_LINE_BREAK = re.compile(r"<br\s*/?>", _AI)
_HAN = re.compile("[\u3400-\u9fff]")
#: The conclusions under which a listed gate, with its evidence or its name
#: alone, takes priority over the route. A conclusion that was asked for and
#: cannot be read may be either of them, so a route is not shown as advice.
NOT_YET = frozenset({"defer", "no_go", "not_stated", "conflicting"})


def _cells(row: str) -> list[str]:
    return [_cleaned(_LINE_BREAK.sub(" ", cell)) for cell in re.sub(r"^\||\|\Z", "", row).split("|")]


def _format_gate(name: str, needed: str) -> str:
    if not needed:
        return name
    return name + ("：" if _HAN.search(name) else ": ") + needed


def _listed_gate(lines: list[str]) -> str | None:
    inside = False
    name: str | None = None
    # A bare label ("Phase 1 (2026–2028)") needs a step after it or evidence.
    # A named gate states its own step, and adds its inline step when no evidence is named.
    bare = False
    inline_step: str | None = None

    def _finish() -> str | None:
        return None if bare or name is None else _format_gate(name, inline_step or "")

    for line in lines:
        if _H2.search(line):
            if name is not None:
                return _finish()
            inside = bool(_RECOMMENDATION_HEADINGS.search(line))
            continue
        if not inside:
            continue
        text = _trim(line)
        if not text:
            continue
        if name is None:
            hit = _LISTED_GATE_LINE.search(line)
            if not hit:
                continue
            cand = _cleaned(hit.group(2))
            match = _LISTED_GATE_NAME.search(cand)
            if not match:
                continue
            name = _CLOSING_PUNCT.sub("", cand)
            bare = not _trim(cand[match.end():])
            rest = re.sub(r"\*+", "", hit.group(3))
            if bare and not name.endswith((")", "）")):
                remark = _LEADING_REMARK.search(rest)
                if remark:
                    name = _cleaned(name + remark.group(0))
                    rest = rest[remark.end():]
            ev = _LISTED_EVIDENCE.search(rest)
            if ev:
                needed = (sentences_of(ev.group(1)) or [None])[0]
                if needed:
                    return _format_gate(name, needed)
            else:
                steps = sentences_of(_LEADING_STEP_SEP.sub("", _trim(rest)))
                if steps:
                    if bare:
                        return _format_gate(name, steps[0])
                    inline_step = steps[0]
            continue
        if text.startswith("#"):
            return _finish()
        hit = _LISTED_GATE_LINE.search(line)
        if hit and _LISTED_GATE_NAME.search(_cleaned(hit.group(2))):
            return _finish()
        plain = re.sub(r"\*+", "", _LIST_MARKER.sub("", line, count=1))
        ev = _LISTED_EVIDENCE.search(plain)
        if ev:
            needed = (sentences_of(ev.group(1)) or [None])[0]
            if needed:
                return _format_gate(name, needed)
    return _finish()


def _first_gate(markdown: str) -> str | None:
    """result.js firstGate."""
    lines = _lines(markdown)
    inside = False
    table: list[str] = []
    for line in [*lines, ""]:
        text = _trim(line)
        if text.startswith("|") and inside:
            table.append(text)
            continue
        if len(table) > 2 and _TABLE_RULE.search(table[1]):
            head, first = _cells(table[0]), _cells(table[2])
            gate = next((i for i, cell in enumerate(head) if _GATE_COLUMN.search(cell)), -1)
            evidence = next((i for i, cell in enumerate(head) if _EVIDENCE_COLUMN.search(cell)), -1)
            name = first[gate] if 0 <= gate < len(first) else ""
            if evidence >= 0 and name:
                needed = first[evidence] if evidence < len(first) else ""
                return _format_gate(name, needed)
        table = []
        if _H2.search(line):
            inside = bool(_RECOMMENDATION_HEADINGS.search(line))
    return _listed_gate(lines)


# A route that opens by declining already tells the reader what to do.
_DECLINING_ROUTE = re.compile(
    r"^(?:暂不|暂缓|不(?![仅只但单僅單])|放弃|停止|终止|拒绝|暫不|暫緩|切勿|放棄|終止|拒絕"
    r"|(?:do not|don't|decline|halt|stop|no investment|no entry|not (?:to )?(?:invest|proceed|enter|pursue))\b)", _AI)


def _first_step(markdown: str, verdict: str | None, proceed: str) -> tuple[str | None, str]:
    """result.js firstStep."""
    route, kind = _first_recommendation(markdown)
    if verdict not in NOT_YET:
        return route, kind
    gate = _first_gate(markdown)
    if gate:
        return gate, "gate"
    if not route or _DECLINING_ROUTE.match(route):
        return route, kind
    return (proceed if proceed.endswith("：") else proceed + " ") + route, "step"


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


#: i18n.js brief_next_if_proceeding, by the report's language (report_summary.COPY has it too).
PROCEED: dict[str, str] = {
    "English": "If the decision is to proceed, the preferred route is:",
    "Simplified Chinese": "如果决定推进，首选路线是：",
    "Traditional Chinese": "如果決定推進，首選路線是：",
}


def brief_lines(scores: dict[str, Any], markdown: str, *, verdict: str | None = None,
                language: str | None = None) -> dict[str, str | None]:
    """The three lines of the page's brief, as result.js decisionBrief has them.

    `markdown` is the report as displayed (report_display.report_for_display),
    which is what the page reads. `verdict` is the conclusion the report
    states (decision_verdict.find_verdict, for a run that was asked for one),
    or that reading's status, "not_stated" or "conflicting", where it names
    none; None is a run that was not asked. `language` is the report's, for
    the words that lead a route under any of NOT_YET. Each line is given twice: `summary`, `next`
    as the brief shows them (cut to 240 characters where longer), and
    `summary_whole`, `next_whole` uncut, which the page shows when "Show the
    whole sentence" is pressed and None where nothing was cut. `risk` is
    never cut. A line the report does not yield is None; the page then says
    "none stated", and so must whoever shows these.
    """
    text = markdown if isinstance(markdown, str) else ""
    lead = _executive_summary_lead(text)
    risks, opportunities = scores.get("key_risks"), scores.get("key_opportunities")
    risk = _trim(risks[0]) if _strings(risks) and risks and _trim(risks[0]) else None
    opportunity = (_trim(opportunities[0])
                   if _strings(opportunities) and opportunities and _trim(opportunities[0]) else None)
    step, next_kind = _first_step(text, verdict, PROCEED.get(language or "", PROCEED["English"]))
    return {
        "summary": _quoted_at_clause(lead) if lead else None,
        "summary_whole": lead if lead and _length(lead) > BRIEF_SENTENCE_LIMIT else None,
        "risk": risk,
        "next": _quoted(step) if step else opportunity,
        "next_whole": step if step and _length(step) > BRIEF_SENTENCE_LIMIT else None,
        "next_kind": next_kind if step else ("opportunity" if opportunity else "step"),
    }
