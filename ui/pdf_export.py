"""pdf_export — reportlab PDF generation from markdown reports.

Font strategy, in priority order:
  1. An embedded TrueType face for the language (viewer-independent)
  2. A reportlab CID font — renders in Acrobat, but Chrome/Edge show empty
     glyphs because CID fonts are referenced, not embedded
  3. Helvetica, which has no CJK coverage at all

Step 1 is what makes CJK reports readable everywhere, so the candidate list
below covers Windows, Linux and macOS font locations.
"""

import html as _html
import math
import re
import zlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

# Bounded single-process stripes avoid one permanent lock per capability URL.
# A collision only serializes unrelated exports; multi-replica coordination is
# deliberately outside this deployment's file/ownership contract.
_PDF_CACHE_LOCKS = tuple(Lock() for _ in range(32))


def pdf_cache_lock(run_dir: Path):
    return _PDF_CACHE_LOCKS[hash(str(run_dir.resolve())) % len(_PDF_CACHE_LOCKS)]


def pdf_cache_complete(path: Path) -> bool:
    """Reject obvious legacy torn caches, not validate PDF semantics or freshness."""
    try:
        with path.open("rb") as handle:
            header = handle.read(5)
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 2048))
            return header == b"%PDF-" and handle.read().rstrip().endswith(b"%%EOF")
    except FileNotFoundError:
        return False

#: Written into the document information of a PDF that opens with the
#: decision-conclusion card. A report exported before the card existed is
#: complete and has none; this is how the endpoint tells the two apart.
DECISION_CARD_MARK = "decision-card:v1"

#: Written into the document information when the first page states that the
#: saved report belongs to a run whose recorded terminal state is failed.
#: It is independent of DISPLAY_MARK so that changing display rules does not
#: make a failed-state cache current. The cached notice is kept only while the
#: run reads as failed.
FAILED_STATUS_MARK = "run-status:failed:v1"

#: Written into the document information of every PDF, naming the rules its
#: pages were drawn by: the display rules of its text (report_display.py) and,
#: since v3, this module's own page (the first page's summary, the header and
#: footer, the reference list's links). An export is cached beside the report
#: for good, so one made before a rule existed keeps the old pages: a PDF of
#: a Chinese report saved under English headings, exported before the
#: heading table, would have kept those headings after it. Raise the number
#: when either changes what a saved report is shown as.
#:
#: v3 (2026-11-21): source types in words, the mode codes in words, no
#: " - Google Patents", the summary, header, footer, metadata and links.
#: v4 (2026-11-21): the card quotes the list a passage ending with a colon
#: introduces; the first step starts with a capital; a TRL is a level and a
#: score ("Technology readiness · TRL 7", with where 7.3 comes from).
#: v5 (2026-11-29): ordered lists keep their numbers in the PDF body and nested
#: lists indent per depth.
#: v6 (2026-11-30): h4-h6 headings keep their text and inline formatting in
#: the PDF body and are drawn in the level-three style.
#: v7 (2026-12-06): citation codes link to their named reference destinations.
#: v8 (2026-12-09): a list that starts on the line after a sentence is a list,
#: as in the web report, not part of the sentence.
#: v9 (2026-12-13): under a DEFER or NO_GO conclusion the summary's first step
#: is the gated plan's first gate, or the route led as the route if the
#: decision is to proceed.
#: v10 (2026-12-15): PDF viewers receive the report language and display its title.
#: v11: Korean and German scope sentences, mode words and missing-evidence
#: terms, including the decision card's quotes.
#: v12: the first step can give a route that declines directly, and the
#: summary skips restated approved success criteria.
#: v13: Portuguese, Hindi, Russian and Arabic scope sentences, mode words and
#: "not established", with new French words for the last; the decision card
#: reads conclusion lines in more languages and a GO limited to a small pilot
#: as conditional; the summary finds the first step in French, Korean, Hindi
#: and German plans.
#: v14: the summary reads Russian and Arabic plans: the route, the first gate
#: of a Russian gate table, and past the assessment-mode line.
#: v15: an exponent is written with "^" ("10⁻³" as "10^-3", which was "103" in
#: Chinese, Japanese and Korean PDFs), in the page header too; list items
#: there, and the decision card's, have a mark, "·".
#: v16: a table's columns take the width their text needs, at least that of
#: their longest word, where all had the same width.
#: v17: a Chinese or Japanese line no longer starts with "，", "；", "：" or
#: another closing mark that reportlab does not know (_CJK_LINE_END_MARKS).
#: v18: a heading stays on the page where the block under it starts, and is
#: no longer the last thing on a page.
#: v19: the brief's step row is labelled by what it holds: the first gate
#: ("First thing to settle" / "先要确认的事"), the preferred route
#: ("Preferred route" / "首选路线"), or a first step.
#: v20: the summary says what the automated checks found ("Automated checks" /
#: "自动检查"), after the source counts.
#: v21: the Chinese dash "——" stays when the embedded face has "—", in the
#: body, the decision card, the summary and the page header.
#: v22: the notes a writer left above the title of a report saved before the
#: worker cut them are left out, here and in the decision card's reading.
#: v23: under the summary score, where a run was given an asset, the first
#: page says the score rates the technology in the topic, not that asset.
#: v24: code with a character that Courier does not have, such as Chinese, is
#: set in the report's own face, where it was a row of black boxes.
#: v25: a Russian report is set in an embedded face that has Cyrillic letters,
#: where its headings and text were black boxes.
#: v26: an uploaded paper's placeholder DOI link is shown as a phrase with no
#: link, without the sentence explaining the placeholder identifier.
#: v27: a patent dated 1 January with only that publication year in its note
#: shows the year alone ("Published: 2017." / "发布：2017").
#: v28: source types guessed from URL shape show unverified wording when their
#: note matches.
#: v29: when patent pages could not be read, the reference list says how many
#: failed and names their source ids.
#: v30: a Traditional Chinese report shows Chinese reference labels,
#: "個人發明人", and Traditional Chinese credibility notes.
#: v31: reports show which A1 paper fields the uploader corrected, below the
#: references.
#: v31, too: the decision card reads GO with pending, assuming, only after, a
#: limited or small pilot, 须先, 在…后 or 完成…后 as conditional, and GO
#: followed by once as no conclusion.
#: v31, too: the brief names the route from a line such as "Preferred route: license
#: it. Reasons:", not the first reason below it.
#: v32: the brief labels the scorecard's first opportunity, when the report
#: names no step, "An opportunity on the scorecard", not "First recommended step".
#: v33: the decision card reads Traditional Chinese conclusions written with
#: 啓, 絶, 証, 録 or 祇 the same as with 啟, 絕, 證, 錄 or 只.
#: v35: removing citations from the brief leaves no empty brackets or extra spaces.
#: v36: the decision card reads more English and French conditions on a GO, such
#: as "on the condition that", "provided" and "à la condition que", as conditional.
#: v36: the decision card reads a Spanish, Portuguese, Italian, German, French or
#: Russian conclusion that goes on with a condition or a reason.
#: v36: the decision card says no clear conclusion was found, not that the report has none.
#: v36: when the quality review falls back, the PDF's automated-checks line says
#: the reviewer did not complete and the writer draft was delivered unchanged.
#: v36: a group of citations goes off the brief in one piece, so that no comma,
#: semicolon or 、 is left between the codes: "([A1]; [P2])" gives "Costs fell.".
#: v36: the brief finds the summary sentence, the route and the first gate of a
#: Traditional Chinese report.
#: v37: the brief reads more Japanese and Chinese gate labels and the step
#: after a bold label, and skips Japanese sentences introducing the report.
#: v38: the brief skips report openings in more languages and reads Hindi
#: sentence ends, and the automated-checks line warns on Source coverage when
#: any evidence domain returned zero sources even though no search failed.
#: v39: a conclusion, reason or condition longer than the decision card quotes
#: ends with "…", after a word where a space is near, not at the 600th character
#: with no sign of a cut.
#: Also in v39, the brief keeps a bracket remark after a bold gate label as part of the
#: name, strips a colon/dash/arrow separator, ignores a label with only a
#: bracket after it, and recognizes Milestone/Meilenstein/Hito/Marco/Этап/
#: المرحلة/단계/里程碑 gate labels.
#: v40: the brief skips French, Spanish and Hindi sentences about the report itself
#: and reads "Itinéraire principal" and a Hindi label closed by "।".
#: v41: the decision card finds the conclusion of a Hindi report and of a French one
#: that names the mode, and takes a GO beside a conditional GO as a conditional GO.
#: v42: a Hindi report shows the patent disclaimer in Hindi instead of English.
#: v43: the decision card lists the points that the conclusion's paragraph numbers
#: "(1) ... (2) ...", not only the first two sentences after the conclusion, and
#: words every list entry as the report does ("GO / NO-GO").
#: v44: the note that counts the unread patent pages is in the report's language
#: for ten more languages, not only in English and Chinese.
#: v45: the automated-checks line names the checks that do not cover the report
#: apart from those that could not give a result.
#: v46: the brief skips the Spanish and Arabic mode and decision-owner lines and
#: reads "Ruta de comercialización primaria", "المسار التجاري الأساسي" and "البوابة 1".
#: v47: where the brief's summary sentence only repeats the reader's input, the
#: first sentence of the summary with a citation is shown instead.
#: v48: the decision card reads Chinese advice with its code in brackets, such as
#: "不建议许可（NO-GO）" and "建议推进（GO）".
#: v49: simplified Chinese mode words drop a repeated bracketed copy such as
#: "决策支持（决策支持）".
#: v50: the brief keeps a source ID group when the sentence depends on it
#: (after 只有/仅有/僅有/来自/來自/根据/根據 or by/from/in/per/see, or before 的).
#: v51: the brief reads a gate named with a letter ("Gate A") and the Korean
#: "게이트" as the first step.
#: v52: the brief skips German, Portuguese, Russian and Chinese opening lines,
#: reads inline gate steps and italic gate names, and recognizes G1/G2 gates.
#: v53: the list of sources has the labels, kinds of source and credibility of
#: the other ten report languages.
#: v54: the brief skips English missing-context and Japanese mode/owner lines,
#: and reads Japanese gate tables headed 必要なエビデンス.
#: v55: where the conclusion asked for can't be read, the brief's first step is
#: chosen as under DEFER.
#: v56: the brief reads the French "Route primaire" and gate tables headed "Jalon"
#: or "Porte", and passes over a list entry that is only a quotation.
DISPLAY_MARK = "report-display:v56"

