"""Tests for the scoring guardrail — the last line of defence on the scorecard.

This is the component that makes the numbers trustworthy:

  * source IDs cited by the scorer must actually exist, or the scorecard would
    claim provenance it does not have;
  * overall_score is recomputed from the dimension scores rather than trusted,
    because an LLM adding five weighted terms is a coin flip;
  * the ×10 integer scale the model writes in is normalised on the way out.

All of it runs silently — a wrong score looks exactly like a right one — which
is why it needs tests rather than eyeballing.
"""

from __future__ import annotations

import json
import unittest

from academic_agent.evidence import _WEIGHT_PROFILES, make_scoring_guardrail


class _Output:
    """Stand-in for crewai's TaskOutput."""

    def __init__(self, raw: str):
        self.raw = raw
        self.pydantic = None


def _score_payload(**overrides) -> dict:
    """A valid scorecard as the LLM would emit it (×10 integer scale)."""
    payload = {
        "trl_score": 60,                 # → 6.0
        "trl_rationale": "Pilot line demonstrated at industrial scale in 2024.",
        "trl_source_ids": ["A1"],
        "mrl_score": 50,                 # → 5.0
        "mrl_rationale": "Manufacturing validated on a pre-production line.",
        "mrl_source_ids": ["A1"],
        "patent_strength": 30,           # → 3.0
        "patent_rationale": "Several holders but clear white space remains.",
        "patent_source_ids": ["P1"],
        "market_accessibility": 40,      # → 4.0
        "market_rationale": "Multiple vendors ship commercial product today.",
        "market_source_ids": ["M1"],
        "evidence_confidence": 40,       # → 4.0
        "evidence_rationale": "Independent confirmation across three domains.",
        "evidence_source_ids": ["A1", "P1", "M1"],
        "overall_score": 0,              # scorer always writes 0; formula fills it
        "scoring_rationale": "Balanced profile with solid commercial traction.",
        "key_risks": ["Supply chain concentration in a single region."],
        "key_opportunities": ["Regulatory tailwinds in the EU from 2026."],
    }
    payload.update(overrides)
    return payload


def _run(guardrail, **overrides):
    """Run the guardrail and return (ok, parsed_dict_or_message)."""
    ok, result = guardrail(_Output(json.dumps(_score_payload(**overrides))))
    return (ok, json.loads(result.raw)) if ok else (ok, result)


_KNOWN = frozenset({"A1", "A2", "P1", "M1"})


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

class SchemaValidationTests(unittest.TestCase):

    def test_valid_payload_accepted(self):
        ok, _ = _run(make_scoring_guardrail())
        self.assertTrue(ok)

    def test_malformed_json_rejected_with_guidance(self):
        ok, msg = make_scoring_guardrail()(_Output("not json at all"))
        self.assertFalse(ok)
        self.assertIn("JSON", msg)

    def test_markdown_fenced_json_rejected(self):
        """A fenced block is the most common way the scorer breaks the contract."""
        fenced = "```json\n" + json.dumps(_score_payload()) + "\n```"
        ok, msg = make_scoring_guardrail()(_Output(fenced))
        self.assertFalse(ok)
        self.assertIn("fences", msg.lower())

    def test_out_of_range_score_rejected(self):
        ok, msg = _run(make_scoring_guardrail(), trl_score=999)
        self.assertFalse(ok)
        self.assertIn("Validation error", msg)

    def test_missing_required_field_rejected(self):
        payload = _score_payload()
        del payload["trl_rationale"]
        ok, msg = make_scoring_guardrail()(_Output(json.dumps(payload)))
        self.assertFalse(ok)


# ---------------------------------------------------------------------------
# Hallucinated source IDs
# ---------------------------------------------------------------------------

