import { expect, test, type Page, type Route } from "@playwright/test";

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const TEXT = "UNIQUE_PROOF_ANSWER_TEXT";

const ENVELOPE = {
  answer_id: "ans_proof_e2e",
  text: TEXT,
  badge: "L2_VALIDATED",
  abstained: false,
  assumptions: [],
  values: [],
  as_of: "2026-12-02T00:00:00Z",
  sql_used: "SELECT month, rev FROM sales",
  rows: [
    { month: "Jan", rev: 10 },
    { month: "Feb", rev: 4 },
  ],
  contributing_sources: [
    {
      ref_id: "src_sales",
      container: "sales",
      kind: "sql",
      row_count: 2,
      contribution: 1,
    },
  ],
  chart: { kind: "bar", x: "month", y: "rev", title: "Revenue" },
  served_model: "fixture",
  route: "ai",
};

function features(on: boolean) {
  return {
    ready_guide: false,
    sign: false,
    insight_proof: false,
    gov_console: false,
    actions: false,
    proof_panel: on,
  };
}

async function install(page: Page, proofOn: boolean) {
  await page.route("**/api/**", async (route: Route) => {
    const url = route.request().url();
    if (url.includes("/v1/features")) {
      await route.fulfill({ json: features(proofOn) });
      return;
    }
    if (url.includes("/v1/chat/ask")) {
      await route.fulfill({ json: ENVELOPE });
      return;
    }
    if (url.includes("/health")) {
      await route.fulfill({
        json: {
          status: "ok",
          ask_mode: "live",
          demo_fallback: false,
          database_configured: false,
          backend: "memory",
          dependencies: {
            cortex: { ok: true, contract_routes: true },
            openvault: { ok: true, trust: { jwks_ok: true } },
          },
        },
      });
      return;
    }
    if (url.includes("/v1/spaces")) {
      await route.fulfill({ json: { spaces: [FINANCE], persisted: false } });
      return;
    }
    if (url.includes("/v1/library/tree")) {
      await route.fulfill({
        json: {
          space_id: FINANCE.id,
          space_name: FINANCE.name,
          nodes: [],
        },
      });
      return;
    }
    if (url.includes("/v1/studio/verified-queries")) {
      await route.fulfill({ json: [] });
      return;
    }
    if (url.includes("/v1/auth/me")) {
      await route.fulfill({ status: 404, json: { detail: "Not Found" } });
      return;
    }
    if (url.includes("/v1/studio/chat/plan")) {
      await route.fulfill({
        json: {
          plan: { provided: true, text: "plan", query_plan: { metric: "rev" } },
          ontology: {
            tables: { provided: true, text: null, items: ["sales"] },
            joins: { provided: true, text: null, items: [] },
            metrics: { provided: true, text: null, items: ["rev"] },
          },
          clarify: { provided: false, text: null, blocks: false },
        },
      });
      return;
    }
    if (url.includes("/v1/studio/chat/confirm")) {
      await route.fulfill({ json: { execute: true, question: "spend by month" } });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: "{}" });
  });
}

async function askChat(page: Page) {
  await page.goto("/");
  await expect(page.getByPlaceholder(/Ask about your data/i)).toBeVisible();
  await page.getByPlaceholder(/Ask about your data/i).fill("spend by month");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByTestId("answer-message")).toBeVisible();
}

async function askStudio(page: Page) {
  await page.goto("/");
  const mode = page.getByRole("button", { name: "Switch to operator mode" });
  if (await mode.isVisible()) await mode.click();
  await page.goto("/studio");
  await expect(page.getByTestId("studio-chat-turn")).toBeVisible();
  const box = page.getByTestId("studio-chat-question");
  await box.scrollIntoViewIfNeeded();
  await box.fill("spend by month");
  await page.getByTestId("studio-chat-plan").click();
  await expect(page.getByTestId("studio-chat-confirm")).toBeEnabled();
  await page.getByTestId("studio-chat-confirm").click();
  await expect(page.getByTestId("studio-chat-result")).toBeVisible();
}

async function expectProof(page: Page, surface: "chat" | "studio") {
  const panel = page.getByTestId("proof-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId("proof-data")).toBeVisible();
  await expect(page.getByTestId("proof-chart").first()).toBeVisible();
  await expect(page.getByRole("tab", { name: "Query" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Sources" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Stats" })).toBeVisible();
  await expect(page.locator("details")).toHaveCount(0);
  if (surface === "chat") {
    await expect(page.getByTestId("answer-message").getByText(TEXT).first()).toBeVisible();
    await expect(page.getByTestId("proof-panel").getByText(TEXT)).toHaveCount(0);
  } else {
    await expect(page.getByTestId("studio-chat-result").getByText(TEXT).first()).toBeVisible();
    await expect(page.getByTestId("proof-panel").getByText(TEXT)).toHaveCount(0);
  }
  await page.getByRole("tab", { name: "Query" }).click();
  await expect(page.getByTestId("proof-sql")).toBeVisible();
  await expect(page.getByTestId("proof-sql")).toContainText("SELECT month, rev FROM sales");
  await page.getByRole("tab", { name: "Sources" }).click();
  await expect(page.getByTestId("proof-sources")).toContainText("sales");
}

test.describe("proof panel flag on", () => {
  for (const viewport of [
    { name: "desktop", width: 1440, height: 900 },
    { name: "phone", width: 390, height: 844 },
  ]) {
    test(`${viewport.name} chat shows table, chart, query, and sources`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await install(page, true);
      await askChat(page);
      await expectProof(page, "chat");
    });

    test(`${viewport.name} studio shows table, chart, query, and sources`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await install(page, true);
      await askStudio(page);
      await expectProof(page, "studio");
    });
  }
});

test.describe("proof panel flag off", () => {
  test("chat snapshot stays Details, no proof panel", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await install(page, false);
    await askChat(page);
    await expect(page.getByTestId("proof-panel")).toHaveCount(0);
    const details = page.getByTestId("answer-details");
    await expect(details).toBeVisible();
    await expect(details).not.toHaveAttribute("open", "");
    await expect(page.getByText(TEXT).first()).toBeVisible();
  });
});
