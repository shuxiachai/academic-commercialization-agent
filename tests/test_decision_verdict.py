"""The conclusion a decision-support report states reaches its reader.

On 2026-11-18 a run asked "should the technology transfer office license
this?", its scope line promised a GO/NO-GO, and the report answered in the
last paragraph of its executive summary: "the actor-specific conclusion is
DEFER because ...". The brief, the comparison and the PDF never showed it.

Three things are held here:

- the rule that finds the statement (decision_verdict.find_verdict): what it
  takes for a conclusion, and the far longer list of what it must not;
- the seam: every field the rule returns reaches GET /api/runs/{id}/decision,
  only for a run that was asked and finished, and the PDF carries the card;
- the words: the PDF's copy and the page's say the same thing.

The rule's negatives are the lines that 1,797 saved reports actually contain
(none of them a conclusion), so a rule that starts reading them fails here
before it reaches a reader.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from academic_agent import decision_verdict
from academic_agent.decision_verdict import card_text, find_verdict
from academic_agent.report_applicability import add_applicability_block
from academic_agent.report_display import conclusion_for_display, display_parts, report_for_display
from academic_agent.run_spec import DecisionContext, RunSpec
from api import main, runs, samples
from ui import pdf_export

_ROOT = Path(__file__).resolve().parents[1]
_STRINGS = (_ROOT / "web" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")

# The sentence of the production run, as its report wrote it.
_DEFER = ("In sum, the actor-specific conclusion is DEFER because module-scale validation, "
          "reliability evidence, and patent/legal clarity remain insufficient [A2][P1].")

# Production run 20261130T232558Z-8246… (2026-11-30, deepseek-v4.1-flash, the
# first decision-support report from that model) was asked "企业研发负责人 /
# 是否启动试点" and stated DEFER twice, in these words. The card said the
# report states no conclusion. The first line's label carries an aside before
# its colon, "（决策支持模式）"; in both, the "是否" of the quoted decision was
# read as the writer's own "whether", which unsays what follows it.
_PILOT_KEY = ('关键结论（决策支持模式）：对"是否启动试点"这一决策，本报告给出 **DEFER（暂缓）** 结论——'
              "原因并非机会不存在，而是当前已验证证据中缺少冷链专用 PCM 保温箱在冷藏/冷冻温区的实测数据、"
              "成本与周期信息，以及可支撑试点的产品级验证结果。")
_PILOT_LINE = '**决策适用性结论：** 对"是否启动试点"，本报告给出 **DEFER（暂缓）**。'
_PILOT_CONDITIONS = ("支撑该结论的证据条件是：（1）注册库中没有任何冷链保温箱整机的冷藏/冷冻温区实测数据 [A1, A2, A3, A4, A5]；"
                     "（2）最接近的整机级指标来自单一研究机构的一手披露，未经独立核实，且其 AD Ports 关系非已披露采购合同 [M3]；"
                     "（3）复合 PCM 的循环与泄漏数据稀疏且方法不一致 [A1]；（4）成本、时间与法规符合性在已验证证据中均为未确立。")
_PILOT_THRESHOLD = ('分析师建议将启动试点的证据门槛设为"取得冷链温区整机实测数据 + 统一协议的循环/泄漏数据 + 经负责人确认的试点判据"'
                    "（该门槛为分析师提案，需负责人确认后方可作为门槛）；在该门槛满足前，GO 不成立，NO_GO 亦不成立"
                    "（因机会信号存在且未被否定 [M3, M4]）。")


def _report(*paragraphs: str, section: str = "Executive Summary") -> str:
    return f"# Report\n\n## {section}\n\n" + "\n\n".join(paragraphs) + "\n"


def _one(sentence: str) -> dict:
    return find_verdict(_report(sentence))


# ── What is a conclusion ──────────────────────────────────────────────────

@pytest.mark.parametrize(("verdict", "sentence"), [
    ("defer", _DEFER),
    ("defer", "**Decision:** DEFER. Revisit after module data [A2]."),
    ("defer", "**GO/NO_GO Status:** DEFER"),
    ("defer", "**Decision:** Defer."),
    ("defer", "**Decision:** Defer until module-scale data are available [A2]."),
    ("no_go", "**Decision:** NO_GO unless freedom to operate is confirmed [P1]."),
    ("defer", "Recommendation: DEFER, and revisit when module data exist [A2]."),
    ("defer", "**DEFER.** Module-scale validation is not yet in the evidence [A1]."),
    ("defer", "- **Conclusion for the technology transfer office:** DEFER until reliability data exist."),
    ("defer", "This report concludes DEFER for the licensing decision."),
    ("defer", "The actor-specific GO/NO_GO conclusion is DEFER."),
    # Two ties in one sentence, and the first leads nowhere.
    ("defer", "In decision-support mode the preferred route is a field-limited licence; however, the "
              "actor-specific conclusion is DEFER because module-scale evidence is missing [A2]."),
    ("no_go", "We recommend a field trial for the sensor line and conclude NO_GO for the licensing decision [M1]."),
    ("defer", "建议优先考虑技术许可路线，但针对该决策的结论是暂缓，原因是证据不足 [A2]。"),
    ("defer", "Accordingly, the evidence-conditioned verdict for the committee is a clear DEFER."),
    ("no_go", "We recommend a NO_GO on licensing at this stage [M1]."),
    ("no_go", "The recommendation is NO-GO."),
    ("no_go", "**NO_GO** — the patent position cannot be cleared [P3]."),
    ("go", "The decision is GO, bounded by the evidence [A1]."),
    ("go", "**Recommendation:** GO."),
    ("conditional_go", "The conclusion is a CONDITIONAL GO: license only if freedom to operate is confirmed [P1]."),
    ("conditional_go", "Recommendation: GO, subject to an independent durability test [A3]."),
    ("conditional_go", "The recommendation is a conditional GO."),
    ("defer", "结论：DEFER（暂缓）。组件级验证证据不足 [A1]。"),
    ("defer", "针对技术转移办公室的决策结论为暂缓许可，原因是可靠性证据不足 [A2]。"),
    ("conditional_go", "决策结论：有条件通过，前提是完成自由实施分析 [P1]。"),
    ("no_go", "结论为 NO_GO。"),
    # The two sentences of production run 20261130T232558Z-8246… (see _PILOT_KEY below).
    ("defer", _PILOT_KEY),
    ("defer", _PILOT_LINE),
    # The report itself giving it, with no label in front.
    ("defer", '对"是否启动试点"这一决策，本报告给出 **DEFER（暂缓）** 结论。'),
    ("no_go", "我们最终作出 NO_GO 决定：自由实施风险无法排除 [P3]。"),
    # The decision's own name, quoted, is not the writer's "whether", and
    # counts as its marks for the reach: a reader may type a long one.
    ("defer", "The conclusion for “whether to license the technology” is DEFER [A2]."),
    ("defer", "**决策结论：** 对「是否启动试点」，本报告给出 DEFER。"),
    ("defer", "**决策结论：** 对“是否在 2027 年前为医药与生鲜冷链客户启动可循环相变保温箱中试线，"
              "并完成首批三家客户的现场验证”这一决策，DEFER（暂缓）。"),
    # A label with an aside before its colon.
    ("defer", "**Key conclusion (decision-support mode):** DEFER until module data exist [A2]."),
    # A Portuguese label, with the verdict word right after the colon (#1140).
    ("defer", "**Conclusão: DEFER.** Recomenda-se não iniciar agora o piloto [A1]."),
    ("no_go", "**Conclusão:** NO-GO. Faltam dados [A1]."),
    # Labels and sentences in other languages, the verdict ending the sentence (#1160).
    ("defer", "**Conclusion décisionnelle : DEFER.** Le pilote attend des données [A1]."),
    ("defer", "**Décision : DEFER.** Le pilote attend des données [A1]."),
    ("defer", "**최종 판단: DEFER.** 모듈 데이터가 필요하다 [A1]."),
    ("defer", "**의사결정 결론: DEFER.**"),
    ("no_go", "의사 결정 결론: NO-GO"),
    ("defer", "따라서 본 보고서의 결론은 **DEFER**이다. 모듈 데이터가 필요하다 [A1]."),
    ("defer", "**結論はDEFERである。** モジュールのデータが必要である[A1]。"),
    ("defer", "**結論：DEFER（判断留保）**。モジュールのデータが必要である[A1]。"),
    ("defer", "**Итог решения: DEFER.** Нужны данные модуля [A1]."),
    ("defer", "**Entscheidung: DEFER.** Moduldaten fehlen [A1]."),
    ("no_go", "**Conclusión: NO-GO.** Faltan datos [A1]."),
    # What a condition is not: "once again", "若干", a "when" inside the
    # reason, a condition in a clause of its own before a semicolon.
    ("defer", "Once again, the conclusion is DEFER [A2]."),
    ("defer", "Given that efficiency drops when modules heat up, the conclusion is DEFER [A2]."),
    ("defer", "若干证据表明，决策结论为暂缓 [A1]。"),
    ("defer", "若阶段 2 通过则进入阶段 3；当前决策结论为 DEFER [A1]。"),
    ("defer", "If the pilot passes, the office may revisit; the conclusion is DEFER for now [A2]."),
])
def test_a_sentence_that_ties_a_verdict_word_to_the_conclusion_states_it(verdict, sentence):
    found = _one(sentence)
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


# A GO for part of what was asked is not a plain GO (#1168): "limited to",
# "restricted to", "... pilot only", 限/限于/仅限/但仅限. A pilot without a
# limiting word, a limit inside the reason, "bounded by" and 限期 stay GO.
@pytest.mark.parametrize("verdict, sentence", [
    ("conditional_go", "Conclusion: GO, limited to a small-scale pilot."),
    ("conditional_go", "The decision is GO for a small pilot only [M2]."),
    ("conditional_go", "结论：GO（限小范围试点）。"),
    ("conditional_go", "本报告的结论为 GO，但仅限小范围试点[M2]。"),
    ("conditional_go", "**Decision: GO — small-scale pilot only.**"),
    ("conditional_go", "The conclusion is GO, but limited to one line [M2]."),
    ("conditional_go", "The conclusion is GO (restricted to one site) [M2]."),
    ("go", "**Conclusion: GO.**"),
    ("go", "**Conclusion: GO for a pilot.**"),
    ("go", "The decision is GO, bounded by the evidence [A1]."),
    ("go", "Recommendation: GO because the market is limited to Europe [M2]."),
    ("go", "结论：GO，限期两年内完成[M2]。"),
])
def test_a_go_limited_to_part_of_the_decision_reads_as_conditional(verdict, sentence):
    found = _one(sentence)
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


# French conditions on a GO (#1583), with a comma, a bracket or nothing
# before them. A plain French GO and a NO_GO with "sauf si" stay as they are.
@pytest.mark.parametrize("verdict, sentence", [
    ("conditional_go", "Conclusion : GO, sous réserve de la revue des brevets."),
    ("conditional_go", "Conclusion : GO (sous réserve de la revue des brevets)."),
    ("conditional_go", "Conclusion : GO, à condition que le pilote réussisse."),
    ("conditional_go", "Conclusion : GO, si le pilote réussit."),
    ("conditional_go", "Conclusion : GO, limité à un pilote."),
    ("conditional_go", "Conclusion : GO sous réserve de la revue des brevets."),
    ("conditional_go", "Conclusion : GO si le pilote réussit."),
    ("go", "Conclusion : GO."),
    ("go", "Conclusion : GO, car les données sont solides."),
    ("no_go", "Conclusion : NO_GO, sauf si un partenaire s'engage."),
])
def test_a_french_condition_on_a_go_reads_as_conditional(verdict, sentence):
    found = find_verdict(_report(sentence, section="Résumé exécutif"))
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


# More conditions on a GO (#1618), after a label and in a sentence.
@pytest.mark.parametrize("lead", ["Decision: ", "The conclusion is "])
@pytest.mark.parametrize("verdict, tail", [
    ("conditional_go", "GO, on the condition that the pilot is completed."),
    ("conditional_go", "GO on condition that the pilot is completed."),
    ("conditional_go", "GO, under the condition that the pilot is completed."),
    ("conditional_go", "GO under certain conditions."),
    ("conditional_go", "GO, provided the pilot passes."),
    ("conditional_go", "GO, provided that the pilot passes."),
    ("conditional_go", "GO, providing the pilot passes."),
    ("conditional_go", "GO, dependent on the pilot."),
    ("conditional_go", "GO, depending on the pilot."),
    ("conditional_go", "GO, conditioned on the pilot."),
    ("conditional_go", "GO, as long as the pilot passes."),
    ("conditional_go", "GO, so long as the pilot passes."),
    ("conditional_go", "GO in principle."),
    ("conditional_go", "GO, with the proviso that the pilot passes."),
    ("conditional_go", "GO, with three conditions."),
    ("conditional_go", "GO, with the following conditions."),
    ("conditional_go", "GO, but subject to approval."),
    ("conditional_go", "GO, strictly subject to approval."),
    ("conditional_go", "GO, but only on the condition that the pilot passes."),
    ("go", "GO, provided by the review team."),
    ("go", "GO, provided in the review."),
    ("go", "GO, because the pilot passed."),
    ("go", "GO, but the pilot is small."),
    ("go", "GO, on the evidence of two trials."),
    ("go", "GO, with no conditions."),
    ("go", "GO, with favourable market conditions."),
    ("no_go", "NO-GO, on the condition that nothing changes."),
    # The words of a gate: no conclusion.
    (None, "GO, only if the pilot passes."),
    (None, "GO, but only if the pilot passes."),
])
def test_more_ways_to_put_a_condition_on_a_go(lead, verdict, tail):
    found = _one(lead + tail)
    assert (found["status"], found["verdict"]) == ("stated" if verdict else "not_stated", verdict), found


@pytest.mark.parametrize("verdict, sentence", [
    ("conditional_go", "Conclusion : GO, s'il réussit."),
    ("conditional_go", "Conclusion : GO, s’ils réussissent."),
    ("conditional_go", "Conclusion : GO, s'elle réussit."),
    ("conditional_go", "Conclusion : GO, s’elles réussissent."),
    ("conditional_go", "Conclusion : GO, à la condition que le pilote réussisse."),
    ("conditional_go", "Conclusion : GO sous certaines conditions."),
    ("conditional_go", "Conclusion : GO, pourvu que le pilote réussisse."),
    ("conditional_go", "Conclusion : GO, pourvu qu’il réussisse."),
    ("conditional_go", "Conclusion : GO, dès que le pilote réussit."),
    ("conditional_go", "Conclusion : GO, mais sous réserve d'un pilote."),
    ("conditional_go", "Conclusion : GO, uniquement si le pilote réussit."),
    ("conditional_go", "Conclusion : GO, seulement sous réserve d'un pilote."),
    ("go", "Conclusion : GO, car le pilote a réussi."),
    ("go", "Conclusion : GO, mais le pilote est petit."),
])
def test_more_french_conditions_on_a_go(verdict, sentence):
    found = find_verdict(_report(sentence, section="Résumé exécutif"))
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


# Chinese advice with its code in brackets is one unit (#1520).
@pytest.mark.parametrize("verdict, sentence", [
    ("defer", "结论：建议暂缓决策（DEFER）。"),
    ("no_go", "结论：不建议许可（NO-GO）。"),
    ("no_go", "结论：不推荐投资（NO_GO）。"),
    ("go", "结论：建议推进（GO）。"),
    ("go", "结论：建议许可（GO）。"),
    ("go", "结论：建议推进 (GO)。"),
    ("no_go", "结论：不建议许可 (NO GO)。"),
    ("no_go", "结论：我们不建议许可（NO-GO）。"),
    ("go", "**结论：** 本报告推荐推进（GO），因为试点已通过。"),
    ("no_go", "结论：不建议在当前阶段推进该技术的商业化许可（NO-GO）[A1]。"),
    ("no_go", "結論：不建議授權（NO-GO）。"),
    ("go", "結論：建議推進（GO）。"),
    ("go", "結論：推薦推進（GO）。"),
    # The rules for the word itself read these, as before.
    ("no_go", "结论：建议放弃（NO_GO）。"),
    ("no_go", "结论：建议停止项目（NO-GO）。"),
    ("no_go", "结论：建议维持现状（NO-GO）。"),
    ("defer", "结论：建议暂缓推进（GO）。"),
    # A condition on the GO, before or after its code.
    ("conditional_go", "结论：建议有条件推进（GO）。"),
    ("conditional_go", "结论：建议推进（GO），前提是阶段 2 通过。"),
    ("conditional_go", "结论：建议推进（GO），但仅限小范围试点。"),
])
def test_chinese_advice_with_its_code_states_its_verdict(verdict, sentence):
    found = _one(sentence)
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


@pytest.mark.parametrize("sentence", [
    "我们不认为应当推进（GO）。",
    "结论：我们不认为应当推进（GO）。",
    "结论：专家建议推进（GO）。",
    "结论：不应建议推进（GO）。",
    "结论：并非不建议许可（NO-GO）。",
    "如果试点通过，结论：建议推进（GO）。",
    # Words and code contradict each other.
    "结论：不建议推进（GO）。",
    "结论：建议推进（NO_GO）。",
    "结论：不建议许可（DEFER）。",
    "结论：建议停止项目（GO）。",
    "结论：建议取消该项目（GO）。",
    "结论：建议撤销许可（GO）。",
    "结论：建议不推进（GO）。",
    "结论：不建议放弃（NO_GO）。",
    # Graphene oxide.
    "结论：主要材料是氧化石墨烯（GO）。",
    "结论：建议采用氧化石墨烯（GO）。",
    "结论：推荐材料为氧化石墨烯（GO）。",
    "结论：建议进一步研究氧化石墨烯（GO）",
    "结论：建议使用氧化石墨烯薄膜（GO）。",
    # A question or a condition inside the advice, with either bracket.
    "结论：建议评估是否推进（GO）。",
    "结论：建议评估是否推进 (GO)。",
    "结论：建议如果试点通过再推进（GO）。",
    "结论：建议若试点通过则推进 (GO)。",
    "结论：不建议评估是否许可（NO-GO）。",
    "结论：建议附条件推进（GO）。",
    "结论：建议仅限小范围试点推进（GO）。",
    "结论：建议限小范围试点（GO）。",
    "结论：建议待阶段 2 通过后推进（GO）。",
    "结论：建议以阶段 2 通过为前提推进（GO）。",
    # A criterion, and a bracket that doesn't end its clause.
    "结论：建议推进（GO），若阶段 2 通过。",
    "结论：建议推进（GO）的条件是试点通过。",
    "结论：建议推进（GO）并启动试点。",
])
def test_chinese_advice_that_gives_no_conclusion(sentence):
    found = _one(sentence)
    assert found["status"] == "not_stated", found


# A conclusion in another language whose line goes on, or that is a sentence
# (#1617): the condition of a GO, a reason, an "until", a fixed name.
@pytest.mark.parametrize("verdict, sentence", [
    ("conditional_go", "Decisión: GO, condicionada a que el piloto termine."),
    ("conditional_go", "Decisión: GO, siempre que el piloto termine [A1]."),
    ("conditional_go", "Decisión: GO (sujeto a la revisión de patentes)."),
    ("conditional_go", "Decisión: GO condicional."),
    ("conditional_go", "La conclusión es GO condicionado."),
    ("conditional_go", "La conclusión es GO, a condición de que el piloto termine."),
    ("defer", "Decisión: DEFER, hasta que haya datos."),
    ("defer", "**Recomendación:** DEFER, debido a la falta de datos [A1]."),
    ("no_go", "Decisión: NO-GO, porque el coste es alto."),
    ("go", "Decisión: GO, porque el piloto terminó."),
    ("go", "La conclusión es GO."),
    ("defer", "**Conclusión de la decisión: DEFER.** Faltan datos [A1]."),  # production, 2026-12-31 (#1772)
    ("no_go", "Recomendación final: NO-GO, porque el coste es alto."),
    ("defer", "La conclusión de esta evaluación es DEFER."),
    ("conditional_go", "La conclusión de este informe es GO, siempre que el piloto termine."),
    ("conditional_go", "Decisão: GO, desde que o piloto termine."),
    ("conditional_go", "Decisão: GO condicionado à revisão das patentes."),
    ("conditional_go", "Conclusão: GO condicionado."),
    ("no_go", "Decisão: NO-GO, porque o custo é alto."),
    ("defer", "Recomendação: DEFER até que haja dados."),
    ("defer", "A conclusão é DEFER."),
    ("conditional_go", "Decisione: GO, a condizione che il pilota riesca."),
    ("conditional_go", "Decisione: GO, purché il pilota riesca."),
    ("conditional_go", "Raccomandazione: GO condizionato."),
    ("defer", "Decisione: DEFER, finché mancano i dati."),
    ("no_go", "Decisione: NO-GO, perché il costo è alto."),
    ("defer", "La conclusione è DEFER."),
    ("conditional_go", "Entscheidung: GO, sofern der Pilot gelingt."),
    ("conditional_go", "Entscheidung: GO unter der Bedingung, dass der Pilot gelingt."),
    ("conditional_go", "Empfehlung: bedingtes GO."),
    ("defer", "Entscheidung: DEFER, bis Daten vorliegen."),
    ("no_go", "Entscheidung: NO-GO, da die Kosten hoch sind."),
    ("defer", "Die Schlussfolgerung lautet DEFER."),
    ("conditional_go", "Décision : GO, sous réserve de la revue des brevets."),
    ("conditional_go", "Décision : GO conditionnel."),
    ("defer", "Décision : DEFER, faute de données."),
    ("defer", "Décision : DEFER, jusqu'à la fin du pilote."),
    ("go", "Décision : GO, car le pilote a réussi."),
    ("defer", "La conclusion est DEFER."),
    ("conditional_go", "Решение: GO, при условии успешного пилота."),
    ("no_go", "Решение: NO-GO, так как затраты высоки."),
    ("defer", "Рекомендация: DEFER, пока нет данных."),
    ("defer", "Вывод — DEFER."),
    ("defer", "**الخلاصة: DEFER.** البيانات غير كافية [A1]."),  # production, 2026-12-31 (#1772)
    ("defer", "الخلاصة هي DEFER."),
    ("defer", "القرار النهائي: DEFER، حتى تتوفر البيانات."),
    ("defer", "الاستنتاج: DEFER إلى حين اكتمال التجربة."),
    ("no_go", "التوصية النهائية: NO-GO، لأن التكلفة مرتفعة."),
    ("no_go", "القرار: NO-GO، نظرًا للتكلفة المرتفعة."),
    ("go", "القرار: GO، بسبب نجاح التجربة."),
    ("conditional_go", "الخلاصة: GO، بشرط نجاح التجربة."),
    ("conditional_go", "الخلاصة: GO، شريطة نجاح التجربة."),
    ("conditional_go", "الخلاصة: GO، رهنًا بمراجعة براءات الاختراع."),
    ("conditional_go", "الخلاصة: GO مشروط بنجاح التجربة."),
    ("conditional_go", "الخلاصة: GO مشروط."),
    ("conditional_go", "結論：条件付きGO。"),
    ("conditional_go", "結論は条件付きGOである。"),
    ("conditional_go", "최종 판단: 조건부 GO."),
])
def test_a_conclusion_that_goes_on_in_another_language_is_read(verdict, sentence):
    found = _one(sentence)
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


# An "if" after the verdict, a condition before it, a denial, and a word that
# means something else in this language than in another one.
@pytest.mark.parametrize("sentence", [
    "Decisión: GO si el piloto termina.",
    "Decisión: GO, si el piloto termina.",
    "La conclusión no es GO.",
    "Si el piloto falla, la conclusión es NO-GO.",
    "Decisión: GO, hasta que haya datos.",
    "Decisión: GO/NO-GO, porque falta el dato.",
    "Decisión: GO, desde que terminó el piloto.",
    "La decisión final entre GO, DEFER y NO-GO depende del piloto.",
    "La conclusión de este informe no es GO.",
    "Conclusión de la decisión: GO, si el piloto termina.",
    "Decisão: GO se o piloto passar.",
    "A conclusão não é GO.",
    "Decisione: GO, da confermare.",
    "Decisione: GO, se il pilota riesce.",
    "Entscheidung: NO-GO, wenn der Pilot scheitert.",
    "Entscheidung: GO, falls der Pilot gelingt.",
    "Die Schlussfolgerung lautet nicht GO.",
    "Décision : GO, si le pilote réussit.",
    "La conclusion n'est pas GO.",
    "Решение: GO, если пилот успешен.",
    "Вывод — не GO.",
    "القرار النهائي بين GO و DEFER و NO-GO يعتمد على نتائج التجربة.",
    "الخلاصة ليست GO.",
    "الخلاصة: GO، إذا نجحت التجربة.",
    "إذا فشلت التجربة، الخلاصة هي NO-GO.",
    "القرار: GO، حتى تتوفر البيانات.",
])
def test_a_gate_or_a_denial_in_another_language_stays_unread(sentence):
    assert _one(sentence)["status"] == "not_stated"


# What the conclusion is about, after a NO-GO or a DEFER (#1922).
@pytest.mark.parametrize("verdict, sentence", [
    ("no_go", "La conclusión es NO-GO para la compra de módulos tándem en la planta de 50 MW."),  # production, 2027-01-02
    ("defer", "La conclusión es DEFER para la compra de módulos tándem en la planta de 50 MW."),
    ("no_go", "Decisión: **NO-GO** para la compra [A1], hasta que haya datos."),
    ("no_go", "A conclusão é NO-GO para a compra dos módulos tandem."),
    ("defer", "La conclusione è DEFER per l'acquisto dei moduli tandem."),
    ("no_go", "Die Schlussfolgerung lautet NO-GO für den Kauf der Tandemmodule."),
    ("no_go", "La conclusion est NO-GO pour l'achat de modules tandem."),
    ("defer", "Решение: DEFER для закупки тандемных модулей."),
])
def test_a_no_go_or_a_defer_that_says_what_it_is_about_is_read(verdict, sentence):
    found = _one(sentence)
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


# An "if" or a "when" makes it depend on something, and a GO for one part is no full GO.
@pytest.mark.parametrize("sentence", [
    "La conclusión es NO-GO para la compra si falta la garantía.",
    "La conclusión es DEFER para la compra, cuando falte la garantía.",
    "La conclusión es GO para un piloto.",
    "A conclusão é NO-GO para a compra caso falte a garantia.",
    "A conclusão é GO para um piloto.",
    "La conclusione è NO-GO per l'acquisto qualora manchi la garanzia.",
    "La conclusione è GO per un progetto pilota.",
    "Die Schlussfolgerung lautet DEFER für den Kauf, sobald die Garantie fehlt.",
    "Die Schlussfolgerung lautet GO für einen Piloten.",
    "La conclusion est NO-GO pour l'achat s'il manque la garantie.",
    "La conclusion est NO-GO pour l’achat s’ils manquent.",
    "La conclusion est GO pour un pilote.",
    "Решение: NO-GO для закупки при отсутствии гарантии.",
    "Решение: GO для пилотного проекта.",
])
def test_a_scope_with_a_condition_or_after_a_go_stays_unread(sentence):
    assert _one(sentence)["status"] == "not_stated"


def test_a_conditional_go_by_name_takes_its_reason_from_the_next_sentence():
    assert decision_verdict._says_only_the_verdict("La conclusión es GO condicionado.")
    assert decision_verdict._says_only_the_verdict("結論：条件付きGO。")
    assert decision_verdict._says_only_the_verdict("الخلاصة: GO مشروط.")
    assert not decision_verdict._says_only_the_verdict("Decisión: DEFER, hasta que haya datos.")


@pytest.mark.parametrize("verdict, sentence", [
    *((verdict, f"{lead}{tail}") for lead in ("决策结论：", "结论为 ") for verdict, tail in [
        # "If" forms after the verdict make the sentence a criterion, not a conclusion.
        (None, "GO，若阶段 2 通过。"),
        (None, "GO，如阶段 2 通过。"),
        (None, "GO，如果阶段 2 通过。"),
        (None, "GO，假如阶段 2 通过。"),
        (None, "GO，倘若阶段 2 通过。"),
        (None, "GO，只要阶段 2 通过。"),
        (None, "GO，一旦阶段 2 通过。"),
        (None, "GO（如阶段 2 通过）。"),
        (None, "GO——若阶段 2 通过。"),
        (None, "GO（推进），若阶段 2 通过。"),
        (None, "GO（若阶段 2 通过）。"),
        (None, "GO 若阶段 2 通过。"),
        (None, "GO, 若阶段 2 通过。"),
        (None, "GO，若阶段 2 通过则推进。"),
        (None, "GO，若阶段 2 通过，则推进。"),
        (None, "GO，若阶段 2 通过则推进，否则停止。"),
        (None, "GO; 若阶段 2 通过。"),
        (None, "GO;如果阶段 2 通过。"),
        (None, "GO，如有新的安全性数据。"),
        (None, "GO，如同意追加预算。"),
        (None, "GO，如前期试验通过。"),
        (None, "GO，如实验通过。"),
        (None, "GO，如第 5 节所列条件均满足。"),
        (None, "NO_GO，若成本超标。"),
        (None, "NO_GO（如成本超标）。"),
        (None, "NO_GO——若成本超标。"),
        (None, "NO_GO（否决），若成本超标。"),
        (None, "DEFER，若阶段 2 未通过。"),
        (None, "DEFER——若阶段 2 未通过。"),
        (None, "DEFER（暂缓），一旦成本超标。"),
        # "Provided that" / "subject to" forms make GO conditional.
        ("conditional_go", "GO，前提是阶段 2 通过。"),
        ("conditional_go", "GO，前提：阶段 2 通过。"),
        ("conditional_go", "GO，条件是阶段 2 通过。"),
        ("conditional_go", "GO，待阶段 2 通过后执行。"),
        ("conditional_go", "GO，以阶段 2 通过为条件。"),
        ("conditional_go", "GO，以阶段 2 通过为前提。"),
        ("conditional_go", "GO，取决于阶段 2 结果。"),
        ("conditional_go", "GO（前提是阶段 2 通过）。"),
        ("conditional_go", "GO（待阶段 2 通过后）。"),
        ("conditional_go", "GO（以阶段 2 通过为条件）。"),
        ("conditional_go", "GO（推进），前提是阶段 2 通过。"),
        ("conditional_go", "GO——前提是阶段 2 通过。"),
        ("conditional_go", "GO，附条件。"),
        # What must stay as it is.
        ("defer", "DEFER，待阶段 2 数据。"),
        ("no_go", "NO_GO，除非阶段 2 通过。"),
        ("go", "GO。若阶段 2 失败则停止。"),
        ("go", "GO。若阶段 2 通过。"),
        ("go", "GO。前提是阶段 2 通过。"),
        ("go", "GO（推进）。"),
        ("go", "GO，若阶段 2 失败则停止。"),
        ("go", "GO，若阶段 2 失败，停止投入。"),
        ("go", "GO，若阶段 2 失败，则项目应终止。"),
        ("go", "GO，若阶段 2 失败就停止。"),
        ("go", "GO，若阶段 2 失败立即停止。"),
        ("go", "GO，若不达标则不再推进。"),
        ("go", "GO，若不达标则不应继续投入。"),
        ("go", "GO，若成本超标则改判 NO_GO。"),
        ("defer", "DEFER，若阶段 2 通过则改为 GO。"),
        ("defer", "DEFER，若阶段 2 通过，改为 GO。"),
        ("go", "GO，若干细节待补充。"),
        ("go", "GO，如期推进。"),
        ("go", "GO，如下表所示。"),
        ("go", "GO，如前所述。"),
        ("go", "GO，如图 2 所示。"),
        ("go", "GO，如第 5 节所列。"),
        ("go", "GO，如文献 A1 报道。"),
        ("go", "GO，如附件。"),
        ("go", "GO，如同预期。"),
        ("go", "GO，待办事项见附录。"),
        ("go", "GO，待定事项见附录。"),
        ("go", "GO，条件已满足。"),
    ]),
    (None, "决策结论：若阶段 2 通过则 GO。"),
    (None, "若阶段 2 通过，决策结论：GO。"),
    (None, "结论为若阶段 2 通过则 GO。"),
    (None, "若阶段 2 通过，结论为 GO。"),
    (None, "本报告给出 GO 结论，若阶段 2 通过。"),
    # The English rules don't change: a gloss is skipped before a Chinese form only.
    ("go", "Decision: GO (phase 1), subject to approval."),
])
def test_chinese_condition_after_the_verdict(verdict, sentence):
    found = _one(sentence)
    if verdict is None:
        assert found["status"] == "not_stated", found
    else:
        assert (found["status"], found["verdict"]) == ("stated", verdict), found


@pytest.mark.parametrize("verdict, sentence", [
    *((verdict, f"{lead}{tail}") for lead in ("Decision: ", "The recommendation is ") for verdict, tail in [
        ("conditional_go", "GO, subject to FTO clearance."),
        ("conditional_go", "GO, pending FTO clearance."),
        ("conditional_go", "GO pending FTO clearance."),
        ("conditional_go", "GO, assuming the FTO review is clean."),
        ("conditional_go", "GO, but only after a completed pilot."),
        ("conditional_go", "GO only after a completed pilot."),
        ("conditional_go", "GO for a limited pilot."),
        ("conditional_go", "GO for a small pilot."),
        (None, "GO, once stage 2 passes."),
        ("go", "GO for a pilot."),
        ("go", "GO, with two risks to track."),
        ("go", "GO, because the pilot succeeded."),
        ("go", "GO, but the patent position needs watching."),
        ("defer", "DEFER, pending FTO clearance."),
        ("no_go", "NO_GO, pending FTO clearance."),
        ("go", "GO, pending items are listed below."),
    ]),
    ("conditional_go", "决策结论：GO，但须先完成中试验证。"),
    ("conditional_go", "决策结论：GO，但必须先完成中试验证。"),
    ("conditional_go", "决策结论：GO，在完成中试后推进。"),
    ("conditional_go", "决策结论：GO，完成中试后推进。"),
    ("go", "决策结论：GO，若干风险需跟踪。"),
    ("go", "决策结论：GO，但应持续跟踪专利风险。"),
    ("go", "决策结论：GO，中试已经完成。"),
    ("go", "决策结论：GO，完成中试后成本下降。"),
])
def test_go_conditions_and_plain_conclusions(verdict, sentence):
    found = _one(sentence)
    if verdict is None:
        assert found["status"] == "not_stated", found
    else:
        assert (found["status"], found["verdict"]) == ("stated", verdict), found


@pytest.mark.parametrize("criterion, plain, verdict", [
    ("决策结论：GO，若阶段 2 通过。", "决策结论：DEFER。", "defer"),
    ("决策结论：NO_GO，若成本超标。", "决策结论：GO。", "go"),
])
def test_a_plain_conclusion_beside_a_chinese_criterion_is_shown(criterion, plain, verdict):
    found = find_verdict(_report(criterion) + f"\n## 5. Recommendations\n\n{plain}\n")
    assert (found["status"], found["verdict"]) == ("stated", verdict), found
    assert found["statement"] == plain


def test_a_sub_heading_states_it_as_well_as_a_paragraph():
    found = find_verdict("## 5. Recommendations\n\n### Decision: DEFER\n\nModule data are missing [A1].\n")
    assert (found["status"], found["verdict"], found["section"]) == ("stated", "defer", "5. Recommendations")


# ── What is not ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("sentence", [
    # The mode, said as the writer's contract has every other report say it.
    "Actor-specific GO/NO_GO is not assessed.",
    "**GO/NO_GO Status:** Not assessed.",
    "As this is an orientation assessment, no GO/NO_GO decision is rendered.",
    "It is not a GO, NO_GO or DEFER conclusion, and no recommendation is made for any specific actor.",
    "未评估针对具体决策者的 GO/NO_GO。",
    "由于处于导向模式，**不给出 GO/NO_GO 结论**。",
    "- **GO/NO_GO**：未评估。",
    # What may be concluded is not what was.
    "A GO, NO_GO, or DEFER conclusion is permitted, but every gate must be bounded by evidence.",
    "Decision support: the context given allows a GO/NO_GO for this decision-maker; the cited evidence still governs it.",
    # Graphene oxide and a product's name, from the saved reports.
    "GO's 35.53% forecast CAGR [M7] suggests near-term adoption.",
    "Monitor graphene oxide (GO) high-growth trajectory.",
    "We recommend GO inks for printed sensors [A2].",
    "The recommendation is GO films over CVD graphene.",
    "The conclusion is that GO-based inks are closer to market than CVD films.",
    "**GO**: graphene oxide.",
    "The decision was to launch the Carbyon GO machine in 2025 [M2].",
    # Criteria and conditionals name a verdict without reaching one.
    "Direct R&D funding with clear go/no-go criteria at 18-month intervals.",
    "Stop criterion (analyst proposal): NO_GO if certified efficiency stays below 28% [A4].",
    "The decision would be GO if the pilot passes its durability gate.",
    "A decision on whether to GO cannot be made from this report.",
    "The committee will conclude whether to DEFER after the pilot.",
    # A gate of the action plan every report is asked for: the word with its trigger.
    "**Gate 2 decision:** NO_GO if outdoor loss exceeds 3% a year [A2].",
    "The decision is DEFER if the second-year data are not delivered by the licensee.",
    "- Gate 1 decision: GO when certified module efficiency reaches 28% [A1].",
    "**Decision:** NO_GO, should the freedom-to-operate opinion be adverse [P1].",
    "The conclusion is not GO.",
    "若18个月内未获得付费合同，则可能需暂缓商业化进程。",
    # The three that only one guard each stands against (found by putting the defects back).
    "The decision is GO, NO_GO, or DEFER for the committee to make.",
    "**Conclusion:** a DEFER is not given for an unspecified actor.",
    "No conclusion is DEFER-able here.",
    "The conclusion is that a NO_GO would be premature at this stage.",
    "**Recommendation:** defer to the registry record for legal status [P1].",
    # The word far from the tie belongs to another clause.
    "The decision is the committee's to take once the second year of outdoor data has been reviewed "
    "by the licensing team; a DEFER today costs nothing.",
    # The words in lower case are ordinary English.
    "Recommendation: Go to market through an OEM licence [M2].",
    "We recommend that the office defer to the registry record for legal status.",
    "The decision owner is the technology transfer office.",
    # An argument for waiting that never says the word is not read as one.
    "The evidence does not yet support licensing; the office should wait for module data [A2].",
    # The production report's own sentence after its conclusion: neither, for now.
    "在该门槛满足前，GO 不成立，NO_GO 亦不成立（因机会信号存在且未被否定 [M3, M4]）。",
    # A negation or a question inside the tie itself (read as GO and DEFER until 2026-12-01).
    "本报告的结论不是 GO。",
    "该决策结论不会是 NO_GO。",
    "本报告给出的结论是否为 DEFER，取决于负责人确认的门槛。",
    "结论是否 DEFER 仍待负责人确认。",
    "本报告给出的并非 DEFER，而是一组待确认的门槛。",
    # A condition that opens the clause makes what follows a gate (read as GO until 2026-12-01).
    "If the pilot passes, the conclusion is GO.",
    "However, when module data arrive, the recommendation is GO.",
    "Should the freedom-to-operate opinion be adverse, the recommendation is NO_GO [P1].",
    "如果证据满足，结论为 GO。",
    "一旦试点通过，决策建议为 GO。",
    "若阶段 2 通过，决策建议为 GO。",
    "若门槛未满足，本报告给出 DEFER 结论。",
    # The report may give one; it has not.
    "门槛满足后，本报告可给出 NO_GO 结论。",
    "本报告给出 NO_GO 的情形包括：自由实施意见为否定 [P1]。",
    "决策结论为 NO_GO（否决）的触发条件：整机控温时长不优于对照方案。",
    # An aside that is a condition.
    "**Key conclusion (if the pilot is funded):** GO.",
    "关键结论（若试点获批）：GO。",
    # A Portuguese label takes no aside and no words before the verdict (#1140).
    "Conclusão: se o piloto passar, GO [A1].",
    "Conclusão (se o piloto for financiado): GO [A1].",
    "Conclusão: o piloto exige dados de campo antes de qualquer GO [A1].",
    # Nor do the other languages' (#1160): a condition or a denial after the
    # verdict, or before the report's own conclusion, leaves the line unread.
    "Décision : GO si le pilote réussit [A1].",
    "Décision : NO_GO si la perte dépasse 3 % par an [A1].",
    "Décision : GO (si le pilote réussit) [A1].",
    "파일럿이 통과하면 결론은 GO이다 [A1].",
    "결론은 DEFER가 아니다 [A1].",
    "의사결정 기준: GO, DEFER, NO-GO 중 하나",
    "パイロットが合格すれば、結論はGOである[A1]。",
    "Décision : GO/NO_GO [A1].",
    # A word inside a quotation is quoted, not concluded: only a quotation
    # closed before the word is set aside.
    "结论：“不建议 DEFER”的说法证据不足。",
])
def test_a_verdict_word_anywhere_else_is_not_a_conclusion(sentence):
    found = _one(sentence)
    assert found["status"] == "not_stated", found
    assert found["verdict"] is None and found["statement"] is None and found["statements"] == []


def test_the_code_owned_applicability_paragraph_is_never_read_as_the_conclusion():
    """It says a GO/NO_GO is permitted. A model that copies the marker and
    writes its own "GO is approved" under it (the smoke fixture does exactly
    this) still states nothing: the reserved paragraph is taken out whole."""
    gate = DecisionContext(asset_description="a", target_application="b", decision_owner="c",
                           decision_type="d").gate_snapshot()
    delivered = add_applicability_block("# R\n\n## Executive Summary\n\nEarly stage [A1].\n",
                                        decision_gate=gate, output_language="English")
    assert "permitted" in delivered
    assert find_verdict(delivered)["status"] == "not_stated"
    assert find_verdict(report_for_display(delivered))["status"] == "not_stated"
    copied = ("# R\n\n<!-- decision-applicability:v1 -->\n\n> **Assessment applicability (code-derived):** "
              "Mode `decision_support`. The conclusion is GO.\n\nBody [A1].\n")
    assert find_verdict(copied)["status"] == "not_stated"


@pytest.mark.parametrize("section", ["References", "参考文献", "Reviewer Notes", "自动校对记录"])
def test_reference_titles_and_proofreading_notes_are_not_the_report_speaking(section):
    report = _report("Early stage [A1].") + f"\n## {section}\n\n- Applied: the conclusion is DEFER.\n"
    assert find_verdict(report)["status"] == "not_stated"


def test_a_fenced_example_is_not_the_report_speaking():
    report = _report("Early stage [A1].", "```\nDecision: DEFER\n```")
    assert find_verdict(report)["status"] == "not_stated"


# ── What is returned with it ──────────────────────────────────────────────

def test_the_statement_comes_with_its_section_what_follows_it_and_a_way_to_find_it():
    report = _report(
        "Tandem cells exceed 33.9% certified efficiency, e.g. in the laboratory [A1].",
        f"Bankability is open [M1]. {_DEFER} Licensing should be revisited once outdoor module data "
        "of at least one year exist [A3]. A second route is a field-limited option [P2]. A fourth sentence.",
    ) + "\n## 5. Commercialization Opportunities & Recommendations\n\nNext steps [A1].\n"
    found = find_verdict(report)
    assert found["status"] == "stated" and found["verdict"] == "defer"
    assert found["statement"] == _DEFER
    assert found["section"] == "Executive Summary"
    # Two sentences, in the paragraph's order, and no more.
    assert found["follows"] == [
        "Licensing should be revisited once outdoor module data of at least one year exist [A3].",
        "A second route is a field-limited option [P2].",
    ]
    # No citation in it and no emphasis mark: it is matched against drawn text.
    assert found["needle"] and found["needle"] in _DEFER and "[" not in found["needle"]
    assert len(found["needle"]) <= 80
    # The longest stretch between citations, wherever in the statement it stands.
    early = find_verdict(_report("Per the durability study [A2], the conclusion is DEFER because module data are missing."))
    assert early["needle"] == ", the conclusion is DEFER because module data are missing."
    assert [item["verdict"] for item in found["statements"]] == ["defer"]


def test_emphasis_is_dropped_and_a_decimal_or_an_abbreviation_does_not_end_the_statement():
    found = _one("The **conclusion** is `DEFER` because efficiency fell 2.5% in the U.S. trial, "
                 "i.e. below the 28.0% gate [A4]. Next sentence.")
    assert found["statement"] == ("The conclusion is DEFER because efficiency fell 2.5% in the U.S. trial, "
                                  "i.e. below the 28.0% gate [A4].")
    assert found["follows"] == ["Next sentence."]


def test_a_conclusion_repeated_is_one_conclusion_and_its_own_line_is_the_one_quoted():
    """The shape of the one production report read for this, in other words:
    DEFER in passing at the end of a summary sentence about the route, then a
    labelled line in the recommendations with the reasons and what would
    reopen the decision. The card quotes the second, where a reader finds why
    and under what condition."""
    report = _report(
        "Tandem cells are efficient in the laboratory [A1].",
        "In decision-support mode the preferred route is a field-limited licence to a module maker; however, "
        "the actor-specific conclusion is DEFER because module-scale evidence is missing [A2][P1].",
    ) + ("\n## 5. Recommendations\n\n- **Gate 1 — module transfer:** obtain module-level evidence [A2].\n\n"
         "**Conclusion: DEFER.** The office should defer a full licence until module transfer and legal diligence "
         "are evidenced [A2][P1, P2]. If the gates above are met within the decision window, the office may "
         "revisit a field-limited licence [M2]. A third sentence.\n")
    found = find_verdict(report)
    assert (found["status"], found["verdict"]) == ("stated", "defer")
    assert (found["statement"], found["section"]) == ("Conclusion: DEFER.", "5. Recommendations")
    assert found["follows"] == [
        "The office should defer a full licence until module transfer and legal diligence are evidenced [A2][P1, P2].",
        "If the gates above are met within the decision window, the office may revisit a field-limited licence [M2].",
    ]
    assert found["needle"] == "Conclusion: DEFER."
    # Every place is still listed, in the report's order.
    assert [item["section"] for item in found["statements"]] == ["Executive Summary", "5. Recommendations"]
    # With no line of its own, the first place it is said.
    twice = find_verdict(_report(_DEFER) + "\n## 5. Recommendations\n\nWe recommend DEFER for now [A2].\n")
    assert (twice["section"], twice["statement"]) == ("Executive Summary", _DEFER)
    # The word alone at the head of a paragraph is such a line too.
    headed = find_verdict(_report(_DEFER) + "\n## 5. Recommendations\n\n**DEFER.** Module data are missing [A2].\n")
    assert (headed["section"], headed["statement"]) == ("5. Recommendations", "DEFER.")


def _pilot_report() -> str:
    """The shape of production run 20261130T232558Z-8246…: the conclusion in
    the executive summary and again, with its conditions, at the end of the
    recommendations, under a gated plan. Its two statements and the two
    sentences after the second are the report's own; the rest is shortened."""
    return ("# 学术成果商业化评估：冷链物流保温箱用相变储能材料\n\n## 执行摘要\n\n"
            "本报告基于三项已验证的证据报告对相变储能材料进行商业化评估 [A1][P1][M1]。\n\n"
            f"{_PILOT_KEY}\n\n## 1. 技术概述与成熟度\n\n相变储能材料通过相变吸收或释放潜热 [M5]。\n\n"
            "## 5. 商业化机遇与建议\n\n"
            "- **阶段 3——商业化准备（仅在阶段 2 通过后）：**\n"
            "  - 停止条件：整机控温时长不优于对照方案。\n\n"
            f"{_PILOT_LINE}{_PILOT_CONDITIONS}{_PILOT_THRESHOLD}\n\n"
            "专利分析为初步研究，不构成法律意见或自由实施（Freedom-to-Operate）意见。\n")


