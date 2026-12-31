"""The sample pages' content as HTML, for a reader that runs no script.

Until 2026-12-30 the server wrote each sample's title and description into the
head of /samples/<slug> and nothing into the page: 344 characters of visible
text, where the home page sends more than 15,000. Link-preview crawlers,
several search engines and a number of AI search tools run no script, so the
seven reports open to everyone were empty pages to them, and to a visitor who
has JavaScript off.

The list and, for a listed sample, its report are now in the served page.
web/static/js/samples.js draws its own version, with the brief, the contents
and the citation cards, and keeps this one on screen until that is ready.
`data-served` is how it knows what is here: "list" on the list, the sample's
name on the reader.

Nothing here is a second source. The report is the display text the reader
fetches (report_display), the scores and the conclusion are read by
api/samples.py, and the words are the ones the PDF's first page and the
sample's head already use (report_summary, decision_verdict, api/crawlers.py).

Report text holds titles and addresses from other sites, so all of it is
text: no HTML in it passes, no picture is loaded, and only an http or https
address becomes a link (`_report_html`). Only a committed sample is written
into a page. A run's address is the permission to read the run, and its page
stays the empty shell it was (AGENTS.md).
"""

from __future__ import annotations

import html
import json
import re
from functools import lru_cache
from typing import Any
from urllib.parse import quote
from xml.etree.ElementTree import Element

import markdown
from markdown.inlinepatterns import InlineProcessor
from markdown.treeprocessors import Treeprocessor

from academic_agent.decision_verdict import card_text
from academic_agent.report_brief import band
from academic_agent.report_display import report_for_display
from academic_agent.report_summary import copy_for, fixed1, summary
from api import crawlers, samples
from ui.pdf_export import _open_lists_under_text

_LIST = re.compile(r'(<nav class="samples__list"[^>]*?) aria-busy="true">.*?(</nav>)', re.DOTALL)
_READER = re.compile(r'(<main class="samples__reader"[^>]*)>.*?(</main>)', re.DOTALL)
# result.js band(), as the reader colours the same score.
_TONES = {"strong": "success", "moderate": "accent", "early": "warning", "nascent": "muted"}
_LINK_ATTRIBUTES = (("target", "_blank"), ("rel", "noopener noreferrer"))


def _text(value: Any) -> str:
    return html.escape(str(value), quote=True)


class _BareAddress(InlineProcessor):
    """An address in the text, linked as the reader links it (result.js bareLinkHtml)."""

    ANCESTOR_EXCLUDES = ("a",)

    def handleMatch(self, m, data):  # noqa: N802 (the package's name)
        url = re.sub(r"[.,;:!?]+$", "", m[0])
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        link = Element("a", {"href": url})
        link.text = markdown.util.AtomicString(url)
        return link, m.start(0), m.start(0) + len(url)


class _OnlyWebLinks(Treeprocessor):
    """A link to anything but an http(s) address keeps its words and loses its
    address, and a table cell its inline alignment, which the pages' policy blocks."""

    def run(self, root):
        for cell in root.iter():
            cell.attrib.pop("style", None)
        for link in root.iter("a"):
            href = link.get("href", "")
            link.attrib.clear()
            if re.match(r"https?://", href, re.IGNORECASE):
                link.set("href", href)
                for name, value in _LINK_ATTRIBUTES:
                    link.set(name, value)
            else:
                link.tag = "span"


def _renderer() -> markdown.Markdown:
    renderer = markdown.Markdown(extensions=["tables", "fenced_code"])
    # The package lets HTML in the text through unless these two go.
    renderer.preprocessors.deregister("html_block")
    renderer.inlinePatterns.deregister("html")
    # "[A1]: ..." is a line of the report, not a definition to take out of it.
    renderer.parser.blockprocessors.deregister("reference")
    for picture in ("image_link", "image_reference", "short_image_ref"):
        renderer.inlinePatterns.deregister(picture)
    # Below links (160) and above emphasis (60), which would eat a "*" or "_" in an address.
    renderer.inlinePatterns.register(_BareAddress(r"https?://[^\s<>\"'\x02\x03]+", renderer), "bare_address", 105)
    # After "inline" (20), which makes the links.
    renderer.treeprocessors.register(_OnlyWebLinks(renderer), "only_web_links", 5)
    return renderer


def _report_html(report: str) -> str:
    """A saved report as the reader shows it, as HTML."""
    # A list on the line after a sentence is a list to the web reader, and to the package only after a blank line.
    body = _renderer().convert(_open_lists_under_text(report_for_display(report)))
    # A wide table scrolls in its own box, as in the reader. No "<table>" here is the report's: its "<" is "&lt;".
    return body.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")


