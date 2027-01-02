"""Tests for isolated per-run report output."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from academic_agent.run_output import save_error, save_report, save_scores


class RunOutputTests(TestCase):
    @staticmethod
    def _write_evidence(root: Path, run_id: str, filename: str, findings: dict[str, list[str]]) -> None:
        run_directory = root / run_id
        run_directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "topic": "Finding citation delivery",
            "scope_summary": "Evidence used to exercise scorecard finding citation delivery.",
            "search_queries": ["finding citation delivery"],
            "findings": [
                {
                    "finding_id": finding_id,
                    "category": "commercial evidence",
                    "claim": f"Finding {finding_id} has enough detail for the scorecard test.",
                    "claim_type": "observed_fact",
                    "source_ids": source_ids,
                    "confidence": "high",
                    "commercial_implication": "This finding informs the saved scorecard rationale.",
                }
                for finding_id, source_ids in findings.items()
            ],
            "sources": [],
            "limitations": ["Synthetic persistence fixture only."],
        }
        (run_directory / filename).write_text(json.dumps(payload), encoding="utf-8")

    @staticmethod
    def _saved_reason(item: str, score: float, rationale: str) -> str:
        """The reason of one scored item, as save_scores writes it."""

        score_field = {
            "patent": "patent_strength",
            "market": "market_accessibility",
            "evidence": "evidence_confidence",
        }.get(item, f"{item}_score")
        payload = {score_field: score, f"{item}_rationale": rationale}
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(
                json.dumps(payload), run_id="own-score", output_root=Path(temporary_directory)
            )
            return json.loads(path.read_text(encoding="utf-8"))[f"{item}_rationale"]

    def test_each_save_uses_an_independent_directory(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first_id, first_path = save_report("first", run_id="test-run-1", output_root=root)
            second_id, second_path = save_report("second", run_id="test-run-2", output_root=root)

            self.assertNotEqual(first_id, second_id)
            self.assertNotEqual(first_path.parent, second_path.parent)
            self.assertEqual(first_path.read_text(encoding="utf-8"), "first")
            self.assertEqual(second_path.read_text(encoding="utf-8"), "second")

    def test_error_log_uses_run_directory(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)

            error_path = save_error("traceback details", "run-123", output_root=root)

            self.assertEqual(error_path, root / "run-123" / "error.log")
            self.assertEqual(
                error_path.read_text(encoding="utf-8"),
                "traceback details",
            )

    def test_source_collection_uses_run_directory(self) -> None:
        from academic_agent.run_output import save_source_collection

        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            path = save_source_collection('{"sources":[]}', "run-123", output_root=root)

            self.assertEqual(path, root / "run-123" / "validated_sources.json")
            self.assertEqual(path.read_text(encoding="utf-8"), '{"sources":[]}')

    def test_scores_uses_run_directory(self) -> None:
        from academic_agent.run_output import save_scores

        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            path = save_scores('{"overall_score":65}', "run-123", output_root=root)

            self.assertEqual(path, root / "run-123" / "commercialization_scores.json")
            self.assertEqual(path.read_text(encoding="utf-8"), '{"overall_score":65}')

    def test_scores_normalize_qwen_rated_at_form_at_persistence_seam(self) -> None:
        """The first paid Qwen phrase must not reach the client score artifact."""
        from academic_agent.run_output import save_scores

        payload = {
            "market_accessibility": 2.5,
            "market_rationale": (
                "Market accessibility is rated at 25, reflecting active private "
                "investment without a verified commercial product."
            ),
        }
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(
                json.dumps(payload),
                "run-qwen-rated",
                output_root=Path(temporary_directory),
            )

            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertIn("rated at 2.5", saved["market_rationale"])
        self.assertNotIn("rated at 25", saved["market_rationale"])

    def test_scores_normalize_qwen_parenthetical_form_at_persistence_seam(self) -> None:
        """A qualitative score label must use the delivered decimal scale."""
        from academic_agent.run_output import save_scores

        payload = {
            "evidence_confidence": 3.5,
            "evidence_rationale": (
                "Confidence is moderate (35) because the evidence domains "
                "remain only indirectly correlated."
            ),
        }
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(
                json.dumps(payload),
                "run-qwen-parenthetical",
                output_root=Path(temporary_directory),
            )

            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertIn("moderate (3.5)", saved["evidence_rationale"])
        self.assertNotIn("moderate (35)", saved["evidence_rationale"])

    def test_scores_leave_percentages_and_candidate_counts_unchanged(self) -> None:
        """Precision-first normalization must not rewrite evidence quantities."""
        from academic_agent.run_output import save_scores

        rationale = "Confidence is moderate (35%) after review of 35 candidate sources."
        payload = {
            "evidence_confidence": 3.5,
            "evidence_rationale": rationale,
        }
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(
                json.dumps(payload),
                "run-qwen-percentage",
                output_root=Path(temporary_directory),
            )

            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(saved["evidence_rationale"], rationale)

    def test_scores_replace_finding_numbers_with_their_sources(self) -> None:
        """Every delivered narrative form resolves through its own finding."""
        from academic_agent.run_output import save_scores

        score_fields = {
            "trl_score": 1.0,
            "mrl_score": 2.0,
            "patent_strength": 3.0,
            "market_accessibility": 4.0,
            "evidence_confidence": 5.0,
            "overall_score": 61.25,
        }
        payload = {
            **score_fields,
            "trl_rationale": "The result follows from (PF5).",
            "mrl_rationale": "Bare AF1 supports the manufacturing assessment.",
            "patent_rationale": "PF6、PF7提示的连续生产能力仍待验证。",
            "market_rationale": "PF5,PF6 indicate distinct patent signals.",
            "evidence_rationale": "PF5，PF6 and AF2 and AF3 support confidence.",
            "trl_source_ids": ["A9"],
            "key_risks": ["PF99 has no saved finding."],
            "key_opportunities": ["PF6 could support licensing."],
        }
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            run_id = "run-finding-numbers"
            self._write_evidence(
                root,
                run_id,
                "academic_evidence.json",
                {"AF1": ["A1"], "AF2": ["A2"], "AF3": ["A2", "A3"]},
            )
            self._write_evidence(
                root,
                run_id,
                "patent_evidence.json",
                {"PF5": ["P3", "P5"], "PF6": ["P2"], "PF7": ["P2", "P6"]},
            )
            self._write_evidence(
                root,
                run_id,
                "market_evidence.json",
                {"MF1": ["M1", "M2"], "MF2": ["M2", "M3"]},
            )

            path = save_scores(json.dumps(payload), run_id, output_root=root)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(saved["trl_rationale"], "The result follows from (P3, P5).")
        self.assertEqual(saved["mrl_rationale"], "Bare A1 supports the manufacturing assessment.")
        self.assertEqual(saved["patent_rationale"], "P2、P6提示的连续生产能力仍待验证。")
        self.assertEqual(saved["market_rationale"], "P3,P5,P2 indicate distinct patent signals.")
        self.assertEqual(
            saved["evidence_rationale"],
            "P3，P5，P2 and A2 and A3 support confidence.",
        )
        self.assertEqual(saved["key_risks"], ["PF99 has no saved finding."])
        self.assertEqual(saved["key_opportunities"], ["P2 could support licensing."])
        self.assertEqual(saved["trl_source_ids"], payload["trl_source_ids"])

    def test_a_source_next_to_its_finding_is_written_once(self) -> None:
        from academic_agent.run_output import save_scores

        cases = {
            "Scale-up is unproven (M4, MF4, MF2).": "Scale-up is unproven (M4, M2).",
            "Demand is regional [MF1, M1].": "Demand is regional [M1, M3].",
            "MF1 and M3 disagree.": "M1 and M3 disagree.",
            "规模化仍待验证（M4、MF4，MF2）。": "规模化仍待验证（M4，M2）。",
            # Only sources: as the scorer wrote it.
            "Prices vary (M4, M4).": "Prices vary (M4, M4).",
            # A finding that was not saved keeps its number.
            "Costs are open (M4, MF99, MF4).": "Costs are open (M4, MF99).",
        }
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            self._write_evidence(
                root,
                "run-mixed-lists",
                "market_evidence.json",
                {"MF1": ["M1", "M3"], "MF2": ["M2"], "MF4": ["M4"]},
            )
            path = save_scores(
                json.dumps({"key_risks": list(cases)}), "run-mixed-lists", output_root=root
            )
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(saved["key_risks"], list(cases.values()))

    def test_scores_change_only_narratives_relative_to_same_scorer_output(self) -> None:
        """Finding expansion must not change scorecard fields at the save seam."""
        from academic_agent.run_output import save_scores

        payload = {
            "trl_score": 7.5,
            "trl_label": "System prototype demonstration",
            "trl_rationale": "Readiness is rated at 75 because PF5 supports it.",
            "trl_source_ids": ["P3", "P5"],
            "mrl_score": 5.0,
            "mrl_rationale": "AF1 supports manufacturing readiness.",
            "mrl_source_ids": ["A1"],
            "patent_strength": 3,
            "patent_rationale": "PF5 supports the patent position.",
            "patent_source_ids": ["P3", "P5"],
            "market_accessibility": 4.0,
            "market_rationale": "MF1 supports market access.",
            "market_source_ids": ["M1"],
            "evidence_confidence": 4.0,
            "evidence_rationale": "Confidence is high (40) because PF5 is corroborated.",
            "evidence_source_ids": ["A1", "P3", "P5", "M1"],
            "overall_score": 61.25,
            "scoring_rationale": "The dimensions indicate a viable but bounded opportunity.",
            "score_formula": "weighted-v1",
            "auto_corrected": False,
            "market_uncertainty": None,
            "key_risks": ["PF5 leaves scale-up uncertainty."],
            "key_opportunities": ["PF5 supports licensing."],
        }
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            with_evidence_root = root / "with-evidence"
            without_evidence_root = root / "without-evidence"
            run_id = "run-score-field-comparison"
            self._write_evidence(
                with_evidence_root,
                run_id,
                "patent_evidence.json",
                {"PF5": ["P3", "P5"]},
            )
            self._write_evidence(
                with_evidence_root,
                run_id,
                "academic_evidence.json",
                {"AF1": ["A1"]},
            )
            self._write_evidence(
                with_evidence_root,
                run_id,
                "market_evidence.json",
                {"MF1": ["M1"]},
            )

            with_evidence_path = save_scores(
                json.dumps(payload), run_id, output_root=with_evidence_root
            )
            without_evidence_path = save_scores(
                json.dumps(payload), run_id, output_root=without_evidence_root
            )
            with_evidence = json.loads(with_evidence_path.read_text(encoding="utf-8"))
            without_evidence = json.loads(
                without_evidence_path.read_text(encoding="utf-8")
            )

        narrative_fields = {
            "trl_rationale",
            "mrl_rationale",
            "patent_rationale",
            "market_rationale",
            "evidence_rationale",
            "key_risks",
            "key_opportunities",
        }
        self.assertEqual(with_evidence.keys(), without_evidence.keys())
        for key in without_evidence.keys() - narrative_fields:
            self.assertEqual(
                json.dumps(with_evidence[key], ensure_ascii=False),
                json.dumps(without_evidence[key], ensure_ascii=False),
                key,
            )
        for key in narrative_fields:
            self.assertNotEqual(with_evidence[key], without_evidence[key], key)
        self.assertIn("rated at 7.5", with_evidence["trl_rationale"])
        self.assertIn("high (4)", with_evidence["evidence_rationale"])

    def test_scores_leave_finding_numbers_when_evidence_is_missing(self) -> None:
        """A missing artifact must not make score persistence fail or guess."""
        from academic_agent.run_output import save_scores

        payload = {
            "patent_strength": 3.0,
            "patent_rationale": "The saved explanation names (PF5).",
            "key_risks": ["PF6 remains a risk."],
            "key_opportunities": ["PF7 remains an opportunity."],
        }
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(
                json.dumps(payload),
                "run-without-evidence",
                output_root=Path(temporary_directory),
            )

            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(saved, payload)

    def test_scores_skip_an_unreadable_evidence_domain(self) -> None:
        """One damaged analyst artifact must not hide usable sibling evidence."""
        from academic_agent.run_output import save_scores

        payload = {
            "mrl_score": 2.0,
            "mrl_rationale": "AF1 is usable while PF5 remains diagnostic.",
        }
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            run_id = "run-with-damaged-evidence"
            self._write_evidence(
                root,
                run_id,
                "academic_evidence.json",
                {"AF1": ["A4"]},
            )
            (root / run_id / "patent_evidence.json").write_text(
                "not valid evidence json{{", encoding="utf-8"
            )

            path = save_scores(json.dumps(payload), run_id, output_root=root)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(
            saved["mrl_rationale"],
            "A4 is usable while PF5 remains diagnostic.",
        )

    def test_scores_replace_only_complete_case_sensitive_finding_ids(self) -> None:
        """Embedded, differently cased, empty and longer IDs are not aliases."""
        from academic_agent.run_output import save_scores

        payload = {
            "patent_strength": 3.0,
            "patent_rationale": (
                "PF5、PF6; PF5, PF6; PF5 and PF6; PF50; APF5; PF05; pf5; "
                "((PF5)); PF8; unrelated PF5 text."
            ),
            "patent_source_ids": ["PF5"],
            "key_risks": ["PF5、PF6 share P2 after expansion."],
            "key_opportunities": ["PF8 has an empty source list."],
        }
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            run_id = "run-adversarial-findings"
            self._write_evidence(
                root,
                run_id,
                "patent_evidence.json",
                {"PF5": ["P1", "P2"], "PF6": ["P2", "P3"], "PF8": []},
            )

            path = save_scores(json.dumps(payload), run_id, output_root=root)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(
            saved["patent_rationale"],
            (
                "P1、P2、P3; P1, P2, P3; P1 and P2 and P3; PF50; APF5; PF05; "
                "pf5; ((P1, P2)); PF8; unrelated P1, P2 text."
            ),
        )
        self.assertEqual(saved["patent_source_ids"], ["PF5"])
        self.assertEqual(saved["key_risks"], ["P1、P2、P3 share P2 after expansion."])
        self.assertEqual(saved["key_opportunities"], ["PF8 has an empty source list."])

    def _saved_reasons(self, payload: dict) -> dict:
        from academic_agent.run_output import save_scores

        with TemporaryDirectory() as temporary_directory:
            path = save_scores(
                json.dumps(payload, ensure_ascii=False),
                "run-tier-phrases",
                output_root=Path(temporary_directory),
            )
            return json.loads(path.read_text(encoding="utf-8"))

    def test_score_tiers_in_reasons_are_written_on_the_shown_scale(self) -> None:
        """Phrases from saved scorecards (issue #875): the scorer's rubric
        tiers are on its 10-to-50 scale, the card shows 1 to 5."""
        cases = {
            "justifying a score of 25": "justifying a score of 2.5",
            "justify a score of 30": "justify a score of 3",
            "justifies a score above 20": "justifies a score above 2",
            "supports a score of 35": "supports a score of 3.5",
            "supports a score of 40": "supports a score of 4",
            "meets the threshold of at least 25 points":
                "meets the threshold of at least 2.5 points",
            "below the threshold of 25.": "below the threshold of 2.5.",
            "in the tier of 30, which needs a licence": "in the tier of 3, which needs a licence",
            "市场准入有限（20分）": "市场准入有限（2分）",
            "需至少25分": "需至少2.5分",
            "因此不高于25。": "因此不高于2.5。",
            "未达到25分门槛": "未达到2.5分门槛",
        }
        for field in ("patent_rationale", "market_rationale", "evidence_rationale"):
            for raw, shown in cases.items():
                with self.subTest(field=field, raw=raw):
                    saved = self._saved_reasons({field: raw})
                    self.assertEqual(saved[field], shown)

    def test_plain_figures_and_trl_reasons_keep_their_numbers(self) -> None:
        """Only a number written as a score or tier is on the x10 scale."""
        unchanged = {
            "market_rationale": "25% of buyers and 25 companies in 2025; at least 25 firms.",
            "patent_rationale": "A payback threshold of 18 months and a tier of 20 suppliers.",
            "evidence_rationale": "Seen in 2025, with a score of 3.5 and a 25分钟 review.",
            "trl_rationale": "A score of 40 on the TRL rubric (40分).",
            "mrl_rationale": "At least 30 points of the MRL checklist.",
        }
        saved = self._saved_reasons(unchanged)
        for field, text in unchanged.items():
            with self.subTest(field=field):
                self.assertEqual(saved[field], text)

    def test_an_items_own_score_is_written_on_the_shown_scale(self) -> None:
        cases = [
            # The four rows of issue 1771.
            ("trl", 7.6, "定在系統已於真實環境運作但規模化尚未驗證的 76。",
             "定在系統已於真實環境運作但規模化尚未驗證的 7.6。"),
            ("mrl", 7.5, "無法支撐低速率量產已驗證的 80 以上區間，故評為 75。",
             "無法支撐低速率量產已驗證的 8 以上區間，故評為 7.5。"),
            ("patent", 2.8, "精査を前提に28とした。", "精査を前提に2.8とした。"),
            ("trl", 7.5, "Le score de 75 traduit une validation.",
             "Le score de 7.5 traduit une validation."),
            # What may close the clause, in other languages.
            ("trl", 7.5, "실증 결과를 반영해 75로 평가했다.", "실증 결과를 반영해 7.5로 평가했다."),
            ("market", 3, "근거가 제한되어 30으로 정했다.", "근거가 제한되어 3으로 정했다."),
            ("evidence", 3.5, "सीमित प्रमाण के कारण इसे 35 रखा गया।",
             "सीमित प्रमाण के कारण इसे 3.5 रखा गया।"),
            ("evidence", 3.5, "इसलिए अंक 35।", "इसलिए अंक 3.5।"),
            ("mrl", 6, "量産前のため60と評価する。", "量産前のため6と評価する。"),
            ("trl", 4, "Held at 40, given (40) and 40; so 40", "Held at 4, given (4) and 4; so 4"),
            # Right after a word for "score".
            ("trl", 7.5, "La puntuación de 75 refleja pruebas.", "La puntuación de 7.5 refleja pruebas."),
            ("trl", 7.5, "A pontuação de 75 reflete testes.", "A pontuação de 7.5 reflete testes."),
            ("trl", 7.5, "Il punteggio di 75 riflette i test.", "Il punteggio di 7.5 riflette i test."),
            ("trl", 7.5, "Die Punktzahl von 75 spiegelt Tests.", "Die Punktzahl von 7.5 spiegelt Tests."),
            ("trl", 7.5, "Оценка 75 отражает испытания.", "Оценка 7.5 отражает испытания."),
            ("trl", 7.5, "स्कोर 75 परीक्षण दर्शाता है।", "स्कोर 7.5 परीक्षण दर्शाता है।"),
            # A tier is rescaled whatever the item's own score.
            ("trl", 6, "未达到 40 区间的上限", "未达到 4 区间的上限"),
            ("trl", 6, "屬於 85 以下區間", "屬於 8.5 以下區間"),
        ]
        for item, score, rationale, expected in cases:
            with self.subTest(rationale=rationale):
                self.assertEqual(self._saved_reason(item, score, rationale), expected)
                self.assertEqual(self._saved_reason(item, score, expected), expected)

    def test_figures_that_are_not_the_items_score_keep_their_numbers(self) -> None:
        cases = [
            (4, "A 40 MW plant, 40 % of it built; 由 40 下修至 38"),
            (4, "Un score de 40 % ou de 40,5 et 40.5."),
            (4, "로봇 40로봇 규모, 40 로트"),
            (2.5, "Una patente de 25 años."),
            (7.5, "Costs $75, €75, US$75 and ￥75; 2.75, 1,75 and A75, É75."),
            (7.5, "Between 70-75, 70\u201375, 3/75, or 175."),
            # Not ten times the item's score, and no tier.
            (6, "Le score de 75 traduit 75."),
            (6, "評為 75。"),
            # A range keeps both of its ends.
            (6, "屬於 60 至 80 區間，或 40-60 區間，或 40～60 區間"),
        ]
        for score, rationale in cases:
            with self.subTest(rationale=rationale):
                self.assertEqual(self._saved_reason("trl", score, rationale), rationale)

    def test_more_ways_an_items_own_score_is_written_on_the_shown_scale(self) -> None:
        """Issue #1933: wordings from live runs and a capped market score."""
        cases = [
            ("trl", 7, "so 70 (TRL 7) is appropriate", "so 7 (TRL 7) is appropriate"),
            ("market", 3.5, "filing majority support 35 rather than a more open score",
             "filing majority support 3.5 rather than a more open score"),
            ("market", 3.5, "故評為 35（多個試點", "故評為 3.5（多個試點"),
            ("market", 2.8, "Se puntúa 28 porque el registro", "Se puntúa 2.8 porque el registro"),
            ("market", 7, "se puntúa en el ancla 70 y no por encima",
             "se puntúa en el ancla 7 y no por encima"),
            ("market", 4, "Se puntúa con un 40, no más", "Se puntúa con un 4, no más"),
            ("trl", 3.5, "35 (2024) patents and 35% coverage", "35 (2024) patents and 35% coverage"),
            ("market", 3.5, "35(2024) patents", "35(2024) patents"),
        ]
        for item, score, rationale, expected in cases:
            with self.subTest(rationale=rationale):
                self.assertEqual(self._saved_reason(item, score, rationale), expected)
                self.assertEqual(self._saved_reason(item, score, expected), expected)

    def test_a_capped_market_score_rewrites_the_number_before_the_cap(self) -> None:
        """The reason was written before the cap: rewrite the pre-cap score too."""
        from academic_agent.run_output import save_scores

        applied = {
            "version": "legacy-market-cap-audit-v1",
            "pre_cap_score": 4,
            "post_cap_score": 3.5,
            "cap": 3.5,
            "triggered": True,
            "applied": True,
            "deduction": 0.5,
            "reason": "legacy_untyped_spread_gt_5",
        }
        rationale = "Se puntúa en el ancla 40 porque hay productos"
        payload = {"market_accessibility": 3.5, "market_rationale": rationale,
                   "market_cap_audit": applied}
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(json.dumps(payload, ensure_ascii=False), "run-cap",
                               output_root=Path(temporary_directory))
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["market_rationale"],
                         "Se puntúa en el ancla 4 porque hay productos")
        # Not applied: only the delivered score is used. 40 is not ten times 3.5.
        not_applied = {**applied, "pre_cap_score": 3.5, "applied": False,
                       "deduction": 0, "triggered": False, "reason": "legacy_cap_not_triggered"}
        payload = {"market_accessibility": 3.5, "market_rationale": rationale,
                   "market_cap_audit": not_applied}
        with TemporaryDirectory() as temporary_directory:
            path = save_scores(json.dumps(payload, ensure_ascii=False), "run-nocap",
                               output_root=Path(temporary_directory))
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["market_rationale"], rationale)

    def test_reviewer_notes_uses_run_directory(self) -> None:
        from academic_agent.run_output import save_reviewer_notes

        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            path = save_reviewer_notes("## Reviewer Notes\n\nLooks good.", "run-456", output_root=root)

            self.assertEqual(path, root / "run-456" / "reviewer_notes.md")
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "## Reviewer Notes\n\nLooks good.",
            )

    def test_save_report_requires_run_id(self) -> None:
        """save_report must use the provided run_id as the output directory name."""
        from academic_agent.run_output import save_report

        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            returned_id, report_path = save_report("content", run_id="my-run-id", output_root=root)

            self.assertEqual(returned_id, "my-run-id")
            self.assertEqual(report_path, root / "my-run-id" / "commercialization_report.md")
            self.assertEqual(report_path.read_text(encoding="utf-8"), "content")