def test_the_first_deepseek_decision_report_states_its_conclusion_twice_and_one_is_quoted():
    found = find_verdict(_pilot_report())
    assert (found["status"], found["verdict"]) == ("stated", "defer"), found
    # Both are lines of their own (a label); the first is quoted, as for any report.
    assert [(item["verdict"], item["section"]) for item in found["statements"]] == [
        ("defer", "执行摘要"), ("defer", "5. 商业化机遇与建议")]
    assert found["statement"] == _PILOT_KEY.replace("**", "")
    assert (found["section"], found["follows"], found["bare"]) == ("执行摘要", [], False)
    assert found["needle"] and found["needle"] in found["statement"]
    # The second carries its conditions, and "GO 不成立，NO_GO 亦不成立" after
    # them is neither a statement nor a disagreement.
    second = found["statements"][1]
    assert second["statement"] == _PILOT_LINE.replace("**", "")
    assert second["follows"] == [_PILOT_CONDITIONS, _PILOT_THRESHOLD]
    card = card_text({"decision_owner": "企业研发负责人", "decision_type": "是否启动试点"}, found, "Simplified Chinese")
    assert (card["tone"], card["headline"]) == ("defer", "暂缓")
    assert card["quotes"] == [("报告原文：", _PILOT_KEY.replace("**", ""))]
    assert card["where"] == "出自报告“执行摘要”一节。"


