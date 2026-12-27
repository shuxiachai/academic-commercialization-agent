"""Tests for the build-time font check.

The check exists because the failure it guards against is silent:
_resolve_font() degrades to a CID font and then to Helvetica, so an image built
without a font package produces reports that look fine to the pipeline and
render as blank boxes for the reader.

A verifier that cannot fail is worth nothing, so the important test here is the
negative one.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ui.pdf_export as pdf_export  # noqa: E402
from verify_container_fonts import _LANGUAGE_LETTERS, main  # noqa: E402


def _glyphs(*languages: str) -> dict[int, int]:
    """The character map of a face that has the letters of these languages."""
    return {ord(letter): 1 for language in languages for letter in _LANGUAGE_LETTERS[language]}


class ContainerFontCheckTests(unittest.TestCase):

    def test_passes_when_an_embedded_font_with_the_letters_resolves(self):
        """Whatever its name: each font file is registered under its own."""
        with patch.object(pdf_export, "_resolve_font", return_value="AnyName"), \
                patch.object(pdf_export, "_font_glyphs", return_value=_glyphs(*_LANGUAGE_LETTERS)):
            self.assertEqual(main(), 0)

    def test_russian_is_checked(self):
        self.assertIn("Russian", _LANGUAGE_LETTERS)
        self.assertEqual(set(_LANGUAGE_LETTERS), set(pdf_export._TTF_CANDIDATES))

    def test_fails_when_the_russian_font_has_no_cyrillic(self):
        """An embedded face is not enough: a CJK face without Cyrillic, or the
        other way round, prints the same black boxes."""
        cjk_only = _glyphs("Simplified Chinese", "Traditional Chinese", "Japanese", "Korean")
        with patch.object(pdf_export, "_resolve_font", return_value="AnyName"), \
                patch.object(pdf_export, "_font_glyphs", return_value=cjk_only):
            self.assertEqual(main(), 1)

    def test_fails_when_only_russian_has_no_font_file(self):
        """The image before fonts-dejavu-core and its candidates: Russian alone fails."""
        everything = _glyphs(*_LANGUAGE_LETTERS)
        with patch.dict(pdf_export._TTF_CANDIDATES, {"Russian": ["/nonexistent/none.ttf"]}), \
                patch.object(pdf_export, "_font_glyphs",
                             side_effect=lambda name: None if name == pdf_export._FALLBACK_FONT else everything), \
                patch.object(pdf_export, "_resolve_font",
                             side_effect=lambda language: pdf_export._FALLBACK_FONT if language == "Russian" else "AnyName"):
            self.assertEqual(main(), 1)

    def test_fails_when_no_font_file_exists(self):
        """A slim image with no font package installed."""
        missing = {k: ["/nonexistent/none.ttc"] for k in pdf_export._TTF_CANDIDATES}
        with patch.dict(pdf_export._TTF_CANDIDATES, missing, clear=False):
            self.assertEqual(main(), 1)

    def test_cid_fallback_is_still_a_failure(self):
        """CID fonts need the typeface on the reader's machine.

        That assumption does not hold for a PDF generated in a container and
        downloaded by someone else, so resolving to one must not pass.
        """
        with patch.object(pdf_export, "_resolve_font", return_value="STSong-Light"):
            self.assertEqual(main(), 1)

    def test_helvetica_fallback_is_a_failure(self):
        with patch.object(pdf_export, "_resolve_font",
                          return_value=pdf_export._FALLBACK_FONT):
            self.assertEqual(main(), 1)

    def test_resolver_exception_does_not_escape(self):
        """A raising resolver must be reported, not crash the build opaquely."""
        with patch.object(pdf_export, "_resolve_font", side_effect=OSError("boom")):
            self.assertEqual(main(), 1)


if __name__ == "__main__":
    unittest.main()
