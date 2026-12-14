"""Repository deposits and preprints are not graded as reviewed journal work.

Every DOI-bearing OpenAlex record used to be called a "journal record" and,
when recent or cited, graded high. In 95 saved runs that included 15 Zenodo
deposits graded high, one of them a pseudo-scientific "135.5° Phase Lock"
text, plus bioRxiv, OSF and TechRxiv preprints. arXiv was the one preprint
source already graded medium; these rules extend that policy.
"""

from __future__ import annotations

from datetime import date
from unittest import TestCase

from academic_agent.evidence import _canonical_reference_section
from academic_agent.report_display import report_for_display
from academic_agent.source_pipeline import (
    _academic_source,
    _academic_source_from_openalex,
    _academic_source_from_s2,
    _grade_unreviewed,
)

_ACCESSED = date(2026, 7, 17)
_TOPIC = "nanomaterials tumor treatment drug delivery"
_TITLE = "Nanomaterials for tumor treatment and drug delivery"
_ABSTRACT = (
    "This study investigates nanomaterial-based targeted drug delivery for tumor "
    "treatment. The results demonstrate significant efficacy improvements. "
    "Experimental validation confirms the proposed mechanism. " * 3
)
_VENUE = "International Conference on Machine Learning"
_VENUE_NOTE = (
    "Preprint copy (arXiv) of a paper listed at International Conference on Machine Learning: "
    "the linked copy is not the peer-reviewed version; citations: 5. "
    "Check the published version before relying on it."
)


def _work(doi: str, *, cited: int = 0, published: str = "2026-07-01",
          work_type: str = "article", source_type: str | None = "journal",
          source_name: str = "Nature") -> dict:
    inv: dict = {}
    for i, word in enumerate(_ABSTRACT.split()):
        inv.setdefault(word, []).append(i)
    source = {"display_name": source_name}
    if source_type is not None:
        source["type"] = source_type
    return {
        "title": _TITLE, "doi": f"https://doi.org/{doi}", "type": work_type,
        "abstract_inverted_index": inv, "primary_location": {"source": source},
        "publication_date": published, "cited_by_count": cited,
        "topics": [{"id": "T1", "display_name": "Nanomedicine", "score": 0.9}],
    }


def _openalex(work: dict):
    source, reason = _academic_source_from_openalex(work, "A1", _ACCESSED, _TOPIC)
    assert source is not None, reason
    return source


def _s2(*, venue: str = _VENUE, cited: int = 5):
    paper = {
        "title": _TITLE, "abstract": _ABSTRACT,
        "externalIds": {"DOI": "10.48550/arXiv.2401.00001"},
        "publicationVenue": {"name": venue}, "publicationDate": "2024-01-01",
        "citationCount": cited,
    }
    source, reason = _academic_source_from_s2(paper, "A1", _ACCESSED, _TOPIC)
    assert source is not None, reason
    return source


