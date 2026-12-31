"""Link-preview tags on public pages and their manually drawn sample pictures.

A preview card is built by a crawler that runs no script, sends no access
code and resolves no relative URL. Every way these tags break is silent: a
relative image path, a file the app does not serve, or a page behind the gate
still parses, and the shared link just shows no card. So the tests fetch the
pages through the app as a crawler would and follow the image URL back to the
bytes the app serves.
"""

from __future__ import annotations

import copy
import hashlib
import json
import struct
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from api import access, crawlers, samples
from api.main import app
from scripts import build_sample_cards

_REPO = Path(__file__).resolve().parent.parent
# The address a visitor is given. The deployment has answered at it since
# 2026-11-07; until 2026-11-12 the cards, both READMEs and AGENTS.md still named
# the address Railway issued, so a shared link showed one host and opened on
# another. The Railway address still answers, and the workflows that ask Railway
# whether a deploy arrived keep reading it: that question should not depend on a
# DNS record.
_ORIGIN = "https://academic-agent.cc"
_RAILWAY_HOST = "up.railway.app"
# Route a crawler fetches → the URL its og:url must name.
_PAGES = {"/": f"{_ORIGIN}/", "/samples": f"{_ORIGIN}/samples"}
_REQUIRED = (
    "og:type", "og:site_name", "og:title", "og:description", "og:url",
    "og:image", "og:image:width", "og:image:height", "og:image:alt", "twitter:card",
)


class _MetaTags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "meta":
            return
        attributes = dict(attrs)
        key = attributes.get("property") or attributes.get("name")
        if key and attributes.get("content") is not None:
            self.tags.setdefault(key, []).append(attributes["content"])


class _DrawnWords(HTMLParser):
    """Read actual template text, independently of the drawing input mapping."""

    def __init__(self):
        super().__init__()
        self.words = {}
        self.current = None

    def handle_starttag(self, tag, attrs):
        key = dict(attrs).get("data-word")
        if key:
            self.current = key
            self.words[key] = ""

    def handle_endtag(self, tag):
        self.current = None

    def handle_data(self, data):
        if self.current:
            self.words[self.current] += data


def _png_size(data: bytes) -> tuple[int, int]:
    # Width and height are the first two fields of the IHDR chunk, which the
    # PNG format requires to come first; no imaging library needed.
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    return struct.unpack(">II", data[16:24])


class _PreviewCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()

    def _served_tags(self, route: str) -> dict[str, list[str]]:
        # With the gate on, as on the public deployment: a crawler has no code.
        with patch.object(access, "ACCESS_CODE", "secret123"):
            response = self.client.get(route)
        self.assertEqual(response.status_code, 200, route)
        parser = _MetaTags()
        parser.feed(response.text)
        return parser.tags


