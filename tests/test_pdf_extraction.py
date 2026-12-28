"""Tests for reading an uploaded PDF and turning it into a contribution.

This is the only place in the system that parses a file a stranger uploaded,
and on the public deployment that stranger is whoever has an access code. The
parsing half had no coverage at all.

The PDFs here are generated rather than mocked. Faking pypdfium2 would test
the page-selection arithmetic against my belief about what a PDF library
returns, which is the same mistake the test doubles in difficulty 36 made —
the double was cleaner than the real upstream, so the bug lived in the gap.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from academic_agent.pdf_extractor import (
    _MAX_PAGES_SCANNED,
    _PAPER_EXTRACTION_SYSTEM_PROMPT,
    _pages_to_scan,
    PaperContribution,
    extract_paper_contribution,
    extract_pdf_text,
)


def _pdf(pages: list[str], *, path: Path | None = None, encrypt=None) -> Path:
    """Write a real PDF whose n-th page contains the n-th string."""
    path = path or Path(tempfile.mkdtemp()) / "paper.pdf"
    _write_pdf(str(path), pages, encrypt=encrypt)
    return path


def pdf_bytes(text: str = "Offline paper text") -> bytes:
    out = BytesIO()
    _write_pdf(out, [text])
    return out.getvalue()


def _write_pdf(target, pages, *, encrypt=None):
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(target, pagesize=letter, encrypt=encrypt)
    for body in pages:
        y = 750
        # One drawString per line: reportlab does not wrap, and a single long
        # call would silently run off the page and out of the extracted text.
        for line in body.split("\n"):
            pdf.drawString(60, y, line)
            y -= 14
        pdf.showPage()
    pdf.save()


class PageSelectionTests(unittest.TestCase):
    """Which pages are read decides what the LLM ever sees. A paper whose
    result is on a page that never gets selected is assessed on its
    introduction, and nothing anywhere reports that."""

    def test_a_short_paper_is_read_whole(self):
        path = _pdf([f"Page {i} content marker{i}" for i in range(1, 4)])
        text = extract_pdf_text(path)
        for i in range(1, 4):
            with self.subTest(page=i):
                self.assertIn(f"marker{i}", text)

    def test_pages_are_labelled_with_their_number(self):
        """The label is what lets a reader check a quote against the source
        document rather than trusting the extraction."""
        text = extract_pdf_text(_pdf(["alpha", "beta"]))
        self.assertIn("[Page 1]", text)
        self.assertIn("[Page 2]", text)

    def test_head_and_tail_overlap_is_not_duplicated(self):
        """On a four-page paper the first three and last two pages overlap at
        page 3. They are unioned as sets; concatenating the ranges instead
        would send that page to the model twice and spend the budget on it."""
        text = extract_pdf_text(_pdf([f"page{i} unique{i}" for i in range(1, 5)]))
        self.assertEqual(text.count("[Page 3]"), 1)

    def test_the_densest_middle_pages_are_preferred(self):
        """Results and methods sit in the middle and are the densest pages;
        the selection exists to reach them without reading the whole paper."""
        # The dense page sits LAST among the middle pages on purpose. Put it
        # first and a selector that ignores density entirely — taking the
        # first two middle pages by position — passes anyway, which is what
        # the first version of this test did until the fault was injected.
        pages = ["head one", "head two", "head three"]
        # Middle pages of strictly increasing length, densest last. Equal
        # lengths would leave the runner-up decided by sort stability, i.e.
        # by position — which is exactly what this test must not depend on.
        pages += [f"mid{i} " + ("filler " * (i * 5)) for i in range(1, 4)]
        pages.append("\n".join([f"dense line {i}" for i in range(40)]))
        pages += ["tail one", "tail two"]
        text = extract_pdf_text(_pdf(pages))
        # Two middle pages are taken: the densest, and the next densest.
        self.assertIn("dense line 39", text)
        self.assertIn("mid3", text)
        # The thinnest middle page loses. A selector that took the first two
        # by position would keep mid1 and drop the dense page instead.
        self.assertNotIn("mid1", text)

    def test_only_two_middle_pages_are_taken(self):
        """Uncapped, a long paper would blow the character budget before
        reaching its conclusions."""
        pages = ["h1", "h2", "h3"]
        pages += [f"middle{i} " + "filler " * 40 for i in range(1, 6)]
        pages += ["t1", "t2"]
        text = extract_pdf_text(_pdf(pages))
        middles = sum(1 for i in range(1, 6) if f"middle{i}" in text)
        self.assertEqual(middles, 2)

    def test_the_character_budget_is_enforced(self):
        """The extracted text goes into a prompt. Over budget it is the model
        that truncates, silently, from whichever end it chooses."""
        pages = ["x " * 2000 for _ in range(3)]
        self.assertLessEqual(len(extract_pdf_text(_pdf(pages), max_chars=500)), 500)

    def test_a_blank_page_contributes_no_marker(self):
        """Scanned papers routinely carry blank separator pages; a page marker
        with nothing under it is noise in an already tight budget."""
        text = extract_pdf_text(_pdf(["real content here", "", "more content"]))
        self.assertNotIn("[Page 2]", text)

    def test_a_single_page_paper_works(self):
        """n=1 makes the head range, the tail range and the middle list
        degenerate at once."""
        self.assertIn("only page", extract_pdf_text(_pdf(["only page here"])))


class ContributionAssemblyTests(unittest.TestCase):
    """The identifier chain: an uploaded paper has to end up with a DOI or a
    URL, because EvidenceSource will not validate without one and the paper is
    injected into the pipeline as source A1."""

    _LLM_FIELDS = {
        "title": "A Solid Electrolyte Study",
        "authors": "Zhang et al.",
        "core_contribution": "A sulfide electrolyte reaching high conductivity at room temperature.",
        "application_domain": "electric vehicles",
        "key_metrics": ["25 mS/cm"],
        "delta_from_prior": "Higher conductivity than prior sulfides.",
        "commercialization_topic": "sulfide solid electrolyte for EV batteries",
        "search_keywords": ["solid electrolyte", "sulfide", "lithium metal"],
        "abstract_excerpt": "We report a sulfide electrolyte.",
    }

    def _extract(self, pages: list[str], **llm_over) -> PaperContribution:
        data = dict(self._LLM_FIELDS)
        data.update(llm_over)
        with patch("academic_agent.pdf_extractor._call_llm_json", return_value=data):
            return extract_paper_contribution(_pdf(pages))

    def test_a_model_doi_cannot_override_document_text(self):
        pc = self._extract(["doi:10.1000/from-text"], doi="10.1000/from-model")
        self.assertEqual(pc.candidate_doi, "10.1000/from-text")
        self.assertTrue(pc.doi.startswith("10.0000/uploaded-"))
        self.assertEqual(pc.locator_status, "conflicting_candidates")
        self.assertIn("from-text", pc.candidate_url)
        self.assertIsNone(pc.url)

    def test_a_doi_in_the_text_is_used_when_the_model_returns_none(self):
        """The regex is the check on the model: a DOI it invented would not
        appear in the paper, and one it missed still gets found."""
        pc = self._extract(["Preprint. doi:10.1000/from-text here"])
        self.assertEqual(pc.candidate_doi, "10.1000/from-text")
        self.assertTrue(pc.doi.startswith("10.0000/uploaded-"))
        self.assertIsNone(pc.url)

    def test_an_arxiv_url_is_used_when_there_is_no_doi(self):
        pc = self._extract(["Available at https://arxiv.org/abs/2501.01234"])
        self.assertEqual(pc.candidate_url, "https://arxiv.org/abs/2501.01234")
        self.assertIsNone(pc.url)
        self.assertTrue(pc.doi.startswith("10.0000/uploaded-"))

    def test_a_placeholder_doi_is_minted_when_nothing_identifies_the_paper(self):
        """Without one the paper cannot become an EvidenceSource, so the
        upload fails at validation with nothing pointing at the cause."""
        pc = self._extract(["No identifier anywhere in this document"])
        self.assertTrue(pc.doi)
        self.assertIsNone(pc.url)

    def test_unknown_keys_from_the_model_are_dropped(self):
        """The model is asked for a fixed set of keys and is not bound to
        return exactly those. An extra one would raise on construction."""
        pc = self._extract(["text"], unexpected_field="ignore me",
                           another="also ignored")
        self.assertEqual(pc.application_domain, "electric vehicles")

    def test_a_model_response_missing_a_required_field_is_rejected(self):
        """Better a loud validation error at upload than a contribution with
        an empty core_contribution flowing into the pipeline as source A1."""
        broken = {k: v for k, v in self._LLM_FIELDS.items() if k != "core_contribution"}
        with patch("academic_agent.pdf_extractor._call_llm_json", return_value=broken), \
             self.assertRaises(ValidationError):
            extract_paper_contribution(_pdf(["text"]))


class PageScanBudgetTests(unittest.TestCase):
    """How many pages may be read from one upload.

    The selection keeps at most seven pages, but picking the middle two by
    density meant reading every page first — so a 4,000-page upload was parsed
    in full to discard 3,993 pages. The 50 MB upload cap does not bound that:
    page count and byte count are close to unrelated, and a text-only PDF
    reaches four figures well inside the limit. This is a public deployment
    with two run slots and parsing runs in a worker thread, so an unbounded
    scan is reachable by anyone who can upload.
    """

    def test_a_normal_paper_is_still_read_in_full(self):
        """The cap must be invisible to every real document. Journal articles
        run to tens of pages and theses to under a hundred; if the ceiling
        changed behaviour for those, it would be trading a real capability for
        a hypothetical attack."""
        for pages in (1, 8, 40, _MAX_PAGES_SCANNED):
            with self.subTest(pages=pages):
                self.assertEqual(_pages_to_scan(pages), list(range(pages)))

    def test_a_pathological_document_is_bounded(self):
        self.assertEqual(len(_pages_to_scan(4000)), _MAX_PAGES_SCANNED)

    def test_the_pages_that_are_always_used_are_always_scanned(self):
        """Head and tail are selected unconditionally afterwards. Sampling
        them away would index into text that was never read."""
        scanned = set(_pages_to_scan(4000))
        self.assertTrue({0, 1, 2} <= scanned)
        self.assertTrue({3998, 3999} <= scanned)

    def test_the_sample_spans_the_whole_document(self):
        """Evenly spaced rather than truncated at the ceiling. The results
        section of a 300-page document is not in its first 120 pages, and
        taking a prefix would guarantee the middle-page selection never sees
        the pages it exists to find."""
        scanned = _pages_to_scan(600)
        middle = [i for i in scanned if 3 <= i < 598]
        self.assertGreater(max(middle), 500)
        self.assertLess(min(middle), 20)

    def test_no_page_is_scanned_twice(self):
        for pages in (200, 601, 4000):
            with self.subTest(pages=pages):
                scanned = _pages_to_scan(pages)
                self.assertEqual(len(scanned), len(set(scanned)))
                self.assertEqual(scanned, sorted(scanned))


class SampledPageLabellingTests(unittest.TestCase):
    """A page's text must stay attached to that page's number.

    The regression the cap could introduce, and nearly did. The scan used to
    fill a list in page order and then index it by page number, which is only
    correct while every page is read. Once it is a sample, the nth page read
    is no longer page n — and the extraction would keep working, keep looking
    right, and quote the wrong page.
    """

    def test_a_sampled_document_labels_its_pages_correctly(self):
        total = _MAX_PAGES_SCANNED + 40
        scanned = _pages_to_scan(total)
        # A scanned middle page, dense enough to win the density pick.
        target = next(i for i in scanned if 3 <= i < total - 2 and i > 60)

        pages = [f"marker{i}" for i in range(total)]
        pages[target] = "\n".join(f"marker{target} dense line {n}" for n in range(30))

        text = extract_pdf_text(_pdf(pages), max_chars=100_000)

        self.assertIn(f"[Page {target + 1}]", text)
        block = text.split(f"[Page {target + 1}]")[1]
        self.assertTrue(block.lstrip().startswith(f"marker{target}"),
                        f"page {target + 1} is labelled with another page's text: "
                        f"{block[:60]!r}")

    def test_head_and_tail_survive_sampling(self):
        total = _MAX_PAGES_SCANNED + 40
        text = extract_pdf_text(_pdf([f"marker{i}" for i in range(total)]),
                                max_chars=100_000)
        for page in (0, 1, 2, total - 2, total - 1):
            with self.subTest(page=page):
                self.assertIn(f"marker{page}", text)


_LINE = ("Times-Roman", 10, 0)
_RAISED = ("Times-Roman", 7, 3.6)
_SIGN = ("Vera", 7, 3.6)
#: The issue's example: "grown at 10⁻⁸ mbar, 5 × 5 mm".
_GROWN_AT = [
    (*_LINE, "grown at 10"), (*_SIGN, "\N{MINUS SIGN}"), (*_RAISED, "8"), (*_LINE, " mbar, 5 "),
    ("Vera", 10, 0, "\N{MULTIPLICATION SIGN}"), (*_LINE, " 5 mm"),
]


def _typeset(
    *lines: list[tuple], named: str | None = "as they are", matrix=None, path: Path | None = None, indent: float = 0,
) -> Path:
    """Write lines of (font, size, rise, text) parts.

    named is the entry that the minus and the times sign get in the font's
    table of characters; None removes the table. indent moves every line but
    the first to the right.
    """
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    path = path or Path(tempfile.mkdtemp()) / "paper.pdf"
    # ReportLab brings this font with it, and it has both signs.
    pdfmetrics.registerFont(TTFont("Vera", "Vera.ttf"))
    page = canvas.Canvas(str(path), pageCompression=0)
    if matrix:
        page.transform(*matrix)
    for number, parts in enumerate(lines):
        text = page.beginText(60 + (indent if number else 0), 700 - 20 * number)
        for font, size, rise, part in parts:
            text.setFont(font, size)
            text.setRise(rise)
            text.textOut(part)
        page.drawText(text)
    page.save()
    data = path.read_bytes()
    if named is None:
        data = re.sub(rb"/ToUnicode \d+ 0 R", lambda match: b" " * len(match.group()), data)
    elif named != "as they are":
        assert b"<2212>" in data or b"<00D7>" in data
        data = data.replace(b"<2212>", named.encode()).replace(b"<00D7>", named.encode())
    path.write_bytes(data)
    return path


def _read(*lines: list[tuple], **options) -> str:
    return extract_pdf_text(_typeset(*lines, **options)).removeprefix("[Page 1]\n")


class ExponentTests(unittest.TestCase):
    """10⁻⁸ mbar was read as "108 mbar", and nothing showed that a sign was
    missing. The model could take the figure over into the key metrics."""

    def test_a_readable_exponent_is_marked(self):
        self.assertEqual(_read(_GROWN_AT), "grown at 10^-8 mbar, 5 × 5 mm")

    def test_a_sign_without_a_usable_name_is_marked_as_unread(self):
        for named in ("<0002>", "<0000>", None):
            with self.subTest(named=named):
                self.assertEqual(_read(_GROWN_AT, named=named), "grown at 10^(?8) mbar, 5 � 5 mm")

    def test_an_exponent_without_a_sign(self):
        self.assertEqual(_read([(*_LINE, "at 10"), (*_RAISED, "8"), (*_LINE, " cells")]), "at 10^8 cells")
        self.assertEqual(_read([(*_LINE, "at 10"), (*_RAISED, "+12"), (*_LINE, " cells")]), "at 10^+12 cells")

    def test_the_numbers_around_it_do_not_hide_the_ten(self):
        for before in ("5 x 10", "5x10", "(10", "~10", "10"):
            with self.subTest(before=before):
                self.assertEqual(_read([(*_LINE, before), (*_RAISED, "8"), (*_LINE, ") m")]), f"{before}^8) m")

    def test_several_exponents_in_one_line(self):
        parts = [(*_LINE, "10"), (*_SIGN, "\N{MINUS SIGN}"), (*_RAISED, "8"), (*_LINE, " to 10"),
                 (*_SIGN, "\N{MINUS SIGN}"), (*_RAISED, "10"), (*_LINE, " mbar")]
        self.assertEqual(_read(parts), "10^-8 to 10^-10 mbar")
        self.assertEqual(_read(parts, named="<0002>"), "10^(?8) to 10^(?10) mbar")

    def test_an_exponent_at_the_end_of_a_line_keeps_the_line_break(self):
        text = _read([(*_LINE, "grown at 10"), (*_RAISED, "8")], [(*_LINE, "mbar and more")])
        self.assertEqual(text.splitlines(), ["grown at 10^8", "mbar and more"])

    def test_a_minus_drawn_as_a_line_is_marked_as_unread(self):
        """The line is no character. All that is left of it is the gap."""
        from reportlab.pdfgen import canvas

        path = Path(tempfile.mkdtemp()) / "paper.pdf"
        page = canvas.Canvas(str(path))
        for x, y, size, text in ((60, 700, 10, "10"), (74.8, 703.6, 7, "8"), (81, 700, 10, "mbar")):
            page.setFont("Times-Roman", size)
            page.drawString(x, y, text)
        page.line(70.6, 705.7, 74.3, 705.7)
        page.save()
        self.assertEqual(extract_pdf_text(path), "[Page 1]\n10^(?8) mbar")

    def test_scaled_and_turned_text(self):
        """A size of its own says nothing: PDFs write size 1 and scale it, and
        wide tables stand on their side."""
        tenth = [(font, size / 10, rise / 10, text) for font, size, rise, text in _GROWN_AT]
        self.assertEqual(_read(tenth, matrix=(10, 0, 0, 10, -540, -6300)), "grown at 10^-8 mbar, 5 × 5 mm")
        self.assertEqual(_read(_GROWN_AT, matrix=(0, 1, -1, 0, 900, 100)), "grown at 10^-8 mbar, 5 × 5 mm")

    def test_the_system_prompt_explains_the_marks(self):
        for mark in ("10^-8", "10^(?8)", "�"):
            self.assertIn(mark, _PAPER_EXTRACTION_SYSTEM_PROMPT)


class RaisedNumberTests(unittest.TestCase):
    """150 patients with reference 7 was read as "1507 patients"."""

    def test_the_number_before_is_kept_apart(self):
        for before, raised, after in (
            ("150", "7", " patients"), ("in 2024", "3", ", the trial"), ("2", "10", " cells"),
            ("reached 26.1", "4,5", " percent"), ("in 1,500", "3\N{EN DASH}6", " cases"), ("5 x 25", "3", ") m"),
            # On main these had no mark on purpose, when only powers of ten got one.
            ("in 2010", "12", " we"), ("all 110", "3", " were"), ("p of 0.10", "3", " was"), ("all 10", "3,4", " were"),
        ):
            with self.subTest(before + raised):
                sign = _RAISED if raised.isascii() else _SIGN
                self.assertEqual(_read([(*_LINE, before), (*sign, raised), (*_LINE, after)]), f"{before}^{raised}{after}")

    def test_a_space_after_the_comma(self):
        parts = [(*_LINE, "reached 26.1"), (*_RAISED, "4, 5"), (*_LINE, " percent")]
        self.assertEqual(_read(parts), "reached 26.1^4, 5 percent")

    def test_a_digit_right_after_the_raised_number(self):
        for raised in (_RAISED, ("Times-Roman", 7, 5)):
            parts = [(*_LINE, "at 3"), (*raised, "3"), (*_LINE, "5 and 2"), (*raised, "6"), (*_LINE, "3")]
            self.assertEqual(_read(parts), "at 3^3 5 and 2^6 3")

    def test_a_line_break_that_pdfium_adds(self):
        """With these sizes the text has a line break after the raised number."""
        import pypdfium2 as pdfium

        raised = ("Times-Roman", 7, 5)
        parts = [(*_LINE, "150"), (*raised, "7"), (*_LINE, " patients")]
        with pdfium.PdfDocument(str(_typeset(parts))) as document:
            self.assertIn("\n", document[0].get_textpage().get_text_range())
        self.assertEqual(_read(parts), "150^7 patients")
        self.assertEqual(_read([(*_LINE, "2"), (*raised, "10"), (*_LINE, " cells")]), "2^10 cells")

    def test_at_the_end_of_a_line_and_of_the_page(self):
        text = _read([(*_LINE, "we saw 150"), (*_RAISED, "7")], [(*_LINE, "and then 25"), (*_RAISED, "8")])
        self.assertEqual(text.splitlines(), ["we saw 150^7", "and then 25^8"])

    def test_scaled_and_turned_text(self):
        parts = [(*_LINE, "all 150"), (*_RAISED, "7"), (*_LINE, " patients")]
        tenth = [(font, size / 10, rise / 10, text) for font, size, rise, text in parts]
        self.assertEqual(_read(tenth, matrix=(10, 0, 0, 10, -540, -6300)), "all 150^7 patients")
        self.assertEqual(_read(parts, matrix=(0, 1, -1, 0, 900, 100)), "all 150^7 patients")

    def test_the_end_of_a_line_above_smaller_text(self):
        """The next line is no lower half of a fraction."""
        for size, below, gap, parts, expected in (
            (12, 9, 12, [(0, "at 10"), (1, "-8")], "at 10^-8"),
            (10, 8, 11, [(0, "at 10"), (1, "8")], "at 10^8"),
            (12, 9, 13, [(0, "we saw 150"), (1, "7")], "we saw 150^7"),
        ):
            with self.subTest(expected):
                line = [
                    ("Times-Roman", 0.7 * size if up else size, 0.36 * size if up else 0, text) for up, text in parts
                ]
                text = _read(line, [("Times-Roman", below, 20 - gap, "and the next line is smaller")])
                self.assertEqual(text.splitlines(), [expected, "and the next line is smaller"])


class UnchangedTextTests(unittest.TestCase):
    """A mark in the wrong place is as bad as a missing one."""

    def _assert_unchanged(self, *lines: list[tuple], **options) -> str:
        import pypdfium2 as pdfium

        path = _typeset(*lines, **options)
        with pdfium.PdfDocument(str(path)) as document:
            before = document[0].get_textpage().get_text_range().strip()
        self.assertEqual(extract_pdf_text(path), f"[Page 1]\n{before}")
        return before

    def test_a_number_on_the_line(self):
        self.assertEqual(self._assert_unchanged([(*_LINE, "at 108 mbar")]), "at 108 mbar")

    def test_other_raised_and_lowered_text(self):
        lowered = ("Times-Roman", 7, -2)
        for name, parts in {
            "reference after a word": [(*_LINE, "10 cells"), (*_RAISED, "12"), (*_LINE, " were")],
            "ordinal": [(*_LINE, "the 1"), (*_RAISED, "st"), (*_LINE, " of 10")],
            "tenth": [(*_LINE, "the 10"), (*_RAISED, "th"), (*_LINE, " of May")],
            "formula": [(*_LINE, "10 H"), (*lowered, "2"), (*_LINE, "O")],
            "index": [(*_LINE, "x10"), (*lowered, "2"), (*_LINE, " is")],
            "unit": [(*_LINE, "5 cm"), (*_RAISED, "2"), (*_LINE, " of 3 m"), (*_RAISED, "2"), (*_LINE, " film")],
            "name": [(*_LINE, "the PM10"), (*_RAISED, "3"), (*_LINE, " value")],
            "name with a decimal": [(*_LINE, "the PM2.5"), (*_RAISED, "3"), (*_LINE, " value")],
            "lowered number": [(*_LINE, "SO"), (*lowered, "4"), (*_RAISED, "2"), (*_LINE, " ions")],
            "next word's own number": [(*_LINE, "10 "), (*_RAISED, "40"), (*_LINE, "Ca ions")],
            "next word's own number after 25": [(*_LINE, "25 "), (*_RAISED, "40"), (*_LINE, "Ca ions")],
        }.items():
            with self.subTest(name):
                self._assert_unchanged(parts)

    def test_the_next_word_s_number_without_a_space_character(self):
        """Many PDFs only leave a gap between words, as a drawn minus does."""
        import pypdfium2 as pdfium
        from reportlab.pdfgen import canvas

        path = Path(tempfile.mkdtemp()) / "paper.pdf"
        page = canvas.Canvas(str(path))
        for x, y, size, text in ((60, 700, 10, "10"), (74, 703.6, 7, "40"), (81, 700, 10, "Ca ions")):
            page.setFont("Times-Roman", size)
            page.drawString(x, y, text)
        page.save()
        with pdfium.PdfDocument(str(path)) as document:
            before = document[0].get_textpage().get_text_range().strip()
        self.assertEqual(extract_pdf_text(path), f"[Page 1]\n{before}")

    def test_a_fraction_after_the_number(self):
        for number in ("10", "25"):
            with self.subTest(number):
                self._assert_unchanged(
                    [(*_LINE, number), (*_RAISED, "3"), ("Times-Roman", 7, 0, "/4"), (*_LINE, " in")])

    def test_a_fraction_with_a_drawn_line(self):
        for number in ("10", "25"):
            with self.subTest(number):
                # The number is 10 wide, so the "4" is under the "3", 2.5 below the line.
                self._assert_unchanged(
                    [(*_LINE, number), (*_RAISED, "3")],
                    [("Times-Roman", 7, 17.5, "4"), ("Times-Roman", 10, 20, " in")], indent=10)

    def test_a_lost_character_that_is_raised(self):
        """Units need rules of their own, and are not marked yet."""
        self._assert_unchanged(
            [(*_LINE, "10 cm"), (*_SIGN, "\N{MINUS SIGN}"), (*_RAISED, "1"), (*_LINE, " wide")], named="<0002>")

    def test_the_hyphen_of_a_split_word(self):
        """PDFium gives it the code U+0002, like a character it can't name."""
        self._assert_unchanged([(*_LINE, "10 thin mem-")], [(*_LINE, "branes")])

    def test_a_space_without_a_name(self):
        from reportlab.pdfgen import canvas

        path = Path(tempfile.mkdtemp()) / "paper.pdf"
        _typeset(_GROWN_AT)  # registers the font
        page = canvas.Canvas(str(path), pageCompression=0)
        page.setFont("Vera", 10)
        page.drawString(60, 700, "10 thin films")
        page.save()
        data = path.read_bytes()
        self.assertIn(b"<20> <0020>", data)
        path.write_bytes(data.replace(b"<20> <0020>", b"<20> <0002>"))
        self.assertNotIn("�", extract_pdf_text(path))

    def test_identifiers(self):
        lost = ("Vera", 10, 0, "\N{MULTIPLICATION SIGN}")
        for parts in (
            [(*_LINE, "doi:10.1000/ab"), lost, (*_LINE, "10 and on")],
            [(*_LINE, "doi:10.1000/ab-10"), (*_RAISED, "3"), (*_LINE, " and on")],
            [(*_LINE, "doi:10.1000/182"), (*_RAISED, "3"), (*_LINE, " and on")],
            [(*_LINE, "arXiv:2501.01234"), (*_RAISED, "3"), (*_LINE, " and on")],
            [(*_LINE, "arXiv:2501.01234"), lost, (*_LINE, " and on")],
        ):
            with self.subTest(parts[0][-1]):
                self._assert_unchanged(parts, **({"named": "<0002>"} if lost in parts else {}))

    def test_a_page_of_which_nothing_can_be_read(self):
        """With marks it would count as text, and be sent to the model."""
        path = _typeset([("Vera", 10, 0, "\N{MULTIPLICATION SIGN} \N{MINUS SIGN}")], named="<0002>")
        self.assertEqual(extract_pdf_text(path), "")

    def test_a_document_without_any_of_these(self):
        import pypdfium2 as pdfium

        path = _pdf([f"Page {i} has 10 films of 10.5 nm\nand 3 (10%) more-\nover {i}10 others" for i in range(1, 6)])
        with pdfium.PdfDocument(str(path)) as document:
            before = [page.get_textpage().get_text_range().strip() for page in document]
        self.assertEqual(
            extract_pdf_text(path, max_chars=100_000),
            "\n\n".join(f"[Page {i}]\n{text}" for i, text in enumerate(before, 1)))

    def test_text_beyond_the_basic_plane_keeps_its_place(self):
        """PDFium counts such a character twice, which moves what follows."""
        text = _read(
            [("Vera", 10, 0, "\N{MULTIPLICATION SIGN}"), (*_LINE, " is 10"), (*_RAISED, "8"), (*_LINE, " mbar")],
            named="<D835DC00>")
        self.assertEqual(text, "\U0001d400 is 10^8 mbar")


