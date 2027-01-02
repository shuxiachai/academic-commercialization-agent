"""Tests for the claim-grounding screen.

Two properties matter more than any individual case, and they pull against
each other:

  * it must fire on a figure that is not in the cited source — otherwise it
    is decoration
  * it must stay silent on correct output — a check that flags sound
    reasoning is one people stop reading, and then it protects nothing

The bound-qualifier rule exists because of the second. Run against 30 real
baseline runs, the first version produced three flags and all three were
sound sentences ("more than 10 years before", "above 100 GPa" where the
sources said 120 and 140). Those are the analyst's thresholds, not quoted
measurements, and the distinction is what these tests pin down.
"""

from __future__ import annotations

from pathlib import Path
from unittest import TestCase

import pytest

from academic_agent import claim_grounding
from academic_agent.claim_grounding import (
    GroundingReport,
    _source_figures,
    _word_ranges,
    check_report,
    checkable_figures,
)


class _Source:
    def __init__(self, source_id, summary, *, title="", publisher="",
                 summary_source="abstract"):
        self.source_id = source_id
        self.evidence_summary = summary
        self.title = title
        self.publisher = publisher
        self.summary_source = summary_source


class _Finding:
    def __init__(self, finding_id, claim, source_ids):
        self.finding_id = finding_id
        self.claim = claim
        self.source_ids = source_ids


class _Report:
    def __init__(self, findings, sources):
        self.findings = findings
        self.sources = sources


def _abstract(text: str) -> str:
    """Pad to the length that marks a summary as substantive rather than a
    fragment, without changing the figures it contains."""
    return text + " " + ("filler prose. " * 40)


class FigureExtractionTests(TestCase):

    def test_figures_with_units_or_decimals_are_checkable(self):
        for claim, expected in [
            ("efficiency reached 26.1%", [("26.1", "%")]),
            ("energy density of 500 Wh/kg", [("500", "wh/kg")]),
            ("raised $50.5 million", [("50.5", "million")]),
            ("survived 10000 cycles", [("10000", "cycles")]),
        ]:
            with self.subTest(claim=claim):
                self.assertEqual(checkable_figures(claim), expected)

    def test_bare_small_integers_are_not_checkable(self):
        """'TRL 5', 'three approaches' — these appear in prose constantly and
        would bury the signal."""
        for claim in ("TRL 5 across 3 approaches", "two of the four programmes",
                      "at stage 7"):
            with self.subTest(claim=claim):
                self.assertEqual(checkable_figures(claim), [])

    def test_bare_years_are_not_checkable(self):
        """A claim dates itself against the analyst's present while citing an
        older source; demanding the year appear there flags a correct
        sentence."""
        self.assertEqual(checkable_figures("as of 2026 no product exists"), [])

    def test_a_year_with_a_unit_is_a_quantity_not_a_date(self):
        self.assertIn(("2024", "gwh"), checkable_figures("shipped 2024 GWh of capacity"))

    def test_year_before_european_is_not_misread_as_eur_currency(self):
        """The paid pilot's "2013 European patent" is a date plus adjective."""
        self.assertEqual(checkable_figures("The 2013 European patent describes casting"), [])

    def test_explicit_eur_amount_after_year_shaped_number_remains_checkable(self):
        self.assertEqual(checkable_figures("The contract value was 2013 EUR"), [("2013", "eur")])

    def test_round_numbers_behind_a_comparative_are_bounds_not_quotations(self):
        """The false positives that motivated this rule. Each is sound given
        sources stating a larger figure."""
        for claim in ("pressures above 100 GPa", "more than 10 years before",
                      "up to 500 Wh/kg", "nearly 50 million", "at least 20%"):
            with self.subTest(claim=claim):
                self.assertEqual(checkable_figures(claim), [])

    def test_precise_figures_survive_a_qualifier(self):
        """'approximately 26.1%' is still quoting 26.1 — only round numbers
        behind a comparative are treated as the analyst's own threshold."""
        self.assertEqual(checkable_figures("approximately 26.1%"), [("26.1", "%")])

    def test_thousands_separators_and_trailing_zeros_are_formatting(self):
        self.assertEqual(checkable_figures("1,250.0 Wh/kg"), [("1250", "wh/kg")])


@pytest.mark.parametrize("space", [" ", "\u00a0", "\u202f", "\u2009"])
def test_thousands_groups_in_measurements_and_amounts(space):
    assert checkable_figures(f"1{space}234{space}567 cycles") == [("1234567", "cycles")]
    assert checkable_figures(f"1{space}600.5 mm") == [("1600.5", "mm")]
    assert checkable_figures(f"$1{space}600 million") == [("1600", "million")]
    assert checkable_figures(f"150{space}200 mm") == [("200" if space == " " else "150200", "mm")]
    assert checkable_figures(f"1{space}600%") == [("600" if space == " " else "1600", "%")]
    assert ("1600", "cycles") in _source_figures(f"1{space}600 and 2{space}600 cycles")


@pytest.mark.parametrize(("text", "expected"), [
    ("12 600 cycles", [("12600", "cycles")]),
    ("300 000 mm", [("300000", "mm")]),
    ("100 200 030 mm", [("100200030", "mm")]),
    ("2024 600 cycles", [("600", "cycles")]),
    ("in 2024 100 mm", [("100", "mm")]),
    ("Table 3 600 mm", [("600", "mm")]),
    ("trial 5 200 mg", [("200", "mg")]),
    ("| 1 | 600 cycles", [("600", "cycles")]),
    ("150 200 250 mm", [("250", "mm")]),
    ("1, 600 cycles", [("600", "cycles")]),
    ("0 600 mm", [("600", "mm")]),
    ("A1 600 mm", [("600", "mm")]),
    ("IL-6 200 mg", [("200", "mg")]),
    ("GPT-4 600 mm", [("600", "mm")]),
    ("IL‑6 200 mg", [("200", "mg")]),
    ("10^3 600 mm", [("1000", ""), ("600", "mm")]),
    ("4 809 811 2010", []),
    ("step 3 100% inspected", [("100", "%")]),
    ("1\n600 cycles", [("600", "cycles")]),
    ("1 600,5 mm", [("600.5", "mm")]),
    ("2.1 600 mm", [("2.1", ""), ("600", "mm")]),
])
def test_space_grouping_distinguishes_quantities_from_adjacent_numbers(text, expected):
    assert checkable_figures(text) == expected


class DetectionTests(TestCase):

    def _report(self, claim, summary, **source_kw):
        return _Report(
            findings=[_Finding("F1", claim, ["A1"])],
            sources=[_Source("A1", _abstract(summary), **source_kw)],
        )

    def test_space_grouping_in_claim_and_source(self):
        for claim, source, expected in [
            ("1,600 cycles", "1 600 cycles", "grounded"),
            ("1 600 cycles", "1,600 cycles", "grounded"),
            ("25,000 km", "25 000 km", "grounded"),
            ("600 cycles", "1 600 cycles", "ungrounded"),
            ("1 600 cycles", "2 600 cycles", "ungrounded"),
            ("600 cycles", "between 1 600 and 2 000 cycles", "ungrounded"),
            ("between 1,600 and 2,000 cycles", "between 1 600 and 2 000 cycles", "grounded"),
            ("1,600 cycles", "1 600 ppm", "unverifiable"),
            ("600 cycles", "1 600 ppm", "ungrounded"),
        ]:
            with self.subTest(claim=claim, source=source):
                result = check_report(self._report("The coating lasts " + claim,
                                                   "The coating lasts " + source))
                self.assertEqual(result.checks[0].status, expected)

    def test_raised_decimal_point_in_the_claim_or_the_source(self):
        for claim, source in (
            ("26.1%", "26·1%"),
            ("48.2%", "48·2%"),
            ("2.5 mg", "2·5 mg"),
            ("1 600·5 mg", "1600.5 mg"),
            ("1600.5 mg", "1 600·5 mg"),
            ("48·2%", "48.2%"),
            ("效率 26·1%", "26.1%"),
            ("效率为26·1%", "26.1%"),
        ):
            with self.subTest(claim=claim, source=source):
                result = check_report(self._report(claim, source))
                self.assertEqual([check.status for check in result.checks], ["grounded"])

    def test_hydrate_formulas_do_not_introduce_an_unknown_quantity(self):
        for claim, source, status in (
            ("Ca(NO3)2·4H2O gave a yield of 81.3%", "Calcium nitrate gave a yield of 81.3%", "grounded"),
            ("The loading is 2.6%", "Ni(NO3)2·6H2O was used", "ungrounded"),
        ):
            with self.subTest(claim=claim):
                result = check_report(self._report(claim, source))
                self.assertEqual([check.status for check in result.checks], [status])

    def test_fractional_tail_is_not_separate_evidence(self):
        result = check_report(self._report("1%", "The measured value was 26·1%."))
        self.assertEqual(result.checks[0].ungrounded, ("1%",))

    def test_figure_absent_from_the_cited_source_is_flagged(self):
        """The whole point: a specific number attached to a citation that
        never mentions it."""
        result = check_report(self._report(
            "efficiency reached 26.1%", "This paper reports 19.2% efficiency."))
        self.assertEqual(result.ungrounded_count, 1)
        self.assertEqual(result.checks[0].ungrounded, ("26.1%",))

    def test_figure_present_in_the_cited_source_is_not_flagged(self):
        result = check_report(self._report(
            "efficiency reached 26.1%", "We measured 26.1% under AM1.5G."))
        self.assertEqual(result.ungrounded_count, 0)
        self.assertEqual(result.checks[0].status, "grounded")

    def test_a_claim_rounding_a_source_figure_is_not_flagged(self):
        """26.1 against a source's 26.15 is quoting it, not inventing it."""
        result = check_report(self._report(
            "efficiency reached 26.1%", "A certified 26.15% was achieved."))
        self.assertEqual(result.ungrounded_count, 0)

    def test_the_figure_may_come_from_any_cited_source(self):
        report = _Report(
            findings=[_Finding("F1", "reached 500 Wh/kg", ["A1", "A2"])],
            sources=[_Source("A1", _abstract("unrelated chemistry discussion")),
                     _Source("A2", _abstract("we report 500 Wh/kg in a pouch cell"))],
        )
        self.assertEqual(check_report(report).ungrounded_count, 0)

    def test_only_cited_sources_count(self):
        """A figure that appears in some other source in the registry does not
        make this citation support the claim."""
        report = _Report(
            findings=[_Finding("F1", "reached 500 Wh/kg", ["A1"])],
            sources=[_Source("A1", _abstract("unrelated chemistry discussion")),
                     _Source("A2", _abstract("we report 500 Wh/kg in a pouch cell"))],
        )
        self.assertEqual(check_report(report).ungrounded_count, 1)

    def test_hyphenated_units_support_spaced_claims(self):
        for source, claim, figure in (
            ("an 18-month trial", "a trial of 18 months", ("18", "months")),
            ("a 60-GWh plant", "a plant of 60 GWh", ("60", "gwh")),
            ("a 300-mm wafer", "a wafer of 300 mm", ("300", "mm")),
            ("a 1.5-mm film", "a film of 1.5 mm", ("1.5", "mm")),
        ):
            with self.subTest(source=source):
                self.assertEqual(checkable_figures(source), [figure])
                result = check_report(self._report(claim, source))
                self.assertEqual(result.checks[0].status, "grounded")

    def test_hyphenated_duration_must_match_the_claim(self):
        result = check_report(self._report("A trial of 24 months", "an 18-month trial"))
        self.assertEqual(result.checks[0].status, "ungrounded")

    def test_hyphenated_units_can_start_compound_adjectives(self):
        for hyphen in ("-", "\u2010", "\u2011"):
            with self.subTest(hyphen=hyphen):
                self.assertEqual(checkable_figures(f"a 2{hyphen}year-old child"), [("2", "years")])
                self.assertEqual(checkable_figures(f"a 300{hyphen}mm-wide strip"), [("300", "mm")])

    def test_hyphenated_units_leave_names_and_ranges_alone(self):
        for text in ("Form 10-K", "8-K", "3-T", "10-V", "GPT-4", "COVID-19", "2024-2030",
                     "10-fold", "18-monthly", "3--kg", "3–kg", "60-GWh2", "GPT-4-year",
                     "Surpass-1-20-Billion-in-2026"):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [])
        self.assertEqual(checkable_figures("3-5 years"), [("3–5", "years")])

    def test_a_word_multiplier_is_grounded_by_the_hyphenated_form(self):
        result = check_report(self._report(
            "Uptake rose 3.73 times.",
            "Uptake rose 3.73-fold compared with the control."))
        self.assertEqual(result.ungrounded_count, 0)
        self.assertEqual(result.checks[0].status, "grounded")

    def test_a_hyphenated_multiplier_is_grounded_by_the_word_form(self):
        result = check_report(self._report(
            "Uptake rose 3.73-fold.",
            "Uptake rose 3.73 times compared with the control."))
        self.assertEqual(result.ungrounded_count, 0)
        self.assertEqual(result.checks[0].status, "grounded")


class UnitTests(TestCase):
    """Same digits, different quantity.

    Without the unit, "efficiency reached 26.1%" is satisfied by a source
    reporting "26.1 million in revenue" — a verified citation to a sentence
    about something else entirely. Raised by an external review; the first
    version of this screen compared numbers only.
    """

    def _report(self, claim, summary):
        return _Report(
            findings=[_Finding("F1", claim, ["A1"])],
            sources=[_Source("A1", _abstract(summary))],
        )

    def test_a_percentage_is_not_satisfied_by_a_money_figure(self):
        result = check_report(self._report(
            "efficiency reached 26.1%", "Revenue of 26.1 million was reported."))
        self.assertEqual(result.ungrounded_count, 1)

    def test_power_is_not_satisfied_by_mass(self):
        result = check_report(self._report(
            "a 100 MW plant", "The 100 kg sample was characterised."))
        self.assertEqual(result.ungrounded_count, 1)

    def test_the_same_unit_still_matches(self):
        result = check_report(self._report(
            "a 100 MW plant", "They commissioned a 100 MW installation."))
        self.assertEqual(result.ungrounded_count, 0)

    def test_rate_numerator_case_in_claim_and_source(self):
        for left, right, expected in (
            ("5.1 MV/cm", "5.1 mV/cm", "ungrounded"),
            ("2.4 MW/kg", "2.4 mW/kg", "ungrounded"),
            ("2.5 Gb/s", "2.5 GB/s", "ungrounded"),
            ("3.5 M/s", "3.5 m/s", "ungrounded"),
            ("2.5 mL/min", "2.5 ML/min", "unverifiable"),
            ("0.8 Mt/yr", "0.8 mt/yr", "unverifiable"),
            ("2.4 kW/kg", "2.4 KW/kg", "unverifiable"),
            ("3 L/h", "3 l/h", "grounded"),
            ("5 mL/min", "5 ml/min", "grounded"),
            ("2.4 kW/kg", "2.4 kW/kg", "grounded"),
            ("40 USD/m³", "40 usd/m³", "grounded"),
            ("50 mV/s", "50 mV s⁻¹", "grounded"),
        ):
            for claim, source in ((left, right), (right, left)):
                with self.subTest(claim=claim, source=source):
                    self.assertEqual(check_report(self._report(claim, source)).checks[0].status, expected)

    def test_spellings_of_one_unit_are_the_same_unit(self):
        """A claim writing % against a source writing percent is quoting it."""
        result = check_report(self._report(
            "efficiency reached 26.1%", "We measured 26.1 percent efficiency."))
        self.assertEqual(result.ungrounded_count, 0)

    def test_weight_percent_is_read_as_a_unit_in_each_spelling(self):
        """Materials papers state composition in wt%. Read as an unknown
        suffix, it left every such claim unverifiable: on 2026-12-08 a
        LiFePO4 run had 0 claims checked, 4 that could not be."""
        for text, figure in (
            ("Li0.85FePO4 to Li1.03FePO4 (3.75 to 4.53 wt% Li)", ("4.53", "wt%")),
            ("800°C annealing raised Li content from 6.99 to 7.20 wt%", ("7.2", "wt%")),
            ("Li content rose to 4.53 wt.% after relithiation", ("4.53", "wt%")),
            ("Li content rose to 4.53 wt % after relithiation", ("4.53", "wt%")),
            ("Li content rose to 4.53 weight percent", ("4.53", "wt%")),
        ):
            with self.subTest(text=text):
                figures = checkable_figures(text)
                self.assertIn(figure, figures)
                self.assertFalse([unit for _, unit in figures if unit.startswith("?unknown:")], figures)

    def test_atomic_and_volume_percent_are_units_of_their_own(self):
        self.assertEqual(checkable_figures("12 at.% Mn and 3.5 vol% pores"), [("12", "at%"), ("3.5", "vol%")])
        self.assertEqual(checkable_figures("1.5 at% Mn, 2.5 vol.% pores"), [("1.5", "at%"), ("2.5", "vol%")])
        # "at" as a preposition is not atomic percent
        self.assertEqual(checkable_figures("the ratio rose to 5.5 at 300 K"), [("5.5", ""), ("300", "k")])

    def test_weight_percent_is_matched_by_weight_percent_not_by_a_plain_percentage(self):
        """26 wt% is not 26%: the same digits as a share of mass and as a
        share of something else the source measured."""
        claim = "Li content rose to 4.53 wt%"
        grounded = check_report(self._report(claim, "Relithiation restored 4.53 wt.% Li."))
        self.assertEqual(grounded.checks[0].status, "grounded")
        plain = check_report(self._report(claim, "Capacity retention fell by 4.53% after cycling."))
        self.assertEqual(plain.ungrounded_count, 1)
        self.assertEqual(plain.checks[0].ungrounded, ("4.53 wt%",))
        reverse = check_report(self._report("retention fell by 4.53%", "The cathode held 4.53 wt% Li."))
        self.assertEqual(reverse.ungrounded_count, 1)

    def test_a_source_figure_without_a_unit_still_counts(self):
        """Absence of a unit is not evidence of a different one. Refusing it
        would turn "the source wrote the number without repeating the unit"
        into an accusation of fabrication — the same error this module refuses
        to make about missing text."""
        result = check_report(self._report(
            "efficiency reached 26.1%", "The measured value was 26.1 under AM1.5G."))
        self.assertEqual(result.ungrounded_count, 0)

    def test_the_reported_figure_keeps_its_unit(self):
        """A report saying "26.1 is absent" when the claim said "26.1%" sends
        the reader looking for the wrong thing."""
        result = check_report(self._report(
            "efficiency reached 26.1%", "Revenue of 26.1 million was reported."))
        self.assertEqual(result.checks[0].ungrounded, ("26.1%",))


