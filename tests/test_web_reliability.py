"""What the result page says about its own checks.

Four checks already ran on every assessment — report versus scorecard, claim
grounding, which retrieval domains failed, whether the audit trail was fully
written. All four reached the API. None of them reached the screen: the result
view was handed only the artifact name list, so the findings sat in JSON on a
server nobody was going to curl.

Run through Node against the shipped result.js for the same reason the other
web tests are. A Python transcription of these rules would pass while the file
users load stayed wrong.

Most of these are about what the panel is not allowed to claim. "Nothing
flagged" over checks that could not run is the failure this panel exists to
prevent, and it is one it could easily commit: every one of these findings has
a shape where absence and success produce the same empty result.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

_REPO = Path(__file__).resolve().parent.parent
_RESULT_JS = _REPO / "web" / "static" / "js" / "result.js"
_I18N_JS = _REPO / "web" / "static" / "js" / "i18n.js"


def _node() -> str | None:
    return shutil.which("node")


@unittest.skipUnless(_node(), "node not installed")
class ReliabilityPanelTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        work = Path(cls._tmp.name)

        source = _RESULT_JS.read_text(encoding="utf-8")
        source = source.replace('import * as api from "./api.js";', "const api = {};")
        (work / "result.mjs").write_text(source, encoding="utf-8")
        shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")
        shutil.copy2(_I18N_JS, work / "i18n.js")

        (work / "harness.mjs").write_text(textwrap.dedent("""
            globalThis.localStorage = { getItem: () => null, setItem: () => {} };
            globalThis.document = { querySelectorAll: () => [], documentElement: {} };
            const { reliabilityRows, reliabilityVerdict, groundingNumbers, ranWithoutReport, renderReliability }
              = await import("./result.mjs");
            const i18n = await import("./i18n.js");
            if (process.argv[3]) i18n.setLanguage?.(process.argv[3]);
            const progress = JSON.parse(process.argv[2]);
            const rows = reliabilityRows(progress);
            // The card as drawn, for a run with no report: one element, its class and its text.
            class Node { constructor(tag) { this.tag = tag; this.className = ""; this.textContent = ""; this.dataset = {}; this.children = []; }
              append(...nodes) { this.children.push(...nodes); } }
            document.createElement = (tag) => new Node(tag);
            const card = ranWithoutReport(progress) ? renderReliability(progress) : null;
            console.log(JSON.stringify({ rows, verdict: reliabilityVerdict(rows),
                                         numbers: groundingNumbers(progress), withoutReport: ranWithoutReport(progress),
                                         card: card && { tag: card.tag, className: card.className, text: card.textContent,
                                                         children: card.children.length } }));
        """), encoding="utf-8")
        cls._work = work

        warm = subprocess.run(
            [_node(), str(work / "harness.mjs"), "{}"],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
        )
        if warm.returncode != 0:
            raise RuntimeError(f"result.js failed to load: {warm.stderr[:400]}")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _panel(self, language: str = "", **progress) -> dict:
        result = subprocess.run(
            [_node(), str(self._work / "harness.mjs"), json.dumps(progress), language],
            capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self._work,
        )
        if result.returncode != 0:
            self.fail(f"harness failed: {result.stderr[:400]}")
        return json.loads(result.stdout)

    def _row(self, panel: dict, row_id: str) -> dict:
        for row in panel["rows"]:
            if row["id"] == row_id:
                return row
        self.fail(f"no {row_id!r} row in {[r['id'] for r in panel['rows']]}")

    # ── The findings that must reach the reader ──────────────────────────

    def test_a_run_with_no_report_is_given_one_sentence_and_no_count(self):
        """A run on the live site failed at the evidence step. Its page said
        "1 of 5 checks found no problem; 4 could not give a result", and gave
        "this check reads English and Chinese conclusions only" as the reason
        the report was not checked. No check ran because there was no report."""
        for state in ("failed", "cancelled", "timeout"):
            for artifacts in (["sources"], ["sources", "retrieval"], []):
                seen = self._panel(state=state, artifacts=artifacts)
                self.assertIs(seen["withoutReport"], True, (state, artifacts))
                self.assertEqual(seen["card"], {"tag": "p", "className": "empty-note reliability-none", "children": 0,
                                                "text": "This run produced no report, so there are no check results."})
                consistency = next(row for row in seen["rows"] if row["id"] == "consistency")
                self.assertEqual((consistency["tone"], consistency["detail"]),
                                 ("muted", "Not run: this run produced no report"))
        chinese = self._panel("Simplified Chinese", state="failed", artifacts=["sources"])
        self.assertEqual(chinese["card"]["text"], "这次运行没有生成报告，所以没有检查结果。")
        self.assertEqual(next(row for row in chinese["rows"] if row["id"] == "consistency")["detail"],
                         "未运行：这次运行没有生成报告")
        # "Silence is not a pass": the sentence says nothing ran, in neither language that nothing was found.
        for text in (seen["card"]["text"], chinese["card"]["text"]):
            for claim in ("no problem", "passed", "未发现问题", "通过"):
                self.assertNotIn(claim, text)

    def test_a_run_that_wrote_a_report_keeps_its_checks_however_it_ended(self):
        # Finished: the card, and the language reason where that is the reason.
        done = self._panel(state="completed", artifacts=["report", "scores", "sources"])
        self.assertIs(done["withoutReport"], False)
        self.assertEqual(next(row for row in done["rows"] if row["id"] == "consistency")["detail"],
                         "Not run — this check reads English and Chinese conclusions only")
        # Failed after the report was written (in review, say): its checks are still its checks.
        late = self._panel(state="failed", artifacts=["report", "sources"])
        self.assertIs(late["withoutReport"], False)
        # Still going: nothing is concluded about a report that is not there yet.
        self.assertIs(self._panel(state="running", artifacts=["sources"])["withoutReport"], False)

    def test_a_recommendation_that_outruns_its_score_is_the_headline(self):
        """The case the whole check was written for: a report urging a move to
        market beside a scorecard that does not support it. Both artifacts are
        internally consistent, so nothing else in the pipeline objects."""
        panel = self._panel(consistency={"blockers": 1, "warnings": 0})
        self.assertEqual(self._row(panel, "consistency")["tone"], "risk")
        self.assertEqual(panel["verdict"]["tone"], "risk")

    def test_a_failed_retrieval_domain_is_named(self):
        """An empty market section reads as a finding about the technology.
        It has to read as a fact about the infrastructure instead."""
        panel = self._panel(failed_domains=["market"], source_counts={"academic": 8})
        row = self._row(panel, "sources")
        self.assertEqual(row["tone"], "warn")
        # Named as the source lists name it, not by its key.
        self.assertIn("Market", row["detail"])

    def test_missing_clinical_authority_category_is_a_warning(self):
        """Missing coverage is a warning, never proof that no record exists."""
        panel = self._panel(
            source_counts={"academic": 8, "patent": 8, "market": 8},
            authority_coverage={
                "status": "incomplete",
                "missing_categories": ["clinical_registry"],
            },
        )
        row = self._row(panel, "authority")
        self.assertEqual(row["tone"], "warn")
        self.assertIn("clinical-trial registry", row["detail"])

    def test_complete_authority_coverage_does_not_invent_an_unrequired_category(self):
        """Complete means every required category, which may be regulator-only."""
        panel = self._panel(
            source_counts={"academic": 8, "patent": 8, "market": 8},
            authority_coverage={
                "status": "complete",
                "required_categories": ["regulatory"],
            },
        )
        row = self._row(panel, "authority")
        self.assertEqual(row["tone"], "ok")
        self.assertNotIn("clinical-trial registry", row["detail"])

    def test_missing_compound_component_is_visible_as_a_warning(self):
        panel = self._panel(
            component_coverage={
                "status": "incomplete",
                "components": ["sensor networks", "edge AI inference"],
                "covered_source_ids": {"sensor networks": ["A1"]},
                "missing_components": ["edge AI inference"],
                "unchecked_components": [],
            },
        )
        row = self._row(panel, "components")
        self.assertEqual(row["tone"], "warn")
        self.assertIn("edge AI inference", row["detail"])
        self.assertEqual(panel["verdict"]["tone"], "warn")

    def test_uncheckable_component_is_not_reported_as_covered(self):
        panel = self._panel(
            component_coverage={
                "status": "unchecked",
                "components": ["advanced methods", "AI systems"],
                "covered_source_ids": {},
                "missing_components": [],
                "unchecked_components": ["advanced methods", "AI systems"],
            },
        )
        row = self._row(panel, "components")
        self.assertEqual(row["tone"], "muted")
        self.assertNotEqual(row["tone"], "ok")

    def test_an_unwritten_audit_trail_is_reported(self):
        panel = self._panel(evidence_incomplete=True)
        self.assertEqual(self._row(panel, "trail")["tone"], "warn")

    def test_figures_missing_from_their_cited_source_are_reported(self):
        panel = self._panel(claim_grounding={"checked": 12, "ungrounded": 3, "unverifiable": 5})
        row = self._row(panel, "grounding")
        self.assertEqual(row["tone"], "warn")
        self.assertIn("3", row["detail"])

    def test_reviewer_fallback_is_visible_as_a_warning(self):
        panel = self._panel(quality_review={"status": "fallback"})
        row = self._row(panel, "review")
        self.assertEqual(row["tone"], "warn")
        self.assertEqual(
            row["detail"],
            "The reviewer did not complete; the validated writer draft was delivered unchanged",
        )
        self.assertEqual(panel["verdict"]["tone"], "warn")

        zh = self._panel("Simplified Chinese", quality_review={"status": "fallback"})
        self.assertEqual(
            self._row(zh, "review")["detail"],
            "审查智能体未完成；本次交付的是原样保留的已校验撰写草稿",
        )

    def test_reviewer_fallback_adds_rejection_reason_when_recorded(self):
        from academic_agent.check_rejections import CHECK_CODES

        en_base = "The reviewer did not complete; the validated writer draft was delivered unchanged"
        zh_base = "审查智能体未完成；本次交付的是原样保留的已校验撰写草稿"

        plan = {"status": "fallback", "check": "correction_plan", "attempts": 2}
        self.assertEqual(
            self._row(self._panel(quality_review=plan), "review")["detail"],
            f"{en_base}. The reviewer's answer did not pass the analysis's checks in 2 attempts: "
            "the list of corrections could not be used.",
        )
        self.assertEqual(
            self._row(self._panel("Simplified Chinese", quality_review=plan), "review")["detail"],
            f"{zh_base}。审查员的回答 2 次都没有通过评估的检查：更正清单无法使用。",
        )

        short = {"status": "fallback", "check": "report_shortened", "attempts": 2}
        self.assertEqual(
            self._row(self._panel(quality_review=short), "review")["detail"],
            f"{en_base}. The reviewer's answer did not pass the analysis's checks in 2 attempts: "
            "the reviewed report was much shorter than the draft.",
        )
        self.assertEqual(
            self._row(self._panel("Simplified Chinese", quality_review=short), "review")["detail"],
            f"{zh_base}。审查员的回答 2 次都没有通过评估的检查：复核后的报告比草稿短得多。",
        )

        other = {"status": "fallback", "check": "other", "attempts": 2}
        self.assertEqual(
            self._row(self._panel(quality_review=other), "review")["detail"],
            f"{en_base}. The reviewer's answer did not pass the analysis's checks in 2 attempts.",
        )
        self.assertEqual(
            self._row(self._panel("Simplified Chinese", quality_review=other), "review")["detail"],
            f"{zh_base}。审查员的回答 2 次都没有通过评估的检查。",
        )

        for code in sorted(CHECK_CODES):
            review = {"status": "fallback", "check": code, "attempts": 2}
            en_detail = self._row(self._panel(quality_review=review), "review")["detail"]
            zh_detail = self._row(self._panel("Simplified Chinese", quality_review=review), "review")["detail"]
            self.assertIn("2 attempts", en_detail, code)
            self.assertNotIn(f"quality_check_{code}", en_detail, code)
            self.assertIn("2 次", zh_detail, code)
            self.assertNotIn(f"quality_check_{code}", zh_detail, code)

        # Timeout/older runs and unknown or malformed fields keep the present sentence.
        for bad in (
            {"status": "fallback", "failure_type": "TimeoutError"},
            {"status": "fallback", "check": "invented", "attempts": 2},
            {"status": "fallback", "check": "failed", "attempts": 2},
            {"status": "fallback", "check": "correction_plan", "attempts": 0},
            {"status": "fallback", "check": "correction_plan", "attempts": "2"},
        ):
            self.assertEqual(self._row(self._panel(quality_review=bad), "review")["detail"], en_base, bad)
            self.assertEqual(
                self._row(self._panel("Simplified Chinese", quality_review=bad), "review")["detail"],
                zh_base,
                bad,
            )

    def test_partial_review_is_visible_as_a_warning(self):
        panel = self._panel(
            quality_review={"status": "partial", "unapplied_corrections": 1}
        )
        row = self._row(panel, "review")
        self.assertEqual(row["tone"], "warn")
        self.assertIn("1", row["detail"])
        self.assertEqual(panel["verdict"]["tone"], "warn")

    def test_unavailable_review_is_visible_without_source_counts(self):
        panel = self._panel(quality_review={"status": "unavailable"})
        self.assertEqual(self._row(panel, "review")["tone"], "muted")

    def test_missing_review_status_is_not_invented_as_a_pass(self):
        panel = self._panel(source_counts={"academic": 8, "patent": 8, "market": 8})
        self.assertEqual(self._row(panel, "review")["tone"], "muted")

    def test_partially_unverifiable_grounding_is_not_reported_as_clean(self):
        panel = self._panel(
            claim_grounding={"checked": 5, "ungrounded": 0, "unverifiable": 7}
        )
        row = self._row(panel, "grounding")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("5", row["detail"])
        self.assertIn("7", row["detail"])

    # ── What silence is not allowed to mean ──────────────────────────────

    def test_nothing_checked_is_not_reported_as_nothing_wrong(self):
        """Zero unsupported out of zero checked. The two numbers that mean "the
        screen could not run" are the same two that mean "everything passed",
        and only one of them may be shown as a result."""
        panel = self._panel(claim_grounding={"checked": 0, "ungrounded": 0, "unverifiable": 9})
        self.assertEqual(self._row(panel, "grounding")["tone"], "muted")

    def test_a_report_the_check_cannot_read_is_not_reported_as_consistent(self):
        """consistency is absent for a non-English report: the phrase table
        reads English conclusions, so the check did not run. Absent must not
        collapse into "no disagreement found"."""
        panel = self._panel(claim_grounding={"checked": 5, "ungrounded": 0, "unverifiable": 0})
        row = self._row(panel, "consistency")
        self.assertEqual(row["tone"], "muted")
        self.assertNotIn(row["tone"], ("ok",))

    def test_an_unchecked_check_outranks_successful_source_coverage(self):
        """This is the exact shape returned by the Chinese production run.

        Both content checks were unable to run, while source collection did
        complete.  The old rank let that one successful infrastructure row
        turn the entire headline into "Nothing was flagged".
        """
        panel = self._panel(
            consistency=None,
            claim_grounding={"checked": 0, "ungrounded": 0, "unverifiable": 12},
            source_counts={"academic": 8, "patent": 8, "market": 8},
        )
        self.assertEqual(self._row(panel, "sources")["tone"], "ok")
        self.assertEqual(self._row(panel, "authority")["tone"], "muted")
        self.assertEqual(panel["verdict"]["tone"], "muted")

    def test_a_clean_run_is_called_unflagged_rather_than_verified(self):
        """The strongest thing this panel is allowed to say. These are
        heuristics over whatever retrieval happened to return; presenting that
        as verification is exactly the overclaim it was built to avoid."""
        panel = self._panel(
            consistency={"blockers": 0, "warnings": 0},
            claim_grounding={"checked": 12, "ungrounded": 0, "unverifiable": 0},
            quality_review={"status": "passed"},
            source_counts={"academic": 8, "patent": 5, "market": 6},
            authority_coverage={"status": "not_applicable"},
            component_coverage={"status": "not_applicable"},
            report_audit={"status": "completed", "findings": 0},
        )
        self.assertEqual(panel["verdict"]["tone"], "ok")
        self.assertNotIn("verified", panel["verdict"]["label"].lower())
        self.assertTrue(panel["verdict"].get("note"), "a clean verdict must carry its caveat")
        self.assertIn("not verification", panel["verdict"]["note"].lower())

    def test_a_run_with_nothing_to_report_produces_no_panel_but_one_note(self):
        """An empty payload still says the consistency check did not run,
        which is true and worth saying. What it must not do is render as an
        empty box, which reads as "checked, nothing found"."""
        panel = self._panel()
        self.assertEqual([r["id"] for r in panel["rows"]], ["consistency"])
        self.assertEqual(panel["verdict"]["tone"], "muted")

    # ── Ordering ─────────────────────────────────────────────────────────

    def test_corrupt_summary_is_distinct_from_absence_and_keeps_neighbor_findings(self):
        """Safe API defaults used to become a pass or an absent-check explanation."""
        mapping = {
            "quality_review": "review", "claim_grounding": "grounding",
            "report_audit": "report-audit", "authority_coverage": "authority",
            "component_coverage": "components", "source_counts": "sources",
            "failed_domains": "sources", "evidence_incomplete": "trail",
        }
        for field, row_id in mapping.items():
            with self.subTest(field=field):
                panel = self._panel(
                    consistency={"blockers": 1, "warnings": 0},
                    audit_metadata_unreadable=[field],
                )
                row = self._row(panel, row_id)
                self.assertEqual(row["tone"], "muted")
                self.assertIn("unreadable", row["detail"])
                self.assertEqual(self._row(panel, "consistency")["tone"], "risk")
                self.assertEqual(panel["verdict"]["tone"], "risk")

    def test_corrupt_consistency_is_not_an_english_language_exclusion(self):
        panel = self._panel(audit_metadata_unreadable=["consistency"])
        row = self._row(panel, "consistency")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("unreadable", row["detail"])
        self.assertNotIn("English", row["detail"])

    def test_two_source_faults_replace_the_default_pass_with_one_unknown_row(self):
        panel = self._panel(
            source_counts={"academic": 3, "patent": 3, "market": 3},
            failed_domains=[],
            audit_metadata_unreadable=["source_counts", "failed_domains"],
        )
        rows = [row for row in panel["rows"] if row["id"] == "sources"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tone"], "muted")
        self.assertIn("unreadable", rows[0]["detail"])

    def test_damaged_counts_do_not_hide_a_known_retrieval_failure(self):
        """Two metadata fields share the source row; one fault must not erase the other."""
        panel = self._panel(
            source_counts=None, failed_domains=["patent"],
            audit_metadata_unreadable=["source_counts"],
        )
        row = self._row(panel, "sources")
        self.assertEqual(row["tone"], "warn")
        self.assertIn("Patents", row["detail"])
        self.assertIn("unreadable", row["detail"])

    def test_the_worst_finding_decides_the_verdict(self):
        """A blocker beside three passes is still a blocker. Averaging the
        rows, or taking the first, would let one good check bury a bad one."""
        panel = self._panel(
            consistency={"blockers": 2, "warnings": 0},
            claim_grounding={"checked": 20, "ungrounded": 0, "unverifiable": 0},
            source_counts={"academic": 8},
        )
        self.assertEqual(panel["verdict"]["tone"], "risk")

    def test_a_warning_outranks_a_pass(self):
        panel = self._panel(
            consistency={"blockers": 0, "warnings": 0},
            failed_domains=["patent"],
            source_counts={"academic": 8},
        )
        self.assertEqual(panel["verdict"]["tone"], "warn")

    def test_grounding_audit_failure_is_visible_and_never_a_pass(self):
        panel = self._panel(
            claim_grounding={"status": "failed", "checked": 0, "ungrounded": 0}
        )
        row = self._row(panel, "grounding")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("no result", row["detail"].lower())

    def test_no_quantitative_claim_is_distinct_from_a_clean_check(self):
        panel = self._panel(claim_grounding={"status": "not_applicable"})
        row = self._row(panel, "grounding")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("no distinctive", row["detail"].lower())

    def test_partial_grounding_names_the_domain_that_could_not_be_checked(self):
        panel = self._panel(
            claim_grounding={
                "status": "partial", "checked": 2, "ungrounded": 0,
                "unavailable_domains": ["patent"],
            }
        )
        row = self._row(panel, "grounding")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("Patents", row["detail"])

    def test_old_run_without_grounding_status_is_explicitly_unknown(self):
        panel = self._panel(source_counts={"academic": 8, "patent": 8, "market": 8})
        row = self._row(panel, "grounding")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("not recorded", row["detail"].lower())

    def test_report_audit_findings_are_visible_as_a_warning(self):
        panel = self._panel(report_audit={"status": "completed", "findings": 2})
        row = self._row(panel, "report-audit")
        self.assertEqual(row["tone"], "warn")
        self.assertIn("2", row["detail"])

    def test_partially_unverifiable_report_audit_is_not_called_clean(self):
        panel = self._panel(
            report_audit={
                "status": "partial",
                "findings": 0,
                "citation_scope_checked": 1,
                "citation_scope_unverifiable": 4,
            }
        )
        row = self._row(panel, "report-audit")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("4", row["detail"])

    def test_unavailable_report_audit_is_not_presented_as_a_pass(self):
        panel = self._panel(report_audit={"status": "unavailable", "findings": 0})
        row = self._row(panel, "report-audit")
        self.assertEqual(row["tone"], "muted")
        self.assertIn("no result", row["detail"].lower())

    def test_report_audit_unavailable_for_language_says_it_reads_english_only(self):
        """Seen on production, 2026-12-08: every Chinese report's row read
        "did not complete" while Details gave the language as the reason."""
        audit = {"status": "unavailable", "findings": 0,
                 "reason": "unsupported_report_language"}
        english = self._row(self._panel(report_audit=audit), "report-audit")
        self.assertEqual(english["tone"], "muted")
        self.assertEqual(english["detail"], "Reads English reports only; not run on this report")
        chinese = self._row(self._panel("Simplified Chinese", report_audit=audit), "report-audit")
        self.assertEqual(chinese["tone"], "muted")
        self.assertEqual(chinese["detail"], "仅读取英文报告；未对本报告运行")
        old = self._row(self._panel("Simplified Chinese",
                                    report_audit={"status": "unavailable", "findings": 0}),
                        "report-audit")
        self.assertEqual(old["detail"], "报告审计未能完成——不对结果作出判断")

    def test_old_run_without_report_audit_is_explicitly_unknown(self):
        panel = self._panel(source_counts={"academic": 8, "patent": 8, "market": 8})
        row = self._row(panel, "report-audit")
        self.assertEqual(row["tone"], "muted")

    def test_a_count_of_one_in_the_review_and_report_audit_rows_is_singular(self):
        """#1627: these four rows still said "correction(s)", "issue(s)" and
        "segment(s)" after #1609. 1 reads in the singular in English, 0 and 2
        in the plural, and Chinese has one form for every count."""
        def review(n):
            return "review", {"quality_review": {"status": "partial", "unapplied_corrections": n}}

        def flagged(n):
            return "report-audit", {"report_audit": {"status": "completed", "findings": n}}

        def partial(n):
            return "report-audit", {"report_audit": {"status": "partial", "findings": 0,
                                                     "citation_scope_checked": n,
                                                     "citation_scope_unverifiable": 2}}

        def clear(n):
            return "report-audit", {"report_audit": {"status": "completed", "findings": 0,
                                                     "citation_scope_checked": n}}

        cases = (
            (review, "English", 0, "0 proposed corrections could not be applied exactly; those validated draft passages were preserved"),
            (review, "English", 1, "1 proposed correction could not be applied exactly; that validated draft passage was preserved"),
            (review, "English", 2, "2 proposed corrections could not be applied exactly; those validated draft passages were preserved"),
            (review, "Simplified Chinese", 1, "有 1 条建议修订无法精确定位；对应段落保留了已校验的撰写草稿"),
            (review, "Simplified Chinese", 2, "有 2 条建议修订无法精确定位；对应段落保留了已校验的撰写草稿"),
            # A count of 0 is not a finding: that run gets another row.
            (flagged, "English", 1, "1 narrow threshold or citation-scope issue needs review"),
            (flagged, "English", 2, "2 narrow threshold or citation-scope issues need review"),
            (flagged, "Simplified Chinese", 1, "有 1 项窄范围阈值或引用问题需要复核"),
            (flagged, "Simplified Chinese", 2, "有 2 项窄范围阈值或引用问题需要复核"),
            # Only the first of the two counts changes the word.
            (partial, "English", 0, "0 citation segments checked; 2 could not be decided"),
            (partial, "English", 1, "1 citation segment checked; 2 could not be decided"),
            (partial, "English", 2, "2 citation segments checked; 2 could not be decided"),
            (partial, "Simplified Chinese", 1, "已检查 1 个引用片段；另有 2 个无法判断"),
            (partial, "Simplified Chinese", 2, "已检查 2 个引用片段；另有 2 个无法判断"),
            (clear, "English", 0, "No issue in 0 checkable citation segments"),
            (clear, "English", 1, "No issue in 1 checkable citation segment"),
            (clear, "English", 2, "No issue in 2 checkable citation segments"),
            (clear, "Simplified Chinese", 1, "1 个可检查引用片段中未发现问题"),
            (clear, "Simplified Chinese", 2, "2 个可检查引用片段中未发现问题"),
        )
        for make, language, count, detail in cases:
            row_id, progress = make(count)
            with self.subTest(row=make.__name__, language=language, count=count):
                shown = self._row(self._panel(language, **progress), row_id)["detail"]
                self.assertEqual(shown, detail)
                self.assertNotIn("(s)", shown)
        checks = [line.strip() for line in _I18N_JS.read_text(encoding="utf-8").splitlines()
                  if line.strip().startswith("rel_")]
        self.assertGreater(len(checks), 50, "the scan found the list of checks")
        self.assertEqual([line for line in checks if "(s)" in line], [])

    # ── The headline and the counts beneath it ────────────────────────────

    # The checks a 2026-10-23 production run recorded: three clean, the
    # citation check partly undecidable, the report audit with nothing to do.
    _PRODUCTION_RUN = {
        "consistency": {"blockers": 0, "warnings": 0},
        "quality_review": {"status": "passed", "unapplied_corrections": 0},
        "claim_grounding": {"status": "completed", "checked": 1, "ungrounded": 0, "unverifiable": 5},
        "report_audit": {"status": "not_applicable", "findings": 0},
        "source_counts": {"academic": 3, "patent": 8, "market": 7},
        "authority_coverage": {"status": "not_applicable"},
        "component_coverage": {"status": "not_applicable"},
    }

    def test_the_headline_counts_what_the_checks_found(self):
        """That run's headline was "Too little could be checked to say":
        true, and nothing a reader could act on. It now gives the counts."""
        panel = self._panel(**self._PRODUCTION_RUN)
        self.assertEqual(panel["verdict"]["tone"], "muted")
        self.assertEqual(panel["verdict"]["label"],
                         "3 of 5 checks found no problem; 1 could not give a result; 1 doesn't cover this report")
        self.assertEqual(panel["numbers"], "Numerical claims: 1 of 6 matched the source cited for them; "
                                           "5 could not be checked automatically")

    def test_the_counts_read_the_same_in_chinese(self):
        panel = self._panel(language="Simplified Chinese", **self._PRODUCTION_RUN)
        self.assertEqual(panel["verdict"]["label"], "5 项检查中 3 项未发现问题，1 项无法给出结论，1 项不适用于本报告")
        self.assertEqual(panel["numbers"], "含数字的论断：6 条中有 1 条与所引来源一致；5 条无法自动核对")

    def test_a_check_that_does_not_cover_the_report_is_named_apart(self):
        """#1778: a Spanish report's line read "3 could not give a result",
        as if three checks had failed. Two of them never read Spanish."""
        run = {**self._PRODUCTION_RUN, "consistency": None,
               "report_audit": {"status": "unavailable", "findings": 0, "reason": "unsupported_report_language"},
               "claim_grounding": {"status": "partial", "checked": 5, "ungrounded": 0, "unverifiable": 0,
                                   "unavailable_domains": ["market"]}}
        panel = self._panel(**run)
        self.assertEqual(panel["verdict"], {
            "tone": "muted",
            "label": "2 of 5 checks found no problem; 1 could not give a result; 2 don't cover this report"})
        self.assertEqual({self._row(panel, row)["tone"] for row in ("consistency", "report-audit")}, {"muted"})
        chinese = self._panel(language="Simplified Chinese", **run)
        self.assertEqual(chinese["verdict"]["label"], "5 项检查中 2 项未发现问题，1 项无法给出结论，2 项不适用于本报告")
        # A summary that could not be read is one without a result.
        unread = self._panel(**run, audit_metadata_unreadable=["consistency"])
        self.assertEqual(unread["verdict"]["label"], "2 of 5 checks found no problem; 2 could not give a result; "
                                                     "1 doesn't cover this report")
        # An English run, which every check reads, keeps its line.
        english = self._panel(**{**run, "consistency": {"blockers": 0, "warnings": 0},
                                 "report_audit": {"status": "completed", "findings": 0, "citation_scope_checked": 3}})
        self.assertEqual(english["verdict"]["label"], "4 of 5 checks found no problem; 1 could not give a result")

    def test_nothing_checked_is_not_said_as_none_matched(self):
        """A production run of 2026-11-09 read "Numerical claims: 0 of 10
        matched the source cited for them; 10 could not be checked
        automatically". The first half reads as ten wrong figures; what
        happened is that none could be compared with anything. The line now
        says that, and that it is no finding either way. The check still
        counts as one that could not give a result, never as one that found
        no problem."""
        none = {"status": "completed", "checked": 0, "ungrounded": 0, "unverifiable": 10}
        panel = self._panel(claim_grounding=none, consistency={"blockers": 0, "warnings": 0})
        self.assertEqual(panel["numbers"], "Numerical claims: none of the 10 could be checked automatically "
                                           "against its source. That is no finding for or against them.")
        self.assertNotIn("matched", panel["numbers"])
        self.assertEqual(self._row(panel, "grounding")["tone"], "muted")
        self.assertEqual(panel["verdict"]["label"], "1 of 2 checks found no problem; 1 could not give a result")
        zh = self._panel(language="Simplified Chinese", claim_grounding=none, consistency={"blockers": 0, "warnings": 0})
        self.assertEqual(zh["numbers"], "含数字的论断：10 条都无法对照来源自动核对。这不说明它们对，也不说明它们错。")
        one = self._panel(claim_grounding={**none, "unverifiable": 1})
        self.assertEqual(one["numbers"], "Numerical claims: the only one could not be checked automatically "
                                         "against its source. That is no finding for or against it.")
        # As soon as one was checked, the line counts matches as before.
        some = self._panel(claim_grounding={"status": "completed", "checked": 1, "ungrounded": 0, "unverifiable": 9})
        self.assertEqual(some["numbers"], "Numerical claims: 1 of 10 matched the source cited for them; "
                                          "9 could not be checked automatically")
        # ...and a check that found a figure missing still says so.
        wrong = self._panel(claim_grounding={"status": "completed", "checked": 1, "ungrounded": 1, "unverifiable": 9})
        self.assertEqual(wrong["numbers"], "Numerical claims: 0 of 10 matched the source cited for them; "
                                           "1 did not; 9 could not be checked automatically")

    def test_flagged_and_conflicting_headlines_count_their_rows(self):
        warn = self._panel(claim_grounding={"status": "completed", "checked": 7, "ungrounded": 2,
                                            "unverifiable": 0},
                           consistency={"blockers": 0, "warnings": 0})
        self.assertEqual(warn["verdict"]["label"],
                         "1 of 2 checks flagged something to read before relying on this report")
        self.assertEqual(warn["numbers"], "Numerical claims: 5 of 7 matched the source cited for them; 2 did not")
        self.assertIn("2 of 7 checked numerical claims", self._row(warn, "grounding")["detail"])
        risk = self._panel(consistency={"blockers": 1, "warnings": 0},
                           quality_review={"status": "passed"})
        self.assertEqual(risk["verdict"]["label"], "1 of 2 checks found a conflict in this report")

    def test_the_chinese_headline_for_a_flagged_check_reads_as_a_sentence(self):
        """Seen on production, 2026-11-30 (tests/test_owner_look_findings.py,
        finding 5): "6 项检查中有 1 项提示了依赖本报告前值得先读的内容", the
        English "flagged something to read before relying on this report"
        put into Chinese word by word. Said as a reader would say it now."""
        warn = self._panel("Simplified Chinese",
                           claim_grounding={"status": "completed", "checked": 7, "ungrounded": 2, "unverifiable": 0},
                           consistency={"blockers": 0, "warnings": 0})
        self.assertEqual(warn["verdict"]["label"], "2 项检查中有 1 项提出了提醒，使用本报告前建议先看一下")
        self.assertNotIn("值得先读", warn["verdict"]["label"])

    def test_a_clean_headline_counts_its_checks_without_calling_them_verification(self):
        panel = self._panel(consistency={"blockers": 0, "warnings": 0},
                            quality_review={"status": "passed"},
                            claim_grounding={"status": "completed", "checked": 4, "ungrounded": 0,
                                             "unverifiable": 0})
        self.assertEqual(panel["verdict"]["label"], "All 3 checks found no problem")
        self.assertIn("not verification", panel["verdict"]["note"].lower())
        one = self._panel(consistency={"blockers": 0, "warnings": 0})
        self.assertEqual(one["verdict"]["label"], "The only check found no problem")

    def test_no_counts_line_when_there_is_nothing_countable_to_say(self):
        """A missing, failed, damaged or empty check must not become a number."""
        cases = {
            "absent": {"consistency": {"blockers": 0, "warnings": 0}},
            "failed": {"claim_grounding": {"status": "unavailable", "checked": 3, "ungrounded": 0,
                                           "unverifiable": 0}},
            "not applicable": {"claim_grounding": {"status": "not_applicable"}},
            "nothing screened": {"claim_grounding": {"status": "completed", "checked": 0, "ungrounded": 0,
                                                     "unverifiable": 0}},
            "unreadable": {"claim_grounding": {"status": "completed", "checked": 1, "ungrounded": 0,
                                               "unverifiable": 5},
                           "audit_metadata_unreadable": ["claim_grounding"]},
            "impossible": {"claim_grounding": {"status": "completed", "checked": 1, "ungrounded": 2,
                                               "unverifiable": 0}},
            "not a count": {"claim_grounding": {"status": "completed", "checked": "1", "ungrounded": 0,
                                                "unverifiable": 5}},
        }
        for name, progress in cases.items():
            with self.subTest(case=name):
                self.assertIsNone(self._panel(**progress)["numbers"])


@unittest.skipUnless(_node(), "node not installed")
class ConsistencyTabWiringTests(unittest.TestCase):
    """The seam, not the rendering.

    The last defect of this shape was a field computed correctly, stored
    correctly, returned correctly by one endpoint and dropped by another. So
    what is asserted here is that the artifact name the server serves is the
    same one the client asks for, and that the view is offered at all.
    """

    def test_the_client_requests_the_artifact_name_the_server_serves(self):
        from api.runs import _ARTIFACTS

        source = _RESULT_JS.read_text(encoding="utf-8")
        self.assertIn('getArtifact(runId, "consistency")', source)
        self.assertIn("consistency", _ARTIFACTS)

    def test_the_tab_appears_when_the_artifact_does(self):
        source = _RESULT_JS.read_text(encoding="utf-8")
        self.assertIn('artifacts.includes("consistency")', source)

    def test_the_result_view_is_given_the_whole_status_payload(self):
        """render() used to take {artifacts} alone, which is why four checks
        that were already on the payload never reached the page."""
        app = (_REPO / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("result.render(body, runId, progress, { tab: pendingTab, onTab, ownRun: mayModify(progress),", app)


class RetrievalDiagnosticsWiringTests(unittest.TestCase):
    """A failed run has no report or source registry, so its diagnostic
    artifact needs its own view rather than merely existing on disk."""

    def test_the_client_offers_and_fetches_the_server_artifact(self):
        from api.runs import _ARTIFACTS

        source = _RESULT_JS.read_text(encoding="utf-8")
        self.assertIn('artifacts.includes("retrieval")', source)
        self.assertIn('getArtifact(runId, "retrieval")', source)
        self.assertIn("retrieval", _ARTIFACTS)


class InterfaceStringParityTests(unittest.TestCase):
    """Every key added to English exists in every other interface language.

    i18n.js falls back to English for a missing key, so an untranslated string
    shows up as English text in a Chinese interface rather than as an error —
    which is survivable but silent, and silence is how it stays that way.
    """

    def _tables(self) -> dict[str, set[str]]:
        import re

        source = _I18N_JS.read_text(encoding="utf-8")
        body = source[source.index("const STRINGS = {"):source.index("const STORAGE_KEY")]
        tables: dict[str, set[str]] = {}
        current = None
        for line in body.splitlines():
            header = re.match(r'^\s{2}(?:"([^"]+)"|(\w+)):\s*\{\s*$', line)
            if header:
                current = header.group(1) or header.group(2)
                tables[current] = set()
                continue
            key = re.match(r"^\s{4}(\w+):", line)
            if key and current:
                tables[current].add(key.group(1))
        return tables

    def test_the_scan_found_both_languages(self):
        """A parity test over an empty scan passes for the wrong reason."""
        tables = self._tables()
        self.assertIn("English", tables)
        self.assertIn("Simplified Chinese", tables)
        self.assertGreater(len(tables["English"]), 50)

    def test_no_language_is_missing_an_english_key(self):
        tables = self._tables()
        english = tables["English"]
        for name, keys in tables.items():
            if name == "English":
                continue
            with self.subTest(language=name):
                self.assertEqual(sorted(english - keys), [])

    def test_no_language_carries_a_key_english_does_not(self):
        """A stale key is a translation of a string nobody shows any more."""
        tables = self._tables()
        english = tables["English"]
        for name, keys in tables.items():
            if name == "English":
                continue
            with self.subTest(language=name):
                self.assertEqual(sorted(keys - english), [])


if __name__ == "__main__":
    unittest.main()
