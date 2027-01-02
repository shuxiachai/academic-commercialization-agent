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
the paper contains that number. A number present in a snippet still counts as
found; only when a figure is missing and no cited source is substantive is
the finding reported as UNVERIFIABLE, counted separately, and never folded
into the unsupported total.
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
    r"%|percent|wh\s*/\s*kg|wh\s*/\s*l|[mµun]mol\s*/\s*l|mah|kwh|mwh|gwh|kwp|mwp|gwp|kw|mw|gw|mpa|gpa|kpa|"
    r"mv|hv|v(?![0-9])|"
    # Upper-case T after a space is tesla; "t" is a tonne and "2T" a cell type.
    r"(?<=\s)(?-i:T)|"
    r"°c|℃|k|nm|µm|um|mm|cm|km|kg|mg|µg|ug|ml|mol|hz|khz|mhz|ghz|"
    # "FPS" / "fps" (frames per second), e.g. "50.0 versus 48.8 FPS"
    r"fps|usd|eur|billion|million|trillion|bn|yr|years?|months?|cycles?|x)"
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
# Molar concentrations (mM, µM or uM, nM) have canonical units of their own,
# per litre, and are never folded into the lengths they share letters with:
# 5 mM against 5 mm is two different figures, not a match (#1084). The Greek
# mu is turned into the micro sign before the lookup, so μM needs no entry.
# The per-litre spellings (mmol/L, and mmol L-1 through _COMPOUND_NUMS) read
# as the same units: papers write both for one quantity, and a readable "5 mM"
# claim against an unreadable "5 mmol/L" source would turn a correct sentence
# into an ungrounded one. Other concentration forms, such as mg/mL, stay
# unreadable.
# Peak watts (kWp, MWp, GWp) are a rating, not an output, so they stay apart
# from kW, MW and GW. Upper-case T is tesla; lower-case t is not listed.
_SI_UNITS = {
    "Wh/kg": "wh/kg", "Wh/L": "wh/l", "Wh/l": "wh/l", "mAh": "mah",
    "kWh": "kwh", "MWh": "mwh", "GWh": "gwh",
    "kW": "kw", "MW": "mw", "GW": "gw",
    "kWp": "kwp", "MWp": "mwp", "GWp": "gwp", "T": "tesla",
    "V": "v", "mV": "mv", "HV": "hv", "Hv": "hv",
    "MPa": "mpa", "GPa": "gpa", "kPa": "kpa", "°C": "°c", "℃": "°c", "K": "k",
    "nm": "nm", "µm": "µm", "um": "µm", "mm": "mm", "cm": "cm", "km": "km",
    "kg": "kg", "mg": "mg", "µg": "µg", "ug": "µg", "ml": "ml", "mL": "ml",
    "mol": "mol", "Hz": "hz", "kHz": "khz", "MHz": "mhz", "GHz": "ghz",
    "mM": "mmol/l", "µM": "µmol/l", "uM": "µmol/l", "nM": "nmol/l",
    "mmol/L": "mmol/l", "mmol/l": "mmol/l", "µmol/L": "µmol/l", "µmol/l": "µmol/l",
    "umol/L": "µmol/l", "umol/l": "µmol/l", "nmol/L": "nmol/l", "nmol/l": "nmol/l",
}

_COMPOUND_NUMS = {
    "A": "a", "mA": "ma", "µA": "µa", "uA": "µa", "microA": "µa",
    "g": "g", "kg": "kg", "mg": "mg", "µg": "µg",
    "V": "v", "mV": "mv", "W": "w", "mW": "mw", "kW": "kw",
    "J": "j", "kJ": "kj", "mol": "mol", "C": "c",
    "mmol": "mmol", "µmol": "µmol", "umol": "µmol", "nmol": "nmol",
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
# Resistivity, contact resistance and sheet resistance (#1588): ohm with ·cm,
# ·m, ·cm² or /sq, with prefixes µ, n, m, k, M or none. Both Ω (U+03A9) and
# Ω (U+2126), and both µ (U+00B5) and μ (U+03BC), are accepted. MΩ gets its
# own prefix name ("mega") so it stays distinct from mΩ.
_OHM = r"(?:[ΩΩ]|ohms?)"
_OHM_SEP = r"(?:\s*[·*.\-]\s*|\s+)"
_OHM_PREFIXES = (
    ("", ""),
    (r"[µμ]", "µ"),
    ("n", "n"),
    ("m", "m"),
    ("k", "k"),
    ("M", "mega"),
)
_OHM_SUFFIXES = (
    (_OHM_SEP + r"cm(?:2|²|\^2)", "ohm·cm²"),
    (_OHM_SEP + r"cm(?![\-−]\d)", "ohm·cm"),
    (_OHM_SEP + r"m(?![\-−]\d)", "ohm·m"),
    (r"\s*/\s*(?:sq|□)", "ohm/sq"),
)
_RESISTANCE_UNITS = tuple(
    (re.compile(prefix_re + _OHM + suffix_re), prefix_name + suffix_name)
    for prefix_re, prefix_name in _OHM_PREFIXES
    for suffix_re, suffix_name in _OHM_SUFFIXES
)
_SPECIFIC_UNITS = (
    (re.compile(r"mAh" + _PER_GRAM), "mah/g"),
    (re.compile(r"mA" + _PER_GRAM), "ma/g"),
    (re.compile(_SQUARE_METRE + _PER_GRAM), "m²/g"),
    (re.compile(r"m(?:2|²)"), "m²"),
    *_RESISTANCE_UNITS,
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
    r"(?P<p1>[A-Za-zµμ]+)(?:"
    r"(?P<sep>\s*[·/]\s*|\s+)(?P<p2>[A-Za-zµμ]+)"
    r"(?P<exp>\^[+\-−]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[+\-−]\d+)"
    r"|(?P<slash>\s*/\s*)(?P<area>cm|mm) ?(?P<plain>[23])"
    r")(?![\w°℃%/^²³·*])"
)


def _parse_compound_unit(unit: str) -> str | None:
    match = _COMPOUND_UNIT_RE.fullmatch(unit)
    if not match:
        return None
    p1 = _COMPOUND_NUMS.get(match.group("p1"))
    p2 = _COMPOUND_DENOMS.get(match.group("p2") or match.group("area"))
    if not p1 or not p2:
        return _UNKNOWN_UNIT + unit
    exp_raw = (match.group("exp") or match.group("plain")).lstrip("^").replace("−", "-").translate(_SUPERSCRIPT_EXPONENTS)
    try:
        exp = int(exp_raw)
    except ValueError:
        return _UNKNOWN_UNIT + unit
    if exp == 0:
        return _UNKNOWN_UNIT + unit
    sep = (match.group("sep") or match.group("slash")).strip()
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
    r"(?:(?:\s*[·/]\s*|\s+)"
    r"(?:" + "|".join(re.escape(k) for k in _COMPOUND_DENOMS) + r")"
    r"(?:\^[+\-−]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[+\-−]\d+)"
    r"|\s*/\s*(?:cm|mm) ?[23])"
    r"(?![\w°℃%/^²³·*]))"
)

_POW10_EXP = (
    r"(?:[ \t]*\^[ \t]*(?:\{[+\-−–?\d. \t]*\}|\([+\-−?\d. \t]*\)|"
    r"(?:[+\-−–?]+(?:\d+(?:\.\d+)*)?|\d+(?:\.\d+)*))"
    r"|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
    r"|−\d+(?:\.\d+)*)"
)
_PLAIN_NUMBER = r"(?:\d[\d,]*(?:\.\d*)?|\.\d+)"
_POW10_ITEM = r"(?:" + _PLAIN_NUMBER + r"[ \t]*[×*x][ \t]*)?10" + _POW10_EXP
_RANGE_SEP = r"[ \t]*[–—\-−][ \t]*"
_POWER_OF_TEN_RE = re.compile(
    r"(?P<sign>[+\-−]\s*)?10(?:"
    r"[ \t]*\^[ \t]*(?P<caret>\{[ \t]*[+\-−–]?\d+[ \t]*\}|[+\-−–]?\d+)"
    r"|(?P<sup>[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
    r"|−(?P<minus>[1-9])"
    r")"
)

# Chinese, Japanese and Korean text has no space before a number: "效率为26.1%".
# These characters are word characters to `re`, so without this exception the
# number is skipped and the search goes on inside it, at an exponent or at the
# end of a range. Kana, Han (with extension A and compatibility forms), Hangul.
_CJK_LETTERS = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af"

