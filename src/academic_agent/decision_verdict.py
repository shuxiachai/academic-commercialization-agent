"""The conclusion a decision-support report states, read back from its own text.

A reader who fills in the decision context asks one question: should this
decision-maker go ahead. The writer is told to answer it with exactly one of
GO, NO_GO or DEFER (config/tasks.yaml), and it does, somewhere in thirty-eight
thousand characters: the run that prompted this module said "the
actor-specific conclusion is DEFER because ..." in the last paragraph of its
executive summary, and the page, the comparison and the PDF never showed it.

This module finds that sentence. It reads; it does not judge:

- Nothing is inferred. A report that argues its way to "wait" without one of
  the words is reported as stating no conclusion, and the page says so.
- Precision over recall. A conclusion is taken only from a sentence that ties
  a verdict word to the conclusion itself: a label ("Decision: DEFER",
  "关键结论（决策支持模式）：…DEFER"), a statement ("the conclusion is DEFER",
  "we recommend a NO_GO", "本报告给出 DEFER（暂缓）结论"), or DEFER or NO_GO
  standing alone at the head of a paragraph. A verdict word anywhere else is
  not one, nor is one in a clause that opens with a condition ("If the pilot
  passes, the conclusion is GO" is a gate). Measured on the 1,797 reports
  saved on the maintainer's machine (2026-11-18, none of them in
  decision-support mode): 400 lines use GO, NO_GO or DEFER and none states a
  conclusion. They say, in English or Chinese, that no GO/NO_GO is assessed;
  or they name graphene oxide ("GO") or a product ("Carbyon GO"). The rule
  finds a conclusion in none. Recall is read on the few decision-support
  reports there are, not measured (docs/results-2026-12-01-decision-conclusion-chinese-forms.md).
- Statements that disagree are reported as disagreeing, with each of them;
  the module does not pick one.

It changes no score and no saved byte, and it is not the applicability
paragraph (report_applicability.py), which says whether a conclusion is
permitted. That paragraph is removed before reading, so the permission is
never read as the conclusion.

No model is called. The same answer serves the page, the comparison and the
PDF, so the three cannot disagree.
"""

from __future__ import annotations

import re
from typing import Any

from academic_agent.report_applicability import _OWNED_BLOCK

#: The four conclusions a card can show, in the order a reader ranks them.
VERDICTS = ("go", "conditional_go", "defer", "no_go")

STATED = "stated"
NOT_STATED = "not_stated"
CONFLICTING = "conflicting"

# Full-width brackets and separators too, as result.js CITATION_RUN reads them: "（A2）", "（P4，M1）".
_CITATION = re.compile(r"\s*[\[(（]\s*[APM]\d+(?:\s*[-,;，；、]\s*[APM]\d+)*\s*[\])）]")

# The vocabulary named as a vocabulary: "GO/NO_GO", "GO, NO_GO, or DEFER",
# "GO or NO-GO". It says what may be concluded, never what was.
_NO_GO = r"NO[ _-]?GO"
_ENUMERATION = re.compile(
    rf"\bGO\s*/\s*{_NO_GO}(?:\s*/\s*DEFER)?\b"
    rf"|\bGO\s*,\s*{_NO_GO}\s*,?\s*(?:or|and|或|和)\s*DEFER\b"
    rf"|\bGO\s+(?:or|versus|vs\.?|或)\s+{_NO_GO}(?:\s+(?:or|或)\s+DEFER)?\b"
    rf"|\b{_NO_GO}\s*(?:,|/|or|或)\s*(?:or\s+)?DEFER\b",
    re.IGNORECASE,
)

# A verdict word as the writer's contract spells it. Upper case in prose:
# "we defer to the registry" and "go to market" are not conclusions.
_CONDITIONAL_BEFORE = r"(?:CONDITIONAL|Conditional|conditional|QUALIFIED|Qualified|qualified|有条件(?:的)?)[ _-]?"
# A short bracketed gloss between a verdict word and its separator or "的":
# "GO（推进），若阶段 2 通过", "NO_GO（否决）的触发条件".
_SHORT_GLOSS = r"(?:[（(][^）)]{1,12}[）)])"
_AFTER_SEP = r"(?:[,，(（]|—{1,2}|–|-)"
# "GO, encadré par les conditions ...", "GO, assorti de trois conditions" (#1729).
_FRENCH_BOUND = (
    r"(?:encadrée?s?\s+par\s+|assortie?s?\s+d(?:e\s+|es\s+|['’]\s?))(?!aucune\b)(?:[\w'’-]+\s+){0,3}conditions?\b"
)
# A GO limited to part of what was asked is not a plain GO either (#1168):
# "GO, limited to a small-scale pilot", "GO for a small pilot only",
# "GO（限小范围试点）", "GO，但仅限...". A pilot with no limiting word stays
# GO, since starting a pilot may be the whole question, and 限制, 限期 and
# 限额 name a limit without limiting the GO. "pending" skips a new clause
# ("GO, pending items are listed below."). The last lines hold the Chinese
# conditions, which may follow a gloss: 待办 and 待定 begin like 待…后 but
# name things still to do, and 在…后 / 完成…后 need an action verb to rule
# out narrative sentences.
# More ways to write one (#1618): "on the condition that", "provided the
# pilot passes", "with three conditions", each also after "but", "only" or
# "strictly". "Provided by the team" sets none. Only words that count or
# describe conditions may stand before them: "with favourable market
# conditions" is a reason, and "with no conditions" a plain GO.
_CONDITIONAL_AFTER = (
    r"\s*[,，(（—–-]?\s*(?:(?:but|mais)\s+)?(?:(?:only|strictly|seulement|uniquement)\s+)?"
    r"(?:with conditions?|conditional(?:ly)?\b|subject to\b|contingent (?:up)?on\b"
    r"|with\s+(?:(?:the|a|an|some|few|several|certain|following|specific|strict|clear|explicit|key|additional"
    r"|one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+){1,2}conditions?\b"
    r"|on\s+(?:the\s+)?condition\b|under\s+(?:the\s+condition|certain\s+conditions)\b"
    r"|provid(?:ed|ing)\b(?!\s+(?:by|in|with|for)\b)|with\s+the\s+proviso\b"
    r"|(?:dependent|depending|conditioned)\s+(?:up)?on\b|(?:as|so)\s+long\s+as\b|in\s+principle\b"
    r"|pending\b(?!\s+(?:items|issues|questions|tasks|matters|points|work)"
    r"\s+(?:are|is|were|was|will|remain|remains|follow|follows|appear|appears)\b)"
    r"|assuming\b|(?:but\s+)?only\s+after\b"
    r"|for\s+a\s+(?:limited|small)\s+pilot\b"
    r"|附条件|有条件"
    r"|(?:but\s+)?(?:limited|restricted)\s+to\b"
    r"|bounded\s+by\s+(?!no\b)(?:[\w-]+\s+){0,3}conditions?\b"
    # French conditions (#1583): "Conclusion : GO, sous réserve de ...",
    # "GO si le pilote réussit", "GO, limité à un pilote". They count with a
    # comma, with a bracket and with nothing before them, like the English
    # ones above; "GO, car ..." (because) and a NO_GO with "sauf si" stay
    # what they are, since only a GO takes this lookahead.
    r"|sous\s+(?:réserve|condition|certaines\s+conditions)\b|à\s+(?:la\s+)?condition\b"
    r"|si\b|s['’](?:ils?|elles?)\b|(?:pourvu|dès)\s+qu(?:e\b|['’])"
    r"|limit(?:é|ée|és|ées)\s+à\b"
    rf"|{_FRENCH_BOUND}"
    r"|(?:for\s+a\s+)?(?:[\w-]+\s+){0,2}pilot\s+only\b"
    r"|但?仅限|限于|限(?![制期额]))"
    rf"|\s*(?:{_SHORT_GLOSS}\s*)?{_AFTER_SEP}?\s*"
    r"(?:附条件|前提[是：:]|条件是|但?必?须先|以[^。！？；;，,）)]{1,40}为(?:条件|前提)"
    r"|待(?!办|定)[^。！？；;，,）)]{1,40}后(?![文续面附台端表])"
    r"|(?:在[^。！？；;，,）)]{1,40}|完成[^。！？；;，,）)]{0,40})后(?:再|才|方可)?(?:推进|启动|实施)"
    r"|取决于)"
)
_TOKEN = re.compile(
    rf"(?P<conditional>{_CONDITIONAL_BEFORE}GO\b|\bGO\b(?={_CONDITIONAL_AFTER}))"
    rf"|(?P<no_go>\b{_NO_GO}\b(?![-'’\w]))"
    r"|(?P<defer>\bDEFER\b(?![-'’\w]))"
    r"|(?P<go>\bGO\b(?![-'’\w]))"
)
# After a label the word is the whole answer, so its case is free:
# "**Decision:** Defer." A word that goes on is prose ("Go to market via...",
# "defer to the registry record") unless what follows is its reason or its
# condition ("Defer until module data exist", "No-go because...").
_LABELLED_TOKEN = re.compile(
    rf"(?P<conditional>{_CONDITIONAL_BEFORE}go\b|\bgo\b(?={_CONDITIONAL_AFTER}))"
    r"|(?P<no_go>\bno[ _-]?go\b)"
    r"|(?P<defer>\bdefer(?:red|ral)?\b)"
    r"|(?P<go>\bgo\b)",
    re.IGNORECASE,
)
_CHINESE_TOKEN = re.compile(
    r"(?P<conditional>有条件(?:的)?(?:通过|推进|许可|批准|同意))"
    r"|(?P<no_go>不通过|否决|不予(?:推进|许可|批准|投资))"
    r"|(?P<defer>暂缓(?:决策|决定|推进|许可|投资)?|推迟决策|延后决策)"
)
# Chinese advice with its code in brackets, right after a label: "不建议许可
# （NO-GO）", "建议推进（GO）" (#1520). Read as one unit, because this 不 says the
# same as the code instead of denying it. "）" isn't allowed after every GO:
# "主要材料是氧化石墨烯（GO）" is graphene oxide.
_CHINESE_ADVICE = re.compile(
    r"\s*(?:(?:我们|本报告)\s*)?(?P<no>不)?(?:建议|推荐)(?P<advice>[^。！？；;，,（）()：:]{1,24})"
    rf"[（(]\s*(?:(?P<no_go>{_NO_GO})|GO)\s*[）)](?=\s*(?:$|[.。;；,，:：—–]))"
)
# Words in the advice that turn it round, bound it or hedge it, and the
# material itself. Such a sentence is left to the other rules, which read
# "建议放弃（NO_GO）" and "建议有条件推进（GO）".
_CHINESE_ADVICE_TURNED = re.compile(
    r"勿|别(?!的)|暂|缓|推迟|延后|停|终止|中止|放弃|否决|拒绝|退出|搁置|观望|取消|撤|止损|避免|反对|禁止|重新|考虑|讨论"
    r"|条件|前提|取决于|仅|只|限(?![制期额])|待(?!办|定)|先|再|才|方可|后(?!续)"
    r"|石墨.{0,4}$"
)
# Advice to go ahead: with NO_GO behind it the sentence contradicts itself.
_CHINESE_ADVICE_AHEAD = re.compile(r"推进|许可|授权|投资|批准|启动|实施")
_AFTER_A_LABELLED_WORD = re.compile(
    r"\s*(?:$|[.。;；,，:：—–(（\[]|\*\*|`|-\s"
    r"|(?:because|since|given|until|pending|unless|while|for now|at this stage|subject to)\b)",
    re.IGNORECASE,
)
# "GO" is also graphene oxide and part of product names ("we recommend GO
# inks", "the Carbyon GO machine"). As a conclusion it ends its clause or is
# followed by its reason or its bound, never by the thing it names.
_AFTER_GO = re.compile(
    r"\s*(?:$|[.。;；,，:：—–)(（\[]|-\s"
    r"|(?:because|since|given|as|for|on|with|but|and|only|provided|subject|bounded|conditional|contingent|pending|assuming)\b)",
    re.IGNORECASE,
)

