"""One document is one source, whichever search path found it.

A run on a Chinese topic failed after both other analysts had finished: two of
its market sources had one address. The evidence guardrail refuses such a pair,
the analyst is given its sources and cannot drop one, so all three attempts
were refused. The sources below are made up; the address has the same shape.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest

from academic_agent import source_pipeline
from academic_agent.evidence import EvidenceReport, EvidenceSource, validate_evidence_report
from academic_agent.language import TopicSearchPlan
from academic_agent.source_clients import SerperClient, TavilyClient
from academic_agent.source_pipeline import (
    _document_keys,
    _drop_repeated_documents,
    _is_same_paper_title,
    collect_source_collection,
)
from api import retrieval_health
from tests.test_market_selection import TOPIC, _collect, _news, _reasons, _result
from tests.test_source_pipeline import (
    MatchingCrossref,
    _NullArXiv,
    _NullLens,
    _NullOpenAlex,
    _NullPubMed,
    _NullS2,
    fake_search,
)

RAW_TOPIC = "测试主题的商业化评估"
SHORT = "http://www.example-news.com/news/progress/32922.html"
REPORT = "https://www.grandviewresearch.com/industry-analysis/test-commercialization-topic-market"


def _short(url: str = SHORT, n: int = 1) -> dict:
    return {**_news(n), "title": f"Pilot line {n} enters commercialization stage", "link": url}


def _source(source_id: str, url: str | None = None, doi: str | None = None, **extra) -> EvidenceSource:
    return EvidenceSource(
        source_id=source_id, title=f"Test commercialization source {source_id}", url=url, doi=doi,
        publisher="Publisher", accessed_date=date(2026, 12, 27), source_type="reputable_news",
        evidence_summary="A made-up source about the commercialization of the test topic, long enough to be kept.",
        **extra,
    )


def _errors(sources: list[EvidenceSource], prefix: str = "M") -> list[str]:
    """What the guardrail that ended the run says of a domain's sources."""
    return validate_evidence_report(EvidenceReport.model_construct(sources=sources, findings=[]), prefix)


def _run(monkeypatch, search, *, client_type: type = SerperClient, minimum: int = 2, maximum: int = 8,
         topic: str = RAW_TOPIC, **clients):
    """The whole collector on a stand-in search client; also returns every (native, query) asked."""
    asked: list[tuple[bool, str]] = []

    class Client(client_type):
        def __init__(self, native: bool) -> None:
            self.native = native

        def search(self, query: str) -> dict:
            asked.append((self.native, query))
            if "site:patents" in query or " DOI" in query or "review journal" in query \
                    or "efficiency stability" in query:
                return fake_search(query)
            return {"organic": search(query, self.native)}

    monkeypatch.setattr(source_pipeline, "default_web_search_client", lambda **locale: Client(bool(locale)))
    given = {"crossref": MatchingCrossref(), "openalex": _NullOpenAlex(), "s2": _NullS2(), "lens": _NullLens(),
             "pubmed": _NullPubMed(), "arxiv": _NullArXiv(), **clients}
    with patch("academic_agent.language.plan_topic_search", return_value=TopicSearchPlan(search_topic=TOPIC)):
        collection = collect_source_collection(
            topic, url_checker=lambda url: (True, ""), minimum_sources=minimum, maximum_sources=maximum,
            accessed_date=date(2026, 12, 27), **given,
        )
    for prefix in "APM":
        assert _errors(collection.sources_for_prefix(prefix), prefix) == []
    return collection, asked


def _urls(collection) -> list[str]:
    return [str(source.url) for source in collection.market_sources]


# ── What one document is ───────────────────────────────────────────────────


@pytest.mark.parametrize("other", [
    SHORT,
    SHORT.replace("http://", "https://"),
    SHORT.replace("www.example-news.com", "WWW.Example-News.com"),
    SHORT.replace(".com/", ".com:80/"),
    SHORT + "/",
    SHORT + "#comments",
])
def test_one_address_is_one_document(other):
    assert _document_keys(_source("M1", SHORT)) == _document_keys(_source("M2", other))


