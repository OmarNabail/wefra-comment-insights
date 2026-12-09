"""Process one delivery folder: python main.py data/delivery_1"""

import argparse
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy.exc import OperationalError

from pipeline.config import PROVIDERS, ConfigError, load_settings

try:  # these modules read config/*.json when imported
    from pipeline.clean_delivery import clean_delivery
    from pipeline.db import get_engine, init_db
    from pipeline.ingest import DeliveryError, read_delivery
    from pipeline.issue_report import write_issues_csv
except ConfigError as err:
    print(f"Config error: {err}", file=sys.stderr)
    sys.exit(2)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Load a delivery folder of CSV exports, clean it, classify the comments "
        "and export the results.",
    )
    parser.add_argument("delivery", type=Path, help="delivery folder, e.g. data/delivery_1")
    parser.add_argument(
        "--provider",
        choices=PROVIDERS,
        help="override LLM_PROVIDER from .env for this run",
    )
    parser.add_argument(
        "--reclassify",
        action="store_true",
        help="classify all comments again, not only new or changed ones",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        settings = load_settings(provider_override=args.provider)
    except ConfigError as err:
        print(f"Config error: {err}", file=sys.stderr)
        return 2

    try:
        raw = read_delivery(args.delivery)
    except DeliveryError as err:
        print(f"Delivery error: {err}", file=sys.stderr)
        return 2

    print(f"Delivery: {raw.name}")
    print(settings.describe())
    for table, df in raw.tables.items():
        print(f"  read {table}: {len(df)} rows")
    for warning in raw.warnings:
        print(f"  warning: {warning}")

    cleaned = clean_delivery(raw)
    print(f"Cleaned: {', '.join(f'{t} {len(r)}' for t, r in cleaned.tables.items())}")
    print(f"Data issues found and handled: {len(cleaned.issues)}")
    for (table, issue_type), n in sorted(Counter((i.table_name, i.issue_type) for i in cleaned.issues).items()):
        print(f"  {table:10} {issue_type:22} {n}")
    print(f"Issue log written to {write_issues_csv(cleaned, settings.output_dir)}")

    engine = get_engine(settings.database_url)
    try:
        init_db(engine)
    except OperationalError as err:
        print(
            "Cannot reach the database. Is Docker running? "
            "(scripts/start-docker.ps1)\n"
            f"{err.orig}",
            file=sys.stderr,
        )
        return 1
    print("Database ready.")
    # The pipeline stages (read, clean, load, enrich, classify, export) are added step by step.
    return 0


if __name__ == "__main__":
    sys.exit(main())
