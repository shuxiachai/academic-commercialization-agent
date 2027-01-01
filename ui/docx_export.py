"""Editable Word export from the report's display text, without fetching assets.

Raw HTML is disabled before Markdown parsing. Only generated structure is read;
all text reaches OOXML through python-docx, and only web URLs become relationships.
The caller supplies the same scope split, conclusion and summary as the PDF.
"""

from __future__ import annotations

from html.parser import HTMLParser
from io import BytesIO
import re
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.shared import Inches, Mm, Pt, RGBColor
import markdown

MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_ITEM = re.compile(r"^\s*(?:[-*+] |\d+\. )")
_EAST_ASIAN = {"Japanese": "Yu Gothic", "Korean": "Malgun Gothic",
               "Traditional Chinese": "Microsoft JhengHei"}
_LANGUAGE_TAGS = {
    "English": "en", "Simplified Chinese": "zh-CN", "Traditional Chinese": "zh-TW",
    "Japanese": "ja", "Korean": "ko", "French": "fr", "German": "de", "Spanish": "es",
    "Portuguese": "pt", "Italian": "it", "Russian": "ru", "Arabic": "ar", "Hindi": "hi",
}


def _property(parent, tag, value=None):
    node = OxmlElement(tag)
    if value is not None:
        node.set(qn("w:val"), str(value))
    parent.append(node)
    return node


def _web_url(value):
    if not value or any(ord(character) < 32 for character in value):
        return None
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme.lower() in {"http", "https"} and parsed.netloc else None
    except ValueError:
        return None


