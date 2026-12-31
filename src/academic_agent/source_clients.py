"""External API client classes for the source collection pipeline.

Extracted from source_pipeline.py. Import anything you need from here;
source_pipeline re-exports these symbols for backwards compatibility.
"""

import json
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen


_TOPIC_PREPOSITIONS = frozenset({
    "for", "in", "with", "using", "via", "through", "by", "on", "at",
})

class SourceCollectionError(RuntimeError):
    """Raised when a truthful minimum source set cannot be assembled.

    Diagnostics travel on the exception because a failed collection has no
    SourceCollection object to persist. Keeping the audit only in a local
    variable made the most important failed runs the least inspectable ones.
    """

    def __init__(
        self, message: str, *, diagnostics: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.diagnostics = dict(diagnostics or {})


# What an academic client records when it gives up. The audit shows these
# beside the empty result; /api/health/retrieval counts them across runs.
S2_RATE_LIMITED = (
    "Semantic Scholar refused the request (HTTP 429: rate limit); "
    "set SEMANTIC_SCHOLAR_API_KEY"
)
PUBMED_RATE_LIMITED = (
    "PubMed refused the request (HTTP 429: rate limit); set NCBI_API_KEY"
)
ARXIV_RATE_LIMITED = "arXiv refused the request (HTTP 429: rate limit)"
_REQUEST_FAILED_NETWORK = "request failed (network error, timeout or unreadable reply)"


# Semantic Scholar's introductory limit is one request per second across all
# endpoints, with or without a key, and the key application commits to
# staying under it. Every run is a process of its own, so the time of the next
# request is kept in a file that all processes on this host share.
_S2_MIN_INTERVAL_SECONDS = 1.05
_S2_MAX_HOLD_BACK_SECONDS = 60.0
_S2_TURN_FILE = Path(tempfile.gettempdir()) / "academic-agent-s2-turn"
_S2_TURN_BYTES = 20  # fixed width, so a write never has to shorten the file
_s2_turn_lock = threading.Lock()
_s2_next_turn = 0.0  # wall clock: time.monotonic() is only defined within one process


def _lock_s2_turn_file(fd: int, *, lock: bool) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK if lock else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX if lock else fcntl.LOCK_UN)


