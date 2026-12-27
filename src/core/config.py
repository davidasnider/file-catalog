from pydantic import AliasChoices, Field, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # LLM Provider configuration
    llm_provider: str = "openai"
    vision_provider: str = "openai"
    openai_base_url: str = "http://127.0.0.1:8000/v1"
    # OMLX_API_KEY wins so that a key exported in the shell beats an old one in .env.
    openai_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OMLX_API_KEY", "OPENAI_API_KEY"),
    )
    # Model names as served by the OpenAI-compatible endpoint (e.g. an oMLX alias).
    llm_model_path: str = "qwen-default"
    vision_model_path: str = "qwen-default"
    asr_model_path: str = "asr-default"
    document_model_path: str = "MarkItDown"
    vision_max_pixels: PositiveInt = Field(
        default=1048576,
        gt=0,
        description="Maximum total pixels for vision model inputs to prevent OOM.",
    )

    # Infrastructure & Reliability
    max_concurrent: int = 4
    ingest_batch_size: int = 100
    max_retries: int = 3
    log_format: str = "standard"  # "standard" or "json"
    concurrency_limit_ratio: float = 0.5
    judge_enabled: bool = False
    openai_context_window: int = Field(
        default=237_568,
        gt=0,
        description="Context window of the text model. Must match the server's limit.",
    )
    deep_summary_chunk_chars: int = Field(
        default=200_000,
        gt=0,
        description="Longest text that DeepSummarizer sends in one request.",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


# Global settings instance
config = Settings()


def update_config_from_cli(**kwargs):
    """Update settings based on CLI arguments"""
    for key, value in kwargs.items():
        if value is not None and hasattr(config, key):
            setattr(config, key, value)
