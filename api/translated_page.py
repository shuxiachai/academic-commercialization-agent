"""Serve /zh and /zh/samples in Simplified Chinese from the shipped pages.

The two HTML files (web/index.html and web/samples.html) stay the only copies
of those pages, and the three JavaScript modules (i18n.js, samples_i18n.js and
byok_fields.js) stay the only copies of their strings. No Node process runs on
the server, so the `"Simplified Chinese"` tables are parsed directly from the
modules; tests/test_chinese_pages.py compares what this module reads against
what Node evaluates from the same files.
"""

from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from api import crawlers

_WEB_ROOT = Path(__file__).resolve().parents[1] / "web"
_JS_ROOT = _WEB_ROOT / "static" / "js"
_HOME_DESCRIPTION_ZH = "六个 AI 智能体评估学术成果的商业化程度，生成带评分和可核对引用的报告。"
_VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
})
_TABLE_ENTRY = re.compile(
    r'^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z0-9_]+))\s*:\s*"((?:[^"\\]|\\.)*)"\s*,?\s*$'
)
_TABLE_START = re.compile(r'"Simplified Chinese"\s*:\s*\{')
_LANG_SELECT_IDS = frozenset({"landing-lang", "ui-lang"})
_ATTR_TRANSLATIONS = (
    ("data-i18n-placeholder", "placeholder"),
    ("data-i18n-aria-label", "aria-label"),
    ("data-i18n-title", "title"),
)
_TEXT_TRANSLATIONS = (
    ("data-i18n", "i18n"),
    ("data-samples-i18n", "samples"),
    ("data-byok-i18n", "byok"),
)
_HREF_REWRITES = {"/": "/zh", "/samples": "/zh/samples"}

_string_cache: dict[Path, tuple[tuple[int, int], dict[str, str]]] = {}


def _extract_chinese_block(source: str, source_name: str) -> str:
    match = _TABLE_START.search(source)
    if match is None:
        raise ValueError(f"Missing Simplified Chinese table in {source_name}")
    pos = match.end()
    depth = 1
    in_string: str | None = None
    in_line_comment = False
    in_block_comment = False
    escaped = False
    while pos < len(source):
        ch = source[pos]
        nxt = source[pos + 1] if pos + 1 < len(source) else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                pos += 1
        elif in_string is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_string:
                in_string = None
        elif ch == "/" and nxt == "/":
            in_line_comment = True
            pos += 1
        elif ch == "/" and nxt == "*":
            in_block_comment = True
            pos += 1
        elif ch in ('"', "'"):
            in_string = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[match.end():pos]
        pos += 1
    raise ValueError(f"Unterminated Simplified Chinese table in {source_name}")


