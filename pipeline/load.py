"""Load a cleaned delivery into Postgres.

- Idempotent: loading the same delivery twice changes nothing.
- Incremental: a comment is "changed" only if its cleaned text changed (text_hash);
  only new and changed comments will need the LLM.
- Never loses a version: replaced text goes to comment_revisions, and an incoming
  version that is older than the stored one never overwrites it.
- Links (product_id, campaign_id, post_id) are filled only when the parent exists;
  earlier orphans are re-linked as soon as their parent arrives.
Everything happens in one transaction: a failed load leaves the database unchanged.
"""

from dataclasses import asdict, dataclass, field
from datetime import datetime

from sqlalchemy import Connection, Engine, Table, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from pipeline import db
from pipeline.clean_delivery import CleanDelivery, Issue
from pipeline.ingest import RawDelivery


@dataclass
class LoadResult:
    delivery_id: int
    rerun: bool  # this delivery name was loaded before
    rows: dict[str, int] = field(default_factory=dict)  # rows written per table
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    older_ignored: int = 0
    orphans: int = 0  # comments of this delivery whose post is unknown
    relinked: int = 0  # earlier records linked now that their parent arrived
    issues: list[Issue] = field(default_factory=list)

    def summary(self) -> dict:
        data = asdict(self)
        data["issues"] = len(self.issues)
        return data


# --- helpers -----------------------------------------------------------------

CHUNK = 1000  # rows per statement: Postgres allows ~65k parameters per statement


def _chunks(rows: list[dict]):
    for i in range(0, len(rows), CHUNK):
        yield rows[i : i + CHUNK]


def _upsert(conn: Connection, table: Table, rows: list[dict], key: str, keep: tuple[str, ...] = ()) -> int:
    """Insert rows, or update them if the key exists. Columns in `keep` are never
    overwritten on update (e.g. the delivery a comment was first seen in)."""
    if not rows:
        return 0
    columns = [c for c in rows[0] if c != key and c not in keep]
    for chunk in _chunks(rows):
        stmt = pg_insert(table).values(chunk)
        conn.execute(stmt.on_conflict_do_update(index_elements=[key], set_={c: stmt.excluded[c] for c in columns}))
    return len(rows)


def _link(conn, rows, ref_col, id_col, parent: Table, parent_key: str, table_name, row_key, issues):
    """Fill the foreign key from the reference only if the parent exists."""
    refs = {r[ref_col] for r in rows if r[ref_col]}
    existing = set(
        conn.execute(select(parent.c[parent_key]).where(parent.c[parent_key].in_(refs))).scalars()
    ) if refs else set()
    for row in rows:
        ref = row[ref_col]
        row[id_col] = ref if ref in existing else None
        if ref and ref not in existing:
            issues.append(Issue(
                table_name, row[row_key], ref_col, "missing_parent", ref,
                f"kept without link: {parent.name} {ref} does not exist (yet); "
                "linked automatically if it arrives in a later delivery",
            ))


def _relink(conn, child: Table, ref_col, id_col, parent: Table, parent_key, child_key, issues) -> int:
    """Link earlier records whose parent exists now."""
    linked = conn.execute(
        update(child)
        .where(child.c[id_col].is_(None), child.c[ref_col].in_(select(parent.c[parent_key])))
        .values({id_col: child.c[ref_col]})
        .returning(child.c[child_key], child.c[ref_col])
    ).all()
    for record_id, ref in linked:
        issues.append(Issue(child.name, record_id, ref_col, "relinked", ref,
                            f"linked to {parent.name} {ref}, which exists now"))
    return len(linked)


def _is_newer(incoming: datetime | None, stored: datetime | None) -> bool:
    """Should an incoming version with different text replace the stored one?"""
    if incoming is None and stored is None:
        return True  # no edit times: the later delivery wins (logged)
    if incoming is None:
        return False  # stored was edited, incoming is an unedited (older) text
    if stored is None:
        return True
    return incoming >= stored


def _revision(row, delivery_id) -> dict:
    return dict(comment_id=row["comment_id"], text_clean=row["text_clean"],
                text_hash=row["text_hash"], edited_at=row["edited_at"], delivery_id=delivery_id)


# --- steps -------------------------------------------------------------------


def _register_delivery(conn: Connection, raw: RawDelivery, issues) -> tuple[int, bool]:
    t = db.deliveries
    existing = conn.execute(select(t.c.delivery_id, t.c.checksum).where(t.c.name == raw.name)).first()
    if existing is None:
        delivery_id = conn.execute(
            t.insert().values(name=raw.name, path=str(raw.path), checksum=raw.checksum).returning(t.c.delivery_id)
        ).scalar_one()
        return delivery_id, False
    if existing.checksum != raw.checksum:
        issues.append(Issue("deliveries", raw.name, "checksum", "delivery_changed", existing.checksum,
                            "the folder's files changed since the last load: loaded again"))
    conn.execute(
        update(t).where(t.c.delivery_id == existing.delivery_id)
        .values(path=str(raw.path), checksum=raw.checksum, started_at=func.now(), finished_at=None)
    )
    return existing.delivery_id, True


