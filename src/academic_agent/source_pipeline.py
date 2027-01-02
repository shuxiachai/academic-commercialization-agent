"""Deterministic source retrieval and validation before LLM analysis."""

import html
import json
import os
import re
import sys
import time
import unicodedata
import warnings
from collections import Counter
from datetime import date, datetime, UTC
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any, Literal
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from urllib.error import URLError
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from pydantic import (
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
)

from academic_agent.evidence import (
    EvidenceSource, _WEIGHT_PROFILES, canonicalize_url, check_public_url,
)
from academic_agent.market_selection import (
    MARKET_SOURCES_PER_ISSUER,
    MARKET_SOURCES_PER_SITE,
    issuer_mates,
    item_of,
    prefer,
    same_story,
    site_of,
)
from academic_agent.page_dates import page_publication_date, should_date
from academic_agent.patent_applicants import (
    NOT_ASKED, google_patents_url, is_refusal, patent_page_facts, unread_patent_pages,
)
from academic_agent.patent_family import publication_number, same_invention
from academic_agent.source_title_recovery import recover_official_source_title

from academic_agent.source_clients import (  # noqa: F401  (re-exported below)
    s2_wait_turn,
    SourceCollectionError,
    _TOPIC_PREPOSITIONS,
    _topic_core_phrase,
    SerperClient, TavilyClient, default_web_search_client,
    OpenAlexClient, SemanticScholarClient,
    PubMedClient, ArxivClient, LensPatentClient, CrossrefClient,
    # Re-exported for callers and tests that treat source_pipeline as the
    # public surface of the retrieval layer. Not referenced in this module,
    # so an unused-import autofix will delete them unless the noqa stays.
    _PM_MONTH,
    _PATENT_STOPWORDS, _PATENT_MAX_QUERY_WORDS, _patent_keywords,
)

if TYPE_CHECKING:
    from concurrent.futures import Future

    from academic_agent.run_spec import SearchPlan


Domain = Literal["academic", "patent", "market"]

# ── Weight profile detection ──────────────────────────────────────────────────
# Substring markers are matched against the lower-cased English topic.
# Biomedical is checked first (more specific); industrial is the default.
_BIOMEDICAL_MARKERS: tuple[str, ...] = (
    "drug ", "therapy", "vaccine", "clinical trial", "pharmaceutical",
    "diagnostic", "implant", "surgical", "gene editing", "cell therapy",
    "gene therapy", "medical device", "antibody", "in vitro", "in vivo",
    "oncology", "cancer treatment", "immunotherapy", "blood pressure",
    # Keep the full product phrase: bare "ultrasound" also describes industrial
    # cleaning, inspection, extraction, and processing methods.
    "handheld ultrasound",
    # Bioprocess / cellular agriculture — manufacturing maturity is the key gate
    "cultivated meat", "cultured meat", "cell-based meat", "cellular agriculture",
    "tissue engineering", "stem cell", "bioprocessing", "bioreactor scale",
    "fermentation scale", "cell culture scale",
)
# A biomedical scoring profile is wider than a clinical-product question: it
# deliberately includes cultivated meat and generic bioprocessing. Reusing the
# profile itself as the trigger for FDA / trial-registry requirements would
# therefore manufacture warnings for topics where neither source category is
# relevant. These narrower marker sets trade recall for the precision expected
# of every heuristic screen in this project.
_REGULATED_BIOMEDICAL_MARKERS: tuple[str, ...] = (
    "therapy", "vaccine", "clinical trial", "diagnostic", "implant",
    "surgical", "cell therapy", "gene therapy", "medical device",
    "cancer treatment", "immunotherapy", "genetic disease",
    "drug candidate", "drug treatment", "patient treatment",
    # These phrases are intentionally narrower than "clinical", "monitoring",
    # or "ultrasound". Production canaries showed that regulated products
    # reached an industrial score profile and skipped regulator retrieval, while
    # the generic terms also catch non-product workflow and factory topics.
    "blood pressure monitor", "handheld ultrasound",
)
_CLINICAL_REGISTRY_MARKERS: tuple[str, ...] = (
    "therapy", "vaccine", "clinical trial", "cell therapy", "gene therapy",
    "cancer treatment", "immunotherapy", "genetic disease",
    "drug candidate", "drug treatment", "patient treatment",
)
_DISEASE_PATTERN = re.compile(
    r"\b(?:cancers?|tumou?rs?|carcinomas?|melanomas?|lymphomas?|leuka?emias?"
    r"|diabet(?:es|ic)|retinopathy|glaucoma|tuberculosis|pneumonia|sepsis|dementia"
    r"|alzheimer\S*|parkinson\S*|epilep\w+|atrial fibrillation"
    r"|(?:heart|cardiac|kidney|renal|liver|lung|eye|cardiovascular|coronary"
    r"|infectious|neurodegenerative)[ -](?:diseases?|failure))\b"
)
_FINDING_PATTERN = re.compile(r"\b(?:screening|detect(?:ion|ing)|diagnos\w+|imag(?:ing|es?))\b")
_MEDICAL_CONTEXT_PATTERN = re.compile(r"\b(?:medical|clinical|patients?)\b")
_MEDICAL_FINDING_PATTERN = re.compile(r"\b(?:screening|diagnos\w+)\b")
_MEDICAL_IMAGING_PATTERN = re.compile(
    r"\b(?:medical imag(?:ing|es?)|radiology|mammogra\w+|chest x-rays?|retinal imag(?:ing|es?)"
    r"|fundus (?:imag(?:ing|es?)|photogra\w+)|histopatholog\w+|digital pathology)\b"
)
_BROAD_CLINICAL_SCOPE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bfor (?:genetic|rare|chronic|infectious|human) diseases?\b", re.I),
    re.compile(r"\bfor diseases?\b", re.I),
    re.compile(r"\bfor medical applications?\b", re.I),
    re.compile(
        r"\bacross (?:multiple|many|several) (?:diseases?|indications?)\b", re.I
    ),
)
_MATERIAL_MARKERS: tuple[str, ...] = (
    "catalyst", "catalysis", "polymer", "thin film", "nanoparticle",
    "nanomaterial", "graphene", "ceramic ", "composite material",
    "deposition", "crystal structure", "synthesis route",
    "perovskite", "solar cell", "photovoltaic", "semiconductor",
    "electrode", "electrolyte", "superconductor", "alloy", "coating",
    "metamaterial", "2d material", "carbon nanotube",
    # Battery / energy-storage materials — compound stems so generic "battery"
    # in e.g. "battery management system" does not trigger material_science.
    "solid-state batter", "lithium-ion batter", "lithium metal batter",
    "sodium-ion batter", "sodium batter", "all-solid-state",
    "fuel cell", "flow batter", "redox flow",
)
_CLEAN_TECH_MARKERS: tuple[str, ...] = (
    "renewable energy", "wind turbine", "offshore wind", "onshore wind",
    "solar power", "solar-powered", "solar energy",
    "green hydrogen", "hydrogen production", "hydrogen storage",
    "carbon sequestration", "direct air capture",
    "grid storage", "grid-scale storage", "energy storage system",
    "smart grid", "microgrid", "power-to-gas", "electrolysis",
    "geothermal", "tidal energy", "wave energy",
    "electric vehicle charging", "ev charging", "vehicle-to-grid",
)
_SOFTWARE_AI_MARKERS: tuple[str, ...] = (
    "machine learning", "deep learning", "neural network",
    "large language model", "llm ", "generative ai", "foundation model",
    "natural language processing", "nlp ", "computer vision",
    "reinforcement learning", "transformer model",
    "recommendation system", "saas platform", "api platform",
    "software as a service", "cloud platform",
)

# Require an AI program term, not merely AI used in another industry.
_SOFTWARE_AI_PROGRAM_PATTERN = re.compile(
    r"\b(?:ai|artificial intelligence)(?:[- ](?:based|driven|powered|enabled|assisted))?[ -](?:[\w-]+ ){0,3}?"
    r"(?:models?|software|algorithms?|agents?|assistants?|chatbots?|forecasting|prediction)\b"
)


def _is_medical_finding(lowered_topic: str) -> bool:
    """Identify human disease screening, diagnosis or imaging in a lower-cased topic."""
    # Finding words also describe industrial inspections, such as defect
    # detection or catalyst screening. Require a disease or medical context
    # unless the phrase itself identifies medical imaging.
    return bool(
        _MEDICAL_IMAGING_PATTERN.search(lowered_topic)
        or (_DISEASE_PATTERN.search(lowered_topic) and _FINDING_PATTERN.search(lowered_topic))
        or (
            _MEDICAL_CONTEXT_PATTERN.search(lowered_topic)
            and _MEDICAL_FINDING_PATTERN.search(lowered_topic)
        )
    )


def _detect_weight_profile(topic: str) -> str:
    """Return the scoring weight profile name for an English topic string."""
    t = topic.lower()
    if any(m in t for m in _BIOMEDICAL_MARKERS) or _is_medical_finding(t):
        return "biomedical"
    if any(m in t for m in _MATERIAL_MARKERS):
        return "material_science"
    if any(m in t for m in _CLEAN_TECH_MARKERS):
        return "clean_tech"
    if any(m in t for m in _SOFTWARE_AI_MARKERS) or _SOFTWARE_AI_PROGRAM_PATTERN.search(t):
        return "software_ai"
    return "industrial"
SearchFunction = Callable[[str], dict[str, Any]]
UrlChecker = Callable[[str], tuple[bool, str]]
PageDater = Callable[[str, date], tuple[date | None, str]]
# (names, status) or, from the page reader, (names, status, dates, why the page
# was not read, English title); a shorter lookup still names applicants, and
# dates nothing, gives no reason or has no title.
ApplicantLookup = Callable[
    [str],
    "tuple[list[str], str] | tuple[list[str], str, dict[str, date]] | tuple[list[str], str, dict[str, date], str]"
    " | tuple[list[str], str, dict[str, date], str, str]",
]

_DOI_PATTERN = re.compile(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE)
_TAG_PATTERN = re.compile(r"<[^>]+>")
_WORD_PATTERN = re.compile(r"[a-z0-9]+")
_BATTERY_FREE_PATTERN = re.compile(r"\bbattery[\s\-_\u2010-\u2015]+free\b", re.I)
_TOPIC_STOPWORDS = {
    "analysis",
    "application",
    "applications",
    "commercial",
    "commercialization",
    "deployment",
    "research",
    "system",
    "systems",
    "technology",
    "technologies",
    "test",
    "topic",
}
# Prepositions that mark the end of the core noun phrase in a topic string.
# "of" is intentionally excluded: "large-scale manufacturing OF perovskite solar cells"
# — "of" links the activity to the technology, so the technology words must be kept.
_AUTHORITATIVE_RESEARCH_DOMAINS = {
    "iea.org",
    "iaea.org",          # International Atomic Energy Agency (UN)
    "wri.org",
    "weforum.org",       # World Economic Forum
    "oecd.org",          # OECD
    "irena.org",         # International Renewable Energy Agency
}
_REGULATORY_AUTHORITY_DOMAINS = {
    "fda.gov",
    "ema.europa.eu",
    "mhra.gov.uk",
    "tga.gov.au",
    "pmda.go.jp",
}
_CLINICAL_REGISTRY_DOMAINS = {
    "clinicaltrials.gov",
    "clinicaltrialsregister.eu",
    "euclinicaltrials.eu",
    "isrctn.com",
    "anzctr.org.au",
}
# Host identity, not a substring such as "standards.", establishes authority.
# The old substring rule promoted standards.attacker.example and
# iso.org.attacker.example to high credibility. Keep this list deliberately
# narrow: an omitted standards body can still enter through another market
# category, while a false high-authority label misstates provenance.
_STANDARDS_BODY_DOMAINS = {
    "iso.org",
    "iec.ch",
    "ansi.org",
    "astm.org",
    "bsigroup.com",
    "din.de",
    "cencenelec.eu",
    "standards.org.au",
    "standards.ieee.org",
}
_NONPROFIT_RESEARCH_DOMAINS = {
    "carbon180.org",
    "drawdown.org",
    "rmi.org",           # Rocky Mountain Institute
    "energypolicy.columbia.edu",
    # Solar / clean-energy industry associations — publish authoritative market data
    "seia.org",              # Solar Energy Industries Association (US)
    "solarpowereurope.org",  # SolarPower Europe
    "solarenergyuk.net",     # Solar Energy UK
    # Sector bodies that were rejected as unapproved on the 2026-10-18 held-out
    # runs while naming the operators those topics' anchors rely on.
    "world-nuclear.org",              # World Nuclear Association
    "fusionindustryassociation.org",  # Fusion Industry Association
    "dnastoragealliance.org",         # DNA Data Storage Alliance (SNIA)
    "catf.us",                        # Clean Air Task Force
    "ore.catapult.org.uk",            # Offshore Renewable Energy Catapult (UK)
}
_THINK_TANK_DOMAINS = {
    "itif.org",          # Information Technology and Innovation Foundation
    "brookings.edu",     # Brookings Institution
    "rand.org",          # RAND Corporation
    "pewresearch.org",   # Pew Research Center
    "wilsoncenter.org",  # Wilson Center
    "csis.org",          # Center for Strategic and International Studies
    "chathamhouse.org",  # Chatham House
    "piie.com",          # Peterson Institute for International Economics
    "ieefa.org",         # Institute for Energy Economics and Financial Analysis
    "worldnuclearreport.org",  # World Nuclear Industry Status Report (independent)
}
# A tertiary source: it cites the operators and deployment dates it names
# rather than originating them. It was blocked with the social networks from
# the first pipeline, admitted on 2026-10-19 at low credibility and one entry
# per run because it was the only result naming the floating offshore wind
# farms that topic's anchor rests on
# (docs/results-2026-10-19-market-allowlist-sector-sources.md), and taken out
# of the market slots again on 2026-11-13, by the maintainer's decision: it
# then held a market slot in 13 of the 95 runs since 2026-10-01 that listed
# market sources. _collect_domain rejects it there by name;
# _market_source_profile still describes the host, for the reason it records.
_ENCYCLOPEDIA_DOMAINS = {"wikipedia.org"}
_PATENT_HOSTS = {
    "patents.google.com",
    "patentscope.wipo.int",
    "worldwide.espacenet.com",
    "patents.justia.com",      # large US patent full-text database
    "lens.org",                # free open patent aggregator (>120 M records)
}
_OFFICIAL_PATENT_HOSTS = frozenset({
    "patentscope.wipo.int",
    "worldwide.espacenet.com",
})
# www.fda.gov refuses automated requests: from a maintainer's machine every
# address gets a 401 saying so, and the live host gets a 404 for every page,
# real or not.  check_public_url counts 401/403 as reachable but must count
# 404 as a dead link, so _web_source makes this one host's 404 reachable and
# says the address was not confirmed (#1162).  accessdata.fda.gov answers
# the checker normally and stays out of the set.
_HOSTS_REFUSING_WITH_404 = frozenset({"www.fda.gov"})
# Publishers/journal-name fragments known to appear on Beall's predatory list or
# widely flagged by the academic community.  Matched case-insensitively as
# substrings of the publisher field returned by search APIs.  A generic
# "American Journal of" title prefix is deliberately absent: APIs sometimes put
# the venue title in this field, and the prefix alone says nothing about the
# publisher.  It misclassified the official ASPC/Elsevier American Journal of
# Preventive Cardiology in a paid production canary.  Unknown titles now remain
# unclassified instead of receiving a low-confidence label, preserving the
# project's precision-first policy.
_PREDATORY_PUBLISHER_FRAGMENTS: frozenset[str] = frozenset({
    "fringe global",
    "omics publishing",
    "omics international",
    "scientific research publishing",
    "scirp",
    "hindawi",                     # acquired many low-quality journals post-2021
    "science publishing group",
    "international journal of innovation",
    "global journal of",
    "world journal of",
    "european journal of scientific research",
    "ijsrp",
    "iiste",
    "academe research journals",
    "sciencepg",
    "openscience",
    "gavin publishers",
    "lupine publishers",
    "peertechz",
    "crimson publishers",
    "scholars.direct",
    "annex publishers",
    "austin publishing group",
    "symbiosis online publishing",
    "juniper publishers",
    "remedy publications",
    "pulsus group",
    "innovationinfo",
})

# Borderline publishers: flagged for volume/speed issues but operate many
# legitimate peer-reviewed journals — downgrade to "medium" rather than "low".
_BORDERLINE_PUBLISHER_FRAGMENTS: frozenset[str] = frozenset({
    "mdpi",   # some high-quality SCI-indexed titles (Viruses, Molecules, etc.)
})


def _is_predatory_publisher(publisher: str) -> bool:
    """Return True if the publisher name is definitively predatory (→ low tier)."""
    lowered = publisher.lower()
    return any(frag in lowered for frag in _PREDATORY_PUBLISHER_FRAGMENTS)


def _is_borderline_publisher(publisher: str) -> bool:
    """Return True for borderline publishers that warrant medium (not low) tier."""
    lowered = publisher.lower()
    return any(frag in lowered for frag in _BORDERLINE_PUBLISHER_FRAGMENTS)


# General-purpose deposit services: anyone can upload anything, with no
# editorial screening. In 95 saved runs, 15 Zenodo deposits were graded high
# as "journal records", one of them a pseudo-scientific text.
_DEPOSIT_DOI_PREFIXES: dict[str, str] = {
    "10.5281/": "Zenodo",
    "10.6084/": "Figshare",
    "10.17632/": "Mendeley Data",
}
_DEPOSIT_NAME_FRAGMENTS = ("zenodo", "figshare", "mendeley data")
# Preprint servers screen for scope, not quality; none of them peer-reviews.
_PREPRINT_DOI_PREFIXES: dict[str, str] = {
    "10.1101/": "bioRxiv/medRxiv",
    "10.48550/": "arXiv",
    "10.31219/": "OSF Preprints",
    "10.31234/": "PsyArXiv",
    "10.31235/": "SocArXiv",
    "10.36227/": "TechRxiv",
    "10.22541/": "Authorea",
    "10.20944/": "Preprints.org",
    "10.21203/": "Research Square",
    "10.26434/": "ChemRxiv",
    "10.2139/": "SSRN",
}
# The citation count at which the arXiv path already treats a preprint as
# high-impact (see the backfill pass in collect_source_collection).
_UNREVIEWED_IMPACT_CITATIONS = 10
_TIER_RANK = {"low": 0, "medium": 1, "high": 2}


def _unreviewed_kind(
    doi: str, publisher: str, *, work_type: str | None = None,
    source_type: str | None = None,
) -> tuple[str, str] | None:
    """Classify a record as ("deposit"|"preprint", service name), or None.

    The DOI prefix decides first because it is present on every path; the
    OpenAlex work/source types and the Crossref item type cover servers not
    listed above.
    """
    doi = doi.lower()
    for prefix, name in _DEPOSIT_DOI_PREFIXES.items():
        if doi.startswith(prefix):
            return "deposit", name
    if any(fragment in publisher.lower() for fragment in _DEPOSIT_NAME_FRAGMENTS):
        return "deposit", publisher
    if work_type == "dataset":
        return "deposit", publisher or "dataset repository"
    for prefix, name in _PREPRINT_DOI_PREFIXES.items():
        if doi.startswith(prefix):
            return "preprint", name
    if work_type in ("preprint", "posted-content") or source_type == "repository":
        return "preprint", publisher or "preprint server"
    return None


def _grade_unreviewed(
    tier: str, reason: str, *, doi: str, publisher: str, cited: int,
    work_type: str | None = None, source_type: str | None = None,
    publisher_is_venue: bool = False,
) -> tuple[str, str]:
    """Cap the tier of a deposit or preprint and say why; never raise it.

    Deposits cap at low (medium once cited), preprints at medium (high once
    cited), matching the existing arXiv rule. An already stricter grade, such
    as a predatory publisher's low, keeps its own reason. The reason never
    contains "0 citation": the backfill pass upgrades medium sources whose
    reason does, which would undo this cap. Only a caller with venue metadata
    may enable the copy/venue note; a DOI registrant is not a publication venue.
    """
    kind = _unreviewed_kind(doi, publisher, work_type=work_type, source_type=source_type)
    if kind is None:
        return tier, reason
    category, name = kind
    impact = cited >= _UNREVIEWED_IMPACT_CITATIONS
    if category == "deposit":
        cap = "medium" if impact else "low"
        note = (
            f"General-purpose repository deposit ({name}): no editorial screening "
            f"or peer review; citations: {cited:,}. Do not rely on it for material "
            "conclusions without independent corroboration."
        )
    else:
        cap = "high" if impact else "medium"
        # Only S2 supplies publicationVenue.name. Crossref's publisher names
        # the DOI registrant, so it cannot establish where a paper is listed.
        # Either bioRxiv/medRxiv alias still names the server, not a venue.
        venue = publisher.strip().lower()
        if (
            publisher_is_venue
            and any(doi.lower().startswith(prefix) for prefix in _PREPRINT_DOI_PREFIXES)
            and venue and venue not in {"semantic scholar", "openalex"}
            and not any(server.lower() in venue for server in name.split("/"))
        ):
            note = (
                f"Preprint copy ({name}) of a paper listed at {publisher}: "
                f"the linked copy is not the peer-reviewed version; citations: {cited:,}. "
                "Check the published version before relying on it."
            )
        else:
            note = (
                f"Preprint ({name}): not peer-reviewed; citations: {cited:,}. State "
                "findings as provisional and corroborate with published work."
            )
    if _TIER_RANK[tier] < _TIER_RANK[cap]:
        return tier, reason
    return cap, note


_REPUTABLE_NEWS_DOMAINS = {
    "reuters.com",
    "apnews.com",
    "bloomberg.com",
    "ft.com",
    "wsj.com",
    "economist.com",
    "techcrunch.com",
    "axios.com",
}
# These hosts carry third-party reporting and syndicated announcements. A
# /news/ or /company-news/ path cannot make them the announcing company's site.
_SECONDARY_FINANCIAL_NEWS_DOMAINS = {
    "finance.yahoo.com",
    "investing.com",
}
_INDUSTRY_NEWS_DOMAINS = {
    "autoevolution.com",
    "electrek.co",
    "perovskite-info.com",
    "pv-magazine.com",
    "pv-tech.org",
    "chemengonline.com",
    "biofuelsdigest.com",
    "greencarcongress.com",
    "h2-view.com",
    "quantum-computing-report.com",
    # Oncology / biotech trade press
    "onclive.com",
    "targetedonc.com",
    "cancernetwork.com",
    "cellandgene.com",
    "fiercebiotech.com",
    "fiercepharma.com",
    "healio.com",
    "curetoday.com",
    "medpagetoday.com",
    "pharmavoice.com",
    # General engineering / science news
    "interestingengineering.com",
    # Energy / utility / hydrogen / industrial trade press
    "utilitydive.com",
    "greentechmedia.com",
    "energymonitor.ai",
    "hydrogeninsight.com",
    "rechargenews.com",
    "powermag.com",
    "chemicalprocessing.com",
    "offshore-technology.com",
    # Alternative protein / cultivated meat industry
    "gfi.org",
    "agfundernews.com",
    "foodnavigator.com",
    "fooddive.com",
    # Carbon removal and healthcare / medical-device trade press
    "carbonherald.com",
    "beckershospitalreview.com",
    "beckersasc.com",
    "mddionline.com",
    # Steel / commodities and materials trade press (#987): Mysteel's Chinese
    # and English sites, CompositesWorld and Renewable Carbon News publish
    # under /news/, which made them company-style candidates.
    "mysteel.com",
    "mysteel.net",
    "compositesworld.com",
    "renewable-carbon.eu",
}
_CONSULTING_RESEARCH_DOMAINS = {
    "mckinsey.com",      # McKinsey & Company
    "bcg.com",           # Boston Consulting Group
    "deloitte.com",
    "accenture.com",
    "kearney.com",
}
_MARKET_RESEARCH_DOMAINS = {
    "gminsights.com",
    "grandviewresearch.com",
    "idtechex.com",
    "marketsandmarkets.com",
    "precedenceresearch.com",
    "mordorintelligence.com",
    "alliedmarketresearch.com",
    "bloombergnef.com",
    "bnef.com",
    "woodmac.com",
    "rystadenergy.com",
    "spglobal.com",
    "inkwoodresearch.com",
    "fortunebusinessinsights.com",
    "transparencymarketresearch.com",
    "researchandmarkets.com",
    "technavio.com",
    "statista.com",
    "reportlinker.com",
    "businessresearchinsights.com",
    "factmr.com",
    "strategicmarketresearch.com",
    "coherentmarketinsights.com",
    "market.us",
    "databridgemarketresearch.com",
    "vantagemarketresearch.com",
    "polarismarketresearch.com",
    "astuteanalytica.com",
    "futuremarketinsights.com",
    "verifiedmarketresearch.com",
    "marketresearchfuture.com",
    "researchnester.com",
    "kingsresearch.com",
    "snsinsider.com",
    # Their /reports/ and /news/ pages were typed company disclosure (#987).
    "wiseguyreports.com",
    "datamintelligence.com",
    "marqstats.com",
    # Their press-release, blog, pressroom and research pages were typed
    # company disclosure too (#1079).
    "htfmarketintelligence.com",
    "24chemicalresearch.com",
    "bccresearch.com",
    "juniperresearch.com",
}
_ACADEMIC_PUBLISHER_DOMAINS = {
    # Hosts user-uploaded papers despite ending in .edu, so it must be excluded
    # before _market_source_profile() admits .edu hosts as universities.
    "academia.edu",
    "doi.org",
    "mdpi.com",
    "nature.com",
    "ndltd.ncl.edu.tw",
    "onlinelibrary.wiley.com",
    "pubmed.ncbi.nlm.nih.gov",
    "pubs.acs.org",
    "pmc.ncbi.nlm.nih.gov",
    "pubs.rsc.org",
    "science.org",
    "sciencedirect.com",
    "springer.com",
}
_PRESS_RELEASE_DOMAINS = {
    "businesswire.com",
    "prnewswire.com",
    "globenewswire.com",
}
_BLOCKED_MARKET_DOMAINS = {
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "medium.com",
    "quora.com",
    "reddit.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtu.be",
    "youtube.com",
    # Low-quality aggregator / curated-list sites that lack primary data
    "wewillcure.com",
    "biospace.com",
    "drugdiscoverytrends.com",
    "pharmiweb.com",
    "drugdiscoverynews.com",
}
_CONTENT_PATH_MARKERS = (
    "/blog/",
    "/company/",
    "/insights/",
    "/investor",
    "/media/",
    "/news/",
    "/press",
    "/research/",
    "/reports/",
    "/analysis/",
    "/publications/",
)
# Sources whose evidence_summary is shorter than this are rejected as too thin
# to provide meaningful content for LLM analysis.
# Set to 100: real Serper snippets are typically 100-160 chars; 150 was too
# aggressive and caused legitimate market sources to be rejected.
# URL query-string parameters that carry no content identity — strip before dedup.
_TRACKING_PARAMS: frozenset[str] = frozenset({
    "srsltid",                                          # Google Search redirect token
    "utm_source", "utm_medium", "utm_campaign",
    "utm_term", "utm_content", "utm_id",
    "gclid", "fbclid", "_ga",                          # ad-click / analytics IDs
    "ref", "referrer", "source",
    "mc_cid", "mc_eid",                                 # Mailchimp
})
# Query parameters that carry a session on one host only (see _canonical_url).
_PATENTSCOPE_SESSION_PARAMS: frozenset[str] = frozenset({"_cid"})
# A ";jsessionid=..." path parameter, up to the next "/", "?" or "#".
_JSESSIONID_PATH_PARAM = re.compile(r";jsessionid=[^/?#]*", re.IGNORECASE)
# A Google Patents page path with something after the number, such as a
# language ("/ko") or a scrap of search text ("/enAug"); see _canonical_url.
_GOOGLE_PATENT_PAGE_PATH = re.compile(r"/patent/([A-Z]{2}[A-Z0-9]+)/.+")
_MIN_EVIDENCE_SUMMARY_CHARS = 100
# Minimum number of characters for an abstract/patent body to be considered non-trivial.
_ABSTRACT_MIN_CHARS: int = 20
# Maximum characters kept from abstracts/patent bodies passed to the LLM.
_ABSTRACT_MAX_CHARS: int = 1500
# Room kept for an over-long abstract's closing sentences (see _bounded_abstract).
_ABSTRACT_TAIL_CHARS: int = 450
_ELISION = " […] "
# A Latin sentence end is punctuation followed by whitespace, so "3.5" and
# "U.S.A" do not split; CJK ends need no space after them.
_SENTENCE_END = re.compile(r"[.!?](?=\s)|[。！？]")


def _bounded_abstract(text: str, limit: int = _ABSTRACT_MAX_CHARS) -> str:
    """Keep an abstract's opening and its closing sentences within ``limit``.

    Abstracts end with results and conclusions, and a prefix cut dropped
    exactly those: in 95 saved runs, 42 of 120 abstract-backed academic
    sources stopped at the cap, all mid-sentence. The cap itself stays,
    because the saved-source locator reads at most 1,500 code points per
    source and its acceptance was recorded at that bound.

    Whole closing sentences fill up to _ABSTRACT_TAIL_CHARS, the opening gets
    the rest up to a sentence end, and _ELISION marks the omitted middle. If
    no closing sentence fits, the opening alone is kept; if no sentence end
    fits either, the text is cut at a word with an ellipsis.
    """
    if len(text) <= limit:
        return text
    ends = [match.end() for match in _SENTENCE_END.finditer(text)]

    tail_start = None
    for end in ends:
        start = end
        while start < len(text) and text[start].isspace():
            start += 1
        if start < len(text) and len(text) - start <= _ABSTRACT_TAIL_CHARS:
            tail_start = start
            break

    if tail_start is None:
        head_room = limit - 1
    else:
        head_room = limit - len(_ELISION) - (len(text) - tail_start)
    head_end = max((end for end in ends if end <= head_room), default=None)
    if head_end is None:
        head = text[:head_room]
        space = head.rfind(" ")
        if space > 0:
            head = head[:space]
        return head.rstrip(" ,;:") + "…"
    head = text[:head_end]
    if tail_start is None:
        return head + "…"
    return head + _ELISION + text[tail_start:]
# Papers published within this many days are treated as "recently published" when
# they have zero citations (citation-count lag is expected for brand-new papers).
_ZERO_CITATION_RECENCY_DAYS: int = 90
# Market domain: accept at most this many government/research_institute sources before
# deferring extras so commercial sources have a chance to fill remaining slots.
_MARKET_INSTITUTIONAL_SOFT_CAP = 3
# Market domain: accept at most this many market_report sources before deferring
# extras, so company_disclosure / reputable_news sources have a chance to fill slots.
_MARKET_REPORT_SOFT_CAP = 4
# Maximum Serper results processed per query; limits first-query slot exhaustion
# so subsequent queries in the same domain have a chance to contribute sources.
_SERPER_MAX_RESULTS_PER_QUERY = 8
# Starts the audit reason of a web query that got no answer; crew_inputs looks for
# it. No colon: api/retrieval_health.py must still find the client's note behind it.
_SEARCH_FAILED = "No answer. "
# Each failed query was already tried up to three times, so a backend that is
# down is not asked for the rest.
_MAX_FAILED_QUERIES_IN_A_ROW = 2
# Market domain: at most this many accepted sources per query, so the eight
# slots are shared between deployment, market-size and revenue queries instead
# of going to whichever query runs first. The cap above was meant to do this,
# but it equals the slot count, so one query could still fill the domain.
_MARKET_SOURCES_PER_QUERY = 3
# A component's market query reserves coverage for that building block, and one
# source shows it is represented. Unbounded, a generic component query filled
# most market slots with component-level reports: 166 of 219 market sources on
# the 2026-10-18 held-out runs, e.g. six general UAV market reports for drone
# delivery of medical supplies. The scorer's SCOPE MATCH RULE then discounts
# them as evidence about a narrower thing, and the queries naming the topic
# itself never ran.
_COMPONENT_MARKET_SOURCES_PER_QUERY = 1