class SilenceIsNotDisagreementTests(TestCase):
    """The distinction the module exists to preserve: an absent signal read as
    a negative finding is the failure mode this codebase keeps meeting."""

    def test_snippet_sourced_claims_are_unverifiable_not_ungrounded(self):
        report = _Report(
            findings=[_Finding("F1", "efficiency reached 26.1%", ["A1"])],
            sources=[_Source("A1", _abstract("a long snippet without the figure"),
                             summary_source="search_snippet")],
        )
        result = check_report(report)
        self.assertEqual(result.ungrounded_count, 0)
        self.assertEqual(result.unverifiable_count, 1)
        self.assertIn("fragment", result.checks[0].unverifiable_reason)

    def test_a_long_snippet_is_still_a_fragment(self):
        """Length does not make a truncation complete. The label wins, or
        'we did not see it' silently becomes 'it is not there'."""
        report = _Report(
            findings=[_Finding("F1", "efficiency reached 26.1%", ["A1"])],
            sources=[_Source("A1", "x " * 5000, summary_source="search_snippet")],
        )
        self.assertEqual(check_report(report).unverifiable_count, 1)

    def test_short_unlabelled_summaries_are_treated_as_fragments(self):
        report = _Report(
            findings=[_Finding("F1", "efficiency reached 26.1%", ["A1"])],
            sources=[_Source("A1", "Short note, no figure.", summary_source=None)],
        )
        self.assertEqual(check_report(report).unverifiable_count, 1)

    def test_excerpt_presence_issue_table(self):
        snippet_reason = (
            "every cited source carries only a search snippet, which is "
            "a fragment — a figure missing from it is not evidence the "
            "source lacks it"
        )
        cases = (
            (
                "efficiency reached 26.1%",
                [_Source("M1", "We measured 26.1%.", summary_source="search_snippet")],
                "grounded", ("26.1%",), (), (1, 0, 0), None,
            ),
            (
                "efficiency reached 26.1%",
                [_Source("M1", "No matching figure.", summary_source="search_snippet")],
                "unverifiable", (), (), (0, 0, 1), snippet_reason,
            ),
            (
                "efficiency reached 26.1% and lasted 500 cycles",
                [_Source("M1", "We measured 26.1%.", summary_source="search_snippet")],
                "unverifiable", ("26.1%",), (), (0, 0, 1), snippet_reason,
            ),
            (
                "efficiency reached 26.1%",
                [
                    _Source("A1", _abstract("No matching figure.")),
                    _Source("M1", "We measured 26.1%.", summary_source="search_snippet"),
                ],
                "grounded", ("26.1%",), (), (1, 0, 0), None,
            ),
            (
                "efficiency reached 26.1%",
                [
                    _Source("A1", _abstract("No matching figure.")),
                    _Source("M1", "Also no matching figure.", summary_source="search_snippet"),
                ],
                "ungrounded", (), ("26.1%",), (1, 1, 0), None,
            ),
        )
        for claim, sources, status, grounded, ungrounded, counts, reason in cases:
            with self.subTest(claim=claim, sources=[s.summary_source for s in sources]):
                report = _Report([_Finding("F1", claim, [s.source_id for s in sources])], sources)
                result = check_report(report)
                check = result.checks[0]
                self.assertEqual((result.checked_count, result.ungrounded_count,
                                  result.unverifiable_count), counts)
                self.assertEqual((check.status, check.grounded, check.ungrounded,
                                  check.unverifiable_reason),
                                 (status, grounded, ungrounded, reason))
                self.assertEqual(check.as_dict().get("grounded_figures"),
                                 list(grounded) if grounded else None)

    def test_figures_split_across_excerpts_and_abstract_are_found(self):
        cases = (
            [
                _Source("M1", "We measured 26.1%.", summary_source="search_snippet"),
                _Source("M2", "The cell lasted 500 cycles.", summary_source="search_snippet"),
            ],
            [
                _Source("A1", _abstract("We measured 26.1%.")),
                _Source("M1", "The cell lasted 500 cycles.", summary_source="search_snippet"),
            ],
        )
        for sources in cases:
            with self.subTest(sources=[s.summary_source for s in sources]):
                report = _Report(
                    [_Finding("F1", "efficiency reached 26.1% and lasted 500 cycles",
                              [s.source_id for s in sources])],
                    sources,
                )
                result = check_report(report)
                check = result.checks[0]
                self.assertEqual((result.checked_count, result.ungrounded_count,
                                  result.unverifiable_count), (1, 0, 0))
                self.assertEqual((check.status, check.grounded, check.ungrounded),
                                 ("grounded", ("26.1%", "500 cycles"), ()))

    def test_short_unlabelled_text_counts_presence_but_not_absence(self):
        snippet_reason = (
            "every cited source carries only a search snippet, which is "
            "a fragment — a figure missing from it is not evidence the "
            "source lacks it"
        )
        source = _Source("A1", "Short note with 26.1%.", summary_source=None)

        found = check_report(_Report([_Finding("F1", "efficiency reached 26.1%", ["A1"])], [source]))
        self.assertEqual((found.checked_count, found.ungrounded_count, found.unverifiable_count), (1, 0, 0))
        self.assertEqual((found.checks[0].status, found.checks[0].grounded), ("grounded", ("26.1%",)))

        partial = check_report(_Report(
            [_Finding("F1", "efficiency reached 26.1% and lasted 500 cycles", ["A1"])], [source]))
        check = partial.checks[0]
        self.assertEqual((partial.checked_count, partial.ungrounded_count, partial.unverifiable_count), (0, 0, 1))
        self.assertEqual((check.status, check.grounded, check.ungrounded, check.unverifiable_reason),
                         ("unverifiable", ("26.1%",), (), snippet_reason))
        self.assertEqual(check.as_dict().get("grounded_figures"), ["26.1%"])

    def test_excerpt_presence_still_checks_units_and_whole_numbers(self):
        for summary, status, grounded, counts in (
            ("We measured 26.1%.", "grounded", ("26.1%",), (1, 0, 0)),
            ("We measured 26.1 Wh/kg.", "unverifiable", (), (0, 0, 1)),
            ("We measured 126.1%.", "unverifiable", (), (0, 0, 1)),
        ):
            with self.subTest(summary=summary):
                report = _Report(
                    [_Finding("F1", "efficiency reached 26.1%", ["M1"])],
                    [_Source("M1", summary, summary_source="search_snippet")],
                )
                result = check_report(report)
                check = result.checks[0]
                self.assertEqual((result.checked_count, result.ungrounded_count,
                                  result.unverifiable_count), counts)
                self.assertEqual((check.status, check.grounded, check.ungrounded),
                                 (status, grounded, ()))

    def test_an_excerpt_that_lacks_the_figure_does_not_hide_that_it_is_missing(self):
        for claim, excerpt in (
            ("efficiency reached 26.1%", "A module costs 5–10 USD."),
            ("the share reached 25%", "Report, PDF, 25 pages."),
            ("it was cooled by 4 °C", "It was charged at 4 C."),
        ):
            with self.subTest(claim=claim):
                sources = [
                    _Source("A1", _abstract("No matching figure.")),
                    _Source("M1", excerpt, summary_source="search_snippet"),
                ]
                check = check_report(_Report([_Finding("F1", claim, ["A1", "M1"])], sources)).checks[0]
                self.assertEqual((check.status, check.grounded), ("ungrounded", ()))

    def test_a_figure_cut_off_in_an_excerpt_is_not_joined_with_the_next_text(self):
        sources = [
            _Source("M1", "The cell lasted 500", summary_source="search_snippet"),
            _Source("M2", "No figure.", summary_source="search_snippet", title="Cycles of growth"),
        ]
        check = check_report(_Report(
            [_Finding("F1", "the cell lasted 500 cycles", ["M1", "M2"])], sources)).checks[0]
        self.assertEqual((check.status, check.grounded), ("unverifiable", ()))

    def test_excerpts_alone_keep_their_reason_unless_they_state_a_limit(self):
        for claim, summary, reason in (
            ("it took 24.5 furlongs", "It took a while.", "only a search snippet"),
            ("it is 5–10% better", "It is better.", "only a search snippet"),
            ("efficiency reached 26.1%", "It costs 5–10 USD.", "only a search snippet"),
            ("it stores 400 Wh/kg", "It stores up to 400 Wh/kg.", "only as a limit or an estimate"),
        ):
            with self.subTest(claim=claim):
                check = check_report(_Report(
                    [_Finding("F1", claim, ["M1"])],
                    [_Source("M1", summary, summary_source="search_snippet")])).checks[0]
                self.assertEqual(check.status, "unverifiable")
                self.assertIn(reason, check.unverifiable_reason)

    def test_a_claim_citing_nothing_in_the_registry_is_unverifiable(self):
        report = _Report(
            findings=[_Finding("F1", "efficiency reached 26.1%", ["A9"])],
            sources=[_Source("A1", _abstract("something else"))],
        )
        result = check_report(report)
        self.assertEqual(result.unverifiable_count, 1)
        self.assertEqual(result.ungrounded_count, 0)

    def test_qualitative_claims_are_neither_passed_nor_failed(self):
        """No figure means this screen has no opinion. Counting it as checked
        would imply a verification that never happened."""
        report = _Report(
            findings=[_Finding("F1", "the field is maturing steadily", ["A1"])],
            sources=[_Source("A1", _abstract("a discussion"))],
        )
        result = check_report(report)
        self.assertEqual((result.checked_count, result.ungrounded_count,
                          result.unverifiable_count), (0, 0, 0))
        self.assertEqual(result.checks, ())


class RobustnessTests(TestCase):

    def test_check_never_raises(self):
        """It runs beside a finished assessment; an audit bug must not
        destroy the thing it was auditing."""
        class _Exploding:
            @property
            def findings(self):
                raise RuntimeError("boom")

        result = check_report(_Exploding())
        self.assertIn("boom", result.error)

    def test_empty_report_is_handled(self):
        result = check_report(_Report([], []))
        self.assertEqual(result.checked_count, 0)
        self.assertIsNone(result.error)

    def test_payload_is_json_serialisable_and_omits_the_clean_rows(self):
        """A run where everything is grounded should produce a short file, or
        nobody opens it."""
        import json

        report = _Report(
            findings=[_Finding("F1", "reached 500 Wh/kg", ["A1"]),
                      _Finding("F2", "reached 900 Wh/kg", ["A1"])],
            sources=[_Source("A1", _abstract("we report 500 Wh/kg"))],
        )
        data = check_report(report).as_dict()
        self.assertIsInstance(json.dumps(data), str)
        self.assertEqual([f["finding_id"] for f in data["findings"]], ["F2"])
        self.assertEqual(data["checked"], 2)
        self.assertEqual(data["ungrounded"], 1)

    def test_empty_report_serialises(self):
        self.assertEqual(GroundingReport().as_dict()["checked"], 0)


class SummarySourceLabellingTests(TestCase):
    """The screen decides whether absence means anything by reading
    summary_source, so the label has to be accurate at the point it is set.

    It was not. Two different things both landed on None: a real Lens patent
    abstract (the builder never set the field) and a truncated Google Patents
    extract (the web builder labelled only the market domain). One field, two
    opposite meanings, and this screen read both as complete text — so it was
    reasoning about absence in roughly two thirds of the patent domain on
    fragments that end in "[...]".
    """

    def test_lens_patent_abstract_is_labelled_abstract(self):
        from datetime import date

        from academic_agent.source_pipeline import _patent_source_from_lens

        record = {
            "lens_id": "123-456-789",
            "biblio": {
                "invention_title": [{"text": "Solid state battery with solid electrolyte for electric vehicles", "lang": "en"}],
                "publication_reference": {"jurisdiction": "US", "doc_number": "11111111"},
                "parties": {"applicants": [{"extracted_name": {"value": "Acme Corp"}}]},
                "publication_date": "2021-05-04",
            },
            "abstract": [{"text": "A solid-state electrochemical cell achieving "
                                  "500 Wh/kg with a sulfide electrolyte. " * 4}],
        }
        source, reason = _patent_source_from_lens(
            record, "P1", date(2026, 1, 1), "solid state batteries")
        self.assertIsNotNone(source, reason)
        self.assertEqual(source.summary_source, "abstract")

    def test_lens_record_without_an_abstract_is_not_labelled_abstract(self):
        """The builder falls back to a synthesised one-liner when the record
        carries no abstract; calling that an abstract would be the same lie in
        the other direction."""
        from datetime import date

        from academic_agent.source_pipeline import _patent_source_from_lens

        record = {
            "lens_id": "123-456-789",
            "biblio": {
                "invention_title": [{"text": "A solid electrolyte cell for vehicles",
                                     "lang": "en"}],
                "publication_reference": {"jurisdiction": "US", "doc_number": "11111111"},
                "parties": {"applicants": [{"extracted_name": {"value": "Acme Corp"}}]},
                "publication_date": "2021-05-04",
            },
        }
        source, reason = _patent_source_from_lens(
            record, "P1", date(2026, 1, 1), "solid state batteries")
        if source is not None:
            self.assertNotEqual(source.summary_source, "abstract")

    def test_web_extracts_are_labelled_snippet_in_every_domain(self):
        """Not only market. A Google Patents page extract is as truncated as a
        market report's, and labelling one and not the other is what made the
        field unreadable."""
        from datetime import date

        from academic_agent.source_pipeline import _web_source

        snippet = ("FIELD OF THE INVENTION The present invention relates to "
                   "batteries for electric vehicles. " * 6)
        # Each domain applies its own host allowlist, so the URL has to be one
        # that domain accepts; the label is what is under test, not the filter.
        for domain, link in (
            ("patent", "https://patents.google.com/patent/US11111111B2/en"),
            ("market", "https://www.reuters.com/business/energy/solid-state-2026"),
        ):
            with self.subTest(domain=domain):
                source, reason = _web_source(
                    {"title": "Solid-state battery cell with sulfide electrolyte",
                     "link": link, "snippet": snippet},
                    "P1", domain, date(2026, 1, 1), lambda _u: (True, ""))
                self.assertIsNotNone(source, reason)
                self.assertEqual(source.summary_source, "search_snippet")


