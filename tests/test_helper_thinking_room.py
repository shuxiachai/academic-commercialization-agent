"""A helper call to a model that must think gets room to answer, and an answer with nothing in it is said to be one."""

from __future__ import annotations

import io
import json
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from academic_agent import auxiliary_usage as aux
from academic_agent import language, llm_config
from academic_agent import llm_parameter_fallback as fallback
from api import alerts, main, plan_preview, runs

TOPIC = "用于钠离子电池的硬碳负极材料"
PLAN = ("SEARCH_TOPIC: hard carbon anodes for sodium-ion batteries\n"
        "ALIAS: non-graphitizable carbon negative electrodes for sodium storage")
ENGLISH = "hard carbon anode materials for sodium-ion batteries"
MODEL = "glm-5.4"
BASE = "https://provider.invalid/v1"
MUST_THINK = ("<400> InternalError.Algo.InvalidParameter: The value of the enable_thinking parameter is "
              "restricted to True.")
NOT_SUPPORTED = "<400> InternalError.Algo.InvalidParameter: enable_thinking is not supported for this model"


class Provider:
    """A model behind an OpenAI-shaped endpoint whose thinking spends the request's own output limit.

    That is the inferred behaviour of the production model, not a recorded
    one. A character of the answer costs one token, which is enough to tell
    no answer, half an answer and a whole one apart.
    """

    def __init__(self, thinking: int, refusal: str | None = MUST_THINK, ceiling: int | None = None,
                 plan: str = PLAN):
        self.thinking, self.refusal, self.ceiling, self.plan = thinking, refusal, ceiling, plan
        self.bodies: list[dict] = []
        self.timeouts: list[int] = []

    def _refuse(self, request, message):
        raise HTTPError(request.full_url, 400, "Bad Request", {},
                        io.BytesIO(json.dumps({"error": {"message": message}}).encode()))

    @contextmanager
    def urlopen(self, request, *, timeout):
        body = json.loads(request.data)
        self.bodies.append(body)
        self.timeouts.append(timeout)
        if self.refusal and body.get("enable_thinking") is False:
            self._refuse(request, self.refusal)
        limit = body["max_tokens"]
        if self.ceiling and limit > self.ceiling:
            self._refuse(request, f"<400> InvalidParameter: Range of max_tokens should be [1, {self.ceiling}]")
        thinking = 0 if body.get("enable_thinking") is False else self.thinking
        whole = self.plan if "SEARCH_TOPIC" in body["messages"][-1]["content"] else ENGLISH
        text = whole[:max(0, limit - thinking)]
        written = min(limit, thinking + len(whole))
        reply = {"choices": [{"message": {"content": text},
                              "finish_reason": "length" if len(text) < len(whole) else "stop"}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": written, "total_tokens": 10 + written,
                           "completion_tokens_details": {"reasoning_tokens": min(limit, thinking)}}}
        yield SimpleNamespace(read=lambda: json.dumps(reply).encode())


class AnthropicProvider:
    """A Claude model behind Anthropic's /v1/messages whose thinking shares max_tokens."""

    def __init__(self, thinking: int, ceiling: int | None = None, plan: str = PLAN):
        self.thinking, self.ceiling, self.plan = thinking, ceiling, plan
        self.bodies: list[dict] = []
        self.timeouts: list[int] = []

    @contextmanager
    def urlopen(self, request, *, timeout):
        body = json.loads(request.data)
        self.bodies.append(body)
        self.timeouts.append(timeout)
        limit = body["max_tokens"]
        if self.ceiling and limit > self.ceiling:
            message = (
                f"max_tokens: {limit} > {self.ceiling}, which is the maximum allowed "
                f"number of output tokens for {body['model']}"
            )
            raise HTTPError(request.full_url, 400, "Bad Request", {},
                            io.BytesIO(json.dumps({"error": {"type": "invalid_request_error",
                                                             "message": message}}).encode()))
        whole = self.plan if "SEARCH_TOPIC" in body["messages"][-1]["content"] else ENGLISH
        text = whole[:max(0, limit - self.thinking)]
        written = min(limit, self.thinking + len(whole))
        content = []
        if self.thinking:
            content.append({"type": "thinking", "thinking": "x" * min(limit, self.thinking)})
        if text:
            content.append({"type": "text", "text": text})
        reply = {
            "content": content,
            "stop_reason": "max_tokens" if len(text) < len(whole) else "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": written},
        }
        yield SimpleNamespace(read=lambda: json.dumps(reply).encode())


