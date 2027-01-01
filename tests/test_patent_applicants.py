"""Web-search patents name who holds them, from the header of their Google Patents page."""

from __future__ import annotations

import threading
import time
from datetime import date
from unittest.mock import patch

import pytest

from academic_agent import patent_applicants, source_pipeline
from academic_agent.credibility_notes_zh import note_in_chinese
from academic_agent.evidence import EvidenceSource
from academic_agent.patent_applicants import (
    PageNotRead, applicants, assignees_from_html, google_patents_url, patent_dates, patent_page_facts, patent_title,
)
from academic_agent.source_pipeline import _name_patent_applicants, collect_source_collection
from api.retrieval_health import run_lanes
from tests.test_source_pipeline import (
    MatchingCrossref,
    _NullArXiv,
    _NullLens,
    _NullOpenAlex,
    _NullPubMed,
    _NullS2,
    _LONG_PATENT_SNIPPET,
    fake_search,
)

_NOTE = "(The listed assignees may be inaccurate. Google has not performed a legal analysis.)"


def header(*, inventors=("Ada Lovelace",), current=(), original=(), before: str = "",
           publication: str | None = "2012-05-15") -> str:
    """A Google Patents header block, in the order the real pages use."""
    def dds(prop, names):
        return "".join(f'<dd itemprop="{prop}" repeat> {name} </dd>' for name in names)
    dates = ('<dt>Priority date</dt><dd><time itemprop="priorityDate" datetime="2005-04-15">2005-04-15</time></dd>'
             '<dt>Filing date</dt><dd><time itemprop="filingDate" datetime="2006-03-08">2006-03-08</time></dd>')
    if publication:
        dates += f'<dt>Publication date</dt><dd><time itemprop="publicationDate" datetime="{publication}">x</time></dd>'
    return (f"<html><body>{before}<dl><dt>Inventor</dt>{dds('inventor', inventors)}"
            + (f"<dt>Current Assignee {_NOTE}</dt>{dds('assigneeCurrent', current)}" if current else "")
            + (f"<dt>Original Assignee</dt>{dds('assigneeOriginal', original)}" if original else "")
            + dates + "</dl></body></html>")


def test_the_current_assignee_is_the_applicant_when_it_differs_from_the_original():
    page = header(current=("Spectra Systems &amp; Technologies Inc",), original=("Individual",))
    assert applicants(page) == (["Spectra Systems & Technologies Inc"], "named")


def test_several_assignees_keep_their_order_and_their_commas():
    page = header(current=("University of California, San Diego", "Anhui Asky Quantum Technology Co Ltd"),
                  original=("University of California, San Diego",))
    assert applicants(page) == (["University of California, San Diego", "Anhui Asky Quantum Technology Co Ltd"],
                                "named")


def test_the_original_assignee_stands_in_when_no_current_one_is_listed():
    assert applicants(header(original=("Climeworks AG",))) == (["Climeworks AG"], "named")


def test_an_inventor_owned_patent_names_its_inventors_not_a_company():
    page = header(inventors=("Edouard Petrounevitch",), current=("Individual",), original=("Individual",))
    assert applicants(page) == (["Edouard Petrounevitch"], "individual")


def test_assignees_in_citation_tables_are_never_taken_for_the_patents_own():
    table = '<table><tr><td itemprop="assigneeOriginal">Someone Else Corp</td></tr></table>'
    page = header(current=("Zunum Aero Inc",), original=("Zunum Aero Inc",), before=table)
    assert assignees_from_html(page) == {"current": ["Zunum Aero Inc"], "original": ["Zunum Aero Inc"],
                                         "inventors": ["Ada Lovelace"]}
    assert applicants(table) == ([], "none")


@pytest.mark.parametrize("url,expected", [
    ("https://patents.google.com/patent/US9422922B2/en", "https://patents.google.com/patent/US9422922B2/en"),
    ("https://patentscope.wipo.int/search/en/WO2011032127", "https://patents.google.com/patent/WO2011032127/en"),
    ("https://patents.justia.com/patent/20100224696", "https://patents.google.com/patent/US20100224696/en"),
    ("https://www.lens.org/lens/patent/123-456-789", None),
    ("https://patents.justia.com/assignee/azur-space-solar-power-gmbh", None),
])
def test_each_web_search_patent_maps_to_its_google_patents_page(url, expected):
    assert google_patents_url(url) == expected