# Country-specific government TLD patterns (non-.gov forms used internationally).
# Defined at module level to avoid recreating the tuple on every call to
# _market_source_profile(), which is invoked once per candidate URL.
_GOV_SUFFIXES = (
    ".gouv.fr",  # French government
    ".bund.de",  # German federal
    ".go.jp",    # Japanese government
    ".go.kr",    # South Korean government
    ".go.id",    # Indonesian government
    ".govt.nz",  # New Zealand government
    ".gob.es",   # Spanish government
    ".gob.mx",   # Mexican government
    ".gob.ar",   # Argentine government
    ".gov.au",   # Australian government
    ".gov.uk",   # UK government
    ".gov.cn",   # Chinese government
    ".gov.in",   # Indian government
    ".gov.br",   # Brazilian government
    ".gov.sg",   # Singapore government
    ".gov.za",   # South African government
)



class SearchAudit(BaseModel):
    domain: Domain
    query: str
    result_count: int
    accepted_source_ids: list[str] = Field(default_factory=list)
    rejected_reasons: list[str] = Field(default_factory=list)


# The search log's own marks. Only these are read as one: a query a person typed
# can start with a bracket too ("[18F]FDG PET imaging").
_AUDIT_MARK = re.compile(
    r"^\[(?P<mark>OA-Recent-Abstract|OA-Recent|OA-Cited|OA-Syn|S2|PubMed|PubMed-MeSH: ?(?P<terms>[^\]]*)|arXiv|Lens\.org"
    r"|OA-Syn:.*|OA-Cluster:[^\]]*|OA-Snowball|Relaxed-Title-Gate|Serper-Fallback"
    r"|Relevance-Filter|Relevance-Recovery-Filter|Duplicate-Check|Deferred-Promotion"
    r"|Page-Dates|Patent-Titles|Patent-Names|Patent-Applicants|Patent-Dates)\](?: (?P<phrase>.*))?$", re.S)
_SEARCHED_IN = {
    "OA-Recent": "OpenAlex, newest first",
    "OA-Recent-Abstract": "OpenAlex, title and abstract, newest first",
    "OA-Cited": "OpenAlex, most cited first",
    "OA-Syn": "OpenAlex, most cited first", "S2": "Semantic Scholar", "PubMed": "PubMed",
    "arXiv": "arXiv", "Lens.org": "Lens.org",
}


def _search_sent(query: str) -> str | None:
    """A row of the search log as a reader is told of it, or None when it is no search."""
    row = _AUDIT_MARK.match(query)
    if row is None:
        return query
    if row["terms"]:
        return f"PubMed, subject headings: {row['terms']}"
    database = _SEARCHED_IN.get(row["mark"])
    return f"{database}: {row['phrase']}" if database and row["phrase"] else None


class _NoQueryAnswered(SourceCollectionError):
    """Every web query of a pass failed; ``audits`` names the ones that were sent."""

    def __init__(self, message: str, audits: list[SearchAudit]) -> None:
        super().__init__(message)
        self.audits = audits


class AuthorityCoverage(BaseModel):
    """Whether a clinical topic reached the authority records it needs.

    This is an evidence-coverage signal, not a validity verdict. An incomplete
    value must reach the reader, but it must not discard a paid six-agent run:
    a registry can be temporarily unsearchable, and absence from this bounded
    result set is not proof that no approval or trial exists.
    """

    status: Literal["not_applicable", "complete", "incomplete"] = "not_applicable"
    required_categories: list[str] = Field(default_factory=list)
    covered_source_ids: dict[str, list[str]] = Field(default_factory=dict)
    missing_categories: list[str] = Field(default_factory=list)


class ComponentCoverage(BaseModel):
    """How well validated evidence represents a genuinely combined system.

    This is deliberately an advisory retrieval diagnostic. A component can be
    absent from the bounded accepted set even when evidence exists elsewhere,
    so an incomplete result scopes the report but never rejects a paid run.
    Components without a discriminating keyword remain explicitly unchecked
    instead of being silently upgraded to covered.
    """

    status: Literal[
        "not_applicable", "complete", "incomplete", "partial", "unchecked"
    ] = "not_applicable"
    components: list[str] = Field(default_factory=list)
    covered_source_ids: dict[str, list[str]] = Field(default_factory=dict)
    missing_components: list[str] = Field(default_factory=list)
    unchecked_components: list[str] = Field(default_factory=list)


class SourceCollection(BaseModel):
    topic: str                          # English topic used for search APIs
    display_topic: str = ""             # Original topic in user's language (for report title)
    search_aliases: list[str] = Field(default_factory=list)  # Equivalent English phrases used for retrieval
    search_components: list[str] = Field(default_factory=list)
    output_language: str = "English"    # Human-readable language name passed to LLM
    localized_headings: list[str] = Field(default_factory=list)  # Translated section headings
    weight_profile: str = "industrial"  # Scoring weight profile: industrial | biomedical | material_science
    collected_at: datetime
    academic_sources: list[EvidenceSource] = Field(min_length=1)
    patent_sources: list[EvidenceSource] = Field(default_factory=list)
    patent_assignees: list[str] = Field(default_factory=list)  # Deduplicated company/org names from patents
    # Patent source ids whose Google Patents page could not be read (None on runs
    # that asked for no patent pages, or saved before this field existed).
    unread_patent_pages: list[str] | None = None
    market_sources: list[EvidenceSource] = Field(default_factory=list)
    academic_queries: list[str] = Field(min_length=1)
    patent_queries: list[str] = Field(min_length=1)
    market_queries: list[str] = Field(min_length=1)
    audit: list[SearchAudit] = Field(default_factory=list)
    authority_coverage: AuthorityCoverage = Field(default_factory=AuthorityCoverage)
    component_coverage: ComponentCoverage = Field(default_factory=ComponentCoverage)
    # Broad clinical platform questions are allowed to run. The warning travels
    # with the source artifact and into the report prompt so the output scopes
    # its conclusion instead of pretending all indications share one maturity.
    scope_warning: str | None = None
    # Domains whose retrieval failed outright (search backend down, quota
    # exhausted), as {"patent": "reason"}. Distinct from a domain that simply
    # found nothing: that is a real result about the technology, this is a
    # result about the infrastructure, and they must not read the same in a
    # report. Empty on a healthy run.
    failed_domains: dict[str, str] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # Omit unread_patent_pages when None so collections that did not ask for
        # patent pages keep their exact serialized shape and SHA-256 identity
        # (including frozen evidence-gap audit fixtures).
        data = handler(self)
        if self.unread_patent_pages is None:
            data.pop("unread_patent_pages", None)
        return data

    def sources_for_prefix(self, prefix: str) -> list[EvidenceSource]:
        mapping = {
            "A": self.academic_sources,
            "P": self.patent_sources,
            "M": self.market_sources,
        }
        try:
            return list(mapping[prefix])
        except KeyError as exc:
            raise ValueError(f"Unsupported source prefix: {prefix}") from exc

    def queries_for_prefix(self, prefix: str) -> list[str]:
        """The searches the log says were sent, or the planned ones when it has none."""
        mapping = {
            "A": ("academic", self.academic_queries),
            "P": ("patent", self.patent_queries),
            "M": ("market", self.market_queries),
        }
        try:
            domain, planned = mapping[prefix]
        except KeyError as exc:
            raise ValueError(f"Unsupported source prefix: {prefix}") from exc
        sent = [_search_sent(row.query) for row in self.audit if row.domain == domain]
        return list(dict.fromkeys(query for query in sent if query)) or list(planned)

    def crew_inputs(self) -> dict[str, str]:
        from academic_agent.evidence import _REQUIRED_REPORT_HEADINGS

        def dump_sources(sources: list[EvidenceSource]) -> str:
            return json.dumps(
                [source.model_dump(mode="json") for source in sources],
                ensure_ascii=False,
                separators=(",", ":"),
            )

        raw_headings = self.localized_headings or list(_REQUIRED_REPORT_HEADINGS)
        display = self.display_topic or self.topic
        # Append the display topic to the title heading so the LLM writes the
        # full title "# 学术商业化评估：用于骨组织工程的生物3D打印支架" instead of
        # just the bare translated prefix "# 学术商业化评估："
        headings = list(raw_headings)
        if headings and not headings[0].rstrip().endswith(display):
            headings[0] = headings[0].rstrip() + display
        w = _WEIGHT_PROFILES.get(self.weight_profile, _WEIGHT_PROFILES["industrial"])
        weight_profile_str = (
            f"{self.weight_profile} "
            f"(Market {w['market']}% + TRL {w['trl']}% + MRL {w['mrl']}% "
            f"+ Patent {w['patent']}% + Evidence {w['evidence']}%)"
        )
        # A domain whose backend failed is not the same as a domain that
        # searched and found nothing, and the report must not read as though
        # it were: an absent market registry otherwise looks like evidence
        # that the technology has no commercial activity. The report writer is
        # told which is which, in words, because the reader of the report has
        # no other way to find out.
        # Between the two is a domain where only some searches failed. Its audit
        # rows say so.
        partly_failed = {
            audit.domain
            for audit in self.audit
            if any(reason.startswith(_SEARCH_FAILED) for reason in audit.rejected_reasons)
        } - set(self.failed_domains)
        notices = []
        if self.failed_domains:
            names = ", ".join(sorted(self.failed_domains))
            notices.append(
                f"RETRIEVAL FAILURE — the {names} evidence domain(s) could not be "
                "searched for this run because the retrieval backend failed, not "
                "because nothing exists. You MUST state this plainly in the "
                "Evidence Limitations section, name the affected domain(s), and "
                "say that the assessment was produced without them. Do NOT treat "
                "the absence of those sources as evidence about the technology, "
                "and do not describe the landscape in those domains as empty, "
                "sparse, or undeveloped."
            )
        if partly_failed:
            names = ", ".join(sorted(partly_failed))
            notices.append(
                f"PARTIAL RETRIEVAL FAILURE — some of the searches for the {names} "
                "evidence domain(s) failed, so sources may be missing there. You "
                "MUST state this plainly in the Evidence Limitations section and "
                "name the affected domain(s). Do NOT treat few or no sources in "
                "those domains as evidence about the technology."
            )
        if not notices:
            notices.append(
                "All evidence domains were searched successfully. Where a domain "
                "has few or no sources, that is a finding about the technology "
                "and may be reported as such."
            )
        retrieval_notice = "\n\n".join(notices)
        if self.scope_warning:
            retrieval_notice = f"{retrieval_notice}\n\n{self.scope_warning}"

        coverage = self.component_coverage
        if coverage.status == "incomplete":
            missing = ", ".join(coverage.missing_components)
            retrieval_notice = (
                f"{retrieval_notice}\n\nCOMPOUND TOPIC COVERAGE — no validated "
                f"source in this bounded retrieval set explicitly represented: "
                f"{missing}. This is a coverage limitation, not proof that no "
                "evidence exists. State it in Evidence Limitations and do not "
                "generalize evidence from the covered components to the missing ones."
            )
            if coverage.unchecked_components:
                unchecked = ", ".join(coverage.unchecked_components)
                retrieval_notice = (
                    f"{retrieval_notice} Coverage also could not be checked "
                    f"reliably for: {unchecked}."
                )
        elif coverage.status in {"partial", "unchecked"}:
            unchecked = ", ".join(coverage.unchecked_components)
            retrieval_notice = (
                f"{retrieval_notice}\n\nCOMPOUND TOPIC COVERAGE — coverage could "
                f"not be checked reliably for: {unchecked}. State this as an "
                "unassessed retrieval limitation rather than a successful check."
            )

        return {
            "research_topic":  self.topic,
            "display_topic":   display,
            "retrieval_notice": retrieval_notice,
            "output_language": self.output_language,
            "localized_headings": "\n".join(headings),
            "weight_profile":  weight_profile_str,
            "academic_sources_json": dump_sources(self.academic_sources),
            "patent_sources_json":   dump_sources(self.patent_sources),
            "patent_assignees_json": json.dumps(self.patent_assignees, ensure_ascii=False),
            "market_sources_json":   dump_sources(self.market_sources),
            "academic_search_queries_json": json.dumps(
                self.queries_for_prefix("A"), ensure_ascii=False
            ),
            "patent_search_queries_json": json.dumps(
                self.queries_for_prefix("P"), ensure_ascii=False
            ),
            "market_search_queries_json": json.dumps(
                self.queries_for_prefix("M"), ensure_ascii=False
            ),
        }



# ── Academic dedup thresholds ─────────────────────────────────────────────────
# Threshold for matching an incoming title against explicitly blocked titles.
_TITLE_BLOCKED_MATCH_THRESHOLD: float = 0.92
_LEADING_PDF_MARK = re.compile(r"^(?:\[PDF\]|\(PDF\))\s*", re.IGNORECASE)
# Short generic titles such as "Solid-state batteries" can legitimately name
# both a paper and a company page.
_EXACT_ACADEMIC_TITLE_MIN_WORDS = 5
# Chinese and Japanese titles carry no spaces between words, so a word count
# sees one token; ten Han/kana characters approximates five two-character words.
_EXACT_ACADEMIC_TITLE_MIN_CJK_CHARS = 10


def _exact_academic_title_key(title: str) -> str | None:
    """Return a script-preserving key for whole-title comparison with papers."""
    stripped = _LEADING_PDF_MARK.sub(
        "", unicodedata.normalize("NFKC", title).strip(), count=1
    )
    # Keep combining marks so scripts such as Devanagari retain vowel signs.
    key = "".join(
        char
        for char in stripped.casefold()
        if char.isalnum() or unicodedata.category(char).startswith("M")
    )
    if not key:
        return None
    words = [
        token for token in stripped.split()
        if any(char.isalnum() for char in token)
    ]
    cjk_chars = sum(
        1
        for char in key
        if "\u3400" <= char <= "\u4dbf"
        or "\u4e00" <= char <= "\u9fff"
        or "\u3040" <= char <= "\u30ff"
    )
    if (
        len(words) < _EXACT_ACADEMIC_TITLE_MIN_WORDS
        and cjk_chars < _EXACT_ACADEMIC_TITLE_MIN_CJK_CHARS
    ):
        return None
    return key

# ── Shared patent-search utilities ───────────────────────────────────────────


def _clean_text(value: str) -> str:
    return " ".join(html.unescape(_TAG_PATTERN.sub(" ", value)).split())


# The signs that titles and abstracts use most. Greek letters stand apart because
# TeX drops the space after them: "\mu m" is a micrometre.
_LATEX_LETTERS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "kappa": "κ", "lambda": "λ", "mu": "µ", "nu": "ν",
    "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "varphi": "φ",
    "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ",
    "Lambda": "Λ", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
}
_LATEX_SIGNS = {
    "approx": "≈", "sim": "~", "simeq": "≃", "equiv": "≡", "propto": "∝", "pm": "±", "mp": "∓",
    "times": "×", "cdot": "·", "div": "÷", "geq": "≥", "ge": "≥", "leq": "≤", "le": "≤",
    "neq": "≠", "ne": "≠", "gg": "≫", "ll": "≪", "gtrsim": "≳", "lesssim": "≲", "gt": ">",
    "lt": "<", "infty": "∞", "to": "→", "rightarrow": "→", "degree": "°",
}
# A formula has no space just inside its dollar signs, and no digit follows the
# closing one unless the formula holds a "\", "^" or "_". So "$5 to $10" and
# "$1,000-$5,000" are money. An escaped character outside a formula stands for itself.
_LATEX_PATTERN = re.compile(
    r"\\(?P<escaped>[%$&_#])"
    r"|\$\$(?P<display>(?:\\.|[^$\\])+)\$\$"
    r"|\\\((?P<inline>(?:\\[^()]|[^\\])+)\\\)"
    r"|\$(?![\s$])(?P<dollar>(?:\\.|[^$\\])+)(?<!\s)\$(?!\d)"
    r"|\$(?![\s$])(?=[^$]*[\\^_])(?P<marked>(?:\\.|[^$\\])+)(?<!\s)\$"
)
_LATEX_COMMAND = re.compile(r"\\([A-Za-z]+)(\s*)")
_LATEX_UPRIGHT = re.compile(r"\\(?:mathrm|mathbf|mathit|mathsf|text|textrm|textbf|textit)\s*\{([^{}]*)\}")
# Only a plain group may lose its braces: "x^{a+b}" without them would read as
# x^a + b, and "10_{3}" without its "_" as 103.
_LATEX_SUPERSCRIPT = re.compile(r"\^\s*\{\s*([-+−]?[^\W_]+(?:\.\d+)?[-+−]?)\s*\}(?!\d)")
_LATEX_SUBSCRIPT = re.compile(r"(?<!\d)_\s*(?:\{\s*([^\W_]+(?:[.,][^\W_]+)*)\s*\}|([^\W_]))")


def _latex_command(match: re.Match[str]) -> str:
    name, space = match.groups()
    if name in _LATEX_LETTERS:
        return _LATEX_LETTERS[name] + (space if not match.string[match.end():match.end() + 1].isalpha() else "")
    return _LATEX_SIGNS[name] + space if name in _LATEX_SIGNS else match.group()


def _plain_formula(match: re.Match[str]) -> str:
    if match["escaped"]:
        return match["escaped"]
    text = match["display"] or match["inline"] or match["dollar"] or match["marked"]
    text = re.sub(r"\^\s*(?:\\circ(?![A-Za-z])|\{\s*\\circ\s*\})", "°", text)
    text = re.sub(r"\\[,;: ]|~", " ", text).replace("{,}", ",")
    previous = None
    while text != previous:
        previous = text
        text = _LATEX_UPRIGHT.sub(r"\1", text)
        text = _LATEX_COMMAND.sub(_latex_command, text)
        text = _LATEX_SUPERSCRIPT.sub(r"^\1", text)
        text = _LATEX_SUBSCRIPT.sub(lambda part: part[1] or part[2], text)
    # Half a formula in plain characters could say something else, so one with an
    # unknown command or a brace left in it stays as it was.
    if re.search(r"[\\{}_]", re.sub(r"\\[%$&_#]", "", text)):
        return match.group()
    return " ".join(re.sub(r"\\([%$&_#])", r"\1", text).split())


def _plain_latex(text: str) -> str:
    """Write the simple LaTeX in a paper's title or abstract as plain characters."""
    return _LATEX_PATTERN.sub(_plain_formula, text)


def _safe_summary(snippet: str, title: str) -> str:
    """Build an evidence_summary that EvidenceSource will accept.

    The floor here must match the model's, not _ABSTRACT_MIN_CHARS. That
    constant (20) governs whether an abstract is worth keeping; EvidenceSource
    separately requires 60 characters for Latin text (20 for CJK, which is
    denser). A snippet between those two numbers passed here and then failed
    validation — Google Patents returns "No information is available for this
    page." (42 chars) for some records, which aborted the run.
    """
    cleaned = _clean_text(snippet)
    cjk = sum(1 for c in cleaned if "一" <= c <= "鿿")
    min_len = 20 if cjk / max(len(cleaned), 1) > 0.25 else 60
    if len(cleaned) >= min_len:
        return _bounded_abstract(cleaned)

    fallback = f"Verified search result for the source titled {title}."
    if len(fallback) >= min_len:
        return fallback
    # A very short title leaves the fallback under the floor too; pad with the
    # URL-free context the caller already validated.
    return (
        f"{fallback} Retrieved and URL-verified during deterministic "
        "pre-run source collection."
    )


def _canonical_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    # A servlet session id rides in the path (";jsessionid=..."), not the query,
    # so the query filter below never sees it. It names a visit, not a document.
    path = _JSESSIONID_PATH_PARAM.sub("", parsed.path)
    path = unquote(path).rstrip("/.,;)>]") or "/"
    # Google Patents serves one patent in many languages under one number.
    # Link every such page in English, as the applicant lookup already does.
    if (parsed.hostname or "") == "patents.google.com":
        page = _GOOGLE_PATENT_PAGE_PATH.fullmatch(path)
        if page:
            path = f"/patent/{page.group(1)}/en"
    # Strip tracking/session parameters that don't identify content (e.g. srsltid,
    # utm_*, gclid) so the same page with different tracking tokens deduplicates.
    # PATENTSCOPE's _cid is per visit there; elsewhere _cid may name content, so
    # it is dropped on that host only.
    dropped = _TRACKING_PARAMS
    if (parsed.hostname or "") == "patentscope.wipo.int":
        dropped = _TRACKING_PARAMS | _PATENTSCOPE_SESSION_PARAMS
    if parsed.query:
        kept = [(k, v) for k, v in parse_qsl(parsed.query) if k.lower() not in dropped]
        clean_query = urlencode(kept) if kept else ""
    else:
        clean_query = ""
    # Re-encode decoded spaces and non-ASCII characters so the public URL check accepts the path.
    path = quote(path, safe="/:@!$&'()*+,;=")
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), path, clean_query, "")
    )


def _extract_doi(*values: str) -> str | None:
    for value in values:
        match = _DOI_PATTERN.search(value)
        if match:
            return match.group(0).rstrip(".,;:)").lower()
    return None


def _crossref_title(item: dict[str, Any]) -> str:
    titles = item.get("title")
    if isinstance(titles, list) and titles:
        return _plain_latex(_clean_text(str(titles[0])))
    return ""


_NUMBER_WORD_MAP = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20",
}
_UK_US_EXACT = {
    "ageing": "aging",
    "aluminium": "aluminum",
    "behaviour": "behavior",
    "behaviours": "behaviors",
    "cancelled": "canceled",
    "cancelling": "canceling",
    "catalogue": "catalog",
    "centre": "center",
    "centres": "centers",
    "colour": "color",
    "colours": "colors",
    "defence": "defense",
    "dialogue": "dialog",
    "favour": "favor",
    "fibre": "fiber",
    "fibres": "fibers",
    "flavour": "flavor",
    "grey": "gray",
    "haemophilia": "hemophilia",
    "honour": "honor",
    "labelled": "labeled",
    "labelling": "labeling",
    "labour": "labor",
    "licence": "license",
    "litre": "liter",
    "litres": "liters",
    "metre": "meter",
    "metres": "meters",
    "modelled": "modeled",
    "modelling": "modeling",
    "multicentre": "multicenter",
    "odour": "odor",
    "offence": "offense",
    "oesophageal": "esophageal",
    "programme": "program",
    "programmes": "programs",
    "signalled": "signaled",
    "signalling": "signaling",
    "sulphur": "sulfur",
    "travelled": "traveled",
    "travelling": "traveling",
    "tumour": "tumor",
    "tumours": "tumors",
    "vapour": "vapor",
}
_UK_US_SUFFIXES = (
    ("isations", "izations"),
    ("isation", "ization"),
    ("ising", "izing"),
    ("ised", "ized"),
    ("ises", "izes"),
    ("ise", "ize"),
    ("ysing", "yzing"),
    ("ysed", "yzed"),
    ("yses", "yzes"),
    ("yse", "yze"),
    ("centres", "centers"),
    ("centre", "center"),
    ("metres", "meters"),
    ("metre", "meter"),
)
_SUBTITLE_DELIMITER_RE = re.compile(r"[:(\u2013\u2014]| - ")


def _normalize_title_token(token: str) -> str:
    if token in _NUMBER_WORD_MAP:
        return _NUMBER_WORD_MAP[token]
    if token in _UK_US_EXACT:
        return _UK_US_EXACT[token]
    if len(token) >= 6:
        for uk_suffix, us_suffix in _UK_US_SUFFIXES:
            if token.endswith(uk_suffix):
                stem = token[: -len(uk_suffix)]
                if stem:
                    return stem + us_suffix
    return token


_TITLE_ARTICLES = {"a", "an", "the"}
_TITLE_NUMBER_QUALIFIERS = {"phase", "part", "type", "stage"}
_ROMAN_NUMERAL = re.compile(r"m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})")
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _title_text(title: str) -> str:
    """Fold typography while retaining letters and meaningful non-Latin marks."""
    text = _TAG_PATTERN.sub(" ", html.unescape(title))
    chars = []
    latin_base = False
    for char in unicodedata.normalize("NFKD", text):
        if unicodedata.category(char).startswith("M"):
            if not latin_base:
                chars.append(char)
        else:
            chars.append(char)
            latin_base = unicodedata.name(char, "").startswith("LATIN ")
    return unicodedata.normalize("NFC", "".join(chars)).casefold()


def _roman_number(token: str) -> str:
    if not token or not _ROMAN_NUMERAL.fullmatch(token):
        return token
    values = [_ROMAN_VALUES[char] for char in token]
    return str(sum(-value if i + 1 < len(values) and value < values[i + 1]
                   else value for i, value in enumerate(values)))


def _normalized_title_spans(title: str) -> list[tuple[str, int, int]]:
    """Tokenize an already normalized title, retaining offsets for subtitles."""
    spans = []
    start = None
    for i, char in enumerate(title + " "):
        if char.isalnum() or (start is not None and unicodedata.category(char).startswith("M")):
            if start is None:
                start = i
        elif start is not None:
            token = title[start:i]
            if spans and spans[-1][0] in _TITLE_NUMBER_QUALIFIERS:
                token = _roman_number(token)
            spans.append((_normalize_title_token(token), start, i))
            start = None
    if spans and spans[0][0] in _TITLE_ARTICLES:
        spans.pop(0)
    return spans


def _title_key(title: str) -> str:
    return "".join(token for token, _, _ in _normalized_title_spans(_title_text(title)))


def _is_subtitle_match(shorter_tokens: list[str], longer_title: str, longer_spans: list[tuple[str, int, int]]) -> bool:
    if len(shorter_tokens) < 4:
        return False
    key = "".join(shorter_tokens)
    prefix = ""
    for index, (token, _, end) in enumerate(longer_spans[:-1]):
        prefix += token
        if prefix == key:
            next_start = longer_spans[index + 1][1]
            return _SUBTITLE_DELIMITER_RE.search(longer_title[end:next_start]) is not None
        if not key.startswith(prefix):
            break
    return False


def _is_same_paper_title(left: str, right: str) -> bool:
    left, right = _title_text(left), _title_text(right)
    left_spans = _normalized_title_spans(left)
    right_spans = _normalized_title_spans(right)
    if not left_spans or not right_spans:
        return False
    left_tokens = [tok for tok, _, _ in left_spans]
    right_tokens = [tok for tok, _, _ in right_spans]
    return (
        "".join(left_tokens) == "".join(right_tokens)
        or _is_subtitle_match(left_tokens, right, right_spans)
        or _is_subtitle_match(right_tokens, left, left_spans)
    )


def _title_similarity(left: str, right: str) -> float:
    normalized_left = " ".join(_WORD_PATTERN.findall(left.lower()))
    normalized_right = " ".join(_WORD_PATTERN.findall(right.lower()))
    if not normalized_left or not normalized_right:
        return 0.0
    left_tokens = set(normalized_left.split())
    right_tokens = set(normalized_right.split())
    overlap = len(left_tokens & right_tokens) / max(
        1, min(len(left_tokens), len(right_tokens))
    )
    sequence = SequenceMatcher(None, normalized_left, normalized_right).ratio()
    return max(overlap, sequence)


def _title_matches_topic(title: str, topic: str) -> bool:
    topic_tokens = {
        token
        for token in _WORD_PATTERN.findall(topic.lower())
        if len(token) >= 4 and token not in _TOPIC_STOPWORDS
    }
    if not topic_tokens:
        return True
    title_tokens = set(_WORD_PATTERN.findall(title.lower()))
    overlap = topic_tokens & title_tokens
    # Require ≥2 matching tokens so a single generic word like "manufacturing"
    # or "storage" alone cannot qualify an off-topic paper.
    if len(overlap) < 2:
        return False
    # For specific multi-word topics (≥4 content tokens), guard against
    # coincidental matches where two unrelated compound phrases in the title
    # each contribute one word that happens to appear in the topic.
    # Example failure: "solid electrolyte interphase" + "state of understanding"
    # both contribute to matching the topic "solid-state batteries" via the
    # isolated words "solid" and "state", even though "solid-state" as a
    # compound is absent from the title.
    #
    # Strategy: identify consecutive topic-word pairs where BOTH words are in
    # the overlap set (meaning they exist in the topic AND the title).  These
    # are pairs that must be semantically linked — if they are adjacent in the
    # topic they should also appear adjacent in the title.  If no such
    # adjacent pair exists in the topic (e.g. "direct [air] capture"), skip
    # the adjacency check entirely and accept the match.
    if len(topic_tokens) >= 4:
        topic_word_list = _WORD_PATTERN.findall(topic.lower())
        title_word_list = _WORD_PATTERN.findall(title.lower())
        title_bigrams = {
            (title_word_list[i], title_word_list[i + 1])
            for i in range(len(title_word_list) - 1)
        }
        adjacent_matched_in_topic = [
            (topic_word_list[i], topic_word_list[i + 1])
            for i in range(len(topic_word_list) - 1)
            if topic_word_list[i] in overlap and topic_word_list[i + 1] in overlap
        ]
        if adjacent_matched_in_topic and not any(
            pair in title_bigrams for pair in adjacent_matched_in_topic
        ):
            return False
    return True


# Academic title gate: rule R5 of docs/prereg-2026-10-20-academic-title-gate-v1.md
# (result: docs/results-2026-10-20-academic-title-gate-v1.md). The planned
# search phrase adds category words ("high-speed", "power") that unrelated
# titles share, and a title with only the user's one distinctive word failed
# the two-word overlap. So the gate is anchored on the words the user typed.
# Patents keep _title_matches_topic.
_ACADEMIC_FUNCTION_WORDS = frozenset({
    "for", "the", "and", "of", "in", "on", "to", "with", "via", "from", "into",
    "by", "a", "an", "its", "their", "as", "at", "or",
})
# "-based" compounds ("space-based") split into a word most titles contain.
_ACADEMIC_EXTRA_STOPWORDS = frozenset({"based"})
# The replay covered inputs of up to six content words; see _academic_anchor_topic.
_MAX_USER_CORE_WORDS = 6


def _academic_stem(token: str) -> str:
    """Strip plurals and "-ing" so "farms" meets "farming" and "drones" meets "drone".

    R5 as registered cut "-es" after any letter, turning "drones" into "dron"
    and "interfaces" into "interfac"; that lost four relevant test titles.
    "-es" now goes only after s, x, z, ch or sh, and "-ies" becomes "-y".
    """
    if token.endswith("ies") and len(token) >= 6:
        return token[:-3] + "y"
    if token.endswith(("sses", "xes", "zes", "ches", "shes")) and len(token) - 2 >= 4:
        return token[:-2]
    if token.endswith("ing") and len(token) - 3 >= 4:
        return token[:-3]
    if token.endswith("s") and not token.endswith("ss") and len(token) - 1 >= 4:
        return token[:-1]
    return token