_REPORT_LANGUAGE_TAGS = {
    "English": "en",
    "Simplified Chinese": "zh-CN",
    "Traditional Chinese": "zh-TW",
    "Japanese": "ja",
    "Korean": "ko",
    "German": "de",
    "French": "fr",
    "Spanish": "es",
    "Italian": "it",
    "Portuguese": "pt",
    "Russian": "ru",
    "Arabic": "ar",
    "Hindi": "hi",
}

# The marks live in the document information's Keywords. Until v3 they were
# its Subject, which a reader's document properties show as the PDF's subject:
# "report-display:v2 decision-card:v1". A mark is looked for there and
# nowhere else, so report text that happened to contain one cannot pass for it.
_KEYWORDS = re.compile(rb"/Keywords\s*\(([^)]*)\)")


def _marks(path: Path) -> set[str]:
    """The marks a cached export carries; none when it cannot be read."""
    try:
        data = path.read_bytes()
    except OSError:
        return set()
    found = _KEYWORDS.search(data)
    return set(found.group(1).decode("ascii", "replace").split()) if found else set()


def pdf_carries_decision_card(path: Path) -> bool:
    """Whether a cached export was built with the card. A read fault is "no": rebuild."""
    return DECISION_CARD_MARK in _marks(path)


def pdf_carries_failed_status(path: Path) -> bool:
    """Whether a cached export states that its run's recorded state is failed."""
    return FAILED_STATUS_MARK in _marks(path)


def pdf_carries_display(path: Path) -> bool:
    """Whether a cached export was drawn by the current display rules. A read fault is "no"."""
    return DISPLAY_MARK in _marks(path)


# Reportlab built-in CID fonts — no font file needed, cross-platform.
# Resolved via pdfmetrics.registerFont(UnicodeCIDFont(...)) in _resolve_font.
_CID_FONT_MAP: dict[str, str] = {
    "Simplified Chinese":  "STSong-Light",
    "Traditional Chinese": "MSung-Light",
    "Japanese":            "HeiseiKakuGo-W5",
    "Korean":              "HYGoThic-Medium",
}

# Embedded TrueType candidates per language, tried in order.
_TTF_CANDIDATES: dict[str, list[str]] = {
    "Simplified Chinese": [
        # Windows
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        # Linux (Ubuntu / Debian / Fedora / Alpine).
        # The Noto entries are kept for distributions that ship a TrueType
        # build, but Debian's fonts-noto-cjk is OpenType/CFF and TTFont
        # rejects it ("postscript outlines are not supported"), so the
        # WenQuanYi entry below is what actually resolves there — and is
        # what the container image installs.
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
    ],
    "Traditional Chinese": [
        # Windows
        "C:/Windows/Fonts/msjh.ttc",
        "C:/Windows/Fonts/mingliu.ttc",
        # Linux
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
    ],
    "Japanese": [
        # Windows
        "C:/Windows/Fonts/YuGothM.ttc",
        "C:/Windows/Fonts/meiryo.ttc",
        "C:/Windows/Fonts/msgothic.ttc",
        # Linux. WenQuanYi last: it is a Chinese face, but it carries the full
        # kana and Hangul ranges and is TrueType, so it is the one that resolves
        # on Debian where the Noto build is OpenType/CFF and TTFont rejects it.
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
        "/Library/Fonts/Osaka.ttf",
    ],
    "Korean": [
        # Windows
        "C:/Windows/Fonts/malgun.ttf",
        "C:/Windows/Fonts/gulim.ttc",
        # Linux. WenQuanYi last, for the same reason as the Japanese list: it
        # covers Hangul and is TrueType, so it resolves on Debian.
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    ],
    # Helvetica, the fallback, has no Cyrillic: a Russian report was a row of
    # black boxes. DejaVu Sans has the letters and "•", "₽" and "≥" too, and
    # is what the container image installs (fonts-dejavu-core). WenQuanYi
    # last: it has the letters, so the text is readable, but no "•" or "₽".
    "Russian": [
        # Windows
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/tahoma.ttf",
        # Linux (Debian and Ubuntu / Fedora / Arch)
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
    ],
}

_EMBEDDED_FONT_PREFIX = "Embedded-"
_FALLBACK_FONT = "Helvetica"


def _embedded_font_name(font_path: str) -> str:
    """The name a font file is registered under, one of its own for each file.

    ReportLab's registry is one for the whole process and keeps the first
    font registered under a name. While every embedded font was "EmbeddedCJK",
    a server that had exported a Russian report first would have drawn every
    later Chinese one in DejaVu Sans, which has none of its characters.
    """
    stem = re.sub(r"[^A-Za-z0-9]", "", Path(font_path).stem)
    return f"{_EMBEDDED_FONT_PREFIX}{stem}-{zlib.crc32(font_path.encode('utf-8')):08x}"


def _is_embedded_font(font_name: str) -> bool:
    """Whether _resolve_font() returned a font file it embeds, not a CID or built-in face."""
    return font_name.startswith(_EMBEDDED_FONT_PREFIX)

# Characters that Microsoft YaHei (and most CJK faces) have no glyph for.
# Without this, a paper reporting "CO₂" or an en-dash range renders as blank
# boxes even though the surrounding CJK text is fine.
# Subscript/superscript digits → plain digits; every dash variant → hyphen-minus.
_UNICODE_FIX = str.maketrans(
    "₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹‐‑‒―−–—",
    "01234567890123456789-------",
)

