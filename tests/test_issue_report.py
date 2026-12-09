import csv

from pipeline.clean_delivery import clean_delivery
from pipeline.config import PROJECT_ROOT
from pipeline.ingest import read_delivery
from pipeline.issue_report import COLUMNS, write_issues_csv


def test_issue_csv_has_one_row_per_issue(tmp_path):
    cleaned = clean_delivery(read_delivery(PROJECT_ROOT / "data" / "delivery_2"))
    path = write_issues_csv(cleaned.name, cleaned.issues, tmp_path)

    assert path == tmp_path / "data_issues" / "delivery_2.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(cleaned.issues)
    assert list(rows[0]) == COLUMNS
    assert any(r["record_id"] == "CM000276" and r["issue_type"] == "conflicting_duplicate" for r in rows)


def test_issue_csv_is_rewritten_not_appended(tmp_path):
    cleaned = clean_delivery(read_delivery(PROJECT_ROOT / "data" / "delivery_2"))
    write_issues_csv(cleaned.name, cleaned.issues, tmp_path)
    path = write_issues_csv(cleaned.name, cleaned.issues, tmp_path)
    with path.open(encoding="utf-8-sig", newline="") as f:
        assert len(list(csv.DictReader(f))) == len(cleaned.issues)
