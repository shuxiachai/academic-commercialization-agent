"""Uploaded PDFs reach PDFium and the model through separate admission steps."""

import asyncio
import json
import threading
from datetime import UTC, datetime
from unittest.mock import MagicMock

import httpx
import pypdfium2
import pytest
from reportlab.lib.pdfencrypt import StandardEncryption

from academic_agent import pdf_extractor as extractor, pdf_reader
from api import main, papers, runs
from tests.scripted_waits import SCENARIO, STEP
from tests.test_account_limits import BYOK, PASSWORD
from tests.test_pdf_extraction import _GROWN_AT, _pdf, _typeset
from tests.test_pdf_input_identity_boundaries import fields
from tests.test_server_receipts import headers, paid_api  # noqa: F401

CODE = {"X-Access-Code": "offline-owner-a"}
MODEL_FORM = {key: BYOK[key] for key in ("llm_provider", "llm_api_key", "llm_model")}


@pytest.fixture
def pdf_payload(tmp_path):
    def make(kind="readable"):
        if kind == "damaged":
            return b"%PDF-1.7\ninvalid fixture\n"
        path = tmp_path / f"{kind}.pdf"
        encryption = StandardEncryption("fixture-password") if kind == "encrypted" else None
        return _pdf(["" if kind == "no_text" else "Offline fixture"], path=path, encrypt=encryption).read_bytes()

    return make


@pytest.fixture
def model(monkeypatch):
    mock = MagicMock(side_effect=lambda *_args, **_kwargs: fields())
    monkeypatch.setattr(extractor, "_call_llm_json", mock)
    return mock


@pytest.fixture
def open_pdf(monkeypatch):
    opened = MagicMock(wraps=pypdfium2.PdfDocument)
    monkeypatch.setattr(pypdfium2, "PdfDocument", opened)
    return opened


def upload(client, payload, *, auth=CODE, form=None):
    return client.post("/api/papers", headers=auth, data=form,
                       files={"file": ("fixture.pdf", payload, "application/pdf")})


def outcome(response):
    return response.status_code, response.headers.get("X-Error-Code")


def used(response):
    assert response.status_code == 200, response.text
    return response.json()["used"]


def raw_paths():
    return list(papers.PAPERS_ROOT.glob("*/paper.pdf"))


@pytest.mark.parametrize(("kind", "expected", "charge", "calls"), [
    ("no_text", (422, "pdf_no_text"), 0, 0),
    ("encrypted", (422, "pdf_encrypted"), 0, 0),
    ("damaged", (422, "paper_extraction_failed"), 0, 0),
    ("success", (200, None), 1, 1),
    ("model_failure", (422, "paper_extraction_failed"), 1, 1),
], ids=["no-text", "encrypted", "damaged", "success", "model-failure"])
def test_readability_decides_whether_an_upload_uses_a_run(
    paid_api, pdf_payload, model, open_pdf, kind, expected, charge, calls,
):
    client, _, _ = paid_api
    if kind == "model_failure":
        model.side_effect = RuntimeError("offline provider failed")
    before = used(client.get("/api/quota", headers=CODE))
    payload = pdf_payload() if calls else pdf_payload(kind)
    response = upload(client, payload)
    spent = used(client.get("/api/quota", headers=CODE)) - before

    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0
    assert open_pdf.call_count == 1
    assert model.call_count == calls
    assert (outcome(response), spent) == (expected, charge)


@pytest.mark.parametrize(("kind", "code"), [("no_text", "pdf_no_text"), ("encrypted", "pdf_encrypted")])
def test_refused_pdf_receipt_replays_the_original_http_result(paid_api, pdf_payload, model, open_pdf, kind, code):
    client, _, _ = paid_api
    auth = headers()
    payload = pdf_payload(kind)
    before = used(client.get("/api/quota", headers=CODE))
    first = upload(client, payload, auth=auth)
    replay = upload(client, payload, auth=auth)
    conflict = upload(client, pdf_payload(), auth=auth)
    spent = used(client.get("/api/quota", headers=CODE)) - before

    assert first.status_code == replay.status_code == 422
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.headers["X-Error-Code"] == first.headers["X-Error-Code"]
    assert outcome(conflict) == (409, "receipt_conflict")
    assert open_pdf.call_count == 1
    model.assert_not_called()
    assert not raw_paths()
    assert replay.json() == first.json()
    assert (first.headers["X-Error-Code"], spent) == (code, 0)