# The same, keeping the em dash: WenQuanYi Zen Hei has it, and a Chinese
# "——" is that character twice, not two hyphens. _drawable asks the face.
_UNICODE_FIX_KEEP_EM_DASH = str.maketrans(
    "₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹‐‑‒―−–",
    "01234567890123456789------",
)

# An exponent keeps its meaning only while it stands apart from its number:
# digit for digit, "10⁻³ S/cm" became "10■3" in Helvetica and "103" in
# WenQuanYi Zen Hei, which draws nothing for the superscript minus, and "10⁶"
# became "106". After a digit, or a subscript one ("SO₄²⁻"), the run is written
# with "^"; after a letter it reads as before ("m³" → "m3", "cm⁻²" → "cm-2").
_EXPONENT = re.compile(r"(?<=[0-9₀-₉])[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+")
_SUPERSCRIPT_SIGNS = str.maketrans("⁺⁻", "+-")


def _font_glyphs(font_name: str):
    """An embedded face's character map, or None for a built-in or CID face."""
    from reportlab.pdfbase import pdfmetrics

    try:
        return pdfmetrics.getFont(font_name).face.charToGlyph
    except (AttributeError, KeyError):
        return None


def _font_has(font_name: str, character: str) -> bool:
    """Whether an embedded face lists `character`; built-in and CID faces list none."""
    glyphs = _font_glyphs(font_name)
    return glyphs is not None and ord(character) in glyphs


def _drawable(text: str, font_name: str = "") -> str:
    """`text` in characters the export's face can draw, numbers unchanged in value.

    The em dash stays when the embedded face has it, so a Chinese "——" prints
    as written; a face without it, and the built-in and CID faces that list no
    characters to ask about, keep the hyphen, so English PDFs do not change."""
    marked = _EXPONENT.sub(lambda run: "^" + run.group(), text)
    table = _UNICODE_FIX_KEEP_EM_DASH if _font_has(font_name, "—") else _UNICODE_FIX
    return marked.translate(_SUPERSCRIPT_SIGNS).translate(table)


def _code_font(text: str, body_font: str) -> str:
    """The face for a piece of code: Courier when it has every character, else the body's.

    Courier is a built-in face with the Windows Latin characters only, so
    Chinese code was printed as black boxes. Beside Helvetica, which has no
    more characters than Courier, code stays in Courier.
    """
    if body_font == _FALLBACK_FONT:
        return "Courier"
    try:
        text.encode("cp1252")
    except UnicodeEncodeError:
        return body_font
    return "Courier"


def _resolve_font(output_language: str) -> str:
    """Register and return the best available font name for this language.

    Falls through embedded TrueType → CID → Helvetica. Returns the name the
    caller should pass to reportlab styles.
    """
    from reportlab.pdfbase import pdfmetrics

    for font_path in _TTF_CANDIDATES.get(output_language, []):
        if not Path(font_path).is_file():
            continue
        try:
            from reportlab.pdfbase.ttfonts import TTFont
            font_name = _embedded_font_name(font_path)
            pdfmetrics.registerFont(TTFont(font_name, font_path))
            return font_name
        except Exception:
            continue    # corrupt or unsupported face — try the next candidate

    cid_name = _CID_FONT_MAP.get(output_language, "")
    if cid_name:
        try:
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            pdfmetrics.registerFont(UnicodeCIDFont(cid_name))
            return cid_name
        except Exception:
            pass

    return _FALLBACK_FONT


def _bullet(font_name: str) -> str:
    """The mark of an unordered list item: "•", or "·" in an embedded face without it.

    WenQuanYi Zen Hei, the container's CJK face, has no U+2022 and draws
    nothing for it. Every CJK face has U+00B7. The built-in and CID fonts
    list no glyphs to ask about and keep "•"."""
    glyphs = _font_glyphs(font_name)
    if glyphs is None:
        return "•"
    return "•" if ord("•") in glyphs else "·"


#: Marks that never start a line of Chinese or Japanese, beside those reportlab knows.
_CJK_LINE_END_MARKS = "，；：！？》”’％"


def _keep_marks_at_line_ends() -> None:
    """Have reportlab end a Chinese or Japanese line with these marks, not start the next.

    Its cjkFragSplit() lets one mark hang past the end of a full line when the
    mark is in ALL_CANNOT_START, a module value with no parameter or style to
    set it by. Read in reportlab 4.5.1, the list has "、", "。" and "）" but not
    the full-width comma, so a line could start with one. Only paragraphs with
    `wordWrap="CJK"` are broken by it. Marks already there are not added again,
    so any number of PDFs extends it once.
    """
    from reportlab.platypus import paragraph

    paragraph.ALL_CANNOT_START += "".join(
        mark for mark in _CJK_LINE_END_MARKS if mark not in paragraph.ALL_CANNOT_START)


def _build_styles(font_name: str, cjk_wrap: bool = False) -> dict:
    """Build the paragraph styles and palette used by the story builder.

    `cjk_wrap` breaks lines between characters, as Chinese and Japanese are
    set. Without it a Chinese paragraph broke only at its rare spaces: a line
    ran on to "kV技术" and the next began "[A8]。", leaving half a line empty.
    """
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors

    if cjk_wrap:
        _keep_marks_at_line_ends()

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#1a1a1a")
    H1C   = colors.HexColor("#111827")
    H2C   = colors.HexColor("#1e293b")
    H3C   = colors.HexColor("#374151")
    TH_BG = colors.HexColor("#f8fafc")
    GRID  = colors.HexColor("#d1d5db")

    def _s(name, size, mult=1.55, col=DARK, sb=0, sa=5, li=0, keep=0):
        return ParagraphStyle(name, fontName=font_name, fontSize=size,
                              leading=size * mult, textColor=col,
                              spaceBefore=sb, spaceAfter=sa, leftIndent=li,
                              keepWithNext=keep,
                              wordWrap="CJK" if cjk_wrap else None)

    return {
        "font":  font_name,
        "LINK":  "#1d4ed8",
        # A heading moves to the next page with the block that follows it.
        "H1":    _s("H1",   14,   col=H1C, sb=0,  sa=8, keep=1),
        "H2":    _s("H2",   12,   col=H2C, sb=12, sa=4, keep=1),
        "H3":    _s("H3",   10.5, col=H3C, sb=9,  sa=4, keep=1),
        "Body":  _s("Body", 10,   sb=0,  sa=4),
        "LI":    _s("LI",   10,   sb=0,  sa=2, li=8),
        "TH":    _s("TH",   8.5,  sb=0,  sa=0),
        "TD":    _s("TD",   8.5,  sb=0,  sa=0),
        "Mono":  _s("Mono", 8,    sb=0,  sa=3),
        "BLUE":  BLUE,
        "GRID":  GRID,
        "TH_BG": TH_BG,
    }


#: The width a paragraph is set in: A4 less the two 2 cm margins and the
#: frame's 6 pt padding on each side (SimpleDocTemplate's defaults).
_TEXT_WIDTH_PT = (21.0 - 4.0) / 2.54 * 72 - 12

# A web address in the report's text. evidence.py ends every reference entry
# with one, and the PDF showed them as text: nothing to click, and a long
# one broken wherever the line ran out ("…/US20|230123456A1…").
_URL = re.compile(r"https?://[^\s<>\"]+")
# What may follow an address in prose and is not part of it.
_URL_TAIL = ".,;:!?'\""
_PLACEHOLDER = re.compile("\x00(\\d+)\x00")
_TRAILING_PLACEHOLDER = re.compile("\x00(\\d+)\x00\\s*$")
# The same marker shape the web report links (result.js renderInline): ASCII
# square brackets around one code or comma-separated codes, e.g. [A1] or
# [A1, P2]. Parentheses, semicolons, full-width brackets and lower-case codes
# stay plain text, as they do on the web.
_CITATION_RUN = re.compile(r"\[([APM]\d+(?:\s*,\s*[APM]\d+)*)\]")
_CITATION_CODE = re.compile(r"[APM]\d+")
# evidence.py writes one reference per Markdown line in this form.
_REFERENCE_ENTRY_START = re.compile(r"^\[([APM]\d+)\]\s+")
# Where an address may be broken across lines: after "/", "-" or "?". A run of
# them stays together ("https://").
_URL_PIECES = re.compile(r"[^/?-]*[/?-]+|[^/?-]+")


