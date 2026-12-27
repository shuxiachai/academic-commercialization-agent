"""Tests for how the client renders a run's token and cost figures.

Run through Node against the shipped run.js, for the same reason the markdown
tests are: a Python transcription of the formatting would pass while the file
users actually load was broken.

The server is careful to say "cost unknown" rather than "$0.00" (see
token_usage.py). That care is worth nothing if the client renders the unknown
as a zero anyway, so the assertions here are about the same distinction one
layer up: an unpriced run must show its tokens and no dollar figure, and a
partial total must not be presented as a total.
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
_RUN_JS = _REPO / "web" / "static" / "js" / "run.js"
_I18N_JS = _REPO / "web" / "static" / "js" / "i18n.js"
_APP_JS = _REPO / "web" / "static" / "js" / "app.js"
_INDEX_HTML = _REPO / "web" / "index.html"


def _node() -> str | None:
    return shutil.which("node")


@unittest.skipUnless(_node(), "node not installed")
class UsageSummaryTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        work = Path(cls._tmp.name)

        # api.js reaches the network and i18n.js touches localStorage, neither
        # of which resolves outside a browser. Stubbing the imports keeps the
        # formatting code itself untouched.
        source = _RUN_JS.read_text(encoding="utf-8")
        source = source.replace('import * as api from "./api.js";', "const api = {};")
        (work / "run.mjs").write_text(source, encoding="utf-8")
        shutil.copy2(_I18N_JS, work / "i18n.js")

        # i18n.js reads the stored language at import time. Dynamic import so
        # the shim is installed first -- a static import is hoisted above it
        # and the module crashes before the stub exists. Returning null also
        # pins the interface to its English default, so the assertions below
        # do not depend on whatever language a developer last selected.
        (work / "harness.mjs").write_text(textwrap.dedent("""
            globalThis.localStorage = { getItem: () => null, setItem: () => {} };
            globalThis.document = { querySelectorAll: () => [], documentElement: {} };
            const {
                terminalSummary, terminalTitle, usageSummary, usageTitle, auxiliarySentence,
                runtimeMetadataSummary, identitySummary, outcomeSummary,
            } = await import("./run.mjs");
            const i18n = await import("./i18n.js");
            const payload = JSON.parse(process.argv[2]);
            if (payload?.language) i18n.setLanguage(payload.language);
            const usage = payload?.usage ?? null;
            const accounting = payload?.accounting ?? null;
            const auxiliary = payload?.auxiliary ?? null;
            const searchPlan = payload?.searchPlan ?? null;
            const terminal = payload?.terminal ?? null;
            const state = payload?.state ?? "";
            const run = payload?.progress ?? state;
            const errorCode = payload?.errorCode ?? "";
            console.log(JSON.stringify({
                summary: usageSummary(usage, accounting, run),
                title: usageTitle(usage, accounting, run),
                auxiliary: auxiliary ? auxiliarySentence(auxiliary, searchPlan, state) : "",
                terminalSummary: terminalSummary(terminal, state, errorCode),
                terminalTitle: terminalTitle(terminal, state, errorCode),
                runtimeSummary: runtimeMetadataSummary(payload?.runtimeFields ?? []),
                identity: identitySummary(usage, payload?.pipelineRevision ?? null),
                outcome: outcomeSummary(payload?.outcome ?? {}),
            }));
        """), encoding="utf-8")
        cls._work = work

        # Cold-start cost paid here, not inside whichever test sorts first.
        # See test_web_markdown.py for the failure this prevents.
        warm = subprocess.run(
            [_node(), str(work / "harness.mjs"), "null"],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
        )
        if warm.returncode != 0:
            raise RuntimeError(f"run.js failed to load: {warm.stderr[:400]}")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _render(
        self,
        usage,
        accounting=None,
        *,
        auxiliary=None,
        search_plan=None,
        terminal=None,
        state: str = "",
        error_code: str = "",
        language=None,
        runtime_fields=None,
        pipeline_revision=None,
        progress=None,
    ) -> dict:
        payload = {
            "usage": usage,
            "accounting": accounting,
            "auxiliary": auxiliary,
            "searchPlan": search_plan,
            "terminal": terminal,
            "state": state,
            "progress": progress,
            "errorCode": error_code,
            "language": language,
            "runtimeFields": runtime_fields,
            "pipelineRevision": pipeline_revision,
        }
        result = subprocess.run(
            [_node(), str(self._work / "harness.mjs"), json.dumps(payload)],
            capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self._work,
        )
        if result.returncode != 0:
            self.fail(f"harness failed: {result.stderr[:400]}")
        return json.loads(result.stdout)

    def test_identity_names_the_model_and_the_short_revision(self):
        """The deployment rotates models without a code change, so a run page
        that did not name its model would read as today's model."""
        out = self._render(
            {"total_tokens": 100, "agents": [
                {"role": "Academic", "model": "qwen3.7-max-preview"},
                {"role": "Scorer", "model": "qwen3.7-max-preview"},
            ]},
            pipeline_revision="git:1b69b0689495037e4ead95c27ea200f04043e191",
        )
        self.assertEqual(out["identity"], "qwen3.7-max-preview · git:1b69b06")

    def test_identity_shows_only_the_revision_until_usage_lands(self):
        """A run still going has no usage record; the revision alone is still
        true, and an empty model must not render as a stray separator."""
        out = self._render(None, state="running", pipeline_revision="git:1b69b0689495037e4ead95c27ea200f04043e191")
        self.assertEqual(out["identity"], "git:1b69b06")
        # A source-hash revision has no conventional short form; keep it whole.
        out = self._render({"total_tokens": 1, "agents": [{"role": "A", "model": "m"}]},
                           pipeline_revision="src:abc")
        self.assertEqual(out["identity"], "m · src:abc")
        self.assertEqual(self._render(None)["identity"], "")

    def test_priced_run_shows_tokens_and_cost(self):
        out = self._render({
            "total_tokens": 12_345, "cost_usd": 0.0123, "cost_complete": True,
            "price_basis": "built-in table (as of 2026-05)", "agents": [],
        })
        self.assertIn("12.3k", out["summary"])
        self.assertIn("$0.0123", out["summary"])

    def test_current_collector_scope_is_visible_even_when_price_is_complete(self):
        """A complete rate table must not look like a complete end-to-end bill."""
        from types import SimpleNamespace
        from unittest.mock import patch
        from academic_agent.token_usage import collect_usage
        metrics = SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150)
        llm = SimpleNamespace(model="qwen3.5-plus", get_token_usage_summary=lambda: metrics)
        with patch.dict("os.environ", {"LLM_PRICE_PER_MTOK": ""}):
            usage = collect_usage(SimpleNamespace(agents=[SimpleNamespace(role="A", llm=llm)])).as_dict()
        self.assertTrue(usage["cost_complete"])
        out = self._render(usage)
        # Said as what it counts, the assessment's steps (no "Crew", 2026-11-30).
        self.assertTrue(out["summary"].startswith("This assessment's steps used 150 tokens"), out["summary"])
        self.assertNotIn("Crew", out["summary"])
        self.assertIn("reading a PDF", out["title"])
        self.assertIn("not a full invoice", out["title"])

    def test_legacy_scope_and_price_configuration_warning_are_not_hidden(self):
        """Legacy absence and invalid configuration are not successful checks."""
        out = self._render({"total_tokens": 100, "cost_usd": 0.01,
                            "pricing_warnings": ["invalid_price_override"], "agents": []})
        self.assertIn("what was counted is not on record", out["summary"])
        self.assertIn("incomplete", out["title"])

    def test_unpriced_run_shows_tokens_and_no_dollar_figure(self):
        """The server said cost is unknown. Rendering that as $0.00 would put
        the lie back in at the last possible moment."""
        out = self._render({
            "total_tokens": 900, "cost_usd": None, "cost_complete": False,
            "unpriced_models": ["model-from-the-future"], "agents": [],
        })
        self.assertIn("900", out["summary"])
        self.assertNotIn("$", out["summary"])

    def test_partial_total_is_marked_approximate(self):
        out = self._render({
            "total_tokens": 5000, "cost_usd": 0.01, "cost_complete": False,
            "unpriced_models": ["mystery-model"], "agents": [],
        })
        self.assertIn("an estimated $0.0100 or more", out["summary"])
        self.assertIn("mystery-model", out["title"])

    def test_tooltip_carries_the_price_basis(self):
        """A cost with no stated basis cannot be judged for staleness."""
        out = self._render({
            "total_tokens": 5000, "cost_usd": 0.01, "cost_complete": True,
            "price_basis": "built-in table (as of 2026-05)", "agents": [],
        })
        self.assertIn("2026-05", out["title"])

    def test_tooltip_breaks_down_by_agent(self):
        out = self._render({
            "total_tokens": 300, "cost_usd": 0.02, "cost_complete": True,
            "price_basis": "x",
            "agents": [
                {"role": "Academic", "total_tokens": 100, "cost_usd": 0.005},
                {"role": "Patent", "total_tokens": 200, "cost_usd": 0.015},
            ],
        })
        self.assertIn("Academic", out["title"])
        self.assertIn("$0.0150", out["title"])

    def test_agent_without_a_price_says_no_price_not_a_zero(self):
        out = self._render({
            "total_tokens": 100, "cost_usd": None, "cost_complete": False,
            "agents": [{"role": "Academic", "total_tokens": 100, "cost_usd": None}],
        })
        self.assertIn("Academic: 100 · no price", out["title"])
        self.assertNotIn("—", out["title"])
        self.assertNotIn("$0.0000", out["title"])

    # Production, 2026-12-09: a completed run's tooltip said "Crew-node
    # estimate only", named each step by its role with the topic, and said
    # "Partial estimate" when no model had a price at all.
    _TOPIC = "Direct regeneration of cathode materials"
    _UNPRICED_RUN = {
        "total_tokens": 4986 + 3000, "cost_usd": None, "cost_complete": False,
        "accounting_scope": "crew_nodes", "unpriced_models": ["deepseek-v4.1-flash"],
        "agents": [
            {"role": f"Academic Literature Analyst for {_TOPIC}", "model": "deepseek-v4.1-flash",
             "total_tokens": 4986, "cost_usd": None},
            {"role": "Technology Commercialization Report Writer", "model": "deepseek-v4.1-flash",
             "total_tokens": 3000, "cost_usd": None},
            {"role": "Some Future Role", "model": "deepseek-v4.1-flash",
             "total_tokens": 0, "cost_usd": None},
        ],
    }

    def test_tooltip_names_steps_by_stage_without_crew_or_topic(self):
        expected = {
            None: ["Academic · Patent · Market analysis (Academic): 4986 · no price",
                   "Writing the report: 3000 · no price"],
            "Simplified Chinese": ["学术 · 专利 · 市场分析（学术部分）: 4986 · 无价格",
                                   "撰写报告: 3000 · 无价格"],
        }
        for language, lines in expected.items():
            with self.subTest(language=language):
                title = self._render(self._UNPRICED_RUN, state="completed", language=language)["title"]
                self.assertNotIn("Crew", title)
                self.assertNotIn(self._TOPIC, title)
                self.assertNotIn("Analyst", title)
                for line in lines:
                    self.assertIn(line, title)
                # A role the table does not know keeps its own text.
                self.assertIn("Some Future Role: 0", title)

    def test_no_partial_line_when_no_model_had_a_price(self):
        for language, word in ((None, "Partial"), ("Simplified Chinese", "部分估算")):
            with self.subTest(language=language):
                title = self._render(self._UNPRICED_RUN, state="completed", language=language)["title"]
                self.assertNotIn(word, title)

    def test_every_role_in_agents_yaml_is_named_by_a_stage(self):
        """STEP_STAGES copies the roles by hand; a renamed role would quietly
        go back to showing the role and the topic."""
        import yaml
        config = yaml.safe_load((_REPO / "src" / "academic_agent" / "config" / "agents.yaml")
                                .read_text(encoding="utf-8"))
        roles = [agent["role"].strip().replace("{research_topic}", self._TOPIC)
                 for agent in config.values()]
        self.assertEqual(len(roles), 6)
        usage = {"total_tokens": 0, "cost_usd": None, "cost_complete": False,
                 "accounting_scope": "crew_nodes",
                 "agents": [{"role": role, "total_tokens": 0, "cost_usd": None} for role in roles]}
        title = self._render(usage, state="completed")["title"]
        for role in roles:
            with self.subTest(role=role):
                self.assertNotIn(role, title)
        self.assertNotIn(self._TOPIC, title)

    def test_no_partial_line_when_the_total_is_zero_but_no_step_had_a_price(self):
        usage = dict(self._UNPRICED_RUN, cost_usd=0)
        self.assertNotIn("Partial", self._render(usage, state="completed")["title"])

    def test_partial_line_when_one_model_is_priced_and_one_is_not(self):
        usage = {
            "total_tokens": 300, "cost_usd": 0.01, "cost_complete": False,
            "unpriced_models": ["mystery-model"],
            "agents": [
                {"role": "Scientific Report Quality Reviewer", "model": "qwen3.5-plus",
                 "total_tokens": 100, "cost_usd": 0.01},
                {"role": "Commercialization Readiness Scorer for x", "model": "mystery-model",
                 "total_tokens": 200, "cost_usd": None},
            ],
        }
        for language, line in ((None, "Partial estimate — no usable price for: mystery-model"),
                               ("Simplified Chinese", "部分估算 —— 以下模型无可用价格：mystery-model")):
            with self.subTest(language=language):
                title = self._render(usage, state="completed", language=language)["title"]
                self.assertIn(line, title)

    def test_finished_run_lower_bound_is_not_in_flight(self):
        accounting = {"state": "lower_bound", "in_flight_request_may_have_spent": True}
        usage = {"total_tokens": 5000, "cost_usd": 0.01, "cost_complete": True, "agents": []}
        for state in ("completed", "failed", "cancelled", "timeout"):
            for language, gone, said in ((None, "in-flight", "cut off when the run stopped"),
                                         ("Simplified Chinese", "正在执行", "运行停止时被中断")):
                with self.subTest(state=state, language=language):
                    title = self._render(usage, accounting, state=state, language=language)["title"]
                    self.assertNotIn(gone, title)
                    self.assertIn(said, title)
        # A run still going may well have a request in flight.
        title = self._render(usage, accounting, state="running")["title"]
        self.assertIn("in-flight", title)

    def test_absent_or_empty_usage_renders_nothing(self):
        """Runs that predate this feature, and runs that died before the crew
        started, both arrive with no usage at all."""
        for usage in (None, {}, {"total_tokens": 0}):
            with self.subTest(usage=usage):
                self.assertEqual(self._render(usage)["summary"], "")

    def test_timeout_marks_durable_usage_as_a_lower_bound(self):
        accounting = {
            "state": "lower_bound",
            "in_flight_request_may_have_spent": True,
        }
        out = self._render({
            "total_tokens": 5000,
            "cost_usd": 0.01,
            "cost_complete": True,
            "agents": [],
        }, accounting)
        self.assertTrue(out["summary"].startswith("This assessment's steps used at least 5.0k tokens, "
                                                  "an estimated $0.0100 or more"), out["summary"])
        self.assertTrue(out["summary"].endswith(", as some requests returned no usage."), out["summary"])
        self.assertIn("lower bound", out["title"])
    def test_zero_observed_tokens_still_exposes_lower_bound_accounting(self):
        """A durable zero is not an exact bill while a request may be in flight."""
        accounting = {
            "state": "lower_bound",
            "in_flight_request_may_have_spent": True,
        }
        out = self._render({"total_tokens": 0, "agents": []}, accounting)

        self.assertEqual(out["summary"], "The usage of this assessment's steps is only partly on record; "
                                         "the real figure may be higher.")
        self.assertIn("lower bound", out["title"])


    def test_unavailable_accounting_never_looks_like_zero_spend(self):
        accounting = {
            "state": "unavailable",
            "in_flight_request_may_have_spent": True,
        }
        out = self._render(None, accounting)
        self.assertEqual(out["summary"], "The usage of this assessment's steps could not be read "
                                         "(which does not mean none).")
        self.assertIn("does not mean zero", out["title"])

    def test_unavailable_accounting_overrides_numeric_snapshot_defaults(self):
        """A collector-error payload used to show a price despite unavailable accounting."""
        out = self._render({
            "total_tokens": 100, "cost_usd": 0.0, "cost_complete": True,
            "agents": [{"role": "A", "total_tokens": 100, "cost_usd": 0.0}],
        }, {"state": "unavailable"})
        self.assertEqual(out["summary"], "The usage of this assessment's steps could not be read "
                                         "(which does not mean none).")
        self.assertNotIn("$", out["summary"] + out["title"])
        self.assertIn("does not mean zero", out["title"])

    @staticmethod
    def _aux(**overrides) -> dict:
        base = {
            "schema_version": 1,
            "accounting_scope": "auxiliary_llm",
            "end_to_end_cost_complete": False,
            "record_state": "recorded",
            "coverage": "complete",
            "call_count": 0,
            "provider_attempt_count": 0,
            "total_tokens": None,
            "observed_tokens": None,
            "observed_cost_usd": None,
            "cost_complete": False,
            "calls": [],
        }
        base.update(overrides)
        return base

    def test_ended_run_with_incomplete_helper_record_never_says_so_far(self):
        pending_empty = self._aux(coverage="pending")
        for state in ("completed", "failed", "cancelled", "timeout"):
            for language, forbidden, expected in (
                (None, "so far", "There were no helper calls"),
                ("Simplified Chinese", "至今尚无", "本次没有规划搜索"),
            ):
                with self.subTest(state=state, language=language):
                    out = self._render(None, auxiliary=pending_empty, state=state, language=language)
                    self.assertNotIn(forbidden, out["auxiliary"])
                    self.assertIn(expected, out["auxiliary"])
        for language, expected in (
            (None, "so far"),
            ("Simplified Chinese", "至今尚无"),
        ):
            with self.subTest(state="running", language=language):
                out = self._render(None, auxiliary=pending_empty, state="running", language=language)
                self.assertIn(expected, out["auxiliary"])

    def test_ended_before_any_step_with_failed_helper_calls(self):
        accounting = {
            "state": "unavailable", "run_complete": False,
            "in_flight_request_may_have_spent": False,
        }
        progress = {
            "state": "failed",
            "stage": "Source Collection",
            "steps": [],
            "steps_next_cursor": 0,
            "steps_read_state": "ok",
            "stage_timings": [{"stage": "Source Collection", "duration_seconds": 1}],
            "artifacts": [],
        }
        two_failed = self._aux(
            coverage="partial",
            call_count=2,
            provider_attempt_count=2,
            calls=[
                {"stage": "search_planning", "state": "settled", "outcome": "call_failed", "total_tokens": None},
                {"stage": "translation", "state": "settled", "outcome": "call_failed", "total_tokens": None},
            ],
        )
        for language, step_line, helper_line, forbidden_steps, forbidden_helpers in (
            (None, "No step of this assessment ran.",
             "2 helper calls for search planning, translation or reading a PDF failed",
             "could not be read", "no token count on record"),
            ("Simplified Chinese", "这次运行没有进入任何步骤。",
             "规划搜索、翻译或读取 PDF 的辅助调用失败了 2 次",
             "无法读取", "token 数没有记录"),
        ):
            with self.subTest(language=language):
                out = self._render(
                    None, accounting, auxiliary=two_failed,
                    state="failed", progress=progress, language=language,
                )
                self.assertEqual(out["summary"], step_line)
                self.assertNotIn(forbidden_steps, out["summary"])
                self.assertIn(helper_line, out["auxiliary"])
                self.assertNotIn(forbidden_helpers, out["auxiliary"])
                self.assertNotIn("lower bound", out["auxiliary"])
                self.assertNotIn("下限", out["auxiliary"])

    def test_ended_run_whose_steps_ran_keeps_could_not_be_read(self):
        """A completed or mid-pipeline run with unreadable usage must not claim no step ran."""
        accounting = {
            "state": "unavailable", "run_complete": False,
            "in_flight_request_may_have_spent": False,
        }
        cases = (
            ("completed_with_report", {
                "state": "completed", "stage": "Done",
                "steps": [], "artifacts": ["sources", "report"],
                "runtime_metadata_unreadable": ["usage"],
            }),
            ("failed_in_phase_1", {
                "state": "failed", "stage": "Phase 1 — Academic · Patent · Market",
                "steps": [], "stage_timings": [{"stage": "Phase 1", "duration_seconds": 12}],
            }),
            ("failed_with_recorded_steps", {
                "state": "failed", "stage": "Source Collection",
                "steps": [{"label": "Agent 1"}], "steps_next_cursor": 1,
            }),
            ("failed_with_unreadable_usage_metadata", {
                "state": "failed", "stage": "Source Collection",
                "steps": [], "runtime_metadata_unreadable": ["usage"],
            }),
        )
        for name, progress in cases:
            for language, expected, forbidden in (
                (None, "The usage of this assessment's steps could not be read (which does not mean none).",
                 "No step of this assessment ran."),
                ("Simplified Chinese", "本次评估各步骤的用量记录无法读取（不代表为零）。",
                 "这次运行没有进入任何步骤。"),
            ):
                with self.subTest(case=name, language=language):
                    out = self._render(None, accounting, state=progress["state"], progress=progress, language=language)
                    self.assertEqual(out["summary"], expected)
                    self.assertNotIn(forbidden, out["summary"])
                    self.assertNotIn(forbidden, out["title"])

    def test_mixed_returned_and_failed_helper_calls_say_both_counts(self):
        mixed = self._aux(
            coverage="partial",
            call_count=3,
            provider_attempt_count=3,
            observed_tokens=500,
            observed_cost_usd=0.001,
            calls=[
                {"stage": "search_planning", "state": "settled", "outcome": "returned",
                 "total_tokens": 500, "observed_cost_usd": 0.001},
                {"stage": "translation", "state": "settled", "outcome": "call_failed",
                 "total_tokens": None, "observed_cost_usd": None},
                {"stage": "synonyms", "state": "settled", "outcome": "call_failed",
                 "total_tokens": None, "observed_cost_usd": None},
            ],
        )
        en = self._render(None, auxiliary=mixed, state="completed")["auxiliary"]
        self.assertIn("made 1 more request using 500 tokens", en)
        self.assertIn(", and 2 failed", en)
        zh = self._render(None, auxiliary=mixed, state="completed", language="Simplified Chinese")["auxiliary"]
        self.assertIn("另有 1 次规划搜索、翻译或读取 PDF 的辅助调用，用了 500 token", zh)
        self.assertIn("，另有 2 次失败", zh)

    def test_runtime_read_faults_are_explicit_and_code_owned(self):
        out = self._render(None, runtime_fields=[
            "usage", "usage_accounting", "checkpointing", "recovery", "private-invalid-value",
        ])
        for label in ("unreadable", "Usage and cost", "Usage completeness", "Checkpoint persistence", "Recovery"):
            self.assertIn(label, out["runtimeSummary"])
        self.assertNotIn("private-invalid-value", out["runtimeSummary"])
        self.assertEqual(self._render(None)["runtimeSummary"], "")

    def test_known_terminal_reason_and_method_are_inspectable(self):
        """The worker's reason must survive the final JavaScript formatter."""

        out = self._render(
            None,
            terminal={
                "record_state": "committed",
                "reason_code": "worker_completed",
                "termination_method": "worker_exit",
            },
            state="completed",
        )

        self.assertEqual(out["terminalSummary"], "worker completed")
        self.assertIn("Reason: the worker finished", out["terminalTitle"])
        self.assertIn("Termination: the process exited on its own", out["terminalTitle"])

    def test_terminal_tooltip_explains_known_endings_in_both_languages(self):
        """Technical details should explain the worker record without raw codes."""
        cases = (
            ("completed", "worker_completed", "already_exited",
             ("the worker finished", "the process had already exited"),
             ("工作进程已完成", "进程此前已退出")),
            ("failed", "worker_exception", "worker_exit",
             ("the worker stopped on an error. See the reason above", "the process exited on its own"),
             ("工作进程因错误停止，请查看上方的原因", "进程自行退出")),
            ("cancelled", "user_cancelled", "terminate",
             ("you cancelled the run", "the process was stopped"),
             ("你取消了本次运行", "进程已被停止")),
            ("timeout", "hard_timeout", "kill",
             ("the run reached its time limit", "the process was forcibly stopped"),
             ("运行已达到时限", "进程已被强制停止")),
        )
        for state, reason, method, english, chinese in cases:
            for language, expected in (("English", english), ("Simplified Chinese", chinese)):
                with self.subTest(state=state, language=language):
                    title = self._render(
                        None, state=state, language=language,
                        terminal={"reason_code": reason, "termination_method": method},
                    )["terminalTitle"]
                    lines = (
                        [f"Reason: {expected[0]}", f"Termination: {expected[1]}"]
                        if language == "English"
                        else [f"原因：{expected[0]}", f"终止方式：{expected[1]}"]
                    )
                    self.assertEqual(title.splitlines(), lines)

    def test_every_frozen_terminal_reason_has_a_distinct_summary(self):
        expected = {
            "worker_completed": "worker completed",
            "worker_exception": "worker failed",
            "user_cancelled": "cancelled by user",
            "hard_timeout": "hard timeout",
        }

        for reason, summary in expected.items():
            with self.subTest(reason=reason):
                out = self._render(
                    None,
                    terminal={
                        "record_state": "committed",
                        "reason_code": reason,
                        "termination_method": "worker_exit",
                    },
                    state="completed",
                )
                self.assertEqual(out["terminalSummary"], summary)

    def test_failed_run_with_a_named_reason_does_not_say_worker_failed(self):
        """Beside a line that says why the run stopped, "worker failed" read as a crash."""
        terminal = {"record_state": "committed", "reason_code": "worker_exception",
                    "termination_method": "worker_exit"}
        cases = (
            ("insufficient_evidence", "the worker stopped, see the reason above", "工作进程已停止，原因见上方"),
            ("quality_checks", "the worker stopped, see the reason above", "工作进程已停止，原因见上方"),
            ("unknown", "worker failed", "工作进程失败"),
            ("", "worker failed", "工作进程失败"),
        )
        for error_code, english, chinese in cases:
            for language, expected in (("English", english), ("Simplified Chinese", chinese)):
                with self.subTest(error_code=error_code, language=language):
                    out = self._render(None, terminal=terminal, state="failed",
                                       error_code=error_code, language=language)
                    self.assertEqual(out["terminalSummary"], expected)

    def test_future_terminal_reason_is_preserved_verbatim(self):
        """Unknown codes are evidence, not a reason to fall back to silence."""

        out = self._render(
            None,
            terminal={
                "record_state": "committed",
                "reason_code": "future_supervisor_stop",
                "termination_method": "future_method",
            },
            state="failed",
        )

        self.assertIn("future_supervisor_stop", out["terminalSummary"])
        self.assertIn("future_supervisor_stop", out["terminalTitle"])
        self.assertIn("future_method", out["terminalTitle"])

    def test_missing_and_unreadable_terminal_records_do_not_look_clean(self):
        missing = self._render(None, terminal=None, state="completed")
        unreadable = self._render(
            None,
            terminal={"record_state": "unreadable"},
            state="failed",
        )

        self.assertEqual(missing["terminalSummary"], "how it ended was not recorded")
        self.assertIn("did not record how this run ended", missing["terminalTitle"])
        self.assertEqual(unreadable["terminalSummary"], "terminal record unreadable")
        self.assertIn("could not be validated", unreadable["terminalTitle"])

        missing_zh = self._render(None, terminal=None, state="completed", language="Simplified Chinese")
        self.assertEqual(missing_zh["terminalSummary"], "没有记录结束方式")
        self.assertEqual(missing_zh["terminalTitle"], "服务器没有记下这次运行是怎么结束的。")

    def test_server_restart_omits_missing_terminal_line(self):
        for lang in (None, "Simplified Chinese"):
            with self.subTest(lang=lang):
                out = self._render(
                    None,
                    terminal=None,
                    state="failed",
                    error_code="server_restart",
                    language=lang,
                )
                self.assertEqual(out["terminalSummary"], "")
                self.assertEqual(out["terminalTitle"], "")

    def test_live_run_without_terminal_record_remains_silent(self):
        out = self._render(None, terminal=None, state="running")

        self.assertEqual(out["terminalSummary"], "")
        self.assertEqual(out["terminalTitle"], "")

    def test_app_delivers_terminal_projection_to_a_dedicated_dom_seam(self):
        """A correct formatter is useless if app.js or HTML drops its output."""

        source = _APP_JS.read_text(encoding="utf-8")
        markup = _INDEX_HTML.read_text(encoding="utf-8")

        self.assertIn("terminalSummary(terminal, state, progress.error_code)", source)
        self.assertIn("terminalTitle(terminal, state, progress.error_code)", source)
        self.assertIn('id="run-terminal"', markup)

    # ── Why a run ended, and whether it spent one of today's runs ────────

    _OPERATOR_SIDE = ("The model this deployment is set to rejected the request. "
                      "Nothing in your request caused this; the operator can find it by the run ID.")
    _RESUMABLE = {"state": "partial", "committed_nodes": ["retrieval"], "errors": []}

    # Not "_outcome": unittest.TestCase already owns that name.
    def _outcome_line(self, language: str | None = None, **outcome) -> str:
        payload = {"outcome": outcome, "language": language}
        result = subprocess.run(
            [_node(), str(self._work / "harness.mjs"), json.dumps(payload)],
            capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self._work,
        )
        self.assertEqual(result.returncode, 0, result.stderr[:800])
        return json.loads(result.stdout)["outcome"]

    def test_a_charged_failure_says_so_and_what_resuming_costs(self):
        """The 2026-10-23 production failure: a code holder lost one of three
        daily runs to the operator's model switch and was told to check a
        setting they do not have. The line says whose problem it was and that
        the run counted. What resuming costs is said beside the button that
        does it since 2026-11-16 (run.js resumeNote,
        tests/test_failure_next_steps.py), with where it starts and on which
        model."""
        text = self._outcome_line(state="failed", error=self._OPERATOR_SIDE, daily_charge="charged",
                             checkpointing=self._RESUMABLE)
        self.assertEqual(text, self._OPERATOR_SIDE + " This run counted toward today's quota.")
        # Without a checkpoint the line is the same: resuming was never its subject.
        without = self._outcome_line(state="failed", error=self._OPERATOR_SIDE, daily_charge="charged",
                                checkpointing={"state": "partial", "committed_nodes": []})
        self.assertTrue(without.endswith("This run counted toward today's quota."))

    def test_the_same_line_in_chinese(self):
        text = self._outcome_line(language="Simplified Chinese", state="failed", error=self._OPERATOR_SIDE,
                             daily_charge="charged", checkpointing=self._RESUMABLE)
        self.assertEqual(text, self._OPERATOR_SIDE + "本次运行已计入今日额度。")

    _OWN_KEY = ("A provider rejected one of your keys. Check the model key and the search key "
                "under API keys, then start again.")

    def test_the_cause_is_worded_in_chinese_for_whoever_can_act_on_it(self):
        """A Chinese reader got the API's English sentence followed by a
        Chinese quota sentence. The API now names the cause and whose keys
        the run used, and the page words that pair."""
        own = self._outcome_line(language="Simplified Chinese", state="failed", error=self._OWN_KEY,
                                 error_code="provider_auth", funded_by="own_keys", daily_charge="not_charged")
        self.assertEqual(own, "有一个服务商拒绝了你的 Key。请在“API Key”里检查模型 Key 和检索 Key，然后重新开始。"
                              "本次运行不占用每日额度。")
        coded = self._outcome_line(language="Simplified Chinese", state="failed", error=self._OPERATOR_SIDE,
                                   error_code="provider_request_rejected", funded_by="deployment",
                                   daily_charge="charged")
        self.assertEqual(coded, "本站设置的模型拒绝了请求。这不是你的请求造成的；运营者可以凭运行 ID 查到原因。"
                                "本次运行已计入今日额度。")
        # A cause with one wording for every reader, and a run nobody owns.
        for funded_by in ("own_keys", "deployment", None):
            with self.subTest(funded_by=funded_by):
                self.assertEqual(
                    self._outcome_line(language="Simplified Chinese", state="failed", error="English.",
                                       error_code="insufficient_evidence", funded_by=funded_by),
                    "系统未能为这个课题收集到足够的已校验证据。请稍后重试或调整课题。")
        self.assertEqual(
            self._outcome_line(language="Simplified Chinese", state="cancelled", error="Cancelled by request.",
                               error_code="cancelled"), "已按请求取消。")

    def test_academic_shortfall_reaches_the_outcome_before_retry(self):
        """The earlier header hid the saved 2-of-3 shortfall behind generic retry advice."""
        failure = dict(state="failed", error_code="insufficient_evidence", error="Generic failure.",
                       artifacts=["retrieval"], daily_charge="charged")
        shortfall = dict(stage="academic_relevance_filter", accepted_sources=2, required_sources=3)
        self.assertEqual(
            self._outcome_line(language="Simplified Chinese", **failure, retrieval_shortfall=shortfall),
            "最终筛选后保留了 2 条学术来源，至少需要 3 条。评估在写报告前停止。本次运行已计入今日额度。")
        early = dict(shortfall, stage="academic_validation", accepted_sources=0, required_sources=5)
        self.assertEqual(
            self._outcome_line(**{**failure, "daily_charge": None}, retrieval_shortfall=early),
            "Academic sources fell short after validation (0 passed, minimum 5). "
            "The assessment stopped before a report was written.")
        # A known draft means the writer got further. Missing counts or a planning
        # record must never be presented as the results of final validation.
        self.assertNotIn("before a report", self._outcome_line(
            **{**failure, "artifacts": ["draft", "retrieval"]}, retrieval_shortfall=shortfall))
        for bad in (None, dict(shortfall, stage="topic_planning"), dict(shortfall, accepted_sources=None)):
            text = self._outcome_line(**failure, retrieval_shortfall=bad)
            self.assertNotIn("minimum", text)
            self.assertIn("No report is available", text)

    def test_english_and_unknown_causes_keep_the_apis_own_sentence(self):
        # English is the sentence the server allowlists; the page holds no second copy.
        self.assertEqual(
            self._outcome_line(state="failed", error=self._OWN_KEY, error_code="provider_auth", funded_by="own_keys"),
            self._OWN_KEY)
        # A cause this page has not learned yet is shown as sent, not guessed at.
        for code in ("a_future_cause", "", None):
            with self.subTest(code=code):
                self.assertEqual(
                    self._outcome_line(language="Simplified Chinese", state="failed", error="A new sentence.",
                                       error_code=code, funded_by="own_keys"),
                    "A new sentence.")

    def test_refunded_and_uncharged_runs_say_which(self):
        self.assertEqual(
            self._outcome_line(state="failed", error="The analysis failed.", daily_charge="refunded"),
            "The analysis failed. This run did not count toward today's quota: it failed before any work began.")
        self.assertEqual(
            self._outcome_line(state="timeout", error="Took too long.", daily_charge="not_charged"),
            "Took too long. This run did not use the daily quota.")

    def test_a_run_refunded_because_the_provider_was_unreachable_says_so(self):
        """2026-11-09: the writer's request failed on eight connections in a
        row. The refund existed only for a run that never started, and its
        sentence would have been false for this one."""
        unreachable = "An upstream service could not be reached. Retry later."
        self.assertEqual(
            self._outcome_line(state="failed", error=unreachable, daily_charge="refunded",
                               daily_charge_reason="provider_unreachable"),
            unreachable + " This run did not count toward today's quota: the model provider could not "
                          "be reached, which nothing in your request caused.")
        self.assertEqual(
            self._outcome_line(language="Simplified Chinese", state="failed", error=unreachable,
                               daily_charge="refunded", daily_charge_reason="provider_unreachable"),
            unreachable + "本次运行未计入今日额度：模型服务暂时无法连接，与你的请求无关。")
        self.assertEqual(
            self._outcome_line(state="failed", error="Stopped.", daily_charge="refunded",
                               daily_charge_reason="server_restart"),
            "Stopped. This run did not count toward today's quota: the server restarted while it was going.")
        self.assertEqual(
            self._outcome_line(language="Simplified Chinese", state="failed", error="Stopped.",
                               daily_charge="refunded", daily_charge_reason="server_restart"),
            "Stopped.本次运行未计入今日额度：运行期间服务器重启了。")
        for reason in ("launch_failed", None):
            with self.subTest(reason=reason):
                self.assertTrue(self._outcome_line(state="failed", error="The analysis failed.", daily_charge="refunded",
                                                   daily_charge_reason=reason).endswith("it failed before any work began."))
        # The reason alone never invents a refund.
        self.assertTrue(self._outcome_line(state="failed", error="x", daily_charge="charged",
                                           daily_charge_reason="provider_unreachable").endswith("counted toward today's quota."))

    def test_no_quota_sentence_is_invented_for_an_unrecorded_or_unreadable_charge(self):
        for charge in ("not_recorded", "unreadable", None):
            with self.subTest(charge=charge):
                self.assertEqual(self._outcome_line(state="failed", error="The analysis failed.", daily_charge=charge),
                                 "The analysis failed.")

    def test_only_a_run_that_stopped_short_gets_the_line(self):
        for state in ("completed", "running", "unknown", ""):
            with self.subTest(state=state):
                self.assertEqual(self._outcome_line(state=state, error="stale", daily_charge="charged"), "")
        self.assertEqual(self._outcome_line(state="cancelled", daily_charge="charged"),
                         "This run counted toward today's quota.")

    def test_app_delivers_the_outcome_line_to_its_own_dom_seam(self):
        source = _APP_JS.read_text(encoding="utf-8")
        markup = _INDEX_HTML.read_text(encoding="utf-8")
        # Whether the run spent a daily run is said to its owner; a reader of a shared link is told the reason only.
        # Whether they can resume it decides what a time limit's sentence says (#1219).
        call = source[source.index("runView.outcomeSummary({"):]
        call = " ".join(call[:call.index("});")].split())
        self.assertIn("...progress, ...resumeOffer(progress), daily_charge: reader ? null : daily_charge", call)
        self.assertIn('id="run-outcome"', markup)


