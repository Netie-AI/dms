import { describe, expect, it } from "vitest";
import { applyFetchedSpaces, insertCreatedSpace } from "./spaceList";
import type { SpaceSummary } from "./types";

const alpha: SpaceSummary = { id: "sp-a", name: "Alpha Ops", source_count: 2, member_count: 1 };
const beta: SpaceSummary = { id: "sp-b", name: "Beta Finance", source_count: 0, member_count: 1 };
const harmoni: SpaceSummary = {
  id: "sp-h",
  name: "Harmoni Pharmacy Group (FDE sim 2026-11-28)",
  source_count: 1,
  member_count: 1,
};

describe("applyFetchedSpaces", () => {
  it("adopts the first server list", () => {
    const next = applyFetchedSpaces([alpha], [alpha, beta], { replace: true });
    expect(next.map((s) => s.id)).toEqual(["sp-a", "sp-b"]);
  });

  it("a background fetch does not insert a Space the user did not create", () => {
    const next = applyFetchedSpaces([alpha, beta], [alpha, beta, harmoni], { replace: false });
    expect(next.map((s) => s.name)).toEqual(["Alpha Ops", "Beta Finance"]);
    expect(next.some((s) => s.id === "sp-h")).toBe(false);
  });

  it("a background fetch does not reorder", () => {
    const next = applyFetchedSpaces([beta, alpha], [alpha, beta], { replace: false });
    expect(next.map((s) => s.id)).toEqual(["sp-b", "sp-a"]);
  });

  it("a background fetch refreshes counts on rows already shown", () => {
    const next = applyFetchedSpaces([alpha, beta], [{ ...alpha, source_count: 5 }, beta], {
      replace: false,
    });
    expect(next[0].source_count).toBe(5);
    expect(next.map((s) => s.id)).toEqual(["sp-a", "sp-b"]);
  });

  it("an explicit refresh takes the server list and keeps a Space the user just created", () => {
    const created = { id: "sp-new", name: "Q4 close", source_count: 0, member_count: 1 };
    const next = applyFetchedSpaces([alpha, created], [alpha, beta], {
      replace: true,
      keepIds: new Set(["sp-new"]),
    });
    expect(next.map((s) => s.id)).toEqual(["sp-a", "sp-b", "sp-new"]);
  });
});

describe("insertCreatedSpace", () => {
  it("appends a new Space without reordering the rest", () => {
    const next = insertCreatedSpace([alpha, beta], harmoni);
    expect(next.map((s) => s.id)).toEqual(["sp-a", "sp-b", "sp-h"]);
  });

  it("updates an existing id in place", () => {
    const next = insertCreatedSpace([alpha, beta], { ...alpha, source_count: 9 });
    expect(next.map((s) => s.id)).toEqual(["sp-a", "sp-b"]);
    expect(next[0].source_count).toBe(9);
  });
});
