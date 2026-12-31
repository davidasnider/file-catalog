"""Tests for OpenAIProvider._prepare_chat_kwargs and response_format handling.

These branches decide how reasoning models are called (o1/o3 get
reasoning_effort and max_completion_tokens, local servers get a 'thinking'
flag in extra_body) and keep arbitrary plugin kwargs from reaching the OpenAI
client, which would raise TypeError and fail the task.
"""

from unittest.mock import AsyncMock, patch

import pytest

from src.llm.openai import OpenAIProvider


@pytest.fixture
def provider():
    with patch("src.llm.openai.AsyncOpenAI"):
        yield OpenAIProvider(model_name="test-model")


def test_plain_kwargs_pass_through(provider):
    result = provider._prepare_chat_kwargs({"max_tokens": 512, "temperature": 0.3})
    assert result == {"max_tokens": 512, "temperature": 0.3}


def test_thinking_on_plain_model_uses_extra_body(provider):
    result = provider._prepare_chat_kwargs(
        {"max_tokens": 512, "temperature": 0.3, "enable_thinking": True}
    )
    assert result == {
        "max_tokens": 512,
        "temperature": 0.3,
        "extra_body": {"thinking": True},
    }


@pytest.mark.parametrize("model_name", ["o1", "o3", "o1-mini", "o3-2024"])
def test_thinking_on_reasoning_model(model_name):
    with patch("src.llm.openai.AsyncOpenAI"):
        provider = OpenAIProvider(model_name=model_name)
    result = provider._prepare_chat_kwargs(
        {"max_tokens": 512, "temperature": 0.3, "enable_thinking": True}
    )
    assert result == {
        "reasoning_effort": "high",
        "max_completion_tokens": 512,
    }


def test_reasoning_model_without_max_tokens(provider):
    with patch("src.llm.openai.AsyncOpenAI"):
        provider = OpenAIProvider(model_name="o1-preview")
    result = provider._prepare_chat_kwargs({"enable_thinking": True})
    assert result == {"reasoning_effort": "high"}


def test_none_values_are_omitted(provider):
    result = provider._prepare_chat_kwargs({"max_tokens": None, "temperature": None})
    assert result == {}


def test_unknown_kwargs_are_dropped_and_whitelisted_kept(provider):
    result = provider._prepare_chat_kwargs(
        {"top_p": 0.9, "seed": 7, "custom_plugin_flag": True}
    )
    assert result == {"top_p": 0.9, "seed": 7}


def test_response_format_is_not_passed_to_chat_kwargs(provider):
    result = provider._prepare_chat_kwargs({"response_format": {"type": "json_object"}})
    assert result == {}


def test_kwargs_hash_is_order_insensitive():
    a = OpenAIProvider._get_kwargs_hash({"max_tokens": 1, "temperature": 2})
    b = OpenAIProvider._get_kwargs_hash({"temperature": 2, "max_tokens": 1})
    assert a == b and a != OpenAIProvider._get_kwargs_hash({"max_tokens": 2})


def test_empty_kwargs_hash_is_default():
    assert OpenAIProvider._get_kwargs_hash({}) == "default"


@pytest.mark.parametrize(
    "rf, expected",
    [
        ("json", {"type": "json_object"}),
        ({"type": "json_schema", "schema": {"a": 1}}, {"type": "json_object"}),
        (None, None),
    ],
)
@pytest.mark.asyncio
async def test_generate_response_format(rf, expected):
    with patch("src.llm.openai.AsyncOpenAI") as mock_openai_class:
        create = AsyncMock()
        mock_openai_class.return_value.chat.completions.create = create
        create.return_value.choices[0].message.content = " ok "

        provider = OpenAIProvider(model_name="test-model")
        kwargs = {"response_format": rf} if rf is not None else {}
        assert await provider.generate("hi", **kwargs) == "ok"

        call = create.call_args.kwargs
        assert call["response_format"] == expected


@pytest.mark.asyncio
async def test_generate_returns_empty_string_for_missing_content():
    with patch("src.llm.openai.AsyncOpenAI") as mock_openai_class:
        create = AsyncMock()
        mock_openai_class.return_value.chat.completions.create = create
        create.return_value.choices[0].message.content = None

        provider = OpenAIProvider(model_name="test-model")
        assert await provider.generate("hi") == ""
