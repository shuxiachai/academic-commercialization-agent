"""How a saved report reads on screen and in its PDF; the saved file is not touched.

The saved Markdown is the audit record, and its download keeps every byte,
less the notes a writer left above the title of a report saved before the
worker cut them (without_writer_notes). Two code-written parts of it read
badly as delivered:

- The applicability paragraph states the gate as codes ("Mode `orientation`
  ... `not_established`"). Shown, it becomes the same facts as sentences, in
  English, Chinese, Japanese, Korean, German, Spanish, French, Hindi, Portuguese,
  Russian or Arabic. Other languages keep the paragraph as saved, without its
  marker (applicability_for_display).
- The reference list is written by the pinned evidence.py: a title or reason
  that already ends in a full stop gets a second one, and a non-English report
  carries an English heading ("## References") and English labels and codes.
  Shown, the doubled stops go (a cut title's "..." stays as one ellipsis
  character), a report in another language of HEADING_TRANSLATIONS shows the
  list under that language's heading and with its labels (_ENTRY_LABELS), and a
  Chinese report also reads "个人发明人" for a patent with no company applicant. A
  patent dated 1 January whose note gives only that same publication year,
  without the applicant sentence that marks a page read, shows the year alone
  ("Published: 2017." / 「发布：2017」); the saved date is not changed. For
  German, French, Spanish, Italian, Portuguese, Russian, Arabic and Hindi the
  English legend line under it is shown in that language (_DISPLAY_LEGENDS). A
  Chinese report also shows each credibility note source_pipeline.py writes in
  Chinese (credibility_notes_zh); a note that table does not know stays as
  written.
- The proofreading record ("## Reviewer Notes") is written by code under an
  English heading. A Chinese report shows that heading in Chinese; the notes
  stay as saved.

- The section headings are a fixed set (evidence._REQUIRED_REPORT_HEADINGS).
  A report in another language is written under translations of them, and
  until 2026-11-19 a model call made that translation at the start of every
  such run. When the call failed, the writer was given the English headings
  and the report was saved with them: a Chinese report read "Executive
  Summary", "1. Technology Overview & Maturity" and so on over Chinese text,
  and nothing said why. HEADING_TRANSLATIONS is that translation as a table.
  A run now takes its headings from it (language.translate_headings), and a
  report saved with the English ones is shown under the table's.
- The writer's contract spells the verdict vocabulary "GO/NO_GO" and reports
  repeat it; the page writes "GO / NO-GO" everywhere else. Shown, the report
  writes it the page's way. A lone NO_GO or CONDITIONAL_GO is written as the
  conclusion card writes it ("NO-GO", "有条件 GO").
- The contract quotes some terms in English ("not established", "gated action
  plan", "analyst proposal"), and a report in another language can keep that
  English as a gloss after its translation. Shown, that gloss goes; others stay.
  In Chinese prose, a standalone "not established" reads "未确立".
  Spanish, French, Japanese, Korean, German, Hindi, Portuguese, Russian and
  Arabic reports translate standalone "not established" and drop a bracketed
  repeat.
- The writer is also told the gate's mode by its code, and a report can say
  "Assessment mode: decision_support." Shown, the code is a word: "decision
  support", "orientation" (with localized wording in Chinese, Spanish,
  French, Japanese, Korean, German, Hindi, Portuguese, Russian and Arabic
  reports).
- Each reference entry states its source's type as evidence.py's code
  ("Type: company_disclosure"), and a patent's title as Google Patents served
  it, with " - Google Patents" on the end. Shown, the type is a phrase in the
  report's language, and the site's name is off the title (as result.js does
  for the Sources tab and the brief). An uploaded paper's synthetic placeholder
  DOI (`https://doi.org/10.0000/uploaded-...`) is shown as a phrase with no
  link, without the sentence explaining the placeholder identifier.

Which language a report is in comes from its applicability paragraph where
it has one. A report made from the command line has none, and was taken for
English whatever it was written in; it is now known by the legend evidence.py
writes as the first line of every reference list. Korean scope and prose
follow the headings' language: the saved gate is English, while the legend
or recorded output language identifies Korean. Hindi, Portuguese, Russian and
Arabic scope and prose follow the recorded output language the same way.

Nothing here changes what the gate allowed: the sentences are chosen from the
codes in the saved paragraph, and an unknown code keeps the saved wording.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from academic_agent.credibility_notes_zh import note_in_chinese
from academic_agent.decision_verdict import _CARD_COPY, _needle
from academic_agent.report_applicability import (
    _COPY,
    _OPENING_TITLE,
    _OWNED_BLOCK,
)

# The verdict vocabulary as the writer's contract and the gate's own
# paragraph spell it, in or out of code marks. Upper case only: "a go/no-go
# decision" is English prose, and seven saved reports use it that way. The
# edges are Latin letters and not \b: Chinese text runs straight into the
# word ("未进行GO/NO_GO决策评估"), and to Python a Chinese character is a
# word character.
_GO_NO_GO = re.compile(r"`GO\s*/\s*NO[_-]GO`|(?<![A-Za-z0-9_])GO\s*/\s*NO[_-]GO(?![A-Za-z0-9_])")
GO_NO_GO = "GO / NO-GO"
# The single verdicts as the contract spells them, which the writer repeats
# ("则转为 NO_GO"). Shown in the conclusion card's words for the report's
# language (decision_verdict._CARD_COPY), with the same edges as GO/NO_GO.
_VERDICT_CODE = re.compile(r"`(NO_GO|CONDITIONAL_GO)`|(?<![A-Za-z0-9_])(NO_GO|CONDITIONAL_GO)(?![A-Za-z0-9_])")
_VERDICT_KEYS = {"NO_GO": "no_go", "CONDITIONAL_GO": "conditional_go"}

_SCOPE: dict[str, dict[str, str]] = {
    "English": {
        "label": "Scope of this assessment",
        "orientation": "An orientation brief: no decision context was given, so it gives no "
                       f"{GO_NO_GO} for a particular decision-maker.",
        "decision_context_incomplete": f"The decision context is incomplete, so no {GO_NO_GO} is "
                                       "given for a particular decision-maker.",
        "decision_support": f"Decision support: the context given allows a {GO_NO_GO} for this "
                            "decision-maker; the cited evidence still governs it.",
        "not_allowed": f"No {GO_NO_GO} is given for a particular decision-maker.",
        "not_established": "No success criteria were given, so any thresholds in the report are "
                           "the analyst's proposals.",
        "user_supplied_unapproved": "Success criteria were supplied but not confirmed by the "
                                    "decision-maker.",
        "owner_approved": "The decision-maker approved the success criteria.",
    },
    "Simplified Chinese": {
        "label": "评估范围",
        "orientation": f"方向性简报：没有提供具体决策场景，因此不针对任何决策者给出 {GO_NO_GO}。",
        "decision_context_incomplete": f"决策场景信息不完整，因此不针对具体决策者给出 {GO_NO_GO}。",
        "decision_support": f"决策支持：已提供的决策场景允许针对该决策者给出 {GO_NO_GO}，结论仍以引用证据为准。",
        "not_allowed": f"不针对具体决策者给出 {GO_NO_GO}。",
        "not_established": "未提供成功标准，报告中的决策门槛均为分析者建议。",
        "user_supplied_unapproved": "已提供成功标准，但未经决策者确认。",
        "owner_approved": "成功标准已获决策者批准。",
    },
    "Traditional Chinese": {
        "label": "評估範圍",
        "orientation": f"方向性簡報：未提供具體的決策情境，因此不針對任何決策者提出 {GO_NO_GO}。",
        "decision_context_incomplete": f"決策情境資訊不完整，因此不針對特定決策者提出 {GO_NO_GO}。",
        "decision_support": f"決策支援：依所提供的決策情境，可針對該決策者提出 {GO_NO_GO}，結論仍以引用的證據為準。",
        "not_allowed": f"不針對特定決策者提出 {GO_NO_GO}。",
        "not_established": "未提供成功標準，報告中的決策門檻均為分析者的建議。",
        "user_supplied_unapproved": "已提供成功標準，但未經決策者確認。",
        "owner_approved": "成功標準已獲決策者核准。",
    },
    "Japanese": {
        "label": "評価の範囲",
        "orientation": "オリエンテーション評価：意思決定の文脈が示されていないため、"
                       f"特定の担当者向けの {GO_NO_GO} は示しません。",
        "decision_context_incomplete": f"意思決定の文脈が不完全なため、特定の担当者向けの {GO_NO_GO} は示しません。",
        "decision_support": f"意思決定支援：示された文脈により、この担当者向けの {GO_NO_GO} を示せます。"
                            "結論は引用された証拠に基づきます。",
        "not_allowed": f"特定の担当者向けの {GO_NO_GO} は示しません。",
        "not_established": "成功基準が示されていないため、報告書内の判断閾値はすべて分析者の提案です。",
        "user_supplied_unapproved": "成功基準は示されていますが、担当者の確認を受けていません。",
        "owner_approved": "成功基準は担当者が承認しています。",
    },
    "Korean": {
        "label": "평가 범위",
        "orientation": f"방향성 보고서: 의사결정 맥락이 제시되지 않아 특정 의사결정자에 대한 {GO_NO_GO} 판단은 제시하지 않습니다.",
        "decision_context_incomplete": f"의사결정 맥락이 불완전하여 특정 의사결정자에 대한 {GO_NO_GO} 판단은 제시하지 않습니다.",
        "decision_support": f"의사결정 지원: 제시된 맥락에 따라 이 의사결정자에 대한 {GO_NO_GO} 판단을 제시할 수 있으며, 결론은 인용된 근거에 따릅니다.",
        "not_allowed": f"특정 의사결정자에 대한 {GO_NO_GO} 판단은 제시하지 않습니다.",
        "not_established": "성공 기준이 제시되지 않아 보고서의 판단 기준값은 모두 분석자의 제안입니다.",
        "user_supplied_unapproved": "성공 기준이 제시되었지만 의사결정자의 확인을 받지 않았습니다.",
        "owner_approved": "의사결정자가 성공 기준을 승인했습니다.",
        "caveat": "승인된 기준이라고 명시되지 않은 추가 판단 기준값은 모두 분석자의 제안이며, 인용된 벤치마크는 의사결정자의 승인을 뜻하지 않습니다.",
    },
    "German": {
        "label": "Geltungsbereich dieser Bewertung",
        "orientation": f"Orientierungsbericht: Es wurde kein Entscheidungskontext angegeben, daher gibt er kein {GO_NO_GO} für bestimmte Entscheidungsträger.",
        "decision_context_incomplete": f"Der Entscheidungskontext ist unvollständig, daher wird kein {GO_NO_GO} für bestimmte Entscheidungsträger gegeben.",
        "decision_support": f"Entscheidungsunterstützung: Der angegebene Kontext erlaubt ein {GO_NO_GO} für diese Entscheidungsträger; maßgeblich bleiben die zitierten Belege.",
        "not_allowed": f"Es wird kein {GO_NO_GO} für bestimmte Entscheidungsträger gegeben.",
        "not_established": "Es wurden keine Erfolgskriterien angegeben, daher sind alle Schwellenwerte im Bericht Analystenvorschläge.",
        "user_supplied_unapproved": "Erfolgskriterien wurden angegeben, aber nicht von den Entscheidungsträgern bestätigt.",
        "owner_approved": "Die Entscheidungsträger haben die Erfolgskriterien genehmigt.",
    },
    "Portuguese": {
        "label": "Escopo desta avaliação",
        "orientation": f"Relatório de orientação: não foi informado um contexto de decisão, por isso não oferece um {GO_NO_GO} para um tomador de decisão específico.",
        "decision_context_incomplete": f"O contexto de decisão está incompleto, por isso não se oferece um {GO_NO_GO} para um tomador de decisão específico.",
        "decision_support": f"Apoio à decisão: o contexto informado permite um {GO_NO_GO} para este tomador de decisão; a evidência citada continua sendo o que decide.",
        "not_allowed": f"Não se oferece um {GO_NO_GO} para um tomador de decisão específico.",
        "not_established": "Não foram informados critérios de sucesso, por isso todos os limiares do relatório são propostas do analista.",
        "user_supplied_unapproved": "Foram informados critérios de sucesso, mas o tomador de decisão não os confirmou.",
        "owner_approved": "O tomador de decisão aprovou os critérios de sucesso.",
        "caveat": "Qualquer limiar de decisão adicional é uma proposta do analista, salvo indicação expressa de que foi aprovado pelo tomador de decisão; uma referência citada não estabelece essa aprovação.",
    },
    "Spanish": {
        "label": "Alcance de esta evaluación",
        "orientation": "Informe de orientación: no se indicó un contexto de decisión, por lo que no "
                       f"ofrece un {GO_NO_GO} para un responsable de decisión concreto.",
        "decision_context_incomplete": "El contexto de decisión está incompleto, por lo que no se "
                                       f"ofrece un {GO_NO_GO} para un responsable de decisión concreto.",
        "decision_support": f"Apoyo a la decisión: el contexto indicado permite un {GO_NO_GO} para "
                            "este responsable de decisión; la evidencia citada sigue siendo la que decide.",
        "not_allowed": f"No se ofrece un {GO_NO_GO} para un responsable de decisión concreto.",
        "not_established": "No se indicaron criterios de éxito, por lo que todos los umbrales del "
                           "informe son propuestas del analista.",
        "user_supplied_unapproved": "Se indicaron criterios de éxito, pero el responsable de decisión "
                                    "no los ha confirmado.",
        "owner_approved": "El responsable de decisión aprobó los criterios de éxito.",
    },
    "French": {
        "label": "Portée de cette évaluation",
        "orientation": "Rapport d’orientation : aucun contexte de décision n’a été indiqué ; il ne "
                       f"donne donc pas de {GO_NO_GO} pour un décideur particulier.",
        "decision_context_incomplete": f"Le contexte de décision est incomplet ; aucun {GO_NO_GO} "
                                       "n’est donc donné pour un décideur particulier.",
        "decision_support": f"Aide à la décision : le contexte indiqué permet un {GO_NO_GO} pour ce "
                            "décideur ; les éléments cités restent déterminants.",
        "not_allowed": f"Aucun {GO_NO_GO} n’est donné pour un décideur particulier.",
        "not_established": "Aucun critère de réussite n’a été indiqué ; tous les seuils du rapport "
                           "sont donc des propositions de l’analyste.",
        "user_supplied_unapproved": "Des critères de réussite ont été indiqués, mais le décideur ne "
                                    "les a pas confirmés.",
        "owner_approved": "Le décideur a approuvé les critères de réussite.",
    },
    "Hindi": {
        "label": "इस आकलन का दायरा",
        "orientation": "अभिमुखीकरण रिपोर्ट: कोई निर्णय-संदर्भ नहीं दिया गया, इसलिए यह किसी विशेष "
                       f"निर्णयकर्ता के लिए {GO_NO_GO} नहीं देती।",
        "decision_context_incomplete": "निर्णय-संदर्भ अधूरा है, इसलिए किसी विशेष निर्णयकर्ता के लिए "
                                       f"{GO_NO_GO} नहीं दिया जाता।",
        "decision_support": f"निर्णय सहायता: दिया गया संदर्भ इस निर्णयकर्ता के लिए {GO_NO_GO} की "
                            "अनुमति देता है; उद्धृत साक्ष्य ही इसका आधार बना रहता है।",
        "not_allowed": f"किसी विशेष निर्णयकर्ता के लिए {GO_NO_GO} नहीं दिया जाता।",
        "not_established": "सफलता मानदंड नहीं दिए गए, इसलिए रिपोर्ट के सभी सीमा-मान विश्लेषक के "
                           "प्रस्ताव हैं।",
        "user_supplied_unapproved": "सफलता मानदंड दिए गए, लेकिन निर्णयकर्ता ने उनकी पुष्टि नहीं की।",
        "owner_approved": "निर्णयकर्ता ने सफलता मानदंडों को स्वीकृति दी है।",
        "caveat": "कोई भी अतिरिक्त निर्णय सीमा-मान विश्लेषक का प्रस्ताव है, जब तक उसे स्पष्ट रूप से "
                  "निर्णयकर्ता द्वारा स्वीकृत न बताया गया हो; उद्धृत मानक से यह स्वीकृति स्थापित "
                  "नहीं होती।",
    },
    "Russian": {
        "label": "Рамки этой оценки",
        "orientation": "Ориентировочный обзор: контекст решения не указан, поэтому "
                       f"{GO_NO_GO} для конкретного лица, принимающего решение, не даётся.",
        "decision_context_incomplete": f"Контекст решения неполон, поэтому {GO_NO_GO} для "
                                       "конкретного лица, принимающего решение, не даётся.",
        "decision_support": f"Поддержка решения: указанный контекст позволяет дать {GO_NO_GO} для "
                            "этого лица, принимающего решение; определяющими остаются процитированные данные.",
        "not_allowed": f"{GO_NO_GO} для конкретного лица, принимающего решение, не даётся.",
        "not_established": "Критерии успеха не указаны, поэтому все пороговые значения в отчёте — "
                           "предложения аналитика.",
        "user_supplied_unapproved": "Критерии успеха указаны, но лицо, принимающее решение, их не "
                                    "подтвердило.",
        "owner_approved": "Лицо, принимающее решение, утвердило критерии успеха.",
        "caveat": "Любой дополнительный порог решения — предложение аналитика, если прямо не указано, "
                  "что он утверждён лицом, принимающим решение; процитированный ориентир такого "
                  "утверждения не означает.",
    },
    "Arabic": {
        "label": "نطاق هذا التقييم",
        "orientation": f"موجز توجيهي: لم يُقدَّم سياق للقرار، لذا لا يقدّم {GO_NO_GO} لصانع قرار بعينه.",
        "decision_context_incomplete": f"سياق القرار غير مكتمل، لذا لا يُقدَّم {GO_NO_GO} لصانع قرار بعينه.",
        "decision_support": f"دعم القرار: يتيح السياق المقدَّم إصدار {GO_NO_GO} لصانع القرار هذا، "
                            "ويبقى الحكم للأدلة المستشهد بها.",
        "not_allowed": f"لا يُقدَّم {GO_NO_GO} لصانع قرار بعينه.",
        "not_established": "لم تُقدَّم معايير للنجاح، لذا فإن جميع العتبات الواردة في التقرير "
                           "مقترحات من المحلل.",
        "user_supplied_unapproved": "قُدِّمت معايير للنجاح، لكن صانع القرار لم يؤكدها.",
        "owner_approved": "وافق صانع القرار على معايير النجاح.",
        "caveat": "أي عتبة قرار إضافية هي اقتراح من المحلل ما لم يُذكر صراحةً أنها معتمدة من صانع "
                  "القرار، والاستشهاد بمعيار مرجعي لا يعني موافقة صانع القرار.",
    },
}
_MODES = ("orientation", "decision_context_incomplete", "decision_support")
_PROVENANCE = ("not_established", "user_supplied_unapproved", "owner_approved")
_CODE = re.compile(r"`([a-z_]+)`")

# evidence._canonical_reference_section, entry by entry.
_ENTRY = re.compile(
    r"^\[(?P<id>[APM]\d+)\] (?P<head>.*?) Published: (?P<published>.*?)\. "
    r"Accessed: (?P<accessed>.*?)\. Type: (?P<type>[a-z_]+)\. "
    r"Credibility: (?P<credibility>high|medium|low)\. Rationale: (?P<why>.*?)\.+ (?P<url>\S+)\s*$"
)
# source_pipeline.py writes a patent's publication year taken from its number
# as 1 January until the patent's page can be read, and puts that year in the
# note ("publication year: ..."). _APPLICANT_NOTE is the sentence added only
# after the page was read. Both are copies, for the same reason _LEGENDS is
# one; tests/test_report_display.py holds them to source_pipeline.py.
_PUBLICATION_YEAR = re.compile(r"\bpublication year:\s*(?P<year>\d{4})(?!\d)")
_JANUARY_FIRST = re.compile(r"^(?P<year>\d{4})-01-01$")
_APPLICANT_NOTE = (
    " Applicant: as listed by Google Patents, which notes its list may be "
    "inaccurate; not a legal title search."
)
# evidence.SourceType, as a reader is told it. The page's Sources tab names no
# type (it groups sources as academic, patent and market), so this is the one
# table; tests/test_report_display.py holds its keys to the Literal.
SOURCE_TYPES: dict[str, dict[str, str]] = {
    "English": {
        "academic_paper": "Academic paper", "patent": "Patent", "company_disclosure": "Company disclosure",
        "government": "Government source", "standards_body": "Standards body",
        "research_institute": "Research institute", "market_report": "Market report",
        "reputable_news": "News report", "other": "Other",
    },
    "Simplified Chinese": {
        "academic_paper": "学术论文", "patent": "专利", "company_disclosure": "公司披露",
        "government": "政府来源", "standards_body": "标准机构", "research_institute": "研究机构",
        "market_report": "市场报告", "reputable_news": "新闻报道", "other": "其他",
    },
    "Traditional Chinese": {
        "academic_paper": "學術論文", "patent": "專利", "company_disclosure": "公司揭露資訊",
        "government": "政府來源", "standards_body": "標準機構", "research_institute": "研究機構",
        "market_report": "市場報告", "reputable_news": "新聞報導", "other": "其他",
    },
    "Japanese": {
        "academic_paper": "学術論文", "patent": "特許", "company_disclosure": "企業の開示情報", "government": "政府の情報源",
        "standards_body": "標準化団体", "research_institute": "研究機関", "market_report": "市場レポート",
        "reputable_news": "報道記事", "other": "その他",
    },
    "Korean": {
        "academic_paper": "학술 논문", "patent": "특허", "company_disclosure": "기업 공개 자료", "government": "정부 자료",
        "standards_body": "표준화 기구", "research_institute": "연구 기관", "market_report": "시장 보고서",
        "reputable_news": "뉴스 보도", "other": "기타",
    },
    "German": {
        "academic_paper": "Wissenschaftliche Arbeit", "patent": "Patent",
        "company_disclosure": "Unternehmensangabe", "government": "Behördliche Quelle",
        "standards_body": "Normungsorganisation", "research_institute": "Forschungsinstitut",
        "market_report": "Marktbericht", "reputable_news": "Nachrichtenbericht", "other": "Sonstiges",
    },
    "French": {
        "academic_paper": "Article scientifique", "patent": "Brevet",
        "company_disclosure": "Publication d'entreprise", "government": "Source gouvernementale",
        "standards_body": "Organisme de normalisation", "research_institute": "Institut de recherche",
        "market_report": "Étude de marché", "reputable_news": "Article de presse", "other": "Autre",
    },
    "Spanish": {
        "academic_paper": "Artículo académico", "patent": "Patente",
        "company_disclosure": "Información de la empresa", "government": "Fuente gubernamental",
        "standards_body": "Organismo de normalización", "research_institute": "Instituto de investigación",
        "market_report": "Informe de mercado", "reputable_news": "Noticia", "other": "Otro",
    },
    "Italian": {
        "academic_paper": "Articolo scientifico", "patent": "Brevetto",
        "company_disclosure": "Informazione aziendale", "government": "Fonte governativa",
        "standards_body": "Ente di normazione", "research_institute": "Istituto di ricerca",
        "market_report": "Rapporto di mercato", "reputable_news": "Notizia", "other": "Altro",
    },
    "Portuguese": {
        "academic_paper": "Artigo acadêmico", "patent": "Patente",
        "company_disclosure": "Divulgação da empresa", "government": "Fonte governamental",
        "standards_body": "Organismo de normalização", "research_institute": "Instituto de pesquisa",
        "market_report": "Relatório de mercado", "reputable_news": "Notícia", "other": "Outro",
    },
    "Russian": {
        "academic_paper": "Научная статья", "patent": "Патент", "company_disclosure": "Информация компании",
        "government": "Государственный источник", "standards_body": "Орган по стандартизации",
        "research_institute": "Исследовательский институт", "market_report": "Отчёт о рынке",
        "reputable_news": "Новостная публикация", "other": "Другое",
    },
    "Arabic": {
        "academic_paper": "ورقة أكاديمية", "patent": "براءة اختراع", "company_disclosure": "إفصاح شركة",
        "government": "مصدر حكومي", "standards_body": "هيئة معايير", "research_institute": "معهد أبحاث",
        "market_report": "تقرير سوق", "reputable_news": "تقرير إخباري", "other": "أخرى",
    },
    "Hindi": {
        "academic_paper": "शोध पत्र", "patent": "पेटेंट", "company_disclosure": "कंपनी की जानकारी",
        "government": "सरकारी स्रोत", "standards_body": "मानक संस्था", "research_institute": "शोध संस्थान",
        "market_report": "बाज़ार रिपोर्ट", "reputable_news": "समाचार रिपोर्ट", "other": "अन्य",
    },
}
# source_pipeline.py's notes for rows typed by URL shape alone. Kept as a copy
# for the same reason _LEGENDS is one; tests/test_report_display.py holds them
# to the originals.
_URL_SHAPE_NOTES: dict[str, str] = {
    "reputable_news": (
        "News-style page inferred from URL shape; the site is on none of the "
        "approved news lists, and its publisher and ownership are unverified. "
        "Corroborate claims at the original source."
    ),
    "company_disclosure": (
        "Company-style content candidate inferred from URL shape; ownership "
        "and first-party attribution are unverified. Corroborate claims at "
        "the original source."
    ),
    "other": (
        "Organisation site (.org) admitted by its URL shape: not a company, and "
        "on none of the approved lists. Corroborate claims at the original source."
    ),
}
_URL_SHAPE_SOURCE_TYPES: dict[str, dict[str, str]] = {
    "English": {
        "reputable_news": "News-style page (unverified)",
        "company_disclosure": "Company-style page (unverified)",
        "other": "Organisation site (unverified)",
    },
    "Simplified Chinese": {
        "reputable_news": "新闻类网页（未核实）",
        "company_disclosure": "公司类网页（未核实）",
        "other": "机构网站（未核实）",
    },
    "Traditional Chinese": {
        "reputable_news": "新聞類網頁（未核實）",
        "company_disclosure": "公司類網頁（未核實）",
        "other": "機構網站（未核實）",
    },
    "Japanese": {
        "reputable_news": "ニュース形式のページ（未確認）",
        "company_disclosure": "企業サイト形式のページ（未確認）",
        "other": "団体のサイト（未確認）",
    },
    "Korean": {
        "reputable_news": "뉴스 형식 페이지(미확인)",
        "company_disclosure": "기업 형식 페이지(미확인)",
        "other": "기관 사이트(미확인)",
    },
    "German": {
        "reputable_news": "Nachrichtenartige Seite (ungeprüft)",
        "company_disclosure": "Unternehmensartige Seite (ungeprüft)",
        "other": "Website einer Organisation (ungeprüft)",
    },
    "French": {
        "reputable_news": "Page de type actualité (non vérifiée)",
        "company_disclosure": "Page de type entreprise (non vérifiée)",
        "other": "Site d'organisation (non vérifié)",
    },
    "Spanish": {
        "reputable_news": "Página de tipo noticia (sin verificar)",
        "company_disclosure": "Página de tipo empresa (sin verificar)",
        "other": "Sitio de una organización (sin verificar)",
    },
    "Italian": {
        "reputable_news": "Pagina di tipo notizia (non verificata)",
        "company_disclosure": "Pagina di tipo aziendale (non verificata)",
        "other": "Sito di un'organizzazione (non verificato)",
    },
    "Portuguese": {
        "reputable_news": "Página de tipo notícia (não verificada)",
        "company_disclosure": "Página de tipo empresa (não verificada)",
        "other": "Site de organização (não verificado)",
    },
    "Russian": {
        "reputable_news": "Страница новостного типа (не проверено)",
        "company_disclosure": "Страница корпоративного типа (не проверено)",
        "other": "Сайт организации (не проверено)",
    },
    "Arabic": {
        "reputable_news": "صفحة إخبارية الطابع (غير متحقق منها)",
        "company_disclosure": "صفحة ذات طابع تجاري (غير متحقق منها)",
        "other": "موقع منظمة (غير متحقق منه)",
    },
    "Hindi": {
        "reputable_news": "समाचार जैसा पेज (असत्यापित)",
        "company_disclosure": "कंपनी जैसा पेज (असत्यापित)",
        "other": "संगठन की साइट (असत्यापित)",
    },
}
# The words of a reference entry whose list is not in English, in the order an
# entry gives them; "tiers" are high, medium and low. result.js reads the
# entries back for the citation cards (citationIndex), so a label changed here
# changes there too; tests/test_web_result_readability.py compares the two.
_ENTRY_LABELS: dict[str, dict[str, str | tuple[str, str, str]]] = {
    "Simplified Chinese": {
        "published": "发布：", "accessed": "访问：", "type": "类型：", "credibility": "可信度：",
        "rationale": "依据：", "undated": "未注明", "tiers": ("高", "中", "低"),
    },
    "Traditional Chinese": {
        "published": "發布：", "accessed": "存取：", "type": "類型：", "credibility": "可信度：",
        "rationale": "依據：", "undated": "未註明", "tiers": ("高", "中", "低"),
    },
    "Japanese": {
        "published": "発行：", "accessed": "アクセス：", "type": "種類：", "credibility": "信頼性：",
        "rationale": "根拠：", "undated": "記載なし", "tiers": ("高", "中", "低"),
    },
    "Korean": {
        "published": "발행:", "accessed": "접속:", "type": "유형:", "credibility": "신뢰도:",
        "rationale": "근거:", "undated": "날짜 없음", "tiers": ("높음", "중간", "낮음"),
    },
    "German": {
        "published": "Veröffentlicht:", "accessed": "Abgerufen:", "type": "Art:", "credibility": "Glaubwürdigkeit:",
        "rationale": "Begründung:", "undated": "o. D.", "tiers": ("hoch", "mittel", "gering"),
    },
    "French": {
        "published": "Publié :", "accessed": "Consulté :", "type": "Type :", "credibility": "Fiabilité :",
        "rationale": "Justification :", "undated": "s. d.", "tiers": ("élevée", "moyenne", "faible"),
    },
    "Spanish": {
        "published": "Publicado:", "accessed": "Consultado:", "type": "Tipo:", "credibility": "Fiabilidad:",
        "rationale": "Justificación:", "undated": "s. f.", "tiers": ("alta", "media", "baja"),
    },
    "Italian": {
        "published": "Pubblicato:", "accessed": "Consultato:", "type": "Tipo:", "credibility": "Affidabilità:",
        "rationale": "Motivazione:", "undated": "s.d.", "tiers": ("alta", "media", "bassa"),
    },
    "Portuguese": {
        "published": "Publicado:", "accessed": "Acessado:", "type": "Tipo:", "credibility": "Credibilidade:",
        "rationale": "Justificativa:", "undated": "s.d.", "tiers": ("alta", "média", "baixa"),
    },
    "Russian": {
        "published": "Опубликовано:", "accessed": "Дата обращения:", "type": "Тип:", "credibility": "Достоверность:",
        "rationale": "Обоснование:", "undated": "б. д.", "tiers": ("высокая", "средняя", "низкая"),
    },
    "Arabic": {
        "published": "النشر:", "accessed": "الاطلاع:", "type": "النوع:", "credibility": "الموثوقية:",
        "rationale": "الأساس:", "undated": "دون تاريخ", "tiers": ("عالية", "متوسطة", "منخفضة"),
    },
    "Hindi": {
        "published": "प्रकाशित:", "accessed": "देखा गया:", "type": "प्रकार:", "credibility": "विश्वसनीयता:",
        "rationale": "आधार:", "undated": "तिथि नहीं", "tiers": ("उच्च", "मध्यम", "निम्न"),
    },
}
_TIERS = ("high", "medium", "low")
_CHINESE = ("Simplified Chinese", "Traditional Chinese")

# pdf_extractor._PLACEHOLDER_DOI_PREFIX, joined to https://doi.org/ by the
# pinned evidence.py. Kept as a copy for the same reason _LEGENDS is one;
# tests/test_report_display.py holds it to the original. Languages match
# SOURCE_TYPES: anything outside it falls back to English.
_UPLOAD_PLACEHOLDER_PREFIX = "10.0000/uploaded-"
_UPLOAD_PLACEHOLDER_URL_PREFIX = f"https://doi.org/{_UPLOAD_PLACEHOLDER_PREFIX}"
_UPLOAD_PLACEHOLDER_NOTE = "The identifier shown is an upload placeholder, not a registered DOI"
_UPLOAD_PLACEHOLDER_NOTE_TAIL = re.compile(rf"[ \t]*{re.escape(_UPLOAD_PLACEHOLDER_NOTE)}$")
_UPLOAD_PLACEHOLDER_TEXT: dict[str, str] = {
    "English": "Uploaded paper, no public link",
    "Simplified Chinese": "上传的论文，没有公开链接",
    "Traditional Chinese": "上傳的論文，沒有公開連結",
}

PAPER_OVERRIDE_FIELDS: tuple[str, ...] = (
    "core_contribution",
    "application_domain",
    "key_metrics",
    "delta_from_prior",
)
# Field names match web/static/js/i18n.js (paper_* keys) for English and
# Simplified Chinese; tests/test_report_display.py holds the two together.
PAPER_OVERRIDE_LABELS: dict[str, dict[str, str]] = {
    "English": {
        "core_contribution": "Core contribution",
        "application_domain": "Field of application",
        "key_metrics": "Key figures",
        "delta_from_prior": "What is new compared with earlier work",
    },
    "Simplified Chinese": {
        "core_contribution": "核心贡献",
        "application_domain": "应用领域",
        "key_metrics": "关键数据",
        "delta_from_prior": "与已有工作相比的新意",
    },
    "Traditional Chinese": {
        "core_contribution": "核心貢獻",
        "application_domain": "應用領域",
        "key_metrics": "關鍵數據",
        "delta_from_prior": "與既有研究相比的新意",
    },
}
_PAPER_CORRECTED_COPY: dict[str, tuple[str, str]] = {
    "English": ("Of the text saved for A1, the uploader corrected: {fields}.", ", "),
    "Simplified Chinese": ("A1 保存的内容里，以下各项由上传者修改过：{fields}。", "、"),
    "Traditional Chinese": ("A1 保存的內容裡，以下各項由上傳者修改過：{fields}。", "、"),
}


def paper_corrected_fields(run_dir: Path | str) -> list[str]:
    """Paper field names listed in .run-spec.json's paper_overrides.

    Parses JSON directly so unknown names are dropped instead of failing the
    whole list via PaperOverrides' extra='forbid'. No override value leaves.
    """
    try:
        raw = json.loads((Path(run_dir) / ".run-spec.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    if not isinstance(raw, dict):
        return []
    overrides = raw.get("paper_overrides")
    if not isinstance(overrides, dict):
        return []
    return [field for field in PAPER_OVERRIDE_FIELDS if field in overrides and overrides[field] is not None]


def paper_corrected_sentence(fields: Sequence[str], language: str | None = None) -> str:
    """The disclosure sentence for corrected A1 fields, or '' when none are known."""
    if not fields or isinstance(fields, (str, bytes)):
        return ""
    present = {field for field in fields if isinstance(field, str)}
    ordered = [field for field in PAPER_OVERRIDE_FIELDS if field in present]
    if not ordered:
        return ""
    chosen = language if language in _PAPER_CORRECTED_COPY else "English"
    template, sep = _PAPER_CORRECTED_COPY[chosen]
    labels = PAPER_OVERRIDE_LABELS[chosen]
    return template.format(fields=sep.join(labels[field] for field in ordered))

# Google Patents ends the page title it serves with " - Google Patents", and
# evidence.py writes the title as served, then the publisher after a full
# stop. The same pattern as result.js PATENT_SITE_SUFFIX (the test compares
# the two), so the reference list and the Sources tab name a patent alike:
# the exact suffix only, before a full stop or at the end.
PATENT_SITE_SUFFIX = re.compile(r"\s+-\s+Google Patents(?=\.\s|\.?$)")


# source_pipeline.py saves the database a paper was found in as its
# publisher when the record names no venue, since a source's publisher can't
# be empty: "OpenAlex" when OpenAlex's primary_location has no source, and
# "Semantic Scholar" when Semantic Scholar has no publicationVenue. 13 of the
# 1,092 distinct academic reference lines saved on the maintainer's machine
# (2026-12-15) name one of the two in the venue's place, where a reader
# expects a journal. An academic entry is shown without it; the saved report
# keeps it, and so does the preprint note in source_pipeline.py, which reads
# it. result.js DATABASE_PUBLISHERS leaves them off the Sources tab alike
# (the test compares the two). #1090.
DATABASE_PUBLISHERS = ("OpenAlex", "Semantic Scholar")
_DATABASE_PUBLISHER = re.compile(r"\.\s+(?:" + "|".join(map(re.escape, DATABASE_PUBLISHERS)) + r")$")


def without_database_publisher(head: str) -> str:
    """An academic entry's title and publisher without a database named as the publisher."""
    shown = _DATABASE_PUBLISHER.sub("", head)
    return shown if shown.strip() else head


