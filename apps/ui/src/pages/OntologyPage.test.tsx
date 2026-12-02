import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { OntologyBundle } from "@/lib/types";
import { ONTOLOGY_FIRST_STEP, OntologyPage } from "@/pages/OntologyPage";

const asyncState = vi.hoisted(() => ({
  data: null as OntologyBundle | null,
  error: null as string | null,
  loading: false,
}));

vi.mock("@/lib/useAsync", () => ({
  useAsync: () => ({ ...asyncState, reload: () => undefined }),
}));

vi.mock("@/context/AppContext", () => ({
  useApp: () => ({ activeSpaceId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" }),
}));

function emptyBundle(over: Partial<OntologyBundle["summary"]> = {}): OntologyBundle {
  return {
    summary: { ok: false, reason: "empty_store", ...over },
    objects: [],
    links: [],
    actions: [],
    functions: [],
    metrics: [],
    graph: { nodes: [], edges: [] },
  };
}

function html(): string {
  return renderToStaticMarkup(createElement(MemoryRouter, null, createElement(OntologyPage)));
}

describe("ontology empty first step", () => {
  it("a successful empty store says how to fill it and links to Studio", () => {
    asyncState.data = emptyBundle({
      hint: "This Space has no approved ontology in the store.",
    });
    asyncState.error = null;
    asyncState.loading = false;
    const page = html();
    expect(page).toContain("No ontology for this Space");
    expect(ONTOLOGY_FIRST_STEP).toContain("Ingest a source in Studio");
    expect(page).toContain("Ingest a source in");
    expect(page).toContain("steward confirms the draft");
    expect(page).toContain('href="/studio"');
    expect(page).toContain('data-testid="ontology-first-step"');
    expect(page).not.toContain('data-testid="steward-approval"');
    expect(page).not.toContain('data-testid="steward-knowledge"');
    expect(page).not.toContain("Loading…");
  });

  it("a failed read is not the empty first step", () => {
    asyncState.data = emptyBundle({ reason: "store_unreadable" });
    asyncState.error = null;
    asyncState.loading = false;
    const down = html();
    expect(down).toContain("Ontology store could not be read");
    expect(down).not.toContain("Ingest a source");
    expect(down).not.toContain('data-testid="ontology-first-step"');

    asyncState.data = null;
    asyncState.error = "unreachable";
    asyncState.loading = false;
    const failed = html();
    expect(failed).toContain("unreachable");
    expect(failed).toContain("Try again");
    expect(failed).not.toContain("Ingest a source");
    expect(failed).not.toContain("No ontology for this Space");
  });

  it("Loading is not a clean empty", () => {
    asyncState.data = null;
    asyncState.error = null;
    asyncState.loading = true;
    const page = html();
    expect(page).toContain("Loading…");
    expect(page).not.toContain("Ingest a source");
    expect(page).not.toContain("No ontology for this Space");
  });

  it("missing Space says to pick one, not to ingest", () => {
    asyncState.data = emptyBundle({ reason: "space_required" });
    asyncState.error = null;
    asyncState.loading = false;
    const page = html();
    expect(page).toContain("Pick a Space");
    expect(page).toContain('href="/spaces"');
    expect(page).not.toContain("Ingest a source");
  });
});