@contextmanager
def _s2_turn_file() -> Iterator[int | None]:
    """The locked turn file, or None when this host does not let us use it."""
    try:
        # The temporary directory can be shared with other users: never follow
        # a link that somebody else put there.
        fd = os.open(_S2_TURN_FILE, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        yield None
        return
    try:
        try:
            _lock_s2_turn_file(fd, lock=True)
        except OSError:
            yield None
            return
        try:
            yield fd
        finally:
            _lock_s2_turn_file(fd, lock=False)
    finally:
        os.close(fd)


def _s2_advance_turn(*, hold_back: float | None = None) -> float:
    """Take the turn if it is free, or push it back by `hold_back` seconds.

    Returns the seconds until the next request may go out: 0 when the caller
    has just taken the turn. The locks are held only while the time is read
    and written, never during a wait, so a process that is already waiting
    still sees a hold-back that another one adds.
    """
    global _s2_next_turn
    with _s2_turn_lock, _s2_turn_file() as fd:
        next_turn = _s2_next_turn
        if fd is not None:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                next_turn = max(next_turn, float(os.read(fd, _S2_TURN_BYTES) or 0))
            except (OSError, ValueError):
                pass
        now = time.time()
        wait = next_turn - now
        # No wait is ever longer than a hold-back. A later time comes from a
        # damaged file or a clock that was set back, and must not stop a run.
        if not 0 < wait <= _S2_MAX_HOLD_BACK_SECONDS + _S2_MIN_INTERVAL_SECONDS:
            wait = 0.0
        if hold_back is not None:
            wait = max(wait, min(hold_back, _S2_MAX_HOLD_BACK_SECONDS))
            _s2_next_turn = now + wait
        elif wait == 0:
            _s2_next_turn = now + _S2_MIN_INTERVAL_SECONDS
        else:
            return wait
        if fd is not None:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{_s2_next_turn:0{_S2_TURN_BYTES}.6f}".encode("ascii"))
            except OSError:
                pass
        return wait


def s2_wait_turn() -> None:
    """Block until this host may send its next Semantic Scholar request."""
    while wait := _s2_advance_turn():
        time.sleep(wait)


def s2_hold_back(seconds: float) -> None:
    """Let no Semantic Scholar request leave this host for `seconds`, at most 60."""
    _s2_advance_turn(hold_back=seconds)


def _retry_after_seconds(value: str | None) -> float | None:
    """The wait a Retry-After header asks for, or None without a readable one.

    RFC 9110 allows a number of seconds or an HTTP date. A time that has
    passed is no wait.
    """
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = when.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(seconds, 0.0) if math.isfinite(seconds) else None


def _abstract_retry_wait(retry_after: str | None) -> float:
    """Seconds to wait before asking Semantic Scholar again for a refused
    abstract: its Retry-After in seconds, at most 5, or 2 without a usable one.

    search() honours Retry-After up to 60 s, but an abstract lookup is
    best-effort and runs once per paper, so a longer wait is not worth it.
    """
    try:
        wait = float(retry_after) if retry_after else 2.0
    except ValueError:
        return 2.0
    if wait != wait or wait < 0:
        return 2.0
    return min(wait, 5.0)


class SemanticScholarClient:
    """Client for the Semantic Scholar Academic Graph API.

    Anonymous use shares a public pool that answered 429 on every run checked
    on 2026-10-21; set SEMANTIC_SCHOLAR_API_KEY to use a key. Calls from all
    processes on one host are spaced at least one second apart (s2_wait_turn).
    """

    _BASE_URL = "https://api.semanticscholar.org/graph/v1/paper"
    _SEARCH_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
    _FIELDS = "title,abstract,year,citationCount,externalIds,publicationVenue,publicationDate"

    def __init__(self, *, timeout: int = 15, retries: int = 2) -> None:
        self.timeout = timeout
        self.retries = retries
        key = os.getenv("SEMANTIC_SCHOLAR_API_KEY")
        self.headers: dict[str, str] = {"User-Agent": "AcademicAgentSourceCollector/1.0"}
        if key:
            self.headers["x-api-key"] = key
        # Set when search gives up, so the audit can tell a refusal from a
        # topic with no papers. Abstract lookups are best-effort and do not set it.
        self.last_error: str | None = None
        # Abstract lookups in a row that ended in HTTP 429; see lookup_abstract().
        self._abstract_refusals = 0

    def get_abstract_by_doi(self, doi: str) -> str:
        """Fetch abstract text for a paper by DOI from S2. Returns '' on failure."""
        return self.lookup_abstract(doi)[0]

    def lookup_abstract(self, doi: str) -> tuple[str, str | None]:
        """The abstract S2 holds for a DOI, and why there is none when it did not answer.

        Returns (text, None) when S2 answered, text being "" when it lists no
        abstract, and ("", reason) when it gave no answer: "HTTP 429", another
        status, a network error or an unreadable reply. The two used to share
        "": measured on 2026-11-27, S2 answered "abstract": null for Elsevier
        works OpenAlex also lists without one, and HTTP 429 for others, and the
        audit called both "0 chars".

        A refusal (HTTP 429) is asked once more, after the wait its
        Retry-After header names, at most 5 s, or 2 s without one. A paper whose
        abstract can't be had is left out (the writer and the citation check
        work from the abstract), so a refusal that lasts a moment cost the
        paper: on 2026-12-15 one run lost six papers that way, three plainly
        on its topic, as "Semantic Scholar did not answer: HTTP 429" (#1083).
        Only one retry, and none once three lookups in a row have ended in a
        429, for the rest of the client's life: when Semantic Scholar keeps
        refusing, a retry per paper would hold the run up for every one of
        them for nothing. An answer starts the count again. Any other
        failure is not retried, and the reasons are as before: "HTTP 429"
        when the second request is refused too.
        """
        url = f"{self._BASE_URL}/DOI:{quote(doi, safe='')}?fields=abstract"
        request = Request(url, headers=self.headers)

        retry_after: list[str | None] = [None]

        def ask() -> tuple[str, str | None]:
            try:
                s2_wait_turn()
                with urlopen(request, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except HTTPError as exc:
                retry_after[0] = exc.headers.get("Retry-After") if exc.headers else None
                return "", f"HTTP {exc.code}"
            except (json.JSONDecodeError, UnicodeDecodeError):
                return "", "unreadable reply"
            except (OSError, URLError, TimeoutError):
                return "", "network error"
            if not isinstance(payload, dict):
                return "", "unreadable reply"
            return str(payload.get("abstract") or ""), None

        text, reason = ask()
        if reason == "HTTP 429" and self._abstract_refusals < 3:
            time.sleep(_abstract_retry_wait(retry_after[0]))
            text, reason = ask()
        if reason == "HTTP 429":
            self._abstract_refusals += 1
        elif reason is None:
            self._abstract_refusals = 0
        return text, reason

    def search(self, topic: str, rows: int = 15) -> list[dict[str, Any]]:
        params = urlencode({
            "query": topic,
            "limit": min(rows, 100),
            "fields": self._FIELDS,
        })
        request = Request(f"{self._SEARCH_URL}?{params}", headers=self.headers)
        for attempt in range(self.retries + 1):
            try:
                s2_wait_turn()
                with urlopen(request, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return payload.get("data") or []
            except HTTPError as exc:
                if exc.code == 429:
                    wait = _retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
                    if wait is None:
                        wait = 5 * 2 ** attempt
                    # A retry before the time the server named would only be
                    # refused again, and source collection has no deadline of
                    # its own, so a longer wait than this ends the search.
                    if attempt >= self.retries or wait > _S2_MAX_HOLD_BACK_SECONDS:
                        self.last_error = S2_RATE_LIMITED
                        return []
                    s2_hold_back(wait)
                    continue
                self.last_error = f"Semantic Scholar request failed (HTTP {exc.code})"
                return []
            except (URLError, TimeoutError, OSError, json.JSONDecodeError):
                if attempt >= self.retries:
                    self.last_error = f"Semantic Scholar {_REQUEST_FAILED_NETWORK}"
                    return []
                time.sleep(0.75 * (attempt + 1))
        return []


_PM_MONTH = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}

class PubMedClient:
    """Client for NCBI PubMed E-utilities. Free, no key required.
    Set NCBI_API_KEY to raise rate limit from 3 to 10 req/s.
    """

    _ESEARCH  = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    _EFETCH   = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    _ESUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"

    def __init__(self, *, timeout: int = 25, retries: int = 2) -> None:
        self.timeout = timeout
        self.retries = retries
        self._api_key = os.getenv("NCBI_API_KEY") or ""
        self._ua = "AcademicAgentSourceCollector/1.0"
        # Set when a request gives up, so the audit can tell a refusal from a
        # topic with no papers.
        self.last_error: str | None = None

    def _get(self, url: str) -> bytes:
        req = Request(url, headers={"User-Agent": self._ua})
        for attempt in range(self.retries + 1):
            try:
                with urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except HTTPError as exc:
                if exc.code == 429:
                    if attempt >= self.retries:
                        self.last_error = PUBMED_RATE_LIMITED
                        return b""
                    time.sleep(3 * (attempt + 1))
                    continue
                self.last_error = f"PubMed request failed (HTTP {exc.code})"
                return b""
            except (URLError, TimeoutError, OSError):
                if attempt >= self.retries:
                    self.last_error = f"PubMed {_REQUEST_FAILED_NETWORK}"
                    return b""
                time.sleep(0.75 * (attempt + 1))
        return b""

    def search(self, topic: str, rows: int = 15) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "db": "pubmed",
            "term": topic,
            "retmax": min(rows, 100),
            "retmode": "json",
            "sort": "relevance",
        }
        if self._api_key:
            params["api_key"] = self._api_key
        raw = self._get(f"{self._ESEARCH}?{urlencode(params)}")
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        ids = data.get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []

        fetch_params: dict[str, Any] = {
            "db": "pubmed",
            "id": ",".join(ids),
            "rettype": "xml",
            "retmode": "xml",
        }
        if self._api_key:
            fetch_params["api_key"] = self._api_key
        xml_bytes = self._get(f"{self._EFETCH}?{urlencode(fetch_params)}")
        return self._parse_xml(xml_bytes) if xml_bytes else []

    def _parse_xml(self, xml_bytes: bytes) -> list[dict[str, Any]]:
        import xml.etree.ElementTree as ET
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return []
        results = []
        for article in root.findall(".//PubmedArticle"):
            try:
                rec = self._parse_article(article)
                if rec:
                    results.append(rec)
            except (AttributeError, TypeError, ValueError):
                continue
        return results

    def _parse_article(self, article: Any) -> dict[str, Any] | None:
        import xml.etree.ElementTree as ET
        medline = article.find("MedlineCitation")
        if medline is None:
            return None
        art = medline.find("Article")
        if art is None:
            return None

        title_el = art.find("ArticleTitle")
        title = ET.tostring(title_el, encoding="unicode", method="text").strip() if title_el is not None else ""
        if not title:
            return None

        abstract_parts = [
            ET.tostring(t, encoding="unicode", method="text").strip()
            for t in art.findall(".//AbstractText")
        ]
        abstract = " ".join(p for p in abstract_parts if p)

        doi = ""
        for id_el in art.findall(".//ELocationID"):
            if id_el.get("EIdType") == "doi":
                doi = (id_el.text or "").strip().lower()
                break
        if not doi:
            for id_el in (medline.findall(".//ArticleId") + article.findall(".//ArticleId")):
                if id_el.get("IdType") == "doi":
                    doi = (id_el.text or "").strip().lower()
                    break

        pmid_el = medline.find("PMID")
        pmid = (pmid_el.text or "").strip() if pmid_el is not None else ""

        journal_el = art.find(".//Journal/Title") or art.find(".//Journal/ISOAbbreviation")
        journal = (journal_el.text or "PubMed").strip() if journal_el is not None else "PubMed"

        pub_date = ""
        for date_el in art.findall(".//PubDate"):
            year_el = date_el.find("Year")
            month_el = date_el.find("Month")
            if year_el is not None and year_el.text:
                yr = year_el.text.strip()
                mo_raw = (month_el.text or "").strip() if month_el is not None else ""
                mo = _PM_MONTH.get(mo_raw[:3].lower(), mo_raw[:2].zfill(2) if mo_raw.isdigit() else "01")
                pub_date = f"{yr}-{mo}-01"
                break

        return {"title": title, "abstract": abstract, "doi": doi, "pmid": pmid, "journal": journal, "pub_date": pub_date}

    def get_mesh_terms(self, topic: str, max_terms: int = 3) -> list[str]:
        """Return MeSH controlled-vocabulary terms related to the topic.

        Uses NCBI ESearch on the 'mesh' database, then ESummary to resolve term
        names.  Biomedical topics benefit greatly from MeSH-structured queries
        (e.g. "large language models" → "Natural Language Processing" [MeSH]).
        Returns an empty list on any failure.
        """
        params: dict[str, Any] = {
            "db": "mesh", "term": topic,
            "retmax": max_terms * 2, "retmode": "json",
        }
        if self._api_key:
            params["api_key"] = self._api_key
        raw = self._get(f"{self._ESEARCH}?{urlencode(params)}")
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []

        # Fast path: extract MeSH terms directly from translation stack.
        terms: list[str] = []
        for entry in data.get("esearchresult", {}).get("translationstack", []):
            if isinstance(entry, dict) and entry.get("field") == "MeSH Terms":
                raw_term = entry.get("term", "")
                clean = re.sub(r'\[MeSH Terms\]$', '', raw_term, flags=re.IGNORECASE)
                clean = clean.strip().strip('"')
                if clean and len(clean) > 2:
                    terms.append(clean)
        if terms:
            return list(dict.fromkeys(terms))[:max_terms]

        # Fallback: resolve IDs via ESummary.
        ids = data.get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []
        sum_params: dict[str, Any] = {
            "db": "mesh", "id": ",".join(ids[:max_terms]),
            "retmode": "json",
        }
        if self._api_key:
            sum_params["api_key"] = self._api_key
        raw_sum = self._get(f"{self._ESUMMARY}?{urlencode(sum_params)}")
        if not raw_sum:
            return []
        try:
            sum_data = json.loads(raw_sum)
        except json.JSONDecodeError:
            return []
        result = sum_data.get("result", {})
        for mid in ids[:max_terms]:
            entry = result.get(str(mid), {})
            name = entry.get("ds_name") or ""
            if name:
                terms.append(str(name))
        return list(dict.fromkeys(terms))[:max_terms]

    def search_mesh(self, mesh_terms: list[str], rows: int = 10) -> list[dict[str, Any]]:
        """Search PubMed using MeSH controlled-vocabulary terms.

        Constructs an OR query of the form:
            ("term1"[MeSH Terms] OR "term2"[MeSH Terms])
        Falls back to a plain-text search if no terms provided.
        """
        if not mesh_terms:
            return []
        mesh_query = " OR ".join(f'"{t}"[MeSH Terms]' for t in mesh_terms)
        return self.search(f"({mesh_query})", rows=rows)

class ArxivClient:
    """Client for the arXiv e-print API. Free, no key required.
    Covers CS / AI / physics / biology / economics preprints.
    API docs: https://info.arxiv.org/help/api/index.html
    """

    _URL = "https://export.arxiv.org/api/query"
    _UA  = "AcademicAgentSourceCollector/1.0"
    _ATOM   = "http://www.w3.org/2005/Atom"
    _ARXIV_NS = "http://arxiv.org/schemas/atom"

    def __init__(self, *, timeout: int = 30, retries: int = 2) -> None:
        self.timeout = timeout
        self.retries = retries
        # Set when search gives up, so the audit can tell a refusal from a
        # topic with no papers.
        self.last_error: str | None = None

    def search(self, topic: str, rows: int = 10) -> list[dict[str, Any]]:
        params = urlencode({
            "search_query": f"all:{topic}",
            "max_results": min(rows, 50),
            "sortBy": "relevance",
            "sortOrder": "descending",
        })
        request = Request(f"{self._URL}?{params}", headers={"User-Agent": self._UA})
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as resp:
                    return self._parse_feed(resp.read())
            except HTTPError as exc:
                if exc.code == 429:
                    if attempt >= self.retries:
                        self.last_error = ARXIV_RATE_LIMITED
                        return []
                    time.sleep(5 * (attempt + 1))
                    continue
                self.last_error = f"arXiv request failed (HTTP {exc.code})"
                return []
            except (URLError, TimeoutError, OSError):
                if attempt >= self.retries:
                    self.last_error = f"arXiv {_REQUEST_FAILED_NETWORK}"
                    return []
                time.sleep(1.5 * (attempt + 1))
        return []

    def _parse_feed(self, xml_bytes: bytes) -> list[dict[str, Any]]:
        import xml.etree.ElementTree as ET
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return []
        results: list[dict[str, Any]] = []
        ns, ans = self._ATOM, self._ARXIV_NS
        for entry in root.findall(f"{{{ns}}}entry"):
            try:
                title_el = entry.find(f"{{{ns}}}title")
                title = (title_el.text or "").strip().replace("\n", " ") if title_el is not None else ""
                if not title:
                    continue

                summary_el = entry.find(f"{{{ns}}}summary")
                abstract = (summary_el.text or "").strip().replace("\n", " ") if summary_el is not None else ""

                id_el = entry.find(f"{{{ns}}}id")
                arxiv_url = (id_el.text or "").strip() if id_el is not None else ""
                m = re.search(r"arxiv\.org/abs/(\d{4}\.\d{4,5})", arxiv_url, re.IGNORECASE)
                if m:
                    arxiv_url = f"https://arxiv.org/abs/{m.group(1)}"

                doi_el = entry.find(f"{{{ans}}}doi")
                doi = (doi_el.text or "").strip() if doi_el is not None else ""

                pub_el = entry.find(f"{{{ns}}}published")
                pub_date = pub_el.text.strip()[:10] if pub_el is not None and pub_el.text else ""

                authors = [
                    (a.find(f"{{{ns}}}name").text or "").strip()
                    for a in entry.findall(f"{{{ns}}}author")
                    if a.find(f"{{{ns}}}name") is not None
                ]
                author_str = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")

                results.append({
                    "title": title, "abstract": abstract,
                    "arxiv_url": arxiv_url, "doi": doi,
                    "pub_date": pub_date, "authors": author_str,
                })
            except (AttributeError, TypeError, ValueError):
                continue
        return results


_PATENT_STOPWORDS: frozenset[str] = frozenset(
    {"for", "with", "and", "the", "of", "in", "to", "a", "an"}
)
_PATENT_MAX_QUERY_WORDS: int = 8


def _patent_keywords(topic: str, max_words: int = _PATENT_MAX_QUERY_WORDS) -> str:
    """Return the first ``max_words`` content words from *topic*, skipping stopwords."""
    words = [w for w in topic.split() if w.lower() not in _PATENT_STOPWORDS]
    return " ".join(words[:max_words])

def _http_fetch_json(
    request: Request,
    *,
    retries: int,
    timeout: int,
    backoff: float = 0.75,
) -> "dict[str, Any] | list[Any] | None":
    """Fetch *request* and return the parsed JSON body.

    Retries on transient network / decode errors with exponential backoff.
    Returns ``None`` when retries are exhausted or the response is not JSON
    (e.g. when a retired API endpoint returns an HTML portal page).
    Raises ``HTTPError`` so callers can handle auth / rate-limit codes.
    """
    for attempt in range(retries + 1):
        try:
            with urlopen(request, timeout=timeout) as resp:
                raw = resp.read()
            if raw.lstrip()[:1] == b"<":
                return None  # HTML page — endpoint likely retired or redirected
            return json.loads(raw.decode("utf-8"))
        except HTTPError:
            raise
        except (URLError, TimeoutError, OSError, json.JSONDecodeError):
            if attempt >= retries:
                return None
            time.sleep(backoff * (attempt + 1))
    return None

def _topic_core_phrase(topic: str) -> str:
    """Return the core noun phrase of a topic (stop at the first preposition).

    'solid-state batteries for grid energy storage' → 'solid-state batteries'
    'CRISPR gene editing applications in agriculture' → 'CRISPR gene editing applications'
    'perovskite solar cells' → 'perovskite solar cells'

    Using only the core phrase in OpenAlex title.search avoids false matches
    from secondary words like 'energy' or 'storage' that appear in unrelated fields.
    """
    words = topic.split()
    core: list[str] = []
    for word in words:
        if word.lower() in _TOPIC_PREPOSITIONS:
            break
        core.append(word)
    return " ".join(core[:6]) if core else topic

class SerperClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        n_results: int = 10,
        timeout: int = 20,
        gl: str = "us",
        hl: str = "en",
    ) -> None:
        self.api_key = api_key or os.getenv("SERPER_API_KEY")
        if not self.api_key:
            # default_web_search_client() ends here when neither key is set.
            raise SourceCollectionError(
                "TAVILY_API_KEY or SERPER_API_KEY is required for source retrieval.")
        self.n_results = n_results
        self.timeout = timeout
        self.gl = gl
        self.hl = hl

    def search(self, query: str) -> dict[str, Any]:
        body: dict[str, Any] = {"q": query, "num": self.n_results}
        if self.gl != "us" or self.hl != "en":
            body["gl"] = self.gl
            body["hl"] = self.hl
        request = Request(
            "https://google.serper.dev/search",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "X-API-KEY": self.api_key,
                "Content-Type": "application/json",
                "User-Agent": "AcademicAgentSourceCollector/1.0",
            },
            method="POST",
        )
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    raise SourceCollectionError("Serper returned a non-object response.")
                return payload
            # HTTPError subclasses URLError, so it must be caught first —
            # otherwise a 401/403/404 gets swallowed by the transient-error
            # branch below and retried three times, burning quota and
            # reporting "after 3 attempts" instead of the real cause.
            except HTTPError as exc:
                if exc.code in {429, 500, 502, 503, 504}:
                    last_exc = exc
                    time.sleep(2 ** attempt)
                else:
                    raise SourceCollectionError(
                        f"Serper search failed for {query!r}: {exc}"
                    ) from exc
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_exc = exc
                time.sleep(2 ** attempt)
        raise SourceCollectionError(
            f"Serper search failed for {query!r} after 3 attempts: {last_exc}"
        ) from last_exc


