"""Check whether a cited source actually contains what the claim asserts.

`validate_evidence_report` checks structure: IDs are well formed, unique, and
every finding cites one that exists. What it cannot check is whether the cited
source says anything resembling the claim attached to it. A finding reading
"efficiency reached 26.1% [A3]" passes every existing rule while A3 is a paper
about manufacturing cost that never mentions 26.1%, and that is the failure
this system's whole premise depends on not happening.

**This is a screen, not a proof.** Deciding entailment in general needs a
model, which would add a second judge whose mistakes correlate with the first
agent's and whose cost scales with the number of claims. What this module does
instead is check a *necessary condition* on the subclass where a deterministic
answer exists: a claim that states a specific figure, and cites a source whose
text does not contain that figure anywhere, is not supported by that source —
whatever else may be true. High precision on the narrow question beats a
plausible score on the broad one.

**Silence is not disagreement.** Two thirds of the sources in a typical run
carry a search snippet rather than a full abstract, and a snippet is a
fragment by construction: a number missing from it says nothing about whether
the paper contains that number. Reporting those as unsupported would be the
same category error the rest of this codebase keeps running into — an absent
signal read as a negative finding. They are reported as UNVERIFIABLE, counted
separately, and never folded into the unsupported total.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass, field
from typing import Any

#: Below this, a summary with no declared provenance is treated as a fragment.
#: Abstracts in this pipeline run 800-2000 characters; search snippets run
#: 150-300. The gap is wide enough that the exact cut hardly matters, and
#: erring high only moves findings into "unverifiable", never into a false
#: accusation.
_SUBSTANTIVE_SUMMARY_CHARS = 400

#: A figure has to be distinctive before its absence means anything. Bare
#: small integers ("3 approaches", "TRL 5", "two of the four") appear in
#: prose constantly and would swamp the signal with noise, so a checkable
#: figure must carry a decimal point, a percent sign, a unit, or be large.
_LARGE_ENOUGH = 1000

# Alphabetic units must end at the token boundary. Without this, ``eur`` at
# the start of "European" turns an ordinary publication year into a currency
# figure; the optional unit group then bypasses the bare-year exclusion below.
# Weight, atomic and volume percent come first so that "4.53 wt.%" is read as
# one unit instead of leaving "wt.%" behind as an unknown suffix.
_UNIT_PATTERN = (
    r"(?:(?:wt|at|vol)[ \t]*\.?[ \t]*%|weight[ \t]+percent|"
    r"%|percent|wh\s*/\s*kg|wh\s*/\s*l|mah|kwh|mwh|gwh|kw|mw|gw|mpa|gpa|kpa|"
    r"°c|℃|k|nm|µm|um|mm|cm|km|kg|mg|µg|ug|ml|mol|hz|khz|mhz|ghz|"
    r"usd|eur|billion|million|trillion|bn|yr|years?|months?|cycles?|x)"
    r"(?![A-Za-z])"
)

#: Spellings of the same unit. A claim writing "%" against a source writing
#: "percent" is quoting it; treating those as different units would flag a
#: correct sentence, which costs more here than missing one.
_UNIT_SYNONYMS = {
    "percent": "%", "pct": "%",
    "℃": "°c",
    "um": "µm", "ug": "µg",
    "bn": "billion",
    "yr": "years", "year": "years",
    "month": "months", "cycle": "cycles",
}

# Explicit SI spellings only; case folding is reserved for ordinary words.
# mM is not mm and MK is not mK. Unsupported symbols must abstain instead of
# silently acquiring the meaning of a differently cased recognised symbol.
_SI_UNITS = {
    "Wh/kg": "wh/kg", "Wh/L": "wh/l", "Wh/l": "wh/l", "mAh": "mah",
    "kWh": "kwh", "MWh": "mwh", "GWh": "gwh",
    "kW": "kw", "MW": "mw", "GW": "gw",
    "MPa": "mpa", "GPa": "gpa", "kPa": "kpa", "°C": "°c", "℃": "°c", "K": "k",
    "nm": "nm", "µm": "µm", "um": "µm", "mm": "mm", "cm": "cm", "km": "km",
    "kg": "kg", "mg": "mg", "µg": "µg", "ug": "µg", "ml": "ml", "mL": "ml",
    "mol": "mol", "Hz": "hz", "kHz": "khz", "MHz": "mhz", "GHz": "ghz",
}

_COMPOUND_NUMS = {
    "A": "a", "mA": "ma", "µA": "µa",
    "g": "g", "kg": "kg", "mg": "mg", "µg": "µg",
    "V": "v", "mV": "mv", "W": "w", "mW": "mw", "kW": "kw",
    "J": "j", "kJ": "kj", "mol": "mol", "C": "c",
}
_COMPOUND_DENOMS = {
    "cm": "cm", "mm": "mm", "µm": "µm", "nm": "nm",
    "L": "l", "l": "l", "mL": "ml", "ml": "ml", "s": "s",
}
_SUPERSCRIPT_EXPONENTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")

# Specific capacity, specific current and specific surface area, in the
# spellings papers use: "mAh g−1", "mAh·g⁻¹", "mAh/g", "m2 g−1", "m²/g",
# "m^2 g^-1", and area alone ("m2", "m²"). Case-sensitive: MA is not mA.
_PER_GRAM = r"(?:\s*[·/]\s*g|\s*·?\s*g(?:\^[\-−]1|[\-−]1|⁻¹))"
_SQUARE_METRE = r"m(?:2|²|\^2)"
_SPECIFIC_UNITS = (
    (re.compile(r"mAh" + _PER_GRAM), "mah/g"),
    (re.compile(r"mA" + _PER_GRAM), "ma/g"),
    (re.compile(_SQUARE_METRE + _PER_GRAM), "m²/g"),
    (re.compile(r"m(?:2|²)"), "m²"),
)
_SPECIFIC_UNIT_PATTERN = (
    r"(?-i:(?:" + "|".join(pattern.pattern for pattern, _unit in _SPECIFIC_UNITS) + r")"
    r"(?![\w°℃%/^²³·*⁻]))"
)


def _specific_unit(unit: str) -> str | None:
    for pattern, canonical in _SPECIFIC_UNITS:
        if pattern.fullmatch(unit):
            return canonical
    return None
_COMPOUND_UNIT_RE = re.compile(
    r"(?P<p1>[A-Za-zµμ]+)(?P<sep>\s*[·/]\s*|\s+)(?P<p2>[A-Za-zµμ]+)"
    r"(?P<exp>\^[+\-−]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[+\-−]\d+)(?![\w°℃%/^²³·*])"
)


def _parse_compound_unit(unit: str) -> str | None:
    match = _COMPOUND_UNIT_RE.fullmatch(unit)
    if not match:
        return None
    p1 = _COMPOUND_NUMS.get(match.group("p1"))
    p2 = _COMPOUND_DENOMS.get(match.group("p2"))
    if not p1 or not p2:
        return _UNKNOWN_UNIT + unit
    exp_raw = match.group("exp").lstrip("^").replace("−", "-").translate(_SUPERSCRIPT_EXPONENTS)
    try:
        exp = int(exp_raw)
    except ValueError:
        return _UNKNOWN_UNIT + unit
    if exp == 0:
        return _UNKNOWN_UNIT + unit
    sep = match.group("sep").strip()
    eff_exp = -exp if sep == "/" else exp
    if eff_exp < 0:
        power = "" if eff_exp == -1 else f"^{abs(eff_exp)}"
        return f"{p1}/{p2}{power}"
    return f"{p1}·{p2}^{eff_exp}"


def _normalize_unit(unit: str) -> str:
    raw = re.sub(r"\s*/\s*", "/", (unit or "").strip().rstrip(".,;:)").replace("μ", "µ"))
    specific = _specific_unit(raw)
    if specific is not None:
        return specific
    compound = _parse_compound_unit(raw)
    if compound is not None:
        return compound
    # SI prefixes are case-sensitive. Lowercasing mW into MW's canonical key
    # erases six orders of magnitude; these spellings must remain distinct.
    milli = {"mW": "milliwatt", "mWh": "milliwatt-hour", "mPa": "millipascal",
             "mHz": "millihertz"}
    if raw in milli:
        return milli[raw]
    cleaned = raw.lower().replace("μ", "µ")
    # Weight, atomic and volume percent are units of their own, not "%":
    # 26 wt% of lithium is not 26% of anything else the source measures.
    fraction = re.fullmatch(r"(wt|at|vol)\s*\.?\s*%|(weight)\s+percent", cleaned)
    if fraction:
        return ("wt" if fraction.group(2) else fraction.group(1)) + "%"
    if cleaned in {symbol.lower() for symbol in _SI_UNITS}:
        return _SI_UNITS.get(raw, _UNKNOWN_UNIT + raw)
    return _UNIT_SYNONYMS.get(cleaned, cleaned)


_COMPOUND_PATTERN = (
    r"(?:(?:" + "|".join(re.escape(k) for k in _COMPOUND_NUMS) + r")"
    r"(?:\s*[·/]\s*|\s+)"
    r"(?:" + "|".join(re.escape(k) for k in _COMPOUND_DENOMS) + r")"
    r"(?:\^[+\-−]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[+\-−]\d+)"
    r"(?![\w°℃%/^²³·*]))"
)

_FIGURE_RE = re.compile(
    # Consume the entire exponent and a spaced unary sign. Otherwise 1e-3%
    # restarts at the exponent suffix and a detached minus becomes unsigned.
    # Do not restart inside a malformed exponent or a leading-decimal value.
    # Also consume an attached ± uncertainty so "a ± b unit" and "(a ± b) unit"
    # bind `unit` to `a` without emitting `b` as a separate figure.
    r"(?<![\w.])(?P<num>(?:[+\-−]\s*)?(?:\d[\d,]*(?:\.\d*)?|\.\d+)"
    r"(?:e[\d+\-−. \t]*|[ \t]*[×*][ \t]*10[ \t]*\^[+\-−\d. \t]*"
    r"|[ \t]*[–—-][ \t]*\d+(?:\.\d+)?)?)"
    r"(?:\s*±\s*(?:[+\-−]\s*)?(?:\d[\d,]*(?:\.\d*)?|\.\d+)(?:\s*\))?)?"
    r"\s*(?P<unit>" + _SPECIFIC_UNIT_PATTERN + r"|" + _COMPOUND_PATTERN + r"|" + _UNIT_PATTERN + r")?",
    re.IGNORECASE,
)

# An unrecognised suffix is NOT a unitless number. Preserve uncertainty rather
# than accepting identical digits as support. Ordinary connective words after a
# unitless value are allowed; this short grammar is not universal unit parsing.
_UNIT_TAIL = re.compile(r"(?:[^\W\d_]|[°℃%])[\w°℃%/^²³·*_-]*")
_PROSE_AFTER_NUMBER = {"under", "in", "at", "for", "and", "or", "of", "to", "as",
                       "is", "was", "were", "with", "by", "from", "than",
                       "citation", "citations",
                       # Multipliers spelled as words. "3.73 times" and
                       # "3.73 fold" state the same quantity as "3.73-fold";
                       # read as unknown units, they were the one form of a
                       # figure the screen could never compare, so a claim
                       # quoting a source's 3.73-fold was never checked.
                       "times", "fold"}
_UNKNOWN_UNIT = "?unknown:"


def _figure_unit(match: re.Match, text: str) -> str:
    raw = (match.group("unit") or "").strip()
    tail = text[match.end():]
    extra = _UNIT_TAIL.match(tail)
    # Space is also legal inside a compound suffix. kg / m2 and kg m^-2
    # cannot acquire kg's meaning by dropping everything after whitespace.
    # The exponent may also be signed without a caret (m-2, g−1) or written
    # in superscript (m⁻², g⁻¹).
    compound = re.match(r"\s+[A-Za-zµμΩ]+(?:\^[-+−]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[-+−]\d+|[²³]|\d+)(?!\w)", tail)
    if raw and (tail.lstrip().startswith(("/", "^", "²", "³", "·", "*")) or compound or extra or tail[:1].isalnum()):
        return _UNKNOWN_UNIT + raw + tail.split()[0]
    if not raw and extra and extra.group().lower() not in _PROSE_AFTER_NUMBER:
        return _UNKNOWN_UNIT + extra.group()
    return _normalize_unit(raw)

#: Words that turn a following round number into a bound rather than a
#: quotation. "above 100 GPa" is the analyst's threshold, and is a correct
#: sentence when the sources say 120 and 140 — so demanding that 100 appear
#: in a source reports a sound inference as a fabrication. A *precise* figure
#: survives these: "approximately 26.1%" is still quoting 26.1.
_BOUND_QUALIFIERS = re.compile(
    r"(?:above|over|under|below|beyond|exceed(?:s|ing)?|more than|less than|"
    r"fewer than|greater than|at least|at most|up to|within|nearly|almost|"
    r"around|about|approximately|roughly|~|>=|<=|>|<|≥|≤)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ClaimCheck:
    """One finding's grounding result."""

    finding_id: str
    claim: str
    source_ids: tuple[str, ...] = ()
    #: Figures stated in the claim and found in at least one cited source.
    grounded: tuple[str, ...] = ()
    #: Figures stated in the claim and absent from every cited source whose
    #: text is substantive enough for absence to mean anything.
    ungrounded: tuple[str, ...] = ()
    #: Why no verdict was possible, when there is none.
    unverifiable_reason: str | None = None

    @property
    def status(self) -> str:
        if self.unverifiable_reason:
            return "unverifiable"
        if self.ungrounded:
            return "ungrounded"
        return "grounded"

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "finding_id": self.finding_id,
            "status": self.status,
            "claim": self.claim[:300],
            "source_ids": list(self.source_ids),
        }
        if self.grounded:
            data["grounded_figures"] = list(self.grounded)
        if self.ungrounded:
            data["ungrounded_figures"] = list(self.ungrounded)
        if self.unverifiable_reason:
            data["unverifiable_reason"] = self.unverifiable_reason
        return data


