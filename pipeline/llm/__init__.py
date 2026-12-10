"""Pick the LLM provider named in the settings."""

from pipeline.config import ConfigError, Settings
from pipeline.llm.base import LLMProvider


def get_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "mock":
        from pipeline.llm.mock_provider import MockProvider

        return MockProvider()
    if settings.llm_provider == "gemini":
        raise ConfigError("The Gemini provider is not built yet (step 12). Use --provider mock.")
    raise ConfigError(f"Unknown LLM provider {settings.llm_provider!r}.")
