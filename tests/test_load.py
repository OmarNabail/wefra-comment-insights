"""Loading into Postgres: incremental, idempotent, never loses a version (task 6)."""

import csv

from sqlalchemy import func, select

from pipeline import db
from pipeline.clean_delivery import clean_delivery
from pipeline.config import PROJECT_ROOT
from pipeline.ingest import load_format, read_delivery
from pipeline.load import load_delivery

DATA = PROJECT_ROOT / "data"


def load(engine, folder):
    raw = read_delivery(folder)
    return load_delivery(engine, raw, clean_delivery(raw))


def count(engine, table, *where):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table).where(*where)).scalar()


def comment(engine, comment_id):
    with engine.connect() as conn:
        return conn.execute(select(db.comments).where(db.comments.c.comment_id == comment_id)).one()


# --- the real deliveries -----------------------------------------------------


def test_delivery_1_loads_clean_counts(engine):
    result = load(engine, DATA / "delivery_1")
    assert (result.new, result.changed, result.unchanged) == (3030, 0, 0)
    assert result.orphans == 25
    assert [count(engine, t) for t in (db.products, db.campaigns, db.posts, db.comments)] == [3, 9, 72, 3030]
    assert count(engine, db.comments, db.comments.c.post_id.is_(None)) == 25


def test_loading_the_same_delivery_twice_changes_nothing(engine):
    first = load(engine, DATA / "delivery_1")
    second = load(engine, DATA / "delivery_1")
    assert second.rerun
    assert (second.new, second.changed, second.unchanged) == (0, 0, 3030)
    assert count(engine, db.comments) == 3030
    assert count(engine, db.comment_revisions) == 0
    # the issue log is replaced, not doubled
    assert count(engine, db.data_issues) == len(first.issues)


def test_delivery_2_is_incremental(engine):
    load(engine, DATA / "delivery_1")
    result = load(engine, DATA / "delivery_2")
    assert (result.new, result.changed, result.unchanged, result.older_ignored) == (434, 30, 39, 0)
    assert count(engine, db.comments) == 3030 + 434
    assert count(engine, db.comment_revisions) == 30  # every replaced text is kept


def test_delivery_2_twice_needs_no_llm(engine):
    load(engine, DATA / "delivery_1")
    load(engine, DATA / "delivery_2")
    again = load(engine, DATA / "delivery_2")
    assert (again.new, again.changed) == (0, 0)  # nothing new or changed: no LLM calls
    assert count(engine, db.comments) == 3464
    assert count(engine, db.comment_revisions) == 30


def test_cm000276_keeps_the_side_effect_edit_and_its_history(engine):
    load(engine, DATA / "delivery_1")
    load(engine, DATA / "delivery_2")
    assert "nauseous" in comment(engine, "CM000276").text_clean
    with engine.connect() as conn:
        history = conn.execute(
            select(db.comment_revisions.c.text_clean).where(db.comment_revisions.c.comment_id == "CM000276")
        ).scalars().all()
    assert len(history) == 1 and history[0].endswith("my mouth is like a desert every morning now")


def test_resending_an_old_delivery_does_not_overwrite_newer_edits(engine):
    load(engine, DATA / "delivery_1")
    load(engine, DATA / "delivery_2")
    resent = load(engine, DATA / "delivery_1")
    assert resent.older_ignored == 30
    assert "nauseous" in comment(engine, "CM000276").text_clean
    assert sum(i.issue_type == "older_version_ignored" for i in resent.issues) == 30
    assert count(engine, db.comment_revisions) == 30  # the old texts were already in history


# --- hand-made deliveries for cases the real data doesn't contain ------------


def write_delivery(folder, **tables):
    """write_delivery(path, comments=[{...}], posts=[{...}]) -> a delivery folder."""
    fmt = load_format()["files"]
    folder.mkdir(parents=True)
    for table, rows in tables.items():
        columns = fmt[table]["columns"]
        with (folder / fmt[table]["file"]).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            for row in rows:
                writer.writerow({c: row.get(c, "") for c in columns})
    return folder


def a_comment(**values):
    base = dict(comment_id="CM000001", post_id="PO0999", author_handle="a",
                created_at="2026-01-01 10:00:00", comment_text="hello", likes="1")
    return {**base, **values}


def test_orphan_is_relinked_when_its_post_arrives(engine, tmp_path):
    first = load(engine, write_delivery(tmp_path / "d_a", comments=[a_comment()]))
    assert first.orphans == 1
    second = load(engine, write_delivery(tmp_path / "d_b", posts=[dict(post_id="PO0999", campaign_id="C01",
                                                                       platform="IG", likes="0")]))
    assert comment(engine, "CM000001").post_id == "PO0999"
    assert any(i.issue_type == "relinked" and i.record_id == "CM000001" for i in second.issues)
    # the post's own campaign is missing: the post is kept, not linked
    assert any(i.issue_type == "missing_parent" and i.record_id == "PO0999" for i in second.issues)


def test_likes_change_without_text_change_is_not_a_change(engine, tmp_path):
    load(engine, write_delivery(tmp_path / "d_a", comments=[a_comment(likes="1")]))
    result = load(engine, write_delivery(tmp_path / "d_b", comments=[a_comment(likes="5", comment_text="  hello \n")]))
    assert (result.changed, result.unchanged) == (0, 1)
    assert comment(engine, "CM000001").likes == 5  # still updated


def test_text_change_without_edit_times_keeps_old_text_and_is_logged(engine, tmp_path):
    load(engine, write_delivery(tmp_path / "d_a", comments=[a_comment(comment_text="first")]))
    result = load(engine, write_delivery(tmp_path / "d_b", comments=[a_comment(comment_text="second")]))
    assert result.changed == 1
    assert comment(engine, "CM000001").text_clean == "second"
    assert count(engine, db.comment_revisions) == 1
    assert any(i.issue_type == "changed_without_edit_time" for i in result.issues)


def test_first_delivery_is_remembered(engine, tmp_path):
    a = load(engine, write_delivery(tmp_path / "d_a", comments=[a_comment()]))
    b = load(engine, write_delivery(tmp_path / "d_b", comments=[a_comment(likes="9")]))
    row = comment(engine, "CM000001")
    assert (row.first_delivery_id, row.last_delivery_id) == (a.delivery_id, b.delivery_id)


def test_changed_folder_is_detected_on_rerun(engine, tmp_path):
    folder = write_delivery(tmp_path / "d_a", comments=[a_comment()])
    load(engine, folder)
    with (folder / "comments.csv").open("a", encoding="utf-8", newline="") as f:
        f.write("CM000002,PO0999,b,2026-01-02 10:00:00,,new one,0\n")
    result = load(engine, folder)
    assert result.new == 1
    assert any(i.issue_type == "delivery_changed" for i in result.issues)
