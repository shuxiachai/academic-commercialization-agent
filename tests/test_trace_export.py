"""What tracing sends out, read back from a local collector.

The crew tests below run the whole path: the real framework and provider
plugins, the real six-agent crew, a model server and an OTLP collector on
loopback. Every text a run handles carries its own marker, and the bytes the
collector received are searched for all of them. Checking the spans we know
about would miss the case that matters, a field nobody thought of.
"""

from __future__ import annotations

import ast
import gzip
import json
import logging
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import get_args

import pytest
import yaml
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import (
    Link,
    SpanContext,
    Status,
    StatusCode,
    TraceFlags,
    TraceState,
)

from academic_agent.evidence_gap import EvidenceGapShadowAudit
from academic_agent.observability import export_filter, start_run_telemetry
from academic_agent.observability.export_filter import ExportFilter, safe_span

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "academic_agent"

RUN_ID = "marker-run-id-3f1c"
TOPIC = "markertopic7a21"
DECISION = "markerdecision5e90"
PAPER = "markerpaper88b4"
PROMPT = "markerprompt1d6f"
ANSWER = "markeranswer4c03"
UPSTREAM = "markerupstream9e57"
KEY = "markerkey62da"
MARKERS = (RUN_ID, TOPIC, DECISION, PAPER, PROMPT, ANSWER, UPSTREAM, KEY)

MODELS = {"anthropic": "claude-test-model", "openai": "gpt-test-model"}


class _Loopback(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers["content-length"]))

    def reply(self, status: int, content_type: str, payload: bytes) -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextmanager
def _serving(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _anthropic_stream(text: str) -> bytes:
    events = [
        ("message_start", {"message": {
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": MODELS["anthropic"], "content": [], "stop_reason": None,
            "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 1},
        }}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 40},
        }),
        ("message_stop", {}),
    ]
    return "".join(
        f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"
        for name, data in events
    ).encode()


