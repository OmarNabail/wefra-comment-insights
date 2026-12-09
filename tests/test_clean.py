from datetime import date, datetime, timezone

import pandas as pd
import pytest

from pipeline.clean import (
    CleaningError,
    clean_text,
    fix_mojibake,
    normalize_id,
    normalize_ingredient,
    normalize_platform,
    parse_age_range,
    parse_date,
    parse_int,
    parse_timestamp,
    text_hash,
)
from pipeline.config import PROJECT_ROOT
from pipeline.ingest import read_delivery


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


# --- timestamps: the 5 formats in the export ---------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        # local Berlin time, summer (UTC+2)
        ("2026-05-25 20:33:00", utc(2026, 5, 25, 18, 33)),
        # local Berlin time, winter (UTC+1), no seconds
        ("2025-10-20 17:03", utc(2025, 10, 20, 15, 3)),
        # German day.month
        ("01.12.2025 10:00", utc(2025, 12, 1, 9, 0)),
        # US month/day with AM/PM
        ("12/01/2025 03:05 PM", utc(2025, 12, 1, 14, 5)),
        ("12/01/2025 12:30 AM", utc(2025, 11, 30, 23, 30)),
        # Unix epoch seconds are already UTC
        ("1767225600", utc(2026, 1, 1, 0, 0)),
        # ISO with Z is already UTC
        ("2026-03-04T05:06:07Z", utc(2026, 3, 4, 5, 6, 7)),
    ],
)
def test_parse_timestamp(raw, expected):
    assert parse_timestamp(raw) == expected


def test_parse_timestamp_empty_is_none():
    assert parse_timestamp("") is None
    assert parse_timestamp("  ") is None


@pytest.mark.parametrize("raw", ["yesterday", "2026-13-01 10:00", "32.01.2026 10:00", "123"])
def test_parse_timestamp_rejects_garbage(raw):
    with pytest.raises(CleaningError):
        parse_timestamp(raw)


def test_parse_date_both_formats():
    assert parse_date("2025-12-01") == date(2025, 12, 1)
    assert parse_date("01.12.2025") == date(2025, 12, 1)  # C02's start date
    assert parse_date("") is None
    with pytest.raises(CleaningError):
        parse_date("12/01/2025")  # not a format campaigns use


# --- numbers, ids, ranges ----------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [("25000", 25000), ("25.000", 25000), ("86.073", 86073), ("1.209.190", 1209190), ("", None), (" 7 ", 7)],
)
def test_parse_int(raw, expected):
    assert parse_int(raw) == expected


@pytest.mark.parametrize("raw", ["25.0", "2.5", "abc", "-3", "25,000"])
def test_parse_int_rejects_ambiguous(raw):
    with pytest.raises(CleaningError):
        parse_int(raw)


@pytest.mark.parametrize(
    "raw, kind, expected",
    [
        ("P1", "product_id", "P01"),
        ("P01", "product_id", "P01"),
        ("p3", "product_id", "P03"),
        ("C7", "campaign_id", "C07"),
        ("PO11", "post_id", "PO0011"),
        ("CM000276", "comment_id", "CM000276"),
    ],
)
def test_normalize_id(raw, kind, expected):
    assert normalize_id(raw, kind) == expected


@pytest.mark.parametrize("raw, kind", [("X01", "product_id"), ("P", "product_id"), ("P123", "product_id")])
def test_normalize_id_rejects(raw, kind):
    with pytest.raises(CleaningError):
        normalize_id(raw, kind)


def test_parse_age_range():
    assert parse_age_range("18-45") == (18, 45)
    assert parse_age_range("") == (None, None)
    with pytest.raises(CleaningError):
        parse_age_range("45-18")


# --- categories --------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Instagram", "instagram"), ("Insta", "instagram"), ("IG", "instagram"),
        ("FB", "facebook"), ("facebook", "facebook"),
        ("TikTok", "tiktok"), ("YT", "youtube"), (" YouTube ", "youtube"),
    ],
)
def test_normalize_platform(raw, expected):
    assert normalize_platform(raw) == expected