_ALONE = "**Conclusion:** **DEFER**"
_REASONS = ("**Evidence conditions behind the conclusion:** Module-scale stability data are missing [A2]. "
            "No freedom-to-operate opinion has been obtained [P1]. A third sentence [M1].")


def _recommendations(*paragraphs: str) -> str:
    return _report("Tandem cells are efficient in the laboratory [A1].") + (
        "\n## 6. Recommendations\n\n" + "\n\n".join(paragraphs) + "\n")


def test_a_conclusion_alone_in_its_paragraph_takes_its_reasons_from_the_next_one():
    """Production run 20261120T131247Z-55c7… (2026-11-20) wrote the conclusion
    as a paragraph of its own and its reasons in the next. The rule took
    follows from the statement's own paragraph only, and the card, the
    comparison and the PDF said "The report says: Conclusion: DEFER"."""
    found = find_verdict(_recommendations(_ALONE, _REASONS))
    assert (found["status"], found["verdict"], found["statement"]) == ("stated", "defer", "Conclusion: DEFER")
    assert found["follows"] == [
        "Evidence conditions behind the conclusion: Module-scale stability data are missing [A2].",
        "No freedom-to-operate opinion has been obtained [P1].",
    ]
    assert found["bare"] is True
    # The paragraph is still found by the conclusion's own line.
    assert found["needle"] == "Conclusion: DEFER"
    # The card quotes both, the line with no stop broken from what follows it.
    card = card_text(None, found, "English")
    assert card["quotes"] == [("The report says:", "Conclusion: DEFER\nEvidence conditions behind the conclusion: "
                               "Module-scale stability data are missing [A2]. No freedom-to-operate opinion has been "
                               "obtained [P1].")]
    # With its stop, joined by a space as every other passage is.
    stopped = card_text(None, find_verdict(_recommendations("**Conclusion: DEFER.**", _REASONS)), "English")
    assert stopped["quotes"][0][1].startswith("Conclusion: DEFER. Evidence conditions behind the conclusion:")
    # A citation after the stop is not the end of the line; one before it is no stop.
    assert decision_verdict.joined(["Conclusion: DEFER. [A2]", "Next."]) == "Conclusion: DEFER. [A2] Next."
    assert decision_verdict.joined(["Conclusion: DEFER [A2]", "Next."]) == "Conclusion: DEFER [A2]\nNext."
    assert decision_verdict.joined(["结论：暂缓", "原因如下。"]) == "结论：暂缓\n原因如下。"
    # A full-width citation is a citation too, as result.js passage() reads it.
    assert decision_verdict.joined(["Conclusion: DEFER.（A2）", "Next."]) == "Conclusion: DEFER.（A2） Next."
    assert decision_verdict.joined(["Conclusion: DEFER:（P4，M1）", "Next."]) == "Conclusion: DEFER:（P4，M1） Next."
    assert decision_verdict.joined(["结论：暂缓（A2）", "原因如下。"]) == "结论：暂缓（A2）\n原因如下。"