class VenuePreprintTests(TestCase):

    def test_s2_distinguishes_the_linked_preprint_from_its_listed_venue(self):
        """An ICML publisher and an arXiv DOI used to appear to contradict each other."""
        source = _s2()
        self.assertEqual(source.publisher, _VENUE)
        self.assertEqual(source.credibility_tier, "medium")
        self.assertEqual(source.credibility_reason, _VENUE_NOTE)

    def test_s2_without_a_venue_keeps_the_original_preprint_note(self):
        """The index placeholder is not a conference or journal."""
        source = _s2(venue="")
        self.assertEqual(source.publisher, "Semantic Scholar")
        self.assertEqual(source.credibility_tier, "medium")
        self.assertEqual(
            source.credibility_reason,
            "Preprint (arXiv): not peer-reviewed; citations: 5. State "
            "findings as provisional and corroborate with published work.",
        )

    def test_s2_well_cited_venue_preprint_keeps_the_high_tier(self):
        """Explaining the linked version must not change the citation-based cap."""
        source = _s2(cited=40)
        self.assertEqual(source.credibility_tier, "high")
        self.assertEqual(source.credibility_reason, _VENUE_NOTE.replace("citations: 5.", "citations: 40."))

    def test_placeholders_and_preprint_server_names_are_not_venues(self):
        """Server aliases, including either half of bioRxiv/medRxiv, keep the old note."""
        for doi, publisher in (
            ("10.48550/arXiv.2401.00001", ""),
            ("10.48550/arXiv.2401.00001", "   "),
            ("10.48550/arXiv.2401.00001", "Semantic Scholar"),
            ("10.48550/arXiv.2401.00001", "OpenAlex"),
            ("10.48550/arXiv.2401.00001", " semantic scholar "),
            ("10.48550/arXiv.2401.00001", "arXiv (Cornell University)"),
            ("10.48550/arXiv.2401.00001", "ARXIV"),
            ("10.1101/2026.01.01.123", "bioRxiv"),
            ("10.1101/2026.01.01.123", "medRxiv"),
        ):
            with self.subTest(doi=doi, publisher=publisher):
                tier, note = _grade_unreviewed("high", "Original reason.", doi=doi,
                                               publisher=publisher, cited=5, publisher_is_venue=True)
                self.assertEqual(tier, "medium")
                self.assertTrue(note.startswith("Preprint ("), note)
                self.assertIn("not peer-reviewed; citations: 5.", note)

    def test_a_stricter_grade_keeps_its_reason_even_with_a_venue(self):
        """Venue metadata cannot replace a stricter pre-existing assessment."""
        self.assertEqual(
            _grade_unreviewed("low", "Original stricter reason.", doi="10.48550/arXiv.2401.00001",
                              publisher=_VENUE, cited=40, publisher_is_venue=True),
            ("low", "Original stricter reason."),
        )

    def test_the_venue_note_reaches_chinese_and_english_report_readers(self):
        """Translate the note emitted by S2 through the real reference/display seam."""
        for count, formatted in ((5, "5"), (1234, "1,234")):
            source = _s2(cited=count)
            for language in ("Simplified Chinese", "English"):
                with self.subTest(count=count, language=language):
                    saved = _canonical_reference_section(
                        "# Report\n\nEvidence [A1].", {"A1": source}, output_language=language,
                    )
                    shown = report_for_display(saved)
                    if language == "Simplified Chinese":
                        expected = (
                            f"arXiv 上的预印本，该论文另列于 {_VENUE}：所链接的版本不是经同行评审的版本；"
                            f"被引 {formatted} 次。依赖其结论前请核对正式发表的版本。"
                        )
                        self.assertIn("依据：" + expected, shown)
                        self.assertNotIn("Preprint copy", shown)
                    else:
                        self.assertIn("Rationale: " + source.credibility_reason, shown)
                    self.assertIn(str(source.url), shown)


