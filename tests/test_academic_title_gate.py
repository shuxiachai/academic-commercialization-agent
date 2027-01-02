"""The academic title gate is rule R5 of the 2026-10-20 title-gate experiment.

docs/prereg-2026-10-20-academic-title-gate-v1.md froze the rule and
docs/results-2026-10-20-academic-title-gate-v1.md recorded it as supported.
These tests hold production to the frozen rule on every replayed decision,
and pin the wiring that hands the user's words to each academic lane.
"""

import importlib.util
import json
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from academic_agent import source_pipeline as pipeline
from academic_agent.language import TopicSearchPlan

_EVAL = Path(__file__).resolve().parents[1] / "evals" / "academic_title_gate_v1"
_DATE = date(2026, 10, 20)
_HYPERLOOP_PLAN = "Hyperloop high-speed vacuum tube transportation"
_SODIUM_TOPIC = "Solid-state electrolytes for sodium-ion batteries in grid-scale energy storage"
_SODIUM_ALIAS = "Inorganic solid electrolytes for sodium-ion battery systems in stationary energy storage"
_LITHIUM_TITLE = "30 Years of Lithium-Ion Batteries"
_LI_WHISKERS_TITLE = "The edge growth trend of Li whiskers on ZnO-coated solid state electrolytes"
_BATTERY_ABSTRACT = (
    "This study measures the electrochemical performance and long-term cycling stability "
    "of candidate electrode materials."
)


