"""Static contracts for the workbench chrome: phone menu and the two themes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
TOKENS = (ROOT / "web/static/css/tokens.css").read_text(encoding="utf-8")


def _declared(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block))


def test_phone_menu_controls_the_sidebar_and_loads_after_app_js():
    """Below 860px the sidebar's own toggle is off-screen; this button is the way in."""
    assert re.search(r'<button[^>]*id="mobile-menu"[^>]*aria-controls="sidebar"', INDEX, re.S)
    assert 'id="sidebar-scrim" hidden' in INDEX
    scripts = re.findall(r'<script type="module" src="/static/js/(\w+)\.js"></script>', INDEX)
    assert scripts.index("chrome") > scripts.index("app")


def test_phone_menu_labels_exist_in_both_interface_languages():
    source = (ROOT / "web/static/js/chrome.js").read_text(encoding="utf-8")
    english, chinese = source.split('"Simplified Chinese":', 1)
    keys = set(re.findall(r"(\w+):", english.split("English:", 1)[1].split("}", 1)[0]))
    assert keys == {"open", "close"}
    assert keys == set(re.findall(r"(\w+):", chinese.split("}", 1)[0]))
    # app.js's browser contracts strip and inject its imports; the chrome is
    # loaded beside it, never through it.
    assert "chrome.js" not in (ROOT / "web/static/js/app.js").read_text(encoding="utf-8")


def test_keyboard_focus_fixes_load_beside_app_js():
    """#237: the gate's inert workbench and a file input that is not a Tab stop.

    e2e/keyboard_smoke.py checks the behaviour in Chromium; this keeps the
    wiring it depends on in place in every pytest cell.
    """
    scripts = re.findall(r'<script type="module" src="/static/js/(\w+)\.js"></script>', INDEX)
    assert scripts.index("gate_focus") > scripts.index("app")
    assert "gate_focus.js" not in (ROOT / "web/static/js/app.js").read_text(encoding="utf-8")
    # #attach-btn opens the file picker; the input itself is visually hidden,
    # and hidden from assistive technology (#1389, e2e/composer_smoke.py).
    assert re.search(r'<input type="file" id="pdf-input"[^>]*class="visually-hidden"[^>]*tabindex="-1"'
                     r'[^>]*aria-hidden="true"', INDEX)
    assert '<button type="button" class="chip-btn" id="attach-btn"' in INDEX


def test_topic_box_focus_ring_survives_forced_colors():
    """#686: forced colours drop the composer's focus shadow and repaint its border.

    The textarea's own outline is off, so without a transparent outline on the
    container a high-contrast keyboard user saw only the caret.
    """
    css = (ROOT / "web/static/css/workbench.css").read_text(encoding="utf-8")
    rule = re.search(r"\.composer:focus-within\s*\{([^}]*)\}", css)
    assert rule, ".composer:focus-within rule is missing"
    declarations = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+);", rule.group(1)))
    outline = declarations.get("outline", "").split()
    assert "transparent" in outline and "none" not in outline and "0" not in outline, outline
    assert declarations.get("outline-offset") == "2px"
    assert re.search(r"\.composer__input:focus-visible\s*\{\s*outline:\s*none;", css)


def test_text_field_focus_rings_survive_forced_colors():
    """#822: forced colours drop field shadows and repaint their one-pixel borders."""
    styles = {
        name: (ROOT / "web/static/css" / name).read_text(encoding="utf-8")
        for name in ("workbench.css", "result.css")
    }
    selectors = {
        "workbench.css": (
            ".runsearch:focus-visible",
            ".plan-panel__group input:focus",
            ".decision-context__grid input:focus",
            ".decision-context__grid textarea:focus",
            ".decision-context__grid select:focus",
            ".gate__input:focus-visible",
        ),
        "result.css": (".sources__search:focus-visible",),
    }
    for name, expected in selectors.items():
        rules = []
        source = re.sub(r"/\*.*?\*/", "", styles[name], flags=re.S)
        for selector_list, block in re.findall(r"([^{}]+)\{([^{}]*)\}", source, re.S):
            normalized = {" ".join(selector.split()) for selector in selector_list.split(",")}
            declarations = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+);", block))
            rules.append((normalized, declarations))
        for selector in expected:
            matches = [(index, declarations) for index, (normalized, declarations) in enumerate(rules)
                       if selector in normalized]
            assert matches, f"{selector} rule is missing from {name}"
            _, declarations = matches[0]
            assert declarations.get("outline") == "2px solid transparent", selector
            assert declarations.get("outline-offset") == "2px", selector
            for later_index, later in matches[1:]:
                outline = later.get("outline", "").strip().lower()
                assert not re.fullmatch(r"(?:none|0(?:[a-z%]+)?)", outline), (
                    selector, f"later rule {later_index} disables the outline with {outline!r}")