def serve_anthropic(monkeypatch, provider, model="claude-sonnet-5"):
    monkeypatch.setattr(llm_config, "resolve_provider_config", lambda **_: llm_config.ProviderConfig(
        "anthropic", model, "https://provider.invalid", "offline-key"))
    monkeypatch.setattr(language, "urlopen", provider.urlopen)
    return provider


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    fallback.reset()
    aux.reset_helper_calls()
    monkeypatch.setattr(llm_config, "resolve_provider_config", lambda **_: llm_config.ProviderConfig(
        "qwen", MODEL, BASE, "offline-key"))
    yield
    fallback.reset()
    aux.reset_helper_calls()


def serve(monkeypatch, provider):
    monkeypatch.setattr(language, "urlopen", provider.urlopen)
    return provider


def answer(monkeypatch, content, reason, *, provider="qwen", usage=None):
    """One reply as given, in the provider's own shape."""
    if provider == "anthropic":
        monkeypatch.setattr(llm_config, "resolve_provider_config", lambda **_: llm_config.ProviderConfig(
            "anthropic", "claude-sonnet-5", "https://provider.invalid", "offline-key"))
        reply = {"content": content, "stop_reason": reason}
    else:
        reply = {"choices": [{"message": {"content": content}, "finish_reason": reason}]}
    reply["usage"] = usage

    @contextmanager
    def urlopen(request, *, timeout):
        yield SimpleNamespace(read=lambda: json.dumps(reply).encode())

    monkeypatch.setattr(language, "urlopen", urlopen)


@pytest.mark.allow_llm
@pytest.mark.parametrize("refusal,learned", [(MUST_THINK, True), (NOT_SUPPORTED, None)])
def test_a_chinese_topic_is_planned_by_a_model_that_thinks_before_answering(monkeypatch, refusal, learned):
    """2026-12-26: nine previews of nine had no plan. 260 tokens held the answer but not the thinking.

    The second refusal drops the parameter, and the provider's default is then
    to think: that request needs the room as much as one told to think.
    """
    provider = serve(monkeypatch, Provider(thinking=3_000, refusal=refusal))
    reading = plan_preview.preview(TOPIC)
    assert (reading["planned"], reading["no_plan_reason"]) == (True, None)
    assert reading["search_topic"] == "hard carbon anodes for sodium-ion batteries"
    assert reading["aliases"] == ["non-graphitizable carbon negative electrodes for sodium storage"]
    assert [(b.get("enable_thinking"), b["max_tokens"]) for b in provider.bodies] == [
        (False, 260), (learned, 260 + language.THINKING_ROOM_TOKENS)]
    assert provider.timeouts == [60, 120]
    # Refused, then answered: one failure on the console, and no streak from it.
    watch = aux.helper_call_status()
    assert (watch["failed_calls"], watch["consecutive_failures"], watch["last_failure_status"]) == (1, 0, 400)


@pytest.mark.allow_llm
def test_the_fallback_translation_has_the_room_too(monkeypatch):
    """The run's last chance at an English phrase had 200 tokens, and stopped with topic_not_translated."""
    provider = serve(monkeypatch, Provider(thinking=3_000, plan="I cannot do that."))
    plan = language.plan_topic_search(TOPIC)
    assert (plan.planned, plan.search_topic) == (False, ENGLISH)
    assert [b["max_tokens"] for b in provider.bodies] == [260, 7_760, 7_700]


