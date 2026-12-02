import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { AsyncBoundary } from "./PageShell";

const list = createElement("ul", { "data-testid": "kept-list" }, "Alpha Ops");

describe("AsyncBoundary keeps last good UI", () => {
  it("a first load with nothing to show is Loading…", () => {
    const html = renderToStaticMarkup(
      createElement(AsyncBoundary, {
        loading: true,
        error: null,
        children: list,
      }),
    );
    expect(html).toContain("Loading…");
    expect(html).not.toContain("kept-list");
  });

  it("a refetch keeps the previous list instead of a blank Loading… page", () => {
    const html = renderToStaticMarkup(
      createElement(AsyncBoundary, {
        loading: true,
        error: null,
        keepLast: true,
        children: list,
      }),
    );
    expect(html).toContain("kept-list");
    expect(html).toContain("Alpha Ops");
    expect(html).toContain("Refreshing…");
    expect(html).not.toContain(">Loading…<");
    expect(html).toContain("data-refreshing=\"true\"");
  });
});
