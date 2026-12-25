import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * STUDIO-UI-01..04 (#841, #842, #843, #844) and the upload receipt wording.
 * The API is stubbed, so this needs no stack: only the UI server.
 */

const OPS = { id: "dddddddd-dddd-dddd-dddd-dddddddddddd", name: "Warehouse Ops", source_count: 2, member_count: 1 };
const ROUTES = ["/", "/spaces", "/library", "/studio", "/ontology", "/amend", "/audit", "/trust", "/runs", "/admin"];
const TREE = [
  {
    id: "folder:warehouse",
    kind: "folder",
    label: "Warehouse",
    children: [{ id: "warehouse:inventory", kind: "leaf", label: "inventory", meta: { row_count: 7 } }],
  },
];
/** Routes the server mounts only when their feature is on. */
const OPTIONAL = {
  feedback: "/api/v1/feedback/status",
  skills: "/api/v1/studio/skills/status",
  skill_runner: "/api/v1/studio/skill-runner/status",
  estate_catalog: "/api/v1/catalog",
};

/** A page that crashed draws nothing, and nothing is never too small. */
const crashes = (page: Page) => {
  const seen: string[] = [];
  page.on("pageerror", (e) => seen.push(e.message));
  return seen;
};

async function stub(page: Page, mode: "cream" | "graphite", features: Record<string, boolean> = {}, demo = false) {
  await page.addInitScript((m) => localStorage.setItem("dms-theme", m), mode);
  await page.route("**/api/**", async (route: Route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/features") return route.fulfill({ json: features });
    if (Object.values(OPTIONAL).includes(path)) return route.fulfill({ status: 404, json: { detail: "Not Found" } });
    if (path === "/api/health") {
      return route.fulfill({ json: { status: "ok", ask_mode: demo ? "demo" : "live", demo_fallback: false } });
    }
    if (path === "/api/v1/spaces") return route.fulfill({ json: { spaces: [OPS], persisted: true } });
    if (path.endsWith("/sources")) {
      return route.fulfill({ json: { sources: [{ id: "s1", ref: "Ops/sales.csv", kind: "csv", scope: "team" }] } });
    }
    if (path === "/api/v1/library/tree") return route.fulfill({ json: { space_id: OPS.id, space_name: OPS.name, nodes: TREE } });
    if (path.startsWith("/api/v1/library/")) {
      return route.fulfill({
        json: { table: "inventory", kind: "warehouse", row_count: 1, columns: ["sku"], rows: [{ sku: "A" }], read_only: true },
      });
    }
    if (path.startsWith("/api/v1/ontology")) {
      return route.fulfill({ json: { ok: false, reason: "empty_store", hint: "This Space has no approved ontology yet." } });
    }
    if (path === "/api/v1/runs") return route.fulfill({ json: { runs: [], counts: {}, configured: true } });
    if (path === "/api/v1/audit/ledger" || path === "/api/v1/amend/proposals") return route.fulfill({ json: [] });
    return route.fulfill({ json: {} });
  });
}

const paths = (page: Page) => {
  const seen: string[] = [];
  page.on("request", (r) => seen.push(new URL(r.url()).pathname));
  return seen;
};

test.describe("desktop", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("the collapsed rail shows an icon and a name for each page", async ({ page }) => {
    await stub(page, "graphite");
    await page.goto("/");
    const toggle = page.getByRole("button", { name: "Toggle sidebar" });
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    const rail = page.getByTestId("left-nav");
    for (const name of ["Chat", "Spaces", "Library", "Studio", "Ontology", "Amend", "Audit", "Trust", "Runs"]) {
      const link = rail.getByRole("link", { name, exact: true });
      await expect(link.locator("svg path")).toHaveCount(1);
      await expect(link.getByText(name, { exact: true })).toBeVisible();
      const box = (await link.boundingBox())!;
      expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(40);
      await link.click();
      await expect(page).toHaveURL(new RegExp(name === "Chat" ? "/$" : `/${name.toLowerCase()}$`));
    }
  });

  test("Create opens a panel that never covers the demo banner", async ({ page }) => {
    await stub(page, "cream", {}, true);
    await page.goto("/");
    const banner = page.getByText(/^DEMO ASK MODE/);
    for (const item of ["Create app", "Create doc", "Create slides"]) {
      await page.getByRole("button", { name: "+ New" }).click();
      await page.getByRole("button", { name: item }).click();
      const panel = page.getByRole("dialog", { name: item });
      await expect(panel.getByRole("heading", { name: item })).toBeVisible();
      await expect(panel).toContainText("Ask a question first");
      const box = (await panel.boundingBox())!;
      const over = (await banner.boundingBox())!;
      expect(box.height).toBeGreaterThan(200);
      expect(box.y).toBeGreaterThanOrEqual(over.y + over.height - 1);
    }
    await page.getByRole("button", { name: "Ask a question" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.locator("form textarea")).toBeFocused();
  });

  test("Escape closes the Create panel and focus goes back to New", async ({ page }) => {
    await stub(page, "cream");
    await page.goto("/");
    await page.getByRole("button", { name: "+ New" }).click();
    await page.getByRole("button", { name: "Create app" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByTestId("topbar-new")).toBeFocused();
  });

  test("a Space card has no mock wording and no id", async ({ page }) => {
    await stub(page, "cream");
    await page.goto("/spaces");
    const card = page.getByTestId(`space-row-${OPS.id}`);
    await expect(card.getByRole("button", { name: "Open chat" })).toBeVisible();
    await expect(page.locator("main")).not.toContainText(/mock/i);
    await expect(card).not.toContainText(OPS.id);
  });

  test("a loaded file's receipt is a sentence, with no code and no other Space", async ({ page }) => {
    await stub(page, "graphite");
    await page.route("**/api/v1/studio/ingest", (r) =>
      r.fulfill({
        json: {
          files_seen: 1,
          ingested: 1,
          quarantined: 0,
          need_attention: 1,
          reasons: [],
          ingest_id: "i",
          summary: "1 files · 1 ingested · 1 need attention · chat can see it",
          per_class: { TABULAR_DIRTY: 1 },
          chat_can_see_it: true,
          files: [
            {
              file: "customers.csv",
              classification: "TABULAR_DIRTY",
              ingested: true,
              table: "customers_1a2b3c4d",
              reason:
                "column_type_inconsistency+name 'customers' already holds 'customers.csv (another Space)'; stored separately",
              fix: "Normalize types (strip thousands separators), drop trailing notes, then re-ingest.",
            },
          ],
        },
      }),
    );
    await page.goto("/studio");
    const chooser = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: "Add files" }).click();
    await (await chooser).setFiles({ name: "customers.csv", mimeType: "text/csv", buffer: Buffer.from("a\n1\n") });
    const receipt = page.getByTestId("ingest-receipt");
    await expect(receipt).toContainText("Loaded. A column mixes different kinds of values, such as numbers and text.");
    await expect(receipt).not.toContainText(/another Space|already holds|re-ingest|column_type|TABULAR/);
  });
});