class SourceIdValidationTests(unittest.TestCase):

    def test_known_ids_accepted(self):
        ok, _ = _run(make_scoring_guardrail(known_source_ids=_KNOWN))
        self.assertTrue(ok)

    def test_invented_id_rejected(self):
        """A citation to A9 when the pool ends at A2 is a fabricated provenance."""
        ok, msg = _run(make_scoring_guardrail(known_source_ids=_KNOWN),
                       trl_source_ids=["A9"])
        self.assertFalse(ok)
        self.assertIn("A9", msg)

    def test_rejection_message_lists_valid_ids(self):
        """The retry prompt has to tell the model what it may cite."""
        ok, msg = _run(make_scoring_guardrail(known_source_ids=_KNOWN),
                       market_source_ids=["M7"])
        self.assertFalse(ok)
        self.assertIn("A1", msg)

    def test_malformed_id_rejected(self):
        ok, msg = _run(make_scoring_guardrail(known_source_ids=_KNOWN),
                       patent_source_ids=["patent-1"])
        self.assertFalse(ok)
        self.assertIn("invalid source IDs", msg)

    def test_lowercase_id_rejected(self):
        ok, _ = _run(make_scoring_guardrail(known_source_ids=_KNOWN),
                     trl_source_ids=["a1"])
        self.assertFalse(ok)

    def test_every_id_field_is_checked(self):
        fields = ("trl_source_ids", "mrl_source_ids", "patent_source_ids",
                  "market_source_ids", "evidence_source_ids")
        for field in fields:
            with self.subTest(field=field):
                ok, _ = _run(make_scoring_guardrail(known_source_ids=_KNOWN),
                             **{field: ["Z9"]})
                self.assertFalse(ok)

    def test_ids_not_checked_when_pool_unknown(self):
        """Without a source pool, format is all that can be verified."""
        ok, _ = _run(make_scoring_guardrail(), trl_source_ids=["A99"])
        self.assertTrue(ok)


# ---------------------------------------------------------------------------
# Score normalisation and formula
# ---------------------------------------------------------------------------

class ScoreNormalisationTests(unittest.TestCase):

    def test_integer_scale_divided_by_ten(self):
        _, out = _run(make_scoring_guardrail())
        self.assertEqual(out["trl_score"], 6.0)
        self.assertEqual(out["mrl_score"], 5.0)
        self.assertEqual(out["patent_strength"], 3.0)
        self.assertEqual(out["market_accessibility"], 4.0)

    def test_trl_label_derived_from_score(self):
        _, out = _run(make_scoring_guardrail())
        self.assertTrue(out["trl_label"])

    def test_overall_recomputed_not_trusted(self):
        """The scorer writes 0; the guardrail must fill in the real number."""
        _, out = _run(make_scoring_guardrail(), overall_score=0)
        self.assertGreater(out["overall_score"], 0)

    def test_wrong_overall_is_overwritten(self):
        _, out = _run(make_scoring_guardrail(), overall_score=99.9)
        self.assertNotEqual(out["overall_score"], 99.9)
        self.assertTrue(out["auto_corrected"])

    def test_conflicting_model_authored_score_band_is_removed(self):
        """A corrected total must not sit beside prose assigning another band.

        These dimensions reproduce the 71.3 total seen in the Chinese
        production run while its rationale still called the score 55–70.
        """
        _, out = _run(
            make_scoring_guardrail(),
            trl_score=65,
            mrl_score=61,
            patent_strength=36,
            market_accessibility=41,
            evidence_confidence=23,
            scoring_rationale=(
                "综合评分位于 55-70 区间，表明该技术已经具备较强的商业化潜力。"
            ),
        )
        self.assertEqual(out["overall_score"], 71.3)
        self.assertNotIn("55-70", out["scoring_rationale"])
        self.assertIn("71.3", out["scoring_rationale"])
        self.assertIn("冲突分数区间已移除", out["scoring_rationale"])

    def test_negated_band_comparison_is_preserved(self):
        """Rule-out language names a band without assigning it to the score."""
        rationale = (
            "The overall score falls below the 70-80 band and aligns with the "
            "60-70 range because evidence remains mixed."
        )
        _, out = _run(
            make_scoring_guardrail(),
            scoring_rationale=rationale,
        )
        self.assertEqual(out["scoring_rationale"], rationale)

    def test_percentage_range_is_not_treated_as_a_score_band(self):
        rationale = (
            "Market readiness remains uncertain because estimates assume a "
            "55-70% adoption rate."
        )
        _, out = _run(
            make_scoring_guardrail(),
            scoring_rationale=rationale,
        )
        self.assertEqual(out["scoring_rationale"], rationale)

    def test_formula_matches_industrial_weights(self):
        w = _WEIGHT_PROFILES["industrial"]
        expected = round(
            (4.0 / 5) * w["market"] + (6.0 / 9) * w["trl"] + (5.0 / 10) * w["mrl"]
            + (3.0 / 5) * w["patent"] + (4.0 / 5) * w["evidence"], 1
        )
        _, out = _run(make_scoring_guardrail("industrial"))
        self.assertEqual(out["overall_score"], expected)

    def test_profile_changes_the_result(self):
        """Same dimensions, different domain → different overall score."""
        _, industrial = _run(make_scoring_guardrail("industrial"))
        _, biomedical = _run(make_scoring_guardrail("biomedical"))
        self.assertNotEqual(industrial["overall_score"], biomedical["overall_score"])

    def test_every_profile_produces_a_valid_score(self):
        for profile in _WEIGHT_PROFILES:
            with self.subTest(profile=profile):
                _, out = _run(make_scoring_guardrail(profile))
                self.assertGreaterEqual(out["overall_score"], 0)
                self.assertLessEqual(out["overall_score"], 100)

    def test_unknown_profile_falls_back_to_industrial(self):
        _, unknown = _run(make_scoring_guardrail("no_such_profile"))
        _, industrial = _run(make_scoring_guardrail("industrial"))
        self.assertEqual(unknown["overall_score"], industrial["overall_score"])

    def test_formula_string_records_the_profile(self):
        _, out = _run(make_scoring_guardrail("biomedical"))
        self.assertIn("biomedical", out["score_formula"])

    def test_max_scores_approach_one_hundred(self):
        _, out = _run(make_scoring_guardrail(), trl_score=90, mrl_score=100,
                      patent_strength=50, market_accessibility=50,
                      evidence_confidence=50)
        self.assertAlmostEqual(out["overall_score"], 100.0, places=1)

    def test_min_scores_stay_low(self):
        _, out = _run(make_scoring_guardrail(), trl_score=10, mrl_score=10,
                      patent_strength=10, market_accessibility=10,
                      evidence_confidence=10)
        self.assertLess(out["overall_score"], 25)


