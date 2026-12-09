"""Clean a whole delivery: every row goes through the small cleaners in clean.py,
duplicates are resolved, and every change is written down as an Issue.

The result is ready to load: one list of row dicts per table (keys = database
columns) plus the issue log. Nothing here touches the database.
"""

from dataclasses import dataclass, field

from pipeline import clean
from pipeline.clean import CleaningError
from pipeline.ingest import RawDelivery


@dataclass
class Issue:
    table_name: str
    record_id: str | None
    column_name: str | None
    issue_type: str
    raw_value: str | None
    action: str


@dataclass
class CleanDelivery:
    name: str
    tables: dict[str, list[dict]]  # the current version of every record
    issues: list[Issue] = field(default_factory=list)
    # Older versions of records delivered twice with different content.
    # Never thrown away: comments go to the comment_revisions history.
    superseded: dict[str, list[dict]] = field(default_factory=dict)


class _Cleaner:
    """Cleans one table's rows and records every change it makes."""

    def __init__(self, table: str, issues: list[Issue]):
        self.table = table
        self.issues = issues
        self.record_id: str | None = None

    def log(self, column, issue_type, raw, action):
        self.issues.append(Issue(self.table, self.record_id, column, issue_type, raw, action))

    # Each method returns the clean value, or None if the raw value could not be
    # understood (that is logged, never silently dropped).

    def own_id(self, column: str, raw: str, kind: str) -> str | None:
        """The row's own ID: the only required value. None means: skip the row."""
        try:
            value = clean.normalize_id(raw, kind)
        except CleaningError as err:
            self.log(column, "invalid_id", raw, f"row skipped (a record cannot be stored without its ID): {err}")
            return None
        if value != raw:
            self.log(column, "id_format", raw, f"normalised to {value}")
        return value

    def ref(self, column: str, raw: str, kind: str) -> str | None:
        """A link to a parent record. Never drops the row: an unreadable
        reference is kept as written, and the link is made at load time only
        if the parent exists."""
        if not raw.strip():
            self.log(column, "missing_reference", raw, "no reference: row kept, not linked")
            return None
        try:
            value = clean.normalize_id(raw, kind)
        except CleaningError as err:
            value = raw.strip()
            self.log(column, "invalid_reference", raw, f"row kept, reference stored as written and not linked: {err}")
            return value
        if value != raw:
            self.log(column, "id_format", raw, f"normalised to {value}")
        return value

    def timestamp(self, column: str, raw: str):
        try:
            value, fmt = clean.parse_timestamp_with_format(raw)
        except CleaningError as err:
            self.log(column, "invalid_timestamp", raw, f"stored as NULL: {err}")
            return None
        if fmt and fmt not in clean.rules()["standard_timestamp_formats"]:
            self.log(column, "timestamp_format", raw, f"read as {fmt}, stored as {value.isoformat()}")
        return value

    def date(self, column: str, raw: str):
        try:
            value, fmt = clean.parse_date_with_format(raw)
        except CleaningError as err:
            self.log(column, "invalid_date", raw, f"stored as NULL: {err}")
            return None
        if fmt and fmt not in clean.rules()["standard_date_formats"]:
            self.log(column, "date_format", raw, f"read as {fmt}, stored as {value.isoformat()}")
        return value

    def integer(self, column: str, raw: str, missing_ok: bool = False):
        try:
            value = clean.parse_int(raw)
        except CleaningError as err:
            self.log(column, "invalid_number", raw, f"stored as NULL: {err}")
            return None
        if value is None and not missing_ok:
            self.log(column, "missing_value", raw, "stored as NULL (unknown), not 0")
        elif value is not None and str(value) != raw.strip():
            self.log(column, "number_format", raw, f"German thousands separator: stored as {value}")
        return value

    def platform(self, column: str, raw: str) -> str | None:
        if not raw.strip():
            self.log(column, "missing_value", raw, "stored as NULL (unknown)")
            return None
        try:
            value = clean.normalize_platform(raw)
        except CleaningError:
            value = raw.strip().lower()
            self.log(
                column, "unknown_platform", raw,
                f"kept as {value!r}; if it is another spelling of a known platform, add it to config/cleaning.json",
            )
            return value
        if raw.strip().lower() != value:  # case-only differences are not an issue
            self.log(column, "platform_alias", raw, f"normalised to {value}")
        return value

    def plain(self, column: str, raw: str) -> str | None:
        value = raw.strip()
        if value != raw:
            self.log(column, "whitespace", raw, "trimmed")
        return value or None

    def age_range(self, column: str, raw: str):
        try:
            return clean.parse_age_range(raw)
        except CleaningError as err:
            self.log(column, "invalid_age_range", raw, f"stored as NULL: {err}")
            return None, None


_TEXT_ACTIONS = {
    "mojibake": "repaired broken encoding (UTF-8 read as Latin-1)",
    "html_entities": "decoded HTML entities",
    "whitespace": "trimmed whitespace and line breaks",
    "placeholder": "placeholder means no text: stored as NULL, not sent to the LLM",
    "empty": "empty text: stored as NULL, not sent to the LLM",
}


