"""Read which paper a topic names when the whole topic is a DOI or an arXiv ID.

The preview used to hand the typed identifier to the model, which can only
name a paper it already knows. Two DOIs with a Crossref record were answered
on 2026-12-30 with "No technology or research subject could be identified"
(#1714). The paper's title and abstract are now looked up first, and the
model reads those.

The address the user typed is never fetched: the identifier is taken out of
it, and only Crossref, OpenAlex and arXiv are asked, also when one of them
redirects. One attempt each, since the user is waiting.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from http.client import HTTPException
from typing import Literal, NamedTuple
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from academic_agent.source_clients import ArxivClient, CrossrefClient, OpenAlexClient

TIMEOUT_SECONDS = 8
#: A record takes some kilobytes; a reply longer than this is not one.
REPLY_LIMIT_BYTES = 5_000_000
#: An abstract is data from outside; this much of it is enough to read a topic from.
ABSTRACT_LIMIT = 1500
#: The title becomes the run's topic, which holds 300 characters (RunRequest.topic).
_TITLE_LIMIT = 300
#: What is cleaned of a title or an abstract. Tags within tags take one pass for each level.
_RAW_LIMIT = 10_000

_DOI_TOPIC = re.compile(r"(?:doi:\s*)?(10\.\d{4,9}/\S+)", re.IGNORECASE)
_DOI_LINK = re.compile(
    r"(?:https?://)?(?:dx\.|www\.)?doi\.org/(10\.\d{4,9}(?:/|%2F)[^\s?#]+)(?:[?#]\S*)?", re.IGNORECASE)
_ARXIV_ID = r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?"
_ARXIV_TOPIC = re.compile(rf"arxiv:\s*{_ARXIV_ID}", re.IGNORECASE)
_ARXIV_LINK = re.compile(
    rf"(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf)/{_ARXIV_ID}(?:\.pdf)?/?(?:[?#]\S*)?",
    re.IGNORECASE)
_MARKUP = re.compile(r"</?[a-z][^<>]*>", re.IGNORECASE)


class Identifier(NamedTuple):
    kind: Literal["doi", "arxiv"]
    value: str


class Paper(NamedTuple):
    title: str
    url: str
    source: Literal["crossref", "openalex", "arxiv"]
    abstract: str


class LookupFailed(Exception):
    """The record could not be read, which says nothing about whether it exists."""


class _SameHostRedirects(HTTPRedirectHandler):
    """Crossref redirects some DOIs on its own host; no reply may lead to another one."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        asked, target = urlsplit(req.full_url), urlsplit(newurl)
        if (target.scheme, target.hostname, target.port or 443) != ("https", asked.hostname, asked.port or 443):
            raise LookupFailed("redirected to another address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_open = build_opener(_SameHostRedirects).open


def identifier(topic: str) -> Identifier | None:
    """The DOI or arXiv ID that is the whole of `topic`, or None."""
    text = topic.strip()
    for pattern in (_ARXIV_TOPIC, _ARXIV_LINK):
        match = pattern.fullmatch(text)
        if match:
            return Identifier("arxiv", match[1])
    match = _DOI_TOPIC.fullmatch(text)
    if match:
        return Identifier("doi", match[1].rstrip(".,;"))
    match = _DOI_LINK.fullmatch(text)
    if match:
        return Identifier("doi", unquote(match[1]).rstrip(".,;"))
    return None


def look_up(wanted: Identifier) -> Paper | None:
    """The paper's record, or None when there is none. Raises LookupFailed."""
    if wanted.kind == "arxiv":
        return _from_arxiv(wanted.value)
    return _from_crossref(wanted.value) or _from_openalex(wanted.value)


def _from_crossref(doi: str) -> Paper | None:
    body = _get(f"https://api.crossref.org/works/{quote(doi, safe='')}",
                {"User-Agent": CrossrefClient().user_agent}, no_record=(404,))
    if body is None:
        return None
    try:
        record = json.loads(body)["message"]
        titles = record.get("title")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise LookupFailed("Crossref sent an unreadable record") from exc
    title = titles[0] if isinstance(titles, list) and titles else None
    return _paper(title, record.get("abstract"), f"https://doi.org/{quote(doi, safe='/')}", "crossref")


def _from_openalex(doi: str) -> Paper | None:
    client = OpenAlexClient()
    body = _get(
        f"{client._BASE}/https://doi.org/{quote(doi, safe='')}?select=title,abstract_inverted_index",
        client.headers, no_record=(404,))
    if body is None:
        return None
    try:
        work = json.loads(body)
        title = work.get("title")
        # The abstract comes as each word with its places in the text.
        placed = sorted((place, word) for word, places in (work.get("abstract_inverted_index") or {}).items()
                        for place in places)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LookupFailed("OpenAlex sent an unreadable record") from exc
    return _paper(title, " ".join(word for _, word in placed),
                  f"https://doi.org/{quote(doi, safe='/')}", "openalex")


def _from_arxiv(arxiv_id: str) -> Paper | None:
    client = ArxivClient()
    # arXiv answers 400 to an ID that none of its papers could have.
    body = _get(f"{client._URL}?id_list={quote(arxiv_id, safe='')}",
                {"User-Agent": client._UA}, no_record=(400, 404))
    if body is None:
        return None
    try:
        ET.fromstring(body)
    except ET.ParseError as exc:
        # _parse_feed would read this as a feed without papers.
        raise LookupFailed("arXiv sent an unreadable feed") from exc
    entries = client._parse_feed(body)
    if not entries or "/api/errors" in entries[0]["arxiv_url"]:
        return None
    return _paper(entries[0]["title"], entries[0]["abstract"],
                  f"https://arxiv.org/abs/{quote(arxiv_id, safe='/')}", "arxiv")


def _get(url: str, headers: dict[str, str], *, no_record: tuple[int, ...]) -> bytes | None:
    try:
        with _open(Request(url, headers=headers), timeout=TIMEOUT_SECONDS) as response:
            body = response.read(REPLY_LIMIT_BYTES + 1)
    except HTTPError as exc:
        if exc.code in no_record:
            return None
        raise LookupFailed(f"HTTP {exc.code}") from exc
    except (OSError, HTTPException, ValueError) as exc:
        # ValueError: a redirect to something that is no address.
        raise LookupFailed(type(exc).__name__) from exc
    if len(body) > REPLY_LIMIT_BYTES:
        raise LookupFailed("reply over the size limit")
    return body


def _paper(title: object, abstract: object, url: str, source: str) -> Paper | None:
    """A record without a title names no paper, so it counts as no record."""
    name = _cut(_plain(title), _TITLE_LIMIT)
    if len(name) < 3:
        return None
    return Paper(name, url, source, _cut(_plain(abstract), ABSTRACT_LIMIT))


def _plain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    # Repeated until nothing changes: an escaped tag, or what is left around a
    # removed one, could otherwise come back as a tag.
    text, before = value[:_RAW_LIMIT], None
    while text != before:
        before, text = text, _MARKUP.sub("", html.unescape(text))
    return " ".join(text.split())


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit + 1].rsplit(" ", 1)[0][:limit]
