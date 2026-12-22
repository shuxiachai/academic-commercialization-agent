"""An EU decision about a medicine asks the EMA before the FDA (#1167)."""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest

from academic_agent.eu_jurisdiction import _EU_NAMES, is_eu_jurisdiction
from academic_agent.language import TopicSearchPlan
from academic_agent.source_pipeline import _ema_first, _queries, collect_source_collection
from tests.test_source_pipeline import (
    MatchingCrossref,
    _NullArXiv,
    _NullLens,
    _NullOpenAlex,
    _NullPubMed,
    _NullS2,
    fake_search,
)


@pytest.mark.parametrize("jurisdiction", [
    "France", "프랑스", "Deutschland", "欧盟", "EU", "France (EU)", "France et Belgique",
    "法国、德国", "l'Allemagne", "the Netherlands", "Les Pays-Bas", "Latvia and Estonia",
])
def test_an_eu_jurisdiction_is_recognised_in_any_language(jurisdiction):
    assert is_eu_jurisdiction(jurisdiction) is True


@pytest.mark.parametrize(
    "name", [name for group in _EU_NAMES for name in group.split("|")]
)
def test_every_name_on_the_list_is_recognised(name):
    assert is_eu_jurisdiction(name) is True


@pytest.mark.parametrize("jurisdiction", [
    None, "", "United States", "UK", "Europe", "outside the EU", "France and the United States",
])
def test_a_jurisdiction_outside_or_beyond_the_eu_is_not(jurisdiction):
    assert is_eu_jurisdiction(jurisdiction) is False


def _regulator_queries(topic: str, jurisdiction: str | None) -> list[str]:
    market = _queries(
        topic, weight_profile="biomedical",
        ema_first=_ema_first(topic, "biomedical", jurisdiction),
    )["market"]
    return [query for query in market if "site:fda.gov" in query or "site:ema.europa.eu" in query]


@pytest.mark.parametrize("topic", [
    "Anti-CD19 CAR-T cell therapy for relapsed or refractory diffuse large B-cell lymphoma",
    "dissolving microneedle patches for needle-free vaccine delivery",
])
def test_the_ema_comes_first_for_an_eu_medicine(topic):
    queries = _regulator_queries(topic, "France")
    assert len(queries) == 2
    assert "site:ema.europa.eu" in queries[0]
    # The text of both queries stays as it is; only their order changes.
    assert sorted(queries) == sorted(_regulator_queries(topic, None))


@pytest.mark.parametrize("topic", [
    "Biodegradable magnesium alloy orthopedic implants",
    "Robot-assisted surgical interventions",
    "companion diagnostic for cancer treatment",
])
def test_the_fda_stays_first_for_devices_and_diagnostics(topic):
    queries = _regulator_queries(topic, "France")
    assert queries and "site:fda.gov" in queries[0]


MEDICINE = "Anti-CD19 CAR-T cell therapy for relapsed or refractory diffuse large B-cell lymphoma"
FDA_PAGE = "https://www.fda.gov/vaccines-blood-biologics/cellular-gene-therapy-products/kymriah"
EMA_DOCUMENT = "https://www.ema.europa.eu/en/documents/scientific-guideline/car-t-cells-guideline_en.pdf"
EMA_PRODUCT = "https://www.ema.europa.eu/en/medicines/human/EPAR/breyanzi"


_PAPERS = (
    ("Anti-CD19 CAR-T cell therapy outcomes in relapsed diffuse large B-cell lymphoma",
     "This multicentre study reports anti-CD19 CAR-T cell therapy response rates and durability "
     "for relapsed or refractory diffuse large B-cell lymphoma across treated hospital cohorts."),
    ("Cytokine release syndrome after CAR-T cell therapy for refractory B-cell lymphoma",
     "Safety analysis of cytokine release syndrome and neurotoxicity in patients given anti-CD19 "
     "CAR-T cell therapy for refractory diffuse large B-cell lymphoma in routine practice."),
    ("Manufacturing turnaround of autologous CAR-T cells for diffuse large B-cell lymphoma",
     "We measure vein-to-vein time, manufacturing failures and bridging therapy for autologous "
     "anti-CD19 CAR-T cell therapy in relapsed diffuse large B-cell lymphoma patients."),
)