@pytest.mark.parametrize("other", [
    SHORT.replace("32922", "32923"),
    SHORT + "?page=2",
    SHORT.replace("/progress/", "/reports/"),
    SHORT.replace("www.example-news.com", "www.other-news.com"),
])
def test_another_article_is_another_document(other):
    """Its title and its text are the same here: neither makes two addresses one."""
    first, second = _source("M1", SHORT), _source("M2", other)
    second.title = first.title
    assert not _document_keys(first) & _document_keys(second)
    assert _drop_repeated_documents([first, second], "market", []) == [first, second]


@pytest.mark.parametrize(("first", "second"), [
    ({"url": SHORT}, {"url": SHORT + "/"}),
    ({"url": SHORT}, {"url": SHORT + "#top"}),
    ({"url": "https://www.example-news.com:443/a?b=1"}, {"url": "https://www.example-news.com/a?b=1"}),
    ({"doi": "10.1234/Test-1"}, {"url": SHORT, "doi": "10.1234/test-1"}),
    ({"url": SHORT, "doi": "10.1234/a"}, {"url": SHORT, "doi": "10.1234/b"}),
])
def test_whatever_the_guardrail_refuses_is_one_document(first, second):
    pair = [_source("M1", **first), _source("M2", **second)]
    assert _errors(pair), "the guardrail refuses this pair"
    assert _document_keys(pair[0]) & _document_keys(pair[1])


# ── The last check ─────────────────────────────────────────────────────────


def test_the_last_check_keeps_the_first_and_says_what_it_dropped():
    """The third repeats the first's address. The fifth has its DOI in common only with the dropped
    third, so it stays; the sixth repeats the second's DOI at another address."""
    sources = [_source("M1", SHORT), _source("M2", REPORT, "10.1234/x"), _source("M3", SHORT, "10.1234/z"),
               _source("M4", SHORT.replace("32922", "32923")), _source("M5", SHORT.replace("32922", "7"), "10.1234/z"),
               _source("M6", REPORT + "-2", "10.1234/x")]
    audits: list = []
    kept = _drop_repeated_documents(sources, "market", audits)
    assert [s.source_id for s in kept] == ["M1", "M2", "M4", "M5"] and _errors(kept) == []
    assert [(a.domain, a.query, a.result_count, a.accepted_source_ids, a.rejected_reasons) for a in audits] == [
        ("market", "[Duplicate-Check]", 2, [], [f"duplicate source: {SHORT}", "duplicate source: 10.1234/x"])]
    assert retrieval_health.run_lanes({"audit": [audits[0].model_dump()]}) == {}, "not a search lane"


def test_the_last_check_writes_nothing_when_nothing_repeats():
    audits: list = []
    assert _drop_repeated_documents([], "patent", audits) == []
    sources = [_source("M1", SHORT), _source("M2", REPORT)]
    assert _drop_repeated_documents(sources, "market", audits) == sources and audits == []


def test_a_paper_without_an_address_is_not_a_repeat_of_another():
    """An uploaded paper has no URL; two empty addresses are not one."""
    seed, other = _source("A1", doi="10.0000/upload-1"), _source("A2", doi="10.1234/a")
    assert _drop_repeated_documents([seed, other], "academic", []) == [seed, other]


# ── One search pass ────────────────────────────────────────────────────────


@pytest.mark.parametrize("link", [
    SHORT, SHORT.replace("http://", "https://"), SHORT + "/", SHORT + "?utm_source=feed&utm_medium=rss"])
def test_a_pass_lists_a_short_address_once(link):
    sources, audits = _collect({"q1": [_short()], "q2": [_short(link, 2), _short(SHORT.replace("32922", "32923"), 3)]})
    assert [str(s.url) for s in sources] == [SHORT, SHORT.replace("32922", "32923")]
    assert [r.split(":")[0] for r in _reasons(audits)] == ["duplicate source"]


def test_a_later_pass_does_not_list_what_an_earlier_one_kept():
    first, _ = _collect({"q": [_short()]})
    later, audits = _collect({"q": [_short(n=2), _short(SHORT.replace("32922", "32923"), 3)]}, market_kept=first)
    assert [str(s.url) for s in later] == [SHORT.replace("32922", "32923")]
    assert _reasons(audits) == [f"duplicate source: {SHORT}"]


# ── The collector, path by path ────────────────────────────────────────────


