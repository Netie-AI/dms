import { describe, expect, it } from "vitest";
import { scopeChipLabel } from "./scopeChipLabel";

describe("scopeChipLabel", () => {
  it("shows live source count for active Space", () => {
    expect(scopeChipLabel("Finance", 3)).toBe("Asking: Finance · 3 sources");
    expect(scopeChipLabel("Finance", 1)).toBe("Asking: Finance · 1 source");
  });

  it("falls back to Company when no Space", () => {
    expect(scopeChipLabel(null, 0)).toBe("Asking: Company (default ACL)");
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