_UNIT_HYPHEN = r"[-\u2010\u2011]"
_FIGURE_UNIT = r"(?:" + _SPECIFIC_UNIT_PATTERN + r"|" + _COMPOUND_PATTERN + r"|" + _UNIT_PATTERN + r")"

# A hyphen requires a complete multi-character unit. A second hyphen
# may start another word ("300-mm-wide"), but "10-K" is a filing.
_UNIT_SEPARATOR = (
    r"(?:" + _UNIT_HYPHEN + r"(?=[a-zµμ°][a-zµμ²2^Ω\u2126]|[Ω\u2126])"
    r"(?=" + _FIGURE_UNIT + r"(?![\w°℃%/^²³·*⁻]))|\s*)"
)
_UNCERTAINTY_SIGN = r"(?:±|\+\s*/\s*[\-−–]|\+[\-−])"
_UNCERTAINTY_SIGN_RE = re.compile(_UNCERTAINTY_SIGN)

_FIGURE_RE = re.compile(
    # Consume the entire exponent and a spaced unary sign. Otherwise 1e-3%
    # restarts at the exponent suffix and a detached minus becomes unsigned.
    # Do not restart inside a malformed exponent or a leading-decimal value.
    # Also consume an attached ± uncertainty so "a ± b unit" and "(a ± b) unit"
    # bind `unit` to `a` without emitting `b` as a separate figure.
    # Do not start right after '@' in metric thresholds like "mAP@0.5" or "AP@50".
    # Nor after a word character, as in "A5", unless it is a CJK one.
    r"(?<![.@])(?<![^\W" + _CJK_LETTERS + r"])(?P<num>"
    # Keep the ordinary grammar inside names and URL slugs such as
    # "GPT-4-year" and "Surpass-1-20-Billion-in-2026".
    r"(?P<name_tail>(?<=[a-z]" + _UNIT_HYPHEN + r"))?"
    r"(?:[+\-−]\s*)?(?:"
    # A range with a power of ten at either end is one notation.
    + _PLAIN_NUMBER + _RANGE_SEP + _POW10_ITEM +
    r"|" + _POW10_ITEM + r"(?:" + _RANGE_SEP + r"(?:" + _POW10_ITEM + r"|" + _PLAIN_NUMBER + r"))?"
    r"|(?:\d[\d,]*(?:\.\d*)?|\.\d+)"
    r"(?:e[\d+\-−. \t]*|[ \t]*[×*][ \t]*10[ \t]*\^[+\-−\d. \t]*"
    # Allow thousands-separated integers on the upper end of a dash range
    # without absorbing non-thousands commas like "10–15,20 kg".
    r"|[ \t]*[–—-][ \t]*(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?)?))"
    r"(?:\s*" + _UNCERTAINTY_SIGN + r"\s*(?:[+\-−]\s*)?(?:\d[\d,]*(?:\.\d*)?|\.\d+)(?:\s*\))?)?"
    r"(?(name_tail)\s*|" + _UNIT_SEPARATOR + r")(?P<unit>" + _FIGURE_UNIT + r")?",
    re.IGNORECASE,
)

# An unrecognised suffix is NOT a unitless number. Preserve uncertainty rather
# than accepting identical digits as support. Ordinary connective words after a
# unitless value are allowed; this short grammar is not universal unit parsing.
_UNIT_TAIL = re.compile(r"(?:[^\W\d_]|[°℃%])[\w°℃%/^²³·*_-]*")
_PROSE_AFTER_NUMBER = {"under", "in", "at", "for", "and", "or", "of", "to", "as",
                       "is", "was", "were", "with", "by", "from", "than",
                       "citation", "citations",
                       # Connective words after/between numbers, e.g. "66.78% versus 64.87%", "41.2 vs 39.8"
                       "versus", "vs",
                       # Multipliers spelled as words. "3.73 times" and
                       # "3.73 fold" state the same quantity as "3.73-fold";
                       # read as unknown units, they were the one form of a
                       # figure the screen could never compare, so a claim
                       # quoting a source's 3.73-fold was never checked.
                       "times", "fold"}
_UNKNOWN_UNIT = "?unknown:"


_CHEMICAL_FORMULAS = ("CO2", "H2", "H2O", "O2", "N2", "CH4", "NH3")

# Keep mV/s equivalent to mV s⁻¹, but distinct from MV/s.
_RATE_NUMS = {
    **_COMPOUND_NUMS,
    "MW": "MW", "GW": "GW", "MV": "MV", "MJ": "MJ", "mJ": "mJ", "MA": "MA",
    "M": "M", "m": "m", "t": "t", "kt": "kt", "Mt": "Mt", "Gt": "Gt",
    "b": "b", "kb": "kb", "Mb": "Mb", "Gb": "Gb", "Tb": "Tb",
    "B": "B", "kB": "kB", "MB": "MB", "GB": "GB", "TB": "TB",
    "L": "l", "l": "l", "mL": "ml", "ml": "ml",
}
_RATE_NUMS_LOWER = {symbol.lower() for symbol in _RATE_NUMS}
_RATE_DENOMS = {
    "s", "min", "h", "hr", "hour", "d", "day", "yr", "year",
    "m", "cm", "mm", "km", "L", "l", "mL", "ml",
    "g", "kg", "t", "Ah", "mAh", "Wh", "kWh", "MWh", "W", "kW", "MW",
}
_CURRENCY_LEAD = re.compile(
    r"(?:\b(?:USD|EUR|GBP|JPY|CNY|RMB|INR)|[$€£¥₹])\s*$", re.IGNORECASE
)
_CURRENCY_RATE_SCALES = {
    "m": "million",
    "million": "million",
    "b": "billion",
    "bn": "billion",
    "billion": "billion",
}
_RATE_UNIT_RE = re.compile(
    r"(?P<num>(?i:million|billion)|[A-Za-zµμ]{1,4}|[$€£¥₹])/"
    r"(?P<den>[A-Za-z]+)(?P<exp>\^[23]| ?[23]|[²³])?"
    r"(?=[.,;:)\s]|$)"
)


def _parse_rate_unit(candidate: str, *, currency: bool = False) -> str | None:
    match = _RATE_UNIT_RE.match(candidate)
    if not match:
        return None
    den = match.group("den")
    if den not in _RATE_DENOMS:
        return None
    num = match.group("num").replace("μ", "µ")
    folded = num.lower()
    if currency and folded in _CURRENCY_RATE_SCALES:
        num_norm = _CURRENCY_RATE_SCALES[folded]
    else:
        if folded in _RATE_NUMS_LOWER and num not in _RATE_NUMS:
            return _UNKNOWN_UNIT + match.group()
        num_norm = _RATE_NUMS.get(num, folded)
    if den in {"hr", "hour"}:
        den_norm = "h"
    elif den in {"yr", "year"}:
        den_norm = "yr"
    else:
        den_norm = _COMPOUND_DENOMS.get(den, den.lower())
    exp = match.group("exp") or ""
    if exp:
        digit = exp.strip().lstrip("^").translate(_SUPERSCRIPT_EXPONENTS)
        exp_norm = f"^{digit}"
    else:
        exp_norm = ""
    return f"{num_norm}/{den_norm}{exp_norm}"


#: A battery C-rate ("0.5 C", "0.5C", "0.5 C-rate"). The bare letter is also a
#: temperature that lost its degree sign, coulombs, carbon or a name, and words
#: like "charge" or "capacity" sit next to those too. So the bare letter is read
#: as a rate only when the figure is a decimal no larger than 10 that follows
#: "cycled at", "charged at a rate of", "discharge rate of" and the like. A
#: "rate of" alone is as often one of heating. Anything less clear keeps the
#: unknown unit it had before (#1393).
_C_RATE = "C-rate"
_C_RATE_MAX = 10
_C_RATE_LEAD = re.compile(
    r"(?<!thermally )\b(?:cycl(?:ed|es|ing)|(?:dis)?charged)\s+at\s+(?:a\s+rate\s+of\s+)?$"
    r"|\b(?:C|(?:dis)?charg(?:e|ing)|cycling)[\s-]rate\s+of\s+$", re.IGNORECASE)
#: "C/2", "1C/2" and "C/2.5" name a rate the screen does not convert, so a
#: C-rate claim abstains. ASCII, because Chinese text puts no space around it.
_C_FRACTION_RATE = re.compile(
    r"(?<![\w/.])(?:\d+(?:\.\d+)?\s*)?C\s*/\s*\d+(?:\.\d+)?(?!\w|\.\d)", re.ASCII)


