"""Tests for pure/near-pure functions in pdf_extractor.py.

Covers: _find_doi, _find_arxiv_url, _detect_paper_language,
        paper_to_evidence_source.
extract_pdf_text and extract_paper_contribution are excluded because they
require pypdfium2 and a live LLM respectively.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from academic_agent import pdf_extractor
from academic_agent.pdf_extractor import (
    A1_SUMMARY_MAX_CHARS,
    PaperContribution,
    TitleLookup,
    _detect_paper_language,
    _find_arxiv_url,
    _find_doi,
    paper_to_evidence_source,
)


# ---------------------------------------------------------------------------
# _find_doi
# ---------------------------------------------------------------------------

class FindDoiTests(unittest.TestCase):

    def test_bare_doi_in_text(self):
        self.assertEqual(_find_doi("DOI: 10.1038/nature12345"), "10.1038/nature12345")

    def test_doi_in_doi_org_url(self):
        text = "Available at https://doi.org/10.1016/j.cell.2023.01.001"
        self.assertEqual(_find_doi(text), "10.1016/j.cell.2023.01.001")

    def test_doi_trailing_punctuation_stripped(self):
        # Trailing period, comma, or closing bracket should be stripped
        result = _find_doi("See ref [10.1234/abc.xyz].")
        self.assertIsNotNone(result)
        self.assertFalse(result.endswith("]") or result.endswith("."))

    def test_returns_first_doi_when_multiple_present(self):
        text = "Paper A (10.1111/aaa) cites paper B (10.2222/bbb)"
        self.assertEqual(_find_doi(text), "10.1111/aaa")

    def test_returns_none_when_no_doi(self):
        self.assertIsNone(_find_doi("No identifier in this abstract text."))

    def test_doi_with_long_suffix(self):
        doi = "10.1007/s00521-023-08435-7"
        self.assertEqual(_find_doi(f"published at {doi}"), doi)

    def test_case_insensitive(self):
        result = _find_doi("Doi: 10.1234/UPPER.CASE")
        self.assertIsNotNone(result)
        self.assertIn("10.1234/", result)


# ---------------------------------------------------------------------------
# _find_arxiv_url
# ---------------------------------------------------------------------------

class FindArxivUrlTests(unittest.TestCase):

    def test_arxiv_colon_format(self):
        self.assertEqual(
            _find_arxiv_url("See arXiv:1706.03762 for details."),
            "https://arxiv.org/abs/1706.03762",
        )

    def test_arxiv_version_stripped(self):
        result = _find_arxiv_url("arXiv:2301.00234v3")
        self.assertEqual(result, "https://arxiv.org/abs/2301.00234")

    def test_arxiv_org_abs_url(self):
        self.assertEqual(
            _find_arxiv_url("https://arxiv.org/abs/1706.03762"),
            "https://arxiv.org/abs/1706.03762",
        )

    def test_arxiv_org_pdf_url(self):
        self.assertEqual(
            _find_arxiv_url("https://arxiv.org/pdf/2310.12345"),
            "https://arxiv.org/abs/2310.12345",
        )

    def test_case_insensitive(self):
        result = _find_arxiv_url("ARXIV: 1234.56789")
        self.assertEqual(result, "https://arxiv.org/abs/1234.56789")

    def test_five_digit_id(self):
        result = _find_arxiv_url("arXiv:2401.12345")
        self.assertEqual(result, "https://arxiv.org/abs/2401.12345")

    def test_returns_none_when_absent(self):
        self.assertIsNone(_find_arxiv_url("No preprint identifier here."))


# ---------------------------------------------------------------------------
# _detect_paper_language
# ---------------------------------------------------------------------------

class DetectPaperLanguageTests(unittest.TestCase):

    def test_english_text_returns_en(self):
        text = "This paper presents a novel approach to sequence modeling using transformers."
        self.assertEqual(_detect_paper_language(text), "en")

    def test_chinese_text_returns_zh(self):
        # Dense Chinese characters (>12% threshold)
        text = "本文提出了一种基于深度学习的新型序列建模方法，" * 20
        self.assertEqual(_detect_paper_language(text), "zh")

    def test_japanese_text_returns_ja(self):
        # Katakana/Hiragana characters
        text = "このモデルはトランスフォーマーアーキテクチャを使用しています。" * 20
        self.assertEqual(_detect_paper_language(text), "ja")

    def test_korean_text_returns_ko(self):
        text = "이 논문은 새로운 딥러닝 방법을 제안합니다." * 30
        self.assertEqual(_detect_paper_language(text), "ko")

    def test_empty_string_returns_en(self):
        self.assertEqual(_detect_paper_language(""), "en")

    def test_mostly_english_with_few_cjk_returns_en(self):
        # A handful of CJK characters in otherwise English text shouldn't flip to zh
        text = "Abstract: " + "word " * 100 + "（注）"
        self.assertEqual(_detect_paper_language(text), "en")

    def test_arabic_text_returns_ar(self):
        text = "هذا البحث يقترح نهجاً جديداً للتعلم الآلي." * 20
        self.assertEqual(_detect_paper_language(text), "ar")

    def test_russian_text_returns_ru(self):
        text = "Данная работа предлагает новый подход к моделированию." * 20
        self.assertEqual(_detect_paper_language(text), "ru")

    def test_hindi_text_returns_hi_and_has_its_instruction(self):
        text = "यह शोधपत्र मशीन लर्निंग के लिए एक नई विधि प्रस्तुत करता है।" * 20
        self.assertEqual(_detect_paper_language(text), "hi")
        self.assertIn("in Hindi to match the paper", pdf_extractor._LANG_INSTRUCTIONS["hi"])

    def test_an_english_text_that_quotes_hindi_stays_english(self):
        text = "This paper presents a graphene membrane (झिल्ली) for the desalination of seawater at low pressure. " * 20
        self.assertEqual(_detect_paper_language(text), "en")


# ---------------------------------------------------------------------------
# paper_to_evidence_source
# ---------------------------------------------------------------------------

def _make_pc(**kwargs) -> PaperContribution:
    defaults = dict(
        title="Solid Electrolyte Interface Study",
        authors="Kim et al.",
        core_contribution="We demonstrate a novel solid electrolyte with 25 mS/cm conductivity.",
        application_domain="Battery technology",
        key_metrics=["25 mS/cm ionic conductivity", "stable up to 5V"],
        delta_from_prior="Exceeds prior sulfide electrolytes by 3x at room temperature.",
        commercialization_topic="sulfide solid electrolyte for lithium-metal EV batteries",
        search_keywords=["solid electrolyte", "lithium metal", "ionic conductivity"],
        abstract_excerpt="We report a new solid-state electrolyte...",
    )
    defaults.update(kwargs)
    return PaperContribution(**defaults)


def _reachable(_url: str) -> tuple[bool, str]:
    """Stand-in for check_public_url that accepts every locator.

    Injected explicitly rather than left to the default: the real checker
    issues an HTTP request, and a test that quietly reaches doi.org is the
    exact failure mode this suite already got bitten by twice.
    """
    return True, ""


def _unreachable(_url: str) -> tuple[bool, str]:
    return False, "HTTP status 404"


class PaperToEvidenceSourceTests(unittest.TestCase):

    def test_source_id_is_always_A1(self):
        src = paper_to_evidence_source(_make_pc(doi="10.1234/test"), _reachable)
        self.assertEqual(src.source_id, "A1")

    def test_source_type_is_academic_paper(self):
        src = paper_to_evidence_source(_make_pc(doi="10.1234/test"), _reachable)
        self.assertEqual(src.source_type, "academic_paper")

    def test_reachability_does_not_verify_uploaded_document_identity(self):
        src = paper_to_evidence_source(_make_pc(doi="10.1234/test"), _reachable)
        self.assertEqual(src.credibility_tier, "medium")
        self.assertIn("not been independently checked", src.credibility_reason)

    def test_legacy_real_doi_is_not_a_verified_upload_identity(self):
        src = paper_to_evidence_source(_make_pc(doi="10.1038/s41586-023-001"), _reachable)
        self.assertTrue(src.doi.startswith("10.0000/uploaded-"))
        self.assertIsNone(src.url)

    def test_placeholder_doi_stored_but_no_url(self):
        placeholder = "10.0000/uploaded-abc123"
        src = paper_to_evidence_source(_make_pc(doi=placeholder), _reachable)
        self.assertEqual(src.doi, placeholder)
        self.assertTrue(src.url is None or not src.url.startswith("https://doi.org/10.0000"))

    def test_legacy_arxiv_url_is_not_a_verified_upload_identity(self):
        src = paper_to_evidence_source(
            _make_pc(doi=None, url="https://arxiv.org/abs/1706.03762"), _reachable
        )
        self.assertIsNone(src.url)
        self.assertTrue(src.doi.startswith("10.0000/uploaded-"))

    def test_legacy_doi_url_cannot_bypass_upload_identity_boundary(self):
        src = paper_to_evidence_source(
            _make_pc(doi=None, url="https://doi.org/10.1016/j.cell.2024.01.001"), _reachable
        )
        self.assertIsNone(src.url)
        self.assertTrue(src.doi.startswith("10.0000/uploaded-"))

    def test_evidence_summary_combines_contribution_and_delta(self):
        pc = _make_pc(doi="10.1234/test")
        src = paper_to_evidence_source(pc, _reachable)
        self.assertIn("novel solid electrolyte", src.evidence_summary)
        self.assertIn("prior sulfide", src.evidence_summary)

    def test_evidence_summary_includes_extracted_metrics(self):
        """The uploaded paper is the one source whose numbers the writer most
        needs; they were extracted and then never shown to it."""
        src = paper_to_evidence_source(_make_pc(doi="10.1234/test"), _reachable)
        self.assertIn("25 mS/cm ionic conductivity", src.evidence_summary)
        self.assertIn("stable up to 5V", src.evidence_summary)

    def test_long_contribution_cannot_push_out_delta_or_metrics(self):
        """A long contribution used to consume the whole budget, dropping the
        delta after it; only the contribution may be shortened."""
        pc = _make_pc(
            doi="10.1234/test",
            core_contribution="word " * 600,
            delta_from_prior="DELTA-MARKER beats the prior baseline.",
            key_metrics=["METRIC-ONE 25.2%", "METRIC-TWO 3x"],
        )
        summary = paper_to_evidence_source(pc, _reachable).evidence_summary
        self.assertLessEqual(len(summary), A1_SUMMARY_MAX_CHARS)
        self.assertIn("DELTA-MARKER beats the prior baseline.", summary)
        self.assertIn("METRIC-ONE 25.2%", summary)
        self.assertIn("METRIC-TWO 3x", summary)
        self.assertIn("…", summary)

    def test_evidence_summary_capped_like_an_abstract_source(self):
        pc = _make_pc(doi="10.1234/test", core_contribution="A" * 3000,
                      delta_from_prior="B" * 3000, key_metrics=["C" * 3000] * 20)
        src = paper_to_evidence_source(pc, _reachable)
        self.assertLessEqual(len(src.evidence_summary), A1_SUMMARY_MAX_CHARS)

    def test_metrics_are_kept_or_dropped_whole_never_cut(self):
        """A number cut mid-token ("25.2% vs 2") reads as a different claim."""
        metrics = [f"metric {i}: {i}.5% gain over baseline" + "x" * 40 for i in range(40)]
        pc = _make_pc(doi="10.1234/test", key_metrics=metrics)
        summary = paper_to_evidence_source(pc, _reachable).evidence_summary
        kept = [m for m in metrics if m in summary]
        self.assertTrue(kept)
        self.assertLess(len(kept), len(metrics))
        self.assertIn(f"+{len(metrics) - len(kept)} more", summary)
        # Every metric in the summary appears in full, in its original order.
        self.assertEqual(kept, metrics[:len(kept)])

    def test_cjk_sentence_end_is_not_followed_by_a_latin_period(self):
        pc = _make_pc(doi="10.1234/test",
                      core_contribution="本文提出一种卤化物固态电解质，并在室温下保持界面稳定。")
        summary = paper_to_evidence_source(pc, _reachable).evidence_summary
        self.assertIn("界面稳定。 ", summary)
        self.assertNotIn("。.", summary)

    def test_blank_metrics_add_nothing(self):
        pc = _make_pc(doi="10.1234/test", key_metrics=["", "   "])
        summary = paper_to_evidence_source(pc, _reachable).evidence_summary
        self.assertNotIn("Reported metrics", summary)

    def test_title_used_in_source(self):
        src = paper_to_evidence_source(_make_pc(doi="10.1234/test"), _reachable)
        self.assertEqual(src.title, "Solid Electrolyte Interface Study")


class PaperLocatorVerificationTests(unittest.TestCase):
    """Old extraction locators must not bypass the new identity boundary.

    These replace the old resolver-fallback assertions deliberately: even a
    successful HTTP check cannot justify attaching a citation to this upload.
    """

    def test_unresolvable_doi_is_dropped_rather_than_cited(self):
        """The bad identifier must not survive into the report. It degrades
        to the synthetic upload id, which EvidenceSource requires (a source
        with neither URL nor DOI fails model validation) and which nothing
        mistakes for a registered DOI."""
        src = paper_to_evidence_source(_make_pc(doi="10.1234/hallucinated"), _unreachable)
        self.assertIsNone(src.url)
        self.assertNotEqual(src.doi, "10.1234/hallucinated")
        self.assertTrue(src.doi.startswith("10.0000/uploaded-"))

    def test_unresolvable_locator_downgrades_credibility(self):
        """"high" asserts a reader can go and check it — without a working
        locator that claim is not the pipeline's to make."""
        src = paper_to_evidence_source(_make_pc(doi="10.1234/hallucinated"), _unreachable)
        self.assertEqual(src.credibility_tier, "medium")
        self.assertIn("not been independently checked", src.credibility_reason)

    def test_dead_legacy_url_does_not_trigger_candidate_doi_resolution(self):
        """Neither URL reachability nor a successful resolver grants identity."""
        checks = []

        def only_doi_org_resolves(url: str) -> tuple[bool, str]:
            checks.append(url)
            return (True, "") if url.startswith("https://doi.org/") else (False, "HTTP status 404")

        src = paper_to_evidence_source(
            _make_pc(doi="10.1038/s41586-023-001", url="https://publisher.example/dead"),
            only_doi_org_resolves,
        )
        self.assertTrue(src.doi.startswith("10.0000/uploaded-"))
        self.assertIsNone(src.url)
        self.assertEqual(src.credibility_tier, "medium")
        self.assertIn("not been independently checked", src.credibility_reason)
        self.assertEqual(checks, [])

    def test_unreachable_arxiv_url_leaves_no_real_locator(self):
        src = paper_to_evidence_source(
            _make_pc(doi=None, url="https://arxiv.org/abs/9999.99999"), _unreachable
        )
        self.assertIsNone(src.url)
        self.assertTrue(src.doi.startswith("10.0000/uploaded-"))
        self.assertEqual(src.credibility_tier, "medium")

    def test_placeholder_fallback_is_stable_for_the_same_paper(self):
        """Dedup and citation tracking key off this id, so two uploads of
        the same paper must not become two different sources."""
        first = paper_to_evidence_source(_make_pc(doi="10.1234/nope"), _unreachable)
        second = paper_to_evidence_source(_make_pc(doi="10.1234/nope"), _unreachable)
        self.assertEqual(first.doi, second.doi)

    def test_placeholder_doi_never_triggers_a_network_check(self):
        """Nothing to resolve, so nothing should be looked up — and the
        paper still keeps its placeholder id for dedup/citation tracking."""
        checks = []

        def recording(url: str) -> tuple[bool, str]:
            checks.append(url)
            return True, ""

        src = paper_to_evidence_source(_make_pc(doi="10.0000/uploaded-abc123"), recording)
        self.assertEqual(checks, [])
        self.assertEqual(src.doi, "10.0000/uploaded-abc123")
        self.assertEqual(src.credibility_tier, "medium")

    def test_paper_is_kept_even_when_no_locator_verifies(self):
        """The upload is still the researcher's own primary source — it is
        the citation claim that degrades, not the evidence itself."""
        src = paper_to_evidence_source(_make_pc(doi="10.1234/nope"), _unreachable)
        self.assertEqual(src.source_id, "A1")
        self.assertEqual(src.title, "Solid Electrolyte Interface Study")
        self.assertIn("novel solid electrolyte", src.evidence_summary)