def _openai_stream(text: str) -> bytes:
    base = {
        "id": "c", "object": "chat.completion.chunk", "created": 1,
        "model": MODELS["openai"],
    }
    chunks = [
        {**base, "choices": [{
            "index": 0, "delta": {"role": "assistant", "content": text},
            "finish_reason": None,
        }]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {**base, "choices": [], "usage": {
            "prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140,
        }},
    ]
    return b"".join(
        b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks
    ) + b"data: [DONE]\n\n"


def _model_server(requests: list[str], answers: int | None):
    """Answer ``answers`` calls (all, if None), then refuse the way a gateway
    does that quotes the request and the account back in its error."""
    lock = threading.Lock()

    class Handler(_Loopback):
        def do_POST(self) -> None:
            body = self.body().decode()
            with lock:
                requests.append(body)
                refuse = answers is not None and len(requests) > answers
            if refuse:
                self.reply(400, "application/json", json.dumps({"error": {
                    "type": "invalid_request_error",
                    "message": f"{UPSTREAM} {TOPIC} {PAPER} for key {KEY}",
                }}).encode())
                return
            text = json.dumps({"answer": ANSWER})
            stream = (
                _openai_stream(text) if self.path.endswith("/chat/completions")
                else _anthropic_stream(text)
            )
            self.reply(200, "text/event-stream", stream)

    return Handler


class _Collector:
    def __init__(self) -> None:
        self.payloads: list[bytes] = []
        payloads = self.payloads

        class Handler(_Loopback):
            def do_POST(self) -> None:
                body = self.body()
                if self.headers.get("content-encoding") == "gzip":
                    body = gzip.decompress(body)
                payloads.append(body)
                self.reply(200, "application/x-protobuf", b"")

        self.handler = Handler

    def spans(self) -> list:
        found = []
        for payload in self.payloads:
            for resource in ExportTraceServiceRequest.FromString(payload).resource_spans:
                for scope in resource.scope_spans:
                    found.extend(scope.spans)
        return found


def _attributes(record) -> dict:
    return {
        item.key: getattr(item.value, item.value.WhichOneof("value"))
        for item in record.attributes
    }


def _assert_no_marker(payloads: list[bytes]) -> None:
    assert payloads
    for payload in payloads:
        readable = str(ExportTraceServiceRequest.FromString(payload))
        for marker in MARKERS:
            assert marker.encode() not in payload, f"{marker} was exported"
            assert marker not in readable, f"{marker} was exported"


@pytest.fixture
def restored_plugins(monkeypatch):
    """Undo every patch the plugins make, so later tests get plain SDKs."""
    from anthropic.resources.messages import AsyncMessages, Messages

    # The Anthropic plugin does not put these back itself. It is not active
    # any more, but a test must not depend on that to clean up.
    monkeypatch.setattr(Messages, "stream", Messages.stream)
    monkeypatch.setattr(AsyncMessages, "stream", AsyncMessages.stream)
    yield
    from openinference.instrumentation.anthropic import AnthropicInstrumentor
    from openinference.instrumentation.crewai import CrewAIInstrumentor
    from openinference.instrumentation.openai import OpenAIInstrumentor

    for plugin in (AnthropicInstrumentor(), CrewAIInstrumentor(), OpenAIInstrumentor()):
        if plugin.is_instrumented_by_opentelemetry:
            plugin.uninstrument()


@pytest.fixture
def traced(monkeypatch, restored_plugins):
    """The production provider, with a loopback collector as its endpoint."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "OTEL_SDK_DISABLED"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    collector = _Collector()
    with _serving(collector.handler) as url:
        monkeypatch.setenv("AGENT_OBSERVABILITY_ENABLED", "true")
        monkeypatch.setenv("AGENT_OBSERVABILITY_FLUSH_TIMEOUT_MS", "10000")
        monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", f"{url}/v1/traces")
        # Phoenix swaps the port of a self-hosted endpoint for this one.
        monkeypatch.setenv("PHOENIX_GRPC_PORT", url.rpartition(":")[2])
        monkeypatch.setenv("PHOENIX_PROJECT_NAME", "test-project")
        telemetry = start_run_telemetry(RUN_ID, topic_length=len(TOPIC))
        assert telemetry.snapshot()["state"] == "active", telemetry.snapshot()
        try:
            yield telemetry, collector
        finally:
            telemetry.finish()
            telemetry._provider.shutdown()


def _use_model(monkeypatch, provider: str, url: str) -> None:
    from academic_agent import llm_config

    monkeypatch.setattr(
        llm_config, "resolve_provider_config",
        lambda **_: llm_config.ProviderConfig(provider, MODELS[provider], url, KEY),
    )


def _run_crew(monkeypatch, telemetry):
    """The six agents, with every kind of private text in their input."""
    from academic_agent.crew import AcademicAgent
    from tests.test_crew_wiring import _make_collection

    monkeypatch.setenv("MAX_RPM", "600")
    collection = _make_collection()
    collection.topic = TOPIC
    collection.academic_sources[0].evidence_summary = (
        f"{PAPER} is a sentence taken from the paper that was uploaded for this run."
    )
    crew = AcademicAgent(collection).crew()
    for task in crew.tasks:
        # The canned answer is not a report; the guardrails are not under test.
        task.guardrail = None
        task._guardrail = None
        task.description += f"\n{PROMPT}"
    inputs = collection.crew_inputs()
    inputs["decision_context_json"] = json.dumps({"scenario": DECISION})
    wanted = " ".join(f"{task.description} {task.expected_output}" for task in crew.tasks)
    for name in re.findall(r"\{([a-z_]+)\}", wanted):
        inputs.setdefault(name, "n/a")
    with telemetry.span("crew_execution", "CHAIN", {"academic_agent.pipeline.agents": 6}):
        return crew.kickoff(inputs=inputs)


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_a_finished_crew_exports_steps_and_none_of_its_text(
    provider, traced, monkeypatch
) -> None:
    telemetry, collector = traced
    requests: list[str] = []
    with _serving(_model_server(requests, answers=None)) as url:
        _use_model(monkeypatch, provider, url)
        result = _run_crew(monkeypatch, telemetry)
    telemetry.finish()

    # The markers really went through the run, or finding none proves nothing.
    assert len(result.tasks_output) == 6
    assert ANSWER in result.raw
    sent = "".join(requests)
    assert all(marker in sent for marker in (TOPIC, DECISION, PAPER, PROMPT))

    _assert_no_marker(collector.payloads)
    spans = collector.spans()
    names = {span.name for span in spans}
    assert names >= {
        "commercialization_assessment", "crew_execution", "crew_kickoff",
        *export_filter.AGENT_STEPS.values(),
    }
    assert "other_step" not in names
    assert all(span.end_time_unix_nano >= span.start_time_unix_nano > 0 for span in spans)
    root = next(span for span in spans if span.name == "commercialization_assessment")
    assert root.status.code == StatusCode.OK.value
    if provider == "openai":
        calls = [_attributes(span) for span in spans if span.name == "ChatCompletion"]
        assert len(calls) == len(requests)
        for call in calls:
            assert call["llm.model_name"] == MODELS["openai"]
            assert call["llm.token_count.prompt"] == 100
            assert call["llm.token_count.completion"] == 40


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_a_failed_crew_exports_the_error_class_and_not_its_message(
    provider, traced, monkeypatch
) -> None:
    telemetry, collector = traced
    requests: list[str] = []
    # Three evidence agents answer, then the provider refuses the writer.
    with _serving(_model_server(requests, answers=3)) as url:
        _use_model(monkeypatch, provider, url)
        with pytest.raises(Exception) as caught:
            _run_crew(monkeypatch, telemetry)
    telemetry.finish(caught.value)

    assert UPSTREAM in str(caught.value) and KEY in str(caught.value)

    _assert_no_marker(collector.payloads)
    spans = {span.name: span for span in collector.spans()}
    root = spans["commercialization_assessment"]
    assert root.status.code == StatusCode.ERROR.value
    assert _attributes(root)["academic_agent.error.type"] == type(caught.value).__name__
    failed = spans["Technology Commercialization Report Writer"]
    assert failed.status.code == StatusCode.ERROR.value
    assert spans["Patent Landscape Analyst"].status.code == StatusCode.OK.value
    events = [event for event in failed.events if event.name == "exception"]
    assert [_attributes(event) for event in events] == [
        {"exception.type": type(caught.value).__name__}
    ]


def test_a_streamed_anthropic_answer_survives_tracing(traced, monkeypatch) -> None:
    """The plugin's stream had no get_final_message(), so the answer was lost
    after it had arrived, and its tokens were never counted."""
    from academic_agent.llm_config import create_llm

    requests: list[str] = []
    with _serving(_model_server(requests, answers=None)) as url:
        _use_model(monkeypatch, "anthropic", url)
        llm = create_llm(stream=True)
        answer = llm.call([{"role": "user", "content": PROMPT}])
    assert json.loads(requests[0])["stream"] is True
    assert ANSWER in answer
    usage = llm.get_token_usage_summary()
    assert (usage.prompt_tokens, usage.completion_tokens) == (100, 40)


class _Sink(SpanProcessor):
    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []

    def on_end(self, span: ReadableSpan) -> None:
        self.spans.append(span)


def _hostile_span(**overrides) -> ReadableSpan:
    """A span with private text in every place a plugin could put it."""
    context = SpanContext(
        7, 8, False, TraceFlags(1), TraceState([("vendor", TOPIC)])
    )
    fields = dict(
        name=f"Analyst for {TOPIC}.unknown._execute_core",
        context=context,
        parent=SpanContext(7, 9, False, TraceFlags(1), TraceState([("vendor", TOPIC)])),
        resource=Resource(
            {"openinference.project.name": "p", "process.command_args": TOPIC}, TOPIC
        ),
        attributes={
            **{key: f"{TOPIC} {PAPER}" for key in export_filter.ATTRIBUTES},
            "graph.node.id": TOPIC,
            TOPIC: 1,
        },
        events=[
            Event(TOPIC, {"note": TOPIC}),
            Event("exception", {
                "exception.type": f"app.{TOPIC} error",
                "exception.message": UPSTREAM,
                "exception.stacktrace": UPSTREAM,
                "exception.escaped": TOPIC,
            }),
        ],
        links=[Link(context, {"note": TOPIC})],
        status=Status(StatusCode.ERROR, UPSTREAM),
        start_time=10,
        end_time=20,
        instrumentation_scope=InstrumentationScope(TOPIC, TOPIC, TOPIC, {"note": TOPIC}),
    )
    return ReadableSpan(**{**fields, **overrides})


@pytest.mark.parametrize("scope", [
    TOPIC,
    "academic_agent.pipeline",
    "openinference.instrumentation.crewai",
    "openinference.instrumentation.openai",
])
def test_no_field_of_a_span_carries_text_out(scope) -> None:
    from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans

    span = _hostile_span(instrumentation_scope=InstrumentationScope(
        scope, TOPIC, TOPIC, {"note": TOPIC}
    ))
    safe = safe_span(span)
    _assert_no_marker([encode_spans([safe]).SerializeToString()])
    assert dict(safe.attributes) == {}
    # What makes it a trace is still there.
    assert (safe.context.trace_id, safe.context.span_id) == (7, 8)
    assert safe.parent.span_id == 9
    assert (safe.start_time, safe.end_time) == (10, 20)
    assert safe.status.status_code is StatusCode.ERROR


def test_a_token_count_or_flag_of_another_type_is_left_out() -> None:
    attributes = {
        "llm.token_count.prompt": True,
        "llm.token_count.total": -1,
        "academic_agent.source.paper_seeded": 1,
        "llm.model_name": "模型",
        "academic_agent.usage.total_tokens": 12,
    }
    assert dict(safe_span(_hostile_span(attributes=attributes)).attributes) == {
        "academic_agent.usage.total_tokens": 12,
    }


def test_a_span_that_cannot_be_rebuilt_is_dropped_quietly(caplog) -> None:
    class Broken(ReadableSpan):
        @property
        def attributes(self):
            raise RuntimeError(TOPIC)

    sink = _Sink()
    with caplog.at_level(logging.DEBUG):
        ExportFilter(sink).on_end(Broken(TOPIC))
    assert sink.spans == []
    assert "RuntimeError" in caplog.text
    assert TOPIC not in caplog.text


def test_a_failing_processor_does_not_reach_the_run(caplog) -> None:
    class Failing(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            raise RuntimeError(TOPIC)

    ExportFilter(Failing()).on_end(_hostile_span())
    assert "RuntimeError" in caplog.text
    assert TOPIC not in caplog.text


def test_every_attribute_and_span_of_the_pipeline_is_listed() -> None:
    """An unlisted one would vanish from the trace without any error."""
    worker, tracing = (
        (PACKAGE / name).read_text(encoding="utf-8")
        for name in ("pipeline_worker.py", "observability/tracing.py")
    )
    written = {
        node.value
        for source in (worker, tracing)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and re.fullmatch(r"academic_agent(\.[a-z_]+)+", node.value)
    } - {"academic_agent.pipeline"}  # the tracer's own name
    assert written == {
        key for key in export_filter.ATTRIBUTES if key.startswith("academic_agent.")
    }
    opened = set(re.findall(r'telemetry\.span\(\s*"([a-z_]+)"', worker))
    assert opened | {"commercialization_assessment"} == export_filter.PIPELINE_SPANS


def test_step_names_are_the_agent_roles_without_the_topic() -> None:
    config = PACKAGE / "config"
    agents = yaml.safe_load((config / "agents.yaml").read_text(encoding="utf-8"))
    tasks = yaml.safe_load((config / "tasks.yaml").read_text(encoding="utf-8"))
    assert dict(export_filter.AGENT_STEPS) == {
        name: agents[task["agent"]]["role"].strip().removesuffix(" for {research_topic}")
        for name, task in tasks.items()
    }


def test_the_listed_gap_states_are_the_ones_the_audit_can_have() -> None:
    fields = EvidenceGapShadowAudit.model_fields
    for name in ("gate_state", "planner_state"):
        valid = export_filter.ATTRIBUTES[f"academic_agent.evidence_gap.{name}"]
        assert all(valid(state) for state in get_args(fields[name].annotation))
