"""The sources of a report as BibTeX and RIS (web/static/js/source_export.js)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from academic_agent.report_display import _published_for_display
from academic_agent.source_pipeline import _APPLICANT_NOTE

ROOT = Path(__file__).resolve().parents[1]

PAPER = {"id": "A1", "title": "A paper", "publisher": "Annu Rev Med", "date": "2024-05-17",
         "doi": "10.1146/annurev_med(12)3", "url": "https://doi.org/10.1146/annurev_med%2812%293?a=1&b=2#c",
         "accessed": "2026-12-30", "credibility": "high"}
PATENT = {"id": "P2", "title": "A patent", "publisher": "Example Co Ltd", "date": "2017", "doi": None,
          "url": "https://patents.google.com/patent/US1", "accessed": "2026-12-30", "credibility": "medium"}
LISTED_PATENT = {**PATENT, "id": "P4", "title": "CN118120356A - A title - Google Patents",
                 "publisher": "Google Patents", "date": None, "url": None, "accessed": None, "credibility": None}
PAGE = {"id": "M3", "title": "市场报告", "publisher": None, "date": None, "doi": None, "url": None,
        "accessed": None, "credibility": None}


def _export(*sources: dict, dates: tuple = ()) -> dict:
    node = shutil.which("node")
    assert node, "Node is required; this browser boundary cannot be silently skipped"
    result = subprocess.run([node, str(ROOT / "tests/js/source_export_contract.mjs")],
                            input=json.dumps({"root": str(ROOT), "sources": sources, "dates": dates}),
                            text=True, encoding="utf-8", capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_paper_a_patent_and_a_page_field_by_field():
    written = _export(PAPER, PATENT, LISTED_PATENT, PAGE)
    assert written["bibtex"] == """\
