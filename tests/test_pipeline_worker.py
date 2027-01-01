"""Tests for pipeline_worker.py — the subprocess entry point every run executes.

Most of this module lived as closures inside main(), unreachable from outside
it and so untestable, which is the actual reason it sat at 0% coverage rather
than nobody having gotten to it. Two pieces of internal logic were pulled out
as module-level functions with no behaviour change, and are tested directly
here; main() itself is tested end to end with the crew mocked out, since it is
an orchestration function and its job is to call the right things in the right
order, not to compute anything.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from academic_agent.pipeline_worker import (
    _IDX_REVIEW,
    _IDX_SCORING,
    _merge_status_fields,
    _merge_usage_snapshots,
    _usage_accounting_snapshot,
    _recover_from_reviewer_failure,
    _review_quality_from_outputs,
    _select_report_and_scores,
    _strip_report_preamble,
)
from academic_agent.run_spec import DecisionContext, RunSpec
from academic_agent.source_clients import SourceCollectionError


def _task(raw: str) -> SimpleNamespace:
    return SimpleNamespace(raw=raw)


class SelectReportAndScoresTests(unittest.TestCase):
    """The branch a real bug would hide in: picking the wrong element out of
    tasks_output silently persists the wrong text with no exception anywhere."""

    def test_full_run_reads_review_and_scoring(self):
        tasks = [_task(f"t{i}") for i in range(6)]
        report, scores = _select_report_and_scores(tasks, fallback_raw="unused")
        self.assertEqual(report, tasks[_IDX_REVIEW].raw)
        self.assertEqual(scores, tasks[_IDX_SCORING].raw)

    def test_indices_are_not_accidentally_swapped(self):
        """Review and scoring must come from distinct, correctly-ordered tasks."""
        tasks = [_task(f"t{i}") for i in range(6)]
        report, scores = _select_report_and_scores(tasks, fallback_raw="unused")
        self.assertEqual(report, "t4")
        self.assertEqual(scores, "t5")

    def test_scoring_crashed_report_still_saved(self):
        """Exactly 5 tasks: the reviewer finished, the scorer did not run."""
        tasks = [_task(f"t{i}") for i in range(5)]
        report, scores = _select_report_and_scores(tasks, fallback_raw="unused")
        self.assertEqual(report, tasks[_IDX_REVIEW].raw)
        self.assertIsNone(scores)

    def test_review_crashed_falls_back_to_last_available_task(self):
        """Fewer than 5 tasks but at least 2: no reviewer output exists yet,
        so the best available text is whatever the last task produced."""
        tasks = [_task(f"t{i}") for i in range(3)]
        report, scores = _select_report_and_scores(tasks, fallback_raw="unused")
        self.assertEqual(report, tasks[-1].raw)
        self.assertIsNone(scores)

    def test_almost_nothing_completed_uses_the_crew_result(self):
        """Fewer than 2 tasks: fall back to the crew's own top-level raw text
        rather than indexing into a list that cannot answer the question."""
        report, scores = _select_report_and_scores([], fallback_raw="crew-level")
        self.assertEqual(report, "crew-level")
        self.assertIsNone(scores)

    def test_single_task_also_uses_the_fallback(self):
        report, scores = _select_report_and_scores([_task("t0")], fallback_raw="crew-level")
        self.assertEqual(report, "crew-level")
        self.assertIsNone(scores)

    def test_extra_tasks_do_not_shift_the_indices(self):
        """A task appended after scoring must not be mistaken for it."""
        tasks = [_task(f"t{i}") for i in range(7)]
        report, scores = _select_report_and_scores(tasks, fallback_raw="unused")
        self.assertEqual(report, "t4")
        self.assertEqual(scores, "t5")


class StripReportPreambleTests(unittest.TestCase):
    def test_uses_the_last_portuguese_title_before_the_summary(self):
        from academic_agent.report_display import HEADING_TRANSLATIONS

        report = (
            "# Avaliação da comercialização da pesquisa acadêmica:X\n\n"
            "## Resumo executivo\n\nTexto [A1].\n"
        )
        preamble = (
            'I need produce complete report.\n\n'
            'Potential title: "# Avaliação da comercialização da pesquisa acadêmica:X" Must exactly.\n\n'
            "I'll proceed."
        )
        self.assertEqual(_strip_report_preamble(preamble + report, HEADING_TRANSLATIONS["Portuguese"]), report)

    def test_empty_headings_use_english(self):
        report = "# Academic Commercialization Assessment: X\n\n## Executive Summary\n\nText [A1].\n"
        self.assertEqual(_strip_report_preamble("Thinking first.\n\n" + report, []), report)

    def test_uses_the_first_summary_line_and_preserves_crlf_and_trailing_space(self):
        title = "# Academic Commercialization Assessment: X"
        summary = "## Executive Summary"
        report = f"{title}\r\n\r\n{summary}\r\n\r\nQuoting {title}\r\n\r\n{summary}\r\nText.  \r\n"
        preamble = f"I should write {summary} later.\r\n"
        self.assertEqual(_strip_report_preamble(preamble + report, []), report)

    def test_ambiguous_report_starts_are_preserved(self):
        title = "# Academic Commercialization Assessment: X"
        summary = "## Executive Summary"
        report = f"{title}\n\n{summary}\n\nText.\n"
        cases = {
            "whitespace before title": " \t\n\n" + report,
            "missing summary": f"Notes.\n{title}\nText.\n",
            "inline summary only": f"Notes.\n{title}\nThis mentions {summary}.\n",
            "missing title": f"Notes.\n{summary}\nText.\n",
            "title below summary": f"Notes.\n{summary}\n{title}\nText.\n",
            "earlier heading": "Notes.\n## Introduction\n\n" + report,
        }
        for name, original in cases.items():
            with self.subTest(name=name):
                self.assertEqual(_strip_report_preamble(original, []), original)

    def test_incomplete_heading_pairs_are_preserved(self):
        report = "Notes.\n# Some title\n\n## Executive Summary\n\nText.\n"
        for headings in (("# Some title",), ("", "## Executive Summary"), ("# Some title", "")):
            with self.subTest(headings=headings):
                self.assertEqual(_strip_report_preamble(report, headings), report)

    def test_title_first_reports_are_preserved_in_every_supported_language(self):
        from academic_agent.report_display import HEADING_TRANSLATIONS

        heading_sets = {"English": ("# Academic Commercialization Assessment:", "## Executive Summary")}
        heading_sets.update(HEADING_TRANSLATIONS)
        for language, headings in heading_sets.items():
            with self.subTest(language=language):
                report = f"{headings[0]} X\n\n{headings[1]}\n\nText.  \n"
                self.assertEqual(_strip_report_preamble(report, [] if language == "English" else headings), report)


class ReviewQualityTests(unittest.TestCase):
    """Review completion must survive the task-output to status seam."""

    def test_unapplied_exact_target_is_partial_not_passed(self):
        tasks = [_task(f"t{i}") for i in range(4)]
        tasks.append(
            _task(
                "reviewed report\n\n## Reviewer Notes\n\n"
                "- Not applied (exact target absent): Correction 2: "
                "Qualify an unsupported statement."
            )
        )

        quality = _review_quality_from_outputs(tasks)

        self.assertEqual(quality["status"], "partial")
        self.assertEqual(quality["unapplied_corrections"], 1)

    def test_missing_reviewer_output_is_unavailable_not_passed(self):
        quality = _review_quality_from_outputs([_task(f"t{i}") for i in range(4)])

        self.assertEqual(quality["status"], "unavailable")

    def test_empty_reviewer_output_is_unavailable_not_passed(self):
        tasks = [_task(f"t{i}") for i in range(4)] + [_task("")]

        quality = _review_quality_from_outputs(tasks)

        self.assertEqual(quality["status"], "unavailable")


class ReviewerFallbackTests(unittest.TestCase):
    """Recovery is allowed only at the Task 4 → Task 5 seam."""

    def _crew(self):
        tasks = [SimpleNamespace(output=_task(f"t{i}")) for i in range(4)]
        review = SimpleNamespace(output=None)
        scoring = SimpleNamespace(
            output=None,
            context=tasks[:3],
            callback=object(),
        )
        tasks.extend([review, scoring])
        crew_callback = object()
        crew = SimpleNamespace(tasks=tasks, task_callback=crew_callback)

        def execute_sync(*, context):
            self.assertEqual(context, "evidence context")
            self.assertIsNone(scoring.callback)
            self.assertIsNone(crew.task_callback)
            scoring.output = _task("score")
            return scoring.output

        scoring.execute_sync = execute_sync
        return crew, scoring, crew_callback

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_validated_draft_and_independent_score_survive_reviewer_failure(self, _aggregate):
        crew, scoring, crew_callback = self._crew()
        original_scoring_callback = scoring.callback
        completed = []

        recovered = _recover_from_reviewer_failure(
            crew, RuntimeError("guardrail exhausted"), task_complete=completed.append
        )

        self.assertIsNotNone(recovered)
        outputs, quality = recovered
        self.assertEqual(outputs[_IDX_REVIEW].raw, "t3")
        self.assertEqual(outputs[_IDX_SCORING].raw, "score")
        self.assertEqual(quality["status"], "fallback")
        self.assertEqual(len(completed), 2)
        self.assertIs(scoring.callback, original_scoring_callback)
        self.assertIs(crew.task_callback, crew_callback)

    def test_missing_validated_draft_is_not_recoverable(self):
        crew, _scoring, _callback = self._crew()
        crew.tasks[3].output = None
        self.assertIsNone(
            _recover_from_reviewer_failure(crew, RuntimeError("writer failed"))
        )

    def test_completed_reviewer_is_not_misclassified_as_reviewer_failure(self):
        crew, _scoring, _callback = self._crew()
        crew.tasks[_IDX_REVIEW].output = _task("reviewed")
        self.assertIsNone(
            _recover_from_reviewer_failure(crew, RuntimeError("scorer failed"))
        )

    def _merge(self, existing, **overrides):
        base = dict(
            stage="s", done=False, error=None, output_language=None,
            source_counts=None, topic=None,
        )
        base.update(overrides)
        return _merge_status_fields(existing, **base)

    def test_output_language_survives_an_error_write_that_omits_it(self):
        existing = {"output_language": "Simplified Chinese"}
        data = self._merge(existing, stage="Error", done=True, error="review failed")
        self.assertEqual(data["output_language"], "Simplified Chinese")

    def test_explicit_output_language_still_overrides_the_sticky_value(self):
        existing = {"output_language": "Simplified Chinese"}
        data = self._merge(existing, output_language="English")
        self.assertEqual(data["output_language"], "English")

    def test_quality_review_state_survives_later_writes(self):
        existing = {"quality_review": {"status": "fallback"}}
        data = self._merge(existing, stage="Done", done=True)
        self.assertEqual(data["quality_review"]["status"], "fallback")

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_callbacks_are_restored_when_fallback_scoring_fails(self, _aggregate):
        crew, scoring, crew_callback = self._crew()
        original_scoring_callback = scoring.callback

        def fail(*, context):
            raise RuntimeError(f"scorer failed with {context}")

        scoring.execute_sync = fail
        with self.assertRaisesRegex(RuntimeError, "scorer failed"):
            _recover_from_reviewer_failure(crew, RuntimeError("reviewer failed"))

        self.assertIs(scoring.callback, original_scoring_callback)
        self.assertIs(crew.task_callback, crew_callback)

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_reviewer_rejection_is_saved_in_quality_review_and_cleared(self, _aggregate):
        from academic_agent.check_rejections import CheckRejectionRecorder

        crew, _scoring, _crew_callback = self._crew()
        message = (
            "Reviewer patch plan is invalid JSON: secret-draft-quote. "
            "Return only a JSON object with a corrections array; each item needs exact find, replace, and reason strings."
        )
        crew.tasks[_IDX_REVIEW].guardrail = crew.tasks[_IDX_REVIEW]._guardrail = lambda _o: (False, message)
        crew.tasks[_IDX_REVIEW].guardrail_max_retries = 1
        recorder = CheckRejectionRecorder()
        recorder.instrument(crew.tasks)
        for _ in range(2):
            crew.tasks[_IDX_REVIEW]._guardrail(SimpleNamespace(raw="{}"))

        recovered = _recover_from_reviewer_failure(
            crew, RuntimeError("guardrail exhausted"), check_rejections=recorder
        )

        self.assertIsNotNone(recovered)
        _outputs, quality = recovered
        self.assertEqual(quality["status"], "fallback")
        self.assertEqual(quality["check"], "correction_plan")
        self.assertEqual(quality["attempts"], 2)
        self.assertNotIn("secret-draft-quote", json.dumps(quality))
        self.assertIsNone(recorder.failure)

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_scorer_failure_after_reviewer_recovery_records_scorer_not_reviewer(self, _aggregate):
        from academic_agent.check_rejections import CheckRejectionRecorder

        crew, scoring, _crew_callback = self._crew()
        plan_error = (
            "Reviewer patch plan could not be applied. "
            "Return only a JSON object with a corrections array; each item needs exact find, replace, and reason strings."
        )
        scorer_error = "Return exactly one valid JSON object matching the score schema"
        crew.tasks[_IDX_REVIEW].guardrail = crew.tasks[_IDX_REVIEW]._guardrail = lambda _o: (False, plan_error)
        crew.tasks[_IDX_REVIEW].guardrail_max_retries = 1
        scoring.guardrail = scoring._guardrail = lambda _o: (False, scorer_error)
        scoring.guardrail_max_retries = 2

        recorder = CheckRejectionRecorder()
        recorder.instrument(crew.tasks)
        for _ in range(2):
            crew.tasks[_IDX_REVIEW]._guardrail(SimpleNamespace(raw="{}"))

        def fail_scoring(*, context):
            for _ in range(3):
                scoring._guardrail(SimpleNamespace(raw="{}"))
            raise RuntimeError("Task failed guardrail validation after 2 retries")

        scoring.execute_sync = fail_scoring
        with self.assertRaisesRegex(RuntimeError, "guardrail validation"):
            _recover_from_reviewer_failure(
                crew, RuntimeError("reviewer guardrail exhausted"), check_rejections=recorder
            )

        self.assertEqual(
            recorder.failure,
            {"agent": "scorer", "check": "analysis_format", "attempts": 3},
        )

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_reviewer_failure_without_rejected_answer_saves_no_check(self, _aggregate):
        from academic_agent.check_rejections import CheckRejectionRecorder

        crew, _scoring, _crew_callback = self._crew()
        crew.tasks[_IDX_REVIEW].guardrail = crew.tasks[_IDX_REVIEW]._guardrail = lambda o: (True, o)
        crew.tasks[_IDX_REVIEW].guardrail_max_retries = 1
        recorder = CheckRejectionRecorder()
        recorder.instrument(crew.tasks)

        recovered = _recover_from_reviewer_failure(
            crew, TimeoutError("stage deadline reached"), check_rejections=recorder
        )

        self.assertIsNotNone(recovered)
        _outputs, quality = recovered
        self.assertEqual(quality["status"], "fallback")
        self.assertNotIn("check", quality)
        self.assertNotIn("attempts", quality)
        self.assertIsNone(recorder.failure)




class MergeStatusFieldsTests(unittest.TestCase):
    """topic and source_counts are set once, early, and must survive every
    later status write that does not repeat them."""

    def _merge(self, existing, **overrides):
        base = dict(stage="s", done=False, error=None, output_language=None,
                    source_counts=None, topic=None)
        base.update(overrides)
        return _merge_status_fields(existing, **base)

    def test_sticky_fields_survive_a_call_that_omits_them(self):
        existing = {"topic": "batteries", "source_counts": {"academic": 5}}
        data = self._merge(existing, stage="Phase 2")
        self.assertEqual(data["topic"], "batteries")
        self.assertEqual(data["source_counts"], {"academic": 5})
        self.assertEqual(data["stage"], "Phase 2")

    def test_pipeline_revision_is_first_write_wins(self):
        """A deployment cannot rewrite the identity of an already-started run.

        Status is rewritten at every stage, so both omission and an accidental
        conflicting update must preserve the worker revision recorded first.
        """
        original = "git:0123456789abcdef0123456789abcdef01234567"
        data = self._merge({"pipeline_revision": original}, stage="Agent 4")
        self.assertEqual(data["pipeline_revision"], original)

        conflicting = "git:fedcba9876543210fedcba9876543210fedcba98"
        data = self._merge(
            {"pipeline_revision": original}, pipeline_revision=conflicting
        )
        self.assertEqual(data["pipeline_revision"], original)

    def test_evidence_incomplete_warning_survives_later_writes(self):
        """It is set once, mid-run, by the only code that can discover it —
        every later status write would otherwise erase the warning."""
        existing = {"evidence_incomplete": True}
        data = self._merge(existing, stage="Agent 6")
        self.assertTrue(data["evidence_incomplete"])

    def test_observability_state_survives_every_stage_write(self):
        """The trace id is created before retrieval and finalized after the
        crew. Intermediate writes must not erase the only correlation key a
        polling client can receive."""
        existing = {
            "observability": {"state": "active", "trace_id": "a" * 32}
        }
        data = self._merge(existing, stage="Agent 4")
        self.assertEqual(data["observability"], existing["observability"])

    def test_authority_coverage_survives_every_stage_write(self):
        existing = {"authority_coverage": {"status": "incomplete"}}
        data = self._merge(existing, stage="Agent 4")
        self.assertEqual(data["authority_coverage"], existing["authority_coverage"])

    def test_component_coverage_survives_every_stage_write(self):
        existing = {"component_coverage": {"status": "incomplete"}}
        data = self._merge(existing, stage="Agent 4")
        self.assertEqual(data["component_coverage"], existing["component_coverage"])

    def test_evidence_gap_shadow_survives_every_stage_write(self):
        existing = {"evidence_gap_shadow": {"gate_state": "eligible"}}
        data = self._merge(existing, stage="Agent 4")
        self.assertEqual(data["evidence_gap_shadow"], existing["evidence_gap_shadow"])

    def test_decision_gate_survives_every_stage_write(self):
        existing = {"decision_gate": {"status": "checked", "mode": "orientation"}}
        data = self._merge(existing, stage="Agent 4")
        self.assertEqual(data["decision_gate"], existing["decision_gate"])

    def test_thinking_required_survives_every_stage_write(self):
        """Marked once the model refuses non-thinking mode; the API reads it
        at the next launch of that model (api/runs.py _thinking_required)."""
        data = self._merge({"thinking_required": True}, stage="Agent 6")
        self.assertIs(data.get("thinking_required"), True)

    def test_a_new_value_overwrites_the_sticky_one(self):
        existing = {"topic": "old topic"}
        data = self._merge(existing, topic="new topic")
        self.assertEqual(data["topic"], "new topic")

    def test_first_call_has_nothing_to_stick(self):
        data = self._merge({}, topic="batteries")
        self.assertEqual(data["topic"], "batteries")

    def test_absent_sticky_fields_are_not_fabricated(self):
        """No prior topic and none passed now: the key must not appear as None
        and overwrite a value a concurrent writer might still be setting."""
        data = self._merge({})
        self.assertNotIn("topic", data)
        self.assertNotIn("source_counts", data)

    def test_terminal_fields_are_always_set_from_the_call(self):
        existing = {"done": True, "error": "stale error"}
        data = self._merge(existing, stage="Done", done=True)
        self.assertTrue(data["done"])
        self.assertIsNone(data["error"])   # not stuck from a previous failed run

    def test_usage_accounting_and_runtime_budget_remain_sticky(self):
        existing = {
            "usage_accounting": {"state": "lower_bound"},
            "runtime_budget": {"state": "active"},
        }
        data = self._merge(existing, stage="Agent 5")
        self.assertEqual(data["usage_accounting"]["state"], "lower_bound")
        self.assertEqual(data["runtime_budget"]["state"], "active")


class UsageSnapshotMergeTests(unittest.TestCase):
    """A later callback cannot make already observed provider usage shrink."""

    def test_same_agent_counters_and_cost_are_monotonic(self):
        previous = {
            "agents": [{
                "role": "Academic", "model": "qwen3.5-plus",
                "total_tokens": 100, "requests": 1, "cost_usd": 0.01,
            }],
            "total_tokens": 100,
            "total_requests": 1,
            "cost_usd": 0.01,
            "cost_complete": True,
        }
        stale = {
            "agents": [{
                "role": "Academic", "model": "qwen3.5-plus",
                "total_tokens": 80, "requests": 0, "cost_usd": 0.008,
            }],
            "total_tokens": 80,
            "total_requests": 0,
            "cost_usd": 0.008,
            "cost_complete": True,
        }

        merged = _merge_usage_snapshots(previous, stale)

        self.assertEqual(merged["total_tokens"], 100)
        self.assertEqual(merged["total_requests"], 1)
        self.assertEqual(merged["cost_usd"], 0.01)

    def test_new_agent_is_added_without_erasing_existing_agent(self):
        first = {
            "agents": [{"role": "Academic", "model": "m", "total_tokens": 3}],
            "cost_complete": True,
        }
        second = {
            "agents": [{"role": "Patent", "model": "m", "total_tokens": 7}],
            "cost_complete": False,
            "unpriced_models": ["m"],
        }

        merged = _merge_usage_snapshots(first, second)

        self.assertEqual(merged["total_tokens"], 10)
        self.assertEqual(
            [agent["role"] for agent in merged["agents"]],
            ["Academic", "Patent"],
        )
        self.assertFalse(merged["cost_complete"])

    def test_collection_error_is_unavailable_not_complete(self):
        accounting = _usage_accounting_snapshot(
            {"collection_error": "RuntimeError: metrics unavailable"},
            stage="Done",
            run_complete=True,
            in_flight_request_may_have_spent=False,
        )

        self.assertEqual(accounting["state"], "unavailable")
        self.assertTrue(accounting["run_complete"])


class MainEndToEndTests(unittest.TestCase):
    """main() is an orchestrator: these check that it calls the right things
    in the right order and leaves the right artifacts, with the crew itself
    mocked out entirely."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.output_root = Path(self._tmp.name)

        self._source_collection = MagicMock()
        self._source_collection.academic_sources = []
        self._source_collection.patent_sources = []
        self._source_collection.market_sources = []
        self._source_collection.output_language = "English"
        self._source_collection.localized_headings = []
        self._source_collection.display_topic = "a topic"
        self._source_collection.topic = "a topic"
        self._source_collection.failed_domains = {}
        self._source_collection.authority_coverage.model_dump.return_value = {
            "status": "not_applicable",
            "required_categories": [],
            "covered_source_ids": {},
            "missing_categories": [],
        }
        self._source_collection.authority_coverage.missing_categories = []
        self._source_collection.component_coverage.model_dump.return_value = {
            "status": "incomplete",
            "components": ["sensor networks", "edge AI inference"],
            "covered_source_ids": {"sensor networks": ["A1"]},
            "missing_components": ["edge AI inference"],
            "unchecked_components": [],
        }
        self._source_collection.model_dump_json.return_value = "{}"
        self._source_collection.component_coverage.status = "incomplete"
        self._source_collection.component_coverage.missing_components = ["edge AI inference"]
        self._source_collection.model_dump.return_value = {}
        self._source_collection.crew_inputs.return_value = {}

    def _run(
        self, run_id="20260101T000000Z-abcdef01", *, spec=None, extra_args=None
    ):
        argv = ["pipeline_worker.py", run_id, "a topic"]
        argv.extend(extra_args or ())
        if spec is not None:
            run_dir = self.output_root / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            spec_path = spec.save(run_dir)
            argv.extend(["--run-spec", str(spec_path)])
        with patch.object(sys, "argv", argv), \
             patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root), \
             patch("academic_agent.source_pipeline.collect_source_collection",
                   return_value=self._source_collection):
            from academic_agent.pipeline_worker import main
            try:
                main()
            except SystemExit:
                pass
        return self.output_root / run_id

    def _crew_result(self, n_tasks=6):
        tasks = [_task(f"t{i}") for i in range(n_tasks)]
        return SimpleNamespace(tasks_output=tasks, raw="fallback")

    def test_writer_preamble_is_removed_before_audit_and_delivery(self):
        """A verdict quoted in the writer's notes must not become the report's verdict."""
        from academic_agent.decision_verdict import find_verdict
        from academic_agent.report_display import HEADING_TRANSLATIONS

        headings = HEADING_TRANSLATIONS["Portuguese"]
        self._source_collection.output_language = "Portuguese"
        self._source_collection.localized_headings = list(headings)
        title = f"{headings[0]}X"
        preamble = (
            'I need produce complete report.\n\n'
            f'Potential title: "{title}" Must exactly.\n\n'
            'Final conclusion: "Conclusão: DEFER."\n\n'
            "I'll proceed."
        )
        report = f"{title}\n\n{headings[1]}\n\nTexto [A1].\n\n{headings[6]}\n\n**Conclusão: DEFER.**"
        notes = "## Reviewer Notes\n\nNo corrections required."
        result = self._crew_result()
        result.tasks_output[_IDX_REVIEW] = _task(f"{preamble}{report}\n\n{notes}\n")
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = result
        spec = RunSpec(
            topic="a topic",
            decision_context=DecisionContext(
                asset_description="LFP home storage",
                target_application="Home batteries",
                decision_owner="Technology transfer team",
                decision_type="Whether to fund a pilot",
            ),
        )

        with (
            patch("academic_agent.crew.AcademicAgent") as agent_cls,
            patch("academic_agent.report_audit.save_report_audit", return_value={}) as audit,
            patch.object(sys, "stderr", new_callable=io.StringIO) as stderr,
        ):
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run(spec=spec)

        saved = (run_dir / "commercialization_report.md").read_text(encoding="utf-8")
        audit.assert_called_once()
        self.assertEqual(audit.call_args.args[0], report)
        self.assertEqual(saved.splitlines()[0], title)
        self.assertNotIn(preamble, saved)
        self.assertNotIn("Reviewer Notes", saved)
        self.assertEqual((run_dir / "reviewer_notes.md").read_text(encoding="utf-8"), notes)
        verdict = find_verdict(saved)
        self.assertEqual(verdict["statement"], "Conclusão: DEFER.")
        self.assertEqual(verdict["section"], headings[6].removeprefix("## "))
        preamble_logs = [line for line in stderr.getvalue().splitlines() if "[report-preamble]" in line]
        self.assertEqual(preamble_logs, [f"[report-preamble] removed {len(preamble)} characters before the title"])

    def test_pdf_market_queries_reach_collector_with_shared_rolling_years(self):
        """The ordinary queries aged correctly while the PDF prelude stayed in 2025."""
        contribution = {
            "title": "A battery study", "core_contribution": "A new solid-state electrolyte design",
            "application_domain": "electric vehicles", "delta_from_prior": "Higher ionic conductivity",
            "commercialization_topic": "solid-state batteries for vehicles",
            "search_keywords": ["solid-state", "battery", "electrolyte"],
        }
        spec = RunSpec(topic="a topic", paper_contribution=contribution)
        for today, years in ((date(2026, 12, 31), "2025 2026"), (date(2027, 1, 1), "2026 2027")):
            with self.subTest(today=today):
                # Abort at the actual collection boundary, before any Crew or
                # provider invocation. Testing a date helper alone missed this.
                argv = ["pipeline_worker.py", f"{today:%Y%m%d}T000000Z-abcdef01", "a topic"]
                directory = self.output_root / argv[1]
                directory.mkdir(exist_ok=True)
                argv.extend(["--run-spec", str(spec.save(directory))])
                with patch.object(sys, "argv", argv), \
                     patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root), \
                     patch("academic_agent.source_pipeline.date") as clock, \
                     patch("academic_agent.source_pipeline.collect_source_collection", side_effect=RuntimeError("offline stop")) as collect:
                    clock.today.return_value = today
                    from academic_agent.pipeline_worker import main
                    with self.assertRaises(SystemExit):
                        main()
                collect.assert_called_once()
                self.assertEqual(collect.call_args.kwargs["extra_market_queries"], [
                    f"electric vehicles commercial product company revenue manufacturer {years}",
                    "electric vehicles startup investment funding market leader industry",
                ])
                self.assertIsNotNone(collect.call_args.kwargs["paper_seed"])

    def test_successful_run_writes_done_and_all_artifacts(self):
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = self._crew_result()

        revision = "git:0123456789abcdef0123456789abcdef01234567"
        with patch(
            "academic_agent.checkpoint_runtime.pipeline_revision",
            return_value=revision,
        ), patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Done")
        self.assertTrue(status["done"])
        self.assertEqual(status["pipeline_revision"], revision)
        self.assertEqual(
            status["quality_review"],
            {"status": "passed", "unapplied_corrections": 0},
        )
        self.assertEqual(status["observability"]["state"], "disabled")
        self.assertEqual(status["observability"]["delivery"], "not_configured")
        self.assertTrue((run_dir / "commercialization_report.md").exists())
        self.assertEqual(status["component_coverage"]["status"], "incomplete")
        self.assertEqual(
            status["component_coverage"]["missing_components"],
            ["edge AI inference"],
        )
        self.assertTrue((run_dir / "commercialization_scores.json").exists())

        self.assertEqual(status["evidence_gap_shadow"]["gate_state"], "disabled")
        self.assertEqual(
            status["evidence_gap_shadow"]["persistence_state"], "written"
        )
        self.assertEqual(status["evidence_gap_shadow"]["executed_call_count"], 0)
        self.assertTrue((run_dir / "evidence_gap_shadow.json").exists())
        terminal = json.loads((run_dir / "terminal.json").read_text(encoding="utf-8"))
        self.assertEqual(terminal["state"], "completed")
        self.assertEqual(terminal["termination_method"], "worker_exit")
        self.assertEqual(terminal["usage_accounting"]["state"], "unavailable")
        self.assertEqual(status["usage_accounting"]["state"], "unavailable")
        self.assertEqual(status["runtime_budget"]["state"], "unbounded_cli")

    def test_unusable_paper_json_path_exits_nonzero_before_evidence_collection(self):
        """A nonexistent path or directory passed to --paper-json must fail as
        a CLI input error instead of silently persisting a topic-only run."""
        missing_path = self.output_root / "missing-paper.json"
        dir_path = self.output_root / "paper-dir"
        dir_path.mkdir()

        cases = (
            ("missing", missing_path, "does not exist"),
            ("directory", dir_path, "directory"),
        )
        for label, bad_path, expected_phrase in cases:
            with self.subTest(case=label):
                run_id = f"20260101T000000Z-bad{label}"
                argv = [
                    "pipeline_worker.py",
                    run_id,
                    "a topic",
                    "--paper-json",
                    str(bad_path),
                ]
                with patch.object(sys, "argv", argv), \
                     patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root), \
                     patch(
                         "academic_agent.source_pipeline.collect_source_collection",
                         side_effect=RuntimeError("offline stop"),
                     ) as collect, \
                     patch.object(sys, "stderr", new_callable=io.StringIO) as stderr:
                    from academic_agent.pipeline_worker import main
                    with self.assertRaises(SystemExit) as exit_ctx:
                        main()

                self.assertNotEqual(exit_ctx.exception.code, 0)
                self.assertIn("--paper-json", stderr.getvalue())
                self.assertIn(expected_phrase, stderr.getvalue())
                collect.assert_not_called()
                self.assertFalse((self.output_root / run_id / "run_spec.json").exists())

    def test_valid_paper_json_and_omitted_option_preserve_run_spec_behaviour(self):
        """A valid --paper-json file becomes the saved paper contribution, and
        omitting --paper-json continues to run as an ordinary topic-only run."""
        contribution = {
            "title": "A battery study",
            "core_contribution": "A new solid-state electrolyte design",
            "application_domain": "electric vehicles",
            "delta_from_prior": "Higher ionic conductivity",
            "commercialization_topic": "solid-state batteries for vehicles",
            "search_keywords": ["solid-state", "battery", "electrolyte"],
        }
        paper_file = self.output_root / "paper.json"
        paper_file.write_text(json.dumps(contribution), encoding="utf-8")

        run_with_paper = "20260101T000000Z-withpaper"
        argv_with_paper = [
            "pipeline_worker.py",
            run_with_paper,
            "a topic",
            "--paper-json",
            str(paper_file),
        ]
        with patch.object(sys, "argv", argv_with_paper), \
             patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root), \
             patch(
                 "academic_agent.source_pipeline.collect_source_collection",
                 side_effect=RuntimeError("offline stop"),
             ) as collect_with_paper:
            from academic_agent.pipeline_worker import main
            with self.assertRaises(SystemExit):
                main()

        collect_with_paper.assert_called_once()
        self.assertIsNotNone(collect_with_paper.call_args.kwargs["paper_seed"])
        saved_with_paper = RunSpec.load(self.output_root / run_with_paper)
        self.assertEqual(saved_with_paper.paper_contribution, contribution)

        run_topic_only = "20260101T000000Z-topiconly"
        argv_topic_only = ["pipeline_worker.py", run_topic_only, "a topic"]
        with patch.object(sys, "argv", argv_topic_only), \
             patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root), \
             patch(
                 "academic_agent.source_pipeline.collect_source_collection",
                 side_effect=RuntimeError("offline stop"),
             ) as collect_topic_only:
            from academic_agent.pipeline_worker import main
            with self.assertRaises(SystemExit):
                main()

        collect_topic_only.assert_called_once()
        self.assertIsNone(collect_topic_only.call_args.kwargs["paper_seed"])
        saved_topic_only = RunSpec.load(self.output_root / run_topic_only)
        self.assertIsNone(saved_topic_only.paper_contribution)

    def test_api_deadline_is_attached_to_all_six_agent_calls(self):
        """The parent flag is useful only if it reaches every provider wrapper."""

        crew = MagicMock()
        crew.agents = [
            SimpleNamespace(role=f"Agent {index + 1}", llm=SimpleNamespace())
            for index in range(6)
        ]
        crew.kickoff.return_value = self._crew_result()
        extra_args = [
            "--hard-deadline-epoch",
            "4102444800",
            "--hard-timeout-seconds",
            "1800",
        ]

        with patch(
            "academic_agent.llm_config.configure_llm_deadline"
        ) as configure, patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run(extra_args=extra_args)

        self.assertEqual(configure.call_count, 6)
        reviewer = configure.call_args_list[4].kwargs
        scorer = configure.call_args_list[5].kwargs
        self.assertLess(reviewer["deadline_monotonic"], scorer["deadline_monotonic"])
        self.assertEqual(reviewer["request_timeout_seconds"], 150)
        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["runtime_budget"]["state"], "active")
        self.assertEqual(status["runtime_budget"]["hard_timeout_seconds"], 1800)
        terminal = json.loads((run_dir / "terminal.json").read_text(encoding="utf-8"))
        self.assertEqual(terminal["timeout_seconds"], 1800)

    def test_the_writer_gets_the_longer_window_and_every_other_node_the_ordinary_one(self):
        """Production 2026-11-08: the writer's 282-second stage was one 150-second
        attempt the transport killed plus one that finished. The longer window
        is worth nothing unless the worker hands it to that node."""

        crew = MagicMock()
        crew.agents = [
            SimpleNamespace(role=f"Agent {index + 1}", llm=SimpleNamespace())
            for index in range(6)
        ]
        crew.kickoff.return_value = self._crew_result()
        extra_args = ["--hard-deadline-epoch", "4102444800", "--hard-timeout-seconds", "1800"]

        with patch(
            "academic_agent.llm_config.configure_llm_deadline"
        ) as configure, patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            self._run(extra_args=extra_args)

        windows = [call.kwargs["request_timeout_seconds"] for call in configure.call_args_list]
        self.assertEqual(windows, [150, 150, 150, 300, 150, 150])

    def test_every_provider_attempt_is_logged_as_a_step_against_its_agent(self):
        """A timed-out attempt is billed but never counted in usage. The step log
        is the only per-run record the API can show, so each attempt lands there
        with the agent it belongs to, its number, outcome and duration, and every
        step row now carries a timestamp so stage time can be split by request."""
        from academic_agent import llm_config

        crew = MagicMock()
        crew.agents = [
            SimpleNamespace(role=f"Agent {index + 1}", llm=SimpleNamespace())
            for index in range(6)
        ]

        def kickoff(**_kwargs):
            llm_config._report_attempt({
                "stage": "Agent 4", "call": 1, "attempt": 1, "outcome": "timeout",
                "duration_seconds": 150.2, "retry": True, "error_type": "TimeoutError",
            })
            llm_config._report_attempt({
                "stage": "Agent 4", "call": 1, "attempt": 2, "outcome": "returned",
                "duration_seconds": 112.4, "retry": False, "error_type": None,
            })
            return self._crew_result()

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        rows = [
            json.loads(line)
            for line in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        attempts = [row for row in rows if row["type"] == "llm_attempt"]
        self.assertEqual(
            [(r["agent_idx"], r["attempt"], r["outcome"], r["duration_seconds"], r["retry"])
             for r in attempts],
            [(3, 1, "timeout", 150.2, True), (3, 2, "returned", 112.4, False)],
        )
        self.assertEqual(attempts[0]["error_type"], "TimeoutError")
        # The call sequence survives the trip through the step row, so a
        # guardrail retry (a second call, attempts starting at 1 again) can be
        # told from a transport retry inside one call.
        self.assertEqual([row["call"] for row in attempts], [1, 1])
        for row in rows:
            self.assertIsInstance(row.get("ts"), float, row)
            self.assertEqual(row["ts"], row["ts"])  # finite, not NaN
        self.assertTrue(all(rows[i]["ts"] <= rows[i + 1]["ts"] for i in range(len(rows) - 1)))
        # The worker's observer must not outlive the run it was installed for.
        self.assertIsNone(llm_config.set_attempt_observer(None))

    def test_a_cli_run_without_a_deadline_still_labels_each_provider_by_agent(self):
        """configure_llm_deadline is skipped when the API watchdog is absent, so
        the attempt record's stage would read "unbounded call" and the worker
        could not place it. Labelling is separate from bounding."""
        from academic_agent import llm_config

        crew = MagicMock()
        crew.agents = [
            SimpleNamespace(role=f"Agent {index + 1}", llm=SimpleNamespace())
            for index in range(6)
        ]
        crew.kickoff.return_value = self._crew_result()
        with patch("academic_agent.llm_config.set_llm_stage") as label, \
             patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            self._run()

        self.assertEqual(
            [call.args[1] for call in label.call_args_list],
            [f"Agent {index + 1}" for index in range(6)],
        )
        self.assertIsNone(llm_config.set_attempt_observer(None))

    def test_decision_context_reaches_crew_kickoff_and_public_status(self):
        """The durable field must reach execution, not merely survive storage."""
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = self._crew_result()
        context = DecisionContext(
            asset_description="A benchtop nitrate-removal prototype",
            target_application="Small municipal water treatment plants",
            decision_owner="University technology transfer manager",
            decision_type="Whether to fund a six-month field pilot",
            constraints="Board approval required before capital spend",
        )
        spec = RunSpec(topic="a topic", decision_context=context)

        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run(spec=spec)

        inputs = crew.kickoff.call_args.kwargs["inputs"]
        self.assertEqual(inputs["assessment_mode"], "decision_support")
        prompt_context = json.loads(inputs["decision_context_json"])
        self.assertEqual(
            prompt_context["decision_owner"],
            "University technology transfer manager",
        )
        self.assertNotIn("jurisdiction", prompt_context)
        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["decision_gate"]["status"], "checked")
        self.assertEqual(status["decision_gate"]["mode"], "decision_support")
        self.assertEqual(
            status["decision_gate"]["provided_fields"],
            list(context.provided_fields),
        )

    def test_the_decision_jurisdiction_reaches_source_collection(self):
        """#1167: the jurisdiction chooses which regulator is asked first."""

        def collected_jurisdiction(run_id, spec):
            argv = ["pipeline_worker.py", run_id, "a topic"]
            if spec is not None:
                run_dir = self.output_root / run_id
                run_dir.mkdir(parents=True, exist_ok=True)
                argv.extend(["--run-spec", str(spec.save(run_dir))])
            with patch.object(sys, "argv", argv), \
                 patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root), \
                 patch("academic_agent.source_pipeline.collect_source_collection",
                       side_effect=RuntimeError("offline stop")) as collect:
                from academic_agent.pipeline_worker import main
                with self.assertRaises(SystemExit):
                    main()
            collect.assert_called_once()
            return collect.call_args.kwargs["jurisdiction"]

        context = DecisionContext(
            asset_description="An autologous CAR-T product",
            target_application="Relapsed lymphoma in a French hospital",
            decision_owner="Head of haematology",
            decision_type="Whether to start a pilot",
            jurisdiction="France",
        )
        spec = RunSpec(topic="a topic", decision_context=context)
        self.assertEqual(collected_jurisdiction("20260101T000000Z-eujuris1", spec), "France")
        self.assertIsNone(collected_jurisdiction("20260101T000000Z-nojuris1", None))

    def test_a_quick_pick_reaches_the_writer_in_the_report_s_language(self):
        """#1029: the Chinese quick picks of an English run reach the writer
        as their English labels; the saved spec keeps the reader's words."""
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = self._crew_result()
        self._source_collection.output_language = "English"
        context = DecisionContext(
            asset_description="A benchtop nitrate-removal prototype",
            target_application="Small municipal water treatment plants",
            decision_owner="技术转移办公室",
            decision_type="是否许可这项技术",
        )
        spec = RunSpec(topic="a topic", decision_context=context)

        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run(spec=spec)

        prompt_context = json.loads(crew.kickoff.call_args.kwargs["inputs"]["decision_context_json"])
        self.assertEqual(prompt_context["decision_owner"], "Technology transfer office")
        self.assertEqual(prompt_context["decision_type"], "License the technology")
        saved = RunSpec.load(run_dir)
        self.assertEqual(saved.decision_context.decision_owner, "技术转移办公室")

    def test_a_chosen_chinese_is_recorded_as_the_one_the_menu_names(self):
        """#1315: "Chinese" keeps meaning Simplified, and "Traditional Chinese"
        reaches the prompts, the headings and status.json under its own name."""
        from academic_agent.report_display import HEADING_TRANSLATIONS

        page = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")
        for label, value, recorded in (
            ("简体中文", "Chinese", "Simplified Chinese"),
            ("繁體中文", "Traditional Chinese", "Traditional Chinese"),
        ):
            with self.subTest(label):
                self.assertIn(f'<option value="{value}">{label}</option>', page)
                self._source_collection.output_language = "English"
                self._source_collection.localized_headings = []
                crew = MagicMock()
                crew.agents = []
                crew.kickoff.return_value = self._crew_result()
                with patch("academic_agent.crew.AcademicAgent") as agent_cls, \
                     patch("academic_agent.language.translate_to_language", side_effect=lambda text, _: text) as translate:
                    agent_cls.return_value.crew.return_value = crew
                    run_dir = self._run(f"20260101T000000Z-{len(value):08d}",
                                        spec=RunSpec(topic="a topic", language=value), extra_args=["--language", value])

                status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
                self.assertEqual(status["output_language"], recorded)
                self.assertEqual(RunSpec.load(run_dir).language, value)
                self.assertEqual(self._source_collection.localized_headings, list(HEADING_TRANSLATIONS[recorded]))
                translate.assert_called_once_with("a topic", recorded)

    def test_enabled_shadow_records_eligibility_without_search_calls(self):
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = self._crew_result()

        with patch.dict(
            "os.environ", {"EVIDENCE_GAP_SHADOW_ENABLED": "true"}
        ), patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        shadow = status["evidence_gap_shadow"]
        self.assertEqual(shadow["gate_state"], "eligible")
        self.assertEqual(shadow["planner_state"], "not_run")
        self.assertTrue(shadow["checked"])
        self.assertEqual(shadow["proposed_call_count"], 0)
        self.assertEqual(shadow["executed_call_count"], 0)
        self.assertEqual(shadow["added_search_cost_usd"], 0.0)
        self.assertFalse(shadow["evidence_changed"])
        crew.kickoff.assert_called_once()

    def test_each_completed_node_persists_a_usage_lower_bound(self):
        """Usage must cross the callback-to-status seam before a later kill."""

        metrics = SimpleNamespace(
            prompt_tokens=80,
            cached_prompt_tokens=0,
            cache_creation_tokens=0,
            completion_tokens=20,
            reasoning_tokens=0,
            total_tokens=100,
            successful_requests=1,
        )
        llm = SimpleNamespace(
            model="qwen3.5-plus",
            get_token_usage_summary=lambda: metrics,
        )
        crew = MagicMock()
        crew.agents = [SimpleNamespace(role="Academic", llm=llm)]
        intermediate: dict = {}

        def kickoff(*, inputs):
            del inputs
            callback = agent_cls.call_args.kwargs["task_callback"]
            callback(_task("academic complete"))
            status_path = (
                self.output_root
                / "20260101T000000Z-abcdef01"
                / "status.json"
            )
            intermediate.update(json.loads(status_path.read_text(encoding="utf-8")))
            return self._crew_result()

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        self.assertEqual(intermediate["usage"]["total_tokens"], 100)
        self.assertEqual(intermediate["usage"]["total_requests"], 1)
        self.assertEqual(intermediate["usage_accounting"]["state"], "lower_bound")
        self.assertFalse(intermediate["usage_accounting"]["run_complete"])
        final = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(final["usage_accounting"]["state"], "complete")
        terminal = json.loads((run_dir / "terminal.json").read_text(encoding="utf-8"))
        self.assertEqual(terminal["usage"]["total_tokens"], 100)
        self.assertEqual(terminal["usage_accounting"]["state"], "complete")

    def _run_with_attempts(self, *outcomes, model="qwen3.5-plus"):
        """A finished run whose first call had these attempts sent again."""
        from academic_agent import llm_config

        metrics = SimpleNamespace(
            prompt_tokens=80, cached_prompt_tokens=0, cache_creation_tokens=0,
            completion_tokens=20, reasoning_tokens=0, total_tokens=100,
            successful_requests=1,
        )
        llm = SimpleNamespace(model=model, get_token_usage_summary=lambda: metrics)
        crew = MagicMock()
        crew.agents = [SimpleNamespace(role="Academic", llm=llm)]

        def kickoff(**_kwargs):
            for number, outcome in enumerate((*outcomes, "returned"), start=1):
                llm_config._report_attempt({
                    "stage": "Academic", "call": 1, "attempt": number, "outcome": outcome,
                    "duration_seconds": 1.0, "retry": outcome != "returned", "error_type": None,
                })
            return self._crew_result()

        crew.kickoff.side_effect = kickoff
        printed = io.StringIO()
        with patch("academic_agent.crew.AcademicAgent") as agent_cls, \
             contextlib.redirect_stdout(printed):
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()
        line = next(row for row in printed.getvalue().splitlines() if row.startswith("[usage]"))
        records = [
            json.loads((run_dir / name).read_text(encoding="utf-8"))
            for name in ("status.json", "terminal.json")
        ]
        return records, line

    def test_a_lost_attempt_that_was_sent_again_makes_the_cost_a_lower_limit(self):
        """The provider may charge for a request that timed out or broke, and
        usage counts only the one that came back."""
        for outcomes in (("timeout",), ("error",), ("timeout", "rate_limited")):
            with self.subTest(outcomes=outcomes):
                records, line = self._run_with_attempts(*outcomes)
                for record in records:
                    self.assertIs(record["usage"]["cost_complete"], False)
                    self.assertFalse(record["usage"].get("unpriced_models"))
                    # How far the run got is another question.
                    self.assertEqual(record["usage_accounting"]["state"], "complete")
                self.assertTrue(line.endswith("(at least)"), line)

    def test_an_attempt_the_provider_refused_or_answered_keeps_the_cost_complete(self):
        for outcomes in ((), ("rate_limited",), ("adapted",), ("empty",)):
            with self.subTest(outcomes=outcomes):
                records, line = self._run_with_attempts(*outcomes)
                for record in records:
                    self.assertIs(record["usage"]["cost_complete"], True)
                    self.assertEqual(record["usage_accounting"]["state"], "complete")
                self.assertNotIn("at least", line)

    def test_a_model_without_a_price_is_still_named_beside_a_lost_attempt(self):
        _records, line = self._run_with_attempts("timeout", model="mystery-model")
        self.assertIn("(at least; unpriced: mystery-model)", line)

    def test_source_collection_failure_writes_error_not_a_crash(self):
        with patch("academic_agent.source_pipeline.collect_source_collection",
                   side_effect=RuntimeError("no API key")):
            argv = ["pipeline_worker.py", "20260101T000000Z-abcdef01", "a topic"]
            with patch.object(sys, "argv", argv), \
                 patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root):
                from academic_agent.pipeline_worker import main
                with self.assertRaises(SystemExit):
                    main()

        run_dir = self.output_root / "20260101T000000Z-abcdef01"
        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Error")
        self.assertIn("no API key", status["error"])
        self.assertTrue((run_dir / "error.log").exists())
        terminal = json.loads((run_dir / "terminal.json").read_text(encoding="utf-8"))
        self.assertEqual(terminal["state"], "failed")
        self.assertEqual(terminal["usage_accounting"]["state"], "unavailable")
        self.assertFalse(
            terminal["usage_accounting"]["in_flight_request_may_have_spent"]
        )

    def test_retrieval_failure_writes_machine_readable_diagnostics(self):
        """A failed collection used to discard its in-memory audit exactly
        when no validated_sources.json existed to preserve it."""
        diagnostics = {
            "version": 1,
            "stage": "academic_retrieval",
            "input_topic": "我们在做剧本创作相关的大模型",
            "search_topic": "large language models for screenplay creation",
            "aliases": ["LLM assisted screenwriting"],
            "accepted_sources": 1,
            "required_sources": 3,
            "audit": [],
        }
        failure = SourceCollectionError(
            "academic retrieval produced 1 validated source",
            diagnostics=diagnostics,
        )
        run_id = "20260101T000000Z-abcdef01"
        with patch("academic_agent.source_pipeline.collect_source_collection",
                   side_effect=failure):
            argv = ["pipeline_worker.py", run_id, "a topic"]
            with patch.object(sys, "argv", argv), \
                 patch("academic_agent.run_output.DEFAULT_OUTPUT_ROOT", self.output_root):
                from academic_agent.pipeline_worker import main
                with self.assertRaises(SystemExit):
                    main()

        payload = json.loads(
            (self.output_root / run_id / "retrieval_diagnostics.json")
            .read_text(encoding="utf-8")
        )
        self.assertEqual(payload, diagnostics)

    def _run_learning(self, learned_model, *, fail=False):
        """One run of THINKING_ONLY whose crew call learns that `learned_model` refuses non-thinking mode."""
        from academic_agent import llm_parameter_fallback as fallback

        fallback.reset()
        self.addCleanup(fallback.reset)
        crew = MagicMock()
        crew.agents = []

        def kickoff(*_args, **_kwargs):
            fallback.learn("https://dashscope.example/v1", learned_model, "enable_thinking", True)
            if fail:
                raise RuntimeError("writer exhausted retries")
            return self._crew_result()

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.pipeline_worker._configured_model", return_value="thinking-only-model"),              patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()
        return json.loads((run_dir / "status.json").read_text(encoding="utf-8"))

    def test_a_model_that_refused_non_thinking_mode_is_marked_for_its_next_launch(self):
        """The API launches the next run of this model with 40 minutes from this mark."""
        status = self._run_learning("thinking-only-model")
        self.assertEqual(status["stage"], "Done")
        self.assertEqual(status["llm_model"], "thinking-only-model")
        self.assertIs(status.get("thinking_required"), True)

    def test_a_failed_run_still_carries_the_mark(self):
        """The runs that need the longer limit are the ones that fail without it."""
        status = self._run_learning("thinking-only-model", fail=True)
        self.assertEqual(status["stage"], "Error")
        self.assertIs(status.get("thinking_required"), True)

    def test_another_models_refusal_does_not_mark_this_run(self):
        status = self._run_learning("some-other-model")
        self.assertEqual(status["stage"], "Done")
        self.assertNotIn("thinking_required", status)

    def test_crew_failure_after_sources_collected_still_reports_the_topic(self):
        """status.json must keep the topic even though the crew never finished
        — a client polling this run needs a title to show, not just an error."""
        with patch("academic_agent.crew.AcademicAgent",
                   side_effect=RuntimeError("guardrail exhausted retries")):
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Error")
        self.assertEqual(status["topic"], "a topic")
        self.assertEqual(status["checkpointing"]["state"], "partial")
        self.assertEqual(
            status["checkpointing"]["committed_nodes"], ["retrieval"]
        )
        self.assertEqual(status["recovery"]["state"], "not_requested")
        self.assertNotIn("quality_check_failure", status)
        self.assertEqual(status["rejected_answers"], [])

    def test_crew_failure_on_a_rejected_check_saves_which_agent_and_check(self):
        message = "Evidence validation failed:\n- Finding F2 references unknown sources: A9."
        task = SimpleNamespace(guardrail_max_retries=2)
        task.guardrail = task._guardrail = lambda output: (False, message)
        crew = MagicMock()
        crew.agents = []
        crew.tasks = [task]

        def kickoff(*_args, **_kwargs):
            for _ in range(3):
                task._guardrail(SimpleNamespace(raw="{}"))
            raise RuntimeError(f"Task failed guardrail validation after 2 retries. Last error: {message}")

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Error")
        self.assertEqual(
            status["quality_check_failure"],
            {"agent": "academic", "check": "unknown_source_ids", "attempts": 3},
        )
        self.assertEqual(
            status["rejected_answers"],
            [{"agent": "academic", "check": "unknown_source_ids", "count": 3}],
        )

    def test_an_answer_rejected_once_leaves_a_count_and_nothing_it_said(self):
        from api import runs

        message = "Score prose contains malformed citations: ['[private-answer]']."
        answers = iter([(False, message), (True, None)])
        agent = SimpleNamespace(llm=SimpleNamespace(model="test-model"))
        tasks = [SimpleNamespace(agent=agent, callback=None) for _ in range(5)]
        scorer = SimpleNamespace(agent=agent, callback=None, guardrail_max_retries=2)
        scorer.guardrail = scorer._guardrail = lambda _output: next(answers)
        crew = MagicMock()
        crew.agents = []
        crew.tasks = [*tasks, scorer]

        def kickoff(*_args, **_kwargs):
            for _ in range(2):
                scorer._guardrail(SimpleNamespace(raw="private-answer"))
            return self._crew_result()

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        saved = (run_dir / "status.json").read_text(encoding="utf-8")
        status = json.loads(saved)
        self.assertEqual(status["stage"], "Done")
        self.assertEqual(status["rejected_answers"], [{"agent": "scorer", "check": "score_citation_form", "count": 1}])
        self.assertNotIn("private-answer", saved)
        with patch.object(runs, "run_dir_for", return_value=run_dir), \
             patch.object(runs, "_is_valid_run_id", return_value=True):
            read = runs.read_rejected_answers(run_dir.name, {"state": "completed"})
        self.assertEqual([item.model_dump() for item in read], status["rejected_answers"])

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_recovered_reviewer_rejection_saves_check_in_quality_review_only(self, _aggregate):
        plan_error = (
            "Reviewer patch plan is invalid JSON: private-answer. "
            "Return only a JSON object with a corrections array; each item needs exact find, replace, and reason strings."
        )
        agent = SimpleNamespace(llm=SimpleNamespace(model="test-model"))
        tasks = [SimpleNamespace(output=_task(f"t{i}"), agent=agent, callback=None) for i in range(4)]
        review = SimpleNamespace(output=None, agent=agent, callback=None, guardrail_max_retries=1)
        review.guardrail = review._guardrail = lambda _o: (False, plan_error)
        scoring = SimpleNamespace(output=None, agent=agent, context=tasks[:3], callback=None, guardrail_max_retries=2)
        scoring.guardrail = scoring._guardrail = lambda o: (True, o)

        def score_ok(*, context):
            scoring.output = _task("{}")
            return scoring.output

        scoring.execute_sync = score_ok
        tasks.extend([review, scoring])
        crew = MagicMock()
        crew.agents = []
        crew.tasks = tasks
        crew.task_callback = None

        def kickoff(*_args, **_kwargs):
            for _ in range(2):
                review._guardrail(SimpleNamespace(raw="{}"))
            raise RuntimeError(f"Task failed guardrail validation after 1 retries. Last error: {plan_error}")

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Done")
        self.assertEqual(status["quality_review"]["status"], "fallback")
        self.assertEqual(status["quality_review"]["check"], "correction_plan")
        self.assertEqual(status["quality_review"]["attempts"], 2)
        self.assertNotIn("quality_check_failure", status)
        self.assertNotIn("private-answer", json.dumps(status))

    @patch(
        "crewai.utilities.formatter.aggregate_raw_outputs_from_tasks",
        return_value="evidence context",
    )
    def test_scorer_failure_after_reviewer_recovery_saves_scorer_in_status(self, _aggregate):
        plan_error = (
            "Reviewer patch plan could not be applied. "
            "Return only a JSON object with a corrections array; each item needs exact find, replace, and reason strings."
        )
        scorer_error = "Evidence validation failed:\n- Finding F1 has no source_ids; cite one"
        agent = SimpleNamespace(llm=SimpleNamespace(model="test-model"))
        tasks = [SimpleNamespace(output=_task(f"t{i}"), agent=agent, callback=None) for i in range(4)]
        review = SimpleNamespace(output=None, agent=agent, callback=None, guardrail_max_retries=1)
        review.guardrail = review._guardrail = lambda _o: (False, plan_error)
        scoring = SimpleNamespace(output=None, agent=agent, context=tasks[:3], callback=None, guardrail_max_retries=2)
        scoring.guardrail = scoring._guardrail = lambda _o: (False, scorer_error)

        def score_fail(*, context):
            for _ in range(3):
                scoring._guardrail(SimpleNamespace(raw="{}"))
            raise RuntimeError(f"Task failed guardrail validation after 2 retries. Last error: {scorer_error}")

        scoring.execute_sync = score_fail
        tasks.extend([review, scoring])
        crew = MagicMock()
        crew.agents = []
        crew.tasks = tasks
        crew.task_callback = None

        def kickoff(*_args, **_kwargs):
            for _ in range(2):
                review._guardrail(SimpleNamespace(raw="{}"))
            raise RuntimeError(f"Task failed guardrail validation after 1 retries. Last error: {plan_error}")

        crew.kickoff.side_effect = kickoff
        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Error")
        self.assertEqual(
            status["quality_check_failure"],
            {"agent": "scorer", "check": "finding_without_sources", "attempts": 3},
        )

    def test_partial_completion_still_saves_the_report(self):
        """Five tasks: the reviewer produced a report, the scorer never ran.
        The report must be saved even though scoring did not complete."""
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = self._crew_result(n_tasks=5)

        with patch("academic_agent.crew.AcademicAgent") as agent_cls:
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        self.assertTrue((run_dir / "commercialization_report.md").exists())
        self.assertFalse((run_dir / "commercialization_scores.json").exists())

    def test_evidence_artifact_failure_does_not_fail_the_run(self):
        """save_evidence_reports is documented as best-effort; a run that
        already has a report and scorecard must not be marked failed because
        writing the inspection files hit a disk error."""
        crew = MagicMock()
        crew.agents = []
        crew.kickoff.return_value = self._crew_result()

        with patch("academic_agent.crew.AcademicAgent") as agent_cls, \
             patch("academic_agent.run_output.save_evidence_reports",
                   side_effect=OSError("disk full")):
            agent_cls.return_value.crew.return_value = crew
            run_dir = self._run()

        status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stage"], "Done")


if __name__ == "__main__":
    unittest.main()
