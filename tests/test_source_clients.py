"""Tests for the API client classes in source_clients.py."""

from __future__ import annotations

import json
import multiprocessing
import tempfile
import unittest
import xml.etree.ElementTree as ET
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from academic_agent.source_clients import (
    OPENALEX_RATE_LIMITED,
    S2_RATE_LIMITED,
    ArxivClient,
    OpenAlexClient,
    PubMedClient,
    SemanticScholarClient,
)


class _FakeResponse:
    """Minimal urllib response stub compatible with 'with urlopen(...) as resp:'."""

    def __init__(self, data):
        if isinstance(data, (dict, list)):
            self._body = json.dumps(data).encode("utf-8")
        elif isinstance(data, str):
            self._body = data.encode("utf-8")
        else:
            self._body = bytes(data)
        self.status = 200

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


# ---------------------------------------------------------------------------
# SemanticScholarClient
# ---------------------------------------------------------------------------

class SemanticScholarGetAbstractTests(unittest.TestCase):
    def _client(self):
        return SemanticScholarClient(timeout=5, retries=0)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_abstract_text_on_success(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"abstract": "Cell therapy advances."})
        self.assertEqual(self._client().get_abstract_by_doi("10.1234/test"), "Cell therapy advances.")

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_string_on_url_error(self, mock_urlopen):
        mock_urlopen.side_effect = URLError("timeout")
        self.assertEqual(self._client().get_abstract_by_doi("10.1234/x"), "")

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_string_on_timeout(self, mock_urlopen):
        mock_urlopen.side_effect = TimeoutError()
        self.assertEqual(self._client().get_abstract_by_doi("10.1234/x"), "")

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_string_when_abstract_key_absent(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({})
        self.assertEqual(self._client().get_abstract_by_doi("10.1234/x"), "")

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_string_on_json_decode_error(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse("not json at all {{{{")
        self.assertEqual(self._client().get_abstract_by_doi("10.1234/x"), "")


class SemanticScholarAbstractLookupTests(unittest.TestCase):
    """An answer without an abstract and no answer at all are different facts.

    Measured 2026-11-27 on the passive-radiative-cooling topic: Semantic
    Scholar answered HTTP 200 with "abstract": null for the Elsevier works
    OpenAlex also lists without one, and HTTP 429 for others. Both came back
    as "", so the audit said "0 chars" for a paper it never learned about.
    """

    def _client(self):
        return SemanticScholarClient(timeout=5, retries=0)

    @patch("academic_agent.source_clients.urlopen")
    def test_an_answer_is_the_abstract_or_empty_with_no_failure(self, mock_urlopen):
        for payload, expected in (({"abstract": "Cell therapy advances."}, "Cell therapy advances."),
                                  ({"abstract": None}, ""), ({}, "")):
            with self.subTest(payload=payload):
                mock_urlopen.return_value = _FakeResponse(payload)
                self.assertEqual(self._client().lookup_abstract("10.1/x"), (expected, None))

    @patch("academic_agent.source_clients.s2_wait_turn")
    @patch("academic_agent.source_clients.time.sleep")
    @patch("academic_agent.source_clients.urlopen")
    def test_no_answer_says_why(self, mock_urlopen, _sleep, _turn):
        for error, expected in (
            (HTTPError("u", 429, "Too Many Requests", {}, None), "HTTP 429"),
            (HTTPError("u", 500, "Server Error", {}, None), "HTTP 500"),
            (URLError("timeout"), "network error"),
            (TimeoutError(), "network error"),
        ):
            with self.subTest(error=error):
                mock_urlopen.side_effect = error
                self.assertEqual(self._client().lookup_abstract("10.1/x"), ("", expected))
        mock_urlopen.side_effect = None
        mock_urlopen.return_value = _FakeResponse("not json {{")
        self.assertEqual(self._client().lookup_abstract("10.1/x"), ("", "unreadable reply"))

    @patch("academic_agent.source_clients.s2_wait_turn")
    @patch("academic_agent.source_clients.time.sleep")
    @patch("academic_agent.source_clients.urlopen")
    def test_the_old_string_method_still_answers_with_text_only(self, mock_urlopen, _sleep, _turn):
        mock_urlopen.side_effect = HTTPError("u", 429, "Too Many Requests", {}, None)
        self.assertEqual(self._client().get_abstract_by_doi("10.1/x"), "")


@patch("academic_agent.source_clients.s2_wait_turn")
@patch("academic_agent.source_clients.time.sleep")
@patch("academic_agent.source_clients.urlopen")
class SemanticScholarAbstractRetryTests(unittest.TestCase):
    """A refused abstract lookup is asked once more, until refusals run on (#1083).

    Seen live 2026-12-15: six papers, three plainly about the run's topic,
    were left out as "Semantic Scholar did not answer: HTTP 429" on a run
    that was alone on its host. A paper without an abstract is left out, so a
    refusal that lasted a moment cost the paper.
    """

    @staticmethod
    def _refused():
        return HTTPError("u", 429, "Too Many Requests", {}, None)

    def test_a_refusal_then_an_answer_returns_the_abstract(self, mock_urlopen, sleep, turn):
        mock_urlopen.side_effect = [self._refused(), _FakeResponse({"abstract": "text"})]
        client = SemanticScholarClient(timeout=5, retries=0)
        self.assertEqual(client.lookup_abstract("10.1/x"), ("text", None))
        self.assertEqual(mock_urlopen.call_count, 2)
        sleep.assert_called_once_with(2)
        # The second request takes its turn like every other one.
        self.assertEqual(turn.call_count, 2)

    def test_the_retry_waits_for_retry_after_up_to_five_seconds(self, mock_urlopen, sleep, _turn):
        for header, wait in (("1", 1.0), ("3.5", 3.5), ("30", 5.0), ("0", 0.0),
                             ("Wed, 16 Dec 2026 10:00:00 GMT", 2.0), ("-1", 2.0), ("", 2.0)):
            with self.subTest(header=header):
                sleep.reset_mock()
                refused = HTTPError("u", 429, "Too Many Requests", {"Retry-After": header}, None)
                mock_urlopen.side_effect = [refused, _FakeResponse({"abstract": "text"})]
                client = SemanticScholarClient(timeout=5, retries=0)
                self.assertEqual(client.lookup_abstract("10.1/x"), ("text", None))
                sleep.assert_called_once_with(wait)

    def test_two_refusals_say_http_429(self, mock_urlopen, sleep, _turn):
        mock_urlopen.side_effect = [self._refused(), self._refused()]
        client = SemanticScholarClient(timeout=5, retries=0)
        self.assertEqual(client.lookup_abstract("10.1/x"), ("", "HTTP 429"))
        self.assertEqual(mock_urlopen.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_retries_stop_after_three_refused_lookups_in_a_row(self, mock_urlopen, sleep, _turn):
        mock_urlopen.side_effect = lambda *args, **kwargs: (_ for _ in ()).throw(self._refused())
        client = SemanticScholarClient(timeout=5, retries=0)
        for _ in range(5):
            self.assertEqual(client.lookup_abstract("10.1/x"), ("", "HTTP 429"))
        # Retries for the first three, then one request each.
        self.assertEqual(mock_urlopen.call_count, 8)
        self.assertEqual(sleep.call_count, 3)

    def test_an_answer_starts_the_count_again(self, mock_urlopen, _sleep, _turn):
        refused = self._refused
        mock_urlopen.side_effect = [
            refused(), refused(), refused(), refused(), refused(), refused(),  # three lookups, retried
            _FakeResponse({"abstract": "text"}),  # answered at once
            refused(), _FakeResponse({"abstract": "again"}),  # retried again
        ]
        client = SemanticScholarClient(timeout=5, retries=0)
        for _ in range(3):
            self.assertEqual(client.lookup_abstract("10.1/x"), ("", "HTTP 429"))
        self.assertEqual(client.lookup_abstract("10.1/x"), ("text", None))
        self.assertEqual(client.lookup_abstract("10.1/x"), ("again", None))
        self.assertEqual(mock_urlopen.call_count, 9)

    def test_other_failures_are_not_retried(self, mock_urlopen, sleep, _turn):
        for error in (HTTPError("u", 500, "Server Error", {}, None), URLError("timeout")):
            with self.subTest(error=error):
                mock_urlopen.reset_mock()
                sleep.reset_mock()
                mock_urlopen.side_effect = error
                SemanticScholarClient(timeout=5, retries=0).lookup_abstract("10.1/x")
                self.assertEqual(mock_urlopen.call_count, 1)
                sleep.assert_not_called()


class SemanticScholarSearchTests(unittest.TestCase):
    def _client(self, retries=0):
        return SemanticScholarClient(timeout=5, retries=retries)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_data_list_on_success(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"data": [{"title": "Paper A"}]})
        self.assertEqual(self._client().search("CRISPR", rows=5), [{"title": "Paper A"}])

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_list_on_non_429_http_error(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError(
            url="", code=503, msg="Unavailable", hdrs=None, fp=None
        )
        self.assertEqual(self._client().search("topic"), [])

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_list_on_url_error(self, mock_urlopen):
        mock_urlopen.side_effect = URLError("network down")
        self.assertEqual(self._client().search("topic"), [])

    @patch("academic_agent.source_clients.s2_hold_back")
    @patch("academic_agent.source_clients.urlopen")
    def test_retries_on_429_then_succeeds(self, mock_urlopen, hold_back):
        rate_err = HTTPError(
            url="", code=429, msg="Too Many Requests", hdrs=None, fp=None
        )
        ok_resp = _FakeResponse({"data": [{"title": "Paper B"}]})
        mock_urlopen.side_effect = [rate_err, ok_resp]
        result = SemanticScholarClient(timeout=5, retries=1).search("topic")
        self.assertEqual(result, [{"title": "Paper B"}])
        hold_back.assert_called_once_with(5)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_list_when_data_key_absent(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({})
        self.assertEqual(self._client().search("topic"), [])


# ---------------------------------------------------------------------------
# PubMedClient — _parse_article and _parse_xml
# ---------------------------------------------------------------------------

_VALID_ARTICLE_XML = """\
<PubmedArticle>
  <MedlineCitation>
    <PMID>12345678</PMID>
    <Article>
      <ArticleTitle>CRISPR gene therapy advances</ArticleTitle>
      <Abstract><AbstractText>Key advances in CRISPR editing.</AbstractText></Abstract>
      <AuthorList>
        <Author><LastName>Smith</LastName><ForeName>John</ForeName></Author>
        <Author><LastName>Jones</LastName><ForeName>Alice</ForeName></Author>
      </AuthorList>
      <ArticleDate DateType="Electronic">
        <Year>2023</Year><Month>6</Month><Day>1</Day>
      </ArticleDate>
      <ELocationID EIdType="doi">10.1234/crispr.2023</ELocationID>
    </Article>
  </MedlineCitation>
</PubmedArticle>"""


class PubMedParseArticleTests(unittest.TestCase):
    def _client(self):
        return PubMedClient(timeout=5, retries=0)

    def _parse(self, xml_str: str):
        return self._client()._parse_article(ET.fromstring(xml_str))

    def test_valid_article_returns_dict_with_title(self):
        result = self._parse(_VALID_ARTICLE_XML)
        self.assertIsNotNone(result)
        self.assertIn("CRISPR", result["title"])

    def test_valid_article_returns_doi(self):
        result = self._parse(_VALID_ARTICLE_XML)
        self.assertIsNotNone(result)
        self.assertIn("10.1234/crispr", result.get("doi", ""))

    def test_no_medline_citation_returns_none(self):
        self.assertIsNone(self._parse("<PubmedArticle></PubmedArticle>"))

    def test_no_article_element_returns_none(self):
        xml = "<PubmedArticle><MedlineCitation></MedlineCitation></PubmedArticle>"
        self.assertIsNone(self._parse(xml))

    def test_no_title_returns_none(self):
        xml = """\
<PubmedArticle>
  <MedlineCitation><Article></Article></MedlineCitation>
</PubmedArticle>"""
        self.assertIsNone(self._parse(xml))


class PubMedParseXmlTests(unittest.TestCase):
    def _client(self):
        return PubMedClient(timeout=5, retries=0)

    def test_valid_article_set_returns_one_result(self):
        xml = f"<PubmedArticleSet>{_VALID_ARTICLE_XML}</PubmedArticleSet>"
        results = self._client()._parse_xml(xml.encode("utf-8"))
        self.assertEqual(len(results), 1)
        self.assertIn("CRISPR", results[0]["title"])

    def test_malformed_article_skipped_valid_one_kept(self):
        xml = f"<PubmedArticleSet><PubmedArticle></PubmedArticle>{_VALID_ARTICLE_XML}</PubmedArticleSet>"
        results = self._client()._parse_xml(xml.encode("utf-8"))
        self.assertEqual(len(results), 1)

    def test_malformed_xml_bytes_returns_empty_list(self):
        self.assertEqual(self._client()._parse_xml(b"<not valid xml"), [])

    def test_empty_set_returns_empty_list(self):
        self.assertEqual(self._client()._parse_xml(b"<PubmedArticleSet/>"), [])


# ---------------------------------------------------------------------------
# OpenAlexClient
# ---------------------------------------------------------------------------

class OpenAlexFetchCitationTests(unittest.TestCase):
    def _client(self):
        return OpenAlexClient(timeout=5, retries=0)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_citation_count_as_int(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"cited_by_count": 42})
        self.assertEqual(self._client().fetch_citation_by_doi("10.1/x"), 42)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_zero_when_count_is_none(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"cited_by_count": None})
        self.assertEqual(self._client().fetch_citation_by_doi("10.1/x"), 0)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_none_on_url_error(self, mock_urlopen):
        mock_urlopen.side_effect = URLError("network down")
        self.assertIsNone(self._client().fetch_citation_by_doi("10.1/x"))

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_none_on_timeout(self, mock_urlopen):
        mock_urlopen.side_effect = TimeoutError()
        self.assertIsNone(self._client().fetch_citation_by_doi("10.1/x"))

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_none_on_json_error(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse("bad json {{")
        self.assertIsNone(self._client().fetch_citation_by_doi("10.1/x"))


class OpenAlexFetchReferencedWorksTests(unittest.TestCase):
    def _client(self):
        return OpenAlexClient(timeout=5, retries=0)

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_ids_truncated_to_top_n(self, mock_urlopen):
        ids = [f"W{i}" for i in range(50)]
        mock_urlopen.return_value = _FakeResponse({"referenced_works": ids})
        result = self._client().fetch_referenced_works("10.1/x", top_n=10)
        self.assertEqual(len(result), 10)
        self.assertEqual(result[0], "W0")

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_list_on_network_error(self, mock_urlopen):
        mock_urlopen.side_effect = URLError("down")
        self.assertEqual(self._client().fetch_referenced_works("10.1/x"), [])

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_empty_list_when_key_absent(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({})
        self.assertEqual(self._client().fetch_referenced_works("10.1/x"), [])

    @patch("academic_agent.source_clients.urlopen")
    def test_returns_full_list_when_under_top_n(self, mock_urlopen):
        ids = ["W1", "W2", "W3"]
        mock_urlopen.return_value = _FakeResponse({"referenced_works": ids})
        result = self._client().fetch_referenced_works("10.1/x", top_n=25)
        self.assertEqual(result, ids)


# ---------------------------------------------------------------------------
# ArxivClient
# ---------------------------------------------------------------------------

_ATOM_NS  = "http://www.w3.org/2005/Atom"
_ARXIV_NS = "http://arxiv.org/schemas/atom"

_VALID_ARXIV_FEED = f"""\
<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="{_ATOM_NS}" xmlns:arxiv="{_ARXIV_NS}">
  <entry>
    <title>Attention Is All You Need</title>
    <summary>Transformer architecture for sequence modeling.</summary>
    <id>http://arxiv.org/abs/1706.03762v5</id>
    <published>2017-06-12T00:00:00Z</published>
    <author><name>Vaswani, Ashish</name></author>
    <author><name>Shazeer, Noam</name></author>
    <arxiv:doi xmlns:arxiv="{_ARXIV_NS}">10.48550/arXiv.1706.03762</arxiv:doi>
  </entry>
</feed>"""


class ArxivParseFeedTests(unittest.TestCase):
    def _client(self):
        return ArxivClient(timeout=5, retries=0)

    def test_parses_valid_entry_title(self):
        results = self._client()._parse_feed(_VALID_ARXIV_FEED.encode("utf-8"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Attention Is All You Need")

    def test_parses_arxiv_url_from_id(self):
        results = self._client()._parse_feed(_VALID_ARXIV_FEED.encode("utf-8"))
        self.assertIn("1706.03762", results[0]["arxiv_url"])

    def test_parses_multiple_authors_joined(self):
        results = self._client()._parse_feed(_VALID_ARXIV_FEED.encode("utf-8"))
        self.assertIn("Vaswani", results[0]["authors"])

    def test_malformed_xml_bytes_returns_empty_list(self):
        self.assertEqual(self._client()._parse_feed(b"<broken"), [])

    def test_empty_feed_returns_empty_list(self):
        feed = f'<feed xmlns="{_ATOM_NS}"></feed>'
        self.assertEqual(self._client()._parse_feed(feed.encode()), [])

    def test_entry_missing_title_is_skipped(self):
        feed = f"""\
<feed xmlns="{_ATOM_NS}">
  <entry>
    <summary>No title here.</summary>
    <id>http://arxiv.org/abs/0000.00000</id>
    <published>2020-01-01T00:00:00Z</published>
  </entry>
</feed>"""
        self.assertEqual(self._client()._parse_feed(feed.encode()), [])

    def test_entry_with_parsing_error_skipped_valid_one_kept(self):
        bad_entry = f"<entry xmlns='{_ATOM_NS}'><title>OK paper</title><id>http://arxiv.org/abs/1234.56789</id><published>2022-01-01T00:00:00Z</published></entry>"
        feed = f'<feed xmlns="{_ATOM_NS}">{bad_entry}</feed>'
        results = self._client()._parse_feed(feed.encode())
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "OK paper")


@pytest.fixture(autouse=True)
def _fresh_semantic_scholar_turn(tmp_path, monkeypatch):
    """Each test starts with no pending Semantic Scholar wait, in a file of its own."""
    import academic_agent.source_clients as clients
    monkeypatch.setattr(clients, "_S2_TURN_FILE", tmp_path / "s2-turn")
    monkeypatch.setattr(clients, "_s2_next_turn", 0.0)


class OpenAlexKeyAndRefusalTests(unittest.TestCase):
    """Anonymous OpenAlex calls share a per-IP daily budget; refusals must be visible."""

    def test_an_api_key_is_sent_as_a_bearer_header(self):
        with patch.dict("os.environ", {"OPENALEX_API_KEY": "k-123"}):
            client = OpenAlexClient(timeout=5, retries=0)
        self.assertEqual(client.headers["Authorization"], "Bearer k-123")

    def test_no_key_sends_no_authorization_header(self):
        with patch.dict("os.environ", {}, clear=True):
            client = OpenAlexClient(timeout=5, retries=0)
        self.assertNotIn("Authorization", client.headers)

    @patch("academic_agent.source_clients.time.sleep")
    @patch("academic_agent.source_clients.urlopen")
    def test_a_refused_search_is_recorded_not_silent(self, mock_urlopen, _sleep):
        mock_urlopen.side_effect = HTTPError(url="", code=429, msg="Rate limit exceeded", hdrs=None, fp=None)
        client = OpenAlexClient(timeout=5, retries=1)
        self.assertEqual(client.search("hyperloop"), [])
        self.assertEqual(client.last_error, OPENALEX_RATE_LIMITED)

    @patch("academic_agent.source_clients.urlopen")
    def test_search_filters_on_title_and_abstract_by_citations(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"results": []})
        OpenAlexClient(timeout=5, retries=0).search("perovskite solar cells for grid storage")
        query = parse_qs(urlsplit(mock_urlopen.call_args.args[0].full_url).query)
        self.assertEqual(query["filter"], ["title_and_abstract.search:perovskite solar cells"])
        self.assertEqual(query["sort"], ["cited_by_count:desc"])

    @patch("academic_agent.source_clients.urlopen")
    def test_search_recent_title_only_and_title_and_abstract(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"results": []})
        client = OpenAlexClient(timeout=5, retries=0)

        client.search_recent("perovskite solar cells for grid storage", since_year=2024)
        title_query = parse_qs(urlsplit(mock_urlopen.call_args.args[0].full_url).query)
        self.assertEqual(
            title_query["filter"],
            ["title.search:perovskite solar cells,publication_year:>2023"],
        )
        self.assertEqual(title_query["sort"], ["publication_date:desc"])

        client.search_recent(
            "perovskite solar cells for grid storage", since_year=2024, in_abstract=True
        )
        abstract_query = parse_qs(urlsplit(mock_urlopen.call_args.args[0].full_url).query)
        self.assertEqual(
            abstract_query["filter"],
            ["title_and_abstract.search:perovskite solar cells,publication_year:>2023"],
        )
        self.assertEqual(abstract_query["sort"], ["publication_date:desc"])


class _Clock:
    """Wall-clock time that only moves when somebody sleeps."""

    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def patched(self):
        return patch.multiple("academic_agent.source_clients.time", time=lambda: self.now, sleep=self.sleep)


def _take_turns(turn_file, interval, ready, start, times):
    """Three turns in a process of its own; spawn needs this at module level."""
    import academic_agent.source_clients as clients
    clients._S2_TURN_FILE = Path(turn_file)
    clients._S2_MIN_INTERVAL_SECONDS = interval
    ready.release()
    start.wait()
    for _ in range(3):
        clients.s2_wait_turn()
        # When the turn was taken, not when this line got to run on a busy host.
        times.put(clients._s2_next_turn - interval)


class SemanticScholarPacingTests(unittest.TestCase):
    """The key application commits to one request per second on every endpoint."""

    def setUp(self):
        import academic_agent.source_clients as clients
        self.clients = clients

    def _in_another_process(self):
        """What this process remembers is gone; only the turn file is shared."""
        return patch.object(self.clients, "_s2_next_turn", 0.0)

    def test_consecutive_turns_are_at_least_one_second_apart(self):
        clock = _Clock()
        started = clock.now
        with clock.patched():
            self.clients.s2_wait_turn()
            self.assertEqual(clock.now, started)
            self.clients.s2_wait_turn()
        self.assertAlmostEqual(clock.now - started, 1.05, places=5)

    def test_two_processes_share_one_turn(self):
        interval = 0.2
        context = multiprocessing.get_context("spawn")
        ready, start, times = context.Semaphore(0), context.Event(), context.Queue()
        with tempfile.TemporaryDirectory() as folder:
            workers = [
                context.Process(target=_take_turns, args=(f"{folder}/turn", interval, ready, start, times))
                for _ in range(2)
            ]
            for worker in workers:
                worker.start()
            try:
                for _ in workers:
                    self.assertTrue(ready.acquire(timeout=60))
                start.set()
                taken = sorted(times.get(timeout=60) for _ in range(6))
            finally:
                for worker in workers:
                    worker.join(timeout=60)
                    worker.kill()
        gaps = [later - earlier for earlier, later in zip(taken, taken[1:], strict=False)]
        self.assertGreaterEqual(min(gaps), interval - 0.001, gaps)

    def test_a_hold_back_reaches_a_process_that_is_already_waiting(self):
        clock = _Clock()
        started = clock.now
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock.sleep(seconds)
            if len(slept) == 1:  # refused elsewhere while this one waited
                with self._in_another_process():
                    self.clients.s2_hold_back(10)

        with clock.patched(), patch.object(self.clients.time, "sleep", side_effect=sleep):
            self.clients.s2_wait_turn()
            self.clients.s2_wait_turn()
        self.assertAlmostEqual(clock.now - started, 11.05, places=5)

    def test_a_hold_back_never_shortens_a_longer_one(self):
        clock = _Clock()
        started = clock.now
        with clock.patched():
            self.clients.s2_hold_back(10)
            self.clients.s2_hold_back(3)
            self.clients.s2_wait_turn()
        self.assertAlmostEqual(clock.now - started, 10, places=5)

    def test_without_a_usable_file_the_turn_still_holds_in_this_process(self):
        clock = _Clock()
        started = clock.now
        with tempfile.TemporaryDirectory() as folder, clock.patched(), \
                patch.object(self.clients, "_S2_TURN_FILE", Path(folder) / "missing" / "turn"):
            self.clients.s2_wait_turn()
            self.clients.s2_wait_turn()
        self.assertAlmostEqual(clock.now - started, 1.05, places=5)

    def test_an_unusable_time_in_the_file_does_not_stop_a_run(self):
        clock = _Clock()
        for content in ("", "not a time", "nan", "inf", f"{clock.now + 86_400:.6f}"):
            with self.subTest(content=content), clock.patched(), self._in_another_process():
                self.clients._S2_TURN_FILE.write_text(content, encoding="ascii")
                started = clock.now
                self.clients.s2_wait_turn()
                self.assertEqual(clock.now, started)
                self.clients.s2_wait_turn()
                self.assertAlmostEqual(clock.now - started, 1.05, places=5)

    def _search(self, *retry_after):
        """Refuse a search with these headers, then answer: request times, results, last_error."""
        clock = _Clock()
        started = clock.now
        sent = []
        headers = list(retry_after)

        def urlopen(*_args, **_kwargs):
            sent.append(round(clock.now - started, 2))
            if headers:
                value = headers.pop(0)
                value = value(clock.now) if callable(value) else value
                raise HTTPError("u", 429, "Too Many Requests", {} if value is None else {"Retry-After": value}, None)
            return _FakeResponse({"data": [{"title": "Paper"}]})

        client = SemanticScholarClient(timeout=5, retries=2)
        with clock.patched(), patch("academic_agent.source_clients.urlopen", side_effect=urlopen):
            found = client.search("hyperloop")
        return sent, found, client.last_error

    def test_a_refused_search_waits_as_long_as_retry_after_asks(self):
        papers = [{"title": "Paper"}]
        for header, second_request in (
            ("3", 3.0),
            ("60", 60.0),
            (lambda now: formatdate(now + 7, usegmt=True), 7.0),
            # No wait left: only the usual second between two requests.
            (lambda now: formatdate(now - 60, usegmt=True), 1.05),
            ("-5", 1.05),
            # Unreadable: the usual back-off.
            ("soon", 5.0),
            ("nan", 5.0),
            (None, 5.0),
        ):
            with self.subTest(second_request=second_request):
                self.clients._S2_TURN_FILE.unlink(missing_ok=True)
                with self._in_another_process():
                    self.assertEqual(self._search(header), ([0.0, second_request], papers, None))

    def test_a_longer_wait_than_a_minute_ends_the_search(self):
        for header in ("120", lambda now: formatdate(now + 3600, usegmt=True)):
            with self.subTest(header=header):
                self.clients._S2_TURN_FILE.unlink(missing_ok=True)
                with self._in_another_process():
                    self.assertEqual(self._search(header), ([0.0], [], S2_RATE_LIMITED))

    def test_three_plain_refusals_are_five_and_ten_seconds_apart(self):
        self.assertEqual(self._search(None, None, None), ([0.0, 5.0, 15.0], [], S2_RATE_LIMITED))

    @patch("academic_agent.source_clients.urlopen")
    def test_every_semantic_scholar_request_waits_its_turn(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse({"data": [], "abstract": ""})
        with patch("academic_agent.source_clients.s2_wait_turn") as turn:
            client = SemanticScholarClient(timeout=5, retries=0)
            client.search("hyperloop")
            client.get_abstract_by_doi("10.1/x")
        self.assertEqual(turn.call_count, 2)

    def test_the_arxiv_citation_backfill_waits_its_turn_too(self):
        import inspect

        from academic_agent import source_pipeline
        self.assertIn("s2_wait_turn()", inspect.getsource(source_pipeline.collect_source_collection))