def test_a_patentscope_record_id_maps_to_the_page_of_the_number_its_title_starts_with():
    url = "https://patentscope.wipo.int/search/en/detail.jsf?docId=US464101788"
    assert google_patents_url(url, "US20250299387 Method for coating an anode") == (
        "https://patents.google.com/patent/US20250299387/en")
    assert google_patents_url(url) is None


def test_a_patentscope_row_numbered_by_its_title_is_looked_up_on_google_patents():
    row = patent("P7", "https://patentscope.wipo.int/search/en/detail.jsf?docId=US464101788")
    row.title = "US20250299387 Method for coating an anode"
    unnumbered = patent("P8", "https://patentscope.wipo.int/search/en/detail.jsf?docId=CN370180949")
    asked = []

    def lookup(url):
        asked.append(url)
        return ["Anode Corp"], "named", {"publication": date(2025, 9, 25)}

    names, _audits = _name_patent_applicants([row, unnumbered], lookup)
    assert asked == ["https://patents.google.com/patent/US20250299387/en"]
    assert names == {"P7": ["Anode Corp"]}
    assert (row.publisher, row.published_date) == ("Anode Corp", date(2025, 9, 25))


class _NoRequests:
    def open(self, *args, **kwargs):
        raise AssertionError("no request may be sent")


@pytest.mark.allow_page_fetch
@pytest.mark.parametrize("url", ["http://127.0.0.1/patent/US1/en", "http://10.0.0.5/x", "file:///etc/passwd"])
def test_fetching_refuses_a_non_public_address_before_any_request(url):
    with patch.object(patent_applicants, "build_opener", return_value=_NoRequests()):
        with pytest.raises(PageNotRead, match="^address not allowed$"):
            patent_applicants.fetch_head(url)


def test_a_page_that_cannot_be_read_or_mapped_names_nobody():
    with patch.object(patent_applicants, "fetch_head", side_effect=PageNotRead("HTTP 403")):
        assert patent_applicants.patent_applicants("https://patents.google.com/patent/US1/en") == ([], "unreadable")
        assert patent_page_facts("https://patents.google.com/patent/US1/en") == ([], "unreadable", {}, "HTTP 403", "")
    assert patent_applicants.patent_applicants("https://patents.justia.com/assignee/x") == ([], "no_number")
    assert patent_page_facts("https://patents.justia.com/assignee/x") == ([], "no_number", {}, "", "")


_SUMMARY = ("Official patent database record for the claimed invention, verified against the national "
            "registry, with claims, priority date and classification codes.")


def patent(source_id: str, url: str) -> EvidenceSource:
    return EvidenceSource(source_id=source_id, title=f"Patent record {source_id}", url=url, publisher="Google",
                          accessed_date=date(2026, 10, 22), source_type="patent",
                          credibility_reason="Official patent office record.", evidence_summary=_SUMMARY)


def test_named_inventor_owned_failing_and_late_rows_each_get_their_due(monkeypatch):
    monkeypatch.setattr(source_pipeline, "_APPLICANT_DEADLINE_SECONDS", 0.2)
    release = threading.Event()
    rows = [patent("P1", "https://patents.google.com/patent/US1/en"),
            patent("P2", "https://patents.google.com/patent/US2/en"),
            patent("P3", "https://patents.google.com/patent/US3/en"),
            patent("P4", "https://patents.google.com/patent/US4/en"),
            patent("P5", "https://www.lens.org/lens/patent/123")]
    asked = []

    def lookup(url):
        asked.append(url)
        if url.endswith("US1/en"):
            return ["University of California, San Diego"], "named"
        if url.endswith("US2/en"):
            return ["Edouard Petrounevitch"], "individual"
        if url.endswith("US3/en"):
            raise OSError("reset")
        release.wait(5)
        return ["Too Late Inc"], "named"

    started = time.monotonic()
    try:
        names, [audit] = _name_patent_applicants(rows, lookup)   # a two-value lookup dates nothing
        assert time.monotonic() - started < 2
    finally:
        release.set()
    assert [r.published_date for r in rows] == [None] * 5
    assert "https://www.lens.org/lens/patent/123" not in asked
    assert names == {"P1": ["University of California, San Diego"], "P2": []}
    assert [r.publisher for r in rows] == ["University of California, San Diego",
                                           "Individual inventor: Edouard Petrounevitch", "Google", "Google", "Google"]
    assert rows[0].credibility_reason.endswith("not a legal title search.")
    assert audit.accepted_source_ids == ["P1", "P2"]
    assert audit.rejected_reasons == ["P3: page could not be read", "P4: page not read within 0.2 s"]