@unittest.skipUnless(_node(), "node not installed")
class LocaleParityTests(unittest.TestCase):
    """Every key the English table defines must exist in the Chinese one.

    i18n.js falls back to English for a missing key, so the failure is not a
    bare identifier in the interface — it is a Chinese page with an English
    phrase in it, which nobody reports as a bug and nobody notices in review.
    """

    def test_locales_define_the_same_keys(self):
        # STRINGS is module-private and the module touches localStorage on
        # import, so the table is read by evaluating just the literal rather
        # than by exporting it purely for a test's benefit.
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "parse.mjs").write_text(textwrap.dedent("""
                import { readFileSync } from "node:fs";
                const src = readFileSync(process.argv[2], "utf-8");
                const start = src.indexOf("const STRINGS = {");
                const end = src.indexOf("\\n};", start);
                const literal = src.slice(start + "const STRINGS =".length, end + 2);
                const table = new Function(`return ${literal}`)();
                console.log(JSON.stringify(Object.fromEntries(
                    Object.entries(table).map(([lang, v]) => [lang, Object.keys(v)])
                )));
            """), encoding="utf-8")
            result = subprocess.run(
                [_node(), str(work / "parse.mjs"), str(_I18N_JS)],
                capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
            )
            self.assertEqual(result.returncode, 0, result.stderr[:400])

        keys = json.loads(result.stdout)
        self.assertGreaterEqual(len(keys), 2, f"expected several locales, got {list(keys)}")
        # English is the source language per the module's own header, and the
        # locales are named in full ("English", "Simplified Chinese") because
        # those strings are also what the language picker displays.
        source = "English"
        self.assertIn(source, keys)
        self.assertGreater(len(keys[source]), 50, "parsed table looks truncated")

        # Compared against every other locale rather than a hardcoded second
        # one, so adding a third language is covered the day it lands.
        for locale, defined in keys.items():
            if locale == source:
                continue
            with self.subTest(locale=locale):
                self.assertFalse(
                    set(keys[source]) - set(defined),
                    f"untranslated: {sorted(set(keys[source]) - set(defined))}")
                self.assertFalse(
                    set(defined) - set(keys[source]),
                    f"defined only in {locale}: {sorted(set(defined) - set(keys[source]))}")


