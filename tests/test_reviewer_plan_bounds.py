"""One over-long reviewer edit must not fail a whole run.

Regression: held-out v2 V02 rep 2 returned a correction whose find exceeded
the 2,000-character bound. The pinned evidence.py guardrail rejected the whole
plan, the single retry repeated it, and the run ended with no report.
reviewer_plan_bounds skips such an edit like an absent target instead.
"""

import json
import unittest
from types import SimpleNamespace

from academic_agent.check_rejections import CheckRejectionRecorder
from academic_agent.checkpoint_runtime import TASK_NODES
from academic_agent.evidence import ReviewerCorrection, make_reviewer_guardrail
from academic_agent.pipeline_worker import _review_quality_from_outputs
from academic_agent.reviewer_plan_bounds import (
    OVERSIZED_NOTE_PREFIX,
    bound_reviewer_guardrail,
    neutralize_oversized_corrections,
    reviewer_quality_summary,
)
from tests.test_reviewer_guardrail import _EVIDENCE_TASKS, _Output, _Task, _complete_report, _plan

EXACT_FIND = "Single-source market estimates."
EXACT_REPLACE = "The market estimate relies on one public source."
ABSENT = "- Not applied (exact target absent):"


def _run(plan: str, *, bounded: bool = True, draft: str | None = None):
    report_task = _Task(draft if draft is not None else _complete_report())
    guardrail = make_reviewer_guardrail(report_task, context_tasks=_EVIDENCE_TASKS)
    if bounded:
        guardrail = bound_reviewer_guardrail(guardrail, report_task)
    ok, result = guardrail(_Output(plan))
    return ok, (result.raw if ok else result)


def _long_broken_lists() -> dict[str, str]:
    plan = _plan(*(
        {"find": f"Claim {i} in the draft.", "replace": f"Qualified claim {i}.", "reason": "Qualify it."}
        for i in range(12)
    ))
    return {
        "comma missing in a fence": f"```json\n{plan.replace(', ', ' ', 1)}\n```",
        "broken off after a sentence": f"Here is the plan: {plan[:-20]}",
        "no braces around it": plan[1:-1],
    }


def _recorded_check(raw: str, *, draft: str | None = None) -> str:
    report_task = _Task(draft if draft is not None else _complete_report())
    guardrail = make_reviewer_guardrail(report_task, context_tasks=_EVIDENCE_TASKS)
    recorder = CheckRejectionRecorder()
    tasks = [SimpleNamespace() for _ in TASK_NODES]
    reviewer = tasks[TASK_NODES.index("reviewer")]
    reviewer.guardrail = bound_reviewer_guardrail(guardrail, report_task)
    recorder.instrument(tasks)
    reviewer.guardrail(_Output(raw))
    return recorder.failure["check"]


class WrappedPlanTests(unittest.TestCase):

    def test_one_plan_with_or_without_a_fence_applies_the_same_change(self):
        plan = _plan({"find": EXACT_FIND, "replace": EXACT_REPLACE, "reason": "Clarify {the source}."})
        for raw in (plan, f"```json\n{plan}\n```", f"Here is the plan: {plan}"):
            with self.subTest(raw=raw[:15]):
                ok, report = _run(raw)
                self.assertTrue(ok, report)
                self.assertIn(EXACT_REPLACE, report)
                self.assertNotIn(EXACT_FIND, report)

    def test_empty_fenced_plan_preserves_the_report(self):
        ok, report = _run(f"```\n{_plan()}\n```")
        self.assertTrue(ok, report)
        self.assertEqual(report, _run(_plan())[1])

    def test_fenced_oversized_correction_keeps_the_skip_note(self):
        plan = _plan(
            {"find": "x" * 2001, "replace": "y", "reason": "Too long."},
            {"find": EXACT_FIND, "replace": EXACT_REPLACE, "reason": "Qualify the estimate."},
        )
        ok, report = _run(f"```json\n{plan}\n```")
        self.assertTrue(ok, report)
        self.assertIn(EXACT_REPLACE, report)
        self.assertIn(f"{OVERSIZED_NOTE_PREFIX} Correction 1: Too long.", report)

    def test_a_report_can_contain_an_example_plan(self):
        example = _plan({"find": EXACT_FIND, "replace": EXACT_REPLACE, "reason": "Example only."})
        raw = _complete_report().replace("## References", f"```json\n{example}\n```\n\n## References")
        ok, report = _run(raw)
        self.assertTrue(ok, report)
        self.assertIn(EXACT_FIND, report.split("```json", 1)[0])
        self.assertIn(example, report)

    def test_ambiguous_or_broken_answers_ask_for_a_plan(self):
        for raw in (
            f"Two options: {_plan()} or {_plan()}",
            'Here is the plan: {"corrections": [}',
            'Here is the plan: {"corrections": [{"find": "missing fields"}]}',
            f"[{_plan()}]",
            'An unrelated object: {"version": 1}',
            "The draft looks fine.",
        ):
            with self.subTest(raw=raw):
                ok, message = _run(raw)
                self.assertFalse(ok)
                self.assertIn("Return only a JSON object with a corrections array", message)
                self.assertNotIn("Return the complete corrected report", message)

    def test_long_broken_lists_ask_for_a_plan_and_are_recorded_as_such(self):
        for name, raw in _long_broken_lists().items():
            with self.subTest(name):
                self.assertGreater(len(raw), 500)
                ok, message = _run(raw)
                self.assertFalse(ok)
                self.assertIn("Return only a JSON object with a corrections array", message)
                self.assertEqual(_recorded_check(raw), "correction_plan")

    def test_broken_reports_with_headings_keep_their_messages(self):
        draft = _complete_report() + "\n" + "More detail on the market. " * 200
        for raw, expected in (
            ("# Report\n\nA short summary.", "Report is too short ("),
            (_complete_report(), "Report shrank too much ("),
        ):
            with self.subTest(expected):
                ok, message = _run(raw, draft=draft)
                self.assertFalse(ok)
                self.assertTrue(message.startswith("Reviewer output has blocking issues:"), message)
                self.assertIn(expected, message)
                self.assertEqual(_recorded_check(raw, draft=draft), "report_shortened")


