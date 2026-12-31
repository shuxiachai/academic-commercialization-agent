"""Manually rebuild the public samples' link-preview PNGs and drawing manifest.

    uv run --group e2e python scripts/build_sample_cards.py

Requires the e2e group's Chromium (`playwright install chromium`) and a CJK
font: Heiti SC/PingFang SC on macOS, WenQuanYi Zen Hei on the project's Linux
image, or Microsoft YaHei/Noto Sans CJK SC. Actual fonts are recorded beside
the words. Everything comes from local public samples; all browser requests
are refused. This module is never imported by the application.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import crawlers, samples  # noqa: E402

FONT_STACK = ('Arial, "Liberation Sans", "Heiti SC", "PingFang SC", '
              '"WenQuanYi Zen Hei", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif')
MAX_BYTES = 300_000
_BRAND = crawlers.SAMPLE_CARDS.parent / "aca-mark.svg"
_CJK = re.compile(r"[\u3400-\u9fff]")


def card_html(words: dict[str, str]) -> str:
    """Only the manifest's escaped words are drawn; the mark is a local SVG."""
    def text(key: str, tag: str = "div") -> str:
        return f'<{tag} class="{key}" data-word="{key}">{html.escape(words[key])}</{tag}>' if words[key] else ""

    conclusion = (f'<section class="conclusion-box">{text("conclusion_label")}{text("conclusion")}</section>'
                  if words["conclusion"] else "")
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; width: 1280px; height: 640px; }}
body {{ font-family: {FONT_STACK}; color: #f1f5f9; background: #0f172a; }}
.card {{ position: relative; width: 1280px; height: 640px; padding: 44px 56px;
    background: radial-gradient(ellipse at 100% 0%, #17394a 0%, #0f172a 65%);
    border-top: 8px solid #2dd4bf; }}
header {{ display: flex; align-items: center; gap: 20px; height: 56px; }}
header svg {{ width: 56px; height: 56px; flex: none; }}
.brand {{ font-size: 30px; font-weight: 600; }}
.kind {{ position: absolute; top: 145px; left: 56px; color: #5eead4;
    font-size: 28px; font-weight: 600; }}
.title {{ position: absolute; top: 202px; left: 56px; width: 738px;
    font-size: 64px; line-height: 1.1; font-weight: 700; overflow-wrap: anywhere; margin: 0; }}
.figures {{ position: absolute; top: 180px; right: 56px; width: 360px;
    padding: 20px 0 20px 28px; border-left: 2px solid #395368; }}
.score_label {{ font-size: 28px; color: #cbd5e1; }}
.score {{ font-size: 66px; line-height: 1.4; font-weight: 700; letter-spacing: -2px; color: #5eead4;
    white-space: nowrap; }}
.readiness {{ font-size: 28px; line-height: 1.4; color: #e2e8f0; }}
.conclusion-box {{ position: absolute; top: 462px; left: 56px; right: 56px;
    padding-left: 20px; border-left: 4px solid #fbbf24; }}
.conclusion_label {{ font-size: 25px; line-height: 1.4; color: #cbd5e1; }}
.conclusion {{ font-size: 32px; line-height: 1.4; color: #fef3c7; }}
.notice {{ position: absolute; bottom: 34px; left: 56px; right: 56px;
    font-size: 26px; line-height: 1.25; color: #cbd5e1; }}
</style></head><body><article class="card">
<header>{_BRAND.read_text(encoding="utf-8")}{text("brand")}</header>
{text("kind")}{text("title", "h1")}
<section class="figures">{text("score_label")}{text("score")}{text("readiness")}</section>
{conclusion}{text("notice")}</article></body></html>"""


def checked_fonts(fonts: list[dict], word: str) -> list[str]:
    """Reject empty glyph delivery and the platform's missing-glyph face."""
    drawn = [font["familyName"] for font in fonts if font["glyphCount"] > 0]
    if not drawn or any(name.lower().replace(" ", "") in ("lastresort", "tofu") for name in drawn):
        raise ValueError(f"Missing glyphs for {word!r}; install a font listed in FONT_STACK")
    return drawn


def inspect_drawing(page, words: dict[str, str]) -> list[str]:
    """Fail rather than commit a clipped picture or silently missing Chinese."""
    problems = page.evaluate("""() => {
      const nodes = [...document.querySelectorAll('[data-word]')];
      const limits = {brand: 56, kind: 48, title: 220, score_label: 50,
        score: 100, readiness: 85, conclusion_label: 40, conclusion: 50, notice: 40};
      return nodes.filter(node => {
        const r = node.getBoundingClientRect();
        return r.x < 0 || r.y < 0 || r.right > 1224 || r.bottom > 606 ||
          r.height > limits[node.dataset.word] || node.scrollWidth > node.clientWidth;
      }).map(node => node.dataset.word);
    }""")
    if problems:
        raise ValueError(f"Card text overflows: {', '.join(problems)}; adjust the layout before rebuilding")
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send("DOM.enable")
        cdp.send("CSS.enable")
        root = cdp.send("DOM.getDocument")["root"]["nodeId"]
        families = set()
        for key, word in words.items():
            if not word:
                continue
            node = cdp.send("DOM.querySelector", {"nodeId": root, "selector": f'[data-word="{key}"]'})["nodeId"]
            fonts = cdp.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
            families.update(checked_fonts(fonts, word))
        # Inspect each Chinese character separately: a Latin font rendering
        # the numbers beside an empty Chinese title must not satisfy this.
        for character in sorted(set(_CJK.findall("".join(words.values())))):
            page.evaluate("""character => {
              const probe = document.createElement('span'); probe.id = 'glyph-probe';
              probe.style.cssText = 'position:absolute;left:0;top:0;font-size:32px';
              probe.textContent = character; document.body.append(probe);
              return probe.getBoundingClientRect().width;
            }""", character)
            root = cdp.send("DOM.getDocument")["root"]["nodeId"]
            node = cdp.send("DOM.querySelector", {"nodeId": root, "selector": "#glyph-probe"})["nodeId"]
            fonts = cdp.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
            families.update(checked_fonts(fonts, character))
            page.locator("#glyph-probe").evaluate("node => node.remove()")
        return sorted(families)
    finally:
        cdp.detach()


def build(output: Path) -> None:
    # Keep the optional dependency out of normal imports and default tests.
    from playwright.sync_api import sync_playwright

    manifest = {"size": list(crawlers.SAMPLE_CARD_SIZE), "font_stack": FONT_STACK, "samples": {}}
    pictures = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 640}, device_scale_factor=1)
            requests = []

            def refuse(route):
                requests.append(route.request.url)
                route.abort()

            page.route("**/*", refuse)
            for entry in samples.list_samples():
                words = crawlers.sample_card_words(entry)
                page.set_content(card_html(words))
                page.evaluate("document.fonts.ready")
                fonts = inspect_drawing(page, words)
                picture = page.screenshot(type="png", animations="disabled")
                if len(picture) >= MAX_BYTES:
                    raise ValueError(f"{entry['slug']}: {len(picture)} bytes; keep the PNG below {MAX_BYTES}")
                if requests:
                    raise ValueError(f"The local card tried to fetch external resources: {requests}")
                pictures[entry["slug"]] = picture
                manifest["samples"][entry["slug"]] = {
                    "words": words, "fonts": fonts, "sha256": hashlib.sha256(picture).hexdigest(),
                }
        finally:
            browser.close()
    # Validate the whole batch before touching committed files. Write the
    # manifest last, so it never claims an image that has not been written.
    output.mkdir(parents=True, exist_ok=True)
    for slug, picture in pictures.items():
        (output / f"{slug}.png").write_bytes(picture)
        print(f"{slug}.png: {len(picture):,} bytes")
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=crawlers.SAMPLE_CARDS,
                        help="Output directory (defaults to web/static/brand/samples)")
    build(parser.parse_args().output)
