import { expect, test, type Page, type Route } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const OPS = {
  id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
  name: "Warehouse Ops",
  source_count: 2,
  member_count: 1,
};

const TREE = {
  space_id: FINANCE.id,
  space_name: FINANCE.name,
  nodes: [
    {
      id: "folder:sources",
      kind: "folder",
      label: "Sources",
      children: [
        {
          id: "source:sales",
          kind: "leaf",
          label: "sales.csv",
          node_type: "source",
          meta: { kind: "file", scope: "space", ref: "sales.csv" },
        },
      ],
    },
    { id: "folder:bronze", kind: "folder", label: "Bronze", children: [] },
    { id: "folder:warehouse", kind: "folder", label: "Warehouse", children: [] },
    { id: "folder:silver", kind: "folder", label: "Silver", children: [] },
    { id: "folder:gold", kind: "folder", label: "Gold", children: [] },
  ],
};

const ARTIFACT_DIR = "/opt/cursor/artifacts";

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function shot(page: Page, name: string, target?: ReturnType<Page["getByTestId"]>) {
  // A machine without /opt/cursor/artifacts (CI, a NAS) keeps the picture under test-results.
  let dir = ARTIFACT_DIR;
  try {
    fs.mkdirSync(dir, { recursive: true });
  } catch {
    dir = path.join(process.cwd(), "test-results", "state-steady");
    fs.mkdirSync(dir, { recursive: true });
  }
  const file = path.join(dir, name);
  if (target) {
    await target.screenshot({ path: file });
  } else {
    await page.screenshot({ path: file, fullPage: false });
  }
  return file;
}

async function install(
  page: Page,
  opts: {
    holdSources?: boolean;
  } = {},
) {
  let releaseSources: () => void = () => undefined;
  const sourcesGate = opts.holdSources
    ? new Promise<void>((resolve) => {
        releaseSources = resolve;
      })
    : Promise.resolve();
  let holdTree = false;
  let releaseTree: () => void = () => undefined;
  let treeGate = Promise.resolve();
  const spaces = [FINANCE, OPS];

  await page.route("**/api/**", async (route: Route) => {
    const url = route.request().url();
    const method = route.request().method();

    if (url.includes("/v1/auth/me")) {
      return json(route, {});
    }
    if (url.includes("/health")) {
      return json(route, {
        status: "ok",
        ask_mode: "live",
        demo_fallback: false,
        database_configured: false,
        backend: "memory",
        dependencies: {
          cortex: { ok: true, contract_routes: true },
          openvault: { ok: true, trust: { jwks_ok: true } },
        },
      });
    }
    if (url.includes("/v1/features")) {
      return json(route, {});
    }
    if (url.includes("/v1/spaces/") && url.includes("/sources")) {
      if (url.includes(OPS.id)) {
        return json(route, { detail: "space_not_found" }, 404);
      }
      return json(route, {
        space_id: FINANCE.id,
        count: 1,
        sources: [{ id: "src1", ref: "sales.csv", kind: "file", scope: "space" }],
      });
    }
    if (method === "POST" && url.includes("/v1/spaces")) {
      const body = JSON.parse(route.request().postData() || "{}") as { name?: string };
      const space = {
        id: "sp-created",
        name: body.name || "New Space",
        source_count: 0,
        member_count: 1,
      };
      spaces.push(space);
      return json(route, { space, persisted: true });
    }
    if (url.includes("/v1/spaces")) {
      return json(route, { spaces, persisted: false });
    }
    if (url.includes("/v1/library/sources")) {
      await sourcesGate;
      return json(route, [
        { id: "s1", ref: "a.csv", kind: "file", scope: "space" },
        { id: "s2", ref: "b.csv", kind: "file", scope: "space" },
        { id: "s3", ref: "c.csv", kind: "file", scope: "space" },
      ]);
    }
    if (url.includes("/v1/library/tree")) {
      if (holdTree) await treeGate;
      return json(route, TREE);
    }
    return json(route, []);
  });

  return {
    releaseSources,
    holdNextTree: () => {
      holdTree = true;
      treeGate = new Promise<void>((resolve) => {
        releaseTree = resolve;
      });
    },
    releaseTree: () => releaseTree(),
  };
}

test.describe("UX-STATE-STEADY-01", () => {
  test("scope chip does not say 0 sources while the count is loading", async ({ page }) => {
    const { releaseSources } = await install(page, { holdSources: true });
    await page.goto("/");
    const chip = page.getByTestId("scope-chip");
    await expect(chip).toBeVisible();
    await expect(chip).toContainText("… sources");
    await expect(chip).not.toContainText("0 sources");
    await shot(page, "ux-state-steady-scope-chip-loading.png", chip);
    releaseSources();
    await expect(chip).toContainText("3 sources");
    await expect(chip).not.toContainText("0 sources");
  });

  test("library refetch keeps the tree on screen", async ({ page }) => {
    const { holdNextTree, releaseTree } = await install(page);
    await page.goto("/library");
    await expect(page.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
    await expect(page.getByText("sales.csv")).toBeVisible();
    await expect(page.getByTestId("library-tree-body")).toBeVisible();

    holdNextTree();
    await page.getByRole("link", { name: "Manage Spaces" }).click();
    await expect(page.getByRole("heading", { name: "Spaces", level: 1 })).toBeVisible();
    await page.getByRole("link", { name: "Open Database Library" }).click();
    await expect(page.getByTestId("library-tree-body")).toBeVisible();
    await expect(page.getByText("sales.csv")).toBeVisible();
    await expect(page.getByText("Loading tree…")).toHaveCount(0);
    await expect(page.getByTestId("library-refreshing")).toBeVisible();
    await shot(page, "ux-state-steady-library-refresh.png");
    releaseTree();
    await expect(page.getByTestId("library-tree-body")).toBeVisible();
    await expect(page.getByText("sales.csv")).toBeVisible();
  });

  test("Spaces list stays, a failed lookup does not hide a row, create appends", async ({
    page,
  }) => {
    await install(page);
    await page.goto("/spaces");
    await expect(page.getByRole("heading", { name: "Spaces", level: 1 })).toBeVisible();
    await expect(page.getByTestId(`space-row-${FINANCE.id}`)).toBeVisible();
    await expect(page.getByTestId(`space-row-${OPS.id}`)).toBeVisible();
    await expect(page.getByTestId(`space-row-${OPS.id}`).getByText("Warehouse Ops")).toBeVisible();
    await expect(page.getByText("Sources unavailable")).toBeVisible();
    await shot(page, "ux-state-steady-spaces-before-create.png");

    await page.getByPlaceholder("e.g. Q4 close, Supplier audit, Procurement").fill("Q4 close");
    await page.getByRole("button", { name: "Create Space" }).click();
    await expect(page.getByTestId("space-created")).toBeVisible();
    await expect(page.getByTestId("space-row-sp-created")).toBeVisible();
    await expect(page.getByTestId("space-row-sp-created").getByText("Q4 close")).toBeVisible();
    await expect(page.getByTestId(`space-row-${FINANCE.id}`)).toBeVisible();
    await expect(page.getByTestId(`space-row-${OPS.id}`)).toBeVisible();
    await page.getByTestId("space-row-sp-created").scrollIntoViewIfNeeded();
    await shot(page, "ux-state-steady-spaces-after-create.png");
  });
});
