"""Tests for LLM provider auto-detection and LLM object construction."""
import json
from unittest.mock import MagicMock, patch

import httpx

import pytest

from academic_agent.llm_config import _detect_provider, create_deepseek_llm, create_llm
from academic_agent.runtime_budget import WORKER_LLM_TIMEOUT_ENV


# ---------------------------------------------------------------------------
# _detect_provider — auto-detection from environment variables
# ---------------------------------------------------------------------------

def test_detect_deepseek_explicit():
    with patch.dict("os.environ", {"LLM_PROVIDER": "deepseek"}, clear=False):
        assert _detect_provider() == "deepseek"


def test_detect_anthropic_explicit():
    with patch.dict("os.environ", {"LLM_PROVIDER": "anthropic"}, clear=False):
        assert _detect_provider() == "anthropic"


def test_detect_openai_explicit():
    with patch.dict("os.environ", {"LLM_PROVIDER": "openai"}, clear=False):
        assert _detect_provider() == "openai"


def test_detect_deepseek_from_api_key():
    env = {"DEEPSEEK_API_KEY": "sk-fake", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "deepseek"


def test_detect_anthropic_from_api_key():
    env = {"DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "sk-ant-fake", "OPENAI_API_KEY": ""}
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "anthropic"


def test_detect_openai_from_api_key():
    env = {
        "DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "sk-fake",
        "OPENAI_API_BASE": "", "OPENAI_MODEL_NAME": "",
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "openai"


def test_detect_deepseek_priority_over_openai():
    """DEEPSEEK_API_KEY takes priority even when OPENAI_API_KEY is also set."""
    env = {"DEEPSEEK_API_KEY": "sk-ds", "OPENAI_API_KEY": "sk-oai"}
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "deepseek"


# ---------------------------------------------------------------------------
# Legacy setup: OPENAI_* variables pointing at DeepSeek endpoint
# ---------------------------------------------------------------------------

def test_detect_legacy_deepseek_via_base_url():
    """Old .env using OPENAI_API_KEY + OPENAI_API_BASE=api.deepseek.com → deepseek."""
    env = {
        "DEEPSEEK_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "sk-legacy-deepseek",
        "OPENAI_API_BASE": "https://api.deepseek.com",
        "OPENAI_MODEL_NAME": "",
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "deepseek"


def test_detect_legacy_deepseek_via_model_name():
    """Old .env using OPENAI_MODEL_NAME=deepseek-chat → deepseek."""
    env = {
        "DEEPSEEK_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "sk-legacy-deepseek",
        "OPENAI_API_BASE": "",
        "OPENAI_MODEL_NAME": "deepseek-chat",
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "deepseek"


def test_detect_real_openai_not_confused_with_deepseek():
    """Genuine OPENAI_API_KEY with no DeepSeek hints → openai."""
    env = {
        "DEEPSEEK_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "sk-openai-real",
        "OPENAI_API_BASE": "",
        "OPENAI_MODEL_NAME": "",
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "openai"


def test_detect_raises_when_no_key_set():
    env = {"DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "", "LLM_PROVIDER": ""}
    with patch.dict("os.environ", env, clear=False):
        with pytest.raises(RuntimeError, match="No LLM API key"):
            _detect_provider()


def test_detect_raises_on_unknown_explicit_provider():
    with patch.dict("os.environ", {"LLM_PROVIDER": "llama"}, clear=False):
        with pytest.raises(RuntimeError, match="Unknown LLM_PROVIDER"):
            # _detect_provider returns "llama"; create_llm raises on it
            from academic_agent.llm_config import create_llm as _create
            _create()


# ---------------------------------------------------------------------------
# create_llm — LLM object construction
# ---------------------------------------------------------------------------

def _make_llm(env: dict, **kwargs):
    """Helper: patch env + LLM constructor, call create_llm, return mock call kwargs."""
    with patch.dict("os.environ", env, clear=False):
        with patch("academic_agent.llm_config.LLM") as mock_llm:
            mock_llm.return_value = MagicMock()
            create_llm(**kwargs)
            assert mock_llm.called
            return mock_llm.call_args.kwargs


def test_deepseek_without_a_model_fails_closed():
    """No built-in default: a missing model variable fails before construction."""
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "", "OPENAI_MODEL_NAME": ""}
    with pytest.raises(RuntimeError, match="No model configured for deepseek: set DEEPSEEK_MODEL"):
        _make_llm(env)


def test_deepseek_custom_model():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-reasoner"}
    kw = _make_llm(env)
    assert kw["model"] == "deepseek-reasoner"


def test_deepseek_strips_prefix():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek/deepseek-chat"}
    kw = _make_llm(env)
    assert kw["model"] == "deepseek-chat"


def test_deepseek_json_mode_sets_response_format():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat"}
    kw = _make_llm(env, json_mode=True)
    assert kw.get("response_format") == {"type": "json_object"}


def test_deepseek_no_json_mode_skips_response_format():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat"}
    kw = _make_llm(env, json_mode=False)
    assert "response_format" not in kw


def test_openai_without_a_model_fails_closed():
    env = {
        "DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "sk-oai",
        "OPENAI_MODEL": "", "OPENAI_API_BASE": "", "OPENAI_MODEL_NAME": "",
    }
    with pytest.raises(RuntimeError, match="No model configured for openai: set OPENAI_MODEL"):
        _make_llm(env)


def test_openai_named_model():
    env = {
        "DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "sk-oai",
        "OPENAI_MODEL": "gpt-4o", "OPENAI_API_BASE": "", "OPENAI_MODEL_NAME": "",
    }
    kw = _make_llm(env)
    assert kw["model"] == "gpt-4o"
    assert kw["provider"] == "openai"


def test_openai_json_mode_sets_response_format():
    env = {
        "DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "sk-oai",
        "OPENAI_MODEL": "gpt-4o", "OPENAI_API_BASE": "", "OPENAI_MODEL_NAME": "",
    }
    kw = _make_llm(env, json_mode=True)
    assert kw.get("response_format") == {"type": "json_object"}


def test_anthropic_without_a_model_fails_closed():
    env = {"DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "sk-ant", "ANTHROPIC_MODEL": ""}
    with pytest.raises(RuntimeError, match="No model configured for anthropic: set ANTHROPIC_MODEL"):
        _make_llm(env)


def test_anthropic_named_model():
    env = {"DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "sk-ant", "ANTHROPIC_MODEL": "claude-sonnet-5"}
    kw = _make_llm(env)
    assert kw["model"] == "claude-sonnet-5"
    assert kw["provider"] == "anthropic"


def test_anthropic_json_mode_does_not_set_response_format():
    """Anthropic does not support response_format; guardrail handles JSON validation."""
    env = {"DEEPSEEK_API_KEY": "", "ANTHROPIC_API_KEY": "sk-ant", "ANTHROPIC_MODEL": "claude-sonnet-5"}
    kw = _make_llm(env, json_mode=True)
    assert "response_format" not in kw


def test_temperature_is_passed_when_set():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat"}
    kw = _make_llm(env, temperature=0.0)
    assert kw["temperature"] == 0.0


def test_temperature_omitted_when_none():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat"}
    kw = _make_llm(env, temperature=None)
    assert "temperature" not in kw


def test_worker_transport_disables_sdk_retries_and_sets_timeout():
    """The project wrapper, not a hidden SDK loop, owns retry accounting."""

    env = {
        "DEEPSEEK_API_KEY": "sk-ds",
        "DEEPSEEK_MODEL": "deepseek-chat",
        WORKER_LLM_TIMEOUT_ENV: "150",
    }
    kw = _make_llm(env)
    assert kw["timeout"] == 150.0
    assert kw["max_retries"] == 0


def test_non_worker_llm_does_not_inherit_runtime_transport_policy():
    env = {
        "DEEPSEEK_API_KEY": "sk-ds",
        "DEEPSEEK_MODEL": "deepseek-chat",
        WORKER_LLM_TIMEOUT_ENV: "",
    }
    kw = _make_llm(env)
    assert "timeout" not in kw
    assert "max_retries" not in kw


def test_invalid_worker_timeout_fails_before_provider_construction():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat", WORKER_LLM_TIMEOUT_ENV: "zero"}
    with pytest.raises(RuntimeError, match=WORKER_LLM_TIMEOUT_ENV):
        _make_llm(env)


# ---------------------------------------------------------------------------
# create_deepseek_llm — backward-compatible alias
# ---------------------------------------------------------------------------

def test_backward_compat_alias():
    """create_deepseek_llm delegates to create_llm unchanged."""
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat"}
    with patch.dict("os.environ", env, clear=False):
        with patch("academic_agent.llm_config.LLM") as mock_llm:
            mock_llm.return_value = MagicMock()
            create_deepseek_llm(json_mode=True, temperature=0.0)
            assert mock_llm.called
            kw = mock_llm.call_args.kwargs
            assert kw["provider"] == "deepseek"
            assert kw.get("response_format") == {"type": "json_object"}
            assert kw["temperature"] == 0.0


# ---------------------------------------------------------------------------
# Qwen — logical provider over CrewAI's OpenAI-compatible transport
# ---------------------------------------------------------------------------

def test_detect_qwen_explicit():
    with patch.dict("os.environ", {"LLM_PROVIDER": "qwen"}, clear=False):
        assert _detect_provider() == "qwen"


def test_detect_qwen_from_official_api_key():
    env = {
        "DEEPSEEK_API_KEY": "",
        "DASHSCOPE_API_KEY": "sk-qwen",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "",
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "qwen"


def test_detect_qwen_before_anthropic_and_openai():
    """Stale fallback keys must not steal an explicitly configured Qwen deployment."""

    env = {
        "DASHSCOPE_API_KEY": "sk-qwen",
        "ANTHROPIC_API_KEY": "sk-ant",
        "OPENAI_API_KEY": "sk-openai",
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "qwen"


@pytest.mark.parametrize(
    ("base", "model"),
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", ""),
        ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", ""),
        ("https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", ""),
        ("", "qwen3.5-plus"),
    ],
)
def test_detect_legacy_qwen_from_openai_compatible_settings(base, model):
    env = {
        "DEEPSEEK_API_KEY": "",
        "DASHSCOPE_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "sk-legacy",
        "OPENAI_API_BASE": base,
        "OPENAI_MODEL_NAME": model,
    }
    with patch.dict("os.environ", env, clear=False):
        assert _detect_provider() == "qwen"


def test_qwen_without_a_model_fails_closed():
    """The regression this guards: an unset QWEN_MODEL silently ran qwen3.5-plus."""
    env = {"DASHSCOPE_API_KEY": "sk-qwen", "QWEN_MODEL": "", "QWEN_API_BASE": "", "OPENAI_MODEL_NAME": ""}
    with pytest.raises(RuntimeError, match="No model configured for qwen: set QWEN_MODEL"):
        _make_llm(env)


def test_qwen_default_contract_uses_official_endpoint_and_non_thinking_mode():
    kw = _make_llm(
        {
            "DASHSCOPE_API_KEY": "sk-qwen",
            "QWEN_MODEL": "qwen3.8-27b",
            "QWEN_API_BASE": "",
        }
    )
    assert kw["provider"] == "openai"
    assert kw["model"] == "qwen3.8-27b"
    assert kw["api_key"] == "sk-qwen"
    assert kw["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert kw["additional_params"] == {
        "extra_body": {"enable_thinking": False}
    }


def test_qwen_custom_endpoint_and_model_keep_the_json_contract():
    env = {
        "DASHSCOPE_API_KEY": "sk-qwen",
        "QWEN_MODEL": "qwen3.5-plus-2026-02-15",
        "QWEN_API_BASE": (
            "https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        ),
    }
    kw = _make_llm(env, json_mode=True, temperature=0.0)
    assert kw["model"] == "qwen3.5-plus-2026-02-15"
    assert kw["base_url"].startswith("https://workspace.cn-beijing.maas.aliyuncs.com")
    assert kw["additional_params"] == {
        "extra_body": {"enable_thinking": False}
    }
    assert kw["response_format"] == {"type": "json_object"}
    assert kw["temperature"] == 0.0


def test_qwen_byok_ignores_operator_endpoint_and_model():
    env = {
        "QWEN_API_BASE": "https://operator.invalid/v1",
        "QWEN_MODEL": "operator-model",
    }
    with patch.dict("os.environ", env, clear=False):
        with patch("academic_agent.llm_config.LLM") as mock_llm:
            mock_llm.return_value = MagicMock()
            create_llm(
                provider="qwen",
                api_key="guest-qwen",
                model="guest-model",
                json_mode=True,
                temperature=0.0,
            )
            kw = mock_llm.call_args.kwargs
    assert kw["provider"] == "openai"
    assert kw["api_key"] == "guest-qwen"
    assert kw["model"] == "guest-model"
    assert kw["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert kw["additional_params"] == {
        "extra_body": {"enable_thinking": False}
    }
    assert kw["response_format"] == {"type": "json_object"}
    assert kw["temperature"] == 0.0
    assert "operator" not in str(kw)


def test_qwen_extension_reaches_the_real_crewai_chat_request_body():
    """Pin the config-to-SDK seam, not merely our constructor dictionary.

    CrewAI expands additional_params into OpenAI SDK arguments. Putting
    enable_thinking directly at that level would make the SDK reject the paid
    request; Alibaba requires it under extra_body.
    """

    llm = create_llm(
        provider="qwen",
        api_key="not-a-real-key",
        model="qwen3.8-27b",
        json_mode=True,
        temperature=0.0,
    )
    params = llm._prepare_completion_params(
        [{"role": "user", "content": "offline request-body probe"}]
    )
    assert params["extra_body"] == {"enable_thinking": False}
    assert "enable_thinking" not in params
    assert params["response_format"] == {"type": "json_object"}
    assert params["temperature"] == 0.0


# ---------------------------------------------------------------------------
# create_llm — streaming crew nodes
# ---------------------------------------------------------------------------

def test_a_streaming_llm_streams_with_usage_and_a_per_chunk_timeout():
    """2026-11-09: three of nine production attempts hung on non-streaming
    requests (302, 312 and 160 s) and their retries returned in 27-95 s. A
    streamed completion keeps bytes flowing, so the SDK timeout becomes a
    per-chunk bound and a dead connection surfaces in 60 s, not 300. CrewAI
    1.14.7 asks for usage in the final chunk when stream is on, so accounting
    is unchanged. The wrapper stays the only retry owner: no hidden SDK retry
    may resend a stalled stream unrecorded."""
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat", WORKER_LLM_TIMEOUT_ENV: ""}
    kw = _make_llm(env, stream=True)
    assert kw["stream"] is True
    assert kw["timeout"] == 60.0
    assert kw["max_retries"] == 0


def test_the_stream_idle_timeout_wins_over_the_worker_window():
    """Inside an API worker the window env says 150; a streamed call must not
    wait 150 seconds between chunks before noticing the connection is dead."""
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat", WORKER_LLM_TIMEOUT_ENV: "150"}
    kw = _make_llm(env, stream=True)
    assert kw["timeout"] == 60.0
    assert kw["max_retries"] == 0


def test_a_non_streaming_llm_is_built_as_before():
    env = {"DEEPSEEK_API_KEY": "sk-ds", "DEEPSEEK_MODEL": "deepseek-chat", WORKER_LLM_TIMEOUT_ENV: ""}
    kw = _make_llm(env)
    assert "stream" not in kw
    assert "timeout" not in kw


@pytest.mark.parametrize("model", [
    "deepseek-v4.1-flash", "qwen3.8-max", "deepseek-v4-pro",
    "deepseek-v4.1-flash-1017", "qwen3.7-plus",
])
@pytest.mark.parametrize("stream,limit", [(True, 64_000), (False, 16_000)])
@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("operator_base", [None, "https://ws-offline.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"])
def test_model_studio_output_budget_reaches_the_sdk_request(
        monkeypatch, model, stream, limit, json_mode, operator_base):
    """#867: Model Studio must receive the budget, including for its DeepSeek models.

    The live omitted-budget request cut at 8,192 tokens. Inspect the HTTP body
    built by the real CrewAI provider and OpenAI SDK, including an operator's
    Singapore workspace route: constructor-only checks miss dropped budgets.
    The authentication reply is synthetic and every request is intercepted.
    """
    bodies = []
    base = operator_base or "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def answer(client, request, **options):
        bodies.append(json.loads(request.content))
        assert str(request.url) == f"{base}/chat/completions"
        return httpx.Response(401, request=request, json={
            "error": {"message": "offline budget test", "type": "authentication_error"}})

    monkeypatch.setattr(httpx.Client, "send", answer)
    if operator_base:
        monkeypatch.setenv("LLM_PROVIDER", "qwen")
        monkeypatch.setenv("DASHSCOPE_API_KEY", "made-up-key-never-sent")
        monkeypatch.setenv("QWEN_MODEL", model)
        monkeypatch.setenv("QWEN_API_BASE", operator_base)
        llm = create_llm(stream=stream, json_mode=json_mode)
    else:
        llm = create_llm(provider="qwen", api_key="made-up-key-never-sent", model=model,
                         stream=stream, json_mode=json_mode)
    with pytest.raises(Exception, match="offline budget test"):
        llm.call([{"role": "user", "content": "offline request-body probe"}])
    assert len(bodies) == 1
    body = bodies[0]
    assert body["model"] == model
    assert body["max_tokens"] == limit
    assert bool(body.get("stream")) is stream
    assert body["enable_thinking"] is False
    assert body.get("response_format") == ({"type": "json_object"} if json_mode else None)
    if stream:
        assert body["stream_options"]["include_usage"] is True
