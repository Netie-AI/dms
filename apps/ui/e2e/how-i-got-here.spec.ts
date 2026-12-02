import { expect, test, type Page, type Route } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { EXPLAIN_V1_JSON } from "../src/lib/explainFixture";

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const SHOTS = "/opt/cursor/artifacts";

function envelope(over: Record<string, unknown> = {}) {
  return {
    answer_id: "ans_explain",
    text: "I cannot certify that join yet.",
    badge: "ABSTAIN",
    abstained: true,
    assumptions: [],
    values: [],
    rows: [],
    contributing_sources: [],
    as_of: "2026-12-02T00:00:00Z",
    ...over,
  };
}

const EXPLAIN_ABSTAIN = envelope({
  clarify: {
    clarify_id: "c1",
    question: "Which reading?",
    readings: [
      { reading_id: "a", label: "Reading A" },
      { reading_id: "b", label: "Reading B" },
    ],
  },
  explain: EXPLAIN_V1_JSON,
});

const SERVED = envelope({
  answer_id: "ans_done",
  text: "Reading served",
  badge: "L2_VALIDATED",
  abstained: false,
});

const FLAG_OFF = envelope({
  answer_id: "ans_off",
  text: "Which reading?",
  clarify: {
    clarify_id: "c1",
    question: "Which reading?",
    readings: [
      { reading_id: "a", label: "Reading A" },
      { reading_id: "b", label: "Reading B" },
    ],
  },
});

async function install(
  page: Page,
  opts: { envelope: unknown; delayAsk?: boolean },
): Promise<Record<string, unknown>[]> {
  const seen: Record<string, unknown>[] = [];
  await page.route("**/api/**", async (route: Route) => {
    const url = route.request().url();
    const method = route.request().method();
    const isAsk = url.includes("/v1/chat/ask") && !url.includes("/confirm");
    const isPick = url.includes("/v1/chat/clarify/pick");
    if (method === "POST" && (isAsk || isPick)) {
      const body = JSON.parse(route.request().postData() || "{}") as Record<string, unknown>;
      seen.push({ ...body, _route: isPick ? "pick" : "ask" });
      if (opts.delayAsk && isAsk) {
        await new Promise((resolve) => setTimeout(resolve, 2500));
      }
      try {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(isPick ? SERVED : opts.envelope),
        });
      } catch {
        // Cancel aborts the delayed ask.
      }
      return;
    }
    if (url.includes("/v1/studio/ask/") && url.includes("/events")) {
      const body = [
        "retry: 86400000",
        "",
        'data: {"stage":"understand","status":"done","t_ms":120}',
        "",
        'data: {"stage":"write","status":"done","t_ms":400}',
        "",
        'data: {"stage":"check","status":"started","t_ms":800,"detail":"join check could not verify inventory to products"}',
        "",
        "",
      ].join("\n");
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
        body,
      });
      return;
    }
    if (url.includes("/health")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "ok",
          ask_mode: "live",
          demo_fallback: false,
          database_configured: false,
          backend: "memory",
          dependencies: {
            cortex: { ok: true, contract_routes: true },
            openvault: { ok: true, trust: { jwks_ok: true } },
          },
        }),
      });
      return;
    }
    if (url.includes("/v1/spaces")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ spaces: [FINANCE], persisted: false }),
      });
      return;
    }
    if (url.includes("/v1/library/tree")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          space_id: FINANCE.id,
          space_name: FINANCE.name,
          nodes: [],
        }),
      });
      return;
    }
    if (url.includes("/v1/studio/chat/plan")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          plan: { provided: true, text: "plan", query_plan: { metric: "stock_value" } },
          ontology: {
            tables: { provided: true, text: null, items: ["inventory", "products"] },
            joins: { provided: true, text: null, items: [] },
            metrics: { provided: true, text: null, items: ["stock_value"] },
          },
          clarify: { provided: false, text: null, blocks: false },
        }),
      });
      return;
    }
    if (url.includes("/v1/studio/chat/confirm")) {
      const body = JSON.parse(route.request().postData() || "{}") as { question?: string };
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ execute: true, question: body.question || "" }),
      });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  return seen;
}