class TavilyClient:
    """Drop-in alternative to SerperClient, same search(query) -> dict shape.

    Exists because Serper (which proxies Google) 403s every request from at
    least one real deployment host (confirmed for two Railway regions, both
    plain and site:-restricted queries) — a class of block search-scraping
    APIs commonly apply to datacenter IP ranges. Tavily is built for
    server-side/agent callers rather than proxying Google, so it is not
    expected to have the same restriction, though that is an expectation,
    not a guarantee, until it has run somewhere Serper was blocked.

    Domain restriction is Tavily's own `include_domains` request field
    rather than a `site:` token glued onto the query text, so any
    `site:domain` fragment is parsed out of the query and sent that way —
    the query strings _queries() already builds need no change for this.
    """

    _SITE_TOKEN = re.compile(r"\bsite:(\S+)")
    # gl and hl below change nothing in the request, so one query asked by two
    # clients of different locales is one search, paid for twice.
    ignores_locale = True

    def __init__(
        self,
        api_key: str | None = None,
        *,
        n_results: int = 10,
        timeout: int = 20,
        gl: str = "us",
        hl: str = "en",
    ) -> None:
        self.api_key = api_key or os.getenv("TAVILY_API_KEY")
        if not self.api_key:
            raise SourceCollectionError("TAVILY_API_KEY is required for source retrieval.")
        self.n_results = n_results
        self.timeout = timeout
        # No Tavily equivalent to Serper's Google locale params — accepted
        # only so the two clients share a constructor signature.
        self.gl = gl
        self.hl = hl

    def search(self, query: str) -> dict[str, Any]:
        domains = self._SITE_TOKEN.findall(query)
        text = self._SITE_TOKEN.sub("", query).strip()
        body: dict[str, Any] = {"query": text, "max_results": min(self.n_results, 20)}
        if domains:
            body["include_domains"] = domains
        request = Request(
            "https://api.tavily.com/search",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "AcademicAgentSourceCollector/1.0",
            },
            method="POST",
        )
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    raise SourceCollectionError("Tavily returned a non-object response.")
                return self._to_organic_shape(payload)
            # HTTPError subclasses URLError, so it must be caught first —
            # otherwise a 401/403/404 gets swallowed by the transient-error
            # branch below and retried three times, burning quota and
            # reporting "after 3 attempts" instead of the real cause.
            except HTTPError as exc:
                if exc.code in {429, 500, 502, 503, 504}:
                    last_exc = exc
                    time.sleep(2 ** attempt)
                else:
                    raise SourceCollectionError(
                        f"Tavily search failed for {query!r}: {exc}"
                    ) from exc
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_exc = exc
                time.sleep(2 ** attempt)
        raise SourceCollectionError(
            f"Tavily search failed for {query!r} after 3 attempts: {last_exc}"
        ) from last_exc

    @staticmethod
    def _to_organic_shape(payload: dict[str, Any]) -> dict[str, Any]:
        """Reshape Tavily's {results: [{title,url,content}]} into Serper's
        {organic: [{title,link,snippet}]} — the one shape every caller in
        source_pipeline.py already reads, regardless of which client ran."""
        results = payload.get("results", [])
        organic = [
            {
                "title": item.get("title", ""),
                "link": item.get("url", ""),
                "snippet": item.get("content", ""),
            }
            for item in results
            if isinstance(item, dict)
        ]
        return {"organic": organic}