class SharePreviewTests(_PreviewCase):

    def test_each_page_declares_every_tag_once(self):
        """A missing or duplicated tag leaves the card to whichever value the
        site's crawler happens to pick."""
        for route in _PAGES:
            tags = self._served_tags(route)
            for key in _REQUIRED:
                with self.subTest(route=route, tag=key):
                    self.assertEqual(len(tags.get(key, [])), 1)
            self.assertEqual(tags["twitter:card"], ["summary_large_image"])

    def test_urls_are_absolute_and_name_the_page(self):
        """Crawlers do not resolve relative URLs; a relative og:image shows no picture."""
        for route, url in _PAGES.items():
            tags = self._served_tags(route)
            with self.subTest(route=route):
                self.assertEqual(tags["og:url"], [url])
                self.assertTrue(tags["og:image"][0].startswith(f"{_ORIGIN}/static/"))

    def test_image_is_served_without_a_code_and_matches_its_declared_size(self):
        """The image must be reachable at the URL the tags name, ungated, and
        be the repository's social preview at the size the tags declare."""
        expected = (_REPO / "assets" / "social-preview.png").read_bytes()
        for route in _PAGES:
            tags = self._served_tags(route)
            path = urlsplit(tags["og:image"][0]).path
            with self.subTest(route=route, image=path):
                with patch.object(access, "ACCESS_CODE", "secret123"):
                    response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"], "image/png")
                # One picture in two places: GitHub's social preview reads
                # assets/, the app serves only web/static/. Equal bytes stop
                # the card and the repository preview drifting apart.
                self.assertEqual(response.content, expected)
                width, height = _png_size(response.content)
                self.assertEqual(tags["og:image:width"], [str(width)])
                self.assertEqual(tags["og:image:height"], [str(height)])

    def test_no_tag_of_a_page_names_another_host(self):
        """One host for the whole card: a crawler that reads the page at one
        address and the picture at another shows whichever it trusts."""
        for route in _PAGES:
            tags = self._served_tags(route)
            for key, values in tags.items():
                for value in values:
                    if "://" not in value:
                        continue
                    with self.subTest(route=route, tag=key):
                        self.assertTrue(value.startswith(f"{_ORIGIN}/"), value)

    def test_the_documents_a_visitor_follows_name_the_address_of_the_cards(self):
        """The README's links are where most visitors start. They and the line
        an assistant reads in AGENTS.md give the address the cards do."""
        for name in ("README.md", "README.zh-CN.md"):
            text = (_REPO / name).read_text(encoding="utf-8")
            with self.subTest(document=name):
                self.assertNotIn(_RAILWAY_HOST, text)
                # The sample reader twice (the first link and the table), the
                # application twice.
                self.assertEqual(text.count(f"]({_ORIGIN}/samples)"), 2)
                self.assertEqual(text.count(f"]({_ORIGIN})"), 2)
        agents =(_REPO / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(f"Live at {_ORIGIN}", agents)
        # The second address is named there once, as what it is.
        self.assertEqual(agents.count(_RAILWAY_HOST), 1)

    def test_the_deploy_checks_still_ask_railway_directly(self):
        """Whether a merge reached production is asked at the address Railway
        issues, unless the repository variable says otherwise. Moving these to
        the visitor's address would make a DNS fault read as a missed deploy."""
        for name in ("deploy-check.yml", "retrieval-health.yml"):
            text = (_REPO / ".github" / "workflows" / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                self.assertIn(
                    "PRODUCTION_URL: ${{ vars.PRODUCTION_URL || "
                    f"'https://academic-commercialization-agent.{_RAILWAY_HOST}' }}}}",
                    text,
                )


class SamplePictureTests(_PreviewCase):

    def _manifest(self):
        return json.loads((crawlers.SAMPLE_CARDS / "manifest.json").read_text(encoding="utf-8"))

    def _assert_current_words(self, entry, card):
        # A direct assertion path is also used by the deliberate stale-data
        # controls below; a subTest here would swallow their assertion errors.
        self.assertEqual(card["words"], crawlers.sample_card_words(entry),
                         "Sample changed: run scripts/build_sample_cards.py and commit its outputs")

    def test_each_sample_names_its_own_reachable_picture_and_matching_alt(self):
        """A correct filename on disk is insufficient: a crawler must fetch
        its bytes through the gated application's actual image URL."""
        manifest = self._manifest()
        seen = set()
        for entry in samples.list_samples():
            slug = entry["slug"]
            with self.subTest(sample=slug):
                tags = self._served_tags(f"/samples/{slug}")
                for key in _REQUIRED:
                    self.assertEqual(len(tags.get(key, [])), 1, key)
                url = tags["og:image"][0]
                self.assertEqual(url, f"{_ORIGIN}/static/brand/samples/{slug}.png")
                seen.add(url)
                with patch.object(access, "ACCESS_CODE", "secret123"):
                    image = self.client.get(urlsplit(url).path)
                self.assertEqual(image.status_code, 200)
                self.assertEqual(image.headers["content-type"], "image/png")
                self.assertEqual(image.content, (crawlers.SAMPLE_CARDS / f"{slug}.png").read_bytes())
                self.assertLess(len(image.content), 300_000)
                self.assertEqual(_png_size(image.content), (1280, 640))
                self.assertEqual(tags["og:image:width"], ["1280"])
                self.assertEqual(tags["og:image:height"], ["640"])
                words = manifest["samples"][slug]["words"]
                self.assertEqual(tags["og:image:alt"], [crawlers.sample_card_alt(words)])
                self.assertIn(entry["title"], tags["og:image:alt"][0])
        self.assertEqual(len(seen), len(samples.SAMPLES))

    def test_manifest_matches_current_samples_and_png_bytes(self):
        """Changed sample facts or an unrelated replacement PNG require a
        deliberate rebuild, even if all URLs still return an image."""
        manifest = self._manifest()
        self.assertEqual(manifest["size"], [1280, 640])
        self.assertEqual(set(manifest["samples"]), {sample.slug for sample in samples.SAMPLES})
        self.assertEqual({path.stem for path in crawlers.SAMPLE_CARDS.glob("*.png")}, set(manifest["samples"]))
        for entry in samples.list_samples():
            with self.subTest(sample=entry["slug"]):
                card = manifest["samples"][entry["slug"]]
                self._assert_current_words(entry, card)
                words = card["words"]
                self.assertEqual(words["title"], entry["title"])
                self.assertEqual(words["score"], f"{entry['overall_score']:.1f} / 100")
                self.assertEqual(words["readiness"], crawlers.sample_facts(entry)[2])
                conclusion = samples.sample_decision(entry["slug"])["conclusion"]
                self.assertEqual(words["conclusion"], conclusion["statement"] if conclusion else "")
                self.assertIn(entry["committed"], words["notice"])
                picture = (crawlers.SAMPLE_CARDS / f"{entry['slug']}.png").read_bytes()
                self.assertEqual(card["sha256"], hashlib.sha256(picture).hexdigest())
                self.assertTrue(card["fonts"])
                self.assertTrue(all(isinstance(font, str) and font for font in card["fonts"]))

    def test_stale_titles_scores_readiness_and_conclusions_are_rejected(self):
        """Negative controls prove the drift assertion rejects each source
        field changing, without modifying the frozen sample files."""
        entry = samples.list_samples()[0]
        card = self._manifest()["samples"][entry["slug"]]
        for key, value in (("title", "A changed title"), ("overall_score", 20.0), ("trl_score", 2.0)):
            with self.subTest(field=key), self.assertRaises(AssertionError):
                self._assert_current_words({**entry, key: value}, card)
        with patch.object(samples, "sample_decision", return_value={
            "conclusion": {"status": "stated", "statement": "A changed conclusion"},
        }), self.assertRaises(AssertionError):
            self._assert_current_words(entry, card)
        changed = copy.deepcopy(card)
        changed["words"]["title"] = "A manually edited manifest"
        with self.assertRaises(AssertionError):
            self._assert_current_words(entry, changed)

    def test_no_score_or_stated_conclusion_is_invented(self):
        """Unavailable scores leave no numeric label; an absent or conflicting
        conclusion cannot turn into a recommendation in the picture."""
        entry = {**samples.list_samples()[0], "overall_score": None, "trl_score": None}
        for conclusion in (None, {"status": "not_stated"}, {"status": "conflicting", "statement": "GO"}):
            with self.subTest(conclusion=conclusion), patch.object(samples, "sample_decision", return_value={
                "conclusion": conclusion,
            }):
                words = crawlers.sample_card_words(entry)
                for field in ("score", "score_label", "readiness", "conclusion", "conclusion_label"):
                    self.assertEqual(words[field], "")

    def test_chinese_card_uses_the_report_language_and_actual_font_record(self):
        """The Chinese interface's alternate English-report titles must not
        replace the report's own language in a shared picture."""
        manifest = self._manifest()
        for entry in samples.list_samples():
            words = manifest["samples"][entry["slug"]]["words"]
            if entry["language"] == "Simplified Chinese":
                self.assertEqual(words["title"], "特高压直流输电")
                self.assertEqual(words["score_label"], "总分")
                self.assertEqual(words["kind"], "公开示例报告")
                self.assertTrue(any(font != "Arial" for font in manifest["samples"][entry["slug"]]["fonts"]))
            else:
                self.assertEqual(words["kind"], "Public sample report")
                self.assertEqual(words["title"], entry["title"])

    def test_missing_picture_or_unusable_manifest_keeps_the_general_tags(self):
        """A partially deployed asset bundle must not advertise a broken URL
        or manufacture alt text for an image it does not have."""
        entry = samples.list_samples()[0]
        general = self._served_tags("/samples")
        manifest = self._manifest()
        with TemporaryDirectory() as directory, patch.object(crawlers, "SAMPLE_CARDS", Path(directory)):
            root = Path(directory)
            # Includes a complete manifest but no PNG, then a PNG without
            # valid metadata. All of them must retain the same general tags.
            documents = [json.dumps(manifest), "not JSON", "[]", "null", "{}"]
            partial = copy.deepcopy(manifest)
            del partial["samples"][entry["slug"]]["words"]["score"]
            documents.append(json.dumps(partial))
            for document in documents:
                (root / "manifest.json").write_text(document, encoding="utf-8")
                tags = self._served_tags(f"/samples/{entry['slug']}")
                for key in ("og:image", "og:image:alt", "og:image:width", "og:image:height"):
                    self.assertEqual(tags[key], general[key])
                (root / f"{entry['slug']}.png").write_bytes(b"present")
            (root / "manifest.json").unlink()
            self.assertEqual(self._served_tags(f"/samples/{entry['slug']}")["og:image"], general["og:image"])

    def test_sample_images_follow_the_shipped_origin_and_escape_alt(self):
        """Self-hosted pages must keep image URLs on their own trusted origin;
        manifest text must not introduce another HTML attribute or tag."""
        entry = samples.list_samples()[0]
        listing = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        self_hosted = listing.replace(_ORIGIN, "https://self-hosted.example:8443")
        parser = _MetaTags()
        parser.feed(crawlers.sample_page(self_hosted, entry))
        self.assertEqual(parser.tags["og:image"], [
            f"https://self-hosted.example:8443/static/brand/samples/{entry['slug']}.png",
        ])
        without_origin = listing.replace(f'<meta property="og:url" content="{_ORIGIN}/samples">', "")
        parser = _MetaTags()
        parser.feed(crawlers.sample_page(without_origin, entry))
        self.assertEqual(parser.tags["og:image"], [f"{_ORIGIN}/static/brand/social-preview.png"])
        manifest = self._manifest()
        words = manifest["samples"][entry["slug"]]["words"]
        words["title"] = 'A "quoted" title & </meta><script>bad</script>'
        with TemporaryDirectory() as directory, patch.object(crawlers, "SAMPLE_CARDS", Path(directory)):
            root = Path(directory)
            (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (root / f"{entry['slug']}.png").touch()
            served = crawlers.sample_page(listing, entry)
            parser = _MetaTags()
            parser.feed(served)
            self.assertEqual(parser.tags["og:image:alt"], [crawlers.sample_card_alt(words)])
            self.assertNotIn("<script>bad</script>", served)

    def test_unlisted_slug_cannot_select_an_asset(self):
        """Even a manifest entry and file cannot open a path outside the
        public sample allowlist, including a slug containing a separator."""
        listing = (_REPO / "web/samples.html").read_text(encoding="utf-8")
        general = self._served_tags("/samples")["og:image"]
        entry = samples.list_samples()[0]
        card = self._manifest()["samples"][entry["slug"]]
        with TemporaryDirectory() as directory:
            root = Path(directory) / "cards"
            root.mkdir()
            for slug in ("a-future-sample", "../social-preview"):
                (root / "manifest.json").write_text(json.dumps({
                    "size": [1280, 640], "samples": {slug: card},
                }), encoding="utf-8")
                (root / f"{slug}.png").touch()
                with patch.object(crawlers, "SAMPLE_CARDS", root):
                    parser = _MetaTags()
                    parser.feed(crawlers.sample_page(listing, {**entry, "slug": slug}))
                self.assertEqual(parser.tags["og:image"], general)

    def test_shared_run_home_and_list_keep_the_repository_picture(self):
        """A run may be confidential. Its preview must remain general even
        when public samples have individual pictures with scores."""
        general = self._served_tags("/")
        for route in ("/samples", "/run/20261231T000000Z-" + "a" * 32,
                      "/samples/not-a-sample"):
            tags = self._served_tags(route)
            for key in ("og:image", "og:image:alt", "og:image:width", "og:image:height"):
                self.assertEqual(tags[key], general[key])
        run = self._served_tags("/run/20261231T000000Z-" + "a" * 32)
        for key in ("og:title", "og:description"):
            self.assertEqual(run[key], general[key])
        self.assertEqual((_REPO / "assets/social-preview.png").read_bytes(),
                         (_REPO / "web/static/brand/social-preview.png").read_bytes())

    def test_generator_escapes_words_and_refuses_missing_glyph_delivery(self):
        """The optional drawing module can be tested without Chromium; an
        empty glyph report must not silently satisfy Chinese-font checks."""
        words = crawlers.sample_card_words(samples.list_samples()[0])
        words["title"] = '<script>alert("title")</script>'
        document = build_sample_cards.card_html(words)
        self.assertNotIn(words["title"], document)
        self.assertIn("&lt;script&gt;", document)
        for entry in samples.list_samples():
            drawn = _DrawnWords()
            current = crawlers.sample_card_words(entry)
            drawn.feed(build_sample_cards.card_html(current))
            self.assertEqual(drawn.words, {key: value for key, value in current.items() if value})
        for fonts in ([], [{"familyName": "LastResort", "glyphCount": 1}],
                      [{"familyName": "Heiti SC", "glyphCount": 0}]):
            with self.assertRaises(ValueError):
                build_sample_cards.checked_fonts(fonts, "例")
        self.assertEqual(build_sample_cards.checked_fonts([
            {"familyName": "Heiti SC", "glyphCount": 1},
        ], "例"), ["Heiti SC"])


if __name__ == "__main__":
    unittest.main()
