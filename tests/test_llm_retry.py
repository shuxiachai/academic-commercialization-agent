"""Tests for LLM call retry.

A run makes six LLM calls over about three minutes. One dropped connection
used to discard everything before it — a real run died at 2:16 having already
retrieved and validated 24 sources across seven APIs, because the network
changed underneath it. Source retrieval had backoff from early on; the LLM
calls did not.

The important half of these tests is what does NOT retry. Retrying a rejected
request cannot succeed, and against a billed API it may be charged per attempt.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from anthropic import APIStatusError, Anthropic

from academic_agent import llm_config
from academic_agent.llm_config import (
    _BASE_DELAY_SECONDS,
    _MAX_ATTEMPTS,
    _STREAM_MAX_ATTEMPTS,
    RunDeadlineExceeded,
    _is_rate_limit,
    _is_retryable,
    _wrap_with_retry,
    configure_llm_deadline,
)


def _provider_error(status, detail, source):
    """Exercise structured SDK errors and CrewAI's text-only wrapping separately."""
    exc = RuntimeError(f"Error code: {status} - {detail}" if source == "text" else detail)
    if source == "status_code":
        exc.status_code = status
    elif source == "response":
        exc.response = SimpleNamespace(status_code=status)
    return exc


class RetryClassificationTests(unittest.TestCase):

    def test_provider_status_decides_despite_numbers_and_words_in_the_message(self):
        """Request IDs and error details must not hide outages or retry refusals (#1514)."""
        cases = [
            (500, "{'error': {'message': 'internal error'}}", True),
            (529, "{'type': 'error', 'error': {'type': 'overloaded_error'}}", True),
            (503, "request_id 9f1c4010", True),
            (502, "bad gateway request_id req_94031", True),
            (422, "value 1503 is too large", False),
            (404, "connection id 7", False),
            (503, "Service Unavailable", True),
            (401, "", False),
            (400, "max 1500 tokens", False),
            (408, "request timeout", True),
            (504, "gateway timeout", True),
            (503, "rate limit request_id req_429", True),
            (429, "connection timed out request_id req_503", False),
            (501, "connection timed out", False),
            (200, "connection timed out", True),
            (302, "connection timed out", True),
            (399, "connection timed out", True),
        ]
        for source in ("status_code", "response", "text"):
            for status, detail, retryable in cases:
                with self.subTest(source=source, status=status, detail=detail):
                    exc = _provider_error(status, detail, source)
                    self.assertEqual(_is_retryable(exc), retryable)
                    self.assertEqual(_is_rate_limit(exc), status == 429)

    def test_a_non_error_status_does_not_hide_rate_limit_words(self):
        """A stream's successful HTTP response does not classify its later error event."""
        for source in ("status_code", "response", "text"):
            for status in (200, 302, 399):
                with self.subTest(source=source, status=status):
                    exc = _provider_error(status, "rate limit exceeded", source)
                    self.assertTrue(_is_rate_limit(exc))
                    self.assertFalse(_is_retryable(exc))

    def test_structured_status_takes_priority_over_the_response_and_text(self):
        """A wrapper's words cannot override the status retained by the SDK."""
        exc = RuntimeError("Error code: 503 - connection timed out")
        exc.status_code = 404
        exc.response = SimpleNamespace(status_code=429)
        self.assertFalse(_is_retryable(exc))
        self.assertFalse(_is_rate_limit(exc))

        exc.status_code = None
        self.assertFalse(_is_retryable(exc))
        self.assertTrue(_is_rate_limit(exc))

        exc.response.status_code = None
        self.assertTrue(_is_retryable(exc))
        self.assertFalse(_is_rate_limit(exc))

    def test_a_known_refusal_is_not_retried_even_with_a_transport_exception_class(self):
        """A known HTTP status must win before the transport-class shortcut."""
        for error_type in (ConnectionError, TimeoutError):
            with self.subTest(error_type=error_type):
                exc = error_type("connection timed out")
                exc.status_code = 404
                self.assertFalse(_is_retryable(exc))

    def test_without_a_status_only_transport_and_rate_limit_words_decide(self):
        """Bare digits are neither provider statuses nor proof of a rate limit."""
        for detail, retryable, rate_limited in [
            ("request_id req_503", False, False),
            ("request_id req_429", False, False),
            ("Error code: 1503", False, False),
            ("Error code: 5030", False, False),
            ("Error code: 503x", False, False),
            ("connection failed request_id req_94031", True, False),
            ("connection failed request_id req_400", True, False),
            ("connection failed request_id req_429", True, False),
            ("rate limit exceeded", False, True),
        ]:
            with self.subTest(detail=detail):
                exc = RuntimeError(detail)
                self.assertEqual(_is_retryable(exc), retryable)
                self.assertEqual(_is_rate_limit(exc), rate_limited)

    def test_transport_failures_are_retryable(self):
        for exc in [
            ConnectionError("Connection error."),
            TimeoutError("timed out"),
            OSError("[Errno 104] Connection reset by peer"),
            RuntimeError("Failed to connect to OpenAI API: Connection error."),
            RuntimeError("Error code: 502 - Bad Gateway"),
            RuntimeError("Error code: 503 - Service Temporarily Unavailable"),
        ]:
            with self.subTest(exc=type(exc).__name__ + str(exc)[:30]):
                self.assertTrue(_is_retryable(exc))

    def test_rejected_requests_are_not_retryable(self):
        """These cannot succeed on a second attempt, and may be billed."""
        for exc in [
            RuntimeError("401 Unauthorized"),
            RuntimeError("403 Forbidden"),
            RuntimeError("Invalid API key provided"),
            ValueError("400 Bad Request: malformed messages"),
            RuntimeError("authentication failed"),
        ]:
            with self.subTest(exc=str(exc)[:30]):
                self.assertFalse(_is_retryable(exc))

    def test_rate_limits_are_not_retried_here(self):
        """429 has its own wait policy, separate from transport retries."""
        for exc in [
            RuntimeError("429 Too Many Requests"),
            RuntimeError("rate limit exceeded"),
            RuntimeError("quota exceeded for this month"),
        ]:
            with self.subTest(exc=str(exc)[:30]):
                self.assertFalse(_is_retryable(exc))

    def test_an_unrecognised_error_is_not_retried(self):
        """Unknown failures are treated as permanent — a wrong retry costs
        money and time, a wrong give-up costs one run."""
        self.assertFalse(_is_retryable(ValueError("something unexpected")))

    def test_run_budget_exhaustion_is_not_a_transport_retry(self):
        """No retry can add time back to the parent watchdog."""

        exc = RunDeadlineExceeded("Error code: 503 - connection timed out")
        exc.status_code = 500
        self.assertFalse(_is_retryable(exc))


