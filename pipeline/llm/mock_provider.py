"""A keyword-based stand-in for the AI: no API key, no quota, same answers every time.

Used by the tests and by anyone running the pipeline without a Gemini key
(LLM_PROVIDER=mock or --provider mock). Its quality is not the point; it only
has to give valid answers in the same shape as the real AI.
"""

from functools import lru_cache

from pipeline.config import ConfigError, load_json_config
from pipeline.labels import load_labels
from pipeline.llm.base import CommentInput, LLMProvider, LLMResult


@lru_cache(maxsize=1)
def mock_keywords() -> dict:
    cfg = load_json_config("mock_keywords.json")
    labels = load_labels()
    topics = cfg.get("topic_keywords")
    if not isinstance(topics, list) or not all(
        isinstance(t, list) and len(t) == 2 and isinstance(t[1], list) for t in topics
    ):
        raise ConfigError("config/mock_keywords.json: 'topic_keywords' must be a list of [topic, [words]].")
    for topic, _ in topics:
        if topic not in labels.topics:
            raise ConfigError(f"config/mock_keywords.json: unknown topic {topic!r} (see labels.json).")
    for key in ("negative_keywords", "positive_keywords"):
        if not isinstance(cfg.get(key), list):
            raise ConfigError(f"config/mock_keywords.json: '{key}' must be a list.")
    for needed in ("other", "side_effect"):
        if needed not in labels.topics:
            raise ConfigError(f"labels.json must contain the topic {needed!r}.")
    for needed in ("positive", "neutral", "negative"):
        if needed not in labels.sentiments:
            raise ConfigError(f"labels.json must contain the sentiment {needed!r}.")
    return cfg


def _first_match(text: str, words: list[str]) -> str | None:
    return next((w for w in words if w.lower() in text), None)


class MockProvider(LLMProvider):
    name = "mock"
    model = "mock-keywords"

    def __init__(self) -> None:
        self.cfg = mock_keywords()

    def classify_one(self, comment: CommentInput) -> LLMResult:
        text = comment.text.lower()
        topic, matched = "other", None
        for candidate, words in self.cfg["topic_keywords"]:
            matched = _first_match(text, words)
            if matched:
                topic = candidate
                break

        flag = topic == "side_effect"
        if flag or _first_match(text, self.cfg["negative_keywords"]):
            sentiment = "negative"
        elif _first_match(text, self.cfg["positive_keywords"]):
            sentiment = "positive"
        else:
            sentiment = "neutral"

        reason = f"mock: matched {matched!r}" if matched else "mock: no keyword matched"
        return LLMResult(
            comment_id=comment.comment_id,
            topic=topic,
            sentiment=sentiment,
            side_effect_flag=flag,
            reason=reason,
            side_effect_terms=[matched] if flag else [],
        )

    def classify_batch(self, comments: list[CommentInput]) -> list[LLMResult]:
        return [self.classify_one(c) for c in comments]