def without_site_name(title: str) -> str:
    """A title without the patent site's name; the title itself when nothing else is left."""
    shown = PATENT_SITE_SUFFIX.sub("", title)
    return shown if shown.strip() else title


# The gate's mode codes as a report's prose may repeat them. The writer is
# given the code; measured over the 1,820 reports saved on the maintainer's
# machine (2026-11-21), two lines outside the code's own paragraph use one:
# "**Assessment mode: decision_support.**" and "not a decision_support
# verdict". The snake-case codes are not English words and are replaced
# wherever they stand; "orientation" is a word, so only in code marks. Not
# bare in a Chinese report either: there all 15 uses are the model's own
# gloss after a Chinese term ("定位性（orientation）简报", "导向模式
# （orientation mode）"), which the Chinese word would only repeat. The edges
# are Latin letters, digits and "_", as for GO/NO_GO.
_MODE_WORDS: dict[str, dict[str, str]] = {
    "English": {"decision_support": "decision support",
                "decision_context_incomplete": "decision context incomplete",
                "orientation": "orientation"},
    "Simplified Chinese": {"decision_support": "决策支持",
                           "decision_context_incomplete": "决策背景不完整",
                           "orientation": "方向性简报"},
    "Traditional Chinese": {"decision_support": "決策支援",
                            "decision_context_incomplete": "決策情境不完整",
                            "orientation": "方向性簡報"},
    "Spanish": {"decision_support": "apoyo a la decisión",
                "decision_context_incomplete": "contexto de decisión incompleto",
                "orientation": "orientación"},
    "French": {"decision_support": "aide à la décision",
               "decision_context_incomplete": "contexte de décision incomplet",
               "orientation": "orientation"},
    "Japanese": {"decision_support": "意思決定支援",
                 "decision_context_incomplete": "意思決定の文脈が不完全",
                 "orientation": "オリエンテーション評価"},
    "Korean": {"decision_support": "의사결정 지원",
               "decision_context_incomplete": "의사결정 맥락 불완전",
               "orientation": "방향성 보고서"},
    "German": {"decision_support": "Entscheidungsunterstützung",
               "decision_context_incomplete": "Entscheidungskontext unvollständig",
               "orientation": "Orientierung"},
    "Hindi": {"decision_support": "निर्णय सहायता",
              "decision_context_incomplete": "निर्णय-संदर्भ अधूरा",
              "orientation": "अभिमुखीकरण"},
    "Portuguese": {"decision_support": "apoio à decisão",
                   "decision_context_incomplete": "contexto de decisão incompleto",
                   "orientation": "orientação"},
    "Russian": {"decision_support": "поддержка решения",
                "decision_context_incomplete": "контекст решения неполон",
                "orientation": "ориентировочный обзор"},
    "Arabic": {"decision_support": "دعم القرار",
               "decision_context_incomplete": "سياق القرار غير مكتمل",
               "orientation": "موجز توجيهي"},
}
_MODE_CODE = re.compile(
    r"`(decision_support|decision_context_incomplete|orientation)`"
    r"|(?<![A-Za-z0-9_])(decision_support|decision_context_incomplete)(?![A-Za-z0-9_])"
)
# When the writer has already named the mode in Chinese, drop its code
# before translation would repeat the name (#948). Keep other glosses.
_ZH_MODE_GLOSSES = tuple(
    re.compile(rf"({re.escape(label)}(?:模式)?)[ \t]*[（(][ \t]*(?:{code}|`{code}`)[ \t]*[）)]")
    for code, label in _MODE_WORDS["Simplified Chinese"].items()
    if code != "orientation"
)
_MODE_CODE_OR_PHRASE = re.compile(
    r"`(decision[_ ]support|decision[_ ]context[_ ]incomplete|orientation)`"
    r"|(?<![A-Za-z0-9_])(decision[_ ]support|decision[_ ]context[_ ]incomplete)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_NOT_ESTABLISHED_WORDS: dict[str, str] = {
    "Spanish": "no establecido",
    "French": "à établir",
    "Traditional Chinese": "未確立",
    "Japanese": "未確定",
    "Korean": "미확정",
    "German": "nicht festgestellt",
    "Hindi": "स्थापित नहीं",
    "Portuguese": "não estabelecido",
    "Russian": "не установлено",
    "Arabic": "غير محدد",
}
_NOT_ESTABLISHED_PROSE = re.compile(r"`not established`|(?<![A-Za-z])not established(?![A-Za-z])", re.IGNORECASE)
# A Chinese character or full-width mark; a space between one and the word
# that replaces a code was there to set the code off, and goes with it.
_CJK = re.compile(r"[　-〿㐀-鿿＀-￯]")


