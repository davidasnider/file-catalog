import logging
from src.core.config import config
from src.llm.provider import LLMProvider

logger = logging.getLogger(__name__)


def get_llm_provider(is_vision: bool = False, **kwargs) -> LLMProvider | str:
    """
    Returns an LLM provider instance based on global configuration.
    """
    provider_type = config.vision_provider if is_vision else config.llm_provider
    model_path = config.vision_model_path if is_vision else config.llm_model_path

    logger.info(
        f"LLM Factory: is_vision={is_vision}, provider={provider_type}, model={model_path}"
    )

    kwargs["is_vision"] = is_vision
    return _instantiate_provider(provider_type, model_path, **kwargs)


def get_asr_provider() -> LLMProvider | str:
    """Returns a provider for the speech-to-text model."""
    return _instantiate_provider(config.llm_provider, config.asr_model_path)


def get_document_provider() -> LLMProvider | str:
    """Returns a provider for the endpoint's document converter."""
    return _instantiate_provider(config.llm_provider, config.document_model_path)


def _instantiate_provider(
    provider_type: str, model_path: str, **kwargs
) -> LLMProvider | str:
    if provider_type == "openai":
        try:
            from src.llm.openai import OpenAIProvider

            return OpenAIProvider.get_provider(model_name=model_path, **kwargs)
        except ImportError:
            return "MISSING_LIBRARY"
        except Exception as e:
            logger.error(f"Failed to instantiate OpenAIProvider: {e}")
            return "PROVIDER_INIT_FAILED"
    else:
        logger.error(f"Unknown provider type: {provider_type}")
        return "UNKNOWN_PROVIDER"
