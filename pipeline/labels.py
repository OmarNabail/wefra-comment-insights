"""Allowed classification labels, read from config/labels.json."""

from dataclasses import dataclass

from pipeline.config import ConfigError, load_json_config


@dataclass(frozen=True)
class Labels:
    topics: tuple[str, ...]
    sentiments: tuple[str, ...]


def _label_list(data: dict, key: str) -> tuple[str, ...]:
    values = data.get(key)
    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v for v in values):
        raise ConfigError(f'config/labels.json: "{key}" must be a non-empty list of names.')
    return tuple(values)


def load_labels() -> Labels:
    data = load_json_config("labels.json")
    return Labels(topics=_label_list(data, "topics"), sentiments=_label_list(data, "sentiments"))