# Where a table cell's line may end, by the rules reportlab breaks lines with:
# at a space other than a no-break one, and in Chinese and Japanese (its
# wordWrap="CJK") at any space and before and after each character from U+3000 on.
_PIECES = re.compile(r"(?P<space>[^\S\xa0]+)|(?P<word>(?:\S|\xa0)+)")
_CJK_PIECES = re.compile(r"(?P<space>\s+)|(?P<wide>[\u3000-\U0010ffff])|(?P<word>[^\s\u3000-\U0010ffff]+)")


def _split_url(text: str) -> tuple[str, str]:
    """An address as matched, less what follows it in a sentence."""
    url = text.rstrip(_URL_TAIL)
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return url, text[len(url):]


def wrap_url(url: str, font_name: str, font_size: float, width: float) -> list[str]:
    """`url` as lines no wider than `width`, broken only after "/", "-" or "?".

    A piece with no such place in it that is still wider than a line is cut
    where the line ends, the one case left where nothing else fits.
    """
    from reportlab.pdfbase.pdfmetrics import stringWidth

    def fits(text: str) -> bool:
        return stringWidth(text, font_name, font_size) <= width

    lines: list[str] = []
    line = ""
    for piece in _URL_PIECES.findall(url):
        if fits(line + piece):
            line += piece
            continue
        if line:
            lines.append(line)
        while not fits(piece) and len(piece) > 1:
            cut = len(piece) - 1
            while cut > 1 and not fits(piece[:cut]):
                cut -= 1
            lines.append(piece[:cut])
            piece = piece[cut:]
        line = piece
    if line:
        lines.append(line)
    return lines


def _cell_widths(paragraph) -> tuple[float, float]:
    """The widths of a table cell's longest unbreakable piece and of all its text.

    Both are measured in the font and size each part is drawn in: a heading or
    code inside a cell has its own. A piece ends where reportlab may end a
    line: at a space, and under `wordWrap="CJK"` also around every character
    from U+3000 on, so a Chinese or Japanese piece is one character or a run
    of Latin text between them.
    """
    from reportlab.pdfbase.pdfmetrics import stringWidth

    pieces = _CJK_PIECES if paragraph.style.wordWrap == "CJK" else _PIECES
    longest = piece = total = 0.0
    for frag in paragraph.frags:
        if hasattr(frag, "lineBreak"):
            piece = 0.0
        for found in pieces.finditer(frag.text):
            width = stringWidth(found.group(), frag.fontName, frag.fontSize)
            total += width
            if found.lastgroup == "space":
                piece = 0.0
                continue
            # A piece may run on through several frags: "[", a link and "]".
            piece = width if found.lastgroup == "wide" else piece + width
            longest = max(longest, piece)
            if found.lastgroup == "wide":
                piece = 0.0
    return longest, total


def _column_widths(needed: list[float], text: list[float], width: float) -> list[float]:
    """`width` divided over a table's columns, all of it.

    `needed` is what each column takes to keep its longest word whole, `text`
    how much text its cells hold beyond that word. The width the longest words
    leave is shared by the square root of `text`, so one long cell does not
    take everything, and equally when every cell already fits on one line.
    When the longest words alone do not fit, the columns that need least are
    served first and none gets more than an equal share of what is left.
    """
    left = width - sum(needed)
    if left < 0:
        widths = [0.0] * len(needed)
        left = width
        for served, column in enumerate(sorted(range(len(needed)), key=needed.__getitem__)):
            widths[column] = min(needed[column], left / (len(needed) - served))
            left -= widths[column]
        return widths
    weights = [math.sqrt(amount) for amount in text]
    if not any(weights):
        weights = [1.0] * len(needed)
    return [least + left * weight / sum(weights) for least, weight in zip(needed, weights, strict=True)]


