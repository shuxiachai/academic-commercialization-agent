"""What a search engine is told: robots.txt, the sitemap, noindex, sample heads,
and which address of a page is the one to keep.

Until 2026-11-17 the deployment answered 404 to /robots.txt and /sitemap.xml,
every /samples/<slug> was served with the list's title and og:url, and a run
page said nothing to a crawler at all. A run URL is a read capability
(AGENTS.md), so a share link pasted on a public page could end up in a search
result, which hands the report to anyone who searches.

Every failure here is silent, as with the link-preview tags: a page that is
wrongly indexable still renders, and a page a crawler cannot render still
opens in a browser. So the tests fetch through the app as a crawler would,
with the gate on and no code, and read robots.txt with two independent
readers, because crawlers do not agree on how to read it.

The deployment answers at two hosts, the public one and the one Railway
issued, which the deploy checks read. Until the canonical links were added a
search engine that found the second host had a second copy of every public
page; fetched on 2026-11-17, none of the four kinds of public page said
which address was its own.
"""

from __future__ import annotations

import json
import re
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from fastapi.testclient import TestClient

from academic_agent import report_summary
from api import access, crawlers, samples
from api import main as api_main
from api.main import _is_page_asset, app

_REPO = Path(__file__).resolve().parent.parent
_WEB = _REPO / "web"
_RUN = "20261106T000000Z-" + "a" * 32
_OTHER = "20261107T000000Z-" + "b" * 32
_NOINDEX = "noindex, nofollow"
# The same document as "/", at addresses that are not the home page.
_UNLISTED_DOCUMENTS = (f"/run/{_RUN}", f"/compare/{_RUN}/{_OTHER}", "/history", "/verify", "/reset")
# The sample reader at a name that is not listed: a removed sample, and one that never was.
_UNLISTED_SAMPLES = ("/samples/solid-state-batteries-ev", "/samples/no-such-sample")
# The second host the deployment answers at (AGENTS.md).
_RAILWAY = "https://academic-commercialization-agent.up.railway.app"
_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_CARD_TAGS = ("description", "og:type", "og:site_name", "og:title", "og:description", "og:url",
              "og:image", "og:image:width", "og:image:height", "og:image:alt", "twitter:card")
_CJK = re.compile(r"[一-鿿]")


