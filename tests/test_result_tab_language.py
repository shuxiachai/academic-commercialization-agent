"""A finished run keeps its open tab when the interface language changes (#589).

Switching the language redraws the run on screen. The redraw opened on the
first tab, so a reader on Sources was moved to the scorecard, though Sources
was still there. tests/js/result_tab_language_contract.mjs runs the shipped
language handler from app.js with the shipped result.js and i18n.js: Sources
and Report each stay selected and shown, in the new language; another run,
or the same run opened anew, opens on its own first tab; and a tab the run no
longer has falls back to the first. e2e/browser_smoke.py checks the same in
Chromium.
"""

import shutil
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "tests" / "js" / "result_tab_language_contract.mjs"


def test_a_change_of_language_keeps_the_runs_open_tab():
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing seam"
    result = subprocess.run([node, str(_SCRIPT), str(_ROOT)], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS result tab kept through a change of language" in result.stdout
