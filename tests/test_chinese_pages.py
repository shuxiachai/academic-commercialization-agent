"""Server-rendered Chinese pages (/zh and /zh/samples) and their script contract."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import access, crawlers, translated_page
from api.main import app

_REPO = Path(__file__).resolve().parent.parent
_WEB = _REPO / "web"
_JS = _WEB / "static" / "js"
_HOME_TITLE = "学术成果商业化评估"
_HOME_DESC = "六个 AI 智能体评估学术成果的商业化程度，生成带评分和可核对引用的报告。"
_SAMPLES_TITLE = "示例报告 · 学术成果商业化评估"
_SAMPLES_DESC = "无需账号或 API Key 即可阅读的完整评估。"
_VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
})
_TEXT_MARKERS = (
    ("data-i18n", "i18n"),
    ("data-samples-i18n", "samples"),
    ("data-byok-i18n", "byok"),
)
_ATTR_MARKERS = (
    ("data-i18n-placeholder", "placeholder"),
    ("data-i18n-aria-label", "aria-label"),
    ("data-i18n-title", "title"),
)

_EXPORT_TABLES_JS = r"""
import fs from "node:fs";
import vm from "node:vm";

const jsRoot = process.argv[1];
const loadTables = (filename) => {
  const source = fs.readFileSync(`${jsRoot}/${filename}`, "utf8")
    .replace(/^import .*;\r?\n/gm, "")
    .replace(/^export \{[^}]*\};\r?\n/gm, "")
    .replace(/^export /gm, "");
  const context = vm.createContext({
    document: { documentElement: { lang: "en", dataset: {} }, querySelector: () => null, querySelectorAll: () => [] },
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    language: () => "English",
    window: {},
  });
  vm.runInContext(source, context, { filename });
  return vm.runInContext("STRINGS", context);
};
process.stdout.write(JSON.stringify({
  i18n: loadTables("i18n.js"),
  samples: loadTables("samples_i18n.js"),
  byok: loadTables("byok_fields.js"),
}));
"""

_PATH_LANGUAGE_JS = r"""
import fs from "node:fs";
import vm from "node:vm";

const input = JSON.parse(process.argv[1]);
const source = fs.readFileSync(process.argv[2], "utf8").replace(/^export /gm, "");
const writes = [];
const disk = new Map(input.stored === undefined ? [] : [["ui-language", input.stored]]);
const html = { lang: "en", dataset: {} };
const context = vm.createContext({
  localStorage: {
    getItem: (key) => (disk.has(key) ? disk.get(key) : null),
    setItem: (key, value) => { writes.push([key, String(value)]); disk.set(key, String(value)); },
  },
  document: { documentElement: html, querySelectorAll: () => [] },
  window: {
    navigator: { languages: input.languages ?? ["en-US"], language: (input.languages ?? ["en-US"])[0] },
    location: { pathname: input.pathname },
  },
});
vm.runInContext(source, context, { filename: "i18n.js" });
context.apply();
process.stdout.write(JSON.stringify({
  language: vm.runInContext("language()", context),
  lang: html.lang,
  writes,
}));
"""

_SWITCH_ENGLISH_JS = r"""
import fs from "node:fs";
import vm from "node:vm";