_CODES = {"conditional": "conditional_go", "no_go": "no_go", "defer": "defer", "go": "go"}

# What ties a verdict word to the conclusion. Each is tried on one sentence.
_CONCLUSION_NOUN = (
    r"(?:conclusion|recommendation|verdict|decision|determination|outcome|ruling"
    r"|GO\s*/\s*NO[ _-]?GO(?:\s*/\s*DEFER)?(?:\s+(?:status|conclusion|decision|determination|recommendation|outcome))?)"
)
# A label may carry an aside before its colon, naming the mode or the reader:
# "关键结论（决策支持模式）：", "Key conclusion (decision-support mode):". The
# first decision-support report from deepseek-v4.1-flash (production,
# 2026-11-30) opened its summary's conclusion that way and was read as stating
# none. An aside that is a condition makes the label a gate's (_CONDITIONED_LABEL).
_ASIDE = r"(?:\s*[（(][^（）()：:]{1,40}[）)])?"
_LABEL = re.compile(
    rf"^(?:(?:the|our|this)\s+)?(?:[\w'’-]+\s+){{0,3}}{_CONCLUSION_NOUN}"
    rf"(?:\s+(?:for|on|to)\s+[^:：]{{1,80}})?{_ASIDE}\s*[:：]\s*(?P<rest>.+)$",
    re.IGNORECASE,
)
_CHINESE_LABEL = re.compile(
    r"^(?:[一-鿿]{0,8})?(?:结论|决策结论|决策建议|最终建议|建议结论|判定|裁定|决策)(?:为|是)?"
    rf"{_ASIDE}\s*[:：]\s*(?P<rest>.+)$"
)
# A conclusion line in a language other than English and Chinese: Portuguese
# "Conclusão: DEFER." (production, 2026-12-19, #1140), French "Décision :
# DEFER.", Korean "최종 판단: DEFER." and "본 보고서의 결론은 DEFER이다.",
# Japanese "結論はDEFERである。" (#1160). The verdict must come right after the
# label and end the sentence, with at most a bracketed gloss: the words that
# make a line a gate's or deny it ("se", "경우", "아니다", "すれば", ...)
# are known only in English, Chinese and (for a GO's conditions, #1583)
# French, so "결론은 DEFER가 아니다" stays unread rather than read as said.
# What may follow the verdict in some of these languages is in
# _LANGUAGE_CONCLUSIONS below.
_OTHER_VERDICT = (
    r"(?P<rest>(?:CONDITIONAL[ _-]GO|条件付き\s*GO|조건부\s*GO|NO[ _-]GO|GO"
    r"|DEFER(?:\s*[（(][^（）()]{1,20}[）)])?))"
)
# A conditional GO by its name in the report's language (#1617).
_OTHER_CONDITIONAL_NAME = re.compile(
    r"(?:条件付き|조건부)\s*GO|bedingtes\s+GO|GO\s+(?:condicionad[oa]|condicional|condizionat[oa]|conditionnel|مشروط)|условное\s+GO",
    re.IGNORECASE,
)
_OTHER_LABEL = re.compile(
    r"^(?:conclusão|decisão"
    r"|(?:conclusion|décision|recommandation)(?:\s+(?:décisionnelle|finale))?"
    r"|conclusión|decisión"
    r"|conclusione|decisione"
    r"|entscheidung|schlussfolgerung|fazit"
    r"|итог(?:\s+решения)?|решение|вывод"
    r"|(?:最終)?(?:結論|判断)"
    r"|(?:최종\s*|의사\s*결정\s*)?(?:결론|판단|결정))"
    rf"\s*[:：]\s*{_OTHER_VERDICT}\s*[.。]?$",
    re.IGNORECASE,
)
# The same verdict said in a sentence: "따라서 본 보고서의 결론은 DEFER이다.",
# "結論はDEFERである。". Only the report's own conclusion as the subject and a
# plain copula after the word; anything before the subject, such as a
# condition ("파일럿이 통과하면", "合格すれば"), leaves it unread.
_OTHER_STATEMENT = re.compile(
    r"^(?:(?:(?:따라서|그러므로)\s+)?(?:본\s*(?:보고서|평가)의\s+)?(?:최종\s*)?(?:결론|판단)은"
    r"|(?:(?:したがって|よって)、?)?(?:本(?:報告書?|評価)の)?(?:最終)?(?:結論|判断)は)"
    rf"\s*{_OTHER_VERDICT}\s*(?:이다|입니다|である|です)\s*[.。]?$",
)


def _language_conclusion(
    *, labels: str, statement: str, conditions: str, reasons: str, until: str, name: str,
    about: str = "", about_if: str = "",
) -> re.Pattern[str]:
    """A conclusion line in one language, after a label or as a plain sentence:
    the verdict alone, a GO with a condition, or a verdict with its reason.
    DEFER and NO-GO may also go on with an "until", or with what they are
    about (`about`, the word for "for"), unless one of the words in `about_if`
    follows. A GO may not: "GO for a pilot" is a GO for one part only. The
    words that open what follows are fixed lists, so an "if" after the
    verdict, a denial and any other word leave the line unread."""
    lead = r"\s*[,，،;(（—–-]?\s*"
    end = r"(?!\w)"
    held = rf"{reasons}|{until}"
    if about:
        held += rf"|{about}(?!.*\b(?:{about_if})\b)"
    return re.compile(
        rf"^(?:(?:{labels})\s*[:：]|{statement})\s*(?P<rest>"
        rf"(?P<conditional>CONDITIONAL[ _-]GO|{name}|GO(?={lead}(?:{conditions}){end}))(?:{lead}(?:{conditions}|{reasons}){end}.*)?"
        rf"|(?P<no_go>NO[ _-]GO)(?:{lead}(?:{held}){end}.*)?"
        rf"|(?P<defer>DEFER)(?:{lead}(?:{held}){end}.*)?"
        rf"|(?P<go>GO)(?:{lead}(?:{reasons}){end}.*)?"
        r")\s*[.。]?$",
        re.IGNORECASE,
    )


