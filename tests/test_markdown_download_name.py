"""Offline contract tests for topic-named Markdown report downloads (#496)."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
_RUN_JS = _REPO / "web" / "static" / "js" / "run.js"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MarkdownDownloadNameTests(unittest.TestCase):
    def _name(self, topic, run_id: str) -> str:
        script = (
            f"import {{ markdownDownloadName }} from {json.dumps(_RUN_JS.as_uri())};"
            f"console.log(JSON.stringify(markdownDownloadName({json.dumps(topic)}, {json.dumps(run_id)})));"
        )
        result = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-e", script],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_english_and_chinese_topics_keep_legible_names_and_run_id(self):
        self.assertEqual(
            self._name("Perovskite-silicon tandem solar cells", "run-1"),
            "Perovskite-silicon-tandem-solar-cells-run-1.md",
        )
        self.assertEqual(
            self._name("特高压直流输电", "run-2"),
            "特高压直流输电-run-2.md",
        )
        # Repeated assessments of the same topic are distinguished by run ID.
        self.assertNotEqual(
            self._name("Solid-state batteries", "run-a"),
            self._name("Solid-state batteries", "run-b"),
        )

    def test_unsafe_characters_and_path_separators_are_sanitized(self):
        name = self._name('../etc/passwd: a*b?c<d>e|f\\g\n"quoted"', "run-3")
        self.assertEqual(name, "etc-passwd-a-b-c-d-e-f-g-quoted-run-3.md")
        for bad in ("/", "\\", ":", "*", "?", '"', "<", ">", "|"):
            self.assertNotIn(bad, name)

    def test_long_topic_is_cut_cleanly_and_absent_topic_falls_back_to_run_id(self):
        long_topic = (
            "Browser smoke fixture for evidence-constrained commercialization — "
            "用于工业预测性维护的量子传感器阵列商业化可行性评估"
        )
        self.assertEqual(
            self._name(long_topic, "run-4"),
            "Browser-smoke-fixture-for-evidence-constrained-run-4.md",
        )
        for empty in (None, "", "   ", "…", "///", "...", "---"):
            self.assertEqual(self._name(empty, "run-5"), "run-5.md")


if __name__ == "__main__":
    unittest.main()