@pytest.mark.parametrize("repeat", [SHORT, SHORT.replace("http://", "https://"), SHORT + "/", SHORT + "?gclid=1"])
def test_the_native_supplement_does_not_list_the_first_passs_page_again(monkeypatch, repeat):
    """The failure itself: both passes ask for the topic as typed and both kept the page."""
    other = SHORT.replace("32922", "32923")

    def search(query, native):
        if query != RAW_TOPIC:
            return [_news(1)]
        return [_short(repeat), _short(other, 2)] if native else [_short()]

    collection, asked = _run(monkeypatch, search)
    assert _urls(collection).count(SHORT) == 1
    assert other in _urls(collection), "the supplement still adds what is new"
    assert len(_urls(collection)) == 3
    assert asked.count((False, RAW_TOPIC)) == asked.count((True, RAW_TOPIC)) == 1
    assert [s.source_id for s in collection.market_sources] == ["M1", "M2", "M3"]


def test_company_news_does_not_replace_a_report_with_a_page_already_listed(monkeypatch):
    """Every slot is full, so the pass that looks for company news swaps one: not for a second copy."""
    listed = "https://www.fda.gov/news/9.html"
    fresh = "https://www.reuters.com/technology/7"

    def search(query, native):
        if "product launch news" in query:
            return [{**_news(9), "link": listed}, {**_news(3), "link": fresh}]
        return [{**_news(9), "link": listed}, _result("Test commercialization topic Market Size Report", REPORT)]

    collection, _asked = _run(monkeypatch, search, topic=TOPIC, maximum=2)
    assert sorted(_urls(collection)) == sorted([listed, fresh])
    assert any(f"duplicate source: {listed}" in audit.rejected_reasons for audit in collection.audit)


def test_academic_records_with_one_address_and_no_doi_are_one_source(monkeypatch):
    """Two database records of one page under two titles: the title check does not see them."""
    page = "https://repository.example.edu/items/77"
    papers = [_source("A1", page), _source("A2", page + "/"), _source("A3", page.replace("77", "78"))]
    for paper, title in zip(papers, ("Alpha route", "Unrelated beta heading", "Gamma third thing"), strict=True):
        paper.title = title + " for the commercialization topic"
    queue = list(papers)
    monkeypatch.setattr(source_pipeline, "_academic_source_from_s2", lambda *_a, **_k: (queue.pop(0), ""))

    class S2(_NullS2):
        def search(self, *args, **kwargs):
            return [{}, {}, {}]

    accepted, audits = source_pipeline._collect_academic_primary(
        TOPIC, _NullOpenAlex(), S2(), date(2026, 12, 27), maximum_sources=8,
        pubmed=_NullPubMed(), arxiv=_NullArXiv())
    assert [s.title.split()[0] for s in accepted] == ["Alpha", "Gamma"]
    assert f"duplicate source: {page}/" in _reasons(audits)


def test_a_path_that_checks_nothing_is_caught_before_the_minimum_is_counted(monkeypatch):
    """Two sources that are one page do not meet a minimum of two: the shortage is named, not a crash later."""
    from academic_agent.source_clients import SourceCollectionError

    twice = [_source("A1", doi="10.1234/test-1"), _source("A2", doi="10.1234/test-1")]
    monkeypatch.setattr(source_pipeline, "_collect_academic_primary", lambda *_a, **_k: (list(twice), []))
    monkeypatch.setattr(source_pipeline, "_academic_recovery_queries", lambda *_a: [])
    with pytest.raises(SourceCollectionError, match="retained 1 validated sources") as failure:
        _run(monkeypatch, lambda query, native: [_news(1), _news(2)])
    rows = [row for row in failure.value.diagnostics["audit"] if row["query"] == "[Duplicate-Check]"]
    assert [row["rejected_reasons"] for row in rows] == [["duplicate source: 10.1234/test-1"]]


# ── One search, one charge ─────────────────────────────────────────────────


