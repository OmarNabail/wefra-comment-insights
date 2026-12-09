"""Allowed classification labels, read from config/labels.json."""

from dataclasses import dataclass

from pipeline.config import load_json_config


@dataclass(frozen=True)
class Labels:
    topics: tuple[str, ...]
    sentiments: tuple[str, ...]


def load_labels() -> Labels:
    data = load_json_config("labels.json")
    return Labels(topics=tuple(data["topics"]), sentiments=tuple(data["sentiments"]))
