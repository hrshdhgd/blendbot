import json

import httpx
import pytest

from blendbot import llm


def validate_pair(data):
    if not isinstance(data, dict) or not isinstance(data.get("x"), int):
        raise ValueError("bad shape")
    return data


def returns(text):
    return lambda prompt: text


def raises(exc):
    def provider(prompt):
        raise exc

    return provider


# --- complete_json ------------------------------------------------------------


def test_valid_json_is_returned_parsed():
    assert llm.complete_json(returns('{"x": 1}'), "hi", validate_pair) == {"x": 1}


def test_json_inside_code_fences_is_accepted():
    text = '```json\n{"x": 2}\n```'
    assert llm.complete_json(returns(text), "hi", validate_pair) == {"x": 2}


@pytest.mark.parametrize(
    "text", ["not json at all", "", "[1, 2]", '{"x": "one"}', '{"y": 1}'], ids=str
)
def test_bad_output_returns_none(text):
    assert llm.complete_json(returns(text), "hi", validate_pair) is None


@pytest.mark.parametrize(
    "exc", [TimeoutError(), httpx.ConnectError("down"), llm.LLMError("429"), RuntimeError("boom")]
)
def test_provider_failures_return_none(exc):
    assert llm.complete_json(raises(exc), "hi", validate_pair) is None


def test_missing_provider_means_degraded_mode_and_returns_none():
    assert llm.complete_json(None, "hi", validate_pair) is None


def test_prompt_is_passed_to_the_provider_unchanged():
    seen = []

    def provider(prompt):
        seen.append(prompt)
        return '{"x": 1}'

    llm.complete_json(provider, "the prompt", validate_pair)
    assert seen == ["the prompt"]


# --- Groq provider (OpenAI-compatible) ---------------------------------------


def make_provider(handler, **kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return llm.GroqProvider(api_key="test-key", model="m", client=client, **kwargs)


def test_groq_request_shape_and_response_parsing():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"x": 3}'}}]})

    provider = make_provider(handler)
    assert provider("hello") == '{"x": 3}'
    assert captured["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert captured["body"]["model"] == "m"
    assert captured["body"]["messages"][-1] == {"role": "user", "content": "hello"}
    assert captured["body"]["response_format"] == {"type": "json_object"}


def test_groq_http_errors_become_llm_errors():
    provider = make_provider(lambda r: httpx.Response(429, json={"error": "rate limited"}))
    with pytest.raises(llm.LLMError):
        provider("hello")


def test_groq_http_failures_are_logged_with_status_and_model_but_never_the_key(caplog):
    import logging

    provider = make_provider(lambda r: httpx.Response(404, json={"error": "model_not_found"}))
    with caplog.at_level(logging.WARNING, logger="blendbot.llm"):
        with pytest.raises(llm.LLMError):
            provider("hello")
    text = caplog.text
    assert "404" in text and provider.model in text
    assert provider.api_key not in text


def test_groq_malformed_response_becomes_llm_error():
    provider = make_provider(lambda r: httpx.Response(200, json={"unexpected": True}))
    with pytest.raises(llm.LLMError):
        provider("hello")


def test_end_to_end_with_failing_groq_degrades_to_none():
    provider = make_provider(lambda r: httpx.Response(500))
    assert llm.complete_json(provider, "hi", validate_pair) is None


# --- provider_from_env ---------------------------------------------------------


def test_no_api_key_means_no_provider():
    assert llm.provider_from_env({}) is None
    assert llm.provider_from_env({"GROQ_API_KEY": ""}) is None


def test_api_key_builds_a_groq_provider_with_configurable_model():
    p = llm.provider_from_env({"GROQ_API_KEY": "k", "BLENDBOT_LLM_MODEL": "some-model"})
    assert isinstance(p, llm.GroqProvider)
    assert p.model == "some-model"