@pytest.mark.allow_llm
def test_every_helper_gets_the_room_once_the_model_is_known_to_think(monkeypatch):
    fallback.learn(BASE, MODEL, "enable_thinking", True)
    provider = serve(monkeypatch, Provider(thinking=0))
    language.plan_topic_search("hard carbon")
    language.translate_to_english(TOPIC)
    language.translate_to_language("hard carbon", "Japanese")
    language.generate_synonyms("hard carbon")
    language.translate_headings(("# One",), "Klingon")
    room = language.THINKING_ROOM_TOKENS
    assert [b["max_tokens"] - room for b in provider.bodies] == [260, 200, 300, 150, 400]
    assert max(b["max_tokens"] for b in provider.bodies) < 8_192, "not a limit an ordinary model refuses"


@pytest.mark.allow_llm
@pytest.mark.parametrize("vendor,extra", [
    ("qwen", {"enable_thinking": False}), ("deepseek", {}), ("openai", {}), ("anthropic", None)])
def test_a_request_that_is_not_known_to_think_keeps_its_bytes(monkeypatch, vendor, extra):
    """Written out in full: a changed key order or number is a changed request."""
    monkeypatch.setattr(llm_config, "resolve_provider_config", lambda **_: llm_config.ProviderConfig(
        vendor, "some-model", BASE, "offline-key"))
    request, _, _, sent = language._provider_request("prompt", "system", 260)
    if vendor == "anthropic":
        expected = {"model": "some-model", "max_tokens": 260 + language.THINKING_ROOM_TOKENS, "temperature": 0,
                    "messages": [{"role": "user", "content": "prompt"}], "system": "system"}
        assert request.data == json.dumps(expected).encode("utf-8")
        assert sent["max_tokens"] == 260 + language.THINKING_ROOM_TOKENS
    else:
        expected = {"model": "some-model", "max_tokens": 260, "temperature": 0,
                    "messages": [{"role": "system", "content": "system"}, {"role": "user", "content": "prompt"}],
                    **extra}
        assert request.data == json.dumps(expected).encode("utf-8")
        assert "max_tokens" not in sent


@pytest.mark.allow_llm
@pytest.mark.parametrize("thinking", [0, 300, 1_000])
def test_claude_helper_calls_have_room_for_thinking(monkeypatch, thinking):
    """#1575: Claude counts thinking inside max_tokens, so 260/200 tokens left no room for text."""
    provider = serve_anthropic(monkeypatch, AnthropicProvider(thinking=thinking))
    reading = plan_preview.preview(TOPIC)
    assert (reading["planned"], reading["no_plan_reason"]) == (True, None)
    assert reading["search_topic"] == "hard carbon anodes for sodium-ion batteries"
    assert reading["aliases"] == ["non-graphitizable carbon negative electrodes for sodium storage"]
    assert language.translate_to_english(TOPIC) == ENGLISH
    assert [b["max_tokens"] for b in provider.bodies] == [
        260 + language.THINKING_ROOM_TOKENS,
        200 + language.THINKING_ROOM_TOKENS,
    ]
    assert provider.timeouts == [120, 120]


@pytest.mark.allow_llm
def test_claude_model_with_smaller_output_limit_is_adapted(monkeypatch):
    """When Anthropic refuses the higher limit, the helper learns the ceiling and retries."""
    provider = serve_anthropic(monkeypatch, AnthropicProvider(thinking=1_000, ceiling=4_096))
    assert language.plan_topic_search(TOPIC).planned is True
    assert language.translate_to_english(TOPIC) == ENGLISH
    assert [b["max_tokens"] for b in provider.bodies] == [7_760, 4_096, 4_096]
    assert provider.timeouts == [120, 120, 120]


@pytest.mark.allow_llm
def test_a_model_with_a_smaller_output_limit_is_sent_that_limit(monkeypatch):
    """The larger request can now be refused for its size, which a few hundred tokens never were."""
    provider = serve(monkeypatch, Provider(thinking=1_000, ceiling=4_096))
    assert language.plan_topic_search(TOPIC).planned is True
    assert language.translate_to_english(TOPIC) == ENGLISH
    assert [b["max_tokens"] for b in provider.bodies] == [260, 7_760, 4_096, 4_096]


