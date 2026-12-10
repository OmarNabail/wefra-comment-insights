"""Load the classification prompt (PROMPT_FILE) and compute its version.

The version is a fingerprint of the file's content, so it can't be forgotten:
any edit to the prompt gives a new version, and results classified with an
older version can be found and re-done on purpose.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from pipeline.config import ConfigError
from pipeline.labels import load_labels

VERSION_LENGTH = 12  # characters of the SHA-256 fingerprint; plenty to tell versions apart


@dataclass(frozen=True)
class Prompt:
    text: str
    version: str  # e.g. "classify_comments@3f9a1c0b2d4e"


def load_prompt(path: Path) -> Prompt:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Prompt file {path} is missing.") from None

    # The prompt must define every label the database accepts (labels.json),
    # otherwise the AI is asked for labels it was never told about.
    labels = load_labels()
    defined = set(re.findall(r"`([a-z_]+)`", text))
    missing = [label for label in (*labels.topics, *labels.sentiments) if label not in defined]
    if missing:
        raise ConfigError(f"Prompt file {path.name} does not define the labels: {', '.join(missing)}.")

    fingerprint = hashlib.sha256(text.encode("utf-8")).hexdigest()[:VERSION_LENGTH]
    return Prompt(text=text, version=f"{path.stem}@{fingerprint}")
