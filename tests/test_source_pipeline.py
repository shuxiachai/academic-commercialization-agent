"""Offline tests for deterministic source retrieval and metadata validation."""

import json
import re
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

from academic_agent import source_pipeline
from academic_agent.claim_grounding import check_report
from academic_agent.credibility_notes_zh import note_in_chinese
from academic_agent.language import TopicSearchPlan

from academic_agent.source_pipeline import (
    EvidenceSource,
    SearchAudit,
    SourceCollection,
    SourceCollectionError,
    _academic_source,
    _detect_weight_profile,
    _plain_latex,
    _web_source,
    collect_source_collection,
)


_RETINOPATHY_SCREENING_TOPIC = (
    "Artificial intelligence-based retinal image analysis for early diabetic retinopathy screening"
)
_MEDICAL_FINDING_TOPICS = (
    _RETINOPATHY_SCREENING_TOPIC,
    "blood exosome detection for early pancreatic cancer screening",
    "federated learning for multi-hospital medical image segmentation",
    "Applications of large language models in clinical medicine, "
    "including intelligent consultation and assisted diagnosis.",
    "mammography screening with deep learning",
)


class _NullOpenAlex:
    """Stub that returns no results, forcing the Serper+Crossref fallback path."""

    def search(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []

    def search_recent(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []

    def fetch_citation_by_doi(self, doi: str) -> int | None:  # type: ignore[override]
        return None


class _NullS2:
    """Stub that returns no results from Semantic Scholar."""

    def search(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []

    def get_abstract_by_doi(self, doi: str) -> str:
        return ""


class _NullPubMed:
    """Stub that returns no results from PubMed, for offline tests."""

    def search(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []

    def search_mesh(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []

    def get_mesh_terms(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []


class _NullArXiv:
    """Stub that returns no results from arXiv, for offline tests."""

    def search(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []


class _NullLens:
    """Stub that returns no results from Lens.org, for offline tests."""

    api_key: str = ""

    def search(self, *args, **kwargs) -> list:  # type: ignore[override]
        return []


_LONG_ACADEMIC_ABSTRACT = (
    "This peer-reviewed study presents experimental findings on the research topic, "
    "covering the methodology, quantitative results, and implications for commercial "
    "deployment. The work demonstrates significant progress toward practical application "
    "and discusses open challenges in technology transfer."
)

_LONG_PATENT_SNIPPET = (
    "Official patent database record for the claimed invention, verified against the "
    "national registry. Includes independent and dependent claims, priority date, "
    "applicant details, and international classification codes."
)

_LONG_MARKET_SNIPPET = (
    "Independent editorial market report covering commercialization progress and deployment "
    "data, revenue figures, confirmed customer contracts, and competitive dynamics in the "
    "sector. Published by a verified news organization with dedicated industry coverage."
)


def _crossref_record(index: int) -> dict:
    return {
        "DOI": f"10.1234/test-{index}",
        "title": [f"Validated academic result {index}"],
        "abstract": _LONG_ACADEMIC_ABSTRACT,
        "publisher": "Test Journal Publisher",
        "published": {"date-parts": [[2025, 1, index]]},
        "is-referenced-by-count": 5,
    }


class MatchingCrossref:
    def lookup_doi(self, doi: str) -> dict | None:
        try:
            index = int(doi.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            return None
        return _crossref_record(index)

    def search_title(self, title: str) -> list[dict]:
        return []


class MismatchingCrossref:
    def lookup_doi(self, doi: str) -> dict | None:
        return {
            "DOI": doi,
            "title": ["Completely unrelated metadata record"],
            "publisher": "Wrong Publisher",
            "published": {"date-parts": [[2025, 1, 1]]},
        }

    def search_title(self, title: str) -> list[dict]:
        return []


def fake_search(query: str) -> dict:
    if "site:patents" in query or "patent applicant" in query:
        return {
            "organic": [
                {
                    "title": f"Test commercialization patent record {index}",
                    "link": f"https://patents.google.com/patent/US1000000{index}",
                    "snippet": _LONG_PATENT_SNIPPET,
                }
                for index in range(1, 4)
            ]
        }
    if " DOI" in query or "review journal" in query or "efficiency stability" in query:
        return {
            "organic": [
                {
                    "title": f"Validated academic result {index}",
                    "link": f"https://doi.org/10.1234/test-{index}",
                    "snippet": "Peer-reviewed result with supporting context.",
                }
                for index in range(1, 4)
            ]
        }
    return {
        "organic": [
            {
                "title": f"Commercial deployment disclosure {index}",
                "link": f"https://www.reuters.com/technology/test-{index}",
                "snippet": _LONG_MARKET_SNIPPET,
            }
            for index in range(1, 4)
        ]
    }


class SourcePipelineTests(TestCase):
    def test_free_form_native_input_reaches_sources_through_its_alias(self) -> None:
        """Assert the full retrieval seam, not only the planner's field value.

        The old code did search OpenAlex with the synonym, but converted every
        returned work against the longer literal translation. The value was
        generated and sent correctly yet never reached the source collection.
        """
        raw_topic = "我们在做剧本创作相关的大模型，帮我看看价值如何"
        plan = TopicSearchPlan(
            search_topic="large language models for screenplay creation",
            aliases=("LLM assisted screenwriting", "generative AI scriptwriting"),
        )

        abstract = (
            "This study evaluates language-model assistance for screenplay writing, "
            "including author control, narrative coherence, creative workflow design, "
            "and repeated human evaluation of generated scripts in professional practice."
        )

        titles = [
            "LLM Assisted Screenwriting for Narrative Production",
            "Professional Writer Evaluation of LLM Assisted Screenwriting",
            "Narrative Coherence and Author Control in LLM Assisted Screenwriting",
        ]

        def work(index: int) -> dict:
            inverted: dict[str, list[int]] = {}
            for position, word in enumerate(abstract.split()):
                inverted.setdefault(word, []).append(position)
            return {
                "title": titles[index - 1],
                "doi": f"https://doi.org/10.1234/screenwriting-{index}",
                "abstract_inverted_index": inverted,
                "primary_location": {"source": {"display_name": "Creative AI Journal"}},
                "publication_date": "2024-01-01",
                "cited_by_count": 10 + index,
                "topics": [],
            }

        class AliasOnlyOpenAlex(_NullOpenAlex):
            def __init__(self) -> None:
                self.queries: list[str] = []

            def search(self, query: str, *args, **kwargs) -> list:  # type: ignore[override]
                self.queries.append(query)
                if query == "LLM assisted screenwriting":
                    return [work(index) for index in range(1, 4)]
                return []

        openalex = AliasOnlyOpenAlex()
        with patch("academic_agent.language.plan_topic_search", return_value=plan):
            collection = collect_source_collection(
                raw_topic,
                searcher=lambda _query: {"organic": []},
                crossref=MatchingCrossref(),
                openalex=openalex,
                s2=_NullS2(),
                pubmed=_NullPubMed(),
                arxiv=_NullArXiv(),
                lens=_NullLens(),
                url_checker=lambda url: (True, ""),
                minimum_sources=3,
                maximum_sources=3,
                accessed_date=date(2026, 8, 19),
            )

        self.assertEqual(collection.topic, plan.search_topic)
        self.assertEqual(collection.display_topic, raw_topic)
        self.assertEqual(collection.search_aliases, list(plan.aliases))
        self.assertEqual(len(collection.academic_sources), 3)
        self.assertIn(plan.search_topic, openalex.queries)
        self.assertIn(plan.aliases[0], openalex.queries)

    def test_market_relevance_filter_receives_aliases_while_patents_do_not(self) -> None:
        """#1126: market scoring receives plan aliases; patent scoring stays unchanged."""
        from academic_agent import source_pipeline

        raw_topic = "我们在做剧本创作相关的大模型，帮我看看价值如何"
        plan = TopicSearchPlan(
            search_topic="large language models for screenplay creation",
            aliases=("LLM assisted screenwriting", "generative AI scriptwriting"),
        )
        abstract = (
            "This study evaluates language-model assistance for screenplay writing, "
            "including author control, narrative coherence, creative workflow design, "
            "and repeated human evaluation of generated scripts in professional practice."
        )
        titles = [
            "LLM Assisted Screenwriting for Narrative Production",
            "Professional Writer Evaluation of LLM Assisted Screenwriting",
            "Narrative Coherence and Author Control in LLM Assisted Screenwriting",
        ]

        def work(index: int) -> dict:
            inverted: dict[str, list[int]] = {}
            for position, word in enumerate(abstract.split()):
                inverted.setdefault(word, []).append(position)
            return {
                "title": titles[index - 1],
                "doi": f"https://doi.org/10.1234/screenwriting-mkt-{index}",
                "abstract_inverted_index": inverted,
                "primary_location": {"source": {"display_name": "Creative AI Journal"}},
                "publication_date": "2024-01-01",
                "cited_by_count": 10 + index,
                "topics": [],
            }

        class AliasOnlyOpenAlex(_NullOpenAlex):
            def search(self, query: str, *args, **kwargs) -> list:  # type: ignore[override]
                if query == "LLM assisted screenwriting":
                    return [work(index) for index in range(1, 4)]
                return []

        with (
            patch("academic_agent.language.plan_topic_search", return_value=plan),
            patch.object(
                source_pipeline,
                "_filter_by_relevance",
                wraps=source_pipeline._filter_by_relevance,
            ) as filter_mock,
        ):
            collect_source_collection(
                raw_topic,
                searcher=lambda _query: {"organic": []},
                crossref=MatchingCrossref(),
                openalex=AliasOnlyOpenAlex(),
                s2=_NullS2(),
                pubmed=_NullPubMed(),
                arxiv=_NullArXiv(),
                lens=_NullLens(),
                url_checker=lambda url: (True, ""),
                minimum_sources=3,
                maximum_sources=3,
                accessed_date=date(2026, 8, 19),
            )

        market_calls = [
            c for c in filter_mock.call_args_list if c.kwargs.get("min_score") == 2
        ]
        patent_calls = [
            c for c in filter_mock.call_args_list if c.kwargs.get("min_score") == 1
        ]
        self.assertEqual(len(market_calls), 1)
        self.assertEqual(market_calls[0].kwargs.get("aliases"), list(plan.aliases))
        self.assertEqual(len(patent_calls), 1)
        self.assertFalse(patent_calls[0].kwargs.get("aliases"))

    def test_relevance_filter_shortage_triggers_strict_web_recovery(self) -> None:
        """Recover at the seam where the production screenwriting run failed.

        OpenAlex can fill the source budget with papers which mention the core
        technology but belong to another application domain. Before this
        regression, the web fallback saw a full pre-filter list and did not
        run; the final relevance filter then removed every paper and failed
        despite useful alias-led DOI results being available.
        """
        raw_topic = "We are building an LLM for scriptwriting; assess its value"
        plan = TopicSearchPlan(
            search_topic="large language models for scriptwriting",
            aliases=(
                "language model assistance for collaborative creative writing",
                "generative AI for narrative story creation",
            ),
        )

        off_topic_titles = (
            "Large Language Models for Medical Report Classification",
            "Large Language Models for Energy Demand Forecasting",
            "Large Language Models for Protein Sequence Analysis",
        )
        off_topic_abstract = (
            "This paper evaluates foundation models in a specialist scientific "
            "domain, with quantitative benchmarks, controlled experiments, and "
            "detailed error analysis across representative datasets."
        )

        def openalex_work(index: int) -> dict:
            inverted: dict[str, list[int]] = {}
            for position, word in enumerate(off_topic_abstract.split()):
                inverted.setdefault(word, []).append(position)
            return {
                "title": off_topic_titles[index - 1],
                "doi": f"https://doi.org/10.9999/off-topic-{index}",
                "abstract_inverted_index": inverted,
                "primary_location": {
                    "source": {"display_name": "Unrelated Journal"}
                },
                "publication_date": "2024-01-01",
                "cited_by_count": 12,
                "topics": [],
            }

        class MisleadingOpenAlex(_NullOpenAlex):
            def search_recent(self, *args, **kwargs) -> list:  # type: ignore[override]
                return [openalex_work(index) for index in range(1, 4)]

            def search(self, *args, **kwargs) -> list:  # type: ignore[override]
                return [openalex_work(index) for index in range(1, 4)]

        recovered_titles = (
            "Language Model Assistance for Collaborative Creative Writing",
            "Evaluating Language Model Assistance for Collaborative Creative Writing",
            "Author Control in Language Model Assistance for Collaborative Creative Writing",
        )
        recovered_abstract = (
            "This peer-reviewed study examines collaborative creative writing "
            "with language-model assistance, measuring narrative quality, "
            "author control, workflow efficiency, and screenwriter acceptance."
        )

        class RecoveryCrossref:
            def lookup_doi(self, doi: str) -> dict | None:
                try:
                    index = int(doi.rsplit("-", 1)[1])
                    title = recovered_titles[index - 1]
                except (IndexError, ValueError):
                    return None
                return {
                    "DOI": doi,
                    "title": [title],
                    "abstract": recovered_abstract,
                    "publisher": "Journal of Computational Creativity",
                    "published": {"date-parts": [[2025, 1, index]]},
                    "is-referenced-by-count": 7,
                }

            def search_title(self, title: str) -> list[dict]:
                return []

        recovery_queries: list[str] = []

        def recovery_search(query: str) -> dict:
            recovery_queries.append(query)
            if (
                "collaborative creative writing" not in query
                or "DOI journal" not in query
            ):
                return {"organic": []}
            return {
                "organic": [
                    {
                        "title": title,
                        "link": (
                            f"https://doi.org/10.5555/creative-writing-{index}"
                        ),
                        "snippet": recovered_abstract,
                    }
                    for index, title in enumerate(recovered_titles, start=1)
                ]
            }

        with patch("academic_agent.language.plan_topic_search", return_value=plan):
            collection = collect_source_collection(
                raw_topic,
                searcher=recovery_search,
                crossref=RecoveryCrossref(),
                openalex=MisleadingOpenAlex(),
                s2=_NullS2(),
                pubmed=_NullPubMed(),
                arxiv=_NullArXiv(),
                lens=_NullLens(),
                url_checker=lambda url: (True, ""),
                minimum_sources=3,
                maximum_sources=3,
                accessed_date=date(2026, 8, 19),
            )

        self.assertEqual(
            [source.title for source in collection.academic_sources],
            list(recovered_titles),
        )
        self.assertTrue(
            any("collaborative creative writing" in query for query in recovery_queries)
        )
        self.assertTrue(
            any(
                "collaborative creative writing" in query
                for query in collection.academic_queries
            )
        )
        self.assertTrue(
            any(
                audit.accepted_source_ids
                for audit in collection.audit
                if "collaborative creative writing" in audit.query
            )
        )

    def test_unresolved_free_form_input_fails_before_any_retrieval(self) -> None:
        searcher = MagicMock(return_value={"organic": []})
        unresolved = TopicSearchPlan(search_topic="", aliases=(), resolved=False)

        with patch("academic_agent.language.plan_topic_search", return_value=unresolved), \
             self.assertRaisesRegex(SourceCollectionError, "identify an assessable technology") \
             as caught:
            collect_source_collection("帮我看看这个", searcher=searcher)

        searcher.assert_not_called()
        self.assertEqual(caught.exception.diagnostics["stage"], "topic_planning")
        self.assertEqual(caught.exception.diagnostics["input_topic"], "帮我看看这个")

    def test_collection_returns_three_validated_registries(self) -> None:
        collection = collect_source_collection(
            "Test commercialization topic",
            searcher=fake_search,
            crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 6, 30),
        )

        self.assertEqual(
            [source.source_id for source in collection.academic_sources],
            ["A1", "A2", "A3"],
        )
        self.assertEqual(
            [source.source_id for source in collection.patent_sources],
            ["P1", "P2", "P3"],
        )
        self.assertEqual(
            [source.source_id for source in collection.market_sources],
            ["M1", "M2", "M3"],
        )
        self.assertTrue(
            all(source.doi for source in collection.academic_sources)
        )
        inputs = collection.crew_inputs()
        self.assertIn('"source_id":"A1"', inputs["academic_sources_json"])
        self.assertIn("academic_search_queries_json", inputs)

    def test_mismatched_crossref_metadata_blocks_collection(self) -> None:
        with self.assertRaisesRegex(
            SourceCollectionError,
            "academic retrieval produced 0 validated sources",
        ):
            collect_source_collection(
                "Test commercialization topic",
                searcher=fake_search,
                crossref=MismatchingCrossref(),
                openalex=_NullOpenAlex(),
                s2=_NullS2(),
                pubmed=_NullPubMed(),
                arxiv=_NullArXiv(),
                lens=_NullLens(),
                url_checker=lambda url: (True, ""),
                minimum_sources=3,
                maximum_sources=3,
                accessed_date=date(2026, 6, 30),
            )



    def test_a_justia_listing_page_is_not_taken_for_a_patent(self) -> None:
        snippet = ("Patents assigned to the company: III-V photovoltaic multi-junction solar cell, hinge and "
                   "lock mechanism for a roll-out solar array, and other records.")
        listing, reason = _web_source(
            {"title": "Patents Assigned to Azur Space Solar Power GmbH",
             "link": "https://patents.justia.com/assignee/azur-space-solar-power-gmbh", "snippet": snippet},
            "P1", "patent", date(2026, 7, 2), lambda url: (True, ""))
        self.assertIsNone(listing)
        self.assertIn("not a patent record", reason)
        record, _reason = _web_source(
            {"title": "Patent US12470090: Space-based solar power system",
             "link": "https://patents.justia.com/patent/12470090", "snippet": snippet},
            "P1", "patent", date(2026, 7, 2), lambda url: (True, ""))
        self.assertIsNotNone(record)

    def test_market_user_generated_hosts_are_blocked(self) -> None:
        for host in ("www.youtube.com", "www.quora.com", "www.reddit.com"):
            with self.subTest(host=host):
                source, reason = _web_source(
                    {
                        "title": "User generated market claim",
                        "link": f"https://{host}/content/item",
                        "snippet": "A sufficiently long but unverified user-generated market claim.",
                    },
                    "M1",
                    "market",
                    date(2026, 7, 2),
                    lambda url: (True, ""),
                )

                self.assertIsNone(source)
                self.assertIn("blocked or not approved", reason)

    def test_a_rate_limited_market_page_is_kept_with_a_note(self) -> None:
        # EMA answered the link check with HTTP 429 after several requests
        # in a row; a temporary refusal is not a dead link (#1127).
        source, reason = _web_source(
            {
                "title": "Comirnaty EPAR medicine overview",
                "link": "https://www.ema.europa.eu/en/medicines/human/EPAR/comirnaty",
                "snippet": (
                    "European public assessment report for a centrally authorised "
                    "medicine, with its product information and assessment history."
                ),
            },
            "M1",
            "market",
            date(2026, 12, 19),
            lambda url: (False, "HTTP status 429"),
        )

        self.assertEqual(reason, "")
        self.assertIsNotNone(source)
        self.assertTrue(
            source.credibility_reason.endswith(
                "The site limited the rate of requests (HTTP 429) when the "
                "address was checked, so the address was not confirmed."
            ),
            source.credibility_reason,
        )
        chinese = note_in_chinese(source.credibility_reason)
        self.assertIsNotNone(chinese)
        self.assertTrue(chinese.endswith("因此该网址未经确认。"), chinese)

    def test_a_missing_market_page_is_still_dropped(self) -> None:
        source, reason = _web_source(
            {
                "title": "Comirnaty EPAR medicine overview",
                "link": "https://www.ema.europa.eu/en/medicines/human/EPAR/comirnaty",
                "snippet": (
                    "European public assessment report for a centrally authorised "
                    "medicine, with its product information and assessment history."
                ),
            },
            "M1",
            "market",
            date(2026, 12, 19),
            lambda url: (False, "HTTP status 404"),
        )

        self.assertIsNone(source)
        self.assertEqual(
            reason,
            "unreachable URL "
            "https://www.ema.europa.eu/en/medicines/human/EPAR/comirnaty: "
            "HTTP status 404",
        )


    def test_market_sources_receive_type_and_credibility_grades(self) -> None:
        cases = (
            (
                "https://www.reuters.com/technology/example",
                "reputable_news",
                "medium",
            ),
            (
                "https://www.grandviewresearch.com/industry-analysis/example",
                "market_report",
                "medium",
            ),
            (
                "https://www.kingsresearch.com/example-industry/example-market",
                "market_report",
                "medium",
            ),
            (
                "https://www.snsinsider.com/reports/example-market",
                "market_report",
                "medium",
            ),
            (
                "https://energy.gov/news/example",
                "government",
                "high",
            ),
            (
                # An unlisted host's /news/ page reads as news, not as a
                # company page (#1025).
                "https://batteryco.com/news/commercial-deployment",
                "reputable_news",
                "medium",
            ),
        )

        for index, (url, expected_type, expected_tier) in enumerate(cases, start=1):
            with self.subTest(url=url):
                source, reason = _web_source(
                    {
                        "title": f"Approved market source {index}",
                        "link": url,
                        "snippet": "A sufficiently detailed market disclosure or report summary.",
                    },
                    f"M{index}",
                    "market",
                    date(2026, 7, 2),
                    lambda value: (True, ""),
                )

                self.assertEqual(reason, "")
                self.assertIsNotNone(source)
                self.assertEqual(source.source_type, expected_type)
                self.assertEqual(source.credibility_tier, expected_tier)
                self.assertGreaterEqual(len(source.credibility_reason), 10)

    def test_market_snippet_year_is_not_treated_as_publication_metadata(self) -> None:
        source, reason = _web_source(
            {
                "title": "Company commercialization update",
                "link": "https://www.reuters.com/technology/example-update",
                "snippet": (
                    "The company was founded in 2018 and now reports a commercial "
                    "pilot with customers in several industrial markets."
                ),
            },
            "M1",
            "market",
            date(2026, 7, 2),
            lambda _url: (True, ""),
        )
        self.assertEqual(reason, "")
        self.assertIsNone(source.published_date)

    def test_explicit_market_result_date_is_preserved(self) -> None:
        source, reason = _web_source(
            {
                "title": "Company commercialization update",
                "link": "https://www.reuters.com/technology/example-update",
                "date": "Jun 24, 2025",
                "snippet": (
                    "The company reports a commercial pilot with customers in "
                    "several industrial markets and a planned production line."
                ),
            },
            "M1",
            "market",
            date(2026, 7, 2),
            lambda _url: (True, ""),
        )
        self.assertEqual(reason, "")
        self.assertEqual(source.published_date, date(2025, 6, 24))

    def test_old_explicit_market_report_date_triggers_staleness_penalty(self) -> None:
        source, reason = _web_source(
            {
                "title": "Historical market forecast",
                "link": (
                    "https://www.grandviewresearch.com/industry-analysis/"
                    "historical-example"
                ),
                "date": "2020-01-02",
                "snippet": (
                    "The report estimates market demand and supplier activity "
                    "using a documented commercial forecasting methodology."
                ),
            },
            "M1",
            "market",
            date(2026, 7, 2),
            lambda _url: (True, ""),
        )
        self.assertEqual(reason, "")
        self.assertEqual(source.published_date, date(2020, 1, 2))
        self.assertEqual(source.credibility_tier, "low")
        self.assertIn("Stale market data", source.credibility_reason)

    def test_future_explicit_market_date_is_left_unknown(self) -> None:
        source, reason = _web_source(
            {
                "title": "Company commercialization update",
                "link": "https://www.reuters.com/technology/example-update",
                "date": "2030-01-01",
                "snippet": (
                    "The company reports a commercial pilot with customers in "
                    "several industrial markets and a planned production line."
                ),
            },
            "M1",
            "market",
            date(2026, 7, 2),
            lambda _url: (True, ""),
        )
        self.assertEqual(reason, "")
        self.assertIsNone(source.published_date)

    def test_fda_page_is_kept_when_the_checker_answers_404(self) -> None:
        """Seen live: every www.fda.gov address was dropped as HTTP 404 (#1162).

        The host refuses automated requests, so its 404 is the same refusal
        the checker already counts as reachable for 401/403.  Other hosts and
        other answers keep today's behaviour.
        """
        from academic_agent.credibility_notes_zh import note_in_chinese

        result = {
            "title": "FDA approves Breyanzi for relapsed lymphoma",
            "link": "https://www.fda.gov/drugs/news-events-human-drugs/fda-grants-breyanzi",
            "snippet": "The agency approval announcement for the CAR-T therapy.",
        }
        source, reason = _web_source(
            result, "M1", "market", date(2026, 7, 2), lambda _url: (False, "HTTP status 404"),
        )
        self.assertEqual(reason, "")
        self.assertIsNotNone(source)
        self.assertTrue(source.credibility_reason.endswith(
            "This site answers the automated address check with HTTP 404 for every page, "
            "so the address was not confirmed."
        ))
        chinese = note_in_chinese(source.credibility_reason)
        self.assertIsNotNone(chinese)
        self.assertTrue(chinese.endswith("因此该网址未经确认。"))

        for link, answer in (
            ("https://www.accessdata.fda.gov/drugsatfda_docs/example.htm", "HTTP status 404"),
            ("https://www.fda.gov/drugs/news-events-human-drugs/fda-grants-breyanzi", "HTTP status 500"),
        ):
            with self.subTest(link=link, answer=answer):
                source, reason = _web_source(
                    {**result, "link": link}, "M1", "market", date(2026, 7, 2),
                    lambda _url, a=answer: (False, a),
                )
                self.assertIsNone(source)
                self.assertIn("unreachable URL", reason)

    def test_academic_publishers_are_not_reused_as_market_sources(self) -> None:
        source, reason = _web_source(
            {
                "title": "Academic paper reused as market evidence",
                "link": "https://pubs.acs.org/doi/10.1234/example",
                "snippet": "A peer-reviewed abstract is not independent market evidence.",
            },
            "M1",
            "market",
            date(2026, 7, 2),
            lambda url: (True, ""),
        )

        self.assertIsNone(source)
        self.assertIn("blocked or not approved", reason)

    def test_collection_assigns_credibility_and_filters_duplicate_dois(self) -> None:
        def search_with_duplicate_market_result(query: str) -> dict:
            if (
                " DOI" in query
                or "review journal" in query
                or "efficiency stability" in query
                or "site:patents" in query
                or "patent applicant" in query
            ):
                return fake_search(query)
            return {
                "organic": [
                    {
                        "title": "Duplicate academic record presented as market news",
                        "link": "https://pubs.acs.org/doi/10.1234/test-1",
                        "snippet": "Duplicate DOI 10.1234/test-1 from the academic registry.",
                    },
                    *[
                        {
                            "title": f"Independent market report {index}",
                            "link": (
                                "https://www.reuters.com/technology/"
                                f"independent-{index}"
                            ),
                            "snippet": _LONG_MARKET_SNIPPET,
                        }
                        for index in range(1, 4)
                    ],
                ]
            }

        collection = collect_source_collection(
            "Test commercialization topic",
            searcher=search_with_duplicate_market_result,
            crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 7, 2),
        )

        self.assertTrue(
            all(
                source.credibility_tier == "high"
                for source in collection.academic_sources
            )
        )
        self.assertTrue(
            all(
                source.credibility_tier == "medium"
                for source in collection.patent_sources
            )
        )
        self.assertTrue(
            all(
                source.credibility_tier == "medium"
                for source in collection.market_sources
            )
        )
        self.assertTrue(
            all(
                "reuters.com" in str(source.url)
                for source in collection.market_sources
            )
        )
        rejected_reasons = [
            reason
            for audit in collection.audit
            for reason in audit.rejected_reasons
        ]
        self.assertTrue(
            any("duplicates academic DOI" in reason for reason in rejected_reasons)
        )
    def test_patent_family_titles_are_deduplicated(self) -> None:
        def search_with_duplicate_patent_family(query: str) -> dict:
            if "site:patents" in query or "patent applicant" in query:
                # Justia keeps a search title as it is; a Google Patents row
                # would start with its number (#992) and reach the family rule
                # instead of this whole-title check.
                records = (
                    ("Test Commercialization Patent Family Method One", "10000001"),
                    ("test commercialization patent family method one", "10000002"),
                    ("Distinct Test Commercialization Electrolyte Method", "10000003"),
                    ("Distinct Test Commercialization Manufacturing Process", "10000004"),
                )
                return {
                    "organic": [
                        {
                            "title": title,
                            "link": f"https://patents.justia.com/patent/{patent_id}",
                            "snippet": _LONG_PATENT_SNIPPET,
                        }
                        for title, patent_id in records
                    ]
                }
            return fake_search(query)

        collection = collect_source_collection(
            "Test commercialization topic",
            searcher=search_with_duplicate_patent_family,
            crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 7, 2),
        )

        normalized_titles = [
            " ".join(source.title.lower().split())
            for source in collection.patent_sources
        ]
        self.assertEqual(len(normalized_titles), 3)
        self.assertEqual(
            normalized_titles.count(
                "test commercialization patent family method one"
            ),
            1,
        )
        rejected_reasons = [
            reason
            for audit in collection.audit
            for reason in audit.rejected_reasons
        ]
        self.assertTrue(
            any("duplicate patent family title" in reason for reason in rejected_reasons)
        )

    def test_one_invention_under_several_publication_numbers_takes_one_slot(self) -> None:
        family = "{} - Test commercialization patent family treatment method - Google Patents"
        same_office = "{} - Test commercialization relay network method - Google Patents"
        records = [
            (family.format("AU2022387053A1"), "AU2022387053A1"),
            (family.format("EP4429671A1"), "EP4429671A1"),
            (family.format("US20250000881A1"), "US20250000881A1"),
            # One office, one kind, one title: kept apart, as distinct inventions can be.
            (same_office.format("CN120811600B"), "CN120811600B"),
            (same_office.format("CN119766443B"), "CN119766443B"),
        ]

        def search(query: str) -> dict:
            if "site:patents" in query or "patent applicant" in query:
                return {"organic": [
                    {"title": title, "link": f"https://patents.google.com/patent/{number}/en",
                     "snippet": _LONG_PATENT_SNIPPET}
                    for title, number in records
                ]}
            return fake_search(query)

        collection = collect_source_collection(
            "Test commercialization topic",
            searcher=search,
            crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 7, 2),
        )

        self.assertEqual(
            sorted(str(source.url).split("/")[4] for source in collection.patent_sources),
            ["AU2022387053A1", "CN119766443B", "CN120811600B"],
        )
        rejected_reasons = [
            reason for audit in collection.audit for reason in audit.rejected_reasons
        ]
        for number in ("EP4429671A1", "US20250000881A1"):
            self.assertIn(
                f"duplicate patent family (same invention as AU2022387053A1): {family.format(number)}",
                rejected_reasons,
            )

    def test_generic_crossref_title_is_rejected_as_topic_irrelevant(self) -> None:
        item = {
            "DOI": "10.5860/choice.48-2101",
            "title": ["World Resources Institute"],
            "publisher": "American Library Association",
            "published": {"date-parts": [[2010, 12, 1]]},
        }

        class StaticCrossref:
            def lookup_doi(self, doi: str) -> dict | None:
                return item

            def search_title(self, title: str) -> list[dict]:
                return [item]

        source, reason = _academic_source(
            {
                "title": "World Resources Institute",
                "link": "https://doi.org/10.5860/choice.48-2101",
                "snippet": "Direct air capture removes carbon dioxide from ambient air.",
            },
            "A1",
            StaticCrossref(),
            date(2026, 7, 2),
            "Direct air capture for carbon removal",
        )

        self.assertIsNone(source)
        self.assertIn("not relevant to research topic", reason)

    def test_conflicting_snippet_doi_rejects_academic_source(self) -> None:
        item = {
            "DOI": "10.1021/es502887y",
            "title": ["Reducing the Cost of Ca-Based Direct Air Capture of CO2"],
            "publisher": "American Chemical Society",
            "published": {"date-parts": [[2014, 10, 7]]},
        }

        class StaticCrossref:
            def lookup_doi(self, doi: str) -> dict | None:
                return None

            def search_title(self, title: str) -> list[dict]:
                return [item]

        source, reason = _academic_source(
            {
                "title": "Reducing the Cost of Ca-Based Direct Air Capture of CO2",
                "link": "https://pubs.acs.org/doi/abs/10.1021/es502887y",
                "snippet": "A different review is cited as DOI 10.1016/j.ces.2023.119416.",
            },
            "A1",
            StaticCrossref(),
            date(2026, 7, 2),
            "Direct air capture for carbon removal",
        )

        self.assertIsNone(source)
        self.assertIn("different DOI", reason)

    def test_crossref_abstract_is_preferred_over_search_snippet(self) -> None:
        item = {
            "DOI": "10.1234/direct-air-capture",
            "title": ["Direct Air Capture for Carbon Removal"],
            "publisher": "Test Publisher",
            "abstract": "<jats:p>Crossref abstract with validated direct air capture evidence.</jats:p>",
            "published": {"date-parts": [[2025, 1, 1]]},
        }

        class StaticCrossref:
            def lookup_doi(self, doi: str) -> dict | None:
                return item

            def search_title(self, title: str) -> list[dict]:
                return [item]

        source, reason = _academic_source(
            {
                "title": "Direct Air Capture for Carbon Removal",
                "link": "https://doi.org/10.1234/direct-air-capture",
                "snippet": "Search snippet should not replace the registry abstract.",
            },
            "A1",
            StaticCrossref(),
            date(2026, 7, 2),
            "Direct air capture for carbon removal",
        )

        self.assertEqual(reason, "")
        self.assertIsNotNone(source)
        self.assertIn("Crossref abstract", source.credibility_reason)
        self.assertIn("validated direct air capture evidence", source.evidence_summary)
        self.assertNotIn("Search snippet", source.evidence_summary)
        self.assertEqual(source.summary_source, "abstract")

    def test_search_snippet_summary_records_its_source(self) -> None:
        item = {
            "DOI": "10.1234/direct-air-capture",
            "title": ["Direct Air Capture for Carbon Removal"],
            "publisher": "Test Publisher",
            "abstract": "<jats:p>Too short.</jats:p>",
            "published": {"date-parts": [[2025, 1, 1]]},
        }

        class StaticCrossref:
            def lookup_doi(self, doi: str) -> dict | None:
                return item

            def search_title(self, title: str) -> list[dict]:
                return [item]

        source, reason = _academic_source(
            {
                "title": "Direct Air Capture for Carbon Removal",
                "link": "https://doi.org/10.1234/direct-air-capture",
                "snippet": "Direct air capture removes carbon dioxide from ambient air with solid sorbents.",
            },
            "A1",
            StaticCrossref(),
            date(2026, 7, 2),
            "Direct air capture for carbon removal",
        )

        self.assertEqual(reason, "")
        self.assertIsNotNone(source)
        self.assertIn("DOI-consistent search snippet", source.credibility_reason)
        self.assertEqual(source.summary_source, "search_snippet")

    def test_research_institutes_are_allowed_and_pmc_is_academic(self) -> None:
        for index, host in enumerate(("www.iea.org", "www.wri.org"), start=1):
            with self.subTest(host=host):
                source, reason = _web_source(
                    {
                        "title": f"Authoritative direct air capture assessment {index}",
                        "link": f"https://{host}/reports/direct-air-capture",
                        "snippet": "Independent research assessment with sufficient context for validated direct air capture evidence.",
                    },
                    f"M{index}",
                    "market",
                    date(2026, 7, 2),
                    lambda url: (True, ""),
                )
                self.assertEqual(reason, "")
                self.assertEqual(source.source_type, "research_institute")
                self.assertEqual(source.credibility_tier, "high")

        source, reason = _web_source(
            {
                "title": "Academic article mirrored by PMC",
                "link": "https://pmc.ncbi.nlm.nih.gov/articles/PMC8927912",
                "snippet": "Academic article content should not be market evidence.",
            },
            "M3",
            "market",
            date(2026, 7, 2),
            lambda url: (True, ""),
        )
        self.assertIsNone(source)
        self.assertIn("blocked or not approved", reason)

    def test_market_title_duplicate_of_academic_source_is_rejected(self) -> None:
        def search_with_title_duplicate(query: str) -> dict:
            if (
                " DOI" in query
                or "review journal" in query
                or "efficiency stability" in query
                or "site:patents" in query
                or "patent applicant" in query
            ):
                return fake_search(query)
            return {
                "organic": [
                    {
                        "title": "Validated academic result 1 - PMC",
                        "link": "https://pmc.ncbi.nlm.nih.gov/articles/PMC1",
                        "snippet": "The same academic record appears in market search.",
                    },
                    *[
                        {
                            "title": f"Independent market evidence {index}",
                            "link": f"https://www.reuters.com/technology/market-{index}",
                            "snippet": _LONG_MARKET_SNIPPET,
                        }
                        for index in range(1, 4)
                    ],
                ]
            }

        collection = collect_source_collection(
            "Test commercialization topic",
            searcher=search_with_title_duplicate,
            crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 7, 2),
        )

        rejected = [
            reason
            for audit in collection.audit
            for reason in audit.rejected_reasons
        ]
        self.assertTrue(any("duplicates academic title" in reason for reason in rejected))
        self.assertTrue(
            all("reuters.com" in str(source.url) for source in collection.market_sources)
        )

    def _markets(self, searcher) -> "SourceCollection":
        """A full collection from the fake academic answers, with only the market domain varying."""
        return collect_source_collection(
            "Test commercialization topic",
            searcher=searcher,
            crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(),
            s2=_NullS2(),
            pubmed=_NullPubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 7, 2),
        )

    def test_one_usable_market_source_is_kept_and_nothing_is_recorded_as_failed(self) -> None:
        def search_with_one_market_result(query: str) -> dict:
            if "site:patents" in query or "patent applicant" in query:
                return fake_search(query)
            if " DOI" in query or "review journal" in query or "efficiency stability" in query:
                return fake_search(query)
            return {
                "organic": [
                    {
                        "title": "Independent market evidence 1",
                        "link": "https://www.reuters.com/technology/market-1",
                        "snippet": _LONG_MARKET_SNIPPET,
                    }
                ]
            }

        collection = self._markets(search_with_one_market_result)

        self.assertEqual(len(collection.market_sources), 1)
        self.assertEqual(collection.failed_domains, {})
        self.assertTrue(any(audit.domain == "market" for audit in collection.audit))

    def test_no_market_source_is_a_result_not_a_failed_domain(self) -> None:
        def search_without_market_results(query: str) -> dict:
            if "site:patents" in query or "patent applicant" in query:
                return fake_search(query)
            if " DOI" in query or "review journal" in query or "efficiency stability" in query:
                return fake_search(query)
            return {"organic": []}

        collection = self._markets(search_without_market_results)

        self.assertEqual(collection.market_sources, [])
        self.assertEqual(collection.failed_domains, {})

    def test_a_market_search_backend_that_raises_still_names_the_market(self) -> None:
        def search_failing_on_market(query: str) -> dict:
            if "site:patents" in query or "patent applicant" in query:
                return fake_search(query)
            if " DOI" in query or "review journal" in query or "efficiency stability" in query:
                return fake_search(query)
            raise SourceCollectionError("Tavily search failed: HTTP 432")

        collection = self._markets(search_failing_on_market)

        self.assertEqual(collection.market_sources, [])
        self.assertIn("market", collection.failed_domains)

    def test_truncated_doi_snippet_is_rejected_without_crossref_abstract(self) -> None:
        item = {
            "DOI": "10.1021/es502887y",
            "title": ["Reducing the Cost of Ca-Based Direct Air Capture of CO2"],
            "publisher": "American Chemical Society",
            "published": {"date-parts": [[2014, 10, 7]]},
        }

        class StaticCrossref:
            def lookup_doi(self, doi: str) -> dict | None:
                return item

            def search_title(self, title: str) -> list[dict]:
                return [item]

        source, reason = _academic_source(
            {
                "title": "Reducing the Cost of Ca-Based Direct Air Capture of CO2",
                "link": "https://doi.org/10.1021/es502887y",
                "snippet": "Another article is listed as Journal 2024. https://doi.org ...",
            },
            "A1",
            StaticCrossref(),
            date(2026, 7, 2),
            "Direct air capture for carbon removal",
        )

        self.assertIsNone(source)
        self.assertIn("truncated or unverifiable DOI", reason)


class WeightProfileDetectionTests(TestCase):
    """Verify that _detect_weight_profile maps topics to the correct weight profile."""

    def test_biomedical_drug_therapy(self):
        self.assertEqual(_detect_weight_profile("mRNA vaccine delivery mechanisms"), "biomedical")
        self.assertEqual(_detect_weight_profile("CAR-T cell therapy manufacturing"), "biomedical")
        self.assertEqual(_detect_weight_profile("antibody drug conjugate"), "biomedical")

    def test_medical_finding_topics_use_biomedical_weights(self):
        """Medical screening, diagnosis and imaging can look industrial or like AI."""
        for topic in _MEDICAL_FINDING_TOPICS:
            with self.subTest(topic=topic):
                self.assertEqual(_detect_weight_profile(topic), "biomedical")

    def test_blood_pressure_monitoring_is_biomedical(self):
        """The production canary's exact class must not fall through to industrial."""
        self.assertEqual(
            _detect_weight_profile(
                "Wearable continuous blood pressure monitoring via photoplethysmography"
            ),
            "biomedical",
        )
        # The fix is the biomedical measurement, not the generic word
        # "pressure"; industrial pressure monitoring must retain its profile.
        self.assertEqual(
            _detect_weight_profile("pipeline pressure monitoring for chemical plants"),
            "industrial",
        )

    def test_biomedical_bioprocess(self):
        # Food biotech / cellular agriculture markers added for cultivated-meat topics
        self.assertEqual(_detect_weight_profile("cultivated meat bioreactor scale-up"), "biomedical")
        self.assertEqual(_detect_weight_profile("bioreactor scale for cell culture"), "biomedical")
        self.assertEqual(_detect_weight_profile("cellular agriculture protein production"), "biomedical")
        self.assertEqual(_detect_weight_profile("tissue engineering scaffold"), "biomedical")
        self.assertEqual(_detect_weight_profile("stem cell expansion process"), "biomedical")

    def test_solar_power_profiles(self):
        for topic, expected in (
            ("Space-based solar power station with wireless power transmission to Earth", "clean_tech"),
            ("Solar-powered membrane distillation desalination for rural communities", "clean_tech"),
            ("Lithium iron phosphate (LFP) batteries for residential solar energy storage", "clean_tech"),
            ("Perovskite solar cells", "material_science"),
            ("Solar-blind ultraviolet photodetectors", "industrial"),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(_detect_weight_profile(topic), expected)

    def test_material_science(self):
        self.assertEqual(_detect_weight_profile("perovskite solar cell efficiency"), "material_science")
        self.assertEqual(_detect_weight_profile("solid-state electrolyte for lithium battery"), "material_science")
        self.assertEqual(_detect_weight_profile("graphene deposition thin film"), "material_science")
        self.assertEqual(_detect_weight_profile("catalyst synthesis route"), "material_science")

    def test_ai_program_topics_use_software_weights(self):
        """AI programs must not fall back to industrial weights."""
        for topic in (
            "AI weather forecasting models for national weather services",
            "AI assistant for customer service",
            "Artificial intelligence model for demand forecasting",
            "AI-assisted demand forecasting",
            "AI national seasonal rainfall models",
        ):
            with self.subTest(topic=topic):
                self.assertEqual(_detect_weight_profile(topic), "software_ai")

    def test_ai_program_detection_preserves_other_profiles(self):
        """AI alone is not a software marker, and other domains keep priority."""
        for topic, expected in (
            ("AI chips for data centers", "industrial"),
            ("AI data center cooling", "industrial"),
            ("Mycelium packaging with edge AI anomaly detection", "industrial"),
            ("AI national regional seasonal rainfall models", "industrial"),
            ("AI algorithms for tumor detection", "biomedical"),
            ("AI model for graphene synthesis", "material_science"),
            ("AI model for solar power", "clean_tech"),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(_detect_weight_profile(topic), expected)

    def test_industrial_default(self):
        self.assertEqual(_detect_weight_profile("quantum computing hardware"), "industrial")
        self.assertEqual(_detect_weight_profile("autonomous vehicle sensor fusion"), "industrial")
        self.assertEqual(_detect_weight_profile("carbon capture utilization storage"), "industrial")

    def test_case_insensitive(self):
        self.assertEqual(_detect_weight_profile("Cultivated Meat Bioreactor"), "biomedical")
        self.assertEqual(_detect_weight_profile("PEROVSKITE SOLAR CELL"), "material_science")


class MarketQueryRecencyTests(TestCase):
    """Market queries carry a year window, and it has to move with the clock.

    The window was hard-coded as "2024 2025" — correct when written, still
    there in 2026, by which point the queries were steering retrieval away
    from the most recent eighteen months of company activity. Market evidence
    is the primary input to the TRL judgement, so a stale window quietly
    depresses the freshest signal the pipeline has. Nothing failed; the
    results just aged.
    """

    def test_window_tracks_the_current_year(self):
        from academic_agent.source_pipeline import _recent_years
        self.assertEqual(_recent_years(date(2026, 8, 12)), "2025 2026")
        self.assertEqual(_recent_years(date(2030, 1, 1)), "2029 2030")

    def test_no_year_literal_survives_in_market_queries(self):
        """The regression guard: any literal year here ages silently."""
        import re

        from academic_agent.source_pipeline import _queries, _recent_years

        current = set(_recent_years().split())
        market = _queries("solid-state batteries for electric vehicles")["market"]
        for query in market:
            with self.subTest(query=query[:50]):
                years = set(re.findall(r"\b(?:19|20)\d{2}\b", query))
                self.assertTrue(
                    years <= current,
                    f"{sorted(years - current)} is a fixed year in a market query; "
                    "use _recent_years() so the window moves with the clock",
                )

class ComponentQueryPlanningTests(TestCase):
    """Each building block gets a bounded query that cannot be crowded out."""

    def test_short_patent_query_skips_stop_words(self):
        from academic_agent.source_pipeline import _queries

        patent = _queries(
            "Domestic production of harmonic reducers for industrial robots"
        )["patent"]
        self.assertIn(
            "Domestic production harmonic reducers site:patents.google.com/patent",
            patent,
        )
        self.assertIn(
            "Domestic production harmonic reducers site:patentscope.wipo.int",
            patent,
        )
        unchanged = _queries("Hard carbon anode materials for sodium-ion batteries")["patent"]
        self.assertIn("Hard carbon anode materials site:patents.google.com/patent", unchanged)
        self.assertIn("Hard carbon anode materials site:patentscope.wipo.int", unchanged)

    def test_each_component_gets_an_independent_query_in_every_domain(self):
        from academic_agent.source_pipeline import _queries

        components = (
            "mycelium composite packaging",
            "distributed environmental sensors",
            "edge AI inference",
        )
        planned = _queries(
            "mycelium packaging with sensor networks and edge AI",
            components=components,
        )

        self.assertEqual(len(planned["patent"]), 5)
        self.assertFalse(any(" OR " in query for query in planned["patent"]))
        for component in components:
            with self.subTest(component=component):
                self.assertEqual(
                    sum(
                        query.startswith(f'"{component}"')
                        for query in planned["patent"]
                    ),
                    1,
                )
                self.assertTrue(any(
                    query.startswith(component) for query in planned["market"]
                ))
                self.assertTrue(any(
                    query.startswith(component) for query in planned["academic"]
                ))

    def test_patent_queries_leave_out_espacenet_and_keep_two_full_topic_searches(self):
        """Espacenet's pages reach the search engine titled "Espacenet – search
        results" and the like, never with an invention's title, so in 96 saved
        runs its query gave no patent row. Leaving it out must keep the other
        searches in their order, and four components must not push out the
        full-topic PATENTSCOPE search to keep the count at six."""
        from academic_agent.source_pipeline import _queries

        topic = "Domestic production of harmonic reducers for industrial robots"
        full_topic = [
            f"{topic} site:patents.google.com/patent",
            f"{topic} site:patentscope.wipo.int",
            f"{topic} site:patents.justia.com",
            "Domestic production harmonic reducers site:patents.google.com/patent",
            "Domestic production harmonic reducers site:patentscope.wipo.int",
        ]
        components = ("harmonic drives", "flexsplines", "cross roller bearings", "servo motors")
        own = [f'"{component}" site:patents.google.com/patent' for component in components]
        expected = {
            0: full_topic,
            1: full_topic[:4] + own[:1],
            2: full_topic[:3] + own[:2],
            3: full_topic[:2] + own[:3],
            4: full_topic[:2] + own[:4],
        }
        for count, queries in expected.items():
            with self.subTest(components=count):
                self.assertEqual(
                    _queries(topic, components=components[:count])["patent"], queries,
                )


class MarketSlotSharingTests(TestCase):
    """No market query can take the domain; the topic's own queries get slots.

    On the 30 held-out runs of 2026-10-18, component queries supplied 166 of
    219 market sources and no query naming the full topic ever ran.
    """

    TOPIC = "unmanned aerial vehicle delivery of medical supplies"
    COMPONENTS = ("unmanned aerial vehicles", "medical supply chain logistics")

    def test_deployment_queries_for_the_topic_precede_the_market_size_queries(self):
        from academic_agent.source_pipeline import _queries

        market = _queries(self.TOPIC)["market"]
        self.assertEqual(market[0], f"{self.TOPIC} company commercial deployment industry news")
        self.assertIn("product manufacturer revenue", market[1])
        size = [i for i, q in enumerate(market) if "market size" in q or "market report" in q]
        self.assertEqual(len(size), 2)
        self.assertGreater(min(size), 2)

    def test_component_queries_reserve_one_slot_and_others_share(self):
        from academic_agent.source_pipeline import (
            _COMPONENT_MARKET_SOURCES_PER_QUERY,
            _MARKET_SOURCES_PER_QUERY,
            _market_query_limits,
            _queries,
        )

        market = _queries(self.TOPIC, components=self.COMPONENTS)["market"]
        limits = _market_query_limits(market, self.COMPONENTS)
        self.assertEqual(set(limits), set(market))
        for query in market:
            with self.subTest(query=query[:60]):
                expected = (
                    _COMPONENT_MARKET_SOURCES_PER_QUERY
                    if query.startswith(self.COMPONENTS)
                    else _MARKET_SOURCES_PER_QUERY
                )
                self.assertEqual(limits[query], expected)

    def test_a_query_with_many_results_cannot_fill_the_market_domain(self):
        """The seam: limits reach _collect_domain through collection.

        Uses the fixture topic the shared academic fakes are relevant to.
        """
        topic = "Test commercialization topic"
        components = ("test sensor modules", "commercial logistics networks")
        market_queries: list[str] = []

        def search(query: str) -> dict:
            if "site:patents" in query or " DOI" in query or "review journal" in query \
                    or "efficiency stability" in query:
                return fake_search(query)
            market_queries.append(query)
            slot = len(market_queries)
            # One site per result: this test is about the per-query limit, and
            # results all from one site would meet that site's share first
            # (tests/test_market_selection.py covers the two together).
            return {"organic": [
                {
                    "title": f"Test commercialization operator update {slot}-{index}",
                    "link": f"https://www.operator-{slot}-{index}.com/news/update",
                    "snippet": _LONG_MARKET_SNIPPET,
                }
                for index in range(1, 9)
            ]}

        plan = TopicSearchPlan(search_topic=topic, components=components)
        with patch("academic_agent.language.plan_topic_search", return_value=plan):
            collection = collect_source_collection(
                topic,
                searcher=search,
                crossref=MatchingCrossref(),
                openalex=_NullOpenAlex(),
                s2=_NullS2(),
                pubmed=_NullPubMed(),
                arxiv=_NullArXiv(),
                lens=_NullLens(),
                url_checker=lambda url: (True, ""),
                accessed_date=date(2026, 10, 1),
            )

        admitted = {
            audit.query: len(audit.accepted_source_ids)
            for audit in collection.audit
            if audit.domain == "market" and audit.accepted_source_ids
        }
        for component in components:
            with self.subTest(component=component):
                [query] = [q for q in admitted if q.startswith(component)]
                self.assertEqual(admitted[query], 1)
        deployment = f"{topic} company commercial deployment industry news"
        self.assertEqual(admitted[deployment], 3)
        self.assertEqual(len(collection.market_sources), 8)
        self.assertGreaterEqual(len(admitted), 4)
        self.assertTrue(any(
            "query source limit reached" in reason
            for audit in collection.audit
            for reason in audit.rejected_reasons
        ))


class MarketEstimateReleaseTests(TestCase):
    """A market-size release on a news or wire host is a market estimate."""

    def _classify(self, title: str, link: str):
        source, reason = _web_source(
            {"title": title, "link": link, "snippet": _LONG_MARKET_SNIPPET},
            "M1", "market", date(2026, 10, 1), lambda url: (True, ""),
        )
        self.assertIsNotNone(source, reason)
        return source

    def test_syndicated_market_size_releases_are_market_reports(self):
        cases = (
            ("Direct Air Capture Market Poised for Explosive 43.3% CAGR Growth",
             "https://finance.yahoo.com/news/direct-air-capture-market"),
            ("Floating Offshore Wind Market worth $25.40 billion by 2031 | MarketsandMarkets",
             "https://finance.yahoo.com/sectors/energy/articles/floating-wind"),
            ("Small Modular Reactor (SMR) Research Report 2025-2030 | Revolutionizing Energy",
             "https://finance.yahoo.com/news/small-modular-reactor-research"),
            ("Floating Offshore Wind Market Research, Latest Company Developments",
             "https://www.globenewswire.com/news-release/2026/10/01/floating-wind"),
            ("Sodium-ion Battery Market – Size, Share",
             "https://finance.yahoo.com/news/sodium-ion-battery-market"),
            ("Battery Market - Forecast 2030",
             "https://finance.yahoo.com/news/battery-market-forecast"),
        )
        for title, link in cases:
            with self.subTest(title=title[:40]):
                source = self._classify(title, link)
                self.assertEqual(source.source_type, "market_report")
                self.assertIn("Market-estimate release", source.credibility_reason)

    def test_spherical_insights_title_is_classified_as_market_report(self):
        source = self._classify(
            "Global Federated Learning in Healthcare Market: Trends, Growth",
            "https://www.sphericalinsights.com/reports/global-federated-learning-in-healthcare-market",
        )

        self.assertEqual(source.source_type, "market_report")
        self.assertNotIn("Company-style content candidate", source.credibility_reason)

    def test_market_research_and_trade_news_hosts_are_not_company_candidates(self):
        """#987, #1079: a report-shaped path made these hosts company disclosures.

        Seen on the live site on 2026-12-13: a WiseGuyReports report page and
        CompositesWorld news were typed company disclosure, with the note that
        their company attribution is unverified. On 2026-12-15 the same
        happened to HTF Market Intelligence and 24ChemicalResearch pages,
        and BCC Research and Juniper Research pages were typed the same way
        in saved runs.
        """
        market = "Commercial market estimate with potentially proprietary methodology."
        trade = "Specialist trade publication; useful but not an independent primary record."
        cases = (
            ("https://www.wiseguyreports.com/reports/sodium-ion-battery", "market_report", market),
            ("https://www.datamintelligence.com/news/sodium-ion-battery", "market_report", market),
            ("https://www.marqstats.com/reports/sodium-ion-battery", "market_report", market),
            ("https://www.htfmarketintelligence.com/press-release/global-anion-exchange-membrane-for-water-electrolysis-market", "market_report", market),
            ("https://www.24chemicalresearch.com/blog/32471/top-leading-companies-in-the-wind-blade-protection-coating", "market_report", market),
            ("https://www.bccresearch.com/pressroom/sodium-ion-battery", "market_report", market),
            ("https://www.juniperresearch.com/research/sodium-ion-battery", "market_report", market),
            ("https://www.mysteel.com/news/sodium-ion-battery", "reputable_news", trade),
            ("https://www.mysteel.net/news/sodium-ion-battery", "reputable_news", trade),
            ("https://m.mysteel.net/news/sodium-ion-battery", "reputable_news", trade),
            ("https://www.compositesworld.com/news/sodium-ion-battery", "reputable_news", trade),
            ("https://renewable-carbon.eu/news/sodium-ion-battery", "reputable_news", trade),
        )
        for link, expected_type, expected_note in cases:
            with self.subTest(link=link):
                source = self._classify("Sodium-ion battery plant opens in Jiangsu", link)
                self.assertEqual((source.source_type, source.credibility_reason),
                                 (expected_type, expected_note))

    def test_a_url_shape_candidate_retyped_by_title_drops_the_company_note(self):
        """#987: the retyped note said both "market estimate" and "company-style".

        Seen on the live site on 2026-12-13 for a marqstats.com/reports/ page:
        "...counted as a commercial market estimate, not as reporting or a
        company disclosure" followed by the company-style candidate sentence.
        """
        source = self._classify("Sodium-ion Battery Market Size, Share & Forecast 2035",
                                "https://www.sodium-battery-outlook.com/reports/sodium-ion-battery")
        self.assertEqual(source.source_type, "market_report")
        self.assertNotIn("Company-style content candidate", source.credibility_reason)
        self.assertEqual(
            source.credibility_reason,
            "Market-estimate release carried by www.sodium-battery-outlook.com; counted as a "
            "commercial market estimate, not as reporting or a company disclosure. "
            "Commercial market estimate with potentially proprietary methodology.",
        )
        # A news host's own sentence still follows, as before.
        news = self._classify("Direct Air Capture Market Poised for Explosive 43.3% CAGR Growth",
                              "https://finance.yahoo.com/news/direct-air-capture-market")
        self.assertIn("; counted as a commercial market estimate, not as reporting or a company "
                      "disclosure. Financial news host finance.yahoo.com;", news.credibility_reason)

    def test_unlisted_news_and_org_pages_are_not_company_candidates(self):
        """#1025: a /news/ page or a .org site was typed company disclosure.

        Seen on the live site on 2026-12-14 for Medical Xpress, The ASCO Post,
        a SpecForge industry-news page and a pancreatic-cancer charity.
        """
        news = (
            "News-style page inferred from URL shape; the site is on none of the "
            "approved news lists, and its publisher and ownership are unverified. "
            "Corroborate claims at the original source."
        )
        org = (
            "Organisation site (.org) admitted by its URL shape: not a company, and "
            "on none of the approved lists. Corroborate claims at the original source."
        )
        company = (
            "Company-style content candidate inferred from URL shape; ownership "
            "and first-party attribution are unverified. Corroborate claims at "
            "the original source."
        )
        cases = (
            ("https://medicalxpress.com/news/2024-05-sodium-ion.html", "reputable_news", news),
            ("https://ascopost.com/news/april-2024/sodium-ion/", "reputable_news", news),
            ("https://sourcebyspec.com/news/sodium-ion", "reputable_news", news),
            ("https://letswinpc.org/research/sodium-ion/", "other", org),
            ("https://www.example.org.uk/news/sodium-ion", "other", org),
            ("https://www.example-battery.com/press/2025/plant", "company_disclosure", company),
            ("https://www.example-battery.com/", "company_disclosure", company),
        )
        for link, expected_type, expected_note in cases:
            with self.subTest(link=link):
                source = self._classify("Sodium-ion battery plant opens in Jiangsu", link)
                self.assertEqual((source.source_type, source.credibility_reason),
                                 (expected_type, expected_note))

    def test_the_url_shape_notes_are_shown_in_chinese(self):
        """#1025: a Chinese report shows both new notes in Chinese."""
        org = self._classify("Sodium-ion battery plant opens in Jiangsu",
                             "https://letswinpc.org/research/sodium-ion/")
        news = self._classify("Sodium-ion battery plant opens in Jiangsu",
                              "https://medicalxpress.com/news/2024-05-sodium-ion.html")
        self.assertEqual(
            note_in_chinese(org.credibility_reason),
            "根据网址形态收录的机构网站（.org）：不是公司，也不在任何已核准名单上。请在原始来源处佐证相关说法。",
        )
        self.assertEqual(
            note_in_chinese(news.credibility_reason),
            "根据网址形态推断的新闻类页面；该网站不在已核准的新闻名单上，发布方和所有权均未核实。"
            "请在原始来源处佐证相关说法。",
        )

    def test_a_reports_page_titled_with_market_is_a_market_report(self):
        """#1025: a research firm's /reports/ page was typed company disclosure."""
        source = self._classify("Global Harmonic Reducer Market — Tianxia Gongchang Research",
                                "https://faxiangongchang.com/en/reports/harmonic-reducer")
        self.assertEqual(source.source_type, "market_report")
        self.assertEqual(
            source.credibility_reason,
            "Market-estimate release carried by faxiangongchang.com; counted as a "
            "commercial market estimate, not as reporting or a company disclosure. "
            "Commercial market estimate with potentially proprietary methodology.",
        )

    def test_a_news_style_page_retyped_by_title_drops_the_news_note(self):
        """#1025: "not as reporting" must not be followed by "News-style page"."""
        source = self._classify("Sodium-ion Battery Market Size to Reach $5 Billion",
                                "https://medicalxpress.com/news/2024-05-sodium-ion.html")
        self.assertEqual(source.source_type, "market_report")
        self.assertNotIn("News-style page", source.credibility_reason)
        self.assertTrue(source.credibility_reason.endswith(
            "Commercial market estimate with potentially proprietary methodology."))

    def test_company_news_with_amounts_or_the_word_market_stays_news(self):
        """A deal size is a commercial event, not a market estimate."""
        cases = (
            ("NuScale Power's Small Modular Reactor Achieves Standard Design Approval",
             "https://finance.yahoo.com/news/nuscale-standard-design-approval"),
            ("Fusion startup Tokamak Energy attracts $125M for its reactor design",
             "https://finance.yahoo.com/news/tokamak-energy-funding"),
            ("Utility signs $1 billion contract to bring reactors to market",
             "https://finance.yahoo.com/news/utility-reactor-contract"),
        )
        for title, link in cases:
            with self.subTest(title=title[:40]):
                self.assertEqual(self._classify(title, link).source_type, "reputable_news")


class SectorAndEncyclopediaSourceTests(TestCase):
    """Sector bodies are admitted; an encyclopedia entry is described but holds no market slot."""

    def _source(self, title: str, link: str):
        source, reason = _web_source(
            {"title": title, "link": link, "snippet": _LONG_MARKET_SNIPPET},
            "M1", "market", date(2026, 10, 1), lambda url: (True, ""),
        )
        self.assertIsNotNone(source, reason)
        return source

    def test_wikipedia_is_a_low_credibility_tertiary_source(self):
        source = self._source("Floating offshore wind - Wikipedia",
                              "https://en.wikipedia.org/wiki/Floating_wind_turbine")
        self.assertEqual((source.source_type, source.credibility_tier), ("other", "low"))
        self.assertIn("tertiary", source.credibility_reason)

    def test_sector_bodies_and_trade_press_are_admitted(self):
        cases = (
            ("https://world-nuclear.org/information-library/small-reactors", "research_institute"),
            ("https://ieefa.org/resources/small-modular-reactors", "research_institute"),
            ("https://www.carbonherald.com/top-direct-air-capture-companies", "reputable_news"),
            ("https://www.beckershospitalreview.com/drone-delivery-hospitals", "reputable_news"),
        )
        for link, expected in cases:
            with self.subTest(link=link):
                self.assertEqual(self._source("Sector deployment overview", link).source_type, expected)

    def test_social_networks_stay_blocked(self):
        source, reason = _web_source(
            {"title": "Drone delivery video", "link": "https://www.youtube.com/watch?v=abc",
             "snippet": _LONG_MARKET_SNIPPET},
            "M1", "market", date(2026, 10, 1), lambda url: (True, ""),
        )
        self.assertIsNone(source)
        self.assertIn("blocked or not approved", reason)

    def test_no_encyclopedia_entry_in_a_market_collection(self):
        """One entry per run was admitted from 2026-10-19 to 2026-11-13; see _ENCYCLOPEDIA_DOMAINS."""
        from academic_agent.source_pipeline import _collect_domain

        def search(query: str) -> dict:
            return {"organic": [
                {"title": f"Test commercialization topic article {i} - Wikipedia",
                 "link": f"https://en.wikipedia.org/wiki/Test_commercialization_{i}",
                 "snippet": _LONG_MARKET_SNIPPET}
                for i in range(1, 4)
            ] + [
                {"title": f"Test commercialization operator update {i}",
                 "link": f"https://www.reuters.com/technology/operator-{i}",
                 "snippet": _LONG_MARKET_SNIPPET}
                for i in range(1, 4)
            ]}

        sources, audits = _collect_domain(
            "market", ["q"], search, MatchingCrossref(), lambda url: (True, ""),
            date(2026, 10, 1), "Test commercialization topic",
            minimum_sources=0, maximum_sources=4,
        )
        hosts = [str(s.url) for s in sources]
        self.assertEqual(sum("wikipedia.org" in h for h in hosts), 0)
        self.assertEqual(len(sources), 3)
        reasons = [r for a in audits for r in a.rejected_reasons]
        self.assertEqual(sum("encyclopedia entry is not market evidence" in r for r in reasons), 3)

    # Neither host is on a market allowlist, so these links use a /reports/
    # content path -- how both sites publish report pages -- which admits
    # them as company-style candidates in _market_source_profile().
    def test_title_ends_with_site_name_wise_guy_reports(self):
        source = self._source(
            "Sodium-ion Battery Anode Material Market Research Report 2035 | WiseGuyReports",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "WiseGuyReports")

    def test_title_strips_dangling_trailing_separators(self):
        link = "https://www.wiseguyreports.com/reports/lipid-nanoparticle-cdmo-market"
        cases = [
            ("Lipid Nanoparticle CDMO Market Outlook 2026-2031 |", "Lipid Nanoparticle CDMO Market Outlook 2026-2031"),
            ("Lipid nanoparticle CDMO - ", "Lipid nanoparticle CDMO"),
            ("Lipid Nanoparticle CDMO Market –", "Lipid Nanoparticle CDMO Market"),
            ("Lipid Nanoparticle CDMO Market — ", "Lipid Nanoparticle CDMO Market"),
            ("Lipid Nanoparticle CDMO Market Outlook 2026-2031", "Lipid Nanoparticle CDMO Market Outlook 2026-2031"),
            ("Lipid Nanoparticle CDMO Market-", "Lipid Nanoparticle CDMO Market-"),
            ("Lipid Nanoparticle CDMO Market|", "Lipid Nanoparticle CDMO Market|"),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(self._source(title, link).title, expected)

    def test_title_with_separator_and_site_name_stays_intact(self):
        source = self._source(
            "Lipid Nanoparticle CDMO Market Report | Grand View Research",
            "https://www.grandviewresearch.com/industry-analysis/lipid-nanoparticle-cdmo-market",
        )
        self.assertEqual(source.title, "Lipid Nanoparticle CDMO Market Report | Grand View Research")
        self.assertEqual(source.publisher, "Grand View Research")

    def test_title_ends_with_site_name_marqstats(self):
        source = self._source(
            "Sodium-ion Battery Anode Material Market | Marqstats",
            "https://marqstats.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "Marqstats")

    def test_title_ending_reuters_falls_back_to_publisher(self):
        source = self._source(
            "Sodium-ion Battery Anode Material Market Research Report 2035 | Reuters",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "Wiseguyreports")

    def test_title_ends_with_marked_site_name(self):
        # #1072: a trailing ® or ™ kept the site name from matching the host
        # label, so the publisher fell back to "Marketresearchreports".
        for mark in ("®", "™"):
            with self.subTest(mark=mark):
                source = self._source(
                    f"Sodium-ion Battery Market | Market Research Reports{mark}",
                    "https://www.marketresearchreports.com/reports/sodium-ion-battery",
                )
                self.assertEqual(source.publisher, "Market Research Reports")

    def test_title_ending_marked_reuters_falls_back_to_publisher(self):
        # #1072: stripping the mark must not make another site's name match.
        source = self._source(
            "Sodium-ion Battery Anode Material Market Research Report 2035 | Reuters®",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "Wiseguyreports")

    def test_title_no_pipe_falls_back_to_publisher(self):
        source = self._source(
            "Sodium-ion Battery Anode Material Market Research Report 2035",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "Wiseguyreports")

    def test_title_ends_with_hyphen_dash_and_leading_the(self):
        source = self._source(
            "Pancreatic cancer screening study reports early results - The ASCO Post",
            "https://ascopost.com/news/april-2024/pancreatic-cancer-screening/",
        )
        self.assertEqual(source.publisher, "The ASCO Post")

    def test_title_ends_with_em_dash_site_name(self):
        source = self._source(
            "Sodium-ion Battery Anode Material Market — Marqstats",
            "https://marqstats.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "Marqstats")
        camel = self._source(
            "Sodium-ion Battery Anode Material Market — WiseGuyReports",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(camel.publisher, "WiseGuyReports")

    def test_title_ends_with_en_dash_site_name(self):
        source = self._source(
            "Sodium-ion Battery Anode Material Market – WiseGuyReports",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "WiseGuyReports")

    def test_title_ending_hyphen_non_site_falls_back_to_publisher(self):
        source = self._source(
            "Sodium-ion Battery Market - Size, Share and Forecast",
            "https://www.wiseguyreports.com/reports/sodium-ion-battery-anode-material-market",
        )
        self.assertEqual(source.publisher, "Wiseguyreports")


class AuthorityQueryPlanningTests(TestCase):
    """Clinical-product searches must ask authority systems directly."""

    def test_medical_finding_topics_require_regulators_only_with_biomedical_profile(self):
        """Choosing biomedical by hand must also activate regulator retrieval."""
        from academic_agent.source_pipeline import _authority_requirements

        for topic in _MEDICAL_FINDING_TOPICS:
            for profile, required in (("biomedical", ["regulatory"]), ("software_ai", [])):
                with self.subTest(topic=topic, profile=profile):
                    self.assertEqual(_authority_requirements(topic, profile), required)

    def test_retinopathy_screening_queries_regulators_first_without_trial_registry(self):
        from academic_agent.source_pipeline import _queries

        market = _queries(_RETINOPATHY_SCREENING_TOPIC, weight_profile="biomedical")["market"]
        self.assertIn("site:fda.gov", market[0])
        self.assertIn("site:ema.europa.eu", market[1])
        self.assertFalse(any("clinicaltrials.gov" in query for query in market))

    def test_retinopathy_screening_as_software_skips_regulator_queries(self):
        from academic_agent.source_pipeline import _queries

        market = _queries(_RETINOPATHY_SCREENING_TOPIC, weight_profile="software_ai")["market"]
        for domain in ("fda.gov", "ema.europa.eu", "clinicaltrials.gov"):
            self.assertFalse(any(domain in query for query in market), domain)

    def test_nonmedical_findings_and_monitoring_keep_profiles_and_skip_regulator_queries(self):
        """Detection, imaging and medical context alone can describe other work."""
        from academic_agent.source_pipeline import _queries

        cases = (
            ("Deepfake audio detection for fraud prevention in bank call centers", "industrial"),
            ("large vision models for industrial surface defect detection", "industrial"),
            ("Plant disease detection from leaf images", "industrial"),
            ("Airport passenger security screening with millimetre-wave imaging", "industrial"),
            ("unmanned aerial vehicle delivery of medical supplies", "industrial"),
            ("Continuous glucose monitoring for diabetes management", "industrial"),
            ("Early wildfire detection using satellite imagery and deep learning", "software_ai"),
            ("Bearing fault diagnosis with deep learning", "software_ai"),
            ("Infrared imaging of solar cells for defect detection", "material_science"),
            ("High-throughput screening of catalysts", "material_science"),
        )
        for topic, expected_profile in cases:
            with self.subTest(topic=topic):
                profile = _detect_weight_profile(topic)
                self.assertEqual(profile, expected_profile)
                market = _queries(topic, weight_profile=profile)["market"]
                for domain in ("fda.gov", "ema.europa.eu"):
                    self.assertFalse(any(domain in query for query in market), domain)

    def test_gene_editing_queries_regulators_and_the_trial_registry_first(self):
        from academic_agent.source_pipeline import _queries

        market = _queries(
            "CRISPR gene editing for genetic diseases",
            weight_profile="biomedical",
        )["market"]
        self.assertIn("site:fda.gov", market[0])
        self.assertIn("site:ema.europa.eu", market[1])
        self.assertIn("site:clinicaltrials.gov", market[2])

    def test_blood_pressure_monitor_queries_regulators_but_not_trial_registry(self):
        """A marketed monitor needs regulator evidence, not an invented trial duty."""
        from academic_agent.source_pipeline import _queries

        topic = "Wearable continuous blood pressure monitoring via photoplethysmography"
        market = _queries(topic, weight_profile=_detect_weight_profile(topic))["market"]
        self.assertIn("site:fda.gov", market[0])
        self.assertIn("site:ema.europa.eu", market[1])
        self.assertFalse(any("clinicaltrials.gov" in query for query in market))

    def test_handheld_ultrasound_queries_regulators_but_not_trial_registry(self):
        """A diagnostic device needs regulator evidence without assuming a trial."""
        from academic_agent.source_pipeline import _queries

        topic = "AI-assisted handheld ultrasound for heart-failure screening"
        market = _queries(topic, weight_profile=_detect_weight_profile(topic))["market"]
        self.assertIn("site:fda.gov", market[0])
        self.assertIn("site:ema.europa.eu", market[1])
        self.assertFalse(any("clinicaltrials.gov" in query for query in market))

    def test_generic_ultrasound_processing_remains_nonclinical(self):
        """Bare ultrasound must not pull industrial processes into medical search."""
        from academic_agent.source_pipeline import _queries

        topic = "ultrasound-assisted heavy metal recovery for industrial wastewater"
        profile = _detect_weight_profile(topic)
        market = _queries(topic, weight_profile=profile)["market"]
        self.assertEqual(profile, "industrial")
        self.assertFalse(any("fda.gov" in query for query in market))
        self.assertFalse(any("clinicaltrials.gov" in query for query in market))

    def test_nonclinical_biomedical_methods_do_not_require_clinical_authorities(self):
        from academic_agent.source_pipeline import _queries

        topics = (
            "quantum computing for drug discovery",
            "CRISPR gene editing for drought-resistant crops",
        )
        for topic in topics:
            with self.subTest(topic=topic):
                market = _queries(topic, weight_profile="biomedical")["market"]
                self.assertFalse(any("site:fda.gov" in query for query in market))
                self.assertFalse(
                    any("site:clinicaltrials.gov" in query for query in market)
                )

    def test_the_wider_biomedical_profile_does_not_imply_clinical_authorities(self):
        from academic_agent.source_pipeline import _queries

        market = _queries(
            "cultivated meat for food industry",
            weight_profile="biomedical",
        )["market"]
        self.assertFalse(any("fda.gov" in query for query in market))
        self.assertFalse(any("clinicaltrials.gov" in query for query in market))


class RepositoryPaperPageTests(TestCase):
    """University repository paper pages are not market sources (#1071)."""

    def test_pure_paper_pages_are_left_out(self):
        from academic_agent.source_pipeline import _market_source_profile

        for url, host in (
            (
                "https://orbit.dtu.dk/en/publications/advances-in-smart-coating-technologies",
                "orbit.dtu.dk",
            ),
            (
                "https://pure.psu.edu/en/publications/mrna-vaccines-for-cancer-immunotherapy",
                "pure.psu.edu",
            ),
        ):
            with self.subTest(host=host):
                self.assertIsNone(_market_source_profile(url, host))

    def test_listed_institution_and_unprefixed_publications_paths_are_kept(self):
        from academic_agent.source_pipeline import _market_source_profile

        oecd = _market_source_profile(
            "https://www.oecd.org/en/publications/example.html", "www.oecd.org"
        )
        self.assertIsNotNone(oecd)
        self.assertEqual(oecd[0], "research_institute")

        company = _market_source_profile(
            "https://example.com/publications/example", "example.com"
        )
        self.assertIsNotNone(company)
        self.assertEqual(company[0], "company_disclosure")

    def test_paper_sites_under_edu_are_left_out_while_universities_are_kept(self):
        from academic_agent.source_pipeline import _market_source_profile

        for url, host in (
            ("https://academia.edu/12345/example-review", "academia.edu"),
            ("https://www.academia.edu/12345/example-review", "www.academia.edu"),
            ("https://harvard.academia.edu/ExampleAuthor", "harvard.academia.edu"),
            ("https://ndltd.ncl.edu.tw/cgi-bin/gs32/gsweb.cgi?o=dnclcdr&s=id%3D1234", "ndltd.ncl.edu.tw"),
        ):
            with self.subTest(host=host):
                self.assertIsNone(_market_source_profile(url, host))

        university = _market_source_profile(
            "https://www.example.edu/news/battery-lab", "www.example.edu"
        )
        self.assertIsNotNone(university)
        self.assertEqual(university[0], "research_institute")

    def test_digital_commons_theses_are_left_out(self):
        from academic_agent.source_pipeline import _market_source_profile

        for url, host in (
            ("https://digitalcommons.example.edu/etd/1234", "digitalcommons.example.edu"),
            ("https://www.digitalcommons.example.edu/etd/1234", "www.digitalcommons.example.edu"),
            ("https://digitalcommons.example.edu/business/etd/1234?page=2", "digitalcommons.example.edu"),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&context=etd",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?httpsredir=1&article=1234&context=etd",
                "digitalcommons.example.edu",
            ),
            (
                "https://www.digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&context=etd",
                "www.digitalcommons.example.edu",
            ),
            (
                "https://www.digitalcommons.example.edu/cgi/viewcontent.cgi?httpsredir=1&article=1234&context=etd",
                "www.digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?context=etd&article=1234",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?context=etd&httpsredir=1&article=1234",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&context=ETD",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&CONTEXT=ETD",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/sub/cgi/viewcontent.cgi?article=1234&context=etd",
                "digitalcommons.example.edu",
            ),
        ):
            with self.subTest(url=url):
                self.assertIsNone(_market_source_profile(url, host))

    def test_other_repository_pages_are_kept(self):
        from academic_agent.source_pipeline import _market_source_profile

        for url, host in (
            ("https://digitalcommons.example.edu/reports/1234", "digitalcommons.example.edu"),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&context=reports",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&context=etdreports",
                "digitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/reports/1234?context=etd",
                "digitalcommons.example.edu",
            ),
            (
                "https://notdigitalcommons.example.edu/cgi/viewcontent.cgi?article=1234&context=etd",
                "notdigitalcommons.example.edu",
            ),
            (
                "https://digitalcommons.example.edu/cgi/viewcontent.cgi?article=1234",
                "digitalcommons.example.edu",
            ),
            ("https://dspace.example.edu/bitstream/handle/1721.1/1234/report.pdf", "dspace.example.edu"),
            ("https://www.example.edu/etd/1234", "www.example.edu"),
            ("https://notdigitalcommons.example.edu/etd/1234", "notdigitalcommons.example.edu"),
        ):
            with self.subTest(url=url):
                profile = _market_source_profile(url, host)
                self.assertIsNotNone(profile)
                self.assertEqual(profile[:2], ("research_institute", "medium"))

    def test_university_paper_pdfs_and_osti_article_id_titles_are_rejected(self):
        from academic_agent.source_pipeline import _market_source_profile, _web_source

        for url, host in (
            (
                "https://sites.chemistry.unt.edu/~sqma/files/Publications/P_227.pdf",
                "sites.chemistry.unt.edu",
            ),
            (
                "https://alchemy.cchem.berkeley.edu/static/pdf/papers/2026ChemLCui.pdf",
                "alchemy.cchem.berkeley.edu",
            ),
            (
                "https://lab.example.ac.uk/paper/2026_study.PDF",
                "lab.example.ac.uk",
            ),
            (
                "https://dept.example.edu.cn/publication/study.pdf",
                "dept.example.edu.cn",
            ),
        ):
            with self.subTest(rejected_url=url):
                self.assertIsNone(_market_source_profile(url, host))

        for url, host, expected_type in (
            ("https://www.example.edu/papers/market-outlook.html", "www.example.edu", "research_institute"),
            ("https://energy.example.edu/reports/outlook.pdf", "energy.example.edu", "research_institute"),
            ("https://www.oecd.org/publications/outlook.pdf", "www.oecd.org", "research_institute"),
        ):
            with self.subTest(kept_url=url):
                profile = _market_source_profile(url, host)
                self.assertIsNotNone(profile)
                self.assertEqual(profile[0], expected_type)

        rejected_src, reason = _web_source(
            {
                "title": "acs%2Eiecr%2E5b03372",
                "link": "https://www.osti.gov/servlets/purl/1319227",
                "snippet": "Industrial & Engineering Chemistry Research study on solvent capture performance and scale-up.",
            },
            "M1",
            "market",
            date(2026, 12, 31),
            lambda _u: (True, ""),
        )
        self.assertIsNone(rejected_src)
        self.assertIn("journal article", reason.lower())

        kept_src, kept_reason = _web_source(
            {
                "title": "Industrial Carbon Capture Commercialization Assessment",
                "link": "https://www.osti.gov/servlets/purl/1319227",
                "snippet": "Department of Energy technical report assessing industrial carbon capture costs and deployment.",
            },
            "M1",
            "market",
            date(2026, 12, 31),
            lambda _u: (True, ""),
        )
        self.assertIsNotNone(kept_src, kept_reason)
        self.assertEqual(kept_src.source_type, "government")


class GovernmentPaperPageTests(TestCase):
    """Paper pages on government hosts are not government market sources."""

    def test_government_paper_pages_are_left_out(self):
        from academic_agent.source_pipeline import _market_source_profile

        cases = (
            ("https://pmc.ncbi.nlm.nih.gov/articles/PMC9794995", "pmc.ncbi.nlm.nih.gov"),
            ("https://www.pmc.ncbi.nlm.nih.gov/articles/PMC9794995?report=classic", "www.pmc.ncbi.nlm.nih.gov"),
            ("https://ncbi.nlm.nih.gov/pmc/articles/PMC9794995", "ncbi.nlm.nih.gov"),
            ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9794995", "www.ncbi.nlm.nih.gov"),
            ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9794995?report=classic", "www.ncbi.nlm.nih.gov"),
            ("https://ouci.dntb.gov.ua/en/works/40abc123/", "ouci.dntb.gov.ua"),
            ("https://www.ouci.dntb.gov.ua/en/works/40abc123/?lang=en", "www.ouci.dntb.gov.ua"),
            ("https://ouci.dntb.gov.ua/works/40abc123/", "ouci.dntb.gov.ua"),
            ("https://www.ouci.dntb.gov.ua/works/40abc123/?lang=en", "www.ouci.dntb.gov.ua"),
            ("https://osti.gov/pages/biblio/1234567", "osti.gov"),
            ("https://www.osti.gov/pages/biblio/1234567", "www.osti.gov"),
            ("https://www.osti.gov/pages/biblio/1234567?q=1", "www.osti.gov"),
            ("https://ncbi.nlm.nih.gov/labs/pmc/articles/PMC9794995", "ncbi.nlm.nih.gov"),
            ("https://www.ncbi.nlm.nih.gov/labs/pmc/articles/PMC9794995?report=classic", "www.ncbi.nlm.nih.gov"),
            ("https://ncbi.nlm.nih.gov/pubmed/12345678", "ncbi.nlm.nih.gov"),
            ("https://www.ncbi.nlm.nih.gov/pubmed/12345678?dopt=Abstract", "www.ncbi.nlm.nih.gov"),
            ("https://par.nsf.gov/biblio/10123456", "par.nsf.gov"),
            ("https://par.nsf.gov/biblio/10123456-example-title?q=1", "par.nsf.gov"),
            ("https://par.nsf.gov/servlets/purl/10123456", "par.nsf.gov"),
            ("https://eric.ed.gov/?id=EJ1234567", "eric.ed.gov"),
            ("https://www.eric.ed.gov/?q=batteries&id=EJ1234567", "www.eric.ed.gov"),
            ("https://eric.ed.gov/?id=EJ1234567&q=batteries", "eric.ed.gov"),
            ("https://files.eric.ed.gov/fulltext/EJ1234567.pdf", "files.eric.ed.gov"),
            ("https://files.eric.ed.gov/fulltext/EJ1234567.pdf?download=1", "files.eric.ed.gov"),
            ("https://www.jstage.jst.go.jp/article/jjsci/55/9/55_11/_article/-char/en", "www.jstage.jst.go.jp"),
            ("https://www.jstage.jst.go.jp/article/jjsci/55/9/55_11/_article/-char/ja/", "www.jstage.jst.go.jp"),
            ("https://www.jstage.jst.go.jp/article/jjsci/55/9/55_11/_pdf", "www.jstage.jst.go.jp"),
            (
                "https://www.kci.go.kr/kciportal/ci/sereArticleSearch/ciSereArtiView.kci"
                "?sereArticleSearchBean.artiId=ART003009946",
                "www.kci.go.kr",
            ),
        )
        for url, host in cases:
            with self.subTest(url=url):
                self.assertIsNone(_market_source_profile(url, host))

    def test_non_paper_government_pages_are_kept(self):
        from academic_agent.source_pipeline import _market_source_profile

        cases = (
            ("https://www.energy.gov/eere/example", "www.energy.gov"),
            ("https://www.osti.gov/biblio/1234567", "www.osti.gov"),
            ("https://www.osti.gov/servlets/purl/1234567", "www.osti.gov"),
            ("https://www.gov.uk/government/publications/example", "www.gov.uk"),
            ("https://www.ema.europa.eu/en/medicines/human/EPAR/example", "www.ema.europa.eu"),
            ("https://www.ncbi.nlm.nih.gov/books/NBK123456/", "www.ncbi.nlm.nih.gov"),
            ("https://www.ncbi.nlm.nih.gov/pubmed/?term=batteries", "www.ncbi.nlm.nih.gov"),
            ("https://www.ncbi.nlm.nih.gov/pubmed?term=12345678", "www.ncbi.nlm.nih.gov"),
            ("https://par.nsf.gov/search/term:batteries", "par.nsf.gov"),
            ("https://eric.ed.gov/?id=ED123456", "eric.ed.gov"),
            ("https://eric.ed.gov/?q=EJ1234567", "eric.ed.gov"),
            ("https://eric.ed.gov/?q=batteries&relatedid=EJ1234567", "eric.ed.gov"),
            ("https://files.eric.ed.gov/fulltext/ED123456.pdf", "files.eric.ed.gov"),
            ("https://www.jstage.jst.go.jp/browse/jjsci/", "www.jstage.jst.go.jp"),
            ("https://www.jst.go.jp/EN/news/", "www.jst.go.jp"),
            ("https://www.nedo.go.jp/", "www.nedo.go.jp"),
            ("https://www.kci.go.kr/kciportal/main.kci", "www.kci.go.kr"),
            ("https://www.motie.go.kr/", "www.motie.go.kr"),
        )
        for url, host in cases:
            with self.subTest(url=url):
                profile = _market_source_profile(url, host)
                self.assertIsNotNone(profile)
                self.assertEqual(profile[:2], ("government", "high"))

    def test_lookalike_hosts_are_not_treated_as_the_government_sites(self):
        from academic_agent.source_pipeline import _market_source_profile

        # Includes /news/ so a substring host match fails instead of falling through to None.
        cases = (
            ("https://ncbi.nlm.nih.gov.example.com/pmc/articles/PMC9794995/news/", "ncbi.nlm.nih.gov.example.com"),
            ("https://ncbi.nlm.nih.gov.example.com/pubmed/12345678/news/", "ncbi.nlm.nih.gov.example.com"),
            ("https://par.nsf.gov.example.com/biblio/10123456/news/", "par.nsf.gov.example.com"),
            ("https://eric.ed.gov.example.com/fulltext/EJ1234567/news/", "eric.ed.gov.example.com"),
        )
        for url, host in cases:
            with self.subTest(url=url):
                profile = _market_source_profile(url, host)
                self.assertIsNotNone(profile)
                self.assertEqual(profile[0], "reputable_news")


class AcademicTitleInMarketSearchTests(TestCase):
    """Papers already in the academic registry are not listed again as market sources."""

    _TOPIC = "solid-state batteries for electric vehicles"
    _PAPER_TITLE = "Commercialization challenges of solid-state batteries for electric vehicles"
    _CN_PAPER_TITLE = "2025年CO2直接空气捕集技术商业化综述"
    _SNIPPET = _LONG_MARKET_SNIPPET + " It discusses solid-state batteries for electric vehicles."

    def _collect_market(
        self,
        items: list[dict[str, str]],
        *,
        academic_titles: set[str],
        blocked_titles: set[str] | None = None,
    ):
        from academic_agent.source_pipeline import _collect_domain

        return _collect_domain(
            "market",
            ["q"],
            lambda _query: {"organic": items},
            MatchingCrossref(),
            lambda _url: (True, ""),
            date(2026, 12, 27),
            self._TOPIC,
            minimum_sources=0,
            maximum_sources=8,
            blocked_titles=academic_titles if blocked_titles is None else blocked_titles,
            academic_titles=academic_titles,
        )

    def test_every_table_row_is_rejected_as_duplicates_academic_title(self):
        cases = (
            (f"(PDF) {self._PAPER_TITLE}", "https://academia.edu/12345/review"),
            (self._PAPER_TITLE, "https://academia.edu/12345/review"),
            (f"[PDF] {self._PAPER_TITLE}", "https://academia.edu/12345/review"),
            (f"(PDF) {self._PAPER_TITLE}", "https://www.example.edu/papers/review"),
            (self._PAPER_TITLE, "https://www.example.edu/papers/review"),
            (f"[PDF] {self._PAPER_TITLE}", "https://www.example.edu/papers/review"),
        )
        for title, link in cases:
            with self.subTest(title=title, link=link):
                sources, audits = self._collect_market(
                    [{"title": title, "link": link, "snippet": self._SNIPPET}],
                    academic_titles={self._PAPER_TITLE},
                )
                self.assertEqual(sources, [])
                reasons = [r for audit in audits for r in audit.rejected_reasons]
                self.assertEqual(reasons, [f"duplicates academic title: {title}"])

    def test_exact_match_normalizes_prefix_case_punctuation_and_spacing_once(self):
        english_variant = "(pdf) Commercialization challenges: of solid-state batteries, for electric vehicles!"
        sources, audits = self._collect_market(
            [{"title": english_variant, "link": "https://www.example.edu/papers/variant", "snippet": self._SNIPPET}],
            academic_titles={self._PAPER_TITLE},
        )
        self.assertEqual(sources, [])
        self.assertEqual(
            [r for audit in audits for r in audit.rejected_reasons],
            [f"duplicates academic title: {english_variant}"],
        )

        chinese_variant = f"（PDF）{self._CN_PAPER_TITLE.replace('CO2', 'CO₂')}"
        sources, audits = self._collect_market(
            [{"title": chinese_variant, "link": "https://www.example.edu/papers/cn-review", "snippet": self._SNIPPET}],
            academic_titles={self._CN_PAPER_TITLE},
        )
        self.assertEqual(sources, [])
        self.assertEqual(
            [r for audit in audits for r in audit.rejected_reasons],
            [f"duplicates academic title: {chinese_variant}"],
        )

        double_prefix = f"(PDF) [PDF] {self._PAPER_TITLE}"
        sources, _audits = self._collect_market(
            [{"title": double_prefix, "link": "https://www.example.edu/papers/double", "snippet": self._SNIPPET}],
            academic_titles={self._PAPER_TITLE},
        )
        self.assertEqual([source.title for source in sources], [double_prefix])

    def test_unmatched_pdf_reports_different_chinese_titles_and_short_titles_are_kept(self):
        academic_titles = {self._PAPER_TITLE, self._CN_PAPER_TITLE, "Solid-state batteries"}
        shared_market_title = "Independent market forecast from rival firm"
        candidates = [
            {
                "title": "(PDF) BatteryCo commercial deployment white paper for electric vehicles",
                "link": "https://www.batteryco.com/reports/white-paper",
                "snippet": self._SNIPPET,
            },
            {
                "title": "[PDF] Annual energy agency outlook on grid manufacturing 2026",
                "link": "https://www.iea.org/reports/energy-outlook-2026",
                "snippet": self._SNIPPET,
            },
            {
                "title": "2025年CO2直接空气捕集市场发展报告",
                "link": "https://www.cn-research.com/reports/dac-2025",
                "snippet": self._SNIPPET,
            },
            {
                "title": "Solid-state batteries",
                "link": "https://www.batteryco.com/company/solid-state-batteries",
                "snippet": self._SNIPPET,
            },
            {
                "title": shared_market_title,
                "link": "https://www.other-firm.com/reports/forecast-2026",
                "snippet": self._SNIPPET,
            },
            {
                "title": "(PDF) Solid-state batteries market outlook 2030",
                "link": "https://www.market-firm.com/reports/ssb-2030",
                "snippet": self._SNIPPET,
            },
        ]
        sources, _audits = self._collect_market(
            candidates,
            academic_titles=academic_titles,
            blocked_titles=academic_titles | {shared_market_title},
        )
        self.assertEqual(
            [source.title for source in sources],
            [item["title"] for item in candidates],
        )

    def test_collect_source_collection_rejects_academic_titles_in_english_and_native_passes(self):
        raw_topic = "电动汽车固态电池商业化评估"
        abstract = _LONG_ACADEMIC_ABSTRACT + " It studies solid-state batteries for electric vehicles."
        inverted: dict[str, list[int]] = {}
        for position, word in enumerate(abstract.split()):
            inverted.setdefault(word, []).append(position)
        paper_titles = (
            self._PAPER_TITLE,
            "Electrolyte stability in solid-state batteries for electric vehicles",
            "Manufacturing scale-up of solid-state batteries for electric vehicles",
        )

        class StubOpenAlex(_NullOpenAlex):
            def search_recent(self, *args, **kwargs) -> list:  # type: ignore[override]
                return [
                    {
                        "title": title,
                        "doi": f"https://doi.org/10.1234/ssb-{index}",
                        "abstract_inverted_index": inverted,
                        "primary_location": {"source": {"display_name": "Battery Journal"}},
                        "publication_date": "2025-01-15",
                        "cited_by_count": 10 + index,
                        "topics": [],
                    }
                    for index, title in enumerate(paper_titles, start=1)
                ]

            def fetch_referenced_works(self, *args, **kwargs) -> list:
                return []

        snippet = self._SNIPPET

        class StubSearchClient:
            def __init__(self, native: bool) -> None:
                self.native = native

            def search(self, query: str) -> dict:
                if "site:patents" in query or "patent applicant" in query:
                    return {
                        "organic": [
                            {
                                "title": f"Solid-state batteries for electric vehicles patent {i}",
                                "link": f"https://patents.google.com/patent/US1000000{i}/en",
                                "snippet": _LONG_PATENT_SNIPPET,
                            }
                            for i in range(1, 4)
                        ]
                    }
                if self.native and query == raw_topic:
                    return {
                        "organic": [
                            {
                                "title": f"(PDF) {AcademicTitleInMarketSearchTests._PAPER_TITLE}",
                                "link": "https://www.example.edu/papers/review",
                                "snippet": snippet,
                            },
                            {
                                "title": "Global solid-state battery commercial pilot update",
                                "link": "https://www.firm-c.com/reports/pilot-copy",
                                "snippet": (
                                    "Distinct third-party commercial assessment covering "
                                    "solid-state batteries for electric vehicles, signed "
                                    "supply agreements, and planned European factory capacity."
                                ),
                            },
                            {
                                "title": "(PDF) 2025年固态电池产业化发展研究报告",
                                "link": "https://www.cn-firm.com/reports/ssb-2025",
                                "snippet": snippet,
                            },
                        ]
                    }
                if not self.native and query.endswith("company commercial deployment industry news"):
                    return {
                        "organic": [
                            {
                                "title": f"(PDF) {AcademicTitleInMarketSearchTests._PAPER_TITLE}",
                                "link": "https://academia.edu/12345/review",
                                "snippet": snippet,
                            },
                            {
                                "title": "Global solid-state battery commercial pilot update",
                                "link": "https://www.firm-a.com/reports/pilot-update",
                                "snippet": snippet,
                            },
                            {
                                "title": "Battery plant construction enters pilot testing",
                                "link": "https://www.firm-b.com/reports/pilot-testing",
                                "snippet": snippet,
                            },
                        ]
                    }
                return {"organic": []}

        with (
            patch("academic_agent.language.plan_topic_search", return_value=TopicSearchPlan(search_topic=self._TOPIC)),
            patch(
                "academic_agent.source_pipeline.default_web_search_client",
                side_effect=lambda **locale: StubSearchClient(bool(locale)),
            ),
        ):
            collection = collect_source_collection(
                raw_topic,
                crossref=MatchingCrossref(),
                openalex=StubOpenAlex(),
                s2=_NullS2(),
                pubmed=_NullPubMed(),
                arxiv=_NullArXiv(),
                lens=_NullLens(),
                url_checker=lambda _url: (True, ""),
                minimum_sources=3,
                maximum_sources=8,
                accessed_date=date(2026, 12, 27),
            )

        urls = [str(source.url) for source in collection.market_sources]
        self.assertNotIn("https://academia.edu/12345/review", urls)
        self.assertNotIn("https://www.example.edu/papers/review", urls)
        self.assertIn("https://www.firm-a.com/reports/pilot-update", urls)
        self.assertIn("https://www.firm-c.com/reports/pilot-copy", urls)
        self.assertIn("https://www.cn-firm.com/reports/ssb-2025", urls)

        expected_reason = f"duplicates academic title: (PDF) {self._PAPER_TITLE}"
        english_reasons = [
            reason
            for audit in collection.audit
            if audit.domain == "market" and audit.query.endswith("company commercial deployment industry news")
            for reason in audit.rejected_reasons
        ]
        native_reasons = [
            reason
            for audit in collection.audit
            if audit.domain == "market" and audit.query == raw_topic
            for reason in audit.rejected_reasons
        ]
        self.assertIn(expected_reason, english_reasons)
        self.assertIn(expected_reason, native_reasons)


class AuthoritySourceClassificationTests(TestCase):
    """Authority labels require the real institution's DNS boundary."""

    def test_ema_is_an_official_regulator(self):
        from academic_agent.source_pipeline import _market_source_profile

        profile = _market_source_profile(
            "https://www.ema.europa.eu/en/medicines/human/example",
            "www.ema.europa.eu",
        )
        self.assertIsNotNone(profile)
        self.assertEqual(profile[:2], ("government", "high"))

    def test_clinicaltrials_is_an_official_registry(self):
        from academic_agent.source_pipeline import _market_source_profile

        profile = _market_source_profile(
            "https://clinicaltrials.gov/study/NCT00000000",
            "clinicaltrials.gov",
        )
        self.assertIsNotNone(profile)
        self.assertEqual(profile[:2], ("research_institute", "high"))

    def test_energy_department_is_government_not_a_research_institute(self):
        from academic_agent.source_pipeline import _market_source_profile

        profile = _market_source_profile(
            "https://www.energy.gov/eere/example",
            "www.energy.gov",
        )
        self.assertIsNotNone(profile)
        self.assertEqual(profile[:2], ("government", "high"))

    def test_official_standards_hosts_receive_the_authority_label(self):
        from academic_agent.source_pipeline import _market_source_profile

        cases = (
            ("https://www.iso.org/standard/12345.html", "www.iso.org"),
            ("https://webstore.iec.ch/publication/12345", "webstore.iec.ch"),
            (
                "https://standards.ieee.org/standard/1234-2026.html",
                "standards.ieee.org",
            ),
        )
        for url, host in cases:
            with self.subTest(host=host):
                profile = _market_source_profile(url, host)
                self.assertIsNotNone(profile)
                self.assertEqual(profile[:2], ("standards_body", "high"))

    def test_standards_looking_attacker_hosts_are_not_authoritative(self):
        from academic_agent.source_pipeline import _market_source_profile

        for host in ("iso.org.attacker.example", "standards.attacker.example"):
            with self.subTest(host=host):
                profile = _market_source_profile(
                    f"https://{host}/catalog/item",
                    host,
                )
                self.assertIsNone(profile)


class AuthorityCoverageTests(TestCase):
    @staticmethod
    def _source(source_id: str, url: str):
        from academic_agent.evidence import EvidenceSource

        return EvidenceSource(
            source_id=source_id,
            title="Official clinical authority record",
            url=url,
            publisher="Official Registry",
            accessed_date=date.today(),
            source_type="government",
            credibility_tier="high",
            credibility_reason="Official authority record for the stated jurisdiction.",
            evidence_summary=(
                "This official record describes the approval or registered clinical "
                "study status for the technology and indication named in the topic."
            ),
        )

    def test_complete_means_both_required_categories_are_present(self):
        from academic_agent.source_pipeline import _measure_authority_coverage

        coverage = _measure_authority_coverage(
            "CRISPR gene editing for genetic diseases",
            "biomedical",
            [
                self._source("M1", "https://www.fda.gov/vaccines-blood-biologics/example"),
                self._source("M2", "https://clinicaltrials.gov/study/NCT00000000"),
            ],
        )
        self.assertEqual(coverage.status, "complete")
        self.assertEqual(coverage.covered_source_ids["regulatory"], ["M1"])
        self.assertEqual(coverage.covered_source_ids["clinical_registry"], ["M2"])

    def test_missing_registry_is_incomplete_not_a_claim_that_no_trial_exists(self):
        from academic_agent.source_pipeline import _measure_authority_coverage

        coverage = _measure_authority_coverage(
            "CRISPR gene editing for genetic diseases",
            "biomedical",
            [self._source("M1", "https://www.fda.gov/medical-products/example")],
        )
        self.assertEqual(coverage.status, "incomplete")
        self.assertEqual(coverage.missing_categories, ["clinical_registry"])

    def test_blood_pressure_monitor_without_official_record_is_incomplete(self):
        """Market-page clearance claims do not satisfy official regulator coverage."""
        from academic_agent.source_pipeline import _measure_authority_coverage

        topic = "Wearable continuous blood pressure monitoring via photoplethysmography"
        coverage = _measure_authority_coverage(
            topic,
            _detect_weight_profile(topic),
            [],
        )
        self.assertEqual(coverage.status, "incomplete")
        self.assertEqual(coverage.required_categories, ["regulatory"])
        self.assertEqual(coverage.missing_categories, ["regulatory"])

    def test_handheld_ultrasound_without_official_record_is_incomplete(self):
        """The live diagnostic-device miss must not remain not-applicable."""
        from academic_agent.source_pipeline import _measure_authority_coverage

        topic = "AI-assisted handheld ultrasound for heart-failure screening"
        coverage = _measure_authority_coverage(
            topic,
            _detect_weight_profile(topic),
            [],
        )
        self.assertEqual(coverage.status, "incomplete")
        self.assertEqual(coverage.required_categories, ["regulatory"])
        self.assertEqual(coverage.missing_categories, ["regulatory"])

    def test_retinopathy_screening_without_official_record_is_incomplete(self):
        """Automatic classification must carry the regulatory gap into coverage."""
        from academic_agent.source_pipeline import _measure_authority_coverage

        topic = _RETINOPATHY_SCREENING_TOPIC
        coverage = _measure_authority_coverage(topic, _detect_weight_profile(topic), [])
        self.assertEqual(coverage.status, "incomplete")
        self.assertEqual(coverage.required_categories, ["regulatory"])
        self.assertEqual(coverage.missing_categories, ["regulatory"])

    def test_nonclinical_topics_are_explicitly_not_applicable(self):
        from academic_agent.source_pipeline import _measure_authority_coverage

        coverage = _measure_authority_coverage(
            "solid-state batteries for electric vehicles", "material_science", []
        )
        self.assertEqual(coverage.status, "not_applicable")
        self.assertEqual(coverage.required_categories, [])


class ComponentCoverageTests(TestCase):
    """Compound-topic coverage is explicit, advisory, and honest about silence."""

    @staticmethod
    def _source(source_id: str, title: str):
        from academic_agent.evidence import EvidenceSource

        return EvidenceSource(
            source_id=source_id,
            title=title,
            publisher="Peer-reviewed Journal",
            url=f"https://example.org/{source_id.lower()}",
            accessed_date=date.today(),
            source_type="academic_paper",
            credibility_tier="high",
            credibility_reason="Peer-reviewed record with traceable publication metadata.",
            evidence_summary=(
                f"{title} is evaluated with reproducible methods and reports "
                "technical performance relevant to the stated research component."
            ),
        )

    def test_complete_requires_every_planned_component_to_appear(self):
        from academic_agent.source_pipeline import _measure_component_coverage

        components = (
            "mycelium composite packaging",
            "distributed environmental sensors",
            "edge AI inference",
        )
        coverage = _measure_component_coverage(
            components,
            [
                self._source("A1", "Mycelium composite packaging materials"),
                self._source("A2", "Distributed environmental sensor networks"),
                self._source("A3", "Edge AI inference for embedded devices"),
            ],
        )

        self.assertEqual(coverage.status, "complete")
        self.assertEqual(set(coverage.covered_source_ids), set(components))

    def test_missing_component_is_a_warning_not_an_absence_claim(self):
        from academic_agent.source_pipeline import _measure_component_coverage

        coverage = _measure_component_coverage(
            (
                "mycelium composite packaging",
                "distributed environmental sensors",
                "edge AI inference",
            ),
            [
                self._source("A1", "Mycelium composite packaging materials"),
                self._source("A2", "Distributed environmental sensor networks"),
            ],
        )

        self.assertEqual(coverage.status, "incomplete")
        self.assertEqual(coverage.missing_components, ["edge AI inference"])

    def test_non_discriminating_components_are_unchecked_not_complete(self):
        from academic_agent.source_pipeline import _measure_component_coverage

        coverage = _measure_component_coverage(
            ("artificial intelligence systems", "advanced methods"),
            [],
        )

        self.assertEqual(coverage.status, "unchecked")
        self.assertEqual(len(coverage.unchecked_components), 2)

    def test_single_technology_is_explicitly_not_applicable(self):
        from academic_agent.source_pipeline import _measure_component_coverage

        coverage = _measure_component_coverage(("solid-state batteries",), [])
        self.assertEqual(coverage.status, "not_applicable")


class BroadClinicalScopeTests(TestCase):
    def test_obviously_cross_indication_topic_gets_a_nonblocking_scope_instruction(self):
        from academic_agent.source_pipeline import _clinical_scope_warning

        warning = _clinical_scope_warning(
            "CRISPR gene editing for genetic diseases", "biomedical"
        )
        self.assertIsNotNone(warning)
        self.assertIn("multiple", warning)
        self.assertIn("MUST state the scope", warning)

    def test_specific_indication_is_not_flagged(self):
        from academic_agent.source_pipeline import _clinical_scope_warning

        self.assertIsNone(
            _clinical_scope_warning(
                "CAR-T cell therapy for relapsed B-cell lymphoma", "biomedical"
            )
        )


class PatentHostCredibilityTests(TestCase):
    """Patent discovery hosts must not all be described as official registries."""

    @staticmethod
    def _source(host: str):
        return _web_source(
            {
                "title": "Patent record for a commercial technology",
                "link": f"https://{host}/patent/WO2026123456A1/en",
                "snippet": (
                    "The patent record describes an invention, its applicants, "
                    "publication status, and claimed commercial technology use."
                ),
            },
            "P1",
            "patent",
            date.today(),
            lambda _url: (True, ""),
        )[0]

    def test_wipo_record_is_high_tier_and_official(self):
        source = self._source("patentscope.wipo.int")
        self.assertIsNotNone(source)
        self.assertEqual(source.credibility_tier, "high")
        self.assertIn("Official WIPO or EPO", source.credibility_reason)

    def test_google_patents_record_is_medium_tier_and_requires_verification(self):
        source = self._source("patents.google.com")
        self.assertIsNotNone(source)
        self.assertEqual(source.credibility_tier, "medium")
        self.assertIn("Secondary patent aggregator", source.credibility_reason)


class GooglePatentsTitleNumberTests(TestCase):
    """A Google Patents row's title starts with its publication number (#992)."""

    def _title(self, title: str, link: str) -> str:
        source, reason = _web_source(
            {
                "title": title,
                "link": link,
                "snippet": (
                    "The patent record describes an invention, its applicants, "
                    "publication status, and claimed commercial technology use."
                ),
            },
            "P1",
            "patent",
            date.today(),
            lambda _url: (True, ""),
        )
        self.assertIsNotNone(source, reason)
        return source.title

    def test_missing_number_is_put_in_front(self):
        self.assertEqual(
            self._title(
                "Biodegradable, magnesium-containing bone screws, methods for ... - Google Patents",
                "https://patents.google.com/patent/US20140243911A1/en",
            ),
            "US20140243911A1 - Biodegradable, magnesium-containing bone screws, "
            "methods for ... - Google Patents",
        )

    def test_title_that_has_its_number_is_unchanged(self):
        for title in (
            "US20240050623A1 - An implant for bone fixation - Google Patents",
            "us20240050623a1 - An implant for bone fixation - Google Patents",
        ):
            with self.subTest(title=title):
                self.assertEqual(
                    self._title(title, "https://patents.google.com/patent/US20240050623A1/en"),
                    title,
                )

    def test_patentscope_wo_number_is_put_in_front(self):
        title = "Methods for isolating exosomes from plasma"
        for link, expected in (
            (
                "https://patentscope.wipo.int/search/en/detail.jsf?docId=WO2024170800",
                f"WO2024170800 - {title}",
            ),
            (
                "https://patentscope.wipo.int/search/en/WO2016060382",
                f"WO2016060382 - {title}",
            ),
        ):
            with self.subTest(link=link):
                self.assertEqual(self._title(title, link), expected)

    def test_patentscope_internal_id_and_existing_wo_number_are_unchanged(self):
        plain = "Methods for isolating exosomes from plasma"
        self.assertEqual(
            self._title(
                plain,
                "https://patentscope.wipo.int/search/en/detail.jsf?docId=CN370180949",
            ),
            plain,
        )
        for existing in (
            "WO2024170800 - Methods for isolating exosomes from plasma",
            "wo2024170800 - Methods for isolating exosomes from plasma",
        ):
            with self.subTest(title=existing):
                self.assertEqual(
                    self._title(
                        existing,
                        "https://patentscope.wipo.int/search/en/detail.jsf?docId=WO2024170800",
                    ),
                    existing,
                )

    def test_justia_wording_is_removed_and_the_number_put_in_front(self):
        cases = [
            (
                "U.S. Patent Application for Methods of diagnosis of ovarian cancer, … Patent "
                "Application (Application #20040005563 issued January 8, 2004) - Justia Patents Search",
                "https://patents.justia.com/patent/20040005563",
                "US20040005563 - Methods of diagnosis of ovarian cancer, …",
            ),
            (
                "US Patent for Battery separator with ceramic coating Patent (Patent # 9,123,456 "
                "issued October 6, 2015) - Justia Patents Search",
                "https://patents.justia.com/patent/9123456",
                "US9123456 - Battery separator with ceramic coating",
            ),
        ]
        for title, link, expected in cases:
            with self.subTest(link=link):
                self.assertEqual(self._title(title, link), expected)

    def test_other_patent_host_is_unchanged(self):
        title = "Biodegradable magnesium bone screw and method of making it"
        self.assertEqual(
            self._title(title, "https://patents.justia.com/patent/11234567"),
            title,
        )


class ClinicalTrialsTitleTests(TestCase):
    """ClinicalTrials.gov rows preserve or prefix their NCT identifier for issue 1086."""

    def _web(self, title: str, link: str):
        s = "The study record summarizes protocol design, enrollment criteria, and endpoints."
        row = {"title": title, "link": link, "snippet": s}
        return _web_source(row, "M1", "market", date.today(), lambda _url: (True, ""))

    def test_clinicaltrials_titles(self) -> None:
        pdf = "https://cdn.clinicaltrials.gov/large-docs/94/NCT05639894/Prot_000.pdf"
        ct = "https://clinicaltrials.gov/study"
        nct = "NCT06326736"
        study = f"{ct}/{nct}"
        doc = "NCT05639894 - ClinicalTrials.gov study document"
        proto = "Clinical Research Protocol"
        cases = [
            ("NCT: NCT05639894", pdf, doc),
            ("NCT05639894", pdf, doc),
            (proto, pdf.replace("94/NCT05639894", "37/NCT05710237"), f"NCT05710237 - {proto}"),
            (f"Study Details | {nct} | Example", study, f"Study Details | {nct} | Example"),
            ("Clinical Study Summary", f"{study}?x=1", f"{nct} - Clinical Study Summary"),
            ("Clinical Study Overview", f"{ct}/overview?id={nct}", "Clinical Study Overview"),
            (proto, f"{study}9", proto),
            ("Study details", f"{ct}/nct06326736", f"{nct} - Study details"),
            (f"Study {nct}9", study, f"{nct} - Study {nct}9"),
        ]
        for title, link, expected in cases:
            with self.subTest(link=link, title=title):
                src, reason = self._web(title, link)
                self.assertIsNotNone(src, reason)
                self.assertEqual(src.title, expected)
                self.assertEqual(src.publisher, "ClinicalTrials.gov")
                self.assertEqual(src.source_type, "research_institute")
        src, reason = self._web("PDF", study)
        self.assertIsNone(src)
        self.assertEqual(reason, "search result lacks a usable title or URL")

    def test_other_registry_unchanged(self) -> None:
        title = "Clinical Research Protocol"
        src, reason = self._web(title, "https://clinicaltrialsregister.eu/study/NCT06326736")
        self.assertIsNotNone(src, reason)
        self.assertEqual(src.title, title)


class PublisherAndCitationFormattingTests(TestCase):
    """Regulator/country-SLD publisher names and singular/plural citation notes (#949)."""

    def test_publisher_for_host_regulators_and_country_slds(self):
        from academic_agent.source_pipeline import _publisher_for_host

        cases = [
            ("www.fda.gov", "FDA"),
            ("www.tga.gov.au", "TGA"),
            ("www.mhra.gov.uk", "MHRA"),
            ("www.pmda.go.jp", "PMDA"),
            ("www.ema.europa.eu", "EMA"),
            ("www.nih.gov", "NIH"),
            ("www.who.int", "WHO"),
            ("www.example.co.uk", "Example"),
            ("finance.yahoo.com", "Yahoo"),
            ("www.energy.gov", "Energy"),
            # #1072: the firm's name is the whole host, not its first label.
            ("market.us", "Market.us"),
            ("www.market.us", "Market.us"),
            # #997: patents.google.com is Google Patents, not Google.
            ("patents.google.com", "Google Patents"),
        ]
        for host, expected in cases:
            with self.subTest(host=host):
                self.assertEqual(_publisher_for_host(host), expected)

    def test_openalex_and_s2_citation_count_singular_and_plural(self):
        from academic_agent.source_pipeline import (
            _academic_source_from_openalex,
            _academic_source_from_s2,
        )

        long_abstract = (
            "This peer-reviewed study evaluates a novel battery electrolyte chemistry "
            "across 500 charge-discharge cycles with verified coulombic efficiency."
        )
        short_abstract = (
            "Short abstract summarizing a solid-state battery electrolyte experiment."
        )
        def always_match(*_args):
            return True

        def make_oa_work(cited: int, abstract_text: str) -> dict:
            inv = {}
            for idx, word in enumerate(abstract_text.split()):
                inv.setdefault(word, []).append(idx)
            return {
                "title": "Solid-state battery study",
                "doi": "https://doi.org/10.1000/test-oa",
                "publication_date": "2024-01-15",
                "cited_by_count": cited,
                "primary_location": {"source": {"display_name": "Journal of Power"}},
                "abstract_inverted_index": inv,
            }

        oa_one = _academic_source_from_openalex(
            make_oa_work(1, long_abstract), "S1", date(2026, 12, 11), "battery", title_gate=always_match
        )[0]
        self.assertIsNotNone(oa_one)
        self.assertIn(", 1 citation.", oa_one.credibility_reason)
        self.assertNotIn("1 citations", oa_one.credibility_reason)

        oa_one_sparse = _academic_source_from_openalex(
            make_oa_work(1, short_abstract), "S2", date(2026, 12, 11), "battery", title_gate=always_match
        )[0]
        self.assertIsNotNone(oa_one_sparse)
        self.assertIn(", 1 citation. Brief evidence summary", oa_one_sparse.credibility_reason)

        oa_twelve = _academic_source_from_openalex(
            make_oa_work(12, long_abstract), "S3", date(2026, 12, 11), "battery", title_gate=always_match
        )[0]
        self.assertIsNotNone(oa_twelve)
        self.assertIn(", 12 citations.", oa_twelve.credibility_reason)

        oa_zero = _academic_source_from_openalex(
            make_oa_work(0, long_abstract), "S4", date(2026, 12, 11), "battery", title_gate=always_match
        )[0]
        self.assertIsNotNone(oa_zero)
        self.assertIn("0 citations 2 years after publication", oa_zero.credibility_reason)

        s2_one = _academic_source_from_s2(
            {
                "title": "S2 paper",
                "externalIds": {"DOI": "10.1000/test-s2"},
                "publicationDate": "2024-01-15",
                "citationCount": 1,
                "venue": "Nature Energy",
                "abstract": long_abstract,
            },
            "S5",
            date(2026, 12, 11),
            "battery",
            title_gate=always_match,
        )[0]
        self.assertIsNotNone(s2_one)
        self.assertIn(", 1 citation.", s2_one.credibility_reason)
        self.assertNotIn("1 citations", s2_one.credibility_reason)

        s2_twelve = _academic_source_from_s2(
            {
                "title": "S2 paper",
                "externalIds": {"DOI": "10.1000/test-s2-12"},
                "publicationDate": "2024-01-15",
                "citationCount": 12,
                "venue": "Nature Energy",
                "abstract": long_abstract,
            },
            "S6",
            date(2026, 12, 11),
            "battery",
            title_gate=always_match,
        )[0]
        self.assertIsNotNone(s2_twelve)
        self.assertIn(", 12 citations.", s2_twelve.credibility_reason)


class WordStartRelevanceTests(TestCase):
    """A topic word counts toward relevance only where it starts a word (#993)."""

    TOPIC = "lignin-based carbon fibre for automotive body panels"

    @staticmethod
    def _source(summary: str):
        from academic_agent.evidence import EvidenceSource

        return EvidenceSource(
            source_id="P1",
            title="Resin record",
            url="https://patents.google.com/patent/US1234567A1/en",
            publisher="Google Patents",
            accessed_date=date.today(),
            source_type="patent",
            credibility_tier="high",
            credibility_reason="Patent record from a recognised patent database.",
            evidence_summary=summary,
        )

    def test_carbon_inside_polycarbonate_does_not_pass_the_patent_title_gate(self):
        """Seen live: "carbon" inside "polycarbonate" plus "body" scored 2 and passed."""
        from academic_agent.source_pipeline import _patent_title_score

        self.assertEqual(
            _patent_title_score(
                "WO2014073496 POLYCARBONATE RESIN, PRODUCTION METHOD THEREFOR, "
                "AND OPTICAL MOLDED BODY",
                self.TOPIC,
            ),
            1,
        )
        self.assertGreaterEqual(
            _patent_title_score(
                "Precursor fibers of lignin-based carbon fibers, their preparation and use",
                self.TOPIC,
            ),
            2,
        )

    def test_keyword_counts_at_a_word_start_in_the_summary(self):
        from academic_agent.source_pipeline import _relevance_score

        keywords = frozenset({"carbon"})
        self.assertEqual(
            _relevance_score(
                self._source("The record describes a polycarbonate resin for optical parts."),
                keywords,
                frozenset(),
            ),
            0,
        )
        self.assertEqual(
            _relevance_score(
                self._source("The record describes a carbonised precursor for optical parts."),
                keywords,
                frozenset(),
            ),
            1,
        )


class AcademicTechnologyRelevanceTests(TestCase):
    """Long settings must not qualify papers that name none of the technology (#1078)."""

    TOPIC = "Self-healing polyurethane coatings for wind turbine blade leading edge protection"
    # The public issue supplies these setting suffixes, not the full aliases.
    ALIASES = (
        "Self-healing polyurethane coatings for leading edge erosion protection of wind turbine blades",
        "Self-healing polyurethane coatings for wind turbine blade rain erosion resistance",
    )

    @staticmethod
    def _source(source_id, title, summary=None):
        from academic_agent.evidence import EvidenceSource

        return EvidenceSource(
            source_id=source_id, title=title, url=f"https://example.org/{source_id}",
            publisher="Synthetic relevance control", accessed_date=date(2026, 12, 15),
            source_type="academic_paper",
            evidence_summary=summary or (
                f"{title}. This synthetic short abstract describes the subject named in the title."
            ),
        )

    def _coating_sources(self):
        # A4/A5/A7/A8 are verbatim public-issue titles. The positive titles and
        # all abstracts are synthetic; no private run's original data is claimed.
        titles = (
            ("A1", "Self-healing polyurethane coatings for wind turbine blade protection"),
            ("A2", "Self-healing polyurethane coating for controlled-release fertilizer"),
            ("A3", "Polyurethane coatings for leading edge erosion protection"),
            ("A4", "An Examination of Rotational Effects on Large Wind Turbine Blades"),
            ("A5", "Reliability-based lifetime fatigue damage assessment of offshore composite wind turbine blades"),
            ("A6", "Self-healing coatings for wind turbine blade rain erosion resistance"),
            ("A7", "Modeling the effect of wind speed and direction shear on utility-scale wind turbine power production"),
            ("A8", "Frequency support Scheme based on parametrized power curve for de-loaded "
             "Wind Turbine under various wind speed"),
        )
        return [self._source(source_id, title) for source_id, title in titles]

    def test_only_technology_papers_survive_the_long_setting_and_aliases(self):
        """The four public turbine-only titles must score zero; fertilizer coating stays."""
        from academic_agent.source_pipeline import _filter_by_relevance

        kept, removed = _filter_by_relevance(
            self._coating_sources(), self.TOPIC, min_score=3, min_keep=3, aliases=self.ALIASES,
        )
        self.assertEqual({source.source_id for source in kept}, {"A1", "A2", "A3", "A6"})
        self.assertEqual({source.source_id: score for source, score in removed},
                         {"A4": 0, "A5": 0, "A7": 0, "A8": 0})

    def test_zero_scores_remain_available_to_the_sparse_topic_fallback(self):
        """Returning -1 instead of zero would discard two of the three sparse hits."""
        from academic_agent.source_pipeline import _filter_by_relevance

        sources = [source for source in self._coating_sources() if source.source_id in {"A1", "A4", "A5"}]
        kept, removed = _filter_by_relevance(
            sources, self.TOPIC, min_score=3, min_keep=3, aliases=self.ALIASES,
        )
        self.assertEqual([source.source_id for source in kept], ["A1", "A4", "A5"])
        self.assertEqual(removed, [])

    def test_used_in_does_not_qualify_a_paper_without_the_technology(self):
        """A turbine paper saying 'was used' cannot qualify for carbon fibres."""
        from academic_agent.source_pipeline import _filter_by_relevance

        topic = "carbon fibres used in wind turbine blade leading edge protection"
        source = self._source(
            "A4", "An Examination of Rotational Effects on Large Wind Turbine Blades",
            "Blade element momentum theory was used to model wind turbine blade leading edge loads.",
        )

        kept, removed = _filter_by_relevance([source], topic, min_score=3, min_keep=0)

        self.assertEqual(kept, [])
        self.assertEqual(removed, [(source, 0)])

    def test_using_and_used_are_not_topic_keywords(self):
        """Seen live: a road-sign paper reached the limit on "using" alone (#1165)."""
        from academic_agent.source_pipeline import _topic_keywords

        keywords = _topic_keywords(
            "Energy-harvesting road infrastructure using embedded photovoltaic modules"
        )
        self.assertNotIn("using", keywords)
        self.assertNotIn("used", _topic_keywords("Roads used for energy harvesting"))
        self.assertIn("road", keywords)
        self.assertIn("photovoltaic", keywords)

    def test_using_does_not_carry_a_paper_over_the_relevance_limit(self):
        """The live road-sign paper scores 2 without "using", not the passing 3 (#1165)."""
        from academic_agent.source_pipeline import _filter_by_relevance

        topic = "Energy-harvesting road infrastructure using embedded photovoltaic modules"
        keepers = [
            self._source("K1", "Photovoltaic road pavement with embedded energy harvesting modules"),
            self._source("K2", "Solar photovoltaic modules embedded in road infrastructure for power generation"),
            self._source("K3", "Energy harvesting from photovoltaic road surfaces and embedded modules"),
        ]
        target = self._source(
            "T1",
            "Road asset detection on highways using vision models",
            "Road signs and equipment are detected in images of roads; "
            "the infrastructure is photographed near highways.",
        )

        kept, removed = _filter_by_relevance([*keepers, target], topic, min_score=3, min_keep=3)

        self.assertEqual({source.source_id for source in kept}, {"K1", "K2", "K3"})
        self.assertEqual(removed, [(target, 2)])

    def test_technology_words_share_the_setting_filter_guards(self):
        """Only an over-broad setting enables the gate, with two distinct useful words."""
        from academic_agent.source_pipeline import _topic_technology_words

        long_setting = "wind turbine blade protection"
        fourteen_words = "carbon fibres for wind turbine blade leading edge rain erosion protection offshore ocean severe"
        cases = (
            (self.TOPIC, {"self", "healing", "polyurethane", "coating"}),
            (self.ALIASES[0], {"self", "healing", "polyurethane", "coating"}),
            (self.ALIASES[1], {"self", "healing", "polyurethane", "coating"}),
            (f"carbon fibres for {long_setting}", {"carbon", "fibre"}),
            (f"carbon fibres in {long_setting}", {"carbon", "fibre"}),
            (f"carbon fibres applied to {long_setting}", {"carbon", "fibre"}),
            (f"carbon fibres used in {long_setting}", {"carbon", "fibre"}),
            (f"carbon fibres for paint in {long_setting}", {"carbon", "fibre", "paint"}),
            (fourteen_words, {"carbon", "fibre"}),
            (fourteen_words + " weather", set()),
            ("carbon fibres for wind turbine blades", set()),
            ("carbon fibres for novel advanced systems", set()),
            ("carbon fibres", set()),
            (f"advanced manufacturing for {long_setting}", set()),
            (f"polyurethane manufacturing for {long_setting}", set()),
            (f"fibres fibre for {long_setting}", set()),
            ("large language models in clinical medicine", set()),
            ("", set()),
        )
        for topic, expected in cases:
            with self.subTest(topic=topic):
                self.assertEqual(_topic_technology_words(topic), frozenset(expected))

    def test_technology_matches_only_at_a_word_start_in_title_or_abstract(self):
        """An embedded carbon is not technology evidence; singular prefixes are enough."""
        from academic_agent.source_pipeline import _relevance_score

        cases = (
            ("Wind turbine durability", "A polycarbonate shell surrounds the wind turbine under variable loading.", 0),
            ("Wind turbine durability", "A carbonised shell surrounds the wind turbine under variable loading.", 4),
            ("Wind turbine durability", "A fibre shell surrounds the wind turbine under variable loading conditions.", 4),
            ("Carbon-fibre wind turbine durability", "A shell surrounds the wind turbine under variable loading conditions.", 4),
        )
        for title, summary, expected in cases:
            with self.subTest(title=title, summary=summary):
                source = self._source("A1", title, summary)
                self.assertEqual(_relevance_score(
                    source, frozenset({"wind", "turbine"}), frozenset({"wind turbine"}),
                    technology_words=frozenset({"carbon", "fibre"}),
                ), expected)

    def test_title_without_latin_keywords_keeps_its_existing_score(self):
        """A non-Latin title must not be rejected for missing English technology words."""
        from academic_agent.source_pipeline import _relevance_score

        source = self._source(
            "A1", "风力涡轮机叶片研究",
            "This study examines wind turbine durability under variable loading conditions.",
        )
        self.assertEqual(_relevance_score(
            source, frozenset({"wind", "turbine"}), frozenset({"wind turbine"}),
            technology_words=frozenset({"carbon", "fibre"}),
        ), 4)

    def test_short_clinical_setting_keeps_main_scores_and_hard_exclusion(self):
        """The new zero-score gate must not soften an existing -1 domain mismatch."""
        from academic_agent.source_pipeline import (
            _filter_by_relevance, _relevance_score, _topic_bigrams,
            _topic_domain_keywords, _topic_keywords, _topic_technology_words,
        )

        topic = "large language models in clinical medicine"
        clinical = self._source("A1", "Large language models in clinical medicine")
        unrelated = self._source("A2", "Large language models for SQL injection")
        self.assertEqual(_topic_technology_words(topic), frozenset())
        for source, expected in ((clinical, 11), (unrelated, -1)):
            with self.subTest(source=source.source_id):
                self.assertEqual(_relevance_score(
                    source, _topic_keywords(topic), _topic_bigrams(topic), _topic_domain_keywords(topic),
                    technology_words=_topic_technology_words(topic),
                ), expected)
        kept, removed = _filter_by_relevance([clinical, unrelated], topic, min_score=3, min_keep=3)
        self.assertEqual(kept, [clinical])
        self.assertEqual(removed, [(unrelated, -1)])

    def test_each_reading_keeps_its_own_technology_and_the_best_score_wins(self):
        """An alias can admit a synonym that the canonical technology correctly scores zero."""
        from academic_agent.source_pipeline import _filter_by_relevance

        source = self._source("A1", "Carbon fibre reinforcement for wind turbine blades")
        alias = "carbon fibres for wind turbine blade leading edge protection"
        kept, removed = _filter_by_relevance([source], self.TOPIC, min_score=3, min_keep=0)
        self.assertEqual(kept, [])
        self.assertEqual(removed, [(source, 0)])
        for topic, aliases in ((self.TOPIC, (alias,)), (alias, (self.TOPIC,))):
            with self.subTest(topic=topic):
                kept, removed = _filter_by_relevance([source], topic, min_score=3, min_keep=0, aliases=aliases)
                self.assertEqual(kept, [source])
                self.assertEqual(removed, [])

    def test_patent_and_market_bypass_preserves_the_ungated_scores_and_selection(self):
        """Patent titles name inventions and market pages use shorthand; neither gets this gate."""
        from academic_agent.source_pipeline import (
            _filter_by_relevance, _relevance_score, _topic_bigrams, _topic_keywords,
        )

        sources = [source for source in self._coating_sources() if source.source_id in {"A4", "A5", "A7", "A8"}]
        for source_type in ("patent", "market_report"):
            with self.subTest(source_type=source_type):
                candidates = [source.model_copy(update={"source_type": source_type}) for source in sources]
                self.assertEqual([
                    _relevance_score(source, _topic_keywords(self.TOPIC), _topic_bigrams(self.TOPIC))
                    for source in candidates
                ], [7, 7, 4, 4])
                kept, removed = _filter_by_relevance(
                    candidates, self.TOPIC, min_score=3, min_keep=0, skip_domain_filter=True, aliases=self.ALIASES,
                )
                self.assertEqual(kept, candidates)
                self.assertEqual(removed, [])


class GenericWordRelevanceTests(TestCase):
    """A paper sharing only generic method words with the topic is not relevant (#1095).

    Seen live: a report on detecting wildfires from satellite images listed
    "Deep learning in neural networks: An overview", which names neither fire
    nor satellites, on "deep", "learning", "neural" and their phrases.
    """

    TOPIC = "Early wildfire detection using satellite imagery and deep learning"
    ALIASES = (
        "Early forest fire detection with satellite remote sensing and deep neural networks",
        "Deep learning-based active fire detection from Earth observation imagery",
    )
    OVERVIEW = (
        "A1", "Deep learning in neural networks: An overview",
        "This historical survey summarises work on deep learning in artificial neural "
        "networks, supervised and unsupervised.",
    )
    WILDFIRE_PAPERS = (
        ("A2", "Early wildfire detection from satellite imagery with deep learning",
         "We detect wildfire smoke in satellite imagery with a deep learning model."),
        ("A3", "Active fire detection in Sentinel-2 images using neural networks",
         "Deep neural networks find active fire pixels in Earth observation imagery."),
        # One specific word is enough: title-only results are common (#1105).
        ("A4", "Wildfire mapping with deep learning"),
    )

    @staticmethod
    def _papers(*rows):
        return [AcademicTechnologyRelevanceTests._source(*row) for row in rows]

    def _filter(self, rows, *, topic=TOPIC, aliases=ALIASES, min_keep=3):
        from academic_agent.source_pipeline import _filter_by_relevance

        kept, removed = _filter_by_relevance(
            self._papers(*rows), topic, min_score=3, min_keep=min_keep, aliases=aliases,
        )
        return {s.source_id for s in kept}, [(s.source_id, score) for s, score in removed]

    def test_a_paper_with_only_generic_words_scores_zero(self):
        self.assertEqual(
            self._filter((self.OVERVIEW, *self.WILDFIRE_PAPERS)), ({"A2", "A3", "A4"}, [("A1", 0)]),
        )

    def test_the_fallback_still_keeps_it_when_too_few_papers_pass(self):
        """The score is 0 and not -1, so a sparse topic loses nothing."""
        self.assertEqual(self._filter((self.OVERVIEW, self.WILDFIRE_PAPERS[0])), ({"A1", "A2"}, []))

    def test_an_alias_with_too_few_specific_words_uses_the_topics(self):
        """The best score wins, so an alias without the check would let the overview back in."""
        from academic_agent.source_pipeline import _topic_specific_words

        alias = "Wildfire detection with deep learning"
        self.assertEqual(_topic_specific_words(alias), frozenset())
        self.assertEqual(
            self._filter((self.OVERVIEW, *self.WILDFIRE_PAPERS), aliases=(*self.ALIASES, alias)),
            ({"A2", "A3", "A4"}, [("A1", 0)]),
        )

    def test_a_topic_of_method_words_only_is_scored_as_before(self):
        from academic_agent.source_pipeline import (
            _relevance_score, _topic_bigrams, _topic_keywords, _topic_specific_words,
        )

        topic = "large language models"
        words = _topic_specific_words(topic)
        self.assertEqual(words, frozenset())
        for source, expected in zip(self._papers(
            self.OVERVIEW, ("A5", "Large language models in medicine"),
        ), (0, 7), strict=True):
            with self.subTest(title=source.title):
                self.assertEqual(_relevance_score(
                    source, _topic_keywords(topic), _topic_bigrams(topic), specific_words=words,
                ), expected)

    def test_specific_words_leave_out_generic_plurals(self):
        from academic_agent.source_pipeline import _topic_specific_words

        self.assertEqual(
            _topic_specific_words(self.ALIASES[0]),
            frozenset({"early", "fire", "forest", "remote", "satellite", "sensing"}),
        )
        self.assertEqual(
            _topic_specific_words("Deep learning approaches for wildfire smoke"),
            frozenset({"wildfire", "smoke"}),
        )

    def test_a_singular_or_word_family_form_counts_as_the_topic_word(self):
        """The topic's "drones" is in "drone", and "lyophilization" in "lyophilized"."""
        for topic, title in (
            ("Crop drones with deep learning and neural networks", "Deep learning for a drone"),
            ("Vaccine lyophilization with deep learning", "Deep learning for lyophilized proteins"),
        ):
            with self.subTest(title=title):
                self.assertEqual(
                    self._filter([("A1", title)], topic=topic, aliases=(), min_keep=0), ({"A1"}, []),
                )

    def test_a_title_without_latin_words_is_scored_as_before(self):
        rows = [("A1", "深度学习综述", self.OVERVIEW[2])]
        self.assertEqual(self._filter(rows, min_keep=0), ({"A1"}, []))

    def test_a_specific_word_in_the_abstract_alone_is_enough(self):
        rows = [(
            "A1", "Deep learning in Earth sciences",
            "We train deep neural networks that map wildfire smoke plumes over whole continents.",
        )]
        self.assertEqual(self._filter(rows, aliases=(), min_keep=0), ({"A1"}, []))

    def test_patent_and_market_sources_bypass_the_check(self):
        from academic_agent.source_pipeline import _filter_by_relevance

        sources = self._papers(self.OVERVIEW)
        self.assertEqual(_filter_by_relevance(
            sources, self.TOPIC, min_score=3, min_keep=0, skip_domain_filter=True, aliases=self.ALIASES,
        ), (sources, []))


class CanonicalUrlPathEncodingTests(TestCase):
    """Canonical paths stay usable by the public URL check after decoding (#1163)."""

    def test_encoded_path_spaces_are_encoded_again(self):
        """Decoding an escaped space must not make a valid document URL unusable."""
        from academic_agent.source_pipeline import _canonical_url

        url = "https://www.energy.gov/files/Technology%20Strategy_0.pdf"
        self.assertEqual(_canonical_url(url), url)

    def test_plain_path_spaces_share_the_encoded_canonical_url(self):
        """A plain space and its escaped spelling must identify the same document."""
        from academic_agent.source_pipeline import _canonical_url

        self.assertEqual(
            _canonical_url("https://www.energy.gov/files/Technology Strategy_0.pdf"),
            "https://www.energy.gov/files/Technology%20Strategy_0.pdf",
        )

    def test_encoded_non_ascii_path_stays_encoded(self):
        """Decoded non-ASCII letters must not reach a URL check that rejects them."""
        from academic_agent.source_pipeline import _canonical_url

        url = "https://example.com/caf%C3%A9"
        self.assertEqual(_canonical_url(url), url)

    def test_legal_path_punctuation_is_unchanged(self):
        """Re-encoding must preserve punctuation that already forms a legal path."""
        from academic_agent.source_pipeline import _canonical_url

        url = "https://example.com/a,b(c)/d:e"
        self.assertEqual(_canonical_url(url), url)


class CanonicalUrlSessionTests(TestCase):
    """Session tokens in a link say nothing about which document it is (#1031)."""

    def test_patentscope_link_drops_jsessionid_and_cid(self):
        from academic_agent.source_pipeline import _canonical_url

        self.assertEqual(
            _canonical_url(
                "https://patentscope.wipo.int/search/en/detail.jsf;jsessionid=6E12ABCD"
                "?docId=US464101788&_cid=P20-XYZ"
            ),
            "https://patentscope.wipo.int/search/en/detail.jsf?docId=US464101788",
        )

    def test_jsessionid_is_dropped_on_any_host_in_any_case(self):
        from academic_agent.source_pipeline import _canonical_url

        self.assertEqual(
            _canonical_url("https://example.com/app;JSESSIONID=1A2B/page?id=3"),
            "https://example.com/app/page?id=3",
        )

    def test_cid_is_kept_off_patentscope(self):
        from academic_agent.source_pipeline import _canonical_url

        self.assertEqual(
            _canonical_url("https://example.com/page?_cid=7"),
            "https://example.com/page?_cid=7",
        )


class GooglePatentsLinkTests(TestCase):
    """A Google Patents link opens the English page, whatever language it had (#1073)."""

    def test_patent_page_in_any_language_is_linked_in_english(self):
        from academic_agent.source_pipeline import _canonical_url

        for tail in ("ko", "en", "enAug"):
            with self.subTest(tail=tail):
                self.assertEqual(
                    _canonical_url(f"https://patents.google.com/patent/EP3458710B1/{tail}"),
                    "https://patents.google.com/patent/EP3458710B1/en",
                )

    def test_other_google_patents_addresses_are_unchanged(self):
        from academic_agent.source_pipeline import _canonical_url

        for url in (
            "https://patents.google.com/patent/EP3458710B1",
            "https://patents.google.com/?q=battery",
        ):
            with self.subTest(url=url):
                self.assertEqual(_canonical_url(url), url)

    def test_patent_year_is_read_from_an_address_ending_with_the_number(self):
        from academic_agent.source_pipeline import _parse_patent_year

        self.assertEqual(
            _parse_patent_year("https://patents.google.com/patent/US20240089371A1"),
            2024,
        )


class PatentPublicationYearTests(TestCase):
    """The year comes from the number or a labelled date, never a filing date (#1536)."""

    _FILLER = " A perovskite solar cell module with a sealed barrier layer and printed electrodes."
    _SCOPE = "https://patentscope.wipo.int/search/en/detail.jsf?docId=CN123456789"
    _WO_PAGE = "https://patentscope.wipo.int/search/en/WO2022123456"
    _CN_PAGE = "https://patents.google.com/patent/CN111222333A/en"

    def _build(self, link: str, snippet: str = "", title: str = "Perovskite solar module", domain="patent"):
        source, reason = _web_source(
            {"title": title, "snippet": snippet + self._FILLER, "link": link},
            "P1", domain, date.today(), lambda _url: (True, ""),
        )
        assert source is not None, reason
        return source

    def _assert_year(self, expected: int | None, link: str, snippet: str = "", **kwargs):
        source = self._build(link, snippet, **kwargs)
        if expected is None:
            self.assertIsNone(source.published_date)
            self.assertNotIn("publication year", source.credibility_reason)
        else:
            self.assertEqual(source.published_date, date(expected, 1, 1))
            self.assertIn(f"; publication year: {expected}; ", source.credibility_reason)

    def test_year_of_each_kind_of_result(self):
        justia = "https://patents.justia.com/patent/"
        google = "https://patents.google.com/patent/"
        for expected, link, snippet, title in (
            (2022, self._SCOPE, "申请日 21.04.2021 公布日 31.10.2022", None),
            (2022, self._SCOPE, "公布日 31.10.2022 申请日 21.04.2021", None),
            (2022, self._SCOPE, "Filing Date 21.04.2021 Publication Date 31.10.2022", None),
            (None, self._SCOPE, "申请日 21.04.2021", None),
            (2022, self._WO_PAGE, "", None),
            (2022, self._WO_PAGE, "Filed 2020", None),
            (2022, self._SCOPE, "Filing Date 21.04.2021", "KR1020220123456 - Solar module"),
            (2022, justia + "20220123456", "In 2006, the panel found", None),
            (2021, justia + "11123456", "Filed: Jun 1, 2018 Date of Patent: Sep 14, 2021", None),
            (None, self._CN_PAGE, "Since 2009, solar cells have improved.", None),
            (None, google + "KR200412345Y1/en", "", None),
            (2022, google + "US20220123456A1/en", "Filed 2019", None),
            (2024, google + "US20240089371A1/en", "", None),
            (2024, google + "WO2024149278A1/en", "", None),
        ):
            with self.subTest(link=link, snippet=snippet):
                self._assert_year(expected, link, snippet, title=title or "Perovskite solar module")

    def test_each_label_and_date_form(self):
        for snippet in (
            "Publication Date 31.10.2022",
            "Date of Publication: 2022-10-31",
            "**Date of Patent**: Oct 31, 2022",
            "| Publication Date | 31 October 2022 |",
            "公布日 2022年10月31日",
            "公开日：2022-10-31",
            "公告日期 31.10.2022",
            "公開日 2022年10月31日",
        ):
            with self.subTest(snippet=snippet):
                self._assert_year(2022, self._CN_PAGE, snippet)

    def test_labelled_dates_of_different_years_give_no_year(self):
        self._assert_year(None, self._CN_PAGE, "公布日 2020-01-01 授权公告日 2022-01-01")

    def test_a_future_year_is_not_taken(self):
        future = date.today().year + 1
        self._assert_year(None, f"https://patents.google.com/patent/US{future}0123456A1/en")
        self._assert_year(None, self._CN_PAGE, f"Publication Date 31.10.{future}")

    def test_a_market_result_is_not_dated_from_its_excerpt(self):
        source = self._build(
            "https://www.reuters.com/technology/solar-module-news",
            "Publication Date 31.10.2022", domain="market",
        )
        self.assertIsNone(source.published_date)


class BackfilledCitationNoteTests(TestCase):
    """A count the backfill finds is stated in the note, with where it came from (#1035)."""

    _TOPIC = "solid-state battery electrolyte"

    def _collect(self):
        abstract = _LONG_ACADEMIC_ABSTRACT + " It studies the solid-state battery electrolyte."
        counts = {"10.1000/pm-1": 3065, "10.1000/pm-2": 1, "10.1000/pm-3": None}

        class PubMed(_NullPubMed):
            def search(self, *args, **kwargs) -> list:  # type: ignore[override]
                return [
                    {"title": f"Solid-state battery electrolyte {subject}", "abstract": abstract,
                     "doi": f"10.1000/pm-{index}", "pmid": str(index), "journal": "Nature Energy",
                     "pub_date": "2024-01-15"}
                    for index, subject in ((1, "interfaces"), (2, "dendrite growth"), (3, "ionic conductivity"))
                ]

        class OpenAlex(_NullOpenAlex):
            def search(self, *args, **kwargs) -> list:  # type: ignore[override]
                inverted: dict[str, list[int]] = {}
                for position, word in enumerate(abstract.split()):
                    inverted.setdefault(word, []).append(position)
                return [{
                    "title": "Solid-state battery electrolyte review", "doi": "https://doi.org/10.1000/oa-1",
                    "publication_date": "2024-01-15", "cited_by_count": 12, "topics": [],
                    "primary_location": {"source": {"display_name": "Journal of Power Sources"}},
                    "abstract_inverted_index": inverted,
                }]

            def fetch_citation_by_doi(self, doi: str) -> int | None:  # type: ignore[override]
                return counts.get(doi)

            def fetch_referenced_works(self, *args, **kwargs) -> list:
                return []

        collection = collect_source_collection(
            self._TOPIC,
            searcher=lambda _query: {"organic": []},
            crossref=MatchingCrossref(),
            openalex=OpenAlex(),
            s2=_NullS2(),
            pubmed=PubMed(),
            arxiv=_NullArXiv(),
            lens=_NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=8,
            accessed_date=date(2026, 12, 14),
        )
        return {str(source.doi): source for source in collection.academic_sources}

    def test_a_pubmed_note_states_the_count_the_backfill_found(self):
        sources = self._collect()
        self.assertEqual(sources["10.1000/pm-1"].citation_count, 3065)
        self.assertTrue(sources["10.1000/pm-1"].credibility_reason.endswith(
            "was peer reviewed. 3,065 citations (OpenAlex)."), sources["10.1000/pm-1"].credibility_reason)
        self.assertTrue(sources["10.1000/pm-2"].credibility_reason.endswith(
            "was peer reviewed. 1 citation (OpenAlex)."), sources["10.1000/pm-2"].credibility_reason)

    def test_a_note_with_its_citations_or_without_a_count_is_unchanged(self):
        sources = self._collect()
        self.assertTrue(sources["10.1000/oa-1"].credibility_reason.endswith(", 12 citations."),
                        sources["10.1000/oa-1"].credibility_reason)
        self.assertIsNone(sources["10.1000/pm-3"].citation_count)
        self.assertTrue(sources["10.1000/pm-3"].credibility_reason.endswith("was peer reviewed."),
                        sources["10.1000/pm-3"].credibility_reason)

    def test_the_backfilled_count_reads_in_chinese(self):
        from academic_agent.credibility_notes_zh import note_in_chinese

        note = self._collect()["10.1000/pm-1"].credibility_reason
        self.assertEqual(
            note_in_chinese(note),
            "已被 PubMed 收录（Nature Energy）。收录范围除研究论文外还包括社论、读者来信和评论，"
            "因此收录本身不能证明该记录经过同行评审。OpenAlex 统计被引 3,065 次。",
        )


class PaperAgeCredibilityNoteTests(TestCase):
    """Paper age in credibility notes uses whole years or days, never '3471d'."""

    def test_crossref_zero_citation_age_uses_years_days_or_unknown(self):
        from datetime import timedelta

        accessed = date(2026, 12, 13)
        abstract = _LONG_ACADEMIC_ABSTRACT + " It studies solid-state battery electrolytes."

        def build(days_ago: int | None):
            item: dict[str, object] = {
                "DOI": "10.1000/cr-age",
                "title": ["Solid-state battery electrolyte analysis"],
                "publisher": "Nature",
                "abstract": abstract,
                "is-referenced-by-count": 0,
            }
            if days_ago is not None:
                pub = accessed - timedelta(days=days_ago)
                item["published-print"] = {"date-parts": [[pub.year, pub.month, pub.day]]}

            class StubCrossref:
                def lookup_doi(self, doi: str):
                    return item

                def search_title(self, title: str, rows: int = 3):
                    return [item]

            source, reason = _academic_source(
                {"link": "https://doi.org/10.1000/cr-age", "title": "Solid-state battery electrolyte analysis", "snippet": abstract},
                "A1",
                StubCrossref(),
                accessed,
                "solid-state battery electrolyte",
            )
            self.assertIsNotNone(source, reason)
            return source.credibility_reason

        self.assertIn("0 citations 9 years after publication — ", build(3471))
        self.assertIn("0 citations 1 year after publication — ", build(365))
        self.assertIn("0 citations 200 days after publication — ", build(200))
        self.assertIn("0 citations after publication date unknown — ", build(None))

    def test_openalex_zero_citation_and_newly_published_age_wording(self):
        from datetime import timedelta

        accessed = date(2026, 12, 13)
        abstract = _LONG_ACADEMIC_ABSTRACT + " It studies solid-state battery electrolytes."
        inverted: dict[str, list[int]] = {}
        for idx, word in enumerate(abstract.split()):
            inverted.setdefault(word, []).append(idx)

        def build(days_ago: int | None):
            pub_str = (accessed - timedelta(days=days_ago)).isoformat() if days_ago is not None else ""
            work = {
                "title": "Solid-state battery electrolyte analysis",
                "doi": "https://doi.org/10.1000/oa-age",
                "publication_date": pub_str,
                "cited_by_count": 0,
                "primary_location": {"source": {"display_name": "Journal of Power Sources"}},
                "abstract_inverted_index": inverted,
            }
            from academic_agent.source_pipeline import _academic_source_from_openalex

            source, reason = _academic_source_from_openalex(
                work, "A1", accessed, "solid-state battery electrolyte", title_gate=lambda *_: True
            )
            self.assertIsNotNone(source, reason)
            return source.credibility_reason

        self.assertIn("0 citations 9 years after publication — ", build(3471))
        self.assertIn("0 citations 1 year after publication — ", build(365))
        self.assertIn("0 citations 200 days after publication — ", build(200))
        self.assertIn("0 citations after publication date unknown — ", build(None))
        self.assertIn("Newly published (45 days ago); 0 citations is expected, not a quality signal.", build(45))
        self.assertIn("Newly published (1 day ago); 0 citations is expected, not a quality signal.", build(1))


class PatentTitleGateWordsTests(TestCase):
    """Plural topic words, the run's aliases and generic words at the web patent title gate (#1022)."""

    TOPIC = "Domestic production of harmonic reducers for industrial robots"
    ALIASES = ("harmonic drive", "strain wave gearing")

    def _score(self, title, topic=TOPIC, aliases=ALIASES):
        from academic_agent.source_pipeline import _patent_title_score

        return _patent_title_score(title, topic, aliases=aliases)

    def test_patents_about_the_topic_pass_the_gate(self):
        for title in (
            "CN102489960A - Method for manufacturing harmonic reducer of robot",
            "US7453176B2 - Harmonic drive motor",
            "Robot arm assembly with harmonic drive",
            "US11198181B2 - Methods for fabricating strain wave gear flexsplines using metal additive manufacturing",
        ):
            with self.subTest(title=title):
                self.assertGreaterEqual(self._score(title), 2)

    def test_generic_words_alone_do_not_pass_the_gate(self):
        self.assertLess(self._score("PRODUCTION PROCESS CAPABLE OF INDUSTRIALLY SYNTHESIZING DYDROGESTERONE"), 2)
        self.assertLess(self._score("WHEAT-EAR POINT CLOUD SEGMENTATION METHOD BASED ON DEEP LEARNING",
                                    topic="federated learning for medical image segmentation", aliases=()), 2)

    def test_manner_terms_and_phrases_containing_them_score_nothing(self):
        from academic_agent.source_pipeline import _patent_title_score_for

        topic = "Solar-powered membrane distillation desalination for rural communities"
        self.assertEqual(
            _patent_title_score_for("WO2025002602 - STRUCTURE FOR A SOLAR-POWERED AIRCRAFT", topic),
            1,
        )
        self.assertEqual(
            _patent_title_score_for("Solar-driven membrane distillation desalination device", topic),
            8,
        )
        self.assertEqual(
            _patent_title_score_for("Photothermal membrane for solar desalination", topic),
            3,
        )

    def test_technology_compounds_with_assisted_and_based_still_pass_the_gate(self):
        from academic_agent.source_pipeline import _patent_title_score_for

        self.assertEqual(
            _patent_title_score_for(
                "WO/2016/083189 DEVICE FOR ROBOT-ASSISTED SURGERY",
                "Robotic-assisted surgery",
            ),
            4,
        )
        self.assertEqual(
            _patent_title_score_for(
                "US9704964B1 - Graphene-based device with liquid metal contacts",
                "graphene-based flexible electronics",
            ),
            3,
        )

    def test_a_plural_topic_word_matches_its_singular_and_look_alike_plurals_stay(self):
        from academic_agent.source_pipeline import _patent_title_score

        self.assertEqual(_patent_title_score("Battery pack housing", "sodium batteries"), 1)
        self.assertEqual(_patent_title_score("Robot gripper", "robots"), 1)
        self.assertEqual(_patent_title_score("Gasket seal", "gas"), 1)
        self.assertEqual(_patent_title_score("Analyser for blood", "blood analysis"), 1)

    def test_a_topic_word_in_its_own_plural_still_scores(self):
        from academic_agent.source_pipeline import _patent_title_score

        # As on main: flow, batteries and the pair "flow batteries".
        self.assertEqual(_patent_title_score("Redox flow batteries", "flow batteries for grid storage"), 4)
        self.assertEqual(_patent_title_score("Time series forecasting", "time series"), 4)
        self.assertEqual(_patent_title_score("Invasive species monitoring", "invasive species"), 4)

    def test_the_aliases_reach_the_web_patent_gate(self):
        from academic_agent.source_pipeline import _collect_domain

        def search(_query):
            return {"organic": [{
                "title": "US7453176B2 - Harmonic drive motor - Google Patents",
                "link": "https://patents.google.com/patent/US7453176B2/en",
                "snippet": _LONG_PATENT_SNIPPET + " A harmonic drive motor for robot joints.",
            }]}

        kwargs = dict(minimum_sources=0, maximum_sources=3)
        args = ("patent", ["harmonic reducer patent"], search, MatchingCrossref(), lambda url: (True, ""),
                date(2026, 12, 14), self.TOPIC)
        without, _ = _collect_domain(*args, **kwargs)
        with_aliases, _ = _collect_domain(*args, research_aliases=self.ALIASES, **kwargs)
        self.assertEqual(without, [])
        self.assertEqual([s.title for s in with_aliases], ["US7453176B2 - Harmonic drive motor - Google Patents"])

    def test_lyophilization_matches_lyophilized_in_patent_gate_and_relevance_score(self):
        """#1125: -ize/-ise family words match across inflectional forms."""
        from academic_agent.source_pipeline import (
            _patent_title_score,
            _relevance_score,
            _topic_bigrams,
            _topic_keywords,
            _word_forms,
        )

        topic = "Lyophilization of lipid nanoparticles for ambient-temperature storage of mRNA vaccines"
        self.assertGreaterEqual(
            _patent_title_score(
                "WO2023021421A1 - Low-dose lyophilized rna vaccines and methods for preparing and using the same",
                topic,
            ),
            2,
        )
        self.assertGreaterEqual(
            _patent_title_score(
                "US20230310323A1 - Co-lyophilized rna and nanostructured lipid carrier",
                topic,
            ),
            2,
        )

        from types import SimpleNamespace

        trial = SimpleNamespace(
            title="Safety, Reactogenicity, and Immunogenicity Study of a Lyophilized COVID-19 mRNA Vaccine",
            evidence_summary="",
        )
        self.assertEqual(
            _relevance_score(trial, _topic_keywords(topic), _topic_bigrams(topic)),
            2,
        )

        self.assertEqual(_word_forms("lyophilization"), ("lyophilization", "lyophiliz", "lyophilis"))
        self.assertEqual(_word_forms("utilization"), ("utilization",))
        self.assertEqual(_word_forms("promise"), ("promise",))

        gas_source = SimpleNamespace(title="Gasoline sensor calibration", evidence_summary="")
        self.assertEqual(
            _relevance_score(
                gas_source,
                _topic_keywords("gas sensor"),
                _topic_bigrams("gas sensor"),
            ),
            2,
        )

    def test_patent_title_score_matches_long_ing_base_without_widening_papers(self):
        """#1839: -ing topic words with >=5 letters before -ing match their base in patent titles only."""
        from types import SimpleNamespace

        from academic_agent.source_pipeline import (
            _patent_title_score,
            _patent_title_score_for,
            _relevance_score,
            _topic_bigrams,
            _topic_keywords,
        )

        topic = "Machine learning weather forecasting models"
        title = "US12205029B2 - Increasing accuracy and resolution of weather forecasts using deep generative models"
        self.assertEqual(_patent_title_score_for(title, topic), 4)
        self.assertEqual(_patent_title_score(title, topic), 4)
        self.assertEqual(_patent_title_score_for("Quantum computer architecture", "quantum computing"), 4)
        # Only four letters stand before "-ing" in "coating", so "coat rack" does not match.
        self.assertEqual(_patent_title_score_for("Coat rack assembly", "coating"), 0)

        # Paper relevance scoring stays unchanged: "forecasts" does not match "forecasting".
        paper = SimpleNamespace(
            title="Increasing accuracy and resolution of weather forecasts",
            evidence_summary="",
        )
        self.assertEqual(
            _relevance_score(paper, _topic_keywords(topic), _topic_bigrams(topic)),
            1,
        )


class NativeTitleTermTests(TestCase):
    """A title in the reader's own language is judged by the topic as it was typed (#1767)."""

    TOPIC = "harmonic reducers for robots"
    TYPED = "机器人谐波减速器"
    PATENT_TITLE = "一种谐波减速器及其柔轮"
    MARKET_TITLE = "国产谐波减速器厂商扩大产能"

    def _collect(self, domain, title, typed_topic, topic=TOPIC):
        from academic_agent.source_pipeline import _collect_domain

        link, snippet = {
            "patent": ("https://patents.google.com/patent/CN102489960A/zh", _LONG_PATENT_SNIPPET),
            "market": ("https://www.reuters.com/technology/native-title", _LONG_MARKET_SNIPPET),
        }[domain]
        return _collect_domain(
            domain, ["q"], lambda _query: {"organic": [{"title": title, "link": link, "snippet": snippet}]},
            MatchingCrossref(), lambda _url: (True, ""), date(2026, 12, 31), topic,
            minimum_sources=0, maximum_sources=3, typed_topic=typed_topic,
        )

    def _assert_kept(self, title, typed_topic):
        from academic_agent.source_pipeline import _filter_by_relevance

        for domain, min_score in (("patent", 1), ("market", 2)):
            with self.subTest(domain=domain, title=title):
                without, _audits = self._collect(domain, title, "")
                self.assertEqual(without, [])
                sources, _audits = self._collect(domain, title, typed_topic)
                self.assertEqual(len(sources), 1)
                # min_keep=0, so only the score can keep the source.
                options = dict(min_score=min_score, min_keep=0, skip_domain_filter=True)
                kept, removed = _filter_by_relevance(sources, self.TOPIC, typed_topic=typed_topic, **options)
                self.assertEqual((kept, removed), (sources, []))
                kept, removed = _filter_by_relevance(sources, self.TOPIC, **options)
                self.assertEqual(kept, [])

    def test_chinese_titles_that_share_two_terms_pass_all_three_places(self):
        self._assert_kept(self.PATENT_TITLE, self.TYPED)
        self._assert_kept(self.MARKET_TITLE, self.TYPED)

    def test_japanese_korean_and_russian_titles_pass_in_the_same_way(self):
        for title, typed_topic in (
            ("ロボット向けハーモニックドライブの量産", "協働ロボット用ハーモニックドライブ減速機"),
            ("하모닉 감속기 국산화 양산", "로봇용 하모닉 감속기"),
            ("Волновой редуктор промышленного робота", "Волновые редукторы для промышленных роботов"),
        ):
            self._assert_kept(title, typed_topic)

    def test_one_shared_term_or_only_common_pairs_leave_a_title_out(self):
        for title, typed_topic in (
            ("行星减速电机", self.TYPED),
            ("智能化制造", "谐波减速器智能制造"),
        ):
            for domain in ("patent", "market"):
                with self.subTest(domain=domain, title=title):
                    sources, audits = self._collect(domain, title, typed_topic)
                    self.assertEqual(sources, [])
                    self.assertEqual(sum(len(audit.rejected_reasons) for audit in audits), 1)

    def test_a_topic_typed_in_english_changes_nothing(self):
        from academic_agent.source_pipeline import _native_terms

        self.assertEqual(_native_terms(self.TOPIC), frozenset())
        for domain in ("patent", "market"):
            for title in (self.PATENT_TITLE, "Harmonic reducer for robot joints", "Garden furniture catalogue"):
                with self.subTest(domain=domain, title=title):
                    self.assertEqual(
                        self._collect(domain, title, self.TOPIC), self._collect(domain, title, ""),
                    )


class OpenAlexRecencySplitTests(TestCase):
    """OpenAlex cited track recency split and leap-day cutoff handling (#1634)."""

    def _make_work(self, idx: int, pub_date: str, citations: int) -> dict:
        abstract = (
            _LONG_ACADEMIC_ABSTRACT
            + f" Solid-state battery electrolyte study number {idx} covering fabrication."
        )
        inverted: dict[str, list[int]] = {}
        for pos, word in enumerate(abstract.split()):
            inverted.setdefault(word, []).append(pos)
        titles = {
            1: "Solid-state battery electrolyte oxide sintering furnace kinetics",
            2: "Solid-state battery electrolyte sulfide ceramic interface stability",
            3: "Solid-state battery electrolyte garnet pellet thermal densification",
            4: "Solid-state battery electrolyte halide membrane conductivity study",
            5: "Solid-state battery electrolyte polymer hybrid dendrite suppression",
        }
        return {
            "id": f"https://openalex.org/W{idx}",
            "title": titles[idx],
            "doi": f"https://doi.org/10.1000/oa-split-{idx}",
            "publication_date": pub_date,
            "cited_by_count": citations,
            "primary_location": {"source": {"display_name": "Journal of Power Sources"}},
            "abstract_inverted_index": inverted,
        }

    def _run_collect(
        self,
        cited_works: list[dict],
        max_sources: int,
        today: date,
        accessed_date: date | None = None,
    ):
        from unittest.mock import patch
        from academic_agent import source_pipeline

        class _FakeOA:
            def search_recent(self, topic, since_year, rows, *, in_abstract=False):
                return []

            def search(self, topic, rows):
                return list(cited_works)

            def fetch_referenced_works(self, *args, **kwargs):
                return []

        class _Empty:
            def search(self, topic, rows):
                return []

        class _FakeDate(date):
            @classmethod
            def today(cls):
                return today

        with patch.object(source_pipeline, "date", _FakeDate):
            accepted, _audits = source_pipeline._collect_academic_primary(
                "solid-state battery electrolyte",
                _FakeOA(),
                _Empty(),
                accessed_date or today,
                maximum_sources=max_sources,
                pubmed=_Empty(),
                arxiv=_Empty(),
            )
        return accepted

    def test_five_papers_three_slots_prefers_recent_then_top_older(self) -> None:
        works = [
            self._make_work(1, "2009-05-01", 5200),
            self._make_work(2, "2012-06-01", 3100),
            self._make_work(3, "2014-07-01", 1900),
            self._make_work(4, "2023-03-01", 240),
            self._make_work(5, "2024-04-01", 120),
        ]
        # Force title gate open on synthetic distinct titles to isolate recency split order.
        from unittest.mock import patch
        from academic_agent import source_pipeline

        with patch.object(source_pipeline, "_title_matches_topic", return_value=True):
            accepted = self._run_collect(works, max_sources=3, today=date(2026, 12, 1))
        self.assertEqual([s.published_date.year for s in accepted], [2023, 2024, 2009])

    def test_fewer_papers_than_slots_keeps_older_papers(self) -> None:
        works = [
            self._make_work(1, "2009-05-01", 5200),
            self._make_work(4, "2023-03-01", 240),
        ]
        from unittest.mock import patch
        from academic_agent import source_pipeline

        with patch.object(source_pipeline, "_title_matches_topic", return_value=True):
            accepted = self._run_collect(works, max_sources=5, today=date(2026, 12, 1))
        self.assertEqual([s.published_date.year for s in accepted], [2023, 2009])

    def test_leap_day_cutoff_does_not_raise_value_error(self) -> None:
        works = [
            self._make_work(1, "2020-02-28", 500),
            self._make_work(4, "2025-03-01", 100),
        ]
        from unittest.mock import patch
        from academic_agent import source_pipeline

        with patch.object(source_pipeline, "_title_matches_topic", return_value=True):
            accepted = self._run_collect(
                works,
                max_sources=3,
                today=date(2028, 2, 29),
                accessed_date=date(2026, 12, 1),
            )
        self.assertEqual([s.published_date.year for s in accepted], [2025, 2020])


class CrossrefPublishedDateFallbackTests(TestCase):
    """Accept Crossref records already published online when print is in the future (#1633)."""

    def _build_source(self, doi: str, item: dict, accessed_date: date):
        from academic_agent.source_pipeline import _academic_source

        class _FakeCrossref:
            def lookup_doi(self, _doi):
                return item

        return _academic_source(
            {
                "title": item["title"][0],
                "link": f"https://doi.org/{doi}",
                "snippet": _LONG_ACADEMIC_ABSTRACT,
            },
            "A1",
            _FakeCrossref(),
            accessed_date,
            "solid-state battery electrolyte",
        )

    def test_future_print_falls_back_to_past_online_date(self) -> None:
        from academic_agent.source_pipeline import _published_date

        doi = "10.1000/online-first"
        item = {
            "DOI": doi,
            "title": ["Solid-state battery electrolyte conductivity study"],
            "publisher": "Elsevier",
            "abstract": _LONG_ACADEMIC_ABSTRACT + " Solid-state battery electrolyte study.",
            "published-print": {"date-parts": [[2027, 2]]},
            "published-online": {"date-parts": [[2026, 10, 3]]},
            "is-referenced-by-count": 4,
        }
        as_of = date(2026, 12, 1)
        self.assertEqual(_published_date(item, as_of=as_of), date(2026, 10, 3))
        source, reason = self._build_source(doi, item, as_of)
        self.assertIsNotNone(source, reason)
        self.assertEqual(source.published_date, date(2026, 10, 3))

    def test_all_future_dates_are_still_refused(self) -> None:
        from academic_agent.source_pipeline import _published_date

        doi = "10.1000/all-future"
        item = {
            "DOI": doi,
            "title": ["Solid-state battery electrolyte conductivity study"],
            "publisher": "Elsevier",
            "abstract": _LONG_ACADEMIC_ABSTRACT + " Solid-state battery electrolyte study.",
            "published-print": {"date-parts": [[2027, 2]]},
            "published-online": {"date-parts": [[2027, 1, 15]]},
            "is-referenced-by-count": 1,
        }
        as_of = date(2026, 12, 1)
        self.assertEqual(_published_date(item, as_of=as_of), date(2027, 2, 1))
        source, reason = self._build_source(doi, item, as_of)
        self.assertIsNone(source)
        self.assertEqual(reason, "Crossref publication date is in the future")

    def test_two_past_dates_keep_print_date(self) -> None:
        from academic_agent.source_pipeline import _published_date

        doi = "10.1000/two-past"
        item = {
            "DOI": doi,
            "title": ["Solid-state battery electrolyte conductivity study"],
            "publisher": "Elsevier",
            "abstract": _LONG_ACADEMIC_ABSTRACT + " Solid-state battery electrolyte study.",
            "published-print": {"date-parts": [[2026, 8, 1]]},
            "published-online": {"date-parts": [[2026, 6, 10]]},
            "is-referenced-by-count": 2,
        }
        as_of = date(2026, 12, 1)
        self.assertEqual(_published_date(item, as_of=as_of), date(2026, 8, 1))
        self.assertEqual(_published_date(item), date(2026, 8, 1))
        source, reason = self._build_source(doi, item, as_of)
        self.assertIsNotNone(source, reason)
        self.assertEqual(source.published_date, date(2026, 8, 1))


class CrossrefWebTitleMatchingTests(TestCase):
    def _client(self, *, by_doi=None, by_title=None):
        class _FakeCR:
            last_error = None

            def lookup_doi(self, doi: str):
                return (by_doi or {}).get(doi)

            def search_title(self, title: str):
                return list(by_title or [])

        return _FakeCR()

    def test_picks_exact_paper_over_earlier_subset_book(self) -> None:
        from academic_agent.source_pipeline import _resolve_crossref_item

        book = {"DOI": "10.1000/book", "title": ["Solid-state battery separators"], "is-referenced-by-count": 412}
        paper = {
            "DOI": "10.1000/paper",
            "title": ["Stack pressure and dendrite growth in ceramic solid-state battery separators"],
            "is-referenced-by-count": 2,
        }
        item, reason = _resolve_crossref_item(
            {"title": "Stack pressure and dendrite growth in ceramic solid-state battery separators"},
            self._client(by_title=[book, paper]),
        )
        self.assertEqual(reason, "")
        self.assertIs(item, paper)

    def test_refuses_subset_book_and_different_casting_method(self) -> None:
        from academic_agent.source_pipeline import _resolve_crossref_item

        book = {"DOI": "10.1000/book", "title": ["Solid-state battery separators"]}
        item, reason = _resolve_crossref_item(
            {"title": "Stack pressure and dendrite growth in ceramic solid-state battery separators"},
            self._client(by_title=[book]),
        )
        self.assertIsNone(item)
        self.assertIn("no Crossref metadata matched title", reason)

        tape = {"DOI": "10.1000/tape", "title": ["Ceramic solid-state battery separators made by tape casting"]}
        item, reason = _resolve_crossref_item(
            {"title": "Ceramic solid-state battery separators made by freeze casting"},
            self._client(by_title=[tape]),
        )
        self.assertIsNone(item)
        self.assertIn("no Crossref metadata matched title", reason)

    def test_strips_pdf_and_site_affixes_and_matches_truncated_title(self) -> None:
        from academic_agent.source_pipeline import _resolve_crossref_item

        paper = {
            "DOI": "10.1000/paper",
            "title": ["Stack pressure and dendrite growth in ceramic solid-state battery separators"],
        }
        for web_title in [
            "Stack pressure and dendrite growth in ceramic solid-state battery separators",
            "[PDF] Stack pressure and dendrite growth in ceramic solid-state battery separators",
            "Stack pressure and dendrite growth in ceramic solid-state battery separators - ScienceDirect",
            "[PDF] Stack pressure and dendrite growth in ceramic solid-state battery separators | Nature",
            "Stack pressure and dendrite growth in ceramic solid-sta ...",
        ]:
            with self.subTest(web_title=web_title):
                item, reason = _resolve_crossref_item(
                    {"title": web_title},
                    self._client(by_title=[paper]),
                )
                self.assertEqual(reason, "")
                self.assertIs(item, paper)

    def test_picks_closest_truncated_candidate_not_first(self) -> None:
        from academic_agent.source_pipeline import _resolve_crossref_item

        longer = {
            "DOI": "10.1000/longer",
            "title": ["Stack pressure and dendrite growth in ceramic solid-state battery separators for grid storage"],
        }
        closer = {
            "DOI": "10.1000/closer",
            "title": ["Stack pressure and dendrite growth in ceramic solid-state battery separators"],
        }
        item, reason = _resolve_crossref_item(
            {"title": "Stack pressure and dendrite growth in ceramic solid-sta ..."},
            self._client(by_title=[longer, closer]),
        )
        self.assertEqual(reason, "")
        self.assertIs(item, closer)

    def test_rejects_unrelated_doi_from_snippet(self) -> None:
        from academic_agent.source_pipeline import _resolve_crossref_item

        cited_other = {"DOI": "10.1000/cited", "title": ["Completely unrelated review of polymer electrolytes"]}
        item, reason = _resolve_crossref_item(
            {
                "title": "Stack pressure and dendrite growth in ceramic solid-state battery separators",
                "link": "https://example.org/paper",
                "snippet": "Building on earlier work (https://doi.org/10.1000/cited).",
            },
            self._client(by_doi={"10.1000/cited": cited_other}, by_title=[]),
        )
        self.assertIsNone(item)
        self.assertIn("no Crossref metadata matched title", reason)

    def test_prefers_whole_title_over_shortened_and_matches_subscripts_and_two_part_sites(self) -> None:
        from academic_agent.source_pipeline import _resolve_crossref_item

        full_review = {
            "DOI": "10.1000/review",
            "title": ["Solid sorbents for direct air capture – a review"],
        }
        base_only = {
            "DOI": "10.1000/base",
            "title": ["Solid sorbents for direct air capture"],
        }
        part_one = {
            "DOI": "10.1000/part1",
            "title": ["Solid sorbents for direct air capture - Part I"],
        }
        part_two = {
            "DOI": "10.1000/part2",
            "title": ["Solid sorbents for direct air capture - Part II"],
        }
        co2_paper = {
            "DOI": "10.1000/co2",
            "title": ["Solid sorbents for direct air capture at high CO<sub>2</sub> loading"],
        }

        cases = [
            ("Solid sorbents for direct air capture – a review", [full_review], full_review),
            ("Solid sorbents for direct air capture – a review", [full_review, base_only], full_review),
            ("Solid sorbents for direct air capture – a review", [base_only, full_review], full_review),
            ("Solid sorbents for direct air capture - Part II", [part_one, part_two, base_only], part_two),
            ("Solid sorbents for direct air capture at high CO2 loading", [co2_paper], co2_paper),
            ("Solid sorbents for direct air capture | Nature Energy | Springer Nature", [base_only], base_only),
            ("(PDF) Solid sorbents for direct air capture", [base_only], base_only),
        ]
        for web_title, candidates, expected in cases:
            with self.subTest(web_title=web_title):
                item, reason = _resolve_crossref_item(
                    {"title": web_title},
                    self._client(by_title=candidates),
                )
                self.assertEqual(reason, "")
                self.assertIs(item, expected)

        # Whole-title match from search beats shortened-title match from a cited DOI.
        item, reason = _resolve_crossref_item(
            {
                "title": "Solid sorbents for direct air capture – a review",
                "link": "https://doi.org/10.1000/base",
            },
            self._client(by_doi={"10.1000/base": base_only}, by_title=[full_review]),
        )
        self.assertEqual(reason, "")
        self.assertIs(item, full_review)


class AFailedWebSearchKeepsWhatTheOthersFound(TestCase):
    """One query of a pass can fail after its retries while the others are answered."""

    SITES = ("reuters.com", "bloomberg.com", "ft.com", "cnbc.com", "wsj.com")

    REPORTS = ("grandviewresearch.com", "idtechex.com", "marketsandmarkets.com", "gminsights.com", "bnef.com")

    def _collect(self, fails, market_sites=SITES):
        """The whole collector; ``fails(domain, n, query)`` picks the failing queries, n from 1.

        Every answered patent or market query finds one source of its own.
        """
        asked: dict[str, list[str]] = {"patent": [], "market": [], "news": []}

        def search(query: str) -> dict:
            if " DOI" in query or "review journal" in query or "efficiency stability" in query:
                return fake_search(query)
            domain = (
                "patent" if "site:pat" in query
                else "news" if "launch news" in query or "press release" in query
                else "market"
            )
            asked[domain].append(query)
            n = len(asked[domain])
            if fails(domain, n, query):
                raise SourceCollectionError(
                    f"Tavily search failed for {query!r} after 3 attempts: HTTP Error 503"
                )
            if domain == "patent":
                return {"organic": [{
                    "title": f"Test commercialization patent record {'abcdefgh'[n]}",
                    "link": f"https://patents.google.com/patent/US1000000{n}",
                    "snippet": _LONG_PATENT_SNIPPET,
                }]}
            site = market_sites[n % len(market_sites)]
            return {"organic": [{
                "title": f"Test commercialization operator {'abcdefghijkl'[n]} signs contract",
                "link": f"https://www.{site}/technology/{domain}-{'abcdefghijkl'[n] * 5}",
                "snippet": f"Operator number {n}. {_LONG_MARKET_SNIPPET}",
            }]}

        collection = collect_source_collection(
            "Test commercialization topic", searcher=search, crossref=MatchingCrossref(),
            openalex=_NullOpenAlex(), s2=_NullS2(), pubmed=_NullPubMed(), arxiv=_NullArXiv(),
            lens=_NullLens(), url_checker=lambda url: (True, ""),
            minimum_sources=3, maximum_sources=3, accessed_date=date(2026, 6, 30),
        )
        return collection, asked

    @staticmethod
    def _failed_queries(collection) -> list[str]:
        return [
            row.query for row in collection.audit
            if any("HTTP Error 503" in reason for reason in row.rejected_reasons)
        ]

    def test_every_other_query_still_gives_its_sources(self) -> None:
        healthy, _asked = self._collect(lambda *_: False)
        self.assertEqual((len(healthy.patent_sources), len(healthy.market_sources)), (3, 3))
        self.assertIn("searched successfully", healthy.crew_inputs()["retrieval_notice"])

        for domain, n in (("patent", 2), ("patent", 3), ("market", 1), ("market", 2), ("market", 3)):
            with self.subTest(domain=domain, n=n):
                collection, asked = self._collect(lambda d, i, _q, failing=(domain, n): (d, i) == failing)
                self.assertEqual(len(collection.patent_sources), 3)
                self.assertEqual(len(collection.market_sources), 3)
                self.assertEqual(self._failed_queries(collection), [asked[domain][n - 1]])
                self.assertEqual(collection.failed_domains, {})
                notice = collection.crew_inputs()["retrieval_notice"]
                self.assertIn(f"some of the searches for the {domain} evidence", notice)
                self.assertIn("Evidence Limitations", notice)
                self.assertNotIn("searched successfully", notice)

    def test_a_backend_that_is_down_is_asked_twice_and_named(self) -> None:
        for domain in ("patent", "market"):
            with self.subTest(domain=domain):
                collection, asked = self._collect(lambda d, _n, _q, failing=domain: d == failing)
                self.assertEqual(len(asked[domain]), 2)
                self.assertEqual(self._failed_queries(collection), asked[domain])
                self.assertEqual(list(collection.failed_domains), [domain])
                notice = collection.crew_inputs()["retrieval_notice"]
                self.assertIn(f"the {domain} evidence domain(s) could not be searched", notice)
                self.assertNotIn("some of the searches", notice)

    def test_two_failures_in_a_row_end_a_pass_and_keep_its_sources(self) -> None:
        collection, asked = self._collect(lambda d, n, _q: d == "patent" and n > 1)
        self.assertEqual(len(asked["patent"]), 3)
        self.assertEqual(len(collection.patent_sources), 1)
        self.assertEqual(collection.failed_domains, {})

    def test_a_failed_company_news_pass_is_recorded(self) -> None:
        # Only market reports found, so the company-news pass runs.
        collection, asked = self._collect(lambda d, _n, _q: d == "news", self.REPORTS)
        self.assertEqual(len(asked["news"]), 2)
        self.assertEqual(self._failed_queries(collection), asked["news"])
        self.assertEqual(collection.failed_domains, {})
        self.assertIn(
            "some of the searches for the market evidence",
            collection.crew_inputs()["retrieval_notice"],
        )

    def test_the_retrieval_health_page_counts_the_failed_search(self) -> None:
        from api.retrieval_health import run_lanes

        collection, _asked = self._collect(lambda d, n, _q: (d, n) == ("market", 2))
        lanes = run_lanes(collection.model_dump(mode="json"))
        self.assertEqual(lanes["market web search"], {"empty": False, "failed": True})
        self.assertFalse(lanes["patent web search"]["failed"])


class _FailingPrimaryClient:
    """Stub primary database client that returns no records and sets last_error."""

    def __init__(self, last_error: str | None = None, *, api_key: str = "") -> None:
        self.last_error = last_error
        self.api_key = api_key

    def search(self, *args, **kwargs):
        return []

    search_recent = search_by_topic = fetch_works_by_ids = search

    def fetch_referenced_works(self, *args, **kwargs):
        return []

    def get_mesh_terms(self, *args, **kwargs):
        return []


class ADatabaseFailureReachesTheWriters(TestCase):
    """Refusals or failures from primary databases reach crew_inputs()['retrieval_notice']."""

    def _collect_with(self, *, openalex=None, s2=None, pubmed=None, arxiv=None, lens=None):
        return collect_source_collection(
            "Test commercialization topic",
            searcher=fake_search,
            crossref=MatchingCrossref(),
            openalex=openalex or _NullOpenAlex(),
            s2=s2 or _NullS2(),
            pubmed=pubmed or _NullPubMed(),
            arxiv=arxiv or _NullArXiv(),
            lens=lens or _NullLens(),
            url_checker=lambda url: (True, ""),
            minimum_sources=3,
            maximum_sources=3,
            accessed_date=date(2026, 6, 30),
        )

    def test_each_academic_database_failure_reaches_retrieval_notice(self) -> None:
        from academic_agent.source_clients import (
            ARXIV_RATE_LIMITED,
            OPENALEX_RATE_LIMITED,
            PUBMED_RATE_LIMITED,
            S2_RATE_LIMITED,
        )

        healthy = self._collect_with()
        self.assertIn("searched successfully", healthy.crew_inputs()["retrieval_notice"])

        for client_name, error in (
            ("openalex", OPENALEX_RATE_LIMITED),
            ("s2", S2_RATE_LIMITED),
            ("pubmed", PUBMED_RATE_LIMITED),
            ("arxiv", ARXIV_RATE_LIMITED),
        ):
            with self.subTest(client=client_name):
                collection = self._collect_with(**{client_name: _FailingPrimaryClient(error)})
                notice = collection.crew_inputs()["retrieval_notice"]
                self.assertIn("PARTIAL RETRIEVAL FAILURE", notice)
                self.assertIn("some of the searches for the academic evidence", notice)
                self.assertNotIn("searched successfully", notice)

    def test_lens_failure_with_key_reaches_notice_while_missing_key_stays_silent(self) -> None:
        from api.retrieval_health import run_lanes

        # Unconfigured Lens.org (empty api_key) must remain silent.
        unconfigured = self._collect_with(lens=_FailingPrimaryClient(None, api_key=""))
        self.assertIn("searched successfully", unconfigured.crew_inputs()["retrieval_notice"])

        # Configured Lens.org whose search failed must warn the writers and count in retrieval health.
        failing_lens = self._collect_with(
            lens=_FailingPrimaryClient("HTTP 401 unauthorized", api_key="configured-key")
        )
        notice = failing_lens.crew_inputs()["retrieval_notice"]
        self.assertIn("PARTIAL RETRIEVAL FAILURE", notice)
        self.assertIn("some of the searches for the patent evidence", notice)
        self.assertNotIn("searched successfully", notice)
        lanes = run_lanes(failing_lens.model_dump(mode="json"))
        self.assertEqual(lanes["Lens.org"], {"empty": True, "failed": True})


class TheWriterIsToldWhichSearchesWereSent(TestCase):
    PLANNED = {domain: [f"{domain} {number}" for number in range(1, 7)] for domain in ("academic", "patent", "market")}
    INPUTS = {"A": "academic_search_queries_json", "P": "patent_search_queries_json", "M": "market_search_queries_json"}

    def _told(self, **sent):
        """The lists of a run that logged these rows, by prefix, as both functions give them."""
        source = EvidenceSource(
            source_id="A1", title="A study", source_type="academic_paper", publisher="Journal",
            accessed_date=date(2026, 11, 20), credibility_tier="high",
            credibility_reason="A record made for this test.",
            evidence_summary="A study of a solid electrolyte, summed up in a sentence that is long enough to keep.",
            doi="10.1000/a1",
        )
        collection = SourceCollection(
            topic="solid electrolyte", collected_at="2026-11-20T00:00:00Z", academic_sources=[source],
            **{f"{domain}_queries": queries for domain, queries in self.PLANNED.items()},
            audit=[SearchAudit(domain=domain, query=query, result_count=1)
                   for domain, queries in sent.items() for query in queries],
        )
        inputs = collection.crew_inputs()
        told = {prefix: json.loads(inputs[name]) for prefix, name in self.INPUTS.items()}
        self.assertEqual(told, {prefix: collection.queries_for_prefix(prefix) for prefix in told})
        self.assertEqual(collection.patent_queries, self.PLANNED["patent"])
        return told

    def test_a_search_that_stopped_early_lists_what_it_sent(self):
        told = self._told(patent=["patent 1", "patent 2", "patent 1"])
        self.assertEqual(told["P"], ["patent 1", "patent 2"])
        # No row of these domains: the plan, as before.
        self.assertEqual((told["A"], told["M"]), (self.PLANNED["academic"], self.PLANNED["market"]))

    def test_a_database_is_named(self):
        told = self._told(
            academic=["[OA-Recent] ion", "[OA-Recent-Abstract] ion", "[OA-Cited] ion", "[OA-Syn] salt", "[S2] ion", "[PubMed] ion", "[arXiv] ion",
                      "[PubMed-MeSH:Ions, Salts] ion", "ion site:nature.com"],
            patent=["[Lens.org] ion"])
        self.assertEqual(told["A"], [
            "OpenAlex, newest first: ion", "OpenAlex, title and abstract, newest first: ion",
            "OpenAlex, most cited first: ion", "OpenAlex, most cited first: salt",
            "Semantic Scholar: ion", "PubMed: ion", "arXiv: ion", "PubMed, subject headings: Ions, Salts",
            "ion site:nature.com"])
        self.assertEqual(told["P"], ["Lens.org: ion"])

    def test_a_row_that_is_no_search_is_left_out(self):
        notes = ["[Relevance-Filter]", "[Relevance-Recovery-Filter]", "[Duplicate-Check]", "[Deferred-Promotion]",
                 "[Page-Dates] publication date stated by each source's own page",
                 "[Patent-Applicants] current assignee from each patent's Google Patents page",
                 "[Patent-Dates] publication date from each patent's Google Patents page",
                 "[Serper-Fallback]", "[Relaxed-Title-Gate] ion", "[OA-Snowball] ion", "[OA-Cluster:T123] ion",
                 "[OA-Syn:salt] ion"]
        self.assertEqual(self._told(market=[*notes, "ion market"])["M"], ["ion market"])
        self.assertEqual(self._told(market=notes)["M"], self.PLANNED["market"])

    def test_a_topic_that_starts_with_a_bracket_is_a_search(self):
        self.assertEqual(self._told(market=["[18F]FDG PET market"])["M"], ["[18F]FDG PET market"])

    def test_every_mark_of_the_log_is_known(self):
        text = Path(source_pipeline.__file__).read_text(encoding="utf-8")
        marks = set(re.findall(r'query(?:: str)? ?= ?f?"(\[[A-Z][^\]{]*)', text))
        self.assertGreater(len(marks), 12)
        for mark in marks:
            with self.subTest(mark=mark):
                self.assertIsNotNone(source_pipeline._AUDIT_MARK.match(f"{mark}] ion"))


class OpenAlexRecentAbstractFallbackTests(TestCase):
    """When title-only recent search leaves recent slots free, fall back once to title+abstract."""

    @staticmethod
    def _work(idx: int, title: str, pub_date: str, citations: int = 20) -> dict:
        abstract = (
            _LONG_ACADEMIC_ABSTRACT
            + f" Solid-state battery electrolyte study {idx} covering ionic conductivity."
        )
        inverted: dict[str, list[int]] = {}
        for pos, word in enumerate(abstract.split()):
            inverted.setdefault(word, []).append(pos)
        return {
            "id": f"https://openalex.org/W9{idx:06d}",
            "title": title,
            "doi": f"https://doi.org/10.5555/recent-fallback-{idx}",
            "publication_year": int(pub_date[:4]),
            "publication_date": pub_date,
            "cited_by_count": citations,
            "type": "article",
            "authorships": [{"author": {"display_name": f"Author {idx}"}}],
            "primary_location": {"source": {"display_name": "Journal of Power Sources"}},
            "abstract_inverted_index": inverted,
        }

    def _run(self, *, title_recent: list[dict], abstract_recent: list[dict] | Exception, cited: list[dict], max_sources: int = 8):
        from academic_agent import source_pipeline

        calls: list[dict] = []

        class _FakeOA:
            last_error = None

            def search_recent(self, topic, since_year=2023, rows=15, *, in_abstract=False):
                calls.append({"topic": topic, "since_year": since_year, "rows": rows, "in_abstract": in_abstract})
                if in_abstract:
                    if isinstance(abstract_recent, Exception):
                        raise abstract_recent
                    return list(abstract_recent)
                return list(title_recent)

            def search(self, topic, rows=15):
                return list(cited)

            def fetch_referenced_works(self, *args, **kwargs):
                return []

        class _Empty:
            last_error = None

            def search(self, *args, **kwargs):
                return []

        accepted, audits = source_pipeline._collect_academic_primary(
            "solid-state battery electrolyte",
            _FakeOA(),
            _Empty(),
            date(2026, 12, 31),
            maximum_sources=max_sources,
            pubmed=_Empty(),
            arxiv=_Empty(),
        )
        return accepted, audits, calls

    def test_empty_title_recent_sends_abstract_fallback_once_and_caps_at_four(self) -> None:
        abstract_recent = [
            self._work(i, f"Solid-state battery electrolyte ceramic interface {i}", f"2026-0{i}-01", citations=10)
            for i in range(1, 7)
        ]
        cited = [
            self._work(10 + i, f"Solid-state battery electrolyte sulfide transport {i}", "2020-05-01", citations=500 - i * 10)
            for i in range(1, 7)
        ]
        accepted, audits, calls = self._run(
            title_recent=[],
            abstract_recent=abstract_recent,
            cited=cited,
            max_sources=8,
        )
        self.assertEqual([c["in_abstract"] for c in calls], [False, True])
        abstract_audits = [a for a in audits if a.query.startswith("[OA-Recent-Abstract]")]
        self.assertEqual(len(abstract_audits), 1)
        self.assertEqual(len(abstract_audits[0].accepted_source_ids), 4)
        self.assertEqual(len(accepted), 8)
        self.assertEqual([s.published_date.year for s in accepted[:4]], [2026, 2026, 2026, 2026])
        self.assertEqual([s.published_date.year for s in accepted[4:]], [2020, 2020, 2020, 2020])

    def test_four_papers_from_first_search_sends_no_second_request(self) -> None:
        title_recent = [
            self._work(i, f"Solid-state battery electrolyte oxide garnet {i}", f"2026-0{i}-01", citations=15)
            for i in range(1, 5)
        ]
        cited = [
            self._work(10 + i, f"Solid-state battery electrolyte polymer membrane {i}", "2020-05-01", citations=300 - i * 10)
            for i in range(1, 5)
        ]
        accepted, audits, calls = self._run(
            title_recent=title_recent,
            abstract_recent=[self._work(99, "Solid-state battery electrolyte backup paper", "2026-09-01")],
            cited=cited,
            max_sources=8,
        )
        self.assertEqual([c["in_abstract"] for c in calls], [False])
        self.assertFalse(any(a.query.startswith("[OA-Recent-Abstract]") for a in audits))
        self.assertEqual(len(accepted), 8)

    def test_abstract_fallback_respects_title_gate(self) -> None:
        off_topic = self._work(1, "Medieval European cathedral stone masonry", "2026-08-01", citations=5)
        on_topic = self._work(2, "Solid-state battery electrolyte halide stability", "2026-07-01", citations=5)
        accepted, audits, _calls = self._run(
            title_recent=[],
            abstract_recent=[off_topic, on_topic],
            cited=[],
            max_sources=8,
        )
        self.assertEqual([s.title for s in accepted], [on_topic["title"]])
        abstract_audit = next(a for a in audits if a.query.startswith("[OA-Recent-Abstract]"))
        self.assertTrue(abstract_audit.rejected_reasons)

    def test_abstract_fallback_error_still_keeps_most_cited_papers(self) -> None:
        from urllib.error import URLError

        cited = [
            self._work(10 + i, f"Solid-state battery electrolyte dendrite modeling {i}", "2021-04-01", citations=400 - i * 10)
            for i in range(1, 5)
        ]
        accepted, audits, calls = self._run(
            title_recent=[],
            abstract_recent=URLError("network down"),
            cited=cited,
            max_sources=8,
        )
        self.assertEqual([c["in_abstract"] for c in calls], [False, True])
        self.assertEqual(len(accepted), 4)
        self.assertTrue(all(s.published_date.year == 2021 for s in accepted))
        abstract_audit = next(a for a in audits if a.query.startswith("[OA-Recent-Abstract]"))
        self.assertTrue(any("request failed" in r for r in abstract_audit.rejected_reasons))


class PlainLatexTests(TestCase):
    """Simple LaTeX in a paper's title and abstract reads as plain characters (#1887)."""

    def test_simple_latex_becomes_plain_characters(self) -> None:
        for latex, plain in [
            ("$43$", "43"),
            (r"\(43\)", "43"),
            ("$$43$$", "43"),
            (r"80\% of R\&D, \$5, a\_b, \#1", "80% of R&D, $5, a_b, #1"),
            (r"$80\%$", "80%"),
            (r"$0.25^\circ\times0.25^\circ$", "0.25°×0.25°"),
            ("$m^{2}/s^2$", "m^2/s^2"),
            ("SiO$_{2}$", "SiO2"),
            ("LiNi$_{0.8}$Co$_{0.1}$O$_2$", "LiNi0.8Co0.1O2"),
            (r"$\approx$ $\pm$ $\geq$ $\leq$ $\mu$ $\alpha$", "≈ ± ≥ ≤ µ α"),
            (r"$\mathrm{kWh}$ and $\text{kWh}$", "kWh and kWh"),
            (r"$3 \times 10^{-5}$", "3 × 10^-5"),
            (r"$10\,\mu m$", "10 µm"),
            (r"$\sim$50 samples", "~50 samples"),
        ]:
            with self.subTest(latex=latex):
                self.assertEqual(_plain_latex(latex), plain)

    def test_money_and_unknown_formulas_stay_as_they_are(self) -> None:
        for text in (
            "$5 to $10",
            "$1,000-$5,000",
            "US$5-$6",
            r"$\frac{a}{b}$",
            r"$\mathcal{O}(n)$",
            # Without its braces or "_" each of these would say something else.
            "$x^{a+b}$",
            "$x_{n-1}$",
            "$10_{3}$",
        ):
            with self.subTest(text=text):
                self.assertEqual(_plain_latex(text), text)

    def _papers(self, title: str, abstract: str) -> dict[str, EvidenceSource]:
        inverted: dict[str, list[int]] = {}
        for position, word in enumerate(abstract.split()):
            inverted.setdefault(word, []).append(position)
        doi, today, topic = "10.1000/latex", date(2026, 12, 11), "weather forecasting"
        gate = {"title_gate": lambda *_args: True}
        record = {"title": title, "abstract": abstract, "doi": doi, "pmid": "1",
                  "arxiv_url": "https://arxiv.org/abs/2401.00001", "pub_date": "2024-01-15"}
        openalex = {"title": title, "doi": f"https://doi.org/{doi}", "abstract_inverted_index": inverted}
        crossref = MagicMock()
        crossref.lookup_doi.return_value = {
            "DOI": doi, "title": [title], "publisher": "Journal of Weather", "abstract": abstract,
        }
        s2 = MagicMock()
        s2.lookup_abstract.return_value = (abstract, None)
        made = {
            "OpenAlex": source_pipeline._academic_source_from_openalex(
                openalex, "A1", today, topic, **gate),
            "OpenAlex with the abstract of Semantic Scholar": source_pipeline._academic_source_from_openalex(
                {**openalex, "abstract_inverted_index": None}, "A1", today, topic, s2_client=s2, **gate),
            "Semantic Scholar": source_pipeline._academic_source_from_s2(
                {"title": title, "abstract": abstract, "externalIds": {"DOI": doi}}, "A1", today, topic, **gate),
            "PubMed": source_pipeline._academic_source_from_pubmed(record, "A1", today, topic, **gate),
            "arXiv": source_pipeline._academic_source_from_arxiv(record, "A1", today, topic, **gate),
            "Crossref": _academic_source(
                {"title": title, "link": f"https://doi.org/{doi}", "snippet": ""}, "A1", crossref, today, topic),
        }
        for service, (source, reason) in made.items():
            self.assertIsNotNone(source, f"{service}: {reason}")
        return {service: source for service, (source, _reason) in made.items()}

    def test_a_figure_written_in_latex_is_found_in_the_paper_of_every_service(self) -> None:
        papers = self._papers(
            r"Global weather forecasting at $0.25^\circ$ resolution",
            "The weather forecasting model was trained after downloading $43$ years of hourly "
            r"global weather data, and performs better on 80\% of the 880 reported predictands.",
        )
        for service, paper in papers.items():
            with self.subTest(service=service):
                self.assertEqual(paper.title, "Global weather forecasting at 0.25° resolution")
                self.assertIn("43 years of hourly", paper.evidence_summary)
                self.assertIn("80% of the 880", paper.evidence_summary)
                finding = MagicMock(
                    finding_id="F1", source_ids=["A1"],
                    claim="The model was trained on 43 years of hourly data and is better on 80 percent of targets.",
                )
                result = check_report(MagicMock(findings=[finding], sources=[paper]))
                self.assertIsNone(result.error)
                self.assertEqual((result.checked_count, result.ungrounded_count), (1, 0))

    def test_market_text_keeps_its_latex(self) -> None:
        snippet = (
            r"The weather forecasting market grew by 12\% in 2025, and $43$ vendors sell "
            "weather forecasting services to airlines and energy companies."
        )
        self.assertIn(r"12\%", source_pipeline._safe_summary(snippet, "Weather forecasting market"))
        self.assertIn("$43$", source_pipeline._safe_summary(snippet, "Weather forecasting market"))


class ShortQueryTrimTests(TestCase):
    """Shortened patent/market queries must not end on trailing joining words or punctuation."""

    def test_market_and_patent_short_queries_trim_trailing_for(self) -> None:
        from academic_agent.source_pipeline import _queries

        topic = "Machine learning weather forecasting models for energy trading"
        result = _queries(topic)
        for query in (*result["patent"], *result["market"]):
            if "models for " in query:
                self.assertIn("models for energy", query, query)
        self.assertTrue(
            any(
                q.startswith("Machine learning weather forecasting models market size")
                for q in result["market"]
            )
        )

    def test_patent_short_query_trims_trailing_using(self) -> None:
        from academic_agent.source_pipeline import _queries

        topic = "Early wildfire detection using satellite images"
        patent_queries = _queries(topic)["patent"]
        self.assertFalse(any("using site:" in q for q in patent_queries), patent_queries)
        self.assertTrue(
            any(q == "Early wildfire detection site:patents.google.com/patent" for q in patent_queries),
            patent_queries,
        )

    def test_trailing_punctuation_and_multiple_joining_words_trimmed_keeping_one_word(self) -> None:
        from academic_agent.source_pipeline import _queries

        topic = "Solid-state hydrogen fuel cells, for the industrial transport sector"
        result = _queries(topic)
        self.assertTrue(
            any(q.startswith("Solid-state hydrogen fuel cells market size") for q in result["market"]),
            result["market"],
        )
        # Always keep at least one word even if all words are joining words.
        single = _queries("using via")
        self.assertTrue(any(q.startswith("using site:") for q in single["patent"]), single["patent"])
        self.assertTrue(any(q.startswith("using market size") for q in single["market"]), single["market"])
        mkt_only = _queries("for of")
        self.assertTrue(any(q.startswith("for market size") for q in mkt_only["market"]), mkt_only["market"])

    def test_topic_without_trailing_joining_word_keeps_unchanged_queries(self) -> None:
        from academic_agent.source_pipeline import _queries

        topic = "Solid-state sodium-ion batteries grid energy storage systems"
        result = _queries(topic)
        self.assertIn(
            "Solid-state sodium-ion batteries grid site:patents.google.com/patent",
            result["patent"],
        )
        self.assertTrue(
            any(
                q.startswith("Solid-state sodium-ion batteries grid energy storage market size")
                for q in result["market"]
            ),
            result["market"],
        )