def _drop_bracketed_repeat(text: str, words: tuple[str, ...]) -> str:
    for word in words:
        escaped = re.escape(word)
        text = re.sub(
            rf"({escaped})(\**)[ \t]*[(（][ \t]*\**{escaped}\**[ \t]*[)）]",
            r"\1\2",
            text,
            flags=re.IGNORECASE,
        )
    return text


def _without_gaps(text: str, words: Iterable[str]) -> str:
    """The spaces that set an English term off from the Chinese around it go with the term."""
    for word in words:
        text = re.sub(rf"(?<=[\u4e00-\u9fff]) (?={word})|(?<={word}) (?=[\u4e00-\u9fff])", "", text)
    return text


def _mode_words(text: str, language: str | None) -> str:
    chinese = language == "Simplified Chinese"
    words = _MODE_WORDS.get(language or "", _MODE_WORDS["English"])
    if language in _NOT_ESTABLISHED_WORDS:
        replaced = _MODE_CODE_OR_PHRASE.sub(
            lambda m: words[(m.group(1) or m.group(2)).lower().replace(" ", "_")], text
        )
        replaced = _drop_bracketed_repeat(replaced, tuple(words.values()))
        return _without_gaps(replaced, words.values()) if language == "Traditional Chinese" else replaced
    if not chinese:
        return _MODE_CODE.sub(lambda m: words[m.group(1) or m.group(2)], text)
    for gloss in _ZH_MODE_GLOSSES:
        text = gloss.sub(r"\1", text)
    out, last = [], 0
    for match in _MODE_CODE.finditer(text):
        start, end = match.start(), match.end()
        if start - 1 >= last and text[start - 1] == " " and start >= 2 and _CJK.match(text[start - 2]):
            start -= 1
        out.append(text[last:start] + words[match.group(1) or match.group(2)])
        last = end
        if text[end:end + 1] == " " and _CJK.match(text[end + 1:end + 2] or "x"):
            last = end + 1
    out.append(text[last:])
    return _drop_bracketed_repeat("".join(out), tuple(words.values()))


