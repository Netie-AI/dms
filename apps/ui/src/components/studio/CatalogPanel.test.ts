import { describe, expect, it } from "vitest";
import { shortDate, sourceLabel, type CatalogSource } from "./CatalogPanel";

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