test("an optional feature is asked for only when the features read says it is on", async ({ page }) => {
  test.setTimeout(120_000); // ten pages
  const seen = paths(page);
  await stub(page, "graphite", { feedback: false, skills: false, skill_runner: false, estate_catalog: false });
  for (const route of ROUTES) {
    await page.goto(route);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("networkidle");
  }
  expect(seen.filter((p) => Object.values(OPTIONAL).includes(p))).toEqual([]);
});

test("each optional feature is still asked for when it is on", async ({ page }) => {
  const seen = paths(page);
  await stub(page, "graphite", { feedback: true, skills: true, skill_runner: true, estate_catalog: true });
  await page.goto("/studio");
  await expect.poll(() => Object.values(OPTIONAL).filter((p) => !seen.includes(p))).toEqual([]);
});

for (const size of [
  { width: 1440, height: 900, floor: 32 },
  { width: 1024, height: 768, floor: 32 },
  { width: 768, height: 1024, floor: 44 },
  { width: 390, height: 844, floor: 44 },
]) {
  test.describe(`${size.width}px`, () => {
    test.use({ viewport: { width: size.width, height: size.height }, hasTouch: size.floor === 44 });
    test("controls are big enough, text is at least 12px (a phone tab label 11px), nothing runs off the side", async ({ page }) => {
      test.setTimeout(120_000); // ten pages
      const crashed = crashes(page);
      await stub(page, "graphite");
      for (const route of ROUTES) {
        await page.goto(route);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await page.waitForLoadState("networkidle");
        const bad = await page.evaluate((floor) => {
          const out: string[] = [];
          const name = (el: Element) => `${el.tagName} ${(el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 30)}`;
          for (const el of document.querySelectorAll<HTMLElement>("button, select, summary, input:not([type=file])")) {
            if (!el.checkVisibility({ visibilityProperty: true }) || el.closest("[inert], .tap-pad")) continue;
            const mark = /radio|checkbox/.test((el as HTMLInputElement).type);
            const h = ((mark && el.closest("label")) || el).getBoundingClientRect().height;
            if (h < floor - 0.5) out.push(`${Math.round(h)}px ${name(el)}`);
          }
          const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          while (walk.nextNode()) {
            const el = walk.currentNode.parentElement!;
            if (!walk.currentNode.textContent!.trim() || !el.checkVisibility()) continue;
            // The Crew list (crew #13): 12px is the floor; only a phone tab label may be 11px.
            const px = parseFloat(getComputedStyle(el).fontSize);
            const tabLabel = px === 11 && el.closest('[data-testid="tab-bar"]');
            if (px < 12 && !tabLabel) out.push(`small text ${name(el)}`);
          }
          if (document.documentElement.scrollWidth > innerWidth) out.push("page is wider than the screen");
          return out;
        }, size.floor);
        expect(bad, route).toEqual([]);
        expect(crashed, route).toEqual([]);
      }
    });
  });
}