# ---------------------------------------------------------------------------
# _arxiv_title_lookup — a public record found by title, offered as a candidate
# ---------------------------------------------------------------------------

_TITLE = ("Influence of Electrode Thickness and Electrolyte Composition on SEI Formation "
          "and Cycle Stability in Binder-Free Hard Carbon Anodes for Na-Ion Batteries")


def _feed(*entries: tuple[str, str, str]) -> bytes:
    """An arXiv Atom feed of (id, title, first author) entries."""
    body = "".join(
        f"<entry><id>http://arxiv.org/abs/{arxiv_id}</id><title>{title}</title>"
        f"<author><name>{author}</name></author></entry>"
        for arxiv_id, title, author in entries)
    return ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom">'
            f"<title>arXiv Query</title>{body}</feed>").encode()


class ArxivTitleLookupTests(unittest.TestCase):
    """Exact title, confirmed by author, and never more than a candidate."""

    def _lookup(self, feed, title=_TITLE, authors="Tien-Nguyen-Khoi Trinh, Adrian Beda"):
        with patch.object(pdf_extractor, "_fetch_arxiv_feed", return_value=feed) as fetch:
            result = pdf_extractor._arxiv_title_lookup(title, authors)
        return result, fetch

    def test_the_paper_arxiv_serves_without_a_stamp_is_found_by_its_title(self):
        # The real feed wraps long titles over lines; normalisation must not care.
        wrapped = _TITLE.replace(" and Cycle", "\n  and Cycle")
        result, fetch = self._lookup(_feed(("2610.06253v1", wrapped, "Tien-Nguyen-Khoi Trinh")))
        self.assertEqual(result, TitleLookup("matched", "https://arxiv.org/abs/2610.06253"))
        self.assertEqual(fetch.call_args.args[0], f'ti:"{_TITLE}"')
        self.assertEqual(fetch.call_args.kwargs["timeout"], pdf_extractor._ARXIV_LOOKUP_TIMEOUT_SECONDS)

    def test_a_record_with_a_different_title_is_not_a_match(self):
        result, _ = self._lookup(_feed(("2610.06253v1", _TITLE + " Revisited", "Tien-Nguyen-Khoi Trinh")))
        self.assertEqual(result, TitleLookup("no_match"))

    def test_the_same_title_by_other_authors_is_not_a_match(self):
        result, _ = self._lookup(_feed(("2610.06253v1", _TITLE, "Someone Else")))
        self.assertEqual(result, TitleLookup("no_match"))

    def test_without_extracted_authors_a_long_title_is_enough_and_a_short_one_is_not_asked(self):
        result, _ = self._lookup(_feed(("2610.06253v1", _TITLE, "Someone Else")), authors="")
        self.assertEqual(result.outcome, "matched")
        result, fetch = self._lookup(_feed(("2301.00001v1", "Hard Carbon Anodes", "Kim")),
                                     title="Hard Carbon Anodes", authors="")
        self.assertEqual(result, TitleLookup("no_match"))
        fetch.assert_not_called()

    def test_the_matching_entry_is_found_among_others_and_its_version_is_dropped(self):
        result, _ = self._lookup(_feed(("2401.11111v2", "Something About Hard Carbon", "Kim"),
                                       ("2610.06253v3", _TITLE, "T. N. K. Trinh")))
        self.assertEqual(result.url, "https://arxiv.org/abs/2610.06253")

    def test_a_failed_or_unparseable_request_is_unavailable_not_absent(self):
        with patch.object(pdf_extractor, "_fetch_arxiv_feed", side_effect=OSError("timed out")):
            self.assertEqual(pdf_extractor._arxiv_title_lookup(_TITLE, "Trinh"), TitleLookup("unavailable"))
        with patch.object(pdf_extractor, "_fetch_arxiv_feed", return_value=b"<html>rate limited"):
            self.assertEqual(pdf_extractor._arxiv_title_lookup(_TITLE, "Trinh"), TitleLookup("unavailable"))

    def test_quotes_in_a_title_cannot_break_the_phrase_query(self):
        _, fetch = self._lookup(_feed(), title='The "Smart" Grid Problem in Six Words Here')
        query = fetch.call_args.args[0]
        self.assertTrue(query.startswith('ti:"') and query.endswith('"'))
        self.assertEqual(query.count('"'), 2)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Boundaries: the page-scan ceiling, the summary cut, the title and the placeholder
