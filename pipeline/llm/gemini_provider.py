"""Google Gemini provider (free tier via AI Studio).

- One request per batch: the comments go in as a JSON list, the prompt file is
  the system instruction.
- Structured output: Gemini must answer with JSON matching RESULT_SCHEMA, whose
  topic and sentiment are restricted to the labels in labels.json.
- Pacing: at most LLM_RPM requests per minute. "Too many requests" and server
  errors are retried up to LLM_MAX_RETRIES times, waiting as long as Google asks.
- The daily quota is never retried: QuotaExhausted tells the caller to stop for
  today; unclassified comments are picked up by the next run.
- Answers are checked: results with an unknown or repeated id or an invalid label
  are dropped, so the caller sees them as missing and retries them together.
"""

import enum
import json
import re
import time
from collections.abc import Callable

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError, create_model

from pipeline.config import Settings
from pipeline.labels import load_labels
from pipeline.llm.base import (
    CommentInput,
    LLMProvider,
    LLMResult,
    ProviderError,
    ProviderSetupError,
    QuotaExhausted,
)
from pipeline.prompt import Prompt

UNKNOWN_PRODUCT = "unknown"


def _result_schema() -> type[BaseModel]:
    labels = load_labels()
    topic = enum.Enum("Topic", {t: t for t in labels.topics}, type=str)
    sentiment = enum.Enum("Sentiment", {s: s for s in labels.sentiments}, type=str)
    # Gemini fills the fields in this order: the reason and the reactions come
    # before the decision, so the model looks for a side effect before labelling.
    return create_model(
        "CommentResult",
        id=(str, ...),
        reason=(str, ...),
        side_effect_terms=(list[str], ...),
        side_effect_flag=(bool, ...),
        topic=(topic, ...),
        sentiment=(sentiment, ...),
    )


RESULT_SCHEMA = _result_schema()


def _is_daily_quota(err: errors.APIError) -> bool:
    """Google names the exhausted quota, e.g. 'GenerateRequestsPerDayPerProjectPerModel-FreeTier'."""
    return "PerDay" in json.dumps(err.details, default=str)


def _retry_delay(err: errors.APIError) -> float | None:
    """The wait Google asks for in a 429 answer ('retryDelay': '34s'), if any."""
    match = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', json.dumps(err.details, default=str))
    return float(match.group(1)) if match else None


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(
        self,
        settings: Settings,
        prompt: Prompt,
        client=None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.model = settings.gemini_model
        self.client = client or genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(timeout=settings.llm_timeout_seconds * 1000),
        )
        self.config = types.GenerateContentConfig(
            system_instruction=prompt.text,
            response_mime_type="application/json",
            response_schema=list[RESULT_SCHEMA],
            temperature=0,  # same input, (nearly) the same answer
        )
        self.min_interval = 60 / settings.llm_rpm
        self.max_retries = settings.llm_max_retries
        self.sleep, self.clock = sleep, clock
        self._last_request: float | None = None
        self.requests_sent = 0  # for the run summary
        self.retries: list[str] = []  # why each retry happened, for the run summary

    def _wait_for_turn(self) -> None:
        if self._last_request is not None:
            wait = self.min_interval - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self._last_request = self.clock()

    def _send(self, payload: str):
        for attempt in range(self.max_retries + 1):
            self._wait_for_turn()
            self.requests_sent += 1
            try:
                return self.client.models.generate_content(
                    model=self.model, contents=payload, config=self.config
                )
            except errors.APIError as err:
                if err.code == 429 and _is_daily_quota(err):
                    raise QuotaExhausted(f"Gemini daily quota used up: {err.message}") from err
                if err.code in (401, 403, 404):
                    # Wrong key or unknown model: every request will fail the same way.
                    raise ProviderSetupError(f"Gemini refused the request ({err.code} {err.status}): {err.message}") from err
                if err.code != 429 and err.code < 500:
                    # e.g. 400 bad request: retrying won't help, this batch fails.
                    raise ProviderError(f"Gemini refused the request ({err.code} {err.status}): {err.message}") from err
                problem = f"{err.code} {err.status}"
                delay = _retry_delay(err)
            except (httpx.TimeoutException, httpx.TransportError) as err:
                problem, delay = f"network: {err!r}", None
            if attempt == self.max_retries:
                raise ProviderError(f"Gemini failed after {attempt + 1} attempts ({problem}).")
            wait = delay if delay is not None else self.min_interval * 2**attempt
            self.retries.append(f"{problem}, retried after {wait:.0f}s")
            self.sleep(wait)
        raise AssertionError("unreachable")

    def classify_batch(self, comments: list[CommentInput]) -> list[LLMResult]:
        payload = json.dumps(
            [{"id": c.comment_id, "product": c.product or UNKNOWN_PRODUCT, "text": c.text} for c in comments],
            ensure_ascii=False,
        )
        response = self._send(payload)
        return self._parse(response, {c.comment_id for c in comments})

    def _parse(self, response, sent_ids: set[str]) -> list[LLMResult]:
        candidates = response.candidates or []
        finish = candidates[0].finish_reason if candidates else None
        if finish is not None and finish.name == "MAX_TOKENS":
            raise ProviderError("Gemini's answer was cut off (too long); use a smaller LLM_BATCH_SIZE.")
        try:
            raw = json.loads(response.text or "")
        except json.JSONDecodeError as err:
            raise ProviderError(f"Gemini did not return valid JSON ({err}).") from err
        if not isinstance(raw, list):
            raise ProviderError("Gemini returned JSON, but not a list of results.")

        results, seen = [], set()
        for item in raw:
            try:
                r = RESULT_SCHEMA.model_validate(item)
            except ValidationError:
                continue  # invalid label or missing field: treated as missing
            if r.id not in sent_ids or r.id in seen:
                continue  # an id we never sent, or a second answer for the same comment
            seen.add(r.id)
            results.append(LLMResult(
                comment_id=r.id,
                topic=r.topic.value,
                sentiment=r.sentiment.value,
                side_effect_flag=r.side_effect_flag,
                reason=r.reason.strip(),
                side_effect_terms=[t.strip().lower() for t in r.side_effect_terms if t.strip()],
            ))
        return results
