import { describe, expect, it } from "vitest";
import { asCatalogPage, shortDate, sourceLabel, type CatalogSource } from "./CatalogPanel";

const row: CatalogSource = {
  source_id: "00000000-0000-0000-0000-000000000001",
  kind: "postgresql",
  db: "finance",
  connector_id: "pg",
  object_count: 2,
  granted_count: 1,
  objects: [],
  connected_at: "2026-11-30T08:00:00+00:00",
  last_activity_at: null,
  owner: "steward",
};

describe("estate catalog labels", () => {
  it("shows the day a source was connected, or a dash", () => {
    expect(shortDate(row.connected_at)).toBe("2026-11-30");
    expect(shortDate(row.last_activity_at)).toBe("-");
  });

  it("names a cluster table's source by kind and database", () => {
    expect(sourceLabel([row], row.source_id)).toBe("postgresql finance");
    expect(sourceLabel([row], "ffffffff-0000")).toBe("ffffffff");
  });
});

describe("estate catalog body check", () => {
  it("renders nothing for a body that is not a catalog page", () => {
    expect(asCatalogPage([])).toBeNull();
    expect(asCatalogPage(null)).toBeNull();
    expect(asCatalogPage({ sources: "x", total: 1 })).toBeNull();
  });

  it("keeps a real page", () => {
    const page = asCatalogPage({ sources: [row], total: 1, object_total: 2, next_offset: null });
    expect(page?.sources).toHaveLength(1);
    expect(page?.next_offset).toBeNull();
  });
});