class OversizedCorrectionTests(unittest.TestCase):

    def test_long_find_is_skipped_and_the_other_corrections_still_apply(self):
        ok, report = _run(_plan(
            {"find": EXACT_FIND, "replace": EXACT_REPLACE, "reason": "Qualify the market evidence boundary."},
            {"find": "x" * 2001, "replace": "y", "reason": "Rewrite the whole technology section."},
            {"find": "A sentence absent from the draft.", "replace": "z", "reason": "Qualify a claim."},
        ))

        self.assertTrue(ok, report)
        self.assertIn(EXACT_REPLACE, report)
        self.assertNotIn(EXACT_FIND, report)
        notes = report.rpartition("## Reviewer Notes")[2]
        # Numbers follow the model's own plan, so the third item stays "Correction 3".
        self.assertIn(f"- {OVERSIZED_NOTE_PREFIX} Correction 2: Rewrite the whole technology section.", notes)
        self.assertIn(f"{ABSENT} Correction 3: Qualify a claim.", notes)
        self.assertIn("- Applied: Qualify the market evidence boundary.", notes)
        self.assertEqual(reviewer_quality_summary(report), {"status": "partial", "unapplied_corrections": 2})

    def test_long_replace_is_skipped_and_its_target_kept(self):
        ok, report = _run(_plan({"find": EXACT_FIND, "replace": "w" * 2001, "reason": "Expand the limitation."}))

        self.assertTrue(ok, report)
        self.assertIn(EXACT_FIND, report)
        self.assertNotIn("w" * 2001, report)
        notes = report.rpartition("## Reviewer Notes")[2]
        self.assertNotIn("No corrections required.", notes)
        self.assertIn(f"- {OVERSIZED_NOTE_PREFIX} Correction 1: Expand the limitation.", notes)
        self.assertEqual(reviewer_quality_summary(report), {"status": "partial", "unapplied_corrections": 1})

    def test_pinned_guardrail_alone_still_rejects_the_plan(self):
        """evidence.py is unchanged (frozen OpenAlex runners pin its bytes); the wrapper salvages."""
        plan = _plan({"find": "x" * 2001, "replace": "y", "reason": "Too long."})
        ok, message = _run(plan, bounded=False)
        self.assertFalse(ok)
        self.assertIn("string_too_long", message)

    def test_any_other_defect_still_rejects_the_plan(self):
        for other in (
            {"find": EXACT_FIND, "replace": "q"},                                   # missing reason
            {"find": EXACT_FIND, "replace": "q", "reason": "ok reason", "x": 1},    # extra field
            {"find": EXACT_FIND, "replace": "q", "reason": "r" * 301},              # reason too long
        ):
            with self.subTest(other=other):
                ok, message = _run(_plan({"find": "x" * 2001, "replace": "y", "reason": "Too long."}, other))
                self.assertFalse(ok)
                self.assertIn("Reviewer patch plan is invalid JSON", message)

    def test_valid_plans_and_legacy_markdown_pass_through_untouched(self):
        valid = _plan({"find": EXACT_FIND, "replace": EXACT_REPLACE, "reason": "Qualify the boundary."})
        for raw in (valid, "# Legacy full Markdown review", '{"corrections": []}', "{not json"):
            with self.subTest(raw=raw[:30]):
                self.assertEqual(neutralize_oversized_corrections(raw), (raw, []))

    def test_skipped_edit_becomes_a_noop_at_its_own_position(self):
        raw = _plan(
            {"find": "a", "replace": "b", "reason": "First edit."},
            {"find": "x" * 2001, "replace": "y", "reason": "Too long."},
        )
        rewritten, notes = neutralize_oversized_corrections(raw)
        items = json.loads(rewritten)["corrections"]
        self.assertEqual(items[0], {"find": "a", "replace": "b", "reason": "First edit."})
        self.assertEqual(items[1]["find"], items[1]["replace"])
        self.assertEqual(notes, [f"{OVERSIZED_NOTE_PREFIX} Correction 2: Too long."])

    def test_note_states_the_bound_the_model_enforces(self):
        for name in ("find", "replace"):
            bounds = {getattr(m, "max_length", None) for m in ReviewerCorrection.model_fields[name].metadata}
            self.assertIn(2000, bounds)
        self.assertIn("2,000 characters", OVERSIZED_NOTE_PREFIX)