# ---------------------------------------------------------------------------
# User-facing score narrative integrity
# ---------------------------------------------------------------------------

class ScoreNarrativeIntegrityTests(unittest.TestCase):
    """Structured scores and their prose must use the same displayed scale."""

    def test_raw_x10_score_mention_is_normalized_with_the_field(self):
        _, out = _run(
            make_scoring_guardrail(),
            patent_rationale=(
                "The patent rating is 30 out of 50 based on the retrieved P1 record."
            ),
        )
        self.assertIn("rating is 3 out of 5", out["patent_rationale"])
        self.assertNotIn("30 out of 50", out["patent_rationale"])

    def test_chinese_raw_ratio_is_normalized(self):
        _, out = _run(
            make_scoring_guardrail(),
            patent_rationale="专利强度评分为30/50，依据为已检索并验证的 P1 专利记录。",
        )
        self.assertIn("评分为3/5", out["patent_rationale"])

    def test_dates_percentages_and_unlabelled_numbers_are_untouched(self):
        rationale = (
            "In 2025, 30% of the sampled filings used 30 claims in one family."
        )
        _, out = _run(
            make_scoring_guardrail(),
            patent_rationale=rationale,
        )
        self.assertEqual(out["patent_rationale"], rationale)

    def test_internal_calibration_anchor_sentence_is_not_delivered(self):
        _, out = _run(
            make_scoring_guardrail(),
            scoring_rationale=(
                "Evidence from A1 and M1 supports the displayed readiness result. "
                "The calibration anchor for PEM electrolysers (TRL 7, MRL 6) "
                "was used to place it on the scale."
            ),
        )
        self.assertIn("A1 and M1", out["scoring_rationale"])
        self.assertNotIn("PEM electrolysers", out["scoring_rationale"])
        self.assertNotIn("calibration anchor", out["scoring_rationale"])

    def test_anchor_only_rationale_gets_a_neutral_nonempty_explanation(self):
        _, out = _run(
            make_scoring_guardrail(),
            scoring_rationale=(
                "The calibration anchor for PEM electrolysers (TRL 7, MRL 6) "
                "sets the reference point."
            ),
        )
        self.assertIn("displayed dimension scores", out["scoring_rationale"])
        self.assertNotIn("PEM", out["scoring_rationale"])

    def test_nonempty_patent_registry_cannot_be_described_as_empty(self):
        ok, message = _run(
            make_scoring_guardrail(known_source_ids=_KNOWN),
            patent_rationale=(
                "No patent records were retrieved, so the patent registry is empty."
            ),
        )
        self.assertFalse(ok)
        self.assertIn("P-prefixed sources exist", message)

    def test_empty_patent_registry_may_be_reported_when_no_patents_exist(self):
        ok, _out = _run(
            make_scoring_guardrail(
                known_source_ids=frozenset({"A1", "M1"})
            ),
            patent_rationale=(
                "No patent records were retrieved from the bounded public search."
            ),
            patent_source_ids=[],
            evidence_source_ids=["A1", "M1"],
        )
        self.assertTrue(ok)

    def test_first_mover_patent_claim_is_rejected(self):
        ok, message = _run(
            make_scoring_guardrail(known_source_ids=_KNOWN),
            key_opportunities=[
                "The results establish a first-mover patent opportunity."
            ],
        )
        self.assertFalse(ok)
        self.assertIn("first-mover", message)



    def test_bounded_patent_gap_and_fto_caveat_are_allowed(self):
        ok, _out = _run(
            make_scoring_guardrail(known_source_ids=_KNOWN),
            patent_rationale=(
                "The bounded search did not identify competing patents and "
                "cannot establish clear freedom-to-operate without claims review."
            ),
        )
        self.assertTrue(ok)

    def test_positive_freedom_to_operate_claim_is_rejected(self):
        ok, message = _run(
            make_scoring_guardrail(known_source_ids=_KNOWN),
            patent_rationale=(
                "The results confirm clear freedom-to-operate for deployment."
            ),
        )
        self.assertFalse(ok)
        self.assertIn("freedom to operate", message.lower())