def _academic_content_words(text: str) -> list[str]:
    return [
        _academic_stem(word)
        for word in _WORD_PATTERN.findall(text.lower())
        if len(word) >= 3
        and word not in _ACADEMIC_FUNCTION_WORDS
        and word not in _TOPIC_STOPWORDS
        and word not in _ACADEMIC_EXTRA_STOPWORDS
    ]


def _academic_ai_pairs(phrase: str) -> set[tuple[str, str]]:
    """Pairs of "AI" with the content word before it and the one after it."""
    words = _WORD_PATTERN.findall(phrase.lower())
    pairs = set()
    for index, word in enumerate(words):
        if word == "ai":
            pairs.update((before, "ai") for before in _academic_content_words(" ".join(words[:index]))[-1:])
            pairs.update(("ai", after) for after in _academic_content_words(" ".join(words[index + 1:]))[:1])
    return pairs


def _academic_phrase_matches(title: str, phrase: str) -> bool:
    """_title_matches_topic's test on stemmed words of three or more letters.

    At least two shared words; from three phrase words on, a matched pair
    adjacent in the phrase must also be adjacent in the title. Title word
    pairs for the adjacency check exclude "based" (``_ACADEMIC_EXTRA_STOPWORDS``)
    so compounds such as "lipid-based nanoparticles" keep "lipid" and
    "nanoparticles" adjacent, and "X of Y" in the title also counts as the
    pair "Y X" ("extraction of uranium" matches "uranium extraction"), while
    the shared-word count is unchanged; both depart from frozen R5 and changed
    none of the 494 replayed decisions. So does one more pair: "AI" and the
    word next to it in the phrase ("AI weather") can meet the adjacency check
    as well. "AI" still doesn't count as a shared word.
    """
    phrase_words = _academic_content_words(phrase)
    if not phrase_words:
        return True
    title_words = [_academic_stem(word) for word in _WORD_PATTERN.findall(title.lower())]
    overlap = set(phrase_words) & set(title_words)
    if len(overlap) < 2:
        return False
    if len(set(phrase_words)) >= 3:
        pair_words = [word for word in title_words if word not in _ACADEMIC_EXTRA_STOPWORDS]
        title_bigrams = set(zip(pair_words, pair_words[1:], strict=False))
        title_bigrams.update(
            (right, left)
            for left, mid, right in zip(pair_words, pair_words[1:], pair_words[2:], strict=False)
            if mid == "of"
        )
        matched_pairs = [
            pair
            for pair in zip(phrase_words, phrase_words[1:], strict=False)
            if pair[0] in overlap and pair[1] in overlap
        ]
        if matched_pairs and title_bigrams.isdisjoint([*matched_pairs, *_academic_ai_pairs(phrase)]):
            return False
    return True


def _academic_title_matches(title: str, topic: str, user_topic: str = "") -> bool:
    """Whether an academic title is about the topic the user asked for.

    ``topic`` is the planned search phrase (or an alias); ``user_topic`` is
    the submitted topic from _academic_anchor_topic. One user word
    ("hyperloop") must appear in the title. Several must match as a phrase,
    or the planned phrase must match and one of them appear. Without user
    words (Chinese input, or no anchor) the planned phrase alone decides.
    """
    core = set(_academic_content_words(user_topic))
    if not core:
        return _academic_phrase_matches(title, topic)
    title_words = {_academic_stem(word) for word in _WORD_PATTERN.findall(title.lower())}
    if len(core) == 1:
        return bool(core & title_words)
    if _academic_phrase_matches(title, user_topic):
        return True
    return bool(core & title_words) and _academic_phrase_matches(title, topic)


def _academic_anchor_topic(
    display_topic: str, search_topic: str, aliases: Sequence[str] = ()
) -> str:
    """The submitted text when it names a topic, else "" (no anchor).

    In a topic written in another script, the Latin words may be just an
    abbreviation. Requiring "AEM" would reject titles that spell it out
    as "anion exchange membrane", so let the planned phrase decide.

    The replay inputs were short topics ("hyperloop", "fusion power"), and
    every plan kept at least half of their words. A request such as "We are
    building an LLM for scriptwriting; assess its value" carries words no
    paper title uses, and the planner keeps one of six. Such an input, or
    one longer than the replay's six words, leaves the planned phrase to
    decide.
    """
    from academic_agent.language import detect_language

    if detect_language(display_topic) != "en":
        return ""
    core = set(_academic_content_words(display_topic))
    if not core or len(core) > _MAX_USER_CORE_WORDS:
        return ""
    planned = set(_academic_content_words(" ".join((search_topic, *aliases))))
    return display_topic if 2 * len(core & planned) >= len(core) else ""


# "LK-99" is one word: a hyphen followed by a digit does not end it.
_TITLE_WORD = re.compile(r"[^\W_]+(?:[-\u2010\u2011]\d[^\W_]*)*")
_NAME_MIN_LENGTH = 4
_NAME_MIN_CAPITALS = 3


def _name_key(word: str) -> str:
    return word.replace("\u2010", "-").replace("\u2011", "-").lower()


def _is_sentence_case(words: Sequence[str]) -> bool:
    """Whether a title without its first word is written as a sentence.

    In Title Case, or in capitals, a capital letter says nothing about a word.
    """
    long_words = [word for word in words if sum(letter.isalpha() for letter in word) >= 4]
    return len(long_words) >= 3 and 3 * sum(word[0].islower() for word in long_words) >= 2 * len(long_words)


def _topic_names(topic: str, titles: Iterable[str]) -> frozenset[str]:
    """The proper names among the words of the planned phrase ("Hyperloop", "LK-99").

    A topic typed in another script leaves no user word for the title gate
    (_academic_anchor_topic), so a title needed two words of the planned
    phrase, and "Hyperloop: a new mode of transport" has one. One ordinary
    word ("battery") would let anything in. The titles that came back tell
    the two apart: they write a name with a capital in mid-sentence.
    """
    wanted = {key for word in _TITLE_WORD.findall(topic) if len(key := _name_key(word)) >= _NAME_MIN_LENGTH}
    capital: Counter[str] = Counter()
    small: Counter[str] = Counter()
    # Both searches often return the same paper, which counts once.
    for title in dict.fromkeys(titles):
        words = _TITLE_WORD.findall(title)[1:]
        if not _is_sentence_case(words):
            continue
        for word in words:
            (capital if word[0].isupper() else small)[_name_key(word)] += 1
    return frozenset(
        word for word in wanted if capital[word] >= _NAME_MIN_CAPITALS and capital[word] >= small[word]
    )


def _legacy_academic_title_gate(title: str, topic: str, user_topic: str = "") -> bool:
    """The academic gate before R5. Used only to top a shortfall up to the minimum."""
    return _title_matches_topic(title, topic)


def _openalex_published_date(work: dict[str, Any]) -> date | None:
    pub_date_str = str(work.get("publication_date") or "")
    if not pub_date_str:
        return None
    try:
        return date.fromisoformat(pub_date_str[:10])
    except ValueError:
        return None


def _years_ago(today: date, years: int) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


def _published_date(item: dict[str, Any], *, as_of: date | None = None) -> date | None:
    first_future: date | None = None
    for key in ("published-print", "published-online", "published", "issued"):
        container = item.get(key)
        if not isinstance(container, dict):
            continue
        parts = container.get("date-parts")
        if not isinstance(parts, list) or not parts or not isinstance(parts[0], list):
            continue
        values = parts[0]
        if not values:
            continue
        try:
            year = int(values[0])
            month = int(values[1]) if len(values) > 1 else 1
            day = int(values[2]) if len(values) > 2 else 1
            parsed = date(year, month, day)
        except (TypeError, ValueError):
            continue
        if as_of is None or parsed <= as_of:
            return parsed
        if first_future is None:
            first_future = parsed
    return first_future


_WEB_TITLE_PREFIX_RE = re.compile(r"^\s*(?:\[pdf\]|\(pdf\))\s*", re.IGNORECASE)
_WEB_TITLE_SUFFIX_RE = re.compile(r"\s+(?:-|–|—|\|)\s+[^-|–—|]{2,40}\s*$")
_WEB_TITLE_ELLIPSIS_RE = re.compile(r"(?:\.{3}|…)\s*$")
_WEB_TITLE_LAST_CHUNK_RE = re.compile(r"\s+\S+\s*$")
_WHOLE_TITLE_TIER = 2


def _strip_web_title_candidates(title: str) -> list[tuple[int, str]]:
    whole = _WEB_TITLE_PREFIX_RE.sub("", title.strip()).strip()
    if not whole:
        return []
    candidates = [(_WHOLE_TITLE_TIER, whole)]
    current = whole
    for tier in (1, 0):
        shortened = _WEB_TITLE_SUFFIX_RE.sub("", current).strip()
        if not shortened or shortened == current:
            break
        candidates.append((tier, shortened))
        current = shortened
    return candidates


def _crossref_web_title_rank(
    web_title: str, candidate_title: str
) -> tuple[int, int, float] | None:
    cand_tokens = _WORD_PATTERN.findall(candidate_title.lower())
    if not cand_tokens:
        return None
    cand_compact = "".join(cand_tokens)
    for tier, stripped in _strip_web_title_candidates(web_title):
        ellipsis = _WEB_TITLE_ELLIPSIS_RE.search(stripped)
        if ellipsis:
            before_cut = stripped[: ellipsis.start()].rstrip()
            without_last = _WEB_TITLE_LAST_CHUNK_RE.sub("", before_cut).strip()
            prefix_tokens = _WORD_PATTERN.findall(without_last.lower())
            if (
                len(prefix_tokens) >= 4
                and cand_tokens[: len(prefix_tokens)] == prefix_tokens
            ):
                ratio = SequenceMatcher(
                    None,
                    " ".join(prefix_tokens),
                    " ".join(cand_tokens),
                ).ratio()
                return (tier, 1, ratio)
            continue
        web_tokens = _WORD_PATTERN.findall(stripped.lower())
        if not web_tokens:
            continue
        if web_tokens == cand_tokens:
            ratio = SequenceMatcher(
                None, stripped.lower(), candidate_title.lower()
            ).ratio()
            return (tier, 1, ratio)
        if "".join(web_tokens) == cand_compact:
            ratio = SequenceMatcher(
                None, stripped.lower(), candidate_title.lower()
            ).ratio()
            return (tier, 0, ratio)
    return None


def _resolve_crossref_item(
    result: dict[str, Any],
    crossref: CrossrefClient,
) -> tuple[dict[str, Any] | None, str]:
    title = _plain_latex(_clean_text(str(result.get("title", ""))))
    link = str(result.get("link", ""))
    snippet = str(result.get("snippet", ""))

    best_item: dict[str, Any] | None = None
    best_rank: tuple[int, int, float] | None = None
    doi = _extract_doi(link, snippet)
    if doi:
        item = crossref.lookup_doi(doi)
        if item:
            rank = _crossref_web_title_rank(title, _crossref_title(item))
            if rank is not None:
                if rank[0] == _WHOLE_TITLE_TIER:
                    return item, ""
                best_item = item
                best_rank = rank

    for item in crossref.search_title(title):
        rank = _crossref_web_title_rank(title, _crossref_title(item))
        if rank is not None and (best_rank is None or rank > best_rank):
            best_item = item
            best_rank = rank
    if best_item is not None:
        return best_item, ""
    last_error = getattr(crossref, "last_error", None)
    detail = f"; last Crossref error: {last_error}" if last_error else ""
    return None, f"no Crossref metadata matched title {title!r}{detail}"


def _academic_source(
    result: dict[str, Any],
    source_id: str,
    crossref: CrossrefClient,
    accessed_date: date,
    research_topic: str,
    *,
    aliases: Sequence[str] = (),
    user_topic: str = "",
) -> tuple[EvidenceSource | None, str]:
    item, reason = _resolve_crossref_item(result, crossref)
    if item is None:
        return None, reason
    doi = str(item.get("DOI", "")).lower().strip()
    title = _crossref_title(item)
    publisher = _clean_text(str(item.get("publisher", "")))
    if not doi or not title or not publisher:
        return None, "Crossref record lacks DOI, title, or publisher"
    validation_topics = tuple(dict.fromkeys((research_topic, *aliases)))
    if not any(
        _academic_title_matches(title, validation_topic, user_topic)
        for validation_topic in validation_topics
    ):
        return None, (
            "Crossref title is not relevant to research topic or its retrieval "
            f"aliases: {title!r}"
        )

    result_dois = {
        candidate
        for candidate in (
            _extract_doi(str(result.get("link", ""))),
            _extract_doi(str(result.get("snippet", ""))),
        )
        if candidate is not None
    }
    conflicting_dois = sorted(candidate for candidate in result_dois if candidate != doi)
    if conflicting_dois:
        return None, (
            "search result snippet or URL cites a different DOI: "
            + ", ".join(conflicting_dois)
        )

    abstract = item.get("abstract")
    crossref_abstract = _plain_latex(_clean_text(abstract)) if isinstance(abstract, str) else ""
    snippet = str(result.get("snippet", ""))
    if (
        len(crossref_abstract) < _ABSTRACT_MIN_CHARS
        and re.search(r"(?:https?://)?doi\.org", snippet, flags=re.IGNORECASE)
        and _extract_doi(snippet) is None
    ):
        return None, "search snippet contains a truncated or unverifiable DOI reference"
    if len(crossref_abstract) >= _ABSTRACT_MIN_CHARS:
        evidence_summary = _bounded_abstract(crossref_abstract)
        summary_basis = "Crossref abstract"
        summary_source = "abstract"
    else:
        evidence_summary = _safe_summary(snippet, title)
        summary_basis = "DOI-consistent search snippet"
        summary_source = "search_snippet"
    published = _published_date(item, as_of=accessed_date)
    if published and published > accessed_date:
        return None, "Crossref publication date is in the future"
    cited = int(item.get("is-referenced-by-count") or 0)
    days_since_pub = (accessed_date - published).days if published else None
    if cited == 0 and (days_since_pub is None or days_since_pub > _ZERO_CITATION_RECENCY_DAYS):
        credibility_tier = "medium"
        credibility_reason = (
            f"DOI, title, and topic matched; evidence summary uses {summary_basis}. "
            f"0 citations {_zero_citation_age_clause(days_since_pub)} — treat findings conservatively; "
            "independent corroboration recommended."
        )
    else:
        credibility_tier = "high"
        credibility_reason = (
            f"DOI, title, and topic matched; evidence summary uses {summary_basis}."
        )
    if _is_predatory_publisher(publisher):
        credibility_tier = "low"
        credibility_reason = (
            f"Publisher '{publisher}' appears on predatory/low-quality journal lists. "
            "Findings should not be cited without independent corroboration."
        )
    elif _is_borderline_publisher(publisher):
        credibility_tier = "medium"
        credibility_reason = (
            f"Publisher '{publisher}' operates legitimate journals but is flagged for "
            "volume/speed issues; verify the specific journal's impact factor."
        )
    # Crossref types preprints as "posted-content".
    credibility_tier, credibility_reason = _grade_unreviewed(
        credibility_tier, credibility_reason, doi=doi, publisher=publisher, cited=cited,
        work_type=str(item.get("type") or "") or None,
    )
    return (
        EvidenceSource(
            source_id=source_id,
            title=title,
            url=f"https://doi.org/{doi}",
            doi=doi,
            publisher=publisher,
            published_date=published,
            accessed_date=accessed_date,
            source_type="academic_paper",
            credibility_tier=credibility_tier,
            credibility_reason=credibility_reason,
            evidence_summary=evidence_summary,
            summary_source=summary_source,
            citation_count=cited if cited > 0 else None,
        ),
        "",
    )




def _topic_tail_words(topic: str, *, min_len: int = 5) -> set[str]:
    """Return substantive words from the tail part of a topic (after first preposition).

    'CAR-T cell therapy for solid tumors' → {'solid', 'tumors'}
    'solid-state batteries for electric vehicles' → {'electric', 'vehicles'}
    'perovskite solar cells' → set()  (no preposition)

    Used to tighten domain-specific filters when a topic has a 'for X' structure
    so that broad-category sources (e.g. generic 'CAR-T market' reports) are
    rejected when the research question is specifically about a sub-indication.
    """
    words = topic.split()
    for i, word in enumerate(words):
        if word.lower() in _TOPIC_PREPOSITIONS:
            tail = " ".join(words[i + 1:])
            return {
                w for w in _WORD_PATTERN.findall(tail.lower())
                if len(w) >= min_len and w not in _TOPIC_STOPWORDS
            }
    return set()


def _openalex_abstract(work: dict[str, Any]) -> str:
    """Reconstruct abstract from OpenAlex inverted-index format."""
    inverted = work.get("abstract_inverted_index")
    if not isinstance(inverted, dict) or not inverted:
        return ""
    positions: dict[int, str] = {}
    for word, pos_list in inverted.items():
        if isinstance(pos_list, list):
            for pos in pos_list:
                positions[int(pos)] = word
    return " ".join(positions[i] for i in sorted(positions))


def _openalex_topic_relevant(work: dict[str, Any], research_topic: str) -> bool | None:
    """Check if a paper's OpenAlex topic labels match the research topic.

    Returns:
        True  — at least one high-confidence topic label overlaps the core phrase
        False — topic labels present but none match (paper is off-topic)
        None  — no topic data; caller should fall back to title-based check
    """
    raw_topics = work.get("topics") or []
    confident_labels = [
        t["display_name"]
        for t in raw_topics
        if isinstance(t, dict) and t.get("display_name")
        and float(t.get("score", 0)) >= 0.5
    ]
    if not confident_labels:
        return None

    core = _topic_core_phrase(research_topic)
    core_words = _WORD_PATTERN.findall(core.lower())
    core_bigrams = {
        f"{core_words[i]} {core_words[i + 1]}"
        for i in range(len(core_words) - 1)
    }
    # Fall back to meaningful single tokens when core is only one word
    core_tokens = {w for w in core_words if len(w) >= 4}

    for label in confident_labels:
        label_words = _WORD_PATTERN.findall(label.lower())
        if core_bigrams:
            label_bigrams = {
                f"{label_words[i]} {label_words[i + 1]}"
                for i in range(len(label_words) - 1)
            }
            if core_bigrams & label_bigrams:
                return True
        elif core_tokens & set(label_words):
            return True

    # Bigram pass missed — OpenAlex may use different term order or phrasing.
    # Use all core words of length >= 8 as anchors (OR logic). This recovers
    # multi-word biomedical topics where several medium-length words are each
    # more informative than the single longest: e.g. "neoantigen"(10) +
    # "vaccines"(8) together cover more synonymous topic phrasings than either
    # alone.  The len >= 8 threshold keeps short generic words like "lithium"(7)
    # out of the anchor set, preserving the solid-state / SEI-paper boundary
    # ("batteries"(9) is still the only anchor, absent from SEI topic labels).
    if core_words:
        anchor_tokens = {w for w in core_words if len(w) >= 8}
        if not anchor_tokens:          # all core words are short — use the longest
            anchor_tokens = {max(core_words, key=len)}
        all_label_words: set[str] = set()
        for label in confident_labels:
            all_label_words.update(_WORD_PATTERN.findall(label.lower()))
        if anchor_tokens & all_label_words:
            return True

    return False


_ELEMENTS_BY_NAME = {
    "lithium": "Li",
    "sodium": "Na",
    "potassium": "K",
    "magnesium": "Mg",
    "calcium": "Ca",
    "zinc": "Zn",
    "aluminium": "Al",
    "aluminum": "Al",
    "iron": "Fe",
    "nickel": "Ni",
    "cobalt": "Co",
    "manganese": "Mn",
    "vanadium": "V",
    "titanium": "Ti",
    "copper": "Cu",
    "silicon": "Si",
    "tin": "Sn",
    "tantalum": "Ta",
    "niobium": "Nb",
    "zirconium": "Zr",
    "lanthanum": "La",
    "germanium": "Ge",
    "rubidium": "Rb",
    "caesium": "Cs",
    "cesium": "Cs",
    "uranium": "U",
    "thorium": "Th",
    "plutonium": "Pu",
    "platinum": "Pt",
    "iridium": "Ir",
    "ruthenium": "Ru",
    "palladium": "Pd",
    "hydrogen": "H",
    "sulfur": "S",
    "sulphur": "S",
}
_ELEMENT_NAME_PATTERN = re.compile(r"\b(?:" + "|".join(_ELEMENTS_BY_NAME) + r")\b")
# Other standalone symbols are too easily confused with ordinary text.
_ELEMENT_SYMBOL_PATTERN = re.compile(r"\b(?:Li|Na|Mg|Zn|Al)")

# "iron-air", "Li-ion", "sodium ion". Titles use many different hyphens.
_BATTERY_PAIR_PATTERN = re.compile(
    r"\b((?i:" + "|".join(_ELEMENTS_BY_NAME) + r")|Li|Na|K|Mg|Ca|Zn|Al|Fe)[ \-\u2010-\u2015\u2212]((?i:air|ion))\b"
)


def _battery_pairs(text: str) -> set[str]:
    """Return the pairs of an element and "air" or "ion" in the text, as "Fe-air"."""
    return {
        f"{_ELEMENTS_BY_NAME.get(element.lower(), element)}-{partner.lower()}"
        for element, partner in _BATTERY_PAIR_PATTERN.findall(text)
    }


def _elements_named(text: str) -> set[str]:
    """Recognize whole element names and selected symbols at the start of a word."""
    elements = {_ELEMENTS_BY_NAME[name] for name in _ELEMENT_NAME_PATTERN.findall(text.lower())}
    for match in _ELEMENT_SYMBOL_PATTERN.finditer(text):
        # A digit or a capital can continue a formula (Na3PS4, LiCoO2).
        if not text[match.end():match.end() + 1].islower():
            elements.add(match.group())
    return elements


def _other_element_only(title: str, abstract: str, topic: str) -> set[str]:
    """Return conflicting title elements if the paper never names a topic element."""
    topic_elements = _elements_named(topic)
    if not topic_elements:
        return set()
    title_elements = _elements_named(title)
    if not title_elements or title_elements & topic_elements or _elements_named(abstract) & topic_elements:
        return set()
    return title_elements


def _other_element_rejection(title: str, abstract: str, topic: str) -> str:
    # A generic phrase such as "solid state" can pass the title gate. Refuse a
    # named competing chemistry before it takes a slot that an alias or a
    # later lane could fill. Each converter supplies its own search phrase.
    elements = _other_element_only(title, abstract, topic)
    if elements:
        return f"paper names {', '.join(sorted(elements))} and not the topic's element: {title!r}"
    # A zinc-air paper can name iron as its catalyst and still not be about iron-air.
    topic_pairs, title_pairs = _battery_pairs(topic), _battery_pairs(title)
    if topic_pairs and title_pairs and not topic_pairs & (title_pairs | _battery_pairs(abstract)):
        return f"paper is about {', '.join(sorted(title_pairs))} and not the topic's {', '.join(sorted(topic_pairs))}: {title!r}"
    return ""


def _academic_source_from_openalex(
    work: dict[str, Any],
    source_id: str,
    accessed_date: date,
    research_topic: str,
    *,
    s2_client: SemanticScholarClient | None = None,
    user_topic: str = "",
    title_gate: Callable[[str, str, str], bool] | None = None,
) -> tuple[EvidenceSource | None, str]:
    title = _plain_latex(_clean_text(str(work.get("title") or "")))
    doi_raw = str(work.get("doi") or "").lower().strip()
    # OpenAlex returns DOIs as full URLs: "https://doi.org/10.xxxx/..."
    if doi_raw.startswith("https://doi.org/"):
        doi = doi_raw[len("https://doi.org/"):]
    elif doi_raw.startswith("http://doi.org/"):
        doi = doi_raw[len("http://doi.org/"):]
    else:
        doi = doi_raw

    if not title:
        return None, "OpenAlex work has no title"
    # OpenAlex indexes peer-review meta-documents as separate works; their titles
    # quote the paper they concern. A prefix alone also matches genuine review articles,
    # so unquoted titles must reach the ordinary relevance and abstract checks.
    _PEER_REVIEW_PREFIXES = (
        "Review for ", "Decision letter for ", "Author response for ",
        "Review of ", "Peer review of ", "Peer review for ",
    )
    _PEER_REVIEW_QUOTES = ('"', "'", "“", "‘", "„", "«")
    if any(
        title.startswith(pfx) and title[len(pfx):len(pfx) + 1] in _PEER_REVIEW_QUOTES
        for pfx in _PEER_REVIEW_PREFIXES
    ):
        return None, f"OpenAlex peer-review artifact (not a paper): {title!r}"
    if not doi:
        return None, f"OpenAlex work has no DOI: {title!r}"
    topic_match = _openalex_topic_relevant(work, research_topic)
    # Always require a title match regardless of OpenAlex topic classification.
    # topic_match=True only means OpenAlex field labels overlap (e.g. "Manufacturing"),
    # which is too broad — a generic manufacturing paper should not pass title check.
    if not (title_gate or _academic_title_matches)(title, research_topic, user_topic):
        if topic_match is True:
            return None, f"OpenAlex topic matched broadly but title is off-topic: {title!r}"
        elif topic_match is False:
            return None, f"OpenAlex topics indicate off-topic paper: {title!r}"
        else:
            return None, f"OpenAlex title not relevant to topic: {title!r}"

    abstract = _plain_latex(_openalex_abstract(work))
    unanswered: str | None = None
    if len(abstract) < 60 and s2_client is not None:
        # OpenAlex serves no abstract for Elsevier works. Measured 2026-11-27
        # on the warehouse-roof cooling topic: of the first 27 recent works
        # OpenAlex listed, 18 had none, 15 of them Elsevier. Semantic Scholar
        # answered "abstract": null for the two Elsevier ones it answered at
        # all (HTTP 429 for the rest), and Crossref had none for the seven
        # Elsevier and Springer ones checked. That is a real absence and the
        # paper stays out; AGENTS.md records why abstracts are not scraped
        # from publisher pages. A lookup S2 did not answer is not an absence,
        # and the note says so instead of "0 chars".
        lookup = getattr(s2_client, "lookup_abstract", None)
        if lookup is not None:
            fetched, unanswered = lookup(doi)
        else:
            fetched = s2_client.get_abstract_by_doi(doi)
        fetched = _plain_latex(fetched)
        abstract = fetched if len(fetched) >= len(abstract) else abstract
    if len(abstract) < 60:
        if unanswered:
            # Worded so /api/health/retrieval does not read one paper's lookup
            # as its lane giving up (retrieval_health._FAILURE_NOTE).
            return None, (
                f"abstract too thin ({len(abstract)} chars; Semantic Scholar did not answer: "
                f"{unanswered}): {title!r}"
            )
        return None, f"abstract too thin ({len(abstract)} chars): {title!r}"
    element_rejection = _other_element_rejection(title, abstract, research_topic)
    if element_rejection:
        return None, element_rejection

    primary = work.get("primary_location") or {}
    source_meta = primary.get("source") or {}
    publisher = _clean_text(str(source_meta.get("display_name") or ""))
    if not publisher:
        publisher = "OpenAlex"

    pub_date_str = str(work.get("publication_date") or "")
    published: date | None = None
    try:
        if pub_date_str:
            published = date.fromisoformat(pub_date_str[:10])
            if published > accessed_date:
                return None, f"OpenAlex publication date in future: {pub_date_str}"
    except ValueError:
        pass

    cited = int(work.get("cited_by_count") or 0)
    days_since_pub = (accessed_date - published).days if published else None
    # Sparse abstract (60–119 chars) → downgrade to medium credibility so agents
    # treat this source conservatively.  Full abstracts keep "high".
    summary_sparse = len(abstract) < 120
    if summary_sparse:
        credibility_tier: str = "medium"
        credibility_reason = (
            f"OpenAlex record: DOI resolves; journal record (peer-review status not independently verified), "
            f"{_format_citations(cited)}. Brief evidence summary — detailed findings may be limited."
        )
    elif cited == 0 and days_since_pub is not None and days_since_pub <= _ZERO_CITATION_RECENCY_DAYS:
        credibility_tier = "high"
        credibility_reason = (
            "OpenAlex record: DOI resolves; journal record (peer-review status not independently verified). "
            f"Newly published ({_newly_published_age(days_since_pub)}); 0 citations is expected, "
            "not a quality signal."
        )
    elif cited == 0 and (days_since_pub is None or days_since_pub > _ZERO_CITATION_RECENCY_DAYS):
        credibility_tier = "medium"
        credibility_reason = (
            "OpenAlex record: DOI resolves; journal record (peer-review status not independently verified). "
            f"0 citations {_zero_citation_age_clause(days_since_pub)} — treat findings conservatively; "
            "independent corroboration recommended."
        )
    else:
        credibility_tier = "high"
        credibility_reason = (
            f"OpenAlex record: DOI resolves; journal record (peer-review status not independently verified), "
            f"{_format_citations(cited)}."
        )
    # Publisher quality override: downgrade regardless of citation count.
    if _is_predatory_publisher(publisher):
        credibility_tier = "low"
        credibility_reason = (
            f"Publisher '{publisher}' appears on predatory/low-quality journal lists. "
            "Findings should not be cited without independent corroboration."
        )
    elif _is_borderline_publisher(publisher):
        credibility_tier = "medium"
        credibility_reason = (
            f"Publisher '{publisher}' operates legitimate journals but is flagged for "
            "volume/speed issues; verify the specific journal's impact factor."
        )
    credibility_tier, credibility_reason = _grade_unreviewed(
        credibility_tier, credibility_reason, doi=doi, publisher=publisher, cited=cited,
        work_type=str(work.get("type") or "") or None,
        source_type=str(source_meta.get("type") or "") or None,
    )
    return (
        EvidenceSource(
            source_id=source_id,
            title=title,
            url=f"https://doi.org/{doi}",
            doi=doi,
            publisher=publisher,
            published_date=published,
            accessed_date=accessed_date,
            source_type="academic_paper",
            credibility_tier=credibility_tier,
            credibility_reason=credibility_reason,
            evidence_summary=_bounded_abstract(abstract),
            summary_source="abstract",
            citation_count=cited,
        ),
        "",
    )