def default_web_search_client(*, gl: str = "us", hl: str = "en") -> "SerperClient | TavilyClient":
    """The web search client to use when the caller hasn't injected one.

    Prefers Tavily when configured: see TavilyClient for why. Falls back to
    Serper so a deployment that has only ever set SERPER_API_KEY (the
    original, still-default setup) keeps working unchanged.
    """
    if os.getenv("TAVILY_API_KEY"):
        return TavilyClient(gl=gl, hl=hl)
    return SerperClient(gl=gl, hl=hl)


OPENALEX_RATE_LIMITED = (
    "OpenAlex refused the request (HTTP 429: rate limit or spent daily budget); "
    "set OPENALEX_API_KEY"
)


class OpenAlexClient:
    """Client for the OpenAlex Works API. OPENALEX_API_KEY is optional but advised."""

    _BASE = "https://api.openalex.org/works"
    _SELECT = ",".join([
        "id", "title", "doi", "publication_date",
        "primary_location", "cited_by_count", "abstract_inverted_index", "topics",
    ])
    # referenced_works is fetched separately (per-paper) for snowballing so we
    # don't bloat every search response with large ID lists.

    def __init__(self, *, timeout: int = 20, retries: int = 2) -> None:
        self.timeout = timeout
        self.retries = retries
        mailto = os.getenv("OPENALEX_MAILTO") or os.getenv("CROSSREF_MAILTO")
        ua = "AcademicAgentSourceCollector/1.0"
        self.headers = {"User-Agent": f"{ua} (mailto:{mailto})" if mailto else ua}
        # Anonymous calls draw on a small daily budget shared by every client
        # behind the same IP address; once it is spent, OpenAlex answers 429
        # until midnight UTC. A free key has a budget of its own.
        key = os.getenv("OPENALEX_API_KEY")
        if key:
            self.headers["Authorization"] = f"Bearer {key}"
        # Set when a search gives up (refused for rate or budget, or failed), so
        # the audit can say so instead of showing an empty result. A refusal
        # that a retry recovers from is not recorded.
        self.last_error: str | None = None

    def search(self, topic: str, rows: int = 15) -> list[dict[str, Any]]:
        # Use title_and_abstract.search with the core noun phrase so we catch
        # papers where the concept appears in the abstract but not the title.
        # default.search also matches full text, and sorted by citations that
        # returns famous papers from other fields.
        # Truncating to the core phrase still avoids over-broad matches from
        # secondary qualifiers like "for grid energy storage".
        core = _topic_core_phrase(topic)
        params = urlencode({
            "filter": f"title_and_abstract.search:{core}",
            "sort": "cited_by_count:desc",
            "per-page": min(rows, 50),
            "select": self._SELECT,
        })
        url = f"{self._BASE}?{params}"
        request = Request(url, headers=self.headers)
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return payload.get("results") or []
            except HTTPError as exc:
                if exc.code == 429:
                    if attempt >= self.retries:
                        self.last_error = OPENALEX_RATE_LIMITED
                        return []
                    time.sleep(2 ** attempt)
                    continue
                self.last_error = f"OpenAlex request failed (HTTP {exc.code})"
                return []
            except (URLError, TimeoutError, OSError, json.JSONDecodeError):
                if attempt >= self.retries:
                    self.last_error = f"OpenAlex {_REQUEST_FAILED_NETWORK}"
                    return []
                time.sleep(0.75 * (attempt + 1))
        return []

    def fetch_citation_by_doi(self, doi: str) -> int | None:
        """Return cited_by_count for a single paper by DOI. Returns None on failure."""
        url = f"{self._BASE}/https://doi.org/{doi}?select=cited_by_count"
        request = Request(url, headers=self.headers)
        try:
            with urlopen(request, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return int(data.get("cited_by_count") or 0)
        except (OSError, URLError, TimeoutError, json.JSONDecodeError, ValueError):
            return None

    def fetch_referenced_works(self, doi: str, top_n: int = 25) -> list[str]:
        """Return OpenAlex IDs of works cited by the paper with the given DOI.

        Used for citation snowballing: seed a new search from the references of
        high-quality accepted papers.
        """
        url = f"{self._BASE}/https://doi.org/{doi}?select=referenced_works"
        request = Request(url, headers=self.headers)
        try:
            with urlopen(request, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return list(data.get("referenced_works") or [])[:top_n]
        except (OSError, URLError, TimeoutError, json.JSONDecodeError, ValueError):
            return []

    def fetch_works_by_ids(self, openalex_ids: list[str], rows: int = 15) -> list[dict[str, Any]]:
        """Fetch work metadata for a list of OpenAlex IDs (e.g. from referenced_works).

        IDs may be short ('W2964126049') or full URLs; both are accepted by the API.
        Returns results sorted by cited_by_count descending.
        """
        if not openalex_ids:
            return []
        # API allows pipe-separated filter; cap at 50 IDs to stay under URL length limits.
        ids_param = "|".join(str(i) for i in openalex_ids[:50])
        params = urlencode({
            "filter": f"openalex_id:{ids_param}",
            "sort": "cited_by_count:desc",
            "per-page": min(rows, 50),
            "select": self._SELECT,
        })
        url = f"{self._BASE}?{params}"
        request = Request(url, headers=self.headers)
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return payload.get("results") or []
            except HTTPError as exc:
                if exc.code == 429:
                    if attempt >= self.retries:
                        self.last_error = OPENALEX_RATE_LIMITED
                        return []
                    time.sleep(2 ** attempt)
                    continue
                self.last_error = f"OpenAlex request failed (HTTP {exc.code})"
                return []
            except (URLError, TimeoutError, OSError, json.JSONDecodeError):
                if attempt >= self.retries:
                    self.last_error = f"OpenAlex {_REQUEST_FAILED_NETWORK}"
                    return []
                time.sleep(0.75 * (attempt + 1))
        return []

    def search_by_topic(self, topic_id: str, rows: int = 10) -> list[dict[str, Any]]:
        """Return high-citation papers in the same OpenAlex topic cluster.

        topic_id is the full OpenAlex topic URL, e.g.
        'https://openalex.org/T12345' or just 'T12345'.
        """
        params = urlencode({
            "filter": f"topics.id:{topic_id}",
            "sort": "cited_by_count:desc",
            "per-page": min(rows, 50),
            "select": self._SELECT,
        })
        url = f"{self._BASE}?{params}"
        request = Request(url, headers=self.headers)
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return payload.get("results") or []
            except HTTPError as exc:
                if exc.code == 429:
                    if attempt >= self.retries:
                        self.last_error = OPENALEX_RATE_LIMITED
                        return []
                    time.sleep(2 ** attempt)
                    continue
                self.last_error = f"OpenAlex request failed (HTTP {exc.code})"
                return []
            except (URLError, TimeoutError, OSError, json.JSONDecodeError):
                if attempt >= self.retries:
                    self.last_error = f"OpenAlex {_REQUEST_FAILED_NETWORK}"
                    return []
                time.sleep(0.75 * (attempt + 1))
        return []

    def search_recent(
        self,
        topic: str,
        since_year: int = 2023,
        rows: int = 15,
        *,
        in_abstract: bool = False,
    ) -> list[dict[str, Any]]:
        """Search OpenAlex for papers published since_year or later, sorted by date desc."""
        core = _topic_core_phrase(topic)
        field = "title_and_abstract.search" if in_abstract else "title.search"
        params = urlencode({
            "filter": f"{field}:{core},publication_year:>{since_year - 1}",
            "sort": "publication_date:desc",
            "per-page": min(rows, 50),
            "select": self._SELECT,
        })
        url = f"{self._BASE}?{params}"
        request = Request(url, headers=self.headers)
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return payload.get("results") or []
            except HTTPError as exc:
                if exc.code == 429:
                    if attempt >= self.retries:
                        self.last_error = OPENALEX_RATE_LIMITED
                        return []
                    time.sleep(2 ** attempt)
                    continue
                self.last_error = f"OpenAlex request failed (HTTP {exc.code})"
                return []
            except (URLError, TimeoutError, OSError, json.JSONDecodeError):
                if attempt >= self.retries:
                    self.last_error = f"OpenAlex {_REQUEST_FAILED_NETWORK}"
                    return []
                time.sleep(0.75 * (attempt + 1))
        return []


class LensPatentClient:
    """Client for the Lens.org Patent Search API (free after registration).
    Set LENS_API_KEY to enable; if absent the client silently returns no results.
    Sign up at https://www.lens.org/lens/user/subscriptions
    """

    _URL = "https://api.lens.org/patent/search"

    def __init__(self, api_key: str | None = None, *, timeout: int = 25, retries: int = 2) -> None:
        # `is None`, not falsy: passing api_key="" means "no Lens for this
        # client", and the `or` form quietly ignored that and read the
        # ambient LENS_API_KEY instead — so a caller that had explicitly
        # disabled Lens still issued real API calls, and a test could not
        # construct a keyless client on a machine whose .env has a key.
        self.api_key = os.getenv("LENS_API_KEY", "") if api_key is None else api_key
        self.timeout = timeout
        self.retries = retries
        # Why the last search returned nothing, when the reason was the API
        # rather than the patent landscape. An expired key and a topic with no
        # patents both produce an empty list, and the caller writes that count
        # into the audit trail — where "0 results" then reads as a finding
        # about the technology. Callers check this to tell the two apart.
        self.last_error: str | None = None

    def search(self, topic: str, rows: int = 10) -> list[dict[str, Any]]:
        self.last_error = None
        if not self.api_key:
            return []
        kw = _patent_keywords(topic)
        body = {
            "query": {
                "bool": {
                    "should": [
                        {"match": {"title": {"query": kw, "boost": 2}}},
                        {"match": {"abstract": kw}},
                        {"match": {"claims": kw}},
                    ]
                }
            },
            "size": min(rows, 50),
            "include": ["lens_id", "biblio", "abstract", "jurisdiction"],
            "sort": [{"_score": "desc"}],
        }
        request = Request(
            self._URL,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "AcademicAgentSourceCollector/1.0",
            },
            method="POST",
        )
        for attempt in range(self.retries + 1):
            try:
                payload = _http_fetch_json(request, retries=self.retries, timeout=self.timeout)
            except HTTPError as exc:
                if exc.code in {400, 401, 403}:
                    import warnings
                    body_text = ""
                    try:
                        body_text = exc.read().decode("utf-8", errors="replace")[:300]
                    except OSError:
                        pass
                    hint = (
                        "check LENS_API_KEY and trial plan scope"
                        if exc.code in {401, 403}
                        else "bad request — likely an invalid 'include' field name"
                    )
                    self.last_error = f"HTTP {exc.code} — {hint}"
                    warnings.warn(
                        f"Lens.org API returned HTTP {exc.code} ({hint}): {body_text}"
                    )
                    return []
                if exc.code == 429:
                    time.sleep(5 * (attempt + 1))
                    continue
                return []
            if payload is None:
                return []
            if not payload.get("data"):
                import warnings
                warnings.warn(
                    f"Lens.org returned 0 results for keywords {kw!r} "
                    f"(total={payload.get('total', '?')}); "
                    f"response keys: {list(payload.keys())}"
                )
            return payload.get("data") or []
        return []




class CrossrefClient:
    def __init__(self, *, timeout: int = 20, retries: int = 2) -> None:
        self.timeout = timeout
        self.retries = retries
        self.last_error: str | None = None
        mailto = os.getenv("CROSSREF_MAILTO")
        self.user_agent = "AcademicAgentSourceCollector/1.0"
        if mailto:
            self.user_agent += f" (mailto:{mailto})"

    def _request(self, url: str) -> dict[str, Any] | None:
        request = Request(url, headers={"User-Agent": self.user_agent})
        self.last_error = None
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    self.last_error = "Crossref returned a non-object response"
                    return None
                message = payload.get("message")
                if isinstance(message, dict):
                    return message
                self.last_error = "Crossref response has no message object"
                return None
            except HTTPError as exc:
                if exc.code == 404:
                    return None
                self.last_error = f"Crossref HTTP {exc.code}"
                retryable = exc.code in {408, 429, 500, 502, 503, 504}
                if not retryable or attempt >= self.retries:
                    return None
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                self.last_error = f"Crossref request failed: {exc}"
                if attempt >= self.retries:
                    return None
            time.sleep(0.75 * (attempt + 1))
        return None

    def lookup_doi(self, doi: str) -> dict[str, Any] | None:
        return self._request(f"https://api.crossref.org/works/{quote(doi, safe='')}")

    def search_title(self, title: str) -> list[dict[str, Any]]:
        params = urlencode({"query.title": title, "rows": 5})
        message = self._request(f"https://api.crossref.org/works?{params}")
        if not message:
            return []
        items = message.get("items")
        return [item for item in items or [] if isinstance(item, dict)]

