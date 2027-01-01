"""Read the Word file delivered by the API, including its OOXML relationships.

Text alone cannot prove editable headings/tables, safe links or RTL layout.
These assertions inspect the delivered package as well as python-docx's reader.
"""

from __future__ import annotations

from datetime import date
from io import BytesIO
import json
from unittest.mock import patch
from urllib.parse import unquote
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from lxml import etree
import pytest

from academic_agent import report_checks, report_summary
from academic_agent.checkpoints import CheckpointIdentity, CheckpointStore, hash_text
from academic_agent.report_display import display_parts
from academic_agent.report_applicability import add_applicability_block
from academic_agent.report_display import HEADING_TRANSLATIONS, REPORT_HEADINGS
from academic_agent.run_spec import DecisionContext, RunSpec
from api import runs, samples
from api.main import app

RUN = "20270101T000000Z-" + "a" * 32
MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
def stored(tmp_path, monkeypatch):
    runs._registry.clear()
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", tmp_path)
    directory = tmp_path / RUN
    directory.mkdir()
    yield directory
    runs._registry.clear()


def _status(directory, language="English", **fields):
    (directory / "status.json").write_text(json.dumps({
        "stage": "Done", "done": True, "error": None,
        "topic": "特高压直流输电" if "Chinese" in language else "Editable assessment",
        "output_language": language, **fields,
    }), encoding="utf-8")


def _fixture(directory, language):
    chinese = language == "Simplified Chinese"
    slug = "uhvdc-transmission-zh" if chinese else "perovskite-silicon-tandem"
    report = samples.read_sample(slug)
    # New controls live in this test, never in byte-frozen experiment fixtures.
    report += (
        "\n\n## 编辑验证 Editable controls\n\n"
        "**Editable bold** and [A1].\n\n"
        "A sentence immediately before a list:\n"
        "1. Parent one\n  - Nested bullet\n    1. Nested number\n    2. Second number\n2. Parent two\n\n"
        "| Metric 指标 | Value 数值 |\n| --- | --- |\n| Editable cell | 42 |\n\n"
        "### Level three\n\n#### Level four\n\n##### Level five\n\n###### Level six\n\n"
        "Reference [A1] https://example.test/word-reference\n"
    )
    (directory / "commercialization_report.md").write_text(report, encoding="utf-8")
    (directory / "commercialization_scores.json").write_text(
        json.dumps(samples.read_sample_scores(slug)), encoding="utf-8")
    (directory / "validated_sources.json").write_text(json.dumps({
        "academic_sources": [{}], "patent_sources": [{}], "market_sources": [{}],
    }), encoding="utf-8")
    context = DecisionContext() if chinese else DecisionContext(
        asset_description="A laboratory tandem solar module",
        target_application="Utility-scale electricity",
        decision_owner="Technology transfer office", decision_type="License the technology",
    )
    RunSpec(topic="Editable assessment", decision_context=context).save(directory)
    _status(directory, language, decision_gate=context.gate_snapshot())
    return report


def _get():
    response = TestClient(app).get(f"/api/runs/{RUN}/report.docx")
    assert response.status_code == 200, response.text[:300] if response.status_code != 200 else ""
    assert response.headers["content-type"] == MIME
    return response


def _xml(data, name="word/document.xml"):
    with ZipFile(BytesIO(data)) as archive:
        return etree.fromstring(archive.read(name))


def _text(node):
    return "".join(node.itertext()) if node.tag == qn("w:t") else "".join(
        item.text or "" for item in node.iter(qn("w:t")))