@pytest.mark.parametrize(("between", "after"), [
    # The next paragraph is in another section, read or skipped.
    ("", "## 7. Next steps\n\n" + _REASONS),
    ("", "## 7. Evidence Limitations\n\n" + _REASONS),
    # A paragraph with no word in it.
    ("", "— —"),
    # A sub-heading, a table, a fenced block or a rule stands between.
    ("### Next steps", _REASONS),
    ("| Gate | Owner |\n|---|---|\n| 1 | TTO |", _REASONS),
    ("```\nnote\n```", _REASONS),
    ("---", _REASONS),
    # What comes next is not a paragraph: a list, a quote, a bold label alone.
    ("", "- Module-scale stability data are missing [A2].\n- No opinion has been obtained [P1]."),
    ("", "> Module-scale stability data are missing [A2]."),
    ("", "**Stop criteria:**"),
    ("", "**Next steps.**"),
    ("", "* * *"),
])
def test_nothing_is_taken_past_a_boundary_or_from_what_is_not_the_next_paragraph(between, after):
    report = _recommendations(_ALONE, *([between] if between else []), after)
    found = find_verdict(report)
    assert (found["status"], found["statement"]) == ("stated", "Conclusion: DEFER")
    assert found["follows"] == []


def test_only_a_conclusion_that_is_its_whole_paragraph_reads_the_next_one():
    # Its own paragraph goes on: the sentences beside it, not the next paragraph.
    beside = find_verdict(_recommendations("**Conclusion: DEFER.** The office should wait [A2].", _REASONS))
    assert beside["follows"] == ["The office should wait [A2]."]
    assert beside["bare"] is True
    # A list item, a quoted line or a sub-heading is not a paragraph of its own.
    for alone in ("- **Conclusion:** DEFER", "> **Conclusion:** DEFER", "### Conclusion: DEFER"):
        found = find_verdict(_recommendations(alone, _REASONS))
        assert (found["verdict"], found["follows"]) == ("defer", []), alone
    # A paragraph with a line break inside is still one paragraph.
    wrapped = find_verdict(_recommendations("**Conclusion:**\n**DEFER**", _REASONS))
    assert wrapped["follows"][0].startswith("Evidence conditions")
    # The conclusion closing a longer paragraph is not a paragraph of its own either.
    closing = find_verdict(_recommendations("Module data are missing [A2]. **Conclusion: DEFER.**", _REASONS))
    assert (closing["statement"], closing["follows"]) == ("Conclusion: DEFER.", [])
    # A rule with the next paragraph right under it, no blank line between: still a rule.
    for rule in ("---", "***", "___"):
        ruled = find_verdict(_recommendations(_ALONE, f"{rule}\n{_REASONS}"))
        assert ruled["follows"] == [], rule


def test_bare_is_a_conclusion_line_that_says_the_verdict_and_nothing_else():
    for line, bare in [
        ("**Conclusion:** **DEFER**", True), ("**Conclusion: DEFER.**", True),
        ("**Decision applicability and conclusion: DEFER.**", True), ("**DEFER.** Module data are missing.", True),
        ("Recommendation: Conditional GO.", True), ("结论：暂缓。", True), ("**Decision:** NO_GO [P1].", True),
        # One bracketed gloss naming the same verdict (full or half width) is still bare.
        ("决策结论：DEFER（暂缓）。", True), ("Conclusion: DEFER (defer).", True),
        ("结论：暂缓（DEFER）。", True), ("决策结论：Conditional GO（有条件 GO）。", True),
        ("决策结论：Conditional GO（有条件GO）。", True),
        # Any other bracket, or a second bracket / trailing reason, carries more than the verdict.
        ("决策结论：DEFER（待模块数据）。", False), ("决策结论：DEFER（NO-GO）。", False),
        ("决策结论：DEFER（暂缓）（待模块数据）。", False), ("决策结论：DEFER（暂缓），待模块数据。", False),
        ("**Decision:** DEFER until module-scale data are available [A2].", False),
        # Its reason between the label and the word.
        ("**Decision for the office:** given the missing module data, DEFER.", False),
        ("Recommendation: GO, subject to an independent durability test [A3].", False),
        ("结论：暂缓推进该许可。", False),
        # Not a line of its own: what it says beside the verdict is the point.
        (_DEFER, False), ("The recommendation is NO-GO.", False),
    ]:
        found = _one(line)
        assert found["status"] == "stated", line
        assert found["bare"] is bare, line
    assert find_verdict("")["bare"] is False


def test_a_portuguese_conclusion_line_is_bare_and_its_next_sentences_are_its_reasons():
    """Production, 2026-12-19 (#1140): a Portuguese report ended its section 5
    with "Conclusão: DEFER." and the card said it stated no conclusion."""
    found = _one("**Conclusão: DEFER.** Recomenda-se não iniciar agora o piloto [A1].")
    assert (found["status"], found["verdict"]) == ("stated", "defer")
    assert found["bare"] is True
    assert found["follows"] == ["Recomenda-se não iniciar agora o piloto [A1]."]


@pytest.mark.parametrize(("line", "follows"), [
    ("**Conclusion décisionnelle : DEFER.** Le pilote attend des données [A1].",
     "Le pilote attend des données [A1]."),
    ("**Décision : DEFER.** Le pilote attend des données [A1].", "Le pilote attend des données [A1]."),
    ("**최종 판단: DEFER.** 모듈 데이터가 필요하다 [A1].", "모듈 데이터가 필요하다 [A1]."),
    ("따라서 본 보고서의 결론은 **DEFER**이다. 모듈 데이터가 필요하다 [A1].", "모듈 데이터가 필요하다 [A1]."),
    ("**結論はDEFERである。** モジュールのデータが必要である[A1]。", "モジュールのデータが必要である[A1]。"),
    ("**結論：DEFER（判断留保）**。モジュールのデータが必要である[A1]。", "モジュールのデータが必要である[A1]。"),
    ("**Итог решения: DEFER.** Нужны данные модуля [A1].", "Нужны данные модуля [A1]."),
    ("**Entscheidung: DEFER.** Moduldaten fehlen [A1].", "Moduldaten fehlen [A1]."),
])
def test_a_conclusion_line_in_another_language_is_bare_and_its_next_sentence_follows(line, follows):
    """Production, 2026-12-20 (#1160): French and Korean reports stated
    "Décision : DEFER." and "본 보고서의 결론은 DEFER이다." and the card said
    they stated no conclusion."""
    found = _one(line)
    assert (found["status"], found["verdict"]) == ("stated", "defer")
    assert found["bare"] is True
    assert found["follows"] == [follows]


def test_a_spanish_no_go_line_is_bare():
    found = _one("**Conclusión: NO-GO.** Faltan datos [A1].")
    assert (found["status"], found["verdict"], found["bare"]) == ("stated", "no_go", True)
    assert found["follows"] == ["Faltan datos [A1]."]


def test_two_chinese_ways_of_stating_a_conclusion_are_found():
    """Production, 2026-12-11 (#871, was #946): a Chinese report stated
    DEFER as "决策：DEFER（暂缓）。" and as '本报告对"是否许可"给出 DEFER（暂缓）
    建议：…', and the card said it stated no conclusion."""
    labelled = find_verdict("## 5. 商业化机遇与建议\n\n决策：DEFER（暂缓）。\n\n理由是权属尚未核实。\n")
    assert (labelled["status"], labelled["verdict"], labelled["bare"]) == ("stated", "defer", True)
    # Bare, as "决策结论：DEFER（暂缓）。" is: the sentence after it follows (#918).
    assert labelled["follows"] == ["理由是权属尚未核实。"]
    for quote in ('"是否许可"', "“是否许可”", "「是否许可」"):
        given = find_verdict(_report(f"基于现有证据，本报告对{quote}给出 DEFER（暂缓）建议：权属尚未核实 [P1]。"))
        assert (given["status"], given["verdict"]) == ("stated", "defer"), quote
    # What is refused now stays refused.
    for refused in ("决策：是否许可该技术。", '本报告对"是否许可"不给出 GO 建议。', "本报告可给出 GO。"):
        assert find_verdict(_report(refused))["status"] == "not_stated", refused


# ── Traditional Chinese (#1475) ───────────────────────────────────────────

@pytest.mark.parametrize(("verdict", "simplified", "traditional"), [
    # Every row of #1475's comparison table.
    ("defer", "结论：DEFER（暂缓）。", "結論：DEFER（暫緩）。"),
    ("defer", "决策结论：DEFER（暂缓）。", "決策結論：DEFER（暫緩）。"),
    ("no_go", "决策建议：NO_GO（否决）。", "決策建議：NO_GO（否決）。"),
    ("go", "最终建议：GO。", "最終建議：GO。"),
    ("defer", "关键结论（决策支持模式）：DEFER。", "關鍵結論（決策支援模式）：DEFER。"),
    ("defer", "结论为 DEFER。", "結論為 DEFER。"),
    ("defer", "对「是否启动试点」之结论为 **DEFER（暂缓）**。", "對「是否啟動試點」之結論為 **DEFER（暫緩）**。"),
    ("defer", "本报告给出 DEFER（暂缓）结论。", "本報告給出 DEFER（暫緩）結論。"),
    ("no_go", "我们最终作出 NO_GO 决定。", "我們最終作出 NO_GO 決定。"),
    ("conditional_go", "决策结论：有条件通过。", "決策結論：有條件通過。"),
    ("conditional_go", "决策结论：GO（限小范围试点）。", "決策結論：GO（限小範圍試點）。"),
    # Further label, statement, report-gives, token and conditional forms.
    ("defer", "结论为 DEFER。", "結論爲 DEFER。"),
    ("defer", "建议优先考虑技术许可路线，但针对该决策的结论是暂缓，原因是证据不足 [A2]。",
     "建議優先考慮技術許可路線，但針對該決策的結論是暫緩，原因是證據不足 [A2]。"),
    ("defer", "本报告对「是否启动试点」这一决策给出 DEFER（暂缓）结论。",
     "本報告對「是否啟動試點」這一決策給出 DEFER（暫緩）結論。"),
    ("defer", "本报告对「是否许可」这项决策给出 DEFER（暂缓）建议。",
     "本報告對「是否許可」這項決策給出 DEFER（暫緩）建議。"),
    ("defer", "本报告对「是否许可」这个决策给出 DEFER（暂缓）建议。",
     "本報告對「是否許可」這個決策給出 DEFER（暫緩）建議。"),
    ("no_go", "本评估据此得出 NO_GO 判定。", "本評估據此得出 NO_GO 判定。"),
    ("no_go", "本评估明确得出 NO_GO 判定。", "本評估明確得出 NO_GO 判定。"),
    ("conditional_go", "决策结论：有条件的推进。", "決策結論：有條件的推進。"),
    ("conditional_go", "决策结论：有条件许可。", "決策結論：有條件許可。"),
    ("conditional_go", "决策结论：有条件批准。", "決策結論：有條件批准。"),
    ("conditional_go", "决策结论：有条件同意。", "決策結論：有條件同意。"),
    ("no_go", "决策结论：不通过。", "決策結論：不通過。"),
    ("no_go", "决策结论：不予推进。", "決策結論：不予推進。"),
    ("no_go", "决策结论：不予投资。", "決策結論：不予投資。"),
    ("defer", "决策结论：暂缓决策。", "決策結論：暫緩決策。"),
    ("defer", "决策结论：推迟决策。", "決策結論：推遲決策。"),
    ("defer", "决策结论：延后决策。", "決策結論：延後決策。"),
    ("conditional_go", "本报告的结论为 GO，但仅限小范围试点[M2]。", "本報告的結論為 GO，但僅限小範圍試點[M2]。"),
    ("conditional_go", "结论：GO，限于单一产线。", "結論：GO，限於單一產線。"),
    ("conditional_go", "结论：GO，附条件。", "結論：GO，附條件。"),
    ("conditional_go", "**有条件 GO。** 需先完成试验。", "**有條件 GO。** 需先完成試驗。"),
    ("go", "结论：GO，限期两年内完成[M2]。", "結論：GO，限期兩年內完成[M2]。"),
    ("go", "结论：GO，限额 100 万。", "結論：GO，限額 100 萬。"),
    ("defer", "若干证据表明，决策结论为暂缓 [A1]。", "若干證據表明，決策結論為暫緩 [A1]。"),
    ("defer", "若阶段 2 通过则进入阶段 3；当前决策结论为 DEFER [A1]。",
     "若階段 2 通過則進入階段 3；當前決策結論為 DEFER [A1]。"),
])
def test_traditional_chinese_sentences_give_the_same_verdict_as_simplified(verdict, simplified, traditional):
    """#1475: the rules knew only Simplified characters, so Traditional Chinese
    conclusion lines returned not_stated."""
    simp = _one(simplified)
    trad = _one(traditional)
    assert (simp["status"], simp["verdict"]) == ("stated", verdict), simp
    assert (trad["status"], trad["verdict"]) == ("stated", verdict), trad


@pytest.mark.parametrize(("simplified", "traditional"), [
    # Negations.
    ("结论不是 GO。", "結論不是 GO。"),
    ("本报告的结论不是 GO。", "本報告的結論不是 GO。"),
    ("该决策结论不会是 NO_GO。", "該決策結論不會是 NO_GO。"),
    ("本报告给出的并非 DEFER，而是一组待确认的门槛。", "本報告給出的並非 DEFER，而是一組待確認的門檻。"),
    ("决策结论：绝非 DEFER。", "決策結論：絕非 DEFER。"),
    # "无法" / "無法" and "未给出" / "未給出" / mode statements.
    ("结论：无法给出 GO。", "結論：無法給出 GO。"),
    ("决策结论：未给出 GO。", "決策結論：未給出 GO。"),
    ("由于处于导向模式，**不给出 GO/NO_GO 结论**。", "由於處於導向模式，**不給出 GO/NO_GO 結論**。"),
    ("未评估针对具体决策者的 GO/NO_GO。", "未評估針對具體決策者的 GO/NO_GO。"),
    ("允许针对具体决策者，结论为 DEFER。", "允許針對具體決策者，結論為 DEFER。"),
    ("该模式不适用，结论为 DEFER。", "該模式不適用，結論為 DEFER。"),
    # Questions ("是否为" / "是否為").
    ("本报告给出的结论是否为 DEFER，取决于负责人确认的门槛。", "本報告給出的結論是否為 DEFER，取決於負責人確認的門檻。"),
    ("结论是否 DEFER 仍待负责人确认。", "結論是否 DEFER 仍待負責人確認。"),
    # Conditions before the tie.
    ("如果证据满足，结论为 GO。", "如果證據滿足，結論為 GO。"),
    ("一旦试点通过，决策建议为 GO。", "一旦試點通過，決策建議為 GO。"),
    ("若阶段 2 通过，决策建议为 GO。", "若階段 2 通過，決策建議為 GO。"),
    ("关键结论（若试点获批）：GO。", "關鍵結論（若試點獲批）：GO。"),
    ("假如证据满足，结论为 GO。", "假如證據滿足，結論為 GO。"),
    ("倘若试点通过，本报告给出 GO 结论。", "倘若試點通過，本報告給出 GO 結論。"),
    ("只要成本达标，决策结论为 GO。", "只要成本達標，決策結論為 GO。"),
    # Conditions and criteria after the verdict.
    ("结论为 GO 的条件是试点通过。", "結論為 GO 的條件是試點通過。"),
    ("结论为 DEFER 的条件是试点未通过。", "結論為 DEFER 的條件是試點未通過。"),
    ("结论：GO 如果试点通过。", "結論：GO 如果試點通過。"),
    ("结论：DEFER（当阶段 2 通过）。", "結論：DEFER（當階段 2 通過）。"),
    ("本报告给出 NO_GO 的情形包括：自由实施意见为否定 [P1]。",
     "本報告給出 NO_GO 的情形包括：自由實施意見為否定 [P1]。"),
    ("决策结论为 DEFER 的情况包括数据完整。", "決策結論為 DEFER 的情況包括資料完整。"),
    ("决策结论为 DEFER 的门槛是试点达标。", "決策結論為 DEFER 的門檻是試點達標。"),
    ("决策结论为 DEFER 的判据是独立复测通过。", "決策結論為 DEFER 的判據是獨立複測通過。"),
    ("决策结论为 DEFER 的标准是可靠性通过验证。", "決策結論為 DEFER 的標準是可靠性通過驗證。"),
    ("决策结论为 DEFER 的前提是完成自由实施分析。", "決策結論為 DEFER 的前提是完成自由實施分析。"),
    # Triggers ("…的触发条件" / "…的觸發條件").
    ("决策结论为 NO_GO（否决）的触发条件：整机控温时长不优于对照方案。",
     "決策結論為 NO_GO（否決）的觸發條件：整機控溫時長不優於對照方案。"),
    # Lists of options ("GO 或 NO_GO").
    ("决策结论：GO 或 NO_GO。", "決策結論：GO 或 NO_GO。"),
    ("决策结论：GO, NO_GO 和 DEFER。", "決策結論：GO, NO_GO 和 DEFER。"),
    ("决策结论：NO_GO 或 DEFER。", "決策結論：NO_GO 或 DEFER。"),
])
def test_traditional_chinese_non_conclusions_state_no_conclusion_in_both_scripts(simplified, traditional):
    """#1475: negations, questions, conditions, triggers and enumerations move
    together with the labels so Traditional Chinese never turns a guard or
    criterion into a conclusion."""
    for sentence in (simplified, traditional):
        found = _one(sentence)
        assert found["status"] == "not_stated", (sentence, found)
        assert found["verdict"] is None and found["statement"] is None and found["statements"] == []


