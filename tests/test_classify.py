"""The classification run, with scripted fake AIs (no network, no quota)."""

import hashlib

import pytest
from sqlalchemy import insert, select, update

from pipeline import db
from pipeline.classify import classify_comments, flag_counts
from pipeline.llm.base import LLMProvider, LLMResult, ProviderError, ProviderSetupError, QuotaExhausted
from pipeline.llm.mock_provider import MockProvider


class FakeAI(LLMProvider):
    """Answers every comment with `topic` (default effect), except the ids in `skip`;
    `fail_on` lists batch numbers (1-based) that raise instead."""

    name, model = "fake", "fake-1"

    def __init__(self, topic="effect", skip=(), fail_on=None):
        self.topic, self.skip, self.fail_on = topic, set(skip), fail_on or {}
        self.batches = []

    def classify_batch(self, comments):
        self.batches.append([c.comment_id for c in comments])
        error = self.fail_on.get(len(self.batches))
        if error:
            raise error
        return [
            LLMResult(c.comment_id, self.topic, "positive", self.topic == "side_effect", "fake reason")
            for c in comments if c.comment_id not in self.skip
        ]


def h(text):
    return hashlib.sha256((text or "").encode()).hexdigest()


@pytest.fixture
def setup(engine):
    """One product -> campaign -> post, and a helper to add comments."""
    with engine.begin() as conn:
        d = conn.execute(insert(db.deliveries).values(name="d1", path="p", checksum="c")
                         .returning(db.deliveries.c.delivery_id)).scalar_one()
        conn.execute(insert(db.products).values(product_id="P01", name="Calmeryn Night", category="Sleep aid",
                                                form="Tablets", active_ingredient_raw="Diphenhydramine HCl 50 mg"))
        conn.execute(insert(db.campaigns).values(campaign_id="C01", product_ref="P01", product_id="P01"))
        conn.execute(insert(db.posts).values(post_id="PO0001", campaign_ref="C01", campaign_id="C01"))

    def add(cid, text, post="PO0001"):
        with engine.begin() as conn:
            conn.execute(insert(db.comments).values(
                comment_id=cid, post_ref=post, post_id=post if post == "PO0001" else None,
                text_raw=text, text_clean=text, text_hash=h(text),
                first_delivery_id=d, last_delivery_id=d))

    def edit(cid, new_text, old_text):
        with engine.begin() as conn:
            conn.execute(insert(db.comment_revisions).values(
                comment_id=cid, text_clean=old_text, text_hash=h(old_text), delivery_id=d))
            conn.execute(update(db.comments).where(db.comments.c.comment_id == cid)
                         .values(text_clean=new_text, text_raw=new_text, text_hash=h(new_text)))

    return add, edit


def run(engine, ai, **kw):
    return classify_comments(engine, ai, "prompt@1", batch_size=kw.pop("batch_size", 100), **kw)


def stored(engine):
    with engine.connect() as conn:
        return {r.comment_id: r for r in conn.execute(select(db.classifications))}


def test_first_run_classifies_all_and_rerun_makes_no_ai_call(engine, setup):
    add, _ = setup
    add("CM000001", "slept like a baby")
    add("CM000002", "mir ist schwindelig")
    ai = FakeAI()
    r = run(engine, ai)
    assert (r.pending, r.ai_requests, r.saved) == (2, 1, 2)
    rows = stored(engine)
    assert rows["CM000001"].topic == "effect" and rows["CM000001"].prompt_version == "prompt@1"
    assert rows["CM000002"].flag_source == "safety_net"  # the fake AI missed it, the net caught it
    again = run(engine, ai)
    assert (again.pending, again.ai_requests) == (0, 0)


def test_product_is_sent_and_orphans_say_unknown(engine, setup):
    add, _ = setup
    add("CM000001", "works", post="PO0001")
    add("CM000002", "works too", post="PO9999")  # orphan
    sent = {}

    class Spy(FakeAI):
        def classify_batch(self, comments):
            sent.update({c.comment_id: c.product for c in comments})
            return super().classify_batch(comments)

    run(engine, Spy())
    assert sent == {"CM000001": "Calmeryn Night: Sleep aid, Tablets, Diphenhydramine HCl 50 mg",
                    "CM000002": None}


def test_identical_texts_are_sent_once(engine, setup):
    add, _ = setup
    for i in range(1, 6):
        add(f"CM00000{i}", "Earn 500€ a day bit.ly/x")
    ai = FakeAI(topic="spam")
    r = run(engine, ai)
    assert ai.batches == [["CM000001"]] and r.texts_sent == 1
    assert {row.topic for row in stored(engine).values()} == {"spam"} and len(stored(engine)) == 5


def test_empty_comment_needs_no_ai(engine, setup):
    add, _ = setup
    add("CM000001", None)
    ai = FakeAI()
    r = run(engine, ai)
    assert ai.batches == [] and r.empty == 1
    assert stored(engine)["CM000001"].flag_source == "rule"


def test_missing_answers_are_asked_again_together_then_failsafe(engine, setup):
    add, _ = setup
    for i in range(1, 4):
        add(f"CM00000{i}", f"text {i}")
    ai = FakeAI(skip={"CM000002", "CM000003"})
    run(engine, ai)
    assert ai.batches == [["CM000001", "CM000002", "CM000003"], ["CM000002", "CM000003"]]
    rows = stored(engine)
    assert rows["CM000001"].flag_source == "llm"
    assert rows["CM000002"].flag_source == "failsafe" and rows["CM000002"].side_effect_flag