# A French writer's own word next to the English term, on either side; it
# already agrees with its subject, so it stays and the English term goes.
_FRENCH_OWN_WORD = r"non établie?s?"
_ENGLISH_TERM = r"`?not established`?"
_FRENCH_OWN_WORD_AFTER = re.compile(
    rf"{_ENGLISH_TERM}(\**)[ \t]*[(（][ \t]*\**({_FRENCH_OWN_WORD})\**[ \t]*[)）]",
    re.IGNORECASE,
)
_FRENCH_OWN_WORD_BEFORE = re.compile(
    rf"({_FRENCH_OWN_WORD})(\**)[ \t]*[(（][ \t]*\**{_ENGLISH_TERM}\**[ \t]*[)）]",
    re.IGNORECASE,
)


def _not_established_words(text: str, language: str | None) -> str:
    word = _NOT_ESTABLISHED_WORDS.get(language or "")
    if word is None:
        return text
    if language == "French":
        text = _FRENCH_OWN_WORD_AFTER.sub(r"\2\1", text)
        text = _FRENCH_OWN_WORD_BEFORE.sub(r"\1\2", text)
    def translate(match: re.Match[str]) -> str:
        if language == "German" and match.group().lstrip("`")[0].isupper():
            return word.capitalize()
        return word

    text = _drop_bracketed_repeat(_NOT_ESTABLISHED_PROSE.sub(translate, text), (word,))
    return _without_gaps(text, (word,)) if language == "Traditional Chinese" else text