@pytest.mark.parametrize("section", [
    "參考文獻",
    "證據侷限性",
    "證據侷限",
    "證據局限性",
    "自動校對記錄",
    "自動校對紀錄",
])
def test_traditional_chinese_skipped_sections_are_not_read_as_the_conclusion(section):
    """#1475: verdict words inside references, evidence limitations or reviewer
    notes of a Traditional Chinese report must not be read as its conclusion."""
    report = (
        "# 評估\n\n## 執行摘要\n\n早期階段，尚待驗證 [A1]。\n\n"
        f"## {section}\n\n"
        "- 結論：DEFER（暫緩）。\n"
        "- 決策結論：DEFER（暫緩）。\n\n"
        "### 決策結論：NO_GO\n\n"
        "本報告給出 GO 結論。\n"
    )
    assert find_verdict(report)["status"] == "not_stated"


def test_traditional_chinese_quote_needle_and_bare_stay_in_report_characters():
    """#1475: normalization is for matching only — the quoted statement, its
    needle, section heading and follow-up stay in the report's own Traditional
    characters, and the needle is found in the displayed report."""
    line = (
        "關鍵結論（決策支援模式）：對「是否啟動試點」這一決策，本報告給出 **DEFER（暫緩）** 結論——"
        "原因在於缺少實測資料 [A1]。"
    )
    next_sentence = "待完成第三方驗證後再行評估 [A2]。"
    report = (
        "# 學術成果商業化評估：冷鏈保溫材料\n\n"
        "## 執行摘要\n\n"
        f"{line}{next_sentence}\n\n"
        "## 證據侷限性\n\n"
        "決策結論：GO。\n\n"
        "## 參考文獻\n\n"
        "- 決策結論：NO_GO。\n"
    )
    found = find_verdict(report)
    expected_statement = line.replace("**", "")
    assert (found["status"], found["verdict"], found["bare"]) == ("stated", "defer", False)
    assert found["statement"] == expected_statement
    assert found["section"] == "執行摘要"
    assert found["follows"] == [next_sentence]
    assert found["needle"] and found["needle"] in found["statement"]
    assert "[" not in found["needle"]
    # The needle is in the report's own Traditional text, as displayed.
    plain_displayed = re.sub(r"\*\*|__|`", "", report_for_display(report, "Traditional Chinese"))
    assert found["needle"] in plain_displayed
    # Bare detection works for Traditional labels and Traditional glosses too.
    for bare_line, is_bare in [
        ("決策結論：DEFER（暫緩）。", True),
        ("決策結論：暫緩。", True),
        ("決策結論：有條件通過。", True),
        ("決策結論：Conditional GO（有條件 GO）。", True),
        ("決策結論：DEFER（待模組資料）。", False),
        ("決策結論：DEFER（暫緩），待模組資料。", False),
    ]:
        checked = _one(bare_line)
        assert checked["status"] == "stated", bare_line
        assert checked["bare"] is is_bare, bare_line


def test_japanese_kanji_and_kana_sentences_keep_their_readings():
    """#1475: kana keeps a Japanese sentence out of the Chinese rules, while
    Kanji-only Japanese labels such as 最終判断 still match _OTHER_LABEL."""
    kanji_only = _one("最終判断：DEFER。")
    assert (kanji_only["status"], kanji_only["verdict"], kanji_only["bare"]) == ("stated", "defer", True)
    assert _one("結論：NO_GO、パイロットが失敗すれば。")["status"] == "not_stated"
    assert _one("結論：GO、パイロットが合格すれば。")["status"] == "not_stated"


@pytest.mark.parametrize(("verdict", "simplified", "traditional"), [
    # Post-verdict "if" conditions (#1498) read as criteria in both scripts.
    (None, "决策结论：GO，若阶段 2 通过。", "決策結論：GO，若階段 2 通過。"),
    (None, "结论为 GO，如果阶段 2 通过。", "結論為 GO，如果階段 2 通過。"),
    (None, "决策结论：GO，假如阶段 2 通过。", "決策結論：GO，假如階段 2 通過。"),
    (None, "决策结论：GO，倘若阶段 2 通过。", "決策結論：GO，倘若階段 2 通過。"),
    (None, "决策结论：GO，只要阶段 2 通过。", "決策結論：GO，只要階段 2 通過。"),
    (None, "决策结论：GO，一旦阶段 2 通过。", "決策結論：GO，一旦階段 2 通過。"),
    (None, "决策结论：GO（如阶段 2 通过）。", "決策結論：GO（如階段 2 通過）。"),
    (None, "决策结论：GO——若阶段 2 通过。", "決策結論：GO——若階段 2 通過。"),
    (None, "决策结论：GO（推进），若阶段 2 通过。", "決策結論：GO（推進），若階段 2 通過。"),
    (None, "决策结论：GO，若阶段 2 通过则推进。", "決策結論：GO，若階段 2 通過則推進。"),
    (None, "决策结论：GO; 若阶段 2 通过。", "決策結論：GO; 若階段 2 通過。"),
    (None, "决策结论：NO_GO，若成本超标。", "決策結論：NO_GO，若成本超標。"),
    (None, "决策结论：NO_GO（否决），若成本超标。", "決策結論：NO_GO（否決），若成本超標。"),
    (None, "决策结论：DEFER（暂缓），一旦成本超标。", "決策結論：DEFER（暫緩），一旦成本超標。"),
    # Look-ahead guards inside _AS_ZH: these "如…" forms are conditions, not "as".
    (None, "决策结论：GO，如实验通过。", "決策結論：GO，如實驗通過。"),
    (None, "决策结论：GO，如实际成本达标。", "決策結論：GO，如實際成本達標。"),
    (None, "决策结论：GO，如实测通过。", "決策結論：GO，如實測通過。"),
    (None, "决策结论：GO，如实现量产。", "決策結論：GO，如實現量產。"),
    (None, "决策结论：GO，如期权到期。", "決策結論：GO，如期權到期。"),
    (None, "决策结论：GO，如期间无故障。", "決策結論：GO，如期間無故障。"),
    (None, "决策结论：GO，如约定达成。", "決策結論：GO，如約定達成。"),
    # Post-verdict conditional-GO forms (#1498 and #1537).
    ("conditional_go", "决策结论：GO，前提是阶段 2 通过。", "決策結論：GO，前提是階段 2 通過。"),
    ("conditional_go", "结论为 GO，前提：阶段 2 通过。", "結論為 GO，前提：階段 2 通過。"),
    ("conditional_go", "决策结论：GO，条件是阶段 2 通过。", "決策結論：GO，條件是階段 2 通過。"),
    ("conditional_go", "决策结论：GO，待阶段 2 通过后执行。", "決策結論：GO，待階段 2 通過後執行。"),
    ("conditional_go", "决策结论：GO（待阶段 2 通过后）。", "決策結論：GO（待階段 2 通過後）。"),
    ("conditional_go", "决策结论：GO，以阶段 2 通过为条件。", "決策結論：GO，以階段 2 通過為條件。"),
    ("conditional_go", "决策结论：GO，以阶段 2 通过为前提。", "決策結論：GO，以階段 2 通過為前提。"),
    ("conditional_go", "决策结论：GO，取决于阶段 2 结果。", "決策結論：GO，取決於階段 2 結果。"),
    ("conditional_go", "决策结论：GO（推进），前提是阶段 2 通过。", "決策結論：GO（推進），前提是階段 2 通過。"),
    ("conditional_go", "决策结论：GO，但须先完成中试验证。", "決策結論：GO，但須先完成中試驗證。"),
    ("conditional_go", "决策结论：GO，但必须先完成中试验证。", "決策結論：GO，但必須先完成中試驗證。"),
    ("conditional_go", "决策结论：GO，在完成中试后推进。", "決策結論：GO，在完成中試後推進。"),
    ("conditional_go", "决策结论：GO，完成中试后启动。", "決策結論：GO，完成中試後啟動。"),
    ("conditional_go", "决策结论：GO，完成中试后实施。", "決策結論：GO，完成中試後實施。"),
    # Outcome-of-its-own clauses keep the verdict in both scripts.
    ("go", "决策结论：GO，若阶段 2 失败则停止。", "決策結論：GO，若階段 2 失敗則停止。"),
    ("go", "决策结论：GO，若阶段 2 失败，则该项目应终止。", "決策結論：GO，若階段 2 失敗，則該項目應終止。"),
    ("go", "决策结论：GO，若阶段 2 失败，则该项目应终止。", "決策結論：GO，若階段 2 失敗，則該專案應終止。"),
    ("go", "决策结论：GO，若阶段 2 失败，将放弃投入。", "決策結論：GO，若階段 2 失敗，將放棄投入。"),
    ("go", "决策结论：GO，若阶段 2 失败，会撤销试点。", "決策結論：GO，若階段 2 失敗，會撤銷試點。"),
    ("go", "决策结论：GO，若不达标则不应继续投入。", "決策結論：GO，若不達標則不應繼續投入。"),
    ("go", "决策结论：GO，若成本超标则止损。", "決策結論：GO，若成本超標則止損。"),
    ("go", "决策结论：GO，若成本超标则转而切换为 NO_GO。", "決策結論：GO，若成本超標則轉而切換為 NO_GO。"),
    ("defer", "决策结论：DEFER，若阶段 2 通过则调整为 GO。", "決策結論：DEFER，若階段 2 通過則調整為 GO。"),
    ("defer", "决策结论：DEFER，若阶段 2 通过则升级为 GO。", "決策結論：DEFER，若階段 2 通過則升級為 GO。"),
    ("defer", "决策结论：DEFER，若风险升高则降级为 NO_GO。", "決策結論：DEFER，若風險升高則降級為 NO_GO。"),
    # Non-condition lookalikes keep the plain verdict in both scripts.
    ("no_go", "决策结论：NO_GO，除非阶段 2 通过。", "決策結論：NO_GO，除非階段 2 通過。"),
    ("go", "决策结论：GO，如图 2 所示。", "決策結論：GO，如圖 2 所示。"),
    ("go", "决策结论：GO，如图 2 数据偏低。", "決策結論：GO，如圖 2 數據偏低。"),
    ("go", "决策结论：GO，如文献 A1 报道。", "決策結論：GO，如文獻 A1 報道。"),
    ("go", "决策结论：GO，如文献 A1 报道。", "決策結論：GO，如文獻 A1 報導。"),
    ("go", "决策结论：GO，如文献 A1 记载。", "決策結論：GO，如文獻 A1 記載。"),
    ("go", "决策结论：GO，如实填报。", "決策結論：GO，如實填報。"),
    ("go", "决策结论：GO，如约推进。", "決策結論：GO，如約推進。"),
    ("go", "决策结论：GO，待办事项见附录。", "決策結論：GO，待辦事項見附錄。"),
    ("go", "决策结论：GO，待办事项于下周后公布。", "決策結論：GO，待辦事項於下週後公布。"),
    ("go", "决策结论：GO，待完成后续评估。", "決策結論：GO，待完成後續評估。"),
    ("go", "决策结论：GO，待系统上线后台稳定。", "決策結論：GO，待系統上線後臺穩定。"),
])
def test_traditional_chinese_condition_after_the_verdict(verdict, simplified, traditional):
    """#1475 + #1498: post-verdict Chinese conditions, conditional-GO qualifiers,
    own-outcome exceptions and lookalikes behave the same in both scripts."""
    for sentence in (simplified, traditional):
        found = _one(sentence)
        if verdict is None:
            assert found["status"] == "not_stated", (sentence, found)
        else:
            assert (found["status"], found["verdict"]) == ("stated", verdict), (sentence, found)


@pytest.mark.parametrize(("expected", "sentence"), [
    ("conditional_go", "決策結論：GO，完成中試後啓動。"),
    ("conditional_go", "決策結論：GO，在取得許可後啓動。"),
    (None, "決策結論：GO，祇要階段 2 通過。"),
    (None, "決策結論：絶非 DEFER。"),
])
def test_traditional_chinese_variant_characters_follow_the_same_rules(expected, sentence):
    """#1569: alternate Traditional forms 啓, 祇 and 絶 reach the Chinese rules,
    and the quoted statement stays in the report's own characters."""
    found = _one(sentence)
    if expected is None:
        assert found["status"] == "not_stated", found
        assert found["statement"] is None
    else:
        assert (found["status"], found["verdict"]) == ("stated", expected), found
        assert found["statement"] == sentence
        assert found["needle"] == sentence


@pytest.mark.parametrize("heading", ["証據侷限性", "自動校對記録"])
def test_traditional_chinese_variant_characters_in_skipped_sections(heading):
    """#1569: 証 and 録 in skipped headings keep those sections out of the conclusion."""
    report = (
        "# 評估\n\n## 執行摘要\n\n早期階段，尚待驗證 [A1]。\n\n"
        f"## {heading}\n\n決策結論：GO。\n"
    )
    found = find_verdict(report)
    assert found["status"] == "not_stated", found
    assert found["section"] is None


def test_traditional_chinese_variant_characters_keep_final_defer_and_japanese_lines():
    """#1569: 最終結論：DEFER。 still reads as DEFER, and kana lines with 証拠
    stay out of the Chinese rules."""
    final = _one("最終結論：DEFER。")
    assert (final["status"], final["verdict"]) == ("stated", "defer")
    assert final["statement"] == "最終結論：DEFER。"
    japanese = _one("結論：GO、証拠が不足すれば。")
    assert japanese["status"] == "not_stated"


def test_a_plain_traditional_conclusion_beside_a_criterion_is_shown():
    """#1475 + #1498: a Traditional criterion leaves room for the plain
    Traditional conclusion elsewhere in the report."""
    report = _report("決策結論：GO，若階段 2 通過。") + "\n## 5. 商業化機會與建議\n\n決策結論：DEFER（暫緩）。\n"
    found = find_verdict(report)
    assert (found["status"], found["verdict"]) == ("stated", "defer")
    assert found["statement"] == "決策結論：DEFER（暫緩）。"
    assert found["section"] == "5. 商業化機會與建議"


def test_statements_that_disagree_are_reported_as_disagreeing_and_none_is_chosen():
    report = _report(_DEFER) + "\n## 5. Recommendations\n\n**Decision:** GO, subject to a durability test [A3].\n"
    found = find_verdict(report)
    assert found["status"] == "conflicting"
    assert found["verdict"] is None and found["statement"] is None and found["needle"] is None
    assert [(item["verdict"], item["section"]) for item in found["statements"]] == [
        ("defer", "Executive Summary"), ("conditional_go", "5. Recommendations")]


_HINDI_DEFER = (
    "निर्णय: उपलब्ध साक्ष्य के आधार पर आपूर्ति किए गए निर्णय के लिए DEFER — मॉड्यूल का डेटा नहीं मिला।"
)


@pytest.mark.parametrize("verdict, sentence", [
    ("conditional_go", "Conclusion de mode decision_support : GO, encadré par les conditions probatoires "
                       "explicitées à la section 5."),
    ("conditional_go", "Conclusion : GO, assorti de trois conditions."),
    ("conditional_go", "Décision en mode aide à la décision : GO, assortie d'une condition."),
    ("conditional_go", "Conclusion: GO, bounded by the evidence conditions set out in section 5."),
    ("go", "Décision de mode `decision_support` : GO."),
    ("defer", "Recommandation du mode d'aide à la décision : DEFER."),
    ("go", "Conclusion : GO, car les conditions sont réunies."),
    ("go", "Conclusion : GO, assorti d'aucune condition."),
    ("go", "Conclusion: GO, bounded by no conditions."),
    ("defer", _HINDI_DEFER),
    ("defer", "साक्ष्य अपर्याप्त हैं, और निष्कर्ष DEFER है।"),
    ("defer", "**अंतिम निष्कर्ष:** DEFER (स्थगित) [A1]।"),
    ("no_go", "सिफ़ारिश: NO_GO।"),
    ("no_go", "सि\u095eारिश: NO-GO।"),
    ("go", "अनुशंसा: GO।"),
    ("go", "निष्कर्ष GO है।"),
    ("conditional_go", "निर्णय: CONDITIONAL GO।"),
    ("conditional_go", "निर्णय: सशर्त GO।"),
    ("conditional_go", "निर्णय: GO, बशर्ते पायलट सफल हो।"),
    ("conditional_go", "निर्णय: GO, शर्तों के साथ।"),
    ("conditional_go", "निर्णय: GO, तीन शर्तों के साथ।"),
    ("conditional_go", "निर्णय: GO, लेकिन शर्तों के साथ।"),
    ("conditional_go", "निर्णय: GO (तीन शर्तों के साथ)।"),
    ("conditional_go", "निर्णय: GO, कुछ शर्तों के अधीन।"),
    ("conditional_go", "निर्णय: GO, शर्त यह है कि पायलट सफल हो।"),
    ("conditional_go", "निर्णय: GO, पायलट की सफलता पर निर्भर।"),
    ("conditional_go", "निर्णय: GO, केवल सीमित पायलट के लिए।"),
    ("conditional_go", "निष्कर्ष GO है, बशर्ते पायलट सफल हो।"),
    ("conditional_go", "निष्कर्ष GO है, शर्तों के साथ।"),
    ("go", "निर्णय: GO, बिना किसी शर्त के।"),
    ("go", "निर्णय: GO, किसी शर्त के अधीन नहीं।"),
    ("go", "निर्णय: GO, क्योंकि पेटेंट की शर्तें स्पष्ट हैं।"),
])
def test_french_with_a_mode_and_hindi_conclusions_are_read(verdict, sentence):
    """#1729: both reports stated a conclusion and the card said that none was found."""
    found = _one(sentence)
    assert (found["status"], found["verdict"]) == ("stated", verdict), found