class _Head(HTMLParser):
    """The title, the meta tags and the canonical links of a served document,
    as a crawler reads them."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: dict[str, list[str]] = {}
        self.titles: list[str] = []
        self.canonical: list[str | None] = []
        self.alternates: list[tuple[str | None, str | None]] = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
            self.titles.append("")
        attributes = dict(attrs)
        # rel is a list of words and is matched without regard to case; a
        # link with no href is still counted, as None, so it cannot pass as absent.
        rels = (attributes.get("rel") or "").lower().split()
        if tag == "link" and "canonical" in rels:
            self.canonical.append(attributes.get("href"))
        if tag == "link" and "alternate" in rels and "hreflang" in attributes:
            self.alternates.append((attributes.get("hreflang"), attributes.get("href")))
        if tag != "meta":
            return
        key = attributes.get("property") or attributes.get("name")
        if key and attributes.get("content") is not None:
            self.tags.setdefault(key, []).append(attributes["content"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.titles[-1] += data


def _head(text: str) -> _Head:
    parser = _Head()
    parser.feed(text)
    return parser


def _longest_match_allows(robots: str, path: str) -> bool:
    """RFC 9309 as Google and Bing read it: the longest matching rule decides,
    and Allow wins a tie. urllib.robotparser takes the first match in file
    order instead, so a file both readers agree on does not depend on which
    of the two a crawler implements."""
    best = (0, True)
    in_group = False
    for line in robots.splitlines():
        field, _, value = line.split("#", 1)[0].partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            in_group = value == "*"
        elif in_group and field in ("allow", "disallow") and value and path.startswith(value):
            allowed = field == "allow"
            if len(value) > best[0] or (len(value) == best[0] and allowed):
                best = (len(value), allowed)
    return best[1]


def _script_strings(key: str) -> dict[str, str]:
    """A string of the sample reader, in each language, from the shipped module."""
    source = (_WEB / "static/js/samples_i18n.js").read_text(encoding="utf-8")
    found = re.findall(rf'^\s*{key}: "([^"]*)",$', source, flags=re.M)
    assert len(found) == 2, key
    return {"English": found[0], "Simplified Chinese": found[1]}


class _Case(unittest.TestCase):
    def setUp(self):
        # Gated, as the public deployment is, and no code: a crawler has none.
        self._code = patch.object(access, "ACCESS_CODE", "secret123")
        self._code.start()
        self.client = TestClient(app)
        self.origin = crawlers.origin_of((_WEB / "index.html").read_text(encoding="utf-8"))

    def tearDown(self):
        self.client.close()
        self._code.stop()

    def _robots(self) -> str:
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        return response.text

    def _allowed(self, path: str) -> bool:
        robots = self._robots()
        reader = RobotFileParser()
        reader.parse(robots.splitlines())
        first_match = reader.can_fetch("Googlebot", path)
        longest = _longest_match_allows(robots, path)
        self.assertEqual(first_match, longest, f"the two readings of robots.txt disagree about {path}")
        return longest


class RobotsTests(_Case):

    def test_it_is_served_as_text_without_a_code_and_never_rate_limited(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/plain"))
        # A crawler that is refused robots.txt (429 or 5xx) treats the whole
        # site as closed until it can read it again.
        self.assertTrue(_is_page_asset("/robots.txt"))
        self.assertTrue(_is_page_asset("/sitemap.xml"))
        self.assertTrue(_is_page_asset("/llms.txt"))

    def test_the_public_pages_may_be_fetched(self):
        for path in ("/", "/samples", "/privacy", "/static/js/samples.js", "/static/brand/social-preview.png",
                     *(f"/samples/{sample.slug}" for sample in samples.SAMPLES)):
            with self.subTest(path=path):
                self.assertTrue(self._allowed(path))

    def test_what_has_nothing_to_show_a_crawler_is_closed(self):
        for path in ("/api/runs", "/api/auth/config", "/api/auth/me", "/api/admin/accounts", "/api/quota",
                     "/api/plan", "/api/keys/check", "/api/papers", "/admin", "/source-locator", "/api/"):
            with self.subTest(path=path):
                self.assertFalse(self._allowed(path))

    def test_what_the_public_pages_fetch_is_open_to_a_crawler_that_renders_them(self):
        """The sample reader, the privacy page and the landing page are drawn by
        script from these reads. Loaded in Chromium with all of /api/
        refused, the sample page read "The sample list could not be loaded."
        and the home page lost its landing: app.js puts the landing away
        when the access check fails with anything other than a 401."""
        for path in ("/api/samples", "/api/samples/hyperloop", "/api/samples/hyperloop/scores",
                     "/api/site", "/api/access/check"):
            with self.subTest(path=path):
                self.assertTrue(self._allowed(path))
        # The rule, for the two pages that use plain fetch: every address they name.
        for name in ("samples.js", "privacy.js"):
            source = (_WEB / "static/js" / name).read_text(encoding="utf-8")
            reads = re.findall(r'fetch\(\s*[`"](/[^`"$?]*)', source)
            self.assertTrue(reads, name)
            for path in reads:
                with self.subTest(module=name, path=path):
                    self.assertTrue(self._allowed(path))
        # ...and the landing's two, which go through api.js.
        client = (_WEB / "static/js/api.js").read_text(encoding="utf-8")
        self.assertIn('request("/api/access/check"', client)
        self.assertIn('boundedRead("/api/samples")', client)

    def test_a_shared_assessment_is_left_open_so_that_its_noindex_is_read(self):
        """A crawler told not to fetch an address never reads the noindex on
        it, and may then list the bare address once someone links to it. The
        address of a run is the permission to read it, so that listing is the
        leak. The two share addresses are therefore open in robots.txt and
        closed by the header, and the two must hold together."""
        for path in (f"/run/{_RUN}", f"/compare/{_RUN}/{_OTHER}"):
            with self.subTest(path=path):
                self.assertTrue(self._allowed(path))
                self.assertEqual(self.client.get(path).headers.get("x-robots-tag"), _NOINDEX)

    def test_the_content_of_a_run_is_closed_to_a_crawler_and_says_noindex_as_well(self):
        """Under /api/runs/ the answer is the report itself. A crawler that
        keeps what it fetches obeys a Disallow, not a noindex; the header is
        there for the one that fetches regardless."""
        for path in (f"/api/runs/{_RUN}/report", f"/api/runs/{_RUN}/report.pdf", f"/api/runs/{_RUN}",
                     f"/api/runs/{_RUN}/scores"):
            with self.subTest(path=path):
                self.assertFalse(self._allowed(path))
                self.assertEqual(self.client.get(path).headers.get("x-robots-tag"), _NOINDEX)

    def test_it_names_the_sitemap_at_the_address_the_cards_name(self):
        lines = [line for line in self._robots().splitlines() if line.lower().startswith("sitemap:")]
        self.assertEqual(lines, [f"Sitemap: {self.origin}/sitemap.xml"])
        served = _head(self.client.get("/").text).tags["og:url"]
        self.assertEqual(served, [f"{self.origin}/"])

    def test_a_page_that_names_no_address_gets_rules_and_no_sitemap_line(self):
        robots = crawlers.robots_txt(None)
        self.assertNotIn("sitemap", robots.lower())
        self.assertIn("Disallow: /api/", robots)
        for page in ("", "<meta property=\"og:url\" content=\"/relative\">",
                     "<meta property=\"og:url\" content=\"javascript:alert(1)\">"):
            self.assertIsNone(crawlers.origin_of(page))


class SitemapTests(_Case):

    def _entries(self) -> list[tuple[str, str | None]]:
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("application/xml"))
        root = ET.fromstring(response.content)
        self.assertEqual(root.tag, f"{_SITEMAP_NS}urlset")
        return [(url.findtext(f"{_SITEMAP_NS}loc"), url.findtext(f"{_SITEMAP_NS}lastmod")) for url in root]

    def test_it_lists_the_home_page_the_samples_and_the_privacy_page(self):
        expected = [
            (f"{self.origin}/", None),
            (f"{self.origin}/zh", None),
            (f"{self.origin}/samples", None),
            (f"{self.origin}/zh/samples", None),
            *((f"{self.origin}/samples/{sample.slug}", sample.committed) for sample in samples.SAMPLES),
            (f"{self.origin}/privacy", None),
        ]
        self.assertEqual(self._entries(), expected)
        self.assertEqual(len(samples.SAMPLES), 7, "the walk must reach the samples")

    def test_it_follows_the_allowlist_and_is_not_a_second_list(self):
        added = samples.Sample("a-new-one", "a-new-one.md", "A new one", "a new one", "2026-11-17", "0000000", "model-x")
        listed = (*samples.SAMPLES, added)
        with patch.object(samples, "SAMPLES", listed), \
                patch.object(samples, "_BY_SLUG", {sample.slug: sample for sample in listed}):
            entries = self._entries()
            self.assertIn((f"{self.origin}/samples/a-new-one", "2026-11-17"), entries)
            self.assertIsNone(self.client.get("/samples/a-new-one").headers.get("x-robots-tag"))
        with patch.object(samples, "SAMPLES", ()), patch.object(samples, "_BY_SLUG", {}):
            self.assertEqual([loc for loc, _ in self._entries()],
                             [f"{self.origin}/", f"{self.origin}/zh", f"{self.origin}/samples",
                              f"{self.origin}/zh/samples", f"{self.origin}/privacy"])

    def test_every_address_it_lists_is_a_page_a_crawler_may_fetch_and_index(self):
        """A sitemap that names a page robots.txt closes, or one that answers
        noindex, is a contradiction a search console reports and a crawler
        resolves against the page."""
        entries = self._entries()
        for loc, _ in entries:
            path = urlsplit(loc).path
            with self.subTest(path=path):
                self.assertTrue(loc.startswith(f"{self.origin}/"))
                self.assertTrue(self._allowed(path))
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                self.assertIsNone(page.headers.get("x-robots-tag"))
                self.assertNotIn("robots", _head(page.text).tags)

    def test_no_run_address_can_be_listed(self):
        for path, _ in crawlers.public_paths():
            self.assertNotRegex(path, r"^/(run|compare|api|admin|history|verify|reset|source-locator)")


class NoindexTests(_Case):

    def test_a_run_page_says_noindex_in_the_header_and_in_the_page(self):
        for path in _UNLISTED_DOCUMENTS:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers.get("x-robots-tag"), _NOINDEX)
                head = _head(response.text)
                self.assertEqual(head.tags.get("robots"), [_NOINDEX])
                # In the head, where a crawler looks for it.
                self.assertLess(response.text.index('name="robots"'), response.text.index("</head>"))

    def test_the_home_page_is_the_committed_file_and_says_nothing_of_the_kind(self):
        response = self.client.get("/")
        self.assertIsNone(response.headers.get("x-robots-tag"))
        self.assertEqual(response.content, (_WEB / "index.html").read_bytes())
        self.assertNotIn("robots", _head(response.text).tags)

    def test_home_structured_data_matches_the_page(self):
        home = self.client.get("/").text
        head = _head(home)
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', home.split("</head>")[0], re.S)
        self.assertEqual(len(blocks), 1)
        data = json.loads(blocks[0])
        self.assertEqual(data["@context"], "https://schema.org")
        site, app_info = data["@graph"]
        self.assertEqual(site, {
            "@type": "WebSite", "name": head.titles[0], "alternateName": "ACA",
            "url": head.canonical[0], "inLanguage": ["en", "zh-CN"],
        })
        self.assertEqual(app_info, {
            "@type": "SoftwareApplication", "name": head.titles[0], "url": head.canonical[0],
            "applicationCategory": "BusinessApplication", "operatingSystem": "Web",
            "description": head.tags["description"][0],
        })

    def test_unlisted_pages_omit_home_metadata(self):
        """The card of a shared run stays the site's general one until the
        owner of the deployment decides otherwise; og:url, which named the
        home page and made some sites open that instead of the run, is gone,
        and so is the canonical link, which named it to a search engine."""
        home = self.client.get("/").text
        for path in _UNLISTED_DOCUMENTS:
            with self.subTest(path=path):
                served = self.client.get(path).text
                head = _head(served)
                self.assertNotIn("og:url", head.tags)
                self.assertEqual(head.titles, _head(home).titles)
                for key in ("og:title", "og:description", "og:image", "description"):
                    self.assertEqual(head.tags[key], _head(home).tags[key])
                self.assertNotIn(_RUN, served, "the run's address is not written into the page")
                self.assertNotIn("application/ld+json", served)
                # Remove the complete block independently of the crawler's pattern.
                start = home.index('<script type="application/ld+json">')
                end = home.index("</script>\n", start) + len("</script>\n")
                address_lines = (
                    f'<meta property="og:url" content="{self.origin}/">\n',
                    f'<link rel="canonical" href="{self.origin}/">\n',
                    f'<link rel="alternate" hreflang="en" href="{self.origin}/">\n',
                    f'<link rel="alternate" hreflang="zh-CN" href="{self.origin}/zh">\n',
                    f'<link rel="alternate" hreflang="x-default" href="{self.origin}/">\n',
                )
                expected = (home[:start] + home[end:]).replace(
                    '<meta charset="utf-8">\n', f'<meta charset="utf-8">\n<meta name="robots" content="{_NOINDEX}">\n', 1)
                for line in address_lines:
                    self.assertEqual(home.count(line), 1, line)
                    expected = expected.replace(line, "", 1)
                self.assertEqual(head.alternates, [])
                self.assertEqual(served, expected)

    def test_it_holds_where_the_saved_source_locator_rewrites_the_page(self):
        registered = type("Registered", (), {"page_reachable": staticmethod(lambda _request: True)})()
        with patch.object(api_main, "_source_locator", registered):
            run = self.client.get(f"/run/{_RUN}")
            home = self.client.get("/")
        self.assertEqual(run.headers.get("x-robots-tag"), _NOINDEX)
        self.assertEqual(_head(run.text).tags.get("robots"), [_NOINDEX])
        self.assertIn(f'href="/source-locator#{_RUN}"', run.text)
        self.assertEqual(run.headers["cache-control"], "no-store")
        self.assertIsNone(home.headers.get("x-robots-tag"))
        self.assertNotIn("robots", _head(home.text).tags)
        self.assertIn('href="/source-locator"', home.text)

    def test_every_route_but_the_listed_public_ones_says_noindex(self):
        """The rule, not the instances: what may be indexed is a list, and a
        route added later is closed until someone puts it on that list."""
        public = {path for path, _ in crawlers.public_paths()} | {"/robots.txt", "/sitemap.xml", "/llms.txt","/favicon.ico"}
        asked = 0
        for route in app.routes:
            methods = getattr(route, "methods", None) or ()
            if "GET" not in methods:
                continue
            path = re.sub(r"\{[^}]*\}", "x", route.path)
            if path in public:
                continue
            asked += 1
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).headers.get("x-robots-tag"), _NOINDEX)
        self.assertGreater(asked, 30, "the walk must reach the API")
        for path in ("/static/js/app.js", "/static/brand/social-preview.png", "/robots.txt", "/sitemap.xml", "/llms.txt",
                     *public):
            with self.subTest(path=path):
                self.assertIsNone(self.client.get(path).headers.get("x-robots-tag"))

    def test_an_address_that_is_almost_a_public_one_is_not(self):
        for path in ("/samples/", "/samples/no-such-sample", "/samples/hyperloop/extra", "/privacy/",
                     "/Samples", "/nothing-here", "/run/", "/samples/solid-state-batteries-ev"):
            with self.subTest(path=path):
                self.assertFalse(crawlers.indexable(path))
                # Not followed: "/samples/" redirects to the list, and it is
                # the answer at this address that is asked about.
                answer = self.client.get(path, follow_redirects=False)
                self.assertEqual(answer.headers.get("x-robots-tag"), _NOINDEX)

    def test_a_sample_that_is_not_listed_gets_the_reader_and_a_noindex(self):
        """A removed sample's old address still opens the reader, which says
        there is no such sample; it must not be indexed as a copy of the list."""
        response = self.client.get("/samples/solid-state-batteries-ev")
        self.assertEqual(response.status_code, 200)
        head = _head(response.text)
        self.assertEqual(head.tags.get("robots"), [_NOINDEX])
        self.assertNotIn("og:url", head.tags)
        self.assertEqual(head.titles, _head((_WEB / "samples.html").read_text(encoding="utf-8")).titles)
        self.assertIn("/static/js/samples.js", response.text)


class SampleHeadTests(_Case):

    def _scores(self, sample) -> dict:
        return json.loads((_REPO / "examples" / sample.file).with_suffix(".scores.json").read_text(encoding="utf-8"))

    def test_the_list_page_is_the_committed_file_with_the_list_in_it(self):
        served = self.client.get("/samples").text
        committed = (_WEB / "samples.html").read_text(encoding="utf-8")
        nav = re.compile(r'<nav class="samples__list".*?</nav>', re.DOTALL)
        self.assertEqual(nav.sub("", served), nav.sub("", committed))
        links = re.findall(r'<a class="sample-card" href="([^"]+)"', nav.search(served)[0])
        self.assertEqual(links, [f"/samples/{sample.slug}" for sample in samples.SAMPLES])

    def test_each_sample_is_served_with_its_own_title_and_card(self):
        list_head = _head(self.client.get("/samples").text)
        names = _script_strings("samples_title")
        seen = set()
        for sample in samples.SAMPLES:
            with self.subTest(sample=sample.slug):
                response = self.client.get(f"/samples/{sample.slug}")
                self.assertEqual(response.status_code, 200)
                head = _head(response.text)
                scores = self._scores(sample)
                overall = f"{scores['overall_score']:.1f} / 100"
                trl_score = report_summary.js_number(scores["trl_score"])
                trl = f"TRL {report_summary.trl_level(scores['trl_score'], None)}"
                reading = trl if float(scores["trl_score"]).is_integer() else (
                    f"{trl}（评分 {trl_score} / 9）" if sample.language == "Simplified Chinese"
                    else f"{trl} (score {trl_score} / 9)")
                # The tab's name is the one the reader's script gives it
                # where the interface is in the report's language. (In an
                # English interface the script renames the Chinese sample
                # "… · Sample reports"; that is the script's and not pinned here.)
                self.assertEqual(head.titles, [f"{sample.title} · {names[sample.language]}"])
                for key in _CARD_TAGS:
                    self.assertEqual(len(head.tags.get(key, [])), 1, key)
                self.assertEqual(head.tags["og:url"], [f"{self.origin}/samples/{sample.slug}"])
                self.assertEqual(head.canonical, head.tags["og:url"])
                self.assertEqual(head.tags["description"], head.tags["og:description"])
                description, card_title = head.tags["description"][0], head.tags["og:title"][0]
                self.assertIn(overall, description)
                self.assertIn(overall, card_title)
                self.assertIn(reading, description)
                self.assertIn(trl, card_title)
                if not float(scores["trl_score"]).is_integer():
                    self.assertNotIn(f"TRL {trl_score}", description + card_title)
                self.assertIn(sample.title, card_title)
                # What a sample is: an old run kept as written, with its date and model.
                self.assertIn(sample.committed, description)
                self.assertIn(sample.model, description)
                # Public samples have their own manually built picture. The
                # general card still belongs to the list and private runs.
                self.assertEqual(head.tags["og:image"], [f"{self.origin}/static/brand/samples/{sample.slug}.png"])
                self.assertIn(sample.title, head.tags["og:image:alt"][0])
                for key in ("og:type", "og:site_name", "og:image:width", "og:image:height", "twitter:card"):
                    self.assertEqual(head.tags[key], list_head.tags[key], key)
                self.assertNotIn("robots", head.tags)
                # Below the head, only the list and the reader are the sample's own.
                body, listing = (re.sub(r'<(nav class="samples__list"|main).*?</(nav|main)>', "", page.split("</head>", 1)[1],
                                        flags=re.DOTALL) for page in (response.text, self.client.get("/samples").text))
                self.assertEqual(body, listing)
                seen.add((head.titles[0], card_title, description, head.tags["og:url"][0]))
        self.assertEqual(len(seen), len(samples.SAMPLES), "no two samples share a head")

    def test_the_served_root_names_the_language_of_the_report(self):
        """A reader that runs no script takes the page's language from here."""
        for sample in samples.SAMPLES:
            tag = "zh-CN" if sample.language == "Simplified Chinese" else "en"
            with self.subTest(sample=sample.slug):
                self.assertIn(f'<html lang="{tag}" data-lang="English">',
                              self.client.get(f"/samples/{sample.slug}").text)
        for path in ("/samples", "/samples/not-a-sample"):
            with self.subTest(path=path):
                self.assertIn('<html lang="en" data-lang="English">', self.client.get(path).text)

    def test_a_sample_is_described_in_the_language_of_its_report(self):
        chinese = [sample for sample in samples.SAMPLES if sample.language == "Simplified Chinese"]
        self.assertEqual([sample.slug for sample in chinese], ["uhvdc-transmission-zh"])
        for sample in samples.SAMPLES:
            head = _head(self.client.get(f"/samples/{sample.slug}").text)
            written = " ".join((head.titles[0], head.tags["description"][0], head.tags["og:title"][0]))
            with self.subTest(sample=sample.slug):
                if sample in chinese:
                    self.assertIn(sample.title, head.tags["description"][0])
                    self.assertIn("示例报告", head.titles[0])
                    # The model's name and the abbreviation are Latin in either language.
                    left = written.replace(sample.model, "").replace("TRL", "")
                    self.assertNotRegex(left, r"[A-Za-z]{3,}")
                else:
                    self.assertIn(sample.topic, head.tags["description"][0])
                    self.assertNotRegex(written, _CJK)

    def test_the_numbers_are_the_ones_the_card_in_the_list_shows(self):
        """One reading of the scorecard: the head states what /api/samples
        hands the page for the same sample."""
        listed = {item["slug"]: item for item in self.client.get("/api/samples").json()}
        tandem = listed["perovskite-silicon-tandem"]
        self.assertEqual(tandem["trl_score"], 7.3)
        for sample in samples.SAMPLES:
            head = _head(self.client.get(f"/samples/{sample.slug}").text)
            description, card_title = head.tags["description"][0], head.tags["og:title"][0]
            with self.subTest(sample=sample.slug):
                self.assertIn(f"{listed[sample.slug]['overall_score']:.1f} / 100", description)
                score = listed[sample.slug]["trl_score"]
                level = report_summary.trl_level(score, None)
                shown = report_summary.js_number(score)
                reading = f"TRL {level}" if float(score).is_integer() else (
                    f"TRL {level}（评分 {shown} / 9）" if sample.language == "Simplified Chinese"
                    else f"TRL {level} (score {shown} / 9)")
                self.assertIn(reading, description)
                self.assertIn(f"TRL {level}", card_title)
        tandem_head = _head(self.client.get(f"/samples/{tandem['slug']}").text)
        self.assertIn("TRL 7 (score 7.3 / 9)", tandem_head.tags["description"][0])
        self.assertIn("TRL 7", tandem_head.tags["og:title"][0])
        self.assertNotIn("TRL 7.3", tandem_head.tags["description"][0] + tandem_head.tags["og:title"][0])

    def test_a_sample_without_a_readable_scorecard_is_still_named_and_states_no_number(self):
        bodies = {"missing": None, "not-json": "<html>no</html>", "out-of-range": '{"overall_score": 150, "trl_score": 12}',
                  "half": '{"overall_score": 48.6}', "tie-even": '{"overall_score": 61, "trl_score": 6.5}',
                  "tie-up": '{"overall_score": 62, "trl_score": 7.5}',
                  "whole": '{"overall_score": 63, "trl_score": 6}', "fraction-zh": '{"overall_score": 64, "trl_score": 7.3}'}
        listed = [samples.Sample(name, f"{name}.md", f"Title of {name}", f"topic of {name}", "2026-01-01", "0000000", "model-x",
                                 "Simplified Chinese" if name.endswith("-zh") else "English")
                  for name in bodies]
        heads = {}
        with TemporaryDirectory() as tmp:
            for name, body in bodies.items():
                if body is not None:
                    (Path(tmp) / f"{name}.scores.json").write_text(body, encoding="utf-8")
            with patch.object(samples, "_EXAMPLES_ROOT", Path(tmp)), patch.object(samples, "SAMPLES", tuple(listed)), \
                    patch.object(samples, "_BY_SLUG", {sample.slug: sample for sample in listed}):
                for name in bodies:
                    response = self.client.get(f"/samples/{name}")
                    self.assertEqual(response.status_code, 200, name)
                    heads[name] = _head(response.text)
        for name in ("missing", "not-json", "out-of-range"):
            with self.subTest(scorecard=name):
                head = heads[name]
                written = head.tags["description"][0] + head.tags["og:title"][0]
                self.assertNotRegex(written, r"/ 100|TRL|None|null|nan")
                self.assertEqual(head.titles, [f"Title of {name} · Sample reports"])
                self.assertIn(f"topic of {name}", head.tags["description"][0])
                self.assertEqual(head.tags["og:url"], [f"{self.origin}/samples/{name}"])
                self.assertEqual(head.canonical, [f"{self.origin}/samples/{name}"])
        self.assertIn("48.6 / 100", heads["half"].tags["description"][0])
        self.assertNotIn("TRL", heads["half"].tags["description"][0])
        expected = {"tie-even": ("61.0 / 100", "TRL 6 (score 6.5 / 9)", "TRL 6", "6.5"),
                    "tie-up": ("62.0 / 100", "TRL 8 (score 7.5 / 9)", "TRL 8", "7.5"),
                    "whole": ("63.0 / 100", "TRL 6", "TRL 6", None),
                    "fraction-zh": ("64.0 / 100", "TRL 7（评分 7.3 / 9）", "TRL 7", "7.3")}
        for name, (overall, reading, level, fractional) in expected.items():
            with self.subTest(scorecard=name):
                description, card_title = heads[name].tags["description"][0], heads[name].tags["og:title"][0]
                self.assertIn(overall, description)
                self.assertIn(reading, description)
                self.assertIn(level, card_title)
                if fractional is None:
                    self.assertNotIn("score", description + card_title)
                else:
                    self.assertNotIn(f"TRL {fractional}", description + card_title)
                    self.assertNotIn(fractional, description.replace(reading, ""))
                    self.assertNotIn(fractional, card_title)

    def test_a_name_with_markup_in_it_stays_text(self):
        hostile = '"><script>alert(1)</script> & <b>'
        sample = samples.Sample("odd", "odd.md", hostile, hostile, "2026-01-01", "0000000", 'm"<x>')
        with patch.object(samples, "SAMPLES", (sample,)), patch.object(samples, "_BY_SLUG", {"odd": sample}):
            text = self.client.get("/samples/odd").text
        head = _head(text)
        self.assertEqual(head.titles, [f"{hostile} · Sample reports"])
        self.assertIn(hostile, head.tags["description"][0])
        self.assertIn('m"<x>', head.tags["description"][0])
        self.assertIn(hostile, head.tags["og:title"][0])
        ordinary = self.client.get(f"/samples/{samples.SAMPLES[0].slug}").text
        self.assertEqual(text.count("<script"), ordinary.count("<script"))
        self.assertNotIn("<b>", text)
        # A backslash or a group reference in a name is text to the rewrite too.
        for name in (r"a\1b", r"\g<0>", "100% $1"):
            page = crawlers.sample_page((_WEB / "samples.html").read_text(encoding="utf-8"),
                                        {"slug": "odd", "title": name, "topic": name, "committed": "2026-01-01",
                                         "model": "m", "language": "English", "overall_score": None, "trl_score": None})
            self.assertEqual(_head(page).titles, [f"{name} · Sample reports"])

    def test_the_comment_in_the_page_no_longer_says_every_sample_shares_the_lists_address(self):
        """Prose is not covered by tests (AGENTS.md); this sentence was true
        until this change and would have been left behind by it."""
        page = (_WEB / "samples.html").read_text(encoding="utf-8")
        self.assertNotIn("rather than\n     whichever sample a shared link opens", page)
        self.assertIn("api/crawlers.py", page)


