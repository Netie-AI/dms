import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Crew issue #13: the one Netie look. Every page at 390x844 and 1440x900, light and dark, with the
 * API stubbed (only the UI server is needed). Each run writes a screenshot per page, size and look
 * under test-results/crew-look/ to be opened and looked at, and checks what a picture cannot: the
 * page never scrolls sideways, Inter is the face in use, and the look follows the system and the
 * switch.
 */

const SHOTS = path.join(process.cwd(), "test-results", "crew-look");
const OPS = { id: "dddddddd-dddd-dddd-dddd-dddddddddddd", name: "Warehouse Ops", source_count: 2, member_count: 3 };
const PAGES = [
  ["chat", "/"],
  ["spaces", "/spaces"],
  ["library", "/library"],
  ["studio", "/studio"],
  ["ontology", "/ontology"],
  ["amend", "/amend"],
  ["audit", "/audit"],
  ["trust", "/trust"],
  ["runs", "/runs"],
  ["admin", "/admin"],
] as const;
const SIZES = [
  { name: "phone", width: 390, height: 844 },
  { name: "desk", width: 1440, height: 900 },
] as const;
const LOOKS = ["light", "dark"] as const;

const TREE = [
  {
    id: "folder:warehouse",
    kind: "folder",
    label: "Warehouse",
    children: [
      { id: "warehouse:inventory", kind: "leaf", label: "inventory", meta: { row_count: 1840 } },
      { id: "warehouse:orders", kind: "leaf", label: "orders", meta: { row_count: 52210 } },
    ],
  },
];

const WIDE_ROWS = ["KL", "Penang", "Johor", "Sabah", "Sarawak"].map((region, i) => ({
  region,
  revenue_myr: 48210.5 - i * 6120.25,
  orders: 340 - i * 41,
  avg_basket_myr: 141.8 - i * 3.2,
  returns: 12 + i,
  top_product: ["SKU-BETA", "SKU-ALPHA", "SKU-GAMMA", "SKU-BETA", "SKU-DELTA"][i],
  first_order: "2026-11-01",
  last_order: "2026-11-30",
}));

export const ANSWER = {
  answer_id: "ans_look",
  text: "Revenue in November was RM 48,210.50 in KL, the highest of five regions. Penang followed at RM 42,090.25.",
  values: [
    { id: "v1", value: 48210.5, unit: "MYR", label: "KL revenue" },
    { id: "v2", value: 42090.25, unit: "MYR", label: "Penang revenue" },
  ],
  badge: "L2_VALIDATED",
  abstained: false,
  confidence: { label: "checked", score: null, measured: null, reasons: [] },
  sql_used: "SELECT region, SUM(amount) AS revenue_myr FROM orders GROUP BY region ORDER BY 2 DESC",
  assumptions: ["November is the calendar month", "Refunds are excluded"],
  as_of: "2026-12-24T00:00:00Z",
  contributing_sources: [
    { ref_id: "s1", container: "orders", kind: "sql", row_count: 52210, contribution: 1, source_kind: "sql", extracted_at: "2026-12-20" },
  ],
  audit_id: "aud_look",
  drillthrough_token: "dt-look",
  ask_mode: "live",
  rows: WIDE_ROWS,
  chart: { kind: "bar", x: "region", y: "revenue_myr", title: "Revenue by region" },
};

const REFUSAL = {
  answer_id: "ans_refuse",
  text: "That join is not an approved link in this Space, so no figure was given.",
  values: [],
  badge: "ABSTAIN",
  abstained: true,
  abstain_reason: "unverified_join:orders_to_staff",
  assumptions: [],
  as_of: "2026-12-24T00:00:00Z",
  contributing_sources: [],
  audit_id: "aud_refuse",
  ask_mode: "live",
};

type Stub = { signedOut?: boolean; askDelayMs?: number };