def test_the_same_search_is_paid_for_once_and_still_read_twice(monkeypatch):
    """Tavily has no locale, so the supplement's request is the first pass's own.

    Its second reading is not idle: the first pass stops at three sources a
    query, and the supplement takes the fourth.
    """
    rows = [_short(SHORT.replace("32922", str(n)), n) | {
        "link": f"https://www.site-{n}.com/news/{n}"} for n in range(1, 6)]

    def search(query, native):
        return rows if query == RAW_TOPIC else [_news(1)]

    paid = {}
    for client_type in (SerperClient, TavilyClient):
        collection, asked = _run(monkeypatch, search, client_type=client_type)
        paid[client_type] = ([entry for entry in asked if entry[1] == RAW_TOPIC], _urls(collection))
    assert paid[SerperClient][0] == [(False, RAW_TOPIC), (True, RAW_TOPIC)]
    assert paid[TavilyClient][0] == [(False, RAW_TOPIC)]
    assert paid[SerperClient][1] == paid[TavilyClient][1] and len(paid[TavilyClient][1]) == 6


def test_a_native_query_after_a_failed_search_is_answered_once(monkeypatch):
    """A failed search doesn't end the first market pass, so the native query is reached there."""
    from academic_agent.source_clients import SourceCollectionError

    def search(query, native):
        if "commercial deployment industry news" in query:
            raise SourceCollectionError("Tavily search failed")
        return [_short()] if query == RAW_TOPIC else []

    collection, asked = _run(monkeypatch, search, client_type=TavilyClient)
    assert [entry for entry in asked if entry[1] == RAW_TOPIC] == [(False, RAW_TOPIC)]
    assert _urls(collection) == [SHORT]


# ── Resuming a run that failed on this ─────────────────────────────────────


def test_a_resume_does_not_take_over_sources_collected_before_this_check(tmp_path):
    """The saved sources belong to the build that collected them, so a failed run is searched again.

    Sources saved by this build passed the check, so none is made on reading.
    """
    from academic_agent.checkpoint_runtime import analysis_revision, retrieval_identity
    from academic_agent.checkpoints import CheckpointStore
    from academic_agent.run_spec import RunSpec

    spec, today = RunSpec(topic=TOPIC), date(2026, 12, 27)
    store = CheckpointStore(tmp_path)
    store.commit(retrieval_identity(spec, revision="analysis:before", as_of_date=today), "{}", output_format="json")
    prior = store.inspect(retrieval_identity(spec, revision=analysis_revision(), as_of_date=today))
    assert prior.state != "reusable" and any("pipeline_revision" in reason for reason in prior.reasons)


@pytest.mark.parametrize(("left", "right"), [
    (
        "Cost of solid sorbents for direct air capture at pilot scale",
        "Solid sorbents for direct air capture",
    ),
    (
        "Interface engineering for stable inverted perovskite solar cells",
        "Perovskite solar cells",
    ),
    (
        "Efficacy of drug X in adults with asthma: a phase 2 trial",
        "Efficacy of drug X in adults with asthma: a phase 3 trial",
    ),
    (
        "Outcomes in type 1 diabetes after islet transplantation",
        "Outcomes in type 2 diabetes after islet transplantation",
    ),
    (
        "Membrane electrolysis at 1 MW scale",
        "Membrane electrolysis at 10 MW scale",
    ),
    (
        "Clinical advances of mRNA vaccines for cancer immunotherapy.",
        "mRNA vaccines for cancer immunotherapy.",
    ),
    (
        "Quantum computing for near-term applications in generative chemistry and drug discovery.",
        "Quantum computing applications in drug discovery.",
    ),
    (
        "Solid-state electrolytes for lithium batteries, part I",
        "Solid-state electrolytes for lithium batteries, part II",
    ),
    (
        "In vitro efficacy of ceramic scaffolds",
        "In vivo efficacy of ceramic scaffolds",
    ),
    (
        "Ceramic solid-state battery separators made by freeze casting",
        "Ceramic solid-state battery separators made by tape casting",
    ),
])
def test_distinct_paper_titles_are_not_merged(left, right):
    assert _is_same_paper_title(left, right) is False
    assert _is_same_paper_title(right, left) is False


@pytest.mark.parametrize(("left", "right"), [
    (
        "Solid sorbents for direct air capture",
        "Solid sorbents for direct air capture (preprint version)",
    ),
    (
        "Solid sorbents for direct air capture",
        "Solid sorbents for direct air capture: A multicentre study",
    ),
    (
        "Solid sorbents for direct air capture",
        "Solid sorbents for direct air capture – a review",
    ),
    (
        "Modelling the ageing of perovskite solar cells",
        "Modeling the aging of perovskite solar cells",
    ),
    (
        "Quantum-dot solar cells for indoor light harvesting",
        "Quantum dot solar cells for indoor light harvesting",
    ),
    (
        "Protocol number 1 for cell sorting",
        "Protocol number one for cell sorting",
    ),
])
def test_same_paper_titles_match_subtitles_and_variants(left, right):
    assert _is_same_paper_title(left, right) is True
    assert _is_same_paper_title(right, left) is True