def test_starter_topics_have_a_chinese_entry_for_every_button():
    """A Chinese reader got English starters, and so English reports under "auto"."""
    buttons = re.findall(r'<button type="button" class="starter" data-topic="([^"]+)">', INDEX)
    source = (ROOT / "web/static/js/starters.js").read_text(encoding="utf-8")
    table = source.split('"Simplified Chinese":', 1)[1].split("}", 1)[0]
    chinese = re.findall(r'\["([^"]+)", "([^"]+)"\]', table)
    assert len(buttons) == len(chinese) == 3
    for text, topic in chinese:
        assert re.search(r"[一-鿿]", text) and re.search(r"[一-鿿]", topic)
    scripts = re.findall(r'<script type="module" src="/static/js/(\w+)\.js"></script>', INDEX)
    assert scripts.index("starters") > scripts.index("app")
    app = (ROOT / "web/static/js/app.js").read_text(encoding="utf-8")
    # Rewriting data-topic is enough only while app.js reads it at click time.
    assert "topic.value = btn.dataset.topic;" in app
    assert "starters.js" not in app


def test_text_sizes_follow_the_reader_browser_default_without_changing_the_default_scale():
    """Root or token pixels blocked browser defaults; long sample titles must wrap."""
    css_dir = ROOT / "web/static/css"
    assert css_dir.is_dir()
    stylesheets = {path.name: path.read_text(encoding="utf-8") for path in css_dir.glob("*.css")}
    required_stylesheets = {
        "base.css", "tokens.css", "landing.css", "result.css", "workbench.css", "samples.css",
    }
    assert required_stylesheets <= stylesheets.keys(), sorted(required_stylesheets - stylesheets.keys())

    without_comments = {
        name: re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        for name, source in stylesheets.items()
    }
    base_has_html_rule = False
    for name, source in without_comments.items():
        for selector, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", source, re.S):
            selectors = {part.strip() for part in selector.split(",")}
            root_selectors = selectors & {"html", ":root"}
            if not root_selectors:
                continue
            if name == "base.css" and "html" in root_selectors:
                base_has_html_rule = True
            assert not re.search(r"(?<![-\w])font-size\s*:", declarations), (name, sorted(root_selectors))
    assert base_has_html_rule

    for name, source in without_comments.items():
        assert not re.search(r"(?<![-\w])font-size\s*:[^;}]*px\b", source), name
        assert not re.search(r"(?<![-\w])font\s*:[^;}]*px\b", source), name

    definitions: dict[str, list[tuple[str, str]]] = {}
    referenced_by_font_size: set[str] = set()
    for name, source in without_comments.items():
        for token, value in re.findall(r"(--[\w-]+)\s*:\s*([^;}]+)", source):
            definitions.setdefault(token, []).append((name, value.strip()))
        for value in re.findall(r"(?<![-\w])font-size\s*:\s*([^;}]+)", source):
            referenced_by_font_size.update(re.findall(r"var\(\s*(--[\w-]+)", value))

    for token in referenced_by_font_size:
        assert token in definitions, f"font-size references undefined custom property {token}"
        for name, value in definitions[token]:
            if token != "--text-touch":
                assert not re.search(r"\d*\.?\d+px\b", value), (token, name, value)
                continue
            maximum = re.fullmatch(r"max\(([^()]*)\)", value)
            assert maximum, (token, name, value)
            terms = [term.strip() for term in maximum[1].split(",")]
            assert "1rem" in terms, (token, name, value)
            pixel_floors = [float(match[1]) for term in terms
                            if (match := re.fullmatch(r"(\d*\.?\d+)px", term))]
            assert pixel_floors and max(pixel_floors) >= 16, (token, name, value)

    expected_pixels = {
        # 11 until #1236: Chinese characters were hard to read at that size.
        "--text-xs": 12,
        "--text-sm": 12.5,
        "--text-base": 14,
        "--text-md": 15,
        "--text-lg": 17,
        "--text-xl": 21,
        "--text-2xl": 28,
        "--text-3xl": 36,
    }
    size_tokens = dict(re.findall(r"(--text-[\w-]+)\s*:\s*([0-9.]+(?:rem|px)|max\([^;]+\));", stylesheets["tokens.css"]))
    assert set(size_tokens) == {*expected_pixels, "--text-touch"}
    for token, expected in expected_pixels.items():
        value = size_tokens[token]
        assert value.endswith("rem"), (token, value)
        assert float(value.removesuffix("rem")) * 16 == expected

    # Text sized outside the scale is not smaller than its smallest step, but for two marks
    # with a floor of their own (#1236). An em size alone has no floor: citation marks came to
    # 7.9 to 10px in the scorecard, and code in a report's table to 10.25px.
    outside_the_scale = {
        ".kbd": ("workbench.css", ".6875rem"),
        ".cite": ("result.css", "max(.6875rem, .72em)"),
        ".prose code": ("result.css", "max(.75rem, .82em)"),
    }
    for selector, (name, expected) in outside_the_scale.items():
        sizes = [size.strip() for found, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", without_comments[name])
                 if found.strip() == selector
                 for size in re.findall(r"(?<![-\w])font-size\s*:\s*([^;}]+)", declarations)]
        assert sizes == [expected], (selector, sizes)
    for name, source in without_comments.items():
        for size in re.findall(r"(?<![-\w])font-size\s*:\s*([\d.]+)rem\s*[;}]", source):
            assert float(size) >= 0.75 or (name, f"{size}rem") == outside_the_scale[".kbd"], (name, size)

    sample_title = re.search(r"\.sample-card__title\s*\{([^{}]*)\}", without_comments["samples.css"], re.S)
    assert sample_title
    # A long title word scrolled the samples page sideways at a 24 px default in a 390 px window.
    assert re.search(r"overflow-wrap\s*:\s*anywhere\s*;", sample_title[1])


