"""The PDF a reader is handed: built through GET /api/runs/{id}/report.pdf and read back.

Technology-transfer offices and investors forward the PDF, not the page. The
review of production 166130d (2026-11-20) found a PDF that was the report's
text alone: no score, no page numbers, header or footer, no date, model or
link back; "(anonymous)" as its title; a cache mark as its subject; codes and
" - Google Patents" in its references, none of them clickable; and the run's
ID as its file name. These tests build real PDFs of an English decision-
support sample, the Chinese sample and a stopped run's draft, and read what a
reader would see: the text of every page, the document information, the
link annotations and the download's name.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

from academic_agent.checkpoints import CheckpointIdentity, CheckpointStore, hash_text
from academic_agent.report_applicability import add_applicability_block
from academic_agent.report_brief import brief_lines
from academic_agent.report_display import HEADING_TRANSLATIONS, report_for_display
from academic_agent.run_spec import DecisionContext, RunSpec
from academic_agent.run_terminal import TerminalRecord, UsageAccounting, commit_terminal_record
from api import crawlers, runs, samples
from api.main import app
from ui.pdf_export import DECISION_CARD_MARK, DISPLAY_MARK, FAILED_STATUS_MARK, _drawable, wrap_url

_ROOT = Path(__file__).resolve().parents[1]
_ORIGIN = crawlers.origin_of((_ROOT / "web" / "index.html").read_text(encoding="utf-8"))
_SOURCES = {"academic_sources": [{}] * 8, "patent_sources": [{}] * 8, "market_sources": [{}] * 8}
_EN_RUN = "20261120T021505Z-34d116728d999590c648a94439f101a2"
_ZH_RUN = "20261108T090000Z-a1b2c3d4e5f60718293a4b5c6d7e8f90"
_TW_RUN = "20261226T090000Z-b1b2c3d4e5f60718293a4b5c6d7e8f90"
_DRAFT_RUN = "20261118T083403Z-e434f298d40b911342d46653c7c88b74"


@pytest.fixture
def root(tmp_path, monkeypatch):
    runs._registry.clear()
    monkeypatch.setattr(runs, "DEFAULT_OUTPUT_ROOT", tmp_path)
    yield tmp_path
    runs._registry.clear()


def _status(run_dir: Path, **fields) -> None:
    status = {"stage": "Done", "done": True, "error": None, **fields}
    (run_dir / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")


def _sample_run(root: Path, run_id: str, slug: str, **status) -> Path:
    run_dir = root / run_id
    run_dir.mkdir()
    (run_dir / "commercialization_report.md").write_text(samples.read_sample(slug), encoding="utf-8")
    (run_dir / "commercialization_scores.json").write_text(json.dumps(samples.read_sample_scores(slug)),
                                                           encoding="utf-8")
    (run_dir / "validated_sources.json").write_text(json.dumps(_SOURCES), encoding="utf-8")
    _status(run_dir, **status)
    return run_dir


def _english(root: Path) -> Path:
    """The decision-support sample, as its run left it: request, gate, report, scorecard."""
    decision = samples._BY_SLUG["perovskite-silicon-tandem"].decision
    context = DecisionContext(asset_description=decision.asset_description,
                              target_application=decision.target_application,
                              decision_owner=decision.decision_owner, decision_type=decision.decision_type)
    run_dir = _sample_run(root, _EN_RUN, "perovskite-silicon-tandem", topic="perovskite-silicon tandem solar cells",
                          output_language="English", decision_gate=context.gate_snapshot(),
                          llm_model="claude-opus-5-5")
    RunSpec(topic="perovskite-silicon tandem solar cells", decision_context=context).save(run_dir)
    return run_dir


def _chinese(root: Path) -> Path:
    return _sample_run(root, _ZH_RUN, "uhvdc-transmission-zh", topic="特高压直流输电",
                       output_language="Simplified Chinese", decision_gate=DecisionContext().gate_snapshot(),
                       llm_model="deepseek-v4-pro")


def _terminal(run_dir: Path, state: str) -> None:
    started = datetime(2026, 11, 20, 2, 15, 5, tzinfo=UTC)
    ended = started + timedelta(seconds=30)
    commit_terminal_record(run_dir, TerminalRecord(
        state=state, reason_code=f"test_{state}",
        termination_method="worker_exit" if state == "failed" else "terminate",
        started_at=started, ended_at=ended, elapsed_seconds=30,
        last_stage="Error", timeout_seconds=1800,
        usage_accounting=UsageAccounting(
            state="unavailable", snapshot_at=ended, through_stage="Error",
            run_complete=False, in_flight_request_may_have_spent=True,
        ),
    ))


def _fail(run_dir: Path) -> None:
    _terminal(run_dir, "failed")


def _get(run_id: str):
    reply = TestClient(app).get(f"/api/runs/{run_id}/report.pdf")
    assert reply.status_code == 200, reply.text[:300]
    return reply


def _read(pdf: bytes) -> tuple[list[str], dict[str, str]]:
    document = pdfium.PdfDocument(pdf)
    try:
        pages = [document[i].get_textpage().get_text_range() for i in range(len(document))]
        return pages, document.get_metadata_dict()
    finally:
        document.close()


def _outline(pdf: bytes) -> list[tuple[str, int]]:
    document = pdfium.PdfDocument(pdf)
    try:
        return [(bookmark.get_title(), bookmark.get_dest().get_index()) for bookmark in document.get_toc()]
    finally:
        document.close()


def _flat(text: str) -> str:
    """Text as one line: a PDF breaks lines where the page ran out. The PDF
    writes "cm²" as "cm2" and every dash as "-" (pdf_export._drawable:
    the CJK faces have no glyph for them), so an expected sentence is
    flattened the same way."""
    return re.sub(r"\s+", " ", _drawable(text)).strip()


def _page_lines(text: str) -> set[str]:
    return {_flat(line) for line in text.splitlines() if line.strip()}


def _links(pdf: bytes) -> set[str]:
    return {match.decode("latin-1") for match in re.findall(rb"/URI \(([^)]*)\)", pdf)}


def test_the_english_pdf_carries_what_the_page_shows(root):
    _english(root)
    reply = _get(_EN_RUN)
    pages, info = _read(reply.content)
    first, everything = _flat(pages[0]), _flat(" ".join(pages))

    # The score, its grade and the five dimensions, on the first page.
    assert "69.3 / 100 Moderate" in first
    # Under the score: it rates the technology in the topic, not the lab-scale
    # asset this run was given, whose text the summary never shows.
    asset_line = "This score rates the technology in the topic, not the asset described for this run."
    assert asset_line in first
    assert first.index("69.3 / 100 Moderate") < first.index(asset_line) < first.index("Technology readiness")
    for row in ("Technology readiness · TRL 7 7.3 / 9 A TRL is a whole level.",
                "The level shown is the nearest whole one, TRL 7 (system prototype in operational environment).",
                "Manufacturing readiness 6.5 / 10", "Patent position 2.5 / 5", "Market accessibility 3.5 / 5",
                "Evidence confidence 4 / 5"):
        assert row in first, row
    assert "Sources: 24 in all · 8 academic · 8 patents · 8 market" in first
    assert "Decision context: Given: decision support · Decision owner: Technology transfer office" in first
    # The brief's three lines, in the words the page finds (report_brief.py).
    # The report concludes DEFER, so the first step is its gated plan's first
    # gate, not its route (#977).
    lines = brief_lines(samples.read_sample_scores("perovskite-silicon-tandem"),
                        report_for_display(samples.read_sample("perovskite-silicon-tandem")), verdict="defer")
    for line in ("summary", "risk", "next"):
        whole = lines[f"{line}_whole"] if line != "risk" else None
        assert _flat(whole or lines[line]) in first, line
    assert ("First thing to settle: G1. Asset definition and performance: "
            "Device area, architecture and independently certified efficiency of the asset") in first
    # After the decision card and before the report's own first section. Since
    # the card quotes the four conditions its passage introduces, the report's
    # first section may begin on the next page.
    assert first.index("Decision conclusion") < first.index("At a glance")
    assert everything.index("At a glance") < everything.index("Executive Summary")

    # Every page: the header, the page number, the link back, the date and the model.
    for number, page in enumerate(pages, start=1):
        flat = _flat(page)
        assert "ACA · perovskite-silicon tandem solar cells" in flat, number
        assert f"Page {number} of {len(pages)}" in flat, number
        assert f"{_ORIGIN}/run/{_EN_RUN}" in flat, number
        assert "Generated 2026-11-20 UTC · Model: claude-opus-5-5" in flat, number
    assert f"{_ORIGIN}/run/{_EN_RUN}" in _links(reply.content)

    # The references in words, without the site's name, their addresses clickable.
    assert "Type: Patent." in everything and "Type: Academic paper." in everything
    assert not re.search(r"Type: [a-z]", everything)
    assert " - Google Patents" not in everything
    saved = samples.read_sample("perovskite-silicon-tandem")
    addresses = re.findall(r"^\[[APM]\d+\] .* (https?://\S+)$", saved, re.MULTILINE)
    assert len(addresses) == 24
    assert set(addresses) <= _links(reply.content)

    # The document information a reader's viewer shows.
    assert info["Title"] == "ACA assessment: perovskite-silicon tandem solar cells"
    assert info["Author"] == "Academic Commercialization Assessment"
    assert "perovskite-silicon tandem solar cells" in info["Subject"] and "report-display" not in info["Subject"]
    assert set(info["Keywords"].split()) == {DISPLAY_MARK, DECISION_CARD_MARK}

    # A name that says what the file is.
    assert reply.headers["content-disposition"] == (
        'attachment; filename="ACA-perovskite-silicon-tandem-solar-cells-2026-11-20.pdf"; '
        "filename*=UTF-8''ACA-perovskite-silicon-tandem-solar-cells-2026-11-20.pdf")


def test_a_run_given_only_an_asset_still_has_the_line_under_its_score(root):
    # The other decision fields are empty; the asset alone is enough, because
    # it is the asset the score might be mistaken for.
    context = DecisionContext(asset_description="Lab-scale tandem cell from a university group")
    assert context.gate_snapshot()["provided_fields"] == ["asset_description"]
    run_dir = _sample_run(root, _EN_RUN, "perovskite-silicon-tandem", topic="perovskite-silicon tandem solar cells",
                          output_language="English", decision_gate=context.gate_snapshot(),
                          llm_model="claude-opus-5-5")
    RunSpec(topic="perovskite-silicon tandem solar cells", decision_context=context).save(run_dir)
    reply = _get(_EN_RUN)
    pages, _info = _read(reply.content)
    first = _flat(pages[0])
    assert "This score rates the technology in the topic, not the asset described for this run." in first
    assert "Lab-scale tandem cell from a university group" not in first, "the asset's text is never shown for this"


def test_the_english_pdf_retains_the_four_numbered_evidence_conditions(root):
    _english(root)
    reply = _get(_EN_RUN)
    pages, _info = _read(reply.content)
    everything = _flat(" ".join(pages))
    # Check the report body itself (the decision card on page 1 already quotes
    # these conditions separately).
    body = everything[everything.rindex("This report recommends DEFER"):]

    conditions = [
        ("1.", "The asset's certified performance, stability protocol, reproducibility and IP status are not in the validated evidence [A1][A3][P1, P2, P3, P4, P5, P6, P7, P8]."),
        ("2.", "Field-level durability, yield and cost data are absent across all evidence domains. These appear to be the main bankability hurdles for utility use [A1][A3][M6]."),
        ("3.", "The patent evidence is snippet-level, and legal status is unverified [P1, P2, P3, P4, P5, P6, P7, P8]."),
        ("4.", "The market evidence consists of medium-credibility estimates that diverge widely [M3][M6][M8]."),
    ]
    positions = []
    for number, condition_text in conditions:
        expected = f"{number} {condition_text}"
        assert expected in body, expected
        positions.append(body.index(expected))
    assert positions == sorted(positions)


_CHECKED = {
    "source_counts": {"academic": 8, "patents": 8, "market": 8},
    "consistency": {"status": "completed", "blockers": 0, "warnings": 0},
    "quality_review": {"status": "passed"},
    "claim_grounding": {"status": "completed", "checked": 12, "ungrounded": 2, "unverifiable": 3},
    "report_audit": {"status": "completed", "findings": 0},
    "authority_coverage": {"status": "not_applicable"},
}


def _record(run_dir: Path, **fields) -> None:
    path = run_dir / "status.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **fields}, ensure_ascii=False),
                    encoding="utf-8")


def test_the_first_page_says_what_the_automated_checks_found(root):
    """The PDF is passed on to people who never open the page, where a check
    that found figures missing from the sources stands above the score."""
    _record(_english(root), **_CHECKED)
    first = _flat(_read(_get(_EN_RUN).content)[0][0])
    assert ("Automated checks: 1 of 5 checks flagged something to read before relying on this report "
            "(Citation check)") in first
    assert first.index("Sources: 24 in all") < first.index("Automated checks:") < first.index("Decision context:")

    # A check that could not run, and a damaged record of one: neither is counted as passed.
    _record(_chinese(root), **{**_CHECKED, "claim_grounding": {"status": "failed"}, "report_audit": "damaged"})
    first = _flat(_read(_get(_ZH_RUN).content)[0][0]).replace(" ", "")
    assert "自动检查：5项检查中3项未发现问题，2项无法给出结论" in first
    assert first.index("来源：共24个") < first.index("自动检查：") < first.index("决策场景：")


def test_a_draft_says_nothing_of_the_checks(root):
    """The page shows no checks for a draft either, whatever its record holds."""
    run_dir = _draft(root)
    _record(run_dir, **_CHECKED)
    (run_dir / "commercialization_scores.json").write_text(
        json.dumps(samples.read_sample_scores("perovskite-silicon-tandem")), encoding="utf-8")
    everything = _flat(" ".join(_read(_get(_DRAFT_RUN).content)[0]))
    assert "This is a reviewed draft" in everything and "Automated checks" not in everything


def test_the_chinese_pdf_is_in_chinese(root):
    _chinese(root)
    reply = _get(_ZH_RUN)
    pages, info = _read(reply.content)
    first, everything = _flat(pages[0]), _flat(" ".join(pages))
    scores = samples.read_sample_scores("uhvdc-transmission-zh")
    assert f"{scores['overall_score']:.1f} / 100" in first and "评估概要" in first
    assert "技术就绪度" in first and "TRL" in first
    assert "决策场景：未提供：方向性简报" in first.replace(" ", "")
    # No asset was given for this run, so no line says whose score it is.
    assert "评分针对课题所指的整个技术方向" not in first.replace(" ", "")
    for number, page in enumerate(pages, start=1):
        flat = _flat(page)
        assert "ACA · 特高压直流输电" in flat, number
        assert f"第 {number} 页，共 {len(pages)} 页" in flat, number
        assert f"{_ORIGIN}/run/{_ZH_RUN}" in flat, number
        assert "生成于 2026-11-08（UTC）" in flat, number
    assert "类型：专利" in everything and "类型：学术论文" in everything
    assert "Type:" not in everything and " - Google Patents" not in everything
    assert info["Title"] == "ACA 评估：特高压直流输电"
    assert info["Author"] == "学术成果商业化评估"
    disposition = reply.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="ACA-report-2026-11-08.pdf"; filename*=UTF-8\'\'')
    assert unquote(disposition.split("UTF-8''", 1)[1]) == "ACA-特高压直流输电-2026-11-08.pdf"


def test_the_first_page_of_a_traditional_chinese_pdf_is_in_traditional_chinese(root):
    """A made-up report (#1315). Its scope, conclusion and summary had English labels."""
    context = DecisionContext(asset_description="薄膜樣品", target_application="離島供水",
                              decision_owner="技轉中心", decision_type="是否授權")
    run_dir = _sample_run(root, _TW_RUN, "uhvdc-transmission-zh", topic="海水淡化薄膜",
                          output_language="Traditional Chinese", decision_gate=context.gate_snapshot(),
                          llm_model="made-up", **{**_CHECKED, "report_audit": {"status": "failed"}})
    RunSpec(topic="海水淡化薄膜", language="Traditional Chinese", decision_context=context).save(run_dir)
    scores = samples.read_sample_scores("uhvdc-transmission-zh") | {"key_risks": ["耐久性尚未證實。"]}
    (run_dir / "commercialization_scores.json").write_text(json.dumps(scores), encoding="utf-8")
    title, summary, *others = HEADING_TRANSLATIONS["Traditional Chinese"]
    body = [f"{title}海水淡化薄膜", summary, "這份虛構的報告說明離島供水的薄膜 [A1]。"]
    for heading in others:
        body += [heading, "**結論：DEFER。** 試驗廠數據尚未取得 [A1]。\n\n**首選路線：** 授權給薄膜廠商 [A1]。"
                 if heading == others[4] else "內容。"]
    (run_dir / "commercialization_report.md").write_text(add_applicability_block(
        "\n\n".join(body) + "\n", decision_gate=context.gate_snapshot(), output_language="Traditional Chinese",
    ), encoding="utf-8")

    pages, info = _read(_get(_TW_RUN).content)
    first = _flat(pages[0]).replace(" ", "")
    for said in ("評估範圍：決策支援：", "決策結論", "暫緩", "報告原文：", "評估摘要", "較強·商業化就緒度",
                 "技術就緒度·TRL", "來源：共24筆·學術8·專利8·市場8",
                 "自動檢查：5項檢查中有1項提出提醒，使用本報告前建議先閱讀（引用查核）",
                 "決策情境：已提供：決策支援", "報告本身的摘要：", "最大風險：耐久性尚未證實。",
                     # The report's own route, not the scorecard's opportunity (#1316).
                     "如果決定推進，首選路線是：授權給薄膜廠商。"):
        assert said in first, said
    for page in pages:
        flat = _flat(page).replace("GO / NO-GO", "").replace("made-up", "").replace("DEFER", "")
        assert set(re.findall(r"[A-Za-z]{3,}", flat.replace(f"{_ORIGIN}/run/{_TW_RUN}", ""))) <= {"ACA", "TRL", "UTC"}, flat
    assert info["Title"] == "ACA 評估：海水淡化薄膜" and info["Author"] == "學術成果商業化評估"


def test_a_failed_run_with_a_saved_report_keeps_its_report_and_score_with_the_status_first(root):
    run_dir = _english(root)
    _fail(run_dir)

    reply = _get(_EN_RUN)
    pages, info = _read(reply.content)
    first, everything = _flat(pages[0]), _flat(" ".join(pages))

    assert first.index("Run status: Failed.") < first.index("At a glance")
    assert "69.3 / 100 Moderate" in first
    assert "Perovskite-silicon tandem solar cells" in everything
    assert set(info["Keywords"].split()) == {DISPLAY_MARK, FAILED_STATUS_MARK}


def test_a_long_decision_card_cannot_push_the_failed_status_off_the_first_page(tmp_path):
    """The unsplittable card follows the status even when it nearly fills a page."""
    from ui.pdf_export import _generate_pdf

    prefix = "# Assessment\n\n" + "Decision scope and evidence context. " * 28 + "\n\n"
    passage = " ".join(["Evidence-conditioned conclusion detail"] * 15)
    assert len(passage) <= 600
    card = {
        "title": "Decision conclusion",
        "asked": ["Decision owner: Technology transfer office", "Decision: License now or defer"],
        "tone": "defer",
        "headline": "DEFER",
        "detail": None,
        "quotes": [("The report says:", passage)],
        "items": [(f"{number}.", passage) for number in range(1, 5)],
        "listed_note": None,
        "where": "Read in Executive Summary.",
        "note": "This card quotes the report; it does not make a new decision.",
    }
    pdf = _generate_pdf(
        prefix + "## Executive Summary\n\nReport body.\n",
        tmp_path,
        decision_card=card,
        card_at=len(prefix),
        status_notice="Run status: Failed.",
        page=None,
    ).read_bytes()
    pages, _info = _read(pdf)

    assert len(pages) > 1
    assert "Run status: Failed." in _flat(pages[0])


def test_a_failed_chinese_run_states_only_its_status_in_chinese(root):
    run_dir = _chinese(root)
    _fail(run_dir)

    reply = _get(_ZH_RUN)
    pages, info = _read(reply.content)
    first = _flat(pages[0])

    assert first.index("运行状态：失败。") < first.index("评估概要")
    assert f"{samples.read_sample_scores('uhvdc-transmission-zh')['overall_score']:.1f} / 100" in first
    assert FAILED_STATUS_MARK in info["Keywords"].split()


@pytest.mark.parametrize("state", ["cancelled", "timeout"])
def test_other_terminal_reports_do_not_claim_they_failed(root, state):
    run_dir = _english(root)
    _terminal(run_dir, state)

    reply = _get(_EN_RUN)
    first, info = _read(reply.content)

    assert "Run status: Failed." not in _flat(first[0])
    assert "69.3 / 100 Moderate" in _flat(first[0])
    assert FAILED_STATUS_MARK not in info["Keywords"].split()


def test_failed_status_cache_refreshes_in_both_directions(root):
    run_dir = _english(root)
    stale = f"%PDF-1.4 /Keywords ({DISPLAY_MARK} {DECISION_CARD_MARK}) ordinary pages\n%%EOF".encode()
    pdf_path = run_dir / "commercialization_report.pdf"
    pdf_path.write_bytes(stale)
    _fail(run_dir)

    failed = _get(_EN_RUN)
    assert failed.content != stale and FAILED_STATUS_MARK.encode() in failed.content
    assert "Run status: Failed." in _flat(_read(failed.content)[0][0])
    assert _get(_EN_RUN).content == failed.content, "the refreshed failed export is then cached"

    # A cache keeps the notice only while its run reads as failed. In
    # particular, a run without a terminal record can read as failed before
    # its final status is written.
    changing_run_dir = _chinese(root)
    _fail(changing_run_dir)
    failed_chinese = _get(_ZH_RUN)
    failed_pages, failed_info = _read(failed_chinese.content)
    assert "运行状态：失败。" in _flat(failed_pages[0])
    assert FAILED_STATUS_MARK in failed_info["Keywords"].split()
    (changing_run_dir / "terminal.json").unlink()
    completed = _get(_ZH_RUN)
    first, info = _read(completed.content)
    assert completed.content != failed_chinese.content
    assert "运行状态：失败。" not in _flat(first[0])
    assert FAILED_STATUS_MARK not in info["Keywords"].split()


@pytest.mark.parametrize(("make_run", "run_id", "headings"), [
    (_english, _EN_RUN, [
        "Executive Summary", "1. Technology Overview & Maturity", "2. Patent Landscape & White Spaces",
        "3. Target Industries & Use Cases", "4. Competitive Landscape",
        "5. Commercialization Opportunities & Recommendations", "Evidence Limitations", "References",
    ]),
    (_chinese, _ZH_RUN, [
        "执行摘要", "1. 技术概览与成熟度", "2. 专利布局与空白领域", "3. 目标行业与应用案例", "4. 竞争格局",
        "5. 商业化机遇与建议", "证据局限性", "参考文献", "自动校对记录",
    ]),
])
def test_a_fresh_download_has_ordered_section_bookmarks(root, make_run, run_id, headings):
    """The outline uses the report's h2 text and lands on the page that shows it."""
    make_run(root)
    reply = _get(run_id)
    pages, _info = _read(reply.content)
    outline = _outline(reply.content)

    assert [title for title, _page in outline] == headings
    assert any(page > 0 for _title, page in outline)
    for title, page in outline:
        assert title in _page_lines(pages[page])


def test_bookmarks_use_plain_heading_text_without_page_furniture(tmp_path):
    """Markup is not an outline title, duplicate titles still have separate destinations."""
    from ui.pdf_export import _generate_pdf

    headings = ["Patent landscape link & *scope*", "Repeated", "Repeated"] + [f"Section {i}" for i in range(40)]
    markdown = (
        "# Not a section\n\n"
        "## **Patent** `landscape` [link](https://example.test) &amp; \\*scope\\*\n\n"
        + "Body text. " * 120
        + "\n\n### Not a section either\n\n"
        "## Repeated\n\n"
        + "First duplicate. " * 500
        + "\n\n## Repeated\n\nSecond duplicate.\n\n<h2></h2>\n\n"
        + "\n\n".join(f"## Section {i}\n\n{'More text. ' * 30}" for i in range(40))
    )
    pdf_path = _generate_pdf(markdown, tmp_path, page=None)
    pdf = pdf_path.read_bytes()
    pages, _info = _read(pdf)
    outline = _outline(pdf)

    assert [title for title, _page in outline] == headings
    repeated_pages = [page for title, page in outline if title == "Repeated"]
    assert len(repeated_pages) == 2 and repeated_pages[0] != repeated_pages[1]
    assert any(page > 1 for _title, page in outline)
    for title, page in outline:
        assert title in _page_lines(pages[page])


def test_a_heading_split_across_pages_keeps_one_bookmark_at_its_start(tmp_path):
    """Paragraph.split must not lose a heading's bookmark metadata."""
    from ui.pdf_export import _generate_pdf

    title = " ".join(f"headingword{i}" for i in range(18))
    split_offsets = []
    for offset in range(25, 56):
        body = "<p>" + "body<br/>" * offset + "body</p>"
        path = _generate_pdf(f"{body}\n\n## {title}\n", tmp_path, page=None,
                             file_name=f"split-{offset}.pdf")
        pdf = path.read_bytes()
        pages, _info = _read(pdf)
        start_pages = [i for i, page in enumerate(pages) if "headingword0" in page]
        end_pages = [i for i, page in enumerate(pages) if "headingword17" in page]
        if start_pages and end_pages and start_pages[0] != end_pages[0]:
            split_offsets.append(offset)
            assert _outline(pdf) == [(title, start_pages[0])]

    assert split_offsets, "the offset sweep never made the heading itself cross a page break"


def test_bookmark_titles_preserve_authored_breaks_but_not_url_wrap_breaks(tmp_path):
    """Authored breaks are spaces; display-only URL wrapping is invisible."""
    from ui.pdf_export import _build_styles, _generate_pdf, markdown_to_story

    long_url = "https://example.com/" + "very-long-path-segment/" * 8 + "article"
    markdown = f"## Data from https://example.com/a\n\n## C<br>D\n\n## Source {long_url}\n"
    story = markdown_to_story(markdown, _build_styles("Helvetica"))
    wrapped_heading = next(item for item in reversed(story) if hasattr(item, "_outline_title"))
    assert wrapped_heading.text.count("<br/>") >= 2, "the long URL was not wrapped in the displayed heading"

    pdf = _generate_pdf(markdown, tmp_path, page=None).read_bytes()
    assert [title for title, _page in _outline(pdf)] == [
        "Data from https://example.com/a",
        "C D",
        f"Source {long_url}",
    ]


def _draft(root: Path) -> Path:
    """A run that failed in scoring with its writer and reviewer done, as on 2026-11-18."""
    run_dir = root / _DRAFT_RUN
    run_dir.mkdir()
    _status(run_dir, stage="Error", error="RuntimeError: provider unreachable", topic="solid-state batteries",
            output_language="English", decision_gate=DecisionContext().gate_snapshot(), llm_model="qwen3.8")
    written = ("# Academic Commercialization Assessment: solid-state batteries\n\n## Executive Summary\n\n"
               "The writer's sentence [P1].\n\n## References\n\n"
               "[P1] US1 - A cell - Google Patents. Google Patents. Published: 2024-01-02. Accessed: 2026-11-18. "
               "Type: patent. Credibility: medium. Rationale: A record. https://patents.google.com/patent/US1/en\n")
    reviewed = written.replace("The writer's sentence", "The reviewed sentence") + (
        "\n## Reviewer Notes\n\n- Applied: Said it plainly.\n")
    for node, text in (("writer", written), ("reviewer", reviewed)):
        CheckpointStore(run_dir).commit(
            CheckpointIdentity(node_id=node, input_sha256=hash_text("i"), evidence_sha256=hash_text("e"),
                               config_sha256=hash_text("c"), upstream_sha256={}, pipeline_revision="test",
                               as_of_date=date(2026, 11, 18), model=None),
            text, output_format="markdown",
        )
    started = datetime(2026, 11, 18, 8, 34, 3, tzinfo=UTC)
    ended = started + timedelta(seconds=1531)
    commit_terminal_record(run_dir, TerminalRecord(
        state="failed", reason_code="worker_exception", termination_method="worker_exit",
        started_at=started, ended_at=ended, elapsed_seconds=1531, last_stage="Error", timeout_seconds=1800,
        usage={"total_tokens": 141_193, "cost_usd": None, "cost_complete": False, "agents": []},
        usage_accounting=UsageAccounting(state="lower_bound", snapshot_at=ended, through_stage="Error",
                                         run_complete=False, in_flight_request_may_have_spent=True),
        checkpointing={"state": "partial", "committed_nodes": ["writer", "reviewer"], "errors": []},
    ))
    return run_dir


def test_a_stopped_run_s_draft_is_exported_as_the_page_shows_it(root):
    run_dir = _draft(root)
    reply = _get(_DRAFT_RUN)
    pages, info = _read(reply.content)
    first = _flat(pages[0])
    # The reviewed draft (PR #438), its notice first, then why there is no score.
    assert first.index("This is a reviewed draft with no score.") < first.index(
        "This run stopped before scoring, so it has no score.") < first.index("The reviewed sentence")
    assert "The writer's sentence" not in first and "/ 100" not in first and "At a glance" not in first
    assert "Run status: Failed." not in first
    assert "Resuming" not in first
    assert " - Google Patents" not in first and "Type: Patent." in first
    assert "Page 1 of" in first and f"{_ORIGIN}/run/{_DRAFT_RUN}" in first
    assert info["Title"] == "ACA assessment (draft): solid-state batteries"
    assert reply.headers["content-disposition"].startswith(
        'attachment; filename="ACA-solid-state-batteries-2026-11-18-draft.pdf"')
    # Cached under its own name; the report's name stays free.
    assert (run_dir / "commercialization_draft.pdf").exists()
    assert not (run_dir / "commercialization_report.pdf").exists()
    assert [title for title, _page in _outline(reply.content)] == [
        "Executive Summary", "References", "Reviewer Notes",
    ]


def test_a_run_with_neither_report_nor_draft_is_still_409(root):
    run_dir = root / _DRAFT_RUN
    run_dir.mkdir()
    _status(run_dir, stage="Error", error="RuntimeError: x", topic="t")
    assert TestClient(app).get(f"/api/runs/{_DRAFT_RUN}/report.pdf").status_code == 409


def test_without_a_public_address_the_footer_names_the_run(root):
    """A copy whose pages name no address links nowhere rather than to a guess."""
    _chinese(root)
    with patch.object(crawlers, "origin_of", lambda _page: None):
        reply = _get(_ZH_RUN)
    pages, _info = _read(reply.content)
    assert f"运行 {_ZH_RUN}" in _flat(pages[0])
    assert not any("/run/" in link for link in _links(reply.content))


def test_a_cached_export_from_before_the_summary_is_drawn_again(root):
    run_dir = _chinese(root)
    expected_mark = DISPLAY_MARK.encode()
    stale = b"%PDF-1.4 /Subject (report-display:v2) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_ZH_RUN)
    assert reply.content != stale and expected_mark in reply.content
    # An export drawn by the rules of v3 (before the card's list and the TRL
    # wording of 2026-11-21) is drawn again too.
    stale = b"%PDF-1.4 /Keywords (report-display:v3 decision-card:v1) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_ZH_RUN)
    assert reply.content != stale and expected_mark in reply.content
    again = _get(_ZH_RUN)
    assert again.content == reply.content, "once drawn, the export is served as cached"


def test_a_cached_v4_export_is_regenerated_with_numbered_conditions(root):
    run_dir = _english(root)
    stale = b"%PDF-1.4 /Keywords (report-display:v4 decision-card:v1) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_EN_RUN)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content
    pages, _info = _read(reply.content)
    everything = _flat(" ".join(pages))
    assert "1. The asset's certified performance, stability protocol, reproducibility and IP status" in everything
    assert "4. The market evidence consists of medium-credibility estimates that diverge widely [M3][M6][M8]." in everything


def test_a_cached_v5_export_is_regenerated_with_deep_headings(root):
    """Cached report-display:v5 exports were served without deep headings."""
    run_dir = _english(root)
    stale = b"%PDF-1.4 /Keywords (report-display:v5 decision-card:v1) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_EN_RUN)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content


@pytest.mark.parametrize("url", [
    "https://patents.google.com/patent/US20250248296A1/en?oq=18%2F833670",
    "https://www.example.com/energy/articles/perovskite-solar-cell-market-reach-181100005-and-a-long-tail.html",
    "https://doi.org/10.1038/s41586-025-09312-x",
    # Full stops inside pieces that fit: never a place to break.
    "https://example.test/alpha.beta.gamma.delta/epsilon.zeta.eta.theta/iota",
])
def test_an_address_is_broken_only_after_a_slash_a_hyphen_or_a_question_mark(url):
    lines = wrap_url(url, "Helvetica", 10, 160)
    assert "".join(lines) == url
    assert len(lines) > 1
    for line in lines[:-1]:
        assert line[-1] in "/-?", lines


def test_a_reference_s_address_starts_its_own_line_and_is_a_link():
    from ui.pdf_export import _build_styles, markdown_to_story

    url = "https://patents.google.com/patent/US20250248296A1/en?oq=perovskite-silicon-tandem-solar-cells-made-at-scale"
    story = markdown_to_story(f"[P1] A title. A publisher. Published: 2024-01-02. {url}\n\n"
                              "Read https://example.test/a, then go on.\n", _build_styles("Helvetica"))
    entry, prose = (paragraph.text for paragraph in story)
    before, link = entry.split("<br/>", 1)
    assert before == '<a name="reference-P1"/>[P1] A title. A publisher. Published: 2024-01-02.'
    assert link.startswith(f'<a href="{url}"') and link.endswith("</a>")
    shown = re.sub(r"<[^>]+>", "\n", link).split()
    assert "".join(shown) == url and len(shown) > 1 and all(line[-1] in "/-?" for line in shown[:-1])
    # Inside a sentence an address is a link where it stands, its comma outside it.
    assert prose == 'Read <a href="https://example.test/a" color="#1d4ed8">https://example.test/a</a>, then go on.'


def test_citation_codes_link_to_the_first_matching_reference_entry():
    """Citation markers link only to the first matching reference destination."""
    from ui.pdf_export import _build_styles, markdown_to_story

    url = "https://example.test/source?left=1&right=2"
    story = markdown_to_story(
        "Claim [A1], combined [A1, P2,M3], and absent [A9]. "
        "Parenthetical (A1; P2), semicolon [A1; P2], full-width ［A1］, literal `[A1]`, "
        "and linked [A1](https://example.test/already).\n\n"
        "[A1] A & B. " + url + "\n\n"
        "[P2] Patent. https://example.test/patent\n\n"
        "[M3] Market. https://example.test/market\n\n"
        "[A1] Duplicate. https://example.test/duplicate\n",
        _build_styles("Helvetica"),
    )

    claim, academic, patent, market, duplicate = (paragraph.text for paragraph in story)
    a1 = '<a href="#reference-A1" color="#1d4ed8">A1</a>'
    p2 = '<a href="#reference-P2" color="#1d4ed8">P2</a>'
    m3 = '<a href="#reference-M3" color="#1d4ed8">M3</a>'
    assert claim.startswith(f"Claim [{a1}], combined [{a1}, {p2},{m3}], and absent [A9].")
    assert "Parenthetical (A1; P2), semicolon [A1; P2], full-width ［A1］" in claim
    assert "<font face='Courier' size='8'>[A1]</font>" in claim
    assert '<a href="https://example.test/already" color="#1d4ed8">A1</a>' in claim
    assert academic.startswith('<a name="reference-A1"/>[A1] A &amp; B.<br/>')
    assert patent.startswith('<a name="reference-P2"/>[P2] Patent.<br/>')
    assert market.startswith('<a name="reference-M3"/>[M3] Market.<br/>')
    assert duplicate.startswith("[A1] Duplicate.<br/>") and "<a name=" not in duplicate
    assert f'<a href="{url.replace("&", "&amp;")}" color="#1d4ed8">' in academic


def _story_reference_targets(story):
    """Return citation links and destinations from paragraphs, including table cells."""
    markup = []
    pending = list(story)
    while pending:
        flowable = pending.pop()
        text = getattr(flowable, "text", None)
        if isinstance(text, str):
            markup.append(text)
        cells = getattr(flowable, "_cellvalues", None)
        if cells:
            pending.extend(cell for row in cells for cell in row)
    joined = "\n".join(markup)
    return (
        set(re.findall(r'href="#reference-([APM]\d+)"', joined)),
        set(re.findall(r'<a name="reference-([APM]\d+)"', joined)),
    )


@pytest.mark.parametrize(
    "report",
    [
        "Claim [A1].\n\n- [A1] one\n\n- [A2] two\n",
        "Claim [A1].\n\n- item\n\n    more\n\n    [A1] x https://x.test/a",
        "- x\n\n    > [A1] quoted",
    ],
    ids=["reference-list-items", "lazy-list-continuation", "blockquote-in-list"],
)
def test_nested_list_reference_shapes_never_create_dangling_links(report, tmp_path):
    """Only a paragraph the story parser can anchor may make citations clickable."""
    from ui.pdf_export import _build_styles, _generate_pdf, markdown_to_story

    story = markdown_to_story(report, _build_styles("Helvetica"))
    links, destinations = _story_reference_targets(story)
    assert links <= destinations
    assert _generate_pdf(report, tmp_path).read_bytes().startswith(b"%PDF-")


@pytest.mark.parametrize("title", ["*In vivo* study.", "<i>In vivo</i> study."])
def test_a_reference_title_may_start_with_inline_markup(title):
    """Text after the marker may begin in a later inline-markup HTML chunk."""
    from ui.pdf_export import _build_styles, markdown_to_story

    story = markdown_to_story(
        f"Claim [A1].\n\n[A1] {title} Pub. https://x.test/a",
        _build_styles("Helvetica"),
    )
    links, destinations = _story_reference_targets(story)
    assert links == destinations == {"A1"}
    assert story[-1].text.startswith('<a name="reference-A1"/>[A1] <i>In vivo</i> study.')


@pytest.mark.parametrize("slug", [sample.slug for sample in samples.SAMPLES])
def test_every_sample_story_citation_link_has_a_destination(slug):
    """The committed report corpus cannot produce an unresolved story link."""
    from ui.pdf_export import _build_styles, markdown_to_story

    story = markdown_to_story(samples.read_sample(slug), _build_styles("Helvetica"))
    links, destinations = _story_reference_targets(story)
    assert links <= destinations


def test_reference_discovery_reuses_the_markdown_render():
    """Destination discovery must not render the same Markdown a second time."""
    import markdown

    from ui.pdf_export import _build_styles, markdown_to_story

    with patch.object(markdown, "markdown", wraps=markdown.markdown) as render:
        markdown_to_story("Claim [A1].\n\n[A1] Title", _build_styles("Helvetica"))
    assert render.call_count == 1


def test_the_built_pdf_links_citations_to_named_reference_destinations(root):
    """Built PDFs carry working citation links to named reference destinations."""
    import fitz

    _english(root)
    reply = _get(_EN_RUN)
    document = fitz.open(stream=reply.content, filetype="pdf")
    try:
        links = [(page.number, link) for page in document for link in page.get_links()]
        internal = [(page, link) for page, link in links if link["kind"] == fitz.LINK_GOTO]
        references_page = dict(_outline(reply.content))["References"]
        assert b"/Dest [" in reply.content
        assert internal and all(link["page"] >= references_page for _page, link in internal)
        assert any(page < references_page <= link["page"] for page, link in internal)
    finally:
        document.close()


def test_a_named_reference_destination_survives_paragraph_split(root):
    """A split reference paragraph keeps its named destination in the built PDF."""
    import fitz

    from ui.pdf_export import _generate_pdf

    report = ("Claim [A1].\n\n## References\n\n[A1] " + "long reference text " * 800
              + "https://example.test/source")
    page = {"header": "Header", "page": "Page {page} of {pages}", "link_text": "Run",
            "link": None, "footer": "Footer", "title": "Title", "author": "Author", "subject": "Subject"}
    path = _generate_pdf(report, root, page=page)
    document = fitz.open(path)
    try:
        internal = [link for pdf_page in document for link in pdf_page.get_links()
                    if link["kind"] == fitz.LINK_GOTO]
        assert len(document) > 2 and len(internal) == 1 and internal[0]["page"] == 0
    finally:
        document.close()


def test_a_cached_v6_export_is_regenerated_with_citation_links(root):
    """Cached v6 exports are regenerated instead of omitting citation links."""
    run_dir = _english(root)
    stale = b"%PDF-1.4 /Keywords (report-display:v6 decision-card:v1) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_EN_RUN)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content
    again = _get(_EN_RUN)
    assert again.content == reply.content, "once drawn, the linked export is served as cached"


def test_a_cached_v7_export_is_regenerated_with_lists_under_text(root):
    """Cached v7 exports ran a list on the line after a sentence into that sentence."""
    run_dir = _english(root)
    stale = b"%PDF-1.4 /Keywords (report-display:v7 decision-card:v1) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_EN_RUN)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content
    again = _get(_EN_RUN)
    assert again.content == reply.content, "once drawn, the export is served as cached"


def test_a_cached_v8_export_is_regenerated_with_the_deferred_first_step(root):
    """Cached v8 exports gave a DEFER report's route as its first step (#977)."""
    run_dir = _english(root)
    stale = b"%PDF-1.4 /Keywords (report-display:v8 decision-card:v1) old pages\n%%EOF"
    (run_dir / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(_EN_RUN)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content


def _upload_report_run(root: Path, run_id: str, language: str, legend: str) -> tuple[Path, bytes]:
    run_dir = root / run_id
    run_dir.mkdir()
    report = (
        "# Academic Commercialization Assessment: solid electrolyte\n\n"
        "## Executive Summary\n\n"
        "The uploaded paper reports 25 mS/cm [A1].\n\n"
        + "".join(f"Background paragraph {i}.\n\n" for i in range(60))
        + f"## References\n\n{legend}\n\n"
        "[A1] Solid Electrolyte Study. Kim et al.. Published: 2024-05-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: medium. Rationale: Uploaded paper; document identity and "
        "claim support have not been independently checked. The document text carries no DOI or arXiv "
        "identifier and arXiv lists no record with this title. The identifier shown is an upload "
        "placeholder, not a registered DOI.. https://doi.org/10.0000/uploaded-a93f17cc55\n\n"
        "[A2] Real DOI Paper. Some Journal. Published: 2024-05-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: high. Rationale: OpenAlex record. "
        "https://doi.org/10.1234/uploaded-x\n\n"
        "[A3] Preprint Paper. arXiv. Published: 2024-05-01. Accessed: 2026-12-27. "
        "Type: academic_paper. Credibility: medium. Rationale: arXiv preprint. "
        "https://arxiv.org/abs/2401.12345\n"
    )
    report_path = run_dir / "commercialization_report.md"
    report_path.write_text(report, encoding="utf-8")
    _status(run_dir, topic="solid electrolyte", output_language=language,
            decision_gate=DecisionContext().gate_snapshot(), llm_model="deepseek-v4-pro")
    return report_path, report_path.read_bytes()


@pytest.mark.parametrize(("run_id", "language", "legend", "heading", "phrase", "kept"), [
    ("20261227T090000Z-11111111111111111111111111111111", "English",
     "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
     "References", "Uploaded paper, no public link",
     ("Solid Electrolyte Study", "Kim et al", "2024-05-01", "Type: Academic paper.", "Credibility: medium.")),
    ("20261227T090000Z-22222222222222222222222222222222", "Simplified Chinese",
     "*文献编码说明：**A** = 学术论文 · **P** = 专利 · **M** = 市场/行业来源*",
     "参考文献", "上传的论文，没有公开链接",
     ("SolidElectrolyteStudy", "Kimetal", "2024-05-01", "类型：学术论文", "可信度：中")),
    ("20261227T090000Z-33333333333333333333333333333333", "Japanese",
     "*引用コード：**A** = 学術論文 · **P** = 特許 · **M** = 市場/業界情報*",
     "参考文献", "Uploaded paper, no public link",
     ("Solid Electrolyte Study", "Kim et al", "2024-05-01", "Type: Academic paper.", "Credibility: medium.")),
])
def test_uploaded_paper_placeholder_doi_is_hidden_in_display_and_pdf_without_changing_saved_file(
    root, run_id, language, legend, heading, phrase, kept,
):
    import fitz

    report_path, saved_bytes = _upload_report_run(root, run_id, language, legend)
    client = TestClient(app)
    shown = client.get(f"/api/runs/{run_id}/report?view=display")
    assert shown.status_code == 200
    assert phrase in shown.text
    assert "10.0000" not in shown.text
    assert "upload placeholder" not in shown.text
    assert "https://doi.org/10.1234/uploaded-x" in shown.text
    assert "https://arxiv.org/abs/2401.12345" in shown.text

    pdf_reply = _get(run_id)
    pages, _info = _read(pdf_reply.content)
    everything = _flat(" ".join(pages))
    comparable = everything.replace(" ", "") if language == "Simplified Chinese" else everything
    assert phrase in comparable
    assert "10.0000" not in everything
    assert "upload placeholder" not in everything
    for item in kept:
        assert item in comparable, item

    links = _links(pdf_reply.content)
    assert not any("10.0000" in link for link in links)
    assert "https://doi.org/10.1234/uploaded-x" in links
    assert "https://arxiv.org/abs/2401.12345" in links

    document = fitz.open(stream=pdf_reply.content, filetype="pdf")
    try:
        internal = [(page.number, link) for page in document for link in page.get_links()
                    if link["kind"] == fitz.LINK_GOTO]
        references_page = dict(_outline(pdf_reply.content))[heading]
        assert b"/Dest [" in pdf_reply.content
        assert len(internal) == 1
        assert internal[0][0] == 0 < references_page == internal[0][1]["page"]
    finally:
        document.close()

    saved_reply = client.get(f"/api/runs/{run_id}/report")
    assert saved_reply.status_code == 200
    assert saved_reply.content == saved_bytes
    assert report_path.read_bytes() == saved_bytes


def test_a_cached_v25_export_is_regenerated_without_the_placeholder_doi(root):
    run_id = "20261227T090000Z-44444444444444444444444444444444"
    _upload_report_run(
        root, run_id, "English",
        "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
    )
    stale = b"%PDF-1.4 /Keywords (report-display:v25 decision-card:v1) old pages\n%%EOF"
    (root / run_id / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(run_id)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content
    everything = _flat(" ".join(_read(reply.content)[0]))
    assert "Uploaded paper, no public link" in everything
    assert "10.0000" not in everything and not any("10.0000" in link for link in _links(reply.content))
    assert _get(run_id).content == reply.content


def test_a_fenced_code_reference_shape_does_not_create_a_dangling_link(tmp_path):
    """A reference-shaped fenced-code line cannot crash PDF destination resolution."""
    from ui.pdf_export import _generate_pdf

    path = _generate_pdf("Claim [A1].\n\n```\n[A1] example in code\n```", tmp_path)
    assert path.read_bytes().startswith(b"%PDF-")


def test_an_indented_code_reference_shape_does_not_create_a_dangling_link(tmp_path):
    """A reference-shaped indented-code line cannot crash PDF destination resolution."""
    from ui.pdf_export import _generate_pdf

    path = _generate_pdf("Claim [A1].\n\n    [A1] x", tmp_path)
    assert path.read_bytes().startswith(b"%PDF-")


def test_a_lazy_continuation_reference_shape_does_not_create_a_dangling_link(tmp_path):
    """A lazy reference-shaped continuation cannot crash PDF destination resolution."""
    from ui.pdf_export import _generate_pdf

    path = _generate_pdf("Claim [A1].\n\nIntro line\n[A1] Title https://x.test/a", tmp_path)
    assert path.read_bytes().startswith(b"%PDF-")


def test_a_body_list_reference_shape_does_not_steal_the_reference_anchor():
    """A body-list citation label cannot steal the real reference destination."""
    from ui.pdf_export import _build_styles, markdown_to_story

    story = markdown_to_story(
        "- [A1] supports it\n\nClaim [A1].\n\n## References\n\n[A1] Title https://x.test/a",
        _build_styles("Helvetica"),
    )
    paragraphs = [flowable.text for flowable in story if hasattr(flowable, "text")]
    assert paragraphs[0].startswith("• [") and '<a name="reference-A1"/>' not in paragraphs[0]
    assert paragraphs[-1].startswith('<a name="reference-A1"/>[A1] Title')


def test_an_inline_code_address_remains_a_link():
    """Skipping citations in inline code cannot remove its address link."""
    from ui.pdf_export import _build_styles, markdown_to_story

    paragraph = markdown_to_story(
        "See `https://x.test/a` here.", _build_styles("Helvetica")
    )[0]
    assert paragraph.text == (
        "See <font face='Courier' size='8'>"
        '<a href="https://x.test/a" color="#1d4ed8">https://x.test/a</a>'
        "</font> here."
    )


def test_chinese_lines_run_to_the_margin():
    """Chinese is set without spaces; broken only at spaces, a line stopped
    at the last one and left the rest of the width empty."""
    from ui.pdf_export import _build_styles, _resolve_font, markdown_to_story

    text = ("特高压直流（UHVDC）输电技术在中国已达到系统级部署的成熟阶段。截至2018年的综述显示，中国已建成11项直流特高压工程，"
            "另有3项在建，并正在发展±1100 kV技术 [A8]。技术前沿正在向三个方向演进：一是混合换相换流器（Hybrid Commutated "
            "Converter），其在120 kV/360 MW原型上完成实验验证 [A4]；二是单端故障诊断方法。")
    from reportlab.pdfbase.pdfmetrics import stringWidth

    font = _resolve_font("Simplified Chinese")
    width = 470

    def widths(cjk_wrap: bool) -> list[float]:
        paragraph = markdown_to_story(text, _build_styles(font, cjk_wrap=cjk_wrap))[0]
        paragraph.wrap(width, 1000)
        shown = []
        for line in paragraph.blPara.lines[:-1]:
            words = line.words if hasattr(line, "words") else None
            text_of = "".join(getattr(f, "text", "") for f in words) if words is not None else " ".join(line[1])
            shown.append(stringWidth(text_of, font, 10))
        return shown

    # The premise: broken at spaces, one line stops well short of the margin.
    assert min(widths(False)) < 0.8 * width
    assert len(widths(True)) >= 2 and min(widths(True)) > 0.9 * width


def test_a_chinese_pdf_is_set_with_chinese_line_breaking(root):
    from ui import pdf_export

    _chinese(root)
    seen = []
    real = pdf_export._build_styles

    def spy(font_name, cjk_wrap=False):
        seen.append(cjk_wrap)
        return real(font_name, cjk_wrap)

    with patch.object(pdf_export, "_build_styles", spy):
        _get(_ZH_RUN)
    assert seen == [True]


def test_a_long_topic_is_cut_to_the_header_line():
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from ui.pdf_export import _fit

    header = _fit("ACA · " + "perovskite silicon tandem " * 20, "Helvetica", 8, 300)
    assert header.endswith("…") and header.startswith("ACA · perovskite")
    assert stringWidth(header, "Helvetica", 8) <= 300
    assert _fit("ACA · short", "Helvetica", 8, 300) == "ACA · short"


def test_the_pdf_carries_a_long_brief_line_whole(root):
    """The page cuts a long line at 240 characters and offers the rest on a
    press; a PDF has no button, so it carries the sentence whole."""
    run_dir = _english(root)
    long = ("Perovskite-silicon tandem cells have moved from laboratory records to pilot lines on three "
            "continents, with certified efficiencies above thirty-three percent, stability tests in the thousands "
            "of hours, and two manufacturers reporting first commercial deliveries to utility customers [A1].")
    report = (run_dir / "commercialization_report.md").read_text(encoding="utf-8")
    (run_dir / "commercialization_report.md").write_text(
        report.replace("## Executive Summary\n\n", f"## Executive Summary\n\n{long}\n\n", 1), encoding="utf-8")
    pages, _info = _read(_get(_EN_RUN).content)
    assert len(long) > 240
    assert f"The report's own summary: “{_flat(long.removesuffix(' [A1].'))}.”" in _flat(pages[0])


def test_a_piece_with_no_such_place_is_cut_only_where_nothing_else_fits():
    url = "https://example.test/" + "x" * 120
    lines = wrap_url(url, "Helvetica", 10, 160)
    assert "".join(lines) == url and lines[0] == "https://example.test/"


def test_english_pdf_has_language_and_display_title(root):
    _english(root)
    reply = _get(_EN_RUN)

    assert b"/Lang (en)" in reply.content
    assert b"/DisplayDocTitle true" in reply.content


def test_chinese_pdf_has_language_and_display_title(root):
    _chinese(root)
    reply = _get(_ZH_RUN)

    assert b"/Lang (zh-CN)" in reply.content
    assert b"/DisplayDocTitle true" in reply.content


def test_unknown_language_pdf_omits_language_without_error(root):
    _sample_run(
        root,
        "pdf-unknown-language",
        "perovskite-silicon-tandem",
        topic="perovskite silicon tandem solar cells",
        output_language="Klingon",
        decision_gate=DecisionContext().gate_snapshot(),
        llm_model="deepseek-v4-pro",
    )

    reply = _get("pdf-unknown-language")

    assert reply.status_code == 200
    assert b"/Lang" not in reply.content
    assert b"/DisplayDocTitle true" in reply.content


def test_old_pdf_cache_regenerates_with_language_and_title(root):
    run_dir = _english(root)

    stale = f"%PDF-1.4 /Keywords (v7 {DECISION_CARD_MARK}) ordinary pages\n%%EOF".encode()
    pdf_path = run_dir / "commercialization_report.pdf"
    pdf_path.write_bytes(stale)

    reply = _get(_EN_RUN)

    assert reply.content != stale
    assert DISPLAY_MARK.encode() in reply.content
    assert b"/Lang (en)" in reply.content
    assert b"/DisplayDocTitle true" in reply.content

    assert _get(_EN_RUN).content == reply.content


def _patent_unread_run(root, run_id, language, legend, sources_record):
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    saved = (
        f"# Report\n\n## Executive Summary\n\nEvidence cites [P1] and [P2].\n\n"
        f"## References\n\n{legend}\n\n"
        "[P1] Solid electrolyte separator. Google. Published: 2023-01-01. Accessed: 2026-10-21. "
        "Type: patent. Credibility: high. Rationale: Patent record. https://patents.google.com/patent/US1/en\n\n"
        "[P2] Cathode coating. Google. Published: 2024-01-01. Accessed: 2026-10-21. "
        "Type: patent. Credibility: high. Rationale: Patent record. https://patents.google.com/patent/US2/en\n"
    )
    report_path = run_dir / "commercialization_report.md"
    report_path.write_text(saved, encoding="utf-8")
    (run_dir / "status.json").write_text(json.dumps({
        "done": True, "stage": "Done", "topic": "solid electrolytes",
        "output_language": language, "llm_model": "deepseek-v4-pro",
    }), encoding="utf-8")
    if sources_record is not None:
        (run_dir / "validated_sources.json").write_text(json.dumps(sources_record), encoding="utf-8")
    return report_path, report_path.read_bytes()


@pytest.mark.parametrize("run_id,language,legend,expected_phrase,sources_record", [
    (
        "20261228T060000Z-11111111111111111111111111111111",
        "English",
        "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
        "2 of 3 patent pages could not be read this time. Applicants and dates may be missing for: P1, P3.",
        {
            "unread_patent_pages": ["P1", "P3"],
            "audit": [{
                "domain": "patent",
                "query": "[Patent-Applicants] current assignee from each patent's Google Patents page",
                "result_count": 3,
                "accepted_source_ids": ["P2"],
                "rejected_reasons": ["P1: no applicant found (unreadable); HTTP 429", "P3: page not read within 20 s"],
            }],
        },
    ),
    (
        "20261228T060000Z-22222222222222222222222222222222",
        "Simplified Chinese",
        "*文献编码说明：**A** = 学术论文 · **P** = 专利 · **M** = 市场/行业来源*",
        "这次有 1 个专利页面没有读到（共 2 个），以下专利可能缺少申请人和日期：P2。",
        {
            "audit": [{
                "domain": "patent",
                "query": "[Patent-Applicants] current assignee from each patent's Google Patents page",
                "result_count": 2,
                "accepted_source_ids": [],
                "rejected_reasons": ["P1: no applicant found (none)", "P2: no applicant found (unreadable)"],
            }],
        },
    ),
    (
        "20261228T060000Z-33333333333333333333333333333333",
        "Traditional Chinese",
        "*文獻編碼說明：**A** = 學術論文 · **P** = 專利 · **M** = 市場/產業來源*",
        "這次有 2 個專利頁面沒有讀到（共 2 個），以下專利可能缺少申請人和日期：P1, P2。",
        {
            "unread_patent_pages": ["P1", "P2"],
            "audit": [{
                "domain": "patent",
                "query": "[Patent-Applicants] current assignee from each patent's Google Patents page",
                "result_count": 2,
                "accepted_source_ids": [],
                "rejected_reasons": ["P1: page could not be read", "P2: no applicant found (unreadable)"],
            }],
        },
    ),
])
def test_unread_patent_pages_appear_on_page_shared_report_and_pdf_without_changing_saved_file(
    root, monkeypatch, run_id, language, legend, expected_phrase, sources_record,
):
    from api import access

    report_path, saved_bytes = _patent_unread_run(root, run_id, language, legend, sources_record)
    client = TestClient(app)

    shown = client.get(f"/api/runs/{run_id}/report?view=display")
    assert shown.status_code == 200
    assert expected_phrase in shown.text

    # Shared report link (unauthenticated viewer when an access code gates the server).
    monkeypatch.setattr(access, "ACCESS_CODE", "secret123")
    shared = client.get(f"/api/runs/{run_id}/report?view=display")
    assert shared.status_code == 200
    assert shared.text == shown.text

    pdf_reply = client.get(f"/api/runs/{run_id}/report.pdf")
    assert pdf_reply.status_code == 200
    pages, _info = _read(pdf_reply.content)
    everything = _flat(" ".join(pages))
    comparable = everything.replace(" ", "") if "Chinese" in language else everything
    target = expected_phrase.replace(" ", "") if "Chinese" in language else expected_phrase
    assert target in comparable

    saved_reply = client.get(f"/api/runs/{run_id}/report")
    assert saved_reply.status_code == 200
    assert saved_reply.content == saved_bytes
    assert report_path.read_bytes() == saved_bytes


def test_no_unread_patent_note_when_all_read_or_audit_missing_and_v28_cache_refreshes(root):
    legend = "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*"
    for run_id, sources_record in (
        ("20261228T060000Z-44444444444444444444444444444444", {
            "unread_patent_pages": [],
            "audit": [{
                "domain": "patent",
                "query": "[Patent-Applicants] current assignee from each patent's Google Patents page",
                "result_count": 2,
                "accepted_source_ids": ["P1"],
                "rejected_reasons": ["P2: no applicant found (none)"],
            }],
        }),
        ("20261228T060000Z-55555555555555555555555555555555", {"audit": []}),
    ):
        _patent_unread_run(root, run_id, "English", legend, sources_record)
        client = TestClient(app)
        shown = client.get(f"/api/runs/{run_id}/report?view=display")
        assert "patent pages could not be read" not in shown.text
        everything = _flat(" ".join(_read(_get(run_id).content)[0]))
        assert "patent pages could not be read" not in everything

    v28_id = "20261228T060000Z-66666666666666666666666666666666"
    _patent_unread_run(root, v28_id, "English", legend, {
        "unread_patent_pages": ["P1"],
        "audit": [{
            "domain": "patent",
            "query": "[Patent-Applicants] current assignee from each patent's Google Patents page",
            "result_count": 2,
            "accepted_source_ids": ["P2"],
            "rejected_reasons": ["P1: no applicant found (unreadable)"],
        }],
    })
    stale = b"%PDF-1.4 /Keywords (report-display:v28 decision-card:v1) old pages\n%%EOF"
    (root / v28_id / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(v28_id)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content
    everything = _flat(" ".join(_read(reply.content)[0]))
    assert "1 of 2 patent pages could not be read this time. Applicants and dates may be missing for: P1." in everything
    assert _get(v28_id).content == reply.content


_ALL_PAPER_CHANGES = {
    "core_contribution": "Uploader corrected contribution text for this paper.",
    "application_domain": "Corrected backup power",
    "key_metrics": ["9 mS/cm"],
    "delta_from_prior": "Corrected comparison against earlier published work.",
}
_BASE_PAPER_READING = {
    "title": "Solid Electrolyte Study",
    "authors": "Kim et al.",
    "doi": "10.1234/base",
    "url": "https://example.test/paper",
    "core_contribution": "Original model reading of the contribution text.",
    "application_domain": "Energy storage",
    "key_metrics": ["12 mS/cm"],
    "delta_from_prior": "Original model comparison against earlier work.",
}


def _save_corrected_run(
    root: Path, run_id: str, language: str, legend: str, changes: dict | None = None,
) -> tuple[Path, bytes]:
    report_path, saved_bytes = _upload_report_run(root, run_id, language, legend)
    if changes is not None:
        RunSpec(
            topic="solid electrolyte",
            language=language,
            paper_contribution={**_BASE_PAPER_READING, **changes},
            paper_overrides=changes,
        ).save(root / run_id)
    return report_path, saved_bytes


@pytest.mark.parametrize(("run_id", "language", "legend", "changes", "expected"), [
    ("20261228T090000Z-11111111111111111111111111111111", "English",
     "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
     {"key_metrics": ["9 mS/cm"]},
     "Of the text saved for A1, the uploader corrected: Key figures."),
    ("20261228T090000Z-22222222222222222222222222222222", "English",
     "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
     _ALL_PAPER_CHANGES,
     "Of the text saved for A1, the uploader corrected: Core contribution, Field of application, "
     "Key figures, What is new compared with earlier work."),
    ("20261228T090000Z-33333333333333333333333333333333", "English",
     "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
     None,
     None),
    ("20261228T090000Z-44444444444444444444444444444444", "Simplified Chinese",
     "*文献编码说明：**A** = 学术论文 · **P** = 专利 · **M** = 市场/行业来源*",
     _ALL_PAPER_CHANGES,
     "A1保存的内容里，以下各项由上传者修改过：核心贡献、应用领域、关键数据、与已有工作相比的新意。"),
    ("20261228T090000Z-55555555555555555555555555555555", "Traditional Chinese",
     "*文獻編碼說明：**A** = 學術論文 · **P** = 專利 · **M** = 市場/產業來源*",
     _ALL_PAPER_CHANGES,
     "A1保存的內容裡，以下各項由上傳者修改過：核心貢獻、應用領域、關鍵數據、與既有研究相比的新意。"),
    ("20261228T090000Z-66666666666666666666666666666666", "Japanese",
     "*引用コード：**A** = 学術論文 · **P** = 特許 · **M** = 市場/業界情報*",
     {"key_metrics": ["9 mS/cm"]},
     "Of the text saved for A1, the uploader corrected: Key figures."),
])
def test_pdf_shows_corrected_a1_fields_and_keeps_saved_report_unchanged(
    root, run_id, language, legend, changes, expected,
):
    report_path, saved_bytes = _save_corrected_run(root, run_id, language, legend, changes)
    client = TestClient(app)
    pdf_reply = _get(run_id)
    assert DISPLAY_MARK.encode() in pdf_reply.content
    everything = _flat(" ".join(_read(pdf_reply.content)[0]))
    comparable = everything.replace(" ", "") if language in {"Simplified Chinese", "Traditional Chinese"} else everything
    if expected is not None:
        assert expected in comparable
    else:
        assert "uploader corrected" not in everything
        display = client.get(f"/api/runs/{run_id}/report?view=display")
        assert display.status_code == 200
        assert display.text == report_for_display(report_path.read_text(encoding="utf-8"), language)
    for secret in ("Uploader corrected contribution", "Corrected backup power", "9 mS/cm",
                   "Corrected comparison against earlier"):
        assert secret not in everything
        for suffix in ("", "/progress"):
            reply = client.get(f"/api/runs/{run_id}{suffix}")
            assert reply.status_code == 200
            assert secret not in reply.text
    saved = client.get(f"/api/runs/{run_id}/report")
    assert saved.status_code == 200
    assert saved.content == saved_bytes
    assert report_path.read_bytes() == saved_bytes


def test_a_cached_v30_export_is_regenerated_with_corrected_a1_fields(root):
    run_id = "20261228T090000Z-77777777777777777777777777777777"
    _save_corrected_run(
        root, run_id, "English",
        "*Reference codes: **A** = Academic paper · **P** = Patent · **M** = Market/industry source*",
        {"key_metrics": ["9 mS/cm"]},
    )
    stale = b"%PDF-1.4 /Keywords (report-display:v30 decision-card:v1) old pages\n%%EOF"
    (root / run_id / "commercialization_report.pdf").write_bytes(stale)
    reply = _get(run_id)
    assert reply.content != stale and DISPLAY_MARK.encode() in reply.content
    everything = _flat(" ".join(_read(reply.content)[0]))
    assert "Of the text saved for A1, the uploader corrected: Key figures." in everything
    assert _get(run_id).content == reply.content