class PerDomainReportingTests(TestCase):
    """One aggregate number cannot say both things.

    Across the 30-run baseline the overall figure was 14% checkable, which
    reads as "this screen barely works". Split by domain it was academic 92%,
    market 0% — and the market zero is a fact about market reports, which have
    no abstract anywhere, not a shortfall in the check. Reporting only the
    aggregate invites exactly the wrong conclusion about both.
    """

    def _tasks(self):
        import json

        class _Task:
            def __init__(self, raw):
                self.raw = raw

        def report(prefix, claim, summary, summary_source):
            return json.dumps({
                # EvidenceReport requires these; the screen ignores them, but
                # a report that fails to parse is skipped entirely and the
                # test would pass vacuously.
                "topic": "solid state batteries", "scope_summary": "s" * 40,
                "search_queries": ["q"], "limitations": ["l" * 40],
                "findings": [{
                    "finding_id": f"{prefix}F1", "category": "performance", "claim": claim,
                    "claim_type": "observed_fact", "source_ids": [f"{prefix}1"],
                    "confidence": "high",
                    "commercial_implication": "implication text",
                    "limitations": None,
                }],
                "sources": [{
                    "source_id": f"{prefix}1", "title": "a source title",
                    "url": "https://example.test/a", "doi": None, "publisher": "Publisher",
                    "published_date": None, "accessed_date": "2026-01-01",
                    "source_type": "academic_paper", "credibility_tier": "high",
                    "credibility_reason": "a stated reason", "evidence_summary": summary,
                    "summary_source": summary_source, "citation_count": None,
                }],
            })

        long = " ".join(["filler prose."] * 60)
        return [
            # academic: a real abstract, and the figure is in it
            _Task(report("A", "efficiency reached 26.1%", f"We measured 26.1%. {long}",
                         "abstract")),
            # patent: nothing quantitative to check
            _Task(report("P", "the filing describes a layered cell", f"text. {long}",
                         "abstract")),
            # market: a figure, but only a truncated page extract to check against
            _Task(report("M", "the market reached $12.5 billion",
                         f"a page extract. {long}", "search_snippet")),
        ]

    def test_counts_are_broken_out_by_domain(self):
        import tempfile

        from academic_agent.run_output import save_claim_grounding

        with tempfile.TemporaryDirectory() as tmp:
            totals = save_claim_grounding(self._tasks(), run_id="r",
                                          output_root=Path(tmp))
        by_domain = totals["by_domain"]
        self.assertEqual(by_domain["academic"]["checked"], 1)
        self.assertEqual(by_domain["academic"]["ungrounded"], 0)
        self.assertEqual(by_domain["market"]["checked"], 0)
        self.assertEqual(by_domain["market"]["unverifiable"], 1)

    def test_the_breakdown_reaches_the_artifact_too(self):
        import json
        import tempfile

        from academic_agent.run_output import save_claim_grounding

        with tempfile.TemporaryDirectory() as tmp:
            save_claim_grounding(self._tasks(), run_id="r", output_root=Path(tmp))
            payload = json.loads(
                (Path(tmp) / "r" / "claim_grounding.json").read_text(encoding="utf-8"))
        self.assertIn("by_domain", payload)
        self.assertEqual(payload["checked"], 1)

    def test_no_distinctive_figures_is_recorded_as_not_applicable(self):
        import json
        import tempfile

        from academic_agent.run_output import save_claim_grounding

        tasks = self._tasks()
        for task in tasks:
            payload = json.loads(task.raw)
            for finding in payload["findings"]:
                finding["claim"] = "The source describes a qualitative outcome."
            task.raw = json.dumps(payload)

        with tempfile.TemporaryDirectory() as tmp:
            summary = save_claim_grounding(
                tasks, run_id="r", output_root=Path(tmp)
            )
            artifact = json.loads(
                (Path(tmp) / "r" / "claim_grounding.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(summary["status"], "not_applicable")
        self.assertEqual(artifact["status"], "not_applicable")
        self.assertEqual(set(summary["screened_domains"]), {"academic", "patent", "market"})
        self.assertEqual(summary["unavailable_domains"], [])

    def test_missing_evidence_outputs_are_recorded_as_unavailable(self):
        import json
        import tempfile

        from academic_agent.run_output import save_claim_grounding

        with tempfile.TemporaryDirectory() as tmp:
            summary = save_claim_grounding(
                [object(), object(), object()], run_id="r", output_root=Path(tmp)
            )
            artifact = json.loads(
                (Path(tmp) / "r" / "claim_grounding.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(summary["status"], "unavailable")
        self.assertEqual(artifact["status"], "unavailable")
        self.assertEqual(
            set(summary["unavailable_domains"]), {"academic", "patent", "market"}
        )

    def test_artifact_write_failure_returns_a_visible_failed_state(self):
        import tempfile
        from unittest.mock import patch

        from academic_agent.run_output import save_claim_grounding

        with tempfile.TemporaryDirectory() as tmp, \
             patch("pathlib.Path.write_text", side_effect=OSError("private disk path")):
            with self.assertWarnsRegex(UserWarning, "claim grounding screen failed"):
                summary = save_claim_grounding(
                    self._tasks(), run_id="r", output_root=Path(tmp)
                )

        self.assertEqual(summary["status"], "failed")
        self.assertNotIn("private disk path", str(summary))


class FigureNotationBoundaryTests(TestCase):
    """Separators, signs, exponents and scripts at the edges of the lexer."""

    def test_a_comma_before_one_or_two_digits_is_a_decimal_comma(self):
        """'0,49 miliardi' was read as 49: every figure of an Italian report
        on disk was off a hundredfold, on both sides of the comparison."""
        self.assertEqual(checkable_figures("26,1%"), [("26.1", "%")])
        self.assertEqual(checkable_figures("12,5 mm"), [("12.5", "mm")])
        self.assertEqual(checkable_figures("-26,1%"), [("-26.1", "%")])
        self.assertEqual(checkable_figures("1234,5%"), [("1234.5", "%")])
        self.assertEqual(checkable_figures("0,49 miliardi")[0][0], "0.49")

    def test_three_digit_groups_remain_thousands_separators(self):
        self.assertEqual(checkable_figures("1,000 cycles"), [("1000", "cycles")])
        self.assertEqual(checkable_figures("1,000.5 kg"), [("1000.5", "kg")])
        self.assertEqual(checkable_figures("1,00,000 kg"), [("100000", "kg")])

    def test_signs_and_exponents_normalise_to_one_spelling(self):
        self.assertEqual(checkable_figures("−5 °C"), [("-5", "°c")])
        self.assertEqual(checkable_figures("1e3 kg"), [("1000", "kg")])
        self.assertEqual(checkable_figures("1e-3%"), [("0.001", "%")])

    def test_ranges_powers_and_unknown_units_abstain_rather_than_guess(self):
        self.assertEqual(checkable_figures("10–20%"), [("10–20", "%")])
        for text in ("5 ×10^3 K", "328.5 ppm", "1.5 ppm"):
            with self.subTest(text=text):
                figures = checkable_figures(text)
                self.assertEqual(len(figures), 1)
                self.assertTrue(figures[0][1].startswith("?unknown:"), figures)

    def test_a_multiplier_spelled_as_a_word_is_a_plain_number(self):
        """'3.73 times' is the same quantity as '3.73-fold'.

        Read as an unknown unit, a word multiplier made the only figure in an
        academic finding uncomparable, so the citation check set the finding
        aside instead of comparing it (live site, AF5).
        """
        for text in ("3.73 times", "3.73 fold", "3.73-fold", "3.73×"):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [("3.73", "")])
        # A bare small count stays untaken even with the word after it.
        self.assertEqual(checkable_figures("taken 3 times a day"), [])

    def test_map_threshold_versus_and_fps_units(self):
        """Skip '@' in 'mAP@0.5', read 'versus'/'vs' as prose, and 'FPS' as a unit."""
        text = "66.78±0.12% mAP@0.5 versus 64.87±0.12% mAP@0.5, with 50.0 versus 48.8 FPS"
        self.assertEqual(
            checkable_figures(text),
            [("66.78", "%"), ("64.87", "%"), ("48.8", "fps")],
        )
        figures_vs = checkable_figures("41.2 vs 39.8")
        self.assertFalse(any(unit.startswith("?unknown:") for _, unit in figures_vs))


    def test_fullwidth_digits_and_percent_are_not_read(self):
        """Pinned, not endorsed: a Chinese report writing ５０％ states a figure
        this screen cannot see, so it is neither checked nor flagged."""
        self.assertEqual(checkable_figures("５０％"), [])
        self.assertEqual(checkable_figures("50 ％"), [])

    def test_a_claim_may_round_a_source_figure_but_not_add_precision_to_it(self):
        from academic_agent.claim_grounding import _same_numeric_value

        self.assertTrue(_same_numeric_value("26", "26.1"))
        self.assertFalse(_same_numeric_value("26.1", "26"))
        self.assertTrue(_same_numeric_value("0.5", ".5"))
        self.assertTrue(_same_numeric_value("100", "1e2"))
        self.assertFalse(_same_numeric_value("abc", "abc"))


class ScreenEdgeTests(TestCase):
    """Paths the coverage run showed untested: notation limits, date ranges,
    the unit on each side of a comparison, and how an unknown unit is reported."""

    def test_middle_dot_in_products_formulas_and_units_keeps_its_reading(self):
        for text, expected in (
            ("3·10^5 Pa", [("100000", "?unknown:Pa")]),
            ("2·10⁵", [("100000", "")]),
            ("2·103", []),
            ("CuSO4·5H2O", []),
            ("Ni(NO3)2·6H2O", []),
            ("[NO3]2·5H2O", []),
            ("3·10-5 M", []),
            ("3·10–5 M", []),
            ("3·10–5·20%", [("3.1–5.2", "%")]),
            ("3·10-5·20%", [("3.1–5.2", "%")]),
            ("160 mAh·g⁻¹", [("160", "mah/g")]),
            ("1.5 mA·cm⁻²", [("1.5", "ma/cm^2")]),
            ("1·10.5%", [("10.5", "%")]),
            ("1.5·23%", [("1.5", ""), ("23", "%")]),
            ("4,2·3%", [("4.2", ""), ("3", "%")]),
            ("4^2·5%", [("5", "%")]),
            ("A12·5%", [("5", "%")]),
        ):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), expected)

    def test_milli_and_mega_prefixes_never_become_the_same_unit(self):
        self.assertEqual(checkable_figures("1.5 mWh"), [("1.5", "milliwatt-hour")])
        self.assertEqual(checkable_figures("1.5 MWh"), [("1.5", "mwh")])
        self.assertEqual(checkable_figures("2.5 mPa"), [("2.5", "millipascal")])

    def test_absurdly_long_or_large_notation_is_unknown_not_a_number(self):
        for text in ("1" * 140 + " kg", "1e200 kg", "1e-150%"):
            with self.subTest(text=text[:20]):
                figures = checkable_figures(text)
                self.assertEqual(len(figures), 1)
                self.assertEqual(figures[0][1], "?unknown:numeric notation")

    def test_year_ranges_and_small_count_ranges_are_not_figures_but_a_large_range_is_visible(self):
        self.assertEqual(checkable_figures("the 2020-2024 programme"), [])
        self.assertEqual(checkable_figures("funded 2019–23"), [])
        self.assertEqual(checkable_figures("TRL 4-5 today"), [])
        self.assertEqual(checkable_figures("costs 1000-2000"), [("1000–2000", "")])

    def test_a_rendered_figure_keeps_its_unit_spacing(self):
        report = _Report(
            findings=[_Finding("F1", "Energy density reached 500 Wh/kg at 26.1% efficiency.", ["A1"])],
            sources=[_Source("A1", _abstract("The cell delivered 500 Wh/kg and 26.1% efficiency."))],
        )
        shown = check_report(report).checks[0].as_dict()
        self.assertEqual(shown["status"], "grounded")
        self.assertEqual(shown["grounded_figures"], ["500 Wh/kg", "26.1%"])

    def test_non_finite_values_never_compare_equal(self):
        from academic_agent.claim_grounding import _same_numeric_value

        self.assertFalse(_same_numeric_value("Infinity", "Infinity"))
        self.assertFalse(_same_numeric_value("NaN", "NaN"))
        self.assertFalse(_same_numeric_value("1", "Infinity"))

    def test_an_unknown_unit_on_either_side_neither_supports_nor_accuses(self):
        from academic_agent.claim_grounding import _supported

        self.assertFalse(_supported("26.1", "%", [("26.1", "?unknown:foo")], "26.1 foo"))
        self.assertFalse(_supported("26.1", "?unknown:foo", [("26.1", "%")], "26.1%"))
        # The unitless fallback skips haystack figures with an unknown suffix too.
        self.assertFalse(_supported("1000", "", [], "about 1000 foo"))
        self.assertTrue(_supported("1000", "", [], "1e kg then 1000 of them"))

    def test_an_unrecognised_unit_in_the_claim_is_reported_as_notation_not_as_a_result(self):
        """The production walkthrough's own case was 328 mAh/g, which the screen now
        reads; 1.5 ppm is still a real figure this screen cannot compare, and the
        source saying the same thing must not turn it into a pass, nor its
        silence into an accusation. (This used 328 μM until #1084 taught the
        screen molar units.)"""
        report = _Report(
            findings=[_Finding("F1", "Concentration reached 1.5 ppm.", ["A1"])],
            sources=[_Source("A1", _abstract("A concentration of 1.5 ppm was measured."))],
        )
        audit = check_report(report).as_dict()
        self.assertEqual((audit["checked"], audit["ungrounded"], audit["unverifiable"]), (0, 0, 1))
        self.assertIn("unrecognised numeric or unit notation", audit["findings"][0]["unverifiable_reason"])

    def test_identical_claims_with_the_same_sources_collapse_but_different_sources_do_not(self):
        findings = [_Finding("F1", "Efficiency reached 26.1%.", ["A1"]),
                    _Finding("F2", "Efficiency reached 26.1%.", ["A1"]),
                    _Finding("F3", "Efficiency reached 26.1%.", ["A2"])]
        sources = [_Source("A1", _abstract("Efficiency reached 26.1%.")),
                   _Source("A2", _abstract("Efficiency reached 26.1%."))]
        audit = check_report(_Report(findings, sources)).as_dict()
        self.assertEqual(audit["duplicates_collapsed"], 1)
        self.assertEqual(audit["checked"], 2)

    def test_structured_fields_count_as_what_the_source_states(self):
        """"10,614 citations for the 2012 paper" was once reported absent from
        a source that carried the number in citation_count."""
        source = _Source("A1", _abstract("A foundational paper."))
        source.citation_count = 10614
        source.published_date = "2012-05-01"
        report = _Report([_Finding("F1", "The paper has 10,614 citations.", ["A1"])], [source])
        audit = check_report(report).as_dict()
        self.assertEqual((audit["checked"], audit["ungrounded"]), (1, 0))

    def test_the_substantive_summary_boundary_is_exact(self):
        from academic_agent.claim_grounding import _SUBSTANTIVE_SUMMARY_CHARS, _source_is_checkable

        short = _Source("A1", "x" * (_SUBSTANTIVE_SUMMARY_CHARS - 1), summary_source=None)
        long = _Source("A1", "x" * _SUBSTANTIVE_SUMMARY_CHARS, summary_source=None)
        snippet = _Source("A1", "x" * 5000, summary_source="search_snippet")
        self.assertFalse(_source_is_checkable(short))
        self.assertTrue(_source_is_checkable(long))
        self.assertFalse(_source_is_checkable(snippet))

    def test_uncertainty_and_compound_units_with_exponents(self):
        density = checkable_figures("corrosion current density of 3.05 μA·cm⁻² (73.67% inhibition)")
        self.assertEqual(len(density), 2)
        self.assertEqual(density[0][0], "3.05")
        self.assertFalse(density[0][1].startswith("?unknown:"), density)
        self.assertEqual(density[1], ("73.67", "%"))

        strength = checkable_figures("yield strength of 646.69 ± 12.79 MPa and 103.27 ± 20% elongation")
        self.assertEqual(strength, [("646.69", "mpa"), ("103.27", "%")])
        self.assertEqual(checkable_figures("(646.69 ± 12.79) MPa"), [("646.69", "mpa")])

        self.assertEqual(checkable_figures("3.05 μA·cm⁻²"), checkable_figures("3.05 µA/cm²"))
        self.assertEqual(checkable_figures("3.05 μA·cm⁻²"), checkable_figures("3.05 µA cm-2"))
        self.assertEqual(checkable_figures("1.85 g·cm⁻³"), checkable_figures("1.85 g/cm³"))
        self.assertNotEqual(checkable_figures("3.05 μA·cm⁻²"), checkable_figures("3.05 mA·cm⁻²"))

        for source_text, expected_status in (
            ("Measured current density was 3.05 µA/cm².", "grounded"),
            ("Measured current density was 3.05 µA cm-2.", "grounded"),
            ("Measured current density was 3.05 mA·cm⁻².", "ungrounded"),
        ):
            with self.subTest(source_text=source_text):
                report = _Report(
                    findings=[_Finding("F1", "Corrosion current density of 3.05 μA·cm⁻².", ["A1"])],
                    sources=[_Source("A1", _abstract(source_text))],
                )
                self.assertEqual(check_report(report).checks[0].status, expected_status)

    def test_ascii_plus_minus_uncertainty_matches_unicode_sign(self):
        """#1829: +/-, + / -, +/− and +- are read as attached uncertainty like ±."""
        expected = checkable_figures("578.9 ± 15.2 mg/g")
        for variant in (
            "578.9 +/- 15.2 mg/g",
            "578.9 + / - 15.2 mg/g",
            "578.9 +/− 15.2 mg/g",
            "578.9 +- 15.2 mg/g",
            "(578.9 +/- 15.2) mg/g",
        ):
            with self.subTest(variant=variant):
                self.assertEqual(checkable_figures(variant), expected)

        self.assertEqual(checkable_figures("temperature of -20 °C"), [("-20", "°c")])
        self.assertEqual(checkable_figures("2+ -3 kg"), [("-3", "kg")])
        self.assertEqual(checkable_figures("C++ 5 kg"), [("5", "kg")])

        report = _Report(
            findings=[_Finding("F1", "Operated at 578.9 +/- 15.2 °C.", ["A1"])],
            sources=[_Source("A1", _abstract("Samples were held at 578.9 ± 15.2 °C."))],
        )
        self.assertEqual(check_report(report).checks[0].status, "grounded")

        # Sibling ± guards in list/range source extraction and written-figure formatting
        # treat +/- and +- the same as ± (never creating false support for "5%").
        for source_text in ("5 and 10 +/- 1%", "5 to 10 +/- 1%", "5 +/- 1 to 10%"):
            with self.subTest(source_text=source_text):
                false_support = _Report(
                    findings=[_Finding("F1", "Achieved 5% gain.", ["A1"])],
                    sources=[_Source("A1", _abstract(f"Measured {source_text} across runs."))],
                )
                self.assertEqual(check_report(false_support).checks[0].status, "ungrounded")

        ungrounded_bracket = _Report(
            findings=[_Finding("F1", "The strength was (5.2 +/- 0.3) MPa.", ["A1"])],
            sources=[_Source("A1", _abstract("The strength was 9.0 MPa."))],
        )
        self.assertEqual(
            check_report(ungrounded_bracket).checks[0].as_dict()["ungrounded_figures"],
            ["(5.2 +/- 0.3) MPa"],
        )

    def test_readable_figures_are_checked_even_when_another_figure_is_unreadable(self):
        missing_readable = check_report(_Report(
            findings=[_Finding("F1", "Reached 1.5 ppm and 73.67% inhibition.", ["A1"])],
            sources=[_Source("A1", _abstract("Reached 1.5 ppm and 50.0% inhibition."))],
        ))
        self.assertEqual((missing_readable.checked_count, missing_readable.ungrounded_count,
                          missing_readable.unverifiable_count), (1, 1, 0))
        self.assertEqual(missing_readable.checks[0].status, "ungrounded")
        self.assertEqual(missing_readable.checks[0].ungrounded, ("73.67%",))

        all_readable_found = check_report(_Report(
            findings=[_Finding("F1", "Reached 1.5 ppm and 73.67% inhibition.", ["A1"])],
            sources=[_Source("A1", _abstract("Reached 1.5 ppm and 73.67% inhibition."))],
        ))
        self.assertEqual((all_readable_found.checked_count, all_readable_found.ungrounded_count,
                          all_readable_found.unverifiable_count), (0, 0, 1))
        self.assertEqual(all_readable_found.checks[0].status, "unverifiable")
        self.assertIn("1.5 ppm", all_readable_found.checks[0].unverifiable_reason)

    def test_a_small_source_figure_with_an_unreadable_unit_abstains_instead_of_accusing(self):
        """A Semantic Scholar abstract dropped the degree sign, so "4 °C" was
        reported ungrounded against a source that says "4 C" (#1085)."""
        source = _Source("A1", _abstract(
            "The lyophilised particles were stored at ambient temperature for 12 weeks "
            "and at 4 C for at least 24 weeks."))
        for claim, status, ungrounded in (
            ("The formulation remained stable for 24 weeks at 4 °C.", "unverifiable", ()),
            ("The formulation remained stable for 24 weeks at 5 °C.", "ungrounded", ("5 °c",)),
        ):
            with self.subTest(claim=claim):
                check = check_report(_Report([_Finding("F1", claim, ["A1"])], [source])).checks[0]
                self.assertEqual((check.status, check.ungrounded), (status, ungrounded))

    def test_a_readable_unit_or_a_year_range_in_the_source_is_not_a_unit_collision(self):
        """Only the same value with an unreadable unit is a reason to abstain:
        4 kg is readably not 4 °C, and a year range is not a figure at all."""
        for text in ("A batch of 4 kg was freeze-dried.", "Funded by the 2020-2024 programme."):
            with self.subTest(text=text):
                check = check_report(_Report(
                    [_Finding("F1", "The vials were stored at 4 °C.", ["A1"])],
                    [_Source("A1", _abstract(text))],
                )).checks[0]
                self.assertEqual((check.status, check.ungrounded), ("ungrounded", ("4 °c",)))

    def test_greek_mu_and_micro_sign_match_for_si_units(self):
        self.assertEqual(checkable_figures("5 μm"), [("5", "µm")])
        self.assertEqual(checkable_figures("5 μm"), checkable_figures("5 µm"))
        self.assertEqual(checkable_figures("5 μg"), checkable_figures("5 µg"))
        self.assertEqual(checkable_figures("5 μM"), checkable_figures("5 µM"))

        report = _Report(
            findings=[_Finding("F1", "Coating thickness reached 5 μm.", ["A1"])],
            sources=[_Source("A1", _abstract("Measured coating thickness was 5 µm across samples."))],
        )
        result = check_report(report)
        self.assertEqual((result.checked_count, result.ungrounded_count, result.unverifiable_count), (1, 0, 0))
        self.assertEqual(result.checks[0].status, "grounded")


class MolarUnitTests(TestCase):
    """Molar concentrations are read as units of their own (#1084).

    Seen on the live site: a claim of "5 mM" Tris buffer was set aside as
    unverifiable, "unrecognised numeric or unit notation", against an
    abstract that says "using 5 mM Tris buffer". The letters fold to "mm",
    and the rule that mM is not mm made the unit unknown.
    """

    def test_molar_spellings_read_as_molar_units_and_mm_stays_a_length(self):
        for text, unit in (
            ("5 mM", "mmol/l"),
            ("5 µM", "µmol/l"),
            ("5 μM", "µmol/l"),
            ("5 uM", "µmol/l"),
            ("5 nM", "nmol/l"),
            ("5 mm", "mm"),
            ("5 nm", "nm"),
            ("5 um", "µm"),
        ):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [("5", unit)])

    def test_a_molar_claim_is_checked_against_the_source(self):
        source = _abstract("Particles were freeze-dried using 5 mM Tris buffer at pH 8 with 10% sucrose.")
        for claim, expected_status in (
            ("Formulated in 5 mM Tris buffer with 10% sucrose.", "grounded"),
            ("Formulated in 7 mM Tris buffer with 10% sucrose.", "ungrounded"),
        ):
            with self.subTest(claim=claim):
                result = check_report(_Report(
                    findings=[_Finding("F1", claim, ["A1"])],
                    sources=[_Source("A1", source)],
                ))
                self.assertEqual(result.checks[0].status, expected_status)

    def test_per_litre_spellings_read_as_the_same_molar_units(self):
        for text, unit in (
            ("5 mmol/L", "mmol/l"),
            ("5 mmol/l", "mmol/l"),
            ("5 mmol L-1", "mmol/l"),
            ("5 mmol·L⁻¹", "mmol/l"),
            ("5 µmol/L", "µmol/l"),
            ("5 μmol L−1", "µmol/l"),
            ("5 umol/L", "µmol/l"),
            ("5 nmol/L", "nmol/l"),
            ("5 nmol L^-1", "nmol/l"),
        ):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [("5", unit)])

    def test_a_molar_claim_is_grounded_by_a_per_litre_source(self):
        """A source writing mmol/L states the claim's mM; it must not make the
        claim ungrounded now that mM is readable (review of #1102)."""
        for source in ("Buffer was 5 mmol/L Tris.", "Buffer was 5 mmol L-1 Tris.",
                       "Buffer was 5 mmol·L⁻¹ Tris."):
            with self.subTest(source=source):
                result = check_report(_Report(
                    findings=[_Finding("F1", "Buffer was 5 mM Tris.", ["A1"])],
                    sources=[_Source("A1", _abstract(source))],
                ))
                self.assertEqual(result.checks[0].status, "grounded")

    def test_a_molar_figure_does_not_match_the_same_number_in_millimetres(self):
        result = check_report(_Report(
            findings=[_Finding("F1", "The buffer was 5 mM.", ["A1"])],
            sources=[_Source("A1", _abstract("The film was 5 mm thick."))],
        ))
        self.assertEqual(result.checks[0].status, "ungrounded")