def _block(selector: str) -> str:
    """The declarations of the one rule whose selector is exactly `selector`."""
    return re.search(re.escape(selector) + r" \{\n(.*?)\n\s*\}", TOKENS, re.S).group(1)


# The dark palette applies on a dark system unless the reader chose light, and
# whenever the reader chose dark (theme.js sets data-theme on the root).
SYSTEM_DARK = ':root:not([data-theme="light"])'
CHOSEN_DARK = ':root[data-theme="dark"]'


def test_dark_theme_redefines_every_colour_token():
    """A colour left out of the dark block would show a paper value on charcoal."""
    light_block = TOKENS.split("@media (prefers-color-scheme: dark)", 1)[0]
    light = _declared(light_block)
    colours = {name for name, value in light.items()
               if re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", value)}
    assert colours, "no colour tokens found"
    for selector in (SYSTEM_DARK, CHOSEN_DARK):
        dark = _declared(_block(selector))
        assert colours <= set(dark), (selector, sorted(colours - set(dark)))


def test_chosen_dark_matches_the_system_dark_palette():
    """CSS cannot share one block between a media query and an attribute selector,
    so the reader's dark choice and a dark system must not drift apart."""
    assert _declared(_block(SYSTEM_DARK)) == _declared(_block(CHOSEN_DARK))
    assert "@media (prefers-color-scheme: dark) {\n  " + SYSTEM_DARK in TOKENS


def test_small_text_colours_reach_aa_contrast_in_both_palettes():
    """#678: small-text tokens clear 4.5:1 on the page surfaces, and status colours on their tints."""
    foregrounds = (
        "--text-primary", "--text-secondary", "--text-tertiary", "--accent",
        "--success", "--warning", "--danger",
    )
    surfaces = ("--bg-base", "--bg-raised", "--bg-overlay", "--bg-sidebar", "--bg-input")
    statuses = ("--success", "--warning", "--danger", "--accent")
    light = _declared(TOKENS.split("@media (prefers-color-scheme: dark)", 1)[0])
    palettes = {"light": light, "dark": _declared(_block(SYSTEM_DARK))}

    def colour(token: str, palette: dict[str, str], seen: tuple[str, ...] = ()) -> tuple[float, ...]:
        assert token not in seen, f"cyclic colour token reference: {' -> '.join((*seen, token))}"
        value = palette[token].strip()
        reference = re.fullmatch(r"var\((--[\w-]+)\)", value)
        if reference:
            target = reference.group(1)
            assert target in palette, f"{token} references missing token {target}"
            return colour(target, palette, (*seen, token))
        hexadecimal = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value)
        if hexadecimal:
            digits = hexadecimal.group(1)
            if len(digits) == 3:
                digits = "".join(character * 2 for character in digits)
            return tuple(int(digits[index:index + 2], 16) / 255 for index in (0, 2, 4)) + (1.0,)
        functional = re.fullmatch(r"(rgb|rgba)\(([^)]+)\)", value)
        assert functional, f"unsupported colour value for {token}: {value}"
        parts = [part.strip() for part in functional.group(2).split(",")]
        expected = 4 if functional.group(1) == "rgba" else 3
        assert len(parts) == expected, f"invalid colour value for {token}: {value}"
        channels = tuple(float(part) / 255 for part in parts[:3])
        return channels + ((float(parts[3]) if expected == 4 else 1.0),)

    def composite(foreground: tuple[float, ...], background: tuple[float, ...]) -> tuple[float, ...]:
        alpha = foreground[3]
        return tuple(foreground[index] * alpha + background[index] * (1 - alpha) for index in range(3)) + (1.0,)

    def luminance(value: tuple[float, ...]) -> float:
        linear = tuple(channel / 12.92 if channel <= 0.04045
                       else ((channel + 0.055) / 1.055) ** 2.4 for channel in value[:3])
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    def contrast(foreground: tuple[float, ...], background: tuple[float, ...]) -> float:
        opaque_foreground = composite(foreground, background)
        lighter, darker = sorted((luminance(opaque_foreground), luminance(background)), reverse=True)
        return (lighter + 0.05) / (darker + 0.05)

    # #1235: examples in empty fields must be readable in both themes.
    placeholders = []
    for path in (ROOT / "web/static/css").rglob("*.css"):
        css = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            if "::placeholder" in selector:
                declarations = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+)", body))
                placeholders.append((f"{path.name}: {selector.strip()}", declarations))
    assert placeholders, "no ::placeholder rules found"

    levels = ("--text-primary", "--text-secondary", "--text-tertiary", "--text-disabled")
    required = set((*foregrounds, *levels, *surfaces, "--bg-hover", *(f"{status}-subtle" for status in statuses)))
    for palette_name, palette in palettes.items():
        assert palette, f"{palette_name} palette parsed no custom properties"
        assert required <= palette.keys(), f"{palette_name} palette misses {sorted(required - palette.keys())}"
        parsed = {token: colour(token, palette) for token in required}
        for surface in (*surfaces, "--bg-hover"):
            assert parsed[surface][3] == 1.0, f"{palette_name}: {surface} must be opaque to measure text on it"
        for foreground in foregrounds:
            for surface in surfaces:
                ratio = contrast(parsed[foreground], parsed[surface])
                assert ratio >= 4.5, f"{palette_name}: {foreground} on {surface}: {ratio:.3f}:1"
        for rule, declarations in placeholders:
            assert "color" in declarations, f"{rule}: missing placeholder colour"
            example = colour(rule, {**palette, rule: declarations["color"]})
            ratio = contrast(example, parsed["--bg-input"])
            assert ratio >= 4.5, f"{palette_name}: {rule} on --bg-input: {ratio:.3f}:1"
            assert example != parsed["--text-primary"], f"{palette_name}: {rule} matches typed text"
            assert declarations.get("opacity", "").strip() == "1", f"{rule}: Firefox fades placeholders by default"
        hover_ratio = contrast(parsed["--text-secondary"], parsed["--bg-hover"])
        assert hover_ratio >= 4.5, f"{palette_name}: --text-secondary on --bg-hover: {hover_ratio:.3f}:1"
        for status in statuses:
            subtle = f"{status}-subtle"
            for surface in ("--bg-base", "--bg-raised"):
                background = composite(parsed[subtle], parsed[surface])
                ratio = contrast(parsed[status], background)
                assert ratio >= 4.5, f"{palette_name}: {status} on {subtle} over {surface}: {ratio:.3f}:1"
                secondary_ratio = contrast(parsed["--text-secondary"], background)
                assert secondary_ratio >= 4.5, (
                    f"{palette_name}: --text-secondary on {subtle} over {surface}: {secondary_ratio:.3f}:1"
                )
        for surface in surfaces:
            ratios = [contrast(parsed[level], parsed[surface]) for level in levels]
            assert ratios[0] > ratios[1] > ratios[2] > ratios[3], (
                f"{palette_name}: text contrast order on {surface}: "
                + ", ".join(f"{level} {ratio:.3f}" for level, ratio in zip(levels, ratios, strict=True))
            )


