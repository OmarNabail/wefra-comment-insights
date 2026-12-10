import pytest
from sqlalchemy import insert, select

from pipeline.config import ConfigError
from pipeline.db import classifications, comments, deliveries
from pipeline.llm.base import LLMResult
from pipeline.safety_net import apply_safety_net, empty_comment, failsafe, keyword_hits, lexicon


def ai(topic="effect", sentiment="positive", flag=False, terms=(), reason="works well"):
    return LLMResult("CM000001", topic, sentiment, flag, reason, list(terms))


# --- the keyword list ------------------------------------------------------

@pytest.mark.parametrize(
    "text, term",
    [
        ("mir ist so schwindelig", "dizziness"),
        ("Mir war die ganze Nacht ÜBEL", "nausea"),
        ("my grandma was really confused the next day", "confusion"),
        ("ich hatte danach Bauchkrämpfe", "stomach pain"),
        ("die Haut sieht jetzt dünner aus", "skin irritation"),
        ("mein Mund ist wie eine Wüste", "dry mouth"),
        ("since then I keep peeing less", "urinary problems"),
        ("Earn 500€ a day bit.ly/x  edit: got small blisters", "rash"),
    ],
)
def test_symptom_words_are_found(text, term):
    assert term in [h.term for h in keyword_hits(text)]


@pytest.mark.parametrize(
    "text",
    [
        "Keine Nebenwirkungen bei mir",
        "no side effects at all",
        "even my sensitive skin had no reaction",
        "this is trash",          # 'rash' only matches at the start of a word
        "slept like a baby",
    ],
)
def test_no_hit(text):
    assert keyword_hits(text) == []


def test_negation_only_covers_the_negated_word():
    hits = keyword_hits("Keine Nebenwirkungen, außer dass ich Kopfschmerzen bekomme")
    assert [h.term for h in hits] == ["headache"]


def test_not_sure_is_not_a_negation():
    assert [h.term for h in keyword_hits("not sure if related but I felt dizzy")] == ["dizziness"]


def test_hit_keeps_the_original_word():
    [hit] = keyword_hits("Mir war SCHWINDELIG")
    assert hit.word == "SCHWINDELIG"


# --- the layers -------------------------------------------------------------

def test_net_flips_a_missed_side_effect():
    d = apply_safety_net("works great, only a bit groggy in the morning", ai())
    assert (d.topic, d.sentiment, d.side_effect_flag, d.flag_source) == ("side_effect", "negative", True, "safety_net")
    assert "'groggy' (drowsiness)" in d.reason and "The AI had said effect: works well" in d.reason
    assert d.side_effect_terms == ["drowsiness"]


def test_ai_flag_is_kept_and_topic_made_consistent():
    d = apply_safety_net("weird feeling", ai(topic="spam", sentiment="neutral", flag=True, terms=["odd feeling"]))
    assert (d.topic, d.sentiment, d.side_effect_flag, d.flag_source) == ("side_effect", "negative", True, "llm")
    assert "topic changed from spam" in d.reason


def test_side_effect_topic_without_flag_gets_the_flag():
    d = apply_safety_net("weird feeling", ai(topic="side_effect", flag=False))
    assert d.side_effect_flag and d.topic == "side_effect" and "flag set because" in d.reason


def test_ai_flag_gains_terms_the_ai_did_not_name():
    d = apply_safety_net("dry mouth and dizzy", ai(topic="side_effect", flag=True, terms=["dry mouth"]))
    assert d.side_effect_terms == ["dry mouth", "dizziness"]


def test_no_flag_and_no_keyword_keeps_the_ai_answer():
    d = apply_safety_net("slept like a baby", ai())
    assert (d.topic, d.sentiment, d.side_effect_flag, d.flag_source) == ("effect", "positive", False, "llm")


def test_no_side_effects_stays_unflagged():
    d = apply_safety_net("Keine Nebenwirkungen, super verträglich", ai())
    assert not d.side_effect_flag


def test_failsafe_flags_for_human_review():
    d = failsafe("Gemini returned no answer for this comment")
    assert d.side_effect_flag and d.topic == "side_effect" and d.flag_source == "failsafe"
    assert "Gemini returned no answer" in d.reason


def test_empty_comment():
    d = empty_comment()
    assert (d.topic, d.sentiment, d.side_effect_flag, d.flag_source) == ("other", "neutral", False, "rule")


def test_every_decision_fits_the_database_rules(engine):
    """The CHECK constraints in db.py must accept what the safety net produces."""
    decisions = [
        empty_comment(), failsafe("x"),
        apply_safety_net("mir ist schwindelig", ai()),
        apply_safety_net("weird", ai(topic="spam", flag=True)),
        apply_safety_net("slept well", ai()),
    ]
    with engine.begin() as conn:
        delivery_id = conn.execute(
            insert(deliveries).values(name="d", path="p", checksum="c").returning(deliveries.c.delivery_id)
        ).scalar_one()
        for i, d in enumerate(decisions):
            cid = f"CM{i:06d}"
            conn.execute(insert(comments).values(comment_id=cid, text_hash="h", first_delivery_id=delivery_id,
                                                 last_delivery_id=delivery_id))
            conn.execute(insert(classifications).values(
                comment_id=cid, text_hash="h", topic=d.topic, sentiment=d.sentiment,
                side_effect_flag=d.side_effect_flag, reason=d.reason, flag_source=d.flag_source,
                side_effect_terms=d.side_effect_terms, model="m", prompt_version="p"))
        assert len(conn.execute(select(classifications)).all()) == len(decisions)


def test_bad_config_is_reported(monkeypatch):
    lexicon.cache_clear()
    monkeypatch.setattr("pipeline.safety_net.load_json_config",
                        lambda name: {"symptoms": {"nausea": []}, "negations": [], "negation_window": 2})
    with pytest.raises(ConfigError, match="safety_net.json"):
        lexicon()
    lexicon.cache_clear()


def test_net_alone_catches_every_side_effect_in_the_labelled_sample():
    """Independent check: the word list was built from the deliveries, not from this file."""
    import pandas as pd

    from pipeline.config import PROJECT_ROOT

    sample = pd.read_csv(PROJECT_ROOT / "data" / "labelled_sample.csv", dtype=str, keep_default_na=False)
    flagged = sample[sample["side_effect_flag"].str.lower() == "true"]["comment_text"]
    not_flagged = sample[sample["side_effect_flag"].str.lower() == "false"]["comment_text"]
    assert all(keyword_hits(t) for t in flagged)
    assert [t for t in not_flagged if keyword_hits(t)] == []  # and no false alarm there