_REFERENCES = "\n## References\n"
# evidence._REF_LEGEND, the first line under the heading, in the report's
# language. A copy: evidence.py imports CrewAI, and this module is read for
# every report a page shows. tests/test_report_display.py holds it to the
# original.
_LEGENDS: dict[str, str] = {
    "Simplified Chinese":  "*文献编码说明：**A** = 学术论文 · **P** = 专利 · **M** = 市场/行业来源*",
    "Traditional Chinese": "*文獻編碼說明：**A** = 學術論文 · **P** = 專利 · **M** = 市場/產業來源*",
    "Japanese":            "*引用コード：**A** = 学術論文 · **P** = 特許 · **M** = 市場/業界情報*",
    "Korean":              "*참고문헌 코드：**A** = 학술 논문 · **P** = 특허 · **M** = 시장/업계 자료*",
}
# evidence._REF_LEGEND_EN, the line every language without an entry in
# _REF_LEGEND gets. Also a copy, held to the original by the same test.
_LEGEND_EN = "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*"
# The English line, shown in the language of the heading above it for the
# languages evidence.py has no line for. Not _LEGENDS: that table is held equal
# to evidence._REF_LEGEND and tells a saved report's language, and these lines
# are never written into a saved report.
_DISPLAY_LEGENDS: dict[str, str] = {
    "German":     "*Referenzcodes: **A** = Wissenschaftlicher Artikel · **P** = Patent · **M** = Markt-/Branchenquelle*",
    "French":     "*Codes de référence : **A** = Article scientifique · **P** = Brevet · **M** = Source marché/secteur*",
    "Spanish":    "*Códigos de referencia: **A** = Artículo académico · **P** = Patente · **M** = Fuente de mercado/sector*",
    "Italian":    "*Codici di riferimento: **A** = Articolo accademico · **P** = Brevetto · **M** = Fonte di mercato/settore*",
    "Portuguese": "*Códigos de referência: **A** = Artigo acadêmico · **P** = Patente · **M** = Fonte de mercado/setor*",
    "Russian":    "*Коды ссылок: **A** = Научная статья · **P** = Патент · **M** = Рыночный или отраслевой источник*",
    "Arabic":     "*رموز المراجع: **A** = ورقة أكاديمية · **P** = براءة اختراع · **M** = مصدر سوقي أو صناعي*",
    "Hindi":      "*संदर्भ कोड: **A** = शैक्षणिक शोधपत्र · **P** = पेटेंट · **M** = बाज़ार/उद्योग स्रोत*",
}
# evidence._PATENT_DISCLAIMERS["English"]["text"]. A copy for the same reason
# as _LEGEND_EN; tests/test_report_display.py holds it to the original.
_PATENT_DISCLAIMER_EN = "Patent analysis is preliminary research, not legal advice or a freedom-to-operate opinion."
# The English disclaimer line, shown in the language of the heading above it
# for the languages evidence._PATENT_DISCLAIMERS has no entry for.
_DISPLAY_PATENT_DISCLAIMERS: dict[str, str] = {
    "Hindi": "पेटेंट विश्लेषण केवल प्रारंभिक शोध है; यह न तो कानूनी सलाह है और न ही स्वतंत्र संचालन (Freedom-to-Operate) संबंधी राय।",
}
_NOTES = "\n## Reviewer Notes\n"
_NOTES_ZH = "\n## 自动校对记录\n"       # result.js NOTES_HEADING finds the fold by either