class RetryBehaviourTests(unittest.TestCase):

    def setUp(self):
        # Nothing here should actually wait.
        patcher = patch("academic_agent.llm_config.time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def _llm(self, side_effect=None, return_value=None, *, stream=False):
        """A stand-in for the provider object the factory returns.

        crewai.LLM is a factory — LLM(...) yields OpenAICompatibleCompletion or
        similar, and isinstance(that, LLM) is False. The retry wraps whatever
        instance it is given, so a stub with a .call is all this needs, and it
        keeps the tests off the network.
        """
        from unittest.mock import MagicMock

        stub = MagicMock()
        stub.stream = stream
        inner = MagicMock(side_effect=side_effect, return_value=return_value)
        stub.call = inner
        # Hold the original: _wrap_with_retry replaces stub.call, so reading it
        # afterwards would return the wrapper and lose the call count.
        return _wrap_with_retry(stub), inner

    def test_a_provider_outage_is_retried_and_succeeds(self):
        """A single 500 or overload must not discard an otherwise recoverable run."""
        for source in ("status_code", "response", "text"):
            for status in (500, 529):
                for stream in (False, True):
                    with self.subTest(source=source, status=status, stream=stream):
                        self.sleep.reset_mock()
                        exc = _provider_error(status, "internal error", source)
                        llm, call = self._llm(side_effect=[exc, "answer"], stream=stream)
                        self.assertEqual(llm.call("prompt"), "answer")
                        self.assertEqual(call.call_count, 2)
                        self.sleep.assert_called_once()

    def test_a_provider_outage_stops_at_the_existing_attempt_limit(self):
        """Adding retryable statuses must not add attempts or reopen a failed node."""
        for source in ("status_code", "response", "text"):
            for stream, limit in ((False, _MAX_ATTEMPTS), (True, _STREAM_MAX_ATTEMPTS)):
                with self.subTest(source=source, stream=stream):
                    self.sleep.reset_mock()
                    exc = _provider_error(500, "internal error", source)
                    llm, call = self._llm(side_effect=exc, stream=stream)
                    with self.assertRaises(RuntimeError) as caught:
                        llm.call("prompt")
                    self.assertIs(caught.exception, exc)
                    self.assertEqual(call.call_count, limit)
                    self.assertEqual(self.sleep.call_count, limit - 1)
                    with self.assertRaises(RuntimeError) as caught_again:
                        llm.call("prompt")
                    self.assertIs(caught_again.exception, exc)
                    self.assertEqual(call.call_count, limit)

    @patch("academic_agent.llm_config.random.uniform", return_value=0.0)
    def test_a_503_with_429_in_its_request_id_uses_transport_backoff(self, _jitter):
        """A false rate-limit match used to give 503s the wrong wait and connection policy."""
        for source in ("status_code", "response", "text"):
            with self.subTest(source=source):
                self.sleep.reset_mock()
                exc = _provider_error(503, "request_id req_429", source)
                llm, call = self._llm(side_effect=[exc, "answer"], stream=True)
                self.assertEqual(llm.call("prompt"), "answer")
                self.assertEqual(call.call_count, 2)
                self.sleep.assert_called_once_with(_BASE_DELAY_SECONDS)
                llm._build_sync_client.assert_called_once()

    def test_a_run_deadline_is_never_retried(self):
        """Deadline exceptions cannot spend another attempt even when they mention an outage."""
        exc = RunDeadlineExceeded("Error code: 503 - rate limit connection timed out")
        exc.status_code = 500
        llm, call = self._llm(side_effect=exc)
        with self.assertRaises(RunDeadlineExceeded) as caught:
            llm.call("prompt")
        self.assertIs(caught.exception, exc)
        call.assert_called_once()
        self.sleep.assert_not_called()

    @patch("academic_agent.llm_config.random.uniform", return_value=0.0)
    @patch("academic_agent.llm_config.time.monotonic", return_value=90.0)
    def test_a_500_retry_must_fit_the_remaining_run_window(self, _clock, _jitter):
        """Retryable provider statuses still need room for both backoff and a full attempt."""
        exc = _provider_error(500, "internal error", "text")
        llm, call = self._llm(side_effect=exc)
        configure_llm_deadline(
            llm, deadline_monotonic=100.0, stage="Scorer", request_timeout_seconds=9.0,
        )
        with self.assertRaises(RunDeadlineExceeded) as caught:
            llm.call("prompt")
        self.assertIs(caught.exception.__cause__, exc)
        call.assert_called_once()
        self.sleep.assert_not_called()

    def test_a_transient_failure_is_retried_and_succeeds(self):
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("Connection error.")
            return "answer"

        llm, _ = self._llm(side_effect=flaky)
        self.assertEqual(llm.call("prompt"), "answer")
        self.assertEqual(len(calls), 3)

    def test_it_gives_up_after_the_attempt_limit(self):
        llm, call = self._llm(side_effect=ConnectionError("down"))
        with self.assertRaises(ConnectionError):
            llm.call("prompt")
        self.assertEqual(call.call_count, _MAX_ATTEMPTS)

    def test_a_rejected_request_is_not_retried(self):
        """The regression that matters for cost: one attempt, not three."""
        llm, call = self._llm(side_effect=RuntimeError("401 Unauthorized"))
        with self.assertRaises(RuntimeError):
            llm.call("prompt")
        self.assertEqual(call.call_count, 1)

    def test_a_successful_call_does_not_sleep(self):
        llm, _ = self._llm(return_value="answer")
        llm.call("prompt")
        self.sleep.assert_not_called()

    def test_backoff_grows_between_attempts(self):
        llm, _ = self._llm(side_effect=ConnectionError("down"))
        with self.assertRaises(ConnectionError):
            llm.call("prompt")

        delays = [c.args[0] for c in self.sleep.call_args_list]
        self.assertEqual(len(delays), _MAX_ATTEMPTS - 1)
        self.assertLess(delays[0], delays[1], f"expected growth, got {delays}")

    def test_arguments_reach_the_underlying_call(self):
        llm, call = self._llm(return_value="answer")
        llm.call("prompt", tools=["t"])
        call.assert_called_once_with("prompt", tools=["t"])

    @patch("academic_agent.llm_config.time.monotonic", return_value=90.0)
    def test_provider_is_not_called_without_one_full_bounded_window(self, _clock):
        """Starting a request that cannot finish before fallback is itself a bug."""

        llm, call = self._llm(return_value="too late")
        configure_llm_deadline(
            llm,
            deadline_monotonic=100.0,
            stage="Reviewer",
            request_timeout_seconds=11.0,
        )

        with self.assertRaisesRegex(RunDeadlineExceeded, "Reviewer"):
            llm.call("prompt")

        call.assert_not_called()

    @patch("academic_agent.llm_config.random.uniform", return_value=0.0)
    @patch("academic_agent.llm_config.time.monotonic", return_value=90.0)
    def test_retry_is_refused_when_backoff_and_attempt_no_longer_fit(
        self,
        _clock,
        _jitter,
    ):
        """The wrapper owns retries and must reserve both sleep and call time."""

        llm, call = self._llm(side_effect=ConnectionError("down"))
        configure_llm_deadline(
            llm,
            deadline_monotonic=100.0,
            stage="Scorer",
            request_timeout_seconds=9.0,
        )

        with self.assertRaises(RunDeadlineExceeded) as caught:
            llm.call("prompt")

        self.assertIsInstance(caught.exception.__cause__, ConnectionError)
        self.assertEqual(call.call_count, 1)
        self.sleep.assert_not_called()

    def test_the_factory_product_is_preserved(self):
        """Subclassing crewai.LLM would bypass its factory and lose the
        provider implementation entirely; wrapping must not."""
        from academic_agent.llm_config import create_llm
        import os

        os.environ.setdefault("DEEPSEEK_API_KEY", "test-key")
        os.environ.setdefault("DEEPSEEK_MODEL", "deepseek-chat")
        llm = create_llm()
        self.assertIn("Completion", type(llm).__name__)


@pytest.mark.parametrize("kind,detail,expected_wait,outcome", [
    ("rate_limit_error", "This request would exceed your organization's rate limit.", 15.0, "rate_limited"),
    ("timeout_error", "Request timed out", _BASE_DELAY_SECONDS, "timeout"),
    ("api_error", "Upstream connection error", _BASE_DELAY_SECONDS, "error"),
])
def test_anthropic_errors_after_streaming_begins_keep_their_retry_policy(
    monkeypatch, kind, detail, expected_wait, outcome,
):
    """The locked SDK raises APIStatusError with HTTP 200 for mid-stream error events (#1671)."""
    requests, received, errors, waits, attempts = [], [], [], [], []
    monkeypatch.setattr(llm_config.time, "sleep", waits.append)
    monkeypatch.setattr(llm_config.random, "uniform", lambda low, high: 0.0)
    monkeypatch.setattr(llm_config, "_attempt_observer", attempts.append)

    def answer(request):
        requests.append(request)
        failing = len(requests) == 1
        events = [
            {"type": "message_start", "message": {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-test",
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0,
             "delta": {"type": "text_delta", "text": "partial" if failing else "answer"}},
        ]
        if failing:
            events.append({"type": "error", "error": {"type": kind, "message": detail}})
        else:
            events.extend([
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                 "usage": {"output_tokens": 1}},
                {"type": "message_stop"},
            ])
        content = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)

    with Anthropic(
        api_key="made-up-key-never-sent", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(answer)),
    ) as client:
        def call(messages):
            try:
                with client.messages.stream(model="claude-test", max_tokens=16, messages=messages) as stream:
                    chunks = []
                    for chunk in stream.text_stream:
                        received.append(chunk)
                        chunks.append(chunk)
                    return "".join(chunks)
            except APIStatusError as exc:
                errors.append(exc)
                raise

        llm = _wrap_with_retry(SimpleNamespace(stream=True, call=call))
        assert llm.call([{"role": "user", "content": "Write the report."}]) == "answer"

    assert len(requests) == 2
    assert all(json.loads(request.content)["stream"] is True for request in requests)
    assert received == ["partial", "answer"]
    assert len(errors) == 1
    assert errors[0].status_code == errors[0].response.status_code == 200
    assert waits == [expected_wait]
    assert [(attempt["outcome"], attempt["retry"]) for attempt in attempts] == [
        (outcome, True), ("returned", False),
    ]


if __name__ == "__main__":
    unittest.main()
