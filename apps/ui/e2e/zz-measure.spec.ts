import { test } from "@playwright/test";

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

test("measure chat chrome", async ({ page }) => {
  await page.goto("/");
  await page.waitForLoadState("networkidle");
  const out = await page.evaluate(() => {
    const r = (el: Element | null) => (el ? Math.round(el.getBoundingClientRect().height * 10) / 10 : null);
    const scroll = document.querySelector('[data-testid="chat-scroll"]');
    const main = scroll?.closest("main") ?? null;
    const kids = main ? [...main.querySelectorAll(":scope > *, :scope > * > *")].map((k) => `${k.tagName}.${(k.getAttribute("data-testid") ?? "")}:${r(k)}`) : [];
    return {
      header: r(document.querySelector("header")),
      thread: r(scroll),
      composer: r(scroll?.nextElementSibling ?? null),
      tabbar: r(document.querySelector('[data-testid="tab-bar"]')),
      kids,
      banners: [...document.querySelectorAll('[role="status"], [role="alert"]')].map((b) => `${(b.textContent ?? "").trim().slice(0, 50)}:${r(b)}`),
    };
  });
  console.log(JSON.stringify(out, null, 1));
});
