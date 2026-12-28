"""What a trace may contain when it leaves the process.

The framework and provider plugins decide for themselves what goes into a span.
Their redaction settings cover the values they call inputs and outputs, but not
everything derived from them: CrewAI's plugin names a span after the agent's
role, and four roles in ``config/agents.yaml`` contain the topic; the same role
is a graph node id; the crew's goals, backstories and task descriptions are
attributes; and OpenTelemetry records an exception with its message and stack
trace. Which fields these are changes with every plugin version.

So nothing a plugin wrote is passed on. Every finished span is rebuilt from the
fields listed below, and each value must also have the form its field is meant to
have. A field nobody listed is left out, and a span that cannot be rebuilt is not
exported at all. ``agents.yaml`` is not involved: its role text is part of the
prompt, and changing it would change the analysis.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, Final

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, Status

_LOGGER = logging.getLogger(__name__)

_PIPELINE_SCOPE: Final = "academic_agent.pipeline"
_CREWAI_SCOPE: Final = "openinference.instrumentation.crewai"
_OPENAI_SCOPE: Final = "openinference.instrumentation.openai"

#: Spans the pipeline opens itself (pipeline_worker.py and tracing.py).
PIPELINE_SPANS: Final = frozenset({
    "commercialization_assessment",
    "source_collection",
    "crew_execution",
    "claim_grounding",
    "report_delivery_audit",
    "report_score_consistency",
})

#: The step name exported for each task: the agent's role without the topic.
AGENT_STEPS: Final[Mapping[str, str]] = MappingProxyType({
    "academic_research_task": "Academic Literature Analyst",
    "patent_analysis_task": "Patent Landscape Analyst",
    "market_intelligence_task": "Market and Competitive Intelligence Analyst",
    "commercialization_report_task": "Technology Commercialization Report Writer",
    "report_review_task": "Scientific Report Quality Reviewer",
    "commercialization_scoring_task": "Commercialization Readiness Scorer",
})

_MODEL_SPANS: Final = frozenset({"ChatCompletion", "Response", "CreateEmbeddings"})
_FIRST_TOKEN_EVENT: Final = "First Token Stream Event"
_UNNAMED: Final = "other_step"

_CLASS_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}")
_FINGERPRINT = re.compile(r"[0-9a-f]{16}")
_VERSION = re.compile(r"[0-9][0-9A-Za-z.+-]{0,39}")


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _flag(value: Any) -> bool:
    return type(value) is bool


def _matches(pattern: re.Pattern[str]) -> Callable[[Any], bool]:
    return lambda value: type(value) is str and pattern.fullmatch(value) is not None


def _one_of(*values: str) -> Callable[[Any], bool]:
    allowed = frozenset(values)
    return lambda value: type(value) is str and value in allowed


#: Every attribute that may be exported, with the check its value must pass.
ATTRIBUTES: Final[Mapping[str, Callable[[Any], bool]]] = MappingProxyType({
    "openinference.span.kind": _one_of(
        "TOOL", "CHAIN", "LLM", "RETRIEVER", "EMBEDDING", "AGENT", "RERANKER",
        "UNKNOWN", "GUARDRAIL", "EVALUATOR", "PROMPT",
    ),
    "task_name": _one_of(*AGENT_STEPS),
    "llm.model_name": _matches(_MODEL_NAME),
    "llm.token_count.prompt": _count,
    "llm.token_count.completion": _count,
    "llm.token_count.total": _count,
    "llm.token_count.prompt_details.cache_read": _count,
    "llm.token_count.prompt_details.cache_write": _count,
    "llm.token_count.completion_details.reasoning": _count,
    "academic_agent.run_fingerprint": _matches(_FINGERPRINT),
    "academic_agent.topic.characters": _count,
    "academic_agent.pipeline.agents": _count,
    "academic_agent.error.type": _matches(_CLASS_NAME),
    "academic_agent.source.paper_seeded": _flag,
    "academic_agent.source.academic.count": _count,
    "academic_agent.source.patent.count": _count,
    "academic_agent.source.market.count": _count,
    "academic_agent.source.failed_domains": _count,
    "academic_agent.checkpoint.retrieval.reused": _flag,
    "academic_agent.checkpoint.retrieval.committed": _flag,
    "academic_agent.evidence_gap.gate_state": _one_of(
        "disabled", "no_gap", "eligible", "failed",
    ),
    "academic_agent.evidence_gap.planner_state": _one_of(
        "not_run", "planned", "abstained", "failed",
    ),
    "academic_agent.evidence_gap.signal_count": _count,
    "academic_agent.evidence_gap.executed_calls": _count,
    "academic_agent.usage.total_tokens": _count,
    "academic_agent.usage.total_requests": _count,
    "academic_agent.grounding.ungrounded": _count,
})

#: Set by the operator or the SDK, never by a run. Everything else a resource
#: detector may add is left out; one of them records the command line.
_RESOURCE_FIELDS: Final = (
    "openinference.project.name",
    "service.name",
    "telemetry.sdk.language",
    "telemetry.sdk.name",
    "telemetry.sdk.version",
)


def _safe_attributes(attributes: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: attributes[key]
        for key, valid in ATTRIBUTES.items()
        if key in attributes and valid(attributes[key])
    }


def _safe_name(span: ReadableSpan, scope: str, attributes: Mapping[str, Any]) -> str:
    """A name from this file, chosen by the span; never the span's own text."""
    name = span.name
    if scope == _PIPELINE_SCOPE and name in PIPELINE_SPANS:
        return name
    if scope == _OPENAI_SCOPE:
        return name if name in _MODEL_SPANS else "model_call"
    if scope == _CREWAI_SCOPE:
        step = AGENT_STEPS.get(attributes.get("task_name", ""))
        if step is not None:
            return step
        if name.endswith(".kickoff"):
            return "flow_kickoff" if "flow_id" in (span.attributes or {}) else "crew_kickoff"
        if attributes.get("openinference.span.kind") == "TOOL":
            return "tool_run"
    return _UNNAMED