async function stub(page: Page, look: "light" | "dark", opts: Stub = {}) {
  await page.emulateMedia({ colorScheme: look });
  await page.addInitScript(() => {
    // Once per test, so a reload keeps what the test pinned.
    if (sessionStorage.getItem("crew-look-seeded")) return;
    sessionStorage.setItem("crew-look-seeded", "1");
    localStorage.setItem("dms-theme", "graphite");
    localStorage.removeItem("dms-look");
  });
  await page.route("**/api/**", async (route: Route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (opts.signedOut) {
      if (p === "/api/health") return route.fulfill({ json: { status: "ok", ask_mode: "live", demo_fallback: false } });
      return route.fulfill({ status: 401, json: { detail: { code: "auth_required" } } });
    }
    if (p === "/api/v1/features") return route.fulfill({ json: {} });
    if (p === "/api/health") return route.fulfill({ json: { status: "ok", ask_mode: "live", demo_fallback: false } });
    if (p === "/api/v1/spaces") return route.fulfill({ json: { spaces: [OPS], persisted: true } });
    if (p.endsWith("/sources")) {
      return route.fulfill({
        json: {
          sources: [
            { id: "s1", ref: "Ops/orders.csv", kind: "csv", scope: "team" },
            { id: "s2", ref: "Ops/inventory.xlsx", kind: "xlsx", scope: "team" },
          ],
        },
      });
    }
    if (p === "/api/v1/library/tree") return route.fulfill({ json: { space_id: OPS.id, space_name: OPS.name, nodes: TREE } });
    if (p.startsWith("/api/v1/library/")) {
      return route.fulfill({
        json: { table: "orders", kind: "warehouse", row_count: 5, columns: Object.keys(WIDE_ROWS[0]), rows: WIDE_ROWS, read_only: true },
      });
    }
    if (p.startsWith("/api/v1/ontology")) {
      return route.fulfill({ json: { ok: false, reason: "empty_store", hint: "This Space has no approved ontology yet." } });
    }
    if (p === "/api/v1/runs") return route.fulfill({ json: { runs: [], counts: {}, configured: true } });
    if (p === "/api/v1/audit/ledger" || p === "/api/v1/amend/proposals") return route.fulfill({ json: [] });
    if (p === "/api/v1/chat/ask") {
      const body = JSON.parse(route.request().postData() || "{}") as { question?: string };
      if (opts.askDelayMs) await new Promise((r) => setTimeout(r, opts.askDelayMs));
      return route.fulfill({ json: /staff/i.test(body.question ?? "") ? REFUSAL : ANSWER });
    }
    if (p.includes("/events")) return route.fulfill({ status: 404, json: { detail: "Not Found" } });
    if (p.includes("/status") || p === "/api/v1/catalog") return route.fulfill({ status: 404, json: { detail: "Not Found" } });
    return route.fulfill({ json: {} });
  });
}

async function shot(page: Page, name: string) {
  fs.mkdirSync(SHOTS, { recursive: true });
  // Let fonts and the first paint settle so the picture is the page, not its loading frame.
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
}

async function noSidewaysScroll(page: Page) {
  const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(over, "the page scrolls sideways").toBeLessThanOrEqual(0);
}

