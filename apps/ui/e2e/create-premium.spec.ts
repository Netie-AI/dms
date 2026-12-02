import { expect, test, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";
import path from "node:path";

const SPACE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const ROWS = [
  { month: "Jan", amount: 15 },
  { month: "Feb", amount: 18 },
  { month: "Mar", amount: 21 },
  { month: "Apr", amount: 24 },
  { month: "May", amount: 27 },
  { month: "Jun", amount: 30 },
];

const ARTIFACTS = {
  app: {
    kind: "app",
    title: "Orders",
    parts: [
      {
        id: "by_month",
        title: "Orders by month",
        body: "The chart follows the granted table.",
        rows: ROWS,
        charts: [{ label: "Orders", type: "bar", x: "month", series: ["amount"], rows: ROWS }],
      },
      {
        id: "total",
        title: "June",
        body: "The latest month is the peak.",
        rows: [{ month: "Jun", amount: 30 }],
      },
    ],
  },
  slides: {
    kind: "slides",
    title: "Orders deck",
    parts: [
      {
        id: "s1",
        title: "Trend",
        body: "Orders moved from 15 to 30 across the half.",
        rows: ROWS,
        charts: [{ label: "Monthly orders", type: "line", x: "month", series: ["amount"], rows: ROWS }],
      },
      {
        id: "s2",
        title: "Takeaway",
        body: "The granted table is enough for this reading.",
      },
    ],
  },
  doc: {
    kind: "doc",
    title: "Q1 brief",
    parts: [
      {
        id: "cover",
        title: "What moved",
        body: "Orders rose through the first half. June is the high point at 30.",
        rows: ROWS,
        charts: [{ label: "Orders", type: "bar", x: "month", series: ["amount"], rows: ROWS }],
      },
    ],
  },
} as const;

const SHOTS = "/opt/cursor/artifacts";

function json(data: unknown, status = 200) {
  return {
    status,
    contentType: "application/json",
    body: JSON.stringify(data),
  };
}

function sessionOf(kind: keyof typeof ARTIFACTS, shown: boolean) {
  return {
    session_id: `sess-${kind}`,
    step: shown ? "draft" : "intake",
    shown,
    kind,
    catalog: [{ name: "orders" }],
    artifact: shown ? ARTIFACTS[kind] : null,
    versions: shown ? [{ id: 1, note: "generate" }] : [],
    current_version: shown ? 1 : 0,
    issues: [],
    estimate: { tokens: 11, cost: 0.02 },
    spend: { tokens: 15, usd: 0.02, steps: 1 },
  };
}

async function mockCreate(page: Page, opts?: { delayMs?: number; fail?: string }) {
  const delayMs = opts?.delayMs ?? 0;
  let kind: keyof typeof ARTIFACTS = "app";
  await page.addInitScript(() => {
    window.localStorage.setItem("dms-theme", "graphite");
  });
  await page.route(/\/api\//, async (route) => {
    const url = route.request().url();
    if (url.includes("/v1/auth/me") || url.includes("/v1/auth/login")) {
      await route.fulfill(json({}, 404));
      return;
    }
    if (url.includes("/v1/studio/create/status")) {
      await route.fulfill(json({ enabled: true }));
      return;
    }
    if (url.includes("/status")) {
      await route.fulfill(json({ enabled: false }));
      return;
    }
    if (url.includes("/v1/library/tree")) {
      await route.fulfill(
        json({ space_id: SPACE.id, space_name: SPACE.name, nodes: [] }),
      );
      return;
    }
    if (url.includes("/v1/library/sources") || url.includes("verified-queries")) {
      await route.fulfill(json([]));
      return;
    }
    if (url.includes("/v1/studio/create/sessions") && url.includes("/progress")) {
      await route.fulfill(
        json({
          session_id: `sess-${kind}`,
          step: "cursor",
          label: "The Cursor agent is writing",
          status: "started",
          ticks: [
            { step: "schema", label: "Reading the schema", status: "done", t_ms: 120 },
            { step: "generate", label: "Asking the generator", status: "done", t_ms: 400 },
            { step: "cursor", label: "The Cursor agent is writing", status: "started", t_ms: 2400 },
          ],
        }),
      );
      return;
    }
    if (url.includes("/v1/studio/create/sessions") && route.request().method() === "POST" && url.endsWith("/sessions")) {
      const posted = route.request().postDataJSON() as { kind?: string };
      if (posted.kind === "slides" || posted.kind === "doc" || posted.kind === "app") {
        kind = posted.kind;
      }
      await route.fulfill(json(sessionOf(kind, false)));
      return;
    }
    if (url.includes("/v1/studio/create/sessions") && url.includes("/generate")) {
      if (opts?.fail) {
        await route.fulfill(json({ detail: opts.fail }, 400));
        return;
      }
      if (delayMs) await new Promise((resolve) => setTimeout(resolve, delayMs));
      await route.fulfill(json(sessionOf(kind, true)));
      return;
    }
    if (url.includes("/health")) {
      await route.fulfill(
        json({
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
      );
      return;
    }
    if (url.includes("/v1/spaces")) {
      await route.fulfill(json({ spaces: [SPACE], persisted: false }));
      return;
    }
    if (url.includes("/v1/features")) {
      await route.fulfill(json({}));
      return;
    }
    await route.fulfill(json({}));
  });
}

async function openCreate(page: Page, kind: keyof typeof ARTIFACTS) {
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.goto("/studio");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "graphite");
  const surface = page.getByTestId("create-surface");
  await expect(surface).toBeVisible();
  await page.getByTestId(`create-format-${kind}`).click();
  await expect(page.getByTestId(`create-format-${kind}`)).toHaveAttribute("aria-pressed", "true");
  await surface.locator("label.create-field", { hasText: "Goal" }).locator("input").fill("See order trend");
  await surface.locator("label.create-field", { hasText: "Audience" }).locator("input").fill("Founder");
  await surface.getByRole("button", { name: "Continue" }).click();
  await expect(surface.getByRole("button", { name: "Preview" })).toBeVisible();
}

test.describe("UX-CREATE-PREMIUM-01", () => {
  test.beforeAll(() => {
    mkdirSync(SHOTS, { recursive: true });
  });

  test("finished app, doc, and slides look like deliverables", async ({ page }) => {
    await mockCreate(page);
    for (const kind of ["app", "doc", "slides"] as const) {
      await openCreate(page, kind);
      await page.getByRole("button", { name: "Preview" }).click();
      const preview = page.getByTestId("create-preview");
      await expect(preview).toBeVisible();
      await expect(preview).toHaveAttribute("data-kind", kind);
      await expect(preview).toContainText(ARTIFACTS[kind].title);
      await expect(preview).toContainText(ARTIFACTS[kind].parts[0].body ?? "");
      await preview.screenshot({ path: path.join(SHOTS, `create-${kind}.png`) });
    }
  });

  test("in-flight Cursor run shows live progress", async ({ page }) => {
    await mockCreate(page, { delayMs: 8_000 });
    await openCreate(page, "slides");
    await page.getByRole("button", { name: "Preview" }).click();
    const progress = page.getByTestId("create-progress");
    await expect(progress).toBeVisible();
    await expect(progress.getByTestId("ask-breath")).toBeVisible();
    await expect(progress).toContainText("The Cursor agent is writing");
    await progress.screenshot({ path: path.join(SHOTS, "create-progress.png") });
  });

  test("a Cursor failure is a sentence, not JSON", async ({ page }) => {
    await mockCreate(page, { fail: "cursor_repo_missing" });
    await openCreate(page, "app");
    await page.getByRole("button", { name: "Preview" }).click();
    const fail = page.getByTestId("create-fail");
    await expect(fail).toHaveText("The Create repo is not set, so nothing was sent to Cursor.");
    await expect(fail).not.toContainText("{");
    await expect(fail).not.toContainText("CURSOR_API_KEY");
  });
});
