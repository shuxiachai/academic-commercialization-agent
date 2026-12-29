"""Real Chromium paper attachment journey with browser-fulfilled API replies.

Serves the shipped static client from a loopback FastAPI server with no API
routes, answers /api/papers (with AUXILIARY_FIXTURE) and /api/runs in
Chromium, and exercises keyboard file picking, held extraction locks and
drop-during-extraction refusals, topic suggestion vs keeping a typed topic,
non-PDF drop refusal, 413 keeping vs clearing attachments, 429 rate_limited
handling, what was read from the paper and from which of its pages, the usage
line in a fold of its own, Remove paper, the line saying which run a paper uses,
and POST /api/runs paper_id inclusion across English, Chinese, and 390 px
viewport width.
"""

from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Page, Route, expect, sync_playwright

from academic_agent.auxiliary_usage import Ledger, project
from e2e.landing_reads import answer_landing_read
from e2e.receipt_journey import AUXILIARY_FIXTURE
from e2e.saved_source_smoke import PROJECT_ROOT, _serve
from e2e.smoke_report import capture_failure

ZERO_AUXILIARY_FIXTURE = project(Ledger(operation_complete=True, calls=[]))

ACCESS_CODE = "fixture-paper-code"
PDF_BYTES = list(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
DOCX_BYTES = list(b"PK\x03\x04fixture-docx")
CORE_WITH_MARKUP = "A <b>sulfide</b> electrolyte <img src=x onerror=alert(1)>"
# What the server records for a 120-page paper, and for one of four short pages.
SOME_PAGES = {
    "state": "recorded", "total_pages": 120,
    "included_pages": [1, 2, 3, 100, 101, 119, 120], "truncated_pages": [100, 101],
}
ALL_PAGES = {"state": "recorded", "total_pages": 4, "included_pages": [1, 2, 3, 4], "truncated_pages": []}
PHONE = {"width": 390, "height": 844}
WIDE = {"width": 1280, "height": 800}

COPY = {
    "en-US": {
        "reading": "Reading paper.pdf…",
        "wait_extract": "Waiting for the paper to finish extracting",
        "remove_paper": "Remove paper",
        "attached": "Paper attached.",
        "not_pdf": "That is not a PDF.",
        "too_large": "That PDF is over the 50 MB limit.",
        "pdf_no_text": "This PDF has no text to read; it may be a scan. Use a version with selectable text. This did not use one of today's runs.",
        "rate_limited": "Too many requests. Wait briefly before trying again.",
        "aux_scope": "Auxiliary LLM only",
        "aux_tokens": "Observed tokens: 12",
        "reading_fold": "What was read from the paper",
        "tech_fold": "Technical details",
        "nothing_found": "Nothing found.",
        "edit": "Correct this reading",
        "flag_corrected": "corrected",
        "flag_check": "check corrections",
        "invalid": "Some corrections can't be used yet: Field of application.",
        "restore": "Restore model reading",
        "some_pages": "Read from 7 of 120 pages: 1–3, 100, 101, 119 and 120. Some of them only in part.",
        "all_pages": "All 4 pages were read.",
        "run_note": "Attaching a paper uses 1 of today's runs, and starting uses another.",
        "last_run_note": "1 run left today: reading a paper would use it, and the assessment could then not start today.",
    },
    "zh-CN": {
        "reading": "正在读取 paper.pdf…",
        "wait_extract": "等待论文提取完成",
        "remove_paper": "移除论文",
        "attached": "论文已附加。",
        "not_pdf": "这不是 PDF 文件。",
        "too_large": "PDF 超过 50 MB 上限。",
        "pdf_no_text": "这份 PDF 里没有可读取的文字，可能是扫描件。请换一份文字可选中的版本。这次没有占用今天的次数。",
        "rate_limited": "请求过于频繁，请稍等片刻后再试。",
        "aux_scope": "仅辅助 LLM",
        "aux_tokens": "已观测 token: 12",
        "reading_fold": "从论文读到的内容",
        "tech_fold": "技术信息",
        "nothing_found": "没有找到。",
        "edit": "修正这些内容",
        "flag_corrected": "已修正",
        "flag_check": "修正需检查",
        "invalid": "有修正还不能使用：应用领域。",
        "restore": "恢复模型读到的内容",
        "some_pages": "读取了 120 页中的 7 页：第 1–3、100、101、119、120 页，其中有的只读了一部分。",
        "all_pages": "全部 4 页都已读取。",
        "run_note": "上传论文会使用 1 次今日额度，开始评估再使用 1 次。",
        "last_run_note": "今日只剩 1 次额度：读取论文会用掉这一次，今天就不能再开始评估了。",
    },
}


def _json(route: Route, value: dict, *, status: int = 200, code: str | None = None) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(value),
        headers={"X-Error-Code": code} if code else {},
    )