def _academic_source_from_s2(
    paper: dict[str, Any],
    source_id: str,
    accessed_date: date,
    research_topic: str,
    *,
    user_topic: str = "",
    title_gate: Callable[[str, str, str], bool] | None = None,
) -> tuple[EvidenceSource | None, str]:
    title = _plain_latex(_clean_text(str(paper.get("title") or "")))
    abstract = _plain_latex(_clean_text(str(paper.get("abstract") or "")))
    external_ids = paper.get("externalIds") or {}
    doi = str(external_ids.get("DOI") or "").lower().strip()

    if not title:
        return None, "Semantic Scholar paper has no title"
    if not doi:
        return None, f"S2 paper has no DOI: {title!r}"
    if not (title_gate or _academic_title_matches)(title, research_topic, user_topic):
        return None, f"S2 title not relevant to topic: {title!r}"
    if len(abstract) < 60:
        return None, f"S2 abstract too thin ({len(abstract)} chars): {title!r}"
    element_rejection = _other_element_rejection(title, abstract, research_topic)
    if element_rejection:
        return None, element_rejection

    venue = paper.get("publicationVenue") or {}
    publisher = _clean_text(str(venue.get("name") or ""))
    if not publisher:
        publisher = "Semantic Scholar"

    pub_date_str = str(paper.get("publicationDate") or "")
    pub_year = paper.get("year")
    published: date | None = None
    try:
        if pub_date_str:
            published = date.fromisoformat(pub_date_str[:10])
        elif pub_year:
            published = date(int(pub_year), 1, 1)
        if published and published > accessed_date:
            return None, f"S2 publication date in future: {pub_date_str or pub_year}"
    except (ValueError, TypeError):
        pass

    cited = int(paper.get("citationCount") or 0)
    summary_sparse = len(abstract) < 120
    credibility_tier, credibility_reason = _grade_unreviewed(
        "medium" if summary_sparse else "high",
        f"Semantic Scholar record: DOI resolves; journal record "
        f"(peer-review status not independently verified), "
        f"{_format_citations(cited)}."
        + (" Brief evidence summary — detailed findings may be limited." if summary_sparse else ""),
        doi=doi, publisher=publisher, cited=cited, publisher_is_venue=True,
    )
    return (
        EvidenceSource(
            source_id=source_id,
            title=title,
            url=f"https://doi.org/{doi}",
            doi=doi,
            publisher=publisher,
            published_date=published,
            accessed_date=accessed_date,
            source_type="academic_paper",
            credibility_tier=credibility_tier,
            credibility_reason=credibility_reason,
            evidence_summary=_bounded_abstract(abstract),
            summary_source="abstract",
            citation_count=cited,
        ),
        "",
    )


def _academic_source_from_arxiv(
    record: dict[str, Any],
    source_id: str,
    accessed_date: date,
    research_topic: str,
    *,
    user_topic: str = "",
    title_gate: Callable[[str, str, str], bool] | None = None,
) -> tuple["EvidenceSource | None", str]:
    title    = _plain_latex(_clean_text(record.get("title") or ""))
    abstract = _plain_latex(_clean_text(record.get("abstract") or ""))
    arxiv_url = str(record.get("arxiv_url") or "").strip()
    doi       = str(record.get("doi") or "").strip()
    pub_date_str = str(record.get("pub_date") or "")
    authors   = str(record.get("authors") or "arXiv")

    if not title:
        return None, "arXiv record has no title"
    if not arxiv_url and not doi:
        return None, f"arXiv record has no URL: {title!r}"
    if not (title_gate or _academic_title_matches)(title, research_topic, user_topic):
        return None, f"arXiv title not relevant to topic: {title!r}"
    if len(abstract) < 60:
        return None, f"arXiv abstract too thin ({len(abstract)} chars): {title!r}"
    element_rejection = _other_element_rejection(title, abstract, research_topic)
    if element_rejection:
        return None, element_rejection

    published: date | None = None
    try:
        if pub_date_str:
            published = date.fromisoformat(pub_date_str[:10])
            if published > accessed_date:
                return None, f"arXiv publication date in future: {pub_date_str}"
    except ValueError:
        pass

    # Papers with a published DOI are peer-reviewed; preprints only get medium.
    if doi:
        url = f"https://doi.org/{doi}"
        credibility_tier = "high"
        credibility_reason = (
            f"arXiv preprint that also carries a DOI ({doi}), which usually means a "
            "journal version exists — but the DOI alone does not establish that, "
            "and the text indexed here is the preprint."
        )
    else:
        url = arxiv_url
        credibility_tier = "medium"
        credibility_reason = (
            "arXiv preprint — not yet peer-reviewed; "
            "corroborate with published literature before citing as definitive."
        )

    summary_sparse = len(abstract) < 120
    if summary_sparse:
        credibility_tier = "medium"
        credibility_reason += " Brief abstract."

    return (
        EvidenceSource(
            source_id=source_id,
            title=title,
            url=url,
            doi=doi or None,
            publisher=authors,
            published_date=published,
            accessed_date=accessed_date,
            source_type="academic_paper",
            credibility_tier=credibility_tier,
            credibility_reason=credibility_reason,
            evidence_summary=_bounded_abstract(abstract),
            summary_source="abstract",
            citation_count=None,
        ),
        "",
    )


def _academic_source_from_pubmed(
    record: dict[str, Any],
    source_id: str,
    accessed_date: date,
    research_topic: str,
    *,
    user_topic: str = "",
    title_gate: Callable[[str, str, str], bool] | None = None,
) -> tuple["EvidenceSource | None", str]:
    title    = _plain_latex(_clean_text(record.get("title") or ""))
    abstract = _plain_latex(_clean_text(record.get("abstract") or ""))
    doi      = str(record.get("doi") or "").lower().strip()
    pmid     = str(record.get("pmid") or "").strip()
    journal  = str(record.get("journal") or "PubMed").strip()
    pub_date_str = str(record.get("pub_date") or "")

    if not title:
        return None, "PubMed record has no title"
    if not (doi or pmid):
        return None, f"PubMed record has no DOI or PMID: {title!r}"
    if not (title_gate or _academic_title_matches)(title, research_topic, user_topic):
        return None, f"PubMed title not relevant to topic: {title!r}"
    if len(abstract) < 60:
        return None, f"PubMed abstract too thin ({len(abstract)} chars): {title!r}"
    element_rejection = _other_element_rejection(title, abstract, research_topic)
    if element_rejection:
        return None, element_rejection

    published: date | None = None
    try:
        if pub_date_str:
            published = date.fromisoformat(pub_date_str[:10])
            if published > accessed_date:
                return None, f"PubMed publication date in future: {pub_date_str}"
    except ValueError:
        pass

    url = f"https://doi.org/{doi}" if doi else f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
    summary_sparse = len(abstract) < 120
    return (
        EvidenceSource(
            source_id=source_id,
            title=title,
            url=url,
            doi=doi or None,
            publisher=journal,
            published_date=published,
            accessed_date=accessed_date,
            source_type="academic_paper",
            credibility_tier="medium" if summary_sparse else "high",
            credibility_reason=(
                f"Indexed in PubMed ({journal}). Indexing covers editorials, letters and "
                "comments as well as research articles, so it does not by itself "
                "establish that this record was peer reviewed."
                + (" Brief evidence summary." if summary_sparse else "")
            ),
            evidence_summary=_bounded_abstract(abstract),
            summary_source="abstract",
            citation_count=None,
        ),
        "",
    )


def _patent_source_from_lens(
    record: dict[str, Any],
    source_id: str,
    accessed_date: date,
    research_topic: str,
) -> tuple["EvidenceSource | None", str]:
    biblio  = record.get("biblio") or {}
    pub_ref = biblio.get("publication_reference") or {}

    # title is [{text, lang}, ...] inside biblio.invention_title
    title_data = biblio.get("invention_title") or []
    title = ""
    if isinstance(title_data, list):
        for t in title_data:
            if isinstance(t, dict) and t.get("lang", "").upper() == "EN":
                title = _clean_text(t.get("text") or "")
                break
        if not title and title_data:
            first = title_data[0]
            title = _clean_text(first.get("text") or "" if isinstance(first, dict) else str(first))
    else:
        title = _clean_text(str(title_data))

    if not title:
        return None, "Lens patent has no title"

    abstract_data = record.get("abstract") or []
    abstract = ""
    if isinstance(abstract_data, list):
        for a in abstract_data:
            if isinstance(a, dict) and a.get("lang", "").upper() == "EN":
                abstract = _clean_text(a.get("text") or "")
                break
        if not abstract and abstract_data:
            first = abstract_data[0]
            abstract = _clean_text(first.get("text") or "" if isinstance(first, dict) else str(first))
    else:
        abstract = _clean_text(str(abstract_data))

    lens_id     = str(record.get("lens_id") or "").strip()
    doc_num     = str(pub_ref.get("doc_number") or "").strip()
    jurisdiction = str(pub_ref.get("jurisdiction") or record.get("jurisdiction") or "").strip()
    kind        = str(pub_ref.get("kind") or "").strip()
    pub_num     = f"{jurisdiction}{doc_num}{kind}" if doc_num else ""

    if not lens_id:
        return None, f"Lens patent has no lens_id: {title!r}"
    if not _title_matches_topic(title, research_topic):
        return None, f"Lens patent title not relevant to topic: {title!r}"
    if (
        _BATTERY_FREE_PATTERN.search(research_topic)
        and _patent_title_score(title, research_topic) < 2
    ):
        return None, f"Lens patent title not relevant to battery-free topic: {title!r}"

    parties = biblio.get("parties") or {}
    applicant_list = parties.get("applicants") or []
    applicants: list[str] = []
    if isinstance(applicant_list, list):
        for a in applicant_list:
            if isinstance(a, dict):
                name = ((a.get("extracted_name") or {}).get("value") or "").strip()
                if not name:
                    name = (a.get("name") or "").strip()
                if name:
                    applicants.append(name)
    publisher = "; ".join(applicants[:3]) if applicants else "Patent Applicant"

    pub_date_str = str(pub_ref.get("date") or "").strip()
    published: date | None = None
    try:
        if pub_date_str:
            published = date.fromisoformat(pub_date_str[:10])
    except ValueError:
        pass

    evidence = abstract or f"Patent {pub_num or lens_id}: {title}."
    if len(evidence) < _ABSTRACT_MIN_CHARS:
        evidence = f"Patent record: {title}."

    pub_year = published.year if published else "unknown"
    return (
        EvidenceSource(
            source_id=source_id,
            title=title,
            url=f"https://lens.org/lens/patent/{lens_id}",
            doi=None,
            publisher=publisher,
            published_date=published,
            accessed_date=accessed_date,
            source_type="patent",
            credibility_tier="high",
            credibility_reason=(
                f"Lens.org patent record: {pub_num or lens_id}; "
                f"applicants: {publisher}; year: {pub_year}. "
                "Legal scope requires full claim review."
            ),
            evidence_summary=_bounded_abstract(evidence),
            # Lens returns the patent's own abstract. Left unset, this record
            # was indistinguishable from a truncated Google Patents extract,
            # which also lands on None — so the field could not answer the one
            # question it exists for.
            summary_source="abstract" if abstract else None,
            citation_count=None,
        ),
        "",
    )


_COUNTRY_SECOND_LEVEL_LABELS = frozenset({"gov", "go", "co", "com", "ac", "edu", "org", "net"})


def _format_citations(count: int) -> str:
    return "1 citation" if count == 1 else f"{count:,} citations"


def _zero_citation_age_clause(days_since_pub: int | None) -> str:
    if days_since_pub is None:
        return "after publication date unknown"
    if days_since_pub >= 365:
        years = days_since_pub // 365
        unit = "year" if years == 1 else "years"
        return f"{years} {unit} after publication"
    unit = "day" if days_since_pub == 1 else "days"
    return f"{days_since_pub} {unit} after publication"


def _newly_published_age(days_since_pub: int) -> str:
    unit = "day" if days_since_pub == 1 else "days"
    return f"{days_since_pub} {unit} ago"


def _site_label(host: str) -> tuple[str, bool]:
    """The host's site label and whether it is a government/regulator host.

    The label is the second-level domain, or the third-level label for a
    country second-level domain (``example.co.uk``) and for ``europa.eu``
    hosts. A host with fewer than two labels has no site label ("").
    """
    labels = [part for part in host.strip().lower().rstrip(".").removeprefix("www.").split(".") if part]
    if len(labels) < 2:
        return "", False
    tld = labels[-1]
    sld = labels[-2]
    has_country_sld = len(labels) >= 3 and len(tld) == 2 and sld in _COUNTRY_SECOND_LEVEL_LABELS
    has_europa_eu = len(labels) >= 3 and tld == "eu" and sld == "europa"
    site_label = labels[-3] if (has_country_sld or has_europa_eu) else sld
    is_gov_or_regulator = (
        tld in {"gov", "int"}
        or (has_country_sld and sld in {"gov", "go"})
        or has_europa_eu
    )
    return site_label, is_gov_or_regulator


# Hosts whose publisher name is not their site label: the label of market.us is
# "market" (#1072), and the label of patents.google.com is "google" (#997).
_PUBLISHER_NAME_BY_HOST = {
    "market.us": "Market.us",
    "patents.google.com": "Google Patents",
}


def _publisher_for_host(host: str) -> str:
    named = _PUBLISHER_NAME_BY_HOST.get(
        host.strip().lower().rstrip(".").removeprefix("www.")
    )
    if named:
        return named
    site_label, is_gov_or_regulator = _site_label(host)
    if not site_label:
        return host
    if is_gov_or_regulator and len(site_label) <= 4 and "-" not in site_label:
        return site_label.upper()
    return site_label.replace("-", " ").title()


def _title_matches_site_name(title: str, host: str) -> str | None:
    """If title ends with a site-name separator (' | ', ' - ', ' – ', ' — ')
    and Name matches the host's site label (ignoring an optional leading 'The '
    and a trailing '®' or '™'), return Name as written, without the mark.
    Otherwise return None."""
    separators = (" | ", " - ", " – ", " — ")
    best_idx = -1
    best_sep = ""
    for sep in separators:
        idx = title.rfind(sep)
        if idx > best_idx:
            best_idx = idx
            best_sep = sep
    if best_idx < 0:
        return None
    name_part = title[best_idx + len(best_sep) :].strip()
    # A site name written with its mark ("Market Research Reports®") is the
    # same name without it (#1072); another site's marked name still has to
    # match this host's label below.
    if name_part.endswith(("®", "™")):
        name_part = name_part[:-1].rstrip()
    if not name_part:
        return None

    def _clean(value: str) -> str:
        return value.replace(" ", "").replace("-", "").replace(".", "").lower()

    cleaned_name = _clean(name_part)
    cleaned_without_the = _clean(name_part[4:]) if name_part[:4].lower() == "the " else None

    site_label, _is_gov_or_regulator = _site_label(host)
    if not site_label:
        return None

    cleaned_site_label = _clean(site_label)

    if cleaned_name == cleaned_site_label or cleaned_without_the == cleaned_site_label:
        return name_part
    return None


def _host_matches(host: str, domains: set[str]) -> bool:
    normalized = host.removeprefix("www.").lower()
    return any(
        normalized == domain or normalized.endswith(f".{domain}")
        for domain in domains
    )


# A market-size or industry-report release keeps its wording when a news or
# press-wire host carries it. On the 2026-10-18 held-out runs, 40 of the 75
# sources classed as news were such releases, most syndicated on
# finance.yahoo.com. As news they escaped _MARKET_REPORT_SOFT_CAP and satisfied
# the company-news guard, so a run could hold no actual company news. Each
# alternative requires market-estimate wording; a bare amount ("raises $1
# billion") is a commercial event and must not match. Over the 83 distinct
# news and company titles of those runs, the 34 matches were all estimates and
# the 49 non-matches were company or news items.
_MARKET_ESTIMATE_TITLE = re.compile(
    r"\bmarket(?:\s*[:\-–—]\s*|\s+)(?:size|share|report|research|forecast|analysis|outlook|trends"
    r"|opportunit(?:y|ies))\b"
    r"|\b(?:industry|research)\s+(?:report|research|analysis)\b"
    r"|\bCAGR\b"
    r"|\bmarket\s+(?:is\s+)?(?:worth|poised|projected|expected|estimated|set"
    r"|to\s+(?:reach|hit|surpass|grow|skyrocket))\b"
    r"|市场规模|市场报告|行业报告|研究报告|市场前景|市场分析|复合增长率",
    re.IGNORECASE,
)


# Named because _web_source tells a URL-shape candidate by its note when a
# market-estimate title retypes it, and gives it the market-research note.
_MARKET_RESEARCH_NOTE = "Commercial market estimate with potentially proprietary methodology."
_URL_SHAPE_CANDIDATE_NOTE = (
    "Company-style content candidate inferred from URL shape; ownership "
    "and first-party attribution are unverified. Corroborate claims at "
    "the original source."
)
_ORG_URL_SHAPE_NOTE = (
    "Organisation site (.org) admitted by its URL shape: not a company, and "
    "on none of the approved lists. Corroborate claims at the original source."
)
_NEWS_URL_SHAPE_NOTE = (
    "News-style page inferred from URL shape; the site is on none of the "
    "approved news lists, and its publisher and ownership are unverified. "
    "Corroborate claims at the original source."
)
# Notes of rows typed by URL shape alone. A market-estimate title retypes such
# a row, and the shape's own sentence would then contradict the one in front
# of it, so the row takes the market-research note instead.
_URL_SHAPE_NOTES = frozenset({_URL_SHAPE_CANDIDATE_NOTE, _NEWS_URL_SHAPE_NOTE})
_ORG_HOST = re.compile(r"\.org(?:\.[a-z]{2})?$")
_MARKET_WORD = re.compile(r"\bmarket\b", re.IGNORECASE)


# A paper record in a university repository (Pure): a language segment, then
# "/publications/", then the paper's title, as in orbit.dtu.dk/en/publications/...
# A paper is not market evidence (see _ACADEMIC_PUBLISHER_DOMAINS).
_REPOSITORY_PAPER_PATH = re.compile(r"/[a-z]{2}(?:-[a-z]{2})?/publications/", re.IGNORECASE)
_UNIVERSITY_HOST = re.compile(r"(?:\.edu|\.(?:edu|ac)\.[a-z]{2})$", re.IGNORECASE)
_UNIVERSITY_PAPER_PDF_PATH = re.compile(r"/(?:publications?|papers?)/.+\.pdf$", re.IGNORECASE)
_OSTI_ARTICLE_ID_TITLE = re.compile(
    r"^(?:10\.\d{4,9}/\S+|[a-z][a-z0-9-]{0,15}\.[a-z][a-z0-9-]{0,20}\.[a-z0-9_-]*\d[a-z0-9._-]*)(?:\.pdf)?$",
    re.IGNORECASE,
)
# Paper pages on government hosts that also serve non-paper pages (e.g. NCBI
# /books/ and OSTI reports under /biblio/ and /servlets/purl/). Checked before
# the .gov rules so those other pages stay government sources. A pattern is
# matched from the start of the path, with the query after it: ERIC names the
# record there, EJ for a journal article and ED for everything else.
_GOV_PAPER_PATHS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ncbi.nlm.nih.gov", re.compile(r"/(?:labs/)?pmc/articles/|/pubmed/\d", re.IGNORECASE)),
    ("ouci.dntb.gov.ua", re.compile(r"/(?:[a-z]{2}(?:-[a-z]{2})?/)?works/", re.IGNORECASE)),
    ("osti.gov", re.compile(r"/pages/", re.IGNORECASE)),
    ("par.nsf.gov", re.compile(r"/(?:biblio|servlets/purl)/\d", re.IGNORECASE)),
    ("eric.ed.gov", re.compile(r"/fulltext/EJ\d|/\?(?:.*&)?id=EJ\d", re.IGNORECASE)),
    ("jstage.jst.go.jp", re.compile(r"/article/", re.IGNORECASE)),
    ("kci.go.kr", re.compile(r"/kciportal/ci/sereArticleSearch/", re.IGNORECASE)),
)


def _is_digital_commons_thesis(host: str, path: str, query: str = "") -> bool:
    """A thesis in a university's Digital Commons repository."""
    if not host.lower().removeprefix("www.").startswith("digitalcommons."):
        return False
    lower_path = path.lower()
    if "/etd/" in lower_path:
        return True
    if not lower_path.endswith("/cgi/viewcontent.cgi"):
        return False
    return any(
        name.lower() == "context" and value.lower() == "etd"
        for name, value in parse_qsl(query, keep_blank_values=False)
    )


def _market_source_profile(
    canonical_url: str,
    host: str,
) -> tuple[str, str, str] | None:
    if _host_matches(host, _BLOCKED_MARKET_DOMAINS):
        return None
    if _host_matches(host, _ACADEMIC_PUBLISHER_DOMAINS):
        return None
    if _host_matches(host, _ENCYCLOPEDIA_DOMAINS):
        return (
            "other",
            "low",
            "Encyclopedia entry (tertiary source): useful for named operators and "
            "deployment history; verify each claim against the primary sources it cites.",
        )
    if _host_matches(host, _AUTHORITATIVE_RESEARCH_DOMAINS):
        return (
            "research_institute",
            "high",
            "Authoritative intergovernmental or independent research institution.",
        )
    if _host_matches(host, _NONPROFIT_RESEARCH_DOMAINS):
        return (
            "research_institute",
            "medium",
            "Specialist nonprofit research or advocacy organization; verify primary claims.",
        )
    if _host_matches(host, _THINK_TANK_DOMAINS):
        return (
            "research_institute",
            "medium",
            "Independent policy research institution or think tank; verify primary data sources.",
        )
    if _host_matches(host, _REGULATORY_AUTHORITY_DOMAINS):
        return (
            "government",
            "high",
            "Official medicines or medical-device regulator record.",
        )
    if _host_matches(host, _CLINICAL_REGISTRY_DOMAINS):
        return (
            "research_institute",
            "high",
            "Official or WHO-recognised clinical-trial registry record.",
        )
    parts = urlsplit(canonical_url)
    path_and_query = f"{parts.path}?{parts.query}"
    if any(
        _host_matches(host, {domain}) and pattern.match(path_and_query)
        for domain, pattern in _GOV_PAPER_PATHS
    ):
        return None
    if (
        host.endswith(".gov")
        or re.search(r"\.gov\.[a-z]{2}$", host)
        or host == "europa.eu"
        or host.endswith(".europa.eu")
    ):
        return (
            "government",
            "high",
            "Official government source; authoritative within its stated scope.",
        )
    if any(host.endswith(s) for s in _GOV_SUFFIXES):
        return (
            "government",
            "high",
            "Official government source; authoritative within its stated scope.",
        )
    # Checked after the lists above, so a listed institution's report page
    # under /en/publications/ (such as OECD's) is still accepted.
    if (
        _REPOSITORY_PAPER_PATH.match(parts.path)
        or _is_digital_commons_thesis(host, parts.path, parts.query)
        or (
            _UNIVERSITY_HOST.search(host) is not None
            and _UNIVERSITY_PAPER_PDF_PATH.search(parts.path) is not None
        )
    ):
        return None
    if host.endswith(".edu") or re.search(r"\.edu\.[a-z]{2}$", host):
        return (
            "research_institute",
            "medium",
            "University or academic institution; credible for research outputs, "
            "verify for commercial claims.",
        )
    if _host_matches(host, _STANDARDS_BODY_DOMAINS):
        return (
            "standards_body",
            "high",
            "Official standards organization or standards registry.",
        )
    if _host_matches(host, _REPUTABLE_NEWS_DOMAINS):
        return (
            "reputable_news",
            "medium",
            "Editorial source on the approved general-news list; verify primary claims.",
        )
    if _host_matches(host, _SECONDARY_FINANCIAL_NEWS_DOMAINS):
        return (
            "reputable_news",
            "medium",
            f"Financial news host {host}; content may be syndicated. Hosting does "
            "not establish the original release author or first-party company "
            "provenance. Verify attribution and claims against the original source.",
        )
    if _host_matches(host, _INDUSTRY_NEWS_DOMAINS):
        return (
            "reputable_news",
            "medium",
            "Specialist trade publication; useful but not an independent primary record.",
        )
    if _host_matches(host, _MARKET_RESEARCH_DOMAINS):
        return ("market_report", "medium", _MARKET_RESEARCH_NOTE)
    if _host_matches(host, _CONSULTING_RESEARCH_DOMAINS):
        return (
            "market_report",
            "medium",
            "Major consulting or strategy firm; verify methodology and primary data.",
        )
    if _host_matches(host, _PRESS_RELEASE_DOMAINS):
        return (
            "company_disclosure",
            "medium",
            "Press release wire service; primary for attributed company announcements.",
        )

    path = urlsplit(canonical_url).path.lower()
    if path in {"", "/"} or any(marker in path for marker in _CONTENT_PATH_MARKERS):
        # Preserve the legacy candidate category and admission budget, but a
        # content-shaped URL proves neither company ownership nor authorship.
        # Known secondary news hosts are classified above by DNS boundary.
        # A .org site is not a company, and a /news/ page reads as reporting;
        # both keep the candidate's admission budget (#1025).
        if _ORG_HOST.search(host):
            return ("other", "medium", _ORG_URL_SHAPE_NOTE)
        if "/news/" in path:
            return ("reputable_news", "medium", _NEWS_URL_SHAPE_NOTE)
        return ("company_disclosure", "medium", _URL_SHAPE_CANDIDATE_NOTE)
    return None


# Publication numbers that carry the publication year. Korean grant numbers,
# and the numbers of other offices, can carry a filing year or none at all.
_NUMBER_YEARS = (
    re.compile(r"WO(\d{4})\d{6}(?:[A-Z]\d?)?"),
    re.compile(r"US(20\d{2})\d{7}(?:[A-Z]\d?)?"),
    re.compile(r"KR(?:10|20)?((?:19|20)\d{2})\d{7}(?:[A-Z]\d?)?"),
)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
# A publication-date label and the date directly after it. Each date form has
# one group, for the year.
_LABELLED_PUBLICATION_DATE = re.compile(
    r"(?:Publication Date|Date of Publication|Date of Patent|(?:公布日|公开日|公告日|公開日)期?)"
    r"[\s:：*|]*"
    r"(?:\d{1,2}\.\d{1,2}\.(\d{4})"
    r"|(\d{4})-\d{1,2}-\d{1,2}"
    r"|(\d{4})\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"
    rf"|{_MONTH}\s+\d{{1,2}},\s*(\d{{4}})"
    rf"|\d{{1,2}}\s+{_MONTH}\s+(\d{{4}}))",
    re.IGNORECASE,
)


def _parse_patent_year(url: str, title: str = "", snippet: str = "") -> int | None:
    """The publication year of a patent, or None when the result does not state it.

    The year comes from the publication number or, failing that, from a date
    the search excerpt labels as the publication date. An excerpt's other years
    can be filing or priority dates, or those of cited papers, so they are not
    used. Labelled dates of different years give no answer.
    """
    current_year = date.today().year
    number = publication_number(url, title) or ""
    for pattern in _NUMBER_YEARS:
        match = pattern.fullmatch(number)
        if match and 1990 <= int(match[1]) <= current_year:
            return int(match[1])
    years = {int(next(filter(None, m.groups()))) for m in _LABELLED_PUBLICATION_DATE.finditer(snippet)}
    if len(years) == 1:
        year = years.pop()
        if 1990 <= year <= current_year:
            return year
    return None


def _explicit_search_result_date(
    result: dict[str, Any],
    accessed_date: date,
) -> date | None:
    """Parse only a search API's explicit publication-date metadata.

    Snippet prose is evidence content, not bibliographic metadata. The parser
    intentionally accepts a short allowlist of unambiguous absolute formats;
    relative or locale-ambiguous values remain unknown rather than receiving a
    confident but invented date. Future metadata is ignored as malformed.
    """
    raw = next(
        (
            str(result.get(key) or "").strip()
            for key in ("date", "published_date", "publication_date")
            if str(result.get(key) or "").strip()
        ),
        "",
    )
    if not raw:
        return None

    for fmt in (
        "%Y-%m-%d",
        "%b %d, %Y",
        "%B %d, %Y",
        "%d %b %Y",
        "%d %B %Y",
    ):
        try:
            parsed = datetime.strptime(raw[:32], fmt).date()
        except ValueError:
            continue
        return parsed if parsed <= accessed_date else None

    if re.fullmatch(r"(?:19|20)\d{2}", raw):
        parsed = date(int(raw), 1, 1)
        return parsed if parsed <= accessed_date else None
    return None


_STOP_WORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "for",
    "from", "has", "have", "in", "is", "it", "its", "of", "on", "or",
    "that", "the", "their", "there", "these", "they", "this", "to",
    "was", "were", "which", "with",
})

# Generic experimental terms that appear in virtually every empirical paper
# regardless of domain (e.g. "process parameters" matches Al-alloy drilling
# and CFRP autoclave curing equally).  Excluded from keyword relevance scoring
# so only domain-specific terms contribute to source relevance.  "using" and
# "used" belong here too: they occur in almost every abstract, so counting
# them let papers reach the relevance limit on those words alone.  They must
# not go in _STOP_WORDS instead, because _topic_bigrams drops stop words
# before pairing the rest and would invent bigrams the topic does not have.
_EXPERIMENTAL_NOISE_TERMS: frozenset[str] = frozenset({
    "process", "processes", "parameter", "parameters",
    "sample", "samples", "experiment", "experiments",
    "measurement", "measurements", "property", "properties",
    "result", "results", "value", "values", "data",
    "using", "used",
})

# High-frequency technology/method terms that appear across ALL domains and
# therefore cannot identify the application domain of a paper.  Used by
# _topic_domain_keywords to strip generic words before extracting domain signal.
_GENERIC_TECH_TERMS: frozenset[str] = frozenset({
    "large", "small", "lightweight", "language", "model", "models",
    "system", "systems", "method", "methods", "approach", "approaches",
    "application", "applications", "analysis", "based", "using",
    "deep", "learning", "neural", "network", "artificial", "intelligence",
    "machine", "detection", "classification", "generation", "evaluation",
    "performance", "review", "survey", "assessment", "management",
    "framework", "technique", "techniques", "result", "results",
    "research", "study", "novel", "efficient", "effective", "advanced",
    "improved", "new", "proposed", "automated", "automatic", "general",
})


def _topic_keywords(topic: str) -> frozenset[str]:
    """Extract meaningful lowercase words from a topic string."""
    words = re.findall(r"[a-z]{3,}", topic.lower())
    return frozenset(
        w for w in words
        if w not in _STOP_WORDS and w not in _EXPERIMENTAL_NOISE_TERMS
    )


def _topic_bigrams(topic: str) -> frozenset[str]:
    """Extract consecutive 2-word phrases from topic keywords (after stop-word removal)."""
    words = [w for w in re.findall(r"[a-z]{3,}", topic.lower()) if w not in _STOP_WORDS]
    return frozenset(f"{words[i]} {words[i + 1]}" for i in range(len(words) - 1))


# A topic longer than this is a specification, not a "technology in a field"
# phrase — its prepositions separate clauses rather than marking a domain.
_DOMAIN_KEYWORD_MAX_TOPIC_WORDS = 14
# More extracted terms than this means several clauses were swept up, so the
# result is a description of usage rather than one focused domain.
_DOMAIN_KEYWORD_MAX_TERMS = 3