def _links(data):
    relationships = _xml(data, "word/_rels/document.xml.rels")
    return [node.get("Target") for node in relationships if node.get("Type", "").endswith("/hyperlink")]


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
def test_delivered_word_keeps_display_structure_scores_checks_and_links(stored, language):
    """An editable report must contain the display text and its summary, not a renamed Markdown file."""
    raw = _fixture(stored, language)
    response = _get()
    doc = Document(BytesIO(response.content))
    xml = _xml(response.content)
    text = _text(xml)
    shown = "".join(display_parts(raw, language))
    title = shown.splitlines()[0].lstrip("# ")
    assert any(p.text == title and p.style.name == "Heading 1" for p in doc.paragraphs)
    for level in range(3, 7):
        assert any(p.text == f"Level {['zero', 'one', 'two', 'three', 'four', 'five', 'six'][level]}"
                   and p.style.name == f"Heading {level}" for p in doc.paragraphs)
    assert any([cell.text for cell in row.cells] == ["Editable cell", "42"]
               for table in doc.tables for row in table.rows)
    assert any(run.bold and run.text == "Editable bold" for p in doc.paragraphs for run in p.runs)
    assert "[A1]" in text
    assert "https://example.test/word-reference" in _links(response.content)
    assert all(target.startswith(("http://", "https://")) for target in _links(response.content))
    state = runs.get_state(RUN)
    checks = report_checks.checks_line(state, language)
    assert checks and checks[0] in text and checks[1] in text
    scores = samples.read_sample_scores("uhvdc-transmission-zh" if "Chinese" in language else "perovskite-silicon-tandem")
    assert report_summary.fixed1(scores["overall_score"]) in text
    assert report_summary.copy_for(language)["dim_patent"] in text
    assert "summary::" not in text and "摘要：:" not in text
    assert " - Google Patents" not in text
    if language == "English":
        assert "DEFER" in text and "Technology transfer office" in text
    header = unquote(response.headers["content-disposition"])
    assert header.count(".docx") == 2 and ".pdf" not in header
    if "Chinese" in language:
        assert "特高压直流输电" in header and "filename*=UTF-8''" in header
        for run in xml.iter(qn("w:r")):
            if run.find(qn("w:t")) is not None:
                fonts = run.find("w:rPr/w:rFonts", namespaces=run.nsmap)
                assert fonts is not None and fonts.get(qn("w:eastAsia"))


def test_word_lists_have_numbering_and_preserve_nested_levels(stored):
    _fixture(stored, "English")
    data = _get().content
    doc = Document(BytesIO(data))
    numbered = {p.text: p._p.pPr.numPr for p in doc.paragraphs if p._p.pPr is not None
                and p._p.pPr.numPr is not None}
    assert [numbered[name].ilvl.val for name in ["Parent one", "Nested bullet", "Nested number", "Parent two"]] == [0, 1, 2, 0]
    assert numbered["Parent one"].numId.val == numbered["Parent two"].numId.val
    assert _xml(data, "word/numbering.xml").find(qn("w:num")) is not None


@pytest.mark.parametrize("language", ["English", "Arabic"])
def test_delivered_lists_indent_from_the_logical_leading_edge(stored, language):
    """Word mirrors left indents for bidi paragraphs, including continuations."""
    _status(stored, language)
    (stored / "commercialization_report.md").write_text(
        "1. عنصر أول\n\n  متابعة أولى\n\n  - عنصر متداخل\n\n"
        "    متابعة متداخلة\n\n    1. عنصر عميق\n2. عنصر ثان\n", encoding="utf-8")
    data = _get().content
    doc = Document(BytesIO(data))
    paragraphs = {p.text: p for p in doc.paragraphs}
    numbering = _xml(data, "word/numbering.xml")
    numbered = [p._p.pPr.numPr for p in doc.paragraphs
                if p._p.pPr is not None and p._p.pPr.numPr is not None]
    assert len(numbered) >= 3
    for depth, props in enumerate(numbered[:3]):
        assert props.ilvl.val == depth
        num = next(n for n in numbering.findall(qn("w:num"))
                   if n.get(qn("w:numId")) == str(props.numId.val))
        abstract_id = num.find(qn("w:abstractNumId")).get(qn("w:val"))
        abstract = next(n for n in numbering.findall(qn("w:abstractNum"))
                        if n.get(qn("w:abstractNumId")) == abstract_id)
        level = abstract.findall(qn("w:lvl"))[depth]
        indent = level.find("w:pPr/w:ind", namespaces=level.nsmap)
        assert indent.get(qn("w:left")) == str(360 * (depth + 1))
        assert indent.get(qn("w:right")) is None
        assert indent.get(qn("w:hanging")) == "240"
    for depth, text in enumerate(["متابعة أولى", "متابعة متداخلة"]):
        paragraph = paragraphs[text]
        indent = paragraph.paragraph_format.left_indent
        assert indent is not None and indent.twips == 360 * (depth + 1)
        assert paragraph.paragraph_format.right_indent is None
        assert paragraph._p.pPr.numPr is None


@pytest.mark.parametrize("language", ["English", "Simplified Chinese", "Arabic"])
def test_delivered_word_uses_a4_like_the_pdf(stored, language):
    _status(stored, language)
    (stored / "commercialization_report.md").write_text("# Report\n\nA4 layout.\n", encoding="utf-8")
    doc = Document(BytesIO(_get().content))
    for section in doc.sections:
        assert section.page_width.mm == pytest.approx(210, abs=0.02)
        assert section.page_height.mm == pytest.approx(297, abs=0.02)