for (const size of SIZES) {
  for (const look of LOOKS) {
    test.describe(`${size.name} ${look}`, () => {
      test.use({ viewport: { width: size.width, height: size.height } });
      // A screenshot per test on a shared machine: more time than a plain assertion needs.
      test.describe.configure({ timeout: 90_000 });

      for (const [name, route] of PAGES) {
        test(`${name} page`, async ({ page }) => {
          const errors: string[] = [];
          page.on("pageerror", (e) => errors.push(e.message));
          await stub(page, look);
          await page.goto(route);
          await expect(page.getByTestId("netie-switch")).toBeVisible();
          await shot(page, `${name}-${size.name}-${look}`);
          await noSidewaysScroll(page);
          expect(errors).toEqual([]);
        });
      }

      test("answer page", async ({ page }) => {
        await stub(page, look);
        await page.goto("/");
        const box = page.locator("textarea").first();
        await box.fill("Revenue by region last month");
        await box.press("Enter");
        const answer = page.getByTestId("answer-message").last();
        await expect(answer.getByTestId("answer-text")).toContainText("RM 48,210.50");
        await expect(answer.getByText("generated — check sources")).toBeVisible();
        await answer.evaluate((el) => el.scrollIntoView({ block: "start" }));
        await shot(page, `answer-${size.name}-${look}`);
        await noSidewaysScroll(page);
      });

      test("refusal", async ({ page }) => {
        await stub(page, look);
        await page.goto("/");
        const box = page.locator("textarea").first();
        await box.fill("Revenue per staff member");
        await box.press("Enter");
        const answer = page.getByTestId("answer-message").last();
        await expect(answer.getByText("no answer — on purpose")).toBeVisible();
        await answer.evaluate((el) => el.scrollIntoView({ block: "start" }));
        await shot(page, `refusal-${size.name}-${look}`);
        await noSidewaysScroll(page);
      });

      test("working", async ({ page }) => {
        await stub(page, look, { askDelayMs: 60_000 });
        await page.goto("/");
        const box = page.locator("textarea").first();
        await box.fill("Revenue by region last month");
        await box.press("Enter");
        const stop = page.getByTestId("ask-stages-cancel");
        await expect(stop).toHaveText("Stop");
        await expect(page.getByTestId("ask-now")).toHaveText("Understanding your question");
        await shot(page, `working-${size.name}-${look}`);
        await noSidewaysScroll(page);
        await stop.click();
        await expect(page.getByText("Cancelled.")).toBeVisible();
      });

      test("sign in", async ({ page }) => {
        await stub(page, look, { signedOut: true });
        await page.goto("/");
        await expect(page.getByText("Sign in to Netie")).toBeVisible();
        await shot(page, `signin-${size.name}-${look}`);
        await noSidewaysScroll(page);
      });
    });
  }
}

test.describe("the look itself", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("Inter is the face, from this server", async ({ page }) => {
    const fontHosts: string[] = [];
    page.on("request", (r) => {
      const u = new URL(r.url());
      if (r.resourceType() === "font" && u.origin !== new URL(page.url() || "http://127.0.0.1").origin) fontHosts.push(u.host);
    });
    await stub(page, "light");
    await page.goto("/");
    await page.evaluate(() => document.fonts.ready);
    const family = await page.evaluate(() => getComputedStyle(document.body).fontFamily);
    expect(family.startsWith('"Inter Crew"')).toBe(true);
    expect(await page.evaluate(() => document.fonts.check('14px "Inter Crew"'))).toBe(true);
    expect(fontHosts).toEqual([]);
  });

  test("the system picks light or dark, and the switch pins one", async ({ page }) => {
    await stub(page, "dark");
    await page.goto("/");
    const ground = () => page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--ground").trim());
    expect(await ground()).toBe("#111413");
    const sw = page.getByTestId("look-switch");
    await expect(sw).toHaveAttribute("data-look", "system");
    await sw.click(); // light
    await expect(page.locator("html")).toHaveAttribute("data-look", "light");
    expect(await ground()).toBe("#f6f7f6");
    await sw.click(); // dark
    await expect(page.locator("html")).toHaveAttribute("data-look", "dark");
    expect(await ground()).toBe("#111413");
    await page.emulateMedia({ colorScheme: "light" });
    expect(await ground()).toBe("#111413");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-look", "dark");
    await sw.click(); // system
    await expect(page.locator("html")).not.toHaveAttribute("data-look", /./);
    expect(await ground()).toBe("#f6f7f6");
    const chrome = await page.locator('meta[name="theme-color"]').getAttribute("content");
    expect(chrome).toBe("#f6f7f6");
  });

  test("the mode switch no longer changes the colours", async ({ page }) => {
    await stub(page, "light");
    await page.goto("/");
    const ground = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    const before = await ground();
    await page.getByRole("button", { name: /Switch to (ask|operator) mode/ }).click();
    expect(await ground()).toBe(before);
  });
});