class PerGramAndAreaUnitTests(TestCase):
    """Specific capacity, specific current and specific surface area are read in their usual spellings (#1014)."""

    _SPELLINGS = {
        "mAh per gram": ("mAh g−1", "mAh g-1", "mAh g⁻¹", "mAh·g⁻¹", "mAh/g"),
        "mA per gram": ("mA g−1", "mA g-1", "mA/g"),
        "m² per gram": ("m2 g−1", "m² g⁻¹", "m²/g", "m2/g", "m^2 g^-1"),
        "m²": ("m2", "m²"),
    }

    def test_every_spelling_gives_one_unit_and_the_units_differ(self):
        units = {}
        for name, spellings in self._SPELLINGS.items():
            found = {spelling: checkable_figures(f"It was 12.5 {spelling} here.") for spelling in spellings}
            for spelling, figures in found.items():
                with self.subTest(spelling=spelling):
                    self.assertEqual(len(figures), 1, figures)
                    self.assertEqual(figures[0][0], "12.5")
                    self.assertFalse(figures[0][1].startswith("?unknown:"), figures)
            self.assertEqual(len({figures[0][1] for figures in found.values()}), 1, found)
            units[name] = next(iter(found.values()))[0][1]
        self.assertEqual(len(set(units.values())), 4, units)
        self.assertNotIn(units["mAh per gram"], {"mah", checkable_figures("12.5 mAh")[0][1]})

    def test_a_second_part_with_a_signed_or_superscript_exponent_is_never_dropped(self):
        for text in ("2.5 kg m-2", "2.5 kg m⁻²", "2.5 kg m−2"):
            with self.subTest(text=text):
                self.assertTrue(checkable_figures(text)[0][1].startswith("?unknown:"), checkable_figures(text))

    def test_specific_current_is_read(self):
        self.assertEqual(checkable_figures("cycled at 30 mA g−1"), checkable_figures("cycled at 30 mA/g"))
        self.assertEqual(len(checkable_figures("cycled at 30 mA g−1")), 1)

    def test_a_per_gram_capacity_is_found_only_where_the_source_states_it_per_gram(self):
        claim = "The capacity reached 277.9 mAh g−1."
        for source_text, expected in (("The anode delivered 277.9 mAh/g after cycling.", "grounded"),
                                      ("The pouch cell delivered 277.9 mAh after cycling.", "ungrounded")):
            with self.subTest(source_text=source_text):
                report = _Report(findings=[_Finding("F1", claim, ["A1"])],
                                 sources=[_Source("A1", _abstract(source_text))])
                self.assertEqual(check_report(report).checks[0].status, expected)

    def test_the_af4_line_is_checked_and_grounded(self):
        claim = ("The surface area fell from 897.94 to 15.54 m2 g−1 and the capacity was 277.9 mAh g−1.")
        source = ("The specific surface area fell from 897.94 m²/g to 15.54 m²/g, "
                  "and the reversible capacity was 277.9 mAh/g.")
        result = check_report(_Report(findings=[_Finding("F1", claim, ["A1"])],
                                      sources=[_Source("A1", _abstract(source))]))
        self.assertEqual((result.checked_count, result.unverifiable_count), (1, 0))
        self.assertEqual(result.checks[0].status, "grounded")


class VoltageHardnessMicroAmpAndFormulaTests(TestCase):
    """V, mV, HV/Hv, uA/microA, spaced cm 2 exponents, and chemical formulas after units (#1075)."""

    def test_three_production_claims_are_grounded_with_every_figure(self):
        cases = (
            (
                "Achieved a flow-cell voltage of 0.18 V at 100 mA cm-2.",
                "The catalyst reduced the cell voltage to only 0.18 V at 100 mA cm-2.",
            ),
            (
                "Demonstrated 94.26% CO2 capture efficiency under flue gas conditions.",
                "The sorbent raised CO2 capture efficiency to 94.26% after 50 cycles.",
            ),
            (
                "Vickers microhardness of 56.2 HV and corrosion current dropped from 7.21 microA/cm2 to 0.34 microA/cm2.",
                "The coating showed 56.2 ± 2.8 HV and shifted current density from 7.21 μA/cm 2 to 0.34 μA/cm 2.",
            ),
        )
        for claim, source in cases:
            with self.subTest(claim=claim):
                result = check_report(_Report(
                    findings=[_Finding("F1", claim, ["A1"])],
                    sources=[_Source("A1", _abstract(source))],
                ))
                self.assertEqual((result.checked_count, result.ungrounded_count, result.unverifiable_count), (1, 0, 0))
                self.assertEqual(result.checks[0].status, "grounded")

    def test_checkable_figures_reads_voltage_hv_microamp_cm2_and_formulas(self):
        self.assertEqual(checkable_figures("0.18 V"), [("0.18", "v")])
        self.assertEqual(checkable_figures("56.2 HV"), [("56.2", "hv")])
        self.assertEqual(checkable_figures("56.2 Hv"), [("56.2", "hv")])
        self.assertEqual(checkable_figures("7.21 microA/cm2"), [("7.21", "µa/cm^2")])
        self.assertEqual(checkable_figures("7.21 uA/cm2"), [("7.21", "µa/cm^2")])
        self.assertEqual(checkable_figures("7.21 μA/cm 2 for"), [("7.21", "µa/cm^2")])
        self.assertEqual(checkable_figures("94.26% CO2 capture"), [("94.26", "%")])
        self.assertEqual(checkable_figures("5 kg H2"), [("5", "kg")])
        # Plain 20 after /cm is not an exponent; kg m2 and % m-2 stay unknown.
        self.assertNotEqual(checkable_figures("7.21 mA/cm 20 cells"), [("7.21", "ma/cm^2")])
        self.assertTrue(checkable_figures("2.5 kg m2")[0][1].startswith("?unknown:"))
        self.assertTrue(checkable_figures("20 % m-2")[0][1].startswith("?unknown:"))

    def test_v2g_kv_and_mismatched_voltages_stay_guarded(self):
        self.assertEqual(checkable_figures("10 V2G chargers"), [])
        self.assertEqual(checkable_figures("800 kV line"), [])
        self.assertEqual(checkable_figures("120 kV/360 MW"), [("360", "mw")])

        for claim, source in (
            ("The cell voltage was 0.25 V.", "The cell voltage was 0.18 V."),
            ("The overpotential was 5 mV.", "The overpotential was 5 V."),
        ):
            with self.subTest(claim=claim):
                result = check_report(_Report(
                    findings=[_Finding("F1", claim, ["A1"])],
                    sources=[_Source("A1", _abstract(source))],
                ))
                self.assertEqual((result.checked_count, result.ungrounded_count, result.unverifiable_count), (1, 1, 0))
                self.assertEqual(result.checks[0].status, "ungrounded")


class TeslaAndPeakWattTests(TestCase):
    def test_tesla_and_peak_watts_are_read(self):
        self.assertEqual(checkable_figures("requires 76.56 MWp of solar"), [("76.56", "mwp")])
        self.assertEqual(checkable_figures("a 9.2 T on-axis field"), [("9.2", "tesla")])
        self.assertEqual(checkable_figures("a 5.5 kWp array"), [("5.5", "kwp")])
        self.assertEqual(checkable_figures("a 1.2 GWp fleet"), [("1.2", "gwp")])

    def test_tonnes_and_terminal_counts_are_not_tesla(self):
        for text in ("2 t of steel", "a 2T module", "a 3T configuration"):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [])

    def test_peak_watts_do_not_match_watts(self):
        source = _Source("A1", _abstract("The plant has a total installed capacity of 76.56 MWp."))
        for claim, ungrounded in (
            ("The plant requires 76.56 MWp of solar PV capacity.", 0),
            ("The plant requires 76.56 MW of solar PV capacity.", 1),
        ):
            with self.subTest(claim=claim):
                result = check_report(_Report(findings=[_Finding("F1", claim, ["A1"])], sources=[source]))
                self.assertEqual(
                    (result.checked_count, result.ungrounded_count, result.unverifiable_count),
                    (1, ungrounded, 0),
                )


