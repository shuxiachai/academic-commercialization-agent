"""Tests for the client-side Markdown renderer.

renderMarkdown is the only place in the web client where untrusted text
reaches innerHTML: reports carry model output and third-party source titles.
Its escaping was verified by hand once, which is exactly the situation these
tests exist to replace — the next edit to one of its regexes would otherwise
break the escaping with nothing to notice.

Run through Node so the assertions exercise the shipped file rather than a
Python transcription of it. Skipped when Node is unavailable; the check runs
in CI, where it is present.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

_REPO = Path(__file__).resolve().parent.parent
_RENDERER = _REPO / "web" / "static" / "js" / "result.js"

# Tags the renderer is allowed to emit. Anything else in the output came from
# the input, which means an escape was missed.
_ALLOWED_TAGS = {
    "p", "strong", "em", "code", "ul", "ol", "li", "hr", "blockquote",
    "h1", "h2", "h3", "h4",
    "div", "table", "thead", "tbody", "tr", "th", "td",
    "span", "a",
    "details", "summary",  # the fold around the reviewer's notes
}

_PAYLOADS = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "<svg/onload=alert(1)>",
    "<iframe src=//evil.example></iframe>",
    "**<svg onload=alert(1)>**",
    "# <iframe src=//evil.example>",
    "| <b>x</b> |\n|---|\n| <i>y</i> |",
    "- <script>alert(1)</script>",
    "1. <script>alert(1)</script>",
    "> <script>alert(1)</script>",
    "`<script>alert(1)</script>`",
    "[click](javascript:alert(1))",
    "[click](JaVaScRiPt:alert(1))",
    "<a href='x' onmouseover='alert(1)'>y</a>",
    "A1 &lt;already escaped&gt; text",
    # Attribute injection: the link target closes href and opens an event
    # handler beside it. Distinct from every payload above because it produces
    # no new tag and no javascript: scheme, so neither of the original two
    # checks noticed it — inline() builds <a href="..."> by substitution, and
    # escapeHtml did not escape quotes.
    '[click](https://e.test/" onmouseover="alert(1))',
    "[click](https://e.test/' onmouseover='alert(1))",
    '![x](https://e.test/i.png" onerror="alert(1))',
    # The same, as bare addresses: one is linked, so its end must hold at
    # the escaped quote.
    'https://e.test/" onmouseover="alert(1)',
    "https://e.test/' onmouseover='alert(1)",
    "https://e.test/<script>alert(1)</script>",
]

# Attributes the renderer legitimately emits.
_ALLOWED_ATTRS = {"href", "target", "rel", "class", "colspan", "scope"}


def _node() -> str | None:
    return shutil.which("node")


def _parse_attributes(html: str) -> list[tuple[str, str, str]]:
    """Every (tag, attribute, value) a real parser resolves out of `html`.

    Uses an HTML parser rather than a regex so the assertions see what a
    browser would: entity-encoded quotes stay inside an attribute's value
    instead of being read as the delimiter that ends it.
    """
    from html.parser import HTMLParser

    found: list[tuple[str, str, str]] = []

    class _Collector(HTMLParser):
        def handle_starttag(self, tag, attrs):
            for name, value in attrs:
                found.append((tag, name, value or ""))

    parser = _Collector()
    parser.feed(html)
    parser.close()
    return found


@unittest.skipUnless(_node(), "node not installed")
class MarkdownEscapingTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        work = Path(cls._tmp.name)

        # The module imports i18n and the api client, neither of which resolve
        # outside a browser. Stubbing them keeps the renderer itself untouched.
        source = _RENDERER.read_text(encoding="utf-8")
        source = source.replace('import * as api from "./api.js";', "const api = {};")
        source = source.replace('import { language, phraseIn, t } from "./i18n.js";',
                                    'const t = (k) => k; const language = () => "English"; const phraseIn = () => null;')
        (work / "renderer.mjs").write_text(source, encoding="utf-8")
        shutil.copy2(_REPO / "web/static/js/contents.js", work / "contents.js")

        (work / "run.mjs").write_text(textwrap.dedent("""
            import { renderMarkdown } from "./renderer.mjs";
            const inputs = JSON.parse(process.argv[2]);
            console.log(JSON.stringify(inputs.map((md) => renderMarkdown(md))));
        """), encoding="utf-8")
        cls._work = work
        cls._cache = {}

        # Spawn Node once here, before any assertion depends on the timing.
        # The first spawn on a cold CI runner is far slower than the rest --
        # observed 60s, then 2.2s, then ~60ms -- because loading node.exe and
        # scanning a freshly written .mjs are one-time OS-level costs. Paying
        # them inside the first test made whichever test happened to run first
        # fail on a slow runner, which reads as "the escaping broke" rather
        # than "the machine was busy". Generous timeout: this measures the
        # runner, not the renderer.
        warmup = subprocess.run(
            [_node(), str(work / "run.mjs"), '["warmup"]'],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=work,
        )
        # Not check=True: a syntax error in result.js exits non-zero here now
        # rather than in the first test, and CalledProcessError would report
        # only the exit code. The stderr is the whole diagnosis.
        if warmup.returncode != 0:
            raise RuntimeError(f"renderer failed to load: {warmup.stderr[:400]}")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _render(self, inputs: list[str]) -> list[str]:
        # Memoised because four tests render the identical payload list, each
        # asking a different question about the same HTML. The renderer is a
        # pure function of its input, so re-spawning Node for it bought
        # nothing and multiplied the exposure to a slow spawn.
        key = json.dumps(inputs)
        if key not in self._cache:
            result = subprocess.run(
                [_node(), str(self._work / "run.mjs"), key],
                capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self._work,
            )
            if result.returncode != 0:
                self.fail(f"renderer failed: {result.stderr[:400]}")
            self._cache[key] = json.loads(result.stdout)
        return self._cache[key]

    def test_no_payload_produces_an_unexpected_tag(self):
        """The check: every tag in the output is one the renderer emits."""
        import re

        for payload, html in zip(_PAYLOADS, self._render(_PAYLOADS), strict=True):
            with self.subTest(payload=payload[:40]):
                tags = {m.lower() for m in re.findall(r"<\/?([a-zA-Z0-9]+)", html)}
                rogue = tags - _ALLOWED_TAGS
                self.assertFalse(
                    rogue, f"{payload!r} produced unexpected tag(s) {rogue}: {html[:160]}"
                )

    def test_no_payload_produces_a_javascript_href(self):
        for payload, html in zip(_PAYLOADS, self._render(_PAYLOADS), strict=True):
            with self.subTest(payload=payload[:40]):
                self.assertNotRegex(html, r'href\s*=\s*["\']?\s*javascript:')

    def test_no_payload_produces_an_unexpected_attribute(self):
        """Parsed rather than pattern-matched, because the bug this covers is
        invisible to both checks above: an injected event handler adds no new
        tag and uses no javascript: scheme. Only looking at the attributes a
        parser actually resolves — the way a browser would — shows it.
        """
        for payload, html in zip(_PAYLOADS, self._render(_PAYLOADS), strict=True):
            with self.subTest(payload=payload[:40]):
                for tag, attr, _value in _parse_attributes(html):
                    self.assertIn(
                        attr, _ALLOWED_ATTRS,
                        f"{payload!r} produced <{tag} {attr}=...>: {html[:200]}",
                    )

    def test_link_targets_stay_http(self):
        """A resolved href must still be a web URL after escaping — proving
        the fix did not merely mangle links into something inert."""
        for payload, html in zip(_PAYLOADS, self._render(_PAYLOADS), strict=True):
            with self.subTest(payload=payload[:40]):
                for _tag, attr, value in _parse_attributes(html):
                    if attr == "href":
                        self.assertRegex(value, r"^https?://")

    def test_angle_brackets_are_entity_encoded(self):
        [html] = self._render(["<script>alert(1)</script>"])
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_ordinary_markdown_still_renders(self):
        """Escaping must not have been achieved by rendering nothing."""
        html, = self._render([
            "# Title\n\n"
            "**bold** and *italic* and `code`\n\n"
            "- one\n- two\n\n"
            "| a | b |\n|---|---|\n| 1 | 2 |\n"
        ])
        for fragment in ["<h1>", "<strong>", "<em>", "<code>", "<ul>", "<li>", "<table>"]:
            self.assertIn(fragment, html)

    def test_horizontal_rules_end_the_block_above_them(self):
        """A rule is a block even without blank lines around it."""
        for marker in ("---", "***", "___", "----"):
            with self.subTest(marker=marker):
                [html] = self._render([f"Before\n{marker}\nAfter"])
                self.assertEqual(html, "<p>Before</p>\n<hr>\n<p>After</p>")

    def test_a_rule_after_a_table_keeps_the_table_and_its_separator(self):
        [html] = self._render(["| a | b |\n|---|---|\n| 1 | 2 |\n---"])
        self.assertEqual(
            html,
            "<div class=\"table-wrap\"><table><thead><tr><th>a</th><th>b</th>"
            "</tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table></div>\n<hr>",
        )

    def test_consecutive_quotes_render_inline_content_and_end_at_blank(self):
        [html] = self._render([
            "> **Legal disclaimer:** This section reviews 8 patent records [P1].\n"
            "> See [details](https://example.test/p).\n\nAfter"
        ])
        self.assertEqual(html.count("<blockquote>"), 1)
        self.assertIn("<blockquote><p><strong>Legal disclaimer:</strong>", html)
        self.assertIn('data-cite="P1"', html)
        self.assertIn('href="https://example.test/p"', html)
        self.assertTrue(html.endswith("</blockquote>\n<p>After</p>"), html)

    def test_an_unquoted_line_ends_a_quote_without_a_blank(self):
        [html] = self._render(["> First\n> Second\nOutside"])
        self.assertEqual(html, "<blockquote><p>First Second</p></blockquote>\n<p>Outside</p>")

    def test_markup_inside_a_quote_remains_escaped(self):
        [html] = self._render(["> <script>alert(1)</script>"])
        self.assertEqual(html, "<blockquote><p>&lt;script&gt;alert(1)&lt;/script&gt;</p></blockquote>")

    def test_an_escaped_pipe_stays_inside_its_table_cell(self):
        """Every "|" used to split a row, so "R&D \\| licensing" became two
        cells and the amount moved under a column with no header."""
        escaped, plain = self._render([
            "| Segment \\| line | Revenue |\n|---|---|\n"
            "| R&D \\| licensing | USD 5 million |\n",
            "| a | b |\n|---|---|\n| 1 | 2 |\n",
        ])
        self.assertEqual(
            re.findall(r"<th>(.*?)</th>", escaped), ["Segment | line", "Revenue"])
        self.assertEqual(
            re.findall(r"<td>(.*?)</td>", escaped),
            ["R&amp;D | licensing", "USD 5 million"])
        self.assertEqual(re.findall(r"<th>(.*?)</th>", plain), ["a", "b"])
        self.assertEqual(re.findall(r"<td>(.*?)</td>", plain), ["1", "2"])

    def test_citation_markers_get_their_own_element(self):
        """They are what makes the report auditable, so each is a control that opens its sources."""
        html, = self._render(["Efficiency reached 26% [A1] and [P2, P3]."])
        chip = ('<button type="button" class="cite" data-cite="{ids}" '
                'aria-haspopup="dialog" aria-expanded="false">[{label}]</button>')
        self.assertIn(chip.format(ids="A1", label="A1"), html)
        self.assertIn(chip.format(ids="P2 P3", label="P2, P3"), html)

    def test_bullets_nest_under_the_bullet_they_explain(self):
        html, = self._render([
            "- **Fill factor.**\n"
            "  - Recombination remains high.\n"
            "  - The contact is resistive.\n"
            "- **Module scale:**\n"
            "  - Mini-modules retain 90%.\n"
        ])
        self.assertEqual(
            html,
            "<ul><li><strong>Fill factor.</strong><ul>"
            "<li>Recombination remains high.</li><li>The contact is resistive.</li>"
            "</ul></li><li><strong>Module scale:</strong><ul>"
            "<li>Mini-modules retain 90%.</li></ul></li></ul>",
        )

    def test_blank_line_separated_numbered_gates_share_one_ordered_list(self):
        html, = self._render([
            "1. **Gate 1: Validate target**\n"
            "    - **Action:** Validate it.\n"
            "    - **Criterion:** Signal exceeds baseline.\n\n"
            "2. **Gate 2: Confirm path**\n"
            "    - **Action:** Meet the regulator.\n\n"
            "3. **Gate 3: Build**\n"
            "    - **Action:** Build a pilot.\n\n"
            "4. **Gate 4: Scale**\n"
            "    - **Action:** Scale the process.\n"
        ])
        self.assertEqual(
            html,
            "<ol><li><strong>Gate 1: Validate target</strong><ul>"
            "<li><strong>Action:</strong> Validate it.</li>"
            "<li><strong>Criterion:</strong> Signal exceeds baseline.</li></ul></li>"
            "<li><strong>Gate 2: Confirm path</strong><ul>"
            "<li><strong>Action:</strong> Meet the regulator.</li></ul></li>"
            "<li><strong>Gate 3: Build</strong><ul>"
            "<li><strong>Action:</strong> Build a pilot.</li></ul></li>"
            "<li><strong>Gate 4: Scale</strong><ul>"
            "<li><strong>Action:</strong> Scale the process.</li></ul></li></ol>",
        )

    def test_nesting_stops_at_sixteen_levels_and_keeps_every_item(self):
        html, = self._render(["".join(f"{'  ' * level}- Level {level}\n" for level in range(40))])
        self.assertEqual(html.count("<ul>"), 16)
        self.assertEqual(html.count("<li>"), 40)
        for level in range(40):
            self.assertIn(f"<li>Level {level}", html)
        self.assertIn("<li>Level 15</li><li>Level 16</li>", html)

    def test_lists_nest_two_levels_deep(self):
        html, = self._render([
            "- Device\n"
            "  - Module\n"
            "    1. Measure output.\n"
            "    2. Record drift.\n"
            "  - Cell\n"
        ])
        self.assertEqual(
            html,
            "<ul><li>Device<ul><li>Module<ol><li>Measure output.</li>"
            "<li>Record drift.</li></ol></li><li>Cell</li></ul></li></ul>",
        )

    def test_a_citation_inside_a_nested_item_keeps_its_chip(self):
        html, = self._render(["- Evidence\n  - Outdoor stability reached one year [A1].\n"])
        self.assertEqual(
            html,
            '<ul><li>Evidence<ul><li>Outdoor stability reached one year '
            '<button type="button" class="cite" data-cite="A1" aria-haspopup="dialog" '
            'aria-expanded="false">[A1]</button>.</li></ul></li></ul>',
        )

    def test_a_nested_ordered_list_must_start_at_one(self):
        year, later_step = self._render([
            "1. one\n   2025. Revenue grew\n2. two",
            "2. B\n   3. c",
        ])
        self.assertEqual(year, "<p>1. one 2025. Revenue grew 2. two</p>")
        self.assertEqual(later_step, "<p>2. B 3. c</p>")

    def test_non_ascii_space_can_indent_a_list_marker(self):
        ideographic, non_breaking = self._render([
            "\u3000- full width",
            "\u00a0- non-breaking",
        ])
        self.assertEqual(ideographic, "<ul><li>full width</li></ul>")
        self.assertEqual(non_breaking, "<ul><li>non-breaking</li></ul>")

    def test_a_root_list_can_move_left_without_splitting(self):
        html, = self._render(["  - a\n- b"])
        self.assertEqual(html, "<ul><li>a</li><li>b</li></ul>")

    def test_nested_siblings_can_change_marker_type(self):
        html, = self._render(["- a\n  - b\n  1. c\n  2. d\n- e"])
        self.assertEqual(
            html,
            "<ul><li>a<ul><li>b</li></ul><ol><li>c</li><li>d</li></ol></li>"
            "<li>e</li></ul>",
        )

    def test_an_indented_list_after_a_blank_stays_with_the_current_root_item(self):
        html, = self._render(["1. Gate\n   - x\n\n2. Gate two\n\n   - z"])
        self.assertEqual(
            html,
            "<ol><li>Gate<ul><li>x</li></ul></li>"
            "<li>Gate two<ul><li>z</li></ul></li></ol>",
        )

    def test_one_column_indent_is_a_sibling_not_a_child(self):
        html, = self._render(["- a\n - b"])
        self.assertEqual(html, "<ul><li>a</li><li>b</li></ul>")

    def test_an_in_between_dedent_joins_the_nearest_open_level(self):
        html, = self._render(["- a\n    - b\n  - c"])
        self.assertEqual(
            html,
            "<ul><li>a<ul><li>b</li><li>c</li></ul></li></ul>",
        )

    def test_a_run_of_consecutive_citations_reads_as_a_range(self):
        html, = self._render(["Filings [P1, P2, P3, P4, P5, P6, P7, P8] and [A1, M2, M3]."])
        self.assertIn('data-cite="P1 P2 P3 P4 P5 P6 P7 P8"', html)
        self.assertIn(">[P1–P8]</button>", html)
        self.assertIn(">[A1, M2, M3]</button>", html)  # mixed kinds stay listed

    def test_http_links_are_kept_and_made_safe(self):
        html, = self._render(["See [the paper](https://example.com/a)."])
        self.assertIn('href="https://example.com/a"', html)
        self.assertIn('rel="noopener noreferrer"', html)

    def test_a_bare_address_is_linked(self):
        """A reference line ends with its source's address; the PDF links it."""
        html, = self._render([
            "[A1] Hyperloop as an Innovative New Mobility Mode \u2026 "
            "https://doi.org/10.1007/978-3-031-95284-5_66"
        ])
        self.assertTrue(html.endswith(
            '[A1]</button> Hyperloop as an Innovative New Mobility Mode \u2026 '
            '<a href="https://doi.org/10.1007/978-3-031-95284-5_66" target="_blank" '
            'rel="noopener noreferrer">https://doi.org/10.1007/978-3-031-95284-5_66</a></p>'
        ), html)

    def test_punctuation_after_a_bare_address_stays_text(self):
        html, = self._render([
            "The pilot data is at https://example.test/pilot_(2024), "
            "see also (https://example.test/b)."
        ])
        self.assertEqual(
            html,
            '<p>The pilot data is at <a href="https://example.test/pilot_(2024)" '
            'target="_blank" rel="noopener noreferrer">https://example.test/pilot_(2024)</a>, '
            'see also (<a href="https://example.test/b" target="_blank" '
            'rel="noopener noreferrer">https://example.test/b</a>).</p>',
        )

    def test_a_bare_address_ends_at_a_quote_or_angle_bracket(self):
        cases = [
            ('"https://a.test/x"', "https://a.test/x"),
            ("'https://a.test/x'", "https://a.test/x"),
            ("<https://a.test/x>", "https://a.test/x"),
            ("https://a.test/?q=1&r=2.", "https://a.test/?q=1&r=2"),
            ("https://a.test/?q&", "https://a.test/?q&"),
        ]
        for source, href in cases:
            with self.subTest(source=source):
                html, = self._render([source])
                self.assertEqual(
                    [value for _tag, attr, value in _parse_attributes(html) if attr == "href"],
                    [href],
                )

    def test_a_markdown_link_is_linked_once(self):
        for source, href in [
            ("[Study](https://example.test/paper_(2024))", "https://example.test/paper_(2024)"),
            ("[https://a.test/x](https://a.test/x)", "https://a.test/x"),
        ]:
            with self.subTest(source=source):
                html, = self._render([source])
                self.assertEqual(html.count("<a "), 1, html)
                self.assertEqual(
                    [value for _tag, attr, value in _parse_attributes(html) if attr == "href"],
                    [href],
                )

    def test_other_schemes_and_code_spans_are_not_linked(self):
        for source in ["ftp://a.test/x", "mailto:a@b.test", "javascript:alert(1)",
                       "`https://a.test/x`", "https://a.test/`x`"]:
            with self.subTest(source=source):
                html, = self._render([source])
                self.assertNotIn("<a ", html)

    def test_balanced_parentheses_in_a_link_url_are_kept(self):
        html, = self._render([
            "See [Study](https://example.test/paper_(2024)) for details."
        ])
        # Parse the href the way a browser would: the closing ")" of a URL
        # like .../paper_(2024) belongs to the address, not to the prose.
        self.assertEqual(
            [(tag, attr, value) for tag, attr, value in _parse_attributes(html)
             if attr == "href"],
            [("a", "href", "https://example.test/paper_(2024)")],
        )
        self.assertEqual(
            html,
            '<p>See <a href="https://example.test/paper_(2024)" '
            'target="_blank" rel="noopener noreferrer">Study</a> '
            'for details.</p>',
        )

    def test_inline_code_keeps_its_operators(self):
        """Emphasis ran before code spans, so `a*b*c` became
        <code>a<em>b</em>c</code> and lost both multiplication signs."""
        html, = self._render([
            "Use `a*b*c` with *italic* and **bold**, and `x < y && [A1]`."
        ])
        self.assertEqual(
            html,
            "<p>Use <code>a*b*c</code> with <em>italic</em> and "
            "<strong>bold</strong>, and <code>x &lt; y &amp;&amp; [A1]</code>.</p>",
        )

    def test_a_code_span_inside_a_link_label_still_links(self):
        html, = self._render(["See [`run()`](https://example.test/run)."])
        self.assertEqual(
            html,
            '<p>See <a href="https://example.test/run" target="_blank" '
            'rel="noopener noreferrer"><code>run()</code></a>.</p>',
        )

    def test_a_code_span_never_lands_in_a_link_target(self):
        html, = self._render(["[x](https://example.test/`a`)"])
        self.assertNotIn("href", html)
        self.assertIn("<code>a</code>", html)

    def test_link_target_does_not_swallow_later_parentheses(self):
        cases = [
            (
                "See [A](https://a.test/x) and [B](https://b.test/y).",
                '<p>See <a href="https://a.test/x" target="_blank" '
                'rel="noopener noreferrer">A</a> and '
                '<a href="https://b.test/y" target="_blank" '
                'rel="noopener noreferrer">B</a>.</p>',
            ),
            (
                "As [Study](https://example.test/a) (2024) found.",
                '<p>As <a href="https://example.test/a" target="_blank" '
                'rel="noopener noreferrer">Study</a> (2024) found.</p>',
            ),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                [html] = self._render([source])
                self.assertEqual(html, expected)


if __name__ == "__main__":
    unittest.main()
