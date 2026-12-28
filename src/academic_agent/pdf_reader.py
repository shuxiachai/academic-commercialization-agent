"""Read the text of one PDF in a process of its own, for a limited time.

PDFium works in native code, which a thread can't stop. A process can be
ended. It also ends itself, so that none is left when the server that started
it is gone.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

#: The whole file, by the clock.
READ_SECONDS = 20.0
#: The process ends itself this much later, if nothing has ended it yet.
_GRACE_SECONDS = 2.0
_COMMAND = (sys.executable, "-m", "academic_agent.pdf_reader")
#: What Python and its temporary files need. The process gets no other
#: setting of the server: no keys and no passwords.
_ENVIRONMENT = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")


def read(pdf_path: str) -> dict:
    """The text with its coverage, or an error, and the processor time it took."""
    from pypdfium2 import PdfiumError
    from pypdfium2.raw import FPDF_ERR_PASSWORD

    from academic_agent.pdf_extractor import extract_pdf_text

    started = time.thread_time()
    coverage: dict = {}
    try:
        result = {"text": extract_pdf_text(pdf_path, coverage=coverage), "coverage": coverage}
    except Exception as exc:  # noqa: BLE001 - any other parser error means the same to the caller
        locked = isinstance(exc, PdfiumError) and exc.err_code == FPDF_ERR_PASSWORD
        result = {"error": "password" if locked else "unreadable"}
    return {**result, "seconds": time.thread_time() - started}


def read_in_process(pdf_path: str) -> dict:
    """``read()`` in a process that is over when this returns."""
    env = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONUTF8="1")
    # A file, not a pipe: nobody reads while the process is waited for.
    with tempfile.TemporaryFile() as out:
        try:
            subprocess.run(
                [*_COMMAND, os.path.abspath(pdf_path)], stdin=subprocess.DEVNULL, stdout=out,
                stderr=subprocess.DEVNULL, env=env, timeout=READ_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired:
            return {"error": "timeout", "seconds": READ_SECONDS}
        out.seek(0)
        try:
            return json.loads(out.read())
        except ValueError:
            # The process ended before it could answer. How long it had worked isn't known.
            return {"error": "unreadable", "seconds": READ_SECONDS}


def main(pdf_path: str) -> None:
    watchdog = threading.Timer(READ_SECONDS + _GRACE_SECONDS, os._exit, (3,))
    watchdog.daemon = True
    watchdog.start()
    sys.stdout.buffer.write(json.dumps(read(pdf_path)).encode())


if __name__ == "__main__":
    main(sys.argv[1])