def _topic_domain_keywords(topic: str) -> frozenset[str]:
    """Extract the application-domain portion of a topic after a splitting preposition.

    For topics like "large language models in clinical medicine", this returns
    the domain part keywords ({"clinical", "medicine"}) stripped of generic tech
    terms.  These are used as a hard inclusion filter: sources must mention at
    least one domain keyword in their title or summary, otherwise they are
    treated as off-domain and excluded.

    Returns an empty frozenset — disabling the filter — when the topic has no
    splitting preposition, or when it is too long or too varied for the split to
    mean anything. That guard exists because uploaded-paper topics arrive as
    full specifications:

        "...sensor based on CNT/PDMS micro-pyramid structure, with a sensitivity
         of 47.3 kPa, for tactile perception in industrial robots and medical
         rehabilitation"

    The first " for " here opens a usage clause, not a field, and everything
    after it ({industrial, medical, rehabilitation, robots}) then becomes a
    mandatory keyword. No patent title carries those words, so the filter
    silently removed every genuinely relevant hit. Extracting nothing is the
    safer failure: it costs some precision, whereas a wrong domain filter
    removes all the evidence.
    """
    if len(re.findall(r"[a-z]+", topic.lower())) > _DOMAIN_KEYWORD_MAX_TOPIC_WORDS:
        return frozenset()

    lower = topic.lower()
    for prep in (" in ", " for ", " applied to ", " used in "):
        idx = lower.find(prep)
        if idx > 0:
            domain_part = lower[idx + len(prep):]
            words = re.findall(r"[a-z]{4,}", domain_part)
            domain_kw = frozenset(
                w for w in words
                if w not in _STOP_WORDS and w not in _GENERIC_TECH_TERMS
            )
            if domain_kw:
                return domain_kw if len(domain_kw) <= _DOMAIN_KEYWORD_MAX_TERMS else frozenset()
    return frozenset()


def _topic_technology_words(topic: str) -> frozenset[str]:
    """Extract technology words only when an over-broad setting disables its filter.

    Share the domain splitter's length guard and preposition priority. When its
    setting has too many keywords, require one useful word from the technology
    before it instead. Two distinct non-generic words are needed to enable this
    check; longer specifications and short, already-filtered settings stay as-is.
    A missing technology match scores zero, not -1, so sparse academic results
    remain available to min_keep. Patent and market callers bypass both filters.
    """
    if len(re.findall(r"[a-z]+", topic.lower())) > _DOMAIN_KEYWORD_MAX_TOPIC_WORDS:
        return frozenset()

    lower = topic.lower()
    for prep in (" in ", " for ", " applied to ", " used in "):
        idx = lower.find(prep)
        if idx > 0:
            words = re.findall(r"[a-z]{4,}", lower[idx + len(prep):])
            domain_kw = frozenset(
                w for w in words
                if w not in _STOP_WORDS and w not in _GENERIC_TECH_TERMS
            )
            if domain_kw:
                if len(domain_kw) <= _DOMAIN_KEYWORD_MAX_TERMS:
                    return frozenset()
                # Splitting "used in" at "in" leaves "used" in the prefix.
                # An abstract saying "was used" carries no technology signal.
                technology_words = frozenset(
                    _singular(word) for word in _topic_keywords(lower[:idx])
                    if word != "used" and word not in _PATENT_GATE_GENERIC_TERMS
                )
                return technology_words if len(technology_words) >= 2 else frozenset()
    return frozenset()


def _topic_specific_words(topic: str) -> frozenset[str]:
    """The topic's words that name its subject, not a method any field uses.

    "Deep", "learning", "neural" and the phrases built on them gave a general
    survey 4 or 5 points for a topic about detecting wildfires from satellite
    images (#1095). With fewer than two specific words the topic is mostly
    about the method ("large language models"), so the set is empty and the
    topic is scored without this check.
    """
    words = frozenset(
        word for word in _topic_keywords(topic)
        if word not in _GENERIC_TECH_TERMS and _singular(word) not in _GENERIC_TECH_TERMS
    )
    return words if len(words) >= 2 else frozenset()


def _normalise_text(text: str) -> str:
    """Lowercase and replace hyphens/underscores with spaces for consistent matching."""
    return re.sub(r"[-_]", " ", text.lower())


def _starts_a_word(term: str, normalized: str) -> bool:
    """Whether a topic word or two-word phrase begins a word in normalised text.

    No letter or digit may come right before it; anything may follow, so
    "carbon" matches "carbonised" and "cell" matches "cells". A plain
    substring test let "carbon" match inside "polycarbonate", which with
    "body" from "molded body" passed the patent title gate (#993).
    """
    return re.search(r"(?<![^\W_])" + re.escape(term), normalized) is not None


# Words that say nothing about the technology, so they score nothing at the
# web patent title gate: "production" and "industrially" were enough to keep
# a drug synthesis patent for a harmonic-reducer topic (#1022). A pair of topic
# words still scores unless both of its words are here.
_PATENT_GATE_GENERIC_TERMS: frozenset[str] = (
    _GENERIC_TECH_TERMS | _EXPERIMENTAL_NOISE_TERMS | frozenset({
        "production", "produce", "producing", "industrial", "industry", "domestic",
        "manufacturing", "manufacture", "fabrication", "process",
    })
)

# Words that say how a thing is run rather than what it is, so they score
# nothing on their own or in a two-word phrase at the web patent title gate:
# "WO2025002602 - STRUCTURE FOR A SOLAR-POWERED AIRCRAFT" shared only
# "solar-powered" with a solar-powered desalination topic (#1088).
# "based", "assisted", "enabled", and "aided" are deliberately omitted: in
# compounds like "robot-assisted" or "graphene-based", the first word is
# usually the technology itself rather than a power source, and dropping them
# pushes on-topic patents below the gate.
_PATENT_GATE_MANNER_TERMS: frozenset[str] = frozenset({
    "powered", "driven", "fuelled", "fueled", "operated",
})


def _singular(word: str) -> str:
    """A plural topic word's singular, so "reducers" also matches "reducer".

    Words that only look plural ("process", "gas", "analysis", "status") are kept.
    """
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "as", "os")):
        return word[:-1]
    return word


_IZE_ENDING_RE = re.compile(r"^([a-z]{5,})i[zs](?:ation|ing|ed|es|e)$")
_ING_ENDING_RE = re.compile(r"^([a-z]{5,})ing$")


def _word_forms(word: str) -> tuple[str, ...]:
    """A word and its -iz/-is stem when it ends in an -ize/-ise family suffix.

    At least five letters must stand before the ending so short words such as
    "utilization" or "promise" return only themselves. Because _starts_a_word()
    matches word prefixes, "lyophilization" -> ("lyophilization", "lyophiliz",
    "lyophilis") matches "lyophilized", "lyophilization", and "lyophilizing"
    without broadening "-ation" to "-ated" (which admitted off-topic patents).
    """
    match = _IZE_ENDING_RE.match(word)
    if match is None:
        return (word,)
    stem = f"{match.group(1)}i"
    return (word, f"{stem}z", f"{stem}s")


def _term_matches_in(
    term: str,
    normalized: str,
    *,
    include_singular: bool = False,
    include_ing_base: bool = False,
) -> bool:
    """Whether a word or two-word phrase matches by its forms at a word start."""
    words = term.split()
    if len(words) == 1:
        forms = list(_word_forms(term))
        if include_singular:
            for f in _word_forms(_singular(term)):
                if f not in forms:
                    forms.append(f)
        if include_ing_base:
            ing_match = _ING_ENDING_RE.match(term)
            if ing_match is not None and ing_match.group(1) not in forms:
                forms.append(ing_match.group(1))
        return any(_starts_a_word(f, normalized) for f in forms)
    word_patterns = []
    last_idx = len(words) - 1
    for idx, word in enumerate(words):
        candidates = [word]
        if include_singular:
            sing = _singular(word)
            if sing != word:
                candidates.append(sing)
        parts: list[str] = []
        seen: set[str] = set()
        for cand in candidates:
            wf = _word_forms(cand)
            stem_forms = set(wf[1:])
            if include_ing_base and cand == word:
                ing_match = _ING_ENDING_RE.match(word)
                if ing_match is not None:
                    base = ing_match.group(1)
                    wf = (*wf, base)
                    stem_forms.add(base)
            for f in wf:
                if f in seen:
                    continue
                seen.add(f)
                # Keep non-final words whole unless they are stem forms (-iz/-is
                # or -ing base), so "gas sensor" does not match "Gasoline sensor
                # calibration" (#1125).
                if idx < last_idx and f not in stem_forms:
                    parts.append(re.escape(f))
                else:
                    parts.append(rf"{re.escape(f)}[a-z]*")
        word_patterns.append(rf"(?:{'|'.join(parts)})")
    pattern = r"(?<![^\W_])" + r"\s+".join(word_patterns)
    return re.search(pattern, normalized) is not None


def _patent_title_score(title: str, topic: str, *, aliases: Sequence[str] = ()) -> int:
    """A web patent title's score against the topic or its best alias.

    As _filter_by_relevance() does, the title is scored against the topic and
    each of the run's aliases, and the highest score is kept.
    """
    return max(_patent_title_score_for(title, phrase) for phrase in (topic, *aliases) if phrase)


def _patent_title_rejection(title: str, topic: str, aliases: Sequence[str], typed_topic: str = "") -> str | None:
    """Why a web patent's title is off topic, or None when it is on topic.

    ``typed_topic`` is the topic in the reader's own language, where it has one.
    """
    score = _patent_title_score(title, topic, aliases=aliases)
    if score < 2 and not _title_names_typed_topic(title, typed_topic):
        return f"patent title not relevant to topic (score {score}): {title!r}"
    return _patent_electrode_rejection(title, topic)


def _patent_electrode_rejection(title: str, topic: str) -> str | None:
    # Reject patents targeting the opposite electrode when the topic
    # is electrode-specific (e.g. "anode" topic → reject cathode patents).
    keywords, words = _topic_keywords(topic), _normalise_text(title)
    for wanted, other in (("anode", "cathode"), ("cathode", "anode")):
        if wanted in keywords and other not in keywords and other in words and wanted not in words:
            return f"patent targets {other}, topic focuses on {wanted}: {title!r}"
    return None


def _patent_title_has_name(title: str, topic: str, names: Collection[str]) -> bool:
    """Whether a title has a proper name of the topic (_topic_names) as a whole word.

    "Battery" in "battery-free" names nothing, as in _patent_title_score_for().
    """
    wanted = {_name_key(word) for word in _TITLE_WORD.findall(_BATTERY_FREE_PATTERN.sub(" ", topic))}.intersection(names)
    return not wanted.isdisjoint(map(_name_key, _TITLE_WORD.findall(title)))


def _patent_title_score_for(title: str, topic: str) -> int:
    """Keep a negated battery noun from supplying a patent relevance match."""
    keywords = _topic_keywords(topic)
    bigrams = _topic_bigrams(topic)
    compound_score = 0
    if _BATTERY_FREE_PATTERN.search(topic):
        # Splitting battery-free admitted sodium electrolytes and battery-cluster
        # sensing on battery + temperature/sensing alone. Count the complete
        # compound as a phrase, never either constituent on its own. A separate
        # unnegated battery mention in the topic still supplies a keyword.
        keywords = _topic_keywords(_BATTERY_FREE_PATTERN.sub(" ", topic))
        bigrams = frozenset(
            bg for bg in bigrams if not {"battery", "free"} & set(bg.split())
        )
        compound_score = 2 if _BATTERY_FREE_PATTERN.search(title) else 0
    # This is not an exclusion of battery-powered competitors: RFID + temperature
    # still qualifies active/semi-active tags. Do not require an application-domain
    # word or extend the rule to all generic sensing terms.
    normalized = _normalise_text(title)
    # A topic word counts once when its forms (or its singular's forms) start a
    # word in the title: "reducers" matches "reducer", "batteries" matches
    # "batteries", and "lyophilization" matches "lyophilized" (#1125).
    keywords_to_check = [
        kw for kw in keywords
        if kw not in _PATENT_GATE_GENERIC_TERMS and kw not in _PATENT_GATE_MANNER_TERMS
    ]
    bigrams_to_check = [
        bg for bg in bigrams
        if not set(bg.split()) <= _PATENT_GATE_GENERIC_TERMS
        and not (set(bg.split()) & _PATENT_GATE_MANNER_TERMS)
    ]
    return (
        sum(
            1 for kw in keywords_to_check
            if _term_matches_in(kw, normalized, include_singular=True, include_ing_base=True)
        )
        + sum(
            2 for bg in bigrams_to_check
            if _term_matches_in(bg, normalized, include_singular=True, include_ing_base=True)
        )
        + compound_score
    )


_COMPARISON_TITLE_MARKERS: frozenset[str] = frozenset({
    "compared with", "comparison of", " versus ", " vs. ", " vs ",
    "in comparison", "as compared to", "relative to",
})


def _relevance_score(
    source: "EvidenceSource",
    keywords: frozenset[str],
    bigrams: frozenset[str],
    domain_keywords: frozenset[str] = frozenset(),
    technology_words: frozenset[str] = frozenset(),
    specific_words: frozenset[str] = frozenset(),
) -> int:
    """Score relevance: 1 pt per keyword hit + 2 pts per bigram hit.

    Papers whose title has no topic keywords AND contains comparison markers
    are penalised by 2 pts — they are typically off-topic comparison papers.

    When domain_keywords is provided (non-empty), a source that contains none
    of those keywords in its title or summary is given score -1 (hard exclusion)
    to prevent cross-domain papers from slipping through on generic tech terms
    alone (e.g. an SQL-injection paper scoring high on "large language models"
    when the topic is "large language models in clinical medicine").

    When an over-broad setting disables that filter, technology_words can
    require a word-start match in the title or summary of a Latin-titled source.
    A missing match scores zero rather than -1, preserving the min_keep fallback.
    Non-Latin titles keep their existing scoring without an English-word gate.

    specific_words asks the same of the topic's non-generic words: a source with
    none of them, nor their singulars, shares only method words with the topic,
    so it scores zero (#1095).
    """
    if not keywords:
        return 1
    title_text = _normalise_text(source.title)
    body_text  = title_text + " " + _normalise_text(source.evidence_summary)

    # Hard domain filter: exclude papers that share the technology keywords but
    # belong to a completely different application domain.
    if domain_keywords and not any(dk in body_text for dk in domain_keywords):
        return -1

    if technology_words and _topic_keywords(source.title) and not any(
        _starts_a_word(word, body_text) for word in technology_words
    ):
        return 0

    # The score below counts "lyophilized" for "lyophilization", so this does too.
    if specific_words and _topic_keywords(source.title) and not any(
        _term_matches_in(word, body_text, include_singular=True) for word in specific_words
    ):
        return 0

    # Match -ize/-ise family forms (e.g. "lyophilization" <-> "lyophilized")
    # without adding singulars, which admitted off-topic academic papers (#1125).
    score = (
        sum(1 for kw in keywords if _term_matches_in(kw, body_text))
        + sum(2 for bg in bigrams if _term_matches_in(bg, body_text))
    )
    title_kw = sum(1 for kw in keywords if _term_matches_in(kw, title_text))
    title_bg = sum(1 for bg in bigrams if _term_matches_in(bg, title_text))
    if title_kw == 0 and title_bg == 0 and any(m in title_text for m in _COMPARISON_TITLE_MARKERS):
        score = max(0, score - 2)
    return score


# Pairs of Chinese characters that say nothing about a topic (#1767).
_COMMON_CHINESE_PAIRS: frozenset[str] = frozenset((
    "系统", "方法", "装置", "设备", "应用", "用于", "一种", "及其", "制备", "材料", "技术",
    "使用", "基于", "智能", "自动", "分析", "检测", "处理", "控制", "数据", "模型", "学习",
    "深度", "研究", "工艺", "生产", "制造", "结构", "工业", "高效", "新型", "早期",
    "図像", "图像", "識別",
))
_CHINESE_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_KATAKANA_WORD = re.compile(r"[\u30a1-\u30fa\u30fc]{3,}")
_KOREAN_WORD = re.compile(r"[\uac00-\ud7a3]{2,}")
_CYRILLIC_WORD = re.compile(r"[\u0400-\u04ff]{6,}")


def _native_terms(text: str) -> frozenset[str]:
    """The terms of a title or a typed topic that isn't in Latin letters.

    Every pair of neighbouring Chinese characters but the common ones, Katakana
    words of three or more characters, Korean words of two or more, and the
    first six letters of Cyrillic words, which leaves out most case endings.
    Latin text gives none.
    """
    text = unicodedata.normalize("NFKC", text)
    pairs = {
        run[i:i + 2] for run in _CHINESE_RUN.findall(text) for i in range(len(run) - 1)
    }
    return frozenset(
        (pairs - _COMMON_CHINESE_PAIRS)
        | set(_KATAKANA_WORD.findall(text))
        | set(_KOREAN_WORD.findall(text))
        | {word[:6].lower() for word in _CYRILLIC_WORD.findall(text)}
    )


def _title_names_typed_topic(title: str, typed_topic: str) -> bool:
    """Whether a title shares two terms with the topic as the reader typed it.

    The other gates compare a title with the English search phrase, so a title
    in the reader's own language could not pass them, however well it fits.
    """
    return len(_native_terms(title) & _native_terms(typed_topic)) >= 2


def _filter_by_relevance(
    sources: list["EvidenceSource"],
    topic: str,
    min_score: int = 1,
    min_keep: int = 2,
    *,
    skip_domain_filter: bool = False,
    aliases: Sequence[str] = (),
    typed_topic: str = "",
) -> tuple[list["EvidenceSource"], list[tuple["EvidenceSource", int]]]:
    """Filter low-relevance sources and sort survivors by relevance score descending.

    Returns (kept, removed_with_scores) where removed_with_scores is a list of
    (source, score) pairs for sources that did not make the cut.

    Sources with score -1 (domain mismatch) are always excluded, even when the
    fallback min_keep logic would otherwise include them. If too few sources
    clear min_score, the fallback retains every non-mismatched candidate in
    score order. That is intentionally not a hidden top-N filter: the upstream
    source budget already bounds the list, while min_keep protects sparse topics.

    When a setting is too broad for its domain filter, Latin-titled academic
    sources without any technology word score zero, remaining eligible for the
    fallback. Each topic or alias supplies its own profile; the best score wins.

    A Latin-titled source without any of a reading's specific words scores zero
    too. An alias with too few of its own is judged on the topic's: the best
    score wins, so one alias without the check would turn it off for every source.

    skip_domain_filter: when True, bypass the hard domain-keyword exclusion
    (score=-1) and the technology and specific-word checks (score=0). Patent
    titles name inventions rather than their setting; market sources commonly
    use industry shorthand such as "PV" instead of "photovoltaic". Neither
    should acquire these gates.

    typed_topic: the topic in the reader's own language. A source whose title
    names it scores at least min_score, just enough to stay.
    """
    topic_variants = tuple(dict.fromkeys((topic, *aliases)))
    topic_specific_words = _topic_specific_words(topic)
    scoring_profiles = [
        (
            _topic_keywords(candidate),
            _topic_bigrams(candidate),
            frozenset()
            if skip_domain_filter
            else _topic_domain_keywords(candidate),
            frozenset()
            if skip_domain_filter
            else _topic_technology_words(candidate),
            frozenset()
            if skip_domain_filter
            else _topic_specific_words(candidate) or topic_specific_words,
        )
        for candidate in topic_variants
    ]
    # An alias was used to retrieve the source, so it must also be a valid
    # context for judging that source. Previously aliases widened the network
    # call but every result was re-checked only against the canonical phrase,
    # making successful synonym retrieval indistinguishable from no results.
    scored = sorted(
        [
            (
                source,
                max(
                    *(_relevance_score(source, *profile) for profile in scoring_profiles),
                    min_score if _title_names_typed_topic(source.title, typed_topic) else -1,
                ),
            )
            for source in sources
        ],
        key=lambda item: item[1],
        reverse=True,
    )
    qualified = [(s, sc) for s, sc in scored if sc >= 0]
    kept = [s for s, sc in qualified if sc >= min_score]
    result = kept if len(kept) >= min_keep else [s for s, _ in qualified]
    result_ids = {s.source_id for s in result}
    removed = [(s, sc) for s, sc in scored if s.source_id not in result_ids]
    return result, removed


def _setting_terms(topic: str, aliases: Sequence[str] = ()) -> list[str]:
    """The words whose absence makes _filter_by_relevance score a source -1.

    A source is removed as off-setting only when every reading of the topic
    names a setting and none of those words is in the source, so the words
    are listed only then, for every reading. A failed run keeps them: the
    query audit says "score=-1" and the page has to say what was missing.
    """
    readings = [_topic_domain_keywords(reading) for reading in dict.fromkeys((topic, *aliases))]
    if not readings or not all(readings):
        return []
    return sorted(set().union(*readings))


def _record_relevance_filter(
    removed_with_scores: list[tuple["EvidenceSource", int]],
    domain: str,
    audits: list["SearchAudit"],
    min_score: int,
    *,
    query: str = "[Relevance-Filter]",
) -> None:
    """Add a post-filter audit entry for sources dropped by _filter_by_relevance.

    Records the actual relevance score alongside the title so the audit trail
    shows why each source was removed (score=N vs min=M), not just that it was.
    """
    if not removed_with_scores:
        return
    audits.append(SearchAudit(
        domain=domain,
        query=query,
        result_count=0,
        rejected_reasons=[
            f"score={sc} (min={min_score}) — removed '{s.title}'"
            for s, sc in removed_with_scores
        ],
    ))


def _market_title_and_publisher(title: str, canonical: str, host: str) -> tuple[str, str]:
    if not _host_matches(host, {"clinicaltrials.gov"}):
        return title, _title_matches_site_name(title, host) or _publisher_for_host(host)
    publisher = "ClinicalTrials.gov"
    match = re.search(r"/(NCT[0-9]{8})(?:/|\Z)", urlsplit(canonical).path, re.IGNORECASE)
    stripped = title.strip()
    if match is None or len(stripped) < 5:
        return title, publisher
    number = match.group(1).upper()
    if re.fullmatch(rf"(?:NCT:\s*)?{number}", stripped, re.IGNORECASE):
        return f"{number} - ClinicalTrials.gov study document", publisher
    pattern = rf"(?<![A-Za-z0-9]){number}(?![A-Za-z0-9])"
    if not re.search(pattern, stripped, re.IGNORECASE | re.ASCII):
        return f"{number} - {stripped}", publisher
    return title, publisher


# The wording a Justia page title puts around the invention's title:
# "U.S. Patent Application for <title> Patent Application (Application
# #20040005563 issued January 8, 2004) - Justia Patents Search".
_JUSTIA_TITLE_SUFFIX = re.compile(r"\s+-\s+Justia Patents Search\s*$", re.IGNORECASE)
_JUSTIA_TITLE_PREFIX = re.compile(r"^U\.?S\.? Patent (?:Application )?for\s+", re.IGNORECASE)
_JUSTIA_TITLE_RECORD = re.compile(
    r"\s+Patent(?: Application)?\s*\((?:Application|Patent)\s*#[^()]*\bissued\b[^()]*\)\s*$",
    re.IGNORECASE,
)


def _justia_patent_title(title: str, link: str) -> str:
    """The invention's title of a Justia patent row, after its publication
    number; a title without Justia's wording is left as it is."""
    stripped = title
    for pattern in (_JUSTIA_TITLE_SUFFIX, _JUSTIA_TITLE_PREFIX, _JUSTIA_TITLE_RECORD):
        stripped = pattern.sub("", stripped)
    if stripped == title or not stripped.strip():
        return title
    number = publication_number(link)
    return f"{number} - {stripped}" if number else stripped


def _web_source(
    result: dict[str, Any],
    source_id: str,
    domain: Literal["patent", "market"],
    accessed_date: date,
    url_checker: UrlChecker,
) -> tuple[EvidenceSource | None, str]:
    title = re.sub(" [|\u2013\u2014-]$", "", _clean_text(str(result.get("title", ""))))
    link = str(result.get("link", "")).strip()
    snippet = str(result.get("snippet", ""))
    if not link:
        return None, "search result lacks a usable title or URL"
    try:
        canonical = _canonical_url(link)
        host = (urlsplit(canonical).hostname or "").lower()
    except ValueError as exc:
        return None, f"invalid URL: {exc}"

    if domain == "patent":
        if len(title) < 5:
            return None, "search result lacks a usable title or URL"
        if host not in _PATENT_HOSTS:
            return None, f"non-primary patent host: {host}"
        # Justia lists each assignee's and inventor's patents on its own pages.
        # Such a page is a directory, not a patent record: a held-out run took
        # "Patents Assigned to Azur Space Solar Power GmbH" for a patent.
        if host == "patents.justia.com" and not urlsplit(canonical).path.startswith("/patent/"):
            return None, f"not a patent record (Justia listing page): {canonical}"
        # Google Patents and PATENTSCOPE links carry the publication number,
        # while a search result's title can leave it out.
        if host in ("patents.google.com", "patentscope.wipo.int"):
            number = publication_number(canonical)
            if number and number.lower() not in title.lower():
                title = f"{number} - {title}"
        elif host == "patents.justia.com":
            title = _justia_patent_title(title, canonical)
        source_type = "patent"
        patent_year = _parse_patent_year(canonical, title, snippet)
        if host in _OFFICIAL_PATENT_HOSTS:
            credibility_tier = "high"
            record_description = "Official WIPO or EPO patent database record"
        else:
            credibility_tier = "medium"
            record_description = (
                "Secondary patent aggregator record; verify bibliographic and legal "
                "status against the issuing office"
            )
        credibility_reason = (
            f"{record_description}; publication year: {patent_year}; "
            "legal scope still requires claim review."
            if patent_year else
            f"{record_description}; legal scope still requires claim review."
        )
        publisher = _publisher_for_host(host)
    else:
        profile = _market_source_profile(canonical, host)
        if profile is None:
            return None, f"market host is blocked or not approved: {host}"
        if _host_matches(host, {"osti.gov"}):
            decoded_title = unquote(title).strip()
            if _OSTI_ARTICLE_ID_TITLE.match(decoded_title):
                return (
                    None,
                    f"OSTI file title is only a journal article identifier: {decoded_title}",
                )
        source_type, credibility_tier, credibility_reason = profile
        # A company-style candidate's /reports/ page titled with the word
        # "market" is a research firm's report, not a company page (#1025).
        reports_page_with_market_title = (
            credibility_reason == _URL_SHAPE_CANDIDATE_NOTE
            and "/reports/" in urlsplit(canonical).path.lower()
            and _MARKET_WORD.search(title) is not None
        )
        if (
            source_type in ("reputable_news", "company_disclosure")
            and (_MARKET_ESTIMATE_TITLE.search(title) or reports_page_with_market_title)
        ):
            source_type = "market_report"
            # A candidate admitted only by its URL shape is no longer counted
            # as a company or news page, so the shape's sentence would
            # contradict the one put in front of it (#987, #1025). It takes the
            # note a listed market-research host gets; a listed news or wire
            # host's note stays.
            if credibility_reason in _URL_SHAPE_NOTES:
                credibility_reason = _MARKET_RESEARCH_NOTE
            credibility_reason = (
                f"Market-estimate release carried by {host}; counted as a "
                "commercial market estimate, not as reporting or a company "
                "disclosure. " + credibility_reason
            )
        authority_category = _authority_category_for_url(canonical)
        title_decision = recover_official_source_title(
            title,
            canonical,
            authority_category=authority_category,
        )
        if title_decision.action == "reject":
            reasons = ", ".join(title_decision.reason_codes)
            return None, (
                "official source title is structurally unusable "
                f"({reasons}) and its URL has no supported identifier"
            )
        if title_decision.action == "recover":
            # The helper can recover only when it has an identifier-derived
            # neutral label.  Keeping the defensive fallback makes this seam
            # fail closed if that contract is weakened in a future refactor.
            if title_decision.title is None:
                return None, "official source title recovery returned no label"
            title = title_decision.title
            credibility_reason += (
                " Search-result title was structurally unusable "
                f"({', '.join(title_decision.reason_codes)}); the display label "
                "contains only the identifier from the validated official URL."
            )
        title, publisher = _market_title_and_publisher(title, canonical, host)
        if len(title) < 5:
            return None, "search result lacks a usable title or URL"

    # Search-result patent hosts are allowlisted before this point. Avoiding a
    # second request keeps collection predictable, but this transport shortcut
    # does not promote secondary aggregators to official-source credibility.
    if domain == "patent" and host in _PATENT_HOSTS:
        reachable, reason = True, ""
    else:
        reachable, reason = url_checker(canonical)
    if not reachable and reason == "HTTP status 429":
        # The site asked the checker to slow down; that is a temporary
        # refusal, not a dead link, so keep the page as a 401 or 403 is kept
        # and say the address itself was not confirmed (#1127).
        credibility_reason += (
            " The site limited the rate of requests (HTTP 429) when the "
            "address was checked, so the address was not confirmed."
        )
    elif not reachable and host in _HOSTS_REFUSING_WITH_404 and reason == "HTTP status 404":
        reachable = True
        credibility_reason += (
            " This site answers the automated address check with HTTP 404 for every page, "
            "so the address was not confirmed."
        )
    elif not reachable:
        return None, f"unreachable URL {canonical}: {reason}"
    published_date: date | None = None
    if domain == "patent" and patent_year:
        published_date = date(patent_year, 1, 1)
    elif domain == "market":
        published_date = _explicit_search_result_date(result, accessed_date)

    # B2: Staleness penalty for commercial market reports.
    # Market size estimates older than 3 years have low reliability.
    if (domain == "market"
            and source_type == "market_report"
            and published_date is not None
            and (accessed_date.year - published_date.year) > 3):
        credibility_tier = "low"
        credibility_reason = (
            f"Stale market data (published {published_date.year}): "
            "commercial market estimates >3 years old have low reliability. "
            + credibility_reason
        )

    # Every rejection path above returns (None, reason); construction must do the
    # same rather than raise. A search engine can return a result whose snippet
    # fails a model constraint — Google Patents serves "No information is
    # available for this page." for some records, which is 42 characters against
    # a 60-character minimum. Letting that propagate aborts the entire run over
    # one unusable row, which is exactly what happened once the patent domain
    # started requesting a full budget instead of three results.
    try:
        source = EvidenceSource(
            source_id=source_id,
            title=title,
            url=canonical,
            publisher=publisher,
            published_date=published_date,
            accessed_date=accessed_date,
            source_type=source_type,
            credibility_tier=credibility_tier,
            credibility_reason=credibility_reason,
            evidence_summary=_safe_summary(snippet, title),
            # Every source built here comes from a search engine's page
            # extract, whatever domain asked for it. Labelling only the
            # market ones left patent extracts sharing a value with real
            # Lens abstracts, so anything reading this field to decide
            # "is this text complete enough to reason about absence"
            # got the wrong answer for two thirds of the patent domain.
            summary_source="search_snippet",
        )
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", ())) or "unknown field"
        return None, f"source failed validation ({field}): {first.get('msg', exc)}"

    return source, ""


def _recent_years(today: date | None = None) -> str:
    """The last two calendar years, as a search token like "2025 2026".

    Market queries ask for commercialisation signals, which are the freshest
    evidence in the pipeline and the primary input to the TRL judgement. They
    used to hard-code "2024 2025" — written when those were the current years
    and still there in 2026, by which point the queries were actively steering
    retrieval away from the most recent eighteen months of company activity.
    A date-dependent literal in a query string ages silently: nothing fails,
    the results just quietly get staler every year.
    """
    year = (today or date.today()).year
    return f"{year - 1} {year}"


def _authority_requirements(topic: str, weight_profile: str) -> list[str]:
    """Return narrowly applicable authority categories for one topic."""
    if weight_profile != "biomedical":
        return []
    lowered = topic.lower()
    required: list[str] = []
    if (
        any(marker in lowered for marker in _REGULATED_BIOMEDICAL_MARKERS)
        or _is_medical_finding(lowered)
    ):
        required.append("regulatory")
    if any(marker in lowered for marker in _CLINICAL_REGISTRY_MARKERS):
        required.append("clinical_registry")
    return required