class SampleStructuredDataTests(_Case):
    """The JSON-LD block of a sample's page."""

    @staticmethod
    def _blocks(page: str) -> list[str]:
        return re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL)

    def test_each_sample_says_what_it_is_and_where_it_sits(self):
        for sample in samples.SAMPLES:
            with self.subTest(sample=sample.slug):
                page = self.client.get(f"/samples/{sample.slug}").text
                head = _head(page)
                address = head.canonical[0]
                (block,) = self._blocks(page.partition("</head>")[0])
                self.assertEqual(self._blocks(page), [block])
                data = json.loads(block)
                article, crumbs = data["@graph"]
                self.assertEqual(data["@context"], "https://schema.org")
                self.assertEqual(article, {
                    "@type": "Article",
                    "headline": sample.title,
                    "description": head.tags["description"][0],
                    "inLanguage": {"English": "en", "Simplified Chinese": "zh-CN"}[sample.language],
                    "datePublished": sample.committed,
                    "mainEntityOfPage": address,
                    "author": {"@type": "Organization", "name": "Academic Commercialization Assessment"},
                })
                origin = crawlers.origin_of(page)
                self.assertEqual(crumbs["@type"], "BreadcrumbList")
                self.assertEqual(
                    [(item["position"], item["name"], item["item"]) for item in crumbs["itemListElement"]],
                    [(1, "Academic Commercialization Assessment", f"{origin}/"),
                     (2, "Sample reports", f"{origin}/samples"),
                     (3, sample.title, address)])

    def test_a_title_cannot_close_the_tag(self):
        listing = (_WEB / "samples.html").read_text(encoding="utf-8")
        entry = samples.sample_summary(samples.SAMPLES[0].slug)
        title = "a</script><script>alert(1)</script><!-- b"
        plain, page = (crawlers.sample_page(listing, {**entry, "title": name}) for name in ("a", title))
        self.assertEqual(page.count("<script"), plain.count("<script"))
        self.assertEqual(page.count("</script"), plain.count("</script"))
        (block,) = self._blocks(page)
        self.assertNotIn("<", block)
        self.assertEqual(json.loads(block)["@graph"][0]["headline"], title)

    def test_the_list_and_unlisted_names_have_none(self):
        for path in ("/samples", *_UNLISTED_SAMPLES):
            with self.subTest(path=path):
                self.assertEqual(self._blocks(self.client.get(path).text), [])


