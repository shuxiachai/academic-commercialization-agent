"""Checks that the Simplified Chinese interface uses one term for each concept."""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

_REPO = Path(__file__).resolve().parent.parent
_JS = _REPO / "web" / "static" / "js"

_TABLES: dict[str, tuple[str, ...]] = {
    "i18n.js": ("const STRINGS = {",),
    "byok_fields.js": ("const STRINGS = {",),
    "samples_i18n.js": ("const STRINGS = {",),
    "run.js": (
        "const AUXILIARY_STRINGS = {",
        "const HEADER_STRINGS = {",
        "const STATE_LABELS = {",
        "const PLAN_STRINGS = {",
        "const STAGE_SHORT_LABELS = {",
        "const FAILURE_STRINGS = {",
    ),
}

_FORBIDDEN = ("LLM API", "专利强度", "题目")
# String keys allowed to keep "密钥" because they refer to encryption itself.
ALLOWED_KEY_WORD: dict[str, str] = {}

_PARSE_MJS = textwrap.dedent("""
    import { readFileSync } from "node:fs";
    const [path, ...markers] = process.argv.slice(2);
    const src = readFileSync(path, "utf-8");
    const found = src.match(/"Simplified Chinese"\\s*:\\s*\\{/g) ?? [];
    if (found.length !== markers.length) {
        throw new Error(`${path}: found ${found.length} Simplified Chinese tables, expected ${markers.length}`);
    }
    const tables = {};
    for (const marker of markers) {
        const start = src.indexOf(marker);
        if (start === -1) throw new Error(`${path}: missing ${marker}`);
        const end = src.indexOf("\\n};", start);
        if (end === -1) throw new Error(`${path}: unterminated ${marker}`);
        const literal = src.slice(start + marker.length - 1, end + 2);
        const table = new Function(`return ${literal}`)();
        const name = marker.slice("const ".length, marker.indexOf(" ="));
        tables[name] = table["Simplified Chinese"] ?? null;
    }
    console.log(JSON.stringify(tables));
""")


def _node() -> str | None:
    return shutil.which("node")


def _load_chinese_strings() -> dict[str, dict[str, dict[str, str]]]:
    loaded: dict[str, dict[str, dict[str, str]]] = {}
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        parser = work / "parse.mjs"
        parser.write_text(_PARSE_MJS, encoding="utf-8")
        for filename, markers in _TABLES.items():
            result = subprocess.run(
                [_node(), str(parser), str(_JS / filename), *markers],
                capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work, check=False,
            )
            if result.returncode != 0:
                raise AssertionError(f"{filename}: {result.stderr[:400]}")
            loaded[filename] = json.loads(result.stdout)
    return loaded


@unittest.skipUnless(_node(), "node not installed")
class ChineseWordingTests(unittest.TestCase):
    """Fail if retired Chinese UI terms reappear in the four JS string files."""

    def test_chinese_strings_use_one_term_per_concept(self):
        loaded = _load_chinese_strings()
        seen_keys: set[str] = set()
        violations: list[str] = []

        for filename, tables in loaded.items():
            self.assertEqual(set(tables), {m.removeprefix("const ").split(" =", 1)[0] for m in _TABLES[filename]})
            for table_name, entries in tables.items():
                self.assertIsInstance(entries, dict, f"{filename}:{table_name}")
                self.assertTrue(entries, f"empty Simplified Chinese table: {filename}:{table_name}")
                for key, value in entries.items():
                    self.assertIsInstance(value, str, f"{filename}:{table_name}.{key}")
                    seen_keys.add(key)
                    for term in _FORBIDDEN:
                        if term in value:
                            violations.append(f"{filename}:{table_name}.{key} contains {term!r}: {value}")
                    if "密钥" in value and key not in ALLOWED_KEY_WORD:
                        violations.append(f"{filename}:{table_name}.{key} contains '密钥': {value}")

        stale = sorted(set(ALLOWED_KEY_WORD) - seen_keys)
        self.assertFalse(stale, f"ALLOWED_KEY_WORD names missing keys: {stale}")
        self.assertFalse(violations, "\n".join(violations))