def _collect(searcher=fake_search, **kwargs):
    return collect_source_collection(
        "Test commercialization topic", searcher=searcher, crossref=MatchingCrossref(),
        openalex=_NullOpenAlex(), s2=_NullS2(), pubmed=_NullPubMed(), arxiv=_NullArXiv(),
        lens=_NullLens(), url_checker=lambda url: (True, ""), minimum_sources=3,
        maximum_sources=3, accessed_date=date(2026, 7, 2), **kwargs)


def test_the_collector_lists_applicants_as_competitors_with_their_commas_intact():
    owners = {"US10000001": (["University of California, San Diego"], "named"),
              "US10000002": (["Edouard Petrounevitch"], "individual")}

    def lookup(url):
        return next((value for number, value in owners.items() if number in url), ([], "none"))

    collection = _collect(patent_applicant_lookup=lookup)
    assert collection.patent_assignees == ["University of California, San Diego"]
    publishers = {str(s.url).rsplit("/", 1)[-1]: s.publisher for s in collection.patent_sources}
    assert publishers["US10000001"] == "University of California, San Diego"
    assert publishers["US10000002"] == "Individual inventor: Edouard Petrounevitch"
    assert publishers["US10000003"] == "Google Patents"
    [row] = [r for r in collection.audit if r.query.startswith("[Patent-Applicants]")]
    assert row.result_count == 3 and len(row.accepted_source_ids) == 2
    assert "Patent-Applicants" not in run_lanes(collection.model_dump(mode="json"))


def test_by_default_the_collector_reads_the_patents_google_patents_page(monkeypatch):
    def fetch_head(url):
        if url == "https://patents.google.com/patent/US10000002/en":
            return header(current=("Climeworks AG",))
        raise PageNotRead("timeout")

    monkeypatch.setattr("academic_agent.patent_applicants.fetch_head", fetch_head)
    collection = _collect()
    assert collection.patent_assignees == ["Climeworks AG"]
    dated = {str(s.url).rsplit("/", 1)[-1]: s.published_date for s in collection.patent_sources}
    assert dated["US10000002"] == date(2012, 5, 15)   # from the page, whatever the row had
    [row] = [r for r in collection.audit if r.query.startswith("[Patent-Dates]")]
    assert row.accepted_source_ids == [s.source_id for s in collection.patent_sources
                                       if str(s.url).endswith("US10000002")]


# ---------------------------------------------------------------------------
# Dates: the same page, read once, dates the row
# ---------------------------------------------------------------------------

def test_the_header_dates_are_read_and_a_malformed_one_is_left_out():
    assert patent_dates(header()) == {"priority": date(2005, 4, 15), "filing": date(2006, 3, 8),
                                      "publication": date(2012, 5, 15)}
    assert patent_dates(header(publication=None)) == {"priority": date(2005, 4, 15), "filing": date(2006, 3, 8)}
    assert patent_dates(header(publication="2012-13-45")) == {"priority": date(2005, 4, 15), "filing": date(2006, 3, 8)}
    assert patent_dates("<html></html>") == {}


def test_the_first_statement_of_a_date_wins_over_a_cited_patents_later_one():
    page = header() + '<table><td><time itemprop="publicationDate" datetime="1999-01-01">x</time></td></table>'
    assert patent_dates(page)["publication"] == date(2012, 5, 15)


def test_page_facts_carry_names_status_dates_and_title_together():
    page = header(current=("Climeworks AG",), before='<meta name="DC.title" content="Direct air capture">')
    with patch.object(patent_applicants, "fetch_head", return_value=page):
        assert patent_page_facts("https://patents.google.com/patent/US1/en") == (
            ["Climeworks AG"], "named",
            {"priority": date(2005, 4, 15), "filing": date(2006, 3, 8), "publication": date(2012, 5, 15)}, "", "Direct air capture")


