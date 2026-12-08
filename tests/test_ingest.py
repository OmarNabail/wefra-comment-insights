import shutil

import pytest

from pipeline.config import PROJECT_ROOT
from pipeline.ingest import DeliveryError, read_delivery

DATA = PROJECT_ROOT / "data"


def test_delivery_1_reads_all_files_with_raw_row_counts():
    d = read_delivery(DATA / "delivery_1")
    counts = {name: len(df) for name, df in d.tables.items()}
    # raw counts, duplicates included (cleaning removes them later)
    assert counts == {"products": 3, "campaigns": 10, "posts": 73, "comments": 3105}
    assert d.name == "delivery_1"
    assert d.warnings == []


def test_delivery_2_has_no_products_file():
    d = read_delivery(DATA / "delivery_2")
    assert set(d.tables) == {"campaigns", "posts", "comments"}
    assert len(d.tables["comments"]) == 514


def test_values_are_kept_exactly_as_delivered():
    comments = read_delivery(DATA / "delivery_1").tables["comments"]
    # every column is text, nothing converted
    assert all(dtype == object for dtype in comments.dtypes)
    # placeholders are kept, not turned into empty values
    assert (comments["comment_text"] == "NULL").any()
    # German thousands separators are kept as text
    campaigns = read_delivery(DATA / "delivery_1").tables["campaigns"]
    assert "25.000" in set(campaigns["budget_eur"])


def test_multiline_comment_stays_one_row():
    comments = read_delivery(DATA / "delivery_1").tables["comments"]
    assert comments["comment_text"].str.contains("\n").any()


def test_checksum_is_stable_and_detects_changes(tmp_path):
    copy = tmp_path / "delivery_x"
    shutil.copytree(DATA / "delivery_2", copy)
    first = read_delivery(copy).checksum
    assert read_delivery(copy).checksum == first
    with open(copy / "posts.csv", "a", encoding="utf-8") as f:
        f.write("PO9999,C01,Instagram,2026-01-01 10:00,1,1\n")
    assert read_delivery(copy).checksum != first


def test_missing_column_is_an_error(tmp_path):
    (tmp_path / "products.csv").write_text("product_id,product_name\nP01,X\n", encoding="utf-8")
    with pytest.raises(DeliveryError, match="missing columns"):
        read_delivery(tmp_path)


def test_folder_without_known_files_is_an_error(tmp_path):
    (tmp_path / "notes.csv").write_text("a\n1\n", encoding="utf-8")
    with pytest.raises(DeliveryError, match="No known CSV files"):
        read_delivery(tmp_path)


def test_unknown_file_and_column_give_warnings(tmp_path):
    (tmp_path / "products.csv").write_text(
        "product_id,product_name,category,form,active_ingredient,launch_date,colour\n"
        "P01,X,c,f,i,2025-01-01,red\n",
        encoding="utf-8",
    )
    (tmp_path / "notes.csv").write_text("a\n1\n", encoding="utf-8")
    d = read_delivery(tmp_path)
    assert any("notes.csv" in w for w in d.warnings)
    assert any("colour" in w for w in d.warnings)
    assert "colour" not in d.tables["products"].columns