def _flips(body, seen):
    return MUST_THINK if body.get("enable_thinking") is False else (
        "<400> InvalidParameter: The value of the enable_thinking parameter is restricted to False.")


def _shrinks(body, seen):
    if body.get("enable_thinking") is False:
        return MUST_THINK
    return f"<400> InvalidParameter: Range of max_tokens should be [1, {body['max_tokens'] - 1}]"


def _same_ceiling(body, seen):
    if body.get("enable_thinking") is False:
        return MUST_THINK
    return "<400> InvalidParameter: Range of max_tokens should be [1, 4096]"


def _one_after_another(body, seen):
    return [MUST_THINK, "<400> InvalidParameter: temperature is not supported",
            "<400> InvalidParameter: Range of max_tokens should be [1, 4096]"][min(seen, 3) - 1]


@pytest.mark.allow_llm
@pytest.mark.parametrize("refusal,requests", [
    (_flips, 5), (_shrinks, 5), (_same_ceiling, 3), (_one_after_another, 4)])
def test_a_provider_that_refuses_everything_is_given_up_on(monkeypatch, refusal, requests):
    """Two backends behind one endpoint can each refuse what the other asks for.

    The number of changes allowed is 3 with thinking off and 4 with it on.
    Compared with ==, it was missed on every turn of _flips, without end.
    """
    sent = []

    def urlopen(request, *, timeout):
        body = json.loads(request.data)
        sent.append(body)
        if len(sent) > 20:
            pytest.fail("the helper resends without end")
        raise HTTPError(request.full_url, 400, "Bad Request", {},
                        io.BytesIO(json.dumps({"error": {"message": refusal(body, len(sent))}}).encode()))

    monkeypatch.setattr(language, "urlopen", urlopen)
    with pytest.warns(UserWarning, match=r"language\._llm_call failed \(HTTPError 400\)"):
        assert language._llm_call("prompt", system="s") == ""
    assert len(sent) == requests


@pytest.mark.allow_llm
@pytest.mark.parametrize("provider,content,reason,outcome", [
    ("qwen", "ready", "stop", "returned"),
    ("qwen", "ready", None, "returned"),
    ("qwen", "SEARCH_TOPIC: UNRESOLVED", "stop", "returned"),
    ("qwen", "", "length", "answer_empty_at_limit"),
    ("qwen", None, "length", "answer_empty_at_limit"),
    ("qwen", "  \n", "stop", "answer_empty"),
    ("qwen", "", None, "answer_empty"),
    ("qwen", "", "content_filter", "answer_empty"),
    ("qwen", "half an ans", "length", "answer_cut"),
    ("anthropic", [{"type": "text", "text": "ready"}], "end_turn", "returned"),
    ("anthropic", [{"type": "thinking", "thinking": "PRIVATE"}], "max_tokens", "answer_empty_at_limit"),
    ("anthropic", [], "end_turn", "answer_empty"),
    ("anthropic", [{"type": "text", "text": "half"}], "max_tokens", "answer_cut"),
])
def test_how_an_answer_ended_is_recorded(monkeypatch, tmp_path, capsys, provider, content, reason, outcome):
    """All of these were "returned", so the records of 2026-12-26 could not say what went wrong."""
    answer(monkeypatch, content, reason, provider=provider)
    collector = aux.Collector(tmp_path / aux.FILE_NAME)
    with aux.bind(collector):
        text = language._llm_call("PRIVATE prompt", system="s", stage="translation")
    collector.finish()
    # A cut answer is still handed on, as it was.
    assert bool(text) == (outcome in ("returned", "answer_cut"))
    assert [call["outcome"] for call in collector.summary()["calls"]] == [outcome]
    assert aux.read_ledger(collector.path).calls[0].outcome == outcome, "the reader admits what was written"
    watch = aux.helper_call_status()
    assert (watch["failed_calls"], watch["last_failure_outcome"]) == (
        (0, None) if outcome == "returned" else (1, outcome))
    logged = capsys.readouterr().out
    assert (f"[llm] translation: {outcome} " in logged) == (outcome != "returned")
    for kept in (logged, collector.path.read_text(encoding="utf-8")):
        assert "PRIVATE" not in kept and "half" not in kept