def test_the_page_date_fills_an_undated_row_and_replaces_a_number_derived_one():
    """The saved registries dated a web-search patent to 1 January of the year
    in its number; on 30 sampled pages none matched the real date and ten had
    the wrong year. The page wins, and a replacement is written down."""
    rows = [patent("P1", "https://patents.google.com/patent/US1/en"),
            patent("P2", "https://patents.google.com/patent/US2/en"),
            patent("P3", "https://patents.google.com/patent/US3/en"),
            patent("P4", "https://patents.google.com/patent/US4/en")]
    rows[1].published_date = date(2017, 1, 1)
    rows[2].published_date = date(2012, 5, 15)

    def lookup(url):
        if url.endswith("US4/en"):
            return [], "none", {"priority": date(2005, 4, 15)}       # a page without a publication date
        return ["Acme"], "named", {"publication": date(2012, 5, 15), "priority": date(2005, 4, 15)}

    names, audits = _name_patent_applicants(rows, lookup)
    assert [r.published_date for r in rows] == [date(2012, 5, 15), date(2012, 5, 15), date(2012, 5, 15), None]
    assert names == {"P1": ["Acme"], "P2": ["Acme"], "P3": ["Acme"]}
    assert [a.query.split("]")[0] for a in audits] == ["[Patent-Applicants", "[Patent-Dates"]
    dates = audits[1]
    assert dates.result_count == 4
    assert dates.accepted_source_ids == ["P1", "P2", "P3"]
    assert dates.rejected_reasons == ["P2: 2017-01-01 replaced by 2012-05-15 from the page",
                                      "P4: page states no publication date"]


def test_the_page_date_sets_the_publication_year_in_the_note():
    """A report listed CN111525099A as published 2020-08-11 with "publication
    year: 2010" in its note: the year came from the search snippet, the date
    from the page, and the report counted the contradiction against itself.
    The page's year now stands in the note, and is added where the row had none."""
    def built(source_id, number, snippet):
        source, reason = source_pipeline._web_source(
            {"title": f"{number} - Thermal storage module", "snippet": snippet,
             "link": f"https://patents.google.com/patent/{number}/en"},
            source_id, "patent", date(2026, 12, 13), lambda url: (True, ""))
        assert source is not None, reason
        return source

    filler = " A thermal storage module with a phase-change core and a sealed shell for buildings."
    with_year = built("P1", "CN111525099A", "Publication Date 2010-05-01." + filler)
    without_year = built("P2", "CN106000000B", "No year is stated in this excerpt." + filler)
    undated = built("P3", "CN107000000A", "Publication Date 2010-05-01." + filler)
    other = patent("P4", "https://patents.google.com/patent/US4/en")
    assert "; publication year: 2010; " in with_year.credibility_reason
    assert "publication year" not in without_year.credibility_reason
    kept = {"P3": undated.credibility_reason, "P4": other.credibility_reason}

    def lookup(url):
        if "CN107000000A" in url:
            return ["Acme"], "named", {"priority": date(2010, 3, 1)}
        return ["Acme"], "named", {"publication": date(2020, 8, 11)}

    _name_patent_applicants([with_year, without_year, undated, other], lookup)
    for source in (with_year, without_year):
        assert source.published_date == date(2020, 8, 11)
        assert source.credibility_reason.startswith(
            "Secondary patent aggregator record; verify bibliographic and legal status against the "
            "issuing office; publication year: 2020; legal scope still requires claim review. Applicant:")
        assert "2010" not in source.credibility_reason
        assert "；公开年份：2020；" in note_in_chinese(source.credibility_reason)
    assert undated.credibility_reason == kept["P3"] + source_pipeline._APPLICANT_NOTE
    assert other.credibility_reason == kept["P4"] + source_pipeline._APPLICANT_NOTE


def test_an_unreadable_page_dates_nothing_and_says_so_once():
    rows = [patent("P1", "https://patents.google.com/patent/US1/en")]
    rows[0].published_date = date(2017, 1, 1)
    names, audits = _name_patent_applicants(rows, lambda url: ([], "unreadable", {}))
    assert rows[0].published_date == date(2017, 1, 1)
    assert audits[0].rejected_reasons == ["P1: no applicant found (unreadable)"]
    assert audits[1].accepted_source_ids == [] and audits[1].rejected_reasons == []