# ---------------------------------------------------------------------------

class PageScanBoundaryTests(unittest.TestCase):
    """_pages_to_scan at the edges of its ceiling and below three pages."""

    def test_documents_up_to_the_ceiling_are_read_in_full(self):
        for n in (0, 1, 2, 3, 7, pdf_extractor._MAX_PAGES_SCANNED):
            with self.subTest(pages=n):
                self.assertEqual(pdf_extractor._pages_to_scan(n), list(range(n)))

    def test_one_page_over_the_ceiling_starts_sampling_and_keeps_head_and_tail(self):
        ceiling = pdf_extractor._MAX_PAGES_SCANNED
        for n in (ceiling + 1, ceiling + 2, 1000, 10000):
            with self.subTest(pages=n):
                pages = pdf_extractor._pages_to_scan(n)
                self.assertEqual(len(pages), ceiling)
                self.assertEqual(pages, sorted(set(pages)))
                self.assertTrue(all(0 <= i < n for i in pages))
                self.assertEqual(pages[:3], [0, 1, 2])
                self.assertEqual(pages[-2:], [n - 2, n - 1])


class ShortenBoundaryTests(unittest.TestCase):

    def test_text_at_or_under_the_limit_is_untouched(self):
        self.assertEqual(pdf_extractor._shorten("", 5), "")
        self.assertEqual(pdf_extractor._shorten("abc", 3), "abc")

    def test_one_character_over_the_limit_is_cut_and_marked(self):
        shortened = pdf_extractor._shorten("abcd", 3)
        self.assertTrue(shortened.endswith("…"))
        self.assertLessEqual(len(shortened), 3)

    def test_the_cut_never_exceeds_the_limit_for_prose_or_cjk(self):
        for text, limit in (("hello world foo", 11), ("hello world foo", 12),
                            ("中文很长的句子" * 10, 20), ("a" * 100, 50)):
            with self.subTest(text=text[:10], limit=limit):
                shortened = pdf_extractor._shorten(text, limit)
                self.assertLessEqual(len(shortened), limit)
                self.assertTrue(shortened.endswith("…"))

    def test_the_placeholder_doi_is_stable_and_defined_even_for_an_empty_title(self):
        self.assertTrue(pdf_extractor._placeholder_doi("").startswith(pdf_extractor._PLACEHOLDER_DOI_PREFIX))
        self.assertEqual(pdf_extractor._placeholder_doi("x"), pdf_extractor._placeholder_doi("x"))
        self.assertNotEqual(pdf_extractor._placeholder_doi("x"), pdf_extractor._placeholder_doi("y"))

    def test_title_normalisation_keeps_only_letters_and_digits(self):
        self.assertEqual(pdf_extractor._normalise_title("!!! ... ---"), "")
        self.assertEqual(pdf_extractor._normalise_title("Na-Ion 2.0:\n β-phase"), "na ion 2 0 phase")