# The EMA authorises medicines, not medical devices or diagnostics, which get a
# CE mark from a notified body. "Companion diagnostic" also matches the
# clinical-registry markers, so these words keep the FDA first (#1167).
_NOT_AN_EMA_MEDICINE = ("device", "diagnos", "implant", "surgical", "software")


def _ema_first(topic: str, weight_profile: str, jurisdiction: str | None) -> bool:
    """Whether the EMA is asked before the FDA: an EU decision about a medicine (#1167).

    One regulator page is kept before commercial evidence, so the first
    regulator query decides which one a run reads. The decision context
    chooses the order only; it enters no query.
    """
    from academic_agent.eu_jurisdiction import is_eu_jurisdiction

    lowered = topic.lower()
    return (
        is_eu_jurisdiction(jurisdiction)
        and "clinical_registry" in _authority_requirements(topic, weight_profile)
        and not any(word in lowered for word in _NOT_AN_EMA_MEDICINE)
    )


# An EMA page about one authorised medicine: /medicines/human/EPAR/breyanzi or
# breyanzi-epar-product-information_en.pdf (#1167).
_EMA_PRODUCT_PAGE = re.compile(r"/epar/|-epar-", re.IGNORECASE)


def _product_pages_first(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """EMA product pages before the query's other results, each group in its own order."""
    product = [item for item in results if _EMA_PRODUCT_PAGE.search(str(item.get("link", "")))]
    return product + [item for item in results if item not in product]


def _authority_category_for_url(url: str) -> str | None:
    """Map an accepted URL to an authority category, if it is one."""
    host = (urlsplit(url).hostname or "").lower()
    if _host_matches(host, _REGULATORY_AUTHORITY_DOMAINS):
        return "regulatory"
    if _host_matches(host, _CLINICAL_REGISTRY_DOMAINS):
        return "clinical_registry"
    return None


def _measure_authority_coverage(
    topic: str,
    weight_profile: str,
    sources: Sequence[EvidenceSource],
) -> AuthorityCoverage:
    """Describe authority coverage without turning absence into a fact."""
    required = _authority_requirements(topic, weight_profile)
    if not required:
        return AuthorityCoverage()
    covered: dict[str, list[str]] = {}
    for source in sources:
        if source.url is None:
            continue
        category = _authority_category_for_url(str(source.url))
        if category in required:
            covered.setdefault(category, []).append(source.source_id)
    missing = [category for category in required if not covered.get(category)]
    return AuthorityCoverage(
        status="incomplete" if missing else "complete",
        required_categories=required,
        covered_source_ids=covered,
        missing_categories=missing,
    )


def _measure_component_coverage(
    components: Sequence[str],
    sources: Sequence[EvidenceSource],
) -> ComponentCoverage:
    """Measure compound-topic coverage without claiming evidence absence.

    A match needs only one discriminating component term. That intentionally
    favours recall inside this diagnostic: false warnings are more damaging
    than missed warnings, while a false match merely suppresses an advisory
    message and cannot alter the score or accept a source.
    """
    normalized = list(dict.fromkeys(
        " ".join(component.split())
        for component in components[:4]
        if len(" ".join(component.split())) >= 3
    ))
    if len(normalized) < 2:
        return ComponentCoverage()

    source_terms = {
        source.source_id: _topic_keywords(
            f"{source.title} {source.evidence_summary}"
        )
        for source in sources
    }
    covered: dict[str, list[str]] = {}
    missing: list[str] = []
    unchecked: list[str] = []
    for component in normalized:
        keywords = _topic_keywords(component) - _GENERIC_TECH_TERMS
        if not keywords:
            unchecked.append(component)
            continue
        matches = [
            source_id
            for source_id, terms in source_terms.items()
            if terms & keywords
        ]
        if matches:
            covered[component] = matches
        else:
            missing.append(component)

    if missing:
        status = "incomplete"
    elif unchecked and covered:
        status = "partial"
    elif unchecked:
        status = "unchecked"
    else:
        status = "complete"
    return ComponentCoverage(
        status=status,
        components=normalized,
        covered_source_ids=covered,
        missing_components=missing,
        unchecked_components=unchecked,
    )


def _clinical_scope_warning(topic: str, weight_profile: str) -> str | None:
    """Return a conservative prompt warning for obviously broad clinical topics."""
    if weight_profile != "biomedical":
        return None
    if not any(pattern.search(topic) for pattern in _BROAD_CLINICAL_SCOPE_PATTERNS):
        return None
    return (
        "TOPIC SCOPE -- this is a broad clinical platform question spanning multiple "
        "possible indications. You MUST state the scope used for the assessment, "
        "avoid implying that every indication has the same TRL or commercial path, "
        "and label any segment-level differences supported by the supplied sources."
    )


def _component_terms(components: Sequence[str]) -> list[str]:
    return [
        " ".join(component.split())
        for component in components[:4]
        if len(" ".join(component.split())) >= 3
    ]


def _component_market_query(component: str) -> str:
    return f"{component} company product commercial deployment {_recent_years()}"


def _market_query_limits(
    market_queries: Sequence[str], components: Sequence[str],
) -> dict[str, int]:
    """Per-query source limits for the primary market pass."""
    limits = dict.fromkeys(market_queries, _MARKET_SOURCES_PER_QUERY)
    for component in _component_terms(components):
        query = _component_market_query(component)
        if query in limits:
            limits[query] = _COMPONENT_MARKET_SOURCES_PER_QUERY
    return limits


_SHORT_QUERY_TRAILING_WORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "into",
    "of", "on", "or", "the", "through", "to", "using", "via", "with",
})


def _trim_short_query(text: str) -> str:
    """Remove trailing joining words and punctuation from a shortened query."""
    words = text.split()
    if not words:
        return ""
    while len(words) > 1:
        last = words[-1].rstrip(",;:")
        if not last or last.lower() in _SHORT_QUERY_TRAILING_WORDS:
            words.pop()
        else:
            words[-1] = last
            break
    words[-1] = words[-1].rstrip(",;:") or words[-1]
    return " ".join(words)


def _queries(
    topic: str,
    *,
    native_topic: str | None = None,
    patent_cc: str = "",
    weight_profile: str = "industrial",
    components: Sequence[str] = (),
    ema_first: bool = False,
) -> dict[Domain, list[str]]:
    # Short-form topic for patent/market search: strip parenthetical qualifiers
    # and take the first N words so queries are search-engine-friendly.
    _pat_clean = re.sub(r"\s*\([^)]*\)", "", topic).strip()
    _pat_short = _trim_short_query(_patent_keywords(_pat_clean, 4))
    # Market short: 6 content words — specific enough to find sector reports
    # without including metric clauses (e.g. "improving X by 12.1%") that
    # appear in no market report.
    _mkt_short = _trim_short_query(" ".join(_pat_clean.split()[:6]))
    component_terms = _component_terms(components)
    # Espacenet is not searched. Its pages reach the search engine with page
    # titles ("Espacenet – search results", "Classification search -
    # Espacenet"), not invention titles, so none of them can pass the patent
    # title check: in 96 saved runs its query gave no patent row. Its host
    # stays in _PATENT_HOSTS and _OFFICIAL_PATENT_HOSTS for the other paths
    # that read those lists.
    patent: list[str] = [
        f"{topic} site:patents.google.com/patent",
        f"{topic} site:patentscope.wipo.int",
        f"{topic} site:patents.justia.com",
        f"{_pat_short} site:patents.google.com/patent",
        f"{_pat_short} site:patentscope.wipo.int",
    ]
    if component_terms:
        # Reserve one independent Google Patents query per component. An OR
        # query was considered, but its first high-volume component can still
        # consume every result slot and recreate the exact coverage failure
        # this branch is meant to prevent. Components take their slots from
        # the end of the full-topic queries, but the first two (Google Patents
        # and PATENTSCOPE) always stay, so four components make six queries.
        full_topic_slots = max(2, len(patent) - len(component_terms))
        patent = patent[:full_topic_slots] + [
            f'"{component}" site:patents.google.com/patent'
            for component in component_terms
        ]
    if patent_cc:
        # Prioritise country-specific patents when input language implies a country.
        patent.insert(0, f"{topic} {patent_cc} site:patents.google.com/patent")

    _years = _recent_years()
    market: list[str] = []
    authority_requirements = _authority_requirements(topic, weight_profile)
    if "regulatory" in authority_requirements:
        # Keep jurisdictional fallback bounded. _collect_domain admits only one
        # source per authority category before commercial evidence, so these
        # queries cannot consume all eight market slots with regulator pages.
        regulators = [
            f"{topic} approval authorization site:fda.gov",
            f"{topic} approval authorization site:ema.europa.eu",
        ]
        # An EU decision about a medicine asks the EMA first, with the FDA as
        # the fallback (_ema_first, #1167).
        market.extend(reversed(regulators) if ema_first else regulators)
    if "clinical_registry" in authority_requirements:
        market.append(
            f"{topic} trial results status site:clinicaltrials.gov"
        )
    market_templates = [
        # Deployment evidence about the topic itself comes first. The scorer
        # reads named operators, products and deployments as the primary TRL
        # signal and a market-size page as no signal at all, yet this list
        # used to open with the market-size query. The market-size queries
        # now fill only slots left over: the deployment queries already
        # return market-size pages (a retrieval probe on 2026-10-19 got two
        # to three per query), so the market-evidence score keeps its input.
        f"{topic} company commercial deployment industry news",
        f"{topic} product manufacturer revenue commercial sales {_years}",
        f"{_mkt_short} industry company deployment commercial scale",
        f"{_mkt_short} market size revenue commercial manufacturer {_years}",
        f"{topic} commercial scale production manufacturer press release",
        f"{_mkt_short} market report investment startup {_years}",
        f"{topic} manufacturing commercialization company",
        f"{topic} government standards policy commercialization",
    ]
    if component_terms:
        component_market = [
            _component_market_query(component) for component in component_terms
        ]
        market_templates = (component_market + market_templates)[:8]
    market.extend(market_templates)
    if native_topic and native_topic != topic:
        # One native-language query so the native Serper pass has a base query.
        market.append(native_topic)

    academic_templates = [
        f"{topic} peer reviewed DOI journal",
        f"{topic} systematic review meta-analysis",
        f"{topic} site:scholar.google.com",
        f"{topic} Nature Science Cell Lancet article",
        f"{topic} review journal",
        f"{topic} efficiency stability commercialization",
    ]
    if component_terms:
        component_academic = [
            f"{component} peer reviewed DOI journal"
            for component in component_terms
        ]
        academic_templates = (component_academic + academic_templates)[:6]

    return {
        "academic": academic_templates,
        "patent": patent,
        "market": market,
    }



def _academic_recovery_queries(topic: str, aliases: Sequence[str]) -> list[str]:
    """Return a bounded web-search pass after primary candidates are filtered.

    The normal web fallback runs before the final relevance screen. A primary
    backend can therefore fill all slots with wrong-domain papers, suppress the
    fallback, and then leave zero sources once that screen does its job. The
    recovery pass uses both the canonical phrase and its already-approved
    academic aliases, but only two high-signal templates per phrase. Reusing
    the full six-query matrix for every alias would turn one precision failure
    into an unbounded search-billing failure.
    """
    variants = tuple(dict.fromkeys((topic, *aliases)))
    queries: list[str] = []
    for variant in variants:
        queries.extend((
            f"{variant} peer reviewed DOI journal",
            f"{variant} site:scholar.google.com",
        ))
    return queries


# Words about how a product is kept. Every drug label gives a storage
# temperature, so on an official page they say nothing about the topic.
_STORAGE_WORDS: frozenset[str] = frozenset({
    "room", "temperature", "ambient", "storage", "stored", "shelf", "cold", "chain",
})


def _market_summary_relevant(
    summary: str, topic: str, *, title: str = "", url: str = "",
) -> bool:
    """Return False when a market source summary contains no relevant topic keyword.

    For topics with a 'for X' structure (e.g. 'CAR-T cell therapy for solid
    tumors'), the tail words ('solid', 'tumors') are used as the filter so that
    broad-category reports are rejected when the research question is specifically
    about a sub-indication.

    A summary passes if ANY word from either the tail OR the core phrase appears
    in it. This prevents over-rejection when industry uses synonyms (e.g.
    'cultured meat' / 'lab-grown meat' for a 'cultivated meat' topic) — the
    core word 'meat' still matches even if tail words ('food', 'industry') don't.

    For topics without a preposition, falls back to core words of length >= 6.
    """
    core = _topic_core_phrase(topic)
    core_words = {
        w for w in _WORD_PATTERN.findall(core.lower())
        if len(w) >= 4 and w not in _TOPIC_STOPWORDS
    }
    tail_words = _topic_tail_words(topic, min_len=4)

    if tail_words:
        # Pass if ANY tail word OR ANY core word appears in the summary.
        filter_words = tail_words | core_words
    else:
        filter_words = {w for w in core_words if len(w) >= 6}

    if not filter_words:
        return True
    if url and _authority_category_for_url(url) is not None:
        # An official page: read the title with the excerpt, leave out the
        # words about keeping, and compare singular forms. A topic made only
        # of such words keeps them all.
        topical = {w for w in filter_words if w not in _STORAGE_WORDS}
        if topical:
            filter_words = topical
        page_words = set(_WORD_PATTERN.findall(f"{title} {summary}".lower()))
        return bool(
            {_singular(w) for w in filter_words}
            & {_singular(w) for w in page_words}
        )
    summary_words = set(_WORD_PATTERN.findall(summary.lower()))
    return bool(filter_words & summary_words)


_MARKET_INSTITUTIONAL_TYPES = frozenset(("research_institute", "government"))


def _document_keys(source: EvidenceSource) -> set[str]:
    """What makes this source one document with another: its address and its DOI.

    The evidence guardrail refuses an analysis whose domain lists one address or
    one DOI twice (evidence.validate_evidence_report). The analyst cannot change
    the sources it is given, so every retry is refused too and the run ends. The
    address is therefore the guardrail's own, canonicalize_url, with http and
    https read as one: any pair it would refuse shares a key here.

    Exact only. It says nothing about titles, and two articles of one site are
    two documents however alike their addresses are. market_selection.same_story
    is the looser rule for the market stage. It asks for a long final path
    segment, so it does not know ".../progress/32922.html" from its own copy.
    """
    keys = set()
    if source.url is not None:
        address = canonicalize_url(str(source.url))
        keys.add("url:" + address.removeprefix("https:").removeprefix("http:"))
    if source.doi:
        keys.add("doi:" + source.doi.lower())
    return keys


def _drop_repeated_documents(
    sources: Sequence[EvidenceSource],
    domain: Domain,
    audits: list[SearchAudit],
) -> list[EvidenceSource]:
    """The sources without a second listing of one document, the first kept.

    The last check before the analysts are given a domain's sources. Each path
    that adds a source has its own check; this one holds whichever path, and
    whichever later one, lets a repeat through.
    """
    kept: list[EvidenceSource] = []
    seen: set[str] = set()
    repeats: list[str] = []
    for source in sources:
        keys = _document_keys(source)
        if repeated := keys & seen:
            by_address = any(key.startswith("url:") for key in repeated)
            repeats.append(f"duplicate source: {source.url if by_address else source.doi}")
            continue
        seen |= keys
        kept.append(source)
    if repeats:
        audits.append(SearchAudit(
            domain=domain, query="[Duplicate-Check]", result_count=len(repeats), rejected_reasons=repeats,
        ))
    return kept


def _source_host(source: EvidenceSource) -> str:
    return (urlsplit(str(source.url)).hostname or "").lower() if source.url else ""


def _listed_copy(
    source: EvidenceSource,
    listed: Sequence[EvidenceSource],
) -> tuple[EvidenceSource | None, str]:
    """The listed market source that is the same story as ``source``, and why."""
    candidate = item_of(source)
    for other in listed:
        why = same_story(candidate, item_of(other))
        if why:
            return other, why
    return None, ""


def _site_is_full(source: EvidenceSource, listed: Sequence[EvidenceSource]) -> bool:
    """Whether the source's site already holds its share of the market slots."""
    site = site_of(str(source.url)) if source.url else ""
    if not site:
        return False
    held = sum(1 for other in listed if other.url and site_of(str(other.url)) == site)
    return held >= MARKET_SOURCES_PER_SITE


def _issuer_is_full(source: EvidenceSource, listed: Sequence[EvidenceSource]) -> bool:
    """Whether the source's issuer already holds its share of the market slots.

    A source that states no issuer has no mates and is never held here.
    """
    mates = issuer_mates(item_of(source), [item_of(other) for other in listed])
    return len(mates) >= MARKET_SOURCES_PER_ISSUER


def _over_its_share(source: EvidenceSource, listed: Sequence[EvidenceSource]) -> bool:
    """Whether the source's site or its issuer already holds its share."""
    return _site_is_full(source, listed) or _issuer_is_full(source, listed)


def _market_deferral(
    source: EvidenceSource,
    accepted: Sequence[EvidenceSource],
    earlier: Sequence[EvidenceSource] = (),
) -> str | None:
    """Why a market source waits for a slot nothing else fills, or None to admit it.

    The kind caps count what this pass accepted, as they always have. The
    site share and the issuer share also count ``earlier``, the sources a
    previous pass of the run kept: eight slots are one run's, whichever pass
    filled them.
    """
    if source.source_type in _MARKET_INSTITUTIONAL_TYPES:
        institutional = [
            other for other in accepted if other.source_type in _MARKET_INSTITUTIONAL_TYPES
        ]
        category = _authority_category_for_url(str(source.url)) if source.url is not None else None
        if category and any(
            other.url is not None and _authority_category_for_url(str(other.url)) == category
            for other in institutional
        ):
            return "authority category already covered"
        if len(institutional) >= _MARKET_INSTITUTIONAL_SOFT_CAP:
            return "institutional cap"
    elif source.source_type == "market_report":
        reports = sum(1 for other in accepted if other.source_type == "market_report")
        if reports >= _MARKET_REPORT_SOFT_CAP:
            return "market-report cap"
    if _site_is_full(source, (*earlier, *accepted)):
        site = site_of(str(source.url))
        return f"site share: {site} already holds {MARKET_SOURCES_PER_SITE}"
    if _issuer_is_full(source, (*earlier, *accepted)):
        return f"issuer share: {MARKET_SOURCES_PER_ISSUER} listed sources have its issuer"
    return None


def _collect_domain(
    domain: Domain,
    queries: list[str],
    searcher: SearchFunction,
    crossref: CrossrefClient,
    url_checker: UrlChecker,
    accessed_date: date,
    research_topic: str,
    *,
    minimum_sources: int,
    maximum_sources: int,
    blocked_dois: set[str] | None = None,
    blocked_titles: set[str] | None = None,
    academic_titles: Collection[str] | None = None,
    research_aliases: Sequence[str] = (),
    query_limits: Mapping[str, int] | None = None,
    user_topic: str = "",
    typed_topic: str = "",
    market_kept: Sequence[EvidenceSource] = (),
    product_pages_first: Collection[str] = (),
    foreign_titles: list[EvidenceSource] | None = None,
    topic_names: Collection[str] = (),
    named_titles: list[EvidenceSource] | None = None,
) -> tuple[list[EvidenceSource], list[SearchAudit]]:
    """Collect one domain's sources from web search.

    ``foreign_titles`` receives the patents rejected for a title in another
    script whose page can be looked up, for _add_patents_by_english_title().
    ``named_titles`` receives those rejected for sharing too few words whose
    title has one of ``topic_names``, for _add_patents_by_topic_name().

    ``market_kept`` is what an earlier market pass of the same run already
    holds. The company-news and native-language passes collect for the same
    slots, so a kept source's own page or a copy of its story is a duplicate
    here too, and a kept source counts toward its site's share.
    ``academic_titles`` holds only this run's academic titles, kept separate
    from ``blocked_titles`` so whole-title matching never drops a market source
    for matching another market source.
    ``typed_topic`` is the topic in the reader's own language: a patent or
    market title that names it passes the gates that read English words.
    """
    prefix = {"academic": "A", "patent": "P", "market": "M"}[domain]
    accepted: list[EvidenceSource] = []
    audits: list[SearchAudit] = []
    # Pre-populate patent title dedup from blocked_titles so that Serper
    # supplement runs (after Lens/USPTO) don't re-accept the same patents.
    seen_patent_titles: set[str] = (
        {_title_key(t) for t in (blocked_titles or set())}
        if domain == "patent" else set()
    )
    seen_academic_title_keys: set[str] = set()
    seen_locators: set[str] = set()
    seen_documents: set[str] = set().union(*map(_document_keys, market_kept))
    # Market domain: sources _market_deferral holds back wait here, so that
    # other kinds and other sites have a chance to fill the slots first. Each
    # remembers the query that found it, which is charged if it is promoted.
    _deferred: list[EvidenceSource] = []
    _deferred_by: dict[int, SearchAudit] = {}
    excluded_dois = {
        doi.lower()
        for doi in (blocked_dois or set())
    }
    excluded_titles = {title for title in (blocked_titles or set()) if title.strip()}
    # Pre-normalised keys of already-accepted titles (from OpenAlex pass or
    # prior queries) — used for academic title dedup across search batches.
    excluded_title_keys: set[str] = {
        _title_key(t) for t in excluded_titles
    }
    exact_academic_title_keys: set[str] = (
        {
            key
            for title in (academic_titles or ())
            if (key := _exact_academic_title_key(title)) is not None
        }
        if domain == "market"
        else set()
    )
    _pat_kws = _topic_keywords(research_topic) if domain == "patent" else frozenset()

    answered = False
    failure: SourceCollectionError | None = None
    failed_in_a_row = 0
    for query in queries:
        if len(accepted) >= maximum_sources:
            break
        try:
            response = searcher(query)
        except SourceCollectionError as exc:
            audits.append(SearchAudit(
                domain=domain, query=query, result_count=0,
                rejected_reasons=[f"{_SEARCH_FAILED}{exc}"],
            ))
            failure = exc
            failed_in_a_row += 1
            if failed_in_a_row == _MAX_FAILED_QUERIES_IN_A_ROW:
                break
            continue
        answered = True
        failed_in_a_row = 0
        organic = response.get("organic", [])
        results = [item for item in organic if isinstance(item, dict)]
        if query in product_pages_first:
            results = _product_pages_first(results)
        audit = SearchAudit(domain=domain, query=query, result_count=len(results))
        query_limit = (query_limits or {}).get(query)
        for result in results[:_SERPER_MAX_RESULTS_PER_QUERY]:
            if len(accepted) >= maximum_sources:
                break
            if query_limit is not None and len(audit.accepted_source_ids) >= query_limit:
                audit.rejected_reasons.append(
                    f"query source limit reached ({query_limit}); later results not read"
                )
                break
            # Use a stable placeholder; the real ID is assigned only when the
            # source is confirmed accepted so deferred sources never get the
            # same ID as an accepted source during interim processing.
            _tmp_src_id = f"{prefix}0"
            if domain == "market":
                candidate_doi = _extract_doi(
                    unquote(str(result.get("link", ""))),
                    str(result.get("snippet", "")),
                )
                if candidate_doi and candidate_doi.lower() in excluded_dois:
                    audit.rejected_reasons.append(
                        f"duplicates academic DOI: {candidate_doi}"
                    )
                    continue
                # A whole-title match against this run's academic sources (never
                # against market titles in blocked_titles) is rejected on any
                # site, even without a DOI or "[PDF]" prefix. Similarity
                # matching still runs only when the result looks academic:
                # company announcements and market articles share vocabulary
                # with papers but are distinct sources.
                result_link = str(result.get("link", ""))
                result_title = _clean_text(str(result.get("title", "")))
                result_host = (urlsplit(result_link).hostname or "").lower()
                result_title_key = _exact_academic_title_key(result_title)
                if (
                    result_title_key is not None
                    and result_title_key in exact_academic_title_keys
                ):
                    audit.rejected_reasons.append(
                        f"duplicates academic title: {result_title}"
                    )
                    continue
                result_looks_academic = (
                    candidate_doi is not None
                    or _host_matches(result_host, _ACADEMIC_PUBLISHER_DOMAINS)
                    or result_title.startswith("[PDF]")
                )
                if result_looks_academic:
                    duplicate_title = next(
                        (
                            title
                            for title in excluded_titles
                            if _title_similarity(result_title, title) >= _TITLE_BLOCKED_MATCH_THRESHOLD
                        ),
                        None,
                    )
                    if duplicate_title is not None:
                        audit.rejected_reasons.append(
                            f"duplicates academic title: {result_title}"
                        )
                        continue
            if domain == "academic":
                source, reason = _academic_source(
                    result, _tmp_src_id, crossref, accessed_date, research_topic,
                    aliases=research_aliases, user_topic=user_topic,
                )
            else:
                source, reason = _web_source(
                    result, _tmp_src_id, domain, accessed_date, url_checker
                )
            if source is None:
                audit.rejected_reasons.append(reason)
                continue
            _es = source.evidence_summary
            _cjk_count = sum(
                1 for c in _es if '一' <= c <= '鿿'
                or '぀' <= c <= 'ヿ'
                or '가' <= c <= '힯'
            )
            _min_chars = 40 if _cjk_count >= 15 else _MIN_EVIDENCE_SUMMARY_CHARS
            if len(_es) < _min_chars:
                audit.rejected_reasons.append(
                    f"evidence summary too thin "
                    f"({len(_es)} chars): {source.title!r}"
                )
                continue
            if domain == "market" and not _market_summary_relevant(
                source.evidence_summary, research_topic,
                title=source.title,
                url=str(source.url) if source.url is not None else "",
            ) and not _title_names_typed_topic(source.title, typed_topic):
                audit.rejected_reasons.append(
                    f"market summary lacks core topic keywords: {source.title!r}"
                )
                continue
            if domain == "patent" and _pat_kws:
                off_topic = _patent_title_rejection(source.title, research_topic, research_aliases, typed_topic)
                if off_topic is not None:
                    audit.rejected_reasons.append(off_topic)
                    if foreign_titles is not None and _title_in_another_script(source):
                        foreign_titles.append(source)
                    if (named_titles is not None
                            and _patent_title_has_name(source.title, research_topic, topic_names)
                            and _patent_electrode_rejection(source.title, research_topic) is None):
                        named_titles.append(source)
                    continue
            locator = source.doi or str(source.url)
            document = _document_keys(source)
            if locator.lower() in seen_locators or document & seen_documents:
                audit.rejected_reasons.append(f"duplicate source: {locator}")
                continue
            seen_locators.add(locator.lower())
            seen_documents |= document
            if domain == "academic":
                title_key = _title_key(source.title)
                if title_key and (title_key in seen_academic_title_keys or title_key in excluded_title_keys):
                    audit.rejected_reasons.append(
                        f"duplicate academic title: {source.title}"
                    )
                    continue
                seen_academic_title_keys.add(title_key)
            if domain == "patent":
                patent_title_key = _title_key(source.title)
                if patent_title_key and patent_title_key in seen_patent_titles:
                    audit.rejected_reasons.append(
                        f"duplicate patent family title: {source.title}"
                    )
                    continue
                # Google Patents titles carry the publication number, so the
                # whole-title key above never matched one invention filed in
                # several offices: five of eight slots in one run held the same
                # treatment. same_invention compares titles without the numbers
                # (docs/results-2026-10-22-patent-family-v1.md).
                kept_number = next(
                    (publication_number(str(kept.url), kept.title) for kept in accepted
                     if same_invention(source.title, str(source.url) if source.url else None,
                                       kept.title, str(kept.url) if kept.url else None)),
                    None,
                )
                if kept_number is not None:
                    audit.rejected_reasons.append(
                        f"duplicate patent family (same invention as {kept_number}): {source.title}"
                    )
                    continue
                seen_patent_titles.add(patent_title_key)
            if domain == "market":
                if _host_matches(_source_host(source), _ENCYCLOPEDIA_DOMAINS):
                    audit.rejected_reasons.append(
                        f"encyclopedia entry is not market evidence: {source.title!r}"
                    )
                    continue
                kept, why = _listed_copy(source, (*market_kept, *accepted))
                if kept is not None:
                    # One story, one slot. The copy nearer the issuer keeps
                    # it: it takes over the listed copy's place and id when
                    # it is the better of the two and the slot's own caps
                    # would have admitted it. A copy kept by an earlier pass
                    # is that pass's to hold and is never displaced.
                    position = next(
                        (index for index, listed in enumerate(accepted) if listed is kept),
                        None,
                    )
                    if (
                        position is not None
                        and prefer(item_of(source), item_of(kept))
                        and _market_deferral(
                            source,
                            [listed for listed in accepted if listed is not kept],
                            market_kept,
                        ) is None
                    ):
                        source.source_id = kept.source_id
                        accepted[position] = source
                        audit.rejected_reasons.append(
                            f"duplicate story ({why}); the copy at {_source_host(source)} "
                            f"replaces the one at {_source_host(kept)}: {source.title!r}"
                        )
                    else:
                        audit.rejected_reasons.append(
                            f"duplicate story ({why} as the copy at {_source_host(kept)}): "
                            f"{source.title!r}"
                        )
                    continue
                deferral = _market_deferral(source, accepted, market_kept)
                if deferral is not None:
                    _deferred.append(source)
                    _deferred_by[id(source)] = audit
                    audit.rejected_reasons.append(f"deferred ({deferral}): {source.title!r}")
                    continue
            source.source_id = f"{prefix}{len(accepted) + 1}"
            accepted.append(source)
            audit.accepted_source_ids.append(source.source_id)
        audits.append(audit)
        if len(accepted) >= maximum_sources:
            break

    if failure is not None and not answered:
        raise _NoQueryAnswered(str(failure), audits) from failure

    # Fill remaining market slots from the sources held back above, when
    # nothing else filled them. Those from a site and an issuer still within
    # their shares go first, in the order they arrived; a site or an issuer
    # already at its share adds a further source only to a slot that would
    # otherwise stay empty. Three releases one aggregator carries, or one
    # company wrote, are three sources, and a thin market registry reads to
    # the scorer as evidence about the technology. A held source that is a
    # copy of a story accepted since is dropped, not promoted.
    #
    # A source held for a share is charged to the query that found it, and a
    # query at its source limit promotes no more. Holding such a source does
    # not stop the query being read, so without the charge the first query
    # to meet a full site would supply every remaining slot, which is what
    # _MARKET_SOURCES_PER_QUERY exists to prevent.
    _promoted_deferred: list[EvidenceSource] = []
    _promotion_notes: list[str] = []
    _promoted_from: dict[int, int] = {}
    if domain == "market" and _deferred:
        for _within_share in (True, False):
            for _deferred_src in list(_deferred):
                if len(accepted) >= maximum_sources:
                    break
                _listed, _why = _listed_copy(_deferred_src, (*market_kept, *accepted))
                if _listed is not None:
                    _deferred.remove(_deferred_src)
                    _promotion_notes.append(
                        f"duplicate story ({_why} as the copy at {_source_host(_listed)}): "
                        f"{_deferred_src.title!r}"
                    )
                    continue
                _found_by = _deferred_by[id(_deferred_src)]
                if _over_its_share(_deferred_src, (*market_kept, *accepted)):
                    if _within_share:
                        continue
                    _limit = (query_limits or {}).get(_found_by.query)
                    _charged = len(_found_by.accepted_source_ids) + _promoted_from.get(id(_found_by), 0)
                    if _limit is not None and _charged >= _limit:
                        continue
                _deferred.remove(_deferred_src)
                _deferred_src.source_id = f"M{len(accepted) + 1}"
                accepted.append(_deferred_src)
                _promoted_deferred.append(_deferred_src)
                _promoted_from[id(_found_by)] = _promoted_from.get(id(_found_by), 0) + 1
    if _promoted_deferred or _promotion_notes:
        audits.append(SearchAudit(
            domain="market",
            query="[Deferred-Promotion]",
            result_count=len(_promoted_deferred) + len(_promotion_notes),
            accepted_source_ids=[s.source_id for s in _promoted_deferred],
            rejected_reasons=_promotion_notes,
        ))

    if len(accepted) < minimum_sources:
        rejected = list(
            dict.fromkeys(
                reason
                for audit in audits
                for reason in audit.rejected_reasons
            )
        )
        detail = "; ".join(rejected[:5]) or "search returned no usable candidates"
        raise SourceCollectionError(
            f"{domain} retrieval produced {len(accepted)} validated sources; "
            f"at least {minimum_sources} are required. Rejections: {detail}"
        )
    return accepted, audits