const [file, pathname, search, hash] = process.argv.slice(1);
const store = new Map();
const assigned = [];
const listeners = new Map();
class El {
  constructor(id = "") {
    Object.assign(this, {
      id, value: "", disabled: false, hidden: false, dataset: {}, style: {},
      children: [], textContent: "", title: "", placeholder: "", attributes: {},
    });
  }
  addEventListener(type, fn) {
    const arr = listeners.get(this.id + ":" + type) ?? [];
    arr.push(fn);
    listeners.set(this.id + ":" + type, arr);
  }
  setAttribute(name, val) { this.attributes[name] = String(val); }
  removeAttribute(name) { delete this.attributes[name]; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  focus() {}
}
const els = new Map();
const get = (sel) => { if (!els.has(sel)) els.set(sel, new El(sel)); return els.get(sel); };
const document = {
  title: "", hidden: false, documentElement: { dataset: {}, lang: "" },
  querySelector: get, querySelectorAll: () => [], createElement: () => new El(),
  addEventListener: () => {},
};
globalThis.document = document;
globalThis.localStorage = {
  getItem: (k) => store.get(k) ?? null,
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};
globalThis.sessionStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
const location = {
  pathname, search, hash,
  assign: (url) => assigned.push(url),
  reload: () => {}, replace: () => {},
};
globalThis.window = {
  navigator: { languages: ["en-US"], language: "en-US" },
  location,
  matchMedia: () => ({ matches: false, addEventListener: () => {} }),
  addEventListener: () => {},
  scrollY: 0, scrollTo: () => {}, scrollBy: () => {},
};
globalThis.location = location;
globalThis.history = { state: null, scrollRestoration: "auto", pushState: () => {}, replaceState: () => {} };

const i18n = await import("./i18n.js");
const samplesI18n = await import("./samples_i18n.js");
const { keptFormLink } = await import("./form_link.js");
const source = fs.readFileSync(file, "utf8").replace(/^import (?:[\s\S]*?from )?"[^"]+";\r?\n/gm, "");
const never = () => new Promise(() => {});
const stub = (overrides = {}) => new Proxy(overrides, { get: (t, p) => (p in t ? t[p] : () => "") });
const ctx = vm.createContext({
  api: stub({ accessCheck: never, health: never, getSessionToken: () => null, getAccessCode: () => null, getByok: () => null }),
  runView: stub(), compareView: stub(), sidebar: stub({ refresh: () => Promise.resolve([]) }),
  result: stub({ createTitleToggleTracker: () => ({ bind: () => ({ refresh() {}, reset() {} }) }) }),
  i18n, applySamples: samplesI18n.applySamples, st: samplesI18n.st,
  attachCitations: () => {}, citationIndex: () => new Map(), decisionBrief: () => null,
  decisionVerdict: () => null, passageIn: () => 0, renderDecisionBrief: () => new El(),
  renderDecisionVerdict: () => new El(), renderMarkdown: (m) => m, renderScorecard: () => new El(),
  sampleFacts: () => ({}), samplesInOrder: (s) => s, sampleTitle: (s) => s.title ?? s.slug,
  contentsFor: () => null, findPassage: () => null, passageAt: () => null, watchHeadings: () => null,
  sourceExport: () => null,
  keptFormLink, needsScopeWarning: () => false, markTopicLanguage: () => {}, modelKind: () => "",
  createPaidReceipts: () => stub({ pending: () => [], state: () => ({ active: false }) }),
  showToast: () => {}, createLimitTracker: () => stub({ over: () => false }),
  document, window: globalThis.window, localStorage: globalThis.localStorage,
  sessionStorage: globalThis.sessionStorage, location, history: globalThis.history,
  Event, URLSearchParams, URL: { createObjectURL: () => "", revokeObjectURL: () => {} },
  fetch: never, AbortController, setTimeout: () => 1, clearTimeout: () => {},
  setInterval: () => 1, clearInterval: () => {}, confirm: () => true,
  console,
});
vm.runInContext(`(async () => {\n${source}\n})();`, ctx, { filename: file });
const select = get("#ui-lang");
const initial = { language: i18n.language(), value: select.value };
select.value = "English";
for (const fn of listeners.get("#ui-lang:change") ?? []) fn();
process.stdout.write(JSON.stringify({ initial, stored: store.get("ui-language") ?? null, assigned }));
"""


def _node(*args: str, cwd: Path | None = None) -> dict:
    node = shutil.which("node")
    assert node, "Node is required to verify JS string tables and behavior"
    result = subprocess.run(
        [node, *args], capture_output=True, text=True, encoding="utf-8",
        cwd=cwd or _REPO, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return json.loads(result.stdout)


def _node_tables() -> dict[str, dict[str, dict[str, str]]]:
    return _node("--input-type=module", "-e", _EXPORT_TABLES_JS, _JS.as_posix())


class _PageInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.html_attrs: dict[str, str | None] = {}
        self.titles: list[str] = []
        self.meta: dict[str, list[str]] = {}
        self.canonical: list[str | None] = []
        self.alternates: list[tuple[str | None, str | None]] = []
        self.links: list[tuple[str | None, dict[str, str | None]]] = []
        self.selected_lang_options: list[tuple[str, str | None]] = []
        self.marked_text: list[tuple[str, str, str]] = []
        self.marked_attrs: list[tuple[str, str, str | None]] = []
        self._in_title = False
        self._select_id: str | None = None
        self._stack: list[tuple[str, str, str, list[str]] | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "html":
            self.html_attrs = attr_map
        elif tag == "title":
            self._in_title = True
            self.titles.append("")
        elif tag == "meta":
            key = attr_map.get("property") or attr_map.get("name")
            if key and attr_map.get("content") is not None:
                self.meta.setdefault(key, []).append(attr_map["content"])
        elif tag == "link":
            rels = (attr_map.get("rel") or "").lower().split()
            if "canonical" in rels:
                self.canonical.append(attr_map.get("href"))
            if "alternate" in rels and "hreflang" in attr_map:
                self.alternates.append((attr_map.get("hreflang"), attr_map.get("href")))
        elif tag == "a":
            self.links.append((attr_map.get("href"), attr_map))
        elif tag == "select":
            self._select_id = attr_map.get("id")
        elif tag == "option" and self._select_id in ("landing-lang", "ui-lang") and "selected" in attr_map:
            self.selected_lang_options.append((self._select_id, attr_map.get("value")))
        for marker, target in _ATTR_MARKERS:
            if marker in attr_map and attr_map[marker]:
                self.marked_attrs.append((marker, attr_map[marker], attr_map.get(target)))
        if tag in _VOID_ELEMENTS:
            return
        entry = None
        for marker, table in _TEXT_MARKERS:
            if marker in attr_map and attr_map[marker]:
                entry = (table, attr_map[marker], tag, [])
                break
        self._stack.append(entry)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "select":
            self._select_id = None
        if not self._stack:
            return
        entry = self._stack.pop()
        if entry is not None:
            table, key, _open_tag, parts = entry
            self.marked_text.append((table, key, "".join(parts)))

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.titles[-1] += data
        if self._stack and self._stack[-1] is not None:
            self._stack[-1][3].append(data)


def _inspect(html_text: str) -> _PageInspector:
    parser = _PageInspector()
    parser.feed(html_text)
    parser.close()
    return parser


class ChinesePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.node_tables = _node_tables()

    def setUp(self) -> None:
        self._code = patch.object(access, "ACCESS_CODE", "secret123")
        self._code.start()
        self.addCleanup(self._code.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.origin = crawlers.origin_of((_WEB / "index.html").read_text(encoding="utf-8"))

    def test_server_string_tables_match_exported_js_modules(self) -> None:
        server_tables = translated_page.chinese_tables()
        for name in ("i18n", "samples", "byok"):
            with self.subTest(module=name):
                self.assertEqual(server_tables[name], self.node_tables[name]["Simplified Chinese"])

    def test_zh_pages_serve_chinese_heads_canonical_and_selected_language(self) -> None:
        cases = (
            ("/zh", _HOME_TITLE, _HOME_DESC, [("landing-lang", "Simplified Chinese"), ("ui-lang", "Simplified Chinese")]),
            ("/zh/samples", _SAMPLES_TITLE, _SAMPLES_DESC, [("ui-lang", "Simplified Chinese")]),
        )
        for path, expected_title, expected_desc, expected_selects in cases:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.headers.get("x-robots-tag"))
                self.assertEqual(response.headers.get("cache-control"), "no-cache")
                parsed = _inspect(response.text)
                self.assertEqual(parsed.html_attrs.get("lang"), "zh-CN")
                self.assertEqual(parsed.html_attrs.get("data-lang"), "Simplified Chinese")
                self.assertEqual(parsed.titles, [expected_title])
                self.assertEqual(parsed.meta["description"], [expected_desc])
                self.assertEqual(parsed.meta["og:site_name"], [_HOME_TITLE])
                self.assertEqual(parsed.meta["og:title"], [expected_title])
                self.assertEqual(parsed.meta["og:description"], [expected_desc])
                self.assertEqual(parsed.meta["og:url"], [self.origin + path])
                self.assertEqual(parsed.canonical, [self.origin + path])
                self.assertEqual(parsed.selected_lang_options, expected_selects)

    def test_every_marked_element_uses_its_chinese_string(self) -> None:
        for path in ("/zh", "/zh/samples"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                parsed = _inspect(response.text)
                self.assertGreater(len(parsed.marked_text), 0)
                for table_name, key, actual in parsed.marked_text:
                    expected_zh = self.node_tables[table_name]["Simplified Chinese"][key]
                    expected_en = self.node_tables[table_name]["English"][key]
                    self.assertEqual(actual, expected_zh, (path, table_name, key))
                    if expected_zh != expected_en:
                        self.assertNotEqual(actual, expected_en, (path, table_name, key))
                for marker, key, actual in parsed.marked_attrs:
                    expected_zh = self.node_tables["i18n"]["Simplified Chinese"][key]
                    expected_en = self.node_tables["i18n"]["English"][key]
                    self.assertEqual(actual, expected_zh, (path, marker, key))
                    if expected_zh != expected_en:
                        self.assertNotEqual(actual, expected_en, (path, marker, key))

    def test_links_on_zh_pages_point_to_zh_list_and_home_only(self) -> None:
        home = _inspect(self.client.get("/zh").text)
        home_hrefs = [href for href, _attrs in home.links]
        self.assertNotIn("/samples", home_hrefs)
        self.assertNotIn("/", home_hrefs)
        self.assertIn("/zh/samples", home_hrefs)
        self.assertIn("/zh", home_hrefs)
        # Single reports keep their own address.
        self.assertIn("/samples/perovskite-silicon-tandem", home_hrefs)

        listing = _inspect(self.client.get("/zh/samples").text)
        listing_hrefs = [href for href, _attrs in listing.links]
        self.assertNotIn("/", listing_hrefs)
        self.assertEqual(listing_hrefs.count("/zh"), 2)

    def test_self_hosted_origin_is_preserved_in_zh_pages(self) -> None:
        other_origin = "https://example.org"
        home_src = (_WEB / "index.html").read_text(encoding="utf-8").replace(self.origin, other_origin)
        samples_src = (_WEB / "samples.html").read_text(encoding="utf-8").replace(self.origin, other_origin)
        home = _inspect(translated_page.chinese_home_page(home_src))
        listing = _inspect(translated_page.chinese_samples_page(samples_src))
        self.assertEqual(home.canonical, [f"{other_origin}/zh"])
        self.assertEqual(home.meta["og:url"], [f"{other_origin}/zh"])
        self.assertEqual(listing.canonical, [f"{other_origin}/zh/samples"])
        self.assertEqual(listing.meta["og:url"], [f"{other_origin}/zh/samples"])

    def test_negative_controls_reject_unsupported_table_lines_and_nested_markup(self) -> None:
        with TemporaryDirectory() as tmp:
            bad_js = Path(tmp) / "bad_i18n.js"
            bad_js.write_text('const STRINGS = {\n  "Simplified Chinese": {\n    a: `template`,\n  },\n};\n',
                              encoding="utf-8")
            with self.assertRaises(ValueError):
                translated_page.read_chinese_strings(bad_js)
        nested = '<html lang="en" data-lang="English"><head><title>T</title></head><body><p data-i18n="brand"><span>x</span></p></body></html>'
        with self.assertRaises(ValueError):
            translated_page.chinese_home_page(nested)

    def test_i18n_path_override_does_not_change_stored_choice(self) -> None:
        for path in ("/zh", "/zh/samples", "/zh/"):
            with self.subTest(path=path):
                report = _node(
                    "--input-type=module", "-e", _PATH_LANGUAGE_JS,
                    json.dumps({"pathname": path, "stored": "English", "languages": ["en-US"]}),
                    str(_JS / "i18n.js"),
                )
                self.assertEqual(report, {"language": "Simplified Chinese", "lang": "zh-CN", "writes": []})
        # Non-matching prefixes and "/" keep the stored-choice rule.
        for path in ("/", "/zhfoo", "/samples"):
            with self.subTest(path=path):
                report = _node(
                    "--input-type=module", "-e", _PATH_LANGUAGE_JS,
                    json.dumps({"pathname": path, "stored": "English", "languages": ["zh-CN"]}),
                    str(_JS / "i18n.js"),
                )
                self.assertEqual(report, {"language": "English", "lang": "en", "writes": []})

    def test_switching_to_english_on_zh_pages_stores_choice_and_opens_english_url(self) -> None:
        cases = (
            ("app.js", "/zh", "?x=1", "#top", "/?x=1#top"),
            ("samples.js", "/zh/samples", "?y=2", "#section-1", "/samples?y=2#section-1"),
        )
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("form_link.js", "i18n.js", "samples_i18n.js", "app.js", "samples.js"):
                (work / name).write_text((_JS / name).read_text(encoding="utf-8"), encoding="utf-8")
            for script, pathname, search, hash_val, expected_url in cases:
                with self.subTest(script=script, pathname=pathname):
                    report = _node(
                        "--input-type=module", "-e", _SWITCH_ENGLISH_JS,
                        script, pathname, search, hash_val, cwd=work,
                    )
                    self.assertEqual(report["initial"], {"language": "Simplified Chinese", "value": "Simplified Chinese"})
                    self.assertEqual(report["stored"], "English")
                    self.assertEqual(report["assigned"], [expected_url])


if __name__ == "__main__":
    unittest.main()