# ---------------------------------------------------------------------------
# Evidence-confidence floor
# ---------------------------------------------------------------------------

class _Source:
    def __init__(self, tier: str):
        self.credibility_tier = tier


class EvidenceFloorTests(unittest.TestCase):
    """A solid source pool sets a floor under evidence_confidence.

    Without it the scorer sometimes reports low confidence despite every
    source being high-credibility, which drags the overall score down for no
    evidential reason.
    """

    def test_all_high_tier_lifts_low_confidence(self):
        sources = [_Source("high")] * 4
        _, out = _run(make_scoring_guardrail(all_sources=sources),
                      evidence_confidence=10)
        self.assertEqual(out["evidence_confidence"], 3.0)      # floor 30 → 3.0

    def test_all_low_tier_gives_minimum_floor(self):
        sources = [_Source("low")] * 4
        _, out = _run(make_scoring_guardrail(all_sources=sources),
                      evidence_confidence=10)
        self.assertEqual(out["evidence_confidence"], 1.0)      # floor 10 → 1.0

    def test_mixed_pool_gives_intermediate_floor(self):
        sources = [_Source("high"), _Source("high"), _Source("low"), _Source("low")]
        _, out = _run(make_scoring_guardrail(all_sources=sources),
                      evidence_confidence=10)
        self.assertEqual(out["evidence_confidence"], 2.0)      # 10 + 0.5*20 = 20

    def test_floor_does_not_lower_a_higher_score(self):
        """The floor only lifts — a confident scorer is not second-guessed."""
        sources = [_Source("low")] * 4
        _, out = _run(make_scoring_guardrail(all_sources=sources),
                      evidence_confidence=45)
        self.assertEqual(out["evidence_confidence"], 4.5)

    def test_no_floor_without_a_source_pool(self):
        _, out = _run(make_scoring_guardrail(), evidence_confidence=10)
        self.assertEqual(out["evidence_confidence"], 1.0)


# ---------------------------------------------------------------------------
# Market variance cap
# ---------------------------------------------------------------------------