def _make_story_parser(
    styles: dict,
    reference_codes=(),
    anchored_references=None,
    discovered_references=None,
):
    """Return an _HtmlToStory instance bound to the given styles.

    The parser class is defined here rather than at module scope because it
    closes over reportlab flowables that are imported lazily — keeping the
    import cost out of module load, which matters for the CLI paths.
    """
    from html.parser import HTMLParser
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        Paragraph, Spacer, Table, TableStyle, HRFlowable,
    )

    nested_list_step_pt = 12
    max_list_depth = 10
    li_styles: dict[int, ParagraphStyle] = {0: styles["LI"]}

    def _li_style(depth: int) -> ParagraphStyle:
        depth = max(0, min(depth, max_list_depth))
        style = li_styles.get(depth)
        if style is None:
            base = styles["LI"]
            style = ParagraphStyle(
                f"LI_{depth}",
                parent=base,
                leftIndent=base.leftIndent + nested_list_step_pt * depth,
            )
            li_styles[depth] = style
        return style

    class _OutlineParagraph(Paragraph):
        def split(self, availWidth, availHeight):  # noqa: N802 - reportlab's names
            parts = super().split(availWidth, availHeight)
            if parts and hasattr(self, "_outline_title"):
                parts[0]._outline_title = self._outline_title
                if hasattr(self, "_outline_key"):
                    parts[0]._outline_key = self._outline_key
            return parts

    def link(url: str, shown: str) -> str:
        return f'<a href="{_html.escape(url, quote=True)}" color="{styles["LINK"]}">{shown}</a>'

    bullet = _bullet(styles["font"])
    reference_codes = frozenset(reference_codes)
    anchored_references = anchored_references if anchored_references is not None else set()

    def citation_link(code: str) -> str:
        return f'<a href="#reference-{code}" color="{styles["LINK"]}">{code}</a>'

    def cited_text(text: str) -> str:
        """Escape text and link only known codes inside web-shaped markers."""
        pieces: list[str] = []
        last = 0
        for marker in _CITATION_RUN.finditer(text):
            pieces.append(_html.escape(text[last:marker.start()]))
            codes_start, codes_end = marker.span(1)
            pieces.append(_html.escape(text[marker.start():codes_start]))
            inner = marker.group(1)
            inner_last = 0
            for found in _CITATION_CODE.finditer(inner):
                pieces.append(_html.escape(inner[inner_last:found.start()]))
                code = found.group()
                pieces.append(citation_link(code) if code in reference_codes else code)
                inner_last = found.end()
            pieces.append(_html.escape(inner[inner_last:]))
            pieces.append(_html.escape(text[codes_end:marker.end()]))
            last = marker.end()
        pieces.append(_html.escape(text[last:]))
        return "".join(pieces)

    class _HtmlToStory(HTMLParser):
        """Parse markdown-generated HTML into a reportlab Platypus story.

        Uses a single _write() routing method so inline markup tags
        (strong/em/code) always land in the buffer that owns their context
        (block paragraph, list item, or table cell).
        """

        _SEMANTIC = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td", "th", "pre"}

        def __init__(self):
            super().__init__()
            self.story: list = []
            self._stk: list[str] = []
            self._block_buf: str = ""       # h1 / h2 / h3 / h4 / h5 / h6 / p
            self._list_stk: list[list] = []  # [tag, next_number] for ul / ol
            self._li_stk: list[list] = []  # [prefix, text, depth] (stack for nested lists)
            self._cell_buf: str = ""        # td / th
            self._tbl: list = []
            self._row: list = []
            self._cell_is_th: bool = False
            self._row_is_hdr: bool = False
            # Bare addresses met in the text, written as a placeholder until
            # their block is flushed, when it is known whether one ends it.
            self._urls: list[str] = []
            self._in_link: bool = False
            self._anchored_references = anchored_references

        # -- buffer routing -------------------------------------------

        def _ctx(self) -> str:
            """Innermost semantic block tag on the stack."""
            in_li = "li" in self._stk
            for index in range(len(self._stk) - 1, -1, -1):
                t = self._stk[index]
                if t == "p" and in_li:
                    continue
                if t in ("h4", "h5", "h6") and any(
                    outer in self._SEMANTIC for outer in self._stk[:index]
                ):
                    continue
                if t in self._SEMANTIC:
                    return t
            return ""

        def _write(self, text: str) -> None:
            text = _drawable(text, styles["font"])
            ctx = self._ctx()
            if ctx == "li":
                if self._li_stk:
                    self._li_stk[-1][1] += text
            elif ctx in ("td", "th"):
                self._cell_buf += text
            else:
                self._block_buf += text

        def _links(self, markup: str, style=None) -> str:
            """Placeholders as links. Given a `style`, an address that ends
            the block (every reference entry's) starts a line of its own and
            is broken only after "/", "-" or "?" (wrap_url); any other
            address is a link where it stands."""
            trailing = _TRAILING_PLACEHOLDER.search(markup) if style is not None else None
            if trailing is not None:
                url = self._urls[int(trailing.group(1))]
                width = _TEXT_WIDTH_PT - style.leftIndent - 2
                lines = wrap_url(url, style.fontName, style.fontSize, width)
                before = markup[:trailing.start()].rstrip()
                shown = link(url, "<br/>".join(_html.escape(line, quote=False) for line in lines))
                markup = (before + "<br/>" if before else "") + shown
            return _PLACEHOLDER.sub(
                lambda m: link(self._urls[int(m.group(1))], _html.escape(self._urls[int(m.group(1))], quote=False)),
                markup,
            )

        def _rule(self, thickness: float, color, space_after: float) -> None:
            """The line under a first- or second-level heading.

            It is a block of its own, so the heading's keepWithNext reaches
            only as far as this line. Without the same setting here the two
            stay together at the foot of a page and the text goes to the next.
            """
            rule = HRFlowable(width="100%", thickness=thickness, color=color, spaceAfter=space_after)
            rule.keepWithNext = 1
            self.story.append(rule)

        def _flush_block(self, style, *, outline: bool = False):
            t = self._block_buf.strip()
            if t:
                paragraph = (_OutlineParagraph if outline else Paragraph)(self._links(t, style), style)
                if outline:
                    title_markup = _PLACEHOLDER.sub(
                        lambda m: _html.escape(self._urls[int(m.group(1))], quote=False), t,
                    )
                    title_markup = re.sub(r"<br\s*/?>", " ", title_markup, flags=re.IGNORECASE)
                    title = re.sub(r"\s+", " ", Paragraph(title_markup, style).getPlainText()).strip()
                    if title:
                        paragraph._outline_title = title
                self.story.append(paragraph)
            self._block_buf = ""

        # -- parser callbacks -----------------------------------------

        def _flush_li(self, prefix: str, raw: str, depth: int = 0) -> None:
            t = raw.strip()
            if t:
                style = _li_style(depth)
                self.story.append(Paragraph(prefix + self._links(t, style), style))

        def handle_starttag(self, tag, attrs):
            in_li = "li" in self._stk
            nested_deep_heading = tag in ("h4", "h5", "h6") and bool(self._ctx())
            self._stk.append(tag)
            if tag in ("h1", "h2", "h3") or (
                tag in ("h4", "h5", "h6") and not nested_deep_heading
            ) or (tag == "p" and not in_li):
                self._block_buf = ""
            elif tag == "p" and in_li and self._li_stk and self._li_stk[-1][1].strip():
                self._li_stk[-1][1] += "<br/>"
            elif tag in ("ul", "ol"):
                if self._li_stk and self._li_stk[-1][1].strip():
                    prefix, raw, depth = self._li_stk[-1]
                    self._li_stk[-1][0] = ""
                    self._li_stk[-1][1] = ""
                    self._flush_li(prefix, raw, depth)
                if tag == "ol":
                    start_raw = dict(attrs).get("start")
                    try:
                        start = int(start_raw) if start_raw is not None else 1
                    except ValueError:
                        start = 1
                    self._list_stk.append(["ol", start])
                else:
                    self._list_stk.append(["ul", 0])
            elif tag == "li":
                depth = max(0, len(self._list_stk) - 1)
                if self._list_stk and self._list_stk[-1][0] == "ol":
                    prefix = f"{self._list_stk[-1][1]}. "
                    self._list_stk[-1][1] += 1
                else:
                    prefix = f"{bullet} "
                self._li_stk.append([prefix, "", depth])
            elif tag == "table":
                self._tbl = []
            elif tag == "tr":
                self._row = []
                self._row_is_hdr = False
            elif tag in ("td", "th"):
                self._cell_buf = ""
                self._cell_is_th = (tag == "th")
                if tag == "th":
                    self._row_is_hdr = True
            elif tag in ("strong", "b"):
                self._write("<b>")
            elif tag in ("em", "i"):
                self._write("<i>")
            elif tag == "br":
                self._write("<br/>")
            elif tag == "a":
                # A Markdown link. Only a web or mail address becomes one in
                # the PDF; an anchor or a relative path stays as its text.
                href = dict(attrs).get("href") or ""
                if re.match(r"(?:https?:|mailto:)", href) and not self._in_link:
                    self._in_link = True
                    self._write(f'<a href="{_html.escape(href, quote=True)}" color="{styles["LINK"]}">')

        def handle_endtag(self, tag):
            if self._stk and self._stk[-1] == tag:
                self._stk.pop()
            in_li = "li" in self._stk

            if tag == "h1":
                self._flush_block(styles["H1"])
                self._rule(1.5, styles["BLUE"], 6)
            elif tag == "h2":
                self._flush_block(styles["H2"], outline=True)
                self._rule(0.5, styles["GRID"], 4)
            elif tag == "h3" or (tag in ("h4", "h5", "h6") and not self._ctx()):
                self._flush_block(styles["H3"])
            elif tag == "p":
                if not in_li:
                    self._flush_block(styles["Body"])
            elif tag in ("ul", "ol"):
                if self._list_stk and self._list_stk[-1][0] == tag:
                    self._list_stk.pop()
            elif tag == "li":
                if self._li_stk:
                    prefix, raw, depth = self._li_stk.pop()
                    self._flush_li(prefix, raw, depth)
            elif tag == "a":
                if self._in_link:
                    self._in_link = False
                    self._write("</a>")
            elif tag in ("strong", "b"):
                self._write("</b>")
            elif tag in ("em", "i"):
                self._write("</i>")
            elif tag == "pre":
                self._flush_block(styles["Mono"])
            elif tag in ("td", "th"):
                self._row.append((self._links(self._cell_buf.strip()), self._cell_is_th))
            elif tag == "tr":
                if self._row:
                    self._tbl.append((self._row, self._row_is_hdr))
            elif tag == "table":
                self._build_table()
                self.story.append(Spacer(1, 4))

        def handle_data(self, data: str) -> None:
            top = self._stk[-1] if self._stk else ""
            # Skip whitespace-only text between structural table tags
            if top in ("table", "tbody", "thead", "tr", "ul", "ol"):
                return
            if "code" not in self._stk:
                self._write_data(data)
                return
            # The face depends on the characters, so the tag waits for them.
            face = _code_font(_drawable(data, styles["font"]), styles["font"])
            self._write(f"<font face='{face}' size='8'>")
            self._write_data(data)
            self._write("</font>")

        def _write_data(self, data: str) -> None:
            # Escape & < > so reportlab's XML parser doesn't mis-read them
            # as entity/tag markup. Inline <b>/<i> tags added by
            # handle_starttag are written directly and must NOT be escaped.
            if self._in_link:
                self._write(_html.escape(data))
                return

            # A reference marker is a destination, not a link back to itself.
            # The saved evidence format puts it at the start of its paragraph;
            # duplicate codes remain plain and only the first owns the name.
            reference = _REFERENCE_ENTRY_START.match(data)
            ctx = self._ctx()
            if ctx == "p" and not self._block_buf and reference:
                code = reference.group(1)
                if discovered_references is not None:
                    discovered_references.setdefault(code, None)
                if code in reference_codes and code not in self._anchored_references:
                    self._write(f'<a name="reference-{code}"/>')
                    self._anchored_references.add(code)
                if code in reference_codes:
                    marker_end = data.find("]") + 1
                    self._write(_html.escape(data[:marker_end]))
                    data = data[marker_end:]

            text_markup = _html.escape if "code" in self._stk else cited_text
            last = 0
            for match in _URL.finditer(data):
                url, tail = _split_url(match.group())
                self._write(text_markup(data[last:match.start()]))
                self._urls.append(url)
                self._write(f"\x00{len(self._urls) - 1}\x00")
                self._write(_html.escape(tail))
                last = match.end()
            self._write(text_markup(data[last:]))

        def _build_table(self):
            if not self._tbl:
                return
            n_cols = max(len(row) for row, _ in self._tbl)
            avail = 16.5 * cm
            padding = 6

            cells = []
            style_cmds = [
                ("GRID",           (0, 0), (-1, -1), 0.5, styles["GRID"]),
                ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING",     (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING",  (0, 0), (-1, -1), 3),
                ("LEFTPADDING",    (0, 0), (-1, -1), padding),
                ("RIGHTPADDING",   (0, 0), (-1, -1), padding),
                ("FONTNAME",       (0, 0), (-1, -1), styles["font"]),
                ("FONTSIZE",       (0, 0), (-1, -1), 8.5),
            ]

            for r_idx, (row, is_hdr) in enumerate(self._tbl):
                p_row = []
                for c_idx in range(n_cols):
                    if c_idx < len(row):
                        text, is_th = row[c_idx]
                    else:
                        # Pad short rows. Defensive: reportlab's Table pads
                        # jagged input itself, so this is belt-and-braces
                        # rather than load-bearing — which is why no test
                        # can distinguish its presence from its absence.
                        text, is_th = "", False
                    st = styles["TH"] if (is_hdr or is_th) else styles["TD"]
                    p_row.append(Paragraph(text, st))
                cells.append(p_row)
                if is_hdr:
                    style_cmds.append(
                        ("BACKGROUND", (0, r_idx), (-1, r_idx), styles["TH_BG"]))

            needed, text_left = [], []
            for column in zip(*cells, strict=True):
                measured = [_cell_widths(cell) for cell in column]
                longest = max(piece for piece, _ in measured)
                # Never less than one letter: reportlab cannot set even an
                # empty cell in no width at all and gives up on the document.
                # The hundredth of a point is for its exact comparison, which
                # breaks "Source" when rounding makes the column a hair less.
                needed.append(max(longest, styles["TD"].fontSize) + 0.01 + 2 * padding)
                text_left.append(sum(max(0.0, total - longest) for _, total in measured))
            col_w = _column_widths(needed, text_left, avail)
            tbl = Table(cells, colWidths=col_w, repeatRows=1)
            tbl.setStyle(TableStyle(style_cmds))
            gap = Spacer(1, 4)
            # Directly under a heading, the gap would be the block the heading
            # is kept with, and the table could still start on the next page.
            if self.story and self.story[-1].getKeepWithNext():
                gap.keepWithNext = 1
            self.story.append(gap)
            self.story.append(tbl)

    return _HtmlToStory()


