"""The served shared contents module gives run reports linkable sections (#690)."""

from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

from api.main import app


_SCRIPT = Path(__file__).with_name("js") / "report_contents_contract.mjs"


@pytest.mark.parametrize(
    "scenario",
    ["prefix", "no_headings", "chinese", "open", "root", "marking", "jump", "no_observer"],
)
def test_shared_contents_contract(scenario):
    """Each branch protects a visible or lifecycle boundary of the run contents."""
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing seam"
    served = TestClient(app).get("/static/js/contents.js")
    assert served.status_code == 200
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "contents.js").write_text(served.text, encoding="utf-8")
        result = subprocess.run(
            [node, str(_SCRIPT), str(work), scenario],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {scenario}" in result.stdout