@pytest.mark.parametrize("sentence", [
    "यदि भारत का अध्ययन मिलता है तो निष्कर्ष GO है।",
    "यदि अध्ययन मिलता है, निष्कर्ष GO है।",
    "निष्कर्ष DEFER नहीं है।",
    "निर्णय: DEFER नहीं।",
    "निर्णय: क्या DEFER उचित है।",
    "निर्णय: GO या DEFER।",
    "निर्णय: GO/NO_GO/DEFER में से एक।",
    "निर्णय: NO_GO, यदि हानि 3% से अधिक हो।",
    "निर्णय: GO झिल्ली पर आधारित है।",
    "निर्णय: अभी बाकी है। DEFER एक विकल्प है।",
    "निर्णय: " + "साक्ष्य " * 12 + "DEFER।",
])
def test_a_hindi_condition_denial_or_choice_is_no_conclusion(sentence):
    assert _one(sentence)["status"] == "not_stated"


def test_a_go_beside_a_conditional_go_is_the_conditional_one():
    """#1729: section 5 repeats the summary's GO without its condition."""
    condition = "Conclusion: GO, subject to checks."
    report = _report("**Decision:** GO.") + f"\n## 5. Recommendations\n\n{condition}\n\nDecision: GO.\n"
    found = find_verdict(report)
    assert (found["status"], found["verdict"]) == ("stated", "conditional_go")
    assert (found["statement"], found["section"]) == (condition, "5. Recommendations")
    assert len(found["statements"]) == 3
    assert find_verdict(report + "\nDecision: DEFER.\n")["status"] == "conflicting"
    assert find_verdict(_report("Decision: GO.", "Decision: DEFER."))["status"] == "conflicting"


def test_the_gates_of_the_action_plan_do_not_disagree_with_the_conclusion():
    """The contract asks for a gated plan with pass thresholds and stop
    criteria beside the conclusion. Read as conclusions, its gates would turn
    the one DEFER into "the report states conclusions that disagree"."""
    report = _report(_DEFER) + (
        "\n## 5. Commercialization Opportunities & Recommendations\n\n"
        "**Gated action plan (analyst proposals requiring owner confirmation):**\n\n"
        "1. Gate 1 decision: GO if a second year of outdoor data shows less than 3% loss [A2].\n"
        "2. **Gate 2 decision:** NO_GO if the freedom-to-operate opinion is adverse [P1].\n"
        "3. Stop criterion: NO_GO when certified module efficiency stays below 28% [A1].\n\n"
        # A table's cells are not prose: a row is never read as a sentence.
        "| Gate | Decision |\n|---|---|\n| 3 | The decision is GO for the pilot line |\n"
    )
    found = find_verdict(report)
    assert (found["status"], found["verdict"]) == ("stated", "defer")
    assert [item["section"] for item in found["statements"]] == ["Executive Summary"]


def test_windows_line_endings_and_an_empty_report_read_the_same():
    assert find_verdict(_report(_DEFER).replace("\n", "\r\n"))["verdict"] == "defer"
    for empty in ("", None):
        assert find_verdict(empty)["status"] == "not_stated"


# ── A passage that ends with a colon: the list it introduces ──────────────

_CONDITIONS = ("This report recommends DEFER on the decision to license the technology, based on four "
               "evidence conditions [A1][A3]:")
_FOUR = ("1. The asset's certified performance is not in the validated evidence [A1].\n"
         "2. Field durability, yield and cost data are absent [A1][M6].\n"
         "3. The patent evidence is snippet-level [P1, P2].\n"
         "4. The market estimates diverge widely [M3][M8].")


def test_a_passage_that_ends_with_a_colon_brings_the_list_right_under_it():
    """The public sample perovskite-silicon-tandem (2026-11-21): the card read
    "…based on four evidence conditions [A1][A3][M6][P1–P8]:" and stopped. The
    four conditions are the list under that sentence; they are quoted as
    written, numbered as the report numbers them."""
    found = find_verdict(_recommendations("**Decision applicability and conclusion: DEFER.**", _CONDITIONS, _FOUR,
                                          "The decision could move to GO if gates G1 and G2 pass [A1]."))
    assert (found["status"], found["statement"], found["follows"]) == (
        "stated", "Decision applicability and conclusion: DEFER.", [_CONDITIONS])
    assert found["items"] == ["The asset's certified performance is not in the validated evidence [A1].",
                              "Field durability, yield and cost data are absent [A1][M6].",
                              "The patent evidence is snippet-level [P1, P2].",
                              "The market estimates diverge widely [M3][M8]."]
    assert (found["ordered"], found["listed"]) == (True, 4)
    # A statement that ends its own paragraph with the colon, over bullets.
    summary = find_verdict(_report("The decision is whether to license. This report concludes **DEFER** for "
                                   "three reasons [A1][M6]:\n\n- The asset's own data are missing.\n"
                                   "- There is no field durability data.\n- There is no yield or cost data [M6]."))
    assert summary["items"] == ["The asset's own data are missing.", "There is no field durability data.",
                                "There is no yield or cost data [M6]."]
    assert (summary["ordered"], summary["listed"]) == (False, 3)
    # A list item whose text runs onto a second line is one item.
    wrapped = find_verdict(_report(f"{_CONDITIONS}\n\n- The asset's data\n  are missing [A1].\n- Second."))
    assert wrapped["items"] == ["The asset's data are missing [A1].", "Second."]
    # The public sample itself.
    sample = find_verdict(samples.read_sample("perovskite-silicon-tandem"))
    assert sample["listed"] == 4 and len(sample["items"]) == 4
    assert sample["items"][0].startswith("The asset's certified performance, stability protocol, reproducibility")


def test_every_entry_of_a_long_or_nested_list_is_quoted_and_nested_ones_are_said_to_be_there():
    """Production, 2026-12-08 (#871): a Chinese DEFER ended its conclusion
    with a colon over five conditions, and the card, which quoted at most
    four entries, showed none of them. Every top-level entry is quoted now.
    Entries nested under them are not, and `nested` says the report has
    more, so a part of the list is never shown as if it were all of it."""
    five = _FOUR + "\n5. A fifth condition [A2]."
    found = find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, five))
    assert found["items"][4] == "A fifth condition [A2]."
    assert (len(found["items"]), found["listed"], found["ordered"], found["nested"]) == (5, 5, True, False)
    nested = find_verdict(_recommendations(_ALONE + ".", _CONDITIONS,
                                           "- Academic evidence:\n  - Only abstracts were read [A1].\n- Patents [P1]."))
    assert (nested["items"], nested["listed"], nested["nested"]) == (["Academic evidence:", "Patents [P1]."], 2, True)
    flat = find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, _FOUR))
    assert flat["nested"] is False
    assert find_verdict("")["nested"] is False
    # The Chinese report of #871: a conclusion over five conditions.
    chinese = find_verdict(_report("本报告给出 DEFER（暂缓）结论，其证据条件为：\n\n"
                                   + "\n".join(f"{n}. 条件{n} [A{n}]。" for n in range(1, 6))))
    assert chinese["items"] == [f"条件{n} [A{n}]。" for n in range(1, 6)] and chinese["listed"] == 5


@pytest.mark.parametrize("after", [
    # Something other than a list right under the passage.
    "A paragraph instead [A2].",
    "> A quoted line [A2].",
    "| Gate | Owner |\n|---|---|\n| 1 | TTO |",
    "## 7. Evidence Limitations\n\n- Only abstracts were read.",
    "---\n\n- An item after a rule.",
    "### Conditions\n\n- An item under a sub-heading.",
])
def test_a_passage_ending_with_a_colon_and_no_list_under_it_says_so_and_takes_nothing(after):
    found = find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, after))
    assert (found["items"], found["listed"]) == ([], 0)


def test_only_the_line_that_closes_its_paragraph_can_introduce_a_list():
    # The colon is mid-paragraph: what follows it is the sentence after it, not the list.
    middle = find_verdict(_recommendations("**Conclusion: DEFER.** It rests on these conditions: [A1] none is met. "
                                           "More follows [A2].", "- An item."))
    assert (middle["items"], middle["listed"]) == ([], None)
    # Three sentences in the paragraph after a bare line: the card quotes two, so the
    # passage does not end where the paragraph does.
    long = find_verdict(_recommendations(_ALONE, f"First reason [A1]. Second reason [A2]. {_CONDITIONS}", _FOUR))
    assert (long["items"], long["listed"]) == ([], None)
    # No colon, no list, whatever is under it.
    plain = find_verdict(_recommendations(_ALONE, "The office should wait [A2].", _FOUR))
    assert (plain["items"], plain["listed"], plain["ordered"]) == ([], None, False)
    assert find_verdict("")["items"] == [] and find_verdict("")["listed"] is None
    # A sentence longer than the card quotes, cut where a colon happens to fall,
    # does not end with that colon: what is under its paragraph is not its list.
    cut = "The office should wait for these reasons " + "word " * 111 + "xyz: and then the sentence goes on [A1]."
    assert len(cut.split(":")[0]) + 1 == 600
    for statement, report in (("Conclusion: DEFER.", _recommendations(f"**Conclusion: DEFER.** {cut}", _FOUR)),
                              ("Conclusion: DEFER", _recommendations(_ALONE, cut, _FOUR))):
        long_line = find_verdict(report)
        assert long_line["statement"] == statement and long_line["follows"][0].endswith(" word…"), statement
        assert (long_line["items"], long_line["listed"]) == ([], None), statement
    # A list item or a sub-heading that ends with a colon reads no list: the card says the report goes on.
    item = find_verdict(_report("- The conclusion is DEFER for these reasons [A1]:\n  - Nested reason."))
    assert (item["items"], item["listed"]) == ([], 0)
    # A Chinese colon counts as one.
    chinese = find_verdict(_report("本报告的结论是暂缓许可，理由如下 [A1]：\n\n1. 缺少组件数据 [A1]。\n2. 专利状态未核实 [P1]。"))
    assert (chinese["items"], chinese["ordered"]) == (["缺少组件数据 [A1]。", "专利状态未核实 [P1]。"], True)


# ── Points numbered in the paragraph of a conclusion ──────────────────────

def test_points_numbered_after_a_conclusion_are_the_list_and_the_passage_ends_before_them():
    """Production, 2026-12-30 (#1730): a Japanese DEFER said "証拠条件は次の
    とおりである。" and gave five conditions as "(1) … (5) …" in the same
    paragraph. The card stopped before the first."""
    found = find_verdict(_report("Conclusion: DEFER. The conditions are as follows. (1) No field data. It is lab only. "
                                 "(2) No price. Later work may change this."))
    assert (found["statement"], found["follows"]) == ("Conclusion: DEFER.", ["The conditions are as follows."])
    # A point goes on to the next number; nothing shows where the last one ends.
    assert found["items"] == ["No field data. It is lab only.", "No price."]
    assert (found["ordered"], found["listed"], found["nested"]) == (True, 2, False)
    # The card writes the numbers.
    assert card_text(None, found, "English")["items"] == [("1.", "No field data. It is lab only."), ("2.", "No price.")]
    # In the paragraph right below, after the two sentences the card quotes.
    below = find_verdict(_recommendations("判定：DEFER", "導入は待つべきである。証拠条件は次のとおりである。（1）実地データがない。"
                                          "実験室のみである。（2）価格がない。（3）特許を確認していない。今後変わりうる。"))
    assert (below["statement"], below["follows"]) == ("判定：DEFER", ["導入は待つべきである。", "証拠条件は次のとおりである。"])
    assert below["items"] == ["実地データがない。実験室のみである。", "価格がない。", "特許を確認していない。"]
    assert (below["ordered"], below["listed"]) == (True, 3)


@pytest.mark.parametrize("after, follows", [
    ("(1) No field data. It is lab only.", ["(1) No field data.", "It is lab only."]),
    ("(1) No field data. (3) No price.", ["(1) No field data.", "(3) No price."]),
    ("(2) No field data. (3) No price.", ["(2) No field data.", "(3) No price."]),
    ("(1). No field data. (2). No price.", ["(1).", "No field data."]),
    ("(1) No field data. (2) [A2].", ["(1) No field data.", "(2) [A2]."]),
    # A later number in text the card would leave out: two points would pass for all of them.
    ("(1) No field data. (2) No price. (100) No patent.", ["(1) No field data.", "(2) No price."]),
    ("(1) No field data. (2) No price. [see A1] (3) No patent.", ["(1) No field data.", "(2) No price."]),
    ("(1) No field data. (2) No price.\n\n(3) No patent.", ["(1) No field data.", "(2) No price."]),
    ("Wait. There is no budget. Two gaps remain. (1) No field data. (2) No price.", ["Wait.", "There is no budget."]),
])
def test_numbers_that_make_no_list_there_change_nothing(after, follows):
    for report in (_report(f"Conclusion: DEFER. {after}"), _recommendations("Conclusion: DEFER.", after)):
        found = find_verdict(report)
        assert (found["follows"], found["items"], found["ordered"], found["listed"]) == (follows, [], False, None)


@pytest.mark.parametrize("cited", ["[A1]", "[A1][P2]", "[P1–P8]", "（A1・A2）", "[A1], [P2]", "([A1]; [P2])",
                                   "[M1] and [A2]"])
def test_citations_before_a_number_do_not_hide_it(cited):
    """They stay with the sentence they close. "No price. [A1], [P2] (3) ..."
    once lost its third point, and two passed for all of them."""
    found = find_verdict(_report(f"Conclusion: DEFER. {cited} (1) No field data. (2) No price. {cited} (3) No patent. {cited}"))
    assert (found["statement"], found["follows"], found["bare"]) == (f"Conclusion: DEFER. {cited}", [], True)
    assert found["items"] == ["No field data.", f"No price. {cited}", f"No patent. {cited}"]
    assert (found["ordered"], found["listed"]) == (True, 3)
    gap = find_verdict(_report(f"Conclusion: DEFER. (1) No field data. (2) No price. {cited} (4) No patent."))
    assert (gap["follows"], gap["items"], gap["listed"]) == (["(1) No field data.", "(2) No price."], [], None)


def test_where_the_numbered_points_end():
    for after in (
        # Before another sentence, a citation may belong to either.
        " [A1] Later work may change this.", " Later work may change this. [A1], [P2]",
        # The numbers of the list, named again or started again, a year, and a number in a heading.
        " Both (1) and (2) are open.", "\n\n(1) Ask for data. (2) Ask for a price.", " This may change (2027).",
        "\n\n### (3) Next steps",
    ):
        found = find_verdict(_report(f"Conclusion: DEFER. (1) No field data. See Table (4). (2) No price.{after}"))
        assert found["items"] == ["No field data. See Table (4).", "No price."]
    # The last point leads into a list of its own: the card says the report has more.
    under = find_verdict(_report("Conclusion: DEFER. (1) No field data. (2) Two approvals are open:\n\n- EMA\n- FDA"))
    assert (under["items"], under["nested"]) == (["No field data.", "Two approvals are open:"], True)
    many = find_verdict(_report("Conclusion: DEFER. " + " ".join(f"({n}) Point {n} is open." for n in range(1, 101))))
    assert (many["listed"], many["items"][-1]) == (100, "Point 100 is open.")
    # A point of many sentences is cut where any long passage is, not before.
    long = " ".join(f"Gap {n} is open." for n in range(60))
    assert _numbered_point(long) == decision_verdict._shorten(long) and len(long) > 600


@pytest.mark.parametrize("after", [
    "(1) No field data for a GO/NO_GO. (2) No price; the decision stays NO_GO without one.",
    "The conditions are:\n\n1. No field data for a GO/NO_GO.\n2. No price; the decision stays NO_GO without one.",
])
def test_an_entry_on_the_card_is_worded_as_the_report_shows_it(after):
    """A numbered point used to be quoted as a sentence, "GO / NO-GO" like
    the report tab. As an entry it kept the saved "GO/NO_GO"."""
    saved = _report(f"Conclusion: DEFER. {after}")
    card = conclusion_for_display(find_verdict(saved), saved)
    assert card["items"] == ["No field data for a GO / NO-GO.", "No price; the decision stays NO-GO without one."]
    assert all(entry in report_for_display(saved) for entry in card["items"])


# ── A passage longer than the card quotes ─────────────────────────────────