class LostCharacterTests(unittest.TestCase):

    def test_several_in_a_row_get_one_mark(self):
        parts = [(*_LINE, "a "), ("Vera", 10, 0, "\N{MULTIPLICATION SIGN}" * 3), (*_LINE, " b")]
        for named in ("<0002>", "<0000>"):
            with self.subTest(named=named):
                self.assertEqual(_read(parts, named=named), "a � b")

    def test_one_at_the_end_of_the_page(self):
        self.assertEqual(
            _read([(*_LINE, "width 5 "), ("Vera", 10, 0, "\N{MULTIPLICATION SIGN}")], named="<0002>"), "width 5 �")

    def test_a_long_row_does_not_search_the_page_again_for_each(self):
        """20,000 in a row took two minutes, with the lock held for every other upload."""
        import pypdfium2.raw as pdfium_c

        lost = 2_000
        path = _typeset([(*_LINE, "a "), ("Vera", 1, 0, "\N{MULTIPLICATION SIGN}" * lost), (*_LINE, " b")], named="<0002>")
        ask = pdfium_c.FPDFText_GetTextIndexFromCharIndex
        with patch.object(pdfium_c, "FPDFText_GetTextIndexFromCharIndex", side_effect=ask) as asked:
            self.assertEqual(extract_pdf_text(path), "[Page 1]\na � b")
        self.assertLess(asked.call_count, 5 * lost)
