import csv

import pytest
from sqlalchemy import insert, update

from pipeline import db
from pipeline.export import COLUMNS, export_classified


@pytest.fixture
def classified(engine):
    with engine.begin() as conn:
        d = conn.execute(insert(db.deliveries).values(name="d", path="p", checksum="c")
                         .returning(db.deliveries.c.delivery_id)).scalar_one()
        for cid, topic, flag, reason in [
            ("CM000002", "other", False, "nice, \"quoted\" ad"),
            ("CM000001", "side_effect", True, "Übelkeit\nnach der Tablette"),
        ]:
            conn.execute(insert(db.comments).values(comment_id=cid, text_hash="h1",
                                                    first_delivery_id=d, last_delivery_id=d))
            conn.execute(insert(db.classifications).values(
                comment_id=cid, text_hash="h1", topic=topic, sentiment="negative", side_effect_flag=flag,
                reason=reason, flag_source="llm", model="m", prompt_version="p"))
    return engine


def read(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def test_exact_columns_and_rows(classified, tmp_path):
    result = export_classified(classified, tmp_path / "output")
    rows = read(result.path)
    assert result.path.name == "classified_comments.csv"
    assert rows[0] == ["comment_id", "topic", "sentiment", "side_effect_flag", "reason"] == COLUMNS
    assert rows[1:] == [
        ["CM000001", "side_effect", "negative", "true", "Übelkeit nach der Tablette"],
        ["CM000002", "other", "negative", "false", 'nice, "quoted" ad'],
    ]
    assert (result.rows, result.waiting) == (2, 0)


def test_export_is_rewritten_not_appended(classified, tmp_path):
    export_classified(classified, tmp_path)
    assert len(read(export_classified(classified, tmp_path).path)) == 3


def test_comment_with_an_outdated_result_is_waiting(classified, tmp_path):
    with classified.begin() as conn:
        conn.execute(update(db.comments).where(db.comments.c.comment_id == "CM000002").values(text_hash="h2"))
    result = export_classified(classified, tmp_path)
    assert (result.rows, result.waiting) == (1, 1)


def test_no_results_gives_only_the_header(engine, tmp_path):
    assert read(export_classified(engine, tmp_path).path) == [COLUMNS]