def _reads_as_c_rate(match: re.Match, text: str, suffix: str) -> bool:
    if suffix not in {"C", "C-rate", "C-rates"}:
        return False
    rest = text[match.end() + len(suffix):]
    # "C–C bonds", "C/cm2", "1.5 C of charge", "1.5 C per minute": not a rate there.
    if rest[:1].isalnum() or (rest and rest[0] in "–—-/^·") or re.match(r"\s+(?:of|per)\b", rest):
        return False
    raw = match.group("num")
    try:
        values = [_normalize_number(raw)]
    except (ValueError, InvalidOperation):
        values = list(_parse_range(raw) or ())
    if not values or "." not in raw or any(not 0 < float(v) <= _C_RATE_MAX for v in values):
        return False
    return suffix != "C" or bool(_C_RATE_LEAD.search(text, 0, match.start()))


#: 上下游 is "upstream and downstream", 左右两侧 "both sides", 以下简称 "hereafter".
_CHINESE_LIMIT_AFTER = r"[及或]?(?:以[上内內]|以下(?![简簡])|左右(?![两兩侧側])|上下(?!游))"
_UNIT_BEFORE_CHINESE_LIMIT = re.compile(
    r"[^\s，。；：、" + _CJK_LETTERS + r"]{0,20}(?=" + _CHINESE_LIMIT_AFTER + r")"
)


def _figure_unit(match: re.Match, text: str) -> str:
    return _read_unit(match, text)[0]


def _read_unit(match: re.Match, text: str) -> tuple[str, int]:
    """A figure's unit in its uniform form, and where the unit ends in `text`."""
    raw = (match.group("unit") or "").strip()
    tail = text[match.end():]
    # Chinese has no space before 以上, which is not part of the unit.
    before_limit = _UNIT_BEFORE_CHINESE_LIMIT.match(tail)
    if before_limit:
        tail = before_limit.group()
    extra = _UNIT_TAIL.match(tail)
    if not raw and extra and _reads_as_c_rate(match, text, extra.group()):
        return _C_RATE, match.end() + extra.end()
    # Space is also legal inside a compound suffix. kg / m2 and kg m^-2
    # cannot acquire kg's meaning by dropping everything after whitespace.
    # The exponent may also be signed without a caret (m-2, g−1) or written
    # in superscript (m⁻², g⁻¹).
    compound = re.match(r"\s+[A-Za-zµμΩ]+(?:\^[-+−]?\d+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[-+−]\d+|[²³]|\d+)(?!\w)", tail)
    if compound and compound.group().strip() in _CHEMICAL_FORMULAS:
        compound = None
    # Only treat M/m/million and B/b/bn/billion as money scales when a currency
    # sign or code sits right before the number, keeping MV/cm vs mV/cm strict.
    currency = bool(_CURRENCY_LEAD.search(text[max(0, match.start() - 12): match.start()]))

    def rate() -> tuple[str, int] | None:
        unit = _parse_rate_unit(raw + tail, currency=currency)
        if unit is None:
            return None
        return unit, match.end() - len(raw) + _RATE_UNIT_RE.match(raw + tail).end()

    if raw and (tail.lstrip().startswith(("/", "^", "²", "³", "·", "*")) or compound or extra or tail[:1].isalnum()):
        suffix = tail.split()[0]
        return rate() or (_UNKNOWN_UNIT + raw + suffix, match.end() + tail.index(suffix) + len(suffix))
    if not raw and extra and extra.group().lower() not in _PROSE_AFTER_NUMBER:
        return rate() or (_UNKNOWN_UNIT + extra.group(), match.end() + extra.end())
    if not raw and not extra:
        found = rate()
        if found is not None:
            return found
    return _normalize_unit(raw), match.end()

#: Chinese words before a number that make it a limit or an estimate. 约 also
#: ends 节约 (save) and 签约 (sign a contract), and 近 ends 最近 (recent).
_CHINESE_LIMIT_BEFORE = (
    r"(?:超[过過出越]?了?|突破了?|逾|不足|不到|[不未][满滿]|未[达達]到?|"
    r"[高低多少大小][于於](?:或?等[于於])?|至[多少]|最[多少高低大小](?:可?[达達]到?|[为為])?|"
    r"几乎|幾乎|大概|大致|(?<![最附远遠邻鄰临臨靠])近|"
    r"(?<![节節契条條公合预預签簽违違履续續租邀解缔締])[约約][为為]?)"
)

#: Words that turn a following round number into a bound rather than a
#: quotation. "above 100 GPa" is the analyst's threshold, and is a correct
#: sentence when the sources say 120 and 140 — so demanding that 100 appear
#: in a source reports a sound inference as a fabrication. A *precise* figure
#: survives these: "approximately 26.1%" is still quoting 26.1.
_BOUND_QUALIFIERS = re.compile(
    r"(?:\b(?:above|over|under|below|beyond|exceed(?:s|ed|ing)?|surpass(?:es|ed|ing)?|"
    r"top(?:s|ped|ping)|(?:more|less|fewer|greater|higher|lower|larger|smaller) than(?: or equal to)?|"
    r"in excess of|upwards? of|(?:just|f[ae]ll(?:s|ing)?) short of|"
    r"at least|at most|up to|within|nearly|almost|"
    r"around|about|approximately|approx\.|roughly|circa|close to|"
    r"as many as|as much as|as high as|as low as|a maximum of|a minimum of)|"
    r"~|>=|<=|>|<|≥|≤|" + _CHINESE_LIMIT_BEFORE + r")"
    r"(?:\s+(?:the|a|an))?"
    r"(?:\s*(?:[$€£¥₹]|\b(?:US\$|A\$|USD|EUR|GBP|JPY|CNY|RMB|INR)))?"
    r"\s*$",
    re.IGNORECASE,
)


def _ends_with_bound_qualifier(text: str) -> bool:
    """Whether the last words of `text` are one of `_BOUND_QUALIFIERS`.

    Only the end can match, so only the end is searched. The longest of these
    words has 24 characters; searching the whole text for every figure made
    the time grow with the square of its length.
    """
    return _BOUND_QUALIFIERS.search(text.rstrip()[-40:]) is not None


#: The same after a number and its unit. "500 MW or more than 10%" and "500 MW
#: or over 10%" go on with another figure, and "500 MW + 20 MW" is a sum.
_LIMIT_AFTER = re.compile(
    r"(?<![\s\d])\+(?![\w/−-]|\s*\d)|\s*(?:" + _CHINESE_LIMIT_AFTER + r"|"
    r"\(?or\s+(?:(?:more|less|fewer|greater|higher|lower|better)\b(?!\s+than\b)|so\b|"
    r"(?:above|below|over|under)\b(?!\s+(?:[$€£¥₹]\s*)?\d))|"
    r"and\s+(?:above|over|up|more|higher|below|under|lower|less)\s*(?=[.,;:)|]|$))",
    re.IGNORECASE,
)


def _stated_as_limit(text: str, start: int, end: int) -> bool:
    """Whether the figure at `text[start:end]`, with its unit, is a limit or an estimate.

    Findings and sources both use this, so they follow the same rule. After the
    figure, too, only a short piece of the text is searched.
    """
    return _ends_with_bound_qualifier(text[:start]) or _LIMIT_AFTER.match(text, end, end + 40) is not None


#: A claim is shown whole up to this length. Of a longer one, the page gets the
#: beginning and the words around each missing figure that stands behind the cut.
_SHOWN_CLAIM_CHARS = 1000
_SHOWN_CONTEXT_CHARS = 80


def _shown_claim(claim: str, missing: list[tuple[int, int]]) -> str:
    """`claim` as the page shows it, with "…" wherever something is left out."""
    if len(claim) <= _SHOWN_CLAIM_CHARS:
        return claim

    def cut(start: int, end: int) -> int:
        """The last end of a word between the two, or `end` in text without spaces."""
        spaces = [m.start() for m in re.finditer(r"\s+", claim[start:end + 1])]
        return start + spaces[-1] if spaces else end

    kept = [(0, cut(_SHOWN_CLAIM_CHARS - _SHOWN_CONTEXT_CHARS, _SHOWN_CLAIM_CHARS))]
    for start, end in sorted(missing):
        if end <= kept[-1][1]:
            continue
        space = re.search(r"\s", claim[max(0, start - _SHOWN_CONTEXT_CHARS):start])
        first = max(0, start - _SHOWN_CONTEXT_CHARS) + (space.end() if space else 0)
        last = len(claim) if len(claim) - end <= _SHOWN_CONTEXT_CHARS else cut(end, end + _SHOWN_CONTEXT_CHARS)
        if first <= kept[-1][1]:
            kept[-1] = (kept[-1][0], last)
        else:
            kept.append((first, last))
    shown = "… ".join(claim[start:end].rstrip() for start, end in kept)
    return shown if kept[-1][1] == len(claim) else shown + "…"


