# Agent observability

The pipeline can emit OpenTelemetry traces using OpenInference semantics and
send them to Arize Phoenix or another OTLP-compatible collector. This is an
optional diagnostic projection, not a replacement for the files under
`outputs/<run_id>/`: the report, evidence registry, status, and step events
remain the source of truth when the collector is absent or unavailable.

## Why this layer exists

The 30 stored benchmark runs all have their final report, evidence artifacts,
scorecard, and aggregate elapsed time. None has `status.json` or `steps.jsonl`,
and neither artifact expresses parent/child spans or per-stage latency anyway.
Before this integration, those runs could answer *what was produced* but not
*where time was spent* or *which framework/model operation failed*.

The adapter adds three things without changing the six-agent pipeline:

- one `commercialization_assessment` root Trace per worker run;
- project-owned spans for source collection, crew execution, claim grounding,
  the report delivery audit, and report/score consistency;
- OpenInference auto-instrumentation for CrewAI tasks and for the OpenAI SDK,
  which CrewAI 1.14.7 uses for every OpenAI-compatible provider, including
  DeepSeek and Qwen.

Anthropic calls have no spans of their own. The Anthropic plugin (0.1.20)
replaces the SDK's message stream with one that has no `get_final_message()`,
and CrewAI calls that method after the answer has arrived, so every streamed
Anthropic call failed while the plugin was active. Runs on Anthropic still have
all pipeline and agent spans, and the token totals on the root span.

The implementation lives in `src/academic_agent/observability/`. Phoenix is a
backend selected through configuration; the application code is coupled to
OTLP/OpenInference semantics rather than to Phoenix storage or UI APIs.

## Enable it locally

Tracing is off by default. Start a local Phoenix collector, for example:

```bash
docker run --rm -e PHOENIX_ENABLE_AUTH=false -p 127.0.0.1:6006:6006 -p 127.0.0.1:4317:4317 arizephoenix/phoenix
```

Port 6006 is the page you open in the browser, and port 4317 takes the traces.
Since Phoenix 21, the image asks for a sign-in and refuses traces without an API
key. The command turns that off, so it opens both ports to your own computer
only.

Then add the following to `.env`:

```bash
AGENT_OBSERVABILITY_ENABLED=true
PHOENIX_COLLECTOR_ENDPOINT=http://localhost:4317
PHOENIX_PROJECT_NAME=academic-commercialization-agent
```

For Phoenix Cloud, launch the Space and copy its base URL. Spaces are
tenant-scoped: with a browser URL such as
`https://app.phoenix.arize.com/s/my-space`, configure that whole base URL:

```bash
AGENT_OBSERVABILITY_ENABLED=true
PHOENIX_COLLECTOR_ENDPOINT=https://app.phoenix.arize.com/s/<space-name>
PHOENIX_API_KEY=replace-with-your-phoenix-key
PHOENIX_PROJECT_NAME=academic-commercialization-agent
```

The locked `phoenix.otel` adapter preserves the `/s/<space-name>` route and
appends `/v1/traces`. Do not replace the Space URL with the account-root
`https://app.phoenix.arize.com/v1/traces`: that drops the tenant route.

`OTEL_EXPORTER_OTLP_HEADERS` is not another endpoint. It is a lower-level way
to supply request headers and the Phoenix SDK accepts it as an authentication
fallback. This project prefers `PHOENIX_API_KEY`; do not configure both unless
you intentionally manage the raw OTLP headers.

The worker uses a batch processor and waits at most two seconds at completion.
That bound can be changed between 100 ms and 10 seconds:

```bash
AGENT_OBSERVABILITY_FLUSH_TIMEOUT_MS=2000
```

No extra LLM or search request is made by tracing.

## What reaches the collector

Every span is rebuilt before it is queued for export, from an explicit list in
`src/academic_agent/observability/export_filter.py`. What the list does not
name is left out, and each listed value must have the form expected of it (a
non-negative integer, a known state, a plain model name). The collector gets:

- a fixed step name: the pipeline stage, the agent's role without the topic, or
  a generic name such as `crew_kickoff`, `ChatCompletion` or `other_step`;
- start and end time, the ids that link spans together, the span kind, and the
  outcome (OK, error or unset);
- the task name, and for OpenAI-compatible calls the model name, the token
  counts and the time of the first token;
- the class of an exception, never its message or stack trace;
- a one-way 16-character fingerprint of the run id, the topic's length in
  characters, source and failed-domain counts, checkpoint reuse, evidence-gap
  state, the ungrounded-claim count, and total requests and tokens;
- the Phoenix project name, the service name and the SDK version.

It never gets the topic, the decision context, paper text, prompts, model
answers, keys or the full run id, which is a capability in this application.

The list exists because the plugins do not only write content where their
redaction settings apply. CrewAI's plugin names spans after the agent's role,
and the role text contains the topic; it also writes roles, goals, backstories
and task descriptions as attributes, and records exceptions with their message
and stack trace. `TraceConfig` is still set in code with inputs, outputs,
invocation parameters, tool definitions, embedding text and vectors hidden, so
most of this is never collected; the list is what decides what may leave.

A span that cannot be rebuilt is dropped, with only the class of the error in
the worker log. A new span or attribute must be added to the list, or it will
be missing from the trace.

## Status contract

`status.json`, `GET /api/runs/{run_id}`, and
`GET /api/runs/{run_id}/progress` all expose the same `observability` object:

| Field | Meaning |
|---|---|
| `state=disabled` | tracing was intentionally not enabled |
| `state=active` | a provider and root span were configured |
| `state=degraded` | configuration, span handling, or bounded flush failed |
| `delivery=pending` | the run is still open |
| `delivery=attempted` | the bounded flush completed |
| `delivery=timed_out` | the flush did not complete within the bound |
| `trace_id` | correlation id for the Phoenix trace, when setup succeeded |

`delivery=attempted` deliberately does **not** say "delivered". OTLP export
completion does not prove that a remote backend persisted the trace. Runs made
before this feature return `observability: null`, which is distinct from an
intentional `disabled` state.

## Failure isolation and tests

Observability cannot raise into source collection, CrewAI execution, artifact
generation, or error handling. Setup errors, span errors, and flush timeouts
become `degraded` state with only the exception class retained. The original
pipeline exception always wins.

The tests use an in-memory span exporter, or a collector and a model server on
loopback; the test suite reaches no outside network. They assert that:

- root and domain spans share one Trace;
- the six-agent crew, run with the real plugins on the Anthropic and the OpenAI
  format, exports none of the marked topic, decision context, paper text,
  prompt, answer, key or error text, whether it finishes or fails;
- a streamed Anthropic answer and its token usage survive tracing;
- every attribute and span the pipeline writes is on the export list;
- both instrumentors receive the same enforced redaction config;
- Collector/setup/span failures do not fail the operation;
- the Trace state and id reach both API endpoints, not merely `status.json`.

Run the focused suite with:

```bash
uv run pytest -q tests/test_observability.py tests/test_trace_export.py tests/test_pipeline_worker.py tests/test_api_contract.py
```