# One entry per language (#1617), because a word can mean different things in
# two of them: German "da" gives a reason, Italian "da confermare" says that
# the GO is still to be confirmed. Spanish "desde que" is "since", Portuguese
# "desde que" a condition.
_LANGUAGE_CONCLUSIONS = (
    _language_conclusion(  # Spanish
        labels=r"(?:conclusión|decisión|recomendación)(?:\s+(?:de\s+la\s+decisión|final))?",
        statement=r"la\s+conclusión(?:\s+de\s+est(?:a\s+evaluación|e\s+informe))?\s+es",
        conditions=r"condicionad[oa]\s+a|siempre\s+(?:que|y\s+cuando)|sujet[oa]\s+a|a\s+condición\s+de",
        reasons=r"porque|debido\s+a|ya\s+que|dado\s+que|puesto\s+que",
        until=r"hasta(?:\s+que)?",
        name=r"GO\s+(?:condicionad[oa]|condicional)(?!\s+a\b)",
        about=r"para", about_if=r"si|cuando",
    ),
    _language_conclusion(  # Portuguese
        labels=r"conclusão|decisão|recomendação",
        statement=r"a\s+conclusão\s+é",
        conditions=r"desde\s+que|condicionad[oa]\s+[aà]|sujeit[oa]\s+[aà]|com\s+a\s+condição\s+de",
        reasons=r"porque|devido\s+[aà]|dado\s+que|já\s+que|uma\s+vez\s+que|pois",
        until=r"até(?:\s+que)?",
        name=r"GO\s+(?:condicionad[oa]|condicional)(?!\s+[aà]\b)",
        about=r"para", about_if=r"se|caso|quando",
    ),
    _language_conclusion(  # Italian
        labels=r"conclusione|decisione|raccomandazione",
        statement=r"la\s+conclusione\s+è",
        conditions=r"a\s+condizione|purché|condizionat[oa]\s+a|subordinat[oa]\s+a",
        reasons=r"perché|poiché|dato\s+che|a\s+causa\s+di",
        until=r"finché|fino\s+a",
        name=r"GO\s+condizionat[oa](?!\s+a\b)",
        about=r"per", about_if=r"se|qualora|quando",
    ),
    _language_conclusion(  # German
        labels=r"entscheidung|schlussfolgerung|fazit|empfehlung",
        statement=r"die\s+schlussfolgerung\s+lautet",
        conditions=r"sofern|unter\s+der\s+bedingung|vorbehaltlich|vorausgesetzt",
        reasons=r"weil|da|denn|wegen|aufgrund|mangels",
        until=r"bis",
        name=r"bedingtes\s+GO",
        about=r"für", about_if=r"wenn|falls|sofern|sobald",
    ),
    _language_conclusion(  # French
        # The saved report has the mode's code, "de mode decision_support" (#1729).
        labels=r"(?:conclusion|décision|recommandation)(?:\s+(?:décisionnelle|finale))?"
               r"(?:\s+(?:de|du|en)\s+mode\s+(?:decision[_ -]support|(?:d['’]\s?)?aide\s+à\s+la\s+décision))?",
        statement=r"la\s+conclusion\s+est",
        conditions=r"sous\s+(?:réserve|condition)|à\s+(?:la\s+)?condition|pourvu\s+que|" + _FRENCH_BOUND,
        reasons=r"car|parce\s+que|faute\s+de|en\s+raison\s+de|puisque",
        until=r"jusqu['’]\s?(?:à|au|aux|en)",
        name=r"GO\s+conditionnel",
        about=r"pour", about_if=r"si|s['’]ils?|quand|lorsque",
    ),
    _language_conclusion(  # Russian
        labels=r"итог(?:\s+решения)?|решение|вывод|рекомендация",
        statement=r"вывод\s*[—–-]",
        conditions=r"при\s+условии",
        reasons=r"так\s+как|потому\s+что|поскольку|из-за",
        until=r"пока|до",
        name=r"условное\s+GO",
        about=r"для", about_if=r"если|когда|при",
    ),
    _language_conclusion(  # Arabic (#1772)
        # "Subject to", "because" and "in view of" join the word after them:
        # "رهنًا بنجاح", "لأنه", "نظرًا للتكلفة".
        labels=r"(?:الخلاصة|الاستنتاج|القرار|التوصية)(?:\s+(?:النهائية|النهائي))?",
        statement=r"الخلاصة\s+هي",
        conditions=r"بشرط|شريطة|رهن(?:ًا|اً|ا)\s+ب\w+|مشروط\s+ب\w+",
        reasons=r"لأن\w*|بسبب|نظر(?:ًا|اً|ا)\s+ل\w+",
        until=r"حتى|إلى\s+حين",
        name=r"GO\s+مشروط(?!\s+ب\w)",
    ),
)
# Hindi (#1729): "निर्णय: ... DEFER — ..." after a label, with up to 80 characters
# before the verdict, and "..., और निष्कर्ष DEFER है।" as a sentence.
_HINDI_LABEL = re.compile(
    r"^(?:[^\s:：।]+\s+){0,3}(?:निर्णय|निष्कर्ष|अनुशंसा|सि(?:फ़?|\u095e)ारिश)\s*[:：]\s*(?P<rest>.+)$")
_HINDI_STATEMENT = re.compile(
    rf"(?:^|(?<=\s)और\s+|[,，]\s*)निष्कर्ष\s+(?P<rest>(?:CONDITIONAL[ _-]GO|सशर्त\s+GO|{_NO_GO}|DEFER|GO)\s+है(?=[\s।.,;]|$).*)$")