class OpenAlexUnreviewedTests(TestCase):

    def test_openalex_publisher_does_not_enable_the_s2_venue_note(self):
        """Only S2's publicationVenue.name opts into the copy/venue explanation."""
        src = _openalex(_work("10.48550/arXiv.2401.00001", cited=5))
        self.assertEqual(src.credibility_tier, "medium")
        self.assertEqual(
            src.credibility_reason,
            "Preprint (arXiv): not peer-reviewed; citations: 5. State "
            "findings as provisional and corroborate with published work.",
        )

    def test_new_uncited_zenodo_deposit_is_low_not_high(self):
        """The observed failure: recent + 0 citations was read as 'expected'."""
        src = _openalex(_work("10.5281/zenodo.123", source_type="repository",
                              source_name="Zenodo (CERN European Organization for Nuclear Research)"))
        self.assertEqual(src.credibility_tier, "low")
        self.assertIn("Zenodo", src.credibility_reason)
        self.assertIn("no editorial screening or peer review", src.credibility_reason)
        self.assertNotIn("journal record", src.credibility_reason)

    def test_well_cited_deposit_is_capped_at_medium(self):
        src = _openalex(_work("10.5281/zenodo.456", cited=40, source_type="repository",
                              source_name="Zenodo"))
        self.assertEqual(src.credibility_tier, "medium")

    def test_figshare_is_a_deposit_by_doi_even_without_metadata(self):
        src = _openalex(_work("10.6084/m9.figshare.1", source_type=None, source_name="OpenAlex"))
        self.assertEqual(src.credibility_tier, "low")

    def test_dataset_deposits_are_deposits(self):
        """Found in saved runs: a Mendeley Data dataset admitted as a paper."""
        for doi, work_type, name in (
            ("10.17632/rv4xpdm99t.1", "dataset", "Mendeley Data"),
            ("10.9999/unknown.dataset", "dataset", "Some Repository"),
        ):
            with self.subTest(doi=doi):
                src = _openalex(_work(doi, work_type=work_type, source_type="repository",
                                      source_name=name))
                self.assertEqual(src.credibility_tier, "low")
                self.assertIn("repository deposit", src.credibility_reason)

    def test_arxiv_hosted_version_of_a_conference_doi_is_a_preprint(self):
        """Found in saved runs: OpenAlex's primary location is the arXiv text."""
        src = _openalex(_work("10.4230/oasics.icpec.2025.4", work_type="preprint",
                              source_type="repository", source_name="arXiv (Cornell University)"))
        self.assertEqual(src.credibility_tier, "medium")
        self.assertIn("not peer-reviewed", src.credibility_reason)

    def test_biorxiv_preprint_is_medium(self):
        src = _openalex(_work("10.1101/2026.01.01.123", work_type="preprint",
                              source_type="repository", source_name="bioRxiv"))
        self.assertEqual(src.credibility_tier, "medium")
        self.assertIn("not peer-reviewed", src.credibility_reason)

    def test_well_cited_preprint_matches_the_existing_arxiv_rule(self):
        src = _openalex(_work("10.1101/2024.01.01.999", cited=68, published="2024-01-01",
                              work_type="preprint", source_type="repository",
                              source_name="medRxiv"))
        self.assertEqual(src.credibility_tier, "high")
        self.assertIn("not peer-reviewed", src.credibility_reason)

    def test_preprint_type_without_source_metadata(self):
        """TechRxiv/Authorea records carry work type only."""
        src = _openalex(_work("10.36227/techrxiv.1", work_type="preprint", source_type=None,
                              source_name="OpenAlex"))
        self.assertEqual(src.credibility_tier, "medium")

    def test_journal_article_is_unchanged(self):
        src = _openalex(_work("10.1038/s41586-024-0001", cited=25, published="2024-01-01"))
        self.assertEqual(src.credibility_tier, "high")
        self.assertIn("journal record", src.credibility_reason)

    def test_a_stricter_existing_grade_is_kept(self):
        """A predatory-publisher 'low' keeps its own reason."""
        src = _openalex(_work("10.5281/zenodo.789", source_type="repository",
                              source_name="Zenodo", cited=40))
        self.assertEqual(src.credibility_tier, "medium")
        predatory = _openalex(_work("10.5281/zenodo.790", source_type="repository",
                                    source_name="OMICS International", cited=40))
        self.assertEqual(predatory.credibility_tier, "low")
        self.assertIn("predatory", predatory.credibility_reason)

    def test_reason_cannot_trigger_the_zero_citation_backfill_upgrade(self):
        """collect_source_collection upgrades medium sources whose reason says
        "0 citation" once a backfill finds citations; that must not reach here."""
        for work in (
            _work("10.1101/2026.01.01.5", work_type="preprint", source_type="repository",
                  source_name="bioRxiv", published="2020-01-01"),
            _work("10.5281/zenodo.5", source_type="repository", source_name="Zenodo"),
        ):
            with self.subTest(doi=work["doi"]):
                self.assertNotIn("0 citation", _openalex(work).credibility_reason)


class CrossrefUnreviewedTests(TestCase):

    def _crossref(self, doi: str, *, item_type: str = "journal-article", publisher: str = "Test Publisher"):
        item = {
            "DOI": doi, "type": item_type, "title": [_TITLE], "publisher": publisher,
            "abstract": f"<jats:p>{_ABSTRACT}</jats:p>",
            "published": {"date-parts": [[2026, 7, 1]]},
        }

        class StaticCrossref:
            def lookup_doi(self, _doi: str) -> dict | None:
                return item

            def search_title(self, _title: str) -> list[dict]:
                return [item]

        source, reason = _academic_source(
            {"title": _TITLE, "link": f"https://doi.org/{doi}", "snippet": "A snippet."},
            "A1", StaticCrossref(), _ACCESSED, _TOPIC,
        )
        assert source is not None, reason
        return source

    def test_crossref_posted_content_is_a_preprint(self):
        src = self._crossref("10.20944/preprints202601.0001", item_type="posted-content")
        self.assertEqual(src.credibility_tier, "medium")
        self.assertIn("not peer-reviewed", src.credibility_reason)

    def test_crossref_ssrn_registrant_is_not_a_publication_venue(self):
        """Elsevier registers SSRN DOIs; its name does not establish a published version."""
        src = self._crossref("10.2139/ssrn.5238498", item_type="posted-content",
                             publisher="Elsevier BV")
        self.assertEqual(src.credibility_tier, "medium")
        self.assertEqual(
            src.credibility_reason,
            "Preprint (SSRN): not peer-reviewed; citations: 0. State "
            "findings as provisional and corroborate with published work.",
        )
        self.assertNotIn("0 citation", src.credibility_reason)

    def test_crossref_zenodo_doi_is_a_deposit(self):
        src = self._crossref("10.5281/zenodo.42", publisher="Zenodo")
        self.assertEqual(src.credibility_tier, "low")

    def test_crossref_journal_article_is_unchanged(self):
        src = self._crossref("10.1016/j.test.2026.01.001")
        self.assertEqual(src.credibility_tier, "high")