async function shot(page: Page, name: string): Promise<void> {
  try {
    mkdirSync(SHOTS, { recursive: true });
    await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
  } catch {
    // GitHub CI has no /opt/cursor/artifacts.
  }
}

async function planAndRun(page: Page): Promise<void> {
  await page.goto("/studio");
  const turn = page.getByTestId("studio-chat-turn");
  await expect(turn).toBeVisible();
  await turn.scrollIntoViewIfNeeded();
  await page.getByTestId("studio-chat-question").fill("Total stock value by category");
  await page.getByTestId("studio-chat-plan").click();
  await expect(page.getByTestId("studio-chat-confirm")).toBeEnabled();
  await page.getByTestId("studio-chat-confirm").click();
}

test.describe("EXPL-09 How I got here", () => {
  test("Studio shows live stage detail, the panel, and ask-back from explain.next", async ({
    page,
  }) => {
    const seen = await install(page, { envelope: EXPLAIN_ABSTAIN, delayAsk: true });
    await planAndRun(page);
    await expect(page.getByTestId("ask-stages")).toBeVisible();
    await expect(page.getByTestId("ask-breath")).toBeVisible();
    await expect(page.getByTestId("ask-stage-progress")).toBeVisible();
    await expect(
      page.getByText("Checking result: join check could not verify inventory to products"),
    ).toBeVisible({ timeout: 8_000 });
    await expect(page.getByTestId("how-i-got-here")).toBeVisible({ timeout: 8_000 });
    await expect(page.getByTestId("explain-understood")).toContainText(
      "Total stock value per product category",
    );
    await expect(page.getByTestId("explain-chip-stock_value")).toBeVisible();
    await expect(page.getByTestId("explain-tables")).toContainText("inventory, products");
    await expect(page.getByTestId("explain-stopped")).toBeVisible();
    await expect(page.getByTestId("clarify-card")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Use inventory.product_id = products.id (confirm this link)" }),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Reading A" })).toHaveCount(0);
    const sqlToggle = page.getByTestId("explain-attempt-1-sql").locator("summary");
    await expect(sqlToggle).toBeVisible();
    await sqlToggle.click();
    await expect(page.getByTestId("explain-attempt-1-sql")).toContainText("WITH");
    await shot(page, "how-i-got-here");
    await page
      .getByRole("button", { name: "Use inventory.product_id = products.id (confirm this link)" })
      .click();
    await expect(page.getByTestId("studio-chat-result").getByText("Reading served")).toBeVisible();
    expect(seen[1]).toMatchObject({
      _route: "pick",
      clarify_id: "c1",
      reading_id: "a",
    });
  });

  test("flag off envelope renders no How I got here panel", async ({ page }) => {
    await install(page, { envelope: FLAG_OFF });
    await planAndRun(page);
    await expect(page.getByTestId("clarify-card")).toBeVisible();
    await expect(page.getByRole("button", { name: "Reading A" })).toBeVisible();
    await expect(page.getByTestId("how-i-got-here")).toHaveCount(0);
    await expect(page.getByText("How I got here")).toHaveCount(0);
  });
});

test.describe("EXPL-09 phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("SQL toggle and ask-back stay at least 44px and on screen", async ({ page }) => {
    await install(page, { envelope: EXPLAIN_ABSTAIN });
    await planAndRun(page);
    await expect(page.getByTestId("how-i-got-here")).toBeVisible();
    const sql = page.getByTestId("explain-attempt-1-sql").locator("summary");
    await expect(sql).toBeVisible();
    const sqlBox = await sql.boundingBox();
    expect(sqlBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    const option = page.getByRole("button", {
      name: "Use inventory.product_id = products.id (confirm this link)",
    });
    await expect(option).toBeVisible();
    const box = await option.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(390);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
    await shot(page, "how-i-got-here-phone");
  });
});
