"""Who holds a patent, from its Google Patents page, for patent rows web search returns without one.

Web search gives a patent row no applicant. In 66 of 69 saved runs the patent
list named none, and each row's publisher was the site: "Google", "Wipo" or
"Justia". Who holds a patent is often what a commercialization reader needs
most: the competitor, or the party to license from.

Every Google Patents page names its current and original assignees in the
header block. In the 276 pages checked, that block always ended within the
first 256 KB, so only that much is read.

The current assignee is used, or the original when none is listed, because
it is the party to approach now. "Individual" means the patent is owned by
its inventor: it is never listed as a company, and the inventors are named
instead. Google warns that its assignee list may be inaccurate, so a source
records where the name came from.

The same header states the patent's dates. Web search gave a patent row no
date either: 44% of the 4,091 patent rows in the saved registries had none,
and the rest carried the year read out of the publication number as
1 January. On 60 of those pages sampled on 2026-10-29, every one stated a
publication date inside the bytes already read, none of the 30 existing dates
matched it exactly, and 10 of the 30 had the wrong year. The page's
publication date therefore replaces whatever the row had.

A page that cannot be read says why, in a few fixed words (PageNotRead). When
every page was only "unreadable", the saved record could not tell a refusal
from a timeout. Only the kind of failure and its numbers are kept, never the
site's text, headers or redirect address.
"""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Mapping
from datetime import date
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, build_opener

from academic_agent.evidence import _NoRedirectHandler, _validate_public_url
from academic_agent.patent_family import publication_number
from academic_agent.source_clients import _retry_after_seconds

MAX_BYTES = 256 * 1024
TIMEOUT_SECONDS = 8
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AcademicAgentEvidenceVerifier/1.0)",
    "Accept": "text/html,application/xhtml+xml",
}
_INDIVIDUAL = "individual"
# The header lists each assignee as its own <dd> straight after the <dt> label.
# Citation and similar-document tables also carry assigneeOriginal, but in
# <td> cells, so anchoring on the label keeps them out.
_BLOCKS = {
    kind: re.compile(rf'<dt>{label}[^<]*</dt>((?:\s*<dd itemprop="{prop}"[^>]*>[^<]*</dd>)+)')
    for kind, label, prop in (("current", "Current Assignee", "assigneeCurrent"),
                              ("original", "Original Assignee", "assigneeOriginal"),
                              ("inventors", "Inventor", "inventor"))
}
_DD_TEXT = re.compile(r">([^<]*)</dd>")
# <time itemprop="publicationDate" datetime="2024-03-26">, in the header's date list.
_DATES = re.compile(r'itemprop="(publicationDate|priorityDate|filingDate)"[^>]*\bdatetime="(\d{4}-\d{2}-\d{2})"')

# Google translates the title itself, so a Chinese or Japanese patent has one here too.
_TITLE = re.compile(r'<meta name="DC\.title" content="([^"]*)"')


def google_patents_url(url: str | None, title: str | None = None) -> str | None:
    """The Google Patents page for a Google Patents, Patentscope or Justia patent URL.

    A Patentscope link without a WO number takes the number its title starts with.
    """
    number = publication_number(url, title)
    return f"https://patents.google.com/patent/{number}/en" if number else None


def assignees_from_html(html: str) -> dict[str, list[str]]:
    """{"current", "original", "inventors": [...]} from the page's header block, in page order."""
    found: dict[str, list[str]] = {}
    for kind, pattern in _BLOCKS.items():
        match = pattern.search(html)
        names = [" ".join(html_lib.unescape(text).split()) for text in _DD_TEXT.findall(match[1])] if match else []
        found[kind] = list(dict.fromkeys(name for name in names if name))
    return found


def applicants(html: str) -> tuple[list[str], str]:
    """(names, status): companies or institutions ("named"), the inventors of an
    inventor-owned patent ("individual"), or nothing ("none")."""
    found = assignees_from_html(html)
    listed = found["current"] or found["original"]
    names = [name for name in listed if name.lower() != _INDIVIDUAL]
    if names:
        return names, "named"
    if listed:
        return found["inventors"], "individual"
    return [], "none"


