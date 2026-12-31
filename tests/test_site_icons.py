"""Tests for the favicon, icons, and a web app manifest."""

from __future__ import annotations


from api import access
from api.main import app

import json
import re
import struct
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
PAGES = ("index.html", "samples.html", "privacy.html", "admin.html", "not_found.html")


def find_links(html:str) -> list[dict[str,str]]:
    """Return every <link ...> tag in the HTML as a dict of attributes."""
    all_links = []
    for tag in re.findall(r"<link\b[^>]*>", html):  #for links
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
        all_links.append(attrs)
    return all_links


def png_size(data: bytes) -> tuple[int,int]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Not a PNG file")
    return struct.unpack(">II", data[16:24])


def ico_sizes(data: bytes) -> set[tuple[int, int]]:  #for the 3 smaller images

    reserved, kind, count = struct.unpack("<HHH", data[:6])
    if reserved != 0 or kind != 1 or count < 1:
        raise ValueError("Not a valid ICO file")
    sizes = set()
    for i in range(count):
        offset = 6 + i * 16
        width = data[offset] or 256
        height = data[offset + 1] or 256
        sizes.add((width, height))
    return sizes


class SiteIconsTests(unittest.TestCase):
    def setUp(self):
        self._code = patch.object(access, "ACCESS_CODE", "secret123")
        self._code.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self._code.stop()

    def test_root_favicon_get_and_head(self):
        get_resp = self.client.get("/favicon.ico")
        head_resp = self.client.head("/favicon.ico")

        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(head_resp.status_code, 200)
        self.assertEqual(int(head_resp.headers["content-length"]), len(get_resp.content))
        self.assertTrue(ico_sizes(get_resp.content))

    def test_page_icons_served_with_expected_sizes(self):
        for page in PAGES:
            html = (WEB_DIR / page).read_text(encoding="utf-8")
            icon_links = [
                link for link in find_links(html)
                if link.get("rel") in ("icon", "apple-touch-icon")
            ]
            self.assertTrue(icon_links, f"{page} is missing icon links")

            for link in icon_links:
                href = link["href"]
                with self.subTest(page=page, href=href):
                    resp = self.client.get(href)
                    self.assertEqual(resp.status_code, 200)

                    if href.endswith(".svg"):
                        self.assertIn(b"<svg", resp.content)
                    elif href.endswith(".ico"):
                        declared = [
                            (int(w), int(h))
                            for w, h in re.findall(r"(\d+)x(\d+)", link.get("sizes", ""))
                        ]
                        actual = ico_sizes(resp.content)
                        for size in declared:
                            self.assertIn(size, actual)
                    elif href.endswith(".png"):
                        expected = (180, 180) if link["rel"] == "apple-touch-icon" else None
                        if link.get("sizes"):
                            w, h = map(int, link["sizes"].split("x"))
                            expected = (w, h)
                        self.assertEqual(png_size(resp.content), expected)

    def test_manifest_icons_served_with_expected_sizes(self):
        manifest_paths = set()
        for page in PAGES:
            html = (WEB_DIR / page).read_text(encoding="utf-8")
            manifest_links = [
                link["href"] for link in find_links(html)
                if link.get("rel") == "manifest"
            ]
            self.assertTrue(manifest_links, f"{page} is missing a manifest link")
            manifest_paths.update(manifest_links)

        for path in sorted(manifest_paths):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200)
            manifest = json.loads(resp.text)
            self.assertTrue(manifest.get("icons"), f"{path} has no icons")

            for icon in manifest["icons"]:
                src = icon["src"]
                with self.subTest(manifest=path, src=src):
                    icon_resp = self.client.get(src)
                    self.assertEqual(icon_resp.status_code, 200)

                    width, height = png_size(icon_resp.content)
                    self.assertEqual(f"{width}x{height}", icon["sizes"])

                    name_size = re.search(r"-(\d+)\.png$", src)
                    if name_size:
                        px = int(name_size.group(1))
                        self.assertEqual((width, height), (px, px))


if __name__ == "__main__":
    unittest.main()