def _reference_codes_from_story_parser(html_parts: tuple[str, ...], styles: dict) -> tuple[str, ...]:
    """Use the story parser itself to discover destinations it can emit."""
    codes: dict[str, None] = {}
    for html_body in html_parts:
        parser = _make_story_parser(styles, discovered_references=codes)
        parser.feed(html_body)
    return tuple(codes)


#: A line the web report reads as a list item (listLine() in result.js): "- ",
#: "* " or a number and a full stop. More than three spaces in front would make
#: it indented code for Python-Markdown once a blank line comes before it.
_LIST_LINE = re.compile(r"^( {0,3})(?:[-*]|(\d+)\.)[ \t]+\S")
_ANY_LIST_LINE = re.compile(r"^([ \t]*)(?:[-*]|(\d+)\.)[ \t]+\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _columns(indent: str) -> int:
    return sum(4 if character == "\t" else 1 for character in indent)


def _opens_list(item: re.Match, following: str | None) -> bool:
    """Whether a list line under paragraph text starts a list in the web report.

    A numbered one has to be 1 and be followed by step 2 or by an item
    indented under it, so prose that starts "1." or "2026." stays prose.
    """
    if item.group(2) is None:
        return True
    if int(item.group(2)) != 1 or following is None:
        return False
    after = _ANY_LIST_LINE.match(following)
    if after is None:
        return False
    indent, under = _columns(item.group(1)), _columns(after.group(1))
    return under >= indent + 2 or (under == indent and after.group(2) is not None and int(after.group(2)) == 2)


def _open_lists_under_text(report_md: str) -> str:
    """Put a blank line between a line of paragraph text and a list under it.

    Python-Markdown starts a list only after a blank line, so a list written
    on the line after a sentence ("... high uncertainty:" and then "- " lines)
    was printed as part of that sentence, while the web report shows it as a
    list. Lines in a list, a lazy continuation of an item included, fenced
    code, headings, tables and quotes are left as they are.
    """
    lines = report_md.split("\n")
    out: list[str] = []
    fence = None
    # What the previous line was: "blank", "text", "list", "list-blank"
    # (a blank line inside a list) or "other".
    previous = "blank"
    for index, line in enumerate(lines):
        if fence is not None:
            out.append(line)
            if line.strip().startswith(fence):
                fence, previous = None, "other"
            continue
        opening = _FENCE.match(line)
        if opening:
            fence, previous = opening.group(1), "other"
            out.append(line)
            continue
        if not line.strip():
            previous = "list-blank" if previous in ("list", "list-blank") else "blank"
            out.append(line)
            continue
        item = _LIST_LINE.match(line)
        if item and previous == "text":
            following = lines[index + 1] if index + 1 < len(lines) else None
            if _opens_list(item, following):
                out.append("")
                previous = "list"
        elif item or previous == "list":
            previous = "list"
        elif previous == "list-blank" and line.startswith(("    ", "\t")):
            previous = "list"
        elif previous == "blank" and line.startswith(("    ", "\t")):
            previous = "other"
        elif line.lstrip().startswith(("#", "|", ">")):
            previous = "other"
        else:
            previous = "text"
        out.append(line)
    return "\n".join(out)


def _markdown_html(report_md: str) -> str:
    """Render report Markdown to HTML for the PDF's story parser."""
    import markdown as md_lib

    return md_lib.markdown(_open_lists_under_text(report_md), extensions=["tables", "fenced_code"])


def markdown_to_story(
    report_md: str,
    styles: dict,
    *,
    reference_codes=None,
    anchored_references=None,
    rendered_html=None,
) -> list:
    """Convert a markdown report into a list of reportlab flowables."""
    html_body = rendered_html
    if html_body is None:
        html_body = _markdown_html(report_md)
    if reference_codes is None:
        reference_codes = _reference_codes_from_story_parser((html_body,), styles)
    parser = _make_story_parser(styles, reference_codes, anchored_references)
    parser.feed(html_body)
    return parser.story


#: The card's one coloured thing is the conclusion itself. Not green and red
#: alone: DEFER and "none stated" are the common cases and neither is an alarm.
_CARD_TONES = {
    "go": "#15803d", "conditional_go": "#a16207", "defer": "#a16207", "no_go": "#b91c1c",
    "conflicting": "#b91c1c", "not_stated": "#475569",
}


def decision_card_story(card: dict, styles: dict) -> list:
    """The decision-conclusion card as flowables: one bordered box of paragraphs.

    `card` is decision_verdict.card_text(): its words are the report's own and
    the code's fixed copy, so everything is escaped as text here and nothing
    in it is read as markup.
    """
    import html as _html
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    def text(value: str) -> str:
        return _html.escape(_drawable(str(value), styles["font"]))

    base = styles["Body"]
    label = ParagraphStyle("CardLabel", parent=base, fontSize=8.5, leading=12, textColor=styles["H3"].textColor, spaceAfter=2)
    headline = ParagraphStyle(
        "CardHeadline", parent=base, fontSize=15, leading=20, spaceAfter=3,
        textColor=colors.HexColor(_CARD_TONES.get(card.get("tone"), _CARD_TONES["not_stated"])),
    )
    body = ParagraphStyle("CardBody", parent=base, fontSize=9.5, leading=14, spaceAfter=3)
    small = ParagraphStyle("CardSmall", parent=base, fontSize=8, leading=11, textColor=styles["H3"].textColor, spaceAfter=0)

    cell = [Paragraph(f"<b>{text(card['title'])}</b>", label)]
    if card.get("asked"):
        cell.append(Paragraph(text(" · ".join(card["asked"])), body))
    cell.append(Paragraph(f"<b>{text(card['headline'])}</b>", headline))
    if card.get("detail"):
        cell.append(Paragraph(text(card["detail"]), body))
    for lead, quote in card.get("quotes", []):
        # A full-width colon carries its own space.
        gap = "" if str(lead).endswith("：") else " "
        # decision_verdict.joined breaks the line after a conclusion line with no stop.
        cell.append(Paragraph(f"{text(lead)}{gap}“{text(quote).replace(chr(10), '<br/>')}”", body))
    # The list a passage ending with a colon introduces, as the report has it.
    entry = ParagraphStyle("CardEntry", parent=body, leftIndent=14, firstLineIndent=-10)
    for mark, item in card.get("items", []):
        # card_text() marks an unordered list "•", which not every face has; "1." stays.
        mark = _bullet(base.fontName) if mark == "•" else mark
        cell.append(Paragraph(f"{text(mark)} {text(item)}", entry))
    if card.get("listed_note"):
        cell.append(Paragraph(text(card["listed_note"]), body))
    if card.get("where"):
        cell.append(Paragraph(text(card["where"]), small))
    cell.append(Paragraph(text(card["note"]), small))

    box = Table([[cell]], colWidths=["100%"])
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, styles["GRID"]),
        ("BACKGROUND", (0, 0), (-1, -1), styles["TH_BG"]),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return [Spacer(1, 4), box, Spacer(1, 8)]