@dataclass(frozen=True)
class GroundingReport:
    checks: tuple[ClaimCheck, ...] = ()
    #: Findings with a figure absent from every checkable cited source.
    ungrounded_count: int = 0
    #: Findings carrying a checkable figure that a verdict could be reached on.
    checked_count: int = 0
    #: Findings skipped: no figure to check, or no substantive source text.
    unverifiable_count: int = 0
    #: Exact repeated claim/source occurrences excluded from the counts above.
    duplicates_collapsed: int = 0
    error: str | None = field(default=None)

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "checked": self.checked_count,
            "ungrounded": self.ungrounded_count,
            "unverifiable": self.unverifiable_count,
            "duplicates_collapsed": self.duplicates_collapsed,
            # Only the interesting rows. A run with 40 fully grounded findings
            # should produce a short file, or nobody will open it.
            "findings": [c.as_dict() for c in self.checks if c.status != "grounded"],
        }
        if self.error:
            data["error"] = self.error
        return data


# A comma followed by one or two digits and nothing more is a decimal comma
# ("0,49 miliardi", "26,1%"), never thousands grouping, which always comes in
# threes. Stripping it read 0,49 as 49: a hundredfold error on the figures of
# every report written in a comma-decimal language.
_DECIMAL_COMMA = re.compile(r"^([+\-−]?\d+),(\d{1,2})$")


