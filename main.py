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
    from pipeline.enrich_fda import enrich_products
    from pipeline.ingest import DeliveryError, read_delivery
    from pipeline.issue_report import write_issues_csv
    from pipeline.load import load_delivery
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

    engine = get_engine(settings.database_url)
    try:
        init_db(engine)
        result = load_delivery(engine, raw, cleaned)
    except OperationalError as err:
        print(
            "Cannot reach the database. Is Docker running? "
            "(scripts/start-docker.ps1)\n"
            f"{err.orig}",
            file=sys.stderr,
        )
        return 1

    print(f"Loaded into the database{' (re-run of this delivery)' if result.rerun else ''}:")
    print(f"  comments: {result.new} new, {result.changed} changed, {result.unchanged} unchanged, "
          f"{result.older_ignored} older versions ignored")
    print(f"  orphans in this delivery: {result.orphans}, re-linked earlier records: {result.relinked}")
    print(f"Data issues found and handled: {len(result.issues)}")
    for (table, issue_type), n in sorted(Counter((i.table_name, i.issue_type) for i in result.issues).items()):
        print(f"  {table:10} {issue_type:24} {n}")
    print(f"Issue log: {write_issues_csv(raw.name, result.issues, settings.output_dir)} "
          "(also in the data_issues table)")

    print("openFDA: most reported side effects per active ingredient")
    for r in enrich_products(engine):
        if r.status == "ok":
            print(f"  {r.product_id} {r.ingredient}: {', '.join(t.lower() for t in r.terms[:5])}, ...")
        elif r.status == "failed":
            print(f"  {r.product_id} {r.ingredient}: openFDA not reachable, kept earlier results "
                  f"({r.error})")
        else:
            print(f"  {r.product_id}: {'no reports found' if r.status == 'no_reports' else 'no ingredient'}")
    # Still to come: LLM classification, CSV export.
    return 0


if __name__ == "__main__":
    sys.exit(main())