def _as_written(claim: str, span: tuple[int, int]) -> str:
    """A figure as it stands in the claim, without the punctuation after it."""
    start, end = span
    written = claim[start:end].rstrip(" \t\r\n.,;:")
    if written.count(")") > written.count("("):
        # "(5 ± 0.2) MPa" is read from its number on; "5 foo)" only ends a remark.
        written = f"({written}" if _UNCERTAINTY_SIGN_RE.search(written) else written.replace(")", "")
    return written


def _original_spans(claim: str, text: str, spans: dict[str, tuple[int, int]]) -> dict[str, tuple[int, int]]:
    """Move spans from `_normalize_number_separators(claim)` back to the claim.

    That function takes spaces out of numbers and turns a raised point into a
    full stop, and changes nothing else.
    """
    if text == claim:
        return spans
    at, position = [], 0
    for char in text:
        while claim[position] != char and not (char == "." and claim[position] == "·"):
            position += 1
        at.append(position)
        position += 1
    return {figure: (at[start], at[end - 1] + 1) for figure, (start, end) in spans.items()}


@dataclass(frozen=True)
class ClaimCheck:
    """One finding's grounding result."""

    finding_id: str
    claim: str
    source_ids: tuple[str, ...] = ()
    #: Figures stated in the claim and found in at least one cited source.
    grounded: tuple[str, ...] = ()
    #: Figures stated in the claim and absent from every cited source,
    #: recorded only when at least one cited source can prove absence.
    ungrounded: tuple[str, ...] = ()
    #: Why no verdict was possible, when there is none.
    unverifiable_reason: str | None = None
    #: Where each figure above stands in the claim. The names above are the
    #: uniform form used for comparing; a reader is shown the claim's own text.
    spans: dict[str, tuple[int, int]] = field(default_factory=dict, compare=False)

    def _written(self, figures: tuple[str, ...]) -> list[str]:
        return [_as_written(self.claim, self.spans[figure]) if figure in self.spans else figure
                for figure in figures]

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
            "claim": _shown_claim(self.claim, [self.spans[f] for f in self.ungrounded if f in self.spans]),
            "source_ids": list(self.source_ids),
        }
        if self.grounded:
            data["grounded_figures"] = self._written(self.grounded)
        if self.ungrounded:
            data["ungrounded_figures"] = self._written(self.ungrounded)
        if self.unverifiable_reason:
            data["unverifiable_reason"] = self.unverifiable_reason
        return data


@dataclass(frozen=True)
class GroundingReport:
    checks: tuple[ClaimCheck, ...] = ()
    #: Findings with a figure absent from every cited source, when at least
    #: one cited source is checkable.
    ungrounded_count: int = 0
    #: Findings carrying a checkable figure that a verdict could be reached on.
    checked_count: int = 0
    #: Findings left undecided: missing source, uncomparable notation, or a
    #: figure absent only from fragments.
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


def _power_of_ten(raw: str) -> str | None:
    """Return a scientific string (`1eN`) for a clear standalone power of ten."""
    if len(raw) > 128:
        return None
    match = _POWER_OF_TEN_RE.fullmatch(raw)
    if not match:
        return None
    sign = match.group("sign")
    sign_clean = re.sub(r"\s+", "", (sign or "").replace("−", "-")).lstrip("+")
    if match.group("minus") is not None:
        # "-10−2" can be a range from -10 to 2 rather than -(10^-2).
        if sign is not None:
            return None
        exp = -int(match.group("minus"))
    elif match.group("sup") is not None:
        exp = int(match.group("sup").translate(_SUPERSCRIPT_EXPONENTS))
    else:
        exp = int(match.group("caret").strip("{}").strip().replace("−", "-").replace("–", "-"))
    return f"{sign_clean}1e{exp}"


def _is_bounded_power(match: re.Match, text: str) -> bool:
    """Whether this is a power of ten stated as a limit or behind `≈`.

    It is a round number even when a negative exponent makes it a decimal.
    """
    return _power_of_ten(match.group("num")) is not None and (
        text[: match.start()].rstrip().endswith("≈")
        or _stated_as_limit(text, match.start(), _read_unit(match, text)[1])
    )


def _normalize_number(raw: str) -> str:
    """'1,250.0' -> '1250'. Thousands separators and trailing zeros are
    formatting, not content, and a claim that writes 26.10% against a source
    that writes 26.1% is quoting the same figure."""
    raw = _DECIMAL_COMMA.sub(r"\1.\2", raw.strip())
    power = _power_of_ten(raw)
    if power is not None:
        cleaned = power
    else:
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


_RANGE_RE = re.compile(
    r"((?:[+\-−]\s*)?(?:\d[\d,]*(?:\.\d*)?|\.\d+))\s*[-–—]\s*(\d[\d,]*(?:\.\d*)?|\.\d+)"
)


def _parse_range(raw: str) -> tuple[str, str] | None:
    match = _RANGE_RE.fullmatch(raw.strip())
    if not match:
        return None
    try:
        lo = _normalize_number(match.group(1))
        hi = _normalize_number(match.group(2))
    except (ValueError, InvalidOperation):
        return None
    return lo, hi


# Match a whole run. Taking just the first three groups of a reference
# like "4 809 811 2010" would turn the volume and pages into a quantity.
_GROUP_SPACE = r"[ \u00a0\u202f\u2009]"
_GROUPED_NUMBER = re.compile(
    r"(?<![.,^@])(?<![^\W" + _CJK_LETTERS + r"])(?<!\d" + _GROUP_SPACE + r")"
    r"(?<![A-Za-z]" + _UNIT_HYPHEN + r")"  # The 6 in "IL-6 200 mg" belongs to the name.
    r"(?P<first>[1-9]\d{0,2})(?P<groups>(?:" + _GROUP_SPACE + r"\d{3})+)"
    r"(?:\.\d+)?(?!\d|[.,]\d|" + _GROUP_SPACE + r"\d)"
)
_PERCENT_AFTER = re.compile(r"[ \t]*%")


def _join_thousands(text: str) -> str:
    """Keep ordinary spaces between plausible separate numbers, e.g. 'Table 3 600 mm'."""
    def join(match: re.Match[str]) -> str:
        groups = match.group("groups")
        if " " in groups:
            before = text[max(0, match.start() - 24):match.start()]
            ambiguous = len(match.group("first")) == 3 and not any(
                group.startswith("0") for group in groups.split()
            )
            # "Between" blocks list inference but introduces a quantity here.
            named = _NAMES_A_NUMBER.search(before)
            names_number = named is not None and named.group().rstrip().lower() != "between"
            if ambiguous or names_number or _PERCENT_AFTER.match(text, match.end()):
                return match.group()
        return "".join(match.group().split())

    return _GROUPED_NUMBER.sub(join, text)


# Some journals print 26.1% as 26·1%. Do not start inside a formula
# (CuSO4·5H2O) or another number, or join a product such as 3·10⁵.
_RAISED_DECIMAL = re.compile(
    r"(?<![.,^·)\]])(?<![^\W" + _CJK_LETTERS + r"])(\d+)·(?=\d)"
    # Keep 3·10-5 as a product, but allow a range with a decimal upper end (3·10–5·20%).
    r"(?!10(?:\d|[ \t]*\^|[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹]|−\d|[-–]\d+(?!\d|[.·]\d)))"
    r"(?!\d+[.·]\d)"
)


def _normalize_number_separators(text: str) -> str:
    """Read the raised point first so the thousands matcher sees 1 600.5 mg."""
    if "·" in text:
        text = _RAISED_DECIMAL.sub(r"\1.", text)
    return _join_thousands(text)