_HINDI_TOKEN = re.compile(
    r"(?P<conditional>(?:CONDITIONAL[ _-]|सशर्त\s+)GO\b|\bGO\b(?="
    r"[\s,(（—–-]*(?:है[\s,—–-]*)?(?:(?:लेकिन|परंतु|किंतु|पर)\s+)?"
    r"(?:बशर्ते|सशर्त"
    r"|(?:[^\s,;।]+\s+){0,3}शर्त(?:ों)?\s+(?:के\s+(?:साथ|अधीन)(?!\s+नहीं)|पर(?!\s+नहीं)|यह\s+है)"
    r"|(?:[^\s,;।]+\s+){1,5}पर\s+निर्भर(?!\s+नहीं)|केवल\s|subject\s+to\b)))"
    rf"|(?P<no_go>\b{_NO_GO}\b)|(?P<defer>\bDEFER\b)"
    r"|(?P<go>\bGO\b(?=\s*(?:$|[।.;,:—–)(（\[]|-\s|है)))"
)
_HINDI_REACH = 80
# "If", "when", "then", "not", "or" and "whether" before the verdict.
_HINDI_UNSAID = frozenset(("यदि", "अगर", "जब", "तो", "नहीं", "न", "या", "क्या"))
_HINDI_WORDS = re.compile(r"[^\s,;:।()（）\"“”'‘’—–-]+")
# "DEFER नहीं है" denies the verdict, and "NO_GO, यदि ..." is a criterion.
_HINDI_UNDONE_AFTER = re.compile(rf"\s*(?:{_SHORT_GLOSS}\s*)?(?:है\s*)?(?:नहीं|[,(（—–-]?\s*(?:यदि|अगर))(?!\w)")
_STATEMENT = re.compile(
    rf"\b{_CONCLUSION_NOUN}\b(?P<between>[^.;:!?。；：]{{0,80}}?)"
    r"\b(?:is|was|remains|stands at|is therefore|is thus|is to|is a|is an)\s+(?P<rest>.+)$",
    re.IGNORECASE,
)
_TIE_NOUN = re.compile(rf"\b{_CONCLUSION_NOUN}\b", re.IGNORECASE)
# The three below match the tie alone; what follows it is read by the caller.
_VERB = re.compile(r"\b(?:conclud(?:e|es|ed)|recommend(?:s|ed)?|advis(?:e|es|ed))\b", re.IGNORECASE)
# "是" that begins "是否" asks; it does not state ("结论是否为 DEFER").
_CHINESE_STATEMENT = re.compile(r"(?:结论|建议|判定|裁定|决策)(?:[一-鿿]{0,6})?(?:为|是(?!否))")
# The report giving it: "本报告给出 DEFER（暂缓）结论", "我们最终作出 NO_GO 决定".
# Only the report or its writers as the subject, with at most an adverb before
# the verb, or the decision it is given on, named in quotes: '本报告对"是否
# 许可"给出 DEFER（暂缓）建议' (production, 2026-12-11, #871). "本报告可给出
# GO" says what it may give, not what it gives, and
# "不给出", "未给出" and "允许给出" are refused before any tie is tried
# (_NOT_A_CONCLUSION).
_CHINESE_GIVES = re.compile(
    r"(?:本报告|本评估|本文|我们)"
    r'(?:对\s*(?:"[^"\n]{1,120}"|“[^“”\n]{1,120}”|「[^「」\n]{1,120}」|『[^『』\n]{1,120}』)'
    r"(?:这[一项个]?决策|的决策)?\s*)?"
    r"(?:最终|明确|据此|因此|在此)?(?:给出|作出|做出|得出)"
    r"(?:的)?(?:结论|建议|判定|决定)?(?:为|是(?!否))?"
)
# How far past the tie the word may stand: "is a clear, evidence-conditioned DEFER".
_REACH = 48
# Between the tie and the word, any of these means the sentence says something
# else. Within a tie too: "结论不是 GO", "结论不会是 NO_GO".
_UNSAID = re.compile(
    r"\b(?:not|no|never|neither|nor|cannot|can't|without|whether|if|unless|either|would|could|might|may|should a)\b"
    r"|未|不(?!通过|予)|无法|是否|若|如果|除非|并非|绝非",
    re.IGNORECASE,
)
# A quotation closed before the verdict word: the decision's own name as the
# reader typed it ('对"是否启动试点"这一决策', 'the conclusion for "whether to
# license"'), or a term the writer cites. Its words are mentioned, not said: the
# "是否" of the decision's name is not the writer asking whether. A quotation
# still open at the word holds the word itself, and is read as it stands.
_QUOTED = re.compile(r'"[^"\n]{1,120}"|“[^“”\n]{1,120}”|「[^「」\n]{1,120}」|『[^『』\n]{1,120}』')
# A condition makes what it governs a gate of the action plan, not the
# conclusion: "If the pilot passes, the conclusion is GO", "若阶段 2 通过，决策
# 建议为 GO". The mirror of _CRITERION_AFTER, which holds the word followed by
# its trigger. "Unless" and "until" are not conditions here, as there: "Unless
# freedom to operate is confirmed, the recommendation is NO_GO" concludes now.
_CONDITION_WORD = r"(?:if|when|whenever|once(?!\s+again)|should|in case|in the event)\b"
_CHINESE_CONDITION = r"如果|假如|倘若|若(?!干)|一旦|只要"
# In a label's head, wherever it stands: "Key conclusion (if the pilot is funded):".
_CONDITIONED_LABEL = re.compile(rf"\b{_CONDITION_WORD}|{_CHINESE_CONDITION}", re.IGNORECASE)
# Before a tie, in its clause (after the last semicolon): a Chinese condition
# anywhere, an English one where it opens the clause or follows a comma or a
# bracket. Not "Given that efficiency drops when modules heat up, the
# conclusion is DEFER", where "when" is inside the reason.
_CONDITIONED_CLAUSE = re.compile(
    rf"(?:^|[,，(（]\s*)[^\w]*{_CONDITION_WORD}|{_CHINESE_CONDITION}", re.IGNORECASE)
# A verdict word followed by its trigger is a criterion, not a conclusion. The
# writer's contract asks every report for a gated action plan with pass
# thresholds and stop criteria, so "Gate 2 decision: NO_GO if outdoor loss
# exceeds 3% a year" is a line to expect beside the real conclusion, and read
# as one it would turn a DEFER into a disagreement. "Until", "unless" and
# "because" are not here: "DEFER until module data exist" concludes now. Nor
# is the Chinese for "the conditions of": "NO_GO（否决）的触发条件：…" names the
# gate, where "DEFER 的理由" gives the conclusion's reasons.
# A Chinese "if" clause that goes on to an outcome of its own ("GO，若阶段 2
# 失败则停止", "GO，若不达标则不再推进", "DEFER，若阶段 2 通过，改为 GO") leaves the
# verdict standing. One that goes on with the verdict ("GO，若阶段 2 通过则推进")
# is a criterion. 除非 stays out, as "unless" does above.
_OTHER_OUTCOME = (
    r"[^。！？；;，,]{0,80}(?:[，,]\s*[则就便]?|[则就即便])\s*(?:该|本)?(?:项目|专案)?"
    r"(?:立即|直接|应|须|需|必须|将|会|转而|先)?"
    r"(?:停止|终止|中止|叫停|暂停|暂缓|推迟|延后|退出|撤回|撤销|取消|放弃"
    r"|不再|不予|不[应宜得]?(?:推进|继续|投入|投资|启动)"
    r"|止损|否决|改判|改为|转为|切换为|调整为|降级为|升级为|重新评估)"
)
# 如 is also "as", which sets no condition: 如期, 如同预期, 如前所述, 如图 2, 如附件,
# 如第 5 节所示, 如文献 A1 报道. The look-aheads inside keep the words that only
# begin alike: 如同意, 如前期试验通过, 如实验通过.
_AS_ZH = (
    r"(?:此|何|今|期(?![权限间])|同(?!意)|实(?![验际施测现])|约(?![定束])|图(?![像形])"
    r"|[前上下](?=[所文述图表：:。！？；;，,]|$)|附[件录图表]|表\s*\d"
    r"|[^。！？；;，,]{0,20}(?:所[示述列载]|报[道导]|记载)\s*(?:[。！？；;，,）)]|$))"
)
_IF_ZH = (
    rf"(?:如果|假如|倘若|若(?!干)|一旦|只要|如(?!{_AS_ZH}))"
    rf"(?!{_OTHER_OUTCOME})"
)
_CRITERION_AFTER = re.compile(
    r"\s*[,;(（]?\s*(?:(?:(?:but\s+)?only\s+)?(?:if|when|whenever|once(?!\s+again)|where|should|in case|in the event|otherwise)\b|当)"
    rf"|\s*(?:{_SHORT_GLOSS}\s*)?(?:{_AFTER_SEP}|;)?\s*{_IF_ZH}"
    rf"|\s*{_SHORT_GLOSS}?\s*的[一-鿿]{{0,2}}(?:条件|情形|情况|门槛|判据|标准|前提)",
    re.IGNORECASE,
)
# Said of the report's mode or of a criterion, wherever the word stands.
_NOT_A_CONCLUSION = re.compile(
    r"\bnot (?:been )?(?:assessed|issued|given|provided|rendered|made|offered|permitted|applicable)\b"
    r"|\bis (?:permitted|allowed)\b|\bmay be (?:given|issued)\b"
    r"|未评估|不评估|不给出|未给出|不提供|不适用|允许(?:针对|给出)",
    re.IGNORECASE,
)

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_SKIPPED_SECTIONS = re.compile(
    r"^(?:references|参考文献|reviewer notes|自动校对[记纪]录|evidence limitations|证据局限)",
    re.IGNORECASE,
)
_LIST_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+")

# Traditional Chinese characters used by the Chinese rules above, mapped one
# for one to their Simplified forms so every rule — labels, statements,
# conditions, negations, criteria and skipped section headings — stays in one
# copy and cannot drift between scripts (#1475). Each replacement is one
# character for one character, so match spans align with the original text;
# quoted statements, needles and section names stay in the report's own
# characters. Text containing Hiragana or Katakana is left untouched so
# Japanese Kanji sentences are never handed to the Chinese rules.
_KANA = re.compile(r"[\u3040-\u30ff]")
_TRADITIONAL_TO_SIMPLIFIED = str.maketrans({
    "個": "个", "為": "为", "爲": "为", "於": "于", "僅": "仅", "們": "们",
    "決": "决", "況": "况", "準": "准", "動": "动", "參": "参", "後": "后",
    "對": "对", "侷": "局", "並": "并", "當": "当", "錄": "录", "録": "录", "報": "报",
    "據": "据", "無": "无", "暫": "暂", "條": "条", "標": "标", "檻": "槛",
    "獻": "献", "確": "确", "終": "终", "結": "结", "給": "给", "絕": "绝", "絶": "绝",
    "緩": "缓", "議": "议", "記": "记", "紀": "纪", "許": "许", "論": "论",
    "證": "证", "証": "证", "評": "评", "資": "资", "過": "过", "這": "这", "進": "进",
    "遲": "迟", "適": "适", "針": "针", "門": "门", "項": "项", "額": "额",
    "會": "会", "則": "则", "辦": "办", "啟": "启", "啓": "启", "圖": "图", "實": "实",
    "將": "将", "應": "应", "棄": "弃", "損": "损", "換": "换", "權": "权",
    "測": "测", "現": "现", "約": "约", "級": "级", "繼": "继", "續": "续",
    "該": "该", "調": "调", "轉": "转", "載": "载", "銷": "销", "間": "间",
    "際": "际", "須": "须", "驗": "验", "臺": "台", "導": "导", "專": "专",
    "祇": "只", "薦": "荐", "擱": "搁", "觀": "观", "慮": "虑", "討": "讨", "別": "别",
})