class CanonicalTests(_Case):
    """Which address of a page a search engine is told to keep.

    A canonical link that is missing, doubled, or naming another page changes
    nothing a visitor sees, so each of these is read from the served page."""

    def _served(self, path: str, client: TestClient | None = None) -> tuple[str, _Head]:
        response = (client or self.client).get(path)
        self.assertEqual(response.status_code, 200, path)
        return response.text, _head(response.text)

    def test_every_listed_address_is_served_with_its_own_address_once(self):
        """The rule, over the list the sitemap is made from: one canonical
        link, in the head, saying the public origin and this page's path."""
        paths = [path for path, _ in crawlers.public_paths()]
        self.assertEqual(len(paths), 5 + len(samples.SAMPLES))
        self.assertEqual(len(samples.SAMPLES), 7, "the walk must reach the samples")
        self.assertEqual(self.origin, "https://academic-agent.cc")
        for path in paths:
            with self.subTest(path=path):
                text, head = self._served(path)
                self.assertEqual(head.canonical, [self.origin + path])
                # Once in the text too, however the tag is spelled.
                self.assertEqual(len(re.findall(r"rel\s*=\s*[\"']?canonical", text, flags=re.I)), 1)
                self.assertLess(text.index('rel="canonical"'), text.index("</head>"))

    def test_it_is_the_address_the_card_names(self):
        """One address per page, said twice. A page whose og:url and canonical
        link disagree leaves a search engine to pick, which is the state the
        link is there to end. The privacy page has no card today and so no
        og:url; it names its address in the canonical link alone. Should it
        be given a card, the same rule holds for it."""
        compared = []
        for path, _ in crawlers.public_paths():
            with self.subTest(path=path):
                _, head = self._served(path)
                named = head.tags.get("og:url", [])
                if named:
                    self.assertEqual(named, head.canonical)
                    compared.append(path)
        # Silence is not a pass: every page that has a card was compared.
        self.assertEqual(compared, [path for path, _ in crawlers.public_paths() if path != "/privacy"])

    def test_a_page_read_at_the_other_host_is_told_the_public_address(self):
        """What the link is for. The deploy checks keep the Railway address
        answering, so a search engine can find it; the page it reads there
        must name the public address and not the host it was asked at."""
        with TestClient(app, base_url=_RAILWAY) as other:
            for path, _ in crawlers.public_paths():
                with self.subTest(path=path):
                    text, head = self._served(path, other)
                    self.assertEqual(head.canonical, [self.origin + path])
                    # Its host, not the word: a sample writes about railways.
                    self.assertNotIn(urlsplit(_RAILWAY).netloc, text.lower())

    def test_a_sample_added_to_the_allowlist_gets_its_own(self):
        added = samples.Sample("a-new-one", "a-new-one.md", "A new one", "a new one", "2026-11-17", "0000000", "model-x")
        listed = (*samples.SAMPLES, added)
        with patch.object(samples, "SAMPLES", listed), \
                patch.object(samples, "_BY_SLUG", {sample.slug: sample for sample in listed}):
            self.assertIn("/samples/a-new-one", [path for path, _ in crawlers.public_paths()])
            _, head = self._served("/samples/a-new-one")
        self.assertEqual(head.canonical, [f"{self.origin}/samples/a-new-one"])
        # ...and once it is taken off again the same address has none.
        _, head = self._served("/samples/a-new-one")
        self.assertEqual(head.canonical, [])

    def test_no_document_at_an_unlisted_address_has_one(self):
        """A run page that named the home page as its canonical address would
        tell a search engine the run IS the home page, and it says noindex
        besides. Same for the reader at a name that is not a listed sample,
        which would otherwise be filed as the list."""
        for path in (*_UNLISTED_DOCUMENTS, *_UNLISTED_SAMPLES):
            with self.subTest(path=path):
                text, head = self._served(path)
                self.assertEqual(head.canonical, [])
                self.assertNotRegex(text.lower(), r"rel\s*=\s*[\"']?canonical")
                self.assertEqual(head.tags.get("robots"), [_NOINDEX])
        # The source the two are made from does carry one, so the absence
        # above is a removal and not a page that never had it.
        for name in ("index.html", "samples.html"):
            self.assertEqual(len(_head((_WEB / name).read_text(encoding="utf-8")).canonical), 1, name)

    def test_it_holds_where_the_saved_source_locator_rewrites_the_page(self):
        """With the locator reachable the home page is no longer the file as
        committed; it keeps its link, and the run page still has none."""
        registered = type("Registered", (), {"page_reachable": staticmethod(lambda _request: True)})()
        with patch.object(api_main, "_source_locator", registered):
            _, home = self._served("/")
            _, run = self._served(f"/run/{_RUN}")
        self.assertEqual(home.canonical, [f"{self.origin}/"])
        self.assertEqual(home.tags["og:url"], home.canonical)
        self.assertEqual(run.canonical, [])

    def test_nothing_that_says_noindex_also_names_a_canonical_address(self):
        """The rule, not the instances: every route that is not on the list
        answers noindex, and an answer that says noindex names no page to be
        kept in its place."""
        public = {path for path, _ in crawlers.public_paths()} | {"/robots.txt", "/sitemap.xml", "/llms.txt","/favicon.ico"}
        asked = 0
        for route in app.routes:
            if "GET" not in (getattr(route, "methods", None) or ()):
                continue
            path = re.sub(r"\{[^}]*\}", "x", route.path)
            if path in public:
                continue
            asked += 1
            with self.subTest(path=path):
                answer = self.client.get(path)
                self.assertEqual(answer.headers.get("x-robots-tag"), _NOINDEX)
                self.assertNotRegex(answer.text.lower(), r"rel\s*=\s*[\"']?canonical")
                self.assertNotIn("rel=\"canonical\"", answer.headers.get("link", ""))
        self.assertGreater(asked, 30, "the walk must reach the API")

    def test_a_sample_name_is_written_into_both_addresses_the_same_way(self):
        """One function writes the sample's name after the list's address in
        og:url and in the canonical link, so a name that needs escaping
        cannot come out differently in the two, or as markup in either."""
        listing = (_WEB / "samples.html").read_text(encoding="utf-8")
        for slug, written in (("plain", "plain"), ('a b"<x>&', "a%20b%22%3Cx%3E%26"), ("\\1/\\g<0>", "%5C1%2F%5Cg%3C0%3E")):
            with self.subTest(slug=slug):
                page = crawlers.sample_page(listing, {
                    "slug": slug, "title": "T", "topic": "t", "committed": "2026-01-01", "model": "m",
                    "language": "English", "overall_score": None, "trl_score": None})
                head = _head(page)
                self.assertEqual(head.canonical, [f"{self.origin}/samples/{written}"])
                self.assertEqual(head.tags["og:url"], head.canonical)
                self.assertEqual(head.alternates, [])
                self.assertEqual(page.count("<link"), listing.count("<link") - 3)

    def test_a_page_without_the_link_is_served_without_one_and_not_broken(self):
        """A self-hosted copy may delete the line. Then no page claims an
        address, the sample head is still the sample's, and nothing raises."""
        listing = (_WEB / "samples.html").read_text(encoding="utf-8")
        without = re.sub(r'<link rel="canonical"[^>]*>\n', "", listing)
        self.assertNotEqual(without, listing)
        entry = samples.sample_summary(samples.SAMPLES[0].slug)
        head = _head(crawlers.sample_page(without, entry))
        self.assertEqual(head.canonical, [])
        self.assertEqual(head.tags["og:url"], [f"{self.origin}/samples/{samples.SAMPLES[0].slug}"])
        self.assertEqual(_head(crawlers.unlisted_page(without)).canonical, [])