def checkable_figures(text: str) -> list[tuple[str, str]]:
    """Distinctive (number, unit) pairs stated in `text`, normalised.

    The unit travels with the number because without it "26.1%" matches a
    source saying "26.1 million" and "100 MW" matches "100 kg" — the same
    digits describing unrelated quantities, reported as a verified citation.

    Deliberately conservative: a figure that is not distinctive produces noise
    rather than signal, and a check people learn to ignore is worse than no
    check.
    """
    return _extract_figures(_normalize_number_separators(text or ""))


def _extract_figures(text: str, skip: tuple[tuple[int, int], ...] = ()) -> list[tuple[str, str]]:
    """The figures of `text`, except those that start inside a span of `skip`."""
    return [(number, unit) for number, unit, _span in _read_figures(text, skip)]


def _read_figures(
    text: str, skip: tuple[tuple[int, int], ...] = (),
) -> list[tuple[str, str, tuple[int, int]]]:
    """`_extract_figures()`, each with the place in `text` where it was first read."""
    found: list[tuple[str, str, tuple[int, int]]] = []
    seen: set[str] = set()
    for match in _FIGURE_RE.finditer(text):
        if any(start <= match.start() < end for start, end in skip):
            continue
        raw = match.group("num")
        unit_raw = (match.group("unit") or "").strip()
        unit, end = _read_unit(match, text)
        span = (match.start("num"), end)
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
            bounds = _parse_range(raw)
            if bounds is not None:
                lo, hi = bounds
                has_known_unit = bool(unit) and not unit.startswith(_UNKNOWN_UNIT)
                has_unit = has_known_unit or bool(unit_raw)
                has_decimal = "." in lo or "." in hi
                if not (has_unit or has_decimal or float(hi) >= _LARGE_ENOUGH):
                    continue
                range_number = f"{lo}–{hi}"
                key = f"{range_number}|{unit}"
                if key not in seen:
                    seen.add(key)
                    found.append((range_number, unit, span))
                continue
            found.append((raw, _UNKNOWN_UNIT + "numeric notation", match.span("num")))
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

        # A round number next to a comparative is a bound the analyst chose,
        # not a figure taken from a source. All three flags this screen
        # produced on the first baseline it was run against were of this
        # shape — "more than 10 years", "above 100 GPa" — and all three were
        # sound sentences. A check that reports correct reasoning as
        # fabrication is one people stop reading.
        if ("." not in number and _stated_as_limit(text, match.start(), end)) or _is_bounded_power(match, text):
            continue

        # A recognised base with an unsupported suffix (1 cm², 2 kg/foo) is
        # still a quantity requiring abstention, not a disposable small count.
        has_unit_prefix = bool(unit_raw) or (bool(unit) and not unit.startswith(_UNKNOWN_UNIT))
        distinctive = has_unit_prefix or "." in number or "e" in raw.lower() or abs(value) >= _LARGE_ENOUGH
        key = f"{number}|{unit}"
        if distinctive and key not in seen:
            seen.add(key)
            found.append((number, unit, span))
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


#: Between texts that don't belong together. A search excerpt often stops in the
#: middle of a sentence, and with only a space "lasted 500" and the next title
#: "Cycles of growth" would read as 500 cycles.
_TEXT_BREAK = " | "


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
    # The unknown-unit and bound checks read this text directly, even for
    # numbers the extractor discards. Give them the same digits as the claim.
    return _normalize_number_separators(_TEXT_BREAK.join(parts))


def _render(number: str, unit: str) -> str:
    """A figure's uniform form as one text. The unit is part of the claim, so
    26.1 and 26.1% are two figures. A reader is shown `_as_written()` instead."""
    return f"{number}{unit}" if unit in {"%", ""} else f"{number} {unit}"


#: Exact power-of-ten unit scales, grouped by physical quantity. Used only by
#: `_supported()` to move a source figure into the report's unit before exact
#: comparison; pairs outside this table are never guessed from prefixes.
_UNIT_SCALES: dict[str, tuple[str, int]] = {
    unit: (quantity, exponent)
    for quantity, scales in (
        ("amount", (("million", 6), ("billion", 9), ("trillion", 12))),
        ("power", (("milliwatt", -3), ("kw", 3), ("mw", 6), ("gw", 9))),
        ("peak_power", (("kwp", 3), ("mwp", 6), ("gwp", 9))),
        ("energy", (("milliwatt-hour", -3), ("kwh", 3), ("mwh", 6), ("gwh", 9))),
        ("voltage", (("mv", -3), ("v", 0))),
        ("pressure", (("millipascal", -3), ("kpa", 3), ("mpa", 6), ("gpa", 9))),
        ("frequency", (("millihertz", -3), ("hz", 0), ("khz", 3), ("mhz", 6), ("ghz", 9))),
        ("length", (("nm", -9), ("µm", -6), ("mm", -3), ("cm", -2), ("km", 3))),
        ("mass", (("µg", -6), ("mg", -3), ("kg", 3))),
        ("concentration", (("nmol/l", -9), ("µmol/l", -6), ("mmol/l", -3))),
        ("current_density", (("µa/cm^2", -6), ("ma/cm^2", -3), ("a/cm^2", 0))),
    )
    for unit, exponent in scales
}


def _scale_decimal(raw: str, shift: int) -> str | None:
    """Shift a decimal string by 10**shift using Decimal, never float."""
    from decimal import localcontext

    try:
        with localcontext() as context:
            context.prec = max(28, len(raw) + abs(shift) + 2)
            value = Decimal(raw)
            if not value.is_finite():
                return None
            return format(value.scaleb(shift), "f")
    except (InvalidOperation, ValueError):
        return None


def _convert_source_figure(source_number: str, source_unit: str, target_unit: str) -> str | None:
    """Move `source_number` from `source_unit` to `target_unit` when both share a scale group."""
    src = _UNIT_SCALES.get(source_unit)
    dst = _UNIT_SCALES.get(target_unit)
    if src is None or dst is None or src[0] != dst[0]:
        return None
    shift = src[1] - dst[1]
    if "–" in source_number:
        lo, hi = source_number.split("–", 1)
        scaled_lo = _scale_decimal(lo, shift)
        scaled_hi = _scale_decimal(hi, shift)
        return f"{scaled_lo}–{scaled_hi}" if scaled_lo is not None and scaled_hi is not None else None
    return _scale_decimal(source_number, shift)