def _market_task(*claims: str):
    """Build a market task whose findings carry the given size estimates.

    The extractor reads task.output.pydantic as an EvidenceReport, so a plain
    text stub would silently yield no figures and make these tests vacuous.
    """
    from academic_agent.evidence import EvidenceFinding, EvidenceReport

    report = EvidenceReport(
        topic="solid state batteries",
        scope_summary="Market sizing across published analyst estimates.",
        search_queries=["solid state battery market size"],
        findings=[
            EvidenceFinding(
                finding_id=f"F{i}",
                category="market_size",
                claim=claim,
                claim_type="estimate",
                source_ids=["M1"],
                confidence="medium",
                commercial_implication="Informs market accessibility scoring.",
            )
            for i, claim in enumerate(claims, start=1)
        ],
        limitations=["Analyst estimates vary by methodology."],
    )
    output = type("Out", (), {"pydantic": report, "raw": ""})()
    return type("Task", (), {"output": output})()


class MarketVarianceTests(unittest.TestCase):
    """Wildly disagreeing market estimates should not read as a solid market."""

    def test_wide_spread_caps_market_score(self):
        task = _market_task(
            "One house projects the market at USD 2 billion by 2030.",
            "Another projects USD 40 billion over the same horizon.",
        )
        _, out = _run(make_scoring_guardrail(market_task=task),
                      market_accessibility=50)
        self.assertLessEqual(out["market_accessibility"], 3.5)

    def test_wide_spread_is_reported(self):
        task = _market_task(
            "Estimates start at USD 2 billion for the 2030 market.",
            "Upper-bound estimates reach USD 40 billion for 2030.",
        )
        _, out = _run(make_scoring_guardrail(market_task=task),
                      market_accessibility=50)
        self.assertIn("spread", out["market_uncertainty"])

    def test_consistent_estimates_leave_score_alone(self):
        task = _market_task(
            "Analysts size the 2030 market at USD 10 billion.",
            "A second house puts the 2030 market at USD 12 billion.",
        )
        _, out = _run(make_scoring_guardrail(market_task=task),
                      market_accessibility=50)
        self.assertEqual(out["market_accessibility"], 5.0)
        self.assertIsNone(out["market_uncertainty"])

    def test_single_estimate_cannot_trigger_the_cap(self):
        """One number has no spread — capping on it would be arbitrary."""
        task = _market_task("The 2030 market is projected at USD 2 billion.")
        _, out = _run(make_scoring_guardrail(market_task=task),
                      market_accessibility=50)
        self.assertEqual(out["market_accessibility"], 5.0)

    def test_million_figures_normalised_to_billions(self):
        """500 million vs 40 billion is an 80x spread once units agree."""
        task = _market_task(
            "Conservative estimates put the market at USD 500 million.",
            "Bullish estimates reach USD 40 billion.",
        )
        _, out = _run(make_scoring_guardrail(market_task=task),
                      market_accessibility=50)
        self.assertLessEqual(out["market_accessibility"], 3.5)

    def test_no_market_task_means_no_cap(self):
        _, out = _run(make_scoring_guardrail(), market_accessibility=50)
        self.assertEqual(out["market_accessibility"], 5.0)
        self.assertIsNone(out["market_uncertainty"])