# evidence._REQUIRED_REPORT_HEADINGS, in the order the writer is given them.
# A copy, for the reason _LEGENDS is one; tests/test_report_headings.py holds
# it to the original.
REPORT_HEADINGS: tuple[str, ...] = (
    "# Academic Commercialization Assessment:",
    "## Executive Summary",
    "## 1. Technology Overview & Maturity",
    "## 2. Patent Landscape & White Spaces",
    "## 3. Target Industries & Use Cases",
    "## 4. Competitive Landscape",
    "## 5. Commercialization Opportunities & Recommendations",
    "## Evidence Limitations",
    "## References",
)
# The nine in each language a report can be asked for: the twelve the topic's
# language is detected among (language.LANGUAGE_REGISTRY), with every one the
# page's menu offers. The title is the product's name in that language.
#
# Simplified Chinese is the wording the model itself chose most often in the
# 57 Chinese reports saved on the maintainer's machine (2026-11-19): 执行摘要,
# 竞争格局 and 证据局限性 in all 57, 技术概述与成熟度 in 53, 目标行业与应用场景
# in 55, 商业化机遇与建议 in 39 (the other 18 wrote 机会), 专利布局与空白领域
# in 25 (24 wrote 格局). consistency.py, decision_verdict.py and the page's
# brief read these words, so a different choice here must be made there too.
# Japanese and Korean follow the three saved reports in those languages. The
# others were written for this table and no native reader has reviewed them;
# before it, each run's own model translation was reviewed by nobody either.
HEADING_TRANSLATIONS: dict[str, tuple[str, ...]] = {
    "Simplified Chinese": (
        "# 学术成果商业化评估：", "## 执行摘要", "## 1. 技术概述与成熟度",
        "## 2. 专利布局与空白领域", "## 3. 目标行业与应用场景", "## 4. 竞争格局",
        "## 5. 商业化机遇与建议", "## 证据局限性", "## 参考文献",
    ),
    "Traditional Chinese": (
        "# 學術成果商業化評估：", "## 執行摘要", "## 1. 技術概述與成熟度",
        "## 2. 專利布局與空白領域", "## 3. 目標產業與應用場景", "## 4. 競爭格局",
        "## 5. 商業化機會與建議", "## 證據侷限性", "## 參考文獻",
    ),
    "Japanese": (
        "# 学術成果の商業化評価：", "## エグゼクティブサマリー", "## 1. 技術概要と成熟度",
        "## 2. 特許状況と空白領域", "## 3. 対象産業とユースケース", "## 4. 競合状況",
        "## 5. 商業化の機会と推奨事項", "## エビデンスの限界", "## 参考文献",
    ),
    "Korean": (
        "# 학술 성과 상업화 평가:", "## 요약", "## 1. 기술 개요 및 성숙도",
        "## 2. 특허 환경 및 공백 영역", "## 3. 대상 산업 및 사용 사례", "## 4. 경쟁 환경",
        "## 5. 상업화 기회 및 권장 사항", "## 증거의 한계", "## 참고문헌",
    ),
    "German": (
        "# Bewertung der Kommerzialisierung akademischer Forschung:", "## Zusammenfassung",
        "## 1. Technologieüberblick und Reifegrad", "## 2. Patentlandschaft und Freiräume",
        "## 3. Zielbranchen und Anwendungsfälle", "## 4. Wettbewerbsumfeld",
        "## 5. Kommerzialisierungschancen und Empfehlungen", "## Grenzen der Evidenz",
        "## Quellenverzeichnis",
    ),
    "French": (
        "# Évaluation de la commercialisation de la recherche académique :", "## Résumé exécutif",
        "## 1. Aperçu de la technologie et maturité", "## 2. Paysage des brevets et espaces libres",
        "## 3. Secteurs cibles et cas d'usage", "## 4. Paysage concurrentiel",
        "## 5. Opportunités de commercialisation et recommandations",
        "## Limites des éléments probants", "## Références",
    ),
    "Spanish": (
        "# Evaluación de la comercialización de la investigación académica:", "## Resumen ejecutivo",
        "## 1. Panorama tecnológico y madurez", "## 2. Panorama de patentes y espacios en blanco",
        "## 3. Sectores objetivo y casos de uso", "## 4. Panorama competitivo",
        "## 5. Oportunidades de comercialización y recomendaciones",
        "## Limitaciones de la evidencia", "## Referencias",
    ),
    "Italian": (
        "# Valutazione della commercializzazione della ricerca accademica:", "## Sintesi esecutiva",
        "## 1. Panoramica tecnologica e maturità", "## 2. Panorama brevettuale e spazi liberi",
        "## 3. Settori target e casi d'uso", "## 4. Panorama competitivo",
        "## 5. Opportunità di commercializzazione e raccomandazioni",
        "## Limiti delle evidenze", "## Riferimenti",
    ),
    "Portuguese": (
        "# Avaliação da comercialização da pesquisa acadêmica:", "## Resumo executivo",
        "## 1. Visão geral da tecnologia e maturidade", "## 2. Panorama de patentes e espaços em branco",
        "## 3. Setores-alvo e casos de uso", "## 4. Panorama competitivo",
        "## 5. Oportunidades de comercialização e recomendações",
        "## Limitações das evidências", "## Referências",
    ),
    "Russian": (
        "# Оценка коммерциализации научных разработок:", "## Краткое резюме",
        "## 1. Обзор технологии и уровень зрелости", "## 2. Патентный ландшафт и свободные ниши",
        "## 3. Целевые отрасли и сценарии применения", "## 4. Конкурентная среда",
        "## 5. Возможности коммерциализации и рекомендации",
        "## Ограничения доказательной базы", "## Список источников",
    ),
    "Arabic": (
        "# تقييم التسويق التجاري للبحث الأكاديمي:", "## الملخص التنفيذي",
        "## 1. نظرة عامة على التقنية ومستوى النضج", "## 2. مشهد براءات الاختراع والمساحات غير المغطاة",
        "## 3. القطاعات المستهدفة وحالات الاستخدام", "## 4. المشهد التنافسي",
        "## 5. فرص التسويق التجاري والتوصيات", "## حدود الأدلة", "## المراجع",
    ),
    "Hindi": (
        "# शैक्षणिक शोध के व्यावसायीकरण का आकलन:", "## कार्यकारी सारांश",
        "## 1. प्रौद्योगिकी का अवलोकन और परिपक्वता", "## 2. पेटेंट परिदृश्य और रिक्त क्षेत्र",
        "## 3. लक्षित उद्योग और उपयोग के मामले", "## 4. प्रतिस्पर्धी परिदृश्य",
        "## 5. व्यावसायीकरण के अवसर और सिफ़ारिशें", "## साक्ष्य की सीमाएँ", "## संदर्भ",
    ),
}


def fixed_headings(language: str | None) -> tuple[str, ...] | None:
    """The nine required headings in `language`, or None where no table has it."""
    return HEADING_TRANSLATIONS.get(language or "")


# The writer's contract quotes these terms in English (config/tasks.yaml),
# and a model writing another language translates each one and keeps the
# English beside it: "未确立（not established）". Only these go, and only after
# a word in the report's own script; other glosses ("（FTO）", "（BIPV）") are
# abbreviations a reader may need, and stay.
_CONTRACT_GLOSS = re.compile(r"[ \t]*[(（](?:not established|gated action plan|analyst proposal)[)）]")


def _after_own_word(text: str, at: int) -> bool:
    """Whether the gloss at `at` follows a letter outside ASCII, of any script.

    This stands in for "a word in the report's language". It fits CJK
    reports; in a Latin-script report it only catches words ending in an
    accented letter ("établi" yes, "plan" no), so most glosses there stay.
    """
    before = text[:at].rstrip(" \t")
    return bool(before) and not before[-1].isascii() and unicodedata.category(before[-1])[0] in "LM"


def _without_contract_glosses(text: str, language: str | None) -> str:
    if (language or "English") == "English":
        return text
    return _CONTRACT_GLOSS.sub(lambda m: "" if _after_own_word(text, m.start()) else m.group(0), text)


# Keep the surrounding spaces in the match so an English word beyond them
# ("is not established", "not established yet") still blocks translation.
_NOT_ESTABLISHED = re.compile(
    r"(?<![A-Za-z0-9_ \t])(?P<left>[ \t]*)"
    r"(?<!\*)(?P<stars>\*{0,2})not established(?P=stars)(?!\*)"
    r"(?P<right>[ \t]*)(?![A-Za-z0-9_ \t])"
)
_ZH_MISSING_GLOSS = re.compile(r"[(（][ \t]*(?:未建立|未确立)[ \t]*[)）]")


def _localize_not_established(text: str, language: str | None) -> str:
    """Translate the writer's missing-evidence term in Chinese prose (#948)."""
    if language != "Simplified Chinese":
        return text

    def translate(match: re.Match[str]) -> str:
        before = text[match.start() - 1:match.start()]
        after = text[match.end():match.end() + 1]
        # Keep an English gloss or a term with its own translation. A note
        # like "（见附录）" supplies no translation and stays after the term.
        if before in ("(", "（") and after in (")", "）"):
            return match.group()
        if _ZH_MISSING_GLOSS.match(text, match.end()):
            return match.group()
        # A standalone value can start a line. Inside prose, require Chinese
        # context so an English quotation like "Owner: not established." stays intact.
        left_cjk = _CJK.fullmatch(before)
        right_cjk = _CJK.fullmatch(after)
        if before not in ("", "\n", "\r") and not (left_cjk or right_cjk):
            # Look past label formatting, e.g. "**负责人:** " or "证据缺口, ".
            label = text[:match.start()].rstrip(" \t*,:;")
            if not _CJK.fullmatch(label[-1:]):
                return match.group()
        # Drop spacing next to Chinese, but keep the gap before a citation.
        left = "" if left_cjk else match["left"]
        right = "" if right_cjk else match["right"]
        stars = match["stars"]
        return f"{left}{stars}未确立{stars}{right}"

    return _NOT_ESTABLISHED.sub(translate, text)


def _verdict_words(text: str, language: str | None) -> str:
    copy = _CARD_COPY.get(language or "", _CARD_COPY["English"])
    return _VERDICT_CODE.sub(lambda m: copy[_VERDICT_KEYS[m.group(1) or m.group(2)]], text)


def text_for_display(text: str, language: str | None = None) -> str:
    """Report prose with the verdict vocabulary written the page's way, the
    gate's mode codes as words of the report's `language` (English
    otherwise), and the contract's English terms not glossed again after
    their translation. Supported languages also translate standalone
    "not established"."""
    text = _verdict_words(_GO_NO_GO.sub(GO_NO_GO, text), language)
    text = _without_contract_glosses(_mode_words(text, language), language)
    text = _localize_not_established(text, language)
    return _not_established_words(text, language)


def _delivered_block(report: str) -> re.Match[str] | None:
    """The owned paragraph, only where delivery puts it (first, or after an opening H1)."""
    match = _OWNED_BLOCK.search(report)
    if match is None:
        return None
    prefix = report[:match.start()]
    title = _OPENING_TITLE.match(prefix)
    if prefix.strip() and (title is None or prefix[title.end():].strip()):
        return None
    return match


def _strip_report_preamble(report: str, headings: Sequence[str]) -> str:
    """Drop writer notes when the report's title and summary mark a clear start.

    The notes may quote the title and then run straight into the real one.
    An earlier Markdown heading could belong to the report, so preserve it.
    The worker applies this before it saves a report; without_writer_notes
    applies it to a report saved before the worker did.
    """
    headings = headings or REPORT_HEADINGS
    if len(headings) < 2 or not all(headings[:2]):
        return report
    title_heading, summary_heading = headings[:2]

    summary_start = 0
    for line in report.splitlines(keepends=True):
        if line.startswith(summary_heading):
            break
        summary_start += len(line)
    else:
        return report

    title_start = report.rfind(title_heading, 0, summary_start)
    if title_start <= 0:
        return report
    preamble = report[:title_start]
    if not preamble.strip() or any(line.startswith("#") for line in preamble.splitlines()):
        return report
    return report[title_start:]


def without_writer_notes(report: str, language: str | None = None) -> str:
    """A saved report less the notes its writer left above the title.

    The worker has cut them before saving since #1151. A report saved earlier
    has them under the scope paragraph, which delivery puts first where no
    title opens the report: the paragraph stays, and the rule reads what
    follows it. `language` is the run's recorded output language.
    """
    block = _delivered_block(report)
    if block is not None and report[:block.start()].strip():
        return report  # A heading opens the report, above the paragraph.
    body = (report if block is None else report[block.end():]).lstrip("\r\n")
    trimmed = _strip_report_preamble(body, fixed_headings(language) or REPORT_HEADINGS)
    return report[:len(report) - len(body)] + trimmed


