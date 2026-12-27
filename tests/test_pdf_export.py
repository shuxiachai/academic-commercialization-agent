"""Tests for PDF export.

This module has a history worth guarding: CJK reports once rendered as blank
boxes because the original engine referenced fonts instead of embedding them.
The failure was silent — a perfectly valid PDF came out, just unreadable — so
the tests below assert on the things that made it wrong: which font gets
registered, which characters get normalised, and whether CJK output actually
carries an embedded face (its file size).
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, Paragraph, Spacer, Table, paragraph

from ui.pdf_export import (
    _CID_FONT_MAP,
    _CJK_LINE_END_MARKS,
    _FALLBACK_FONT,
    _TTF_CANDIDATES,
    _UNICODE_FIX,
    _build_styles,
    _cell_widths,
    _drawable,
    _embedded_font_name,
    _generate_pdf,
    _is_embedded_font,
    _make_story_parser,
    _resolve_font,
    decision_card_story,
    markdown_to_story,
)


def _story(md: str) -> list:
    """Render markdown to flowables using a font that is always available."""
    return markdown_to_story(md, _build_styles(_FALLBACK_FONT))


def _texts(story: list) -> list[str]:
    return [f.text for f in story if isinstance(f, Paragraph)]


# ---------------------------------------------------------------------------
# _UNICODE_FIX — the glyphs CJK faces lack
# ---------------------------------------------------------------------------

class UnicodeFixTests(unittest.TestCase):

    def test_subscript_digits_become_plain(self):
        self.assertEqual("CO₂".translate(_UNICODE_FIX), "CO2")

    def test_superscript_digits_become_plain(self):
        self.assertEqual("m³".translate(_UNICODE_FIX), "m3")

    def test_full_subscript_range_mapped(self):
        self.assertEqual("₀₁₂₃₄₅₆₇₈₉".translate(_UNICODE_FIX), "0123456789")

    def test_full_superscript_range_mapped(self):
        self.assertEqual("⁰¹²³⁴⁵⁶⁷⁸⁹".translate(_UNICODE_FIX), "0123456789")

    def test_en_and_em_dashes_become_hyphen(self):
        self.assertEqual("5–10".translate(_UNICODE_FIX), "5-10")
        self.assertEqual("a—b".translate(_UNICODE_FIX), "a-b")

    def test_minus_sign_becomes_hyphen(self):
        self.assertEqual("−40".translate(_UNICODE_FIX), "-40")

    def test_every_mapped_dash_variant(self):
        for ch in "‐‑‒―−–—":
            with self.subTest(char=ch):
                self.assertEqual(ch.translate(_UNICODE_FIX), "-")

    def test_ordinary_text_untouched(self):
        text = "TRL 6/9 — 固态电解质 (25 mS/cm)"
        out = text.translate(_UNICODE_FIX)
        self.assertIn("固态电解质", out)
        self.assertIn("25 mS/cm", out)

    def test_ascii_hyphen_unchanged(self):
        self.assertEqual("well-known".translate(_UNICODE_FIX), "well-known")


# ---------------------------------------------------------------------------
# _resolve_font — the embedded → CID → Helvetica fallback chain
# ---------------------------------------------------------------------------

class ResolveFontTests(unittest.TestCase):

    def test_english_gets_helvetica(self):
        self.assertEqual(_resolve_font("English"), _FALLBACK_FONT)

    def test_unknown_language_gets_helvetica(self):
        self.assertEqual(_resolve_font("Klingon"), _FALLBACK_FONT)

    @patch("ui.pdf_export.Path.is_file", return_value=True)
    @patch("reportlab.pdfbase.ttfonts.TTFont")
    @patch("reportlab.pdfbase.pdfmetrics.registerFont")
    def test_embedded_font_preferred_when_file_exists(self, mock_reg, _mock_ttf, _mock_isfile):
        """TTFont is stubbed as well as is_file.

        Faking only the existence check leaves reportlab trying to parse a
        path that is not there, which raises and sends the chain to the CID
        fallback — passing on a machine that happens to have the font and
        failing everywhere else.
        """
        self.assertTrue(_is_embedded_font(_resolve_font("Simplified Chinese")))
        self.assertTrue(mock_reg.called)

    @patch("ui.pdf_export.Path.is_file", return_value=True)
    @patch("reportlab.pdfbase.pdfmetrics.registerFont")
    def test_first_existing_candidate_wins(self, _mock_reg, _mock_isfile):
        """Registration must stop at the first hit, not walk the whole list."""
        import ui.pdf_export as pdf_export

        with patch("reportlab.pdfbase.ttfonts.TTFont") as mock_ttf:
            _resolve_font("Japanese")
            self.assertEqual(mock_ttf.call_count, 1)
            used_path = mock_ttf.call_args[0][1]
            # Read the table off the module rather than the import binding, so
            # the assertion follows any patched candidate list.
            self.assertEqual(used_path, pdf_export._TTF_CANDIDATES["Japanese"][0])

    @patch("ui.pdf_export.Path.is_file", return_value=False)
    def test_falls_back_to_cid_when_no_ttf_present(self, _mock_isfile):
        """No TrueType on disk → the CID face for that language."""
        self.assertEqual(
            _resolve_font("Simplified Chinese"),
            _CID_FONT_MAP["Simplified Chinese"],
        )

    @patch("ui.pdf_export.Path.is_file", return_value=False)
    @patch("reportlab.pdfbase.cidfonts.UnicodeCIDFont", side_effect=Exception("no cid"))
    def test_falls_back_to_helvetica_when_cid_also_fails(self, _mock_cid, _mock_isfile):
        self.assertEqual(_resolve_font("Korean"), _FALLBACK_FONT)

    @patch("ui.pdf_export.Path.is_file", return_value=True)
    def test_corrupt_ttf_skipped_not_fatal(self, _mock_isfile):
        """A broken font file must not abort the chain."""
        with patch("reportlab.pdfbase.ttfonts.TTFont", side_effect=Exception("corrupt")):
            # Every TTF candidate raises, so it must land on the CID font.
            self.assertEqual(
                _resolve_font("Traditional Chinese"),
                _CID_FONT_MAP["Traditional Chinese"],
            )

    def test_every_cjk_language_has_candidates(self):
        for lang in _CID_FONT_MAP:
            with self.subTest(language=lang):
                self.assertTrue(_TTF_CANDIDATES.get(lang))

    def test_russian_has_dejavu_first_on_linux(self):
        linux = [path for path in _TTF_CANDIDATES["Russian"] if path.startswith("/usr/share/fonts/")]
        self.assertEqual(linux[0], "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

    @patch("ui.pdf_export.Path.is_file", return_value=False)
    def test_russian_without_a_font_file_gets_helvetica(self, _mock_isfile):
        """There is no CID face for Russian, so nothing stands between."""
        self.assertEqual(_resolve_font("Russian"), _FALLBACK_FONT)

    def test_each_font_file_has_a_name_of_its_own(self):
        names = {_embedded_font_name(path) for paths in _TTF_CANDIDATES.values() for path in paths}
        files = {path for paths in _TTF_CANDIDATES.values() for path in paths}
        self.assertEqual(len(names), len(files))
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(_is_embedded_font(name))
        for name in (_FALLBACK_FONT, "Courier", *_CID_FONT_MAP.values()):
            with self.subTest(name=name):
                self.assertFalse(_is_embedded_font(name))

    def test_russian_and_then_chinese_each_keep_their_own_font(self):
        """ReportLab's registry is one for the process and keeps the first font
        under a name: with one shared name, a server that had exported a Russian
        report drew every later Chinese one in the Russian font. The two files
        are ReportLab's own, on every host."""
        import reportlab

        fonts = Path(reportlab.__file__).parent / "fonts"
        files = {"Russian": str(fonts / "Vera.ttf"), "Simplified Chinese": str(fonts / "VeraBd.ttf")}
        with patch.dict("ui.pdf_export._TTF_CANDIDATES", {language: [path] for language, path in files.items()}):
            for language in ("Russian", "Simplified Chinese", "Russian"):
                with self.subTest(language=language):
                    font = pdfmetrics.getFont(_resolve_font(language))
                    self.assertEqual(font.face.filename, files[language])