@pytest.mark.parametrize(("limit", "code"), [("quota", "daily_quota_exceeded"), ("host", "concurrency_limit")])
def test_a_busy_or_exhausted_service_refuses_before_opening_a_pdf(
    paid_api, pdf_payload, model, open_pdf, monkeypatch, limit, code,
):
    client, _, _ = paid_api
    monkeypatch.setattr(runs, "DAILY_CAP" if limit == "quota" else "MAX_CONCURRENT", 1)
    assert client.post("/api/runs", headers=CODE, json={"topic": "Offline capacity fixture"}).status_code == 202
    before = used(client.get("/api/quota", headers=CODE))

    assert outcome(upload(client, pdf_payload())) == (429, code)
    assert used(client.get("/api/quota", headers=CODE)) == before
    open_pdf.assert_not_called()
    model.assert_not_called()
    assert not raw_paths()


class _HeldStep:
    """Signal entry on the request loop without using a spare executor thread."""

    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Queue()
        self.release = threading.Event()

    def block(self):
        self.loop.call_soon_threadsafe(self.entered.put_nowait, None)
        assert self.release.wait(SCENARIO), "test must release the held worker"


class _HeldPdfReads(_HeldStep):
    """Observe every read attempt before it can wait on the native PDFium lock."""

    def __init__(self, monkeypatch):
        super().__init__()
        self.native_lock = extractor._PDFIUM_LOCK
        self.read_complete = None
        monkeypatch.setattr(extractor, "_PDFIUM_LOCK", self)

    def __enter__(self):
        self.block()
        self.native_lock.acquire()

    def __exit__(self, *_):
        self.native_lock.release()
        if self.read_complete is not None:
            self.read_complete.wait(STEP)