def _for_chinese_rules(text: str) -> str:
    """`text` with the Traditional characters the Chinese rules inspect turned
    into Simplified ones, one for one; unchanged when Japanese kana appear."""
    return text if _KANA.search(text) else text.translate(_TRADITIONAL_TO_SIMPLIFIED)

# Sentences. The page's own rule (result.js fullStopEnds), for the same reason:
# a line cut inside "e.g." or "52.8%" reads as a claim the report never made.
_NEVER_ENDS = re.compile(r"(?:^|[\s(\[“\"'‘/—-])(?:e\.g|i\.e|vs|cf|et al|approx|ca|Dr|Inc|Ltd|Corp|Co|Nos?|Figs?|U\.S|U\.K)$")
_STOP = re.compile(r"[.!?。！？।]+")
_CLOSERS = re.compile(r"^[)\]\"'”’」』）*`]+")
_LOWERCASE_WORD = re.compile(r"^[a-z][a-z'’-]*[,;:]?(?:\s|$)")

_STATEMENT_LIMIT = 600
# How near the limit a space must be for a cut to fall on it. With none there
# (Chinese and Japanese, a long URL) the cut falls at any character.
_SPACE_WITHIN = 60
_FOLLOWS = 2
_NEEDLE_LIMIT = 80


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    start = 0
    for stop in _STOP.finditer(text):
        end = stop.end()
        closer = _CLOSERS.match(text[end:])
        if closer:
            end += closer.end()
        if stop.group() == ".":
            after = text[end:]
            before = text[start:stop.start()]
            # A citation after the stop belongs to the sentence it closes.
            cited = _CITATION.match(after)
            if cited and not after[cited.end():].strip():
                continue
            if not after[:1].isspace() and after:
                continue
            if _LOWERCASE_WORD.match(after.lstrip()) or _NEVER_ENDS.search(before):
                continue
        sentence = text[start:end].strip()
        if sentence:
            out.append(sentence)
        start = end
    tail = text[start:].strip()
    if tail:
        # "...insufficient. [A1]" leaves the citation behind its sentence.
        if out and not _CITATION.sub("", tail).strip():
            out[-1] = f"{out[-1]} {tail}"
        else:
            out.append(tail)
    return out


def _plain(text: str) -> str:
    """The words as a page shows them: emphasis and code marks gone, spaces single."""
    return re.sub(r"\s+", " ", re.sub(r"\*\*|__|`", "", text)).strip()


def _shorten(text: str) -> str:
    """A passage as the card quotes it: whole up to _STATEMENT_LIMIT, else cut
    at the last space near it, or at any character where there is none, with
    "…" to say that the report goes on.

    It used to stop at exactly the limit, in the middle of a word, and nothing
    showed it: the reader of a long conditional GO could miss its last
    conditions without knowing (#1681).
    """
    if len(text) <= _STATEMENT_LIMIT:
        return text
    space = text.rfind(" ", _STATEMENT_LIMIT - _SPACE_WITHIN, _STATEMENT_LIMIT)
    cut = space if space != -1 else _STATEMENT_LIMIT - 1
    return text[:cut].rstrip(" ,;:，；：、–—-…") + "…"


def _first_token(text: str, pattern: re.Pattern[str]) -> tuple[str, re.Match[str]] | None:
    masked = _ENUMERATION.sub(lambda m: " " * len(m.group()), text)
    match = pattern.search(masked)
    if match is None:
        return None
    return _CODES[match.lastgroup or ""], match


def _unquoted(text: str) -> str:
    """The text with each closed quotation reduced to its marks (see _QUOTED)."""
    return _QUOTED.sub('""', text)


def _conditioned(before: str) -> bool:
    """Whether the clause a tie stands in, up to the tie, is a condition's."""
    return bool(_CONDITIONED_CLAUSE.search(re.split(r"[;；]", _unquoted(before))[-1]))


def _advice_with_its_code(rest: str) -> tuple[str | None] | None:
    """The verdict of Chinese advice with its code in brackets, `(None,)` when
    the two contradict each other, or None when `rest` isn't such advice."""
    found = _CHINESE_ADVICE.match(rest)
    if found is None:
        return None
    advice, after = found["advice"], rest[found.end():]
    if (_UNSAID.search(advice) or re.search(_CHINESE_CONDITION, advice)
            or _CHINESE_ADVICE_TURNED.search(advice) or _CRITERION_AFTER.match(after)):
        return None
    if bool(found["no"]) != bool(found["no_go"]):
        return (None,) if found["no"] or _CHINESE_ADVICE_AHEAD.search(advice) else None
    if found["no_go"]:
        return ("no_go",)
    return ("conditional_go" if re.match(_CONDITIONAL_AFTER, after, re.IGNORECASE) else "go",)


def _bound_verdict(rest: str, *, labelled: bool) -> str | None:
    """The verdict word the tie reaches in `rest`, or None."""
    advice = _advice_with_its_code(rest) if labelled else None
    if advice:
        return advice[0]
    found = _first_token(rest, _LABELLED_TOKEN if labelled else _TOKEN)
    chinese = _CHINESE_TOKEN.search(rest)
    if chinese and (found is None or chinese.start() < found[1].start()):
        found = (_CODES[chinese.lastgroup or ""], chinese)
    if found is None:
        return None
    code, match = found
    # A quoted name counts as its marks, for the reach as for what unsays it.
    before = _unquoted(rest[:match.start()])
    if len(before) > _REACH or _UNSAID.search(before):
        return None
    if _CRITERION_AFTER.match(rest[match.end():]):
        return None
    if labelled and match.re is _LABELLED_TOKEN and not match.group().isupper():
        if not _AFTER_A_LABELLED_WORD.match(rest[match.end():]) and code != "conditional_go":
            return None
    if code == "go" and not _AFTER_GO.match(rest[match.end():]):
        return None
    return code


def _hindi_verdict(plain: str) -> str | None:
    """The conclusion a Hindi sentence states, or None."""
    for pattern in (_HINDI_LABEL, _HINDI_STATEMENT):
        tie = pattern.search(plain)
        found = _first_token(tie["rest"], _HINDI_TOKEN) if tie else None
        if tie is None or found is None:
            continue
        code, word = found
        before = plain[:tie.start("rest") + word.start()]
        if (word.start() <= _HINDI_REACH and _HINDI_UNSAID.isdisjoint(_HINDI_WORDS.findall(_unquoted(before)))
                and not _HINDI_UNDONE_AFTER.match(tie["rest"], word.end())):
            return code
    return None


def _verdict_in(sentence: str, *, heads_block: bool) -> tuple[str, bool] | None:
    """The conclusion this one sentence states and whether the sentence is the
    report's own conclusion line (a label, or the word alone), or None."""
    plain = _plain(_CITATION.sub("", sentence))
    plain = _LIST_ITEM.sub("", plain)
    zh = _for_chinese_rules(plain)
    if _NOT_A_CONCLUSION.search(zh):
        return None
    for label, text in ((_LABEL, zh), (_CHINESE_LABEL, zh), (_OTHER_LABEL, plain), (_OTHER_STATEMENT, plain)):
        match = label.match(text)
        if match and not _CONDITIONED_LABEL.search(zh[:match.start("rest")]):
            if _OTHER_CONDITIONAL_NAME.fullmatch(match["rest"]):
                return "conditional_go", True
            code = _bound_verdict(zh[match.start("rest"):match.end("rest")], labelled=True)
            if code:
                return code, True
    # Tried after the rules above, which read an English or a French
    # "Conclusion :" with its own conditions.
    for pattern in _LANGUAGE_CONCLUSIONS:
        match = pattern.match(plain)
        if match:
            return next(code for name, code in _CODES.items() if match[name]), True
    code = _hindi_verdict(plain)
    if code:
        return code, True
    # Every tie in the sentence is tried, not only the first. "In
    # decision-support mode the preferred route is a licence; however, the
    # conclusion is DEFER because..." has two such nouns before an "is", and
    # the first leads nowhere. The production report that shaped this wrote
    # "decision_support", which is one word, and so hid the miss.
    for noun in _TIE_NOUN.finditer(zh):
        statement = _STATEMENT.match(zh, noun.start())
        # "The conclusion is that GO inks are closer to market" goes on to a clause.
        if (statement and not _UNSAID.search(_unquoted(statement["between"]))
                and not _conditioned(zh[:noun.start()])
                and not re.match(r"that\b", statement["rest"], re.IGNORECASE)):
            code = _bound_verdict(statement["rest"], labelled=False)
            if code:
                return code, False
    for tie in (_VERB, _CHINESE_STATEMENT, _CHINESE_GIVES):
        for match in tie.finditer(zh):
            # The decision's quoted name is mentioned, not said (_QUOTED).
            if _UNSAID.search(_unquoted(match.group())) or _conditioned(zh[:match.start()]):
                continue
            code = _bound_verdict(zh[match.end():], labelled=False)
            if code:
                return code, False
    if heads_block:
        # "**DEFER.** Module-scale validation is not yet..." at the head of a
        # paragraph or a list item: the word alone, then its punctuation.
        # Not a bare GO: "GO: graphene oxide" heads a glossary line.
        found = _first_token(zh, _TOKEN)
        if (found and found[0] != "go" and found[1].start() == 0
                and re.match(r"\s*(?:[.。:：—–]|-\s|$)", zh[found[1].end():])):
            return found[0], True
    return None