def test_failed_batch_is_failsafe_and_retried_next_run(engine, setup):
    add, _ = setup
    add("CM000001", "text one")
    run(engine, FakeAI(fail_on={1: ProviderError("Gemini did not return valid JSON")}))
    row = stored(engine)["CM000001"]
    assert row.flag_source == "failsafe" and "valid JSON" in row.reason
    second = FakeAI()
    r = run(engine, second)
    assert r.pending == 1 and stored(engine)["CM000001"].flag_source == "llm"


def test_quota_stops_cleanly_and_the_rest_waits(engine, setup):
    add, _ = setup
    for i in range(1, 5):
        add(f"CM00000{i}", f"text {i}")
    r = run(engine, FakeAI(fail_on={2: QuotaExhausted("daily quota")}), batch_size=2)
    assert r.stopped_for_quota and r.left_for_next_run == 2
    assert set(stored(engine)) == {"CM000001", "CM000002"}  # the rest has no result, not a fail-safe
    r = run(engine, FakeAI())
    assert r.pending == 2 and len(stored(engine)) == 4


def test_setup_error_stops_the_run_without_failsafe_flags(engine, setup):
    add, _ = setup
    add("CM000001", "text one")
    with pytest.raises(ProviderSetupError):
        run(engine, FakeAI(fail_on={1: ProviderSetupError("API key not valid")}))
    assert stored(engine) == {}


def test_once_flagged_stays_flagged_and_quotes_the_old_text(engine, setup):
    add, edit = setup
    add("CM000001", "these tablets gave me a weird feeling")
    run(engine, FakeAI(topic="side_effect"))
    edit("CM000001", "works fine", "these tablets gave me a weird feeling")
    r = run(engine, FakeAI(topic="effect"))
    row = stored(engine)["CM000001"]
    assert r.pending == 1
    assert (row.topic, row.side_effect_flag, row.flag_source) == ("side_effect", True, "rule")
    assert "'these tablets gave me a weird feeling'" in row.reason
    assert "classified as effect" in row.reason
    assert row.text_hash == h("works fine")


OLD = "these tablets gave me a weird feeling"  # no word of the symptom list: only the AI flags it


def flagged_then_edited(engine, setup):
    add, edit = setup
    add("CM000001", OLD)
    run(engine, FakeAI(topic="side_effect"))
    edit("CM000001", "works fine", OLD)


def assert_still_flagged(engine):
    row = stored(engine)["CM000001"]
    assert (row.topic, row.side_effect_flag, row.flag_source) == ("side_effect", True, "rule")
    assert f"'{OLD}'" in row.reason


def test_flag_survives_an_ai_failure_right_after_the_edit(engine, setup):
    flagged_then_edited(engine, setup)
    run(engine, FakeAI(fail_on={1: ProviderError("broken")}))
    assert stored(engine)["CM000001"].flag_source == "failsafe"
    run(engine, FakeAI(topic="effect"))
    assert_still_flagged(engine)


def test_flag_survives_reclassify_after_the_edit(engine, setup):
    flagged_then_edited(engine, setup)
    for _ in range(3):
        run(engine, FakeAI(topic="effect"), reclassify=True)
        assert_still_flagged(engine)


def test_flag_survives_when_the_ai_also_flagged_the_new_text_for_a_while(engine, setup):
    flagged_then_edited(engine, setup)
    run(engine, FakeAI(topic="side_effect"))
    run(engine, FakeAI(topic="effect"), reclassify=True)
    assert_still_flagged(engine)


def test_flag_survives_a_second_edit(engine, setup):
    flagged_then_edited(engine, setup)
    run(engine, FakeAI(topic="effect"))
    setup[1]("CM000001", "still fine", "works fine")
    run(engine, FakeAI(topic="effect"))
    assert_still_flagged(engine)


def test_earlier_version_with_symptom_word_keeps_the_flag(engine, setup):
    """An old version that was never classified (e.g. superseded in the same delivery)."""
    add, edit = setup
    add("CM000001", "mir war übel")
    edit("CM000001", "alles gut", "mir war übel")
    run(engine, FakeAI(topic="effect"))
    row = stored(engine)["CM000001"]
    assert row.flag_source == "rule" and "'übel'" in row.reason


def test_earlier_failsafe_is_not_a_reason_to_keep_a_flag(engine, setup):
    add, edit = setup
    add("CM000001", "first text")
    run(engine, FakeAI(fail_on={1: ProviderError("broken")}))
    edit("CM000001", "second text", "first text")
    run(engine, FakeAI())
    assert stored(engine)["CM000001"].side_effect_flag is False


def test_reclassify_sends_everything_again(engine, setup):
    add, _ = setup
    add("CM000001", "works")
    run(engine, FakeAI())
    ai = FakeAI(topic="other")
    r = run(engine, ai, reclassify=True)
    assert r.pending == 1 and ai.batches == [["CM000001"]]
    assert stored(engine)["CM000001"].topic == "other"


def test_reclassify_same_text_can_clear_a_flag(engine, setup):
    """'Stays flagged' is about edits; a better prompt may correct the same text."""
    add, _ = setup
    add("CM000001", "works")
    run(engine, FakeAI(topic="side_effect"))
    run(engine, FakeAI(topic="effect"), reclassify=True)
    assert stored(engine)["CM000001"].side_effect_flag is False


def test_mock_provider_end_to_end_and_flag_counts(engine, setup):
    add, _ = setup
    add("CM000001", "got a terrible headache after taking it")
    add("CM000002", "Why is it so expensive?? 16.90€")
    run(engine, MockProvider())
    rows = stored(engine)
    assert rows["CM000001"].side_effect_flag and rows["CM000001"].model == "mock-keywords"
    assert rows["CM000002"].topic == "price_availability"
    assert flag_counts(engine) == {"llm": 1}
