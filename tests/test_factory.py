import pytest
from unittest.mock import patch
from src.llm.factory import get_asr_provider, get_llm_provider
from src.core.config import config


@pytest.fixture(autouse=True)
def clear_provider_cache():
    """Clear the provider cache before and after each test to ensure isolation."""
    from src.llm.openai import OpenAIProvider

    OpenAIProvider.clear_cache()
    yield
    OpenAIProvider.clear_cache()


def test_get_llm_provider_openai(monkeypatch):
    monkeypatch.setattr(config, "llm_provider", "openai")
    with patch("src.llm.openai.OpenAIProvider.get_provider") as mock_openai:
        get_llm_provider(is_vision=False)
        mock_openai.assert_called_once()


def test_get_llm_provider_init_failure(monkeypatch):
    monkeypatch.setattr(config, "llm_provider", "openai")
    with patch(
        "src.llm.openai.OpenAIProvider.get_provider", side_effect=Exception("boom")
    ):
        assert get_llm_provider(is_vision=False) == "PROVIDER_INIT_FAILED"


@pytest.mark.parametrize("provider", ["mlx", "gemini"])
def test_removed_providers_are_unknown(monkeypatch, provider):
    monkeypatch.setattr(config, "llm_provider", provider)
    assert get_llm_provider(is_vision=False) == "UNKNOWN_PROVIDER"


def test_get_asr_provider_uses_asr_model():
    with patch("src.llm.openai.OpenAIProvider.get_provider") as mock_openai:
        get_asr_provider()
        mock_openai.assert_called_once_with(model_name=config.asr_model_path)
