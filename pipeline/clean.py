"""Small cleaning functions, each fixing one kind of mess.

They work on single raw string values and never guess silently: a value that
cannot be understood raises CleaningError, so the caller can log it.
All rules (formats, spellings, placeholders) come from config/cleaning.json.
"""

import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from pipeline.config import load_json_config


class CleaningError(ValueError):
    """A raw value could not be understood."""


@lru_cache(maxsize=1)
def rules() -> dict:
    return load_json_config("cleaning.json")


# --- Dates and times ---------------------------------------------------------


def parse_timestamp(raw: str) -> datetime | None:
    """Any of the export's timestamp formats -> timezone-aware UTC datetime.
    Empty -> None."""
    return parse_timestamp_with_format(raw)[0]


def parse_timestamp_with_format(raw: str) -> tuple[datetime | None, str | None]:
    """Like parse_timestamp, but also says which format was recognised."""
    value = raw.strip()
    if not value:
        return None, None
    r = rules()

    if value.isdigit() and len(value) == r["epoch_seconds_digits"]:
        return datetime.fromtimestamp(int(value), tz=timezone.utc), "epoch seconds"

    for fmt in r["utc_timestamp_formats"]:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc), fmt
        except ValueError:
            pass

    local = ZoneInfo(r["local_timezone"])
    for fmt in r["local_timestamp_formats"]:
        try:
            parsed = datetime.strptime(value, fmt).replace(tzinfo=local)
            return parsed.astimezone(timezone.utc), fmt
        except ValueError:
            pass

    raise CleaningError(f"unknown timestamp format: {raw!r}")


def parse_date(raw: str) -> date | None:
    return parse_date_with_format(raw)[0]


def parse_date_with_format(raw: str) -> tuple[date | None, str | None]:
    value = raw.strip()
    if not value:
        return None, None
    for fmt in rules()["date_formats"]:
        try:
            return datetime.strptime(value, fmt).date(), fmt
        except ValueError:
            pass
    raise CleaningError(f"unknown date format: {raw!r}")


# --- Numbers and IDs ---------------------------------------------------------


def parse_int(raw: str) -> int | None:
    """'25000' or German '25.000' -> 25000. Empty -> None."""
    value = raw.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    sep = re.escape(rules()["thousands_separator"])
    if re.fullmatch(rf"\d{{1,3}}({sep}\d{{3}})+", value):
        return int(re.sub(sep, "", value))
    raise CleaningError(f"not a whole number: {raw!r}")


def normalize_id(raw: str, kind: str) -> str:
    """'P1' -> 'P01' for kind 'product_id' (widths from config)."""
    spec = rules()["id_formats"][kind]
    match = re.fullmatch(rf"{re.escape(spec['prefix'])}(\d+)", raw.strip(), flags=re.IGNORECASE)
    if not match:
        raise CleaningError(f"not a valid {kind}: {raw!r}")
    number = match.group(1)
    if len(number) > spec["digits"]:
        raise CleaningError(f"{kind} has too many digits: {raw!r}")
    return f"{spec['prefix']}{int(number):0{spec['digits']}d}"


def parse_age_range(raw: str) -> tuple[int, int] | tuple[None, None]:
    """'18-45' -> (18, 45). Empty -> (None, None)."""
    value = raw.strip()
    if not value:
        return None, None
    match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", value)
    if not match:
        raise CleaningError(f"not an age range: {raw!r}")
    low, high = int(match.group(1)), int(match.group(2))
    if low > high:
        raise CleaningError(f"age range is reversed: {raw!r}")
    return low, high


# --- Categories --------------------------------------------------------------


@lru_cache(maxsize=1)
def _platform_lookup() -> dict[str, str]:
    return {
        spelling.lower(): canonical
        for canonical, spellings in rules()["platforms"].items()
        for spelling in spellings
    }


def normalize_platform(raw: str) -> str:
    """'Insta', 'IG', 'instagram' -> 'instagram'."""
    key = raw.strip().lower()
    try:
        return _platform_lookup()[key]
    except KeyError:
        raise CleaningError(f"unknown platform: {raw!r}") from None


def normalize_ingredient(raw: str) -> str | None:
    """'Diphenhydramine HCl 50 mg' -> 'diphenhydramine' (for openFDA searches)."""
    value = raw.strip().lower()
    if not value:
        return None
    r = rules()
    units = "|".join(re.escape(u) for u in r["ingredient_dose_units"])
    value = re.sub(rf"\d+(?:[.,]\d+)?\s*(?:{units})(?=\s|$)", " ", value)
    words = [w for w in value.split() if w not in r["ingredient_strip_words"]]
    return " ".join(words) or None


# --- Comment text ------------------------------------------------------------


def _mojibake_bytes(text: str) -> bytes | None:
    """Turn wrongly decoded text back into the bytes it came from.

    Covers both common mistakes: UTF-8 read as Latin-1 ('fÃ¼r', '12,99â¬')
    and UTF-8 read as Windows-1252 ('Itâ€™s', '12,99â‚¬'). Windows-1252 is tried
    first per character; characters it cannot encode fall back to Latin-1.
    None if a character fits neither (e.g. a real emoji): then the text is not
    mojibake."""
    out = bytearray()
    for char in text:
        try:
            out += char.encode("cp1252")
        except UnicodeEncodeError:
            if ord(char) > 0xFF:
                return None
            out.append(ord(char))
    return bytes(out)


def fix_mojibake(text: str) -> str:
    """Repair UTF-8 text that was wrongly decoded as Latin-1 or Windows-1252.

    Correct text never changes: a real 'ü', '€', '’' or emoji cannot survive
    the round trip back to valid UTF-8, so the repair is only applied when it
    fully succeeds."""
    raw = _mojibake_bytes(text)
    if raw is None:
        return text
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return text


def unescape_html(text: str) -> str:
    """'&lt;3' -> '<3', '&amp;' -> '&'."""
    return html.unescape(text)


def is_placeholder(text: str) -> bool:
    """'NULL', 'n/a', blank -> True (the comment has no text)."""
    return text.strip().lower() in rules()["empty_text_placeholders"]


@dataclass
class CleanText:
    text: str | None  # None = no real text
    fixes: list[str] = field(default_factory=list)  # what was changed, for the issue log


def clean_text(raw: str) -> CleanText:
    """Apply every text fix in order and report which ones changed something."""
    if is_placeholder(raw):
        return CleanText(None, ["placeholder"] if raw.strip() else ["empty"])

    fixes = []
    text = raw
    for name, fix in (
        ("mojibake", fix_mojibake),
        ("html_entities", unescape_html),
        ("whitespace", str.strip),
    ):
        fixed = fix(text)
        if fixed != text:
            fixes.append(name)
            text = fixed

    if is_placeholder(text):  # e.g. whitespace around 'NULL'
        return CleanText(None, fixes + ["placeholder"])
    return CleanText(text, fixes)


def text_hash(text: str | None) -> str:
    """Fingerprint of the cleaned text: changes only when the words change."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()
