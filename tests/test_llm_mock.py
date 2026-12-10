from dataclasses import replace

import pandas as pd
import pytest

from pipeline.config import PROJECT_ROOT, ConfigError, Settings
from pipeline.labels import load_labels
from pipeline.llm import get_provider
from pipeline.llm.base import CommentInput, LLMProvider
from pipeline.llm.mock_provider import MockProvider, mock_keywords

SETTINGS = Settings(
    database_url="postgresql+psycopg://u:p@h/db", llm_provider="mock", llm_batch_size=100,
    llm_rpm=5, output_dir=PROJECT_ROOT / "output",
    prompt_file=PROJECT_ROOT / "prompts/classify_comments.md", gemini_api_key=None, gemini_model=None,
)


def classify(text: str):
    [result] = MockProvider().classify_batch([CommentInput("CM000001", text, "Calmeryn Night")])
    return result


@pytest.mark.parametrize(
    "text, topic, sentiment, flag",
    [
        ("Hmm got a terrible headache after taking Calmeryn", "side_effect", "negative", True),
        ("Earn 500€ a day from home 👉 bit.ly/fast-cash-39", "spam", "neutral", False),
        ("Why is it so expensive?? 16.90€ for a small pack", "price_availability", "negative", False),
        ("Also kauen oder ganz schlucken?", "usage_question", "neutral", False),
        ("Wow. Took one yesterday and slept like a baby", "effect", "positive", False),
        ("Schönes Video", "other", "positive", False),
    ],
)
def test_mock_examples(text, topic, sentiment, flag):
    result = classify(text)
    assert (result.topic, result.sentiment, result.side_effect_flag) == (topic, sentiment, flag)
    assert result.reason.startswith("mock:")


def test_flag_lists_the_matched_term():
    assert classify("mir ist schwindelig").side_effect_terms == ["schwindel"]
    assert classify("love it").side_effect_terms == []


def test_every_real_comment_gets_valid_labels():
    labels = load_labels()
    texts = pd.concat(
        pd.read_csv(PROJECT_ROOT / f"data/{d}/comments.csv", dtype=str, keep_default_na=False)
        for d in ("delivery_1", "delivery_2")
    )["comment_text"]
    comments = [CommentInput(f"CM{i:06d}", t, None) for i, t in enumerate(texts)]
    results = MockProvider().classify_batch(comments)
    assert [r.comment_id for r in results] == [c.comment_id for c in comments]
    for r in results:
        assert r.topic in labels.topics and r.sentiment in labels.sentiments
        assert r.side_effect_flag == (r.topic == "side_effect")
    assert {r.topic for r in results} == set(labels.topics)  # every topic is reachable


def test_get_provider_returns_mock():
    provider = get_provider(SETTINGS)
    assert isinstance(provider, LLMProvider)
    assert (provider.name, provider.model) == ("mock", "mock-keywords")


def test_gemini_not_available_yet():
    with pytest.raises(ConfigError, match="step 12"):
        get_provider(replace(SETTINGS, llm_provider="gemini"))


def test_unknown_topic_in_keywords_is_rejected(monkeypatch):
    mock_keywords.cache_clear()
    monkeypatch.setattr(
        "pipeline.llm.mock_provider.load_json_config",
        lambda name: {"topic_keywords": [["weather", ["rain"]]],
                      "negative_keywords": [], "positive_keywords": []},
    )
    with pytest.raises(ConfigError, match="unknown topic 'weather'"):
        mock_keywords()
    mock_keywords.cache_clear()
