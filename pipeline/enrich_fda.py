"""openFDA enrichment: the side effects reported most often for each product's ingredient.

One request per ingredient; openFDA does the counting (count=<reaction field>).
The results go into fda_reactions, so the report can put "what customers wrote"
next to "what the FDA receives reports about".

A network or API failure never stops the pipeline: the product is reported as
failed and its previously stored reactions stay as they were.
"""

from dataclasses import dataclass, field
from functools import lru_cache

import requests
from sqlalchemy import Engine, delete, insert, select

from pipeline.config import ConfigError, load_json_config
from pipeline.db import fda_reactions, products


@lru_cache(maxsize=1)
def fda_config() -> dict:
    cfg = load_json_config("openfda.json")
    required = {
        "url": str,
        "timeout_seconds": (int, float),
        "ingredient_field": str,
        "reaction_field": str,
        "extra_filters": dict,
        "fetch_limit": int,
        "top_n": int,
        "noise_terms": list,
    }
    for key, kind in required.items():
        if not isinstance(cfg.get(key), kind):
            raise ConfigError(f"config/openfda.json: '{key}' is missing or has the wrong type.")
    if cfg["top_n"] > cfg["fetch_limit"]:
        raise ConfigError("config/openfda.json: 'top_n' must not be larger than 'fetch_limit'.")
    return cfg


@dataclass
class ProductResult:
    product_id: str
    ingredient: str | None
    status: str  # "ok", "no_reports", "skipped" (no ingredient) or "failed"
    terms: list[str] = field(default_factory=list)
    error: str | None = None


def search_query(ingredient: str, cfg: dict) -> str:
    """openFDA search string, e.g. patient.drug.activesubstance.activesubstancename:"diphenhydramine"."""
    conditions = [f'{cfg["ingredient_field"]}:"{ingredient}"']
    conditions += cfg["extra_filters"].get(ingredient, [])
    return " AND ".join(conditions)


def fetch_reactions(ingredient: str, session: requests.Session, cfg: dict) -> tuple[list[dict], str]:
    """Return ([{"term", "count"}...] most reported first, noise removed) and the query URL.

    Raises requests.RequestException on network or API errors. openFDA answers
    404 "No matches found" when no report mentions the ingredient: that is an
    empty result, not an error.
    """
    params = {
        "search": search_query(ingredient, cfg),
        "count": cfg["reaction_field"],
        "limit": cfg["fetch_limit"],
    }
    response = session.get(cfg["url"], params=params, timeout=cfg["timeout_seconds"])
    if response.status_code == 404:
        return [], response.url
    response.raise_for_status()
    results = response.json().get("results", [])

    noise = {t.upper() for t in cfg["noise_terms"]}
    kept = [r for r in results if r["term"].upper() not in noise]
    kept.sort(key=lambda r: r["count"], reverse=True)
    return kept[: cfg["top_n"]], response.url


def enrich_products(engine: Engine, session: requests.Session | None = None) -> list[ProductResult]:
    """Fetch and store the top reactions for every product in the database."""
    cfg = fda_config()
    session = session or requests.Session()
    with engine.connect() as conn:
        rows = conn.execute(
            select(products.c.product_id, products.c.ingredient).order_by(products.c.product_id)
        ).all()

    fetched: dict[str, tuple[list[dict], str]] = {}  # products can share an ingredient
    results = []
    for product_id, ingredient in rows:
        if not ingredient:
            results.append(ProductResult(product_id, None, "skipped"))
            continue
        try:
            if ingredient not in fetched:
                fetched[ingredient] = fetch_reactions(ingredient, session, cfg)
        except (requests.RequestException, ValueError, KeyError) as err:
            # ValueError/KeyError: the answer was not the JSON shape we expect.
            results.append(ProductResult(product_id, ingredient, "failed", error=str(err)))
            continue

        reactions, url = fetched[ingredient]
        with engine.begin() as conn:  # replace this product's rows in one step
            conn.execute(delete(fda_reactions).where(fda_reactions.c.product_id == product_id))
            if reactions:
                conn.execute(insert(fda_reactions), [
                    {
                        "product_id": product_id,
                        "term": r["term"],
                        "count": r["count"],
                        "rank": rank,
                        "ingredient": ingredient,
                        "query_url": url,
                    }
                    for rank, r in enumerate(reactions, start=1)
                ])
        results.append(ProductResult(
            product_id, ingredient, "ok" if reactions else "no_reports",
            terms=[r["term"] for r in reactions],
        ))
    return results