def _same_numeric_value(claim: str, source: str) -> bool:
    """Accept exact values or explicit decimal precision, never digit prefixes.

    Truncation and ordinary half-up rounding are both tolerated because this
    advisory screen prioritizes avoiding accusations over stylistic rounding.
    A 26.15 -> 26.1 quotation survives; 100 -> 10 does not. No arbitrary
    relative tolerance or implicit unit conversion can hide an order of magnitude.
    The one explicit exception is `_UNIT_SCALES`, which `_supported()` applies
    beforehand to shift exact power-of-ten units within the same quantity.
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


def _same_figure_value(claim: str, source: str) -> bool:
    """Compare single figures or a–b ranges using `_same_numeric_value()`."""
    claim_is_range = "–" in claim
    source_is_range = "–" in source
    if claim_is_range or source_is_range:
        if not (claim_is_range and source_is_range):
            return False
        c_lo, c_hi = claim.split("–", 1)
        s_lo, s_hi = source.split("–", 1)
        return _same_numeric_value(c_lo, s_lo) and _same_numeric_value(c_hi, s_hi)
    return _same_numeric_value(claim, source)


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
        candidate = source_number
        if source_unit and unit and source_unit != unit:
            candidate = _convert_source_figure(source_number, source_unit, unit)
            if candidate is None:
                continue
        if _same_figure_value(number, candidate):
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
                bounds = _parse_range(match.group(1))
                if bounds is None:
                    continue
                observed = f"{bounds[0]}–{bounds[1]}"
            if _same_figure_value(number, observed):
                return True
    return False


def _stated_with_unknown_unit(number: str, haystack: str) -> bool:
    """Whether a cited source states this value with a unit the screen cannot read.

    Reads every figure in the source, not only the ones `checkable_figures()`
    keeps. That function drops small numbers without a recognised unit because
    they are noise as claims, but here the claim has already named the value:
    "4 C", left by an abstract that lost its degree sign, is a reason not to
    report a claim of "4 °C" as absent from its source.
    """
    for match in _FIGURE_RE.finditer(haystack):
        if not _figure_unit(match, haystack).startswith(_UNKNOWN_UNIT):
            continue
        try:
            observed = _normalize_number(match.group("num"))
        except (ValueError, InvalidOperation):
            continue
        if _same_numeric_value(number, observed):
            return True
    return False


def _stated_as_bounded_power(number: str, haystack: str) -> bool:
    """Whether a cited source states this value as a bounded power of ten.

    `checkable_figures()` leaves out "~10^-2 S/cm" as a round number. That is no
    reason to report a claim of "10⁻² S/cm" as absent from its source.
    """
    return any(
        _is_bounded_power(match, haystack)
        and _same_numeric_value(number, _normalize_number(match.group("num")))
        for match in _FIGURE_RE.finditer(haystack)
    )


_LIST_NUMBER = r"(?:(?:\d{1,3}(?:,\d{3}){1,5}|\d{1,18})(?:\.\d{1,18})?|\.\d{1,18})"
_LIST_SPACE = r"(?:[ \t]+|[ \t]*\r?\n[ \t]*)"
#: "97 and 95%", "5, 10, and 15 wt%": a short list of plain numbers, up to its
#: last one. It doesn't begin inside a longer number, a range or a power of ten, nor
#: right after one ("5–10, 20 and 25%").
_NUMBER_LIST = re.compile(
    rf"(?<![\w.,^±+*/×#$€£¥₹\-−–—])(?<!\d,\s)"
    rf"(?P<earlier>{_LIST_NUMBER}(?:(?:,{_LIST_SPACE}{_LIST_NUMBER}){{1,8}},?)?)"
    rf"{_LIST_SPACE}(?:and|or){_LIST_SPACE}(?P<last>{_LIST_NUMBER})",
    re.IGNORECASE,
)
#: Before a list, a word whose number is a name ("Table 2", "phase 3", "refs 3,
#: 4"), or one that makes the list a range ("between 5 and 10 µm").
_NAMES_A_NUMBER = re.compile(
    r"\b(?:(?:tab(?:le)?|fig(?:ure)?|scheme|chart|box|eq(?:uation)?|ref(?:erence)?|citation|claim|note"
    r"|sec(?:tion)?|chapter|appendix|part|page|pp?|line|row|col(?:umn)?|item|no|number|step|phase|stage"
    r"|tier|level|layer|grade|class|type|version|group|cohort|arm|trial|study|experiment|example|run"
    r"|model|sample|batch|set|day|week|month|year)s?|trl|between)\.?[\s-]\s*$",
    re.IGNORECASE,
)


def _source_figures(text: str) -> list[tuple[str, str]]:
    """`checkable_figures()` of a source, where a unit written once counts for a whole list.

    "Reached 97 and 95%" states 97% too. This is for sources only: in a finding
    a wrong guess would become a false accusation. A source's "with 3 and 14%"
    gives 3%, which can make a finding of 3% look supported. That does less harm.
    """
    text = _normalize_number_separators(text)
    figures = _extract_figures(text)
    for listed in _NUMBER_LIST.finditer(text):
        last = _FIGURE_RE.match(text, listed.start("last"))
        # The last number may go on: "5 and 10–15%", "5 and 10^6 cycles".
        if (
            last is None
            or last.group("num") != listed.group("last")
            or _UNCERTAINTY_SIGN_RE.search(last.group())
        ):
            continue
        unit = _figure_unit(last, text)
        before = text[max(0, listed.start() - 24): listed.start()]
        if not unit or unit.startswith(_UNKNOWN_UNIT) or _NAMES_A_NUMBER.search(before):
            continue
        for raw in re.findall(_LIST_NUMBER, listed.group("earlier")):
            number = _normalize_number(raw)
            is_year = "." not in number and 1900 <= int(number) <= 2100
            if not is_year and (number, unit) not in figures:
                figures.append((number, unit))
    return figures


_RANGE_START = r"(?<![^\W" + _CJK_LETTERS + r"])(?<![.,^±+*/×#\-−–—])"
_RANGE_NUMBER = r"[+\-−]?" + _LIST_NUMBER
_RANGE_LOW = rf"(?P<low>{_RANGE_NUMBER})(?:[ \t]*(?P<low_unit>{_FIGURE_UNIT}))?"
_RANGE_HIGH = rf"(?:[$€£¥₹][ \t]*)?(?P<high>{_RANGE_NUMBER})"
#: "150 to 250 °C", "150 °C to 250 °C", "150~250 °C", "150至250 °C" and
#: "between 150 and 250 °C". "And" needs "between": "97 and 95%" is a list.
_WORD_RANGES = (
    re.compile(rf"{_RANGE_START}{_RANGE_LOW}(?:{_LIST_SPACE}to{_LIST_SPACE}|[ \t]*[~～〜至到][ \t]*){_RANGE_HIGH}",
               re.IGNORECASE),
    re.compile(rf"\bbetween{_LIST_SPACE}(?:[$€£¥₹][ \t]*)?{_RANGE_LOW}{_LIST_SPACE}and{_LIST_SPACE}{_RANGE_HIGH}",
               re.IGNORECASE),
)

_OPENS_A_RANGE = re.compile(r"(?:\b(?:from|between|range of|USD|EUR|GBP|JPY|CNY|RMB|INR)|[$€£¥₹])\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class _WordRange:
    low: str
    high: str
    unit: str
    span: tuple[int, int]

    @property
    def figure(self) -> tuple[str, str]:
        """The range as `_extract_figures()` gives one written with a dash."""
        return f"{self.low}–{self.high}", self.unit

    @property
    def ends(self) -> tuple[tuple[str, str], tuple[str, str]]:
        return (self.low, self.unit), (self.high, self.unit)


def _word_ranges(text: str, unknown_units: bool = False) -> list[_WordRange]:
    """Ranges written without a dash, in text with normalised separators.

    One with an unknown unit is left out unless `unknown_units` asks for it.

    `_extract_figures()` reads their two ends as separate figures and drops a
    small lower end, because its unit stands only after the upper one.
    """
    ranges = []
    for match in (found for pattern in _WORD_RANGES for found in pattern.finditer(text)):
        before = text[max(0, match.start("low") - 24): match.start("low")]
        named = _NAMES_A_NUMBER.search(before)
        if named is not None and named.group().rstrip().lower() != "between":
            continue
        if before.rstrip().endswith(tuple("±×*/^-−–—")):
            continue
        # The upper end may go on: "5 to 10–15%", "5 to 10^6 cycles".
        last = _FIGURE_RE.match(text, match.start("high"))
        if (
            last is None
            or last.group("num").rstrip(".,") != match.group("high")
            or _UNCERTAINTY_SIGN_RE.search(last.group())
        ):
            continue
        unit = _figure_unit(last, text)
        low_unit = match.group("low_unit")
        if (unit.startswith(_UNKNOWN_UNIT) and not unknown_units) or (
            low_unit and _normalize_unit(low_unit) != unit
        ):
            continue
        # "500 MW in 2020 to 4,500 MW": a year, unless "from" or "between" opens
        # the range. "$2000 to $4500" and "2000~4500 MW" can't be read that way.
        joined_by_to = text[match.end("low"): match.start("high")].lstrip().lower().startswith("to")
        if (joined_by_to and re.fullmatch(r"(?:19|20)\d{2}", match.group("low"))
                and not _OPENS_A_RANGE.search(before)):
            continue
        low, high = _normalize_number(match.group("low")), _normalize_number(match.group("high"))
        if Decimal(low) >= Decimal(high):
            continue
        if not unit and "." not in low + high and (
            Decimal(high) < _LARGE_ENOUGH or 1900 <= Decimal(low) < Decimal(high) <= 2100
        ):
            continue
        ranges.append(_WordRange(low, high, unit, (match.start("low"), last.end())))
    return ranges


def _stated_as_bounded_figure(number: str, unit: str, haystack: str) -> bool:
    """Whether a cited source states this round value in the same or a convertible unit as a limit.

    `checkable_figures()` leaves out round numbers after words such as "up to",
    "over" or "at least" so an analyst's threshold is not demanded of a source.
    When the source itself states the figure that way, it is neither support
    for an unqualified figure nor proof that the figure is absent.
    """
    for match in _FIGURE_RE.finditer(haystack):
        source_unit, end = _read_unit(match, haystack)
        if source_unit.startswith(_UNKNOWN_UNIT):
            continue
        try:
            observed = _normalize_number(match.group("num"))
        except (ValueError, InvalidOperation):
            continue
        # Check for a decimal point on the source text as written, before unit
        # conversion turns an integer like "500 mV" into "0.5 V".
        if "." in observed or not _stated_as_limit(haystack, match.start(), end):
            continue
        candidate: str | None = observed
        if source_unit != unit:
            candidate = _convert_source_figure(observed, source_unit, unit)
            if candidate is None:
                continue
        if _same_numeric_value(number, candidate):
            return True
    return False


def _figure_number(match: re.Match) -> str:
    """The number of a figure as `_read_figures()` gives it: a value, a range or the raw notation."""
    raw = match.group("num")
    try:
        return _normalize_number(raw)
    except (ValueError, InvalidOperation):
        bounds = _parse_range(raw)
        return raw if bounds is None else f"{bounds[0]}–{bounds[1]}"


#: An ordinary word, also a hyphenated one, that isn't part of a longer notation
#: ("cycles/foo"). Chinese and Japanese don't separate words, so a run of their
#: characters isn't one.
_ORDINARY_WORD = (
    r"[^\W\d_" + _CJK_LETTERS + r"]+(?:" + _UNIT_HYPHEN + r"[^\W\d_" + _CJK_LETTERS + r"]+)*"
    r"(?![\w°℃%/^*·⁺⁻−]|" + _UNIT_HYPHEN + r")"
)
_WORD_AFTER_NUMBER = re.compile(rf"\s*(?P<word>{_ORDINARY_WORD})")
_MIN_WORD_LETTERS = 4
#: Words that only begin a unit. The word after them has to be the same too.
_BEGINS_A_UNIT = {"square", "cubic", "metric", "short", "long"}
#: The rest of a unit written in words: "pounds per square inch" aren't pounds,
#: and "degrees C" aren't "degrees F".
_PER = re.compile(r"\s+per(?=\s)", re.IGNORECASE)
_DEGREE_SCALE = re.compile(r"(?<=degree|egrees)\s+(C|F|K|Celsius|Fahrenheit|Kelvin)\b", re.IGNORECASE)
#: "mmol g-1" and "mmol / g": the word is only the first part of a unit.
_UNIT_GOES_ON = re.compile(
    r"\s*[·/*×]|\s+[A-Za-zµμΩ]+(?:\^[-+−]?\d|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]|[-+−]\d(?!\d))"
)
#: How many words of "80,000 production hours or more" may stand before the limit.
_WORDS_BEFORE_LIMIT = 3


def _fold_word(word: str) -> str:
    """Ignore case, but keep a short word's first m: "mbar" isn't "Mbar"."""
    folded = word.casefold()
    return word[0] + folded[1:] if len(word) <= 5 and folded[0] == "m" else folded


def _words_after_number(match: re.Match, text: str) -> tuple[tuple[str, ...], int] | None:
    """The word after a figure without a known unit, and where it ends in `text`.

    More than one when the first only begins a unit or a "per" goes on with it.
    None when there is no ordinary word there, or when it belongs to a longer
    notation or to the next sentence.
    """
    if match.group("unit") or match.group("num").endswith((".", ",")):
        return None
    words: list[str] = []
    end = match.end()
    while True:
        found = _WORD_AFTER_NUMBER.match(text, end)
        if found is None or (not words and sum(map(str.isalpha, found.group("word"))) < _MIN_WORD_LETTERS):
            return None
        words.append(_fold_word(found.group("word")))
        end = found.end()
        if words[-1] in _BEGINS_A_UNIT:
            continue
        scale = _DEGREE_SCALE.match(text, end)
        if scale:
            words.append(scale.group(1)[0].upper())
            end = scale.end()
        per = _PER.match(text, end)
        if per is None:
            break
        words.append("per")
        end = per.end()
    return None if _UNIT_GOES_ON.match(text, end) else (tuple(words), end)


@dataclass(frozen=True)
class _WordFigure:
    """A figure whose unit the screen doesn't know, with the word after its number."""

    #: As `_read_figures()` gives it.
    figure: tuple[str, str]
    #: The value, or the two ends of a range.
    value: tuple[Decimal, ...] | None
    words: tuple[str, ...] | None
    is_limit: bool

    def states_the_same_as(self, other: _WordFigure) -> bool:
        return None not in (self.value, self.words) and (self.value, self.words) == (other.value, other.words)