def test_unknown_platform_is_an_error():
    with pytest.raises(CleaningError):
        normalize_platform("MySpace")


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Diphenhydramine HCl 50 mg", "diphenhydramine"),
        ("Calcium Carbonate 680mg", "calcium carbonate"),
        ("hydrocortisone 1%", "hydrocortisone"),
    ],
)
def test_normalize_ingredient(raw, expected):
    assert normalize_ingredient(raw) == expected


# --- comment text ------------------------------------------------------------


def test_fix_mojibake_repairs_double_encoding():
    assert fix_mojibake("fÃ¼r") == "für"
    assert fix_mojibake("12,99â\x82¬") == "12,99€"
    assert fix_mojibake("geeignet? ð\x9f\x99\x8f") == "geeignet? 🙏"


def test_fix_mojibake_repairs_windows_1252_variant():
    assert fix_mojibake("Itâ€™s great") == "It’s great"
    assert fix_mojibake("12,99â‚¬") == "12,99€"
    assert fix_mojibake("fÃ¼r Ã„rger") == "für Ärger"


@pytest.mark.parametrize(
    "good",
    ["für", "ganz normal", "Super 👍", "Ärger über Größe", "Preis 9.95€", "It’s fine", "Trademark™ – ok", "naïve café"],
)
def test_fix_mojibake_never_changes_correct_text(good):
    assert fix_mojibake(good) == good


def test_clean_text_html_and_whitespace():
    result = clean_text("   Love it &lt;3 &amp; more  \n")
    assert result.text == "Love it <3 & more"
    assert result.fixes == ["html_entities", "whitespace"]


@pytest.mark.parametrize("raw", ["NULL", "null", "n/a", "N/A", "", "   ", "  NULL \n"])
def test_clean_text_placeholders_mean_no_text(raw):
    assert clean_text(raw).text is None


def test_clean_text_leaves_clean_text_alone():
    result = clean_text("Hilft super, danke...")
    assert result.text == "Hilft super, danke..."  # '...' is style, not truncation
    assert result.fixes == []


def test_text_hash_ignores_whitespace_only_changes():
    a = clean_text("Mir war schwindelig").text
    b = clean_text("  Mir war schwindelig \n").text
    assert text_hash(a) == text_hash(b)
    assert text_hash(a) != text_hash(clean_text("Mir war schwindelig (edited)").text)


# --- every real value in both deliveries must clean --------------------------


@pytest.fixture(scope="module")
def raw():
    deliveries = [read_delivery(PROJECT_ROOT / "data" / f"delivery_{i}") for i in (1, 2)]
    return {
        table: pd.concat([d.tables[table] for d in deliveries if table in d.tables])
        for table in ("products", "campaigns", "posts", "comments")
    }


def test_all_real_timestamps_parse(raw):
    values = list(raw["comments"].created_at) + list(raw["comments"].edited_at) + list(raw["posts"].published_at)
    parsed = [parse_timestamp(v) for v in values]
    real = [p for p in parsed if p is not None]
    assert all(utc(2025, 1, 1) < p < utc(2027, 1, 1) for p in real)


def test_all_real_dates_parse(raw):
    for column in ("start_date", "end_date"):
        assert all(parse_date(v) for v in raw["campaigns"][column])
    assert all(parse_date(v) for v in raw["products"].launch_date)


def test_all_real_numbers_parse(raw):
    for v in list(raw["campaigns"].budget_eur) + list(raw["posts"].impressions) + list(raw["posts"].likes):
        parse_int(v)
    for v in raw["comments"].likes:
        parse_int(v)


def test_all_real_ids_and_platforms_normalize(raw):
    assert {normalize_id(v, "product_id") for v in raw["campaigns"].product_id} == {"P01", "P02", "P03"}
    assert {normalize_platform(v) for v in raw["posts"].platform} == {"instagram", "facebook", "tiktok", "youtube"}
    for v in raw["comments"].comment_id:
        normalize_id(v, "comment_id")
    for v in raw["comments"].post_id:
        normalize_id(v, "post_id")


def test_no_mojibake_left_after_cleaning(raw):
    cleaned = [clean_text(v).text or "" for v in raw["comments"].comment_text]
    assert not any("Ã" in t or "â\x82" in t or "ð\x9f" in t for t in cleaned)
    assert not any("&lt;" in t or "&amp;" in t for t in cleaned)