class DollarMarketCapTests(unittest.TestCase):
    """Counts and non-USD prices used to reduce scores alongside dollar estimates."""

    def check_cap(self, guard, flag=None):
        from academic_agent.market_cap_audit import readable_cap

        ok, score = _run(guard, market_accessibility=50)
        self.assertTrue(ok, score)
        self.assertEqual(score["market_accessibility"], 3.5 if flag else 5.0)
        self.assertEqual(score["market_uncertainty"], flag)
        self.assertIsNotNone(readable_cap(score))

    def test_counts_and_other_currencies_do_not_cap_the_score(self):
        from academic_agent.scoring_contract import make_scoring_guardrail as current

        for text in (
            "Produce 100 million eggs per week, more than 5 billion eggs per year.",
            "5.5 million acres in 23 markets.",
            "Analyzed more than 1.7 million customer calls.",
            "Revenue approximately JPY 730 billion (~USD 5.0 billion).",
            "JPY 730 billion\nUSD 5.0 billion",  # The next price owns the USD label.
            "JPY 730 billion to 5 billion USD",
            "JPY 730 billion USD 1.2 to 1.5 billion",
            "Stock exchange code FSE: 8BN.",
            "Sales of 500 million units, and a survey of 200 millionaires.",
            "CNY 124 million profit in a CNY 48 billion market.",
            "Prices of R$500 billion, CA$800 billion, AUD 400 billion and €60 billion.",
            "Other prices of HK$100 billion, A$200 billion and C$300 billion.",
        ):
            with self.subTest(text=text):
                task = _market_task("The market is worth USD 1.5 billion in 2030.", text)
                self.check_cap(current(market_task=task))

    def test_dollar_spreads(self):
        from academic_agent.scoring_contract import make_scoring_guardrail as current

        for text, flag in (
            ("USD 2 billion and $40 billion", "high (20× spread: 2–40 bn USD)"),
            ("2 billion USD\n40 billion dollars", "high (20× spread: 2–40 bn USD)"),
            ("US$500 million and 40 billion U.S. dollars", "high (80× spread: 0.5–40 bn USD)"),
            ("USD 1.2–1.5 billion and 30 billion USD", "high (20× spread: 1.5–30 bn USD)"),
            ("Market SizeUSD 2 Billion and 40 bn US dollars", "high (20× spread: 2–40 bn USD)"),
            ("2024 Market Size$ 3.32 Billion and USD 33.2 billion", "high (10× spread: 3.3–33 bn USD)"),
            ("SizeUS$5 billion and $50 billion", "high (10× spread: 5–50 bn USD)"),
            ("USD 1.2 to 1.5 billion and $30 billion", "high (20× spread: 1.5–30 bn USD)"),
            ("$1.2bn-1.5bn and USD 0.25bn", "high (6× spread: 0.25–1.5 bn USD)"),
            ("2,000 mn dollars and USD 40 billion", "high (20× spread: 2–40 bn USD)"),
            ("2,000 mn dollars and USD 10 billion", None),  # Exactly 5×.
        ):
            with self.subTest(text=text):
                task = _market_task(f"Analysts reported {text}.")
                self.check_cap(current(market_task=task), flag)

    def test_late_and_restored_output_keeps_the_original_evidence(self):
        from academic_agent.evidence import EvidenceSource
        from academic_agent.scoring_contract import make_scoring_guardrail as current

        task = _market_task("The analysts counted 1.7 million calls.")
        report = task.output.pydantic
        report.findings[0].limitations = "5 million respondents, covering USD 2 billion."
        report.sources.append(EvidenceSource(
            source_id="M1", title="Market size", publisher="Analyst",
            url="https://example.org/report", accessed_date="2025-01-01",
            source_type="market_report",
            evidence_summary="The survey covered 100 million people in a market worth 40 billion dollars.",
        ))
        raw = report.model_dump_json()
        output = task.output
        task.output = None
        guard = current(market_task=task)
        self.check_cap(guard)
        task.output = output
        self.check_cap(guard, "high (20× spread: 2–40 bn USD)")
        self.assertEqual(task.output.pydantic.model_dump_json(), raw)
        task.output = _Output(raw)
        self.check_cap(guard, "high (20× spread: 2–40 bn USD)")
        self.assertEqual(task.output.raw, raw)
        task.output = _Output("not a report")
        self.check_cap(guard)