def _word_figures(text: str) -> list[_WordFigure]:
    """Every figure of `text` with an unknown unit, repeated ones too.

    "300,000 cubic metres and 300,000 cubic feet" are one figure to
    `_read_figures()`, which knows only "cubic".
    """
    ranges = {stated.span[1]: stated for stated in _word_ranges(text, unknown_units=True)}
    figures = []
    for match in _FIGURE_RE.finditer(text):
        unit, _end = _read_unit(match, text)
        if not unit.startswith(_UNKNOWN_UNIT):
            continue
        number = _figure_number(match)
        # "1,000 to 5,000 production hours" is a range, not the figure 5,000.
        word_range = ranges.get(match.end())
        stated, start = (word_range.figure[0], word_range.span[0]) if word_range else (number, match.start())
        try:
            value = tuple(Decimal(part) for part in stated.split("–"))
        except InvalidOperation:
            value = None
        words, is_limit = None, False
        found = _words_after_number(match, text)
        if found is not None:
            words, end = found
            is_limit = _stated_as_limit(text, start, end)
            for _ in range(_WORDS_BEFORE_LIMIT):
                following = _WORD_AFTER_NUMBER.match(text, end)
                if is_limit or following is None:
                    break
                end = following.end()
                is_limit = _stated_as_limit(text, start, end)
        figures.append(_WordFigure((number, unit), value, words, is_limit))
    return figures


def _find_by_word(
    figure: tuple[str, str], claimed: list[_WordFigure], stated: list[_WordFigure],
) -> str | None:
    """Whether the sources have this figure of the claim with the same word after it.

    "found", or "limit" when they give it only as a limit or an estimate. None
    when the screen can't tell. A figure the claim repeats needs every one of them.
    """
    result = None
    for own in (c for c in claimed if c.figure == figure):
        same = [s for s in stated if own.states_the_same_as(s)]
        if not same:
            return None
        if all(s.is_limit for s in same):
            result = "limit"
        elif result is None:
            result = "found"
    return result


def _only_unit_unread(number: str, unit: str, haystack: str) -> bool:
    """Whether the sources state this number, and only a unit can't be read.

    That is the claim's own unit or, when the claim's is known, the source's.
    """
    claim_unread = unit.startswith(_UNKNOWN_UNIT)

    def same(observed: str) -> bool:
        return "".join(number.split()) == "".join(observed.split()) or _same_figure_value(number, observed)

    return any(
        (claim_unread or _figure_unit(match, haystack).startswith(_UNKNOWN_UNIT)) and same(_figure_number(match))
        for match in _FIGURE_RE.finditer(haystack)
    ) or any(
        (claim_unread or stated.unit.startswith(_UNKNOWN_UNIT)) and same(stated.figure[0])
        for stated in _word_ranges(haystack, unknown_units=True)
    ) or _stated_as_bounded_power(number, haystack)


def _c_unit_collision(number: str, unit: str, present: list[tuple[str, str]],
                      haystack: str) -> bool:
    """Whether a C-rate or a temperature claim meets a source it can't be judged by.

    A C-rate and a temperature are never the same figure, but the same value
    under the other one, or a rate written as "C/2", is no proof of absence:
    the screen may have read the letter wrongly, or can't convert the form. Nor
    is a rate with a Chinese character right after the "C", as in "0.5C倍率":
    the number is read, but the unit runs into the next word and stays unknown.
    """
    if unit == _C_RATE and (
        _C_FRACTION_RATE.search(haystack)
        or re.search(rf"(?<![\w.]){re.escape(number)}\s*C(?!\w)", haystack, re.ASCII)
    ):
        return True
    other = {_C_RATE: "°c", "°c": _C_RATE}.get(unit)
    return other is not None and any(
        source_unit == other and _same_figure_value(number, source_number)
        for source_number, source_unit in present
    )


def _year_rate_collision(number: str, unit: str, present: list[tuple[str, str]]) -> bool:
    """Whether `unit` and a source unit differ only by a trailing `/yr`."""
    if not unit or unit.startswith(_UNKNOWN_UNIT):
        return False
    for source_number, source_unit in present:
        if not source_unit or source_unit.startswith(_UNKNOWN_UNIT):
            continue
        if unit.endswith("/yr") and "/" not in source_unit:
            rate, bare = unit, source_unit
        elif source_unit.endswith("/yr") and "/" not in unit:
            rate, bare = source_unit, unit
        else:
            continue
        base = rate[:-3]
        # Preserve case distinction for single-letter prefixes (e.g., M/yr vs m).
        matches = (base == bare) if len(base) == 1 else (base.lower() == bare)
        if matches and _same_figure_value(number, source_number):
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