def _block_language(block: str) -> str | None:
    for language, copy in _COPY.items():
        if f"**{copy['label']}:**" in block:
            return language
    return None


def _scope_paragraph(block: str, language: str, saved_language: str) -> str | None:
    scope = _SCOPE.get(language)
    codes = _CODE.findall(block)
    if scope is None or len(codes) != 2 or codes[0] not in _MODES or codes[1] not in _PROVENANCE:
        return None
    mode, provenance = codes
    # The Korean display can read its permission from an English saved gate.
    allowed = _COPY[saved_language]["allowed"] in block
    if allowed and mode != "decision_support":
        return None  # a permission the mode does not carry: keep the saved words
    # A support label without the permission is described by the permission.
    sentences = [scope[mode] if mode != "decision_support" or allowed else scope["not_allowed"]]
    sentences.append(scope[provenance])
    if provenance != "not_established":
        sentences.append(scope.get("caveat", _COPY[saved_language]["caveat"]))
    # Chinese and Japanese take a full-width colon after the label and set no
    # space between sentences.
    if language in ("Simplified Chinese", "Traditional Chinese", "Japanese"):
        return f"**{scope['label']}：**" + "".join(sentences)
    if language == "French":
        return f"**{scope['label']} :** " + " ".join(sentences)
    return f"**{scope['label']}:** " + " ".join(sentences)


def _legend_language(report: str) -> str | None:
    """The language named by the line under the reference heading, if it is a legend."""
    _, heading, references = report.partition(_REFERENCES)
    if not heading:
        return None
    first = references.lstrip("\n").split("\n", 1)[0].strip()
    for language, legend in _LEGENDS.items():
        if first == legend:
            return language
    return None


def _report_language(report: str) -> str:
    block = _delivered_block(report)
    if block is not None:
        # Delivered by the application: its paragraph decides, as before.
        return _block_language(block.group()) or "English"
    return _legend_language(report) or "English"




def _heading_language(report: str, language: str | None = None) -> str:
    """The language whose headings the report should be shown under.

    What the report itself says comes first, and its paragraph still decides
    where there is one (_report_language). But the paragraph has copy in six
    languages and the legend in four: a delivered Korean report has an
    English paragraph over a Korean legend, and a Portuguese one names its
    language nowhere. So an English paragraph leaves room only for a language
    it has no copy in, named by the legend or, failing that, by `language`,
    the run's recorded output language. A sample and a file have no record.
    """
    block = _delivered_block(report)
    legend = _legend_language(report)
    if block is None:
        if legend is not None:
            return legend
        return str(language) if language in HEADING_TRANSLATIONS else "English"
    own = _block_language(block.group()) or "English"
    if own != "English":
        return own
    for named in (legend, language):
        if named in HEADING_TRANSLATIONS and named not in _COPY:
            return str(named)
    return "English"


def _title(line: str, language: str) -> str:
    """The opening title under the table's name for the product; any other line as it is."""
    fixed = HEADING_TRANSLATIONS.get(language)
    english = REPORT_HEADINGS[0]
    if fixed is None or not line.startswith(english):
        return line
    topic = line[len(english):].lstrip(" \t")
    # A Latin colon is followed by a space, a full-width one is not.
    gap = " " if topic.strip() and fixed[0].endswith(":") else ""
    return fixed[0] + gap + topic


def _sections(body: str, language: str) -> str:
    """The seven section headings between the title and the reference list.

    Only a line that is exactly one of them changes. A report whose headings
    were translated has none, and a heading the writer made up is not ours.
    """
    fixed = HEADING_TRANSLATIONS.get(language)
    if fixed is None:
        return body
    known = dict(zip(REPORT_HEADINGS[1:-1], fixed[1:-1], strict=True))
    lines = body.split("\n")
    for index, line in enumerate(lines):
        bare = line.rstrip()
        if bare in known:
            lines[index] = known[bare] + line[len(bare):]
    return "\n".join(lines)


def _patent_disclaimer(body: str, language: str) -> str:
    """Replace only a line that is exactly the English patent disclaimer."""
    localized = _DISPLAY_PATENT_DISCLAIMERS.get(language)
    if localized is None:
        return body
    lines = body.split("\n")
    for index, line in enumerate(lines):
        bare = line.rstrip()
        if bare == _PATENT_DISCLAIMER_EN:
            lines[index] = localized + line[len(bare):]
    return "\n".join(lines)


def _notes_heading(report: str, language: str) -> str:
    """The last such heading is the pipeline's (evidence.py reads it with rpartition)."""
    if language != "Simplified Chinese":
        return report
    body, marker, notes = report.rpartition(_NOTES)
    return body + _NOTES_ZH + notes if marker else report


# source_pipeline.py writes this publisher for a patent whose page lists no
# company, followed by the inventors' names when it has any. Shown in Chinese
# as "个人发明人" / "個人發明人", with a full-width colon only when names
# follow; the saved record stays in English.
_INDIVIDUAL_INVENTOR = re.compile(r"(?<![A-Za-z])Individual inventor(?![A-Za-z])(?::[ \t]*)?")


def _individual_inventor_zh(head: str, language: str = "Simplified Chinese") -> str:
    label = "個人發明人" if language == "Traditional Chinese" else "个人发明人"

    def shown(match: re.Match[str]) -> str:
        rest = match.string[match.end():]
        if ":" in match.group(0) and rest.strip() and not rest.lstrip().startswith("."):
            return f"{label}："
        return label

    return _INDIVIDUAL_INVENTOR.sub(shown, head)


def _published_for_display(source_id: str, published: str, note: str) -> str:
    """A patent's date as shown, or only its year when the day is unknown.

    source_pipeline.py gives a patent the year from its number as 1 January
    until the patent's own page supplies the day, and names that same year in
    the note ("publication year: ..."). A patent line dated 1 January whose
    note names the same year shows only the year, unless the note ends with
    the applicant sentence. That sentence is added only after the page was
    read, so a 1 January beside it can be a real date.

    A page can also state a real 1 January and name no applicant; the note
    then has the year without the applicant sentence, and the line shows only
    the year too. That is less exact than the saved date, but not wrong. The
    saved date and everything that counts years or sorts by date is unchanged.
    """
    if not source_id.startswith("P"):
        return published
    day = _JANUARY_FIRST.match(published)
    if day is None or note.endswith(_APPLICANT_NOTE.strip().rstrip(".")):
        return published
    if not any(match.group("year") == day.group("year") for match in _PUBLICATION_YEAR.finditer(note)):
        return published
    return day.group("year")


_UNREAD_PATENTS_NOTE: dict[str, str] = {
    "English": (
        "{n} of {total} patent pages could not be read this time. "
        "Applicants and dates may be missing for: {ids}."
    ),
    "Simplified Chinese": (
        "这次有 {n} 个专利页面没有读到（共 {total} 个），以下专利可能缺少申请人和日期：{ids}。"
    ),
    "Traditional Chinese": (
        "這次有 {n} 個專利頁面沒有讀到（共 {total} 個），以下專利可能缺少申請人和日期：{ids}。"
    ),
    "Spanish": (
        "Esta vez no se pudieron leer {n} de {total} páginas de patentes. "
        "Pueden faltar solicitantes y fechas en: {ids}."
    ),
    "Portuguese": (
        "Desta vez não foi possível ler {n} de {total} páginas de patentes. "
        "Podem faltar requerentes e datas em: {ids}."
    ),
    "French": (
        "Cette fois, {n} pages de brevets sur {total} n'ont pas pu être lues. "
        "Des déposants et des dates peuvent manquer pour : {ids}."
    ),
    "German": (
        "Diesmal konnten {n} von {total} Patentseiten nicht gelesen werden. "
        "Anmelder und Daten können fehlen bei: {ids}."
    ),
    "Italian": (
        "Questa volta non è stato possibile leggere {n} pagine di brevetti su {total}. "
        "Potrebbero mancare richiedenti e date per: {ids}."
    ),
    "Japanese": (
        "今回は特許ページ {total} 件のうち {n} 件を読み取れませんでした。"
        "次の特許では出願人と日付が欠けている可能性があります：{ids}。"
    ),
    "Korean": (
        "이번에는 특허 페이지 {total}개 중 {n}개를 읽지 못했습니다. "
        "다음 특허에는 출원인과 날짜가 빠져 있을 수 있습니다: {ids}."
    ),
    "Russian": (
        "В этот раз не удалось прочитать страницы патентов: {n} из {total}. "
        "Заявители и даты могут отсутствовать для: {ids}."
    ),
    "Arabic": (
        "تعذّرت هذه المرة قراءة {n} من أصل {total} من صفحات براءات الاختراع. "
        "قد تكون أسماء مقدّمي الطلبات والتواريخ ناقصة في: {ids}."
    ),
    "Hindi": (
        "इस बार {total} में से {n} पेटेंट पृष्ठ पढ़े नहीं जा सके। "
        "इन पेटेंटों में आवेदक और तिथियाँ छूटी हो सकती हैं: {ids}।"
    ),
}


def unread_patent_pages_note(
    ids: Sequence[str], total: int, language: str = "English",
) -> str:
    """The sentence naming patent pages that could not be read, or '' when none failed."""
    cleaned = list(dict.fromkeys(
        item.strip() for item in ids if isinstance(item, str) and item.strip()
    ))
    if not cleaned or total <= 0:
        return ""
    template = _UNREAD_PATENTS_NOTE.get(language, _UNREAD_PATENTS_NOTE["English"])
    return template.format(n=len(cleaned), total=total, ids=", ".join(cleaned))


def _insert_references_note(refs: str, heading: str, note: str) -> str:
    if not refs.startswith(heading):
        return refs
    tail = refs[len(heading):]
    # Keep the legend line directly under the heading when one is present.
    legend = re.match(r"\n*\*[^*\n].*\*(?=\n|$)", tail)
    if legend is not None:
        return heading + tail[:legend.end()] + f"\n\n{note}" + tail[legend.end():]
    stripped = tail.lstrip("\n")
    if not stripped:
        return heading + f"\n{note}\n"
    return heading + f"\n{note}\n\n" + stripped