class WeightProfileConsistencyTests(unittest.TestCase):
    """The weights shown to the model must equal the weights it is graded on.

    They live in two places by necessity: agents.yaml states them so the model
    can apply them, and _WEIGHT_PROFILES holds them so the guardrail can
    recompute overall_score and correct the model's arithmetic. Nothing ties
    the two together.

    They drifted once already. The guardrail was left on an older split
    (patent 20 / market 35) after the rubric moved to 30 / 25, so it
    "corrected" scores the model had computed correctly — a CAR-T run went
    from 53 to 51 with no error anywhere. That is the worst shape a bug can
    take here: the wrong number looks exactly like the right one, and the
    component that exists to catch mistakes is the one making them.
    """

    @staticmethod
    def _weights_declared_to_the_model() -> dict[str, dict[str, float]]:
        import re
        from pathlib import Path

        yaml_text = (
            Path(__file__).resolve().parent.parent
            / "src" / "academic_agent" / "config" / "agents.yaml"
        ).read_text(encoding="utf-8")

        pattern = re.compile(
            r"^\s{4}([A-Z_]+) \([^)]*\):\s*\n"
            r"\s+W_market=([\d.]+)\s+W_trl=([\d.]+)\s+W_patent=([\d.]+)"
            r"\s+W_mrl=([\d.]+)\s+W_evidence=([\d.]+)",
            re.M,
        )
        return {
            m.group(1).lower(): {
                "market": float(m.group(2)), "trl": float(m.group(3)),
                "patent": float(m.group(4)), "mrl": float(m.group(5)),
                "evidence": float(m.group(6)),
            }
            for m in pattern.finditer(yaml_text)
        }

    def test_the_rubric_states_every_profile_the_code_scores_with(self):
        declared = self._weights_declared_to_the_model()
        self.assertTrue(declared, "no weight profiles parsed out of agents.yaml — "
                                  "the rubric's format changed and this check went blind")
        self.assertEqual(sorted(declared), sorted(_WEIGHT_PROFILES))

    def test_each_profile_matches_between_rubric_and_guardrail(self):
        declared = self._weights_declared_to_the_model()
        for name, weights in sorted(declared.items()):
            with self.subTest(profile=name):
                self.assertEqual(
                    weights, _WEIGHT_PROFILES[name],
                    f"{name}: agents.yaml tells the model one split and the "
                    "guardrail grades on another, so it will silently overwrite "
                    "correct arithmetic with a wrong total.",
                )


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Finding IDs cited as sources: name the sources the finding rests on
# ---------------------------------------------------------------------------

_FINDING_KNOWN = frozenset({"A1", "A2", "A3", "P1", "M1"})
_HINT = ("{sid} is not a source ID. AF8 is a finding that rests on A2, A3. "
         "If you meant that finding, cite those source IDs.")


def _finding_task(finding_id="AF8", source_ids=("A2", "A3")):
    from types import SimpleNamespace
    from academic_agent.evidence import EvidenceFinding, EvidenceReport
    finding = EvidenceFinding.model_construct(finding_id=finding_id,
                                              source_ids=list(source_ids))
    report = EvidenceReport.model_construct(findings=[finding])
    return SimpleNamespace(output=SimpleNamespace(pydantic=report))


def _finding_guard(*tasks):
    from academic_agent.scoring_contract import make_scoring_guardrail as current
    return current(known_source_ids=_FINDING_KNOWN,
                   evidence_tasks=tasks or (_finding_task(),))