class WiringTests(unittest.TestCase):

    def test_worker_status_counts_skipped_edits_as_partial(self):
        tasks = [SimpleNamespace(raw=f"t{i}") for i in range(4)]
        tasks.append(SimpleNamespace(raw=(
            "reviewed report\n\n## Reviewer Notes\n\n"
            f"- {OVERSIZED_NOTE_PREFIX} Correction 1: Rewrite the whole section."
        )))
        self.assertEqual(_review_quality_from_outputs(tasks), {"status": "partial", "unapplied_corrections": 1})

    def test_the_crew_reviewer_uses_the_bounded_guardrail(self):
        import os
        from unittest import mock

        from academic_agent.crew import AcademicAgent
        from tests.test_crew_wiring import _make_collection

        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_MODEL": "deepseek-chat"}):
            reviewer = AcademicAgent(_make_collection()).crew().tasks[4]
        self.assertEqual(reviewer.guardrail.__qualname__, "bound_reviewer_guardrail.<locals>.validate_review")

    def test_crew_reviewer_guardrail_strips_redundant_bold_marks(self):
        import os
        from unittest import mock

        from academic_agent.crew import AcademicAgent
        from tests.test_crew_wiring import _make_collection

        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key", "DEEPSEEK_MODEL": "deepseek-chat"}):
            crew = AcademicAgent(_make_collection()).crew()
        report_task = crew.tasks[3]
        reviewer = crew.tasks[4]
        report_task.output = _Output(
            _complete_report().replace(
                "Single-source market estimates.",
                "Single-source market estimates.\n\n**G1**: hold 80 °C.",
            )
        )
        plan = _plan({"find": "G1", "replace": "**G1 (APPROVED)**", "reason": "Mark gate approved."})
        ok, result = reviewer.guardrail(_Output(plan))
        self.assertTrue(ok, result)
        self.assertIn("**G1 (APPROVED)**: hold 80 °C.", result.raw)
        self.assertNotIn("****", result.raw)


