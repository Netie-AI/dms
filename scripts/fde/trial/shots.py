"""Open the real Studio screens in a headless browser and keep screenshots.

Run in a Playwright container that shares the rig's network:
``python shots.py <out-dir> <space-name> "<vague question>"``.
Every step that cannot be done is printed, not hidden.
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8196"
OUT = Path(sys.argv[1])
SPACE, QUESTION = sys.argv[2], sys.argv[3]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 860})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on(
            "response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None
        )

        def shot(name: str) -> None:
            page.screenshot(path=str(OUT / f"{name}.png"))
            text = " | ".join(page.inner_text("body").split("\n"))
            print(f"== {name} {page.url}\n{text[:700]}")

        def step(name: str, fn) -> None:  # type: ignore[no-untyped-def]
            try:
                fn()
                page.wait_for_timeout(4000)
                shot(name)
            except Exception as exc:  # noqa: BLE001 - reported
                print(f"== {name} FAILED {type(exc).__name__}: {str(exc)[:300]}")
                shot(name + "-failed")

        def spaces() -> None:
            page.goto(f"{BASE}/spaces", wait_until="networkidle")
            shot("01-spaces")
            page.get_by_text(SPACE, exact=True).first.click(timeout=15000)

        step("02-space-picked", spaces)

        def nav(label: str) -> None:
            page.get_by_role("link", name=label).first.click(timeout=15000)

        step("03-connect", lambda: nav("Studio"))
        step("04-ontology-review", lambda: nav("Ontology"))

        def ask() -> None:
            page.goto(f"{BASE}/spaces", wait_until="networkidle")
            page.get_by_text(SPACE, exact=True).first.click(timeout=15000)
            page.wait_for_timeout(1500)
            page.locator('a[href="/"]').first.click(timeout=15000)
            box = page.locator("textarea").first
            box.fill(QUESTION, timeout=15000)
            box.press("Enter")
            page.wait_for_timeout(90000)

        step("05-ask", ask)

        def pick() -> None:
            names = page.get_by_role("button").all_inner_texts()
            print("buttons", [n[:60] for n in names if n.strip()])
            choice = page.locator(
                '[data-testid*="reading"] button, [data-testid*="clarify"] button, '
                '[data-testid*="reconfirm"] button'
            )
            if not choice.count():
                choice = page.get_by_role("button", name="Yes")
            choice.first.click(timeout=10000)
            page.wait_for_timeout(90000)

        step("06-ask-back-pick", pick)
        print("errors", errors[:20])
        browser.close()


if __name__ == "__main__":
    main()