def _normalize_number(raw: str) -> str:
    """'1,250.0' -> '1250'. Thousands separators and trailing zeros are
    formatting, not content, and a claim that writes 26.10% against a source
    that writes 26.1% is quoting the same figure."""
    raw = _DECIMAL_COMMA.sub(r"\1.\2", raw.strip())
    cleaned = re.sub(r"\s+", "", raw.replace(",", "").replace("−", "-")).lstrip("+").rstrip(".")
    if len(cleaned) > 128:
        raise ValueError("numeric notation exceeds screen bounds")
    if not re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", cleaned):
        # The lexer consumes unsupported expressions too, so a power or a
        # malformed exponent cannot restart at its suffix and earn support.
        raise ValueError("unsupported numeric expression")
    if "e" in cleaned.lower():
        # Bounded exact decimal expansion keeps scientific notation equivalent
        # without floats/overflow, or unbounded allocation from hostile input.
        # Out-of-grammar exponents are marked unverifiable by the caller.
        value = Decimal(cleaned)
        if abs(value.as_tuple().exponent) > 100:
            raise ValueError("scientific notation exceeds numeric screen bounds")
        cleaned = format(value, "f")
    if "." in cleaned:
        cleaned = cleaned.rstrip("0").rstrip(".")
    return cleaned or "0"