# One bracketed gloss right after the verdict token: "DEFER（暂缓）", "DEFER (defer)".
_BRACKETED_GLOSS = re.compile(r"\s*(?:\(\s*([^()]+?)\s*\)|（\s*([^（）]+?)\s*）)")
_CJK_LATIN_GAP = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[a-z])|(?<=[a-z])\s+(?=[\u4e00-\u9fff])")


def _gloss_key(text: str) -> str:
    return _CJK_LATIN_GAP.sub("", text.strip().casefold())


# Glosses a Japanese or Korean report puts after DEFER that name the same
# verdict, as the card's own strings do in Chinese: "結論：DEFER（判断留保）。" (#1160).
_OTHER_GLOSSES = {"defer": {"判断留保", "保留", "보류", "판단 보류", "판단보류"}}


def _verdict_names(code: str, token: str) -> set[str]:
    """Words that name the same verdict as `code`: the card's strings in every
    language (verdict_defer is "暂缓" in Chinese, verdict_conditional_go is
    "有条件 GO") and the matched token itself."""
    names = {_gloss_key(copy[code]) for copy in _CARD_COPY.values() if code in copy}
    names.add(_gloss_key(token))
    names |= _OTHER_GLOSSES.get(code, set())
    return names


def _says_only_the_verdict(statement: str) -> bool:
    """Whether a conclusion line holds its verdict and nothing more:
    "Conclusion: DEFER.", "Decision applicability and conclusion: DEFER.",
    "DEFER.", "结论：暂缓。", "决策结论：DEFER（暂缓）。". Not "Decision:
    DEFER until module data exist" or "决策结论：DEFER（待模块数据）。",
    which carry a condition or reason."""
    plain = _plain(_CITATION.sub("", statement))
    zh = _for_chinese_rules(plain)
    for label, text in ((_LABEL, zh), (_CHINESE_LABEL, zh), (_OTHER_LABEL, plain), (_OTHER_STATEMENT, plain)):
        match = label.match(text)
        if match:
            zh = zh[match.start("rest"):match.end("rest")]
            break
    else:
        for language in _LANGUAGE_CONCLUSIONS:
            match = language.match(plain)
            if match:
                zh = zh[match.start("rest"):match.end("rest")]
                break
    if _OTHER_CONDITIONAL_NAME.fullmatch(zh):
        return True
    for pattern in (_LABELLED_TOKEN, _CHINESE_TOKEN):
        token = pattern.search(zh)
        if not token:
            continue
        code = _CODES[token.lastgroup or ""]
        after = zh[token.end():]
        gloss = _BRACKETED_GLOSS.match(after)
        if gloss:
            text = gloss.group(1) or gloss.group(2) or ""
            if _gloss_key(text) in _verdict_names(code, token.group()):
                after = after[gloss.end():]
        if not re.search(r"\w", zh[:token.start()] + after):
            return True
    return False


def _needle(statement: str) -> str:
    """The longest stretch of the statement with no citation in it, as the page prints it."""
    runs = [_plain(run) for run in _CITATION.split(statement)]
    longest = max(runs, key=len, default="")
    return longest[:_NEEDLE_LIMIT].strip()


PARAGRAPH, ITEM, QUOTE, SUBHEADING = "paragraph", "item", "quote", "subheading"
# "---", "***", "___": a rule across the page. Nothing on either side of it is
# read as the continuation of the other.
_THEMATIC_BREAK = re.compile(r"^(?:-[ \t]*){3,}$|^(?:\*[ \t]*){3,}$|^(?:_[ \t]*){3,}$")


def _blocks(report: str):
    """(section heading, kind, block text, indent) for every paragraph, list
    item, quoted line and sub-heading read, in the report's order, and `None`
    wherever something that is not read stands between two of them: a
    top-level heading, a table, a fenced block, a rule. Two blocks with no
    `None` between them are next to each other in one section. `indent` is
    how far the block's first line is indented, so a list item nested under
    another can be told from the next item of the same list."""
    section = ""
    skipped = False
    block: list[str] = []
    kind = PARAGRAPH
    indent = 0
    fenced = False

    def flush():
        if block:
            text = " ".join(block)
            block.clear()
            return None if skipped else (section, kind, text, indent)
        return None

    for raw in report.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
            if part := flush():
                yield part
            yield None
            continue
        if fenced:
            continue
        heading = _HEADING.match(line)
        if heading:
            if part := flush():
                yield part
            if len(heading[1]) <= 2:
                yield None
                section = _plain(heading[2])
                skipped = bool(_SKIPPED_SECTIONS.match(_for_chinese_rules(section)))
            elif not skipped:
                # "### Decision: DEFER" states it as well as a paragraph does.
                yield section, SUBHEADING, heading[2], 0
            continue
        if _THEMATIC_BREAK.match(line):
            if part := flush():
                yield part
            yield None
            continue
        if not line or line.startswith(("|", ">")) or _LIST_ITEM.match(line):
            if part := flush():
                yield part
            if line.startswith("|"):
                yield None
                continue
            if line.startswith(">"):
                line = line.lstrip("> ").strip()
                kind = QUOTE
            else:
                kind = ITEM if line else PARAGRAPH
            if not line:
                continue
            indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())
        elif not block:
            kind = PARAGRAPH
            indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())
        block.append(line)
    if part := flush():
        yield part


# A paragraph that is one emphasised phrase and nothing else is a heading in
# all but its marks: "**Next steps.**", "**Stop criteria:**". What comes
# after it belongs to it, not to the paragraph before.
_EMPHASIS_ALONE = re.compile(r"^(?:\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_)\s*[.:：。]?$")


def _next_paragraph(parts: list, at: int) -> list[str]:
    """Up to two sentences of the paragraph right after `parts[at]` in the
    same section, or none.

    For a conclusion written as a paragraph of its own. The run that showed
    the need (production, 2026-11-20) wrote "**Conclusion:** **DEFER**" alone
    and its reasons in the next paragraph, "**Evidence conditions behind the
    conclusion:** ..."; the card quoted "Conclusion: DEFER" and nothing else.
    Only a paragraph directly below is read: not a list item (a list is
    shown whole in the report, not two of its lines), not a quote, not a
    sub-heading or a paragraph that is only a bold label, and never across a
    heading, a table, a fenced block or a rule.
    """
    if at + 1 >= len(parts) or parts[at + 1] is None:
        return []
    _, kind, text, _ = parts[at + 1]
    if kind != PARAGRAPH or _EMPHASIS_ALONE.match(text) or not re.search(r"\w", _plain(text)):
        return []
    return [_shorten(_plain(s)) for s in _sentences(text)[:_FOLLOWS]]


# How a passage ends when it leads into what comes after it: a colon,
# citations and closing marks aside ("…four evidence conditions [A1][A3]:").
_LEADS_IN = re.compile(r"[:：][\s)\]\"'”’」』）*_`]*$")
_ORDERED_ITEM = re.compile(r"^\d+[.)]\s+")


def leads_in(passage: str) -> bool:
    """Whether a passage ends with a colon, so what it introduces comes after it."""
    return bool(_LEADS_IN.search(_CITATION.sub("", passage or "").rstrip()))


def _list_after(parts: list, at: int) -> tuple[list[str], bool, int, bool]:
    """(entries, numbered, how many, nested) of the list right under `parts[at]`.

    For a passage that ends with a colon. The public sample
    perovskite-silicon-tandem (2026-11-21) closed its conclusion with "…based
    on four evidence conditions [A1][A3][M6][P1–P8]:" and the card stopped
    there; the four conditions were the numbered list under that sentence.
    Only a list directly below, in the same section, with nothing between,
    is read. Every top-level entry is quoted whole: a production DEFER
    (2026-12-08) listed five conditions and the card, which then quoted at
    most four, showed none of them (#871). Entries nested under them are
    not quoted; `nested` says the report has more under them, so the card
    never shows a part of the list as if it were all of it.
    """
    run: list[tuple[str, int]] = []
    for part in parts[at + 1:]:
        if part is None or part[1] != ITEM:
            break
        run.append((part[2], part[3]))
    if not run:
        return [], False, 0, False
    level = run[0][1]
    top = [text for text, indent in run if indent <= level]
    ordered = bool(_ORDERED_ITEM.match(run[0][0]))
    entries = [_shorten(_plain(_LIST_ITEM.sub("", text))) for text in top]
    return entries, ordered, len(top), len(top) < len(run)


