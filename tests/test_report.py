"""The report's queries, and the page itself rendered without a browser."""

import pytest
from sqlalchemy import insert
from streamlit.testing.v1 import AppTest

from pipeline import db
from pipeline import report_data as data
from pipeline.config import PROJECT_ROOT

ROWS = [  # id, post exists, topic, sentiment, flag, source, text
    ("CM000001", True, "side_effect", "negative", True, "llm", "mir war übel"),
    ("CM000002", True, "effect", "positive", False, "llm", "works"),
    ("CM000003", True, "spam", "neutral", False, "llm", "bit.ly/x"),
    ("CM000004", False, "side_effect", "negative", True, "safety_net", "feeling groggy"),
]


@pytest.fixture
def filled(engine):
    with engine.begin() as conn:
        d = conn.execute(insert(db.deliveries).values(name="delivery_1", path="p", checksum="c",
                                                      finished_at=db.func.now())
                         .returning(db.deliveries.c.delivery_id)).scalar_one()
        conn.execute(insert(db.products).values(product_id="P01", name="Calmeryn", ingredient="diphenhydramine"))
        conn.execute(insert(db.campaigns).values(campaign_id="C01", product_id="P01", name="Winter"))
        conn.execute(insert(db.posts).values(post_id="PO0001", campaign_id="C01", platform="tiktok"))
        conn.execute(insert(db.fda_reactions), [
            dict(product_id="P01", term=t, count=n, rank=r, ingredient="diphenhydramine", query_url="https://x")
            for r, (t, n) in enumerate([("FATIGUE", 9), ("NAUSEA", 5)], start=1)])
        for cid, linked, topic, sentiment, flag, source, text in ROWS:
            conn.execute(insert(db.comments).values(
                comment_id=cid, post_ref="PO0001" if linked else "PO9999", post_id="PO0001" if linked else None,
                text_clean=text, text_hash=cid, first_delivery_id=d, last_delivery_id=d))
            conn.execute(insert(db.classifications).values(
                comment_id=cid, text_hash=cid, topic=topic, sentiment=sentiment, side_effect_flag=flag,
                reason="because", flag_source=source, side_effect_terms=[], model="gemini-x", prompt_version="p"))
        conn.execute(insert(db.comment_revisions).values(
            comment_id="CM000001", text_clean="first text", text_hash="old", delivery_id=d))
    return engine


def test_kpis(filled):
    k = data.kpis(filled)
    assert (k["comments"], k["classified"], k["flagged"], k["orphans"]) == (4, 4, 2, 1)
    assert k["last_delivery"] == "delivery_1"


def test_sentiment_shares_add_up_and_spam_can_be_left_out(filled):
    df = data.sentiment_per_campaign(filled)
    assert df.groupby("campaign")["share"].sum().round(6).eq(1).all()
    assert set(df["campaign"]) == {"Winter", data.UNKNOWN}
    assert df["comments"].sum() == 4
    assert data.sentiment_per_campaign(filled, include_spam=False)["comments"].sum() == 3


def test_side_effects_per_product_keeps_orphans_apart(filled):
    rows = {r.product: (r.comments, r.flagged, r.net_only) for r in data.side_effects_per_product(filled).itertuples()}
    assert rows == {"Calmeryn": (3, 1, 0), data.UNKNOWN: (1, 1, 1)}


def test_review_list_has_context_and_earlier_text(filled):
    rows = data.review_list(filled).set_index("comment_id")
    assert set(rows.index) == {"CM000001", "CM000004"}
    assert rows.loc["CM000001", ["product", "campaign", "post", "platform"]].tolist() == [
        "Calmeryn", "Winter", "PO0001", "tiktok"]
    assert rows.loc["CM000001", "earlier_text"] == "first text"
    assert rows.loc["CM000004", "product"] == data.UNKNOWN and rows.loc["CM000004", "post_missing"]


def test_symptoms_match_openfda_terms(filled):
    assert data.reported_symptoms(filled)["symptom"].tolist().count("nausea") == 1
    fda = data.fda_reactions(filled).set_index("reaction")
    assert fda.loc["Nausea", "group"] == "nausea" and fda.loc["Fatigue", "group"] is None


def test_free_ai_terms_are_grouped():
    assert data.symptom_groups("no known word", ["Groggy feeling", "odd"]) == ["drowsiness", "odd"]
    assert data.symptom_groups("my doctor said", []) == ["unspecified reaction"]
    assert data.symptom_groups(None, None) == []


def page(monkeypatch, url):
    import streamlit as st

    st.cache_resource.clear()
    for name, value in {"DATABASE_URL": url, "LLM_BATCH_SIZE": "1", "LLM_RPM": "1", "LLM_MAX_RETRIES": "1",
                        "LLM_TIMEOUT_SECONDS": "1", "OUTPUT_DIR": "output",
                        "PROMPT_FILE": "prompts/classify_comments.md"}.items():
        monkeypatch.setenv(name, value)
    return AppTest.from_file(str(PROJECT_ROOT / "app" / "report.py"), default_timeout=60).run()


def test_page_shows_the_three_required_parts(filled, monkeypatch, test_db_url):
    at = page(monkeypatch, test_db_url)
    assert not at.exception
    headers = [h.value for h in at.header]
    assert {"Needs human review", "Side effects per product", "Sentiment per campaign"} <= set(headers)
    assert at.metric[1].value == "2"


def test_page_without_results_explains_what_to_do(engine, monkeypatch, test_db_url):
    at = page(monkeypatch, test_db_url)
    assert not at.exception and "main.py" in at.info[0].value


def test_page_without_database_explains_what_to_do(monkeypatch):
    at = page(monkeypatch, "postgresql+psycopg://u:p@127.0.0.1:1/none")
    assert not at.exception and "Can't read the database" in at.error[0].value
