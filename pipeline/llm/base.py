"""The interface every LLM provider implements (Gemini, the mock, any future one).

The rest of the pipeline only talks to LLMProvider, so swapping the AI means
adding one class and one line in get_provider(), nothing else.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CommentInput:
    """One comment sent to the AI. The product name gives context ("Calmeryn" is a sleep aid)."""

    comment_id: str
    text: str
    product: str | None


@dataclass(frozen=True)
class LLMResult:
    """The AI's answer for one comment, before the safety net checks it."""

    comment_id: str
    topic: str
    sentiment: str
    side_effect_flag: bool
    reason: str
    side_effect_terms: list[str] = field(default_factory=list)  # English, e.g. ["headache"]


class ProviderError(Exception):
    """The AI call failed or the answer could not be used. The batch is retried or fail-safed."""


class ProviderSetupError(ProviderError):
    """The AI refuses every request (wrong API key, unknown model): stop the run, don't fail-safe."""


class QuotaExhausted(ProviderError):
    """The daily quota is used up: stop for today, unclassified comments wait for the next run."""


class LLMProvider(ABC):
    name: str  # e.g. "gemini", stored with every classification
    model: str  # exact model id, stored with every classification

    @abstractmethod
    def classify_batch(self, comments: list[CommentInput]) -> list[LLMResult]:
        """Classify a batch. May return fewer results than comments (the caller checks
        which IDs are missing); raises ProviderError or QuotaExhausted on failure."""
