import { expect, test, type Page, type Route } from "@playwright/test";

const SPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const NAV_LABELS = ["Chat", "Spaces", "Library", "Studio", "Ontology", "Amend", "Audit", "Trust", "Runs"];

const LINK = {
  id: "link-1",
  version_id: "ver-1",
  kind: "link",
  payload: {
    name: "orders_customer_fk",
    from_object: "orders",
    from_columns: ["customer_id"],
    to_object: "customers",
    to_columns: ["id"],
    status: "unverified",
    evidence: { child_distinct: 12, matched_parent_keys: 10, coverage: 0.83, max_fanout: 3 },
  },
  status: "proposed",
  source: "compile",
  provenance: {},
  created_by: "fde",
  approved_by: null,
  approval_ref: null,
  ts: "2026-12-02T09:00:00Z",
};

async function waitForChrome(page: Page) {
  await expect(page.getByRole("navigation", { name: "Primary" })).toBeVisible();
  const chat = page.getByRole("link", { name: "Chat", exact: true });
  if (!(await chat.isVisible())) {
    await page.getByRole("button", { name: "Toggle sidebar" }).click();
  }
  await expect(chat).toBeVisible();
}

async function toOperate(page: Page) {
  const btn = page.getByRole("button", { name: "Switch to operator mode" });
  if (await btn.isVisible()) await btn.click();
}

function json(route: Route, status: number, body: unknown) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function install(page: Page, readyGuide: boolean) {
  const store = { ...LINK };
  await page.route("**/api/**", async (route) => {
    const url = route.request().url();
    const method = route.request().method();
    if (url.includes("/v1/features")) {
      await json(route, 200, { ready_guide: readyGuide, sign: false, insight_proof: false, gov_console: false, actions: false });
      return;
    }
    if (url.includes("/health")) {
      await json(route, 200, { status: "ok", ask_mode: "live", demo_fallback: false, database_configured: false, backend: "memory" });
      return;
    }
    if (url.includes("/v1/spaces") && !url.includes("ontology")) {
      await json(route, 200, {
        spaces: [{ id: SPACE, name: "Finance", source_count: 1, member_count: 1 }],
        persisted: false,
      });
      return;
    }
    if (url.includes("/v1/ontology/data/items/") && url.includes("/approve") && method === "POST") {
      store.status = "approved";
      store.approved_by = "ada";
      store.ts = "2026-12-02T10:00:00Z";
      await json(route, 200, store);
      return;
    }
    if (url.includes("/v1/ontology/data/diff")) {
      await json(route, 200, {
        version_id: "ver-1",
        proposed_only: store.status === "proposed" ? [store] : [],
        approved_only: store.status === "approved" ? [store] : [],
        changed: [],
        same: [],
      });
      return;
    }
    if (url.includes("/v1/ready/guide")) {
      await json(route, readyGuide ? 200 : 404, readyGuide
        ? {
            steps: [],
            progress: { done: 0, total: 5 },
            demo: false,
            demo_enabled: false,
            questions: [],
            questions_status: "",
            join_candidates: [],
          }
        : { detail: "ready_guide_disabled" });
      return;
    }
    if (url.includes("/v1/studio/knowledge")) {
      await json(route, 404, { detail: "Not Found" });
      return;
    }
    if (url.includes("/v1/ontology")) {
      await json(route, 200, {
        ok: true,
        pack: "test",
        counts: {
          object_types: 0,
          properties: 0,
          sensitive_properties: 0,
          link_types: 0,
          action_types: 0,
          action_tools: 0,
          action_events: 0,
          functions: 0,
          metrics: 0,
        },
        objects_without_metrics: [],
        object_types: [],
        link_types: [],
        action_types: [],
        functions: [],
        metrics: [],
        nodes: [],
        edges: [],
      });
      return;
    }
    await json(route, 200, {});
  });
}

test.describe("steward approval screen", () => {
  test("flag off: the screen is not reachable and the nav is unchanged", async ({ page }) => {
    await install(page, false);
    await page.goto("/ontology");
    await waitForChrome(page);
    await toOperate(page);
    await expect(page.getByTestId("steward-approval")).toHaveCount(0);
    await expect(page.getByTestId("steward-knowledge")).toHaveCount(0);
    await expect(page.getByTestId("ready-steward-link")).toHaveCount(0);
    const nav = page.getByRole("navigation", { name: "Primary", exact: true });
    const labels = (await nav.getByRole("link").allTextContents()).map((t) => t.trim()).filter(Boolean);
    for (const name of NAV_LABELS) {
      expect(labels.some((row) => row === name || row.startsWith(name))).toBeTruthy();
    }
    expect(labels.some((row) => /steward|approve/i.test(row))).toBeFalsy();
  });

  test("approves one link and sees the audit line", async ({ page }) => {
    await install(page, true);
    await page.goto("/ontology");
    await waitForChrome(page);
    await toOperate(page);
    await expect(page.getByTestId("steward-approval")).toBeVisible();
    await expect(page.getByTestId("steward-evidence-link-1")).toContainText("child_distinct 12");
    await expect(page.getByTestId("steward-decision-link-1")).toContainText("Dirty key");
    await page.getByTestId("steward-approve-link-1").click();
    await expect(page.getByTestId("steward-audit-link-1")).toContainText("Approved by ada at 2026-12-02T10:00:00Z");
  });
});