def _clean_products(rows, issues):
    c = _Cleaner("products", issues)
    out = []
    for r in rows:
        c.record_id = r["product_id"]
        pid = c.own_id("product_id", r["product_id"], "product_id")
        if pid is None:
            continue
        c.record_id = pid
        out.append(
            dict(
                product_id=pid,
                name=c.plain("product_name", r["product_name"]),
                category=c.plain("category", r["category"]),
                form=c.plain("form", r["form"]),
                active_ingredient_raw=c.plain("active_ingredient", r["active_ingredient"]),
                ingredient=clean.normalize_ingredient(r["active_ingredient"]),
                launch_date=c.date("launch_date", r["launch_date"]),
            )
        )
    return out


def _clean_campaigns(rows, issues):
    c = _Cleaner("campaigns", issues)
    out = []
    for r in rows:
        c.record_id = r["campaign_id"]
        cid = c.own_id("campaign_id", r["campaign_id"], "campaign_id")
        if cid is None:
            continue
        c.record_id = cid
        age_min, age_max = c.age_range("target_age", r["target_age"])
        out.append(
            dict(
                campaign_id=cid,
                product_ref=c.ref("product_id", r["product_id"], "product_id"),
                name=c.plain("campaign_name", r["campaign_name"]),
                start_date=c.date("start_date", r["start_date"]),
                end_date=c.date("end_date", r["end_date"]),
                budget_eur=c.integer("budget_eur", r["budget_eur"]),
                target_age_min=age_min,
                target_age_max=age_max,
            )
        )
    return out


def _clean_posts(rows, issues):
    c = _Cleaner("posts", issues)
    out = []
    for r in rows:
        c.record_id = r["post_id"]
        pid = c.own_id("post_id", r["post_id"], "post_id")
        if pid is None:
            continue
        c.record_id = pid
        out.append(
            dict(
                post_id=pid,
                campaign_ref=c.ref("campaign_id", r["campaign_id"], "campaign_id"),
                platform=c.platform("platform", r["platform"]),
                published_at=c.timestamp("published_at", r["published_at"]),
                impressions=c.integer("impressions", r["impressions"]),
                likes=c.integer("likes", r["likes"]),
            )
        )
    return out


def _clean_comments(rows, issues):
    c = _Cleaner("comments", issues)
    out = []
    for r in rows:
        c.record_id = r["comment_id"]
        cid = c.own_id("comment_id", r["comment_id"], "comment_id")
        if cid is None:
            continue
        c.record_id = cid
        text = clean.clean_text(r["comment_text"])
        for fix in text.fixes:
            c.log("comment_text", fix, r["comment_text"], _TEXT_ACTIONS[fix])
        out.append(
            dict(
                comment_id=cid,
                post_ref=c.ref("post_id", r["post_id"], "post_id"),
                author_handle=c.plain("author_handle", r["author_handle"]),
                created_at=c.timestamp("created_at", r["created_at"]),
                edited_at=c.timestamp("edited_at", r["edited_at"]),
                text_raw=r["comment_text"],
                text_clean=text.text,
                text_hash=clean.text_hash(text.text),
                likes=c.integer("likes", r["likes"]),
            )
        )
    return out


def _deduplicate(table: str, key: str, rows: list[dict], issues: list[Issue]) -> tuple[list[dict], list[dict]]:
    """Drop exact duplicates. For the same ID with different content, the most
    recently edited version becomes the current one (later in the file wins a
    tie) and the other is returned as superseded, so it can be kept as history."""
    kept: dict[str, dict] = {}
    superseded: list[dict] = []
    for row in rows:
        rid = row[key]
        if rid not in kept:
            kept[rid] = row
            continue
        old = kept[rid]
        comparable = lambda r: {k: v for k, v in r.items() if k != "text_raw"}  # noqa: E731
        if comparable(row) == comparable(old):
            issues.append(Issue(table, rid, None, "duplicate_row", None, "exact duplicate dropped"))
            continue
        old_edit, new_edit = old.get("edited_at"), row.get("edited_at")
        newer = new_edit is not None and (old_edit is None or new_edit >= old_edit)
        winner, loser = (row, old) if newer or (old_edit == new_edit) else (old, row)
        kept[rid] = winner
        superseded.append(loser)
        issues.append(
            Issue(
                table, rid, None, "conflicting_duplicate",
                loser.get("text_raw"),
                f"same ID twice with different content: the version edited at "
                f"{winner.get('edited_at')} is current, the other is kept as history",
            )
        )
    return list(kept.values()), superseded


_TABLES = {
    # table: (row cleaner, primary key)
    "products": (_clean_products, "product_id"),
    "campaigns": (_clean_campaigns, "campaign_id"),
    "posts": (_clean_posts, "post_id"),
    "comments": (_clean_comments, "comment_id"),
}


def clean_delivery(raw: RawDelivery) -> CleanDelivery:
    issues: list[Issue] = []
    tables: dict[str, list[dict]] = {}
    superseded: dict[str, list[dict]] = {}
    for table, (cleaner, key) in _TABLES.items():
        if table not in raw.tables:
            continue
        rows = cleaner(raw.tables[table].to_dict("records"), issues)
        tables[table], older = _deduplicate(table, key, rows, issues)
        if older:
            superseded[table] = older
    # A row delivered twice logs the same fix twice: keep each issue once.
    unique = list({(i.table_name, i.record_id, i.column_name, i.issue_type, i.raw_value): i for i in issues}.values())
    return CleanDelivery(name=raw.name, tables=tables, issues=unique, superseded=superseded)
