"""Read which paper a topic names when the whole topic is a DOI or an arXiv ID.

The preview used to hand the typed identifier to the model, which can only
name a paper it already knows. Two DOIs with a Crossref record were answered
on 2026-12-30 with "No technology or research subject could be identified"
(#1714). The paper's title and abstract are now looked up first, and the
model reads those.

The address the user typed is never fetched: the identifier is taken out of
it, and only Crossref, OpenAlex and arXiv are asked. One attempt each, since
the user is waiting.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from typing import Literal, NamedTuple
from urllib.error import HTTPError
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen

from academic_agent.source_clients import ArxivClient, CrossrefClient, OpenAlexClient

TIMEOUT_SECONDS = 8
#: An abstract is data from outside; this much of it is enough to read a topic from.
ABSTRACT_LIMIT = 1500
#: The title becomes the run's topic, which holds 300 characters (RunRequest.topic).
_TITLE_LIMIT = 300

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
    client = CrossrefClient(timeout=TIMEOUT_SECONDS, retries=0)
    record = client.lookup_doi(doi)
    if record is None:
        if client.last_error:
            raise LookupFailed(client.last_error)
        return None
    titles = record.get("title")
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
        with urlopen(Request(url, headers=headers), timeout=TIMEOUT_SECONDS) as response:
            return response.read()
    except HTTPError as exc:
        if exc.code in no_record:
            return None
        raise LookupFailed(f"HTTP {exc.code}") from exc
    except OSError as exc:
        raise LookupFailed(type(exc).__name__) from exc


def _paper(title: object, abstract: object, url: str, source: str) -> Paper | None:
    """A record without a title names no paper, so it counts as no record."""
    name = _cut(_plain(title), _TITLE_LIMIT)
    if len(name) < 3:
        return None
    return Paper(name, url, source, _cut(_plain(abstract), ABSTRACT_LIMIT))


def _plain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    # Unescaped before the tags go, so an escaped tag does not come back as one.
    return " ".join(_MARKUP.sub("", html.unescape(html.unescape(value))).split())


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit + 1].rsplit(" ", 1)[0][:limit]