def test_unread_patent_pages_reads_every_outcome_written_by_name_patent_applicants(monkeypatch):
    monkeypatch.setattr(source_pipeline, "_APPLICANT_DEADLINE_SECONDS", 0.2)
    release = threading.Event()
    rows = [
        patent("P1", "https://patents.google.com/patent/US1/en"),
        patent("P2", "https://patents.google.com/patent/US2/en"),
        patent("P3", "https://patents.google.com/patent/US3/en"),
        patent("P4", "https://patents.google.com/patent/US4/en"),
        patent("P5", "https://patents.google.com/patent/US5/en"),
        patent("P6", "https://patents.google.com/patent/US6/en"),
        patent("P7", "https://patents.google.com/patent/US7/en"),
        patent("P8", "https://patents.google.com/patent/US8/en"),
    ]

    def lookup(url):
        if url.endswith("US1/en"):
            return ["Acme"], "named", {}
        if url.endswith("US2/en"):
            return ["Jane Doe"], "individual", {}
        if url.endswith("US3/en"):
            return [], "none", {}
        if url.endswith("US4/en"):
            return [], "no_number", {}
        if url.endswith("US5/en"):
            return [], "unreadable", {}
        if url.endswith("US6/en"):
            # Not a refusal, which would keep the pages below from being asked for.
            return [], "unreadable", {}, "HTTP 500, after 1 redirect"
        if url.endswith("US7/en"):
            raise OSError("reset")
        release.wait(5)
        return ["Late Inc"], "named", {}

    try:
        _names, audits = _name_patent_applicants(rows, lookup)
    finally:
        release.set()

    record = {"audit": [a.model_dump(mode="json") for a in audits]}
    ids, total = patent_applicants.unread_patent_pages(record)
    assert total == 8
    assert ids == ("P5", "P6", "P7", "P8")
    assert audits[0].rejected_reasons[2:] == [
        "P5: no applicant found (unreadable)",
        "P6: no applicant found (unreadable); HTTP 500, after 1 redirect",
        "P7: page could not be read",
        "P8: page not read within 0.2 s",
    ]


def test_collector_saves_unread_patent_pages_for_all_some_and_none():
    all_unread = _collect(patent_applicant_lookup=lambda url: ([], "unreadable", {}, "HTTP 429"))
    assert all_unread.unread_patent_pages == ["P1", "P2", "P3"]
    # A refusal stops the reading; the pages not asked for count as not read.
    notes = [note for row in all_unread.audit for note in row.rejected_reasons]
    assert notes.count(f"P3: no applicant found (unreadable); {patent_applicants.NOT_ASKED}") == 1
    assert patent_applicants.unread_patent_pages(all_unread.model_dump(mode="json")) == (
        ("P1", "P2", "P3"), 3,
    )

    def some_lookup(url):
        if "US10000001" in url:
            return ["Acme"], "named", {}
        if "US10000002" in url:
            return [], "none", {}
        return [], "unreadable", {}, "timeout"

    some_unread = _collect(patent_applicant_lookup=some_lookup)
    expected_id = [s.source_id for s in some_unread.patent_sources if "US10000003" in str(s.url)]
    assert some_unread.unread_patent_pages == expected_id
    assert patent_applicants.unread_patent_pages(some_unread.model_dump(mode="json")) == (
        tuple(expected_id), 3,
    )

    none_unread = _collect(patent_applicant_lookup=lambda url: ([], "none", {}))
    assert none_unread.unread_patent_pages == []
    dumped = none_unread.model_dump(mode="json")
    assert dumped["unread_patent_pages"] == []
    assert patent_applicants.unread_patent_pages(dumped) == ((), 0)

    without_pages = none_unread.model_copy(update={"unread_patent_pages": None})
    assert "unread_patent_pages" not in without_pages.model_dump(mode="json")


def test_unread_patent_pages_handles_legacy_audit_and_missing_audit_row():
    legacy = {
        "audit": [{
            "domain": "patent",
            "query": "[Patent-Applicants] current assignee from each patent's Google Patents page",
            "result_count": 4,
            "accepted_source_ids": ["P1"],
            "rejected_reasons": [
                "P2: no applicant found (none)",
                "P3: no applicant found (unreadable)",
                "P4: page not read within 20 s",
            ],
        }],
    }
    assert patent_applicants.unread_patent_pages(legacy) == (("P3", "P4"), 4)
    assert patent_applicants.unread_patent_pages({"audit": []}) == ((), 0)
    assert patent_applicants.unread_patent_pages(None) == ((), 0)


