"""A provider's error keeps its meaning after the answer has started and inside a web page (#1690).

The real Anthropic and OpenAI packages read made-up replies from a mock transport,
the retry wrapper decides what to do with the error, and the text the worker
records for it is read by the API, as in a run.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import anthropic
import httpx
import openai
import pytest

from academic_agent import llm_config
from academic_agent.llm_config import _MAX_ATTEMPTS, _STREAM_MAX_ATTEMPTS, RunDeadlineExceeded, _wrap_with_retry
from academic_agent.pipeline_worker import _error_text
from api import runs

MESSAGES = [{"role": "user", "content": "Write the report."}]
FORMATS = ("anthropic", "openai")


def _after_the_start(provider, error):
    """A reply with status 200 whose stream breaks off with this error."""
    if provider == "anthropic":
        events = [
            {"type": "message_start", "message": {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 0}}},
            {"type": "error", "error": error},
        ]
        content = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    else:
        chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
                 "choices": [{"index": 0, "delta": {"content": "partial"}, "finish_reason": None}]}
        content = "".join(f"data: {json.dumps(event)}\n\n" for event in (chunk, {"error": error}))
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)


def _web_page(status, title):
    return httpx.Response(status, headers={"content-type": "text/html"},
                          content=f"<html><head><title>{title}</title></head><body>{title}</body></html>")


@pytest.fixture
def fail(monkeypatch):
    """Send the same reply to every attempt; return the error, the number of requests and the waits."""
    waits = []
    monkeypatch.setattr(llm_config.time, "sleep", waits.append)
    monkeypatch.setattr(llm_config.random, "uniform", lambda low, high: 0.0)

    def run(provider, reply):
        requests = []

        def answer(request):
            requests.append(request)
            return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)

        http = httpx.Client(transport=httpx.MockTransport(answer))
        with http:
            if provider == "anthropic":
                client = anthropic.Anthropic(api_key="made-up", max_retries=0, http_client=http)

                def call(messages):
                    with client.messages.stream(model="m", max_tokens=16, messages=messages) as stream:
                        return "".join(stream.text_stream)
            else:
                client = openai.OpenAI(api_key="made-up", max_retries=0, http_client=http)

                def call(messages):
                    return "".join(part.choices[0].delta.content or "" for part in client.chat.completions.create(
                        model="m", messages=messages, stream=True))

            with pytest.raises((anthropic.APIError, openai.APIError)) as caught:
                _wrap_with_retry(SimpleNamespace(stream=True, call=call)).call(MESSAGES)
        return caught.value, len(requests), waits

    return run


def _cause(exc):
    return runs._public_failure(_error_text(exc))[0]


@pytest.mark.parametrize("provider", FORMATS)
@pytest.mark.parametrize("error", [
    {"type": "overloaded_error", "message": "Overloaded"},
    {"type": "api_error", "message": "Internal server error"},
    {"type": "server_error", "message": "The server had an error"},
    {"type": None, "code": "internal_server_error", "message": "Something went wrong"},
])
def test_a_provider_fault_after_the_start_is_tried_again(fail, provider, error):
    exc, requests, waits = fail(provider, _after_the_start(provider, error))
    assert requests == _STREAM_MAX_ATTEMPTS and len(waits) == requests - 1
    assert _cause(exc) == "provider_error"


@pytest.mark.parametrize("provider", FORMATS)
@pytest.mark.parametrize("error", [
    {"type": "rate_limit_error", "message": "Too many requests"},
    {"type": "requests", "code": "rate_limit_exceeded", "message": "Too many requests"},
])
def test_a_rate_limit_after_the_start_is_waited_for(fail, provider, error):
    exc, requests, waits = fail(provider, _after_the_start(provider, error))
    assert requests > 1
    assert waits[0] == llm_config._RATE_LIMIT_BASE_WAIT_SECONDS
    assert _cause(exc) == "provider_rate_limited"


@pytest.mark.parametrize("provider", FORMATS)
@pytest.mark.parametrize(("kind", "cause"), [
    ("invalid_request_error", "unknown"),
    ("authentication_error", "provider_auth"),
    ("permission_error", "provider_access_refused"),
])
def test_a_refusal_after_the_start_is_not_tried_again(fail, provider, kind, cause):
    # The words alone would read as a dropped connection.
    error = {"type": kind, "message": "The connection is not allowed"}
    exc, requests, waits = fail(provider, _after_the_start(provider, error))
    assert (requests, waits) == (1, [])
    assert _cause(exc) == cause


@pytest.mark.parametrize("provider", FORMATS)
@pytest.mark.parametrize(("reply", "attempts", "cause"), [
    (httpx.Response(529, json={"error": {"type": "overloaded_error", "message": "Overloaded"}}), None, "provider_error"),
    (_web_page(500, "Internal Server Error"), None, "provider_error"),
    (_web_page(502, "Bad Gateway"), None, "provider_error"),
    (_web_page(504, "Gateway Time-out"), None, "provider_error"),
    (_web_page(504, "Gateway Timeout"), None, "provider_error"),
    (httpx.Response(504, json={"error": {"message": "upstream timeout"}}), None, "provider_error"),
    (httpx.Response(403, json={"error": {"message": "Request not allowed"}}), 1, "provider_access_refused"),
    (_web_page(403, "Forbidden"), 1, "provider_access_refused"),
    # This cause gives the evaluation back, so nothing may leave it.
    (_web_page(503, "Service Temporarily Unavailable"), None, "provider_unreachable"),
    (_web_page(429, "Service Temporarily Unavailable"), None, "provider_unreachable"),
    (_web_page(403, "Service Temporarily Unavailable"), 1, "provider_unreachable"),
])
def test_an_error_before_the_start_has_its_cause(fail, provider, reply, attempts, cause):
    exc, requests, _waits = fail(provider, reply)
    assert requests == attempts if attempts else requests in (_MAX_ATTEMPTS, _STREAM_MAX_ATTEMPTS)
    assert _cause(exc) == cause


@pytest.mark.parametrize("provider", FORMATS)
def test_a_timeout_error_after_the_start_stays_unreachable(fail, provider):
    exc, requests, _waits = fail(provider, _after_the_start(
        provider, {"type": "timeout_error", "message": "Request timed out."}))
    assert requests == _STREAM_MAX_ATTEMPTS
    assert _cause(exc) == "provider_unreachable"


def test_the_status_is_recorded_once_and_the_text_stays_bounded():
    page = RuntimeError("<html>" + "x" * 900)
    page.status_code = 502
    assert _error_text(page).startswith("Error code: 502\n<html>")
    assert len(_error_text(page)) == 400
    named = RuntimeError("Error code: 502 - Bad Gateway")
    named.status_code = 502
    assert _error_text(named) == "Error code: 502 - Bad Gateway"


def test_a_gateway_timeout_is_not_the_runs_own_time_limit():
    for text in ("Error code: 504\n<html>Gateway Timeout</html>", "Error code: 504 - upstream request timeout"):
        assert not runs._is_timeout_failure(text)
        assert runs._public_failure(text)[0] == "provider_error"
    for text in ("Analysis timed out after 30 minutes.", "hard timeout after 1800 seconds", "timeout; error code: 5040"):
        assert runs._is_timeout_failure(text)
        assert runs._public_failure(text)[0] == "timeout"
    refused = RunDeadlineExceeded("writer has 5.0s remaining; a bounded provider attempt requires 64.2s")
    assert _cause(refused) == "run_time_limit"
