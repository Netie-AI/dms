import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  CreateNotice,
  SpaceRows,
  createAndAdoptSpace,
  loadSpaceSources,
  type SourceState,
} from "@/pages/SpacesPage";
import type { SpaceSummary } from "@/lib/types";

/** vitest runs in node with no DOM, so the page's parts are rendered to markup and their logic called directly. */

const jsonRes = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const alpha: SpaceSummary = { id: "sp-alpha", name: "Alpha Ops", source_count: 2, member_count: 1 };
const beta: SpaceSummary = { id: "sp-beta", name: "Beta Finance", source_count: 0, member_count: 1 };

function rows(spaces: SpaceSummary[], sourceState: Record<string, SourceState>, active: string | null) {
  return renderToStaticMarkup(
    createElement(SpaceRows, {
      spaces,
      activeSpaceId: active,
      sourceState,
      isLg: true,
      shareFlash: null,
      onRetry: () => undefined,
      onSelect: () => undefined,
      onOpenChat: () => undefined,
      onShare: () => undefined,
      onMockStock: () => undefined,
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("TRIAL-01 the card counts uploaded files too", () => {
  it("shows the Space's count when it is higher than the connected list", () => {
    const html = rows(
      [{ ...alpha, source_count: 3 }],
      { "sp-alpha": { status: "ok", sources: [{ id: "1", kind: "sql", ref: "erp", scope: "space", space_id: "sp-alpha", space_name: null }] } },
      null,
    );
    expect(html).toContain("3 sources");
    expect(html).not.toContain("1 sources");
  });
});

describe("SPACES-P0 a new Space appears at once", () => {
  it("renders the new Space and the next step without a reload", async () => {
    const fetchMock = vi.fn(async () =>
      jsonRes(200, {
        space: { id: "sp-new", name: "Q4 close", source_count: 0, member_count: 1 },
        persisted: true,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    let list = [alpha];
    let active: string | null = alpha.id;
    const outcome = await createAndAdoptSpace("Q4 close", {
      addSpace: (s) => {
        list = [...list.filter((x) => x.id !== s.id), s];
      },
      setActiveSpaceId: (id) => {
        active = id;
      },
    });
    expect(active).toBe("sp-new");
    const html =
      rows(list, {}, active) +
      renderToStaticMarkup(createElement(CreateNotice, { outcome, onStudio: () => undefined }));
    expect(html).toContain("Q4 close");
    expect(html).toContain("Alpha Ops");
    expect(html).toContain("Space created. Next: add your files in Studio");
    expect(html).toContain("Go to Studio");
    expect(html).not.toContain("lost when the app restarts");
    expect(html).not.toMatch(/reload/i);
  });

  it("says plainly when the server did not keep the Space", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes(200, {
          space: { id: "sp-mem", name: "Scratch", source_count: 0, member_count: 1 },
          persisted: false,
        }),
      ),
    );
    const outcome = await createAndAdoptSpace("Scratch", {
      addSpace: () => undefined,
      setActiveSpaceId: () => undefined,
    });
    const html = renderToStaticMarkup(createElement(CreateNotice, { outcome, onStudio: () => undefined }));
    expect(html).toContain("This Space will be lost when the app restarts.");
    expect(html).not.toMatch(/reload/i);
  });
});

describe("SPACES-P0 one failed lookup does not hide the list", () => {
  it("shows both names, marks only the failed row, and shows the other row's sources", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes("sp-beta")) return jsonRes(404, { detail: "space_not_found" });
      return jsonRes(200, {
        space_id: "sp-alpha",
        count: 1,
        sources: [{ id: "src1", ref: "sales_2024.csv", kind: "file", scope: "space" }],
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const state = await loadSpaceSources([alpha.id, beta.id]);
    expect(state[alpha.id].status).toBe("ok");
    expect(state[beta.id].status).toBe("error");
    const html = rows([alpha, beta], state, alpha.id);
    expect(html).toContain("Alpha Ops");
    expect(html).toContain("Beta Finance");
    expect(html).toContain("sales_2024.csv");
    expect(html.match(/Sources unavailable/g)).toHaveLength(1);
    expect(html).toContain("Try again");
    expect(html).not.toContain("space_not_found");
    expect(html).not.toContain("404");
  });

  it("shows names at once while sources are still loading", () => {
    const html = rows([alpha, beta], {}, null);
    expect(html).toContain("Alpha Ops");
    expect(html).toContain("Beta Finance");
    expect(html).not.toContain("Sources unavailable");
    expect(html).not.toMatch(/0 sources/);
  });

  it("a refetch of sources does not blank the Space list", () => {
    const loaded = rows(
      [alpha, beta],
      { [alpha.id]: { status: "ok", sources: [] }, [beta.id]: { status: "ok", sources: [] } },
      alpha.id,
    );
    const refreshing = rows(
      [alpha, beta],
      { [alpha.id]: { status: "loading" }, [beta.id]: { status: "loading" } },
      alpha.id,
    );
    expect(refreshing).toContain("Alpha Ops");
    expect(refreshing).toContain("Beta Finance");
    expect(refreshing).toContain("data-testid=\"space-row-sp-alpha\"");
    expect(refreshing).not.toContain("Loading…");
    expect(loaded).toContain("Alpha Ops");
  });

  it("retry looks up only that Space", async () => {
    const fetchMock = vi.fn(async () => jsonRes(200, { space_id: "sp-beta", count: 0, sources: [] }));
    vi.stubGlobal("fetch", fetchMock);
    const state = await loadSpaceSources([beta.id]);
    expect(state[beta.id]).toEqual({ status: "ok", sources: [] });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