#: The grade's colour, the one coloured thing in the summary, as the page
#: colours its badge (result.js band(): success, accent, warning, muted).
_BAND_TONES = {"strong": "#15803d", "moderate": "#1d4ed8", "early": "#a16207", "nascent": "#475569"}


def _text(value, font_name: str = "") -> str:
    """Words from the report or the code's copy, as paragraph text: escaped, never markup."""
    return _html.escape(_drawable(str(value), font_name))


def _labelled(label: str, chinese: bool) -> str:
    """A card label as the lead of a line: "Biggest risk:"; a label ending in a colon keeps its own."""
    if label.endswith((":", "：")):
        return label
    return label + ("：" if chinese else ":")


def _lead(label: str, chinese: bool, font_name: str = "") -> str:
    """A bold label leading a line; a full-width colon needs no space after it."""
    return f"<b>{_text(_labelled(label, chinese), font_name)}</b>" + ("" if chinese else " ")


#: The languages set without spaces between words, broken between characters.
_CJK_WRAP = frozenset({"Simplified Chinese", "Traditional Chinese", "Japanese"})


def summary_story(summary: dict, styles: dict, *, chinese: bool = False) -> list:
    """The first page's summary (report_summary.summary) as flowables.

    One bordered box: the score and its grade, the five dimensions with the
    readiness level, the source counts, what the automated checks found, the
    decision context and the brief's three lines. Without a score, one sentence saying why, and nothing else.
    """
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    base = styles["Body"]
    font = styles["font"]

    def text(value) -> str:
        return _text(value, font)

    def lead(label: str) -> str:
        return _lead(label, chinese, font)

    muted = styles["H3"].textColor
    small = ParagraphStyle("SumSmall", parent=base, fontSize=8.5, leading=12, textColor=muted, spaceAfter=2)
    body = ParagraphStyle("SumBody", parent=base, fontSize=9, leading=13, spaceAfter=3)
    if "note" in summary:
        return [Spacer(1, 2), Paragraph(text(summary["note"]), body), Spacer(1, 6)]

    tone = colors.HexColor(_BAND_TONES.get(summary["band_key"], _BAND_TONES["nascent"]))
    has_asset_note = bool(summary.get("asset_note"))
    figure = ParagraphStyle("SumFigure", parent=base, fontSize=18, leading=22, textColor=tone,
                            spaceAfter=1 if has_asset_note else 4)
    cell = ParagraphStyle("SumCell", parent=base, fontSize=8.5, leading=11, spaceAfter=0)
    value = ParagraphStyle("SumValue", parent=cell, alignment=2)

    parts: list = [Paragraph(f"<b>{text(summary['title'])}</b>", small)]
    parts.append(Paragraph(
        f"<b>{text(summary['score'])}</b> <font size='10' color='#475569'>{text(summary['unit'])}</font>"
        f"<font size='11'>  <b>{text(summary['band'])}</b></font>"
        f"<font size='9' color='#475569'> · {text(summary['readiness'])}</font>", figure))
    if has_asset_note:
        asset_style = ParagraphStyle("SumAsset", parent=base, fontSize=7.5, leading=9.5, textColor=muted, spaceAfter=1.5)
        parts.append(Paragraph(text(summary["asset_note"]), asset_style))

    rows = [[Paragraph(text(label), cell), Paragraph(text(shown), value), Paragraph(text(note), cell)]
            for label, shown, note in summary["rows"]]
    table = Table(rows, colWidths=[4.6 * 28.3465, 1.9 * 28.3465, None], hAlign="LEFT")
    row_pad = 1.5 if has_asset_note else 2.5
    table.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, styles["GRID"]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), row_pad),
        ("BOTTOMPADDING", (0, 0), (-1, -1), row_pad),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    parts += [table, Spacer(1, 3 if has_asset_note else 5)]
    if summary.get("sources"):
        label, line = summary["sources"]
        parts.append(Paragraph(lead(label) + text(line), body))
    if summary.get("checks"):
        label, line = summary["checks"]
        parts.append(Paragraph(lead(label) + text(line), body))
    label, line, asked = summary["context"]
    parts.append(Paragraph(lead(label) + text(line)
                           + "".join(f" · {text(more)}" for more in asked), body))
    for label, line, quoted in summary["brief"]:
        # The report's own summary sentence is a quotation, as on the page.
        shown = f"“{text(line)}”" if quoted else text(line)
        parts.append(Paragraph(lead(label) + shown, body))

    box = Table([[parts]], colWidths=["100%"])
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, styles["GRID"]),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [Spacer(1, 2), box, Spacer(1, 10)]


def notice_story(note: str, styles: dict) -> list:
    """The draft notice, above the text as the page has it: nobody should read
    a paragraph of a draft as the assessment before learning what it is."""
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    body = ParagraphStyle("Notice", parent=styles["Body"], fontSize=9.5, leading=14, spaceAfter=0)
    box = Table([[Paragraph(_text(note), body)]], colWidths=["100%"])
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#a16207")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fefce8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return [Spacer(1, 4), box, Spacer(1, 6)]


