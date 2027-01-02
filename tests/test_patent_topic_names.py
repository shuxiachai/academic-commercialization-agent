"""A free patent place goes to a patent whose title has only the topic's own name (#1926)."""

from __future__ import annotations

from datetime import date
from itertools import cycle

import pytest

from academic_agent import source_pipeline as pipeline
from academic_agent.run_spec import SearchPlan
from api.retrieval_health import run_lanes
from tests.test_source_pipeline import (
    MatchingCrossref, _LONG_PATENT_SNIPPET, _NullArXiv, _NullLens, _NullOpenAlex, _NullPubMed, _NullS2, fake_search,
)

_TOPIC = "Wolbachia mosquitoes against dengue"
_PAPERS = (
    "Releasing Wolbachia mosquitoes against dengue in a large city",
    "How stable are Wolbachia mosquitoes against dengue after many years",
    "The cost of a programme with Wolbachia mosquitoes against dengue",
)
_PHAGE = ("US11268100B2", "Phage-mediated manipulation of Wolbachia")
_KEPT = ("US100", "Mosquitoes that do not carry dengue")


def _paper(title, index):
    words = f"{title}. This study reports measurements over several years and what they mean for later use.".split()
    return {"title": title, "doi": f"https://doi.org/10.1234/paper-{index}", "publication_date": "2026-01-01",
            "abstract_inverted_index": {f"{word}{place}" if word in words[:place] else word: [place]
                                        for place, word in enumerate(words)},
            "primary_location": {"source": {"display_name": "Journal"}}, "cited_by_count": 9}


def _collect(*rows, topic=_TOPIC, papers=_PAPERS, places=8, aliases=()):
    """A run whose papers have these titles and whose patent searches find these (number, title) rows."""
    openalex = _NullOpenAlex()
    openalex.last_error = None
    openalex.fetch_referenced_works = lambda *_, **__: []
    openalex.search = lambda *_, **__: [_paper(title, index) for index, title in enumerate(papers)]

    # Eight results of one search are read; further rows are found by the next one.
    pages = cycle([rows[start:start + 8] for start in range(0, len(rows), 8)])

    def search(query):
        if "site:patents" not in query and "patent applicant" not in query:
            return fake_search(query)
        return {"organic": [{"title": f"{number} - {title}", "link": f"https://patents.google.com/patent/{number}/en",
                             "snippet": _LONG_PATENT_SNIPPET} for number, title in next(pages)]}

    return pipeline.collect_source_collection(
        topic, searcher=search, crossref=MatchingCrossref(), openalex=openalex, s2=_NullS2(), pubmed=_NullPubMed(),
        arxiv=_NullArXiv(), lens=_NullLens(), url_checker=lambda url: (True, ""), minimum_sources=3,
        maximum_sources=places, accessed_date=date(2026, 7, 2), patent_applicant_lookup=lambda url: ([], "none"),
        search_plan=SearchPlan(search_topic=topic, aliases=aliases))


def _numbers(collection):
    return [source.title.split(" - ")[0] for source in collection.patent_sources]


def _row(collection):
    rows = [row for row in collection.audit if row.query.startswith("[Patent-Names]")]
    assert len(rows) <= 1
    return rows[0] if rows else None


def test_a_patent_that_only_names_the_topic_takes_a_free_place_and_the_audit_says_why():
    collection = _collect(_PHAGE, _KEPT, ("US200", "Net for a fish farm"))
    assert _numbers(collection) == ["US100", "US11268100B2"]
    row = _row(collection)
    assert row.query == "[Patent-Names] free places filled with titles that name the topic (wolbachia)"
    # The row names the patent by the id it has in the report's list.
    assert (row.accepted_source_ids, [s.source_id for s in collection.patent_sources]) == (["P2"], ["P1", "P2"])
    assert "Patent-Names" not in run_lanes(collection.model_dump(mode="json"))
    assert pipeline._search_sent(row.query) is None


def test_a_patent_kept_today_is_never_pushed_out():
    full = [(f"US{n}", f"Mosquitoes against dengue, trap number {n}") for n in range(300, 308)]
    collection = _collect(_PHAGE, *full)
    assert _numbers(collection) == [number for number, _ in full]
    assert set(_row(collection).rejected_reasons) == {"no free place: 'US11268100B2 - Phage-mediated manipulation of Wolbachia'"}