def checkable_figures(text: str) -> list[tuple[str, str]]:
    """Distinctive (number, unit) pairs stated in `text`, normalised.

    The unit travels with the number because without it "26.1%" matches a
    source saying "26.1 million" and "100 MW" matches "100 kg" — the same
    digits describing unrelated quantities, reported as a verified citation.

    Deliberately conservative: a figure that is not distinctive produces noise
    rather than signal, and a check people learn to ignore is worse than no
    check.
    """
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for match in _FIGURE_RE.finditer(text or ""):
        raw = match.group("num")
        unit_raw = (match.group("unit") or "").strip()
        unit = _figure_unit(match, text)
        # Structured publication dates join the source haystack too. Preserve
        # their old non-quantity exclusion instead of letting the range lexer
        # turn every dated abstract into globally unknown numeric notation.
        if (not unit or unit.startswith(_UNKNOWN_UNIT)) and re.fullmatch(
            r"(?:19|20)\d{2}[-–—](?:(?:19|20)\d{2}|\d{2})", raw.strip()
        ):
            continue
        try:
            number = _normalize_number(raw)
            value = float(number)
        except (ValueError, InvalidOperation):
            # A small bare count range (TRL 4-5, 3-50 peptide epitopes) was
            # never checkable. Unsupported *quantities* stay visible without
            # expanding the denominator to ordinary counts and calendar prose.
            count_range = re.fullmatch(r"(\d+)\s*[-–—]\s*(\d+)", raw.strip())
            if (count_range and not unit_raw
                    and all(int(x) < _LARGE_ENOUGH for x in count_range.groups())):
                continue
            found.append((raw, _UNKNOWN_UNIT + "numeric notation"))
            continue
        # A bare four-digit year is the noisiest thing this could flag. Claims
        # routinely date themselves against the analyst's present ("as of
        # 2026, no commercial product exists") while citing a source from an
        # earlier year, and demanding the year appear in the source would
        # report that ordinary, correct sentence as a fabrication. A figure
        # carrying a unit stays even if it looks like a year: "2024 GWh" is a
        # quantity, not a date.
        if (not unit or unit.startswith(_UNKNOWN_UNIT)) and 1900 <= value <= 2100 and "." not in number:
            continue

        # A round number behind a comparative is a bound the analyst chose,
        # not a figure taken from a source. All three flags this screen
        # produced on the first baseline it was run against were of this
        # shape — "more than 10 years", "above 100 GPa" — and all three were
        # sound sentences. A check that reports correct reasoning as
        # fabrication is one people stop reading.
        if "." not in number and _BOUND_QUALIFIERS.search(text[: match.start()]):
            continue

        # A recognised base with an unsupported suffix (1 cm², 2 kg/foo) is
        # still a quantity requiring abstention, not a disposable small count.
        has_unit_prefix = bool(unit_raw)
        distinctive = has_unit_prefix or "." in number or "e" in raw.lower() or abs(value) >= _LARGE_ENOUGH
        key = f"{number}|{unit}"
        if distinctive and key not in seen:
            seen.add(key)
            found.append((number, unit))
    return found


