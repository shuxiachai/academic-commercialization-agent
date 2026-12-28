"""An uploaded PDF is read in a process of its own, for a limited time."""

import os
import re
import subprocess
import sys
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from academic_agent import pdf_extractor, pdf_reader
from api import main, runs
from tests import test_pdf_extraction
from tests.scripted_waits import STEP
from tests.test_server_receipts import _READ_ONLY_POPEN, headers, paid_api  # noqa: F401 - fixture

pytestmark = pytest.mark.pdf_process
_pdf = test_pdf_extraction._pdf

#: Writes to the file it is given for as long as it runs.
_NEVER_DONE = """
    import sys, time
    while True:
        with open(sys.argv[1], "ab") as file:
            file.write(b".")
        time.sleep(0.02)
"""


def _run_instead(monkeypatch, script: str) -> None:
    monkeypatch.setattr(pdf_reader, "_COMMAND", (sys.executable, "-c", textwrap.dedent(script)))


def _still_grows(path: Path) -> bool:
    before = path.stat().st_size
    time.sleep(0.5)
    return path.stat().st_size > before


def test_the_text_and_its_coverage_are_those_of_the_parser():
    path = _pdf(["Première page: 10 µm, 电池", "Second page"])
    coverage: dict = {}
    text = pdf_extractor.extract_pdf_text(path, coverage=coverage)
    assert "Second page" in text
    result = pdf_reader.read_in_process(str(path))
    assert 0 <= result.pop("seconds") < main._FREE_READ_SECONDS
    assert result == {"text": text, "coverage": coverage}


def test_a_relative_path_is_read(monkeypatch):
    path = _pdf(["Some words"])
    monkeypatch.chdir(path.parent)
    assert "Some words" in pdf_reader.read_in_process(path.name)["text"]


def test_a_page_without_text_is_not_an_error():
    assert pdf_reader.read_in_process(str(_pdf([""])))["text"] == ""


def test_a_protected_file_is_told_apart(tmp_path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "locked.pdf"
    pdf = canvas.Canvas(str(path), encrypt="secret")
    pdf.drawString(60, 700, "Protected words")
    pdf.save()
    with pytest.raises(pdf_extractor.PDFPasswordRequired) as refused:
        pdf_extractor.read_paper_text(path)
    assert refused.value.seconds < main._FREE_READ_SECONDS


def test_a_damaged_file_can_not_be_read(tmp_path):
    path = tmp_path / "damaged.pdf"
    path.write_bytes(b"%PDF-1.4 and nothing else")
    with pytest.raises(pdf_extractor.PDFReadError, match="unreadable") as refused:
        pdf_extractor.read_paper_text(path)
    assert refused.value.seconds < main._FREE_READ_SECONDS


@pytest.mark.parametrize("script", ["import os; os._exit(1)", "print('{\"text\": \"cut of')"])
def test_a_process_that_ends_without_an_answer_is_an_unreadable_file(monkeypatch, tmp_path, script):
    _run_instead(monkeypatch, script)
    # How long it had worked isn't known, so it is not taken for a quick one.
    assert pdf_reader.read_in_process(str(tmp_path / "any.pdf")) == {
        "error": "unreadable", "seconds": pdf_reader.READ_SECONDS}


def test_the_process_is_ended_when_the_time_is_up(monkeypatch, tmp_path):
    seen = tmp_path / "seen"
    _run_instead(monkeypatch, _NEVER_DONE)
    monkeypatch.setattr(pdf_reader, "READ_SECONDS", 3.0)
    started = time.monotonic()
    assert pdf_reader.read_in_process(str(seen)) == {"error": "timeout", "seconds": 3.0}
    assert time.monotonic() - started < STEP
    assert seen.stat().st_size
    assert not _still_grows(seen)


def test_the_process_ends_itself_when_nobody_waits_for_it(tmp_path):
    """As when the server was stopped in the middle of a reading."""
    script = """
        import sys, time
        from academic_agent import pdf_reader

        pdf_reader.READ_SECONDS, pdf_reader._GRACE_SECONDS = 0.2, 0.2
        pdf_reader.read = lambda _path: time.sleep(600)
        pdf_reader.main(sys.argv[1])
    """
    # The caller's own wait is far longer, so only the process can end this.
    ended = subprocess.run([sys.executable, "-c", textwrap.dedent(script), "any.pdf"], timeout=STEP * 2,
                           env={**os.environ, "PYTHONPATH": str(Path(pdf_reader.__file__).parents[1])}, check=False)
    assert ended.returncode == 3


def test_the_process_gets_no_key(monkeypatch, tmp_path):
    seen = tmp_path / "seen"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "a-key-of-the-server")
    monkeypatch.setenv("ACCESS_CODE", "a-code-of-the-server")
    _run_instead(monkeypatch, "import os, sys; open(sys.argv[1], 'w').write(' '.join(os.environ).upper())")
    pdf_reader.read_in_process(str(seen))
    names = set(seen.read_text().split())
    assert "PYTHONPATH" in names
    assert not names & {"DEEPSEEK_API_KEY", "ACCESS_CODE"}


def test_two_files_are_read_at_the_same_time():
    paths = [_pdf([f"Words of file {i}"]) for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(pdf_reader.read_in_process, map(str, paths)))
    assert [f"Words of file {i}" in result["text"] for i, result in enumerate(results)] == [True, True]


@pytest.fixture
def client(paid_api, monkeypatch):  # noqa: F811
    """The offline API. Its stand-in for Popen would also replace the reader's process."""
    monkeypatch.setattr(subprocess, "Popen", _READ_ONLY_POPEN)
    fields = test_pdf_extraction.ContributionAssemblyTests._LLM_FIELDS
    with patch.object(pdf_extractor, "_call_llm_json", side_effect=lambda *_, **__: dict(fields)) as model:
        yield paid_api[0], model


def _upload(api, path: Path):
    return api.post("/api/papers", headers=headers(), files={"file": ("p.pdf", path.read_bytes(), "application/pdf")})


def test_an_upload_is_read_in_the_process(client):
    api, model = client
    response = _upload(api, _pdf(["A readable page"]))
    assert response.status_code == 200, response.text
    assert response.json()["input_coverage"]["included_pages"] == [1]
    assert "A readable page" in model.call_args.args[0]


def test_an_upload_whose_reading_takes_too_long_is_refused_and_counted_once(client, monkeypatch, tmp_path):
    api, model = client
    _run_instead(monkeypatch, "import time; time.sleep(600)")
    monkeypatch.setattr(pdf_reader, "READ_SECONDS", 0.5)
    monkeypatch.setattr(main, "_FREE_READ_SECONDS", 0.4)
    response = _upload(api, _pdf(["A readable page"]))
    assert (response.status_code, response.headers["X-Error-Code"]) == (422, "paper_extraction_failed")
    assert not re.search("timeout|process", response.text)
    assert model.call_count == 0
    assert sum(runs._daily_counts.values()) == 1
    assert runs.active_paid_operation_count() == 0
    assert not list((tmp_path / "_papers").rglob("*.pdf"))