def _references(
    report: str,
    language: str,
    heading_language: str = "English",
    unread_patent_pages: tuple[Sequence[str], int] | None = None,
) -> str:
    marker = _REFERENCES
    at = report.find(marker)
    if at == -1:
        return report
    body, refs = report[:at], report[at:]
    # The entries are written in the language of the heading above them. A
    # Chinese heading over a report that is not Chinese changes nothing here.
    if language in _CHINESE:
        list_language = language
    else:
        list_language = "English" if heading_language in _CHINESE else heading_language
    lines = []
    for line in refs.split("\n"):
        entry = _ENTRY.match(line)
        if entry is None:
            lines.append(line)
            continue
        # A cut title's "..." is an ellipsis, not doubled stops: turn it into
        # the one character before runs of dots are collapsed, so "..." plus
        # the separator full stop reads "…." A title ending in one full stop
        # still collapses its doubled stop (the title's and the separator's)
        # to one.
        head = without_site_name(
            re.sub(r"\.{2,}", ".", entry["head"].replace("...", "…")).rstrip(". ")
        )
        if entry["id"].startswith("A"):
            head = without_database_publisher(head)
        if language in _CHINESE:
            head = _individual_inventor_zh(head, language)
        why = entry["why"].rstrip(". ")
        published = _published_for_display(entry["id"], entry["published"], why)
        url = entry["url"]
        if url.startswith(_UPLOAD_PLACEHOLDER_URL_PREFIX):
            why = _UPLOAD_PLACEHOLDER_NOTE_TAIL.sub("", why).rstrip(". ")
            url = _UPLOAD_PLACEHOLDER_TEXT.get(language, _UPLOAD_PLACEHOLDER_TEXT["English"])
        # An unknown code (a type evidence.py did not have when this was
        # written) is shown as saved rather than guessed at.
        rationale = why + "."
        guess_note = _URL_SHAPE_NOTES.get(entry["type"])
        if guess_note and (rationale == guess_note or rationale.startswith(guess_note + " ")):
            kind = _URL_SHAPE_SOURCE_TYPES.get(list_language, _URL_SHAPE_SOURCE_TYPES["English"])[entry["type"]]
        else:
            kind = SOURCE_TYPES.get(list_language, SOURCE_TYPES["English"]).get(entry["type"], entry["type"])
        words = _ENTRY_LABELS.get(list_language)
        if words is None:
            lines.append(
                f"[{entry['id']}] {head}. Published: {published.rstrip('.')}. Accessed: {entry['accessed']}. "
                f"Type: {kind}. Credibility: {entry['credibility']}. Rationale: {why}. {url}"
            )
            continue
        if list_language in _CHINESE:
            rationale = note_in_chinese(rationale, list_language) or rationale
        values = {
            "published": words["undated"] if published == "n.d." else published,
            "accessed": entry["accessed"],
            "type": kind,
            "credibility": words["tiers"][_TIERS.index(entry["credibility"])],
            "rationale": rationale,
        }
        # A full-width colon brings its own space; an ordinary one needs one.
        details = " · ".join(
            f"{words[name]}{'' if words[name].endswith('：') else ' '}{value}" for name, value in values.items()
        )
        lines.append(f"[{entry['id']}] {head}. {details} {url}")
    refs = "\n".join(lines)
    if language == "Simplified Chinese":
        heading = "\n## 参考文献\n"
        refs = refs.replace(marker, heading, 1)
    elif heading_language in HEADING_TRANSLATIONS and heading_language != "Simplified Chinese":
        heading = f"\n{HEADING_TRANSLATIONS[heading_language][-1]}\n"
        refs = refs.replace(marker, heading, 1)
        # Only the first line under the heading, and only when it is exactly the English one.
        english = heading + "\n" + _LEGEND_EN
        if heading_language in _DISPLAY_LEGENDS and refs.startswith(english):
            refs = heading + "\n" + _DISPLAY_LEGENDS[heading_language] + refs[len(english):]
    else:
        heading = marker
    if unread_patent_pages is not None:
        note = unread_patent_pages_note(*unread_patent_pages, heading_language)
        if note:
            refs = _insert_references_note(refs, heading, note)
    return body + refs


def _after_the_scope(
    rest: str,
    language: str,
    heading_language: str,
    unread_patent_pages: tuple[Sequence[str], int] | None = None,
    corrected_fields: Sequence[str] = (),
) -> str:
    """Everything after the scope paragraph (or the title), as shown.

    The verdict vocabulary and the mode codes are respelt in the report's
    prose and in the proofreading record, which quotes that prose. The
    reference list between them is not: a source's title is the source's,
    apart from the patent site's name on it. Its heading is shown in the
    report's heading language (a Chinese report still follows its own rule),
    its labels and source types are words in that language, and otherwise the
    list is shown as evidence.py wrote it.
    """
    at = rest.find(_REFERENCES)
    body, tail = (rest, "") if at == -1 else (rest[:at], rest[at:])
    notes_at = tail.rfind(_NOTES)
    refs, notes = (tail, "") if notes_at == -1 else (tail[:notes_at], tail[notes_at:])
    sentence = paper_corrected_sentence(corrected_fields, heading_language) if at != -1 else ""
    if sentence:
        if notes:
            refs = refs.rstrip("\r\n") + f"\n\n{sentence}\n"
        else:
            ending = "\r\n" if refs.endswith("\r\n") else ("\n" if refs.endswith("\n") else "")
            refs = refs.rstrip("\r\n") + f"\n\n{sentence}{ending}"
    shown = (
        text_for_display(_patent_disclaimer(_sections(body, heading_language), heading_language), heading_language)
        + refs
        + text_for_display(notes, heading_language)
    )
    return _notes_heading(
        _references(shown, language, heading_language, unread_patent_pages),
        language,
    )


def display_parts(
    report: str,
    language: str | None = None,
    *,
    unread_patent_pages: tuple[Sequence[str], int] | None = None,
    corrected_fields: Sequence[str] = (),
) -> tuple[str, str]:
    """The displayed report in two parts: through its scope paragraph, and the rest.

    The PDF puts the decision-conclusion card between them, where the page
    has it: under the sentence saying a conclusion is permitted, above the
    report. Joined, the two are report_for_display(report), byte for byte. A
    report with no delivered scope paragraph is cut after its opening title,
    or has an empty first part.

    Each part is rewritten by itself, so the cut is where it is in the
    displayed text whatever a rewrite does to the length of a line before it.

    `language` is the run's recorded output language (see _heading_language).
    `corrected_fields` lists paper field names the uploader corrected; when
    non-empty, the disclosure sentence is placed below the references.
    """
    own = _report_language(report)
    heading_language = _heading_language(report, language)
    block = _delivered_block(report)
    if block is None:
        title = _OPENING_TITLE.match(report)
        cut = title.end() if title is not None else 0
        head, paragraph, rest = report[:cut], "", report[cut:]
    else:
        scope_language = heading_language if heading_language in _SCOPE else own
        paragraph = _scope_paragraph(block.group(), scope_language, own)
        if paragraph is None:
            # The saved words, as report_applicability.applicability_for_display
            # gives them: the marker line dropped, each line without its "> ".
            # Its codes stay codes ("Mode `orientation`", "`not_established`"):
            # only the verdict vocabulary is respelt, as before the mode words.
            lines = block.group().splitlines()[1:]
            paragraph = _GO_NO_GO.sub(
                GO_NO_GO, "\n".join(re.sub(r"^>[ \t]?", "", line) for line in lines if line.strip())
            )
        head, rest = report[:block.start()], report[block.end():]
    opening = _OPENING_TITLE.match(head)
    if opening is not None:
        line = opening.group()
        bare = line.rstrip("\r\n")
        head = head[:opening.start()] + text_for_display(_title(bare, heading_language), heading_language) + line[len(bare):] \
            + head[opening.end():]
    return head + paragraph, _after_the_scope(
        rest, own, heading_language, unread_patent_pages, corrected_fields,
    )


def report_for_display(
    report: str,
    language: str | None = None,
    *,
    unread_patent_pages: tuple[Sequence[str], int] | None = None,
    corrected_fields: Sequence[str] = (),
) -> str:
    """The report as the page and the PDF show it. The saved bytes stay as they are."""
    head, rest = display_parts(
        report, language, unread_patent_pages=unread_patent_pages, corrected_fields=corrected_fields,
    )
    return head + rest


def _plain_heading(heading: str) -> str:
    """A heading as decision_verdict names a section: without its "#" marks."""
    return heading.lstrip("#").strip()


def conclusion_for_display(conclusion: dict[str, Any], report: str,
                           language: str | None = None) -> dict[str, Any]:
    """decision_verdict.find_verdict's answer, in the words the displayed report uses.

    The verdict is read from the saved report, and the page then looks for
    the quoted sentence, or failing that its section's heading, in the report
    it drew. Both are the displayed text, so a section named "Executive
    Summary" would not be found under "执行摘要", nor a sentence saying
    "GO/NO_GO" where the page shows "GO / NO-GO". The same rewrites are made
    here; nothing about the verdict changes.
    """
    heading_language = _heading_language(report, language)
    fixed = HEADING_TRANSLATIONS.get(heading_language)
    names = {} if fixed is None else {
        _plain_heading(english): _plain_heading(shown)
        for english, shown in zip(REPORT_HEADINGS[1:-1], fixed[1:-1], strict=True)
    }

    def said(item: dict[str, Any]) -> dict[str, Any]:
        out = dict(item)
        for key in ("statement", "needle"):
            if isinstance(out.get(key), str):
                out[key] = text_for_display(out[key], heading_language)
        if (heading_language in ("Korean", "German") and isinstance(out.get("needle"), str)
                and isinstance(out.get("statement"), str)):
            # The saved search span can end inside a phrase that display translates.
            # A shortened statement's "…" is not in the report; one the report wrote ends the saved span too.
            statement = out["statement"]
            if not item["statement"].endswith(item["needle"]):
                statement = statement.removesuffix("…")
            out["needle"] = _needle(statement)
        for key in ("follows", "items"):
            if isinstance(out.get(key), list):
                out[key] = [text_for_display(s, heading_language) if isinstance(s, str) else s for s in out[key]]
        section = out.get("section")
        if isinstance(section, str):
            title = _plain_heading(_title(f"# {section}", heading_language))
            out["section"] = names.get(section, text_for_display(title, heading_language))
        return out

    shown = said(conclusion)
    if isinstance(conclusion.get("statements"), list):
        shown["statements"] = [said(s) if isinstance(s, dict) else s for s in conclusion["statements"]]
    return shown