def test_small_text_on_tinted_backgrounds_uses_text_secondary():
    """#746: small grey text sitting on a tinted background uses --text-secondary for AA contrast."""
    expectations = (
        ("web/static/css/workbench.css", r"\.runitem:hover\s+\.runitem__time"),
        ("web/static/css/samples.css", r'\.sample-card\[aria-current="page"\]\s+\.sample-card__meta'),
        ("web/static/css/samples.css", r"\.samples__tech\s*>\s*summary"),
        ("web/static/css/result.css", r"\.brief__denom"),
    )
    for rel_path, selector_pattern in expectations:
        css = (ROOT / rel_path).read_text(encoding="utf-8")
        match = re.search(rf"{selector_pattern}\s*\{{([^}}]*)\}}", css, re.S)
        assert match, f"{rel_path}: missing rule for {selector_pattern}"
        assert re.search(r"\bcolor\s*:\s*var\(--text-secondary\)\s*;", match.group(1)), (
            f"{rel_path}: {selector_pattern} must set color: var(--text-secondary)"
        )


def test_choosing_light_beats_a_dark_system():
    """Without this, a reader on a dark system could never pick light."""
    assert ":root[data-theme=\"light\"]" in TOKENS
    assert "color-scheme: light" in _block(':root[data-theme="light"]')
    assert "color-scheme: dark" in _block(SYSTEM_DARK) and "color-scheme: dark" in _block(CHOSEN_DARK)


def test_theme_toggle_sits_in_the_sidebar_and_loads_after_app_js():
    """#234: the toggle is a sidebar-footer button handled by its own module."""
    foot = INDEX.split('class="sidebar__foot"', 1)[1].split("</aside>", 1)[0]
    assert re.search(r'<button type="button" class="icon-btn" id="theme-toggle"[^>]*aria-label="[^"]+"', foot)
    scripts = re.findall(r'<script type="module" src="/static/js/(\w+)\.js"></script>', INDEX)
    assert scripts.index("theme") > scripts.index("app")
    assert "theme.js" not in (ROOT / "web/static/js/app.js").read_text(encoding="utf-8")


def test_theme_toggle_is_in_the_static_pages_headers_too():
    """#465: the sample reader, the privacy page and the 404 page already load
    theme.js, but had no button — a visitor who is not signed in reads mostly
    /samples and could not switch the theme there. Each header carries the
    same button as the sidebar, next to the language selector, and the
    button's styles moved to base.css, the sheet every page loads, rather
    than being copied out of workbench.css."""
    sidebar = re.search(r'<button[^>]*id="theme-toggle".*?</button>', INDEX, re.S)[0]
    base = (ROOT / "web/static/css/base.css").read_text(encoding="utf-8")
    workbench = (ROOT / "web/static/css/workbench.css").read_text(encoding="utf-8")
    assert re.search(r"^\.icon-btn \{\n  width: 30px; height: 30px;", base, re.M)
    # By the mark, not the id: index.html has a second button, in the landing's menu (#1240).
    assert "[data-theme-toggle] .theme-icon--sun { display: none; }" in base
    assert ':root[data-theme="dark"] [data-theme-toggle] .theme-icon--moon { display: none; }' in base
    assert ':root[data-theme="dark"] [data-theme-toggle] .theme-icon--sun { display: block; }' in base
    assert ':root:not([data-theme="light"]) [data-theme-toggle] .theme-icon--sun { display: block; }' in base
    assert ".icon-btn" not in workbench and "#theme-toggle" not in workbench
    for name in ("samples.html", "privacy.html", "not_found.html"):
        html = (ROOT / "web" / name).read_text(encoding="utf-8")
        nav = re.search(r'<div class="samples__nav">(.*?)</div>', html, re.S)[1]
        assert nav.index('id="theme-toggle"') > nav.index('id="ui-lang"'), name
        assert re.search(r'<button[^>]*id="theme-toggle".*?</button>', nav, re.S)[0] == sidebar, name
        assert '<script type="module" src="/static/js/theme.js"></script>' in html, name
        assert 'style="' not in html, name