class SameWordAfterTheNumberTests(TestCase):
    """A figure without a known unit is found by the word after its number (#1888)."""

    _NOTATION = "unrecognised numeric or unit notation prevents numeric comparison: "
    _LIMIT = "only as a limit or an estimate"
    _SNIPPET = "only a search snippet"

    def _check(self, claim: str, source: str, snippet: bool = False):
        cited = (_Source("A1", source, summary_source="search_snippet") if snippet
                 else _Source("A1", _abstract(source)))
        return check_report(_Report([_Finding("F1", claim, ["A1"])], [cited])).checks[0]

    def test_the_same_number_with_the_same_word_is_found(self):
        for claim, source in (
            ("reportedly releasing 80,000 production hours",
             "It releases 80,000 production hours and stabilises quality."),
            ("12,500 color fundus images", "A set consisting of 12,500 color fundus images."),
            ("80,000 production hours", "80000 Production hours were released."),
            ("300,000 cubic metres", "It holds 300,000 cubic metres."),
            ("24.5 degrees C", "It was 24.5 degrees Celsius."),
            ("1,500 litres per hour", "It pumps 1,500 litres per hour."),
            ("1,000–5,000 production hours", "between 1,000 and 5,000 production hours"),
            ("80,000 production hours", "up to 80,000 production hours, and 80,000 production hours in May"),
        ):
            with self.subTest(claim=claim, source=source):
                self.assertEqual(self._check(claim, source).status, "grounded")

    def test_anything_else_after_the_number_is_not_a_match(self):
        for claim, source in (
            ("80,000 production hours", "80,000 working hours"),
            ("80,000 production hours", "90,000 production hours"),
            ("300,000 cubic metres", "300,000 cubic feet"),
            # Both are "300,000 cubic" to the unit reader, so each needs its own match.
            ("300,000 cubic metres and 300,000 cubic feet", "300,000 cubic metres"),
            # The word belongs to the next sentence, or to a longer unit.
            ("80,000 production hours", "It reached 80,000. Production rose."),
            ("5.5 mmol g-1", "5.5 mmol kg-1"),
            ("24.5 furlongs/day", "24.5 furlongs/hour"),
            # The unit goes on in words.
            ("24.5 degrees C", "24.5 degrees F"),
            ("24.5 pounds", "24.5 pounds per square inch"),
            ("1,500 litres per hour", "1,500 litres per day"),
            # Milli and mega; fewer than four letters.
            ("24.5 mbar", "24.5 Mbar"),
            ("24.5 dB", "24.5 dB"),
            # A range is compared only with the same range.
            ("5,000 production hours", "1,000 to 5,000 production hours"),
            ("1,000–5,000 production hours", "5,000 production hours"),
            ("1,000–5,000 production hours", "1,000–6,000 production hours"),
        ):
            with self.subTest(claim=claim, source=source):
                check = self._check(claim, source)
                self.assertEqual(check.status, "unverifiable")
                self.assertTrue(check.unverifiable_reason.startswith(self._NOTATION), check.unverifiable_reason)

    def test_a_limit_or_an_estimate_in_the_source_is_named_as_one(self):
        for source in ("up to 80,000 production hours", "80,000 production hours or more",
                       "about 80,000 production hours"):
            for snippet in (False, True):
                with self.subTest(source=source, snippet=snippet):
                    check = self._check("80,000 production hours", source, snippet)
                    self.assertEqual(check.status, "unverifiable")
                    self.assertIn(self._LIMIT, check.unverifiable_reason)

    def test_a_missing_figure_is_still_missing_beside_one_found_by_its_word(self):
        check = self._check("80,000 production hours and 26.1%", "80,000 production hours")
        self.assertEqual((check.status, check.ungrounded), ("ungrounded", ("26.1%",)))

    def test_a_snippet_with_the_number_gives_the_reason_about_the_unit(self):
        for claim, snippet, figure in (
            ("GBP 7,500 grants", "GBP 7,500 government grants", "7,500 grants"),
            ("it reached 26.1%", "It reached 26.1 furlongs.", "26.1%"),
            ("it gained 5–10%", "It gained 5 to 10 furlongs.", "5–10%"),
        ):
            with self.subTest(claim=claim):
                check = self._check(claim, snippet, snippet=True)
                self.assertEqual((check.status, check.unverifiable_reason),
                                 ("unverifiable", self._NOTATION + figure))

    def test_a_figure_missing_from_a_snippet_keeps_the_reason_about_the_snippet(self):
        for claim, snippet in (
            ("GBP 7,500 grants", "GBP 9,000 government grants"),
            ("it reached 26.1%", "It reached 26.1 million."),
            ("GBP 7,500 grants and 26.1%", "GBP 7,500 government grants"),
        ):
            with self.subTest(claim=claim):
                check = self._check(claim, snippet, snippet=True)
                self.assertEqual(check.status, "unverifiable")
                self.assertIn(self._SNIPPET, check.unverifiable_reason)


class RangeAndRateUnitTests(TestCase):
    """Ranges and rate units are checked in the citation screen (#1089)."""

    def test_solar_desalination_ranges_and_rates_ground_or_abstain(self):
        source = _Source(
            "A1",
            _abstract(
                "The plant delivered 5000 kJ/h of useful energy with collector outlet "
                "temperatures of 20-85 °C over the day, and an LCOW of 6.68 USD/m3 in the base case."
            ),
        )
        af4 = check_report(_Report(
            findings=[_Finding("AF4", "collector outlet solar-fluid temperatures of 20–85 °C, 5000 kJ/hr of useful energy", ["A1"])],
            sources=[source],
        ))
        self.assertEqual(af4.checks[0].status, "grounded")

        af5 = check_report(_Report(
            findings=[_Finding("AF5", "LCOW of 6.68 USD/m³.", ["A1"])],
            sources=[source],
        ))
        self.assertEqual(af5.checks[0].status, "grounded")

        unmatched_range = check_report(_Report(
            findings=[_Finding("AF6", "outlet 20–90 °C", ["A1"])],
            sources=[source],
        ))
        self.assertEqual(unmatched_range.checks[0].status, "unverifiable")

    def test_rate_matches_compound_spelling_and_unknown_rate_stays_unknown(self):
        self.assertEqual(checkable_figures("120 kg/s"), checkable_figures("120 kg s−1"))
        self.assertTrue(checkable_figures("26.1 kg/mystery")[0][1].startswith("?unknown:"))
        self.assertTrue(checkable_figures("1000 Wh/passenger-mile")[0][1].startswith("?unknown:"))
        self.assertNotEqual(checkable_figures("6.68 $/m³"), checkable_figures("6.68 USD/m³"))

    def test_source_range_still_makes_missing_claim_figure_abstain(self):
        report = _Report(
            findings=[_Finding("F1", "Efficiency reached 15% in operation.", ["A1"])],
            sources=[_Source("A1", _abstract("The unit operated at 10–20% efficiency across trials."))],
        )
        self.assertEqual(check_report(report).checks[0].status, "unverifiable")


class BatteryCRateTests(TestCase):
    """A battery C-rate is a unit of its own, read only where it is plainly a rate (#1393)."""

    @staticmethod
    def _check(claim, source):
        return check_report(_Report(
            [_Finding("F1", claim, ["A1"])], [_Source("A1", _abstract(source))],
        )).checks[0]

    def test_the_same_rate_in_claim_and_source_is_found(self):
        source = "The cell retained 82.4% of its capacity after 900 cycles at 0.5 C."
        for claim in (
            "The cell kept 82.4% of its capacity after 900 cycles at 0.5 C.",
            "The cell kept 82.4% of its capacity after 900 cycles at 0.5C.",
            "The cell kept 82.4% of its capacity after 900 cycles at a 0.5 C-rate.",
        ):
            with self.subTest(claim=claim):
                check = self._check(claim, source)
                self.assertEqual(check.status, "grounded")
                self.assertIn("0.5 C-rate", check.grounded)

    def test_a_range_of_rates_is_read_like_other_ranges(self):
        source = "The anode was cycled at 0.2–2 C with stable capacity."
        self.assertEqual(checkable_figures(source), [("0.2–2", "C-rate")])
        self.assertEqual(self._check("The anode was cycled at 0.2–2 C rates.", source).status, "grounded")

    def test_another_rate_in_the_source_is_not_support(self):
        check = self._check(
            "The cell kept 82.4% of its capacity after 900 cycles at 0.5 C.",
            "The cell retained 82.4% of its capacity after 900 cycles at 1.5 C.",
        )
        self.assertEqual((check.status, check.ungrounded), ("ungrounded", ("0.5 C-rate",)))

    def test_a_rate_and_a_temperature_never_support_each_other(self):
        for claim, source in (
            ("The cell was cycled at 0.5 C for 900 cycles.",
             "The chamber drifted by 0.5 °C during 900 cycles."),
            ("The chamber drifted by 0.5 °C during 900 cycles.",
             "The cell was cycled at 0.5 C for 900 cycles."),
        ):
            with self.subTest(claim=claim):
                check = self._check(claim, source)
                self.assertEqual(check.status, "unverifiable")
                self.assertNotIn("0.5 C-rate", check.grounded)
                self.assertNotIn("0.5 °c", check.grounded)

    def test_other_meanings_of_c_keep_todays_result(self):
        for text in ("The cells were stored at 25 C before cycling.",
                     "The samples were stored at 4 C.",
                     "A charge of 1.5 C of charge passed during cycling.",
                     "Deposition left 1.5 C/cm2 on the electrode.",
                     "The C–C bonds of the binder broke.",
                     "Each capsule held vitamin C."):
            with self.subTest(text=text):
                for _figure, unit in checkable_figures(text):
                    self.assertNotEqual(unit, "C-rate")
        self.assertEqual(checkable_figures("The samples were stored at 4 C."), [])
        self.assertEqual(checkable_figures("1.5 C of charge passed during cycling."),
                         [("1.5", "?unknown:C")])

    def test_a_c_without_rate_words_or_with_temperature_words_stays_unknown(self):
        for text in ("Held at 0.5 C.", "The temperature rose by 0.5 C during charging."):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [("0.5", "?unknown:C")])

    def test_whole_number_rates_are_still_dropped(self):
        self.assertEqual(checkable_figures("The cell was cycled at 1 C and 2C."), [])

    def test_a_rate_written_as_a_fraction_sets_the_claim_aside(self):
        check = self._check(
            "The cell kept 82.4% of its capacity after 900 cycles at 0.5 C.",
            "The cell retained 82.4% of its capacity after 900 cycles at C/2.",
        )
        self.assertEqual((check.status, check.ungrounded), ("unverifiable", ()))

    def test_a_bare_c_after_other_words_keeps_todays_result(self):
        rate = "The cell was cycled at 1.5 C with stable capacity."
        for claim, source in (
            (rate, "The total charge passed during deposition was 1.5 C."),
            (rate, "A charge of 1.5 C was passed through the electrode."),
            (rate, "The cells were stored at 1.5 C before cycling."),
            (rate, "The furnace followed a ramp rate of 1.5 C per minute."),
            (rate, "The furnace heated at a rate of 1.5 C each minute."),
            (rate, "A heating rate of 1.5 C min-1 was used."),
            (rate, "The modules were thermally cycled at 1.5 C for a week."),
            (rate, "Limiting the rise to 1.5 C requires more storage capacity."),
            ("The cell was charged at 4.5 C for ten minutes.",
             "Vaccine lost no capacity to bind when kept at 4.5 C."),
            ("The total charge passed during deposition was 1.5 C.", rate),
        ):
            with self.subTest(claim=claim, source=source):
                check = self._check(claim, source)
                self.assertEqual((check.status, check.grounded, check.ungrounded),
                                 ("unverifiable", (), ()))

    def test_other_fraction_forms_set_the_claim_aside(self):
        for claim, source in (
            ("The cell was cycled at 0.5 C.", "The cell was cycled at 1C/2 for many hours."),
            ("The cell was cycled at 0.4 C.", "The cell was cycled at C/2.5 for many hours."),
        ):
            with self.subTest(source=source):
                check = self._check(claim, source)
                self.assertEqual((check.status, check.ungrounded), ("unverifiable", ()))

    def test_a_named_rate_is_read_in_its_usual_wordings(self):
        for text in ("The cell was cycled at a rate of 0.5 C.", "The discharge rate of 0.5 C was kept.",
                     "A C-rate of 0.5 C was used."):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [("0.5", "C-rate")])

    def test_a_rate_in_a_chinese_source_is_not_reported_missing(self):
        for source in ("电池以0.5C倍率循环900次。", "电池以 0.5 C 倍率循环900次。", "电池以C/2倍率循环900次。"):
            with self.subTest(source=source):
                check = self._check("The cell was cycled at 0.5 C.", source)
                self.assertEqual((check.status, check.ungrounded), ("unverifiable", ()))


class PowerOfTenTests(TestCase):
    """Standalone powers of ten are read whole; ambiguous forms abstain."""

    @staticmethod
    def _result(claim, source):
        return check_report(_Report(
            [_Finding("F1", claim, ["A1"])], [_Source("A1", _abstract(source))],
        ))

    def test_table_one_extraction_and_as_finding_and_as_source(self):
        cases = (
            ("~10^-2 S/cm", [], "unrelated prose", None, "-2 S/cm", "ungrounded"),
            ("10−2 S/cm", [("0.01", "s/cm")], "0.01 S/cm", "grounded", "0.01 S/cm", "grounded"),
            ("10^5 cycles", [("100000", "cycles")], "100,000 cycles", "grounded", "100,000 cycles", "grounded"),
            ("1.2 × 10−2 S/cm", [("1.2 × 10−2", "?unknown:numeric notation")],
             "1.2 S/cm", "unverifiable", "1.2 S/cm", "unverifiable"),
            ("2.5 x 10^5 cycles", [("2.5 x 10^5", "?unknown:numeric notation")],
             "5 cycles", "unverifiable", "5 cycles", "unverifiable"),
            ("1.2 × 10⁻² S/cm", [("1.2 × 10⁻²", "?unknown:numeric notation")],
             "1.2 S/cm", "unverifiable", "1.2 S/cm", "unverifiable"),
            ("10⁻² S/cm", [("0.01", "s/cm")], "0.01 S/cm", "grounded", "0.01 S/cm", "grounded"),
            ("10−2 S cm−1", [("0.01", "?unknown:S")], "0.01 S/cm", "unverifiable", "0.01 S/cm", "unverifiable"),
            ("10⁵ cycles", [("100000", "cycles")], "100,000 cycles", "grounded", "100,000 cycles", "grounded"),
            ("1.2×10^-2 S/cm", [("1.2×10^-2", "?unknown:numeric notation")],
             "1.2 S/cm", "unverifiable", "1.2 S/cm", "unverifiable"),
        )
        for text, expected, finding_peer, finding_status, source_peer, source_status in cases:
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), expected)
                as_finding = self._result(text, finding_peer).checks
                self.assertEqual(as_finding[0].status if as_finding else None, finding_status)
                as_source = self._result(source_peer, text).checks
                self.assertEqual(as_source[0].status if as_source else None, source_status)
        self.assertEqual(self._result("2 S/cm", "10−2 S cm−1").checks[0].status, "ungrounded")

    def test_table_two_as_finding_and_as_source(self):
        cases = (
            ("~10^-2 S/cm", "≈10−2 S cm−1", None, None),
            ("~10^-2 S/cm", "10⁻² S/cm", None, "unverifiable"),
            ("10^5 cycles", "100,000 cycles", "grounded", "grounded"),
            ("10^5 cycles", "10^6 cycles, after 5 cycles of forming", "ungrounded", "ungrounded"),
            ("1.2 × 10⁻² S/cm", "1.2 × 10⁻³ S/cm", "unverifiable", "unverifiable"),
        )
        for finding, source, forward_status, reverse_status in cases:
            with self.subTest(finding=finding, source=source):
                forward = self._result(finding, source).checks
                self.assertEqual(forward[0].status if forward else None, forward_status)
                reverse = self._result(source, finding).checks
                self.assertEqual(reverse[0].status if reverse else None, reverse_status)
        reversed_row4 = self._result("10^6 cycles, after 5 cycles of forming", "10^5 cycles").checks[0]
        self.assertEqual((reversed_row4.grounded, reversed_row4.ungrounded), ((), ("1000000 cycles", "5 cycles")))

    def test_real_difference_is_still_flagged_across_spellings(self):
        for finding in (
            "a conductivity of 10^-2 S/cm",
            "a conductivity of 10⁻² S/cm",
            "a conductivity of 10−2 S/cm",
            "a conductivity of 10^{-2} S/cm",
            "a conductivity of 10^{−2} S/cm",
        ):
            with self.subTest(finding=finding):
                check = self._result(finding, "a conductivity of 10⁻³ S/cm").checks[0]
                self.assertEqual((check.status, check.ungrounded), ("ungrounded", ("0.01 s/cm",)))

    def test_clear_variants_unreadable_forms_and_exact_comparison(self):
        for text, expected in (
            ("10^{-2} S/cm", [("0.01", "s/cm")]),
            ("10^{−2} S/cm", [("0.01", "s/cm")]),
            ("10^−2 S/cm", [("0.01", "s/cm")]),
            ("10^–2 S/cm", [("0.01", "s/cm")]),
            ("10^{–2} S/cm", [("0.01", "s/cm")]),
            ("10⁺⁵ cycles", [("100000", "cycles")]),
            ("10−1 S/cm", [("0.1", "s/cm")]),
            ("10−9 S/cm", [("0.000000001", "s/cm")]),
        ):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), expected)
        for text in (
            "10−10 S/cm",
            "10−15 MPa",
            "10−0 S/cm",
            "−10−2 S/cm",
            "10^(?8) S/cm",
            "10⁻³–10⁻² S/cm",
            "10^-3–10^-2 S/cm",
            "10^5–10^6 cycles",
            "10−3–10−2 S/cm",
            "10⁻³−10⁻² S/cm",
            "0.1–10^-2 S/cm",
            "10-10^2 K",
            "10^-2–1 S/cm",
            "1.2*10^-2 S/cm",
            "1.2x10⁻² S/cm",
            "1.2 × 10⁻²–1.5 × 10⁻¹ S/cm",
        ):
            with self.subTest(text=text):
                figures = checkable_figures(text)
                self.assertEqual(len(figures), 1, figures)
                self.assertEqual(figures[0][1], "?unknown:numeric notation")
        self.assertEqual(self._result("10⁻¹⁰⁰ S/cm", "1e-100 S/cm").checks[0].status, "grounded")
        self.assertEqual(self._result("10⁻¹⁰⁰ S/cm", "10⁻⁹⁹ S/cm").checks[0].status, "ungrounded")

    def test_ambiguous_minus_and_unchanged_forms(self):
        self.assertEqual(self._result("10−15 MPa", "15 MPa").checks[0].status, "unverifiable")
        self.assertEqual(self._result("15 MPa", "10−15 MPa").checks[0].status, "unverifiable")
        self.assertEqual(checkable_figures("10-2 S/cm"), [("10–2", "s/cm")])
        self.assertEqual(checkable_figures("10–15 MPa"), [("10–15", "mpa")])
        self.assertEqual(checkable_figures("108 cycles"), [("108", "cycles")])
        self.assertEqual(checkable_figures("1.2e-2 S/cm"), [("0.012", "s/cm")])
        five_power = checkable_figures("5 ×10^3 K")
        self.assertEqual(len(five_power), 1)
        self.assertEqual(five_power[0][1], "?unknown:numeric notation")

    def test_bound_words_before_powers_of_ten_give_no_figure(self):
        for text in (
            "exceeding 10⁻³ S/cm",
            "above 10^-2 S/cm",
            "more than 10^5 cycles",
            "~10^-2 S/cm",
            "≈10−2 S cm−1",
        ):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), [])
        self.assertEqual(checkable_figures("≈26%"), [("26", "%")])

    def test_a_bounded_power_in_the_source_is_no_proof_of_absence(self):
        for finding, source in (
            ("10^5 cycles", "more than 10^5 cycles"),
            ("100,000 cycles", "more than 10^5 cycles"),
            ("10⁻² S/cm", "~10^-2 S/cm"),
            ("0.01 S/cm", "≈10−2 S/cm"),
        ):
            with self.subTest(finding=finding, source=source):
                self.assertEqual(self._result(finding, source).checks[0].status, "unverifiable")
        self.assertEqual(self._result("10^4 cycles", "more than 10^5 cycles").checks[0].status, "ungrounded")


