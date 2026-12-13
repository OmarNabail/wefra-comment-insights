"""Process one delivery folder: python main.py data/delivery_1"""

import argparse
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy.exc import OperationalError

from pipeline.config import PROVIDERS, ConfigError, load_settings

try:  # these modules read config/*.json when imported
    from pipeline.classify import classify_comments, flag_counts
    from pipeline.clean_delivery import clean_delivery
    from pipeline.db import get_engine, init_db
    from pipeline.enrich_fda import enrich_products
    from pipeline.export import export_classified
    from pipeline.ingest import DeliveryError, read_delivery
    from pipeline.issue_report import write_issues_csv
    from pipeline.llm import get_provider
    from pipeline.llm.base import ProviderSetupError
    from pipeline.load import load_delivery
    from pipeline.prompt import load_prompt
except ConfigError as err:
    print(f"Config error: {err}", file=sys.stderr)
    sys.exit(2)

# Exit codes, also used by watch.py
EXIT_OK = 0
EXIT_FAILED = 1  # temporary or setup problem: try again later
EXIT_BAD_INPUT = 2  # wrong configuration or a folder that can't be read
EXIT_INCOMPLETE = 3  # loaded, but some comments still need an AI result: run again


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
    # Print each line at once, also when the output goes to a file or another program
    # (otherwise Python holds it back and a long AI run shows no progress).
    sys.stdout.reconfigure(line_buffering=True)
    args = parse_args(argv)

    try:
        settings = load_settings(provider_override=args.provider)
    except ConfigError as err:
        print(f"Config error: {err}", file=sys.stderr)
        return EXIT_BAD_INPUT

    try:
        raw = read_delivery(args.delivery)
    except DeliveryError as err:
        print(f"Delivery error: {err}", file=sys.stderr)
        return EXIT_BAD_INPUT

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
        return EXIT_FAILED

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

    prompt = load_prompt(settings.prompt_file)
    provider = get_provider(settings, prompt)
    print(f"Classifying with {provider.name} ({provider.model}), prompt {prompt.version}"
          + (", all comments again (--reclassify)" if args.reclassify else ""))
    try:
        c = classify_comments(engine, provider, prompt.version, settings.llm_batch_size,
                              reclassify=args.reclassify, progress=print)
    except ProviderSetupError as err:  # wrong API key or model name: nothing could be classified
        print(f"AI setup error: {err}\nCheck GEMINI_API_KEY and GEMINI_MODEL in .env.", file=sys.stderr)
        return EXIT_FAILED
    print(f"  {c.pending} comments needed a result: {c.empty} empty, {c.texts_sent} distinct texts "
          f"sent in {c.ai_requests} AI requests")
    for why in c.retries:
        print(f"  retry: {why}")
    if c.by_source:
        print("  flagged in this run: " + ", ".join(f"{n} by {s}" for s, n in sorted(c.by_source.items())))
    if c.stopped_for_quota:
        print(f"  daily AI quota used up: {c.left_for_next_run} comments wait for the next run")
    totals = flag_counts(engine)
    print(f"Possible side effects in the database: {sum(totals.values())} "
          f"({', '.join(f'{n} by {s}' for s, n in sorted(totals.items()))})")
    export = export_classified(engine, settings.output_dir)
    print(f"Exported {export.rows} classified comments to {export.path}")
    if export.waiting:
        print(f"  {export.waiting} comments have no result yet; run the same command again to continue")
    if totals["failsafe"]:
        print(f"  {totals['failsafe']} comments could not be classified and are flagged for review; "
              "run the same command again to retry them")
    return EXIT_INCOMPLETE if export.waiting or totals["failsafe"] else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