def test_every_page_with_the_palette_applies_the_saved_theme():
    """#234: a choice made in the workbench must also reach the pages that share
    tokens.css, or they would show the system theme instead. #687: theme.js is a
    module at the end of <body>, so until it ran a slow page first painted the
    theme the reader had turned away from; a classic script in <head> applies
    the saved choice before the first paint."""
    pages = [path for path in sorted((ROOT / "web").glob("*.html"))
             if "/static/css/tokens.css" in path.read_text(encoding="utf-8")]
    assert {path.name for path in pages} >= {
        "index.html", "samples.html", "privacy.html", "not_found.html", "admin.html",
    }
    for path in pages:
        html = path.read_text(encoding="utf-8")
        assert '<script type="module" src="/static/js/theme.js"></script>' in html, path.name
        head = html.split("<head>", 1)[1].split("</head>", 1)[0]
        tag = '<script src="/static/js/theme-early.js"></script>'
        assert tag in head, path.name
        # Before the stylesheets: a classic script after one waits for it to load.
        assert head.index(tag) < head.index('<link rel="stylesheet"'), path.name


def test_early_theme_script_only_reads_and_accepts_explicit_choices():
    """#687: an invalid or blocked saved value must not set a theme or mutate storage."""
    source = (ROOT / "web/static/js/theme-early.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    assert re.search(r'try \{\s*const theme = localStorage\.getItem\("aca-theme"\);', code)
    assert re.search(r'theme === "light" \|\| theme === "dark"', code)
    assert "localStorage.setItem" not in code
    assert "localStorage.removeItem" not in code
    assert "localStorage.clear" not in code
    assert not re.search(r"\b(?:import|export)\b", code)
    # The key theme.js writes on a press is the one read before the first paint.
    toggle = (ROOT / "web/static/js/theme.js").read_text(encoding="utf-8")
    assert 'const KEY = "aca-theme";' in toggle

    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing theme seam"
    harness = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
for (const testCase of input.cases) {
  const writes = [];
  const root = {dataset: {}};
  const storage = {
    getItem: () => { if (testCase.throws) throw new Error("blocked"); return testCase.value; },
    setItem: (...args) => writes.push(["setItem", ...args]),
    removeItem: (...args) => writes.push(["removeItem", ...args]),
    clear: (...args) => writes.push(["clear", ...args]),
  };
  vm.runInNewContext(input.source, {localStorage: storage, document: {documentElement: root}});
  assert.deepEqual(root.dataset, testCase.expected);
  assert.deepEqual(writes, []);
}
"""
    cases = [
        {"value": "light", "expected": {"theme": "light"}},
        {"value": "dark", "expected": {"theme": "dark"}},
        {"value": "sepia", "expected": {}},
        {"value": None, "expected": {}},
        {"throws": True, "expected": {}},
    ]
    result = subprocess.run(
        [node, "-e", harness], input=json.dumps({"source": source, "cases": cases}),
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_theme_toggle_labels_exist_in_both_interface_languages():
    source = (ROOT / "web/static/js/theme.js").read_text(encoding="utf-8")
    english, chinese = source.split('"Simplified Chinese":', 1)
    keys = set(re.findall(r"(\w+):", english.split("English:", 1)[1].split("}", 1)[0]))
    assert keys == {"toDark", "toLight"}
    assert keys == set(re.findall(r"(\w+):", chinese.split("}", 1)[0]))
    assert re.search(r"[一-鿿]", chinese.split("}", 1)[0])


def test_theme_choice_is_stored_defensively_and_only_on_a_press():
    """Blocked site data must not break the page, and nothing is stored (so the page
    keeps following the system) until the reader presses the toggle."""
    source = (ROOT / "web/static/js/theme.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    assert re.search(r"try \{\s*const value = localStorage\.getItem\(KEY\)", code)
    assert re.search(r"try \{\s*localStorage\.setItem\(KEY, theme\)", code)
    assert code.count("localStorage.setItem") == 1
    # The only caller of remember() is the click handler.
    assert code.count("remember(") == 2  # its definition and that one call
    handler = code.split("function toggle() {", 1)[1].split("\n}\n", 1)[0]
    assert "remember(next)" in handler
    # Each marked button gets that handler, and nothing else calls it.
    assert 'for (const button of buttons) button.addEventListener("click", toggle);' in code
    assert code.count("toggle()") == 1  # its definition


def test_both_pages_declare_both_colour_schemes():
    for page in ("web/index.html", "web/samples.html"):
        html = (ROOT / page).read_text(encoding="utf-8")
        assert '<meta name="color-scheme" content="light dark">' in html, page


def test_component_styles_take_colours_from_tokens():
    """Hard-coded colours outside tokens.css would ignore the theme."""
    for name in ("base", "workbench", "result", "samples", "landing"):
        css = (ROOT / f"web/static/css/{name}.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        css = re.sub(r'url\("data:image/svg\+xml[^"]*"\)', "", css)
        assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", css), name


def _style_rules(css: str) -> list[tuple[str, list[str], str, int]]:
    """(enclosing @media preludes, selectors, declarations, end offset) of each style rule."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r'url\("data:[^"]*"\)', "", css)
    rules, open_blocks, mark = [], [], 0
    for brace in re.finditer(r"[{}]", css):
        if brace.group() == "{":
            prelude = css[mark:brace.start()].rsplit(";", 1)[-1]
            open_blocks.append((" ".join(prelude.split()), brace.end()))
        else:
            prelude, start = open_blocks.pop()
            outer = [p for p, _ in open_blocks]
            if not prelude.startswith("@") and not any(p.startswith("@keyframes") for p in outer):
                selectors = [" ".join(s.split()) for s in prelude.split(",")]
                rules.append((" ".join(outer), selectors, css[start:brace.start()], brace.end()))
        mark = brace.end()
    return rules


def test_links_in_a_report_and_in_the_start_pages_caption_are_underlined_on_screen_only():
    """#1447: the accent is 1.48:1 (light) and 1.10:1 (dark) against a report's text, so colour alone fails WCAG 1.4.1."""
    wanted = {"result.css": ".prose a", "landing.css": ".landing__figure figcaption a"}
    for name, selector in wanted.items():
        rules = _style_rules((ROOT / "web/static/css" / name).read_text(encoding="utf-8"))
        found = [(media, body) for media, selectors, body, _ in rules if selector in selectors]
        assert len(found) == 1, (name, found)
        media, body = found[0]
        # On the screen only: a printed report and the exported PDF look as before.
        assert media == "@media screen", (name, media)
        declared = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+);", body))
        assert declared["text-decoration"] == "underline", name
        assert declared["text-decoration-thickness"] == "1px", name
        assert declared["text-underline-offset"] == "0.2em", name
    # Nothing wider: "a" in base.css would underline buttons, tabs and navigation too.
    base = _style_rules((ROOT / "web/static/css/base.css").read_text(encoding="utf-8"))
    for _, selectors, body, _ in base:
        if "a" in selectors:
            assert "text-decoration: none" in body


