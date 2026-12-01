import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { AsyncBoundary, PageHeader } from "@/components/PageShell";
import { FILTERS, RUNS_BLURB, runsEmptyMessage } from "@/pages/RunsPage";

function header(): string {
  return renderToStaticMarkup(
    createElement(PageHeader, { phase: "What ran", title: "Runs", blurb: RUNS_BLURB }),
  );
}

function empty(kind: string, configured?: boolean): string {
  return renderToStaticMarkup(
    createElement(AsyncBoundary, {
      loading: false,
      error: null,
      empty: true,
      emptyMessage: runsEmptyMessage(kind, configured),
      children: createElement("ul"),
    }),
  );
}

describe("runs page", () => {
  it("blurb no longer promises questions that ran", () => {
    const html = header();
    expect(html).not.toMatch(/questions/i);
    expect(html).toContain("File ingests");
    expect(html).toContain("Failed answer reports");
  });

  it("has no Query chip", () => {
    expect(FILTERS.map((f) => f.label)).toEqual(["All", "Ingest"]);
    expect(FILTERS.some((f) => f.id === "query")).toBe(false);
  });

  it("query view says chat questions are not recorded here yet", () => {
    const html = empty("query");
    expect(html).toContain("Questions you ask in chat are not recorded here yet.");
    expect(html).not.toContain("Ingest a file");
  });

  it("other empty states keep the ingest guidance", () => {
    expect(empty("")).toContain("Ingest a file in Studio");
    expect(empty("", false)).toContain("not being saved");
  });
});
