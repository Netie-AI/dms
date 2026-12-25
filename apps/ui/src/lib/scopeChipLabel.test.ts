import { describe, expect, it } from "vitest";
import { scopeChipLabel, scopedSources } from "./scopeChipLabel";

describe("scopeChipLabel", () => {
  it("shows live source count for active Space", () => {
    expect(scopeChipLabel("Finance", 3)).toBe("Asking: Finance · 3 sources");
    expect(scopeChipLabel("Finance", 1)).toBe("Asking: Finance · 1 source");
  });

  it("falls back to Company when no Space", () => {
    expect(scopeChipLabel(null, 0)).toBe("Asking: Company-wide");
  });

  it("does not say 0 sources while the count is still unknown", () => {
    expect(scopeChipLabel("Finance", null)).toBe("Asking: Finance · … sources");
    expect(scopeChipLabel("Finance", undefined)).toBe("Asking: Finance · … sources");
    expect(scopeChipLabel("Finance", null)).not.toMatch(/0 sources/);
    expect(scopeChipLabel("Finance", undefined)).not.toMatch(/0 source/);
  });

  it("says 0 sources only after a settled load that returned zero", () => {
    expect(scopeChipLabel("Finance", 0)).toBe("Asking: Finance · 0 sources");
  });
});

describe("scopedSources", () => {
  it("counts uploaded files, which are not in the connected source list", () => {
    expect(scopeChipLabel("Northwind", scopedSources(0, 9))).toBe("Asking: Northwind · 9 sources");
  });

  it("keeps the connected count when it is higher, and unknown while loading", () => {
    expect(scopedSources(3, 1)).toBe(3);
    expect(scopedSources(0, undefined)).toBe(0);
    expect(scopedSources(null, 9)).toBeNull();
  });
});