def test_looping_animations_stop_when_the_reader_asks_for_less_motion():
    """#679: a running run's dot pulsed for ten minutes under prefers-reduced-motion.

    The stopping rule has the same specificity as the looping one, so it has to
    come after it in the same file. Added to a block above, as in workbench.css
    before #679, it loses to the later rule and the animation keeps running.
    """
    looping = 0
    for path in sorted((ROOT / "web/static/css").glob("*.css")):
        rules = _style_rules(path.read_text(encoding="utf-8"))
        stops = [
            (selectors, end)
            for media, selectors, body, end in rules
            if re.search(r"prefers-reduced-motion\s*:\s*reduce", media)
            and re.search(r"(?:^|;)\s*animation\s*:\s*none\s*(?:;|$)", body)
        ]
        for _, selectors, body, end in rules:
            if not re.search(r"animation(?:-iteration-count)?\s*:[^;]*\binfinite\b", body):
                continue
            for selector in selectors:
                looping += 1
                assert any(
                    selector in stopped and stop_end > end for stopped, stop_end in stops
                ), f"{path.name}: {selector} keeps looping under reduced motion"
    assert looping, "no looping animation found: the stylesheet reader is broken"


def test_smooth_scrolling_only_when_the_reader_has_no_motion_preference():
    smooth = 0
    for path in sorted((ROOT / "web/static/css").glob("*.css")):
        for media, _, body, _ in _style_rules(path.read_text(encoding="utf-8")):
            if re.search(r"scroll-behavior\s*:\s*smooth", body):
                smooth += 1
                assert re.search(r"prefers-reduced-motion\s*:\s*no-preference", media), path.name
    assert smooth, "a reader with no preference still gets smooth scrolling"


# Every place where a script sets an example text: (script, variable) -> how
# often, and the field's tag and class in index.html or in the script itself.
# i18n.js sets it only on fields that have data-i18n-placeholder in the page.
SCRIPT_PLACEHOLDERS = {
    ("app.js", "topic"): (2, "textarea", "composer__input"),
    ("app.js", "input"): (1, "textarea", "attachment__edit-input"),
    ("byok_fields.js", "model"): (1, "input", "gate__input"),
    ("i18n.js", "node"): (1, None, None),
    ("result.js", "search"): (1, "input", "sources__search"),
}


def _script_placeholders(scripts: dict[str, str]) -> Counter:
    """How often each script sets a placeholder, by script and variable."""
    found = Counter()
    for name, source in scripts.items():
        for match in re.finditer(
                r"""([\w$.]*)(?:\.placeholder\s*=(?!=)"""
                r"""|\[["']placeholder["']\]\s*=(?!=)"""
                r"""|\.setAttribute\(\s*["']placeholder["'])"""
                r"""|(?<![\w$-])["']?placeholder["']?\s*:""", source):
            found[name, match.group(1) or ""] += 1
    return found


