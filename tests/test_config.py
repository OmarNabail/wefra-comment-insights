import pytest

from pipeline import config
from pipeline.config import ConfigError, load_settings

VALID = {
    "DATABASE_URL": "postgresql+psycopg://u:secret@db:5432/x",
    "LLM_PROVIDER": "mock",
    "LLM_BATCH_SIZE": "100",
    "LLM_RPM": "5",
    "LLM_MAX_RETRIES": "3",
    "LLM_TIMEOUT_SECONDS": "120",
    "OUTPUT_DIR": "output",
    "PROMPT_FILE": "prompts/classify_comments.md",
    "GEMINI_API_KEY": "",
    "GEMINI_MODEL": "",
}


@pytest.fixture
def env(monkeypatch):
    """Use only the values set in the test, never the developer's real .env."""
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)
    for name, value in VALID.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_valid_settings_load(env):
    s = load_settings()
    assert s.llm_provider == "mock"
    assert s.llm_batch_size == 100
    assert s.output_dir.is_absolute()


@pytest.mark.parametrize("name", ["DATABASE_URL", "LLM_PROVIDER", "LLM_BATCH_SIZE", "LLM_RPM", "LLM_MAX_RETRIES", "LLM_TIMEOUT_SECONDS", "OUTPUT_DIR", "PROMPT_FILE"])
def test_missing_setting_names_it(env, name):
    env.delenv(name)
    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize("bad", ["abc", "0", "-3"])
def test_batch_size_must_be_positive_int(env, bad):
    env.setenv("LLM_BATCH_SIZE", bad)
    with pytest.raises(ConfigError, match="LLM_BATCH_SIZE"):
        load_settings()


def test_unknown_provider_rejected(env):
    env.setenv("LLM_PROVIDER", "chatgpt")
    with pytest.raises(ConfigError, match="LLM_PROVIDER"):
        load_settings()


def test_gemini_requires_key_and_model(env):
    env.setenv("LLM_PROVIDER", "gemini")
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_settings()
    env.setenv("GEMINI_API_KEY", "k")
    with pytest.raises(ConfigError, match="GEMINI_MODEL"):
        load_settings()


def test_provider_override_beats_env(env):
    env.setenv("LLM_PROVIDER", "gemini")  # would fail without a key
    assert load_settings(provider_override="mock").llm_provider == "mock"


def test_describe_hides_secrets(env):
    env.setenv("LLM_PROVIDER", "gemini")
    env.setenv("GEMINI_API_KEY", "super-secret-key")
    env.setenv("GEMINI_MODEL", "some-model")
    text = load_settings().describe()
    assert "super-secret-key" not in text
    assert "secret@" not in text


def test_missing_prompt_file_is_reported(env):
    env.setenv("PROMPT_FILE", "prompts/does_not_exist.md")
    with pytest.raises(ConfigError, match="PROMPT_FILE"):
        load_settings()