class BoldMarkTests(unittest.TestCase):

    def _draft_with(self, line: str) -> str:
        return _complete_report().replace(
            "Single-source market estimates.",
            f"Single-source market estimates.\n\n{line}",
        )

    def test_issue_table_cases_do_not_double_bold_marks(self):
        draft = self._draft_with("**G1**: hold 80 °C.")
        cases = [
            ("G1**: hold 80 °C", "**G1 (APPROVED)**: hold 80 °C"),
            ("G1", "**G1 (APPROVED)"),
            ("G1", "**G1 (APPROVED)**"),
        ]
        for find, replace in cases:
            with self.subTest(find=find, replace=replace):
                ok, report = _run(
                    _plan({"find": find, "replace": replace, "reason": "Mark gate approved."}),
                    draft=draft,
                )
                self.assertTrue(ok, report)
                self.assertIn("**G1 (APPROVED)**: hold 80 °C.", report)
                self.assertNotIn("****", report)

    def test_replacement_after_closed_bold_pair_keeps_both_pairs(self):
        draft = self._draft_with("**G1**hold 80 °C.")
        ok, report = _run(
            _plan({"find": "hold", "replace": "**APPROVED: hold**", "reason": "Highlight action."}),
            draft=draft,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1****APPROVED: hold** 80 °C.", report)

    def test_replacing_whole_bold_word_keeps_its_marks(self):
        draft = self._draft_with("**G1**: hold 80 °C.")
        ok, report = _run(
            _plan({"find": "**G1**", "replace": "**G1 (APPROVED)**", "reason": "Mark gate approved."}),
            draft=draft,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1 (APPROVED)**: hold 80 °C.", report)

    def test_two_changes_on_one_line_with_bold_added_or_removed(self):
        # Both edits inside separate bold spans on one line
        draft = self._draft_with("**G1**: **hold** 80 °C.")
        ok, report = _run(
            _plan(
                {"find": "G1", "replace": "**G1 (APPROVED)**", "reason": "Approve gate."},
                {"find": "hold", "replace": "**maintain**", "reason": "Refine verb."},
            ),
            draft=draft,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1 (APPROVED)**: **maintain** 80 °C.", report)

        # First edit adds bold marks; second edit inside a later bold span stays clean
        draft_add = self._draft_with("G1: **hold** 80 °C.")
        ok, report = _run(
            _plan(
                {"find": "G1:", "replace": "**G1**:", "reason": "Emphasize gate."},
                {"find": "hold", "replace": "**maintain**", "reason": "Refine verb."},
            ),
            draft=draft_add,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1**: **maintain** 80 °C.", report)

        # First edit flips bold parity (odd -> even) before the second edit on the same line
        draft_flip = self._draft_with("G1: **hold** 80 °C.")
        ok, report = _run(
            _plan(
                {"find": "G1: ", "replace": "**G1: ", "reason": "Open bold before label."},
                {"find": "hold", "replace": "**maintain**", "reason": "Refine verb."},
            ),
            draft=draft_flip,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1: ****maintain**** 80 °C.", report)

        # First edit flips bold parity (even -> odd) before the second edit on the same line
        draft_unflip = self._draft_with("**G1: **hold** 80 °C.")
        ok, report = _run(
            _plan(
                {"find": "**G1: ", "replace": "G1: ", "reason": "Remove stray bold mark."},
                {"find": "hold", "replace": "**maintain**", "reason": "Refine verb."},
            ),
            draft=draft_unflip,
        )
        self.assertTrue(ok, report)
        self.assertIn("G1: **maintain** 80 °C.", report)
        self.assertNotIn("****", report)

        # First edit removes bold marks; second edit inside a later bold span stays clean
        draft_remove = self._draft_with("**G1**: **hold** 80 °C.")
        ok, report = _run(
            _plan(
                {"find": "**G1**", "replace": "G1", "reason": "De-emphasize gate."},
                {"find": "hold", "replace": "**maintain**", "reason": "Refine verb."},
            ),
            draft=draft_remove,
        )
        self.assertTrue(ok, report)
        self.assertIn("G1: **maintain** 80 °C.", report)

    def test_change_without_bold_marks_matches_unbounded_output(self):
        plan = _plan({"find": EXACT_FIND, "replace": EXACT_REPLACE, "reason": "Qualify the market evidence boundary."})
        ok_bounded, report_bounded = _run(plan, bounded=True)
        ok_unbounded, report_unbounded = _run(plan, bounded=False)
        self.assertTrue(ok_bounded)
        self.assertTrue(ok_unbounded)
        self.assertEqual(report_bounded, report_unbounded)

    def test_unapplied_earlier_edit_does_not_affect_later_bold_edit(self):
        draft = self._draft_with("**G1**: hold 80 °C. Repeated token. Repeated token.")
        ok, report = _run(
            _plan(
                {"find": "**missing**", "replace": "**nope**", "reason": "Missing target."},
                {"find": "G1", "replace": "**G1 (APPROVED)**", "reason": "Approve gate."},
            ),
            draft=draft,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1 (APPROVED)**: hold 80 °C.", report)
        self.assertNotIn("****", report)

        ok_dup, msg_dup = _run(
            _plan(
                {"find": "Repeated token", "replace": "**Repeated**", "reason": "Ambiguous."},
                {"find": "G1", "replace": "**G1 (APPROVED)**", "reason": "Approve gate."},
            ),
            draft=draft,
        )
        self.assertFalse(ok_dup)
        self.assertIn("occurs 2 times", msg_dup)

    def test_adjacent_bold_span_after_target_is_not_mistaken_for_closing_mark(self):
        draft = self._draft_with("**G1****80 °C**")
        ok, report = _run(
            _plan({"find": "G1**", "replace": "G1 (APPROVED)**", "reason": "Approve gate."}),
            draft=draft,
        )
        self.assertTrue(ok, report)
        self.assertIn("**G1 (APPROVED)****80 °C**", report)


if __name__ == "__main__":
    unittest.main()
