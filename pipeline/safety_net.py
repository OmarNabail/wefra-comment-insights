"""The side-effect safety net: rules around the AI so a possible side effect is never missed.

The AI decides first; these layers can only ADD a flag, never remove one:

1. Empty text: no AI call needed -> other / neutral / no flag.
2. Fail-safe: no usable AI answer -> flagged "not classified, needs manual review".
   Unknown is never treated as safe.
3. Consistency (the brief's rule): a flag means topic side_effect, and topic
   side_effect means a flag. A side effect is always negative sentiment.
4. Keyword net: the AI said "no side effect" but a symptom word from
   config/safety_net.json appears -> flagged, with the word as the reason.
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache

from pipeline.config import ConfigError, load_json_config
from pipeline.llm.base import LLMResult

SIDE_EFFECT = "side_effect"
NEGATIVE = "negative"


@dataclass(frozen=True)
class Decision:
    """The final classification of one comment, as stored in the database."""

    topic: str
    sentiment: str
    side_effect_flag: bool
    reason: str
    flag_source: str  # llm | safety_net | failsafe | rule (see db.FLAG_SOURCES)
    side_effect_terms: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Hit:
    term: str  # English term, e.g. "dizziness"
    word: str  # what the comment said, e.g. "schwindelig"


@dataclass(frozen=True)
class _Lexicon:
    patterns: list[tuple[str, re.Pattern]]  # (english term, regex)
    negations: frozenset[str]
    window: int


@lru_cache(maxsize=1)
def lexicon() -> _Lexicon:
    cfg = load_json_config("safety_net.json")
    symptoms, negations, window = cfg.get("symptoms"), cfg.get("negations"), cfg.get("negation_window")
    if not isinstance(symptoms, dict) or not symptoms or not all(
        isinstance(words, list) and words and all(isinstance(w, str) and w.strip() for w in words)
        for words in symptoms.values()
    ):
        raise ConfigError("config/safety_net.json: 'symptoms' must map each term to a non-empty list of words.")
    if not isinstance(negations, list) or not isinstance(window, int) or window < 0:
        raise ConfigError("config/safety_net.json: 'negations' must be a list and 'negation_window' a number >= 0.")
    patterns = []
    for term, words in symptoms.items():
        alternatives = "|".join(re.escape(w.lower().strip()) for w in words)
        # Start of a word only: 'rash' must not match inside 'trash'. The rest of
        # the word may follow, so 'schwindel' also matches 'schwindelig'.
        patterns.append((term, re.compile(rf"(?<![\w])(?:{alternatives})\w*")))
    return _Lexicon(patterns, frozenset(n.lower() for n in negations), window)


def _negated(text: str, start: int, lex: _Lexicon) -> bool:
    before = re.findall(r"\w+", text[:start])
    return any(w in lex.negations for w in before[-lex.window:]) if lex.window else False


def keyword_hits(text: str) -> list[Hit]:
    """Symptom words in the text, one hit per English term, negated mentions skipped."""
    lex = lexicon()
    lowered = text.lower()
    hits = []
    for term, pattern in lex.patterns:
        for match in pattern.finditer(lowered):
            if not _negated(lowered, match.start(), lex):
                hits.append(Hit(term, text[match.start():match.end()]))
                break
    return hits


def empty_comment() -> Decision:
    return Decision("other", "neutral", False, "Empty comment: nothing to classify.", "rule")


def failsafe(why: str) -> Decision:
    return Decision(
        SIDE_EFFECT, "neutral", True,
        f"Not classified ({why}); flagged so a human checks it.", "failsafe",
    )


def apply_safety_net(text: str, result: LLMResult) -> Decision:
    """Turn the AI's answer for a non-empty comment into the final decision."""
    flagged = result.side_effect_flag or result.topic == SIDE_EFFECT
    if flagged:
        reason = result.reason
        if not result.side_effect_flag:
            reason += " (flag set because the topic is side_effect)"
        elif result.topic != SIDE_EFFECT:
            reason += f" (topic changed from {result.topic} to side_effect because it is flagged)"
        terms = list(result.side_effect_terms)
        for hit in keyword_hits(text):  # also record symptom words the AI did not name
            if hit.term not in terms:
                terms.append(hit.term)
        return Decision(SIDE_EFFECT, NEGATIVE, True, reason, "llm", terms)

    hits = keyword_hits(text)
    if hits:
        words = ", ".join(f"'{h.word}' ({h.term})" for h in hits)
        return Decision(
            SIDE_EFFECT, NEGATIVE, True,
            f"Keyword safety net: {words}. The AI had said {result.topic}: {result.reason}",
            "safety_net", [h.term for h in hits],
        )
    return Decision(result.topic, result.sentiment, False, result.reason, "llm", [])
