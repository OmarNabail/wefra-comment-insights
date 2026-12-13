"""Export the final results: output/classified_comments.csv with exactly the brief's columns."""

import csv
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, func, select

from pipeline import db

# Exactly these columns in this order (a requirement of the brief).
COLUMNS = ["comment_id", "topic", "sentiment", "side_effect_flag", "reason"]
FILENAME = "classified_comments.csv"


@dataclass
class ExportResult:
    path: Path
    rows: int
    waiting: int  # comments without a current result (e.g. daily quota used up)


def export_classified(engine: Engine, output_dir: Path) -> ExportResult:
    """Write one row per comment, all deliveries together, ordered by comment_id.

    A comment whose text changed since it was classified is left out: its old
    result no longer describes the current text. It is counted as waiting.
    """
    c, cl = db.comments, db.classifications
    current = (c.c.comment_id == cl.c.comment_id) & (c.c.text_hash == cl.c.text_hash)
    with engine.connect() as conn:
        rows = conn.execute(
            select(*(cl.c[name] for name in COLUMNS)).select_from(cl.join(c, current)).order_by(cl.c.comment_id)
        ).all()
        total = conn.execute(select(func.count()).select_from(c)).scalar_one()

    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / FILENAME
    temporary = path.with_suffix(".tmp")  # a crash never leaves a half-written export
    # Plain utf-8, no BOM: a BOM would become part of the first column name in many tools.
    with temporary.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLUMNS)
        for r in rows:
            writer.writerow([r.comment_id, r.topic, r.sentiment,
                             "true" if r.side_effect_flag else "false", " ".join(r.reason.split())])
    temporary.replace(path)
    return ExportResult(path, len(rows), total - len(rows))