_LONG_ENGLISH = (
    "The conclusion is DEFER until (i) an independent laboratory confirms the certified efficiency of the module; "
    "(ii) damp-heat data cover at least 1,000 hours; (iii) two suppliers quote for the precursor at pilot volume; "
    "(iv) a written freedom-to-operate opinion covers the EU and the US; (v) the lead recycling route is costed and "
    "approved by the regulator; (vi) a module maker signs a letter of intent for the pilot line; (vii) the "
    "encapsulated module keeps an efficiency above 25% after 2,000 hours of light soaking, measured by the office's "
    "own contractor in the open air; and (viii) the budget stays below EUR 150,000.")
_LONG_CHINESE = "本报告的结论是暂缓，直到以下数据齐备：" + "组件效率与湿热老化数据由独立机构核实；" * 40 + "预算不超过十五万欧元。"


def _statement(passage: str) -> str:
    return find_verdict(_report(passage))["statement"]


def _sentence_after(passage: str) -> str:
    return find_verdict(_report(f"**Conclusion: DEFER.** {passage}"))["follows"][0]


def _next_paragraph(passage: str) -> str:
    return find_verdict(_recommendations(_ALONE, passage))["follows"][0]


def _list_item(passage: str) -> str:
    return find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, f"1. {passage}"))["items"][0]


def _numbered_point(passage: str) -> str:
    return find_verdict(_report(f"Conclusion: DEFER. (1) {passage} (2) No price."))["items"][0]


_EVERY_PLACE = pytest.mark.parametrize("quoted", [_statement, _sentence_after, _next_paragraph, _list_item,
                                                  _numbered_point])


@_EVERY_PLACE
def test_a_passage_longer_than_the_card_quotes_ends_after_a_word_and_says_so(quoted):
    """#1681: the card stopped at exactly 600 characters, in the middle of a
    word, and nothing showed that conditions were missing."""
    assert _LONG_ENGLISH[:600].endswith("and (viii) the budget stay")
    assert quoted(_LONG_ENGLISH) == _LONG_ENGLISH[:_LONG_ENGLISH.index(" stays below")] + "…"
    # No spaces between words: cut at any character, all the room used.
    assert " " not in _LONG_CHINESE
    assert quoted(_LONG_CHINESE) == _LONG_CHINESE[:599] + "…"


@_EVERY_PLACE
@pytest.mark.parametrize("opening", ["The conclusion is DEFER until ", "本报告的结论是暂缓，直到"])
def test_a_passage_of_exactly_the_limit_is_quoted_whole(quoted, opening):
    whole = opening + "x" * (599 - len(opening)) + "."
    assert len(whole) == 600 and quoted(whole) == whole
    longer = opening + "x" * (600 - len(opening)) + "."
    assert len(longer) == 601 and quoted(longer) == longer[:599] + "…"


def test_a_cut_falls_on_a_space_only_near_the_limit_and_leaves_no_mark_before_the_ellipsis():
    shorten = decision_verdict._shorten
    # The word that ends where "…" still fits is kept.
    assert shorten("a" * 599 + " b") == "a" * 599 + "…"
    # The last 60 characters start at the 541st; a space before them is too far back.
    assert shorten("a" * 540 + " " + "b" * 100) == "a" * 540 + "…"
    assert shorten("a" * 539 + " " + "b" * 100) == "a" * 539 + " " + "b" * 59 + "…"
    for mark in (",", ";", ":", " –", " —", " -", "…"):
        assert shorten("a" * 580 + mark + " " + "b" * 40) == "a" * 580 + "…", mark
    for mark in "，；：、…":
        assert shorten("数" * 598 + mark + "据" * 40) == "数" * 598 + "…", mark


def test_the_passage_a_shortened_german_statement_came_from_is_still_found():
    """For German and Korean, conclusion_for_display takes the needle from the
    statement as shown. With a citation after every condition its longest
    stretch can be the last one, and the "…" there is not in the report."""
    conditions = ["ein Modultest über 1000 Stunden vorliegt", "die Ausbeute über 90 % bleibt",
                  "ein Patentgutachten vorliegt", "zwei Lieferanten benannt sind", "die Kosten unter 0,30 EUR/W liegen",
                  "das Bleirecycling belegt ist", "die Garantie versichert ist", "ein Pilotkunde schriftlich zusagt",
                  "die Feuchteprüfung bestanden ist", "die Normprüfung IEC 61215 bestanden ist",
                  "die Finanzierung gesichert ist", "ein Standort feststeht", "die Netzanbindung genehmigt ist",
                  "der unabhängige Prüfbericht zur Langzeitstabilität der Module im Feld vorliegt und geprüft wurde"]
    report = _report("Entscheidung: DEFER, bis "
                     + "; ".join(f"{text} [A{n}]" for n, text in enumerate(conditions, 1)) + ".")
    card = conclusion_for_display(find_verdict(report), report, "German")
    assert card["statement"].endswith("der Module im Feld…")
    assert card["needle"].endswith("der Module im Feld") and card["needle"] in report_for_display(report, "German")


@pytest.mark.parametrize("language, earlier, conclusion", [
    ("English", "Prior wording: Decision: DEFER until validation.", "Decision: DEFER…"),
    ("German", "Frühere Fassung: Entscheidung: DEFER, bis Moduldaten vorliegen und geprüft sind.",
     "Entscheidung: DEFER, bis Moduldaten vorliegen…"),
])
def test_an_ellipsis_the_report_wrote_stays_in_the_needle(language, earlier, conclusion):
    """The page opens the first paragraph that holds the needle. Without the
    report's own "…" that is the earlier one, which only mentions the words."""
    assert conclusion.removesuffix("…") in earlier
    report = _report(earlier, conclusion)
    card = conclusion_for_display(find_verdict(report), report, language)
    assert card["statement"] == card["needle"] == conclusion


def test_the_pdf_card_quotes_the_list_or_says_where_it_is():
    found = find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, _FOUR))
    card = card_text(None, found, "English")
    assert card["items"] == [("1.", "The asset's certified performance is not in the validated evidence [A1]."),
                             ("2.", "Field durability, yield and cost data are absent [A1][M6]."),
                             ("3.", "The patent evidence is snippet-level [P1, P2]."),
                             ("4.", "The market estimates diverge widely [M3][M8].")]
    assert card["listed_note"] is None
    bullets = card_text(None, find_verdict(_report(f"{_CONDITIONS}\n\n- One.\n- Two.")), "English")
    assert [mark for mark, _ in bullets["items"]] == ["•", "•"]
    # A PDF has no press: every entry is on it (#871).
    five = card_text(None, find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, _FOUR + "\n5. Five.")), "English")
    assert five["items"][4] == ("5.", "Five.") and len(five["items"]) == 5 and five["listed_note"] is None
    none = card_text(None, find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, "A paragraph.")), "Simplified Chinese")
    assert none["listed_note"] == "（报告在这里接着写了下去，在报告中查看）"
    many = card_text(None, {**found, "items": [], "listed": 5}, "Simplified Chinese")
    assert many["listed_note"] == "（报告在这里列出了 5 项，在报告中查看）"
    # Entries nested under the quoted ones: the top-level entries, and a sentence that more is there.
    nested = find_verdict(_recommendations(_ALONE + ".", _CONDITIONS, "- Academic:\n  - Abstracts only [A1].\n- Patents."))
    for language, note in (("English", "(The report has more under these 2 points: see them in the report.)"),
                           ("Simplified Chinese", "（报告在这 2 项下还写了更多内容，在报告中查看）")):
        card = card_text(None, nested, language)
        assert (card["items"], card["listed_note"]) == ([("•", "Academic:"), ("•", "Patents.")], note)
    assert card_text(None, find_verdict(_report(_DEFER)), "English")["listed_note"] is None


# ── The seam: the page and the PDF get what the rule found ────────────────

_CONTEXT = DecisionContext(
    asset_description="Two-terminal tandem cell results", target_application="Utility-scale modules",
    decision_owner="Technology transfer office", decision_type="License the technology",
)


@pytest.fixture
def run(monkeypatch, tmp_path):
    """A finished run on disk, in decision-support mode unless told otherwise."""
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", tmp_path)
    runs._registry.clear()

    def make(report=None, *, context=_CONTEXT, done=True, spec=True, run_id="20261118T083403Z-e434f298d40b", language="English"):
        directory = tmp_path / run_id
        directory.mkdir()
        gate = (context or DecisionContext()).gate_snapshot()
        status = {"stage": "Done" if done else "Agent 5", "done": done, "topic": "tandem cells",
                  "output_language": language, "decision_gate": gate}
        if not done:
            status["error"] = "The reviewer did not answer."
        (directory / "status.json").write_text(json.dumps(status), encoding="utf-8")
        if spec:
            RunSpec(topic="tandem cells", decision_context=context).save(directory)
        if report is not None:
            delivered = add_applicability_block(report, decision_gate=gate, output_language=language)
            (directory / "commercialization_report.md").write_text(delivered, encoding="utf-8")
        return run_id, directory

    yield make
    runs._registry.clear()


def test_every_field_the_rule_returns_reaches_the_endpoint(run):
    """response_model drops what it does not declare, silently: a field added
    to find_verdict would be computed, tested here below, and never arrive."""
    report = _report(f"{_DEFER} Revisit after module data [A3].")
    run_id, directory = run(report)
    body = TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()
    assert body["run_id"] == run_id and body["asked"] is True
    assert body["question"] == {"decision_owner": "Technology transfer office",
                                "decision_type": "License the technology"}
    expected = find_verdict((directory / "commercialization_report.md").read_text(encoding="utf-8"))
    assert expected["status"] == "stated"
    assert body["conclusion"] == expected
    assert set(body["conclusion"]) == set(expected)
    for sent, found in zip(body["conclusion"]["statements"], expected["statements"], strict=True):
        assert set(sent) == set(found)

    conflicting = find_verdict(_report(_DEFER, "**Decision:** GO."))
    declared = set(main.RunDecision.model_fields["conclusion"].annotation.__args__[0].model_fields)
    assert set(conflicting) == declared == set(find_verdict(""))


def test_a_report_with_no_stated_conclusion_says_so_and_is_not_left_empty(run):
    run_id, _ = run(_report("The office should wait for module data [A2]."))
    body = TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()
    assert body["asked"] is True
    assert body["conclusion"]["status"] == "not_stated"
    assert body["conclusion"]["verdict"] is None and body["conclusion"]["statements"] == []


@pytest.mark.parametrize("context", [
    None,
    DecisionContext(asset_description="only the asset"),
])
def test_a_run_that_was_not_asked_gets_no_conclusion_whatever_its_report_says(run, context):
    """Orientation and incomplete-context reports are told to give none. One
    that says "DEFER" anyway is not promoted by this endpoint."""
    run_id, _ = run(_report(_DEFER), context=context)
    body = TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()
    assert body == {"run_id": run_id, "asked": False, "question": None, "conclusion": None}


@pytest.mark.parametrize("gate", [
    {"mode": "decision_support", "go_no_go_allowed": False},
    {"mode": "orientation", "go_no_go_allowed": True},
    {"mode": "decision_support"},
])
def test_the_label_and_the_permission_are_both_needed(run, gate):
    """A support label without the permission is not upgraded, and a
    permission the mode does not carry is not honoured: the page's scope line
    reads a gate the same way (renderDecisionApplicability)."""
    run_id, directory = run(_report(_DEFER))
    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    status["decision_gate"] = gate
    (directory / "status.json").write_text(json.dumps(status), encoding="utf-8")
    body = TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()
    assert body["asked"] is False and body["conclusion"] is None and body["question"] is None


def test_a_run_that_did_not_finish_gets_none_from_its_unreviewed_report(run):
    run_id, _ = run(_report(_DEFER), done=False)
    body = TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()
    assert body["asked"] is False and body["conclusion"] is None


def test_an_unreadable_request_costs_the_question_and_not_the_conclusion(run):
    run_id, directory = run(_report(_DEFER), spec=False)
    assert TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()["question"] is None
    (directory / ".run-spec.json").write_text("{not json", encoding="utf-8")
    body = TestClient(main.app).get(f"/api/runs/{run_id}/decision").json()
    assert body["question"] is None and body["conclusion"]["verdict"] == "defer"


def test_the_route_is_its_own_and_answers_like_the_report_it_reads(run):
    client = TestClient(main.app)
    assert client.get("/api/runs/20260101T000000Z-deadbeef/decision").status_code == 404
    run_id, _ = run(None)
    assert client.get(f"/api/runs/{run_id}/decision").status_code == 409
    # Not the artifact route's "Unknown artifact 'decision'".
    paths = [route.path for route in main.app.routes]
    assert paths.index("/api/runs/{run_id}/decision") < paths.index("/api/runs/{run_id}/{artifact}")


# ── The PDF ───────────────────────────────────────────────────────────────

def _pdf_text(path: Path) -> str:
    import fitz  # PyMuPDF, already a dependency of the uploads path

    with fitz.open(path) as document:
        return re.sub(r"\s+", " ", " ".join(page.get_text() for page in document))


def test_the_pdf_of_a_decision_support_run_opens_with_the_same_card(run):
    run_id, directory = run(_report(f"{_DEFER} Revisit after module data [A3]."))
    response = TestClient(main.app).get(f"/api/runs/{run_id}/report.pdf")
    assert response.status_code == 200
    pdf = directory / "commercialization_report.pdf"
    assert pdf_export.pdf_carries_decision_card(pdf)
    text = _pdf_text(pdf)
    card_at = text.index("Decision conclusion")
    # Under the scope paragraph, above the report's first section.
    assert text.index("Scope of this assessment") < card_at < text.index("Executive Summary")
    card = text[card_at:text.index("Executive Summary")]
    assert "Decision owner: Technology transfer office" in card
    assert "Decision to make: License the technology" in card
    assert "DEFER" in card and "the actor-specific conclusion is DEFER because" in card
    assert "Revisit after module data" in card


def test_the_pdf_card_breaks_the_line_after_a_conclusion_line_with_no_stop(run):
    """The PDF draws the card from card_text, whose passage carries a line
    break where the conclusion line had no stop; drawn as text, that break
    collapses to a space and the PDF reads "Conclusion: DEFER Evidence ..."."""
    run_id, directory = run(_recommendations(_ALONE, _REASONS))
    assert TestClient(main.app).get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    import fitz

    with fitz.open(directory / "commercialization_report.pdf") as document:
        lines = [line.strip() for line in document[0].get_text().splitlines()]
    # The card only: the report below it has the same two paragraphs as lines of their own.
    card = lines[lines.index("Decision conclusion"):]
    card = card[:next(index for index, line in enumerate(card) if line.startswith("Stated in the report"))]
    at = next(index for index, line in enumerate(card) if line.endswith("Conclusion: DEFER"))
    assert card[at].startswith("The report says:")
    assert card[at + 1].startswith("Evidence conditions behind the conclusion:")


def test_the_pdf_card_carries_the_list_its_passage_introduces(run):
    run_id, directory = run(_recommendations(_ALONE + ".", _CONDITIONS, _FOUR))
    assert TestClient(main.app).get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    text = _pdf_text(directory / "commercialization_report.pdf")
    card = text[text.index("Decision conclusion"):text.index("Stated in the report")]
    assert "based on four evidence conditions [A1][A3]:”" in card
    assert "1. The asset's certified performance is not in the validated evidence [A1]." in card
    assert "4. The market estimates diverge widely [M3][M8]." in card


def test_numbered_points_reach_the_endpoint_and_the_pdf_card(run):
    run_id, directory = run(_report("Conclusion: DEFER. The conditions are as follows. (1) No field data. "
                                    "(2) No price. [A1], [P2] (3) No patent. Later work may change this."))
    client = TestClient(main.app)
    conclusion = client.get(f"/api/runs/{run_id}/decision").json()["conclusion"]
    assert conclusion["items"] == ["No field data.", "No price. [A1], [P2]", "No patent."]
    assert client.get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    text = _pdf_text(directory / "commercialization_report.pdf")
    # The card only: the report below it has every point too.
    card = text[text.index("Decision conclusion"):text.index("Stated in the report")]
    assert "1. No field data. 2. No price. [A1], [P2] 3. No patent." in card
    assert "Later work" not in card


_PILOT_CONTEXT = DecisionContext(
    asset_description="冷链物流保温箱用相变储能材料", target_application="医药与生鲜冷链运输中的可循环保温箱",
    decision_owner="企业研发负责人", decision_type="是否启动试点",
)


def test_the_page_the_comparison_and_the_pdf_of_the_deepseek_run_all_say_defer(run):
    """The page and the comparison read GET /decision (result.js, compare.js);
    the PDF draws the card from the same answer. Production served
    "not_stated" for this report to all three."""
    run_id, directory = run(_pilot_report(), context=_PILOT_CONTEXT, language="Simplified Chinese")
    client = TestClient(main.app)
    body = client.get(f"/api/runs/{run_id}/decision").json()
    assert body["question"] == {"decision_owner": "企业研发负责人", "decision_type": "是否启动试点"}
    assert (body["conclusion"]["status"], body["conclusion"]["verdict"]) == ("stated", "defer")
    assert "本报告给出 DEFER（暂缓） 结论" in body["conclusion"]["statement"]
    assert client.get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    text = _pdf_text(directory / "commercialization_report.pdf")
    card = text[text.index("决策结论"):text.index("出自报告")]
    assert "没有在报告中找到明确结论" not in text
    assert "暂缓" in card and "本报告给出 DEFER（暂缓） 结论" in card.replace("　", " ")


