"""The API page at /docs in real Chromium, against the real loopback app.

Until 2026-12-30 the page was blank: its script came from another site and was
started inline, and the security policy blocks both. Neither shows in a status
code, so this reads what Chromium drew and what it refused. It lists every
operation of /openapi.json, offers no way to send one, and asks no other site
for anything, in both interface languages and both themes.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from e2e.isolated_app import _configure_isolated_app, _serve
from e2e.smoke_report import capture_failure

_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


def main() -> None:
    with TemporaryDirectory(prefix=".docs-smoke-", dir=".") as directory:
        app, _access = _configure_isolated_app(Path(directory).resolve() / "outputs")
        operations = sum(len(_METHODS & route.keys()) for route in app.openapi()["paths"].values())
        assert operations > 20, operations
        with _serve(app) as base_url, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for locale, theme, back in (("en-US", "light", "Back to the app"), ("zh-CN", "dark", "返回应用")):
                    context = browser.new_context(locale=locale, color_scheme=theme)
                    page = context.new_page()
                    console: list[str] = []
                    elsewhere: list[str] = []
                    page.on("console", lambda message, seen=console: seen.append(message.text))
                    page.on("pageerror", lambda error, seen=console: seen.append(str(error)))
                    page.on("request", lambda request, seen=elsewhere: seen.append(request.url)
                            if not request.url.startswith((base_url + "/", "data:")) else None)
                    try:
                        assert page.goto(base_url + "/docs").status == 200
                        blocks = page.locator("#swagger-ui .opblock")
                        expect(blocks).to_have_count(operations, timeout=30_000)
                        expect(page.get_by_role("link", name=back)).to_be_visible()
                        first = blocks.first
                        first.locator(".opblock-summary-control").click()
                        expect(first.locator(".responses-table").first).to_be_visible()
                        expect(page.get_by_role("button", name="Try it out")).to_have_count(0)
                        expect(page.locator("html.dark-mode")).to_have_count(1 if theme == "dark" else 0)
                        title = page.locator("#swagger-ui .info .title")
                        for width in (375, 320):
                            page.set_viewport_size({"width": width, "height": 812})
                            scroll, client = title.evaluate("node => [node.scrollWidth, node.clientWidth]")
                            assert 0 < scroll <= client, (width, scroll, client)
                        assert console == [], console
                        assert elsewhere == [], elsewhere
                    except BaseException:
                        capture_failure(page, {"console": console, "other_sites": elsewhere})
                        raise
                    context.close()
            finally:
                browser.close()
    print(json.dumps({"browser": "chromium", "operations": operations, "other_sites": 0, "console_messages": 0}))


if __name__ == "__main__":
    main()