def _collect_academic_primary(
    topic: str,
    openalex: OpenAlexClient,
    s2: SemanticScholarClient,
    accessed_date: date,
    *,
    maximum_sources: int,
    weight_profile: str = "industrial",
    synonyms: list[str] | None = None,
    pubmed: "PubMedClient | None" = None,
    arxiv: "ArxivClient | None" = None,
    user_topic: str = "",
    names_from_titles: bool = False,
    relaxed_reserve: list[Callable[..., tuple[list[EvidenceSource], SearchAudit]]] | None = None,
    topic_names: set[str] | None = None,
) -> tuple[list[EvidenceSource], list[SearchAudit]]:
    """Collect academic sources via concurrent multi-API fetch with synonym,
    topic-cluster, MeSH, and citation-snowball expansion.

    ``names_from_titles`` is for a topic typed in another script: an OpenAlex
    title with a proper name of the topic then passes the title gate, see
    _topic_names.

    When ``relaxed_reserve`` is a list, a top-up function is appended to it;
    see _relaxed_top_up_factory.

    When ``topic_names`` is a set, the topic's proper names are added to it,
    whatever script the topic was typed in, for the patent search.
    """
    from concurrent.futures import ThreadPoolExecutor

    fetch_rows = max(20, maximum_sources * 4)
    recent_slots = (maximum_sources + 1) // 2
    all_synonyms = list(synonyms or [])

    pubmed_client = pubmed if pubmed is not None else PubMedClient()
    arxiv_client = arxiv if arxiv is not None else ArxivClient()

    accepted: list[EvidenceSource] = []
    seen_dois: set[str] = set()
    seen_title_keys: set[str] = set()
    seen_documents: set[str] = set()
    audits: list[SearchAudit] = []

    def _try_add(source: EvidenceSource, audit: SearchAudit) -> bool:
        doi_key = (source.doi or "").lower()
        if doi_key and doi_key in seen_dois:
            audit.rejected_reasons.append(f"duplicate DOI: {doi_key}")
            return False
        document = _document_keys(source)
        if document & seen_documents:
            audit.rejected_reasons.append(f"duplicate source: {source.doi or source.url}")
            return False
        tkey = _title_key(source.title)
        if tkey and tkey in seen_title_keys:
            audit.rejected_reasons.append(f"duplicate title: {source.title}")
            return False
        for existing in accepted:
            if _is_same_paper_title(source.title, existing.title):
                audit.rejected_reasons.append(
                    f"near-duplicate of '{existing.title}': {source.title}"
                )
                return False
        if doi_key:
            seen_dois.add(doi_key)
        seen_documents.update(document)
        seen_title_keys.add(tkey)
        accepted.append(source)
        audit.accepted_source_ids.append(source.source_id)
        return True

    def _fill_oa(
        works: list[dict],
        audit: SearchAudit,
        limit: int,
        *,
        match_topic: str = topic,
        title_gate: Callable[[str, str, str], bool] | None = None,
    ) -> None:
        """Convert and dedup OpenAlex works into accepted up to limit."""
        gate = title_gate or _academic_title_matches

        def names_or_gate(title: str, planned_topic: str, gate_user_topic: str) -> bool:
            words = map(_name_key, _TITLE_WORD.findall(title))
            return not names.isdisjoint(words) or gate(title, planned_topic, gate_user_topic)

        for work in works:
            if len(accepted) >= limit:
                break
            src_id = f"A{len(accepted) + 1}"
            source, reason = _academic_source_from_openalex(
                work, src_id, accessed_date, match_topic, s2_client=s2,
                user_topic=user_topic, title_gate=names_or_gate,
            )
            if source is None:
                audit.rejected_reasons.append(reason)
                continue
            _try_add(source, audit)

    def _fill(papers: list[dict], audit: SearchAudit, converter, limit: int) -> None:
        """Convert and dedup S2/PubMed/arXiv papers into accepted up to limit."""
        for paper in papers:
            if len(accepted) >= limit:
                break
            src_id = f"A{len(accepted) + 1}"
            source, reason = converter(
                paper, src_id, accessed_date, topic, user_topic=user_topic
            )
            if source is None:
                audit.rejected_reasons.append(reason)
                continue
            _try_add(source, audit)

    # ── Phase 1: concurrent raw fetch ─────────────────────────────────────────
    with ThreadPoolExecutor(max_workers=6) as pool:
        f_recent = pool.submit(
            openalex.search_recent, topic,
            since_year=date.today().year - 3, rows=fetch_rows,
        )
        f_cited  = pool.submit(openalex.search, topic, rows=fetch_rows)
        f_s2     = pool.submit(s2.search, topic, rows=fetch_rows)
        f_pubmed = pool.submit(pubmed_client.search, topic, rows=fetch_rows)
        f_arxiv  = pool.submit(arxiv_client.search, topic, rows=fetch_rows)
        syn_futures = {
            syn: pool.submit(openalex.search, syn, rows=fetch_rows // 2)
            for syn in all_synonyms
        }

    def _safe(future, label: str) -> list:
        try:
            return future.result()
        except (OSError, URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            audits.append(SearchAudit(
                domain="academic",
                query=f"[{label}] {topic}",
                result_count=0,
                rejected_reasons=[f"request failed: {exc}"],
            ))
            return []

    recent_works  = _safe(f_recent, "OA-Recent")
    cited_works   = _safe(f_cited,  "OA-Cited")
    s2_papers     = _safe(f_s2,     "S2")
    pm_papers     = _safe(f_pubmed, "PubMed")
    ax_papers     = _safe(f_arxiv,  "arXiv")
    syn_works_map = {syn: _safe(f, f"OA-Syn:{syn[:20]}") for syn, f in syn_futures.items()}

    found_names = _topic_names(
        topic, (_plain_latex(_clean_text(str(work.get("title") or ""))) for work in recent_works + cited_works),
    )
    if topic_names is not None:
        topic_names.update(found_names)
    names = found_names if names_from_titles else frozenset()

    # ── Phase 2: fill in priority order ───────────────────────────────────────
    recent_audit = SearchAudit(
        domain="academic",
        query=f"[OA-Recent] {topic}",
        result_count=len(recent_works),
    )
    cited_audit = SearchAudit(
        domain="academic",
        query=f"[OA-Cited] {topic}",
        result_count=len(cited_works),
    )
    audits.append(recent_audit)

    # Recent-slots first, falling back once to title+abstract if title-only
    # left recent slots free, then age-split cited track.
    _fill_oa(recent_works, recent_audit, limit=recent_slots)

    if len(accepted) < recent_slots:
        try:
            recent_abstract_works = openalex.search_recent(
                topic,
                since_year=date.today().year - 3,
                rows=fetch_rows,
                in_abstract=True,
            )
        except (OSError, URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            audits.append(SearchAudit(
                domain="academic",
                query=f"[OA-Recent-Abstract] {topic}",
                result_count=0,
                rejected_reasons=[f"request failed: {exc}"],
            ))
        else:
            recent_abstract_audit = SearchAudit(
                domain="academic",
                query=f"[OA-Recent-Abstract] {topic}",
                result_count=len(recent_abstract_works),
            )
            audits.append(recent_abstract_audit)
            _fill_oa(recent_abstract_works, recent_abstract_audit, limit=recent_slots)

    audits.append(cited_audit)

    _today = date.today()
    _cited_cutoff = _years_ago(_today, 7)
    cited_preferred = [w for w in cited_works if (p := _openalex_published_date(w)) is None or p >= _cited_cutoff]
    cited_fallback  = [w for w in cited_works if (p := _openalex_published_date(w)) is not None and p < _cited_cutoff]
    _fill_oa(cited_preferred + cited_fallback, cited_audit, limit=maximum_sources)

    def _alias_title_gate(title: str, alias: str, gate_user_topic: str) -> bool:
        # A paper found by another name may say the topic's own words instead:
        # "cultured meat" in the title, "cultivated meat" in the name (#1884).
        return any(
            _academic_title_matches(title, phrase, gate_user_topic) for phrase in (alias, topic)
        )

    # Synonym expansion (each synonym adds a separate audit row)
    for syn, syn_works in syn_works_map.items():
        if len(accepted) >= maximum_sources:
            break
        syn_audit = SearchAudit(
            domain="academic",
            query=f"[OA-Syn] {syn}",
            result_count=len(syn_works),
        )
        audits.append(syn_audit)
        _fill_oa(
            syn_works, syn_audit, limit=maximum_sources, match_topic=syn, title_gate=_alias_title_gate,
        )

    # S2 / PubMed / arXiv supplements when still short
    s2_audit: SearchAudit | None = None
    pm_audit: SearchAudit | None = None
    ax_audit: SearchAudit | None = None
    if len(accepted) < maximum_sources:
        s2_audit = SearchAudit(domain="academic", query=f"[S2] {topic}", result_count=len(s2_papers))
        audits.append(s2_audit)
        _fill(s2_papers, s2_audit, _academic_source_from_s2, maximum_sources)

    if len(accepted) < maximum_sources:
        pm_audit = SearchAudit(domain="academic", query=f"[PubMed] {topic}", result_count=len(pm_papers))
        audits.append(pm_audit)
        _fill(pm_papers, pm_audit, _academic_source_from_pubmed, maximum_sources)

    if len(accepted) < maximum_sources:
        ax_audit = SearchAudit(domain="academic", query=f"[arXiv] {topic}", result_count=len(ax_papers))
        audits.append(ax_audit)
        _fill(ax_papers, ax_audit, _academic_source_from_arxiv, maximum_sources)

    # ── Phase 4: Topic-ID cluster expansion ───────────────────────────────────
    _topic_id_counts: dict[str, int] = {}
    for work in recent_works + cited_works:
        for t in work.get("topics") or []:
            tid = t.get("id") or ""
            if tid:
                _topic_id_counts[tid] = _topic_id_counts.get(tid, 0) + 1
    top_topic_ids = sorted(_topic_id_counts, key=_topic_id_counts.__getitem__, reverse=True)[:2]

    if top_topic_ids and len(accepted) < maximum_sources:
        with ThreadPoolExecutor(max_workers=2) as pool:
            cl_futures = {pool.submit(openalex.search_by_topic, tid, rows=10): tid for tid in top_topic_ids}
        for future, tid in cl_futures.items():
            if len(accepted) >= maximum_sources:
                break
            try:
                cl_works = future.result()
            except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                cl_works = []
            if not cl_works:
                continue
            cl_audit = SearchAudit(
                domain="academic",
                query=f"[OA-Cluster:{tid.rsplit('/', 1)[-1]}] {topic}",
                result_count=len(cl_works),
            )
            audits.append(cl_audit)
            _fill_oa(cl_works, cl_audit, limit=maximum_sources)

    # ── Phase 5: PubMed MeSH expansion (biomedical topics only) ──────────────
    if weight_profile == "biomedical" and len(accepted) < maximum_sources:
        try:
            mesh_terms = pubmed_client.get_mesh_terms(topic, max_terms=3)
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            mesh_terms = []
        if mesh_terms:
            try:
                mesh_papers = pubmed_client.search_mesh(mesh_terms, rows=fetch_rows // 2)
            except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                mesh_papers = []
            if mesh_papers:
                mesh_audit = SearchAudit(
                    domain="academic",
                    query=f"[PubMed-MeSH:{', '.join(mesh_terms[:2])}] {topic}",
                    result_count=len(mesh_papers),
                )
                audits.append(mesh_audit)
                _fill(mesh_papers, mesh_audit, _academic_source_from_pubmed, maximum_sources)

    # ── Phase 6: Citation snowball ────────────────────────────────────────────
    def _citation_title_gate(title: str, planned_topic: str, gate_user_topic: str) -> bool:
        # A cited paper is found through the paper that cites it, not through
        # a search phrase, so its title may use the words of an alias rather
        # than the phrase that retrieved the citing paper.  Accept it when
        # the gate accepts it for the topic or for any alias, judged against
        # the same user topic as every other lane.
        return any(
            _academic_title_matches(title, candidate, gate_user_topic)
            for candidate in (planned_topic, *all_synonyms)
        )

    if len(accepted) < maximum_sources:
        snowball_candidates = sorted(
            [s for s in accepted if s.doi and (s.citation_count or 0) >= 5],
            key=lambda s: s.citation_count or 0,
            reverse=True,
        )[:3]
        if snowball_candidates:
            with ThreadPoolExecutor(max_workers=3) as pool:
                ref_futures = {pool.submit(openalex.fetch_referenced_works, s.doi, top_n=25): s for s in snowball_candidates}
            all_ref_ids: list[str] = []
            for future in ref_futures:
                try:
                    all_ref_ids.extend(future.result())
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    pass
            if all_ref_ids:
                try:
                    snowball_works = openalex.fetch_works_by_ids(all_ref_ids, rows=15)
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    snowball_works = []
                if snowball_works:
                    sb_audit = SearchAudit(
                        domain="academic",
                        query=f"[OA-Snowball] {topic}",
                        result_count=len(snowball_works),
                    )
                    audits.append(sb_audit)
                    _fill_oa(
                        snowball_works, sb_audit, limit=maximum_sources,
                        title_gate=_citation_title_gate,
                    )

    # An empty result that was really a refusal or a failure must not read as
    # "no papers on this topic". The S2/PubMed/arXiv rows exist only when the
    # earlier lanes left slots open, so a refusal gets a row of its own; every
    # OpenAlex call shares one client, noted on the OA-Cited row.
    for label, client, audit, fetched in (
        ("OA-Cited", openalex, cited_audit, cited_works),
        ("S2", s2, s2_audit, s2_papers),
        ("PubMed", pubmed_client, pm_audit, pm_papers),
        ("arXiv", arxiv_client, ax_audit, ax_papers),
    ):
        error = getattr(client, "last_error", None)
        if not error:
            continue
        if audit is None:
            audit = SearchAudit(domain="academic", query=f"[{label}] {topic}", result_count=len(fetched))
            audits.append(audit)
        audit.rejected_reasons.append(f"{_SEARCH_FAILED}{error}")

    if relaxed_reserve is not None:
        relaxed_reserve.append(_relaxed_top_up_factory(
            topic, accessed_date, s2,
            [
                (recent_works, _academic_source_from_openalex, topic),
                (cited_works, _academic_source_from_openalex, topic),
                *((works, _academic_source_from_openalex, syn) for syn, works in syn_works_map.items()),
                (s2_papers, _academic_source_from_s2, topic),
                (pm_papers, _academic_source_from_pubmed, topic),
                (ax_papers, _academic_source_from_arxiv, topic),
            ],
        ))
    return accepted, audits


def _relaxed_top_up_factory(
    topic: str,
    accessed_date: date,
    s2: SemanticScholarClient,
    pools: list[tuple[list[dict[str, Any]], Callable[..., tuple[EvidenceSource | None, str]], str]],
) -> Callable[[int, Sequence[EvidenceSource]], tuple[list[EvidenceSource], SearchAudit]]:
    """Admit candidates the pre-R5 gate accepts, only to reach the academic minimum.

    The live check (results-2026-10-21-academic-gate-live-v1.md) found a plan
    drifting from the user's words leave R5 one paper where the earlier gate
    found eight, and the run failed. The top-up runs last, after the web
    fallback, converts the already fetched candidates lazily, and marks each
    source it admits so the evidence shows how it got in.
    """

    def top_up(needed: int, kept: Sequence[EvidenceSource]) -> tuple[list[EvidenceSource], SearchAudit]:
        audit = SearchAudit(
            domain="academic",
            query=f"[Relaxed-Title-Gate] {topic}",
            result_count=sum(len(items) for items, _converter, _match in pools),
        )
        added: list[EvidenceSource] = []
        for items, converter, match_topic in pools:
            for item in items:
                if len(added) >= needed:
                    return added, audit
                extra = {"s2_client": s2} if converter is _academic_source_from_openalex else {}
                source, _reason = converter(
                    item, f"A{len(kept) + len(added) + 1}", accessed_date, match_topic,
                    title_gate=_legacy_academic_title_gate, **extra,
                )
                if source is None or any(
                    _document_keys(source) & _document_keys(other)
                    or _is_same_paper_title(source.title, other.title)
                    for other in (*kept, *added)
                ):
                    continue
                source.credibility_reason = (
                    f"{source.credibility_reason}; admitted by the earlier, looser title "
                    "gate only to reach the academic minimum"
                )
                added.append(source)
                audit.accepted_source_ids.append(source.source_id)
        return added, audit

    return top_up


def _renumber(sources: list[EvidenceSource], prefix: str) -> None:
    """Reassign sequential source IDs in-place after merging from multiple providers."""
    for i, src in enumerate(sources, start=1):
        src.source_id = f"{prefix}{i}"


# Web search returns market sources undated, so every report listed them as
# "n.d." and a 2021 hiring announcement read like this week's news. Each
# accepted source that should_date() admits takes the publication date its
# own page states in metadata; the rule was registered and tested once
# before adoption (docs/results-2026-10-22-market-page-dates-v1.md), and
# should_date() says what was added to it since. The
# step has a deadline so one slow site cannot hold up the run: a page not
# read in time stays undated. A "[Page-Dates]" audit row names the sources
# dated this way; every other dated market source took its date from search.
_PAGE_DATE_WORKERS = 8
_PAGE_DATE_DEADLINE_SECONDS = 20.0


def _date_market_pages(
    sources: list[EvidenceSource],
    accessed_date: date,
    page_dater: PageDater,
) -> SearchAudit | None:
    """Date undated market sources from their own pages; None if none was eligible."""
    from concurrent.futures import ThreadPoolExecutor, wait

    pending = [
        source for source in sources
        if source.published_date is None
        and should_date(source.source_type, str(source.url) if source.url else None)
    ]
    if not pending:
        return None
    pool = ThreadPoolExecutor(max_workers=min(_PAGE_DATE_WORKERS, len(pending)))
    futures = {pool.submit(page_dater, str(source.url), accessed_date): source
               for source in pending}
    done, _late = wait(futures, timeout=_PAGE_DATE_DEADLINE_SECONDS)
    # Late pages are abandoned rather than awaited; each fetch has its own timeout.
    pool.shutdown(wait=False, cancel_futures=True)
    dated: list[str] = []
    notes: list[str] = []
    for future, source in futures.items():
        if future not in done:
            notes.append(f"{source.source_id}: page not read within {_PAGE_DATE_DEADLINE_SECONDS:g} s")
            continue
        if future.exception() is not None:
            notes.append(f"{source.source_id}: page could not be read")
            continue
        found, method = future.result()
        if found is None and method == "unread":
            notes.append(f"{source.source_id}: page could not be read")
            continue
        if found is None or found > accessed_date:
            notes.append(f"{source.source_id}: no publication date found")
            continue
        source.published_date = found
        dated.append(source.source_id)
    return SearchAudit(
        domain="market",
        query="[Page-Dates] publication date stated by each source's own page",
        result_count=len(pending),
        accepted_source_ids=dated,
        rejected_reasons=notes,
    )


# Web search returns patent rows without an applicant: 66 of 69 saved runs
# listed none, and each row's publisher read "Google". Each web-search patent
# takes the current assignee its Google Patents page lists, checked in
# docs/results-2026-10-22-patent-applicants-check.md. A "[Patent-Applicants]"
# audit row records which rows were named and why the others were not.
#
# Unlike the page dates, which come from many sites, these pages all come from
# one. They are read one after another, and a refusal ends the reading: all
# eight used to be asked for at once, so a site refusing the first still got
# the other seven.
_APPLICANT_DEADLINE_SECONDS = 20.0
_APPLICANT_NOTE = (" Applicant: as listed by Google Patents, which notes its list may be "
                   "inaccurate; not a legal title search.")
# _web_source() writes a patent's note with the year from its number or from a
# labelled publication date in its search snippet, and with no year otherwise.
# Once the page dates the row, the note gives that date's year, so a report
# does not list one year as the date and another in the note. Notes of any
# other shape are left as they are.
_NOTE_YEAR = re.compile(r"; publication year: \d{4}; ")
_NOTE_CLAIM_CLAUSE = "; legal scope still requires claim review."


def _note_with_page_year(note: str, year: int) -> str:
    """Put the page date's year in a web-search patent note, or add it where the note has none."""
    if _NOTE_YEAR.search(note):
        return _NOTE_YEAR.sub(f"; publication year: {year}; ", note, count=1)
    if note.endswith(_NOTE_CLAIM_CLAUSE):
        return f"{note[:-len(_NOTE_CLAIM_CLAUSE)]}; publication year: {year}{_NOTE_CLAIM_CLAUSE}"
    return note


def _ask_in_turn(lookup: ApplicantLookup, links: list[str]) -> "list[Future[Any] | str]":
    """Each link's finished lookup, one at a time, or the note for a link that has none.

    The deadline is shared. A lookup that outlasts it is abandoned rather than
    awaited (each fetch has its own timeout), and nothing is asked after it.
    """
    from concurrent.futures import ThreadPoolExecutor, wait

    late = f"page not read within {_APPLICANT_DEADLINE_SECONDS:g} s"
    ends = time.monotonic() + _APPLICANT_DEADLINE_SECONDS
    answers: list[Future[Any] | str] = []
    stopped = ""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        for link in links:
            if not stopped and time.monotonic() >= ends:
                stopped = late
            if stopped:
                answers.append(stopped)
                continue
            future = pool.submit(lookup, link)
            wait([future], timeout=max(0.0, ends - time.monotonic()))
            if not future.done():
                stopped = late
                answers.append(late)
                continue
            answers.append(future)
            if future.exception() is None:
                _names, status, *extra = future.result()
                if status == "unreadable" and len(extra) > 1 and is_refusal(extra[1]):
                    stopped = f"no applicant found (unreadable); {NOT_ASKED}"
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return answers


class _PatentPages:
    """A page lookup for one run: no page is read twice, and none after a refusal."""

    def __init__(self, lookup: ApplicantLookup) -> None:
        self._lookup = lookup
        self._answers: dict[str, Any] = {}
        self._refused = False

    def __call__(self, url: str) -> Any:
        page = google_patents_url(url) or url
        if page not in self._answers:
            if self._refused:
                return [], "unreadable", {}, NOT_ASKED, ""
            answer = self._lookup(url)
            _names, status, *extra = answer
            self._refused = status == "unreadable" and len(extra) > 1 and is_refusal(extra[1])
            self._answers[page] = answer
        return self._answers[page]


# A patent found with a Chinese or Japanese title shares no word with the English
# topic, so it was rejected unread: 149 of 3,042 title rejections in the saved
# runs (#1886). Its Google Patents page has an English title.
_ENGLISH_TITLE_PAGES = 6


def _title_in_another_script(source: EvidenceSource) -> bool:
    """Whether a patent's title is not in Latin script and its page can be looked up."""
    from academic_agent.language import detect_language

    return (not detect_language(source.title).startswith("en")
            and source.url is not None and google_patents_url(str(source.url), source.title) is not None)


def _same_invention_in(source: EvidenceSource, others: Sequence[EvidenceSource]) -> EvidenceSource | None:
    return next((other for other in others
                 if same_invention(source.title, str(source.url), other.title,
                                   str(other.url) if other.url else None)), None)


def _add_patents_by_english_title(
    patents: list[EvidenceSource],
    candidates: list[EvidenceSource],
    free: int,
    topic: str,
    aliases: Sequence[str],
    lookup: ApplicantLookup,
) -> SearchAudit | None:
    """Fill free patent places with candidates whose page gives an English title on the topic.

    Adds to patents and returns the audit row, or None when no page was asked for.
    """
    pending: list[EvidenceSource] = []
    for source in candidates:
        if len(pending) < _ENGLISH_TITLE_PAGES and _same_invention_in(source, (*patents, *pending)) is None:
            pending.append(source)
    if free <= 0 or not pending:
        return None
    links = [google_patents_url(str(source.url), source.title) or str(source.url) for source in pending]
    added: list[str] = []
    notes: list[str] = []
    titles = 0
    for source, link, answer in zip(pending, links, _ask_in_turn(lookup, links), strict=True):
        number = publication_number(link) or link
        if isinstance(answer, str):
            notes.append(f"{number}: {answer.replace('no applicant found', 'no title found')}")
            continue
        if answer.exception() is not None:
            notes.append(f"{number}: page could not be read")
            continue
        _names, status, *extra = answer.result()
        title = extra[2] if len(extra) > 2 else ""
        if not title:
            why = extra[1] if len(extra) > 1 else ""
            notes.append(f"{number}: no title found ({status})" + (f"; {why}" if why else ""))
            continue
        titles += 1
        english = source.model_copy(update={"title": f"{number} - {title}"})
        reason = _patent_title_rejection(english.title, topic, aliases)
        if reason is None and (kept := _same_invention_in(english, patents)) is not None:
            reason = (f"duplicate patent family (same invention as "
                      f"{publication_number(str(kept.url), kept.title)}): {english.title}")
        if reason is None and free <= 0:
            reason = f"no free place: {english.title!r}"
        if reason is not None:
            notes.append(reason)
            continue
        free -= 1
        english.source_id = f"P{len(patents) + 1}"
        patents.append(english)
        added.append(english.source_id)
    return SearchAudit(
        domain="patent",
        query=f"[Patent-Titles] English title from {titles} of {len(pending)} Google Patents pages",
        result_count=len(pending),
        accepted_source_ids=added,
        rejected_reasons=notes,
    )


def _add_patents_by_topic_name(
    patents: list[EvidenceSource],
    waiting: Sequence[EvidenceSource],
    free: int,
    names: Collection[str],
) -> SearchAudit | None:
    """Fill free patent places with patents whose title has a proper name of the topic.

    Adds to patents and returns the audit row, or None when no patent waited.
    """
    if not waiting:
        return None
    added: list[str] = []
    notes: list[str] = []
    for source in waiting:
        if any(_document_keys(source) & _document_keys(kept) or _title_key(source.title) == _title_key(kept.title)
               for kept in patents):
            notes.append(f"duplicate source: {source.url}")
        elif (kept := _same_invention_in(source, patents)) is not None:
            notes.append(f"duplicate patent family (same invention as "
                         f"{publication_number(str(kept.url), kept.title)}): {source.title}")
        elif len(added) >= free:
            notes.append(f"no free place: {source.title!r}")
        else:
            source.source_id = f"P{len(patents) + 1}"
            patents.append(source)
            added.append(source.source_id)
    return SearchAudit(
        domain="patent",
        query=f"[Patent-Names] free places filled with titles that name the topic ({', '.join(sorted(names))})",
        result_count=len(waiting),
        accepted_source_ids=added,
        rejected_reasons=notes,
    )


def _name_patent_applicants(
    sources: list[EvidenceSource],
    lookup: ApplicantLookup,
) -> tuple[dict[str, list[str]], list[SearchAudit]]:
    """Name web-search patents' applicants, and date them, from one read of each patent's page.

    Returns ({source_id: company names, [] if inventor-owned}, audit rows): one
    row for the applicants and, when the lookup reports dates, one for them.
    The first counts the pages asked for and says why each was not read, in
    words patent_applicants.unread_reason() reads back; the second counts the
    pages read.
    The page's publication date replaces the row's date whatever it was: the
    row had at best the year out of the publication number as 1 January, and
    on the saved registries a third of those years were wrong. The note's
    publication year follows it (_note_with_page_year).
    """
    pending = [source for source in sources
               if source.url is not None and google_patents_url(str(source.url), source.title)]
    if not pending:
        return {}, []

    def page_link(source: EvidenceSource) -> str:
        # A Patentscope row whose link has only an internal record id is looked
        # up by the Google Patents page of the number its title starts with.
        url = str(source.url)
        return url if publication_number(url) else google_patents_url(url, source.title) or url

    answers = _ask_in_turn(lookup, [page_link(source) for source in pending])
    companies: dict[str, list[str]] = {}
    named: list[str] = []
    notes: list[str] = []
    dated: list[str] = []
    date_notes: list[str] = []
    saw_dates = False
    pages_read = 0
    for source, future in zip(pending, answers, strict=True):
        if isinstance(future, str):
            notes.append(f"{source.source_id}: {future}")
            continue
        if future.exception() is not None:
            notes.append(f"{source.source_id}: page could not be read")
            continue
        names, status, *extra = future.result()
        pages_read += status not in {"unreadable", "no_number"}
        if extra:
            saw_dates = True
            published = extra[0].get("publication") if isinstance(extra[0], dict) else None
            if isinstance(published, date):
                if source.published_date is not None and source.published_date != published:
                    date_notes.append(f"{source.source_id}: {source.published_date.isoformat()} replaced by "
                                      f"{published.isoformat()} from the page")
                source.published_date = published
                source.credibility_reason = _note_with_page_year(source.credibility_reason, published.year)
                dated.append(source.source_id)
            elif status not in {"unreadable", "no_number"}:
                date_notes.append(f"{source.source_id}: page states no publication date")
        if status == "named" and names:
            source.publisher = "; ".join(names)
            companies[source.source_id] = names
        elif status == "individual":
            # Inventor-owned: name the inventors, never list them as companies.
            source.publisher = ("Individual inventor: " + "; ".join(names)) if names else "Individual inventor"
            companies[source.source_id] = []
        else:
            why = extra[1] if len(extra) > 1 else ""
            notes.append(f"{source.source_id}: no applicant found ({status})" + (f"; {why}" if why else ""))
            continue
        source.credibility_reason += _APPLICANT_NOTE
        named.append(source.source_id)
    audits = [SearchAudit(
        domain="patent",
        query="[Patent-Applicants] current assignee from each patent's Google Patents page",
        result_count=len(pending),
        accepted_source_ids=named,
        rejected_reasons=notes,
    )]
    if saw_dates:
        audits.append(SearchAudit(
            domain="patent",
            query="[Patent-Dates] publication date from each patent's Google Patents page",
            result_count=pages_read,
            accepted_source_ids=dated,
            rejected_reasons=date_notes,
        ))
    return companies, audits


# Read by api/runs.py to name the stop (code "topic_not_translated").
UNTRANSLATED_TOPIC_ERROR = (
    "Topic planning produced no English search phrase: the topic was not "
    "translated into English, so nothing was searched."
)


def _require_english_search_phrase(
    search_topic: str, display_topic: str, plan: Any, *, minimum_sources: int,
) -> None:
    """Stop before any search when the search phrase is not in English.

    Every backend is searched with this phrase, and every academic gate reads
    only its [a-z] words. A phrase in Chinese gives them none, so the title
    gate passes every title and the final relevance filter scores every paper
    the same and keeps them all. Four production runs on 2026-11-23 searched
    with a Chinese topic as typed (the planner and the translation after it
    had both come back empty) and kept eight papers on Chinese literature,
    translation studies and dam safety as their academic evidence; all four
    failed later anyway, after their paid web searches.

    The same script test as detect_language: Chinese, Japanese, Korean,
    Arabic, Russian and Hindi text is caught, a Latin-script phrase is not. A
    confirmed reading is held to it as well, aliases and components
    included: they are searched and gated the same way. (The planner drops
    such aliases and components itself; a confirmed plan is the caller's
    own, so it is stopped rather than quietly changed.)
    """
    from academic_agent.language import detect_language

    phrases = (search_topic, *plan.aliases, *plan.components)
    if all(detect_language(phrase).startswith("en") for phrase in phrases):
        return
    raise SourceCollectionError(
        UNTRANSLATED_TOPIC_ERROR,
        diagnostics={
            "version": 1,
            "stage": "topic_planning",
            "input_topic": display_topic,
            "search_topic": search_topic,
            "aliases": list(plan.aliases),
            # False: the model wrote no reading; True: a reading was confirmed or written so.
            "planned": plan.planned,
            "accepted_sources": 0,
            "required_sources": minimum_sources,
            "audit": [],
        },
    )


def collect_source_collection(
    topic: str,
    *,
    searcher: SearchFunction | None = None,
    crossref: CrossrefClient | None = None,
    openalex: OpenAlexClient | None = None,
    s2: SemanticScholarClient | None = None,
    pubmed: "PubMedClient | None" = None,
    arxiv: "ArxivClient | None" = None,
    lens: "LensPatentClient | None" = None,
    url_checker: UrlChecker = check_public_url,
    page_dater: PageDater = page_publication_date,
    patent_applicant_lookup: ApplicantLookup = patent_page_facts,
    minimum_sources: int = 3,
    maximum_sources: int = 8,
    accessed_date: date | None = None,
    paper_seed: "EvidenceSource | None" = None,  # noqa: F821
    extra_market_queries: list[str] | None = None,
    weight_profile: str | None = None,
    search_plan: "SearchPlan | None" = None,
    jurisdiction: str | None = None,
) -> SourceCollection:
    # ── Language detection & search planning ─────────────────────────────────
    from academic_agent.language import (
        TopicSearchPlan, _strip_assessment_terms,
        detect_language, get_lang_info, plan_topic_search, translate_headings,
    )
    from academic_agent.evidence import _REQUIRED_REPORT_HEADINGS

    # Keep presentation and retrieval concerns separate. The former must show
    # what the user actually submitted; the latter needs a compact English noun
    # phrase rather than a literal translation of conversational instructions.
    display_topic = " ".join(topic.split())
    if len(display_topic) < 3:
        raise SourceCollectionError("Research topic must contain at least 3 characters.")
    if minimum_sources < 1 or maximum_sources < minimum_sources:
        raise ValueError("Source count bounds are invalid.")

    lang_code = detect_language(display_topic)
    lang_info = get_lang_info(lang_code)
    is_native = not lang_code.startswith("en")
    if search_plan is not None:
        # The user confirmed this reading before the run started; planning
        # again could hand the run a different one.
        plan = TopicSearchPlan(
            search_topic=_strip_assessment_terms(search_plan.search_topic),
            aliases=tuple(_strip_assessment_terms(a) for a in search_plan.aliases),
            components=search_plan.components,
        )
    else:
        plan = plan_topic_search(display_topic, n=2)
    if not plan.resolved:
        raise SourceCollectionError(
            "Could not identify an assessable technology or research subject "
            "in the submitted description.",
            diagnostics={
                "version": 1,
                "stage": "topic_planning",
                "input_topic": display_topic,
                "search_topic": "",
                "aliases": [],
                "accepted_sources": 0,
                "required_sources": minimum_sources,
                "audit": [],
            },
        )

    normalized_topic = " ".join(plan.search_topic.split())
    if len(normalized_topic) < 3:
        raise SourceCollectionError(
            "Topic normalisation produced no usable academic search phrase.",
            diagnostics={
                "version": 1,
                "stage": "topic_planning",
                "input_topic": display_topic,
                "search_topic": normalized_topic,
                "aliases": list(plan.aliases),
                "accepted_sources": 0,
                "required_sources": minimum_sources,
                "audit": [],
            },
        )
    _require_english_search_phrase(
        normalized_topic, display_topic, plan, minimum_sources=minimum_sources,
    )
    native_topic = display_topic if is_native else None
    topic_synonyms = list(plan.aliases)
    # The words the user typed anchor the academic title gate, when they name a topic.
    academic_anchor = _academic_anchor_topic(display_topic, normalized_topic, topic_synonyms)
    # A caller-supplied profile decides retrieval, not just scoring. It used to
    # be applied by the worker *after* this function returned, which meant a
    # user who corrected an auto-detection to "biomedical" got biomedical
    # weights over sources gathered as industrial — and the biomedical branch
    # below (PubMed MeSH expansion) had already been skipped. The override
    # arrived too late to change the evidence it was meant to change.
    #
    # An unrecognised name falls back to detection rather than to "industrial":
    # the weights table silently defaults unknown profiles to industrial, so
    # accepting a typo here would look like a working override while quietly
    # scoring against the wrong rubric.
    if weight_profile and weight_profile not in _WEIGHT_PROFILES:
        warnings.warn(
            f"unknown weight_profile {weight_profile!r}; detecting from the "
            f"topic instead. Known profiles: {sorted(_WEIGHT_PROFILES)}"
        )
        weight_profile = None
    weight_profile = weight_profile or _detect_weight_profile(normalized_topic)

    # Translate report headings once so guardrails and the LLM use the same strings.
    if is_native:
        localized_headings = list(
            translate_headings(_REQUIRED_REPORT_HEADINGS, lang_info["name"])
        )
    else:
        localized_headings = []

    # Retrieval failures recorded rather than raised; see the except blocks
    # around the patent supplement and the market domain below.
    failed_domains: dict[str, str] = {}

    patent_cc  = lang_info.get("patent_cc", "")
    ema_first = _ema_first(normalized_topic, weight_profile, jurisdiction)
    query_map = _queries(
        normalized_topic,
        native_topic=native_topic,
        patent_cc=patent_cc,
        weight_profile=weight_profile,
        components=plan.components,
        ema_first=ema_first,
    )
    ema_queries = [query for query in query_map["market"] if "site:ema.europa.eu" in query]
    if extra_market_queries:
        # Prepend broader domain queries so they run before the topic-specific ones.
        query_map["market"] = list(extra_market_queries) + query_map["market"]

    resolved_crossref = crossref or CrossrefClient()
    resolved_openalex = openalex or OpenAlexClient()
    resolved_s2       = s2 or SemanticScholarClient()
    resolved_date     = accessed_date or date.today()
    all_audits: list[SearchAudit] = []
    academic_web_queries_attempted: set[str] = set()

    def _academic_shortage_diagnostics(stage: str, accepted_sources: int) -> dict[str, Any]:
        """Snapshot retrieval state before a SourceCollection exists.

        Successful runs persist the complete audit in validated_sources.json.
        A failed academic minimum has no collection to serialise, so attaching
        this snapshot to the exception is the only way those candidate counts
        and rejection reasons can reach the run directory and the browser.
        """
        return {
            "version": 1,
            "stage": stage,
            "input_topic": display_topic,
            "search_topic": normalized_topic,
            "aliases": topic_synonyms,
            "accepted_sources": accepted_sources,
            "required_sources": minimum_sources,
            # The words a "score=-1" removal lacked (_setting_terms). Added
            # 2026-11-27; older diagnostics have no key, and the page then
            # says "the topic's setting" without naming it.
            "setting_terms": _setting_terms(normalized_topic, topic_synonyms),
            "audit": [audit.model_dump(mode="json") for audit in all_audits],
        }

    # Default (English) web search client — only instantiated when no searcher
    # is injected. Tavily when TAVILY_API_KEY is set, else Serper — see
    # default_web_search_client() for why there are two.
    if searcher is None:
        default_search_client = default_web_search_client()
        resolved_searcher = default_search_client.search
    else:
        resolved_searcher = searcher

    # Native-language client (only instantiated when needed)
    if is_native and searcher is None:
        native_serper = default_web_search_client(gl=lang_info["gl"], hl=lang_info["hl"])
    else:
        native_serper = None

    # ── Academic: OpenAlex primary, S2 supplement, Serper+Crossref fallback ──
    relaxed_reserve: list[Callable[..., tuple[list[EvidenceSource], SearchAudit]]] = []
    topic_names: set[str] = set()
    academic, oa_audits = _collect_academic_primary(
        normalized_topic, resolved_openalex, resolved_s2, resolved_date,
        maximum_sources=maximum_sources,
        weight_profile=weight_profile,
        synonyms=topic_synonyms,
        pubmed=pubmed,
        arxiv=arxiv,
        user_topic=academic_anchor,
        names_from_titles=is_native,
        relaxed_reserve=relaxed_reserve,
        topic_names=topic_names,
    )
    all_audits.extend(oa_audits)

    if len(academic) < minimum_sources:
        needed = maximum_sources - len(academic)
        existing_dois = {src.doi for src in academic if src.doi}
        fallback_queries = query_map["academic"]
        academic_web_queries_attempted.update(fallback_queries)
        try:
            fallback, fb_audits = _collect_domain(
                "academic",
                fallback_queries,
                resolved_searcher, resolved_crossref, url_checker,
                resolved_date, normalized_topic,
                minimum_sources=0,
                maximum_sources=needed,
                blocked_dois=existing_dois,
                blocked_titles={src.title for src in academic},
                research_aliases=topic_synonyms,
                user_topic=academic_anchor,
            )
            all_audits.extend(fb_audits)
            for src in fallback:
                if src.doi and src.doi.lower() in existing_dois:
                    continue
                if src.doi:
                    existing_dois.add(src.doi.lower())
                academic.append(src)
                if len(academic) >= maximum_sources:
                    break
        except SourceCollectionError as _fb_err:
            all_audits.extend(getattr(_fb_err, "audits", []))
            all_audits.append(SearchAudit(
                domain="academic",
                query="[Serper-Fallback]",
                result_count=0,
                rejected_reasons=[str(_fb_err)],
            ))

    # Last resort before the shortage error: the earlier title gate, only up to the minimum.
    if len(academic) < minimum_sources and relaxed_reserve:
        topped_up, relaxed_audit = relaxed_reserve[0](minimum_sources - len(academic), academic)
        all_audits.append(relaxed_audit)
        academic.extend(topped_up)

    # Backfill citation_count for any source still missing it.
    # DOI sources → OpenAlex.  arXiv-only sources (no DOI) → Semantic Scholar arXiv lookup.
    # Run concurrently — both APIs are free, ~150 ms each.
    _needs_citation_doi    = [src for src in academic if src.citation_count is None and src.doi]
    _needs_citation_arxiv  = [
        src for src in academic
        if src.citation_count is None and not src.doi
        and src.url and "arxiv.org/abs/" in str(src.url)
    ]

    def _fetch_citation_doi(src: EvidenceSource) -> None:
        cited = resolved_openalex.fetch_citation_by_doi(src.doi)  # type: ignore[arg-type]
        if cited is not None:
            src.citation_count = cited

    def _fetch_citation_arxiv(src: EvidenceSource) -> None:
        _m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", str(src.url or ""), re.IGNORECASE)
        arxiv_id = _m.group(1) if _m else ""
        if not arxiv_id:
            return
        s2_url = f"https://api.semanticscholar.org/graph/v1/paper/arXiv:{arxiv_id}?fields=citationCount"
        try:
            _s2_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "")
            _s2_headers = {"User-Agent": "AcademicAgentSourceCollector/1.0"}
            if _s2_key:
                _s2_headers["x-api-key"] = _s2_key
            req = Request(s2_url, headers=_s2_headers)
            s2_wait_turn()  # these lookups run in a pool; S2 allows one per second
            with urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            count = data.get("citationCount")
            if count is not None:
                src.citation_count = int(count)
        except (OSError, URLError, TimeoutError, json.JSONDecodeError, ValueError, TypeError):
            pass

    if _needs_citation_doi or _needs_citation_arxiv:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as _pool:
            list(_pool.map(_fetch_citation_doi,   _needs_citation_doi))
            list(_pool.map(_fetch_citation_arxiv, _needs_citation_arxiv))

    # Re-evaluate credibility_tier after backfill.
    # A2: sources initially downgraded for "0 citations" → upgrade if citations now found.
    # A3: arXiv preprints with >= 10 backfilled citations → upgrade to "high".
    for _src in academic:
        if _src.credibility_tier != "medium" or not _src.citation_count:
            continue
        _is_arxiv = _src.url and "arxiv.org/abs/" in str(_src.url)
        _reason = _src.credibility_reason or ""
        if _is_arxiv and _src.citation_count >= 10:
            _src.credibility_tier = "high"
            _src.credibility_reason = (
                f"High-impact preprint: {_src.citation_count} citations (backfilled via S2)"
            )
        elif "0 citation" in _reason and _src.citation_count > 0:
            _src.credibility_tier = "high"
            _src.credibility_reason = (
                f"Upgraded after backfill: {_format_citations(_src.citation_count)}"
            )

    # A count the backfill found reaches the saved record and the scorer; say it
    # in the note too, with where it came from, so the reference list shows it.
    # A note that already states its citations is left as it is.
    for _src in _needs_citation_doi + _needs_citation_arxiv:
        if _src.citation_count is None or "citation" in _src.credibility_reason.lower():
            continue
        _src.credibility_reason += (
            f" {_format_citations(_src.citation_count)} "
            f"({'OpenAlex' if _src.doi else 'Semantic Scholar'})."
        )

    if len(academic) < minimum_sources:
        raise SourceCollectionError(
            f"academic retrieval produced {len(academic)} validated sources "
            f"(OpenAlex + Serper+Crossref combined); "
            f"at least {minimum_sources} are required.",
            diagnostics=_academic_shortage_diagnostics(
                "academic_validation", len(academic)
            ),
        )

    # ── Patents: Lens.org primary → Serper fallback ───────────────────────────
    patents: list[EvidenceSource] = []
    patent_audits: list[SearchAudit] = []
    patent_pages = _PatentPages(patent_applicant_lookup)
    lens_client = lens if lens is not None else LensPatentClient()
    if lens_client.api_key:
        seen_lens_ids: set[str] = set()
        seen_patent_titles: set[str] = set()
        # Lens uses a structured JSON query — pass the clean topic, not Serper
        # site:-qualified strings which return 0 results from the Lens API.
        lens_results = lens_client.search(normalized_topic, rows=maximum_sources * 3)
        lens_audit = SearchAudit(
            domain="patent",
            query=f"[Lens.org] {normalized_topic}",
            result_count=len(lens_results),
        )
        # getattr, not attribute access: `lens` is a dependency-injection
        # point that accepts any object exposing .search()/.api_key, and
        # several stand-ins already do. Requiring a new attribute would
        # break every one of them for a field that is optional by nature.
        _lens_error = getattr(lens_client, "last_error", None)
        if _lens_error:
            # Structured patent search was unavailable, so this run's patents
            # come from web search alone — which carries titles and abstracts
            # but no applicant field, and the patent task reads an empty
            # assignee list as "the source did not expose it". Recording the
            # cause here keeps a reader of the audit trail from concluding the
            # landscape was searched and found bare.
            lens_audit.rejected_reasons.append(
                f"{_SEARCH_FAILED}Lens.org unavailable ({_lens_error}); "
                "patent evidence for this run came from web search only"
            )
            print(
                f"[sources] Lens.org unavailable ({_lens_error}) — "
                "falling back to web search for patents",
                file=sys.stderr, flush=True,
            )
        for rec in lens_results:
            if len(patents) >= maximum_sources:
                break
            lid = str(rec.get("lens_id") or "").strip()
            if lid in seen_lens_ids:
                lens_audit.rejected_reasons.append(f"duplicate lens_id: {lid}")
                continue
            source_id = f"P{len(patents) + 1}"
            source, reason = _patent_source_from_lens(rec, source_id, resolved_date, normalized_topic)
            if source is None:
                lens_audit.rejected_reasons.append(reason)
                continue
            tkey = _title_key(source.title)
            if tkey and tkey in seen_patent_titles:
                lens_audit.rejected_reasons.append(f"duplicate patent title: {source.title}")
                continue
            seen_lens_ids.add(lid)
            seen_patent_titles.add(tkey)
            patents.append(source)
            lens_audit.accepted_source_ids.append(source_id)
        patent_audits.append(lens_audit)



    # Always run a targeted Google Patents / WIPO Serper search as a geographic
    # supplement: Lens.org skews toward Chinese and Asian patents, while the
    # site:-qualified Serper queries surface US, EP, and WO records not always
    # represented in the Lens index.
    #
    # The 3-slot cap keeps Serper a supplement while Lens is working. When Lens
    # returns nothing — expired key, quota exhausted, API change — that cap
    # silently became the total: Serper was matching 10 patents per topic and
    # every run still ended with exactly 3, across all ten benchmark topics.
    # A supplement's ceiling must not survive the failure of the primary source,
    # so Serper takes the full remaining budget once Lens contributes nothing.
    _named_titles: list[EvidenceSource] = []
    _places_for_names = 0
    _gp_remaining = max(0, maximum_sources - len(patents))
    if _gp_remaining > 0:
        _SUPPLEMENT_SLOTS = 3
        _gp_slots = _gp_remaining if not patents else min(_SUPPLEMENT_SLOTS, _gp_remaining)
        _foreign_titles: list[EvidenceSource] = []
        try:
            serper_patents, serper_patent_audits = _collect_domain(
                "patent",
                query_map["patent"],
                resolved_searcher, resolved_crossref, url_checker,
                resolved_date, normalized_topic,
                minimum_sources=0,
                maximum_sources=_gp_slots,
                blocked_titles={p.title for p in patents},
                research_aliases=topic_synonyms,
                typed_topic=native_topic or "",
                foreign_titles=_foreign_titles,
                topic_names=topic_names,
                named_titles=_named_titles,
            )
        except SourceCollectionError as exc:
            # minimum_sources=0 means this cannot raise for finding too little;
            # reaching here means the search backend itself failed. Whatever
            # Lens already returned is still worth having, and an assessment
            # without the web-search supplement beats no assessment at all.
            failed_domains["patent"] = str(exc)
            serper_patents, serper_patent_audits = [], getattr(exc, "audits", [])
        patent_audits.extend(serper_patent_audits)
        _places_for_names = _gp_slots + len(patents)
        patents.extend(serper_patents)
        _title_audit = _add_patents_by_english_title(
            patents, _foreign_titles, _gp_slots - len(serper_patents),
            normalized_topic, topic_synonyms, patent_pages,
        )
        if _title_audit is not None:
            patent_audits.append(_title_audit)
        _places_for_names -= len(patents)

    all_audits.extend(patent_audits)

    # ── Market: English Serper + native-language Serper supplement ────────────
    # The market queries end with the topic in the user's language, and the
    # native supplement below asks for it again. The second reading is not a
    # repeat: it has no per-query source limit, and Serper answers it for
    # another country and language. Tavily has no such setting, so there the
    # two requests are the same bytes: the first answer is kept and read twice
    # rather than paid for twice.
    market_searcher = resolved_searcher
    native_answers: list[dict[str, Any]] = []
    if getattr(native_serper, "ignores_locale", False):
        def market_searcher(query: str) -> dict[str, Any]:
            answer = resolved_searcher(query)
            if query == native_topic:
                native_answers.append(answer)
            return answer
    academic_titles = {src.title for src in academic}
    try:
        market, market_audits = _collect_domain(
            "market",
            query_map["market"],
            market_searcher, resolved_crossref, url_checker,
            resolved_date, normalized_topic,
            minimum_sources=0,
            maximum_sources=maximum_sources,
            blocked_dois={src.doi for src in academic if src.doi is not None},
            blocked_titles=academic_titles,
            academic_titles=academic_titles,
            query_limits=_market_query_limits(query_map["market"], plan.components),
            product_pages_first=ema_queries if ema_first else (),
            typed_topic=native_topic or "",
        )
    except SourceCollectionError as exc:
        # Losing the market domain used to lose the whole run, including the
        # academic sources already validated above — the most expensive part,
        # discarded because a different backend was down.
        #
        # Degrading has its own hazard, which is why failed_domains exists:
        # the scoring rubric reads a thin market registry as evidence about
        # the technology ("only forecasts -> score from academic evidence,
        # typically TRL 2-5"). An empty market domain caused by an outage
        # would therefore produce a confident, low, and wrong score. The
        # difference has to travel with the data, not be inferred from it.
        #
        # minimum_sources=0 means finding one market source, or none, is a
        # result rather than a failure: reaching here means a search backend
        # raised, so failed_domains only ever names a domain that was not
        # searched (#1629).
        failed_domains["market"] = str(exc)
        market, market_audits = [], getattr(exc, "audits", [])
    all_audits.extend(market_audits)

    # ── Company-news coverage guard ───────────────────────────────────────────
    # Market reports are easy to collect but don't show real commercial activity.
    # If no company_disclosure or reputable_news source was collected (meaning all
    # sources are market-forecast reports), run a targeted pass with news-signal
    # queries designed to surface press releases and trade-press articles about
    # specific companies.
    _COMPANY_NEWS_TYPES = frozenset(("company_disclosure", "reputable_news"))
    _company_news_count = sum(1 for s in market if s.source_type in _COMPANY_NEWS_TYPES)
    if _company_news_count < 1:
        # Trigger regardless of whether market slots are full: if all slots are
        # market_report sources, replace the last one so company news is represented.
        _cn_years = _recent_years()
        _company_news_queries = [
            f"{normalized_topic} company commercial product launch news {_cn_years}",
            f"{normalized_topic} manufacturer production deployment announcement "
            f"press release {_cn_years}",
        ]
        try:
            _cn_sources, _cn_audits = _collect_domain(
                "market",
                _company_news_queries,
                resolved_searcher, resolved_crossref, url_checker,
                resolved_date, normalized_topic,
                minimum_sources=0,
                maximum_sources=max(2, maximum_sources - len(market)),
                blocked_dois={src.doi for src in academic if src.doi is not None},
                blocked_titles=academic_titles | {src.title for src in market},
                academic_titles=academic_titles,
                market_kept=market,
                typed_topic=native_topic or "",
            )
            all_audits.extend(_cn_audits)
            for _cn in _cn_sources:
                if _cn.source_type not in _COMPANY_NEWS_TYPES:
                    continue
                if len(market) < maximum_sources:
                    market.append(_cn)
                else:
                    # Slots are full — swap out the last market_report source so at
                    # least one company/trade-press source is present.
                    for _i in range(len(market) - 1, -1, -1):
                        if market[_i].source_type == "market_report":
                            market[_i] = _cn
                            break
                    else:
                        continue  # no market_report to replace; skip
                break  # one company-news source secured is enough
        except SourceCollectionError as exc:
            all_audits.extend(getattr(exc, "audits", []))

    # Supplement market with native-language search when input is non-English.
    if native_serper is not None and native_topic and len(market) < maximum_sources:
        try:
            native_market, native_market_audits = _collect_domain(
                "market",
                [native_topic],          # topic in user's language as the query
                (lambda _query: native_answers[0]) if native_answers else native_serper.search,
                resolved_crossref, url_checker,
                resolved_date, normalized_topic,
                minimum_sources=0,
                maximum_sources=maximum_sources - len(market),
                blocked_dois={src.doi for src in academic if src.doi is not None},
                blocked_titles=academic_titles | {src.title for src in market},
                academic_titles=academic_titles,
                market_kept=market,
                typed_topic=native_topic or "",
            )
            all_audits.extend(native_market_audits)
            market.extend(native_market)
        except SourceCollectionError as exc:
            all_audits.extend(getattr(exc, "audits", []))

    # Before the filters, which count what they keep against a minimum: a
    # repeat counted there would stand in for a source they then drop.
    academic = _drop_repeated_documents(academic, "academic", all_audits)
    patents = _drop_repeated_documents(patents, "patent", all_audits)
    market = _drop_repeated_documents(market, "market", all_audits)

    # When a paper_seed is present it will contribute one guaranteed academic source,
    # so lower min_keep by 1 to avoid discarding valid search results unnecessarily.
    _ac_min_keep = 2 if paper_seed is not None else 3
    academic, _ac_removed = _filter_by_relevance(
        academic, normalized_topic, min_score=3, min_keep=_ac_min_keep,
        aliases=topic_synonyms,
    )
    _record_relevance_filter(_ac_removed, "academic", all_audits, min_score=3)


    required_search_sources = max(
        0, minimum_sources - (1 if paper_seed is not None else 0)
    )
    if len(academic) < required_search_sources:
        # The first fallback is intentionally driven by the pre-filter count.
        # Moving it would discard useful provider diversity on healthy topics.
        # This second, bounded pass exists only for the opposite seam: enough
        # candidates arrived to suppress that fallback, but none survived the
        # precision-first domain screen. Lowering the score or promoting the
        # rejected candidates would make the run finish by admitting evidence
        # we already know belongs to another field.
        recovery_queries = [
            query
            for query in _academic_recovery_queries(
                normalized_topic, topic_synonyms
            )
            if query not in academic_web_queries_attempted
        ]
        for query in recovery_queries:
            if query not in query_map["academic"]:
                query_map["academic"].append(query)
        academic_web_queries_attempted.update(recovery_queries)

        previously_seen = [
            *academic,
            *(source for source, _score in _ac_removed),
        ]
        recovered, recovery_audits = _collect_domain(
            "academic",
            recovery_queries,
            resolved_searcher, resolved_crossref, url_checker,
            resolved_date, normalized_topic,
            minimum_sources=0,
            maximum_sources=maximum_sources - len(academic),
            blocked_dois={
                source.doi for source in previously_seen
                if source.doi is not None
            },
            blocked_titles={source.title for source in previously_seen},
            research_aliases=topic_synonyms,
            user_topic=academic_anchor,
        )
        all_audits.extend(recovery_audits)
        recovered, recovery_removed = _filter_by_relevance(
            recovered, normalized_topic, min_score=3, min_keep=0,
            aliases=topic_synonyms,
        )
        _record_relevance_filter(
            recovery_removed, "academic", all_audits, min_score=3,
            query="[Relevance-Recovery-Filter]",
        )
        academic.extend(recovered)
    # Patents skip the hard domain-keyword exclusion for the same reason market
    # sources do, only more so: a patent title claims the invention, not its
    # application. "Electronic skin, preparation method and use thereof" is
    # exactly the right hit for a tactile-sensor topic, yet it names no
    # application domain, so the -1 rule would drop it — and -1 is excluded even
    # by the min_keep fallback, which is how a topic ended up with zero patents.
    patents, _pat_removed = _filter_by_relevance(patents, normalized_topic, min_score=1, min_keep=1,
                                                 skip_domain_filter=True, typed_topic=native_topic or "")
    _record_relevance_filter(_pat_removed, "patent", all_audits, min_score=1)
    # After the filter: it keeps a patent without a word of the topic only while
    # no other has one, so a patent added before it could push that one out.
    _name_audit = _add_patents_by_topic_name(patents, _named_titles, _places_for_names, topic_names)
    if _name_audit is not None:
        all_audits.append(_name_audit)

    # An alias is the same topic in other words, and market queries use only
    # the main phrase, so the scoring is the only place the alias is used.
    market, _mkt_removed = _filter_by_relevance(
        market, normalized_topic, min_score=2, min_keep=2,
        skip_domain_filter=True, aliases=topic_synonyms, typed_topic=native_topic or "",
    )
    _record_relevance_filter(_mkt_removed, "market", all_audits, min_score=2)
    if paper_seed is not None:
        academic = [paper_seed] + academic
    # Again: the recovery pass and the seed joined after the first check. The
    # minimum below then counts documents, and names a shortage as one.
    academic = _drop_repeated_documents(academic, "academic", all_audits)
    if len(academic) < minimum_sources:
        raise SourceCollectionError(
            f"academic relevance filtering retained {len(academic)} validated sources; "
            f"at least {minimum_sources} are required.",
            diagnostics=_academic_shortage_diagnostics(
                "academic_relevance_filter", len(academic)
            ),
        )
    _renumber(academic, "A")
    _renumber(patents, "P")
    _renumber(market, "M")
    page_dates_audit = _date_market_pages(market, resolved_date, page_dater)
    if page_dates_audit is not None:
        all_audits.append(page_dates_audit)
    applicant_names, applicant_audits = _name_patent_applicants(patents, patent_pages)
    all_audits.extend(applicant_audits)
    unread_patents = (
        list(unread_patent_pages({"audit": [a.model_dump() for a in applicant_audits]})[0])
        if applicant_audits else None
    )

    # Extract unique competitor/assignee names from patent sources.
    _GENERIC_ASSIGNEES = frozenset({
        "uspto", "lens.org", "serper", "google", "google patents", "wipo", "epo",
        "patentsview", "justia", "espacenet", "unknown", "",
        "patent applicant",  # Lens fallback when no applicant extracted
    })
    seen_assignees: set[str] = set()
    patent_assignees: list[str] = []
    for ps in patents:
        raw = (ps.publisher or "").strip()
        # Names read from a Google Patents page can hold commas ("University of
        # California, San Diego"); only Lens publishers are comma-joined lists.
        names = applicant_names[ps.source_id] if ps.source_id in applicant_names else raw.split(",")
        for name in names:
            name = name.strip()
            if name and name.lower() not in _GENERIC_ASSIGNEES and name not in seen_assignees:
                seen_assignees.add(name)
                patent_assignees.append(name)

    return SourceCollection(
        topic=normalized_topic,
        display_topic=display_topic,
        search_aliases=topic_synonyms,
        search_components=list(plan.components),
        output_language=lang_info["name"],
        localized_headings=localized_headings,
        weight_profile=weight_profile,
        collected_at=datetime.now(UTC),
        academic_sources=academic,
        patent_sources=patents,
        patent_assignees=patent_assignees,
        unread_patent_pages=unread_patents,
        market_sources=market,
        academic_queries=query_map["academic"],
        patent_queries=query_map["patent"],
        market_queries=query_map["market"],
        authority_coverage=_measure_authority_coverage(
            normalized_topic, weight_profile, market
        ),
        component_coverage=_measure_component_coverage(
            plan.components,
            (*academic, *patents, *market),
        ),
        scope_warning=_clinical_scope_warning(
            normalized_topic, weight_profile
        ),
        audit=all_audits,
        failed_domains=failed_domains,
    )