def _source_is_checkable(source: Any) -> bool:
    """Whether absence of a figure in this source means anything.

    A search snippet is a fragment by construction, so no. The label wins over
    length: a long snippet is still a truncation of something longer, and
    treating it as complete is how "we did not see it" becomes "it is not
    there".
    """
    if getattr(source, "summary_source", None) == "search_snippet":
        return False
    text = str(getattr(source, "evidence_summary", "") or "")
    return len(text) >= _SUBSTANTIVE_SUMMARY_CHARS


def _source_text(source: Any) -> str:
    """Everything the source states, prose and structured fields alike.

    citation_count and published_date are in here because a claim citing them
    is quoting the source, and they live in fields rather than in the summary
    text. Leaving them out produced exactly the false accusation this module
    exists to avoid: "10,614 citations for the 2012 paper" was reported as a
    figure absent from its source, when the source carried it — in a field the
    haystack did not read.
    """
    parts = [str(getattr(source, attr, "") or "")
             for attr in ("title", "evidence_summary", "publisher")]
    for attr in ("citation_count", "published_date"):
        value = getattr(source, attr, None)
        if value is not None:
            parts.append(str(value))
    return " ".join(parts)


def _render(number: str, unit: str) -> str:
    """How a figure is shown back to a reader. The unit is part of the claim,
    so a report saying "26.1 is absent" when the claim said "26.1%" sends the
    reader looking for the wrong thing."""
    return f"{number}{unit}" if unit in {"%", ""} else f"{number} {unit}"