def patent_dates(html: str) -> dict[str, date]:
    """{"publication" | "priority" | "filing": date} from the header's dated <time> tags.

    The first statement of each kind wins; a malformed date is left out rather
    than guessed, so a row keeps whatever it had.
    """
    found: dict[str, date] = {}
    for kind, text in _DATES.findall(html):
        key = kind.removesuffix("Date")
        if key in found:
            continue
        try:
            found[key] = date.fromisoformat(text)
        except ValueError:
            continue
    return found


def patent_title(html: str) -> str:
    """The patent's title in the language of the page, which is English on a "/en" page; "" without one."""
    match = _TITLE.search(html)
    return " ".join(html_lib.unescape(match[1]).split()) if match else ""


# Why a page was not read. An HTTP refusal is written as "HTTP <status>".
TIMED_OUT = "timeout"
CONNECTION_FAILED = "connection failed"
DNS_FAILED = "DNS lookup failed"
NOT_HTML = "not HTML"
TOO_MANY_REDIRECTS = "too many redirects"
REDIRECT_WITHOUT_ADDRESS = "redirect without an address"
ADDRESS_REFUSED = "address not allowed"
NO_PATENT_CONTENT = "no patent content"
UNUSABLE_REPLY = "unusable reply"
# A page nobody asked for, because the site had just refused the one before it.
NOT_ASKED = "not asked after a refusal"
# Only read back from an audit note, for a page whose reader never answered.
PAST_DEADLINE = "over the shared deadline"
READER_ERROR = "reader error"
NOT_RECORDED = "not recorded"
_REASONS = frozenset({
    TIMED_OUT, CONNECTION_FAILED, DNS_FAILED, NOT_HTML, TOO_MANY_REDIRECTS, REDIRECT_WITHOUT_ADDRESS,
    ADDRESS_REFUSED, NO_PATENT_CONTENT, UNUSABLE_REPLY,
    NOT_ASKED,
})
# The site turning the reader away, not one page's fault. Another 5xx or a 404
# can be about one page, so reading goes on after those.
_REFUSALS = frozenset({"HTTP 403", "HTTP 429", "HTTP 503"})


class PageNotRead(Exception):
    """A patent page that gave no usable text; str() is the reason and its numbers."""

    def __init__(self, reason: str, *, redirects: int = 0, retry_after: float | None = None) -> None:
        details = [reason]
        if retry_after is not None:
            details.append(f"retry after {min(retry_after, 9_999_999):.0f} s")
        if redirects:
            details.append(f"after {redirects} redirect{'s' if redirects > 1 else ''}")
        super().__init__(", ".join(details))


def is_refusal(why: str) -> bool:
    """Whether the reason a page was not read means the site refuses the reader."""
    return why.partition(",")[0] in _REFUSALS


def fetch_head(url: str) -> str:
    """The page's first MAX_BYTES as text, following only public redirects.

    Raises PageNotRead when there is none.
    """
    opener = build_opener(_NoRedirectHandler)
    current = url
    for redirects in range(5):
        try:
            safe, why = _validate_public_url(current)
            if not safe:
                # An unresolved host fails the same check; it is an outage, not a refused address.
                raise PageNotRead(DNS_FAILED if why.startswith("DNS resolution failed") else ADDRESS_REFUSED,
                                  redirects=redirects)
            with opener.open(Request(current, headers=_HEADERS), timeout=TIMEOUT_SECONDS) as response:
                if "html" not in (response.headers.get("Content-Type") or "").lower():
                    raise PageNotRead(NOT_HTML, redirects=redirects)
                raw = response.read(MAX_BYTES)
                return raw.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
        except HTTPError as exc:
            if exc.code not in {301, 302, 303, 307, 308}:
                raise PageNotRead(f"HTTP {exc.code}", redirects=redirects,
                                  retry_after=_retry_after_seconds(exc.headers.get("Retry-After"))) from None
            location = exc.headers.get("Location")
            if not location:
                raise PageNotRead(REDIRECT_WITHOUT_ADDRESS, redirects=redirects) from None
            try:
                current = urljoin(current, location)
            except ValueError:
                raise PageNotRead(UNUSABLE_REPLY, redirects=redirects) from None
        except (OSError, HTTPException) as exc:
            # URLError wraps what stopped the connection; a stalled read raises TimeoutError itself.
            cause = exc.reason if isinstance(exc, URLError) else exc
            raise PageNotRead(TIMED_OUT if isinstance(cause, TimeoutError) else CONNECTION_FAILED,
                              redirects=redirects) from None
        except (ValueError, LookupError):
            raise PageNotRead(UNUSABLE_REPLY, redirects=redirects) from None
    raise PageNotRead(TOO_MANY_REDIRECTS)


