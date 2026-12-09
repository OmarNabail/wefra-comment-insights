"""Write the data-issue log of a delivery to a CSV file that opens in Excel."""

import csv
from dataclasses import asdict, fields
from pathlib import Path

from pipeline.clean_delivery import Issue

COLUMNS = [f.name for f in fields(Issue)]


def write_issues_csv(delivery_name: str, issues: list[Issue], output_dir: Path) -> Path:
    """output/data_issues/<delivery>.csv, one row per issue. Rewritten on every run."""
    folder = output_dir / "data_issues"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{delivery_name}.csv"
    # utf-8-sig so Excel shows umlauts and emoji correctly
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for issue in issues:
            writer.writerow(asdict(issue))
    return path