def read_chinese_strings(js_path: Path) -> dict[str, str]:
    """Read the `"Simplified Chinese"` string map from a JS module file."""
    stat = js_path.stat()
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _string_cache.get(js_path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    source = js_path.read_text(encoding="utf-8")
    block = _extract_chinese_block(source, js_path.name)
    entries: dict[str, str] = {}
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        entry = _TABLE_ENTRY.match(line)
        if entry is None:
            raise ValueError(f"Unsupported entry in {js_path.name}: {stripped}")
        quoted_key, bare_key, raw_value = entry.groups()
        key = json.loads(f'"{quoted_key}"') if quoted_key is not None else bare_key
        entries[key] = json.loads(f'"{raw_value}"')
    _string_cache[js_path] = (stamp, entries)
    return entries


def chinese_tables() -> dict[str, dict[str, str]]:
    """Return the Simplified Chinese maps read from all three JS modules."""
    return {
        "i18n": read_chinese_strings(_JS_ROOT / "i18n.js"),
        "samples": read_chinese_strings(_JS_ROOT / "samples_i18n.js"),
        "byok": read_chinese_strings(_JS_ROOT / "byok_fields.js"),
    }


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    return starts


def _replace_attr(raw_tag: str, attr: str, value: str) -> str:
    escaped = html.escape(value, quote=True)
    pattern = re.compile(rf'(?<=\s){re.escape(attr)}="[^"]*"')
    updated, count = pattern.subn(lambda _match: f'{attr}="{escaped}"', raw_tag, count=1)
    if count:
        return updated
    close = "/>" if raw_tag.endswith("/>") else ">"
    return f'{raw_tag[:-len(close)]} {attr}="{escaped}"{close}'


class _ChinesePageTranslator(HTMLParser):
    """Collect surgical source spans to translate marked elements in place."""

    def __init__(self, source: str, tables: dict[str, dict[str, str]]) -> None:
        super().__init__(convert_charrefs=False)
        self._source = source
        self._tables = tables
        self._starts = _line_starts(source)
        self._stack: list[tuple[str, tuple[str, int] | None]] = []
        self._lang_select_depth = 0
        self.replacements: list[tuple[int, int, str]] = []

    def _offset(self) -> int:
        lineno, col = self.getpos()
        return self._starts[lineno - 1] + col

    def _rewrite_start_tag(self, tag: str, attrs: dict[str, str | None], raw_tag: str) -> str:
        updated = raw_tag
        if tag == "html":
            updated = _replace_attr(updated, "lang", "zh-CN")
            if "data-lang" in attrs:
                updated = _replace_attr(updated, "data-lang", "Simplified Chinese")
            return updated
        i18n_strings = self._tables["i18n"]
        for marker, target in _ATTR_TRANSLATIONS:
            key = attrs.get(marker)
            if key and key in i18n_strings:
                updated = _replace_attr(updated, target, i18n_strings[key])
        if tag == "a":
            href = attrs.get("href")
            if href in _HREF_REWRITES:
                updated = _replace_attr(updated, "href", _HREF_REWRITES[href])
        if (
            tag == "option"
            and self._lang_select_depth > 0
            and attrs.get("value") == "Simplified Chinese"
            and "selected" not in attrs
        ):
            updated = f"{updated[:-1]} selected>"
        return updated

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw_tag = self.get_starttag_text()
        if raw_tag is None:
            return
        attr_map = dict(attrs)
        start = self._offset()
        end = start + len(raw_tag)
        updated = self._rewrite_start_tag(tag, attr_map, raw_tag)
        if updated != raw_tag:
            self.replacements.append((start, end, updated))
        if tag == "select" and attr_map.get("id") in _LANG_SELECT_IDS:
            self._lang_select_depth += 1
        if tag in _VOID_ELEMENTS:
            return
        marker: tuple[str, int] | None = None
        for attr_name, table_name in _TEXT_TRANSLATIONS:
            key = attr_map.get(attr_name)
            if key and key in self._tables[table_name]:
                marker = (self._tables[table_name][key], end)
                break
        self._stack.append((tag, marker))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw_tag = self.get_starttag_text()
        if raw_tag is None:
            return
        attr_map = dict(attrs)
        start = self._offset()
        updated = self._rewrite_start_tag(tag, attr_map, raw_tag)
        if updated != raw_tag:
            self.replacements.append((start, start + len(raw_tag), updated))

    def handle_endtag(self, tag: str) -> None:
        end_start = self._offset()
        for idx in range(len(self._stack) - 1, -1, -1):
            open_tag, marker = self._stack[idx]
            if open_tag != tag:
                continue
            del self._stack[idx:]
            if tag == "select" and self._lang_select_depth > 0:
                self._lang_select_depth -= 1
            if marker is not None:
                value, content_start = marker
                if "<" in self._source[content_start:end_start]:
                    raise ValueError(f"Marked element <{tag}> contains nested markup")
                self.replacements.append((content_start, end_start, html.escape(value, quote=False)))
            return


def _apply_replacements(source: str, replacements: list[tuple[int, int, str]]) -> str:
    result = source
    for start, end, value in sorted(replacements, key=lambda item: item[0], reverse=True):
        result = result[:start] + value + result[end:]
    return result


def _rewrite_head(page: str, *, title: str, description: str, site_name: str, path: str) -> str:
    page = crawlers._TITLE.sub(lambda match: match[1] + html.escape(title, quote=False) + match[2], page, count=1)
    page = crawlers._set_meta(page, "name", "description", description)
    page = crawlers._set_meta(page, "property", "og:site_name", site_name)
    page = crawlers._set_meta(page, "property", "og:title", title)
    page = crawlers._set_meta(page, "property", "og:description", description)
    origin = crawlers.origin_of(page)
    if origin is not None:
        target = html.escape(origin + path, quote=True)
        page = crawlers._OG_URL.sub(lambda match: match[1] + target + match[3], page, count=1)
        page = crawlers._CANONICAL.sub(lambda match: match[1] + target + match[3], page, count=1)
    return page


def _translate_page(page: str, *, title: str, description: str, path: str, tables: dict[str, dict[str, str]]) -> str:
    translator = _ChinesePageTranslator(page, tables)
    translator.feed(page)
    translator.close()
    translated = _apply_replacements(page, translator.replacements)
    return _rewrite_head(
        translated,
        title=title,
        description=description,
        site_name=tables["i18n"]["brand_full"],
        path=path,
    )


def chinese_home_page(page: str | None = None) -> str:
    """Return web/index.html translated for /zh."""
    tables = chinese_tables()
    source = (_WEB_ROOT / "index.html").read_text(encoding="utf-8") if page is None else page
    return _translate_page(
        source,
        title=tables["i18n"]["brand_full"],
        description=_HOME_DESCRIPTION_ZH,
        path="/zh",
        tables=tables,
    )


def chinese_samples_page(page: str | None = None) -> str:
    """Return web/samples.html translated for /zh/samples."""
    tables = chinese_tables()
    source = (_WEB_ROOT / "samples.html").read_text(encoding="utf-8") if page is None else page
    samples_strings = tables["samples"]
    brand_full = tables["i18n"]["brand_full"]
    return _translate_page(
        source,
        title=f"{samples_strings['samples_title']} · {brand_full}",
        description=samples_strings["samples_sub"],
        path="/zh/samples",
        tables=tables,
    )