@article{A1,
  title = {A paper},
  journal = {Annu Rev Med},
  date = {2024-05-17},
  year = {2024},
  doi = {10.1146/annurev_med(12)3},
  url = {https://doi.org/10.1146/annurev_med%2812%293?a=1&b=2#c},
  urldate = {2026-12-30},
  note = {Credibility: high}
}

@patent{P2,
  title = {A patent},
  publisher = {Example Co Ltd},
  date = {2017},
  year = {2017},
  url = {https://patents.google.com/patent/US1},
  urldate = {2026-12-30},
  note = {Credibility: medium}
}

@patent{P4,
  title = {A title},
  number = {CN118120356A}
}

@misc{M3,
  title = {市场报告}
}
"""
    assert written["ris"].split("\r\n") == [
        "TY  - JOUR", "ID  - A1", "TI  - A paper", "T2  - Annu Rev Med", "PY  - 2024", "DA  - 2024/05/17/",
        "DO  - 10.1146/annurev_med(12)3", "UR  - https://doi.org/10.1146/annurev_med%2812%293?a=1&b=2#c",
        "Y2  - 2026/12/30/", "N1  - Credibility: high", "ER  - ", "",
        "TY  - PAT", "ID  - P2", "TI  - A patent", "PB  - Example Co Ltd", "PY  - 2017", "DA  - 2017///",
        "UR  - https://patents.google.com/patent/US1", "Y2  - 2026/12/30/", "N1  - Credibility: medium",
        "ER  - ", "",
        "TY  - PAT", "ID  - P4", "TI  - A title", "SN  - CN118120356A", "ER  - ", "",
        "TY  - ELEC", "ID  - M3", "TI  - 市场报告", "ER  - ", "",
    ]


def _fields(**fields) -> tuple[dict, dict]:
    """What each format writes for one source, without the fields every source has."""
    written = _export({**PAGE, "title": "A title", **fields})
    bibtex = dict(re.findall(r"^  (\w+) = \{(.*)\},?$", written["bibtex"], re.M))
    ris = dict(line.split("  - ", 1) for line in written["ris"].split("\r\n") if line[:2] not in ("", "TY", "ID", "ER"))
    return bibtex, ris


@pytest.mark.parametrize("name", ["Zenodo", "arXiv", "IEEE", "Elsevier BV", "Springer Science and Business Media LLC",
                                  "IOP Publishing", "Preprints.org"])
def test_a_paper_keeps_a_publisher_that_is_no_journal(name):
    assert _fields(id="A1", publisher=name) == (
        {"title": "A title", "publisher": name}, {"TI": "A title", "PB": name})


@pytest.mark.parametrize("name", ["OpenAlex", "Semantic Scholar"])
def test_a_database_is_neither_journal_nor_publisher(name):
    assert _fields(id="A1", publisher=name) == ({"title": "A title"}, {"TI": "A title"})
    assert _fields(id="M1", publisher=name)[0]["publisher"] == name


@pytest.mark.parametrize(("saved", "title", "number"), [
    ("US9876543B2 - Solid electrolyte - Google Patents", "Solid electrolyte", "US9876543B2"),
    ("Solid electrolyte - Google Patents", "Solid electrolyte", None),
    ("Li-ion - a solid electrolyte", "Li-ion - a solid electrolyte", None),
    ("US9876543B2 - Google Patents", "US9876543B2", None),
    ("US9876543B2 -  - Google Patents", "US9876543B2 -", None),
])
def test_a_patent_title_gives_its_number(saved, title, number):
    bibtex, ris = _fields(id="P1", title=saved)
    assert (bibtex["title"], bibtex.get("number")) == (title, number)
    assert (ris["TI"], ris.get("SN")) == (title, number)
    # The same words are the title of a page.
    assert _fields(id="M1", title=saved)[1]["TI"] == re.sub(r"\s+", " ", saved)


def test_the_site_is_named_as_on_the_page():
    pattern = re.compile(r"const PATENT_SITE_SUFFIX = (/.+/u);")
    page, export = (pattern.search((ROOT / "web/static/js" / name).read_text(encoding="utf-8")).group(1)
                    for name in ("result.js", "source_export.js"))
    assert page == export


def test_a_title_stays_inside_its_field():
    title = "50% {off} & a_b #1 $x^2~\\\r\n}\r\nER  - \r\n\u2028@misc{x, author = {Nobody}}"
    hostile = {**PAGE, "title": title, "publisher": "A\nTY  - BOOK", "doi": "10.1/a}b{", "url": "https://x.test/?q={}"}
    written = _export(hostile, PAPER)

    entry, second = written["bibtex"].split("\n\n")
    assert second.startswith("@article{A1,\n")
    assert entry.split("\n") == [
        "@misc{M3,",
        r"  title = {50\% \{off\} \& a\_b \#1 \$x\textasciicircum{}2\textasciitilde{}\textbackslash{} \} ER -"
        r" @misc\{x, author = \{Nobody\}\}},",
        "  publisher = {A TY - BOOK},",
        "  doi = {10.1/a%7Db%7B},",
        "  url = {https://x.test/?q=%7B%7D}",
        "}",
    ]
    lines = written["ris"].split("\r\n")
    assert [line[:2] for line in lines[:7]] == ["TY", "ID", "TI", "PB", "DO", "UR", "ER"]
    assert lines[2] == r"TI  - 50% {off} & a_b #1 $x^2~\ } ER - @misc{x, author = {Nobody}}"
    assert not re.search(r"[\r\n\u2028]", "".join(lines))
    assert sum(line.startswith("TY  - ") for line in lines) == 2


def test_the_buttons_save_both_files():
    written = _export(PAPER)
    assert written["group"] == {"role": "group", "label": "Export sources"}
    assert written["buttons"] == [["button", "BibTeX"], ["button", "RIS"]]
    assert written["saved"] == [
        ["a-report.bib", "application/x-bibtex;charset=utf-8", written["bibtex"]],
        ["a-report.ris", "application/x-research-info-systems;charset=utf-8", written["ris"]],
    ]
    assert _export()["group"] is None


def test_a_patent_with_only_its_year_known_has_only_that():
    """The same rule as the report's reference list, on the same notes."""
    year = "Secondary patent aggregator record; publication year: 2019; verify."
    cases = [
        ("P1", "2019-01-01", year), ("P1", "2019-01-01", year + _APPLICANT_NOTE), ("P1", "2019-01-01", "No year."),
        ("P1", "2019-01-01", "publication year: 2018;"), ("P1", "2019-01-01", "publication year: 20190;"),
        ("P1", "2019-03-04", year), ("A1", "2019-01-01", year),
    ]
    expected = [_published_for_display(source_id, published, note.rstrip(". ")) for source_id, published, note in cases]
    assert expected[:3] == ["2019", "2019-01-01", "2019-01-01"]
    assert _export(PAPER, dates=(*cases, ("P1", None, None)))["dates"] == [*expected, None]