class FindingIdHintTests(unittest.TestCase):

    def test_first_letter_plus_number_names_the_finding_sources(self):
        ok, msg = _run(_finding_guard(), trl_source_ids=["A8"])
        self.assertFalse(ok)
        self.assertIn(_HINT.format(sid="A8"), msg)

    def test_the_cited_sources_pass(self):
        ok, _ = _run(_finding_guard(), trl_source_ids=["A2", "A3"])
        self.assertTrue(ok)

    def test_finding_id_in_a_list_gets_the_hint(self):
        ok, msg = _run(_finding_guard(), trl_source_ids=["AF8"])
        self.assertFalse(ok)
        self.assertIn(_HINT.format(sid="AF8"), msg)

    def test_bracketed_id_in_a_reason_gets_the_hint(self):
        ok, msg = _run(_finding_guard(), trl_rationale="Pilot line shown [A8].")
        self.assertFalse(ok)
        self.assertIn(_HINT.format(sid="A8"), msg)

    def test_id_in_two_lists_is_named_once(self):
        ok, msg = _run(_finding_guard(), trl_source_ids=["A8"],
                       evidence_source_ids=["A8"])
        self.assertFalse(ok)
        self.assertEqual(msg.count("A8 is not a source ID"), 1)

    def test_id_with_no_finding_keeps_todays_message(self):
        from academic_agent.scoring_contract import make_scoring_guardrail as current
        plain = current(known_source_ids=_FINDING_KNOWN)
        ok, msg = _run(_finding_guard(), trl_source_ids=["A99"])
        plain_ok, plain_msg = _run(plain, trl_source_ids=["A99"])
        self.assertFalse(ok)
        self.assertEqual((ok, msg), (plain_ok, plain_msg))

    def test_phantom_id_in_a_reason_with_no_finding_keeps_todays_message(self):
        from academic_agent.scoring_contract import make_scoring_guardrail as current
        plain = current(known_source_ids=_FINDING_KNOWN)
        ok, msg = _run(_finding_guard(), trl_rationale="Pilot line shown [A99].")
        plain_ok, plain_msg = _run(plain, trl_rationale="Pilot line shown [A99].")
        self.assertFalse(ok)
        self.assertIn("absent from context", msg)
        self.assertEqual((ok, msg), (plain_ok, plain_msg))

    def test_mixed_bracket_with_a_finding_id_keeps_todays_message(self):
        # [A2, AF8] is allowed in a reason; a rejection for another reason
        # must not grow a sentence about AF8.
        from academic_agent.scoring_contract import make_scoring_guardrail as current
        plain = current(known_source_ids=_FINDING_KNOWN)
        for reason in ("Pilot line shown [A2, AF8].", "Pilot line shown [AF8]."):
            with self.subTest(reason=reason):
                ok, msg = _run(_finding_guard(), trl_rationale=reason,
                               patent_source_ids=["A1"])
                plain_ok, plain_msg = _run(plain, trl_rationale=reason,
                                           patent_source_ids=["A1"])
                self.assertFalse(ok)
                self.assertIn("wrong domain", msg)
                self.assertEqual((ok, msg), (plain_ok, plain_msg))
                self.assertNotIn("is not a source ID", msg)

    def test_range_in_a_reason_names_every_phantom_id(self):
        two = _finding_guard(_finding_task("AF8", ("A2", "A3")),
                             _finding_task("AF9", ("A1",)))
        ok, msg = _run(two, trl_rationale="Pilot line shown [A7-A9].")
        self.assertFalse(ok)
        self.assertIn("A8 is not a source ID. AF8 is a finding that rests on A2, A3.", msg)
        self.assertIn("A9 is not a source ID. AF9 is a finding that rests on A1.", msg)

    def test_finding_without_sources_gets_no_hint(self):
        ok, msg = _run(_finding_guard(_finding_task(source_ids=())),
                       trl_source_ids=["A8"])
        self.assertFalse(ok)
        self.assertNotIn("is not a source ID", msg)

    def test_crew_passes_the_three_analyst_tasks(self):
        import os
        from unittest.mock import patch
        from academic_agent.crew import AcademicAgent
        from academic_agent.evidence import EvidenceAnalysis, EvidenceFinding
        from crewai import TaskOutput
        from tests.test_crew_wiring import _make_collection
        analysis = EvidenceAnalysis(
            scope_summary="Valid scope summary for the test analysis.",
            findings=[EvidenceFinding(
                finding_id=f"AF{n}", category="technical",
                claim=f"A valid observed finding {n} supported by a validated source.",
                claim_type="observed_fact", source_ids=["A2", "A3"],
                confidence="high",
                commercial_implication="Supports test validation of the evidence guardrail.",
            ) for n in (8, 9, 10)],
            limitations=["Test limitation."],
        )
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "k", "DEEPSEEK_MODEL": "m"}):
            crew = AcademicAgent(_make_collection()).crew()
            academic = TaskOutput(description="academic", agent="analyst",
                                  raw=analysis.model_dump_json())
            # The output is one the task's own guardrail accepted.
            accepted, _ = crew.tasks[0].guardrail(academic)
            self.assertTrue(accepted)
            crew.tasks[0].output = academic
            scorer = crew.tasks[5].guardrail
            ok, msg = scorer(_Output(json.dumps(_score_payload(trl_source_ids=["A8"]))))
            passed, _ = scorer(_Output(json.dumps(_score_payload(trl_source_ids=["A2", "A3"]))))
        self.assertFalse(ok)
        self.assertTrue(msg.endswith(_HINT.format(sid="A8")), msg)
        self.assertTrue(passed)
