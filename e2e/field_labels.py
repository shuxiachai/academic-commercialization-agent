"""The names of the sign-in, password and key fields, as a reader sees them (#1223)."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def expect_labels(page: Page, form: str, names: dict[str, str]) -> None:
    """These are the form's visible fields, in order, each under its label; at 320 px too."""
    fields = page.locator(f"{form} .gate__input:visible")
    assert fields.evaluate_all("nodes => nodes.map((node) => node.id)") == list(names)
    before = page.viewport_size
    for width in (before["width"], 320):
        page.set_viewport_size({"width": width, "height": before["height"]})
        for field, name in names.items():
            label = page.locator(f'label[for="{field}"]')
            expect(label).to_be_visible()
            expect(label).to_have_text(name)
            under, above = page.locator(f"#{field}").bounding_box(), label.bounding_box()
            assert above["y"] + above["height"] <= under["y"], f"#{field} is not under its label at {width} px."
        wide = page.evaluate(
            "() => [document.documentElement, document.querySelector('.gate__card')]"
            ".map((node) => [node.scrollWidth, node.clientWidth])"
        )
        assert all(content <= room for content, room in wide), f"{form} scrolls sideways at {width} px: {wide}"
    page.set_viewport_size(before)
