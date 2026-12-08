import pytest
from sqlalchemy import inspect, insert, update
from sqlalchemy.exc import IntegrityError

from pipeline.db import (
    campaigns,
    classifications,
    comments,
    deliveries,
    init_db,
    posts,
    products,
)

EXPECTED_TABLES = {
    "deliveries",
    "products",
    "campaigns",
    "posts",
    "comments",
    "comment_revisions",
    "classifications",
    "fda_reactions",
    "data_issues",
}


def _seed(conn):
    """One delivery, product, campaign and post to hang test rows on."""
    conn.execute(insert(deliveries).values(delivery_id=1, name="d1", path="x", checksum="c"))
    conn.execute(insert(products).values(product_id="P01", name="Prod"))
    conn.execute(insert(campaigns).values(campaign_id="C01", product_id="P01", name="Camp"))
    conn.execute(insert(posts).values(post_id="PO0001", campaign_id="C01", platform="instagram"))


def _comment(comment_id, post_ref, post_id):
    return dict(
        comment_id=comment_id, post_ref=post_ref, post_id=post_id, text_hash="h",
        first_delivery_id=1, last_delivery_id=1,
    )


def test_all_tables_created(engine):
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES


def test_init_db_is_safe_to_run_twice(engine):
    init_db(engine)
    init_db(engine)
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES


def test_orphan_comment_is_kept(engine):
    with engine.begin() as conn:
        _seed(conn)
        conn.execute(insert(comments).values(**_comment("CM1", "PO9001", None)))
        assert conn.execute(comments.select()).one().post_ref == "PO9001"


def test_orphan_can_be_relinked_when_post_arrives(engine):
    with engine.begin() as conn:
        _seed(conn)
        conn.execute(insert(comments).values(**_comment("CM1", "PO9001", None)))
        conn.execute(insert(posts).values(post_id="PO9001", campaign_id="C01", platform="tiktok"))
        conn.execute(update(comments).where(comments.c.post_ref == "PO9001").values(post_id="PO9001"))
        assert conn.execute(comments.select()).one().post_id == "PO9001"


def test_comment_cannot_link_to_missing_post(engine):
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            _seed(conn)
            conn.execute(insert(comments).values(**_comment("CM1", "PO9001", "PO9001")))


def test_duplicate_primary_key_rejected(engine):
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            _seed(conn)
            conn.execute(insert(products).values(product_id="P01", name="Again"))


def _classification(**overrides):
    row = dict(
        comment_id="CM1", text_hash="h", topic="side_effect", sentiment="negative",
        side_effect_flag=True, reason="r", flag_source="llm", model="m", prompt_version="v1",
    )
    row.update(overrides)
    return row


@pytest.mark.parametrize(
    "bad",
    [
        {"topic": "complaint"},  # not an allowed topic
        {"sentiment": "angry"},  # not an allowed sentiment
        {"flag_source": "guess"},  # unknown flag source
        {"topic": "effect", "side_effect_flag": True},  # flag without side_effect topic
        {"topic": "side_effect", "side_effect_flag": False},  # side_effect topic without flag
    ],
)
def test_classification_rules_enforced(engine, bad):
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            _seed(conn)
            conn.execute(insert(comments).values(**_comment("CM1", "PO0001", "PO0001")))
            conn.execute(insert(classifications).values(**_classification(**bad)))


def test_valid_classification_accepted(engine):
    with engine.begin() as conn:
        _seed(conn)
        conn.execute(insert(comments).values(**_comment("CM1", "PO0001", "PO0001")))
        conn.execute(insert(classifications).values(**_classification()))