# Citations, however a report groups them: "[A1]", "[P1–P8]", "（A1・A2）",
# "[A1], [P2]", "([A1]; [P2])", "[M1] and [A2]".
_CITED = r"(?:[\[(（]\s*){1,2}[APM]\d+(?:\W|[APM]\d+|and|和|与|及)*"
# The number of a point, "(1)" or "（1）". It opens a sentence, after any
# citations that close the sentence before it ("No price. [A1] (3) ...").
_NUMBER = r"[(（]\s*(?P<number>\d{1,3})\s*[)）]"
_POINT = re.compile(rf"(?P<cited>(?:{_CITED})?){_NUMBER}\s*")


def _numbered_points(statement: str, rest: list[str], below: list[str]) -> tuple[list[str], list[str]]:
    """(the statement and what is quoted after it, the numbered points) where
    the sentences after a statement go on "(1) ... (2) ...", else ([], []).

    A production DEFER (2026-12-30) said "証拠条件は次のとおりである。" and gave
    its five conditions that way in the same paragraph; the card stopped
    before the first (#1730). "(1)" has to open a sentence the card would
    quote or the one right after them. A point goes on to the next number.
    The last is its first sentence only, because nothing shows where it ends;
    a citation between that sentence and another may belong to either, so it
    is left out.

    A part of the list must not pass for all of it. The numbers have to go up
    by one from 1, two at least, with words after each, and no higher one may
    stand where the card would not show it: in the rest of the last point, or
    at the start of `below`, the sentences quoted from the next paragraph.
    """
    quoted = [statement]
    points: list[str] = []
    left_out: list[str] = []
    first = ""
    for sentence in map(_plain, rest):
        point = _POINT.match(sentence)
        if point:
            before = points or quoted
            if point["cited"]:
                before[-1] = joined([before[-1], point["cited"].strip()])
            first, left_out = sentence[point.end():], []
            if int(point["number"]) != len(points) + 1 or not re.search(r"\w", re.sub(_CITED, "", first)):
                return [], []
            points.append(first)
        elif points:
            if not left_out and re.fullmatch(_CITED, sentence):
                first = joined([first, sentence])
            else:
                left_out.append(sentence)
            if len(points[-1]) <= _STATEMENT_LIMIT:  # the card shows no more of it
                points[-1] = joined([points[-1], sentence])
        elif len(quoted) <= _FOLLOWS:
            quoted.append(sentence)
        else:
            return [], []
    if below and (opens := _POINT.match(below[0])):
        left_out.append(opens.group())
    if len(points) < 2 or any(int(number) > len(points) for number in re.findall(_NUMBER, " ".join(left_out))):
        return [], []
    return quoted, [*points[:-1], first]


#: The card's words where no interface language applies: the PDF, which is in
#: the report's language. The page words the same card from i18n.js;
#: tests/test_decision_verdict.py holds the two to the same statements.
_CARD_COPY: dict[str, dict[str, str]] = {
    "English": {
        "title": "Decision conclusion",
        "owner": "Decision owner",
        "decision": "Decision to make",
        "go": "GO",
        "conditional_go": "Conditional GO",
        "defer": "DEFER",
        "no_go": "NO-GO",
        "says": "The report says:",
        "where": "Stated in the report's section “{section}”.",
        "not_stated": "No clear conclusion was found in the report",
        "not_stated_detail": (
            "This card looks for a sentence that gives GO, NO-GO or DEFER as the conclusion "
            "and found none it could read. The report may still state one in other words, "
            "above all in a language other than English or Chinese. Read its recommendations "
            "section."
        ),
        "conflicting": "The report states conclusions that disagree",
        "conflicting_detail": "Each is quoted below as written; this card does not choose between them.",
        "in_section": "{verdict}, in “{section}”:",
        "note": "Read from the report's own text. The scores are not changed by it.",
        "listed": "(The report lists {n} points here: see them in the report.)",
        "nested": "(The report has more under these {n} points: see them in the report.)",
        "continues": "(The report goes on from here: see it in the report.)",
    },
    "Simplified Chinese": {
        "title": "决策结论",
        "owner": "决策负责人",
        "decision": "待作决策",
        "go": "GO",
        "conditional_go": "有条件 GO",
        "defer": "暂缓",
        "no_go": "NO-GO",
        "says": "报告原文：",
        "where": "出自报告“{section}”一节。",
        "not_stated": "没有在报告中找到明确结论",
        "not_stated_detail": (
            "这张卡会查找把 GO、NO-GO 或暂缓写成结论的句子，但没有找到能识别的。"
            "报告里仍可能用别的说法给出了结论，尤其是中英文以外的报告。请阅读报告的建议部分。"
        ),
        "conflicting": "报告在不同位置给出了不一致的结论",
        "conflicting_detail": "下面按原文逐条引用，这张卡不替报告取舍。",
        "in_section": "{verdict}，出自“{section}”：",
        "note": "摘自报告原文，不改变评分。",
        "listed": "（报告在这里列出了 {n} 项，在报告中查看）",
        "nested": "（报告在这 {n} 项下还写了更多内容，在报告中查看）",
        "continues": "（报告在这里接着写了下去，在报告中查看）",
    },
    # Only here: the page has no Traditional Chinese interface.
    "Traditional Chinese": {
        "title": "決策結論",
        "owner": "決策者",
        "decision": "待決事項",
        "go": "GO",
        "conditional_go": "有條件 GO",
        "defer": "暫緩",
        "no_go": "NO-GO",
        "says": "報告原文：",
        "where": "出自報告「{section}」一節。",
        "not_stated": "沒有在報告中找到明確結論",
        "not_stated_detail": (
            "這張卡片會尋找把 GO、NO-GO 或暫緩寫成結論的句子，但沒有找到能辨識的。"
            "報告仍可能以其他說法提出結論，尤其是中英文以外的報告。請閱讀報告的建議部分。"
        ),
        "conflicting": "報告在不同位置提出了不一致的結論",
        "conflicting_detail": "以下逐條引用原文，這張卡片不代替報告取捨。",
        "in_section": "{verdict}，出自「{section}」：",
        "note": "摘自報告原文，不會改變評分。",
        "listed": "（報告在這裡列出 {n} 項，請在報告中查看）",
        "nested": "（報告在這 {n} 項下還有更多內容，請在報告中查看）",
        "continues": "（報告在這裡還有後續內容，請在報告中查看）",
    },
}


# How a sentence ends when it ends with a stop, citations aside.
_SPOKEN_END = re.compile(r"[.!?。！？:：;；…][\s)\]\"'”’」』）*]*$")


def joined(sentences: list[str]) -> str:
    """Sentences as one passage: a space between them, none after a Chinese
    full stop, and a line break after one that ends with no stop at all.

    That last is a conclusion line of its own ("Conclusion: DEFER") whose
    reasons come from the next paragraph. Run into them it would read
    "Conclusion: DEFER Evidence conditions ...", and a full stop put in would
    be the card's, not the report's. result.js decisionVerdict joins the
    same way.
    """
    passage = ""
    for sentence in sentences:
        if not passage or passage[-1] in "。！？":
            gap = ""
        elif not _SPOKEN_END.search(_CITATION.sub("", passage)):
            gap = "\n"
        else:
            gap = " "
        passage += gap + sentence
    return passage


# The Decision Context quick picks (#1029, #1074). A pick fills its field with
# its label in the page's language, so a reader of the Chinese page who asked
# for an English or Korean report sent "技术转移办公室" or "创业者" as the
# decision owner, and the writer, the card and the PDF quoted the Chinese
# words. Where a field holds exactly one pick's label in one of English and
# Simplified Chinese and the report is in the other, the pick's label in the
# report's language is used; for a report in neither English nor Chinese, the
# English label is used when the field holds a pick's Chinese label. Text the
# reader typed or edited stays as typed; the saved run spec keeps the reader's
# words. The labels are i18n.js's decision_owner_pick_* and decision_type_pick_*
# entries, held to them by a test.
#: i18n.js key: (English label, Simplified Chinese label), by the field the pick fills.
PICK_LABELS: dict[str, dict[str, tuple[str, str]]] = {
    "decision_owner": {
        "decision_owner_pick_investor": ("Investor", "投资人"),
        "decision_owner_pick_tto": ("Technology transfer office", "技术转移办公室"),
        "decision_owner_pick_rnd": ("Corporate R&D lead", "企业研发负责人"),
        "decision_owner_pick_founder": ("Startup founder", "创业者"),
    },
    "decision_type": {
        "decision_type_pick_invest": ("Invest or pass", "是否投资"),
        "decision_type_pick_license": ("License the technology", "是否许可这项技术"),
        "decision_type_pick_pilot": ("Start a pilot", "是否启动试点"),
        "decision_type_pick_spinout": ("Form a spin-out", "是否成立衍生公司"),
    },
}
_LANGUAGES = ("English", "Simplified Chinese")


