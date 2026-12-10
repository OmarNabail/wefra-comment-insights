"""Pick the LLM provider named in the settings."""

from pipeline.config import ConfigError, Settings
from pipeline.llm.base import LLMProvider
from pipeline.prompt import Prompt


def get_provider(settings: Settings, prompt: Prompt) -> LLMProvider:
    if settings.llm_provider == "mock":
        from pipeline.llm.mock_provider import MockProvider

        return MockProvider()
    if settings.llm_provider == "gemini":
        from pipeline.llm.gemini_provider import GeminiProvider

        return GeminiProvider(settings, prompt)
    raise ConfigError(f"Unknown LLM provider {settings.llm_provider!r}.")
