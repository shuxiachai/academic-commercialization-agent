"""A patent page that cannot be read says why, in the audit and in retrieval health.

When every patent page was "unreadable", nothing saved could tell a refusal
from a timeout, and retrieval health showed no failure at all.
A local HTTP server stands in for the site; no request leaves the machine.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import getproxies

import pytest

from academic_agent import evidence, patent_applicants
from academic_agent.source_pipeline import SearchAudit, _name_patent_applicants, collect_source_collection
from api import retrieval_health
from api.models import RetrievalHealth
from tests.test_patent_applicants import header, patent
from tests.test_source_pipeline import (
    MatchingCrossref, _NullArXiv, _NullLens, _NullOpenAlex, _NullPubMed, _NullS2, fake_search,
)

SECRET = "third-party-words"
CHALLENGE = f"<html><title>Sorry</title><body>unusual traffic {SECRET}</body></html>"


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status, body="", content_type="text/html; charset=utf-8", **headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        with self.server.lock:
            self.server.asked.append(self.path)
            self.server.open_now += 1
            self.server.most_at_once = max(self.server.most_at_once, self.server.open_now)
        time.sleep(self.server.pause)
        with self.server.lock:   # before the reply, which is what lets the reader ask again
            self.server.open_now -= 1
        case = self.server.cases.get(self.path.strip("/"), self.path.strip("/"))
        if case == "ok":
            self._send(200, header(current=("Climeworks AG",)))
        elif case == "nobody":
            self._send(200, header(inventors=()))
        elif case == "challenge":
            self._send(200, CHALLENGE)
        elif case == "pdf":
            self._send(200, SECRET, "application/pdf")
        elif case == "charset":
            self._send(200, SECRET, "text/html; charset=x-no-such-charset")
        elif case == "slow":
            self.server.release.wait(5)
        elif case == "drop":
            self.connection.shutdown(socket.SHUT_RDWR)
        elif case == "garbage":
            self.wfile.write(f"{SECRET}\r\n\r\n".encode())
        elif case == "loop":
            self._send(302, Location="/loop")
        elif case == "lost":
            self._send(302)
        elif case == "inside":
            self._send(302, Location=f"http://10.0.0.5/{SECRET}")
        elif case == "sorry":
            self._send(302, Location=f"/429-wait?{SECRET}")
        elif case.startswith("429-wait"):
            self._send(429, CHALLENGE, Retry_After="120")
        elif case == "429-odd":
            self._send(429, CHALLENGE, Retry_After=SECRET)
        else:
            self._send(int(case), CHALLENGE)


class _Server(ThreadingHTTPServer):
    # The default queue holds five connections, and one that finds it full tries
    # again after a second: a false timeout, were eight pages asked for at once.
    request_queue_size = 32


@pytest.fixture
def site(monkeypatch):
    server = _Server(("127.0.0.1", 0), _Site)
    server.daemon_threads = True
    server.asked, server.cases, server.release = [], {}, threading.Event()
    server.lock, server.open_now, server.most_at_once, server.pause = threading.Lock(), 0, 0, 0
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    server.base = base
    for name in getproxies():
        monkeypatch.delenv(f"{name}_proxy", raising=False)
        monkeypatch.delenv(f"{name.upper()}_PROXY", raising=False)
    # Only the stand-in site is exempt; every other address meets the real check.
    monkeypatch.setattr(patent_applicants, "_validate_public_url", lambda url: (
        (True, "") if url.startswith(base + "/") else evidence._validate_public_url(url)))
    monkeypatch.setattr(patent_applicants, "google_patents_url",
                        lambda url, title=None: f"{base}/{url.split('/patent/')[1].split('/')[0]}")
    # Long enough for a slow CI machine to answer, and shorter than the "slow" case.
    monkeypatch.setattr(patent_applicants, "TIMEOUT_SECONDS", 2)
    yield server
    server.release.set()
    server.shutdown()
    server.server_close()


def facts(case):
    return patent_applicants.patent_page_facts(f"https://patents.google.com/patent/{case}/en")


@pytest.mark.allow_page_fetch
@pytest.mark.parametrize("case,why", [
    ("403", "HTTP 403"),
    ("404", "HTTP 404"),
    ("429", "HTTP 429"),
    ("429-wait", "HTTP 429, retry after 120 s"),
    ("429-odd", "HTTP 429"),
    ("500", "HTTP 500"),
    ("503", "HTTP 503"),
    ("slow", "timeout"),
    ("drop", "connection failed"),
    ("garbage", "connection failed"),
    ("pdf", "not HTML"),
    ("charset", "unusable reply"),
    ("loop", "too many redirects"),
    ("lost", "redirect without an address"),
    ("inside", "address not allowed, after 1 redirect"),
    ("sorry", "HTTP 429, retry after 120 s, after 1 redirect"),
    ("challenge", "no patent content"),
])
def test_each_failure_is_told_apart_without_the_sites_own_words(site, case, why):
    assert facts(case) == ([], "unreadable", {}, why, "")
    # One request per page and hop, as before: a refusal is never retried.
    assert len(site.asked) == {"loop": 5, "sorry": 2}.get(case, 1)


@pytest.mark.allow_page_fetch
def test_a_page_that_was_read_gives_no_reason(site):
    assert facts("ok")[:2] == (["Climeworks AG"], "named") and facts("ok")[3] == ""
    # Read, and it states its dates: naming no applicant is not a failure to read.
    names, status, dates, why, _title = facts("nobody")
    assert (names, status, why) == ([], "none", "") and dates["publication"] == date(2012, 5, 15)


@pytest.mark.allow_page_fetch
def test_an_unresolved_host_is_an_outage_and_not_a_refused_address(monkeypatch):
    def no_dns(*_args, **_kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr("socket.getaddrinfo", no_dns)
    assert facts("US1")[3] == "DNS lookup failed"


# ---------------------------------------------------------------------------
# A run: its audit rows, and what retrieval health makes of them
# ---------------------------------------------------------------------------

NUMBERS = [f"US1000000{n}" for n in range(1, 9)]


def eight_patents(query):
    found = fake_search(query)
    if "patents.google.com" in found["organic"][0]["link"]:
        row = found["organic"][0]
        found["organic"] = [{**row, "title": f"Test commercialization patent record {n}",
                             "link": f"https://patents.google.com/patent/{n}"} for n in NUMBERS]
    return found


def collect():
    return collect_source_collection(
        "Test commercialization topic", searcher=eight_patents, crossref=MatchingCrossref(),
        openalex=_NullOpenAlex(), s2=_NullS2(), pubmed=_NullPubMed(), arxiv=_NullArXiv(),
        lens=_NullLens(), url_checker=lambda url: (True, ""), minimum_sources=3,
        maximum_sources=8, accessed_date=date(2026, 7, 2))


def audit_rows(record):
    return {row["query"].split("]")[0][1:]: row for row in record["audit"] if row["query"].startswith("[Patent-")}


def summarize(tmp_path, records):
    for n, record in enumerate(records):
        (tmp_path / str(n)).mkdir()
        (tmp_path / str(n) / "validated_sources.json").write_text(json.dumps(record), encoding="utf-8")
    dirs = [tmp_path / str(n) for n in range(len(records))]
    return RetrievalHealth(**retrieval_health.summarize(dirs)).model_dump()


def patent_lane(summary):
    return next((lane for lane in summary["lanes"] if lane["lane"] == "Patent-Pages"), None)


@pytest.mark.allow_page_fetch
def test_a_run_that_reads_no_patent_page_fails_and_shows_why(site, tmp_path):
    site.cases = dict(zip(NUMBERS, ["500"] * 5 + ["challenge", "drop", "429-wait"], strict=True))
    record = collect().model_dump(mode="json")
    rows = audit_rows(record)
    assert len(record["patent_sources"]) == 8
    assert rows["Patent-Applicants"]["result_count"] == 8
    assert sorted(note.split("; ")[1] for note in rows["Patent-Applicants"]["rejected_reasons"]) == sorted(
        ["HTTP 500"] * 5 + ["no patent content", "connection failed", "HTTP 429, retry after 120 s"])
    assert rows["Patent-Dates"]["result_count"] == 0, "pages read, not pages asked for"
    assert SECRET not in json.dumps(record) and site.base not in json.dumps(record)

    summary = summarize(tmp_path, [record] * 3)
    assert patent_lane(summary) == {
        "lane": "Patent-Pages", "observed_runs": 3, "empty_runs": 3, "failed_runs": 3,
        "pages": {"asked": 24, "read": 0,
                  "unread": {"HTTP 429": 3, "HTTP 500": 15, "connection failed": 3, "no patent content": 3}}}
    assert summary["failing"] == ["Patent-Pages"]
    assert not any(number in json.dumps(summary) for number in NUMBERS)


@pytest.mark.allow_page_fetch
def test_a_run_that_reads_some_pages_has_not_failed_but_shows_the_share(site, tmp_path):
    site.cases = dict(zip(NUMBERS, ["ok"] * 5 + ["500"] * 3, strict=True))
    record = collect().model_dump(mode="json")
    assert audit_rows(record)["Patent-Dates"]["result_count"] == 5
    summary = summarize(tmp_path, [record] * 3)
    lane = patent_lane(summary)
    assert (lane["observed_runs"], lane["empty_runs"], lane["failed_runs"]) == (3, 0, 0)
    assert lane["pages"] == {"asked": 24, "read": 15, "unread": {"HTTP 500": 9}}
    assert summary["failing"] == [] and "Patent-Pages" not in summary["mostly_empty"]


# ---------------------------------------------------------------------------
# One page after another, and none after a refusal
# ---------------------------------------------------------------------------

def read(site, *cases):
    """The eight patents after their pages were read, and the audit rows by name."""
    site.cases = dict(zip(NUMBERS, cases, strict=True))
    rows = [patent(f"P{n}", f"https://patents.google.com/patent/{number}/en")
            for n, number in enumerate(NUMBERS, 1)]
    names, audits = _name_patent_applicants(rows, patent_applicants.patent_page_facts)
    return rows, names, audit_rows({"audit": [audit.model_dump(mode="json") for audit in audits]})


def unread(audits):
    lane = retrieval_health._patent_pages({"audit": list(audits.values())})
    return lane[1]


NOT_ASKED = "no applicant found (unreadable); not asked after a refusal"


@pytest.mark.allow_page_fetch
def test_pages_are_asked_for_one_at_a_time_and_in_order(site):
    site.pause = 0.02
    rows, names, audits = read(site, *["ok"] * 8)
    assert site.asked == [f"/{number}" for number in NUMBERS]
    assert site.most_at_once == 1
    assert list(names) == audits["Patent-Applicants"]["accepted_source_ids"] == [f"P{n}" for n in range(1, 9)]
    assert {row.publisher for row in rows} == {"Climeworks AG"}
    assert {row.published_date for row in rows} == {date(2012, 5, 15)}
    assert audits["Patent-Applicants"]["rejected_reasons"] == []
    assert audits["Patent-Dates"]["result_count"] == 8


@pytest.mark.allow_page_fetch
@pytest.mark.parametrize("status", ["503", "429", "403"])
def test_a_refusal_on_the_first_page_is_the_only_request(site, status):
    rows, names, audits = read(site, status, *["ok"] * 7)
    assert site.asked == [f"/{NUMBERS[0]}"]
    assert names == {} and all(row.published_date is None for row in rows)
    row = audits["Patent-Applicants"]
    assert row["result_count"] == 8, "pages wanted, asked for or not"
    assert row["rejected_reasons"] == [
        f"P1: no applicant found (unreadable); HTTP {status}", *(f"P{n}: {NOT_ASKED}" for n in range(2, 9))]
    # The status stays visible beside the pages it kept from being asked for.
    assert unread(audits) == {f"HTTP {status}": 1, "not asked after a refusal": 7}
    assert retrieval_health.run_lanes({"audit": [row]})["Patent-Pages"]["failed"]


@pytest.mark.allow_page_fetch
def test_a_refusal_part_way_keeps_what_was_read(site):
    _rows, names, audits = read(site, "ok", "ok", "ok", "sorry", *["ok"] * 4)
    # The fourth page redirects, and the address it leads to refuses.
    assert [path.split("?")[0] for path in site.asked] == [*(f"/{n}" for n in NUMBERS[:4]), "/429-wait"]
    assert list(names) == ["P1", "P2", "P3"]
    assert audits["Patent-Dates"]["result_count"] == 3
    assert unread(audits) == {"HTTP 429": 1, "not asked after a refusal": 4}
    assert not retrieval_health.run_lanes({"audit": list(audits.values())})["Patent-Pages"]["failed"]


@pytest.mark.allow_page_fetch
@pytest.mark.parametrize("case,why", [
    ("404", "HTTP 404"), ("500", "HTTP 500"), ("502", "HTTP 502"), ("slow", "timeout"),
    ("drop", "connection failed"), ("pdf", "not HTML"), ("challenge", "no patent content"),
])
def test_any_other_failure_goes_on_to_the_next_page(site, case, why):
    _rows, names, audits = read(site, "ok", "ok", case, *["ok"] * 5)
    assert site.asked == [f"/{number}" for number in NUMBERS]
    assert list(names) == ["P1", "P2", "P4", "P5", "P6", "P7", "P8"]
    assert audits["Patent-Applicants"]["rejected_reasons"] == [f"P3: no applicant found (unreadable); {why}"]


@pytest.mark.allow_page_fetch
def test_the_deadline_part_way_keeps_what_was_read(site, monkeypatch):
    monkeypatch.setattr("academic_agent.source_pipeline._APPLICANT_DEADLINE_SECONDS", 1.0)
    monkeypatch.setattr(patent_applicants, "TIMEOUT_SECONDS", 30)
    started = time.monotonic()
    _rows, names, audits = read(site, "ok", "ok", "slow", *["ok"] * 5)
    assert time.monotonic() - started < 3, "the page in progress is not waited for"
    assert site.asked == [f"/{number}" for number in NUMBERS[:3]]
    assert list(names) == ["P1", "P2"]
    assert audits["Patent-Applicants"]["rejected_reasons"] == [
        f"P{n}: page not read within 1 s" for n in range(3, 9)]
    assert unread(audits) == {"over the shared deadline": 6}
    site.release.set()   # the abandoned page ends; nothing queued behind it starts
    time.sleep(0.2)
    assert len(site.asked) == 3


def test_an_interrupted_reading_asks_for_nothing_more(monkeypatch):
    """Cancelling a run ends its process; an exception here must not leave a queue behind either."""
    asked = []

    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("concurrent.futures.wait", interrupted)
    rows = [patent(f"P{n}", f"https://patents.google.com/patent/US{n}/en") for n in range(1, 9)]
    with pytest.raises(KeyboardInterrupt):
        _name_patent_applicants(rows, lambda url: asked.append(url) or ([], "none", {}, ""))
    time.sleep(0.05)
    assert len(asked) <= 1


def test_pages_that_never_answer_are_still_counted(monkeypatch):
    """No [Patent-Dates] row is written then, so the count cannot rest on it."""
    monkeypatch.setattr("academic_agent.source_pipeline._APPLICANT_DEADLINE_SECONDS", 0.05)
    release = threading.Event()

    def lookup(url):
        if url.endswith("US1/en"):
            raise RuntimeError(SECRET)
        release.wait(5)
        return [], "none", {}, ""

    rows = [patent(f"P{n}", f"https://patents.google.com/patent/US{n}/en") for n in (1, 2)]
    try:
        _names, audits = _name_patent_applicants(rows, lookup)
    finally:
        release.set()
    record = {"audit": [audit.model_dump(mode="json") for audit in audits]}
    assert list(audit_rows(record)) == ["Patent-Applicants"]
    assert retrieval_health.run_lanes(record)["Patent-Pages"]["failed"]
    assert retrieval_health._patent_pages(record)[1] == {"over the shared deadline": 1, "reader error": 1}


# ---------------------------------------------------------------------------
# Runs saved before the reason was kept, and the alert's window
# ---------------------------------------------------------------------------

def saved_before(named, unreadable, none=0):
    asked = named + unreadable + none
    notes = [f"P{n}: no applicant found (unreadable)" for n in range(unreadable)]
    notes += [f"P{n + unreadable}: no applicant found (none)" for n in range(none)]
    return {"audit": [
        SearchAudit(domain="patent", query="[Patent-Applicants] current assignee from each patent's Google Patents page",
                    result_count=asked, accepted_source_ids=[f"P{n}" for n in range(named)],
                    rejected_reasons=notes).model_dump(),
        SearchAudit(domain="patent", query="[Patent-Dates] publication date from each patent's Google Patents page",
                    result_count=asked, accepted_source_ids=[f"P{n}" for n in range(named)]).model_dump()]}


def test_older_runs_keep_their_outcome(tmp_path):
    summary = summarize(tmp_path, [saved_before(8, 0), saved_before(0, 0, none=8), saved_before(0, 8), {"audit": []}])
    assert summary["runs_examined"] == 4
    assert patent_lane(summary) == {
        "lane": "Patent-Pages", "observed_runs": 3, "empty_runs": 1, "failed_runs": 1,
        "pages": {"asked": 24, "read": 16, "unread": {"not recorded": 8}}}
    assert summary["failing"] == []


def test_a_run_with_no_patent_page_to_read_is_not_observed(tmp_path):
    lens = patent("P1", "https://www.lens.org/lens/patent/123")
    assert _name_patent_applicants([lens], lambda url: pytest.fail("nothing to look up")) == ({}, [])
    assert patent_lane(summarize(tmp_path, [{"audit": []}, saved_before(0, 0)])) is None


@pytest.mark.parametrize("failed,alerts", [(1, False), (9, False), (10, True)])
def test_one_bad_day_does_not_alert(tmp_path, failed, alerts):
    records = [saved_before(0, 8)] * failed + [saved_before(8, 0)] * (20 - failed)
    assert ("Patent-Pages" in summarize(tmp_path, records)["failing"]) is alerts


@pytest.mark.parametrize("note,reason", [
    ("P1: no applicant found (none)", None),
    ("P1: no applicant found (no_number)", None),
    ("P1: page could not be read", "reader error"),
    ("P1: page not read within 20 s", "over the shared deadline"),
    ("P1: no applicant found (unreadable)", "not recorded"),
    ("P1: no applicant found (unreadable); HTTP 429, retry after 5 s", "HTTP 429"),
    (f"P1: no applicant found (unreadable); {SECRET}", "not recorded"),
])
def test_only_known_reasons_are_read_back(note, reason):
    assert patent_applicants.unread_reason(note) == reason


def test_a_retry_after_date_becomes_seconds_and_stays_short():
    from email.utils import formatdate

    seconds = patent_applicants._retry_after_seconds(formatdate(time.time() + 90, usegmt=True))
    assert 85 <= seconds <= 91
    assert str(patent_applicants.PageNotRead("HTTP 429", retry_after=1e300)) == "HTTP 429, retry after 9999999 s"
