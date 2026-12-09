"""The cleaner and the database schema must agree.

Every column the database says can't be empty must always be filled by the
cleaner, whatever garbage the delivery contains, and every value the cleaner
produces must have a column to go into. If one side changes without the other,
these tests fail before a real load can crash.
"""

from pathlib import Path

import pandas as pd
import pytest

from pipeline.clean_delivery import clean_delivery
from pipeline.db import metadata
from pipeline.ingest import RawDelivery, load_format

OWN_ID = {
    "products": ("product_id", "P01"),
    "campaigns": ("campaign_id", "C01"),
    "posts": ("post_id", "PO0001"),
    "comments": ("comment_id", "CM000001"),
}

GARBAGE = ["???", "", "  ", "NULL", "-1", "99/99/9999", "MySpace", "P", "x" * 300]


def _required_columns(table: str) -> set[str]:
    """NOT NULL columns without a database default (the DB can't fill them itself)."""
    return {
        c.name for c in metadata.tables[table].columns
        if not c.nullable and c.server_default is None and not c.autoincrement is True
    }


def _clean_one(table: str, values: dict) -> RawDelivery:
    columns = load_format()["files"][table]["columns"]
    df = pd.DataFrame([values], columns=columns)
    raw = RawDelivery(name="t", path=Path("."), checksum="x", tables={table: df})
    return clean_delivery(raw)


@pytest.mark.parametrize("table", OWN_ID)
@pytest.mark.parametrize("junk", GARBAGE)
def test_garbage_never_leaves_a_required_column_empty(table, junk):
    id_column, valid_id = OWN_ID[table]
    columns = load_format()["files"][table]["columns"]
    row = {c: junk for c in columns}
    row[id_column] = valid_id

    result = _clean_one(table, row)

    (cleaned,) = result.tables[table]  # the row is kept: only its own ID is required
    for column in _required_columns(table) & cleaned.keys():
        assert cleaned[column] is not None, f"{table}.{column} would violate NOT NULL"


@pytest.mark.parametrize("table", OWN_ID)
def test_every_cleaned_value_has_a_database_column(table):
    id_column, valid_id = OWN_ID[table]
    columns = load_format()["files"][table]["columns"]
    row = {c: "" for c in columns}
    row[id_column] = valid_id
    (cleaned,) = _clean_one(table, row).tables[table]
    assert set(cleaned) <= {c.name for c in metadata.tables[table].columns}


@pytest.mark.parametrize("table", OWN_ID)
def test_unreadable_own_id_skips_the_row_and_logs_it(table):
    id_column, _ = OWN_ID[table]
    columns = load_format()["files"][table]["columns"]
    row = {c: "" for c in columns}
    row[id_column] = "???"
    result = _clean_one(table, row)
    assert result.tables[table] == []
    assert [i.issue_type for i in result.issues if i.column_name == id_column] == ["invalid_id"]


def test_unknown_platform_is_kept_and_logged():
    columns = load_format()["files"]["posts"]["columns"]
    row = dict.fromkeys(columns, "")
    row.update(post_id="PO0001", campaign_id="C01", platform="MySpace")
    result = _clean_one("posts", row)
    (post,) = result.tables["posts"]
    assert post["platform"] == "myspace"
    assert any(i.issue_type == "unknown_platform" for i in result.issues)


def test_broken_reference_keeps_the_row():
    columns = load_format()["files"]["posts"]["columns"]
    row = dict.fromkeys(columns, "")
    row.update(post_id="PO0001", campaign_id="Kampagne 7?")
    result = _clean_one("posts", row)
    (post,) = result.tables["posts"]
    assert post["campaign_ref"] == "Kampagne 7?"
    assert any(i.issue_type == "invalid_reference" for i in result.issues)