class LlmsTxtTests(_Case):
    """The /llms.txt Markdown index for AI assistants."""

    def _links(self, text: str) -> list[tuple[str, str]]:
        return re.findall(r"^- \[([^\]]+)\]\(([^)]+)\):", text, flags=re.M)

    def test_lists_the_samples_in_allowlist_order_and_never_private_or_docs_routes(self):
        response = self.client.get("/llms.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
        self.assertIsNone(response.headers.get("x-robots-tag"))
        self.assertTrue(crawlers.indexable("/llms.txt"))
        self.assertTrue(_is_page_asset("/llms.txt"))

        text = response.text
        self.assertTrue(text.startswith("# Academic Commercialization Assessment\n"))
        self.assertNotIn("/run/", text)
        self.assertNotIn("/docs", text)

        sample_section = text.split("## Sample reports\n\n", 1)[1].split("\n\n## API", 1)[0]
        expected_lines = [
            f"- [{sample.title}]({self.origin}/api/samples/{sample.slug}): "
            f"finished report in {sample.language}, {sample.committed}"
            for sample in samples.SAMPLES
        ]
        self.assertEqual(len(samples.SAMPLES), 7)
        self.assertEqual(sample_section.splitlines(), expected_lines)

        added = samples.Sample("a-new-one", "a-new-one.md", "A new one", "a new one", "2026-12-30", "0000000", "model-x")
        with patch.object(samples, "SAMPLES", (*samples.SAMPLES, added)):
            updated = self.client.get("/llms.txt").text
            self.assertIn(
                f"- [A new one]({self.origin}/api/samples/a-new-one): finished report in English, 2026-12-30",
                updated,
            )

    def test_every_on_site_address_answers_200_anonymously_and_is_allowed_by_robots(self):
        text = self.client.get("/llms.txt").text
        on_site = [url for _, url in self._links(text) if url.startswith(f"{self.origin}/")]
        self.assertEqual(len(on_site), len(samples.SAMPLES) + 2)
        for url in on_site:
            path = urlsplit(url).path
            with self.subTest(path=path):
                self.assertTrue(self._allowed(path))
                answer = self.client.get(path)
                self.assertEqual(answer.status_code, 200)

    def test_get_and_head_answer_and_missing_public_origin_returns_404(self):
        got = self.client.get("/llms.txt")
        head = self.client.head("/llms.txt")
        self.assertEqual((got.status_code, head.status_code), (200, 200))
        self.assertEqual(head.headers["content-type"], got.headers["content-type"])
        self.assertEqual(int(head.headers["content-length"]), len(got.content))
        self.assertIsNone(head.headers.get("x-robots-tag"))

        with patch.object(crawlers, "origin_of", lambda _page: None):
            self.assertEqual(self.client.get("/llms.txt").status_code, 404)
            self.assertEqual(self.client.head("/llms.txt").status_code, 404)


class HreflangTests(_Case):
    """English and Chinese address pairs point at each other and match the sitemap."""

    def _sitemap_urls(self) -> set[str]:
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        root = ET.fromstring(response.content)
        return {url.findtext(f"{_SITEMAP_NS}loc") for url in root}

    def test_the_english_and_chinese_pages_name_each_other_and_match_the_sitemap(self):
        sitemap = self._sitemap_urls()
        pairs = (
            ("/", "/zh"),
            ("/samples", "/zh/samples"),
        )
        for en_path, zh_path in pairs:
            expected = [
                ("en", self.origin + en_path),
                ("zh-CN", self.origin + zh_path),
                ("x-default", self.origin + en_path),
            ]
            for path in (en_path, zh_path):
                with self.subTest(path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    head = _head(response.text)
                    self.assertEqual(head.alternates, expected)
                    for _lang, url in expected:
                        self.assertIn(url, sitemap)

    def test_unlisted_pages_and_single_samples_have_no_hreflang_links(self):
        for path in (*_UNLISTED_DOCUMENTS, *_UNLISTED_SAMPLES,
                     *(f"/samples/{sample.slug}" for sample in samples.SAMPLES)):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(_head(response.text).alternates, [])
                self.assertNotRegex(response.text.lower(), r"<link[^>]*hreflang")


if __name__ == "__main__":
    unittest.main()
