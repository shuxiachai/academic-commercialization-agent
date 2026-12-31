"""/docs is a page of this site, and /redoc is none.

FastAPI's own two pages load a script from cdn.jsdelivr.net and start it
inline. The security policy blocks both, so they answered 200 and stayed blank.
What the page draws is checked in Chromium by e2e/docs_smoke.py.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import access, crawlers
from api import main as api_main
from api.main import app

_WEB = Path(__file__).resolve().parents[1] / "web"
_VENDOR = _WEB / "static" / "vendor" / "swagger-ui"


class DocsPageTests(unittest.TestCase):
    def setUp(self):
        self._code = patch.object(access, "ACCESS_CODE", "secret123")
        self._code.start()
        self.addCleanup(self._code.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_the_page_is_ours_under_the_unchanged_policy(self):
        page = self.client.get("/docs")
        self.assertEqual((page.status_code, page.text), (200, (_WEB / "docs.html").read_text(encoding="utf-8")))
        self.assertEqual(page.headers["content-security-policy"], api_main._SECURITY_HEADERS["Content-Security-Policy"])
        self.assertIn("script-src 'self';", page.headers["content-security-policy"])
        self.assertEqual(page.headers["x-robots-tag"], crawlers.NOINDEX)
        self.assertEqual(page.headers["cache-control"], "no-cache")

    def test_everything_it_loads_is_a_file_of_this_site(self):
        html = self.client.get("/docs").text
        loaded = re.findall(r'<(?:script|link|img)\b[^>]*\b(?:src|href)="([^"]*)"', html)
        self.assertIn("/static/vendor/swagger-ui/swagger-ui-bundle.js", loaded)
        for address in loaded:
            with self.subTest(address=address):
                self.assertTrue(address.startswith("/static/"))
                self.assertEqual(self.client.get(address).status_code, 200)
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)|<style|\son\w+=|\sstyle=")

    def test_no_request_can_be_sent_from_it(self):
        script = (_WEB / "static" / "js" / "docs.js").read_text(encoding="utf-8")
        self.assertIn("supportedSubmitMethods: [],", script)
        self.assertIn("validatorUrl: null,", script)

    def test_the_vendored_files_carry_their_licence_and_version(self):
        self.assertIn("Apache License", (_VENDOR / "LICENSE").read_text(encoding="utf-8"))
        version = re.search(r"`swagger-ui-dist` ([\d.]+)", (_VENDOR / "README.md").read_text(encoding="utf-8"))[1]
        self.assertIn(f"swagger-ui-dist-{version}.tgz", (_VENDOR / "README.md").read_text(encoding="utf-8"))
        self.assertIn(version, (_VENDOR / "swagger-ui-bundle.js").read_text(encoding="utf-8"))

    def test_the_groups_are_listed_runs_first_each_with_a_description(self):
        schema = self.client.get("/openapi.json").json()
        self.assertEqual(
            [(group["name"], group.get("description")) for group in schema["tags"]],
            [
                ("runs", "Start an assessment, follow it, and read its result."),
                ("artifacts", "The files of a finished run: report, PDF, scores and sources."),
                ("papers", "Read a paper so that a run can use it."),
                ("samples", "Example reports. No account needed."),
                ("accounts", "Sign-in, saved API keys and the account's own settings."),
                ("site", "Pages and counts of this website."),
                ("meta", "The state of the service."),
                ("admin", "For the operator of the service only."),
            ],
        )

    def test_every_group_a_route_uses_is_listed_and_no_other(self):
        schema = self.client.get("/openapi.json").json()
        used = {tag for path in schema["paths"].values() for route in path.values() if isinstance(route, dict) for tag in route.get("tags", [])}
        self.assertEqual(used, {group["name"] for group in schema["tags"]})

    def test_redoc_is_the_ordinary_missing_page(self):
        browser = self.client.get("/redoc", headers={"Accept": "text/html"})
        self.assertEqual((browser.status_code, browser.text),
                         (404, (_WEB / "not_found.html").read_text(encoding="utf-8")))
        self.assertEqual(self.client.get("/redoc").status_code, 404)


if __name__ == "__main__":
    unittest.main()