@pytest.mark.parametrize("language", ["Arabic", "Hindi", "Japanese", "Korean"])
def test_word_supports_languages_without_pdf_and_arabic_tables_are_rtl(stored, language):
    _status(stored, language)
    (stored / "commercialization_report.md").write_text(
        "# تقرير التقييم\n\nنص التقرير [A1].\n\n- عنصر\n  - فرع\n\n"
        "| المعيار | القيمة |\n| --- | --- |\n| الأداء | جيد |\n", encoding="utf-8")
    data = _get().content
    doc = Document(BytesIO(data))
    assert doc.tables
    xml = _xml(data)
    if language == "Arabic":
        for paragraph in xml.iter(qn("w:p")):
            assert paragraph.find("w:pPr/w:bidi", namespaces=paragraph.nsmap) is not None
            # Word mirrors left/right with bidi; logical left is visual right.
            assert paragraph.find("w:pPr/w:jc", namespaces=paragraph.nsmap).get(qn("w:val")) == "left"
        for table in xml.iter(qn("w:tbl")):
            assert table.find("w:tblPr/w:bidiVisual", namespaces=table.nsmap) is not None
        for run in xml.iter(qn("w:r")):
            assert run.find("w:rPr/w:rtl", namespaces=run.nsmap) is not None


def test_untrusted_html_is_visible_text_and_only_web_links_are_active():
    from ui.docx_export import build_docx

    payload = (
        '# <script>alert("literal")</script>\n\n'
        '<div onclick="evil()">visible raw HTML</div>\n\n'
        '**bold** [safe](https://example.test/safe?q=1&b=2) '
        '[unsafe](javascript:alert%281%29) [file](file:///tmp/private) [data](data:text/html,evil)\n\n'
        '![external image](https://example.test/image.png)\n\n'
        'Bare https://example.test/plain and <https://example.test/angle>.\n'
    )
    data = build_docx(payload)
    xml = _xml(data)
    text = _text(xml)
    assert '<script>alert("literal")</script>' in text
    assert '<div onclick="evil()">visible raw HTML</div>' in text
    assert {etree.QName(item).localname for item in xml.iter()}.isdisjoint({"script", "object", "altChunk"})
    links = _links(data)
    assert set(links) == {"https://example.test/safe?q=1&b=2", "https://example.test/plain", "https://example.test/angle"}
    assert not xml.findall(".//" + qn("w:drawing"))
    assert "unsafe" in text and "external image" in text


def test_unknown_run_and_missing_report_have_distinct_refusals(stored):
    client = TestClient(app)
    assert client.get("/api/runs/20260101T000000Z-deadbeef/report.docx").status_code == 404
    _status(stored, stage="Error", error="synthetic stop")
    assert client.get(f"/api/runs/{RUN}/report.docx").status_code == 409
    CheckpointStore(stored).commit(CheckpointIdentity(
        node_id="writer", input_sha256=hash_text("input"), evidence_sha256=hash_text("evidence"),
        config_sha256=hash_text("config"), upstream_sha256={}, pipeline_revision="word-test",
        as_of_date=date(2027, 1, 1), model=None,
    ), "# Draft only\n\nUnreviewed.\n", output_format="markdown")
    assert runs.draft_report(RUN, runs.get_state(RUN)["state"]) is not None
    assert client.get(f"/api/runs/{RUN}/report.docx").status_code == 409


def test_failed_final_report_carries_its_notice_and_renderer_failure_is_safe(stored, caplog):
    _fixture(stored, "English")
    _status(stored, stage="Error", error="synthetic stop")
    assert report_summary.failed_status_note("English") in _text(_xml(_get().content))
    with patch("ui.docx_export.build_docx", side_effect=RuntimeError("private backend details")):
        response = TestClient(app).get(f"/api/runs/{RUN}/report.docx")
    assert response.status_code == 500
    assert "private backend details" not in response.text
    assert "private backend details" not in caplog.text and "RuntimeError" in caplog.text


def test_word_route_is_before_the_generic_artifact_and_documents_refusals():
    paths = [getattr(route, "path", "") for route in app.routes]
    assert paths.index("/api/runs/{run_id}/report.docx") < paths.index("/api/runs/{run_id}/{artifact}")
    schema = app.openapi()["paths"]["/api/runs/{run_id}/report.docx"]["get"]["responses"]
    assert {"200", "404", "409", "500"} <= schema.keys()
    assert set(schema["200"]["content"]) == {MIME}