# ---------------------------------------------------------------------------
# _build_styles
# ---------------------------------------------------------------------------

class BuildStylesTests(unittest.TestCase):

    def test_returns_all_keys_used_by_the_parser(self):
        styles = _build_styles("Helvetica")
        for key in ("font", "H1", "H2", "H3", "Body", "LI", "TH", "TD",
                    "Mono", "BLUE", "GRID", "TH_BG"):
            with self.subTest(key=key):
                self.assertIn(key, styles)

    def test_font_name_propagates_to_paragraph_styles(self):
        styles = _build_styles("EmbeddedCJK")
        self.assertEqual(styles["font"], "EmbeddedCJK")
        self.assertEqual(styles["Body"].fontName, "EmbeddedCJK")
        self.assertEqual(styles["TH"].fontName, "EmbeddedCJK")


# ---------------------------------------------------------------------------
# markdown_to_story — markdown/HTML → flowables
# ---------------------------------------------------------------------------

class StoryStructureTests(unittest.TestCase):

    def test_h1_emits_paragraph_and_rule(self):
        story = _story("# Title")
        self.assertIn("Title", _texts(story))
        self.assertTrue(any(isinstance(f, HRFlowable) for f in story))

    def test_h2_emits_paragraph_and_rule(self):
        story = _story("## Section")
        self.assertIn("Section", _texts(story))
        self.assertTrue(any(isinstance(f, HRFlowable) for f in story))

    def test_h3_has_no_rule(self):
        story = _story("### Sub")
        self.assertIn("Sub", _texts(story))
        self.assertFalse(any(isinstance(f, HRFlowable) for f in story))

    def test_h4_through_h6_keep_text_inline_formatting_and_h3_style(self):
        """Level-four to level-six headings were left out of the PDF body."""
        styles = _build_styles(_FALLBACK_FONT)
        story = markdown_to_story(
            "#### **Level four** *italic* `code` [link](https://example.test)\n\n"
            "##### Level five\n\n"
            "###### Level six\n",
            styles,
        )
        paragraphs = [flowable for flowable in story if isinstance(flowable, Paragraph)]

        self.assertEqual(
            [paragraph.text for paragraph in paragraphs],
            [
                "<b>Level four</b> <i>italic</i> "
                "<font face='Courier' size='8'>code</font> "
                '<a href="https://example.test" color="#1d4ed8">link</a>',
                "Level five",
                "Level six",
            ],
        )
        self.assertTrue(all(paragraph.style is styles["H3"] for paragraph in paragraphs))

    def test_h4_in_list_item_keeps_source_order(self):
        """A level-four heading inside a list item stays in the item, in source order."""
        story = _story("- Intro item\n\n    #### Head in item\n\n    body")

        self.assertEqual(_texts(story), ["• Intro item Head in item <br/>body"])

    def test_h4_in_open_paragraph_keeps_the_paragraph_text(self):
        """A level-four heading inside a paragraph stays in that one body paragraph."""
        styles = _build_styles(_FALLBACK_FONT)
        parser = _make_story_parser(styles)
        parser.feed("<p>para <h4>x</h4></p>")

        self.assertEqual(_texts(parser.story), ["para x"])
        self.assertIs(parser.story[0].style, styles["Body"])

    def test_h4_in_table_cells_stays_in_the_table(self):
        """Level-four headings inside table cells stay in their cells."""
        parser = _make_story_parser(_build_styles(_FALLBACK_FONT))
        parser.feed("<table><tr><th><h4>Head</h4></th><td><h4>Cell</h4></td></tr></table>")

        table = next(flowable for flowable in parser.story if isinstance(flowable, Table))
        self.assertEqual([cell.text for cell in table._cellvalues[0]], ["Head", "Cell"])
        self.assertFalse(any(isinstance(flowable, Paragraph) for flowable in parser.story))

    def test_empty_h5_flushes_safely(self):
        """An empty level-five heading must not create or discard PDF body text."""
        parser = _make_story_parser(_build_styles(_FALLBACK_FONT))
        parser.feed("<h5></h5><p>After empty heading</p>")

        self.assertEqual(_texts(parser.story), ["After empty heading"])

    def test_paragraph_text_preserved(self):
        self.assertIn("Plain body text.", _texts(_story("Plain body text.")))

    def test_list_items_get_bullet_prefix(self):
        texts = _texts(_story("- first\n- second\n"))
        self.assertTrue(any(t.startswith("•") and "first" in t for t in texts))
        self.assertTrue(any(t.startswith("•") and "second" in t for t in texts))

    def test_ordered_list_items_preserve_numbers_and_inline_formatting(self):
        md = (
            "1. **First** item [A1]\n"
            "2. *Second* item with `code()`\n\n"
            "Separate list:\n\n"
            "- bullet one\n"
            "- bullet two\n"
        )
        texts = _texts(_story(md))
        self.assertEqual(
            [t for t in texts if any(w in t for w in ("First", "Second", "bullet"))],
            [
                "1. <b>First</b> item [A1]",
                "2. <i>Second</i> item with <font face='Courier' size='8'>code()</font>",
                "• bullet one",
                "• bullet two",
            ],
        )

    def test_list_directly_under_a_line_of_text_is_a_list(self):
        """A list on the line after a sentence is a list, as the web report shows it (#671)."""
        md = (
            "Market size estimates vary widely across sources, indicating high uncertainty:\n"
            "- ISI Markets estimated one figure.\n"
            "- Grand View Research valued it differently.\n"
            "- A third source disagreed.\n"
            "- A fourth source projected growth.\n"
            "- A fifth source gave a range.\n\n"
            "**Next Steps:**\n"
            "1. Conduct a review.\n"
            "2. Build a pilot.\n"
        )
        self.assertEqual(
            _texts(_story(md)),
            [
                "Market size estimates vary widely across sources, indicating high uncertainty:",
                "• ISI Markets estimated one figure.",
                "• Grand View Research valued it differently.",
                "• A third source disagreed.",
                "• A fourth source projected growth.",
                "• A fifth source gave a range.",
                "<b>Next Steps:</b>",
                "1. Conduct a review.",
                "2. Build a pilot.",
            ],
        )

    def test_other_shapes_are_unchanged_by_lists_under_text(self):
        """Only a list directly under paragraph text changes how it is read."""
        from ui.pdf_export import _open_lists_under_text

        unchanged = [
            "Intro:\n\n- after a blank line\n- second\n",
            "- parent\n  - child\n- next\n",
            "- first item\nwraps onto a second line\n- second item\n",
            "| a | b |\n|---|---|\n| 1 | 2 |\n",
            "A sentence - with a dash - in the middle.\n",
            "Prose that ends a line\n2026. was the year it started.\n",
            "Text\n1. only one numbered line\n",
            "Text\n```\n- inside a fence\n```\n",
            "## Heading\n- item\n",
        ]
        for md in unchanged:
            with self.subTest(md=md):
                self.assertEqual(_open_lists_under_text(md), md)

        texts = _texts(_story("- first item\nwraps onto a second line\n- second item\n"))
        self.assertEqual(texts, ["• first item wraps onto a second line", "• second item"])

    def test_loose_ordered_list_items_preserve_numbers(self):
        texts = _texts(_story("1. **First** condition\n\n2. *Second* condition\n"))
        self.assertEqual(
            texts,
            [
                "1. <b>First</b> condition",
                "2. <i>Second</i> condition",
            ],
        )

    def test_gate_shape_nested_lists_preserve_order_and_indent(self):
        md = (
            "1.  **Gate 1: Clinical Target Validation**\n"
            "    - *Action*: Validate clinical population.\n"
            "    - *Analyst-Proposed Criterion*: Demonstrate superiority.\n\n"
            "2.  **Gate 2: IP and Regulatory Pathway Clearance**\n"
            "    - *Action*: Commission FTO analysis.\n"
        )
        styles = _build_styles(_FALLBACK_FONT)
        paragraphs = [f for f in markdown_to_story(md, styles) if isinstance(f, Paragraph)]

        self.assertEqual(
            [p.text for p in paragraphs],
            [
                "1. <b>Gate 1: Clinical Target Validation</b>",
                "• <i>Action</i>: Validate clinical population.",
                "• <i>Analyst-Proposed Criterion</i>: Demonstrate superiority.",
                "2. <b>Gate 2: IP and Regulatory Pathway Clearance</b>",
                "• <i>Action</i>: Commission FTO analysis.",
            ],
        )

        top_indent = styles["LI"].leftIndent
        self.assertEqual(paragraphs[0].style.leftIndent, top_indent)
        self.assertEqual(paragraphs[3].style.leftIndent, top_indent)
        self.assertGreater(paragraphs[1].style.leftIndent, paragraphs[0].style.leftIndent)
        self.assertEqual(paragraphs[2].style.leftIndent, paragraphs[1].style.leftIndent)
        self.assertEqual(paragraphs[4].style.leftIndent, paragraphs[1].style.leftIndent)

    def test_deeper_nested_lists_indent_one_level_per_depth(self):
        md = (
            "1. Level zero\n"
            "    - Level one\n"
            "        - Level two\n"
        )
        paragraphs = [f for f in _story(md) if isinstance(f, Paragraph)]
        self.assertEqual(
            [p.text for p in paragraphs],
            ["1. Level zero", "• Level one", "• Level two"],
        )
        self.assertLess(paragraphs[0].style.leftIndent, paragraphs[1].style.leftIndent)
        self.assertLess(paragraphs[1].style.leftIndent, paragraphs[2].style.leftIndent)

    def test_generated_pdf_preserves_ordered_list_numbers_and_bullets(self):
        import pypdfium2 as pdfium

        md = (
            "1. First numbered condition\n"
            "2. Second numbered condition\n\n"
            "## Other\n\n"
            "- Separate bullet item\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = _generate_pdf(md, Path(tmp))
            doc = pdfium.PdfDocument(path)
            try:
                text = " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
            finally:
                doc.close()
        pos_one = text.index("1. First numbered condition")
        pos_two = text.index("2. Second numbered condition")
        self.assertLess(pos_one, pos_two)
        self.assertIn("• Separate bullet item", text)

    def test_generated_pdf_preserves_h4_through_h6_without_new_bookmarks(self):
        """Text extraction found no level-four to level-six headings in an exported PDF."""
        import pypdfium2 as pdfium

        md = (
            "## Existing section\n\n"
            "Section paragraph.\n\n"
            "### Existing subsection\n\n"
            "Subsection paragraph.\n\n"
            "#### Level four\n\n"
            "Fourth paragraph.\n\n"
            "##### Level five\n\n"
            "Fifth paragraph.\n\n"
            "###### Level six\n\n"
            "Sixth paragraph.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = _generate_pdf(md, Path(tmp))
            self.assertTrue(path.exists())
            doc = pdfium.PdfDocument(path)
            try:
                text = " ".join(
                    doc[index].get_textpage().get_text_range()
                    for index in range(len(doc))
                )
                outline = [bookmark.get_title() for bookmark in doc.get_toc()]
            finally:
                doc.close()

        ordered_text = [
            "Level four",
            "Fourth paragraph.",
            "Level five",
            "Fifth paragraph.",
            "Level six",
            "Sixth paragraph.",
        ]
        positions = [text.index(item) for item in ordered_text]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(outline, ["Existing section"])

    def test_empty_markdown_yields_empty_story(self):
        self.assertEqual(_story(""), [])

    def test_bold_becomes_reportlab_markup(self):
        self.assertTrue(any("<b>" in t for t in _texts(_story("A **bold** word."))))

    def test_italic_becomes_reportlab_markup(self):
        self.assertTrue(any("<i>" in t for t in _texts(_story("An *italic* word."))))

    def test_inline_code_uses_courier(self):
        self.assertTrue(any("Courier" in t for t in _texts(_story("Use `run()` here."))))


class CodeFontTests(unittest.TestCase):
    """Chinese inside backquotes was printed as black boxes: code was always
    set in Courier, which has no Chinese characters (#1328)."""

    REPORT = (
        "# 报告\n\n材料是 `钙钛矿` 薄膜，**`加粗码`** 也在。\n\n- 列表 `晶硅` 一项，达到 `TRL 等级` 要求\n\n"
        "| 项目 | 值 |\n|---|---|\n| 单元 | `碲化镉` |\n\n```\n代码块 = run()\n```\n"
    )

    def _faces(self, markdown: str, body_font: str) -> dict[str, tuple[str, float]]:
        """The face and size each piece of text is drawn in."""
        story = markdown_to_story(markdown, _build_styles(body_font))
        cells = [cell for part in story if isinstance(part, Table) for row in part._cellvalues for cell in row]
        return {frag.text.strip(): (frag.fontName, frag.fontSize)
                for part in [*story, *cells] if isinstance(part, Paragraph) for frag in part.frags}

    def test_code_courier_cannot_set_is_in_the_body_font_at_the_size_of_code(self):
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        faces = self._faces(self.REPORT, "STSong-Light")
        for code in ("钙钛矿", "加粗码", "晶硅", "TRL 等级", "碲化镉", "代码块 = run()"):
            with self.subTest(code=code):
                self.assertEqual(faces[code], ("STSong-Light", 8))

    def test_code_courier_can_set_stays_in_courier_beside_chinese(self):
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        faces = self._faces("调用 `run()` 处理 `钙钛矿`。\n\n```\nx = 5 µm\n```\n", "STSong-Light")
        self.assertEqual(faces["run()"], ("Courier", 8))
        self.assertEqual(faces["x = 5 µm"], ("Courier", 8))
        self.assertEqual(faces["钙钛矿"], ("STSong-Light", 8))

    def test_code_in_an_english_report_is_in_courier(self):
        faces = self._faces("Use `run()` here.\n\n- item `a_b`\n\n| A |\n|---|\n| `c()` |\n\n```\nx = 1\n```\n",
                            _FALLBACK_FONT)
        for code in ("run()", "a_b", "c()", "x = 1"):
            with self.subTest(code=code):
                self.assertEqual(faces[code], ("Courier", 8))

    def test_chinese_code_is_in_the_text_of_the_pdf_where_a_font_is_installed(self):
        if not _is_embedded_font(_resolve_font("Simplified Chinese")):
            self.skipTest("no embedded CJK face on this host")
        with tempfile.TemporaryDirectory() as folder:
            pdf = _generate_pdf(self.REPORT, Path(folder), "Simplified Chinese")
            document = pdfium.PdfDocument(pdf.read_bytes())
            try:
                text = document[0].get_textpage().get_text_range()
            finally:
                document.close()
        for code in ("钙钛矿", "加粗码", "晶硅", "TRL 等级", "碲化镉", "代码块 = run()"):
            with self.subTest(code=code):
                self.assertIn(code, text)


class RussianPdfTests(unittest.TestCase):
    """A Russian report's headings and text were black boxes: Helvetica, the
    font of every language but Chinese, Japanese and Korean, has no Cyrillic
    (#1206)."""

    REPORT = (
        "# Оценка коммерциализации\n\nТвёрдый электролит достигает проводимости ≥ 1 мС/см.\n\n"
        "## Рынок\n\n- Объём рынка растёт\n- Патентный поиск\n\n"
        "| Показатель | Значение |\n|---|---|\n| Готовность | Уровень 4 |\n"
    )

    def test_a_russian_report_embeds_a_font_with_cyrillic_where_one_is_installed(self):
        font_name = _resolve_font("Russian")
        if not _is_embedded_font(font_name):
            self.skipTest("no embedded face with Cyrillic on this host")
        face = pdfmetrics.getFont(font_name).face
        for letter in "ЖжЁёЩщЯя":
            with self.subTest(letter=letter):
                self.assertIn(ord(letter), face.charToGlyph)
        with tempfile.TemporaryDirectory() as folder:
            data = _generate_pdf(self.REPORT, Path(folder), "Russian").read_bytes()
        document = pdfium.PdfDocument(data)
        try:
            text = document[0].get_textpage().get_text_range()
        finally:
            document.close()
        for words in ("Оценка коммерциализации", "Твёрдый электролит", "Рынок", "Патентный поиск", "Готовность"):
            with self.subTest(words=words):
                self.assertIn(words, text)
        # The font file is in the PDF, as a subset under the face's own name.
        name = face.name if isinstance(face.name, bytes) else face.name.encode("ascii")
        self.assertIn(b"/FontFile2", data)
        self.assertRegex(data, rb"/FontName /[A-Z]{6}\+" + re.escape(name))


class StoryEscapingTests(unittest.TestCase):
    """Bare &, < and > must be escaped or reportlab's XML parser rejects them."""

    def test_ampersand_escaped(self):
        self.assertTrue(any("&amp;" in t for t in _texts(_story("R&D spending"))))

    def test_angle_brackets_escaped(self):
        texts = _texts(_story("values 5 < 10 and 20 > 3"))
        joined = " ".join(texts)
        self.assertIn("&lt;", joined)
        self.assertIn("&gt;", joined)

    def test_escaped_text_still_renders_to_pdf(self):
        """The escaping has to survive an actual doc.build(), not just look right."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _generate_pdf("# T\n\nA & B, 5 < 10, x > y\n", Path(tmp))
            self.assertIsNotNone(path)
            self.assertGreater(path.stat().st_size, 0)

    def test_bold_markup_not_double_escaped(self):
        """Inline tags are generated, not user data — they must stay literal."""
        texts = _texts(_story("**strong**"))
        joined = " ".join(texts)
        self.assertIn("<b>", joined)
        self.assertNotIn("&lt;b&gt;", joined)


class StoryTableTests(unittest.TestCase):

    _MD = (
        "| Metric | Value |\n"
        "|---|---|\n"
        "| TRL | 6 |\n"
        "| MRL | 4 |\n"
    )

    def test_table_flowable_emitted(self):
        self.assertTrue(any(isinstance(f, Table) for f in _story(self._MD)))

    def test_table_has_header_plus_data_rows(self):
        table = next(f for f in _story(self._MD) if isinstance(f, Table))
        self.assertEqual(len(table._cellvalues), 3)      # header + 2 rows

    def test_table_cell_content_preserved(self):
        table = next(f for f in _story(self._MD) if isinstance(f, Table))
        flat = [c.text for row in table._cellvalues for c in row]
        self.assertIn("Metric", flat)
        self.assertIn("TRL", flat)
        self.assertIn("6", flat)

    def test_ragged_table_renders_without_error(self):
        """A row with fewer cells than the header must still render.

        Note on what this does and does not prove: reportlab's Table pads
        short rows itself, so the explicit padding in _build_table is
        defensive rather than load-bearing — removing it does not change
        observable behaviour. This test therefore asserts the contract that
        actually matters (jagged input produces a usable PDF) instead of
        asserting an internal detail that the library would satisfy anyway.
        """
        from reportlab.lib.pagesizes import A4
        from reportlab.platypus import SimpleDocTemplate

        html = (
            "<table><tr><th>A</th><th>B</th><th>C</th></tr>"
            "<tr><td>only one</td></tr></table>"
        )
        parser = _make_story_parser(_build_styles(_FALLBACK_FONT))
        parser.feed(html)

        table = next(f for f in parser.story if isinstance(f, Table))
        self.assertEqual(len(table._cellvalues), 2)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "t.pdf"
            SimpleDocTemplate(str(out), pagesize=A4).build(parser.story)
            self.assertGreater(out.stat().st_size, 0)

    def test_table_followed_by_spacer(self):
        story = _story(self._MD)
        idx = next(i for i, f in enumerate(story) if isinstance(f, Table))
        self.assertTrue(any(isinstance(f, Spacer) for f in story[idx:]))


class TableColumnWidthTests(unittest.TestCase):
    """A column gets the width its text needs, not an equal share (#1225)."""

    FULL = 16.5 * cm
    DISCLOSURE = (
        "Three-terminal tandem with a middle contact; low-cost Cz or metallurgical-grade silicon bottom cells; "
        "a modified silicon surface carries the electrons"
    )

    def _table(self, md: str, *, cjk_wrap: bool = False) -> Table:
        story = markdown_to_story(md, _build_styles(_FALLBACK_FONT, cjk_wrap=cjk_wrap))
        return next(f for f in story if isinstance(f, Table))

    def _widths(self, md: str, **kwargs) -> list[float]:
        widths = self._table(md, **kwargs)._colWidths
        self.assertAlmostEqual(sum(widths), self.FULL, places=6)
        return widths

    def _lines(self, md: str, language: str = "English") -> list[list[str]]:
        """The PDF's text read back: for each page, its lines."""
        with tempfile.TemporaryDirectory() as tmp:
            document = pdfium.PdfDocument(str(_generate_pdf(md, Path(tmp), language)))
            pages = [page.get_textpage().get_text_range().splitlines() for page in document]
            document.close()
        return pages

    def test_a_column_of_codes_is_narrower_than_a_third_of_a_sentence(self):
        short_words = (
            "The top cell of the tandem is laid on a cell of silicon, and the light that it lets by is used there; "
            "the two are read out at once and give 29% in air"
        )
        for sentence in (self.DISCLOSURE, short_words):
            self.assertEqual(len(sentence), 150)
            for record in ("R1", "US11756744B1"):
                for rows in (1, 8):
                    with self.subTest(sentence=sentence, record=record, rows=rows):
                        _, disclosure, source = self._widths(
                            "| Record | Disclosure | Source |\n|---|---|---|\n"
                            + f"| {record} | {sentence} | [P6] |\n" * rows
                        )
                        self.assertLess(source, disclosure / 3)

    def test_no_word_of_the_sample_tables_is_broken(self):
        sample = Path(__file__).parent.parent / "examples" / "perovskite-silicon-tandem.md"
        report = sample.read_text(encoding="utf-8")
        words, cells = set(), 0
        for table in (f for f in _story(report) if isinstance(f, Table)):
            for row in table._cellvalues:
                for cell in row:
                    cells += 1
                    words.update(cell.getPlainText().split())
        self.assertGreater(cells, 150)
        self.assertIn("metallurgical-grade", words)
        drawn = {word for page in self._lines(report) for line in page for word in line.split()}
        self.assertEqual(words - drawn, set())

    def test_eight_columns_fit_the_page(self):
        names = ["Record", "Applicant", "Type", "Published", "Jurisdiction", "Classification", "Focus", "Source"]
        row = ["US11756744B1", "King Fahd University", "Patent", "2023-09-12", "US", "H10K 39/15",
               self.DISCLOSURE, "[P6]"]
        md = "".join("| " + " | ".join(cells) + " |\n" for cells in (names, ["---"] * 8, row))
        widths = self._widths(md)
        self.assertGreater(min(widths), 12)
        drawn = {word for page in self._lines(md) for line in page for word in line.split()}
        self.assertEqual({*" ".join(names + row).split()} - drawn, set())

    def test_an_empty_column_is_one_letter_wide_and_still_drawn(self):
        # With only its padding, reportlab raises LayoutError for the whole PDF.
        md = f"| Record | | Disclosure |\n|---|---|---|\n| R1 | | {self.DISCLOSURE} |\n"
        record, empty, disclosure = self._widths(md)
        self.assertAlmostEqual(empty, 8.5 + 12, places=1)
        self.assertLess(record, disclosure)
        drawn = {word for page in self._lines(md) for line in page for word in line.split()}
        self.assertEqual({"Record", "R1", *self.DISCLOSURE.split()} - drawn, set())

    def test_a_table_without_text_keeps_equal_columns(self):
        for width in self._widths("| | |\n|---|---|\n| | |\n"):
            self.assertAlmostEqual(width, self.FULL / 2)

    def test_cells_on_one_line_share_the_rest_equally(self):
        metric, value = self._widths("| Metric | Value |\n|---|---|\n| TRL | 6 |\n")
        longest = [pdfmetrics.stringWidth(word, _FALLBACK_FONT, 8.5) for word in ("Metric", "Value")]
        self.assertAlmostEqual(metric - value, longest[0] - longest[1])

    def test_longest_words_that_do_not_fit_leave_the_others_theirs(self):
        code = "X" * 60
        source, first, second = self._widths(f"| Source | A | B |\n|---|---|---|\n| [P6] | {code} | {code}{code} |\n")
        self.assertAlmostEqual(source, pdfmetrics.stringWidth("Source", _FALLBACK_FONT, 8.5) + 12, places=1)
        self.assertAlmostEqual(first, second)
        # Wherever the long ones stand.
        first, source, second = self._widths(f"| A | Source | B |\n|---|---|---|\n| {code} | [P6] | {code}{code} |\n")
        self.assertAlmostEqual(source, pdfmetrics.stringWidth("Source", _FALLBACK_FONT, 8.5) + 12, places=1)
        self.assertAlmostEqual(first, second)

    def test_one_long_cell_does_not_take_everything(self):
        long, short = self._widths(
            f"| Long | Short |\n|---|---|\n| {'one two ' * 200} | {'one two ' * 8} |\n"
        )
        # 25 times the text gets about 5 times the shared width, not 25 times.
        self.assertGreater(short, self.FULL / 8)
        self.assertGreater(long, 3 * short)

    def test_words_are_measured_in_the_face_and_size_they_are_drawn_in(self):
        for markup, font, size in (
            ("MMMMMMMMMMMM", "Helvetica", 8.5),
            ("**MMMMMMMMMMMM**", "Helvetica-Bold", 8.5),
            ("`MMMMMMMMMMMM`", "Courier", 8),
            ("MMMM**MMMM**`MMMM`", None, None),
        ):
            with self.subTest(markup=markup):
                paragraph = self._table(f"| A | B |\n|---|---|\n| {markup} | x |\n")._cellvalues[1][0]
                if font is None:
                    expected = sum(
                        pdfmetrics.stringWidth("MMMM", face, points)
                        for face, points in (("Helvetica", 8.5), ("Helvetica-Bold", 8.5), ("Courier", 8))
                    )
                else:
                    expected = pdfmetrics.stringWidth("MMMMMMMMMMMM", font, size)
                self.assertAlmostEqual(_cell_widths(paragraph)[0], expected)

    def test_a_piece_ends_where_a_line_may_end(self):
        def longest(markup: str, cjk_wrap: bool) -> float:
            styles = _build_styles(_FALLBACK_FONT, cjk_wrap=cjk_wrap)
            return _cell_widths(Paragraph(markup, styles["TD"]))[0]

        def width(text: str) -> float:
            return pdfmetrics.stringWidth(text, _FALLBACK_FONT, 8.5)

        for cjk_wrap in (False, True):
            with self.subTest(cjk_wrap=cjk_wrap):
                self.assertAlmostEqual(longest("ab abcdef abc", cjk_wrap), width("abcdef"))
                self.assertAlmostEqual(longest("abc<br/>abcd", cjk_wrap), width("abcd"))
                self.assertAlmostEqual(longest("[<b></b><a href='#x'>P6</a>]", cjk_wrap), width("[P6]"))
        # A no-break space holds a Western line together; reportlab's Chinese
        # and Japanese wrapping ends a line at it.
        self.assertAlmostEqual(longest("25\xa0kV", False), width("25\xa0kV"))
        self.assertAlmostEqual(longest("25\xa0kV", True), width("kV"))
        # Between Chinese characters a line may end anywhere, around Latin text too.
        self.assertAlmostEqual(longest("钙钛矿TOPCon电池", True), max(width("TOPCon"), width("钙")))
        self.assertAlmostEqual(longest("钙钛矿电池", False), width("钙钛矿电池"))

    def test_a_chinese_column_can_be_as_narrow_as_its_latin_word(self):
        md = "| 记录 | 披露内容 | 来源 |\n|---|---|---|\n| US11756744B1 | " + "三端叠层电池的中间接触结构" * 10 + " | [P6] |\n"
        record, disclosure, source = self._widths(md, cjk_wrap=True)
        self.assertGreaterEqual(record, pdfmetrics.stringWidth("US11756744B1", _FALLBACK_FONT, 8.5) + 12 - 1e-9)
        self.assertLess(source, disclosure / 3)
        self.assertGreater(disclosure, record)


class StoryUnicodeTests(unittest.TestCase):
    """The normalisation has to happen on the way into the story, not later."""

    def test_subscript_normalised_in_body(self):
        self.assertTrue(any("CO2" in t for t in _texts(_story("Captures CO₂ well."))))

    def test_dash_normalised_in_body(self):
        self.assertTrue(any("5-10" in t for t in _texts(_story("Range 5–10 units."))))

    def test_normalisation_applies_inside_table_cells(self):
        md = "| Gas | Range |\n|---|---|\n| CO₂ | 5–10 |\n"
        table = next(f for f in _story(md) if isinstance(f, Table))
        flat = [c.text for row in table._cellvalues for c in row]
        self.assertIn("CO2", flat)
        self.assertIn("5-10", flat)

    def test_normalisation_applies_inside_list_items(self):
        texts = _texts(_story("- CO₂ at 5–10 bar\n"))
        self.assertTrue(any("CO2" in t and "5-10" in t for t in texts))


class ExponentTests(unittest.TestCase):
    """Digit for digit, "10⁻³ S/cm" was printed as "103 S/cm" in Chinese PDFs
    and "10■3 S/cm" in English ones, and "10⁶" as "106" in all of them."""

    def test_an_exponent_stands_apart_from_its_number(self):
        for text, shown in (("10⁻³ S/cm", "10^-3 S/cm"), ("10⁶", "10^6"), ("10⁺⁵", "10^+5"),
                            ("1.5×10⁻³–10⁻²", "1.5×10^-3-10^-2"), ("SO₄²⁻", "SO4^2-")):
            with self.subTest(text=text):
                self.assertEqual(_drawable(text), shown)

    def test_a_superscript_that_is_no_exponent_of_a_number_reads_as_before(self):
        for text, shown in (("m³", "m3"), ("mA/cm²", "mA/cm2"), ("cm⁻²", "cm-2"), ("Na⁺", "Na+"),
                            ("¹⁴C", "14C"), ("CO₂", "CO2"), ("5 cm² 10", "5 cm2 10"), ("−40", "-40")):
            with self.subTest(text=text):
                self.assertEqual(_drawable(text), shown)

    def test_a_paragraph_a_list_item_and_a_table_cell_keep_it(self):
        story = _story("Above 10⁻³ S/cm.\n\n- Up to 10⁶ cycles\n\n| Value |\n|---|\n| 10⁻⁴ |\n")
        self.assertEqual(_texts(story), ["Above 10^-3 S/cm.", "• Up to 10^6 cycles"])
        table = next(f for f in story if isinstance(f, Table))
        self.assertIn("10^-4", [cell.text for row in table._cellvalues for cell in row])

    def test_the_first_page_s_summary_and_decision_card_keep_it(self):
        summary = {
            "title": "At a glance", "score": "50.0", "unit": "/ 100", "band": "Early", "band_key": "early",
            "readiness": "commercialization readiness", "rows": [("Patent position", "2 / 5", "")],
            "sources": ("Sources", "3 in all"), "context": ("Decision context", "None given", []),
            "brief": [("The report's own summary:", "Conductivity is 10⁻³ S/cm.", True)],
        }
        card = {
            "title": "Decision conclusion", "asked": [], "tone": "defer", "headline": "DEFER", "detail": None,
            "quotes": [("The report says:", "Wait for 10⁶ cycles.")], "items": [], "listed_note": None,
            "where": None, "note": "Quoted.",
        }
        with tempfile.TemporaryDirectory() as folder:
            pdf = _generate_pdf("# R\n\nBody.\n", Path(folder), summary=summary, decision_card=card)
            document = pdfium.PdfDocument(pdf.read_bytes())
            try:
                text = document[0].get_textpage().get_text_range()
            finally:
                document.close()
        self.assertIn("Conductivity is 10^-3 S/cm.", text)
        self.assertIn("Wait for 10^6 cycles.", text)

    def test_the_topic_in_every_page_s_header_keeps_it(self):
        page = {"header": "ACA · Electrolytes above 10⁻³ S/cm, 10⁶ cycles", "page": "Page {page} of {pages}",
                "link_text": "Run", "link": None, "footer": None, "title": "T", "author": "A", "subject": "S"}
        with tempfile.TemporaryDirectory() as folder:
            pdf = _generate_pdf("# R\n\n" + "Body text.\n\n" * 80, Path(folder), page=page)
            document = pdfium.PdfDocument(pdf.read_bytes())
            try:
                texts = [document[i].get_textpage().get_text_range() for i in range(len(document))]
            finally:
                document.close()
        self.assertGreater(len(texts), 1)
        for text in texts:
            self.assertIn("ACA · Electrolytes above 10^-3 S/cm, 10^6 cycles", text)


class BulletTests(unittest.TestCase):
    """WenQuanYi Zen Hei has no "•" and draws nothing for it, so the lists of
    Chinese, Japanese and Korean PDFs had no marks at all."""

    @staticmethod
    def _face(name: str, *, bullet: bool) -> str:
        """ReportLab's own Vera, on every host, with or without its "•"."""
        font = TTFont(name, "Vera.ttf")
        # ReportLab keeps one font per face name, whatever name it is registered under.
        font.face.name = name.encode()
        if not bullet:
            font.face.charToGlyph = {code: glyph for code, glyph in font.face.charToGlyph.items() if code != ord("•")}
        pdfmetrics.registerFont(font)
        return name

    def test_a_face_without_the_bullet_gets_one_it_can_draw(self):
        styles = _build_styles(self._face("TestVeraNoBullet", bullet=False))
        self.assertEqual(_texts(markdown_to_story("- first\n- second\n", styles)), ["· first", "· second"])

    def test_a_face_with_the_bullet_keeps_it(self):
        styles = _build_styles(self._face("TestVera", bullet=True))
        self.assertEqual(_texts(markdown_to_story("- first\n", styles)), ["• first"])

    def test_the_decision_card_s_list_has_a_mark_and_its_numbers_stay(self):
        """The card's "•" comes from decision_verdict.card_text(), not from the report's list."""
        card = {"title": "Decision conclusion", "headline": "DEFER", "tone": "defer", "note": "Quoted.",
                "items": [("•", "Gate: 10⁻⁴ S/cm"), ("1.", "Patent search")]}
        for bullet, mark in ((False, "·"), (True, "•")):
            with self.subTest(face_has_bullet=bullet):
                box = decision_card_story(card, _build_styles(self._face(f"TestVeraCard{bullet}", bullet=bullet)))[1]
                texts = [part.text for part in box._cellvalues[0][0]]
                self.assertIn(f"{mark} Gate: 10^-4 S/cm", texts)
                self.assertIn("1. Patent search", texts)

    def test_the_mark_of_each_language_is_in_its_embedded_face(self):
        for language in ("English", *_TTF_CANDIDATES):
            with self.subTest(language=language):
                font = _resolve_font(language)
                mark = _texts(markdown_to_story("- item\n", _build_styles(font)))[0][0]
                if _is_embedded_font(font):
                    self.assertIn(ord(mark), pdfmetrics.getFont(font).face.charToGlyph)
                else:
                    self.assertEqual(mark, "•")


class EmDashTests(unittest.TestCase):
    """A Chinese "——" was printed as two hyphens although the embedded face
    has "—" (#1289). The face is asked, as _bullet asks it; a face without
    the character, and a built-in or CID face, keep the hyphen."""

    @staticmethod
    def _face(name: str, *, em_dash: bool) -> str:
        """ReportLab's own Vera, on every host, with or without its "—"."""
        font = TTFont(name, "Vera.ttf")
        font.face.name = name.encode()
        if not em_dash:
            font.face.charToGlyph = {code: glyph for code, glyph in font.face.charToGlyph.items() if code != ord("—")}
        pdfmetrics.registerFont(font)
        return name

    def test_a_face_with_the_em_dash_keeps_the_chinese_dash(self):
        styles = _build_styles(self._face("TestVeraEmDash", em_dash=True))
        story = markdown_to_story(
            "证据较为充分——2026年。\n\n- 阶段0——权属筛查\n\n| 记录 |\n|---|\n| 甲——乙 |\n", styles)
        texts = _texts(story)
        self.assertTrue(any("证据较为充分——2026年" in t for t in texts))
        self.assertTrue(any("阶段0——权属筛查" in t for t in texts))
        table = next(f for f in story if isinstance(f, Table))
        self.assertIn("甲——乙", [c.text for row in table._cellvalues for c in row])
        # The other dashes are not part of this issue.
        self.assertEqual(_drawable("20–85 °C, −5", styles["font"]), "20-85 °C, -5")

    def test_a_face_without_the_em_dash_gets_hyphens_and_no_blank(self):
        styles = _build_styles(self._face("TestVeraNoEmDash", em_dash=False))
        texts = _texts(markdown_to_story("证据较为充分——2026年。\n", styles))
        self.assertTrue(any("证据较为充分--2026年" in t for t in texts))

    def test_a_built_in_face_keeps_the_hyphen(self):
        self.assertEqual(_drawable("a——b", _FALLBACK_FONT), "a--b")
        self.assertEqual(_drawable("5–10", _FALLBACK_FONT), "5-10")

    def test_the_card_the_summary_and_the_header_keep_it(self):
        summary = {
            "title": "At a glance", "score": "50.0", "unit": "/ 100", "band": "Early", "band_key": "early",
            "readiness": "commercialization readiness", "rows": [("Patent position", "2 / 5", "")],
            "sources": ("Sources", "3 in all"), "context": ("Decision context", "None given", []),
            "brief": [("The report's own summary:", "Evidence——2026.", True)],
        }
        card = {
            "title": "Decision conclusion", "asked": [], "tone": "defer", "headline": "DEFER", "detail": None,
            "quotes": [("The report says:", "Stage0——screening.")], "items": [], "listed_note": None,
            "where": None, "note": "Quoted.",
        }
        page = {"header": "ACA · Topic——Stage0", "page": "Page {page} of {pages}",
                "link_text": "Run", "link": None, "footer": None, "title": "T", "author": "A", "subject": "S"}
        face = self._face("TestVeraEmDashPdf", em_dash=True)
        with tempfile.TemporaryDirectory() as folder, \
                patch("ui.pdf_export._resolve_font", return_value=face):
            pdf = _generate_pdf("# R\n\nBody——paragraph.\n", Path(folder),
                                summary=summary, decision_card=card, page=page)
            document = pdfium.PdfDocument(pdf.read_bytes())
            try:
                text = document[0].get_textpage().get_text_range()
            finally:
                document.close()
        self.assertIn("Evidence——2026", text)
        self.assertIn("Stage0——screening", text)
        self.assertIn("Topic——Stage0", text)
        self.assertIn("Body——paragraph", text)

    def test_the_image_font_keeps_it_where_installed(self):
        """Where WenQuanYi Zen Hei is installed, a Chinese PDF has "——"."""
        font_name = _resolve_font("Simplified Chinese")
        if not _is_embedded_font(font_name):
            self.skipTest("no embedded CJK face on this host")
        if ord("—") not in pdfmetrics.getFont(font_name).face.charToGlyph:
            self.skipTest("the installed embedded face has no em dash")
        with tempfile.TemporaryDirectory() as folder:
            pdf = _generate_pdf("# 报告\n\n证据较为充分——2026年出现了第一批示范项目。\n",
                                Path(folder), "Simplified Chinese")
            document = pdfium.PdfDocument(pdf.read_bytes())
            try:
                text = document[0].get_textpage().get_text_range()
            finally:
                document.close()
        self.assertIn("证据较为充分——2026年", text)


# ---------------------------------------------------------------------------
# _generate_pdf — end to end
# ---------------------------------------------------------------------------

_REPORT = """# Commercialization Assessment: Solid Electrolyte

## Executive Summary

Conductivity reached 25 mS/cm [A1], a 3x gain over prior work [A2].

## 1. Technology Overview

- Ionic conductivity: 25 mS/cm
- Stable to 5 V

| Dimension | Score |
|---|---|
| TRL | 6 |
| MRL | 4 |

## References

- [A1] Kim et al. https://doi.org/10.1234/test
"""


class LineStartTests(unittest.TestCase):
    """A Chinese or Japanese line does not start with a closing mark (#1226)."""

    #: reportlab's own font and list, so no test here needs a font file or
    #: depends on whether another has made a Chinese PDF before it.
    FONT = "STSong-Light"
    SHIPPED = "".join(mark for mark in paragraph.ALL_CANNOT_START if mark not in "，；：！？》”’")

    def setUp(self):
        pdfmetrics.registerFont(UnicodeCIDFont(self.FONT))
        shipped = patch.object(paragraph, "ALL_CANNOT_START", self.SHIPPED)
        shipped.start()
        self.addCleanup(shipped.stop)

    def _pages(self, name: str, language: str, font: str) -> list:
        report = (Path(__file__).parents[1] / "examples" / name).read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory, \
                patch("ui.pdf_export._resolve_font", return_value=font):
            document = pdfium.PdfDocument(_generate_pdf(report, Path(directory), language).read_bytes())
        self.addCleanup(document.close)
        return list(document)

    def _lines(self, pages: list) -> list[str]:
        return [line for page in pages for line in page.get_textpage().get_text_range().splitlines() if line]

    def test_no_line_of_a_chinese_report_starts_with_a_closing_mark(self):
        pages = self._pages("uhvdc-transmission-zh.md", "Simplified Chinese", self.FONT)
        lines = self._lines(pages)
        self.assertGreater(sum("，" in line for line in lines), 50, "The report was read back")
        self.assertEqual([line for line in lines if line[0] in _CJK_LINE_END_MARKS], [])

    def test_a_mark_kept_at_a_line_end_stays_inside_the_page(self):
        kept = 0
        for page in self._pages("uhvdc-transmission-zh.md", "Simplified Chinese", self.FONT):
            text = page.get_textpage()
            margin = page.get_width() - 2 * cm
            for index in range(text.count_chars()):
                if text.get_text_range(index, 1) in _CJK_LINE_END_MARKS:
                    right = text.get_charbox(index, loose=True)[2]
                    kept += right > margin
                    self.assertLess(right, page.get_width() - 1 * cm)
        self.assertGreater(kept, 0, "At least one mark hangs past the text's own edge")

    def test_an_english_report_breaks_its_lines_as_before(self):
        name = "perovskite-solar-cells-bipv.md"
        before = self._lines(self._pages(name, "English", _FALLBACK_FONT))
        _build_styles(self.FONT, cjk_wrap=True)
        self.assertIn("，", paragraph.ALL_CANNOT_START)
        self.assertEqual(self._lines(self._pages(name, "English", _FALLBACK_FONT)), before)

    def test_the_list_is_extended_once_however_many_pdfs_are_made(self):
        _build_styles(_FALLBACK_FONT)
        self.assertEqual(paragraph.ALL_CANNOT_START, self.SHIPPED, "Not for a report set with spaces")
        for _ in range(3):
            _build_styles(self.FONT, cjk_wrap=True)
        for mark in _CJK_LINE_END_MARKS:
            self.assertEqual(paragraph.ALL_CANNOT_START.count(mark), 1, mark)


class HeadingKeepWithNextTests(unittest.TestCase):
    """A heading was the last thing on a page, with its text on the next.

    The number of one-line paragraphs before the heading moves it down the
    page a line at a time, so some of these layouts put it at the page's foot.
    """

    _LINES = range(28, 48)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _pages(self, md: str) -> list[str]:
        document = pdfium.PdfDocument(str(_generate_pdf(md, self.run_dir)))
        try:
            return [page.get_textpage().get_text_bounded() for page in document]
        finally:
            document.close()

    def _assert_kept(self, block: str, *together: str) -> None:
        """Every string of `together` is on one page, wherever `block` starts."""
        moved = 0
        for count in self._LINES:
            before = "\n\n".join(f"Line {number}." for number in range(count))
            pages = self._pages(f"{before}\n\n{block}\n")
            with self.subTest(lines=count):
                page = next(number for number, text in enumerate(pages) if together[0] in text)
                for text in together[1:]:
                    self.assertIn(text, pages[page])
            moved += page > 0
        # The layouts cover both sides of the page's end, or they show nothing.
        self.assertGreater(moved, 0)
        self.assertLess(moved, len(self._LINES))

    def test_every_level_stays_with_its_paragraph(self):
        for level in range(1, 5):
            with self.subTest(level=level):
                self._assert_kept(f"{'#' * level} Market\n\nFirst words.", "Market", "First words.")

    def test_a_heading_stays_with_the_table_under_it(self):
        table = "| Item | Value |\n|---|---|\n| Alpha | 1 |\n| Beta | 2 |"
        for level in (2, 3):
            with self.subTest(level=level):
                self._assert_kept(f"{'#' * level} Market\n\n{table}", "Market", "Item", "Alpha")

    def test_a_heading_stays_with_the_heading_under_it_and_its_text(self):
        self._assert_kept("## Market\n\n### Rivals\n\nFirst words.", "Market", "Rivals", "First words.")

    def test_a_long_table_under_a_heading_is_still_split_over_pages(self):
        rows = "\n".join(f"| Row {number} | {number} |" for number in range(120))
        pages = self._pages(f"Before.\n\n## Market\n\n| Item | Value |\n|---|---|\n{rows}\n")
        # It starts under its heading, on the page that has room for both.
        self.assertIn("Market", pages[0])
        self.assertIn("Row 0", pages[0])
        self.assertGreater(len([text for text in pages if "Row " in text]), 1)
        self.assertIn("Row 119", pages[-1])

    def test_a_long_paragraph_under_a_heading_starts_on_its_page(self):
        lines = "\n\n".join(f"Line {number}." for number in range(20))
        pages = self._pages(f"{lines}\n\n## Market\n\nFirst words, {'and many more words ' * 300}.\n")
        self.assertIn("Market", pages[0])
        self.assertIn("First words", pages[0])
        self.assertGreater(len(pages), 1)

    def test_a_table_under_a_paragraph_may_still_start_where_the_paragraph_ends(self):
        """Only a heading takes the table with it: any other table is split where it stands."""
        rows = "\n".join(f"| Row {number} | {number} |" for number in range(120))
        pages = self._pages(f"Before.\n\n| Item | Value |\n|---|---|\n{rows}\n")
        self.assertIn("Before.", pages[0])
        self.assertIn("Row 0", pages[0])


class GeneratePdfTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_creates_pdf_file(self):
        path = _generate_pdf(_REPORT, self.run_dir)
        self.assertIsNotNone(path)
        self.assertTrue(path.exists())

    def test_named_commercialization_report_pdf(self):
        path = _generate_pdf(_REPORT, self.run_dir)
        self.assertEqual(path.name, "commercialization_report.pdf")

    def test_output_is_a_real_pdf(self):
        path = _generate_pdf(_REPORT, self.run_dir)
        self.assertEqual(path.read_bytes()[:5], b"%PDF-")

    def test_empty_report_still_produces_a_pdf(self):
        path = _generate_pdf("", self.run_dir)
        self.assertIsNotNone(path)
        self.assertGreater(path.stat().st_size, 0)

    def test_build_failure_propagates_with_its_cause(self):
        """The reason has to survive.

        This used to return None. That was written for the Gradio interface,
        which rendered the PDF during a run and could hide a download button
        when it failed. The only caller now is the report.pdf endpoint, which
        runs because someone asked for the download — nothing is left to hide,
        and swallowing the error made that endpoint's own handler unreachable,
        so every failure surfaced as a bare "PDF rendering produced no file".
        The endpoint now logs the internal cause while returning stable public
        prose rather than reflecting renderer paths or configuration details.
        """
        with patch("ui.pdf_export.markdown_to_story", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError) as caught:
                _generate_pdf(_REPORT, self.run_dir)
        self.assertIn("boom", str(caught.exception))

    def test_unwritable_directory_propagates(self):
        missing = self.run_dir / "does" / "not" / "exist"
        with self.assertRaises(OSError):
            _generate_pdf(_REPORT, missing)

    def test_cjk_pdf_embeds_the_face_when_one_is_installed(self):
        """Size is the observable proof that a CJK face was embedded.

        This is the regression guard for the blank-box bug: a PDF that merely
        references a font is small, and its CJK glyphs render as empty squares
        outside Acrobat. An embedded face costs tens of kilobytes.

        The assertion is conditional because it depends on the host having a
        CJK font at all — GitHub's Linux runners do not, and falling back to a
        CID face there is correct behaviour, not a regression. Asserting the
        size unconditionally made this pass on Windows and fail in CI.
        """
        cjk_report = _REPORT.replace("Solid Electrolyte", "固态电解质") + "\n\n中文正文内容测试。\n"
        en_dir = self.run_dir / "en"
        zh_dir = self.run_dir / "zh"
        en_dir.mkdir()
        zh_dir.mkdir()

        en_pdf = _generate_pdf(_REPORT, en_dir, "English")
        zh_pdf = _generate_pdf(cjk_report, zh_dir, "Simplified Chinese")
        self.assertIsNotNone(en_pdf)
        self.assertIsNotNone(zh_pdf)

        if _is_embedded_font(_resolve_font("Simplified Chinese")):
            self.assertGreater(zh_pdf.stat().st_size, en_pdf.stat().st_size * 3)
        else:
            # No CJK font on this host: the CID fallback still has to produce
            # a real, non-empty PDF.
            self.assertEqual(zh_pdf.read_bytes()[:5], b"%PDF-")
            self.assertGreater(zh_pdf.stat().st_size, 0)

    def test_font_resolution_is_deterministic_per_host(self):
        """Whatever face this host resolves to, it must resolve to it every time."""
        first = _resolve_font("Simplified Chinese")
        self.assertEqual(first, _resolve_font("Simplified Chinese"))
        self.assertTrue(_is_embedded_font(first)
                        or first in {_CID_FONT_MAP["Simplified Chinese"], _FALLBACK_FONT})

    def test_all_cjk_languages_produce_output(self):
        for lang in _CID_FONT_MAP:
            with self.subTest(language=lang):
                d = self.run_dir / lang.replace(" ", "_")
                d.mkdir()
                path = _generate_pdf(f"# 报告\n\n{lang} test 内容\n", d, lang)
                self.assertIsNotNone(path)
                self.assertGreater(path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