@unittest.skipUnless(_node(), "node not installed")
class GroundingPanelTests(unittest.TestCase):
    """The panel exists so a reader learns what was *not* verified.

    The server is careful to keep "figure absent from the source" and "no
    source text to check against" apart, and the whole chain is wasted if the
    last step renders a large unverifiable count as if it were a pass. These
    assertions are about that presentation, run through the shipped result.js
    rather than a transcription of it.
    """

    _RESULT_JS = _REPO / "web" / "static" / "js" / "result.js"

    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        work = Path(cls._tmp.name)

        source = cls._RESULT_JS.read_text(encoding="utf-8")
        source = source.replace('import * as api from "./api.js";', "const api = {};")
        (work / "result.mjs").write_text(source, encoding="utf-8")
        shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")
        shutil.copy2(_I18N_JS, work / "i18n.js")

        # renderGrounding is exported for this, as renderMarkdown already is
        # in the same module. The DOM stub is thin enough to record what was
        # built without pulling in a browser.
        (work / "harness.mjs").write_text(textwrap.dedent("""
            globalThis.localStorage = { getItem: () => null, setItem: () => {} };

            function makeNode(tag) {
                const node = {
                    tagName: tag, className: "", textContent: "", hidden: false,
                    dataset: {}, children: [], innerHTML: "",
                    append(...kids) { this.children.push(...kids); },
                    addEventListener() {},
                    querySelector() { return makeNode("div"); },
                };
                return node;
            }
            globalThis.document = { createElement: makeNode };

            const { renderGrounding } = await import("./result.mjs");
            const node = renderGrounding(JSON.parse(process.argv[2]));

            function flatten(n, out = []) {
                out.push({ cls: n.className || "", text: n.textContent || "" });
                for (const kid of n.children || []) flatten(kid, out);
                return out;
            }
            console.log(JSON.stringify(flatten(node)));
        """), encoding="utf-8")
        cls._work = work

        warm = subprocess.run(
            [_node(), str(work / "harness.mjs"), '{"checked":0}'],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
        )
        if warm.returncode != 0:
            raise RuntimeError(f"result.js failed to load: {warm.stderr[:500]}")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _render(self, data) -> list[dict]:
        result = subprocess.run(
            [_node(), str(self._work / "harness.mjs"), json.dumps(data)],
            capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self._work,
        )
        if result.returncode != 0:
            self.fail(f"harness failed: {result.stderr[:400]}")
        return json.loads(result.stdout)

    def _texts(self, nodes) -> str:
        return " | ".join(n["text"] for n in nodes if n["text"])

    def test_all_three_counts_are_shown_together(self):
        """A reader given only "0 unsupported" would conclude the report was
        verified, when in this run almost nothing could be checked."""
        nodes = self._render({"checked": 2, "ungrounded": 0, "unverifiable": 205})
        text = self._texts(nodes)
        for value in ("2", "0", "205"):
            with self.subTest(value=value):
                self.assertIn(value, text)

    def test_an_ungrounded_finding_is_marked(self):
        nodes = self._render({
            "checked": 1, "ungrounded": 1, "unverifiable": 0,
            "findings": [{"domain": "academic", "finding_id": "AF1",
                          "status": "ungrounded", "claim": "efficiency reached 26.1%",
                          "ungrounded_figures": ["26.1"]}],
        })
        classes = " ".join(n["cls"] for n in nodes)
        self.assertIn("grounding__item--ungrounded", classes)
        self.assertIn("26.1", self._texts(nodes))

    def test_an_unverifiable_finding_states_why(self):
        """Not styled or worded as a failure: the source text was missing, not
        contradictory, and conflating the two is the error this whole feature
        is built to avoid."""
        nodes = self._render({
            "checked": 0, "ungrounded": 0, "unverifiable": 1,
            "findings": [{"domain": "market", "finding_id": "MF1",
                          "status": "unverifiable", "claim": "the market reached $12.5bn",
                          "unverifiable_reason": "every cited source carries only a "
                                                 "search snippet"}],
        })
        classes = " ".join(n["cls"] for n in nodes)
        self.assertNotIn("grounding__item--ungrounded", classes)
        self.assertIn("search snippet", self._texts(nodes))

    def test_per_domain_breakdown_is_rendered(self):
        nodes = self._render({
            "checked": 2, "ungrounded": 0, "unverifiable": 3,
            "by_domain": {
                "academic": {"checked": 2, "ungrounded": 0, "unverifiable": 0},
                "market": {"checked": 0, "ungrounded": 0, "unverifiable": 3},
            },
        })
        text = self._texts(nodes)
        self.assertIn("2/2", text)
        self.assertIn("0/3", text)

    def test_a_clean_run_renders_without_a_detail_list(self):
        """Everything grounded means no rows; the panel should still show the
        counts rather than an empty list."""
        nodes = self._render({"checked": 5, "ungrounded": 0, "unverifiable": 0,
                              "findings": []})
        classes = " ".join(n["cls"] for n in nodes)
        self.assertIn("grounding__stats", classes)
        self.assertNotIn("grounding__list", classes)