def _conclusion_html(entry: dict) -> str:
    """The conclusion card, for a sample whose run was given a decision context (result.js renderDecisionVerdict)."""
    if entry.get("decision") is None:
        return ""
    answer = samples.sample_decision(entry["slug"])
    card = card_text(answer["question"], answer["conclusion"], entry["language"])

    def line(name: str, text: str) -> str:
        return f'<p class="verdict-card__{name}">{_text(text)}</p>'

    parts = [f'<span class="verdict-card__title">{_text(card["title"])}</span>',
             line("asked", " · ".join(card["asked"])) if card["asked"] else "",
             f'<strong class="verdict-card__verdict">{_text(card["headline"])}</strong>',
             line("detail", card["detail"]) if card["detail"] else ""]
    parts += [f'<p class="verdict-card__says"><span class="verdict-card__label">{_text(lead)}</span> '
              f'<q class="verdict-card__quote verdict-card__text">{_text(quoted)}</q></p>' for lead, quoted in card["quotes"]]
    if card["items"]:
        tag = "ul" if card["items"][0][0] == "•" else "ol"
        entries = "".join(f'<li class="verdict-card__item">{_text(item)}</li>' for _, item in card["items"])
        parts.append(f'<{tag} class="verdict-card__items">{entries}</{tag}>')
    parts += [line("listed", card["listed_note"]) if card["listed_note"] else "",
              line("where", card["where"]) if card["where"] else "", line("note", card["note"])]
    return f'<section class="verdict-card" lang="{crawlers.LANG_TAG.get(entry["language"], "en")}">{"".join(parts)}</section>'


def _scores_html(entry: dict, scores: dict | None, report: str) -> str:
    """The overall score and the five part scores, in the words of the PDF's first page."""
    said = summary(state="completed", scores=scores, sources=None, mode=None, question=None,
                   markdown=report, language=entry["language"])
    if "note" in said:
        return ""
    rows = "".join(f"<li>{_text(name)}: {_text(value)}</li>" for name, value, _ in said["rows"])
    return (f'<section class="samples__scores" lang="{crawlers.LANG_TAG.get(entry["language"], "en")}"><p><strong>{_text(said["score"])} {_text(said["unit"])}</strong>'
            f' · {_text(said["band"])} · {_text(said["readiness"])}</p><ul>{rows}</ul></section>')


@lru_cache(maxsize=32)
def _content(entry_json: str, scores_json: str, report: str) -> str:
    """What the reader holds for one sample. Kept by what it is made of, so
    it is built once per committed file and not on every request."""
    entry = json.loads(entry_json)
    lang = crawlers.LANG_TAG.get(entry["language"], "en")
    return "\n".join(part for part in (
        f'<div class="samples__notice" lang="{lang}">'
        f'<p class="samples__notice-text">{_text(crawlers.kept_as_written(entry))}</p></div>',
        _conclusion_html(entry),
        _scores_html(entry, json.loads(scores_json), report),
        f'<article class="prose" lang="{lang}">\n{_report_html(report)}\n</article>',
    ) if part)


def with_list(page: str, slug: str = "") -> str:
    """The page with a link to every sample in its list, each with its name and score."""
    cards = []
    for entry in samples.list_samples():
        overall, _, reading = crawlers.sample_facts(entry)
        lang = crawlers.LANG_TAG.get(entry["language"], "en")
        current = ' aria-current="page"' if entry["slug"] == slug else ""
        verdict = ""
        if overall is not None:
            grade = band(entry["overall_score"])
            verdict = (f'<span class="sample-card__verdict" data-tone="{_TONES[grade]}">'
                       f'{_text(fixed1(entry["overall_score"]))} / 100 · {_text(copy_for(entry["language"])["band_" + grade])}</span>')
        meta = " · ".join(part for part in (reading, entry["committed"]) if part)
        cards.append(f'<a class="sample-card" href="/samples/{quote(entry["slug"], safe="")}" lang="{lang}"{current}>'
                     f'<span class="sample-card__title">{_text(entry["title"])}</span>{verdict}'
                     f'<span class="sample-card__meta">{_text(meta)}</span></a>')
    listed = "\n    ".join(cards)
    return _LIST.sub(lambda match: f'{match[1]} data-served="list">\n    {listed}\n  {match[2]}', page, count=1)


def with_report(page: str, entry: dict) -> str:
    """The page with one listed sample in its reader, in place of the notice
    that the reader needs JavaScript. A deployment without the file keeps the
    page as it was."""
    try:
        report = samples.read_sample(entry["slug"])
    except (KeyError, OSError):
        return page
    try:
        scores = samples.read_sample_scores(entry["slug"])
    except (OSError, ValueError):
        scores = None
    content = _content(json.dumps(entry), json.dumps(scores), report)
    served = _text(entry["slug"])
    return _READER.sub(lambda match: f'{match[1]} data-served="{served}">\n{content}\n{match[2]}', page, count=1)