def pick_in(field: str, value: Any, language: str | None) -> Any:
    """A field's value in the report's language when it is exactly one pick's
    label in the other of English and Simplified Chinese, or its English label
    for a report in neither English nor Chinese; else the value."""
    if not isinstance(value, str) or not isinstance(language, str) or not language.strip():
        return value
    if language in _LANGUAGES:
        mine = _LANGUAGES.index(language)
    elif "chinese" in language.lower():
        return value
    else:
        mine = 0
    trimmed = value.strip()
    for labels in PICK_LABELS.get(field, {}).values():
        if trimmed == labels[1 - mine]:
            return labels[mine]
    return value


def question_in(question: dict[str, Any] | None, language: str | None) -> dict[str, Any] | None:
    """The decision context with its owner and decision picks in the report's language."""
    if not question:
        return question
    return {key: pick_in(key, value, language) for key, value in question.items()}


def card_text(question: dict[str, Any] | None, conclusion: dict[str, Any], language: str) -> dict[str, Any]:
    """The card as lines of text, in the report's language (English otherwise).

    `tone` is the verdict code, or the status when there is no single verdict.
    `items` is the list a quoted passage ending with a colon introduces, or
    the points numbered in its paragraph, as (marker, entry) pairs, every
    top-level entry (a PDF has no press to show the rest); `listed_note`
    says where to read on when that list is not quoted (not a list at all)
    or has more nested under its entries.
    """
    copy = _CARD_COPY.get(language, _CARD_COPY["English"])
    # A quick pick's label in the report's language (#1029).
    question = question_in(question, language)
    colon, gap = ("：", "") if language in ("Simplified Chinese", "Traditional Chinese") else (":", " ")
    asked = []
    for key in ("owner", "decision"):
        value = (question or {}).get("decision_owner" if key == "owner" else "decision_type")
        if isinstance(value, str) and value.strip():
            asked.append(f"{copy[key]}{colon}{gap}{value.strip()}")
    status = conclusion.get("status")
    card: dict[str, Any] = {"title": copy["title"], "asked": asked, "note": copy["note"], "quotes": [], "where": None,
                            "items": [], "listed_note": None}
    if status == STATED:
        card.update(tone=conclusion["verdict"], headline=copy[conclusion["verdict"]], detail=None)
        card["quotes"] = [(copy["says"], joined([conclusion["statement"], *conclusion.get("follows", [])]))]
        # The list the passage introduces, numbered as the report numbers it;
        # or, where it is not quoted, where to read on.
        items = conclusion.get("items") or []
        ordered = conclusion.get("ordered") is True
        card["items"] = [(f"{number}." if ordered else "•", item) for number, item in enumerate(items, 1)]
        listed = conclusion.get("listed")
        if not items and isinstance(listed, int):
            card["listed_note"] = copy["listed"].format(n=listed) if listed else copy["continues"]
        elif items and conclusion.get("nested") is True:
            card["listed_note"] = copy["nested"].format(n=len(items))
        if conclusion.get("section"):
            card["where"] = copy["where"].format(section=conclusion["section"])
    elif status == CONFLICTING:
        card.update(tone=CONFLICTING, headline=copy["conflicting"], detail=copy["conflicting_detail"])
        card["quotes"] = [
            # A conclusion above the report's first heading stands in no section.
            (copy["in_section"].format(verdict=copy[item["verdict"]], section=item["section"]) if item["section"]
             else copy[item["verdict"]] + colon, item["statement"])
            for item in conclusion.get("statements", [])
        ]
    else:
        card.update(tone=NOT_STATED, headline=copy["not_stated"], detail=copy["not_stated_detail"])
    return card


def find_verdict(report: str) -> dict[str, Any]:
    """What the report itself concludes for the decision it was asked about.

    `status` is "stated" (one conclusion, wherever it is repeated; a GO beside
    a conditional GO repeats it without its condition),
    "conflicting" (statements that name different conclusions) or
    "not_stated". For a stated one: `verdict`, the `statement` as written
    (the report's own conclusion line where it has one, else the first place
    it is said), the `section` it stands in, up to two sentences that follow it in the same
    paragraph (`follows`: the reasons and conditions the writer put next to
    it; for a statement that is a paragraph of its own, the first two of the
    paragraph right below it, see _next_paragraph), `bare` (the statement is
    a conclusion line that says the verdict and nothing else, "Conclusion:
    DEFER.", so a one-line summary has nothing to quote from it), a
    `needle`, text a page can find the paragraph by, and for a passage that
    ends with a colon what it introduces (see _list_after): `items`, the
    entries of the list right under it, quoted, `ordered`, whether that list
    is numbered, `listed`, how many entries it has (0: no list is right
    under it; None: the passage does not end with a colon), and `nested`,
    whether entries are nested under them that are not quoted. Points the
    paragraph numbers "(1) ... (2) ..." come the same way, and `follows` ends
    before them (see _numbered_points). `statements` lists every one found,
    so a disagreement can be shown rather than hidden.
    """
    text = _OWNED_BLOCK.sub("", report or "")
    statements: list[dict[str, Any]] = []
    own_lines: list[int] = []
    parts = list(_blocks(text))
    for at, part in enumerate(parts):
        if part is None:
            continue
        section, kind, block, _ = part
        sentences = _sentences(block)
        for index, sentence in enumerate(sentences):
            stated = _verdict_in(sentence, heads_block=index == 0)
            if stated is None:
                continue
            code, own_line = stated
            if own_line:
                own_lines.append(len(statements))
            shown = _plain(_LIST_ITEM.sub("", sentence))
            rest = sentences[index + 1:]
            follows = [_shorten(_plain(s)) for s in rest[:_FOLLOWS]]
            # The sentence the passage ends with, as written, and the block it
            # stands in. A colon is not a stop (_STOP), so a sentence that ends
            # with one is the last of its block: the list under that block is
            # the one it introduces. Read whole, not as _shorten leaves it: a
            # long sentence would end with "…" there, not with its colon.
            last, closes = sentences[index + len(follows)], at
            if kind == PARAGRAPH and len(sentences) == 1:
                # The conclusion is the whole paragraph; its reasons, if the
                # writer gave them, open the next one.
                follows = _next_paragraph(parts, at)
                if follows:
                    rest = _sentences(parts[at + 1][2])
                    last, closes = rest[len(follows) - 1], at + 1
            items: list[str] = []
            ordered = False
            listed: int | None = None
            nested = False
            if leads_in(_plain(last)):
                # What the passage introduces: the list right under a paragraph,
                # or nothing (a list item, a quote, a sub-heading ending with a
                # colon), and then the card says the report goes on.
                items, ordered, listed, nested = (_list_after(parts, closes) if kind == PARAGRAPH
                                                  else ([], False, 0, False))
            quoted, points = _numbered_points(shown, rest, _next_paragraph(parts, closes))
            if points:
                follows = [_shorten(s) for s in quoted[1:]]
                items, ordered, listed = [_shorten(point) for point in points], True, len(points)
                # A list under the last point is not quoted.
                nested = leads_in(points[-1]) and bool(_list_after(parts, closes)[0])
            statements.append({
                "verdict": code,
                "statement": _shorten(quoted[0] if points else shown),
                "section": section,
                "follows": follows,
                "needle": _needle(_LIST_ITEM.sub("", sentence)),
                "bare": own_line and _says_only_the_verdict(shown),
                "items": items,
                "ordered": ordered,
                "listed": listed,
                "nested": nested,
            })
    codes = sorted({item["verdict"] for item in statements}, key=VERDICTS.index)
    empty = {"verdict": None, "statement": None, "section": None, "follows": [], "needle": None,
             "bare": False, "items": [], "ordered": False, "listed": None, "nested": False}
    if not statements:
        return {"status": NOT_STATED, **empty, "statements": []}
    if set(codes) == {"go", "conditional_go"}:
        # One place says "GO, subject to ..." and another only "GO": the same
        # conclusion, and the place with the condition is the one to quote (#1729).
        codes = ["conditional_go"]
    if len(codes) > 1:
        return {"status": CONFLICTING, **empty, "statements": statements}
    # Which of several agreeing statements to quote. The report's own
    # conclusion line where it has one ("Conclusion: DEFER."), else the first.
    # The one production report read for this (2026-11-18) says DEFER twice:
    # in passing, at the end of a long sentence about the preferred route in
    # its summary, and as a labelled line in its recommendations, followed by
    # the reasons and by what would reopen the decision. The second is what a
    # reader of the card is after, and the contract puts the conclusion there.
    own = [statements[at] for at in own_lines]
    shown = next(item for item in own + statements if item["verdict"] == codes[0])
    return {"status": STATED, **shown, "statements": statements}