def _wait_requests(page: Page, items: list[Route], expected_count: int) -> None:
    deadline = time.monotonic() + 5.0
    while len(items) < expected_count and time.monotonic() < deadline:
        page.wait_for_timeout(10)
    assert len(items) == expected_count, f"Expected {expected_count} requests, observed {len(items)}"


def _drop_file(page: Page, name: str, mime: str, content: list[int]) -> None:
    page.evaluate(
        """({ name, mime, content }) => {
            const composer = document.querySelector("#composer");
            const dt = new DataTransfer();
            dt.items.add(new File([new Uint8Array(content)], name, { type: mime }));
            composer.dispatchEvent(new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt }));
            composer.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt }));
            composer.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
        }""",
        {"name": name, "mime": mime, "content": content},
    )


def _routes(context, base: str, audit: dict) -> None:
    netloc = urlsplit(base).netloc

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        try:
            if url.netloc != netloc:
                audit["unexpected"].append(f"External request: {request.method} {request.url}")
                route.abort()
            elif request.method == "GET" and path == "/api/access/check":
                if request.headers.get("x-access-code") == ACCESS_CODE:
                    _json(route, {"ok": True, "plan_preview": False, "daily_quota": True})
                else:
                    _json(route, {"detail": "Access code required."}, status=401)
            elif request.method == "GET" and path == "/api/quota":
                if request.headers.get("x-access-code") == ACCESS_CODE:
                    _json(route, {"limit": 10, "used": 10 - audit["runs_left"], "remaining": audit["runs_left"]})
                else:
                    _json(route, {"detail": "Access code required."}, status=401)
            elif request.method == "GET" and path == "/api/runs":
                if request.headers.get("x-access-code") == ACCESS_CODE:
                    _json(route, {"runs": [], "total": 0})
                else:
                    _json(route, {"detail": "Access code required."}, status=401)
            elif request.method == "GET" and path == "/health":
                _json(route, {"active_runs": 0, "active_paid_operations": 0, "max_concurrent": 5})
            elif request.method == "POST" and path == "/api/papers":
                if request.headers.get("x-access-code") != ACCESS_CODE:
                    audit["unexpected"].append("POST /api/papers missing expected access code")
                    route.abort()
                    return
                audit["paper_posts"].append(route)
            elif request.method == "POST" and path == "/api/runs":
                if request.headers.get("x-access-code") != ACCESS_CODE:
                    audit["unexpected"].append("POST /api/runs missing expected access code")
                    route.abort()
                    return
                audit["run_posts"].append(route)
            elif request.method == "GET" and answer_landing_read(route):
                pass
            elif request.method in {"GET", "HEAD", "OPTIONS"} and (
                path == "/" or path.startswith("/static/")
            ):
                route.continue_()
            else:
                audit["unexpected"].append(f"{request.method} {path}")
                route.abort()
        except Exception as exc:  # noqa: BLE001 - prevent Chromium hangs on handler exceptions
            audit["unexpected"].append(f"Route handler failed for {request.method} {path}: {exc!r}")
            try:
                _json(route, {"detail": "Fixture route error."}, status=500)
            except Exception:  # noqa: BLE001 - route may already have been fulfilled
                pass

    context.route("**/*", intercept)


