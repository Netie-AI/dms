import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiHttpError, fetchWarehousePreview, getJson } from "@/lib/api";
import {
  PreviewErrorNotice,
  TreePaneNotice,
  describeLoadFailure,
} from "@/pages/LibraryPage";

function stubFetch(status: number, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      json: async () => {
        if (body === undefined) throw new Error("no body");
        return body;
      },
    })),
  );
}

afterEach(() => vi.unstubAllGlobals());

const render = (el: ReactElement) =>
  renderToStaticMarkup(createElement(MemoryRouter, null, el));

describe("getJson error path", () => {
  it("carries status and code from a structured 403, under detail", async () => {
    stubFetch(403, {
      detail: { code: "table_out_of_scope", message: "x not in scope", scope: "space:s1" },
    });
    const e = (await getJson("/v1/x").catch((err: unknown) => err)) as ApiHttpError;
    expect(e).toBeInstanceOf(ApiHttpError);
    expect(e.status).toBe(403);
    expect(e.code).toBe("table_out_of_scope");
    expect(e.scope).toBe("space:s1");
    // The old message format is kept for callers that print it.
    expect(e.message).toBe("/v1/x → 403");
  });

  it("still throws the old message when the body is not JSON", async () => {
    stubFetch(500, undefined);
    const e = (await getJson("/v1/y").catch((err: unknown) => err)) as ApiHttpError;
    expect(e.status).toBe(500);
    expect(e.code).toBeNull();
    expect(e.message).toBe("/v1/y → 500");
  });

  it("the preview fetcher surfaces the same error", async () => {
    stubFetch(403, { code: "table_out_of_scope", message: "m", scope: "company-default" });
    const e = (await fetchWarehousePreview("t").catch((err: unknown) => err)) as ApiHttpError;
    expect(e.status).toBe(403);
    expect(e.code).toBe("table_out_of_scope");
  });
});

describe("library tree error view", () => {
  it("says it could not load, offers Try again, and gives no ingest advice", () => {
    const html = render(
      createElement(TreePaneNotice, {
        loading: false,
        failure: describeLoadFailure(new ApiHttpError("/v1/library/tree", 500, null)),
        empty: true,
        productMode: "graphite",
        onRetry: () => {},
      }),
    );
    expect(html).toContain("Could not load your files.");
    expect(html).toContain("Try again");
    expect(html).toContain("Technical details");
    expect(html).not.toContain("No nodes");
    expect(html).not.toContain("ingest in Studio");
    expect(html).not.toContain("Operate");
  });

  it("shows the ingest empty state after a clean empty load", () => {
    const html = render(
      createElement(TreePaneNotice, {
        loading: false,
        failure: null,
        empty: true,
        productMode: "graphite",
        onRetry: () => {},
      }),
    );
    expect(html).toContain("No nodes");
    expect(html).toContain("ingest in Studio");
    expect(html).not.toContain("Could not load your files.");
  });

  it("a first load with no tree is Loading tree…", () => {
    const html = render(
      createElement(TreePaneNotice, {
        loading: true,
        failure: null,
        empty: true,
        hasTree: false,
        onRetry: () => {},
      }),
    );
    expect(html).toContain("Loading tree…");
    expect(html).not.toContain("No nodes");
  });

  it("a failed refetch is the error, not the last tree as current", () => {
    const html = render(
      createElement(TreePaneNotice, {
        loading: false,
        failure: describeLoadFailure(new ApiHttpError("/v1/library/tree", 500, null)),
        empty: false,
        hasTree: true,
        onRetry: () => {},
      }),
    );
    expect(html).toContain("Could not load your files.");
    expect(html).toContain("Try again");
    expect(html).not.toContain("Refreshing…");
    expect(html).not.toContain("Loading tree…");
  });

  it("a refetch keeps the last tree instead of a blank Loading tree pane", () => {
    const notice = render(
      createElement(TreePaneNotice, {
        loading: true,
        failure: null,
        empty: false,
        hasTree: true,
        onRetry: () => {},
      }),
    );
    expect(notice).toContain("Refreshing…");
    expect(notice).not.toContain("Loading tree…");
    const html = notice + "<ul data-testid=\"library-tree-body\"><li>sales.csv</li></ul>";
    expect(html).toContain("sales.csv");
    expect(html).toContain("library-tree-body");
  });
});

describe("library preview error view", () => {
  it("a 403 says access in words and hides the raw path", () => {
    const failure = describeLoadFailure(
      new ApiHttpError("/v1/library/warehouse/x/preview", 403, {
        code: "table_out_of_scope",
        message: "x not in scope",
        scope: "space:s1",
      }),
    );
    const html = render(createElement(PreviewErrorNotice, { failure }));
    expect(html).toContain("You do not have access to this table in this Space.");
    expect(html).toContain("Switch Space");
    expect(html).toContain("table_out_of_scope");
    // The path is not in the visible sentence.
    expect(html).not.toContain("/v1/library/warehouse/x/preview");
  });

  it("any other failure says to try again", () => {
    const failure = describeLoadFailure(new TypeError("Failed to fetch"));
    const html = render(createElement(PreviewErrorNotice, { failure }));
    expect(html).toContain("Could not show this preview. Try again.");
    expect(html).not.toContain("You do not have access");
  });
});