def patent_page_facts(url: str) -> tuple[list[str], str, dict[str, date], str, str]:
    """(names, status, dates, why, title) for a patent URL, from one read of its Google Patents page.

    status adds "unreadable" and "no_number"; dates is empty in both cases.
    why is the reason an unreadable page was not read, else "". title is the
    English one, "" when the page was not read or has none.
    """
    page_url = google_patents_url(url)
    if page_url is None:
        return [], "no_number", {}, "", ""
    try:
        html = fetch_head(page_url)
    except PageNotRead as exc:
        return [], "unreadable", {}, str(exc), ""
    names, status = applicants(html)
    dates = patent_dates(html)
    # All 276 pages checked named an inventor or an assignee, and all 60 stated
    # dates. HTML with none of them is some other page, such as a check that
    # the visitor is human, or a layout this module no longer reads.
    if status == "none" and not dates and not assignees_from_html(html)["inventors"]:
        return [], "unreadable", {}, NO_PATENT_CONTENT, ""
    return names, status, dates, "", patent_title(html)


PATENT_APPLICANTS_QUERY_PREFIX = "[Patent-Applicants]"

# The notes source_pipeline._name_patent_applicants() leaves for a page that was
# not read. Runs saved before the reason was kept have none after "(unreadable)".
_UNREAD_NOTE = re.compile(
    r"(?P<id>[^:]+): (?:no applicant found \(unreadable\)(?:; (?P<why>[^,]+)(?:, .*)?)?"
    r"|(?P<late>page not read within .+)|page could not be read)"
)


def unread_source_id(note: str) -> str | None:
    """The source id a [Patent-Applicants] audit note says was not read; None if it was read."""
    match = _UNREAD_NOTE.fullmatch(note)
    return match["id"].strip() if match is not None else None


def unread_reason(note: str) -> str | None:
    """Why a [Patent-Applicants] audit note says a page was not read; None if it was read.

    One of this module's reasons or "HTTP <status>", without the numbers beside it.
    """
    match = _UNREAD_NOTE.fullmatch(note)
    if match is None:
        return None
    if match["late"]:
        return PAST_DEADLINE
    if "(unreadable)" not in note:
        return READER_ERROR
    why = match["why"]
    return why if why in _REASONS or re.fullmatch(r"HTTP \d{3}", why or "") else NOT_RECORDED


def unread_patent_pages(record: Mapping[str, Any] | None) -> tuple[tuple[str, ...], int]:
    """((unread source ids), total pages asked for) from a saved source collection.

    Reads `unread_patent_pages` when present and falls back to the
    `[Patent-Applicants]` audit row's notes for runs saved before that field
    existed. Returns `((), 0)` when no patent pages were asked for or none
    failed to load.
    """
    if not isinstance(record, Mapping):
        return (), 0
    audit = record.get("audit")
    if not isinstance(audit, list):
        return (), 0
    total = 0
    from_notes: list[str] = []
    for row in audit:
        if not isinstance(row, Mapping):
            continue
        query = row.get("query")
        if not isinstance(query, str) or not query.startswith(PATENT_APPLICANTS_QUERY_PREFIX):
            continue
        count = row.get("result_count")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            total += count
        notes = row.get("rejected_reasons")
        if isinstance(notes, list):
            for note in notes:
                if isinstance(note, str) and (source_id := unread_source_id(note)) is not None:
                    from_notes.append(source_id)
    if total <= 0:
        return (), 0
    explicit = record.get("unread_patent_pages")
    if isinstance(explicit, list) and all(isinstance(item, str) and item.strip() for item in explicit):
        ids = list(dict.fromkeys(item.strip() for item in explicit))
    else:
        ids = list(dict.fromkeys(from_notes))
    return (tuple(ids), total) if ids else ((), 0)


def patent_applicants(url: str) -> tuple[list[str], str]:
    """(names, status) for a patent URL; status adds "unreadable" and "no_number"."""
    names, status, *_rest = patent_page_facts(url)
    return names, status