def _journey(browser, base: str, locale: str, *, phone: bool) -> dict:
    copy = COPY[locale]
    audit: dict = {
        "runs_left": 9,
        "paper_posts": [],
        "run_posts": [],
        "unexpected": [],
        "page_errors": [],
    }
    context = browser.new_context(locale=locale, viewport=PHONE if phone else WIDE)
    _routes(context, base, audit)
    page = context.new_page()
    # Intercept file choosers from the start, not from step 1's
    # expect_file_chooser. The first listener is what turns interception on,
    # and the Python client sends that without waiting for it, so the Enter
    # below could reach the page first: headless Chromium then cancelled the
    # real chooser at once and the wait ran out after 30 s, in about 1 of 3
    # CI runs (tests/test_smoke_file_chooser.py has the measurements).
    page.on("filechooser", lambda _chooser: None)
    page.on("pageerror", lambda err: audit["page_errors"].append(str(err)))
    try:
        response = page.goto(base, wait_until="domcontentloaded")
        assert response is not None and response.ok, "Failed to load fixture page"
        page.locator("#gate-input").fill(ACCESS_CODE)
        page.locator("#gate-submit").click()
        expect(page.locator("#gate")).to_be_hidden()

        topic = page.locator("#topic")
        attach_btn = page.locator("#attach-btn")
        run_btn = page.locator("#run-btn")
        attachment = page.locator("#attachment")
        latest_toast = page.locator("#toasts .toast").last
        remove_btn = page.locator(f'#attachment button[aria-label="{copy["remove_paper"]}"]')
        reading_fold = attachment.locator("details").filter(has_text=copy["reading_fold"])
        tech_fold = attachment.locator("details").filter(has_text=copy["tech_fold"])
        read_values = reading_fold.locator("dd")
        read_pages = reading_fold.locator("p").nth(1)

        # 0. The run a paper uses is said before a file is chosen, under the topic
        # and in the Paper button's description, and wraps on a phone (#1284).
        run_note = page.locator("#paper-run-note")
        expect(run_note).to_be_visible()
        expect(run_note).to_have_text(copy["run_note"])
        expect(attach_btn).to_have_accessible_description(re.compile(re.escape(copy["run_note"])))
        if phone:
            for width in (320, PHONE["width"]):
                page.set_viewport_size({"width": width, "height": PHONE["height"]})
                assert page.evaluate(
                    "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"
                ), f"The line on the run a paper uses scrolls the page sideways at {width} px."

        # 1. Keyboard Tab from topic -> Attach, Enter opens file chooser; reply is held.
        topic.focus()
        page.keyboard.press("Tab")
        expect(attach_btn).to_be_focused()
        with page.expect_file_chooser() as chooser:
            page.keyboard.press("Enter")
        chooser.value.set_files({"name": "paper.pdf", "mimeType": "application/pdf", "buffer": bytes(PDF_BYTES)})

        _wait_requests(page, audit["paper_posts"], 1)
        expect(attachment).to_be_visible()
        expect(attachment).to_contain_text(copy["reading"])
        expect(run_note).to_be_hidden()
        audit["runs_left"] = 1  # what the count read after this paper says
        expect(attach_btn).to_be_disabled()
        expect(run_btn).to_be_disabled()

        # 2. Dropping another PDF while extracting shows waiting toast and sends no second POST.
        _drop_file(page, "queued.pdf", "application/pdf", PDF_BYTES)
        expect(latest_toast).to_have_text(copy["wait_extract"])
        assert len(audit["paper_posts"]) == 1, f"Unexpected second upload: {len(audit['paper_posts'])}"

        # 3. Reply with empty topic fills topic, renders title/remove/usage, and shows attached toast.
        _json(audit["paper_posts"][0], {
            "paper_id": "paper-1",
            "title": "Solid-State Battery Electrolyte",
            "commercialization_topic": "Solid-state sulfide electrolyte commercialization",
            "core_contribution": CORE_WITH_MARKUP,
            "application_domain": "Electric vehicles",
            "key_metrics": ["12 mS/cm", "1000 h"],
            "delta_from_prior": "",
            "input_coverage": SOME_PAGES,
            "auxiliary_usage": AUXILIARY_FIXTURE,
        })
        expect(attachment).to_contain_text("Solid-State Battery Electrolyte")
        expect(attachment).to_contain_text(copy["aux_scope"])
        expect(attachment).to_contain_text(copy["aux_tokens"])
        expect(remove_btn).to_be_visible()
        expect(run_note).to_be_hidden()
        expect(topic).to_have_value("Solid-state sulfide electrolyte commercialization")
        expect(latest_toast).to_have_text(copy["attached"])
        expect(attach_btn).to_be_enabled()
        expect(run_btn).to_be_enabled()

        # What was read from the paper, folded and opened from the keyboard; a
        # value with markup in it is shown as text. The usage line is in a fold
        # of its own, so the title has the row beside the remove button (#1274).
        expect(read_values.first).to_be_hidden()
        expect(tech_fold.locator("p")).to_be_hidden()
        remove_btn.focus()
        page.keyboard.press("Tab")
        expect(reading_fold.locator("summary")).to_be_focused()
        page.keyboard.press("Enter")
        expect(read_values).to_have_text([CORE_WITH_MARKUP, "Electric vehicles", "12 mS/cm1000 h", copy["nothing_found"]])
        expect(read_values.first).to_be_visible()
        expect(reading_fold.locator("b, img")).to_have_count(0)
        # The model reading remains available for comparison; corrections are
        # inert textarea values, opened and restored from the keyboard (#1275).
        edit = reading_fold.get_by_role("button", name=copy["edit"], exact=True)
        edit.focus()
        page.keyboard.press("Enter")
        contribution = page.locator("#paper-edit-core_contribution")
        expect(contribution).to_have_value(CORE_WITH_MARKUP)
        contribution.fill("A corrected contribution <img src=x onerror=alert(1)>.")
        restore = page.locator("#paper-restore-core_contribution")
        restore.focus()
        page.keyboard.press("Enter")
        expect(contribution).to_have_value(CORE_WITH_MARKUP)
        page.locator("#paper-edit-application_domain").fill("Backup power")
        expect(page.locator("#paper-correction-status")).not_to_be_empty()
        expect(read_values.nth(1)).to_have_text("Electric vehicles")
        assert attachment.locator(":scope > span").evaluate("title => title.getBoundingClientRect().width") >= 200
        # Which pages that was read from, on more than one line on a phone (#1312).
        expect(read_pages).to_have_text(copy["some_pages"])
        expect(read_pages).to_be_visible()
        for width in (320, PHONE["width"]):
            page.set_viewport_size({"width": width, "height": PHONE["height"]})
            assert page.evaluate(
                "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"
            ), f"The attached paper scrolls the page sideways at {width} px."
            assert read_pages.evaluate(
                "line => line.scrollWidth <= line.clientWidth"
                " && line.clientHeight >= 2 * parseFloat(getComputedStyle(line).fontSize)"
            ), f"The line on the pages read does not wrap at {width} px."
        page.set_viewport_size(PHONE if phone else WIDE)
        reading_fold.locator("summary").focus()
        page.keyboard.press("Enter")
        expect(read_values.first).to_be_hidden()

        # 4. Dropping a PDF on #composer when topic is already typed keeps the typed topic.
        topic.fill("Existing typed topic")
        _drop_file(page, "drop-replace.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 2)
        _json(audit["paper_posts"][1], {
            "paper_id": "paper-2",
            "title": "Perovskite Tandem Absorber",
            "commercialization_topic": "Suggested replacement topic",
            "core_contribution": "A second reading",
            "input_coverage": ALL_PAGES,
            "auxiliary_usage": AUXILIARY_FIXTURE,
        })
        expect(attachment).to_contain_text("Perovskite Tandem Absorber")
        expect(read_values.first).to_have_text("A second reading")
        expect(read_pages).to_have_text(copy["all_pages"])
        expect(topic).to_have_value("Existing typed topic")
        expect(latest_toast).to_have_text(copy["attached"])
        expect(page.locator("#paper-editor")).to_be_hidden()
        expect(page.locator("#paper-correction-status")).to_be_empty()
        reading_fold.locator("summary").click()
        reading_fold.get_by_role("button", name=copy["edit"], exact=True).click()
        page.locator("#paper-edit-core_contribution").fill("The corrected contribution of the second paper.")

        # 5. Dropping a .docx is refused client-side without sending a request.
        _drop_file(
            page,
            "notes.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            DOCX_BYTES,
        )
        expect(latest_toast).to_have_text(copy["not_pdf"])
        assert len(audit["paper_posts"]) == 2, f"Unexpected POST on .docx drop: {len(audit['paper_posts'])}"

        # 6. Replacement answered 413 keeps previously attached paper and shows size message.
        _drop_file(page, "oversized-replace.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 3)
        _json(audit["paper_posts"][2], {"detail": "Payload too large."}, status=413)
        expect(attachment).to_be_visible()
        expect(attachment).to_contain_text("Perovskite Tandem Absorber")
        expect(read_values.first).to_have_text("A second reading")
        expect(page.locator("#paper-edit-core_contribution")).to_have_value("The corrected contribution of the second paper.")
        expect(remove_btn).to_be_visible()
        expect(latest_toast).to_have_text(copy["too_large"])

        # 6b. Replacement refused before any model call keeps attached paper without a zero-usage section (#1565).
        _drop_file(page, "scan-replace.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 4)
        _json(audit["paper_posts"][3], {
            "detail": "No readable text.", "auxiliary_usage": ZERO_AUXILIARY_FIXTURE,
        }, status=422, code="pdf_no_text")
        expect(attachment).to_contain_text("Perovskite Tandem Absorber")
        expect(page.locator("#paper-replacement-usage")).to_have_count(0)
        expect(latest_toast).to_have_text(copy["pdf_no_text"])

        # 7. Removing the paper and submitting a run sends POST /api/runs with paper_id=None.
        # A failed extraction can already have consumed tokens. Its receipt
        # remains separate from the retained paper's own usage (#1275 review).
        _drop_file(page, "failed-replace.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 5)
        _json(audit["paper_posts"][4], {
            "detail": "Fixture extraction failed after usage", "auxiliary_usage": AUXILIARY_FIXTURE,
        }, status=422, code="paper_extraction_failed")
        expect(attachment).to_contain_text("Perovskite Tandem Absorber")
        expect(page.locator("#paper-edit-core_contribution")).to_have_value("The corrected contribution of the second paper.")
        tech_fold.locator("summary").click()
        expect(page.locator("#paper-replacement-usage")).to_contain_text(copy["aux_tokens"])
        expect(page.locator("#paper-replacement-usage strong")).to_contain_text(
            "Unsuccessful replacement" if locale == "en-US" else "替换失败")

        remove_btn.click()
        expect(attachment).to_be_hidden()
        # The one run left would go on the paper, and none on the assessment.
        expect(run_note).to_be_visible()
        expect(run_note).to_have_text(copy["last_run_note"])
        run_btn.click()
        _wait_requests(page, audit["run_posts"], 1)
        assert audit["run_posts"][0].request.post_data_json["paper_id"] is None
        assert "paper_overrides" not in audit["run_posts"][0].request.post_data_json
        _json(audit["run_posts"][0], {"detail": "Fixture refusal"}, status=422)
        expect(run_btn).to_be_enabled()

        # 8. 413 with no paper attached clears attachment row and shows size message.
        _drop_file(page, "oversized-fresh.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 6)
        _json(audit["paper_posts"][5], {"detail": "Payload too large."}, status=413)
        expect(attachment).to_be_hidden()
        expect(latest_toast).to_have_text(copy["too_large"])

        # 9. 429 with X-Error-Code: rate_limited clears attachment row and shows rate-limit message.
        _drop_file(page, "rate-limited.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 7)
        _json(audit["paper_posts"][6], {"detail": "Slow down."}, status=429, code="rate_limited")
        expect(attachment).to_be_hidden()
        expect(latest_toast).to_have_text(copy["rate_limited"])

        # 9b. Refusal before any model call with no paper attached leaves start form empty (#1565).
        _drop_file(page, "scan-fresh.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 8)
        _json(audit["paper_posts"][7], {
            "detail": "No readable text.", "auxiliary_usage": ZERO_AUXILIARY_FIXTURE,
        }, status=422, code="pdf_no_text")
        expect(attachment).to_be_hidden()
        expect(latest_toast).to_have_text(copy["pdf_no_text"])

        # 10. Re-attaching a paper and submitting sends POST /api/runs with its paper_id.
        _drop_file(page, "final.pdf", "application/pdf", PDF_BYTES)
        _wait_requests(page, audit["paper_posts"], 9)
        _json(audit["paper_posts"][8], {
            "paper_id": "paper-final",
            "title": "Commercial Binder Study",
            "commercialization_topic": "",
            "core_contribution": "The original contribution of the binder study.",
            "application_domain": "Energy storage",
            "key_metrics": ["Model's original figure"],
            "delta_from_prior": "The original comparison for the binder study.",
            "auxiliary_usage": AUXILIARY_FIXTURE,
        })
        expect(attachment).to_contain_text("Commercial Binder Study")
        # No record of its pages in this answer: only the note on the reading.
        expect(reading_fold.locator(":scope > p")).to_have_count(1)
        reading_fold.locator("summary").click()
        reading_fold.get_by_role("button", name=copy["edit"], exact=True).click()
        corrected = "The uploader's corrected binder contribution <b>as plain text</b>."
        page.locator("#paper-edit-core_contribution").fill(corrected)
        page.locator("#paper-edit-key_metrics").fill("")
        page.locator("#paper-edit-delta_from_prior").fill("A corrected comparison for this assessment.")
        # An invalid field blocks before a paid POST, then Restore removes it
        # from the sparse request without disturbing the other corrections.
        flag = page.locator("#paper-correction-flag")
        status = page.locator("#paper-correction-status")
        summary = reading_fold.locator("summary")
        summary.click()  # folded: only the title's line says it (#1489)
        expect(status).to_be_hidden()
        expect(flag).to_be_visible()
        expect(flag).to_have_text(f"· {copy['flag_corrected']}")
        summary.click()
        page.locator("#paper-edit-application_domain").fill("x")
        expect(status).to_have_text(copy["invalid"])
        summary.click()
        expect(flag).to_have_text(f"· {copy['flag_check']}")
        page.set_viewport_size({"width": 390, "height": PHONE["height"]})
        assert summary.evaluate("line => line.scrollWidth <= line.clientWidth")
        assert page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        page.set_viewport_size(PHONE if phone else WIDE)
        summary.click()
        run_btn.click()
        assert len(audit["run_posts"]) == 1
        expect(page.locator("#paper-edit-application_domain")).to_be_focused()
        page.locator("#paper-restore-application_domain").click()
        for width in (320, 390, 1440):
            page.set_viewport_size({"width": width, "height": PHONE["height"]})
            assert page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            assert page.locator("#paper-editor").evaluate("el => el.scrollWidth <= el.clientWidth")
        page.set_viewport_size(PHONE if phone else WIDE)
        run_btn.click()
        _wait_requests(page, audit["run_posts"], 2)
        assert audit["run_posts"][1].request.post_data_json["paper_id"] == "paper-final"
        assert audit["run_posts"][1].request.post_data_json["paper_overrides"] == {
            "core_contribution": corrected, "key_metrics": [],
            "delta_from_prior": "A corrected comparison for this assessment.",
        }
        for control in reading_fold.locator("textarea, button").all():
            expect(control).to_be_disabled()
        _json(audit["run_posts"][1], {"detail": "Fixture refusal"}, status=422)
        expect(run_btn).to_be_enabled()
        expect(page.locator("#paper-edit-core_contribution")).to_have_value(corrected)
        expect(page.locator("#paper-edit-core_contribution")).to_be_enabled()
        for field in ("core_contribution", "key_metrics", "delta_from_prior"):
            page.locator(f"#paper-restore-{field}").click()
        summary.click()
        expect(flag).to_have_text("")

        assert not audit["unexpected"], audit["unexpected"]
        assert not audit["page_errors"], audit["page_errors"]
    except Exception:  # noqa: BLE001 - capture diagnostic screenshot before propagating assertion failure
        capture_failure(page, {
            "locale": locale,
            "phone": phone,
            "paper_posts": len(audit["paper_posts"]),
            "run_posts": len(audit["run_posts"]),
            "unexpected": audit["unexpected"],
            "page_errors": audit["page_errors"],
        })
        raise
    finally:
        context.close()
    return audit


def main() -> None:
    app = FastAPI()
    reached_server: list[str] = []

    @app.middleware("http")
    async def static_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path.startswith("/api/"):
            reached_server.append(f"{request.method} {request.url.path}")
            return JSONResponse({"detail": "No API exists in the paper fixture"}, status_code=500)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web/static"), name="static")

    @app.get("/")
    def index():
        return FileResponse(PROJECT_ROOT / "web/index.html")

    with _serve(app) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            en_audit = _journey(browser, base, "en-US", phone=False)
            zh_audit = _journey(browser, base, "zh-CN", phone=True)
        finally:
            browser.close()

    assert not reached_server, reached_server
    print(json.dumps({
        "status": "passed",
        "browser": "chromium",
        "languages": ["en-US", "zh-CN"],
        "phone_width": PHONE["width"],
        "stubbed_paper_posts": len(en_audit["paper_posts"]) + len(zh_audit["paper_posts"]),
        "stubbed_run_posts": len(en_audit["run_posts"]) + len(zh_audit["run_posts"]),
        "api_requests_reaching_server": len(reached_server),
        "paid_provider_requests": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