class _PlaceholderFields(HTMLParser):
    """The fields of a page that have an example text, each with its ancestors.

    An element is (tag, classes, id), and a field's path ends with the field.
    """

    def __init__(self, html: str):
        super().__init__()
        self.open: list[tuple[str, set[str], str]] = []
        self.fields: list[list[tuple[str, set[str], str]]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        element = (tag, set((attributes.get("class") or "").split()), attributes.get("id") or "")
        if tag in ("input", "textarea") and {"placeholder", "data-i18n-placeholder"} & attributes.keys():
            self.fields.append([*self.open, element])
        if tag not in ("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                       "source", "track", "wbr"):
            self.open.append(element)

    def handle_endtag(self, tag):
        for index in range(len(self.open) - 1, -1, -1):
            if self.open[index][0] == tag:
                del self.open[index:]
                return


def _selects(selector: str, path: list[tuple[str, set[str], str]]) -> bool:
    """Whether a selector of tags, classes and ids, with spaces between, is for the path's last element.

    Anything else, such as a state, doesn't count: the field isn't always in it.
    """
    def fits(compound: str, element: tuple[str, set[str], str]) -> bool:
        if not re.fullmatch(r"[\w-]*(?:[.#][\w-]+)*", compound):
            return False
        tag, classes, identifier = element
        return (re.match(r"[\w-]*", compound).group() in ("", tag)
                and set(re.findall(r"\.([\w-]+)", compound)) <= classes
                and set(re.findall(r"#([\w-]+)", compound)) <= {identifier})

    *outer, last = selector.split()
    if not fits(last, path[-1]):
        return False
    ancestors = iter(path[:-1])
    return all(any(fits(compound, element) for element in ancestors) for compound in outer)


def _fields_without_placeholder_rule(html: str, css: str) -> list[str]:
    """The page's fields with an example text that no ::placeholder rule outside @media is for."""
    selectors = [selector.removesuffix("::placeholder")
                 for media, selectors, _, _ in _style_rules(css) if not media
                 for selector in selectors if re.search(r"\S::placeholder$", selector)]
    return [f"<{path[-1][0]} id={path[-1][2]!r} class={' '.join(sorted(path[-1][1]))!r}>"
            for path in _PlaceholderFields(html).fields
            if not any(_selects(selector, path) for selector in selectors)]


def _page_css(html: str) -> str:
    return "\n".join((ROOT / f"web/static/css/{name}.css").read_text(encoding="utf-8")
                     for name in re.findall(r'<link rel="stylesheet" href="/static/css/([\w-]+)\.css">', html))


def test_every_field_with_an_example_text_has_a_placeholder_rule():
    """#1414: without a rule the browser picks its own grey, 3.65:1 on the dark theme.

    test_small_text_colours_reach_aa_contrast_in_both_palettes measures the
    colours of the rules that exist.
    """
    pages = {path.name: path.read_text(encoding="utf-8") for path in sorted((ROOT / "web").glob("*.html"))}
    assert _PlaceholderFields(pages["index.html"]).fields, "no field found: the page reader is broken"
    for name, html in pages.items():
        missing = _fields_without_placeholder_rule(html, _page_css(html))
        assert not missing, f"{name}: no ::placeholder rule for {', '.join(missing)}"

    scripts = {path.name: path.read_text(encoding="utf-8")
               for path in sorted((ROOT / "web/static/js").glob("*.js"))}
    listed = {place: count for place, (count, _, _) in SCRIPT_PLACEHOLDERS.items()}
    found = _script_placeholders(scripts)
    changed = [f"{script}: {variable or 'a field'}" for script, variable in sorted(found.keys() | listed.keys())
               if found[script, variable] != listed.get((script, variable), 0)]
    assert not changed, f"SCRIPT_PLACEHOLDERS doesn't match where scripts set a placeholder: {', '.join(changed)}"
    for (script, variable), (_, tag, class_name) in SCRIPT_PLACEHOLDERS.items():
        if tag is None:
            continue
        assert class_name in scripts[script] + INDEX, f"{script}: {variable} has another class now"
        missing = _fields_without_placeholder_rule(
            f'<{tag} class="{class_name}" placeholder="">', _page_css(INDEX))
        assert not missing, f"{script}: no ::placeholder rule for {variable}, {missing[0]}"


def test_a_field_without_a_placeholder_rule_is_found():
    """The readers behind the test above, on made-up fields."""
    css = ".a::placeholder, .box input::placeholder { color: red; }"
    page = '<div class="box"><br><input id="in"></div><textarea class="{}" id="new" placeholder="x"></textarea>'
    assert _fields_without_placeholder_rule(page.format("a"), css) == []
    assert _fields_without_placeholder_rule(page.format("b"), css) == ["<textarea id='new' class='b'>"]
    inside, outside = '<div class="box"><p><input placeholder="x"></p></div>', '<input placeholder="x">'
    assert _fields_without_placeholder_rule(inside, css) == []
    assert _fields_without_placeholder_rule(outside, css) == ["<input id='' class=''>"]
    # Neither rule applies to the field at all times
    for partial in ("@media print { .a::placeholder { color: red; } }",
                    ".a:disabled::placeholder { color: red; }"):
        assert _fields_without_placeholder_rule(page.format("a"), partial), partial

    for source in ('box.placeholder = t("x");', 'box.setAttribute("placeholder", "x");',
                   'box["placeholder"] = "x";'):
        assert _script_placeholders({"new.js": source}) == {("new.js", "box"): 1}, source
    assert _script_placeholders({"new.js": 'Object.assign(box, { placeholder: "x" });'}) == {("new.js", ""): 1}
    assert not _script_placeholders({"new.js": 'const x = { topic_placeholder: "x" }; box.placeholder == "x";'})


def test_a_toast_lasts_as_long_as_its_message_and_waits_for_the_pointer():
    """#819: a fixed 4.6 s left 10 English and 14 Chinese toasts unreadable."""
    node = shutil.which("node")
    assert node, "Node is required; missing execution is not a passing timing contract"
    script = Path(__file__).with_name("js") / "toast_timing_contract.mjs"
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS toast timing" in result.stdout


def test_toasts_never_take_a_click():
    """Text-only toasts stacked over a phone's short report must not block it.

    #219: a tap must reach the report. #819: the pointer may hold a toast, but only
    where a pointer can hover — so the base rule keeps `pointer-events: none` and the
    only rule that re-enables hit-testing sits inside that media query. The admin page
    has its own toast rules, so both sheets are checked.
    """
    sheets: dict[str, list[tuple[str, list[str], str, int]]] = {}
    for path in sorted((ROOT / "web/static/css").glob("*.css")):
        rules = _style_rules(path.read_text(encoding="utf-8"))
        if any(selectors == [".toast"] for _, selectors, _, _ in rules):
            sheets[path.name] = rules
    assert set(sheets) == {"workbench.css", "admin.css"}, set(sheets)

    for name, rules in sheets.items():
        base = [body for media, selectors, body, _ in rules
                if not media and selectors == [".toast"]]
        assert base, f"{name}: no base .toast rule"
        assert "pointer-events: none;" in base[0], (
            f"{name}: the base .toast rule must keep pointer-events: none")
        handovers = [(media, selectors) for media, selectors, body, _ in rules
                     if ".toast" in selectors and "pointer-events: auto" in body]
        assert len(handovers) == 1, (
            f"{name}: expected one hover rule that gives the toast pointer events, got {handovers}")
        assert "hover: hover" in handovers[0][0], (
            f"{name}: {handovers[0][1]} takes pointer events outside a hover query")

    for script in ("app.js", "admin.js"):
        body = (ROOT / "web/static/js" / script).read_text(encoding="utf-8").split(
            "function toast(", 1)[1].split("\n}\n", 1)[0]
        assert "<button" not in body, script


def test_forced_colours_keep_scores_and_selection_visible():
    """Forced colours can remove the only visible cues for a score, state or selection."""
    for sheet, rules in {
        "result": {
            ".dim__bar": r"border:\s*1px solid CanvasText;",
            ".dim__fill": r"background:\s*Highlight;",
        },
        "workbench": {
            ".runitem__state": r"forced-color-adjust:\s*none;",
            '.runitem[aria-current="true"]': r"border:\s*2px solid Highlight;",
        },
        "samples": {
            '.sample-card[aria-current="page"]': r"border:\s*2px solid Highlight;",
        },
    }.items():
        css = (ROOT / f"web/static/css/{sheet}.css").read_text(encoding="utf-8")
        forced = "\n".join(re.findall(
            r"@media\s*\(forced-colors:\s*active\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}", css,
        ))
        for selector, declaration in rules.items():
            rule = re.search(rf"{re.escape(selector)}\s*\{{([^{{}}]*)\}}", forced)
            assert rule and re.search(declaration, rule[1]), f"{selector} in {sheet}.css"


def test_the_main_pane_is_the_landmark_with_a_skip_link():
    """#696: the sidebar came first in the Tab order, so the main page now
    starts with a skip link that moves focus into #main, as the samples page
    does (#446)."""
    start = INDEX.index('<div class="workbench" id="workbench">')
    start += len('<div class="workbench" id="workbench">')
    first = re.search(r"<(\w+)[ >]", INDEX[start:]).group(1)
    assert first == "a", "the skip link is the first element in the workbench"
    link = re.search(r'<a class="workbench__skip"[^>]*>([^<]+)</a>', INDEX)
    assert link is not None, "no skip link found"
    assert 'href="#main"' in link.group(0)
    assert 'data-i18n="workbench_skip"' in link.group(0)
    assert link.group(1) == "Skip to the content"
    main = re.search(r'<main class="main" id="main"[^>]*>', INDEX)
    assert main is not None
    assert 'tabindex="-1"' in main.group(0), "following the link must move focus to #main"
    css = (ROOT / "web/static/css/workbench.css").read_text(encoding="utf-8")
    assert ".workbench__skip" in css
    assert ".workbench__skip:focus-visible" in css
    i18n = (ROOT / "web/static/js/i18n.js").read_text(encoding="utf-8")
    assert i18n.count("workbench_skip:") == 2
    assert 'workbench_skip: "Skip to the content"' in i18n
    assert 'workbench_skip: "\u8df3\u5230\u6b63\u6587"' in i18n
