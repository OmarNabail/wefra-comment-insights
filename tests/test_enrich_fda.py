"""openFDA enrichment, tested against a fake openFDA: the tests never use the network."""

import pytest
import requests
from sqlalchemy import insert, select

from pipeline import config
from pipeline.config import ConfigError
from pipeline.db import fda_reactions, products
from pipeline.enrich_fda import enrich_products, fda_config, search_query

CFG = {
    "url": "https://fda.example/event.json",
    "timeout_seconds": 5,
    "ingredient_field": "drug.name",
    "reaction_field": "reaction.exact",
    "extra_filters": {"hydrocortisone": ['drug.route:"061"']},
    "fetch_limit": 10,
    "top_n": 2,
    "noise_terms": ["OFF LABEL USE"],
}


class FakeResponse:
    def __init__(self, status_code, payload, url):
        self.status_code, self._payload, self.url = status_code, payload, url

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")


class FakeOpenFDA:
    """Answers per ingredient: a list of (term, count), a status code, or an exception."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def get(self, url, params, timeout):
        self.calls.append(params)
        ingredient = params["search"].split('"')[1]
        answer = self.answers[ingredient]
        if isinstance(answer, Exception):
            raise answer
        query_url = f"{url}?search={params['search']}"
        if isinstance(answer, int):
            return FakeResponse(answer, {"error": {}}, query_url)
        return FakeResponse(200, {"results": [{"term": t, "count": c} for t, c in answer]}, query_url)


@pytest.fixture(autouse=True)
def fake_config(monkeypatch):
    fda_config.cache_clear()
    monkeypatch.setattr("pipeline.enrich_fda.load_json_config", lambda name: dict(CFG))
    yield
    fda_config.cache_clear()


def add_products(engine, *rows):
    with engine.begin() as conn:
        conn.execute(insert(products), [{"product_id": p, "ingredient": i} for p, i in rows])


def stored(engine):
    with engine.connect() as conn:
        return conn.execute(
            select(fda_reactions.c.product_id, fda_reactions.c.term, fda_reactions.c.count,
                   fda_reactions.c.rank).order_by(fda_reactions.c.product_id, fda_reactions.c.rank)
        ).all()


def test_search_adds_extra_filters_for_the_ingredient():
    assert search_query("diphenhydramine", CFG) == 'drug.name:"diphenhydramine"'
    assert search_query("hydrocortisone", CFG) == 'drug.name:"hydrocortisone" AND drug.route:"061"'


def test_top_reactions_stored_with_noise_removed(engine):
    add_products(engine, ("P01", "diphenhydramine"))
    fake = FakeOpenFDA({"diphenhydramine": [("OFF LABEL USE", 90), ("SOMNOLENCE", 50),
                                             ("DRY MOUTH", 40), ("NAUSEA", 30)]})
    [result] = enrich_products(engine, fake)
    assert result.status == "ok"
    assert result.terms == ["SOMNOLENCE", "DRY MOUTH"]  # noise removed, then top_n = 2
    assert stored(engine) == [("P01", "SOMNOLENCE", 50, 1), ("P01", "DRY MOUTH", 40, 2)]
    assert fake.calls[0]["count"] == "reaction.exact"


def test_running_again_replaces_instead_of_adding(engine):
    add_products(engine, ("P01", "diphenhydramine"))
    enrich_products(engine, FakeOpenFDA({"diphenhydramine": [("SOMNOLENCE", 50)]}))
    enrich_products(engine, FakeOpenFDA({"diphenhydramine": [("SOMNOLENCE", 55), ("DRY MOUTH", 41)]}))
    assert stored(engine) == [("P01", "SOMNOLENCE", 55, 1), ("P01", "DRY MOUTH", 41, 2)]


def test_network_failure_keeps_earlier_results_and_other_products_continue(engine):
    add_products(engine, ("P01", "diphenhydramine"), ("P02", "calcium carbonate"))
    enrich_products(engine, FakeOpenFDA({"diphenhydramine": [("SOMNOLENCE", 50)],
                                         "calcium carbonate": [("NAUSEA", 9)]}))
    results = enrich_products(engine, FakeOpenFDA({
        "diphenhydramine": requests.ConnectionError("offline"),
        "calcium carbonate": [("CONSTIPATION", 12)],
    }))
    assert [r.status for r in results] == ["failed", "ok"]
    assert "offline" in results[0].error
    assert stored(engine) == [("P01", "SOMNOLENCE", 50, 1), ("P02", "CONSTIPATION", 12, 1)]


def test_server_error_is_a_failure_not_a_crash(engine):
    add_products(engine, ("P01", "diphenhydramine"))
    [result] = enrich_products(engine, FakeOpenFDA({"diphenhydramine": 500}))
    assert result.status == "failed"


def test_no_matching_reports_is_an_empty_result(engine):
    add_products(engine, ("P01", "unknownium"))
    [result] = enrich_products(engine, FakeOpenFDA({"unknownium": 404}))
    assert result.status == "no_reports"
    assert stored(engine) == []


def test_product_without_ingredient_is_skipped(engine):
    add_products(engine, ("P01", None))
    fake = FakeOpenFDA({})
    [result] = enrich_products(engine, fake)
    assert result.status == "skipped" and fake.calls == []


def test_shared_ingredient_fetched_once(engine):
    add_products(engine, ("P01", "diphenhydramine"), ("P02", "diphenhydramine"))
    fake = FakeOpenFDA({"diphenhydramine": [("SOMNOLENCE", 50)]})
    enrich_products(engine, fake)
    assert len(fake.calls) == 1
    assert [row[0] for row in stored(engine)] == ["P01", "P02"]


@pytest.mark.parametrize("change", [{"url": None}, {"top_n": 99}, {"noise_terms": "x"}])
def test_bad_config_is_reported(monkeypatch, change):
    monkeypatch.setattr("pipeline.enrich_fda.load_json_config", lambda name: {**CFG, **change})
    with pytest.raises(ConfigError, match="openfda.json"):
        fda_config()


def test_real_config_file_is_valid(monkeypatch):
    monkeypatch.setattr("pipeline.enrich_fda.load_json_config", config.load_json_config)
    cfg = fda_config()
    assert cfg["url"].startswith("https://")
    assert "OFF LABEL USE" in cfg["noise_terms"]