class NumberAfterCjkTextTests(TestCase):
    """Chinese, Japanese and Korean text puts no space before a number."""

    WORDS = ("效率为", "能量密度為", "導電率は", "カタカナ", "전도도는")

    @staticmethod
    def _checks(claim, source):
        return check_report(_Report(
            [_Finding("F1", claim, ["A1"])], [_Source("A1", _abstract(source))],
        )).checks

    def test_a_number_reads_the_same_with_and_without_the_space(self):
        cases = (
            ("26.1%", [("26.1", "%")]),
            ("350 Wh/kg", [("350", "wh/kg")]),
            ("10–15 MPa", [("10–15", "mpa")]),
            ("-5 °C", [("-5", "°c")]),
            ("10^-2 S/cm", [("0.01", "s/cm")]),
            ("10−2 S/cm", [("0.01", "s/cm")]),
            ("10⁻² S/cm", [("0.01", "s/cm")]),
            ("10^{-2} S/cm", [("0.01", "s/cm")]),
            ("1.2×10⁻² S/cm", [("1.2×10⁻²", "?unknown:numeric notation")]),
            ("10^5 cycles", [("100000", "cycles")]),
        )
        for word in self.WORDS:
            for figure, expected in cases:
                with self.subTest(word=word, figure=figure):
                    self.assertEqual(checkable_figures(f"{word} {figure}"), expected)
                    self.assertEqual(checkable_figures(word + figure), expected)

    def test_a_finding_is_compared_with_a_chinese_source(self):
        cases = (
            ("The cell reached an efficiency of 26.1%.", "效率为26.1%。", "grounded"),
            ("The cell reached a density of 350 Wh/kg.", "能量密度为350 Wh/kg，", "grounded"),
            ("The cell reached a life of 10^5 cycles.", "寿命约10^5 cycles，", "unverifiable"),
            ("The cell reached a density of 350 Wh/kg.", "能量密度为310 Wh/kg，", "ungrounded"),
            ("It has a conductivity of 10^-2 S/cm.", "电导率为10^-3 S/cm，", "ungrounded"),
        )
        for claim, source, status in cases:
            with self.subTest(source=source):
                self.assertEqual([check.status for check in self._checks(claim, source)], [status])

    def test_other_characters_before_a_number_still_stop_it(self):
        for text, expected in (
            ("mAP@0.5", []),
            ("A10^5 cycles", [("5", "cycles")]),
            ("α10^5 cycles", [("5", "cycles")]),
            ("2025年", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(checkable_figures(text), expected)


class BoundedSourceFigureTests(TestCase):
    """A round number after a bound word in a source is neither support nor proof of absence."""

    _REASON_PREFIX = (
        "the cited source gives this figure only as a limit or an estimate "
        "(“up to”, “over”, “about”): "
    )

    @staticmethod
    def _result(claim, source):
        return check_report(_Report(
            [_Finding("F1", claim, ["A1"])], [_Source("A1", _abstract(source))],
        ))

    def test_issue_table_verdicts_and_reason(self):
        unverifiable_cases = (
            ("Energy density reached 400 Wh/kg.", "The cell achieves up to 400 Wh/kg.", "400 Wh/kg"),
            ("Capacity retention was 80%.", "The cathode retained over 80% capacity.", "80%"),
            ("Cycle life reached 500 cycles.", "Cells ran stably for at least 500 cycles.", "500 cycles"),
        )
        for claim, source, rendered in unverifiable_cases:
            with self.subTest(claim=claim, source=source):
                result = self._result(claim, source)
                check = result.checks[0]
                self.assertEqual((check.status, check.grounded, check.ungrounded),
                                 ("unverifiable", (), ()))
                self.assertEqual(check.unverifiable_reason, self._REASON_PREFIX + rendered)
                self.assertEqual((result.checked_count, result.ungrounded_count, result.unverifiable_count),
                                 (0, 0, 1))

        decimal_check = self._result("Efficiency reached 26.1%.", "Efficiency was about 26.1%.").checks[0]
        self.assertEqual((decimal_check.status, decimal_check.grounded, decimal_check.unverifiable_reason),
                         ("grounded", ("26.1%",), None))

        for source in ("The cell achieves up to 300 Wh/kg.", "The cell achieves up to 400 Wh/L."):
            with self.subTest(source=source):
                check = self._result("Energy density reached 400 Wh/kg.", source).checks[0]
                self.assertEqual((check.status, check.ungrounded), ("ungrounded", ("400 wh/kg",)))

    def test_unqualified_occurrence_alongside_bound_still_grounds(self):
        check = self._result(
            "Capacity retention was 80%.",
            "The cathode retained over 80% initially and measured 80% after aging.",
        ).checks[0]
        self.assertEqual((check.status, check.grounded, check.ungrounded, check.unverifiable_reason),
                         ("grounded", ("80%",), (), None))

    def test_bound_in_source_does_not_cover_different_value_or_missing_unit(self):
        for claim, source, missing in (
            ("Capacity retention was 85%.", "The cathode retained over 80% capacity.", ("85%",)),
            ("Capacity retention was 80.5%.", "The cathode retained over 80% capacity.", ("80.5%",)),
            ("Capacity retention was 80%.", "Over 80 of the cells degraded.", ("80%",)),
        ):
            with self.subTest(claim=claim, source=source):
                check = self._result(claim, source).checks[0]
                self.assertEqual((check.status, check.ungrounded), ("ungrounded", missing))

    def test_bound_in_finding_itself_remains_unchecked(self):
        self.assertEqual(checkable_figures("Modulus stays above 100 GPa."), [])
        result = self._result("Modulus stays above 100 GPa.", "Unrelated abstract text without numbers.")
        self.assertEqual(result.checks, ())

    def test_multiple_figures_with_bounds_and_mixed_verdicts(self):
        both_bounded = self._result(
            "The cell reached 400 Wh/kg and 80% retention.",
            "The cell achieves up to 400 Wh/kg and retained over 80% capacity.",
        ).checks[0]
        self.assertEqual(both_bounded.status, "unverifiable")
        self.assertEqual(both_bounded.unverifiable_reason, self._REASON_PREFIX + "400 Wh/kg, 80%")

        hit_and_bounded = self._result(
            "Efficiency reached 26.1% at 400 Wh/kg.",
            "Efficiency was 26.1% with up to 400 Wh/kg energy density.",
        ).checks[0]
        self.assertEqual((hit_and_bounded.status, hit_and_bounded.grounded), ("unverifiable", ("26.1%",)))
        self.assertEqual(hit_and_bounded.unverifiable_reason, self._REASON_PREFIX + "400 Wh/kg")

        miss_and_bounded = self._result(
            "The cell reached 400 Wh/kg and 99% retention.",
            "The cell achieves up to 400 Wh/kg energy density.",
        ).checks[0]
        self.assertEqual((miss_and_bounded.status, miss_and_bounded.ungrounded), ("ungrounded", ("99%",)))

        with_source_range = self._result(
            "The cell reached 400 Wh/kg.",
            "Baseline cells gave 200–300 Wh/kg while optimized cells achieved up to 400 Wh/kg.",
        ).checks[0]
        self.assertEqual(with_source_range.status, "unverifiable")
        self.assertEqual(with_source_range.unverifiable_reason, self._REASON_PREFIX + "400 Wh/kg")


@pytest.mark.parametrize(("source", "finding", "expected"), [
    ("97 and 95%", "97%", ("97", "%")),
    ("97 and 95%", "95%", ("95", "%")),
    ("20, 22 and 24%", "20%", ("20", "%")),
    ("20, 22 and 24%", "22%", ("22", "%")),
    ("20, 22 and 24%", "24%", ("24", "%")),
    ("5 and 10 µm", "5 µm", ("5", "µm")),
    ("5 and 10 µm", "10 µm", ("10", "µm")),
    ("5 or 10 µm", "5 µm", ("5", "µm")),
    ("5 or 10 µm", "10 µm", ("10", "µm")),
    ("5, 10 and 15 wt%", "5 wt%", ("5", "wt%")),
    ("5, 10 and 15 wt%", "10 wt%", ("10", "wt%")),
    ("5, 10 and 15 wt%", "15 wt%", ("15", "wt%")),
    ("5, 10, and 15 wt%", "5 wt%", ("5", "wt%")),
    ("5, 10, and 15 wt%", "10 wt%", ("10", "wt%")),
    ("5, 10, and 15 wt%", "15 wt%", ("15", "wt%")),
    ("97.2 and 95.1%", "97.2%", ("97.2", "%")),
    ("97.2 and 95.1%", "95.1%", ("95.1", "%")),
    ("1,500 and 2,000 mg", "1500 mg", ("1500", "mg")),
    # Read too, though 3 may be something else: less harmful than a false accusation.
    ("with 3 and 14%", "3%", ("3", "%")),
])
def test_shared_unit_list_figures_are_found_with_unit(source, finding, expected):
    assert expected in _source_figures(source)
    check = check_report(_Report(
        findings=[_Finding("F1", f"Measured {finding}.", ["A1"])],
        sources=[_Source("A1", _abstract(source))],
    )).checks[0]
    assert check.status == "grounded"


@pytest.mark.parametrize(("claim", "expected_status"), [
    ("an accuracy of 97%", "grounded"),
    ("an accuracy of 95%", "grounded"),
    ("an accuracy of 96%", "ungrounded"),
])
def test_shared_unit_list_verdicts_against_source(claim, expected_status):
    check = check_report(_Report(
        findings=[_Finding("F1", claim, ["A1"])],
        sources=[_Source("A1", _abstract("reached 97 and 95% on two sets"))],
    )).checks[0]
    assert check.status == expected_status


@pytest.mark.parametrize(("claim", "expected_status", "expected_grounded"), [
    ("an accuracy of 97%", "grounded", ("97%",)),
    ("an accuracy of 95%", "grounded", ("95%",)),
    ("an accuracy of 96%", "unverifiable", ()),
])
def test_shared_unit_list_in_excerpt_is_read(claim, expected_status, expected_grounded):
    check = check_report(_Report(
        findings=[_Finding("F1", claim, ["M1"])],
        sources=[_Source("M1", "reached 97 and 95% on two sets", summary_source="search_snippet")],
    )).checks[0]
    assert (check.status, check.grounded) == (expected_status, expected_grounded)


@pytest.mark.parametrize("text", [
    "In 2024 and 14%",
    "Table 2 and 14%",
    "phase 3 and 14%",
    "phase-3 and 14%",
    "refs 3, 4 and 14%",
    "[3] and 14%",
    "5 and 10 ppm",
    "5 and 10",
    "10^5 and 10^6 cycles",
    "5–10 and 15%",
    "5 and 10–15%",
    "5, 10^2 and 15%",
    "5–10, 20 and 25%",
    "1e3 and 2e3 cycles",
    "reached 97 | and 95%",
    "reached 97. and 95%",
    "reached 97. And 95%",
    "reached 97.0. And 95%",
    "5, and 14%",
    "5 and 10, 20 and 24%",
    "between 5 and 10 µm",
    "$5 and 10%",
    "5,10 and 15 wt%",
    "5 and 10 ± 2%",
])
def test_shared_unit_list_exclusions_add_no_figure(text):
    assert _source_figures(text) == checkable_figures(text)


@pytest.mark.parametrize(("claim", "source"), [
    ("2024%", "In 2024 and 14%"),
    ("2%", "Table 2 and 14%"),
    ("3%", "phase 3 and 14%"),
    ("3%", "refs 3, 4 and 14%"),
    ("4%", "refs 3, 4 and 14%"),
    ("3%", "[3] and 14%"),
    ("97%", "reached 97. and 95%"),
    ("97%", "reached 97 | and 95%"),
])
def test_shared_unit_list_excluded_numbers_are_not_matched(claim, source):
    check = check_report(_Report(
        findings=[_Finding("F1", f"Reached {claim}.", ["A1"])],
        sources=[_Source("A1", _abstract(source))],
    )).checks[0]
    assert check.status == "ungrounded"


def test_shared_unit_list_does_not_cross_source_field_break():
    check = check_report(_Report(
        findings=[_Finding("F1", "an accuracy of 97%", ["A1"])],
        sources=[_Source("A1", _abstract("and 95%"), title="reached 97")],
    )).checks[0]
    assert check.status == "ungrounded"


@pytest.mark.parametrize(("finding", "expected"), [
    ("in phase 3 and 14% of patients", [("14", "%")]),
    ("reached 97 and 95% on two sets", [("95", "%")]),
    ("5, 10, and 15 wt%", [("15", "wt%")]),
    ("97.2 and 95.1%", [("97.2", ""), ("95.1", "%")]),
])
def test_checkable_figures_for_findings_is_unchanged(finding, expected):
    assert checkable_figures(finding) == expected


@pytest.mark.parametrize(("claim", "source", "reverse_grounded"), [
    ("USD 4.2 billion", "4,200 million USD", True),
    ("0.42 billion", "420 million", True),
    ("0.5 V", "500 mV", True),
    ("1.5 MW", "1500 kW", True),
    ("1.2 GW", "1,150 MW", False),
    ("1.5 GWh", "1,500 MWh", True),
    ("1.5 A/cm²", "1500 mA/cm²", True),
    ("5 µm", "5000 nm", True),
    ("0.5 mg", "500 µg", True),
    # Additional groups from the power-of-ten scale table.
    ("1.5 trillion", "1,500 billion", True),
    ("1.5 MWp", "1500 kWp", True),
    ("1.5 GPa", "1,500 MPa", True),
    ("2.4 GHz", "2,400 MHz", True),
    ("0.5 mmol/L", "500 µM", True),
    ("5 µM", "5000 nM", True),
    ("2.5 cm", "25 mm", True),
    ("0.5 kg", "500,000 mg", True),
    ("1.5 mA/cm²", "1,500 µA/cm²", True),
])
def test_power_of_ten_unit_scale_matches_source(claim, source, reverse_grounded):
    forward = check_report(_Report(
        findings=[_Finding("F1", f"The study reached {claim}.", ["A1"])],
        sources=[_Source("A1", _abstract(f"Measurements gave {source}."))],
    )).checks[0]
    assert forward.status == "grounded"

    reverse = check_report(_Report(
        findings=[_Finding("F1", f"The study reached {source}.", ["A1"])],
        sources=[_Source("A1", _abstract(f"Measurements gave {claim}."))],
    )).checks[0]
    assert reverse.status == ("grounded" if reverse_grounded else "ungrounded")


@pytest.mark.parametrize(("claim", "source"), [
    ("4.2 billion", "4,200 billion"),
    ("0.5 V", "0.5 mV"),
    ("1.5 mW", "1500 kW"),
    ("5 µm", "5000 mm"),
    ("100 MW", "100 kg"),
    ("1.5 MWp", "1500 kW"),
    ("5 mM", "5 mm"),
])
def test_mismatched_scale_or_quantity_remains_ungrounded(claim, source):
    check = check_report(_Report(
        findings=[_Finding("F1", f"The study reached {claim}.", ["A1"])],
        sources=[_Source("A1", _abstract(f"Measurements gave {source}."))],
    )).checks[0]
    assert check.status == "ungrounded"


def test_power_of_ten_unit_scale_matches_ranges():
    forward = check_report(_Report(
        findings=[_Finding("F1", "Output spanned 1–2 MW.", ["A1"])],
        sources=[_Source("A1", _abstract("Measured output spanned 1000–2000 kW."))],
    )).checks[0]
    assert forward.status == "grounded"

    reverse = check_report(_Report(
        findings=[_Finding("F1", "Output spanned 1000–2000 kW.", ["A1"])],
        sources=[_Source("A1", _abstract("Measured output spanned 1–2 MW."))],
    )).checks[0]
    assert reverse.status == "grounded"

    mismatch = check_report(_Report(
        findings=[_Finding("F1", "Output spanned 1–3 MW.", ["A1"])],
        sources=[_Source("A1", _abstract("Measured output spanned 1000–2000 kW."))],
    )).checks[0]
    assert mismatch.status != "grounded"


def _single_check(claim, source):
    return check_report(_Report(
        findings=[_Finding("F1", f"The study reports {claim}.", ["A1"])],
        sources=[_Source("A1", _abstract(f"Measurements gave {source}."))],
    )).checks[0]


@pytest.mark.parametrize(("claim", "source", "status", "grounded"), [
    ("110 to 250 °C", "values from 150 to 250 °C", "unverifiable", ("250 °c",)),
    ("between 110 and 250 °C", "between 150 and 250 °C", "unverifiable", ("250 °c",)),
    ("150 °C", "values from 150 to 250 °C", "grounded", ("150 °c",)),
    ("150-250 °C", "values from 150 to 250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "between 150 and 250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "150 °C to 250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "between 150 °C and 250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "150~250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "150～250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "150〜250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "150至250 °C", "grounded", ("150–250 °c",)),
    ("150-250 °C", "温度从150到250 °C", "grounded", ("150–250 °c",)),
    ("5-8%", "5% to 8%", "grounded", ("5–8%",)),
    ("USD 1.2 to 1.5 billion", "USD 1.2-1.5 billion", "grounded", ("1.2–1.5 billion",)),
    ("$1.2 billion to $1.5 billion", "$1.2-1.5 billion", "grounded", ("1.2–1.5 billion",)),
    ("-20 to 60 °C", "between -20 and 60 °C", "grounded", ("-20–60 °c",)),
    # The source gives both ends, but not as a range.
    ("from 18.2 to 21.5%", "18.2% at first and 21.5% later", "grounded", ("18.2", "21.5%")),
])
def test_ranges_written_in_words_are_compared(claim, source, status, grounded):
    check = _single_check(claim, source)
    assert (check.status, check.grounded) == (status, grounded)


@pytest.mark.parametrize(("claim", "source", "missing"), [
    ("from 17.2 to 21.5%", "18.2% at first and 21.5% later", ("17.2",)),
    ("300 °C", "values from 150 to 250 °C", ("300 °c",)),
    ("200 °C", "values from 150 to 250 °C", ("200 °c",)),
    ("150 to 250 °C and 400 °C", "values from 150 to 250 °C", ("400 °c",)),
])
def test_figures_missing_beside_a_word_range_are_reported(claim, source, missing):
    assert _single_check(claim, source).ungrounded == missing


@pytest.mark.parametrize("text", [
    "between 2027 and 2030",
    "from 2019 to 2023",
    "3 to 5 companies",
    "97 and 95%",
    "Table 3 to 14%",
    "claim 3 to 14%",
    "from 250 to 150 °C",
    "150 to 150 °C",
    "5 mm to 2 cm",
    "5 to 10–15%",
    "5–10 to 20%",
    "5 ± 1 to 10%",
    "5 to 10 ± 1%",
    "5 to 10 ppm",
    "10^5 to 10^6 cycles",
    "H2 to 45%",
])
def test_other_number_pairs_are_not_word_ranges(text):
    assert _word_ranges(text) == []


@pytest.mark.parametrize("claim", ["between 2027 and 2030", "3 to 5 companies"])
def test_years_and_small_counts_stay_unchecked(claim):
    report = check_report(_Report(
        findings=[_Finding("F1", f"The market grows with {claim}.", ["A1"])],
        sources=[_Source("A1", _abstract("Unrelated text."))],
    ))
    assert (report.error, report.checks) == (None, ())


@pytest.mark.parametrize(("source", "status"), [
    ("150–250 °C", "grounded"),
    ("110–250 °C", "unverifiable"),
])
def test_dash_ranges_are_compared_as_before(source, status):
    assert _single_check("150–250 °C", source).status == status


@pytest.mark.parametrize(("claim", "source"), [
    ("growth from 500 MW in 2020 to 4,500 MW in 2023", "500 MW in 2020 and 4,500 MW in 2023"),
    ("growth from 1,000 cycles in 2019 to 5,000 cycles", "1,000 cycles in 2019 and 5,000 cycles later"),
    ("that capacity rose by 2030 to 4,500 MW", "4,500 MW by 2030"),
])
def test_a_year_before_to_does_not_open_a_range(claim, source):
    assert _single_check(claim, source).status == "grounded"


@pytest.mark.parametrize("text", [
    "from 2000 to 4500 MW",
    "between 2000 and 4500 MW",
    "a range of 2000 to 4500 MW",
    "2000 MW to 4500 MW",
    "2000~4500 MW",
    "2000至4500 MW",
    "$2000 to $4500",
    "USD 2000 to 4500",
])
def test_a_lower_end_that_looks_like_a_year_stays_a_range(text):
    assert [stated.figure[0] for stated in _word_ranges(text)] == ["2000–4500"]


def test_a_lower_end_with_a_thousands_separator_stays_a_range():
    check = _single_check("2,000 to 4,500 MW", "values of 2000-4500 MW")
    assert (check.status, check.grounded) == ("grounded", ("2000–4500 mw",))


class _SearchLengths:
    """Stands in for `_BOUND_QUALIFIERS` and notes how much text it is given."""

    def __init__(self, pattern):
        self.pattern = pattern
        self.lengths = []

    def search(self, text):
        self.lengths.append(len(text))
        return self.pattern.search(text)


@pytest.mark.parametrize("run", [
    pytest.param(lambda text: checkable_figures(text + "120 GPa"), id="round-number"),
    pytest.param(lambda text: checkable_figures(text + "10^5 cells"), id="power-of-ten"),
    pytest.param(
        lambda text: claim_grounding._stated_as_bounded_figure("120", "gpa", text + "120 GPa"),
        id="source-figure",
    ),
])
def test_bound_word_search_reads_only_the_end_of_the_text(monkeypatch, run):
    spy = _SearchLengths(claim_grounding._BOUND_QUALIFIERS)
    monkeypatch.setattr(claim_grounding, "_BOUND_QUALIFIERS", spy)

    run("Samples were kept dry. " * 500)

    assert spy.lengths
    assert max(spy.lengths) <= 40


@pytest.mark.parametrize("gap", [" ", " " * 60, "\n", " \n  "])
@pytest.mark.parametrize("word", ["above", "up to", "approximately", "≥"])
def test_bound_word_is_found_at_the_end_of_a_long_text(word, gap):
    before = "Samples were kept dry. " * 500

    assert checkable_figures(f"{before}{word}{gap}120 GPa") == []
    assert checkable_figures(f"{before}exactly{gap}120 GPa") != []


# Regression tests for #1621: currency-prefixed slash scales and yr/year normalization.
@pytest.mark.parametrize(("claim", "source", "expected_status"), [
    ("$2.5M/yr", "$2.5m/yr", "grounded"),
    ("$1.2M/MW", "$1.2m/MW", "grounded"),
    ("$1.5B/yr", "$1.5bn/yr", "grounded"),
    ("$2.5M/yr", "$2.5M/year", "grounded"),
    ("20 GW/yr", "20 GW/year", "grounded"),
    ("$2.5M/yr", "$2.5 million per year", "unverifiable"),
    ("20 GW per year", "20 GW/yr", "unverifiable"),
])
def test_currency_slash_units_and_year_spellings_both_directions(claim, source, expected_status):
    for left, right in ((claim, source), (source, claim)):
        check = _single_check(left, right)
        assert check.status == expected_status, (left, right, check)
        if expected_status == "unverifiable":
            assert check.ungrounded == ()


@pytest.mark.parametrize(("claim", "source"), [
    # Non-currency slash units remain case-sensitive.
    ("2.5M/yr", "2.5m/yr"),
    ("5 MV/cm", "5 mV/cm"),
    ("5 M/s", "5 m/s"),
    ("5 Gb/s", "5 GB/s"),
    # Different currency amounts remain ungrounded.
    ("$2.5M/yr", "$3.5m/yr"),
    ("$2.5M/yr", "$2.5bn/yr"),
])
def test_non_currency_case_and_different_amounts_stay_ungrounded(claim, source):
    assert _single_check(claim, source).status == "ungrounded"


def test_currency_code_and_million_billion_before_slash():
    assert _single_check("USD 2.5M/yr", "USD 2.5 million/year").status == "grounded"
    assert _single_check("€1.5B/yr", "€1.5 billion/year").status == "grounded"
    assert _single_check("20 GW per year", "20 GW per year").status == "grounded"
    assert _single_check("20 GW per year", "20 GW").status == "grounded"


# Regression tests for #1622: bounded source figures written in another
# convertible unit prefix (e.g., "up to 500 mV" vs claim "0.5 V").
@pytest.mark.parametrize(("claim", "source"), [
    ("0.5 V", "The cell operates at up to 500 mV during charging."),
    ("0.5 V", "The cell operates at at least 500 mV during charging."),
    ("1 GW", "Capacity reached up to 1000 MW in the trial."),
    ("1.5 MW", "Output stayed over 1500 kW under load."),
    # Thousands separator in the source should still count as a round bound.
    ("1 GW", "Capacity reached up to 1,000 MW in the trial."),
    # Larger unit in source converted down to smaller unit in claim.
    ("1000 mV", "The cell operates at up to 1 V during charging."),
    # Same-unit bound keeps working when units are not in _UNIT_SCALES.
    ("400 Wh/kg", "It stores up to 400 Wh/kg."),
])
def test_bounded_source_figure_in_convertible_unit_is_unverifiable(claim, source):
    check = _single_check(f"Measured {claim}.", source)
    assert check.status == "unverifiable"
    assert check.ungrounded == ()
    assert "only as a limit or an estimate" in (check.unverifiable_reason or "")


@pytest.mark.parametrize(("claim", "source"), [
    ("0.5 V", "The cell operates at up to 5 V during charging."),
    ("0.5 V", "The cell operates at up to 400 mV during charging."),
    ("0.5 V", "The cell operates at up to 500 µV during charging."),
    # Incompatible physical quantity must not match.
    ("0.5 V", "The sample weighed up to 500 mg."),
])
def test_mismatched_bounded_source_figure_stays_ungrounded(claim, source):
    check = _single_check(f"Measured {claim}.", source)
    assert check.status == "ungrounded"


def test_decimal_check_applies_before_unit_conversion():
    # Integer source figure converted to a decimal claim is still a round bound.
    assert claim_grounding._stated_as_bounded_figure("0.5", "v", "up to 500 mV") is True
    # Decimal source figure stays skipped even when conversion produces an integer.
    assert claim_grounding._stated_as_bounded_figure("500", "mv", "up to 0.5 V") is False
    assert claim_grounding._stated_as_bounded_figure("0.5005", "v", "up to 500.5 mV") is False


def test_unbounded_source_figure_in_convertible_unit_stays_grounded():
    check = _single_check("Measured 0.5 V.", "The cell operates at 500 mV during charging.")
    assert check.status == "grounded"


# Regression tests for #1620: dash ranges whose upper end contains thousands commas.
@pytest.mark.parametrize(("claim", "source", "expected_status"), [
    ("500 cycles", "1,000–2,500 cycles", "unverifiable"),
    ("200 kg", "800–1,200 kg", "unverifiable"),
    ("1,000–2,500 cycles", "500 cycles", "unverifiable"),
    ("1,000 to 2,500 cycles", "1,000–2,500 cycles", "grounded"),
    ("2,500 cycles", "1,000–2,500 cycles", "unverifiable"),
    # Exchanged "to" and dash forms should behave identically.
    ("1,000–2,500 cycles", "1,000 to 2,500 cycles", "grounded"),
    ("500 cycles", "1,000 to 2,500 cycles", "ungrounded"),
])
def test_dash_range_with_thousands_comma_upper_end(claim, source, expected_status):
    check = _single_check(claim, source)
    assert check.status == expected_status
    if expected_status == "unverifiable":
        assert check.ungrounded == ()


def test_dash_range_with_thousands_comma_does_not_split_upper_end():
    assert checkable_figures("1.5–2,500 kg") == [("1.5–2500", "kg")]
    assert checkable_figures("10,000–25,000 cycles") == [("10000–25000", "cycles")]
    # Ensure "$1,000–2,500" does not leave stray "500" or "5–2" fragments.
    currency_nums = [num for num, _ in _source_figures("$1,000–2,500")]
    assert not any(bad in currency_nums for bad in ("500", "5–2"))
    # Ranges without commas and non-thousands commas keep their current behavior.
    assert checkable_figures("800–950 kg") == [("800–950", "kg")]
    assert checkable_figures("10–15,20 kg") == [("20", "kg")]
    assert checkable_figures("1,000–2,50 kg") == [("50", "kg")]


@pytest.mark.parametrize(("claim", "source", "expected_status"), [
    ("Resistivity was 5.2 \u00b5\u03a9\u00b7cm.", "Resistivity was 5.2 \u00b5\u03a9 cm.", "grounded"),
    ("Resistivity was 5.2 \u00b5\u03a9\u00b7cm.", "Resistivity was 5.4 \u00b5\u03a9\u00b7cm.", "ungrounded"),
    ("Resistivity was 5.2 \u00b5\u03a9\u00b7cm.", "Resistivity was 5.2 m\u03a9\u00b7cm.", "ungrounded"),
    ("Sheet resistance was 0.12 \u03a9/sq.", "Sheet resistance was 0.12 ohm/sq.", "grounded"),
    ("Contact resistance was 1.8 m\u03a9\u00b7cm\u00b2.", "Contact resistance was 1.8 m\u03a9 cm2.", "grounded"),
    ("Resistivity was 5.2 \u00b5\u03a9\u00b7cm at 250 \u00b0C.", "Resistivity was 5.2 \u00b5\u03a9\u00b7cm at 250 \u00b0C.", "grounded"),
    # Separators, plural ohm, exponent forms, square symbol, and lookalike Unicode codepoints.
    ("Resistivity was 5.2 \u00b5\u03a9*cm.", "Resistivity was 5.2 \u03bc\u2126-cm.", "grounded"),
    ("Resistivity was 5.2 \u00b5\u03a9.cm.", "Resistivity was 5.2 \u00b5ohms\u00b7cm.", "grounded"),
    ("Contact resistance was 1.8 m\u03a9\u00b7cm^2.", "Contact resistance was 1.8 mohm\u00b7cm\u00b2.", "grounded"),
    ("Sheet resistance was 0.12 \u03a9/\u25a1.", "Sheet resistance was 0.12 ohms / sq.", "grounded"),
    # MΩ and mΩ remain distinct units.
    ("Resistivity was 1.8 M\u03a9\u00b7cm.", "Resistivity was 1.8 m\u03a9\u00b7cm.", "ungrounded"),
    # Bare resistance and longer units keep their existing unverifiable behaviour.
    ("Resistance was 25 k\u03a9.", "Temperature was 25 K.", "unverifiable"),
    ("Value was 1.8 m\u03a9\u00b7cm\u00b3.", "Value was 1.8 m\u03a9\u00b7cm\u00b3.", "unverifiable"),
    # Hyphen between number and unit before a noun (both Ω and Ω, and µ/μ).
    ("Resistivity was 10 \u03a9\u00b7cm.", "Used 10-\u03a9\u00b7cm silicon wafers.", "grounded"),
    ("Resistivity was 10 \u03a9\u00b7cm.", "Used 10-\u2126\u00b7cm silicon wafers.", "grounded"),
    ("Sheet resistance was 15 \u03a9/sq.", "Used 15-\u03a9/sq glass.", "grounded"),
    ("Resistivity was 10 k\u03a9\u00b7cm.", "Used 10-k\u03a9\u00b7cm silicon.", "grounded"),
    ("Resistivity was 5 \u00b5\u03a9\u00b7cm.", "Used 5-\u00b5\u03a9\u00b7cm film.", "grounded"),
    ("Resistivity was 5 \u03bc\u03a9\u00b7cm.", "Used 5-\u03bc\u03a9\u00b7cm film.", "grounded"),
    ("Sheet resistance was 20 \u03a9/sq.", "Used 15-\u03a9/sq glass.", "ungrounded"),
    # Minus sign and digit after the unit must not truncate to ohm·cm / ohm·m.
    ("Contact resistance was 1.8 m\u03a9\u00b7cm\u00b2.", "Contact resistance was 1.8 m\u03a9\u00b7cm-2.", "unverifiable"),
    ("Contact resistance was 1.8 m\u03a9\u00b7cm\u00b2.", "Contact resistance was 1.8 m\u03a9\u00b7cm\u22122.", "unverifiable"),
    ("Value was 1.8 m\u03a9\u00b7m\u00b2.", "Value was 1.8 m\u03a9\u00b7m-2.", "unverifiable"),
])
def test_resistivity_contact_and_sheet_resistance_units(claim, source, expected_status):
    check = check_report(_Report(
        findings=[_Finding("F1", claim, ["A1"])],
        sources=[_Source("A1", _abstract(source))],
    )).checks[0]
    assert check.status == expected_status


# Regression tests for #1635: currency symbols/codes, articles, and extra
# bound qualifiers between a bound word and a round number.
@pytest.mark.parametrize(("claim", "source"), [
    ("over 500 million USD", "520 million USD"),
    ("over $500 million", "$520 million"),
    ("above USD 500 million", "USD 520 million"),
    ("at least £40 million", "£43 million"),
    ("at least a 20% gain", "a 22% gain"),
    ("above the 100 GPa", "120 GPa"),
    ("close to 500 cycles", "480 cycles"),
])
def test_bound_qualifier_with_currency_article_or_phrase_is_not_checked(claim, source):
    assert checkable_figures(claim) == []
    report = check_report(_Report(
        findings=[_Finding("F1", f"The study reports {claim}.", ["A1"])],
        sources=[_Source("A1", _abstract(f"Measurements gave {source}."))],
    ))
    assert report.checks == ()
    assert report.ungrounded_count == 0


@pytest.mark.parametrize(("claim", "source"), [
    ("$500 million", "up to $500 million"),
    ("€40 million", "at least €40 million"),
])
def test_source_currency_limit_is_unverifiable(claim, source):
    check = _single_check(claim, source)
    assert check.status == "unverifiable"
    assert check.ungrounded == ()
    assert "only as a limit or an estimate" in (check.unverifiable_reason or "")


@pytest.mark.parametrize("claim", [
    "over US$500 million",
    "over A$500 million",
    "more than € 500 million",
    "above the $500 million",
    "at least a USD 20 million",
    "under ¥500 million",
    "below ₹500 million",
    "within EUR 500 million",
    "nearly GBP 500 million",
    "almost JPY 500 million",
    "around CNY 500 million",
    "about RMB 500 million",
    "roughly INR 500 million",
    "a maximum of 500 cycles",
    "a minimum of $500 million",
    "approx. 500 cycles",
    "circa 500 cycles",
    "as many as 500 cycles",
    "as much as $500 million",
    "as high as 500 cycles",
    "as low as 500 cycles",
    "over an €500 million",
])
def test_extra_bound_qualifiers_and_currencies_skip_round_figures(claim):
    assert checkable_figures(claim) == []


@pytest.mark.parametrize(("claim", "source"), [
    ("$500 million", "$520 million"),
    ("over $526.4 million", "$520 million"),
    ("the $500 million", "$520 million"),
    ("and a 20% gain", "a 22% gain"),
])
def test_plain_article_only_and_precise_currency_figures_stay_ungrounded(claim, source):
    check = _single_check(claim, source)
    assert check.status == "ungrounded"


def test_bound_qualifier_word_and_currency_boundaries():
    assert claim_grounding._ends_with_bound_qualifier("overthe ") is False
    assert claim_grounding._ends_with_bound_qualifier("overUSD ") is False
    assert claim_grounding._ends_with_bound_qualifier("moreover ") is False
    assert claim_grounding._ends_with_bound_qualifier("the $") is False
    assert claim_grounding._ends_with_bound_qualifier("and a ") is False
    assert claim_grounding._ends_with_bound_qualifier("over USD") is True
    assert claim_grounding._ends_with_bound_qualifier("over US$") is True
    assert claim_grounding._ends_with_bound_qualifier("over A$") is True
    assert claim_grounding._ends_with_bound_qualifier("approx. $") is True
    assert claim_grounding._ends_with_bound_qualifier("over the $") is True
    assert claim_grounding._ends_with_bound_qualifier("over an ") is True
    assert claim_grounding._ends_with_bound_qualifier("≥$ ") is True
    assert claim_grounding._ends_with_bound_qualifier("≥US$") is True


def _shown(claim, source="Nothing of the kind was measured."):
    return check_report(_Report(
        [_Finding("F1", claim, ["A1"])], [_Source("A1", _abstract(source))],
    )).checks[0].as_dict()


@pytest.mark.parametrize(("claim", "figures"), [
    ("The plant delivers 100 MW.", ["100 MW"]),
    ("The film held 50 MPa and stored 20 kWh.", ["50 MPa", "20 kWh"]),
    ("The leak was 5 mW and 5.5 K.", ["5 mW", "5.5 K"]),
    ("It costs 0.30 EUR/kWh, 1,250.0 kg at a time", ["0.30 EUR/kWh", "1,250.0 kg"]),
    ("The dose was 1 600 mg, and the yield 26·1%.", ["1 600 mg", "26·1%"]),
    ("The strength was (5.2 ± 0.3) MPa (at 77.4 K).", ["(5.2 ± 0.3) MPa", "77.4 K"]),
    ("It was cycled at 0.5C for 1200 cycles.", ["0.5C", "1200 cycles"]),
])
def test_a_missing_figure_is_shown_as_the_claim_writes_it(claim, figures):
    shown = _shown(claim)
    assert (shown["status"], shown["ungrounded_figures"]) == ("ungrounded", figures)
    assert shown["claim"] == claim
    for figure in figures:
        assert figure in claim


def test_a_figure_that_cannot_be_compared_is_shown_as_the_claim_writes_it():
    shown = _shown("The loading was 1,500 foo/bar.")
    assert shown["status"] == "unverifiable"
    assert shown["unverifiable_reason"].endswith(": 1,500 foo/bar")


def test_a_long_claim_is_shown_whole_up_to_the_limit():
    claim = "The reaction was kept for a long time under controlled conditions. " * 6 + "The yield was 81%."
    assert 300 < len(claim) < 1000
    assert _shown(claim)["claim"] == claim


@pytest.mark.parametrize("tail", ["", " " + "and then left to cool for a while " * 9])
def test_a_missing_figure_behind_the_cut_stays_visible(tail):
    words = "The reaction was kept for a long time under controlled conditions. "
    claim = "A first yield was 12.5%. " + words * 20 + "In the end the yield was 81%." + tail
    shown = _shown(claim)
    assert shown["ungrounded_figures"] == ["12.5%", "81%"]
    beginning, rest = shown["claim"].split("… ")
    # Cut after a whole word, near the limit.
    assert claim.startswith(beginning + " ") and 980 < len(beginning) <= 1000
    assert "In the end the yield was 81%." in rest
    assert claim.endswith(rest) if not tail else (rest.endswith("…") and rest[:-1] in claim)
    assert len(shown["claim"]) < 1200


def test_a_figure_on_the_cut_or_in_text_without_spaces_stays_whole():
    for lead in range(985, 1003):
        claim = "x" * lead + " 100 MW" + " and more" * 40
        shown = _shown(claim)
        assert shown["ungrounded_figures"] == ["100 MW"]
        assert "100 MW" in shown["claim"], lead
    chinese = "该反应在受控条件下保持了很长时间" * 80 + "最终产率为81%"
    assert _shown(chinese)["claim"].endswith("最终产率为81%")


# #1685: words next to a round number that make it a limit or an estimate.
_LIMITS_IN_ENGLISH = [
    "more than 500 MW", "no less than 500 MW", "exceeded 500 MW", "surpassed 500 MW", "surpasses 500 MW",
    "tops 500 MW", "topped 500 MW", "in excess of 500 MW", "upwards of 500 MW", "just short of 500 MW",
    "fell short of 500 MW", "higher than 500 MW", "lower than 500 MW", "larger than 500 MW", "smaller than 500 MW",
    "greater than or equal to 500 MW", "less than or equal to 500 MW",
    "500 MW or more", "500 MW or less", "500 MW or higher", "500 MW or so", "500 MW or above", "500 MW (or more)",
    "500 MW and above", "500 MW+", "500 MW+ in summer",
]
_LIMITS_IN_CHINESE = [
    "超过500 MW", "超過500 MW", "超过了500 MW", "超500 MW", "突破500 MW", "逾500 MW", "至少500 MW", "至多500 MW",
    "最多500 MW", "最高可达500 MW", "最高可達500 MW", "最低为500 MW", "约500 MW", "約500 MW", "大约500 MW", "大約500 MW",
    "约为500 MW", "約為500 MW", "不足500 MW", "不到500 MW", "未达到500 MW", "未達500 MW", "未满500 MW", "未滿500 MW",
    "高于500 MW", "高於500 MW", "低于500 MW", "低於500 MW", "不低于500 MW", "多于500 MW", "少於500 MW",
    "大于等于500 MW", "小於或等於500 MW", "接近500 MW", "将近500 MW", "近500 MW", "几乎500 MW", "幾乎500 MW",
    "大概500 MW", "大致500 MW",
    "500 MW以上", "500 MW 以上", "500 MW及以上", "500 MW或以下", "500 MW以下", "500 MW以内", "500 MW以內",
    "500 MW左右", "500 MW上下",
]


@pytest.mark.parametrize("words", _LIMITS_IN_ENGLISH + _LIMITS_IN_CHINESE)
def test_a_limit_is_no_proof_and_needs_none(words):
    chinese = words in _LIMITS_IN_CHINESE
    sentence = f"该电站的容量{words}。" if chinese else f"The capacity: {words}."

    as_source = _single_check("The capacity is 500 MW.", sentence)
    assert (as_source.status, as_source.ungrounded) == ("unverifiable", ())
    assert "only as a limit or an estimate" in (as_source.unverifiable_reason or "")

    assert checkable_figures(sentence) == []
    assert check_report(_Report(
        [_Finding("F1", sentence, ["A1"])], [_Source("A1", _abstract("The capacity is 520 MW."))],
    )).checks == ()


@pytest.mark.parametrize("sentence", [
    "The capacity is 500 MW.",
    "The capacity reached 500 MW.",
    "The laptops 500 MW.",
    "It is one of the top 500 MW.",
    "The grid is short of 500 MW.",
    "It has 500 MW or more than 10 blocks.",
    "It has 500 MW or over 10 blocks.",
    "It has 500 MW or under $10 per unit.",
    "It has 500 MW and over 10 blocks.",
    "It has 500 MW and more storage.",
    "It has 500 MW + 20 blocks.",
    "It has 500 MW + storage.",
    "It has 500 MW+20 blocks.",
    "It has 500 MW +/- 20 blocks.",
    "容量达到500 MW。",
    "容量達到500 MW。",
    "容量为500 MW。",
    "容量等于500 MW。",
    "节约500 MW。",
    "節約500 MW。",
    "签约500 MW。",
    "簽約500 MW。",
    "最近500 MW。",
    "附近500 MW。",
    "500 MW。以上为2024年数据。",
])
def test_a_precise_figure_next_to_similar_words_still_counts(sentence):
    assert _single_check("The capacity is 500 MW.", sentence).status == "grounded"
    assert _single_check(sentence, "The capacity is 520 MW.").ungrounded == ("500 mw",)


@pytest.mark.parametrize("sentence", ["500 MW上下游企业。", "500 MW左右两侧。", "500 MW左右兩側。", "500 MW以下简称甲。"])
def test_chinese_words_that_only_begin_like_a_limit_leave_the_unit_unread(sentence):
    assert [unit.startswith("?unknown:") for _number, unit in checkable_figures(sentence)] == [True]


@pytest.mark.parametrize(("sentence", "figure"), [
    ("approximately 26.1%", ("26.1", "%")),
    ("26.1% or more", ("26.1", "%")),
    ("约26.1%", ("26.1", "%")),
    ("26.1%以上", ("26.1", "%")),
])
def test_a_precise_decimal_stays_checkable_next_to_a_limit_word(sentence, figure):
    assert checkable_figures(sentence) == [figure]


@pytest.mark.parametrize("sentence", ["10^-2 S/cm or more", "约10^-2 S/cm", "10^-2 S/cm以上"])
def test_a_power_of_ten_follows_the_same_rule(sentence):
    assert checkable_figures(sentence) == []
    assert _single_check("a conductivity of 10^-2 S/cm", sentence).status == "unverifiable"


@pytest.mark.parametrize(("sentence", "expected"), [
    ("500 Wh/kg以上", []),
    ("500 g/cm3以上", []),
    ("20%以上的企业", []),
    ("5000以上", []),
    ("超过$500 million", []),
    ("greater than or equal to USD 500 million", []),
    ("$500 million or more", []),
    ("5000+ participants", [("5000", "")]),
    ("500 MW and 600 MW以上", [("500", "mw")]),
])
def test_a_limit_is_seen_next_to_other_units_and_currencies(sentence, expected):
    assert checkable_figures(sentence) == expected


def test_the_words_after_a_figure_are_looked_for_only_next_to_it():
    assert checkable_figures("500 MW" + " " * 60 + "or more") == [("500", "mw")]
    assert checkable_figures("500 MW" + " " * 10 + "or more") == []


# Regression tests for #1740: check a source named right next to a figure
# before reporting the figure as missing from the finding's cited source list.
def _check_with_sources(claim, cited_ids, sources):
    return check_report(_Report(
        findings=[_Finding("F1", claim, cited_ids)],
        sources=sources,
    )).checks[0]


def test_named_source_next_to_figure_grounds_missing_value():
    sources = [
        _Source("A2", _abstract("146 citations.")),
        _Source("A6", _abstract("1,041 citations.")),
    ]
    check = _check_with_sources("Citations: A6 at 1,041; A2 at 146.", ["A2"], sources)
    assert check.status == "grounded"
    assert check.ungrounded == ()
    assert "1041" in check.grounded


@pytest.mark.parametrize("claim", [
    "One review has 1,041 citations.",
    "Citations: A3 at 1,041.",
    "A6 is a review; one paper has 1,041 citations.",
    "Citations: A6 at 1,042.",
    "A6 is a review, one paper has 1,041 citations.",
    "(A6 is a review) one paper has 1,041 citations.",
    "[A6] one paper has 1,041 citations.",
    "Citations: A99 at 1,041.",
])
def test_named_source_fallback_does_not_excuse_unmatched_or_distant_values(claim):
    sources = [
        _Source("A2", _abstract("146 citations.")),
        _Source("A3", _abstract("265 citations.")),
        _Source("A6", _abstract("1,041 citations.")),
    ]
    check = _check_with_sources(claim, ["A2"], sources)
    assert check.status == "ungrounded"
    assert check.ungrounded


def test_named_source_matches_p_and_m_and_requires_whole_word():
    sources = [
        _Source("A1", _abstract("1,041 citations.")),
        _Source("A2", _abstract("146 citations.")),
        _Source("P3", _abstract("420 patents.")),
        _Source("M12", _abstract("850 million USD.")),
    ]
    # A12 must not match A1.
    miss = _check_with_sources("Citations: A12 at 1,041; A2 at 146.", ["A2"], sources)
    assert miss.status == "ungrounded"
    assert "1041" in miss.ungrounded
    # P3 and M12 in the same clause match.
    hit = _check_with_sources("P3 reports 420 patents, M12 reports 850 million USD, A2 at 146.", ["A2"], sources)
    assert hit.status == "grounded"
    assert hit.ungrounded == ()