def _work(index: int, title: str, abstract: str) -> dict:
    inverted: dict[str, list[int]] = {}
    for position, word in enumerate(abstract.split()):
        inverted.setdefault(word, []).append(position)
    return {
        "title": title,
        "doi": f"https://doi.org/10.1234/car-t-{index}",
        "abstract_inverted_index": inverted,
        "primary_location": {"source": {"display_name": "Haematology Journal"}},
        "publication_date": "2025-01-01",
        "cited_by_count": 10 + index,
        "topics": [],
    }


class _MedicineOpenAlex(_NullOpenAlex):
    """Three papers on the topic, so that academic retrieval succeeds."""

    def search(self, query: str, *args, **kwargs) -> list:  # type: ignore[override]
        return [_work(index, title, abstract) for index, (title, abstract) in enumerate(_PAPERS, 1)]

    def fetch_referenced_works(self, *args, **kwargs) -> list:
        return []

    def fetch_works_by_ids(self, *args, **kwargs) -> list:
        return []


_SNIPPET = (
    "Anti-CD19 CAR-T cell therapy for relapsed or refractory diffuse large B-cell lymphoma: "
    "authorisation status, treated patients, hospital centres and commercial supply, item {}."
)


def _row(title: str, link: str, index: int) -> dict:
    return {"title": title, "link": link, "snippet": _SNIPPET.format(index)}


_NEWS = [
    _row(f"{MEDICINE} hospital rollout {index}", f"https://www.news-site-{index}.com/news/car-t-rollout", index)
    for index in (1, 2)
]


def _collect(jurisdiction: str | None, *, ema_results: bool = True):
    searched: list[str] = []

    def search(query: str) -> dict:
        searched.append(query)
        if "site:fda.gov" in query:
            return {"organic": [_row(f"{MEDICINE} approval", FDA_PAGE, 10)]}
        if "site:ema.europa.eu" in query:
            if not ema_results:
                return {"organic": []}
            # A general document comes first, as in the production run.
            return {"organic": [_row(f"{MEDICINE} guideline", EMA_DOCUMENT, 11),
                                _row(f"{MEDICINE} Breyanzi EPAR", EMA_PRODUCT, 12)]}
        if "site:patents" in query or " DOI" in query or "review journal" in query:
            return fake_search(query)
        return {"organic": _NEWS}

    plan = TopicSearchPlan(search_topic=MEDICINE, aliases=())
    with patch("academic_agent.language.plan_topic_search", return_value=plan):
        collection = collect_source_collection(
            MEDICINE,
            searcher=search,
            crossref=MatchingCrossref(),
            openalex=_MedicineOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 12, 21),
            weight_profile="biomedical",
            jurisdiction=jurisdiction,
        )
    urls = [str(source.url) for source in collection.market_sources]
    regulator_queries = sorted(q for q in searched if "site:fda.gov" in q or "site:ema.europa.eu" in q)
    return urls, regulator_queries


def test_an_eu_decision_keeps_the_ema_product_page():
    urls, _ = _collect("France")
    assert EMA_PRODUCT in urls
    assert FDA_PAGE not in urls and EMA_DOCUMENT not in urls


def test_an_eu_decision_falls_back_to_the_fda_without_an_ema_result():
    urls, _ = _collect("France", ema_results=False)
    assert FDA_PAGE in urls


@pytest.mark.parametrize("jurisdiction", ["United States", None])
def test_other_decisions_keep_the_fda_page(jurisdiction):
    urls, _ = _collect(jurisdiction)
    assert FDA_PAGE in urls
    assert EMA_PRODUCT not in urls and EMA_DOCUMENT not in urls


def test_the_same_queries_and_number_of_market_sources_in_every_case():
    runs = [_collect("France"), _collect("France", ema_results=False),
            _collect("United States"), _collect(None)]
    assert len({tuple(queries) for _, queries in runs}) == 1
    assert len({len(urls) for urls, _ in runs}) == 1