def _load_comments(conn, rows, superseded, delivery_id, result: LoadResult):
    c = db.comments
    stored = {
        r.comment_id: r
        for r in conn.execute(
            select(c.c.comment_id, c.c.text_clean, c.c.text_hash, c.c.edited_at)
            .where(c.c.comment_id.in_([r["comment_id"] for r in rows]))
        )
    } if rows else {}

    # Link every incoming comment first, so orphans are counted and logged even
    # when the comment itself is an ignored older version.
    _link(conn, rows, "post_ref", "post_id", db.posts, "post_id", "comments", "comment_id", result.issues)
    result.orphans = sum(1 for r in rows if r["post_id"] is None)

    to_write, revisions = [], []
    for row in rows:
        row["first_delivery_id"] = delivery_id
        row["last_delivery_id"] = delivery_id
        old = stored.get(row["comment_id"])
        if old is None:
            result.new += 1
        elif old.text_hash == row["text_hash"]:
            result.unchanged += 1  # likes etc. are still updated, the LLM is not needed
        elif _is_newer(row["edited_at"], old.edited_at):
            result.changed += 1
            revisions.append(_revision(old._asdict(), delivery_id))
            if row["edited_at"] is None and old.edited_at is None:
                result.issues.append(Issue("comments", row["comment_id"], "comment_text", "changed_without_edit_time",
                                           old.text_clean, "text changed but neither version has an edit time: "
                                           "the later delivery wins, the old text is kept as history"))
        else:
            result.older_ignored += 1
            revisions.append(_revision(row, delivery_id))
            result.issues.append(Issue("comments", row["comment_id"], "comment_text", "older_version_ignored",
                                       row["text_raw"], f"stored version (edited at {old.edited_at}) is newer: "
                                       "kept it, the incoming version is saved as history"))
            continue
        to_write.append(row)

    result.rows["comments"] = _upsert(conn, c, to_write, "comment_id", keep=("first_delivery_id",))

    revisions += [_revision(r, delivery_id) for r in superseded]
    for chunk in _chunks(revisions):
        conn.execute(pg_insert(db.comment_revisions).values(chunk).on_conflict_do_nothing(
            constraint="uq_revision_version"))
    result.rows["comment_revisions"] = len(revisions)


def _save_issues(conn, delivery_id, issues):
    """Replace this delivery's issue log, so a re-run doesn't duplicate it."""
    conn.execute(delete(db.data_issues).where(db.data_issues.c.delivery_id == delivery_id))
    if issues:
        conn.execute(db.data_issues.insert(), [dict(delivery_id=delivery_id, **asdict(i)) for i in issues])


def load_delivery(engine: Engine, raw: RawDelivery, cleaned: CleanDelivery) -> LoadResult:
    with engine.begin() as conn:
        issues = list(cleaned.issues)
        delivery_id, rerun = _register_delivery(conn, raw, issues)
        result = LoadResult(delivery_id=delivery_id, rerun=rerun, issues=issues)
        t = cleaned.tables

        result.rows["products"] = _upsert(conn, db.products, t.get("products", []), "product_id")

        campaigns = t.get("campaigns", [])
        _link(conn, campaigns, "product_ref", "product_id", db.products, "product_id", "campaigns", "campaign_id", issues)
        result.rows["campaigns"] = _upsert(conn, db.campaigns, campaigns, "campaign_id")

        posts = t.get("posts", [])
        _link(conn, posts, "campaign_ref", "campaign_id", db.campaigns, "campaign_id", "posts", "post_id", issues)
        result.rows["posts"] = _upsert(conn, db.posts, posts, "post_id")

        _load_comments(conn, t.get("comments", []), cleaned.superseded.get("comments", []), delivery_id, result)

        result.relinked = (
            _relink(conn, db.campaigns, "product_ref", "product_id", db.products, "product_id", "campaign_id", issues)
            + _relink(conn, db.posts, "campaign_ref", "campaign_id", db.campaigns, "campaign_id", "post_id", issues)
            + _relink(conn, db.comments, "post_ref", "post_id", db.posts, "post_id", "comment_id", issues)
        )

        _save_issues(conn, delivery_id, issues)
        conn.execute(
            update(db.deliveries).where(db.deliveries.c.delivery_id == delivery_id)
            .values(finished_at=func.now(), summary=result.summary())
        )
    return result