def _fit(text: str, font_name: str, size: float, width: float) -> str:
    """`text`, cut with an ellipsis to fit `width`."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    if stringWidth(text, font_name, size) <= width:
        return text
    while text and stringWidth(text + "…", font_name, size) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _page_canvas(page: dict, font_name: str):
    """A canvas class that draws the header and footer once the page count is known.

    "Page 3 of 11" needs the eleven before page 3 is finished, so each page is
    kept until the document is done and then drawn with its furniture: the
    header "ACA · topic", and a footer with the run's link, the date the
    report was made and its model, and the page number.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen.canvas import Canvas

    width, height = A4
    # Where the text column starts and ends: the margin and the frame's 6 pt padding.
    left, right = 2 * cm + 6, width - 2 * cm - 6
    grey, rule, blue = colors.HexColor("#475569"), colors.HexColor("#d1d5db"), colors.HexColor("#1d4ed8")

    class PageCanvas(Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._kept: list[dict] = []
            self._bookmarks: list[tuple[tuple, dict]] = []

        def bookmarkPage(self, *args, **kwargs):  # noqa: N802 - reportlab's name
            # Pages are not committed until save(), so their destinations
            # must be made during that replay rather than against page 1 now.
            self._bookmarks.append((args, kwargs))

        def showPage(self):  # noqa: N802 - reportlab's name
            self._kept.append(dict(self.__dict__))
            self._startPage()
            self._bookmarks = []

        def save(self):
            total = len(self._kept)
            # Annotations are named by a running count, which restoring a
            # kept page would wind back: the footer's link on page 2 would
            # take the name of a link in the text of page 3.
            count = self._annotationCount
            for state in self._kept:
                self.__dict__.update(state)
                self._annotationCount = count
                for args, kwargs in self._bookmarks:
                    Canvas.bookmarkPage(self, *args, **kwargs)
                self._furniture(total)
                count = self._annotationCount
                super().showPage()
            super().save()

        def _furniture(self, total: int) -> None:
            self.saveState()
            self.setStrokeColor(rule)
            self.setLineWidth(0.5)
            self.setFillColor(grey)
            self.setFont(font_name, 8)
            self.drawString(left, height - 1.25 * cm, _fit(_drawable(page["header"], font_name), font_name, 8, right - left))
            self.line(left, height - 1.45 * cm, right, height - 1.45 * cm)
            self.line(left, 1.55 * cm, right, 1.55 * cm)
            number = page["page"].format(page=self._pageNumber, pages=total)
            self.setFont(font_name, 7.5)
            self.drawRightString(right, 1.15 * cm, number)
            room = right - left - stringWidth(number, font_name, 7.5) - 12
            shown = _fit(page["link_text"], font_name, 7.5, room)
            if page.get("link"):
                self.setFillColor(blue)
                self.drawString(left, 1.15 * cm, shown)
                self.linkURL(page["link"], (left, 1.05 * cm, left + stringWidth(shown, font_name, 7.5), 1.45 * cm),
                             relative=0, thickness=0)
                self.setFillColor(grey)
            else:
                self.drawString(left, 1.15 * cm, shown)
            if page.get("footer"):
                self.drawString(left, 0.78 * cm, _fit(page["footer"], font_name, 7.5, right - left))
            self.restoreState()

    return PageCanvas


def _generate_pdf(report_md: str, run_dir: Path, output_language: str = "English", *,
                  decision_card: dict | None = None, card_at: int = 0,
                  summary: dict | None = None, notice: str | None = None,
                  status_notice: str | None = None, page: dict | None = None,
                  file_name: str = "commercialization_report.pdf") -> Path:
    """Convert a markdown report to PDF. Raises if generation fails.

    The first page carries, after the first `card_at` characters of the
    report (the caller sets that to the end of the scope paragraph, or of
    the title where there is none), in this order: a saved report's
    terminal-state notice (`status_notice`), the decision-conclusion card
    (`decision_card`, decision_verdict.card_text), a draft's notice (`notice`)
    and the summary (`summary`, report_summary.summary). `page`
    (report_summary.page_text) is the header, footer and document
    information; without it the pages have neither, as before. The document
    information's Keywords always carry DISPLAY_MARK, DECISION_CARD_MARK when
    the card is drawn, and FAILED_STATUS_MARK when the failed-state notice is
    drawn.

    Failures used to be swallowed and returned as None, on the reasoning that
    the report was already saved and shown, so a PDF problem should not take
    the run down — "the caller simply hides the download button". That was
    written for the Gradio interface, which rendered the PDF during a run and
    could drop a button from the page it was building.

    The only caller now is GET /api/runs/{id}/report.pdf, which runs *because*
    someone asked for the download. There is no button left to hide: the
    request fails either way, and the sole question is whether it carries the
    reason. It did not — that endpoint wraps this call to report the cause,
    and the swallow made its handler unreachable, so every failure arrived as
    a bare "PDF rendering produced no file" with the reportlab error gone.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.platypus import KeepTogether, SimpleDocTemplate

    class _HeadingGroup(KeepTogether):
        """A heading and the block under it, as reportlab groups them for keepWithNext.

        KeepTogether moves the group to the next page whenever all of it does
        not fit, so a long table or paragraph would leave the page above it
        half empty. The heading only needs the block's first lines or rows.
        """

        def split(self, aW, aH):  # noqa: N803 - reportlab's names
            self.wrap(aW, aH)
            block = self._content[-1]
            room = aH - (self._H - block.wrapOn(self.canv, aW, 0xFFFFFFF)[1])
            if self._H > aH and room > 0 and block.splitOn(self.canv, aW, room):
                # The action does nothing. It has reportlab lay the parts out
                # one by one, each split where the page ends.
                return [self.NullActionFlowable(), *self._content]
            return super().split(aW, aH)

    class _BookmarkDocTemplate(SimpleDocTemplate):
        def afterFlowable(self, flowable):  # noqa: N802 - reportlab's name
            title = getattr(flowable, "_outline_title", None)
            key = getattr(flowable, "_outline_key", None)
            if title and key:
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(title, key)

    font_name = _resolve_font(output_language)
    styles = _build_styles(font_name, cjk_wrap=output_language in _CJK_WRAP)
    anchored_references: set[str] = set()
    inserted: list = []
    if status_notice:
        inserted += notice_story(status_notice, styles)
    if decision_card is not None:
        inserted += decision_card_story(decision_card, styles)
    if notice:
        inserted += notice_story(notice, styles)
    if summary is not None:
        inserted += summary_story(summary, styles, chinese=output_language in ("Simplified Chinese", "Traditional Chinese"))
    if inserted:
        before, after = report_md[:card_at], report_md[card_at:]
        # Render each piece once, then let the story parser discover exactly
        # the destinations it can emit. Sharing the discovered and owned sets
        # keeps links valid across the inserted-card split.
        before_html = _markdown_html(before)
        after_html = _markdown_html(after)
        reference_codes = _reference_codes_from_story_parser((before_html, after_html), styles)
        story = (markdown_to_story(before, styles, reference_codes=reference_codes,
                                   anchored_references=anchored_references,
                                   rendered_html=before_html)
                 + inserted
                 + markdown_to_story(after, styles, reference_codes=reference_codes,
                                     anchored_references=anchored_references,
                                     rendered_html=after_html))
    else:
        story = markdown_to_story(report_md, styles)
    for index, flowable in enumerate(item for item in story if hasattr(item, "_outline_title")):
        flowable._outline_key = f"section-{index}"
    # A heading that ends the report has no text to be kept with.
    for flowable in reversed(story):
        if not flowable.getKeepWithNext():
            break
        flowable.keepWithNext = 0

    marks = [DISPLAY_MARK]
    if decision_card is not None:
        marks.append(DECISION_CARD_MARK)
    if status_notice:
        marks.append(FAILED_STATUS_MARK)
    info = {"keywords": " ".join(marks), "creator": "ACA"}
    language_tag = _REPORT_LANGUAGE_TAGS.get(output_language)
    if page is not None:
        info.update(title=page["title"], author=page["author"], subject=page["subject"])

    pdf_path = run_dir / file_name
    # Rendering can write bytes before raising. Publishing directly to the
    # cache let the NEXT download return those partial bytes as a 200. Build a
    # uniquely owned sibling, close it (Windows), then replace only on success.
    # A process crash may leave a temporary sibling, never a new partial cache.
    with NamedTemporaryFile(dir=run_dir, prefix=".report-", suffix=".pdf.tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        doc = _BookmarkDocTemplate(
            str(temporary), pagesize=A4,
            rightMargin=2 * cm, leftMargin=2 * cm,
            topMargin=2 * cm,   bottomMargin=2 * cm,
            lang=language_tag,
            displayDocTitle=True,
            keepTogetherClass=_HeadingGroup,
            **info,
        )
        if page is None:
            doc.build(story)
        else:
            doc.build(story, canvasmaker=_page_canvas(page, font_name))
        temporary.replace(pdf_path)
    finally:
        temporary.unlink(missing_ok=True)
    return pdf_path