class _HeldPaperDispatch:
    """Hold PDF jobs before executor entry while leaving HTTP preparation runnable."""

    def __init__(self, monkeypatch):
        self.entered = asyncio.Queue()
        self.release = asyncio.Event()
        to_thread = asyncio.to_thread

        async def dispatch(fn, *args, **kwargs):
            if asyncio.current_task() in main._paper_jobs and not self.release.is_set():
                self.entered.put_nowait(None)
                await self.release.wait()
            return await to_thread(fn, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", dispatch)


def async_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://offline")


@pytest.mark.parametrize(("limit", "code"), [
    ("host", "concurrency_limit"), ("account", "account_busy"), ("byok", "concurrency_limit"),
])
def test_a_pdf_being_read_occupies_the_applicable_shared_capacity(
    paid_api, pdf_payload, model, open_pdf, monkeypatch, limit, code,
):
    client, _, root = paid_api
    auth, form = CODE, None
    if limit == "host":
        monkeypatch.setattr(runs, "MAX_CONCURRENT", 1)
    else:
        form = MODEL_FORM
        if limit == "byok":
            monkeypatch.setattr(runs, "BYOK_MAX_CONCURRENT", 1)
        else:
            monkeypatch.setattr(runs, "ACCOUNT_MAX_CONCURRENT", 1)
            monkeypatch.setenv("ACCOUNTS_DB", str(root / "accounts.sqlite3"))
            monkeypatch.delenv("ACCOUNTS_SIGNUP", raising=False)
            registered = client.post("/api/auth/register", json={"email": "pdf@example.com", "password": PASSWORD})
            assert registered.status_code == 201, registered.text
            auth = {"Authorization": f"Bearer {registered.json()['token']}"}
    payload = pdf_payload()

    async def exercise():
        gate = _HeldPdfReads(monkeypatch)
        async with async_client() as client:
            first = asyncio.create_task(upload(client, payload, auth=auth, form=form))
            try:
                await asyncio.wait_for(gate.entered.get(), STEP)
                peer = await asyncio.wait_for(upload(client, payload, auth=auth, form=form), STEP)
                assert outcome(peer) == (429, code)
                if limit == "host":
                    run = await asyncio.wait_for(
                        client.post("/api/runs", headers=CODE, json={"topic": "Competing offline run"}), STEP,
                    )
                    assert outcome(run) == (429, code)
                assert gate.entered.empty()
                model.assert_not_called()
            finally:
                gate.release.set()
                completed = await asyncio.wait_for(first, STEP)
            assert completed.status_code == 200, completed.text

    asyncio.run(exercise())
    assert open_pdf.call_count == model.call_count == 1
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0


@pytest.mark.parametrize("phase", ["queued", "reading"])
def test_a_burst_of_uploads_cannot_queue_more_pdf_work_while_both_slots_are_held(
    paid_api, pdf_payload, model, open_pdf, monkeypatch, phase,
):
    client, _, _ = paid_api
    monkeypatch.setattr(runs, "MAX_CONCURRENT", 2)
    payload = pdf_payload()

    async def exercise():
        gate = _HeldPaperDispatch(monkeypatch) if phase == "queued" else _HeldPdfReads(monkeypatch)
        requests = []
        peers = overflow = None
        async with async_client() as client:
            try:
                # Establish both admitted jobs before launching the burst.
                for _ in range(2):
                    requests.append(asyncio.create_task(upload(client, payload)))
                    await asyncio.wait_for(gate.entered.get(), STEP)
                peers = asyncio.gather(*(upload(client, payload) for _ in range(6)))
                overflow = asyncio.create_task(gate.entered.get())
                done, _ = await asyncio.wait({peers, overflow}, timeout=STEP,
                                             return_when=asyncio.FIRST_COMPLETED)
                assert overflow not in done, f"a third PDF job reached {phase} while both slots were held"
                assert peers in done, "overflow uploads must settle while the two PDF jobs are held"
                assert all(status == 429 and code in {"upload_capacity", "concurrency_limit"}
                           for status, code in map(outcome, peers.result()))
                assert len(raw_paths()) == 2, "only the admitted uploads may retain raw files"
                model.assert_not_called()
            finally:
                gate.release.set()
                accepted = await asyncio.wait_for(asyncio.gather(*requests), STEP)
                if overflow is not None:
                    overflow.cancel()
                    await asyncio.gather(overflow, return_exceptions=True)
                if peers is not None:
                    await asyncio.wait_for(peers, STEP)
            assert [response.status_code for response in accepted] == [200, 200]

    asyncio.run(exercise())
    assert open_pdf.call_count == model.call_count == 2
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0


def test_two_preflights_can_read_before_competing_for_the_last_run(paid_api, pdf_payload, model, open_pdf, monkeypatch):
    client, _, _ = paid_api
    monkeypatch.setattr(runs, "MAX_CONCURRENT", 3)
    monkeypatch.setattr(runs, "DAILY_CAP", 1)
    before = used(client.get("/api/quota", headers=CODE))
    payload = pdf_payload()

    async def exercise():
        gate = _HeldPdfReads(monkeypatch)
        requests = []
        competing_entry = None
        async with async_client() as client:
            try:
                requests.append(asyncio.create_task(upload(client, payload)))
                await asyncio.wait_for(gate.entered.get(), STEP)
                requests.append(asyncio.create_task(upload(client, payload)))
                competing_entry = asyncio.create_task(gate.entered.get())
                # An early HTTP refusal is an observation, not a hung test.
                done, _ = await asyncio.wait(
                    {requests[-1], competing_entry}, timeout=STEP, return_when=asyncio.FIRST_COMPLETED,
                )
                assert done, "the second upload neither started reading nor returned a response"
                both_reading = competing_entry in done
                used_during_reads = used(await client.get("/api/quota", headers=CODE))
                model.assert_not_called()
                if both_reading:
                    # Finish both native reads before either can leave the
                    # extractor and compete for the last paid admission.
                    gate.read_complete = threading.Barrier(2)
            finally:
                if competing_entry is not None:
                    competing_entry.cancel()
                    await asyncio.gather(competing_entry, return_exceptions=True)
                gate.release.set()
                replies = await asyncio.wait_for(asyncio.gather(*requests), STEP)
        return replies, used_during_reads, both_reading

    replies, used_during_reads, both_reading = asyncio.run(exercise())
    assert sorted(map(outcome, replies)) == [(200, None), (429, "daily_quota_exceeded")]
    assert used(client.get("/api/quota", headers=CODE)) - before == model.call_count == 1
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0
    assert (used_during_reads - before, both_reading, open_pdf.call_count) == (0, True, 2)


@pytest.mark.parametrize("phase", ["queued", "pdf_read", "model"])
def test_cancelling_upload_keeps_the_worker_ownership_until_its_stage_exits(
    paid_api, pdf_payload, model, open_pdf, monkeypatch, phase,
):
    client, _, _ = paid_api
    monkeypatch.setattr(runs, "MAX_CONCURRENT", 1)
    payload = pdf_payload()
    before = used(client.get("/api/quota", headers=CODE))

    async def exercise(stage_patch):
        gate = _HeldPaperDispatch(stage_patch) if phase == "queued" else _HeldStep()
        if phase == "pdf_read":
            page_text = extractor._page_text

            def blocked_page(text_page):
                gate.block()
                return page_text(text_page)

            stage_patch.setattr(extractor, "_page_text", blocked_page)
        elif phase == "model":
            def blocked_model(*_args, **_kwargs):
                gate.block()
                return fields()

            stage_patch.setattr(model, "side_effect", blocked_model)
        async with async_client() as client:
            waiter = asyncio.create_task(upload(client, payload))
            try:
                await asyncio.wait_for(gate.entered.get(), STEP)
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(waiter, STEP)
                if phase != "queued":
                    assert len(raw_paths()) == 1, "an active worker still owns its file"
                    peer = await asyncio.wait_for(upload(client, payload), STEP)
                    assert peer.status_code == 429, peer.text
                    assert peer.headers.get("X-Error-Code") in {"upload_capacity", "concurrency_limit"}
                    assert len(raw_paths()) == 1
                used_before_exit = used(await client.get("/api/quota", headers=CODE))
            finally:
                gate.release.set()
                # Drain the existing shielded jobs before checking disk and quota.
                await asyncio.wait_for(asyncio.gather(*main._paper_jobs, return_exceptions=True), STEP)
                await asyncio.gather(waiter, return_exceptions=True)
        return used_before_exit

    with monkeypatch.context() as stage_patch:
        used_before_exit = asyncio.run(exercise(stage_patch))
    used_after_exit = used(client.get("/api/quota", headers=CODE))
    worker_model_calls = model.call_count
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0
    assert open_pdf.call_count == int(phase != "queued")
    assert upload(client, payload).status_code == 200, "a fresh upload must fit once the worker exits"
    expected = int(phase == "model")
    assert (used_before_exit - before, used_after_exit - before, worker_model_calls) == (expected,) * 3


@pytest.mark.parametrize(("named", "expected"), [
    ("as they are", "10^-8 mbar, 5 × 5 mm"),
    ("<0002>", "10^(?8) mbar, 5 � 5 mm"),
], ids=["readable-sign", "unreadable-sign"])
def test_pdf_upload_preserves_exponents_in_the_actual_model_input(paid_api, model, open_pdf, tmp_path, named, expected):
    client, _, _ = paid_api
    pdf = _typeset(_GROWN_AT, named=named, path=tmp_path / "exponent.pdf")
    response = upload(client, pdf.read_bytes())
    assert response.status_code == 200, response.text
    model.assert_called_once()
    open_pdf.assert_called_once()
    prompt = model.call_args.args[0]
    delivered = json.loads(prompt.split("paper payload:\n", 1)[1])["paper_text"]
    assert expected in delivered


def test_preflight_crossing_midnight_charges_the_new_utc_window(paid_api, pdf_payload, model, monkeypatch):
    client, _, _ = paid_api

    class Clock(datetime):
        current = datetime(2030, 1, 1, 23, 59, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(runs, "datetime", Clock)
    monkeypatch.setattr(runs, "DAILY_CAP", 2)
    assert client.post("/api/runs", headers=CODE, json={"topic": "Yesterday's offline run"}).status_code == 202
    assert used(client.get("/api/quota", headers=CODE)) == 1
    read_page = extractor._page_text

    def cross_midnight(page):
        result = read_page(page)
        Clock.current = datetime(2030, 1, 2, 0, 0, tzinfo=UTC)
        return result

    monkeypatch.setattr(extractor, "_page_text", cross_midnight)
    assert upload(client, pdf_payload()).status_code == 200
    quota = client.get("/api/quota", headers=CODE).json()
    assert (quota["used"], quota["remaining"], quota["resets_at"][:10]) == (1, 1, "2030-01-03")
    model.assert_called_once()


@pytest.mark.parametrize("failure", [extractor.PDFNoText, extractor.PDFPasswordRequired])
def test_a_read_error_raised_by_the_model_is_still_a_paid_generic_failure(paid_api, pdf_payload, model, failure):
    client, _, _ = paid_api
    model.side_effect = failure("offline model-stage error")
    assert outcome(upload(client, pdf_payload())) == (422, "paper_extraction_failed")
    assert used(client.get("/api/quota", headers=CODE)) == 1
    model.assert_called_once()
    assert not raw_paths()


def test_executor_submission_failure_releases_preflight_and_removes_raw_pdf(paid_api, pdf_payload, model, open_pdf, monkeypatch):
    client, _, _ = paid_api
    payload = pdf_payload()
    to_thread = asyncio.to_thread

    async def fail_submission(fn, *args, **kwargs):
        if asyncio.current_task() in main._paper_jobs:
            raise RuntimeError("offline executor shutdown")
        return await to_thread(fn, *args, **kwargs)

    before = used(client.get("/api/quota", headers=CODE))
    with monkeypatch.context() as fault:
        fault.setattr(asyncio, "to_thread", fail_submission)
        for _ in range(3):
            assert outcome(upload(client, payload)) == (500, "paper_storage_failed")
            assert not raw_paths()
    assert used(client.get("/api/quota", headers=CODE)) == before
    assert client.get("/health").json()["active_paid_operations"] == 0
    open_pdf.assert_not_called()
    model.assert_not_called()
    assert upload(client, payload).status_code == 200


def test_thread_records_a_pdf_refusal_even_after_the_http_waiter_cancels(
    paid_api, pdf_payload, model, open_pdf, monkeypatch,
):
    client, _, _ = paid_api
    auth = headers()
    payload = pdf_payload("encrypted")
    before = used(client.get("/api/quota", headers=CODE))

    async def exercise():
        gate = _HeldPdfReads(monkeypatch)
        async with async_client() as client:
            waiter = asyncio.create_task(upload(client, payload, auth=auth))
            try:
                await asyncio.wait_for(gate.entered.get(), STEP)
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
            finally:
                gate.release.set()
                await asyncio.wait_for(asyncio.gather(*main._paper_jobs, return_exceptions=True), STEP)
                await asyncio.gather(waiter, return_exceptions=True)

    asyncio.run(exercise())
    result = client.get("/api/receipts", headers=auth).json()
    assert (result["state"], result["status_code"]) == ("failed", 422)
    replay = upload(client, payload, auth=auth)
    assert outcome(replay) == (422, "pdf_encrypted")
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json() == result["response"]
    assert used(client.get("/api/quota", headers=CODE)) == before
    open_pdf.assert_called_once()
    model.assert_not_called()
    assert not raw_paths()


def test_preflight_queue_full_receipt_replays_identical_429_after_capacity_recovers(
    paid_api, pdf_payload, model, open_pdf, monkeypatch,
):
    client, _, _ = paid_api
    auth = headers()
    payload = pdf_payload()
    before = used(client.get("/api/quota", headers=CODE))

    async def exercise():
        gate = _HeldPaperDispatch(monkeypatch)
        held = []
        async with async_client() as ac:
            try:
                for _ in range(2):
                    held.append(asyncio.create_task(upload(ac, payload)))
                    await asyncio.wait_for(gate.entered.get(), STEP)
                # Both multipart upload slots are already released; only the two
                # background preflight slots are occupied (MAX_CONCURRENT is 5).
                first = await asyncio.wait_for(upload(ac, payload, auth=auth), STEP)
                assert outcome(first) == (429, "upload_capacity")
                assert "PDF preparation capacity is full" in first.json()["detail"]
                assert len(raw_paths()) == 2
                model.assert_not_called()
            finally:
                gate.release.set()
                accepted = await asyncio.wait_for(asyncio.gather(*held), STEP)
            assert [response.status_code for response in accepted] == [200, 200]
            return first

    first = asyncio.run(exercise())
    assert open_pdf.call_count == 2
    assert model.call_count == 2
    assert used(client.get("/api/quota", headers=CODE)) - before == 2
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0

    replay = upload(client, payload, auth=auth)
    assert outcome(replay) == (429, "upload_capacity")
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json() == first.json()
    receipt = client.get("/api/receipts", headers=auth).json()
    assert (receipt["state"], receipt["status_code"]) == ("failed", 429)
    assert receipt["response"] == first.json()
    assert outcome(upload(client, pdf_payload("no_text"), auth=auth)) == (409, "receipt_conflict")
    assert open_pdf.call_count == 2
    assert model.call_count == 2
    assert used(client.get("/api/quota", headers=CODE)) - before == 2
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0
    assert upload(client, payload).status_code == 200
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0


def _reading_takes(monkeypatch, seconds):
    """Report this much processor time for every reading, whatever it really took."""
    read = pdf_reader.read_in_process
    monkeypatch.setattr(pdf_reader, "read_in_process", lambda path: {**read(path), "seconds": seconds})


@pytest.mark.parametrize(("kind", "quick"), [
    ("no_text", (422, "pdf_no_text")),
    ("encrypted", (422, "pdf_encrypted")),
    ("damaged", (422, "paper_extraction_failed")),
])
@pytest.mark.parametrize("over", [False, True], ids=["at-the-limit", "over-the-limit"])
def test_a_pdf_without_text_is_free_only_when_reading_it_was_quick(
    paid_api, pdf_payload, model, monkeypatch, kind, quick, over,
):
    client, _, _ = paid_api
    _reading_takes(monkeypatch, main._FREE_READ_SECONDS + (0.01 if over else 0))
    auth, payload = headers(), pdf_payload(kind)
    first = upload(client, payload, auth=auth)
    assert outcome(first) == ((422, "paper_extraction_failed") if over else quick)
    assert ("did not use" in first.json()["detail"]) == (not over and kind != "damaged")
    assert used(client.get("/api/quota", headers=CODE)) == int(over)

    # The same request again gets the same answer and is not counted again.
    assert outcome(upload(client, payload, auth=auth)) == outcome(first)
    assert used(client.get("/api/quota", headers=CODE)) == int(over)
    model.assert_not_called()
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0


def test_a_readable_pdf_is_counted_once_however_long_reading_took(paid_api, pdf_payload, model, monkeypatch):
    client, _, _ = paid_api
    _reading_takes(monkeypatch, main._FREE_READ_SECONDS + 5)
    assert upload(client, pdf_payload()).status_code == 200
    assert used(client.get("/api/quota", headers=CODE)) == model.call_count == 1


@pytest.mark.parametrize("kind", ["readable", "no_text"])
@pytest.mark.parametrize("over", [False, True], ids=["quick", "over-the-limit"])
def test_a_reading_whose_sender_left_is_counted_only_when_it_was_not_quick(
    paid_api, pdf_payload, model, monkeypatch, kind, over,
):
    client, _, _ = paid_api
    _reading_takes(monkeypatch, main._FREE_READ_SECONDS + (1 if over else 0))
    payload = pdf_payload(kind)

    async def exercise():
        gate = _HeldPdfReads(monkeypatch)
        async with async_client() as ac:
            waiter = asyncio.create_task(upload(ac, payload))
            try:
                await asyncio.wait_for(gate.entered.get(), STEP)
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
            finally:
                gate.release.set()
                await asyncio.wait_for(asyncio.gather(*main._paper_jobs, return_exceptions=True), STEP)
                await asyncio.gather(waiter, return_exceptions=True)

    asyncio.run(exercise())
    assert used(client.get("/api/quota", headers=CODE)) == int(over)
    model.assert_not_called()
    assert not raw_paths()
    assert client.get("/health").json()["active_paid_operations"] == 0