@pytest.mark.allow_llm
def test_the_log_says_how_much_of_the_limit_went_on_thinking(monkeypatch, capsys):
    """A preview has no ledger, so this line is what confirms or refutes the inference in production."""
    serve(monkeypatch, Provider(thinking=20_000))
    assert plan_preview.preview(TOPIC)["no_plan_reason"] == "no_search_phrase"
    logged = capsys.readouterr().out
    assert ("[llm] search_planning: answer_empty_at_limit "
            "(output limit 7760, output tokens 7760, of them thinking 7760)") in logged
    answer(monkeypatch, "", "length", usage={"completion_tokens": "PRIVATE", "completion_tokens_details": 3})
    language.translate_to_english(TOPIC)
    logged = capsys.readouterr().out
    assert "output tokens unknown, of them thinking unknown" in logged and "PRIVATE" not in logged


@pytest.mark.allow_llm
def test_answers_that_keep_coming_back_empty_reach_the_operator(monkeypatch):
    """Nine previews without a plan sent nothing, because every empty answer ended the streak."""
    said: list[str] = []
    monkeypatch.setattr(runs, "drain_operator_failures", dict)
    monkeypatch.setattr(alerts, "review", lambda problems, failures, **_: said.extend(problems))
    serve(monkeypatch, Provider(thinking=20_000))
    plan_preview.preview(TOPIC)  # refused, empty plan, empty translation
    main._send_alerts()
    assert alerts.HELPER_CALLS not in said
    plan_preview.preview(TOPIC)  # two more empty answers
    main._send_alerts()
    assert alerts.HELPER_CALLS in said
    assert aux.helper_call_status()["last_failure_outcome"] == "answer_empty_at_limit"
    said.clear()
    serve(monkeypatch, Provider(thinking=100))
    assert plan_preview.preview(TOPIC)["planned"] is True
    main._send_alerts()
    assert alerts.HELPER_CALLS not in said


@pytest.mark.allow_llm
def test_a_planner_that_finds_no_subject_has_answered(monkeypatch):
    """UNRESOLVED is what the prompt asks for on such a topic, however often it is asked."""
    serve(monkeypatch, Provider(thinking=100, plan="SEARCH_TOPIC: UNRESOLVED"))
    for _ in range(aux.HELPER_FAILURE_STREAK + 1):
        assert plan_preview.preview(TOPIC)["resolved"] is False
    assert aux.helper_calls_failing() is False
    assert aux.helper_call_status()["failed_calls"] == 1, "the first request's refused parameter, nothing else"


def test_records_from_before_the_new_outcomes_still_read(tmp_path):
    path = tmp_path / aux.FILE_NAME
    old = [{"sequence": index, "stage": "translation", "unit": "http_attempt", "model": None,
            "state": "settled", "outcome": outcome, "http_status": None, "tokens": None}
           for index, outcome in enumerate(("returned", "call_failed", "response_invalid"))]
    path.write_text(json.dumps({"schema_version": 1, "storage_failed": False, "operation_complete": True,
                                "calls": old, "pdf_reference": None}), encoding="utf-8")
    summary = aux.read_summary(path)
    assert summary["record_state"] == "recorded"
    assert [call["outcome"] for call in summary["calls"]] == ["returned", "call_failed", "response_invalid"]


def test_the_console_reply_admits_every_failure():
    from typing import get_args

    from api.models import HelperCallStatus

    for outcome in set(get_args(aux.Outcome)) - {"returned"}:
        aux.record_helper_call(outcome)
        assert HelperCallStatus(**aux.helper_call_status()).last_failure_outcome == outcome