def test_the_pdf_says_when_the_report_states_no_conclusion(run):
    run_id, directory = run(_report("The office should wait for module data [A2]."))
    assert TestClient(main.app).get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    text = _pdf_text(directory / "commercialization_report.pdf")
    assert "No clear conclusion was found in the report" in text
    assert "found none it could read" in text


def test_a_pdf_cached_before_the_card_existed_is_built_once_more_and_then_kept(run):
    """pdf_cache_complete alone called the old file good, so the run whose
    reader went looking for the conclusion would have kept a PDF without it."""
    run_id, directory = run(_report(_DEFER))
    old = pdf_export._generate_pdf(_report(_DEFER), directory)
    assert pdf_export.pdf_cache_complete(old) and not pdf_export.pdf_carries_decision_card(old)
    client = TestClient(main.app)
    assert client.get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    assert pdf_export.pdf_carries_decision_card(old)
    built = old.read_bytes()
    from unittest.mock import patch

    with patch.object(pdf_export, "_generate_pdf", wraps=pdf_export._generate_pdf) as render:
        assert client.get(f"/api/runs/{run_id}/report.pdf").content == built
    render.assert_not_called()


def test_a_run_that_was_not_asked_keeps_the_pdf_it_always_had(run):
    run_id, directory = run(_report(_DEFER), context=None)
    assert TestClient(main.app).get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    pdf = directory / "commercialization_report.pdf"
    assert not pdf_export.pdf_carries_decision_card(pdf)
    assert "Decision conclusion" not in _pdf_text(pdf)


def test_the_card_is_cut_in_where_the_displayed_report_is_whole():
    """display_parts splits what report_for_display returns and changes nothing in it."""
    gate = _CONTEXT.gate_snapshot()
    for language, body in (("English", _report(_DEFER)), ("Simplified Chinese", "# 报告\n\n## 执行摘要\n\n正文 [A1]。\n")):
        delivered = add_applicability_block(body, decision_gate=gate, output_language=language)
        head, rest = display_parts(delivered)
        assert head + rest == report_for_display(delivered)
        assert head.rstrip().endswith(("proposals.", "建议。")) and rest.lstrip().startswith("## ")
    # No delivered paragraph: after the title, or nothing.
    assert display_parts("# Title\n\nBody.\n") == ("# Title\n", "\nBody.\n")
    assert display_parts("Body only.\n") == ("", "Body only.\n")
    for legacy in ("# T\n## References\n\n*x*\n", ""):
        head, rest = display_parts(legacy)
        assert head + rest == report_for_display(legacy)


def test_a_chinese_report_gets_the_card_in_chinese_and_other_languages_in_english():
    stated = find_verdict(_report(_DEFER))
    question = {"decision_owner": "技术转移办公室", "decision_type": "是否许可这项技术"}
    zh = card_text(question, stated, "Simplified Chinese")
    assert zh["title"] == "决策结论" and zh["headline"] == "暂缓" and zh["tone"] == "defer"
    assert zh["asked"] == ["决策负责人：技术转移办公室", "待作决策：是否许可这项技术"]
    assert zh["where"] == "出自报告“Executive Summary”一节。"
    assert card_text(None, stated, "Japanese")["title"] == "Decision conclusion"
    assert card_text(None, stated, "English")["asked"] == []
    # Chinese sentences follow one another without a space; English ones with one.
    chinese = find_verdict(_report("决策结论为暂缓许可，证据不足 [A2]。待取得户外数据后重新评估 [A3]。"))
    assert card_text(question, chinese, "Simplified Chinese")["quotes"] == [
        ("报告原文：", "决策结论为暂缓许可，证据不足 [A2]。待取得户外数据后重新评估 [A3]。")]
    english = find_verdict(_report(f"{_DEFER} Revisit after module data [A3]."))
    assert card_text(None, english, "English")["quotes"] == [("The report says:", f"{_DEFER} Revisit after module data [A3].")]
    none = card_text(question, find_verdict(""), "Simplified Chinese")
    assert none["headline"] == "没有在报告中找到明确结论" and none["quotes"] == [] and none["where"] is None
    assert "这张卡会查找把 GO、NO-GO 或暂缓写成结论的句子，但没有找到能识别的。" in none["detail"]
    none_en = card_text(question, find_verdict(""), "English")
    assert none_en["headline"] == "No clear conclusion was found in the report"
    assert "found none it could read" in none_en["detail"]
    none_tc = card_text(question, find_verdict(""), "Traditional Chinese")
    assert none_tc["headline"] == "沒有在報告中找到明確結論"
    assert "這張卡片會尋找把 GO、NO-GO 或暫緩寫成結論的句子，但沒有找到能辨識的。" in none_tc["detail"]
    both = card_text(None, find_verdict(_report(_DEFER, "**Decision:** GO.")), "English")
    assert both["tone"] == "conflicting"
    assert [lead for lead, _ in both["quotes"]] == ["DEFER, in “Executive Summary”:", "GO, in “Executive Summary”:"]


def test_the_pdf_card_names_no_section_for_a_conclusion_above_the_first_heading():
    """The page's card has the same words (tests/test_web_result_readability.py)."""
    found = find_verdict("I think the conclusion is GO for a pilot.\n\n" + _report(_DEFER))
    for language, leads in (("English", ["GO:", "DEFER, in “Executive Summary”:"]),
                            ("Simplified Chinese", ["GO：", "暂缓，出自“Executive Summary”："])):
        assert [lead for lead, _ in card_text(None, found, language)["quotes"]] == leads


# ── Notes a writer left above the title ───────────────────────────────────

_NOTED = {
    "English": ("# Academic Commercialization Assessment: Solar paint\n\n"
                "## Executive Summary\n\nA pilot coating reached 5 percent efficiency [A1].\n\n"
                "## 5. Commercialization Opportunities & Recommendations\n\n**Conclusion: DEFER.**\n",
                "**Scope of this assessment:** ", "5. Commercialization Opportunities & Recommendations"),
    "Simplified Chinese": ("# 学术成果商业化评估：光伏涂料\n\n"
                           "## 执行摘要\n\n中试涂层的效率达到 5% [A1]。\n\n"
                           "## 5. 商业化机遇与建议\n\n**结论：DEFER。**\n",
                           "**评估范围：**", "5. 商业化机遇与建议"),
}


@pytest.mark.parametrize("language, quotes_title, newline", [
    ("English", False, "\n"), ("English", True, "\r\n"),
    ("Simplified Chinese", False, "\r\n"), ("Simplified Chinese", True, "\n"),
])
def test_notes_saved_before_the_title_reach_no_reader(run, language, quotes_title, newline):
    """The worker cuts them since #1151. A report saved earlier has them under
    the scope paragraph, and its card said GO, from the notes, and DEFER."""
    report, scope_label, section = _NOTED[language]
    title = report.split("\n", 1)[0]
    lines = ["Let me plan the report.", "I think the conclusion is GO for a pilot.", "Now I start."]
    if quotes_title:
        lines.insert(2, f'The title must read "{title}" exactly.')
    notes = "\n\n".join(lines)
    run_id, directory = run(notes + report, language=language)
    path = directory / "commercialization_report.md"
    saved = path.read_text(encoding="utf-8")
    assert saved.index(notes) > 0 and find_verdict(saved)["status"] == "conflicting"
    path.write_bytes(saved.replace("\n", newline).encode("utf-8"))
    before = path.read_bytes()
    # An export made before the notes were left out, which the cache would keep.
    pdf = directory / "commercialization_report.pdf"
    pdf.write_bytes(b"%PDF-1.4 /Keywords (report-display:v21 decision-card:v1) old pages\n%%EOF")

    client = TestClient(main.app)
    clean = saved.replace(notes, "", 1)
    for view in ({}, {"view": "saved"}):
        assert client.get(f"/api/runs/{run_id}/report", params=view).content == (
            clean.replace("\n", newline).encode("utf-8"))
    shown = client.get(f"/api/runs/{run_id}/report", params={"view": "display"}).text
    assert shown == report_for_display(clean, language)
    scope, rest = shown.split("\n\n", 1)
    assert scope.startswith(scope_label) and rest.startswith(title + "\n")
    conclusion = client.get(f"/api/runs/{run_id}/decision").json()["conclusion"]
    assert (conclusion["status"], conclusion["verdict"], conclusion["section"]) == ("stated", "defer", section)
    assert client.get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    text = _pdf_text(pdf)
    assert title.lstrip("# ") in text and section in text
    for line in ("Let me plan", "GO for a pilot", "The title must read", "Now I start"):
        assert line not in text
    assert path.read_bytes() == before


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("opening", ["", "## Introduction\n\nNotes of a kind.\n\n"])
def test_a_report_with_nothing_to_leave_out_is_read_as_before(run, opening, newline):
    """No notes, or a heading before the title, which could be the report's own."""
    run_id, directory = run(opening + _NOTED["English"][0])
    path = directory / "commercialization_report.md"
    saved = path.read_text(encoding="utf-8")
    path.write_bytes(saved.replace("\n", newline).encode("utf-8"))
    before = path.read_bytes()
    client = TestClient(main.app)
    assert client.get(f"/api/runs/{run_id}/report", params={"view": "saved"}).content == before
    shown = client.get(f"/api/runs/{run_id}/report", params={"view": "display"}).text
    assert shown == report_for_display(saved, "English")
    assert client.get(f"/api/runs/{run_id}/decision").json()["conclusion"] == find_verdict(saved)
    assert client.get(f"/api/runs/{run_id}/report.pdf").status_code == 200
    text = _pdf_text(directory / "commercialization_report.pdf")
    assert ("Notes of a kind." in text) is bool(opening) and "Solar paint" in text
    assert path.read_bytes() == before


# ── The words ─────────────────────────────────────────────────────────────

_SHARED = {  # the PDF's key -> the page's
    "title": "verdict_title", "owner": "verdict_owner", "decision": "verdict_decision",
    "go": "verdict_go", "conditional_go": "verdict_conditional_go", "defer": "verdict_defer",
    "no_go": "verdict_no_go", "says": "verdict_says", "where": "verdict_where",
    "not_stated": "verdict_not_stated", "not_stated_detail": "verdict_not_stated_detail",
    "conflicting": "verdict_conflicting", "conflicting_detail": "verdict_conflicting_detail",
    "in_section": "verdict_in_section", "note": "verdict_note",
    "listed": "verdict_listed", "continues": "verdict_continues", "nested": "verdict_nested",
}


def test_the_pdf_and_the_page_say_the_card_in_the_same_words():
    """Two copies, because the PDF is in the report's language and the page in
    the reader's. A sentence changed in one and not the other fails here."""
    assert set(_SHARED) == set(decision_verdict._CARD_COPY["English"]) == set(decision_verdict._CARD_COPY["Simplified Chinese"])
    for key, page_key in _SHARED.items():
        said = re.findall(rf'^    {page_key}: (".*"),$', _STRINGS, re.MULTILINE)
        assert len(said) == 2, page_key
        english, chinese = (json.loads(text) for text in said)
        assert decision_verdict._CARD_COPY["English"][key] == english, key
        assert decision_verdict._CARD_COPY["Simplified Chinese"][key] == chinese, key


def test_every_string_the_card_and_the_comparison_rows_use_exists_in_both_languages():
    result = (_ROOT / "web" / "static" / "js" / "result.js").read_text(encoding="utf-8")
    compare = (_ROOT / "web" / "static" / "js" / "compare.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'"((?:verdict|compare_context|compare_verdict)_[a-z_]+)"', result + compare))
    keys |= {f"verdict_{code}" for code in decision_verdict.VERDICTS}
    assert {"verdict_title", "verdict_unread", "compare_context_orientation", "compare_verdict_not_asked"} <= keys
    for key in sorted(keys):
        assert _STRINGS.count(f"    {key}: ") == 2, key


def test_the_audit_counts_modes_lines_and_what_the_rule_finds(tmp_path, capsys):
    """scripts/audits/decision_conclusion_audit.py is what the result document's
    figures come from; it reads the same function the page does."""
    from scripts.audits import decision_conclusion_audit as audit

    def saved(name, text, gate=None):
        directory = tmp_path / "batch" / name
        directory.mkdir(parents=True)
        (directory / "commercialization_report.md").write_text(text, encoding="utf-8")
        if gate is not None:
            (directory / "status.json").write_text(json.dumps({"decision_gate": gate}), encoding="utf-8")

    saved("orientation", _report("Actor-specific GO/NO_GO is not assessed.", "GO's forecast CAGR is high [M7]."),
          DecisionContext().gate_snapshot())
    saved("cli", _report("**GO/NO_GO Statement:**", "由于处于导向模式，不给出 GO/NO_GO 结论。"))
    saved("asked", _report(_DEFER), _CONTEXT.gate_snapshot())
    found = audit.audit(tmp_path)
    assert found["reports"] == 3
    assert found["modes"] == {"orientation": 1, "not recorded": 1, "decision_support": 1}
    assert found["lines"] == 5
    assert found["kinds"] == {"none assessed": 2, "a name": 1, "other": 2}
    assert [line for _, line in found["rest"]] == [_DEFER, "**GO/NO_GO Statement:**"]  # runs in name order
    assert found["rule"] == {"not_stated": 2, "stated": 1}
    assert [(item["mode"], item["verdict"]) for item in found["statements"]] == [("decision_support", "defer")]
    assert audit.main([str(tmp_path), "--lines"]) == 0
    printed = capsys.readouterr().out
    assert "3 reports" in printed and "5 lines use GO, NO_GO or DEFER" in printed
    assert "FOUND in a decision_support report" in printed


def test_decision_conclusion_audit_exits_2_when_root_is_not_a_directory(tmp_path, capsys):
    from scripts.audits import decision_conclusion_audit as audit

    missing = tmp_path / "missing"
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")

    for target in (missing, file_path):
        assert audit.main([str(target)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert f"not a directory: {target}" in captured.err


def test_the_scores_and_the_applicability_rule_are_not_touched_by_reading_the_conclusion():
    source = (_ROOT / "src" / "academic_agent" / "decision_verdict.py").read_text(encoding="utf-8")
    imports = re.findall(r"^(?:from|import) (\S+)", source, re.MULTILINE)
    assert sorted(imports) == ["__future__", "academic_agent.report_applicability", "re", "typing"]
    assert "os.environ" not in source and "open(" not in source


def test_the_quick_pick_table_is_i18n_js_s_labels():
    """#1029: the server's copy of the eight quick-pick labels. A label changed
    in i18n.js and not here (or a pick added there) fails here."""
    PICK_LABELS = decision_verdict.PICK_LABELS

    keys = set(re.findall(r"^    (decision_(?:owner|type)_pick_[a-z]+): ", _STRINGS, re.MULTILINE))
    table = {key: labels for picks in PICK_LABELS.values() for key, labels in picks.items()}
    assert keys == set(table) and len(keys) == 8
    for key, (english, chinese) in table.items():
        said = re.findall(rf'^    {key}: (".*"),$', _STRINGS, re.MULTILINE)
        assert [json.loads(text) for text in said] == [english, chinese], key
        assert key.startswith("decision_owner_pick_") == (key in PICK_LABELS["decision_owner"]), key
    # The page's list of the picks names the same keys.
    result = (_ROOT / "web" / "static" / "js" / "result.js").read_text(encoding="utf-8")
    assert set(re.findall(r'"(decision_(?:owner|type)_pick_[a-z]+)"', result)) == keys


def test_the_card_gives_a_quick_pick_in_the_report_s_language():
    """#1029: an English report asked by a reader of the Chinese page quoted
    "技术转移办公室" as the decision owner. A pick's label is given in the
    report's language; text the reader typed stays as typed."""
    conclusion = {"status": "not_stated"}
    chinese_picks = {"decision_owner": "技术转移办公室", "decision_type": " 是否许可这项技术 "}
    assert card_text(chinese_picks, conclusion, "English")["asked"] == [
        "Decision owner: Technology transfer office", "Decision to make: License the technology"]
    assert card_text({"decision_owner": "Investor"}, conclusion, "Simplified Chinese")["asked"] == ["决策负责人：投资人"]
    typed = {"decision_owner": "技术转移办公室（专利组）", "decision_type": "License the technology"}
    assert card_text(typed, conclusion, "English")["asked"] == [
        "Decision owner: 技术转移办公室（专利组）", "Decision to make: License the technology"]
    # A decision pick in the owner field is not a pick of that field; a report
    # in neither English nor Chinese gets the English label for a Chinese pick,
    # while Traditional Chinese and an unknown language keep the Chinese label.
    assert card_text({"decision_owner": "是否投资"}, conclusion, "English")["asked"] == ["Decision owner: 是否投资"]
    assert card_text(chinese_picks, conclusion, "Japanese")["asked"][0] == "Decision owner: Technology transfer office"
    assert decision_verdict.pick_in("decision_owner", "创业者", "Korean") == "Startup founder"
    assert decision_verdict.pick_in("decision_owner", "创业者", "Traditional Chinese") == "创业者"
    assert decision_verdict.pick_in("decision_owner", "创业者", None) == "创业者"
    # The PDF's context line says the same.
    from academic_agent import report_summary

    block = report_summary.summary(state="completed", scores={"overall_score": 61.0}, sources=None,
                                   mode="decision_support", question=chinese_picks, markdown="", language="English")
    assert block["context"][2] == ["Decision owner: Technology transfer office",
                                   "Decision to make: License the technology"]