def _safe_events(span: ReadableSpan) -> list[Event]:
    events = []
    for event in span.events:
        if event.name == _FIRST_TOKEN_EVENT:
            events.append(Event(_FIRST_TOKEN_EVENT, {}, event.timestamp))
        elif event.name == "exception":
            recorded = (event.attributes or {}).get("exception.type")
            # Recorded as "module.Class"; only the class is kept.
            error = recorded.rpartition(".")[2] if type(recorded) is str else ""
            attributes = {"exception.type": error} if _CLASS_NAME.fullmatch(error) else {}
            events.append(Event("exception", attributes, event.timestamp))
    return events


def _safe_context(context: SpanContext | None) -> SpanContext | None:
    """The ids and flags alone, without the free-form trace state."""
    if context is None:
        return None
    return SpanContext(
        context.trace_id, context.span_id, context.is_remote, context.trace_flags
    )


def _safe_scope(scope: InstrumentationScope | None) -> InstrumentationScope:
    if scope is None or scope.name not in (_PIPELINE_SCOPE, _CREWAI_SCOPE, _OPENAI_SCOPE):
        return InstrumentationScope("other")
    version = scope.version if _matches(_VERSION)(scope.version) else None
    return InstrumentationScope(scope.name, version)


def safe_span(span: ReadableSpan) -> ReadableSpan:
    """A new span with the timing, outcome and listed fields of ``span``."""
    scope = _safe_scope(span.instrumentation_scope)
    attributes = _safe_attributes(span.attributes or {})
    resource = span.resource.attributes
    return ReadableSpan(
        name=_safe_name(span, scope.name, attributes),
        context=_safe_context(span.context),
        parent=_safe_context(span.parent),
        resource=Resource({
            key: resource[key]
            for key in _RESOURCE_FIELDS
            if type(resource.get(key)) is str
        }),
        attributes=attributes,
        events=_safe_events(span),
        links=(),
        kind=span.kind,
        # The code only: a plugin's description is the exception message.
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=scope,
    )


class ExportFilter(SpanProcessor):
    """Hand ``processor`` rebuilt spans only; it never sees an original one."""

    def __init__(self, processor: SpanProcessor) -> None:
        self._processor = processor

    def on_end(self, span: ReadableSpan) -> None:
        # Runs in the pipeline's own thread, so nothing here may raise.
        try:
            safe = safe_span(span)
        except Exception as exc:  # noqa: BLE001 - lose the span, not the content or the run
            _LOGGER.warning("Trace span not exported: %s", type(exc).__name__)
            return
        try:
            self._processor.on_end(safe)
        except Exception as exc:  # noqa: BLE001 - tracing cannot fail a paid run
            _LOGGER.warning("Trace span not queued: %s", type(exc).__name__)

    def shutdown(self) -> None:
        self._processor.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._processor.force_flush(timeout_millis)