class _Tree(HTMLParser):
    """Read Markdown's generated HTML, including entities, without an HTML engine."""

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Element("div")
        self.stack = [self.root]
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = SubElement(self.stack[-1], tag, dict(attrs))
        if tag not in {"br", "hr", "img"}:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in {"br", "hr", "img"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if len(self.stack) > 1 and self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_data(self, data):
        parent = self.stack[-1]
        if len(parent):
            parent[-1].tail = (parent[-1].tail or "") + data
        else:
            parent.text = (parent.text or "") + data


def _tree(text):
    # Match the page's two-column list indentation and lists immediately below
    # prose. Do not add breaks inside fenced code or between nested list items.
    lines = []
    fence = None
    previous = ""
    for line in text.splitlines():
        opening = re.match(r"^\s*(`{3,}|~{3,})", line)
        if opening:
            fence = None if fence and opening[1][0] == fence else opening[1][0]
        if not fence and _ITEM.match(line) and previous.strip() and not _ITEM.match(previous) \
                and not previous.lstrip().startswith(("#", "|", ">", "```", "~~~")):
            lines.append("")
        lines.append(line)
        previous = line
    parser = markdown.Markdown(extensions=["tables", "fenced_code", "sane_lists"], tab_length=2)
    parser.preprocessors.deregister("html_block")
    parser.inlinePatterns.deregister("html")
    return _Tree(parser.convert("\n".join(lines))).root


class _Writer:
    def __init__(self, language):
        self.doc = Document()
        self.language_tag = _LANGUAGE_TAGS.get(language, "en")
        self.doc.core_properties.language = self.language_tag
        self.rtl = language == "Arabic"
        self.chinese = language in {"Simplified Chinese", "Traditional Chinese"}
        self.east_asian = _EAST_ASIAN.get(language, "Microsoft YaHei")
        self.complex_font = "Nirmala UI" if language == "Hindi" else "Arial"
        section = self.doc.sections[0]
        section.page_width, section.page_height = Mm(210), Mm(297)
        section.top_margin = section.bottom_margin = Inches(0.8)
        section.left_margin = section.right_margin = Inches(0.85)
        for name in ("Normal", "Title", *(f"Heading {level}" for level in range(1, 7))):
            style = self.doc.styles[name]
            style.font.name = "Arial"
            style.font.color.rgb = RGBColor(0, 0, 0)
            fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
            fonts.set(qn("w:eastAsia"), self.east_asian)
            fonts.set(qn("w:cs"), self.complex_font)
        normal = self.doc.styles["Normal"]
        normal.font.size = Pt(10.5)
        normal.paragraph_format.space_after = Pt(6)
        normal.paragraph_format.line_spacing = 1.15
        self.abstract = {}

    def paragraph(self, text=None, *, style=None, existing=None, bold=None):
        paragraph = existing if existing is not None else self.doc.add_paragraph(style=style)
        if style and existing is not None:
            paragraph.style = style
        if self.rtl:
            _property(paragraph._p.get_or_add_pPr(), "w:bidi")
            # With bidi set, Word interprets left/right relative to the text
            # direction. LEFT is the right-hand leading edge of Arabic. A
            # two-paragraph native-Word control confirmed RIGHT aligns it left.
            paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
        if text:
            self.run(paragraph, str(text), bold=bold)
        return paragraph

    def run(self, paragraph, text, *, bold=None, italic=None, code=False, href=None):
        run = paragraph.add_run(text)
        run.bold, run.italic = bold, italic
        run.font.name = "Courier New" if code else "Arial"
        fonts = run._r.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), self.east_asian)
        fonts.set(qn("w:cs"), self.complex_font)
        arabic = self.rtl and bool(re.search(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff]", text))
        language_tag = "en" if self.rtl and not arabic else self.language_tag
        lang = _property(run._r.get_or_add_rPr(), "w:lang", language_tag)
        lang.set(qn("w:eastAsia"), self.language_tag)
        lang.set(qn("w:bidi"), self.language_tag)
        if self.rtl:
            # Paragraph direction is Arabic, but Latin score labels and ratios
            # must retain their own order (6 / 9 must not become 9 / 6).
            run.font.rtl = arabic
            if arabic:
                run.font.cs_bold, run.font.cs_italic = bold, italic
                _property(run._r.get_or_add_rPr(), "w:cs")
        if href:
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), paragraph.part.relate_to(href, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
            run.font.color.rgb = RGBColor.from_string("245A81")
            run.underline = True
            link.append(run._r)
            paragraph._p.append(link)

    def text(self, paragraph, text, *, href=None, **formatting):
        if not text:
            return
        if href is not None or formatting.get("code"):
            self.run(paragraph, text, href=href or None, **formatting)
            return
        start = 0
        for match in _URL.finditer(text):
            target = match[0].rstrip(".,;:!?，。；：！？")
            while target.endswith(")") and target.count(")") > target.count("("):
                target = target[:-1]
            self.run(paragraph, text[start:match.start()], **formatting)
            self.run(paragraph, target, href=_web_url(target), **formatting)
            start = match.start() + len(target)
        self.run(paragraph, text[start:], **formatting)

    def inline(self, paragraph, node, **formatting):
        self.text(paragraph, node.text, **formatting)
        for child in node:
            extra = dict(formatting)
            if child.tag in {"strong", "b"}:
                extra["bold"] = True
            elif child.tag in {"em", "i"}:
                extra["italic"] = True
            elif child.tag == "code":
                extra["code"] = True
            elif child.tag == "a":
                extra["href"] = _web_url(child.get("href")) or ""
            if child.tag == "br":
                self.run(paragraph, "\n", **formatting)
            elif child.tag == "img":
                # Image URLs are untrusted assets, not evidence to fetch/embed.
                self.run(paragraph, child.get("alt", ""), **formatting)
            elif child.tag not in {"ul", "ol"}:
                self.inline(paragraph, child, **extra)
            self.text(paragraph, child.tail, **formatting)

    def numbering(self, kind, depth, start):
        numbering = self.doc.part.numbering_part.element
        if kind not in self.abstract:
            abstract_id = max((int(n.get(qn("w:abstractNumId")))
                               for n in numbering.findall(qn("w:abstractNum"))), default=-1) + 1
            abstract = OxmlElement("w:abstractNum")
            abstract.set(qn("w:abstractNumId"), str(abstract_id))
            _property(abstract, "w:multiLevelType", "multilevel")
            for level in range(9):
                node = OxmlElement("w:lvl")
                node.set(qn("w:ilvl"), str(level))
                _property(node, "w:start", 1)
                _property(node, "w:numFmt", "decimal" if kind == "ol" else "bullet")
                _property(node, "w:lvlText", f"%{level + 1}." if kind == "ol" else "•")
                _property(node, "w:lvlJc", "right" if self.rtl else "left")
                indent = _property(_property(node, "w:pPr"), "w:ind")
                # Like paragraph alignment, Word mirrors left indents for bidi
                # text. Use the logical leading edge for every language.
                indent.set(qn("w:left"), str(360 * (level + 1)))
                indent.set(qn("w:hanging"), "240")
                abstract.append(node)
            numbering.insert(0, abstract)
            self.abstract[kind] = abstract_id
        num = numbering.add_num(self.abstract[kind])
        num.add_lvlOverride(min(depth, 8)).add_startOverride(start)
        return num.numId

    def listing(self, node, depth=0):
        num_id = self.numbering(node.tag, depth, int(node.get("start", "1")))
        for item in node:
            if item.tag != "li":
                continue
            paragraph = self.paragraph()
            props = paragraph._p.get_or_add_pPr().get_or_add_numPr()
            props.get_or_add_ilvl().val = min(depth, 8)
            props.get_or_add_numId().val = num_id
            self.text(paragraph, item.text)
            for child in item:
                if child.tag in {"ol", "ul"}:
                    self.listing(child, depth + 1)
                elif child.tag == "p":
                    if paragraph.text:
                        paragraph = self.paragraph()
                        indent = Inches(0.25 * (depth + 1))
                        paragraph.paragraph_format.left_indent = indent
                    self.inline(paragraph, child)
                else:
                    wrapper = Element("span")
                    wrapper.append(child)
                    self.inline(paragraph, wrapper)

    def table(self, rows, *, header=False):
        if not rows:
            return
        table = self.doc.add_table(rows=len(rows), cols=max(map(len, rows)))
        table.style = "Table Grid"
        if self.rtl:
            _property(table._tbl.tblPr, "w:bidiVisual")
        for row_index, cells in enumerate(rows):
            if header and row_index == 0:
                _property(table.rows[row_index]._tr.get_or_add_trPr(), "w:tblHeader")
            for column, cell in enumerate(table.rows[row_index].cells):
                paragraph = self.paragraph(existing=cell.paragraphs[0])
                if column >= len(cells):
                    continue
                content = cells[column]
                if isinstance(content, Element):
                    self.inline(paragraph, content, bold=header and row_index == 0)
                else:
                    self.run(paragraph, str(content), bold=header and row_index == 0)

    def blocks(self, root):
        for node in root:
            if node.tag in {"ul", "ol"}:
                self.listing(node)
            elif node.tag == "table":
                self.table([[cell for cell in row if cell.tag in {"td", "th"}]
                            for row in node.iter("tr")], header=True)
            elif re.fullmatch(r"h[1-6]", node.tag):
                self.inline(self.paragraph(style=f"Heading {node.tag[1]}"), node)
            elif node.tag == "blockquote":
                self.blocks(node)
            elif node.tag != "hr":
                self.inline(self.paragraph(), node)

    def decision(self, card):
        self.paragraph(card["title"], style="Heading 2")
        if card.get("asked"):
            self.paragraph(" · ".join(card["asked"]))
        self.paragraph(card["headline"], bold=True)
        if card.get("detail"):
            self.paragraph(card["detail"])
        for label, quote in card.get("quotes", []):
            self.paragraph(f"{label} “{quote}”")
        for mark, item in card.get("items", []):
            self.paragraph(f"{mark} {item}")
        for key in ("listed_note", "where", "note"):
            if card.get(key):
                self.paragraph(card[key])

    def summary(self, summary):
        if "note" in summary:
            self.paragraph(summary["note"])
            return
        self.paragraph(summary["title"], style="Heading 2")
        self.paragraph(f"{summary['score']} {summary['unit']} · {summary['band']} · {summary['readiness']}", bold=True)
        if summary.get("asset_note"):
            self.paragraph(summary["asset_note"])
        self.table(summary["rows"])
        for key in ("sources", "checks"):
            if summary.get(key):
                label, text = summary[key]
                self.labelled(label, text)
        label, text, asked = summary["context"]
        self.labelled(label, text + "".join(f" · {item}" for item in asked))
        for label, text, quoted in summary["brief"]:
            self.labelled(label, f"“{text}”" if quoted else text)

    def labelled(self, label, text):
        lead = label if label.endswith((":", "：")) else label + ("：" if self.chinese else ":")
        self.paragraph(lead + ("" if lead.endswith("：") else " ") + text)


def build_docx(report_md: str, output_language: str = "English", *, card_at: int = 0,
               decision_card: dict | None = None, summary: dict | None = None,
               status_notice: str | None = None, page: dict | None = None) -> bytes:
    """Build a fresh package in memory; never cache a mutable report on disk."""
    writer = _Writer(output_language)
    if page:
        # Word core string properties are limited to 255 characters. Metadata
        # may abbreviate a long topic; the displayed report never does.
        writer.doc.core_properties.title = page.get("title", "")[:255]
        writer.doc.core_properties.author = page.get("author", "Academic Commercialization Agent")[:255]
        writer.doc.core_properties.subject = page.get("subject", "")[:255]
    writer.blocks(_tree(report_md[:card_at]))
    if status_notice:
        writer.paragraph(status_notice, bold=True)
    if decision_card:
        writer.decision(decision_card)
    if summary:
        writer.summary(summary)
    writer.blocks(_tree(report_md[card_at:]))
    data = BytesIO()
    writer.doc.save(data)
    return data.getvalue()
