"""Gemini provider against a fake Gemini client: no network, no quota used."""

import json
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors

from pipeline.config import PROJECT_ROOT, Settings
from pipeline.llm import get_provider
from pipeline.llm.base import CommentInput, ProviderError, ProviderSetupError, QuotaExhausted
from pipeline.llm.gemini_provider import GeminiProvider
from pipeline.prompt import load_prompt

SETTINGS = Settings(
    database_url="postgresql+psycopg://u:p@h/db", llm_provider="gemini", llm_batch_size=250,
    llm_rpm=10, llm_max_retries=2, llm_timeout_seconds=120, output_dir=PROJECT_ROOT / "output",
    prompt_file=PROJECT_ROOT / "prompts/classify_comments.md",
    gemini_api_key="test-key", gemini_model="gemini-test",
)
PROMPT = load_prompt(SETTINGS.prompt_file)
COMMENTS = [
    CommentInput("CM000001", "got a headache from it", "Calmeryn Night: Sleep aid, Tablets"),
    CommentInput("CM000002", "nice video", None),
]


def answer(*items, finish="STOP", text=None):
    return SimpleNamespace(
        text=json.dumps(list(items)) if text is None else text,
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))],
    )


def item(cid, topic="other", sentiment="neutral", flag=False, terms=()):
    return {"id": cid, "reason": "because", "side_effect_terms": list(terms),
            "side_effect_flag": flag, "topic": topic, "sentiment": sentiment}


def rate_limited(per="Minute", delay="7s"):
    details = [{"violations": [{"quotaId": f"GenerateRequestsPer{per}PerProjectPerModel-FreeTier"}]}]
    if delay:
        details.append({"retryDelay": delay})
    return errors.ClientError(429, {"error": {"code": 429, "message": "Quota exceeded",
                                              "status": "RESOURCE_EXHAUSTED", "details": details}})


class FakeClient:
    """Returns (or raises) the scripted answers in order and records each request."""

    def __init__(self, *script):
        self.script, self.requests = list(script), []
        self.models = self

    def generate_content(self, model, contents, config):
        self.requests.append({"model": model, "contents": json.loads(contents), "config": config})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class FakeTime:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 2))
        self.now += seconds

    def clock(self):
        return self.now


def provider(*script, settings=SETTINGS):
    t = FakeTime()
    p = GeminiProvider(settings, PROMPT, client=FakeClient(*script), sleep=t.sleep, clock=t.clock)
    return p, t


def test_sends_batch_with_product_and_parses_results():
    p, _ = provider(answer(item("CM000001", "side_effect", "negative", True, ["Headache "]),
                           item("CM000002", "other", "positive")))
    results = p.classify_batch(COMMENTS)
    sent = p.client.requests[0]
    assert sent["model"] == "gemini-test"
    assert sent["contents"] == [
        {"id": "CM000001", "product": "Calmeryn Night: Sleep aid, Tablets", "text": "got a headache from it"},
        {"id": "CM000002", "product": "unknown", "text": "nice video"},
    ]
    assert sent["config"].system_instruction == PROMPT.text
    assert sent["config"].response_mime_type == "application/json"
    assert [(r.comment_id, r.topic, r.side_effect_flag) for r in results] == [
        ("CM000001", "side_effect", True), ("CM000002", "other", False)]
    assert results[0].side_effect_terms == ["headache"]


def test_invalid_unknown_and_repeated_results_are_dropped():
    p, _ = provider(answer(
        item("CM000001", topic="weather"),   # not a valid topic
        item("CM999999"),                    # never sent
        item("CM000002"), item("CM000002", "spam"),  # second answer for the same id
    ))
    results = p.classify_batch(COMMENTS)
    assert [(r.comment_id, r.topic) for r in results] == [("CM000002", "other")]


def test_not_json_is_a_provider_error():
    p, _ = provider(answer(text="Sorry, I can't help with that."))
    with pytest.raises(ProviderError, match="valid JSON"):
        p.classify_batch(COMMENTS)


def test_cut_off_answer_is_a_provider_error():
    p, _ = provider(answer(text='[{"id": "CM0', finish="MAX_TOKENS"))
    with pytest.raises(ProviderError, match="cut off"):
        p.classify_batch(COMMENTS)


def test_per_minute_limit_waits_as_long_as_google_asks_then_succeeds():
    p, t = provider(rate_limited(delay="7s"), answer(item("CM000001"), item("CM000002")))
    assert len(p.classify_batch(COMMENTS)) == 2
    assert 7.0 in t.sleeps
    assert p.requests_sent == 2


def test_daily_quota_stops_immediately_without_retrying():
    p, _ = provider(rate_limited(per="Day"))
    with pytest.raises(QuotaExhausted):
        p.classify_batch(COMMENTS)
    assert p.requests_sent == 1


def test_server_and_network_errors_are_retried_then_give_up():
    server_error = errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})
    p, t = provider(server_error, httpx.ReadTimeout("slow"), server_error)
    with pytest.raises(ProviderError, match="after 3 attempts"):
        p.classify_batch(COMMENTS)
    assert t.sleeps == [6.0, 12.0]  # no delay from Google: 60/RPM, doubling
    assert p.retries == ["503 UNAVAILABLE, retried after 6s", "network: ReadTimeout('slow'), retried after 12s"]


def test_bad_key_or_model_is_not_retried():
    bad_key = errors.ClientError(403, {"error": {"code": 403, "message": "API key not valid", "status": "PERMISSION_DENIED"}})
    p, _ = provider(bad_key)
    with pytest.raises(ProviderSetupError, match="API key not valid"):
        p.classify_batch(COMMENTS)
    assert p.requests_sent == 1


def test_requests_are_spaced_to_the_rpm_limit():
    ok = answer(item("CM000001"), item("CM000002"))
    p, t = provider(ok, ok, ok)
    for _ in range(3):
        p.classify_batch(COMMENTS)
    assert t.sleeps == [6.0, 6.0]  # 10 per minute = one every 6 seconds


def test_get_provider_builds_gemini_without_calling_it():
    p = get_provider(SETTINGS, PROMPT)
    assert isinstance(p, GeminiProvider)
    assert (p.name, p.model) == ("gemini", "gemini-test")
    assert p.requests_sent == 0


def test_schema_only_allows_configured_labels():
    p, _ = provider(answer(item("CM000001", sentiment="furious")))
    assert p.classify_batch(COMMENTS[:1]) == []
    p, _ = provider(answer(item("CM000001", sentiment="negative")))
    assert p.classify_batch(COMMENTS[:1])[0].sentiment == "negative"