def _same_numeric_value(claim: str, source: str) -> bool:
    """Accept exact values or explicit decimal precision, never digit prefixes.

    Truncation and ordinary half-up rounding are both tolerated because this
    advisory screen prioritizes avoiding accusations over stylistic rounding.
    A 26.15 -> 26.1 quotation survives; 100 -> 10 does not. No arbitrary
    relative tolerance or implicit unit conversion can hide an order of magnitude.
    """
    from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP, localcontext

    try:
        with localcontext() as context:
            context.prec = max(28, len(claim) + len(source) + 2)
            quoted, observed = Decimal(claim), Decimal(source)
            if not quoted.is_finite() or not observed.is_finite():
                return False
            if quoted == observed:
                return True
            places = len(claim.partition(".")[2])
            quantum = Decimal(1).scaleb(-places)
            return any(observed.quantize(quantum, rounding=rule) == quoted
                       for rule in (ROUND_DOWN, ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return False


_SYMBOL_LIKE_UNIT = re.compile(r"(?=[^\W\d_]{0,1}[A-Z])[^\W\d_]{1,2}")


def _source_states_number_with_unknown_unit(number: str, haystack: str) -> bool:
    """Whether `haystack` states `number` with a unit the check cannot read.

    The collision check in _check_report() used to look only at the figures
    checkable_figures() keeps, and that function drops a small number with no
    recognised unit as not distinctive. So when Semantic Scholar's copy of an
    abstract lost the degree sign, its "at 4 C" was never seen, and a claim of
    "4 °C" was reported ungrounded, the most serious status, although the
    source gives the number (#1085). Small figures count here because the
    question is not whether the source's figure is worth checking on its own,
    but whether the source is really silent about the claim's number. A source
    that states it with an unreadable unit is not, and by the module's rule an
    unknown unit earns neither a pass nor a false accusation: the claim is set
    aside as unverifiable.

    A bare "C" is deliberately not read as °C, so "4 C" stays an unknown unit
    here and is never a match: battery papers write charge rates as "1 C".

    Only a symbol-like leftover counts: one or two letters with a capital, the
    shape a unit takes when it loses its degree sign ("C", "F", "oC"). Small
    numbers are everywhere in abstracts, so a word such as "weeks", "patients"
    or "doses" after the number would otherwise make most wrong small-number
    claims unverifiable: "4 °C" against "Stored for 4 weeks at 25 °C." stays
    ungrounded.
    """
    for match in _FIGURE_RE.finditer(haystack or ""):
        unit = _figure_unit(match, haystack)
        if not unit.startswith(_UNKNOWN_UNIT):
            continue
        if not _SYMBOL_LIKE_UNIT.fullmatch(unit[len(_UNKNOWN_UNIT):].rstrip(".,;:)")):
            continue
        try:
            source_number = _normalize_number(match.group("num"))
        except (ValueError, InvalidOperation):
            continue
        if _same_numeric_value(number, source_number):
            return True
    return False


def _supported(number: str, unit: str, present: list[tuple[str, str]],
               haystack: str) -> bool:
    """Whether a cited source states this figure.

    Units must not conflict. Without that, "26.1%" is satisfied by a source
    saying "26.1 million" and "100 MW" by "100 kg" — the same digits attached
    to an unrelated quantity, reported as a verified citation.

    A source figure carrying *no* unit still counts. That is the same rule
    this module applies everywhere else: absence of a unit is not evidence of
    a different one, and refusing it would turn "the source wrote the number
    without repeating the unit" into an accusation of fabrication.
    """
    for source_number, source_unit in present:
        if unit.startswith(_UNKNOWN_UNIT) or source_unit.startswith(_UNKNOWN_UNIT):
            continue
        if source_unit and unit and source_unit != unit:
            continue
        if _same_numeric_value(number, source_number):
            return True
    # Last resort for a figure the extractor did not pick up as distinctive on
    # the source side — but only for unitless claims, since a bare substring
    # hit carries no unit to compare.
    if not unit:
        for match in _FIGURE_RE.finditer(haystack):
            if _figure_unit(match, haystack).startswith(_UNKNOWN_UNIT):
                continue
            try:
                observed = _normalize_number(match.group(1))
            except (ValueError, InvalidOperation):
                continue
            if _same_numeric_value(number, observed):
                return True
    return False


def check_report(report: Any, sources: Any = None) -> GroundingReport:
    """Screen every finding in `report` against the sources it cites.

    Never raises: this runs beside a finished report, and an accounting bug
    here must not destroy the assessment it was auditing.
    """
    try:
        return _check_report(report, sources)
    except Exception as exc:  # noqa: BLE001 - an audit must not fail a run
        return GroundingReport(error=f"{type(exc).__name__}: {exc}"[:200])


def _check_report(report: Any, sources: Any = None) -> GroundingReport:
    pool = list(sources if sources is not None else getattr(report, "sources", None) or [])
    by_id = {str(getattr(s, "source_id", "")): s for s in pool}

    checks: list[ClaimCheck] = []
    ungrounded = checked = unverifiable = duplicates_collapsed = 0
    seen_claims: set[tuple[str, tuple[str, ...]]] = set()

    for finding in getattr(report, "findings", None) or []:
        claim = str(getattr(finding, "claim", "") or "")
        cited_ids = tuple(getattr(finding, "source_ids", None) or ())
        figures = checkable_figures(claim)

        if not figures:
            # Nothing deterministic to check. Not a pass and not a failure —
            # this screen simply has no opinion about a purely qualitative
            # claim, and saying so beats implying it was verified.
            continue

        # One production evidence agent repeated five numeric findings later
        # in the same output. The reliability panel counted all 19 positions
        # even though they represented only 14 distinct assertions. Collapse
        # only byte-for-byte claim text with the same source set: fuzzy prose
        # matching would risk merging two legitimately separate estimates,
        # which is worse than leaving a near-duplicate visible.
        duplicate_key = (claim, tuple(sorted(set(cited_ids))))
        if duplicate_key in seen_claims:
            duplicates_collapsed += 1
            continue
        seen_claims.add(duplicate_key)

        cited = [by_id[i] for i in cited_ids if i in by_id]
        checkable = [s for s in cited if _source_is_checkable(s)]

        if not cited:
            checks.append(ClaimCheck(
                finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                source_ids=cited_ids,
                unverifiable_reason="cites no source present in the registry",
            ))
            unverifiable += 1
            continue

        if not checkable:
            checks.append(ClaimCheck(
                finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                source_ids=cited_ids,
                unverifiable_reason=(
                    "every cited source carries only a search snippet, which is "
                    "a fragment — a figure missing from it is not evidence the "
                    "source lacks it"
                ),
            ))
            unverifiable += 1
            continue

        haystack = " ".join(_source_text(s) for s in checkable)
        present = checkable_figures(haystack)
        readable = [(number, unit) for number, unit in figures if not unit.startswith(_UNKNOWN_UNIT)]
        unreadable = [(number, unit) for number, unit in figures if unit.startswith(_UNKNOWN_UNIT)]

        hit, miss = [], []
        source_unknown_collision = False
        for number, unit in readable:
            if _supported(number, unit, present, haystack):
                hit.append(_render(number, unit))
            elif any(
                source_unit.startswith(_UNKNOWN_UNIT)
                and (source_unit == _UNKNOWN_UNIT + "numeric notation" or _same_numeric_value(number, source_number))
                for source_number, source_unit in present
            ) or _source_states_number_with_unknown_unit(number, haystack):
                source_unknown_collision = True
            else:
                miss.append(_render(number, unit))

        if miss:
            checks.append(ClaimCheck(
                finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                source_ids=cited_ids, grounded=tuple(hit), ungrounded=tuple(miss),
            ))
            checked += 1
            ungrounded += 1
            continue

        if unreadable or source_unknown_collision:
            # Unknown units cannot earn a pass or a false accusation. Keep
            # this outside the checked denominator, visible in the audit.
            if unreadable:
                bad_figures = [
                    number if unit == _UNKNOWN_UNIT + "numeric notation" else f"{number} {unit[len(_UNKNOWN_UNIT):]}"
                    for number, unit in unreadable
                ]
                reason = (
                    "unrecognised numeric or unit notation prevents numeric comparison: "
                    + ", ".join(bad_figures)
                )
            else:
                reason = "unrecognised numeric or unit notation prevents numeric comparison"
            checks.append(ClaimCheck(
                finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                source_ids=cited_ids, grounded=tuple(hit), unverifiable_reason=reason,
            ))
            unverifiable += 1
            continue

        checks.append(ClaimCheck(
            finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
            source_ids=cited_ids, grounded=tuple(hit),
        ))
        checked += 1

    return GroundingReport(
        checks=tuple(checks),
        ungrounded_count=ungrounded,
        checked_count=checked,
        unverifiable_count=unverifiable,
        duplicates_collapsed=duplicates_collapsed,
    )