_CLAUSE_SPLIT_RE = re.compile(r"[;()\[\]{}]|(?<!\d),|,(?!\d)")
_NAMED_SOURCE_RE = re.compile(r"\b[APM]\d{1,2}\b")


def _named_source_ids(claim: str, span: tuple[int, int]) -> list[str]:
    """Source ids (`A1`, `P2`, `M12`) named in the same clause of `claim` as `span`."""
    start, end = span
    left = max((m.end() for m in _CLAUSE_SPLIT_RE.finditer(claim, 0, start)), default=0)
    right_match = _CLAUSE_SPLIT_RE.search(claim, end)
    right = right_match.start() if right_match else len(claim)
    return _NAMED_SOURCE_RE.findall(claim[left:right])


def _supported_by_named_source(
    number: str,
    unit: str,
    claim: str,
    span: tuple[int, int] | None,
    cited_ids: tuple[str, ...],
    by_id: dict[str, Any],
    cache: dict[str, tuple[list[tuple[str, str]], str]],
) -> bool:
    """Whether a source named in the same clause as `span` states `(number, unit)`."""
    if span is None:
        return False
    for sid in _named_source_ids(claim, span):
        if sid in cited_ids or sid not in by_id:
            continue
        if sid not in cache:
            text = _source_text(by_id[sid])
            figures = _source_figures(text)
            for stated in _word_ranges(text):
                figures.extend((stated.figure, *stated.ends))
            cache[sid] = (figures, text)
        present_figures, text = cache[sid]
        if _supported(number, unit, present_figures, text):
            return True
    return False


def _check_report(report: Any, sources: Any = None) -> GroundingReport:
    pool = list(sources if sources is not None else getattr(report, "sources", None) or [])
    by_id = {str(getattr(s, "source_id", "")): s for s in pool}

    checks: list[ClaimCheck] = []
    ungrounded = checked = unverifiable = duplicates_collapsed = 0
    seen_claims: set[tuple[str, tuple[str, ...]]] = set()

    for finding in getattr(report, "findings", None) or []:
        claim = str(getattr(finding, "claim", "") or "")
        cited_ids = tuple(getattr(finding, "source_ids", None) or ())
        claim_text = _normalize_number_separators(claim)
        read = _read_figures(claim_text)
        figures = [(number, unit) for number, unit, _span in read]
        word_ranges = _word_ranges(claim_text)

        if not figures and not word_ranges:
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

        places = {_render(number, unit): span for number, unit, span in reversed(read)}
        for stated in word_ranges:
            # Its lower end has no unit of its own, so the whole range is shown for it.
            for number, unit in (stated.figure, *stated.ends):
                places.setdefault(_render(number, unit), stated.span)
        spans = _original_spans(claim, claim_text, places)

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

        haystack = _TEXT_BREAK.join(_source_text(s) for s in cited)
        present = _source_figures(haystack)
        for stated in _word_ranges(haystack):
            present.extend((stated.figure, *stated.ends))
        # Something unreadable in a text leaves open whether a figure is missing
        # from it. An excerpt can't show that a figure is missing anyway, so its
        # "25 pages" or "5–10 USD" must not excuse one the other sources lack.
        full_text = _TEXT_BREAK.join(_source_text(s) for s in checkable)
        full_figures = _source_figures(full_text)
        # A range found as a whole needs no look at its two ends. Of any other,
        # the ends are figures like the rest. One that `figures` leaves out, such
        # as the 110 in "110 to 250 °C", can't be compared when it isn't found.
        found_ranges = [stated for stated in word_ranges if _supported(*stated.figure, present, haystack)]
        if found_ranges:
            figures = _extract_figures(claim_text, tuple(stated.span for stated in found_ranges))
        left_out = [
            end for stated in word_ranges if stated not in found_ranges for end in stated.ends
            if end not in figures and (end[0], "") not in figures
        ]
        readable = [(number, unit) for number, unit in figures if not unit.startswith(_UNKNOWN_UNIT)]
        unreadable = [(number, unit) for number, unit in figures if unit.startswith(_UNKNOWN_UNIT)]

        hit = [_render(*stated.figure) for stated in found_ranges]
        missing, not_comparable, bounded_in_source = [], [], []
        named_cache: dict[str, tuple[list[tuple[str, str]], str]] = {}
        for number, unit in left_out:
            if _supported(number, unit, present, haystack):
                hit.append(_render(number, unit))
            else:
                not_comparable.append((number, unit))
        if unreadable:
            # The screen doesn't know "production hours". The same number with
            # the same word after it in a source is the same figure anyway.
            claimed, stated_words = _word_figures(claim_text), _word_figures(haystack)
            by_word = {figure: _find_by_word(figure, claimed, stated_words) for figure in unreadable}
            hit.extend(_render(*figure) for figure in unreadable if by_word[figure] == "found")
            bounded_in_source.extend(_render(*figure) for figure in unreadable if by_word[figure] == "limit")
            unreadable = [figure for figure in unreadable if by_word[figure] is None]
        for number, unit in readable:
            if _supported(number, unit, present, haystack):
                hit.append(_render(number, unit))
            elif "–" not in number and _stated_as_bounded_figure(number, unit, haystack):
                bounded_in_source.append(_render(number, unit))
            elif "–" in number or any(
                "–" in source_number or source_unit == _UNKNOWN_UNIT + "numeric notation"
                for source_number, source_unit in full_figures
            ) or _stated_with_unknown_unit(number, full_text) or _stated_as_bounded_power(
                number, haystack) or _c_unit_collision(
                number, unit, full_figures, full_text
            ) or _year_rate_collision(number, unit, full_figures):
                not_comparable.append((number, unit))
            elif "–" not in number and _supported_by_named_source(
                number, unit, claim, spans.get(_render(number, unit)), cited_ids, by_id, named_cache
            ):
                hit.append(_render(number, unit))
            else:
                missing.append((number, unit))

        if not checkable:
            open_figures = [*unreadable, *not_comparable, *missing]
            if not all(_only_unit_unread(number, unit, haystack) for number, unit in open_figures):
                checks.append(ClaimCheck(
                    finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                    source_ids=cited_ids, grounded=tuple(hit), spans=spans,
                    unverifiable_reason=(
                        "every cited source carries only a search snippet, which is "
                        "a fragment — a figure missing from it is not evidence the "
                        "source lacks it"
                    ),
                ))
                unverifiable += 1
                continue
            # The excerpts have every number, so none is missing. Name the
            # figures whose unit, here or in the excerpt, can't be read.
            unreadable, not_comparable, missing = open_figures, [], []

        if missing:
            checks.append(ClaimCheck(
                finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                source_ids=cited_ids, grounded=tuple(hit), ungrounded=tuple(_render(*figure) for figure in missing), spans=spans,
            ))
            checked += 1
            ungrounded += 1
            continue

        if unreadable or not_comparable or bounded_in_source:
            # An unknown unit cannot earn a false accusation, nor a pass unless
            # a source has the same word after the same number. Keep
            # this outside the checked denominator, visible in the audit.
            if unreadable:
                bad_figures = dict.fromkeys(
                    _as_written(claim, spans[_render(number, unit)]) for number, unit in unreadable
                )
                reason = (
                    "unrecognised numeric or unit notation prevents numeric comparison: "
                    + ", ".join(bad_figures)
                )
            elif not_comparable:
                reason = "unrecognised numeric or unit notation prevents numeric comparison"
            else:
                reason = (
                    "the cited source gives this figure only as a limit or an estimate "
                    "(“up to”, “over”, “about”): " + ", ".join(_as_written(claim, spans[figure]) for figure in bounded_in_source)
                )
            checks.append(ClaimCheck(
                finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
                source_ids=cited_ids, grounded=tuple(hit), unverifiable_reason=reason,
                spans=spans,
            ))
            unverifiable += 1
            continue

        checks.append(ClaimCheck(
            finding_id=str(getattr(finding, "finding_id", "")), claim=claim,
            source_ids=cited_ids, grounded=tuple(hit), spans=spans,
        ))
        checked += 1

    return GroundingReport(
        checks=tuple(checks),
        ungrounded_count=ungrounded,
        checked_count=checked,
        unverifiable_count=unverifiable,
        duplicates_collapsed=duplicates_collapsed,
    )
