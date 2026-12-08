"""Allowed classification labels, read from config/labels.json."""

import json
from dataclasses import dataclass

from pipeline.config import PROJECT_ROOT

LABELS_FILE = PROJECT_ROOT / "config" / "labels.json"


@dataclass(frozen=True)
class Labels:
    topics: tuple[str, ...]
    sentiments: tuple[str, ...]


def load_labels() -> Labels:
    data = json.loads(LABELS_FILE.read_text(encoding="utf-8"))
    return Labels(topics=tuple(data["topics"]), sentiments=tuple(data["sentiments"]))
