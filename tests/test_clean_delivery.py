from collections import Counter
from pathlib import Path

import pandas as pd
import pytest

from pipeline.clean_delivery import clean_delivery
from pipeline.config import PROJECT_ROOT
from pipeline.ingest import RawDelivery, load_format, read_delivery

DATA = PROJECT_ROOT / "data"


@pytest.fixture(scope="module")
def d1():
    return clean_delivery(read_delivery(DATA / "delivery_1"))


@pytest.fixture(scope="module")
def d2():
    return clean_delivery(read_delivery(DATA / "delivery_2"))


def issues_of(delivery, issue_type, table=None):
    return [i for i in delivery.issues if i.issue_type == issue_type and (table is None or i.table_name == table)]


# --- real data ---------------------------------------------------------------


def test_delivery_1_counts_after_cleaning(d1):
    assert {t: len(rows) for t, rows in d1.tables.items()} == {
        "products": 3, "campaigns": 9, "posts": 72, "comments": 3030,
    }


def test_delivery_2_counts_after_cleaning(d2):
    # 514 rows - 10 exact duplicates - 1 conflicting duplicate
    assert {t: len(rows) for t, rows in d2.tables.items()} == {"campaigns": 1, "posts": 14, "comments": 503}


def test_duplicates_are_logged(d1, d2):
    assert len(issues_of(d1, "duplicate_row", "comments")) == 75
    assert len(issues_of(d1, "duplicate_row", "campaigns")) == 1  # C05
    assert len(issues_of(d1, "duplicate_row", "posts")) == 1  # PO0011
    assert len(issues_of(d2, "duplicate_row", "comments")) == 10


def test_conflicting_comment_keeps_the_edited_version(d2):
    (row,) = [r for r in d2.tables["comments"] if r["comment_id"] == "CM000276"]
    assert "nauseous" in row["text_clean"]  # the edit adds a side effect: must not be lost
    (issue,) = issues_of(d2, "conflicting_duplicate")
    assert issue.record_id == "CM000276"


def test_conflicting_comment_keeps_the_older_version_as_history(d2):
    (older,) = d2.superseded["comments"]
    assert older["comment_id"] == "CM000276"
    assert older["text_clean"].endswith("my mouth is like a desert every morning now")
    assert older["edited_at"] is None


def test_known_fixes_in_delivery_1(d1):
    campaigns = {r["campaign_id"]: r for r in d1.tables["campaigns"]}
    assert campaigns["C07"]["product_ref"] == "P01"
    assert campaigns["C04"]["budget_eur"] == 25000
    assert str(campaigns["C02"]["start_date"]) == "2025-12-01"
    posts = {r["post_id"]: r for r in d1.tables["posts"]}
    assert posts["PO0038"]["impressions"] == 86073
    assert posts["PO0023"]["impressions"] is None  # unknown, not 0
    assert {r["platform"] for r in d1.tables["posts"]} == {"instagram", "facebook", "tiktok", "youtube"}


def test_ingredients_normalised_for_openfda(d1):
    assert {r["product_id"]: r["ingredient"] for r in d1.tables["products"]} == {
        "P01": "diphenhydramine", "P02": "calcium carbonate", "P03": "hydrocortisone",
    }


def test_text_issue_counts(d1):
    counts = Counter(i.issue_type for i in d1.issues if i.column_name == "comment_text")
    assert counts["mojibake"] == 3
    assert counts["html_entities"] == 65
    assert counts["placeholder"] + counts["empty"] == 42


def test_empty_comments_have_no_text_but_keep_raw(d1):
    empty = [r for r in d1.tables["comments"] if r["text_clean"] is None]
    assert len(empty) == 42
    assert {r["text_raw"].strip() for r in empty} <= {"", "NULL", "n/a"}


def test_case_only_platform_difference_is_not_an_issue(d1):
    raws = {i.raw_value for i in issues_of(d1, "platform_alias")}
    assert raws <= {"Insta", "IG", "FB", "YT"}
    assert "Instagram" not in raws


def test_every_issue_says_what_was_done(d1, d2):
    for issue in d1.issues + d2.issues:
        assert issue.action and issue.table_name and issue.issue_type


def test_duplicate_rows_do_not_double_count_issues(d1):
    keys = [(i.table_name, i.record_id, i.column_name, i.issue_type, i.raw_value) for i in d1.issues]
    assert len(keys) == len(set(keys))


# --- duplicate rules on small hand-made deliveries ---------------------------


def _delivery(comment_rows: list[dict]) -> RawDelivery:
    columns = load_format()["files"]["comments"]["columns"]
    base = dict(post_id="PO0001", author_handle="a", created_at="2026-01-01 10:00:00",
                edited_at="", comment_text="text", likes="0")
    df = pd.DataFrame([{**base, **r} for r in comment_rows], columns=columns)
    return RawDelivery(name="test", path=Path("."), checksum="x", tables={"comments": df})


def _text_of(delivery: RawDelivery) -> str:
    (row,) = clean_delivery(delivery).tables["comments"]
    return row["text_clean"]


def test_newer_edit_wins_regardless_of_order():
    old = dict(comment_id="CM000001", comment_text="old", edited_at="2026-01-02 10:00:00")
    new = dict(comment_id="CM000001", comment_text="new", edited_at="2026-01-03 10:00:00")
    assert _text_of(_delivery([old, new])) == "new"
    assert _text_of(_delivery([new, old])) == "new"
    for order in ([old, new], [new, old]):
        (history,) = clean_delivery(_delivery(order)).superseded["comments"]
        assert history["text_clean"] == "old"


def test_exact_duplicates_are_not_history():
    a = dict(comment_id="CM000001")
    assert clean_delivery(_delivery([a, a])).superseded == {}


def test_edited_version_beats_unedited():
    plain = dict(comment_id="CM000001", comment_text="plain")
    edited = dict(comment_id="CM000001", comment_text="edited", edited_at="2026-01-03 10:00:00")
    assert _text_of(_delivery([edited, plain])) == "edited"


def test_tie_keeps_the_later_row():
    a = dict(comment_id="CM000001", comment_text="first")
    b = dict(comment_id="CM000001", comment_text="second")
    assert _text_of(_delivery([a, b])) == "second"


def test_ids_that_differ_only_in_format_are_duplicates():
    a = dict(comment_id="CM000001")
    b = dict(comment_id="CM1")
    result = clean_delivery(_delivery([a, b]))
    assert len(result.tables["comments"]) == 1
    assert [i.issue_type for i in result.issues if i.issue_type == "duplicate_row"] == ["duplicate_row"]


def test_invalid_id_row_is_skipped_and_logged():
    result = clean_delivery(_delivery([dict(comment_id="XYZ")]))
    assert result.tables["comments"] == []
    assert [i.issue_type for i in result.issues] == ["invalid_id"]
