import os

import pytest
from src.core.config import Settings, update_config_from_cli, config


@pytest.fixture
def clean_env(monkeypatch):
    """Ensure environment variables don't interfere with defaults."""
    # We clear known keys to ensure we get defaults
    keys_to_clear = [
        k
        for k in os.environ.keys()
        if k.upper()
        in [
            "LLM_PROVIDER",
            "VISION_PROVIDER",
            "VISION_MAX_PIXELS",
            "MAX_CONCURRENT",
            "LLM_MODEL_PATH",
            "VISION_MODEL_PATH",
            "OPENAI_API_KEY",
            "OMLX_API_KEY",
            "ASR_MODEL_PATH",
        ]
    ]
    for key in keys_to_clear:
        monkeypatch.delenv(key, raising=False)


def test_settings_defaults(clean_env):
    # To avoid relying on env_file logic mutating monkeypatch dict
    # we just pass _env_file=None
    settings = Settings(_env_file=None)
    assert settings.llm_provider == "openai"
    assert settings.vision_provider == "openai"
    assert settings.vision_max_pixels == 1048576
    assert settings.openai_api_key is None


def test_omlx_key_in_shell_beats_openai_key_in_env_file(
    clean_env, monkeypatch, tmp_path
):
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=old\n")

    def loaded_key():
        return Settings(_env_file=env_file).openai_api_key

    assert loaded_key() == "old"

    monkeypatch.setenv("OMLX_API_KEY", "new")
    assert loaded_key() == "new"


def test_update_config_from_cli():
    # Instead of global modification, mock the attributes on config
    original_provider = config.llm_provider
    original_max_concurrent = config.max_concurrent

    try:
        # Test valid update
        update_config_from_cli(llm_provider="test_provider", max_concurrent=10)
        assert config.llm_provider == "test_provider"
        assert config.max_concurrent == 10

        # Test None value is ignored
        update_config_from_cli(llm_provider=None)
        assert config.llm_provider == "test_provider"

        # Test invalid attribute is ignored by the utility function
        update_config_from_cli(non_existent_key="some_value")
        assert not hasattr(config, "non_existent_key")

    finally:
        # Restore manually since we need to mutate the actual global instance to test the logic
        config.llm_provider = original_provider
        config.max_concurrent = original_max_concurrent
