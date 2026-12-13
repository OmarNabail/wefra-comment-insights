"""All settings come from the environment (.env). The code has no hidden defaults.

A missing or invalid setting stops the program with a message naming it,
so a fresh clone fails loudly instead of running with a wrong value.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


class ConfigError(Exception):
    """A setting or config file is missing or invalid."""


def load_json_config(filename: str) -> dict:
    """Read a data file from config/ (lists and rules that are not secrets)."""
    path = CONFIG_DIR / filename
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Config file config/{filename} is missing.") from None
    except json.JSONDecodeError as err:
        raise ConfigError(f"Config file config/{filename} is not valid JSON: {err}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"Config file config/{filename} must contain a JSON object.")
    return data


PROVIDERS = ("gemini", "mock")


def _get(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Missing setting {name}. Copy .env.example to .env and fill it in.")
    return value


def _get_int(name: str) -> int:
    raw = _get(name)
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"Setting {name} must be a whole number, got {raw!r}.") from None
    if value <= 0:
        raise ConfigError(f"Setting {name} must be greater than 0, got {value}.")
    return value


def _project_path(name: str) -> Path:
    """A path setting; relative paths are relative to the project folder."""
    path = Path(_get(name))
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    database_url: str
    llm_provider: str
    llm_batch_size: int
    llm_rpm: int
    llm_max_retries: int
    llm_timeout_seconds: int
    output_dir: Path
    prompt_file: Path
    gemini_api_key: str | None
    gemini_model: str | None

    def describe(self) -> str:
        """Human-readable summary; never prints the API key itself."""
        key = "set" if self.gemini_api_key else "not set"
        db = self.database_url.split("@")[-1]  # hide user:password
        return (
            f"database: {db}\n"
            f"llm: {self.llm_provider} (model: {self.gemini_model or '-'}, key: {key}, "
            f"batch: {self.llm_batch_size}, rpm: {self.llm_rpm}, retries: {self.llm_max_retries}, "
            f"timeout: {self.llm_timeout_seconds}s)\n"
            f"prompt: {self.prompt_file.name}\n"
            f"output: {self.output_dir}"
        )


def load_settings(provider_override: str | None = None) -> Settings:
    """Read .env from the project root, then validate every setting."""
    load_dotenv(PROJECT_ROOT / ".env")

    provider = (provider_override or _get("LLM_PROVIDER")).lower()
    if provider not in PROVIDERS:
        raise ConfigError(f"LLM_PROVIDER must be one of {PROVIDERS}, got {provider!r}.")

    api_key = os.environ.get("GEMINI_API_KEY", "").strip() or None
    model = os.environ.get("GEMINI_MODEL", "").strip() or None
    if provider == "gemini":
        api_key = _get("GEMINI_API_KEY")
        model = _get("GEMINI_MODEL")

    output_dir = _project_path("OUTPUT_DIR")
    prompt_file = _project_path("PROMPT_FILE")
    if not prompt_file.is_file():
        raise ConfigError(f"PROMPT_FILE points to {prompt_file}, which does not exist.")

    return Settings(
        database_url=_get("DATABASE_URL"),
        llm_provider=provider,
        llm_batch_size=_get_int("LLM_BATCH_SIZE"),
        llm_rpm=_get_int("LLM_RPM"),
        llm_max_retries=_get_int("LLM_MAX_RETRIES"),
        llm_timeout_seconds=_get_int("LLM_TIMEOUT_SECONDS"),
        output_dir=output_dir,
        prompt_file=prompt_file,
        gemini_api_key=api_key,
        gemini_model=model,
    )


@dataclass(frozen=True)
class WatchSettings:
    """Only needed by watch.py."""

    folder: Path
    interval_seconds: int
    retry_minutes: int


def load_watch_settings() -> WatchSettings:
    load_dotenv(PROJECT_ROOT / ".env")
    folder = _project_path("WATCH_DIR")
    if not folder.is_dir():
        raise ConfigError(f"WATCH_DIR points to {folder}, which is not a folder.")
    return WatchSettings(folder, _get_int("WATCH_INTERVAL_SECONDS"), _get_int("WATCH_RETRY_MINUTES"))