def test_docx_filename_extension_leaves_existing_pdf_names_identical():
    assert report_summary.download_names("A topic", "2027-01-01") == (
        "ACA-a-topic-2027-01-01.pdf", "ACA-a-topic-2027-01-01.pdf")
    assert report_summary.download_names("A topic", "2027-01-01", extension="docx") == (
        "ACA-a-topic-2027-01-01.docx", "ACA-a-topic-2027-01-01.docx")


@pytest.mark.parametrize("language", ["English", "Simplified Chinese"])
def test_word_uses_the_page_scope_and_leaves_writer_notes_only_in_saved_markdown(stored, language):
    """The raw artifact and the display endpoint intentionally serve different text."""
    title, summary = (HEADING_TRANSLATIONS.get(language) or REPORT_HEADINGS)[:2]
    body = f"{title} Scope control\n\n{summary}\n\nEvidence is thin [A1].\n"
    saved = add_applicability_block("Let me plan the report.\n\n" + body,
                                    decision_gate=DecisionContext().gate_snapshot(), output_language=language)
    _status(stored, language)
    (stored / "commercialization_report.md").write_text(saved, encoding="utf-8")
    client = TestClient(app)
    display = client.get(f"/api/runs/{RUN}/report?view=display").text
    assert "Let me plan" not in display and "Let me plan" in saved
    assert "Let me plan" not in client.get(f"/api/runs/{RUN}/report").text
    text = _text(_xml(_get().content))
    assert "Let me plan" not in text
    assert "Evidence is thin [A1]." in text
    head, _ = display_parts(saved[saved.index(title):], language)
    assert title.lstrip("# ") in head and title.lstrip("# ") in text
    # A fixed sentence from the delivered scope must reach the actual package.
    scope = display.split("\n\n")[0].lstrip("# ").replace("**", "").replace("`", "")
    assert scope in text


def test_each_request_reads_the_current_report_without_writing_a_word_cache(stored):
    _status(stored)
    path = stored / "commercialization_report.md"
    path.write_text("# First revision\n\nFirst content.\n", encoding="utf-8")
    assert "First content." in _text(_xml(_get().content))
    path.write_text("# Second revision\n\nSecond content.\n", encoding="utf-8")
    text = _text(_xml(_get().content))
    assert "Second content." in text and "First content." not in text
    assert not list(stored.glob("*.docx"))


def test_numbered_list_starts_and_formatted_nested_links_survive():
    from ui.docx_export import build_docx

    data = build_docx("3. Later item\n4. Last item\n\n- **Bold [link](https://example.test/nested)**\n  - Child\n")
    doc = Document(BytesIO(data))
    later = next(p for p in doc.paragraphs if p.text == "Later item")
    num_id = later._p.pPr.numPr.numId.val
    numbering = _xml(data, "word/numbering.xml")
    num = next(item for item in numbering.findall(qn("w:num")) if item.get(qn("w:numId")) == str(num_id))
    assert num.find("w:lvlOverride/w:startOverride", namespaces=num.nsmap).get(qn("w:val")) == "3"
    assert "https://example.test/nested" in _links(data)
    hyperlink = next(_xml(data).iter(qn("w:hyperlink")))
    assert hyperlink.find("w:r/w:rPr/w:b", namespaces=hyperlink.nsmap) is not None


def test_long_topics_do_not_exceed_word_metadata_limits_or_cut_the_report(stored):
    """The real browser fixture's topic made the subject exceed python-docx's 255-character limit."""
    topic = "Long title 标题 " * 80
    _status(stored, topic=topic)
    (stored / "commercialization_report.md").write_text(f"# {topic}\n\nComplete body.\n", encoding="utf-8")
    data = _get().content
    assert topic.strip() in _text(_xml(data))
    props = Document(BytesIO(data)).core_properties
    assert len(props.title) <= 255 and len(props.subject) <= 255


def test_arabic_paragraphs_keep_latin_scores_in_left_to_right_runs():
    from ui.docx_export import build_docx

    doc = Document(BytesIO(build_docx("# تقرير\n\n6 / 9\n\nنص عربي [A1].\n", "Arabic")))
    ratio = next(p for p in doc.paragraphs if p.text == "6 / 9")
    assert all(run.font.rtl is False for run in ratio.runs if run.text)
    for run in ratio.runs:
        if run.text:
            assert run._r.find("w:rPr/w:lang", namespaces=run._r.nsmap).get(qn("w:val")) == "en"
            assert run._r.find("w:rPr/w:cs", namespaces=run._r.nsmap) is None
    arabic = next(p for p in doc.paragraphs if "نص عربي" in p.text)
    assert any(run.font.rtl is True for run in arabic.runs)