_TITLE_PAIRS = [
    ("LFP电池直接再生工艺研究", "LFP电池湿法回收成本分析", 2),
    ("Growth of α-Ga2O3 thin films by mist deposition", "Growth of β-Ga2O3 thin films by mist deposition", 2),
    ("TGF-α signalling in wound repair", "TGF-β signalling in wound repair", 2),
    ("A phase I trial", "A phase II trial", 2),
    ("CO capture with porous sorbents", "CO2 capture with porous sorbents", 2),
    ("CO₂ capture with porous sorbents", "CO2 capture with porous sorbents", 1),
    ("CO 2 capture with porous sorbents", "CO2 capture with porous sorbents", 1),
    ("CO<sub>2</sub> capture with porous sorbents", "CO2 capture with porous sorbents", 1),
    ("β-Ga₂O₃ thin films", "β-Ga2O3 thin films", 1),
    ("Ti<sub>3</sub>C<sub>2</sub>T<sub>x</sub> electrodes", "Ti3C2Tx electrodes", 1),
    ("Naïve T cells in wound repair", "Naive T cells in wound repair", 1),
    ("Low-cost sensors for monitoring", "Lowcost sensors for monitoring", 1),
    ("Haemophilia treatment outcomes", "Hemophilia treatment outcomes", 1),
    ("Oesophageal cancer treatment", "Esophageal cancer treatment", 1),
    ("A Review of porous sorbents", "Review of porous sorbents", 1),
    ("A phase II trial", "A phase 2 trial", 1),
    ("LFP电池直接再生工艺研究", "LFP电池直接再生工艺研究", 1),
    ("कला", "किला", 2),
    ("Protocol II for cell sorting", "Protocol 2 for cell sorting", 2),
]


@pytest.mark.parametrize(("left", "right", "count"), _TITLE_PAIRS)
def test_academic_collection_keeps_distinct_unicode_titles(monkeypatch, left, right, count):
    papers = [
        _source(f"A{i}", f"https://repository.example.edu/items/{i}", doi=f"10.1234/title-{i}")
        for i in (1, 2)
    ]
    for paper, title in zip(papers, (left, right), strict=True):
        paper.title = title
    monkeypatch.setattr(source_pipeline, "_academic_source_from_s2",
                        lambda paper, *_a, **_k: (paper["source"], ""))

    class S2(_NullS2):
        def search(self, *args, **kwargs):
            return [{"source": paper} for paper in papers]

    accepted, _ = source_pipeline._collect_academic_primary(
        TOPIC, _NullOpenAlex(), S2(), date(2026, 12, 27), maximum_sources=8,
        pubmed=_NullPubMed(), arxiv=_NullArXiv())
    assert [source.title for source in accepted] == [left, right][:count]


@pytest.mark.parametrize("domain", ["academic", "patent"])
@pytest.mark.parametrize(("left", "right", "count"), _TITLE_PAIRS)
def test_web_collection_uses_the_same_title_key(monkeypatch, domain, left, right, count):
    papers = [
        _source(f"A{i}", f"https://repository.example.edu/items/{i}", doi=f"10.1234/title-{i}")
        for i in (1, 2)
    ]
    for paper, title in zip(papers, (left, right), strict=True):
        paper.title = title
        paper.evidence_summary += " A second sentence describes the findings."
    monkeypatch.setattr(source_pipeline, "_academic_source",
                        lambda result, *_a, **_k: (result["source"], ""))
    monkeypatch.setattr(source_pipeline, "_web_source",
                        lambda result, *_a, **_k: (result["source"], ""))

    accepted, _ = source_pipeline._collect_domain(
        domain, ["query"], lambda _q: {"organic": [{"source": paper} for paper in papers]},
        MatchingCrossref(), lambda _url: (True, ""), date(2026, 12, 27), "",
        minimum_sources=0, maximum_sources=8)
    assert [source.title for source in accepted] == [left, right][:count]