# ---------------------------------------------------------------------------
# Titles: a patent found with a Chinese title is judged by the English one
# ---------------------------------------------------------------------------

_ON_TOPIC = "Test commercialization method"
_OFF_TOPIC = "Net for a fish farm"


def _searcher(*rows):
    """fake_search, but the patent queries find these (number, title) rows."""
    def search(query):
        if "site:patents" not in query and "patent applicant" not in query:
            return fake_search(query)
        return {"organic": [{"title": title, "link": f"https://patents.google.com/patent/{number}/zh",
                             "snippet": _LONG_PATENT_SNIPPET} for number, title in rows]}
    return search


def _pages(titles, asked):
    """A page reader that knows these {number: title or why the page was not read}."""
    def lookup(url):
        number = url.split("/patent/")[1].split("/")[0]
        asked.append(number)
        title = titles.get(number, "")
        if title.startswith("HTTP") or title == "timeout":
            return [], "unreadable", {}, title, ""
        return [f"Owner of {number}"], "named", {}, "", title
    return lookup


def _titles(collection):
    return [source.title for source in collection.patent_sources]


def _title_rows(collection):
    return [row for row in collection.audit if row.query.startswith("[Patent-Titles]")]


def test_the_title_is_read_from_the_page():
    assert patent_title('<meta name="DC.title" content=" Salt &amp; water \n  battery ">') == "Salt & water battery"
    assert patent_title(header()) == ""


def test_a_patent_with_a_chinese_title_is_kept_when_its_english_title_is_on_topic():
    asked = []
    collection = _collect(
        _searcher(("US1", "Test commercialization patent record"), ("CN2A", "一种测试方法"), ("CN3A", "一种养鱼网")),
        patent_applicant_lookup=_pages({"CN2A": _ON_TOPIC, "CN3A": _OFF_TOPIC}, asked))
    assert _titles(collection) == ["US1 - Test commercialization patent record", f"CN2A - {_ON_TOPIC}"]
    assert [source.source_id for source in collection.patent_sources] == ["P1", "P2"]
    [row] = _title_rows(collection)
    assert row.query == "[Patent-Titles] English title from 2 of 2 Google Patents pages"
    assert (row.result_count, row.accepted_source_ids) == (2, ["P2"])
    assert row.rejected_reasons == [f"patent title not relevant to topic (score 0): 'CN3A - {_OFF_TOPIC}'"]
    # The page read for the title names the applicant too, without a second read.
    assert collection.patent_sources[1].publisher == "Owner of CN2A"
    assert sorted(asked) == ["CN2A", "CN3A", "US1"]
    assert "Patent-Titles" not in run_lanes(collection.model_dump(mode="json"))


def test_no_page_is_read_for_a_title_when_all_places_are_taken():
    asked = []
    full = [(f"US{n}", f"Test commercialization patent record {n}") for n in (1, 2, 3)]
    collection = _collect(_searcher(("CN2A", "一种测试方法"), *full),
                          patent_applicant_lookup=_pages({"CN2A": _ON_TOPIC}, asked))
    assert len(collection.patent_sources) == 3 and _title_rows(collection) == []
    assert sorted(asked) == ["US1", "US2", "US3"]


def test_a_title_in_latin_script_or_a_link_without_a_number_is_not_looked_up():
    asked = []
    search = _searcher(("US1", "Test commercialization patent record"), ("US9", "Net for a fish farm"))

    def with_a_search_page(query):
        found = search(query)
        if "site:patents" in query:
            found["organic"].append({"title": "一种测试方法", "snippet": _LONG_PATENT_SNIPPET,
                                     "link": "https://patentscope.wipo.int/search/en/result.jsf?query=test"})
        return found

    collection = _collect(with_a_search_page, patent_applicant_lookup=_pages({"US9": _ON_TOPIC}, asked))
    assert asked == ["US1"] and _title_rows(collection) == []