def test_free_places_are_filled_in_the_order_the_patents_were_found():
    collection = _collect(("US501", "Culture of Wolbachia"), _KEPT, _PHAGE, ("US502", "Wolbachia strains"), places=3)
    assert _numbers(collection) == ["US100", "US501", "US11268100B2"]
    assert "no free place: 'US502 - Wolbachia strains'" in _row(collection).rejected_reasons


def test_one_invention_is_added_once():
    collection = _collect(_KEPT, ("US11268100B2", _PHAGE[1]), ("EP3000000A1", _PHAGE[1]), _PHAGE)
    assert _numbers(collection) == ["US100", "US11268100B2"]
    assert any(note.startswith("duplicate patent family (same invention as US11268100B2)")
               for note in _row(collection).rejected_reasons)


def test_a_patent_kept_by_an_alias_is_not_pushed_out_by_a_named_one():
    """The last filter keeps a patent without a word of the topic only while no other has one."""
    papers = [f"Passenger transport by Hyperloop {rest}" for rest in (
        "between two distant cities", "compared with fast trains", "under a strict safety regime")]
    rows = ("US600", "Evacuated tube trains with sliding doors"), (
        "EP4103440B1", "Method of docking and undocking a hyperloop vehicle")
    collection = _collect(*rows, topic="Hyperloop passenger transport", papers=papers, aliases=("Evacuated tube trains",))
    assert _numbers(collection) == ["US600", "EP4103440B1"]


def test_an_ordinary_word_of_the_topic_lets_no_patent_in():
    papers = ("Progress in battery recycling for electric vehicles", "How battery recycling lowers the cost of cobalt",
              "Thermal methods in battery recycling at large plants")
    collection = _collect(("US700", "Recycling a spent battery"), ("US701", "Holder for a battery"),
                          topic="Battery recycling", papers=papers)
    assert _numbers(collection) == ["US700"] and _row(collection) is None


@pytest.mark.parametrize(("topic", "name", "title", "waits"), [
    ("Prussian blue cathode for sodium cells", "prussian", "Prussian pigment for paint", True),
    ("Prussian blue cathode for sodium cells", "prussian", "Prussian anode and its use", False),
    ("Prussian blue cathode for sodium cells", "prussian", "Prussianised pigment for paint", False),
    ("Battery-free RFID sensing", "battery", "Battery holder", False),
    ("LK-99 room-temperature superconductor", "lk-99", "Synthesis of LK\u201199", True),
])
def test_only_a_whole_name_waits_and_the_battery_checks_still_apply(topic, name, title, waits):
    waiting = []
    kept, [audit] = pipeline._collect_domain(
        "patent", ["q"], lambda _query: {"organic": [{
            "title": title, "link": "https://patents.google.com/patent/US800/en", "snippet": _LONG_PATENT_SNIPPET}]},
        MatchingCrossref(), lambda url: (True, ""), date(2026, 7, 2), topic,
        minimum_sources=0, maximum_sources=8, topic_names={name}, named_titles=waiting)
    assert kept == [] and len(audit.rejected_reasons) == 1
    assert [source.title for source in waiting] == ([f"US800 - {title}"] if waits else [])


@pytest.mark.parametrize("typed_in_another_script", [False, True])
def test_the_names_are_handed_out_for_every_topic_and_papers_use_them_only_for_another_script(typed_in_another_script):
    only_the_name = "Wolbachia: a short history"
    openalex = _NullOpenAlex()
    openalex.fetch_referenced_works = lambda *_, **__: []
    openalex.search = lambda *_, **__: [_paper(title, index) for index, title in enumerate([*_PAPERS, only_the_name])]
    names = set()
    papers, _ = pipeline._collect_academic_primary(
        _TOPIC, openalex, _NullS2(), date(2026, 7, 2), maximum_sources=8, pubmed=_NullPubMed(), arxiv=_NullArXiv(),
        names_from_titles=typed_in_another_script, topic_names=names)
    assert names == {"wolbachia"}
    assert (only_the_name in [paper.title for paper in papers]) is typed_in_another_script
