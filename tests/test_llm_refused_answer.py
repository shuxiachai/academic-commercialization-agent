"""An answer Claude refused (stop_reason == "refusal") is a failure of its own, not finished text.

Anthropic returns HTTP 200 when Claude declines a request, with stop_reason
"refusal" and either partial text or no content blocks at all. Partial output
must be discarded, the request must not be retried, and no provider text may
be stored or shown (#1574).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from crewai import Agent, Crew, Task

from academic_agent import auxiliary_usage as aux
from academic_agent import language, llm_config, pipeline_worker
from academic_agent.llm_config import (
    AnswerCutError,
    AnswerRefusedError,
    _wrap_with_retry,
    create_llm,
    set_attempt_observer,
)
from academic_agent.pdf_extractor import PDFInputCoverage, extract_paper_contribution_from_text
from api import models, runs

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "web" / "static" / "js"
MESSAGES = [{"role": "user", "content": "Assess this biomedical topic."}]
PARTIAL_REFUSAL = "I cannot help with that request because of safety policy."
VALID_PAPER_JSON = json.dumps({
    "title": "Refused Partial Paper Title",
    "core_contribution": "Should never be used.",
    "application_domain": "life sciences",
    "key_metrics": [],
    "delta_from_prior": "none",
    "commercialization_topic": "Refused Partial Topic",
    "search_keywords": ["refused", "partial"],
})


def _sse(events) -> bytes:
    lines = []
    for name, data in events:
        if name:
            lines.append(f"event: {name}")
        lines.append("data: " + (data if isinstance(data, str) else json.dumps(data)))
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


def _anthropic_response(
    body: dict,
    *,
    stop_reason: str,
    text: str,
    request: httpx.Request,
) -> httpx.Response:
    content_blocks = [{"type": "text", "text": text}] if text else []
    if not body.get("stream"):
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "msg_refusal_1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content_blocks,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 100, "output_tokens": 25 if text else 0},
            },
        )

    events: list[tuple[str | None, dict]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_refusal_1",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 100, "output_tokens": 1},
                },
            },
        )
    ]
    if text:
        events.extend([
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ])
    events.extend([
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": 25 if text else 0},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ])
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=_sse(events),
        request=request,
    )


@pytest.fixture
def anthropic_server(monkeypatch):
    """Canned Anthropic HTTP 200 server (no network calls)."""

    class Server:
        stop_reason = "refusal"
        text = PARTIAL_REFUSAL
        requests = 0

    def send(client, request, **_):
        Server.requests += 1
        body = json.loads(request.content)
        return _anthropic_response(
            body,
            stop_reason=Server.stop_reason,
            text=Server.text,
            request=request,
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    for name, value in (
        ("CREWAI_DISABLE_TELEMETRY", "true"),
        ("OTEL_SDK_DISABLED", "true"),
        ("CREWAI_TRACING_ENABLED", "false"),
    ):
        monkeypatch.setenv(name, value)
    return Server


@pytest.fixture
def attempts():
    records: list[dict] = []
    previous = set_attempt_observer(records.append)
    yield records
    set_attempt_observer(previous)


def _built(stream: bool):
    return create_llm(
        provider="anthropic",
        api_key="made-up-key-never-sent",
        model="claude-sonnet-5-5",
        stream=stream,
    )


# ── All four rows of the refusal table ────────────────────────────────────


class TestFourRefusalRows:
    @pytest.mark.parametrize(
        "partial_text",
        [PARTIAL_REFUSAL, ""],
        ids=["run_step_with_text", "run_step_no_text"],
    )
    def test_run_step_refusal_fails_after_one_request_and_discards_text(
        self, anthropic_server, attempts, partial_text
    ):
        anthropic_server.stop_reason = "refusal"
        anthropic_server.text = partial_text
        llm = _built(stream=True)
        llm_config.set_llm_stage(llm, "Technology Commercialization\n  Report Writer\n")
        agent = Agent(
            role="Report writer",
            goal="Write the report.",
            backstory="Writes reports.",
            llm=llm,
            verbose=False,
        )
        task = Task(
            description="Write the report.",
            expected_output="A report.",
            agent=agent,
        )

        with pytest.raises(AnswerRefusedError) as raised:
            Crew(agents=[agent], tasks=[task], verbose=False).kickoff()

        msg = str(raised.value)
        assert msg == (
            "Technology Commercialization Report Writer: the model declined to answer; "
            "nothing it sent was used."
        )
        assert PARTIAL_REFUSAL not in msg
        assert anthropic_server.requests == 1
        assert [(row["outcome"], row["retry"], row["error_type"]) for row in attempts] == [
            ("refused", False, None)
        ]

        # Calling the node again does not send another request.
        with pytest.raises(AnswerRefusedError) as again:
            llm.call(MESSAGES)
        assert again.value is raised.value
        assert anthropic_server.requests == 1

    @pytest.mark.parametrize(
        "partial_text",
        [VALID_PAPER_JSON, ""],
        ids=["uploaded_paper_with_text", "uploaded_paper_no_text"],
    )
    def test_uploaded_paper_extraction_refusal_fails_after_one_request(
        self, anthropic_server, attempts, partial_text
    ):
        anthropic_server.stop_reason = "refusal"
        anthropic_server.text = partial_text
        coverage = PDFInputCoverage(
            total_pages=2,
            pages_read=2,
            extracted_chars=500,
            chars_sent=500,
            truncated=False,
        )

        with pytest.raises(AnswerRefusedError) as raised:
            extract_paper_contribution_from_text(
                "Sample paper abstract and methods text.",
                coverage,
                llm_provider="anthropic",
                llm_api_key="made-up-key-never-sent",
                llm_model="claude-sonnet-5-5",
            )

        msg = str(raised.value)
        assert "declined to answer" in msg
        assert "nothing it sent was used" in msg
        assert "Refused Partial" not in msg
        assert anthropic_server.requests == 1
        assert [(row["outcome"], row["retry"], row["error_type"]) for row in attempts] == [
            ("refused", False, None)
        ]


class _StandIn:
    def __init__(self, steps, *, stream=True, max_tokens=64_000):
        self.base_url, self.model = "https://provider.example/v1", "some-model"
        self.stream, self.timeout, self.temperature, self.max_tokens = stream, 60.0, None, max_tokens
        self._steps = list(steps)
        self.asked = 0

    def _emit_call_completed_event(self, response=None, call_type=None, **fields):
        self.emitted = fields.get("finish_reason")

    def call(self, messages):
        self.asked += 1
        reason, result, *usage = self._steps.pop(0)
        self._emit_call_completed_event(
            response=result,
            call_type="llm_call",
            finish_reason=reason,
            usage=usage[0] if usage else None,
        )
        return result


class TestWrapperPrecedenceAndExistingStopReasons:
    def test_refusal_checked_before_cut_and_empty(self, attempts):
        # Even if usage hit max_tokens and text is empty, stop_reason == "refusal" wins.
        usage = {"prompt_tokens": 100, "completion_tokens": 64_000, "total_tokens": 64_100}
        provider = _StandIn([("refusal", "", usage), ("stop", "never asked")], max_tokens=64_000)
        llm = _wrap_with_retry(provider)

        with pytest.raises(AnswerRefusedError):
            llm.call(MESSAGES)

        assert provider.asked == 1
        assert [row["outcome"] for row in attempts] == ["refused"]

    @pytest.mark.parametrize("reason", ["end_turn", "stop", "content_filter"])
    def test_existing_accepted_stop_reasons_behave_as_today(self, attempts, reason):
        llm = _wrap_with_retry(_StandIn([(reason, "normal answer")]))

        assert llm.call(MESSAGES) == "normal answer"
        assert [row["outcome"] for row in attempts] == ["returned"]

    @pytest.mark.parametrize("reason", ["max_tokens", "length"])
    def test_existing_cut_stop_reasons_behave_as_today(self, attempts, reason):
        llm = _wrap_with_retry(_StandIn([(reason, "half answer")]))

        with pytest.raises(AnswerCutError):
            llm.call(MESSAGES)
        assert [row["outcome"] for row in attempts] == ["cut"]


# ── Run failure classification, API contract, and page wording ────────────


class TestRunFailureCodeAndWording:
    def _raw(self, stage="Technology Commercialization Report Writer") -> str:
        return pipeline_worker._error_text(AnswerRefusedError(stage))

    def test_public_failure_maps_refusal_to_provider_content_blocked(self):
        expected_site = (
            "The model provider's content check blocked this request. "
            "Reword the topic, then start again."
        )
        expected_own = (
            "Your model provider's content check blocked this request. "
            "Reword the topic, or name another model under API keys, then start again."
        )
        for funded_by, expected in (
            (None, expected_site),
            ("deployment", expected_site),
            ("own_keys", expected_own),
        ):
            code, sentence = runs._public_failure(self._raw(), funded_by=funded_by)
            assert code == "provider_content_blocked", funded_by
            assert sentence == expected, funded_by

    def test_no_other_category_claims_refusal_first(self):
        for raw in (
            self._raw(stage="Guardrail timeout checker"),
            self._raw(stage="invalid json rate limit validated sources"),
            "Task failed guardrail validation: " + self._raw(),
            self._raw() + " (caused by AnswerCutError: answer was cut at the model's output limit)",
        ):
            assert runs._public_failure(raw)[0] == "provider_content_blocked", raw

    def test_provider_content_blocked_is_not_an_operator_alert_code(self):
        assert "provider_content_blocked" not in runs.OPERATOR_FAILURE_CODES

    def test_api_models_and_operating_guide_document_refused_and_code(self):
        assert "refused" in models.StepEvent.model_fields["outcome"].description
        assert "provider_content_blocked" in models.RunProgress.model_fields["error_code"].description
        assert "provider_content_blocked" in models.RunStatus.model_fields["error_code"].description
        guide = (ROOT / "docs" / "operating-guide.md").read_text(encoding="utf-8")
        assert "`refused`" in guide and "`provider_content_blocked`" in guide

    def test_page_sentences_and_buttons_for_provider_content_blocked(self, tmp_path):
        node = shutil.which("node")
        assert node, "Node must execute run.js"
        run_js = (JS / "run.js").read_text(encoding="utf-8")
        (tmp_path / "run.mjs").write_text(
            run_js.replace('import * as api from "./api.js";', "const api = {};"),
            encoding="utf-8",
        )
        shutil.copy2(JS / "i18n.js", tmp_path / "i18n.js")
        script = textwrap.dedent("""
            globalThis.localStorage = { getItem: () => null, setItem: () => {} };
            globalThis.document = { querySelectorAll: () => [], documentElement: {} };
            const run = await import("./run.mjs");
            const i18n = await import("./i18n.js");
            const out = {};
            for (const lang of ["English", "Simplified Chinese"]) {
              i18n.setLanguage(lang);
              out[lang] = {
                ownGuide: run.failureGuide({ state: "failed", error_code: "provider_content_blocked", funded_by: "own_keys", resumable: true, canModify: true }),
                siteGuide: run.failureGuide({ state: "failed", error_code: "provider_content_blocked", funded_by: "deployment", resumable: true, canModify: true }),
                ownText: run.failureText({ state: "failed", error_code: "provider_content_blocked", funded_by: "own_keys", error: "Your model provider's content check blocked this request. Reword the topic, or name another model under API keys, then start again." }),
                siteText: run.failureText({ state: "failed", error_code: "provider_content_blocked", funded_by: "deployment", error: "The model provider's content check blocked this request. Reword the topic, then start again." }),
              };
            }
            console.log(JSON.stringify(out));
        """)
        (tmp_path / "check.mjs").write_text(script, encoding="utf-8")
        done = subprocess.run(
            [node, "check.mjs"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        data = json.loads(done.stdout)
        assert data["English"]["ownGuide"]["primary"] == "keys"
        assert data["English"]["siteGuide"]["primary"] == "again"
        assert data["Simplified Chinese"]["siteText"] == (
            "模型服务商的内容检查拦下了这次请求。请换一种说法描述课题，再重新开始。"
        )
        assert data["Simplified Chinese"]["ownText"] == (
            "你的模型服务商的内容检查拦下了这次请求。请换一种说法描述课题，或在 API Key 里换一个模型，再重新开始。"
        )


# ── Reviewer fallback keeps the writer's validated draft ──────────────────


class TestRefusedReviewerFallback:
    def test_refused_reviewer_delivers_validated_draft_unreviewed(self, anthropic_server, attempts):
        draft = "# Commercialization Assessment Report\n\nValidated Task 4 draft."
        scorecard = '{"weighted_score": 7.5}'
        anthropic_server.stop_reason = "refusal"
        anthropic_server.text = "Partial refused review text that must never appear."

        reviewer_llm = _built(stream=True)
        llm_config.set_llm_stage(reviewer_llm, "Scientific Report Quality Reviewer")

        with pytest.raises(AnswerRefusedError) as raised:
            reviewer_llm.call(MESSAGES)

        assert anthropic_server.requests == 1
        assert [row["outcome"] for row in attempts] == ["refused"]

        class _TaskStub:
            def __init__(self, output=None, *, execute_result=None):
                self.output = output
                self.context = []
                self.callback = None
                self._execute_result = execute_result

            def execute_sync(self, context=None):
                self.output = self._execute_result
                return self.output

        writer_out = SimpleNamespace(raw=draft)
        scorer_out = SimpleNamespace(raw=scorecard)
        tasks = [
            _TaskStub(SimpleNamespace(raw="academic")),
            _TaskStub(SimpleNamespace(raw="patent")),
            _TaskStub(SimpleNamespace(raw="market")),
            _TaskStub(writer_out),
            _TaskStub(None),  # reviewer failed with AnswerRefusedError
            _TaskStub(None, execute_result=scorer_out),
        ]
        crew = SimpleNamespace(tasks=tasks, task_callback=None)

        recovered = pipeline_worker._recover_from_reviewer_failure(crew, raised.value)
        assert recovered is not None
        outputs, quality = recovered
        assert quality["status"] == "fallback"
        assert quality["failure_type"] == "AnswerRefusedError"
        assert outputs[4].raw == draft
        assert "Partial refused review text" not in outputs[4].raw
        assert outputs[5].raw == scorecard


# ── Helper calls (search planning & translation) + admin console ──────────


class TestRefusedHelperCalls:
    @pytest.fixture(autouse=True)
    def reset_watch(self, monkeypatch):
        aux.reset_helper_calls()
        monkeypatch.setattr(
            llm_config,
            "resolve_provider_config",
            lambda **_: llm_config.ProviderConfig(
                "anthropic", "claude-sonnet-5", "https://provider.invalid", "offline-key"
            ),
        )
        yield
        aux.reset_helper_calls()

    def _serve_anthropic_helper(self, monkeypatch, content, stop_reason):
        calls = 0

        @contextmanager
        def urlopen(request, *, timeout):
            nonlocal calls
            calls += 1
            reply = {
                "content": content,
                "stop_reason": stop_reason,
                "usage": {"input_tokens": 12, "output_tokens": 15 if content else 0},
            }
            yield SimpleNamespace(read=lambda: json.dumps(reply).encode())

        monkeypatch.setattr(language, "urlopen", urlopen)
        return lambda: calls

    @pytest.mark.allow_llm
    @pytest.mark.parametrize(
        "content",
        [
            [{"type": "text", "text": "SEARCH_TOPIC: leaked refused topic\nALIAS: leaked alias"}],
            [],
        ],
        ids=["with_partial_text", "empty"],
    )
    def test_refused_search_plan_gives_answer_refused_and_discards_text(
        self, monkeypatch, tmp_path, capsys, content
    ):
        count = self._serve_anthropic_helper(monkeypatch, content, "refusal")
        collector = aux.Collector(tmp_path / aux.FILE_NAME)
        with aux.bind(collector):
            plan = language.plan_topic_search("bioengineered enzyme stabilization")
        collector.finish()

        assert count() == 1
        assert plan.planned is False
        assert plan.search_topic == "bioengineered enzyme stabilization"
        assert plan.aliases == ()
        assert "leaked" not in plan.search_topic
        assert [call["outcome"] for call in collector.summary()["calls"]] == ["answer_refused"]
        watch = aux.helper_call_status()
        assert (watch["failed_calls"], watch["last_failure_outcome"]) == (1, "answer_refused")
        assert models.HelperCallStatus(**watch).last_failure_outcome == "answer_refused"
        logged = capsys.readouterr().out
        assert "[llm] search_planning: answer_refused " in logged
        assert "leaked" not in logged
        assert "leaked" not in collector.path.read_text(encoding="utf-8")

    @pytest.mark.allow_llm
    def test_refused_translation_gives_answer_refused_and_discards_partial_text(
        self, monkeypatch, tmp_path
    ):
        self._serve_anthropic_helper(
            monkeypatch,
            [{"type": "text", "text": "I cannot translate this biology topic."}],
            "refusal",
        )
        collector = aux.Collector(tmp_path / aux.FILE_NAME)
        original = "用于生物传感器的酶稳定化方法"
        with aux.bind(collector):
            translated = language.translate_to_english(original)
        collector.finish()

        assert translated == original
        assert [call["outcome"] for call in collector.summary()["calls"]] == ["answer_refused"]
        assert aux.helper_call_status()["last_failure_outcome"] == "answer_refused"

    @pytest.mark.allow_llm
    @pytest.mark.parametrize(
        "provider,content,reason,expected_text,expected_outcome",
        [
            ("anthropic", [{"type": "text", "text": "ok"}], "end_turn", "ok", "returned"),
            ("anthropic", [{"type": "text", "text": "cut"}], "max_tokens", "cut", "answer_cut"),
            ("qwen", "ok", "stop", "ok", "returned"),
            ("qwen", "ok", "content_filter", "ok", "returned"),
            ("qwen", "", "content_filter", "", "answer_empty"),
            ("qwen", "cut", "length", "cut", "answer_cut"),
        ],
    )
    def test_existing_helper_stop_reasons_behave_as_today(
        self, monkeypatch, provider, content, reason, expected_text, expected_outcome
    ):
        if provider == "anthropic":
            reply = {"content": content, "stop_reason": reason}
        else:
            monkeypatch.setattr(
                llm_config,
                "resolve_provider_config",
                lambda **_: llm_config.ProviderConfig(
                    "qwen", "qwen3.8-max", "https://provider.invalid/v1", "offline-key"
                ),
            )
            reply = {"choices": [{"message": {"content": content}, "finish_reason": reason}]}

        @contextmanager
        def urlopen(request, *, timeout):
            yield SimpleNamespace(read=lambda: json.dumps(reply).encode())

        monkeypatch.setattr(language, "urlopen", urlopen)
        assert language._llm_call("prompt", system="s") == expected_text
        watch = aux.helper_call_status()
        expected_watch = None if expected_outcome == "returned" else expected_outcome
        assert watch["last_failure_outcome"] == expected_watch

    def test_admin_console_words_answer_refused_in_both_languages(self):
        assert "answer_refused" in models.HelperCallStatus.model_fields["last_failure_outcome"].description
        admin_js = (JS / "admin.js").read_text(encoding="utf-8")
        assert '"answer_refused"' in admin_js
        assert "last failure was a request the model declined at ${when}" in admin_js
        assert "最近一次失败：模型拒绝回答，${when}" in admin_js
