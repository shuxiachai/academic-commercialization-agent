"""A user confirms the planner's reading of a topic before a run searches it.

The planner once renamed "hyperloop" and drifted on vertical farming; each
time the run spent all its stages, and a daily run, on off-topic sources.
These pin the preview endpoint, the confirmed plan's bounds, and that the
confirmed plan is what retrieval actually searches.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from academic_agent.checkpoint_runtime import retrieval_identity
from academic_agent.language import TopicSearchPlan
from academic_agent.run_spec import RUN_SPEC_FILENAME, RunSpec, SearchPlan
from academic_agent.source_clients import SourceCollectionError
from api import access, plan_preview, runs
from api.main import app
from tests.test_weight_profile_chain import _collect

_PLAN = {
    "search_topic": "hyperloop transportation system",
    "aliases": ["vacuum tube maglev train"],
    "components": [],
}


class SearchPlanBoundsTests(unittest.TestCase):
    def test_whitespace_is_collapsed(self):
        plan = SearchPlan(search_topic="  hyperloop \n transport ", aliases=[" maglev   train "])
        self.assertEqual(plan.search_topic, "hyperloop transport")
        self.assertEqual(plan.aliases, ("maglev train",))

    def test_phrases_outside_the_planner_bounds_are_rejected(self):
        for bad in (
            {"search_topic": "ab"},
            {"search_topic": "x" * 201},
            {"search_topic": " ".join(["word"] * 25)},
            {"search_topic": "hyperloop", "aliases": ["a", "b", "c"]},
            {"search_topic": "hyperloop", "aliases": ["hyperloop"]},
            {"search_topic": "hyperloop", "unexpected": "field"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                SearchPlan(**bad)

    def test_one_component_is_dropped_like_the_planner_drops_it(self):
        self.assertEqual(SearchPlan(search_topic="hyperloop", components=["maglev"]).components, ())

    def test_a_plan_is_part_of_the_retrieval_identity(self):
        from datetime import date
        identity = lambda spec: retrieval_identity(spec, revision="r", as_of_date=date(2026, 10, 21)).input_sha256  # noqa: E731
        self.assertNotEqual(
            identity(RunSpec(topic="hyperloop")),
            identity(RunSpec(topic="hyperloop", search_plan=SearchPlan(**_PLAN))),
        )


def _searched(**overrides) -> tuple[str, list[str]]:
    """What retrieval searched: from the collection, or from the shortage
    diagnostics when the fixture sources do not match that phrase."""
    try:
        collection = _collect(**overrides)
    except SourceCollectionError as exc:
        return exc.diagnostics["search_topic"], exc.diagnostics["aliases"]
    return collection.topic, collection.search_aliases


class RetrievalSearchesTheConfirmedPlanTests(unittest.TestCase):
    def test_the_planner_is_not_called_again(self):
        with patch("academic_agent.language.plan_topic_search", side_effect=AssertionError("planned twice")):
            searched = _searched(search_plan=SearchPlan(**_PLAN))
        self.assertEqual(searched, ("hyperloop transportation system", ["vacuum tube maglev train"]))

    def test_a_requested_assessment_is_still_left_out_of_the_search(self):
        plan = SearchPlan(search_topic="hyperloop commercial viability")
        with patch("academic_agent.language.plan_topic_search", side_effect=AssertionError("planned twice")):
            self.assertEqual(_searched(search_plan=plan)[0], "hyperloop")

    def test_without_a_plan_the_worker_still_plans(self):
        planned = TopicSearchPlan(search_topic="planner reading of the topic")
        with patch("academic_agent.language.plan_topic_search", return_value=planned) as planner:
            searched = _searched()
        planner.assert_called_once()
        self.assertEqual(searched[0], "planner reading of the topic")

    def test_the_worker_passes_the_spec_plan_to_retrieval(self):
        from academic_agent import pipeline_worker, run_output, source_pipeline

        seen: dict = {}

        def _capture(topic, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop here; the rest of the run costs money")

        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-id"
            RunSpec(topic="hyperloop", search_plan=SearchPlan(**_PLAN)).save(run_dir)
            argv = ["pipeline_worker", "run-id", "hyperloop", "--run-spec", str(run_dir / RUN_SPEC_FILENAME)]
            with mock.patch.object(source_pipeline, "collect_source_collection", _capture), \
                    mock.patch.object(run_output, "DEFAULT_OUTPUT_ROOT", Path(tmp)), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(sys, "stderr", mock.Mock()):
                with self.assertRaises(SystemExit):
                    pipeline_worker.main()
        self.assertEqual(seen.get("search_plan"), SearchPlan(**_PLAN))


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for patcher in (
            patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.tmp),
            patch.object(runs, "DAILY_CAP", 0),
            patch.object(access, "ACCESS_CODE", None),
            patch.object(access, "ACCESS_CODES", "for-alice,for-bob"),
            patch.object(access, "ADMIN_CODE", None),
            patch.object(plan_preview, "DAILY_LIMIT", 2),
            patch.object(plan_preview, "_counts", {}),
            patch.object(plan_preview, "plan_topic_search", return_value=TopicSearchPlan(
                search_topic="hyperloop transportation system", aliases=("vacuum tube maglev train",))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        runs._registry.clear()
        self.addCleanup(runs._registry.clear)
        self.client = TestClient(app)

    def _preview(self, code: str | None = "for-alice", topic: str = "帮我评估 hyperloop 的商业潜力"):
        headers = {"X-Access-Code": code} if code else {}
        return self.client.post("/api/plan", json={"topic": topic}, headers=headers)

    def test_the_access_check_advertises_previews(self):
        r = self.client.get("/api/access/check", headers={"X-Access-Code": "for-alice"})
        self.assertEqual(r.json(), {"ok": True, "plan_preview": True, "daily_quota": False})

    def test_a_preview_returns_the_planner_reading(self):
        r = self._preview()
        self.assertEqual(r.status_code, 200, r.text)
        # No ended run on record here, so no estimate; the limit is the default one.
        self.assertEqual(r.json(), {"planned": True, "no_plan_reason": None, "resolved": True, **_PLAN,
                                    "identified_paper": None, "run_eta": None, "time_limit_seconds": runs.TIMEOUT_SECONDS,
                                    "report_language": "Simplified Chinese"})

    def test_a_preview_names_the_language_a_run_left_on_auto_would_write_in(self):
        for topic, language in (
            ("Festkörperbatterien für Elektrofahrzeuge", "English"),
            ("Batteries à l'état solide pour véhicules", "English"),
            ("Solid-state batteries for vehicles", "English"),
            ("固态电池在电动汽车中的应用", "Simplified Chinese"),
            ("전기차용 전고체 배터리", "Korean"),
            ("Твердотельные аккумуляторы", "Russian"),
        ):
            with self.subTest(topic=topic), patch.object(plan_preview, "DAILY_LIMIT", 20):
                r = self._preview(topic=topic)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["report_language"], language)

    def _ended_runs(self):
        """The replay fixture's ended runs (tests/test_eta_replay.py), in this test's output root."""
        from api import eta
        from tests.test_eta_replay import FIXTURE, _write

        for serial, entry in enumerate(FIXTURE["history"], start=1):
            _write(self.tmp, serial, entry)
        eta._cache.pop(self.tmp, None)
        self.addCleanup(eta._cache.pop, self.tmp, None)

    def test_a_preview_says_what_a_run_started_now_would_take(self):
        """The 2026-11-27 review: the button that starts the run, under the reading, said nothing of
        how long the run takes. The reply carries the estimate a running run's page shows before
        its worker names a stage (api/eta.py), so the button can say it beside itself; not a second
        estimate. Asserted on the reply, where an undeclared field would be dropped, and as the rule:
        every field of that estimate arrives."""
        from api import eta

        self._ended_runs()
        expected = eta.estimate("", [])
        self.assertIsNotNone(expected, "the fixture has a time for every stage")
        body = self._preview().json()
        self.assertEqual(body["run_eta"], expected)
        self.assertEqual(set(body["run_eta"]), set(expected))
        self.assertLessEqual(body["run_eta"]["high_seconds"], max(r["total"] for r in eta._records()))
        self.assertEqual(body["time_limit_seconds"], runs.TIMEOUT_SECONDS)

    def test_a_history_that_cannot_be_read_is_no_estimate_not_a_failed_preview(self):
        from api import eta

        with patch.object(eta, "_records", side_effect=OSError("output root unreadable")):
            r = self._preview()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["run_eta"])

    def test_the_limit_said_is_the_one_a_run_on_the_same_keys_would_get(self):
        """A model known to run only in thinking mode gets a longer limit (runs._hard_timeout_seconds),
        and the preview has just asked that model: the limit is resolved for the keys the run will
        use, the account's own or none."""
        asked = []

        def limit(byok):
            asked.append(byok)
            return runs.THINKING_TIMEOUT_SECONDS

        keys = {"llm_provider": "qwen", "llm_api_key": "sk-OWN-SECRET", "llm_model": "qwen3.8-flash",
                "tavily_api_key": "tvly-OWN-SECRET"}
        with patch.object(runs, "_hard_timeout_seconds", limit):
            plain = self._preview().json()
            own = self.client.post("/api/plan", json={"topic": "hyperloop", **keys},
                                   headers={"X-Access-Code": "for-bob"}).json()
        self.assertEqual((plain["time_limit_seconds"], own["time_limit_seconds"]),
                         (runs.THINKING_TIMEOUT_SECONDS, runs.THINKING_TIMEOUT_SECONDS))
        # None: a code holder's run is on the deployment's keys.
        self.assertEqual([(byok.llm_provider, byok.llm_model) if byok else None for byok in asked],
                         [None, ("qwen", "qwen3.8-flash")])

    def test_a_model_that_gave_no_answer_is_not_shown_as_a_reading(self):
        # The planner falls back to the topic as typed; a run may proceed on
        # that, but a preview that showed it would confirm nothing.
        with patch.object(plan_preview, "plan_topic_search",
                          return_value=TopicSearchPlan(search_topic="hyperloop", planned=False)):
            body = self._preview().json()
        self.assertEqual((body["planned"], body["search_topic"]), (False, "hyperloop"))

    @pytest.mark.allow_llm
    def test_a_preview_says_whether_the_call_failed_or_the_answer_had_no_phrase(self):
        """#974: a preview answered within a second with planned false and no
        reason, and the page said the model "did not answer" when the call to
        it had failed. The answer now says which; no provider text is in it."""
        from academic_agent import language

        def refused(*_args, **_kwargs):
            raise RuntimeError("provider said: sk-SECRET quota exceeded")

        with patch.object(plan_preview, "plan_topic_search", language.plan_topic_search), \
                patch.object(language, "_provider_request", refused), \
                warnings.catch_warnings():
            warnings.simplefilter("ignore")
            failed = self._preview(topic="hyperloop for freight").json()
        self.assertEqual((failed["planned"], failed["no_plan_reason"]), (False, "call_failed"))
        self.assertNotIn("sk-SECRET", json.dumps(failed))

        with patch.object(plan_preview, "plan_topic_search", language.plan_topic_search), \
                patch.object(language, "_llm_call", return_value="Hyperloop is a promising idea."):
            unread = self._preview(topic="hyperloop for freight").json()
        self.assertEqual((unread["planned"], unread["no_plan_reason"]), (False, "no_search_phrase"))
        self.assertEqual(unread["search_topic"], "hyperloop for freight")

    @pytest.mark.allow_llm
    def test_a_preview_distinguishes_refused_key_and_provider_fault_without_provider_text(self):
        """#1562: 401 -> key_refused; 408/429/5xx/timeout -> provider_fault;
        400/402/403/404 and other errors -> call_failed, with no provider text."""
        import io
        from urllib.error import HTTPError, URLError
        from urllib.request import Request
        from academic_agent import language

        fake_req = Request("https://provider.test/v1/chat/completions", data=b'{"model":"m"}', method="POST")

        def http_err(code: int) -> HTTPError:
            return HTTPError(
                "https://provider.test/v1/chat/completions",
                code,
                f"provider detail sk-SECRET-{code}",
                hdrs={},
                fp=io.BytesIO(f'{{"error":"sk-SECRET-body-{code}"}}'.encode()),
            )

        cases: list[tuple[str, Exception, str]] = [
            ("http-401", http_err(401), "key_refused"),
            ("http-408", http_err(408), "provider_fault"),
            ("http-429", http_err(429), "provider_fault"),
            ("http-500", http_err(500), "provider_fault"),
            ("http-503", http_err(503), "provider_fault"),
            ("http-529", http_err(529), "provider_fault"),
            ("timeout", TimeoutError("sk-SECRET timed out"), "provider_fault"),
            ("urlerror-timeout", URLError(TimeoutError("sk-SECRET connect timeout")), "provider_fault"),
            ("http-400", http_err(400), "call_failed"),
            ("http-402", http_err(402), "balance_empty"),
            ("http-403", http_err(403), "call_failed"),
            ("http-404", http_err(404), "call_failed"),
            ("urlerror-unreachable", URLError(OSError("sk-SECRET dns failed")), "call_failed"),
        ]
        with patch.object(plan_preview, "DAILY_LIMIT", 50), \
                patch.object(plan_preview, "plan_topic_search", language.plan_topic_search), \
                patch.object(language, "_UNSENT_DELAY_SECONDS", 0.0), \
                patch.object(language, "_provider_request", return_value=(fake_req, "openai", None, {})), \
                warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for label, exc, expected in cases:
                with self.subTest(case=label), patch.object(language, "urlopen", side_effect=exc):
                    plan = language.plan_topic_search("hyperloop for freight", n=2)
                    self.assertEqual((plan.planned, plan.call_failed, plan.call_failure_reason),
                                     (False, True, expected))
                    body = self._preview(topic="hyperloop for freight").json()
                    self.assertEqual((body["planned"], body["no_plan_reason"]), (False, expected))
                    self.assertNotIn("sk-SECRET", json.dumps(body))

    @pytest.mark.allow_llm
    def test_a_preview_reports_content_blocked_and_balance_empty_without_provider_text(self):
        """#1636: stop_reason refusal and 400 data_inspection_failed -> content_blocked;
        402 and 400 empty-balance -> balance_empty; parameter-refusal 400 still retries."""
        import io
        from contextlib import contextmanager
        from types import SimpleNamespace
        from urllib.error import HTTPError
        from urllib.request import Request
        from academic_agent import language, llm_parameter_fallback as fallback

        secret = "PROVIDER-RAW-SECRET-TEXT"
        fake_req = Request("https://provider.test/v1/chat/completions", data=b'{"model":"m","max_tokens":260}', method="POST")
        anthropic_req = Request("https://provider.test/v1/messages", data=b'{"model":"claude-sonnet-5","max_tokens":7760}', method="POST")

        def make_http_error(code: int, body_text: str) -> HTTPError:
            return HTTPError(
                "https://provider.test/v1/chat/completions",
                code,
                f"Bad {secret}",
                hdrs={},
                fp=io.BytesIO(body_text.encode("utf-8")),
            )

        # Row 1: HTTP 200 Anthropic refusal with no text -> content_blocked.
        @contextmanager
        def refused_urlopen(_req, *, timeout):
            payload = {"content": [], "stop_reason": "refusal", "explanation": secret,
                       "usage": {"input_tokens": 10, "output_tokens": 0}}
            yield SimpleNamespace(read=lambda: json.dumps(payload).encode("utf-8"))

        with patch.object(plan_preview, "DAILY_LIMIT", 50), \
                patch.object(plan_preview, "plan_topic_search", language.plan_topic_search), \
                patch.object(language, "_provider_request", return_value=(anthropic_req, "anthropic", None, {})), \
                patch.object(language, "urlopen", refused_urlopen), \
                patch("sys.stdout", new=io.StringIO()) as stdout, \
                warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            body = self._preview(topic="bioengineered pathogen defense").json()
        self.assertEqual((body["planned"], body["no_plan_reason"]), (False, "content_blocked"))
        for text in (json.dumps(body), stdout.getvalue(), " ".join(str(w.message) for w in caught)):
            self.assertNotIn(secret, text)

        # Rows 2-4 + controls: 400 data_inspection_failed / DataInspectionFailed,
        # 402 Insufficient Balance, 400 credit balance is too low / insufficient balance,
        # and other 400 / 401 / 429 / 500 controls.
        http_cases = [
            ("400-data-inspection-snake", 400, f'{{"error":{{"code":"data_inspection_failed","message":"{secret}"}}}}', "content_blocked"),
            ("400-data-inspection-camel", 400, f'{{"error":{{"code":"DataInspectionFailed","message":"{secret}"}}}}', "content_blocked"),
            ("402-insufficient-balance", 402, f'{{"error":{{"message":"Insufficient Balance {secret}"}}}}', "balance_empty"),
            ("400-credit-balance-low", 400, f'{{"error":{{"message":"Your credit balance is too low to access the API {secret}"}}}}', "balance_empty"),
            ("400-insufficient-balance", 400, f'{{"error":{{"message":"Insufficient Balance {secret}"}}}}', "balance_empty"),
            ("400-other", 400, f'{{"error":{{"message":"unknown model foo {secret}"}}}}', "call_failed"),
            ("401-auth", 401, f'{{"error":{{"message":"invalid api key {secret}"}}}}', "key_refused"),
            ("429-rate", 429, f'{{"error":{{"message":"rate limit {secret}"}}}}', "provider_fault"),
            ("500-server", 500, f'{{"error":{{"message":"internal error {secret}"}}}}', "provider_fault"),
        ]
        for label, code, err_body, expected in http_cases:
            with self.subTest(case=label), \
                    patch.object(plan_preview, "DAILY_LIMIT", 50), \
                    patch.object(plan_preview, "plan_topic_search", language.plan_topic_search), \
                    patch.object(language, "_provider_request", return_value=(fake_req, "openai", ("https://provider.test/v1", "m"), {})), \
                    patch.object(language, "urlopen", side_effect=lambda *_a, _c=code, _b=err_body, **_kw: (_ for _ in ()).throw(make_http_error(_c, _b))), \
                    patch("sys.stdout", new=io.StringIO()) as stdout, \
                    warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                body = self._preview(topic="hyperloop for freight").json()
                self.assertEqual((body["planned"], body["no_plan_reason"]), (False, expected))
                for text in (json.dumps(body), stdout.getvalue(), " ".join(str(w.message) for w in caught)):
                    self.assertNotIn(secret, text)

        # Control: a 400 naming a refused parameter still adapts and succeeds on the second request.
        fallback.reset()
        self.addCleanup(fallback.reset)
        sent_bodies: list[dict] = []

        @contextmanager
        def adapt_urlopen(req, *, timeout):
            payload = json.loads(req.data)
            sent_bodies.append(payload)
            if "temperature" in payload:
                raise make_http_error(400, '{"error":{"message":"temperature is not supported for this model"}}')
            ok = {"choices": [{"message": {"content": "SEARCH_TOPIC: hyperloop freight transport"}, "finish_reason": "stop"}]}
            yield SimpleNamespace(read=lambda: json.dumps(ok).encode("utf-8"))

        with patch.object(plan_preview, "DAILY_LIMIT", 50), \
                patch.object(plan_preview, "plan_topic_search", language.plan_topic_search), \
                patch("academic_agent.llm_config.resolve_provider_config",
                      return_value=SimpleNamespace(provider="openai", model="o3-test", base_url="https://provider.test/v1", api_key="k")), \
                patch.object(language, "urlopen", adapt_urlopen):
            body = self._preview(topic="hyperloop for freight").json()
        self.assertEqual(len(sent_bodies), 2)
        self.assertIn("temperature", sent_bodies[0])
        self.assertNotIn("temperature", sent_bodies[1])
        self.assertEqual((body["planned"], body["no_plan_reason"]), (True, None))

    def test_preview_page_wording_for_content_blocked_and_balance_empty(self):
        """#1636: site key and own key sentences in English and Chinese, also for Chinese topics, never saying start anyway."""
        import subprocess
        import textwrap

        node = shutil.which("node")
        self.assertIsNotNone(node, "Node is required to test run.js")
        js_dir = Path(__file__).resolve().parents[1] / "web" / "static" / "js"
        run_js = (js_dir / "run.js").read_text(encoding="utf-8")
        with TemporaryDirectory() as raw:
            work = Path(raw)
            (work / "run.mjs").write_text(
                run_js.replace('import * as api from "./api.js";', "const api = {};"),
                encoding="utf-8",
            )
            shutil.copy2(js_dir / "i18n.js", work / "i18n.js")
            (work / "check.mjs").write_text(textwrap.dedent("""
                globalThis.localStorage = { getItem: () => null, setItem: () => {} };
                globalThis.document = { querySelectorAll: () => [], documentElement: {} };
                const run = await import("./run.mjs");
                const i18n = await import("./i18n.js");
                const out = {};
                for (const lang of ["English", "Simplified Chinese"]) {
                  i18n.setLanguage(lang);
                  out[lang] = {};
                  for (const reason of ["content_blocked", "balance_empty"]) {
                    for (const own of [false, true]) {
                      for (const topic of ["solid-state batteries", "固态电池"]) {
                        const key = run.planFailure({ planned: false, no_plan_reason: reason }, topic, own);
                        out[lang][`${reason}:${own}:${topic}`] = { key, text: run.planLabel(key) };
                      }
                    }
                  }
                }
                console.log(JSON.stringify(out));
            """), encoding="utf-8")
            done = subprocess.run([node, "check.mjs"], capture_output=True, text=True, encoding="utf-8", cwd=work, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            data = json.loads(done.stdout)

        expected = {
            "English": {
                ("content_blocked", False): "The model declined this topic, so the search could not be previewed. A run started now would probably stop for the same reason. Reword the topic, then try again.",
                ("content_blocked", True): "Your model declined this topic, so the search could not be previewed. A run started now would probably stop for the same reason. Reword the topic, or name another model under API keys, then try again.",
                ("balance_empty", False): "This site's account with the model provider has no balance left, so the search could not be previewed. A run started now would fail too. Try again later, or use your own keys under API keys.",
                ("balance_empty", True): "Your account with the model provider has no balance left, so the search could not be previewed. A run started now would fail too. Top up the account, then try again.",
            },
            "Simplified Chinese": {
                ("content_blocked", False): "模型拒绝处理这个课题，无法预览检索方向。现在开始的运行很可能因同样的原因停止。请换一种说法描述课题后再试。",
                ("content_blocked", True): "你的模型拒绝处理这个课题，无法预览检索方向。现在开始的运行很可能因同样的原因停止。请换一种说法描述课题，或在 API Key 里换一个模型后再试。",
                ("balance_empty", False): "本站在模型服务商的账户余额不足，无法预览检索方向。现在开始的运行也会失败。请稍后再试，或在 API Key 里使用你自己的 Key。",
                ("balance_empty", True): "你在模型服务商的账户余额不足，无法预览检索方向。现在开始的运行也会失败。请充值后再试。",
            },
        }
        for lang, table in expected.items():
            for (reason, own), sentence in table.items():
                for topic in ("solid-state batteries", "固态电池"):
                    got = data[lang][f"{reason}:{str(own).lower()}:{topic}"]["text"]
                    self.assertEqual(got, sentence, (lang, reason, own, topic))
                    self.assertNotIn("start anyway", got.lower())
                    self.assertNotIn("直接开始", got)

    def test_whoever_sends_a_key_set_previews_on_it_and_nobody_else_does(self):
        used = []

        def planner(topic, n=2, *, credentials=None):
            used.append(credentials)
            return TopicSearchPlan(search_topic="hyperloop transportation system")

        keys = {"llm_provider": "qwen", "llm_api_key": "sk-OWN-SECRET", "llm_model": "qwen3.8-flash",
                "tavily_api_key": "tvly-OWN-SECRET"}
        with patch.object(plan_preview, "plan_topic_search", planner):
            plain = self._preview()
            own = self.client.post("/api/plan", json={"topic": "hyperloop", **keys},
                                   headers={"X-Access-Code": "for-bob"})
        self.assertEqual((plain.status_code, own.status_code), (200, 200))
        self.assertEqual(used, [None, {"provider": "qwen", "api_key": "sk-OWN-SECRET", "model": "qwen3.8-flash"}])
        self.assertNotIn("SECRET", own.text)

    def test_a_partial_key_set_is_refused_without_being_quoted(self):
        with patch.object(plan_preview, "plan_topic_search", side_effect=AssertionError("no call on a refused body")):
            for body in ({"topic": "hyperloop", "llm_provider": "qwen", "llm_api_key": "sk-OWN-SECRET"},
                         {"topic": "hyperloop", "llm_provider": "qwen", "llm_api_key": "sk-OWN-SECRET",
                          "llm_model": "a model with spaces", "tavily_api_key": "tvly-OWN-SECRET"}):
                with self.subTest(fields=sorted(body)):
                    r = self.client.post("/api/plan", json=body, headers={"X-Access-Code": "for-alice"})
                    self.assertEqual(r.status_code, 422, r.text)
                    self.assertNotIn("SECRET", r.text)

    def test_an_unresolved_topic_says_so(self):
        with patch.object(plan_preview, "plan_topic_search",
                          return_value=TopicSearchPlan(search_topic="", resolved=False)):
            self.assertEqual(self._preview().json()["resolved"], False)

    def test_previews_need_an_access_code(self):
        self.assertEqual(self._preview(code=None).status_code, 401)

    def test_each_code_has_its_own_daily_cap(self):
        self.assertEqual([self._preview().status_code for _ in range(2)], [200, 200])
        limited = self._preview()
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers["X-Error-Code"], "plan_preview_limit")
        self.assertEqual(self._preview(code="for-bob").status_code, 200)

    def test_previews_do_not_take_a_daily_run(self):
        with patch.object(runs, "DAILY_CAP", 1):
            self.assertEqual(self._preview().status_code, 200)
            self.assertEqual(runs._daily_counts.get(access.owner_id("for-alice"), 0), 0)

    def test_a_zero_limit_turns_previews_off(self):
        with patch.object(plan_preview, "DAILY_LIMIT", 0):
            self.assertEqual(self._preview().status_code, 404)
            r = self.client.get("/api/access/check", headers={"X-Access-Code": "for-alice"})
            self.assertEqual(r.json()["plan_preview"], False)

    @patch("api.runs.subprocess.Popen")
    def test_a_confirmed_plan_is_frozen_into_the_run_spec(self, mock_popen):
        proc = MagicMock()
        proc.poll.return_value = None
        mock_popen.return_value = proc
        r = self.client.post("/api/runs", headers={"X-Access-Code": "for-alice"},
                             json={"topic": "帮我评估 hyperloop 的商业潜力", "search_plan": _PLAN})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual(RunSpec.load(self.tmp / r.json()["run_id"]).search_plan, SearchPlan(**_PLAN))

    @patch("api.runs.subprocess.Popen")
    def test_a_malformed_plan_is_rejected_before_a_run_starts(self, mock_popen):
        r = self.client.post("/api/runs", headers={"X-Access-Code": "for-alice"},
                             json={"topic": "hyperloop", "search_plan": {"search_topic": "x"}})
        self.assertEqual(r.status_code, 422)
        mock_popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class SearchPlanBoundaryTests(unittest.TestCase):
    """Phrases exactly at the planner's bounds, and duplicates in another case."""

    def test_phrases_exactly_at_the_planner_bounds_are_accepted(self):
        self.assertEqual(SearchPlan(search_topic="abc").search_topic, "abc")
        self.assertEqual(len(SearchPlan(search_topic="x" * 200).search_topic), 200)
        self.assertEqual(len(SearchPlan(search_topic=" ".join(["w"] * 24)).search_topic.split()), 24)
        self.assertEqual(SearchPlan(search_topic="  abc   def  ").search_topic, "abc def")

    def test_duplicates_are_caught_without_regard_to_case(self):
        with self.assertRaises(ValidationError):
            SearchPlan(search_topic="abc", aliases=("ABC",))
        with self.assertRaises(ValidationError):
            SearchPlan(search_topic="abc", aliases=("same", "SAME"))

    def test_a_two_character_topic_is_too_short_in_any_script(self):
        with self.assertRaises(ValidationError):
            SearchPlan(search_topic="中文")
        self.assertEqual(SearchPlan(search_topic="中文话题").search_topic, "中文话题")