def test_only_as_many_patents_are_added_as_places_are_free():
    collection = _collect(
        _searcher(("US1", "Test commercialization patent record 1"), ("US2", "Test commercialization patent record 2"),
                  ("CN3A", "一种测试方法"), ("CN4A", "一种测试装置")),
        patent_applicant_lookup=_pages({"CN3A": _ON_TOPIC, "CN4A": "Test commercialization device"}, []))
    assert [source.title.split(" ")[0] for source in collection.patent_sources] == ["US1", "US2", "CN3A"]
    assert _title_rows(collection)[0].rejected_reasons == ["no free place: 'CN4A - Test commercialization device'"]


@pytest.mark.parametrize("refusal", ["HTTP 403", "HTTP 429, retry after 120 s", "HTTP 503"])
def test_after_a_refusal_no_further_page_is_read_in_the_run(refusal):
    asked = []
    collection = _collect(
        _searcher(("US1", "Test commercialization patent record"), ("CN2A", "一种测试方法"), ("CN3A", "一种测试装置")),
        patent_applicant_lookup=_pages({"CN2A": refusal, "CN3A": _ON_TOPIC}, asked))
    assert asked == ["CN2A"]
    assert _titles(collection) == ["US1 - Test commercialization patent record"]
    [row] = _title_rows(collection)
    assert row.query == "[Patent-Titles] English title from 0 of 2 Google Patents pages"
    assert row.rejected_reasons == [f"CN2A: no title found (unreadable); {refusal}",
                                    "CN3A: no title found (unreadable); not asked after a refusal"]
    [applicants_row] = [r for r in collection.audit if r.query.startswith("[Patent-Applicants]")]
    assert applicants_row.rejected_reasons == ["P1: no applicant found (unreadable); not asked after a refusal"]


def test_reading_goes_on_after_a_page_that_failed_or_has_no_title():
    asked = []

    def lookup(url):
        if "CN3A" in url:
            asked.append("CN3A")
            raise OSError("reset")
        return _pages({"CN2A": "timeout", "CN4A": "", "CN5A": _ON_TOPIC}, asked)(url)

    collection = _collect(
        _searcher(("US1", "Test commercialization patent record"), ("CN2A", "一种测试方法"), ("CN3A", "一种测试装置"),
                  ("CN4A", "一种测试系统"), ("CN5A", "一种测试设备")), patent_applicant_lookup=lookup)
    assert asked == ["CN2A", "CN3A", "CN4A", "CN5A", "US1"]
    assert _title_rows(collection)[0].query == "[Patent-Titles] English title from 1 of 4 Google Patents pages"
    assert _title_rows(collection)[0].rejected_reasons == [
        "CN2A: no title found (unreadable); timeout", "CN3A: page could not be read", "CN4A: no title found (named)"]
    assert _titles(collection)[1:] == [f"CN5A - {_ON_TOPIC}"]


def test_at_most_six_pages_are_read_for_a_title():
    asked = []
    rows = [(f"CN{n}A", f"一种养鱼网{'甲乙丙丁戊己庚辛'[n]}") for n in range(8)]
    collection = _collect(_searcher(("US1", "Test commercialization patent record"), *rows),
                          patent_applicant_lookup=_pages({number: _OFF_TOPIC for number, _ in rows}, asked))
    assert asked == [f"CN{n}A" for n in range(6)] + ["US1"]
    assert _title_rows(collection)[0].result_count == 6


def test_one_invention_gets_one_place():
    """An application and its grant are read once; a copy of a kept patent from another office is left out."""
    asked = []
    title = "Test commercialization method for salt water batteries"
    collection = _collect(
        _searcher(("US10000001B2", title),
                  ("CN10238289A", "一种测试方法"), ("CN10238289B", "一种测试方法及装置"), ("CN107426986A", "一种测试装置")),
        patent_applicant_lookup=_pages({"CN10238289A": title, "CN10238289B": _ON_TOPIC,
                                        "CN107426986A": "Test commercialization device"}, asked))
    assert asked == ["CN10238289A", "CN107426986A", "US10000001B2"]
    assert [source.title.split(" ")[0] for source in collection.patent_sources] == ["US10000001B2", "CN107426986A"]
    assert _title_rows(collection)[0].rejected_reasons == [
        f"duplicate patent family (same invention as US10000001B2): CN10238289A - {title}"]