def _frozen_rules():
    spec = importlib.util.spec_from_file_location("academic_title_gate_v1_rules", _EVAL / "rules.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _replay_rows():
    with open(_EVAL / "dataset.jsonl", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def _gate_topics(row):
    # As the replay and source_pipeline do: web/Crossref results also try aliases.
    return [topic for topic in (row["research_topic"], *(
        row["aliases"] if row["paths"] == ["web"] else ()
    )) if topic]


def _production_decisions():
    decisions = {}
    for row in _replay_rows():
        anchor = pipeline._academic_anchor_topic(row["display_topic"], row["research_topic"], row["aliases"])
        decisions[row["id"]] = any(
            pipeline._academic_title_matches(row["title"], t, anchor) for t in _gate_topics(row)
        )
    return decisions


class FrozenRuleTests(TestCase):
    def test_production_gate_is_r5_with_the_plural_stemmer(self) -> None:
        rules = _frozen_rules()
        rules._stem = pipeline._academic_stem
        observed = _production_decisions()
        rows = _replay_rows()
        self.assertEqual(len(rows), 494)
        for row in rows:
            with self.subTest(row=row["id"]):
                expected = any(rules.r5_one_matcher(row["title"], t, row) for t in _gate_topics(row))
                self.assertEqual(observed[row["id"]], expected, row["title"])

    def test_the_stemmer_fix_is_the_only_departure_from_frozen_r5(self) -> None:
        # The five decisions the results note's exploratory check reported:
        # four relevant titles ("drones", "interface") and one general UAV survey.
        rules = _frozen_rules()
        observed = _production_decisions()
        changed = {
            row["id"]
            for row in _replay_rows()
            if observed[row["id"]] != any(rules.r5_one_matcher(row["title"], t, row) for t in _gate_topics(row))
        }
        self.assertEqual(changed, {"test-0295", "test-0299", "test-0369", "test-0372", "test-0383"})
        self.assertTrue(all(observed[row_id] for row_id in changed))

    def test_every_replayed_latin_input_anchors_on_the_users_words(self) -> None:
        for row in _replay_rows():
            with self.subTest(row=row["id"]):
                anchor = pipeline._academic_anchor_topic(
                    row["display_topic"], row["research_topic"], row["aliases"]
                )
                # Chinese inputs have no Latin words; R5 then uses the planned phrase.
                latin = pipeline._academic_content_words(row["display_topic"])
                self.assertEqual(anchor, row["display_topic"] if latin else "")


class AcademicTitleGateTests(TestCase):
    def test_plurals_meet_their_singular(self) -> None:
        stem = pipeline._academic_stem
        for plural, singular in (("drones", "drone"), ("interfaces", "interface"), ("supplies", "supply"),
                                 ("processes", "process"), ("farms", "farming")):
            with self.subTest(plural=plural):
                self.assertEqual(stem(plural), stem(singular))
        self.assertTrue(pipeline._academic_title_matches(
            "Unmanned aerial vehicle (drones) in public health: A SWOT analysis.",
            "unmanned aerial vehicle medical supply delivery",
            "drone delivery of medical supplies",
        ))

    def test_one_word_input_needs_that_word_not_the_planners_expansion(self) -> None:
        match = pipeline._academic_title_matches
        # Rejected by the old gate: one shared word with the expanded phrase.
        self.assertFalse(pipeline._title_matches_topic("Hyperloop System Optimization", _HYPERLOOP_PLAN))
        self.assertTrue(match("Hyperloop System Optimization", _HYPERLOOP_PLAN, "hyperloop"))
        # Accepted by the old gate: "high" and "vacuum" from the expansion.
        laser = "Laser-Driven High-Velocity Microparticle Launcher In Atmosphere And Under Vacuum"
        self.assertTrue(pipeline._title_matches_topic(laser, _HYPERLOOP_PLAN))
        self.assertFalse(match(laser, _HYPERLOOP_PLAN, "hyperloop"))

    def test_multi_word_input_matches_as_a_phrase(self) -> None:
        match = pipeline._academic_title_matches
        self.assertTrue(match("Fusion power.", "nuclear fusion energy generation", "fusion power"))
        self.assertFalse(match(
            "Recent advances in solid-state nuclear magnetic resonance studies on membrane fusion proteins.",
            "nuclear fusion energy research",
            "fusion power",
        ))

    def test_based_is_not_a_topic_word(self) -> None:
        self.assertFalse(pipeline._academic_title_matches(
            "Optimal Power Flow for AC/DC System Based on Cooperative Multi-objective Particle Swarm Optimization",
            "Space-based solar power systems",
            "space-based solar power",
        ))

    def test_based_in_title_does_not_break_adjacent_word_pair(self) -> None:
        """Hyphenated '-based' compounds ('lipid-based nanoparticles') broke title adjacency for three-word phrases."""
        topic = "Lyophilization of lipid nanoparticles for ambient-temperature storage of mRNA vaccines"
        self.assertTrue(pipeline._academic_title_matches(
            "Advances in stabilizing lipid-based nanoparticles: The central role of lyophilization",
            topic,
            "",
        ))
        self.assertFalse(pipeline._academic_title_matches(
            "Lipid membranes and silica nanoparticles in lyophilization",
            topic,
            "",
        ))

    def test_ai_and_the_word_next_to_it_are_a_pair(self) -> None:
        """Seen live: "AI weather models" shared no pair with "AI weather forecasting models" (#1885)."""
        match = pipeline._academic_title_matches
        topic = "AI weather forecasting models for national weather services"
        for title in (
            "High-resolution large ensemble for extreme precipitation forecasting with multiple AI weather models",
            "Axolotl: Generation of Area Forecast Discussions From AI Weather Models",
            "Evaluation of AI Weather Foundation Models for PWV and ZTD Forecasting Over China",
        ):
            with self.subTest(title=title):
                self.assertTrue(match(title, topic, topic))
                self.assertFalse(match(title.replace("AI ", "Regional "), topic, topic))
        # The word before "AI" makes a pair too.
        self.assertTrue(match(
            "Generative AI in the design of protein binders", "protein design with generative AI models", "",
        ))

    def test_ai_is_not_one_of_the_two_shared_words(self) -> None:
        match = pipeline._academic_title_matches
        topic = "AI weather forecasting models for national weather services"
        for title in ("AI models for the stock market", "AI weather apps in the classroom"):
            with self.subTest(title=title):
                self.assertFalse(match(title, topic, topic))

    def test_an_ai_pair_never_rejects_a_title(self) -> None:
        # "AI drug" is not in the title, and no other pair of the phrase is shared.
        self.assertTrue(pipeline._academic_title_matches(
            "Drug toxicity screening with graph networks", "AI drug discovery and toxicity prediction", "",
        ))

    def test_x_of_y_in_title_matches_y_x_pair(self) -> None:
        """'extraction of uranium' in a title satisfies the topic pair 'uranium extraction'."""
        topic = "Amidoxime-based adsorbent materials for uranium extraction from seawater"
        self.assertTrue(pipeline._academic_title_matches(
            "Amidoximated cellulose microspheres synthesized via homogenous reactions "
            "for High-Performance extraction of uranium from seawater",
            topic,
            "",
        ))
        self.assertFalse(pipeline._academic_title_matches(
            "High-performance extraction from uranium in coastal waters",
            topic,
            "",
        ))
        self.assertFalse(pipeline._academic_title_matches(
            "Selective uranium recovery and electrochemical extraction methods",
            topic,
            "",
        ))

    def test_without_user_words_the_planned_phrase_decides(self) -> None:
        self.assertEqual(pipeline._academic_anchor_topic("漂浮式海上风电", "floating offshore wind energy"), "")
        title = "Efficient preliminary floating offshore wind turbine design and testing methodologies"
        self.assertTrue(pipeline._academic_title_matches(title, "floating offshore wind energy", ""))

    def test_korean_topic_does_not_require_aem_in_every_title(self) -> None:
        """The live search rejected three papers that spelled out AEM."""
        phrase = "Green hydrogen production using anion exchange membrane water electrolysis"
        anchor = pipeline._academic_anchor_topic(
            "음이온 교환막(AEM) 수전해를 이용한 그린수소 생산", phrase, ("AEM water electrolysis",),
        )
        self.assertEqual(anchor, "")
        for title in (
            "Green hydrogen from anion exchange membrane water electrolysis",
            "Anion-Exchange-Membrane Electrolysis with Alkali-Free Water Feed.",
            "Recent Advances in Green Hydrogen Production by Electrolyzing Water with Anion-Exchange Membrane.",
        ):
            with self.subTest(title=title):
                self.assertTrue(pipeline._academic_title_matches(title, phrase, anchor))

    def test_an_abbreviation_in_a_chinese_or_japanese_topic_is_not_an_anchor(self) -> None:
        phrase = "large language models for clinical diagnosis"
        for topic in ("基于LLM的临床诊断", "LLMを用いた臨床診断"):
            with self.subTest(topic=topic):
                anchor = pipeline._academic_anchor_topic(topic, phrase, ("LLM clinical diagnosis",))
                self.assertEqual(anchor, "")
                self.assertTrue(pipeline._academic_title_matches(
                    "Large language models for clinical diagnosis: a review", phrase, anchor,
                ))
                self.assertFalse(pipeline._academic_title_matches("LLM for poetry generation", phrase, anchor))

    def test_a_greek_letter_does_not_discard_an_english_anchor(self) -> None:
        topic = "β-Ga2O3 power devices"
        self.assertEqual(pipeline._academic_anchor_topic(topic, topic), topic)

    def test_a_request_is_not_an_anchor(self) -> None:
        anchor = pipeline._academic_anchor_topic(
            "We are building an LLM for scriptwriting; assess its value",
            "large language models for scriptwriting",
            ("language model assistance for collaborative creative writing",),
        )
        self.assertEqual(anchor, "")

    def test_an_input_longer_than_the_replay_is_not_an_anchor(self) -> None:
        long_topic = "solid state lithium metal batteries electric vehicles fast charging cold climates"
        self.assertEqual(pipeline._academic_anchor_topic(long_topic, long_topic), "")


def _openalex_work(title, *, index=1, abstract=_BATTERY_ABSTRACT):
    inverted_index = {}
    for position, word in enumerate(abstract.split()):
        inverted_index.setdefault(word, []).append(position)
    return {
        "title": title,
        "doi": f"https://doi.org/10.1234/element-paper-{index}",
        "abstract_inverted_index": inverted_index,
    }


class AcademicElementGateTests(TestCase):
    def test_element_names_and_symbols_respect_word_boundaries(self) -> None:
        cases = {
            "LITHIUM and sodium-ion, Uranium-235": {"Li", "Na", "U"},
            "aluminium, aluminum, caesium, cesium, sulfur, sulphur": {"Al", "Cs", "S"},
            "Li-ion, Li 2, and Li whiskers": {"Li"},
            "LiCoO2, Na3PS4, Al 7075, MgO, ZnO": {"Li", "Na", "Al", "Mg", "Zn"},
            "Lithography, Nature, Algae, Liège, xLi, li, NA": set(),
            "Co- and In with carbon, oxygen, lead, gold, and silver": set(),
            "lithiumlike, desodiumization, and tinning": set(),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(pipeline._elements_named(text), expected)

    def test_only_another_element_in_the_title_triggers_the_rule(self) -> None:
        other = pipeline._other_element_only
        topic = "Sodium or potassium ion batteries"
        self.assertEqual(other("Lithium and zinc cells", _BATTERY_ABSTRACT, topic), {"Li", "Zn"})
        self.assertEqual(other("Lithium and potassium cells", _BATTERY_ABSTRACT, topic), set())
        self.assertEqual(other("Lithium cells", "Na3PS4 was used as a comparison.", topic), set())
        self.assertEqual(other("Solid-state cells", "Lithium cells were used as a comparison.", topic), set())

    def test_openalex_rejects_the_six_reported_titles_after_the_title_gate(self) -> None:
        cases = {
            "Van der Waals Engineering of Li2B12H12-Based Solid-State Electrolytes …": "Li",
            _LI_WHISKERS_TITLE: "Li, Zn",
            _LITHIUM_TITLE: "Li",
            "Closed-Loop Neural Operator and Kohn–Sham DFT Screening of Ultra-Low-Tantalum Cubic Ia-3d …": "Ta",
            "A machine-learned superionic, Li-metal-compatible, and cost-effective halide electrolyte …": "Li",
            "Li-ion battery materials: present and future": "Li",
        }
        for title, elements in cases.items():
            with self.subTest(title=title):
                source, reason = pipeline._academic_source_from_openalex(
                    _openalex_work(title), "A1", _DATE, _SODIUM_TOPIC, title_gate=lambda *_: True,
                )
                self.assertIsNone(source)
                self.assertEqual(reason, f"paper names {elements} and not the topic's element: {title!r}")

    def test_battery_pairs_are_read_with_any_hyphen(self) -> None:
        cases = {
            "Iron-air, ZINC–AIR and sodium ion": {"Fe-air", "Zn-air", "Na-ion"},
            "Zn\u2010Air, Li\u2011ion, Al\u2212air, aluminum—air": {"Zn-air", "Li-ion", "Al-air"},
            "li-ion, ZN-air, metal-air, iron airflow, ions, lithium-sulfur, iron and air": set(),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(pipeline._battery_pairs(text), expected)

    def test_a_paper_on_another_battery_with_the_topic_s_element_is_rejected(self) -> None:
        """#1736: zinc-air papers name iron as their catalyst."""
        iron_air = "Iron-air batteries for multi-day grid-scale energy storage"
        lithium = "Solid-state electrolytes for lithium batteries"
        aerogel = "An Iron‐Decorated Carbon Aerogel for Rechargeable Flow and Flexible Zn–Air Batteries"
        catalyst = "A Stable Bifunctional Catalyst for Rechargeable Zinc–Air Batteries: Iron–Cobalt Nanoparticles"
        compared = _BATTERY_ABSTRACT + " Iron-air batteries were compared."
        cases = (
            (aerogel, _BATTERY_ABSTRACT, iron_air, "Zn-air"),
            (catalyst, _BATTERY_ABSTRACT, iron_air, "Zn-air"),
            ("Iron oxide anodes for sodium-ion batteries", _BATTERY_ABSTRACT, iron_air, "Na-ion"),
            (aerogel, compared, iron_air, ""),
            ("Rechargeable iron-air batteries: a review", _BATTERY_ABSTRACT, iron_air, ""),
            ("Iron electrodes for metal-air batteries", _BATTERY_ABSTRACT, iron_air, ""),
            ("Techno-economic assessment of long-duration energy storage", _BATTERY_ABSTRACT, iron_air, ""),
            ("Comparing zinc-air and iron-air batteries", _BATTERY_ABSTRACT, iron_air, ""),
            ("Lithium-ion batteries with solid electrolytes", _BATTERY_ABSTRACT, lithium, ""),
        )
        for title, abstract, topic, pair in cases:
            with self.subTest(title=title, abstract=abstract):
                source, reason = pipeline._academic_source_from_openalex(
                    _openalex_work(title, abstract=abstract), "A1", _DATE, topic, title_gate=lambda *_: True,
                )
                if pair:
                    self.assertIsNone(source)
                    self.assertEqual(reason, f"paper is about {pair} and not the topic's Fe-air: {title!r}")
                else:
                    self.assertIsNotNone(source, reason)

    def test_each_lane_rejects_lithium_paper_that_passes_the_real_title_gate(self) -> None:
        paper = {"title": _LITHIUM_TITLE, "abstract": _BATTERY_ABSTRACT}
        lanes = (
            (pipeline._academic_source_from_openalex, _openalex_work(_LITHIUM_TITLE)),
            (pipeline._academic_source_from_s2, {**paper, "externalIds": {"DOI": "10.1234/s2"}}),
            (pipeline._academic_source_from_arxiv, {**paper, "arxiv_url": "https://arxiv.org/abs/2401.00001"}),
            (pipeline._academic_source_from_pubmed, {**paper, "pmid": "1"}),
        )
        self.assertTrue(pipeline._academic_title_matches(_LITHIUM_TITLE, _SODIUM_TOPIC))
        for converter, record in lanes:
            with self.subTest(lane=converter.__name__):
                source, reason = converter(record, "A1", _DATE, _SODIUM_TOPIC)
                self.assertIsNone(source)
                self.assertEqual(reason, f"paper names Li and not the topic's element: {_LITHIUM_TITLE!r}")

    def test_openalex_keeps_sodium_in_the_title_or_abstract(self) -> None:
        nasicon = "NASICON-type Na3Zr2Si2PO12 solid electrolytes for sodium metal batteries"
        substituted = "Li-substituted P2 layered oxide cathodes"
        sodium_abstract = _BATTERY_ABSTRACT + " The authors compared sodium-ion cathodes."
        cases = (
            (nasicon, _BATTERY_ABSTRACT, _SODIUM_ALIAS, None),
            (substituted, sodium_abstract, _SODIUM_TOPIC, lambda *_: True),
            (f"{substituted} for solid-state batteries", sodium_abstract, _SODIUM_TOPIC, None),
        )
        for title, abstract, topic, title_gate in cases:
            with self.subTest(title=title):
                source, reason = pipeline._academic_source_from_openalex(
                    _openalex_work(title, abstract=abstract), "A1", _DATE, topic, title_gate=title_gate,
                )
                self.assertIsNotNone(source, reason)

    def test_openalex_checks_the_abstract_recovered_from_semantic_scholar(self) -> None:
        client = Mock(spec=pipeline.SemanticScholarClient)
        work = _openalex_work(_LITHIUM_TITLE, abstract="")
        cases = (
            ("Brief abstract.", "abstract too thin"),
            (_BATTERY_ABSTRACT, "paper names Li"),
            (_BATTERY_ABSTRACT + " The authors compared sodium-ion cathodes.", ""),
        )
        for abstract, rejected_for in cases:
            with self.subTest(rejected_for=rejected_for):
                client.lookup_abstract.return_value = (abstract, None)
                source, reason = pipeline._academic_source_from_openalex(
                    work, "A1", _DATE, _SODIUM_TOPIC, s2_client=client,
                )
                if rejected_for:
                    self.assertIsNone(source)
                    self.assertIn(rejected_for, reason)
                else:
                    self.assertIsNotNone(source, reason)
        self.assertEqual(client.lookup_abstract.call_count, len(cases))

    def test_uranium_topic_rejects_hydrogen_production(self) -> None:
        title = "Hydrogen Production and Storage"
        source, reason = pipeline._academic_source_from_openalex(
            _openalex_work(title), "A1", _DATE, "Uranium-235 production and storage",
            title_gate=pipeline._legacy_academic_title_gate,
        )
        self.assertIsNone(source)
        self.assertEqual(reason, f"paper names H and not the topic's element: {title!r}")

    def test_openalex_preserves_phrase_decisions_without_an_element_conflict(self) -> None:
        cases = (
            ("Pseudocapacitive oxide materials for high-rate electrochemical energy storage", _SODIUM_TOPIC, True),
            ("Rubidium perovskite solar cell performance", "perovskite solar cells", True),
            ("Rubidium thermochemistry", "perovskite solar cells", False),
        )
        for title, topic, accepted in cases:
            with self.subTest(title=title):
                source, reason = pipeline._academic_source_from_openalex(
                    _openalex_work(title), "A1", _DATE, topic,
                )
                self.assertEqual(source is not None, accepted, reason)

    def test_rejected_primary_candidates_leave_room_for_alias_and_supplement(self) -> None:
        alias = "Lithium-ion batteries for stationary energy storage"
        supplement_title = "Solid-state sodium-ion batteries"
        lithium_work = _openalex_work(_LITHIUM_TITLE)
        openalex = Mock(spec=pipeline.OpenAlexClient, last_error=None)
        openalex.search_recent.return_value = [lithium_work]
        openalex.search.side_effect = lambda query, **_: (
            [lithium_work] if query == alias else [_openalex_work(_LI_WHISKERS_TITLE, index=2)]
        )
        s2 = Mock(spec=pipeline.SemanticScholarClient, last_error=None)
        s2.search.return_value = [{
            "title": supplement_title, "abstract": _BATTERY_ABSTRACT, "externalIds": {"DOI": "10.1234/sodium"},
        }]
        pubmed = Mock(spec=pipeline.PubMedClient, last_error=None)
        arxiv = Mock(spec=pipeline.ArxivClient, last_error=None)
        pubmed.search.return_value = arxiv.search.return_value = []

        sources, audits = pipeline._collect_academic_primary(
            _SODIUM_TOPIC, openalex, s2, _DATE, maximum_sources=2, synonyms=[alias], pubmed=pubmed, arxiv=arxiv,
        )
        self.assertEqual([source.title for source in sources], [_LITHIUM_TITLE, supplement_title])
        self.assertEqual([audit.accepted_source_ids for audit in audits], [[], [], [], ["A1"], ["A2"]])
        self.assertIn("paper names Li", audits[0].rejected_reasons[0])
        self.assertIn("paper names Li", audits[1].rejected_reasons[0])
        self.assertIn("paper names Li, Zn", audits[2].rejected_reasons[0])

    def test_citation_pass_accepts_a_title_matching_an_alias(self) -> None:
        """Seen live: the snowball pass rejected an on-topic cited paper (#1164).

        A cited paper is found through the paper that cites it, not through a
        search phrase, so the citation pass gates titles against the topic
        and every alias; without synonyms the topic alone decides, as before.
        """
        topic = "Photovoltaic road pavement for electricity generation on public highways"
        alias = "Solar road pavement systems for highway power generation"
        seed_title = "Photovoltaic road pavement for highways"
        cited_title = "Solar pavement: A new emerging technology"
        seed = _openalex_work(seed_title)
        seed["cited_by_count"] = 12
        cited = [
            _openalex_work(cited_title, index=2),
            _openalex_work("Smart radio environments", index=3),
        ]
        openalex = Mock(spec=pipeline.OpenAlexClient, last_error=None)
        openalex.search_recent.return_value = []
        openalex.search.side_effect = lambda query, **_: [seed] if query == topic else []
        openalex.fetch_referenced_works.return_value = ["W-seed"]
        openalex.fetch_works_by_ids.return_value = cited
        s2 = Mock(spec=pipeline.SemanticScholarClient, last_error=None)
        s2.search.return_value = []
        pubmed = Mock(spec=pipeline.PubMedClient, last_error=None)
        arxiv = Mock(spec=pipeline.ArxivClient, last_error=None)
        pubmed.search.return_value = arxiv.search.return_value = []

        for synonyms, expected in (
            ([alias], [seed_title, cited_title]),
            (None, [seed_title]),
        ):
            with self.subTest(synonyms=synonyms):
                sources, _ = pipeline._collect_academic_primary(
                    topic, openalex, s2, _DATE, maximum_sources=6,
                    synonyms=synonyms, pubmed=pubmed, arxiv=arxiv,
                )
                self.assertEqual([source.title for source in sources], expected)

    def test_a_paper_found_by_another_name_is_compared_with_the_topic_too(self) -> None:
        """Seen live: papers that say the topic's own words were off topic (#1884)."""
        topic = "Mass production technology for cultured meat (cellular food)"
        aliases = [
            "Scalable bioprocess technology for cultivated meat production",
            "Cellular agriculture manufacturing and scale-up for cell-based food",
        ]
        wanted = (
            "Structuring the Future of Cultured Meat: Hybrid Gel-Based Scaffolds for Edibility and Functionality"
        )
        unrelated = "Smart radio environments"
        works = [_openalex_work(wanted), _openalex_work(unrelated, index=2)]
        s2 = Mock(spec=pipeline.SemanticScholarClient, last_error=None)
        pubmed = Mock(spec=pipeline.PubMedClient, last_error=None)
        arxiv = Mock(spec=pipeline.ArxivClient, last_error=None)
        s2.search.return_value = pubmed.search.return_value = arxiv.search.return_value = []
        for alias in aliases:
            with self.subTest(alias=alias):
                self.assertFalse(pipeline._academic_title_matches(wanted, alias))
                openalex = Mock(spec=pipeline.OpenAlexClient, last_error=None)
                openalex.search_recent.return_value = []
                openalex.search.side_effect = lambda query, found_by=alias, **_: works if query == found_by else []
                openalex.fetch_referenced_works.return_value = []
                sources, audits = pipeline._collect_academic_primary(
                    topic, openalex, s2, _DATE, maximum_sources=6, synonyms=aliases, pubmed=pubmed, arxiv=arxiv,
                )
                self.assertEqual([source.title for source in sources], [wanted])
                (audit,) = (audit for audit in audits if audit.query == f"[OA-Syn] {alias}")
                _source, reason = pipeline._academic_source_from_openalex(works[1], "A2", _DATE, alias)
                self.assertEqual(audit.rejected_reasons, [reason])

    def test_relaxed_top_up_cannot_readmit_a_conflicting_element(self) -> None:
        sodium_title = "Solid-state sodium-ion batteries"
        self.assertTrue(pipeline._legacy_academic_title_gate(_LI_WHISKERS_TITLE, _SODIUM_TOPIC))
        works = [_openalex_work(_LI_WHISKERS_TITLE), _openalex_work(sodium_title, index=2)]
        top_up = pipeline._relaxed_top_up_factory(
            _SODIUM_TOPIC, _DATE, object(), [(works, pipeline._academic_source_from_openalex, _SODIUM_TOPIC)],
        )
        added, audit = top_up(1, [])
        self.assertEqual([source.title for source in added], [sodium_title])
        self.assertEqual(audit.accepted_source_ids, ["A1"])


_LEVITATION_ABSTRACT = (
    "This study measures the drag and the energy use of a capsule that travels in a low-pressure tube "
    "at several speeds."
)
_NAMING_TITLES = (
    "Aerodynamic design of the Hyperloop concept",
    "Energy consumption of a Hyperloop capsule at subsonic speed",
    "The economic case for building Hyperloop networks across borders",
)


class TopicNameTests(TestCase):
    """#1768: a topic typed in another script leaves no user word for the gate."""

    def test_a_name_is_a_word_written_with_a_capital_in_mid_sentence(self) -> None:
        names = pipeline._topic_names
        self.assertEqual(names(_HYPERLOOP_PLAN, _NAMING_TITLES), {"hyperloop"})
        # Three times are needed, and the same paper from both searches counts once.
        self.assertEqual(names(_HYPERLOOP_PLAN, [*_NAMING_TITLES[:2], *_NAMING_TITLES[:2]]), frozenset())
        # The first word of a title has a capital whatever it is.
        self.assertEqual(names(_HYPERLOOP_PLAN, [
            f"Hyperloop {rest}" for rest in ("capsules under heavy crosswind", "tunnels with lower costs",
                                             "networks across several borders")
        ]), frozenset())
        # As often without a capital is still a name, more often is not.
        small = [f"modelling the hyperloop under heavy {load} loads" for load in ("wind", "heat", "snow", "seismic")]
        self.assertEqual(names(_HYPERLOOP_PLAN, [*_NAMING_TITLES, *small[:3]]), {"hyperloop"})
        self.assertEqual(names(_HYPERLOOP_PLAN, [*_NAMING_TITLES, *small]), frozenset())

    def test_title_case_and_capitals_name_nothing(self) -> None:
        for change in (str.title, str.upper):
            with self.subTest(change=change.__name__):
                self.assertEqual(
                    pipeline._topic_names(_HYPERLOOP_PLAN, [change(title) for title in _NAMING_TITLES]), frozenset())

    def test_a_form_with_a_number_is_one_name(self) -> None:
        titles = (
            "Absence of superconductivity in LK-99 at ambient conditions",
            "Synthesis and magnetic properties of LK\u201199 single crystals",
            "First-principles study of the electronic structure of LK\u201099",
        )
        self.assertEqual(pipeline._topic_names("LK-99 room-temperature superconductor", titles), {"lk-99"})

    def test_an_ordinary_word_is_no_name(self) -> None:
        titles = (
            "Recent progress in solid-state battery electrolytes",
            "Thermal runaway of a large battery pack in electric vehicles",
            "Life cycle assessment of battery recycling",
            "The European Battery regulation and its effect on recycling",
            "Lessons from the Faraday Battery challenge for later programmes",
            "What the Global Battery alliance means for smaller producers",
        )
        self.assertEqual(pipeline._topic_names("Battery recycling", titles[:3]), frozenset())
        # Capitals from other names, no more often than the plain word: only then would it be one.
        self.assertEqual(pipeline._topic_names("Battery recycling", [
            *titles, "Costs of battery collection in rural regions"]), frozenset())

    def _collected(self, titles, wanted, *, names_from_titles, user_topic="", synonyms=None, lane="cited"):
        found = [_openalex_work(title, index=index, abstract=_LEVITATION_ABSTRACT)
                 for index, title in enumerate(titles, start=10)]
        target = _openalex_work(wanted, abstract=_LEVITATION_ABSTRACT)
        openalex = Mock(spec=pipeline.OpenAlexClient, last_error=None)
        openalex.search_recent.return_value = [*found, target] if lane == "recent" else found
        openalex.search.side_effect = lambda query, **_: (
            [target] if lane == ("cited" if query == _HYPERLOOP_PLAN else "alias") else [])
        openalex.fetch_referenced_works.return_value = []
        s2 = Mock(spec=pipeline.SemanticScholarClient, last_error=None)
        pubmed = Mock(spec=pipeline.PubMedClient, last_error=None)
        arxiv = Mock(spec=pipeline.ArxivClient, last_error=None)
        # The other providers keep the gate they had.
        s2.search.return_value = [{"title": "Hyperloop on trial", "abstract": _LEVITATION_ABSTRACT,
                                   "externalIds": {"DOI": "10.1234/s2"}}]
        pubmed.search.return_value = arxiv.search.return_value = []
        sources, _ = pipeline._collect_academic_primary(
            _HYPERLOOP_PLAN, openalex, s2, _DATE, maximum_sources=20, synonyms=synonyms,
            pubmed=pubmed, arxiv=arxiv, user_topic=user_topic, names_from_titles=names_from_titles,
        )
        return [source.title for source in sources]

    def test_a_title_with_only_the_name_is_kept_in_every_openalex_search(self) -> None:
        wanted = "Hyperloop: a new mode of transport"
        self.assertFalse(pipeline._academic_title_matches(wanted, _HYPERLOOP_PLAN))
        for lane, synonyms in (("recent", None), ("cited", None), ("alias", ["Evacuated tube transport"])):
            with self.subTest(lane=lane):
                kept = self._collected(_NAMING_TITLES, wanted, names_from_titles=True, synonyms=synonyms, lane=lane)
                self.assertIn(wanted, kept)
                self.assertNotIn("Hyperloop on trial", kept)

    def test_without_a_name_the_gate_decides_as_before(self) -> None:
        wanted = "Hyperloop: a new mode of transport"
        in_title_case = [title.title() for title in _NAMING_TITLES]
        self.assertNotIn(wanted, self._collected(in_title_case, wanted, names_from_titles=True))
        # A topic typed in Latin letters keeps the gate measured for it.
        self.assertNotIn(wanted, self._collected(_NAMING_TITLES, wanted, names_from_titles=False))


class AcademicLaneWiringTests(TestCase):
    def _gate_calls(self, call):
        seen = []

        def spy(title, topic, user_topic=""):
            seen.append((title, topic, user_topic))
            return False

        with patch.object(pipeline, "_academic_title_matches", side_effect=spy):
            source, reason = call()
        self.assertIsNone(source)
        self.assertIn("'Hyperloop System Optimization'", reason)
        return seen

    def test_each_academic_lane_passes_the_users_words(self) -> None:
        title = "Hyperloop System Optimization"
        lanes = {
            "arXiv": lambda: pipeline._academic_source_from_arxiv(
                {"title": title, "arxiv_url": "https://arxiv.org/abs/2401.00001"},
                "A1", _DATE, _HYPERLOOP_PLAN, user_topic="hyperloop",
            ),
            "PubMed": lambda: pipeline._academic_source_from_pubmed(
                {"title": title, "pmid": "1"}, "A1", _DATE, _HYPERLOOP_PLAN, user_topic="hyperloop",
            ),
            "S2": lambda: pipeline._academic_source_from_s2(
                {"title": title, "externalIds": {"DOI": "10.1/x"}}, "A1", _DATE, _HYPERLOOP_PLAN,
                user_topic="hyperloop",
            ),
            "OpenAlex": lambda: pipeline._academic_source_from_openalex(
                {"title": title, "doi": "https://doi.org/10.1/x", "topics": []}, "A1", _DATE,
                _HYPERLOOP_PLAN, user_topic="hyperloop",
            ),
        }
        for lane, call in lanes.items():
            with self.subTest(lane=lane):
                self.assertEqual(self._gate_calls(call), [(title, _HYPERLOOP_PLAN, "hyperloop")])

    def test_crossref_lane_tries_each_alias_with_the_users_words(self) -> None:
        class Crossref:
            def lookup_doi(self, doi):
                return {"DOI": doi, "title": ["Hyperloop System Optimization"], "publisher": "P"}

            def search_title(self, title):
                return []

        result = {"title": "Hyperloop System Optimization", "link": "https://doi.org/10.1234/hyperloop-1", "snippet": ""}
        calls = self._gate_calls(lambda: pipeline._academic_source(
            result, "A1", Crossref(), _DATE, _HYPERLOOP_PLAN, aliases=("evacuated tube transport",),
            user_topic="hyperloop",
        ))
        self.assertEqual([c[1:] for c in calls], [
            (_HYPERLOOP_PLAN, "hyperloop"), ("evacuated tube transport", "hyperloop"),
        ])

    def test_collection_hands_the_anchor_to_the_academic_lanes(self) -> None:
        class Captured(Exception):
            pass

        cases = {
            "hyperloop": ("hyperloop", _HYPERLOOP_PLAN, "hyperloop"),
            "Arabic": ("هايبرلوب", _HYPERLOOP_PLAN, ""),
            "request": (
                "We are building an LLM for scriptwriting; assess its value",
                "large language models for scriptwriting",
                "",
            ),
        }
        for name, (submitted, planned, anchor) in cases.items():
            with self.subTest(case=name):
                seen = {}

                def capture(*args, _seen=seen, **kwargs):
                    _seen.update(kwargs)
                    raise Captured

                with (
                    patch("academic_agent.language.plan_topic_search",
                          return_value=TopicSearchPlan(search_topic=planned)),
                    patch.object(pipeline, "_collect_academic_primary", side_effect=capture),
                    patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
                    self.assertRaises(Captured),
                ):
                    pipeline.collect_source_collection(
                        submitted, searcher=lambda query: {"organic": []}, crossref=object(),
                        openalex=object(), s2=object(), accessed_date=_DATE,
                    )
                self.assertEqual(seen["user_topic"], anchor)
                self.assertEqual(seen["names_from_titles"], name == "Arabic")


_FARM_USER = "vertical farming for fresh produce"
_FARM_PLAN = "Controlled environment agriculture for leafy greens"  # a drifted live plan


def _arxiv(title, index):
    return {
        "title": title,
        "abstract": "This study measures yield, energy use and lighting strategies in indoor crop production "
                    "systems across several commercial facilities.",
        "arxiv_url": f"https://arxiv.org/abs/2501.0000{index}",
        "pub_date": "2025-01-15",
        "authors": "A. Grower",
    }


class ShortfallTopUpTests(TestCase):
    """results-2026-10-21-academic-gate-live-v1.md: a drifted plan left R5 one paper."""

    def test_a_drifted_plan_retrieves_titles_r5_rejects_and_the_old_gate_admits(self) -> None:
        title = "Controlled environment agriculture for leafy greens: lighting and energy use"
        self.assertFalse(pipeline._academic_title_matches(title, _FARM_PLAN, _FARM_USER))
        self.assertTrue(pipeline._legacy_academic_title_gate(title, _FARM_PLAN, _FARM_USER))

    def test_lanes_accept_an_explicit_gate(self) -> None:
        record = _arxiv("Controlled environment agriculture for leafy greens: lighting and energy use", 1)
        rejected, _ = pipeline._academic_source_from_arxiv(record, "A1", _DATE, _FARM_PLAN, user_topic=_FARM_USER)
        admitted, _ = pipeline._academic_source_from_arxiv(
            record, "A1", _DATE, _FARM_PLAN, user_topic=_FARM_USER,
            title_gate=pipeline._legacy_academic_title_gate,
        )
        self.assertIsNone(rejected)
        self.assertIsNotNone(admitted)

    def test_top_up_admits_old_gate_papers_only_up_to_the_need_and_marks_them(self) -> None:
        kept_source, _ = pipeline._academic_source_from_arxiv(
            _arxiv("Controlled environment agriculture for leafy greens: lighting and energy use", 1),
            "A1", _DATE, _FARM_PLAN, title_gate=pipeline._legacy_academic_title_gate,
        )
        records = [
            _arxiv("Controlled environment agriculture for leafy greens: lighting and energy use", 2),  # duplicate
            _arxiv("Quantum chromodynamics at finite temperature", 3),  # rejected by both gates
            _arxiv("Controlled environment agriculture for leafy greens in urban rooftops", 4),
            _arxiv("Energy benchmarking of controlled environment agriculture for leafy greens", 5),
            _arxiv("Controlled environment agriculture for leafy greens under LED spectra", 6),
        ]
        top_up = pipeline._relaxed_top_up_factory(
            _FARM_PLAN, _DATE, object(), [(records, pipeline._academic_source_from_arxiv, _FARM_PLAN)],
        )
        added, audit = top_up(2, [kept_source])
        self.assertEqual([s.title for s in added], [
            "Controlled environment agriculture for leafy greens in urban rooftops",
            "Energy benchmarking of controlled environment agriculture for leafy greens",
        ])
        self.assertTrue(all("only to reach the academic minimum" in s.credibility_reason for s in added))
        self.assertTrue(audit.query.startswith("[Relaxed-Title-Gate]"))
        self.assertEqual(audit.accepted_source_ids, [s.source_id for s in added])

    def _collect_with_primary(self, accepted_count):
        calls = []

        class Stop(Exception):
            pass

        source, _ = pipeline._academic_source_from_arxiv(
            _arxiv("Vertical farming for fresh produce: a systematic review", 1), "A1", _DATE, _FARM_PLAN,
            user_topic=_FARM_USER,
        )
        source.citation_count = 1  # no citation backfill request

        def primary(*args, relaxed_reserve=None, **kwargs):
            def top_up(needed, kept):
                calls.append(("top_up", needed, len(kept)))
                raise Stop

            relaxed_reserve.append(top_up)
            return [source] * accepted_count, []

        def domain(domain_name, *args, **kwargs):
            calls.append(("domain", domain_name))
            return [], []

        class Lens:  # the first thing collection touches after the academic minimum
            @property
            def api_key(self):
                calls.append(("patents",))
                raise Stop

        with (
            patch("academic_agent.language.plan_topic_search",
                  return_value=TopicSearchPlan(search_topic=_FARM_PLAN)),
            patch.object(pipeline, "_collect_academic_primary", side_effect=primary),
            patch.object(pipeline, "_collect_domain", side_effect=domain),
            patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
            self.assertRaises(Stop),
        ):
            pipeline.collect_source_collection(
                _FARM_USER, searcher=lambda query: {"organic": []}, crossref=object(),
                openalex=object(), s2=object(), lens=Lens(), accessed_date=_DATE,
            )
        return calls

    def test_collection_tops_up_last_after_the_web_fallback(self) -> None:
        self.assertEqual(self._collect_with_primary(1)[:2], [("domain", "academic"), ("top_up", 2, 1)])

    def test_collection_does_not_top_up_when_the_minimum_is_met(self) -> None:
        self.assertEqual(self._collect_with_primary(3), [("patents",)])


class OpenAlexRefusalAuditTests(TestCase):
    def test_a_refused_openalex_fetch_is_written_into_the_audit(self):
        class RefusingOpenAlex:
            last_error = None

            def _refuse(self, *args, **kwargs):
                self.last_error = "OpenAlex refused the request (HTTP 429)"
                return []

            search = search_recent = search_by_topic = fetch_works_by_ids = _refuse

            def fetch_referenced_works(self, *args, **kwargs):
                return []

        class Empty:
            def search(self, *args, **kwargs):
                return []

            def get_mesh_terms(self, *args, **kwargs):
                return []

        _, audits = pipeline._collect_academic_primary(
            "Hyperloop transportation system", RefusingOpenAlex(), Empty(), _DATE,
            maximum_sources=8, pubmed=Empty(), arxiv=Empty(), user_topic="hyperloop",
        )
        cited = next(a for a in audits if a.query.startswith("[OA-Cited]"))
        self.assertIn(f"{pipeline._SEARCH_FAILED}OpenAlex refused the request (HTTP 429)", cited.rejected_reasons)
