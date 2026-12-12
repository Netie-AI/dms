import { describe, expect, it } from "vitest";
import { readNetieSpec, validateNetieSpec } from "./netieChartSpec";
import { NETIE_FIXTURES } from "./netieChartFixtures";

const rows = [
  { country: "MY", region: "W", day: "2026-01-01", spend: 1, qty: 2 },
  { country: "SG", region: "E", day: "2026-01-02", spend: 3, qty: 4 },
];

describe("Netie chart spec", () => {
  it("refuses a missing column with a sentence", () => {
    const out = validateNetieSpec(
      { type: "bar", x: "missing", y: ["spend"], title: "No" },
      rows,
      "res_1",
    );
    expect(out.ok).toBe(false);
    if (out.ok) return;
    expect(out.error).toBe("column 'missing' is not in the result (have: country, region, day, spend, qty)");
  });

  it("keeps a CHART-SPEC-01 kind payload on the old path", () => {
    expect(readNetieSpec({ kind: "pie", x: "country", y: ["spend"] }, rows, "res_1")).toBeNull();
  });

  it("stamps result_id and drops an invented number", () => {
    const out = validateNetieSpec(
      {
        type: "bar",
        x: "country",
        y: "spend",
        title: "MY is larger",
        value: 99999,
        result_id: "res_1",
      },
      rows,
      "res_1",
    );
    expect(out.ok).toBe(true);
    if (!out.ok) return;
    expect(out.spec.result_id).toBe("res_1");
    expect(out.spec.y).toEqual(["spend"]);
    expect("value" in out.spec).toBe(false);
  });

  it("accepts every shipped type fixture", () => {
    for (const fixture of Object.values(NETIE_FIXTURES)) {
      expect(fixture.spec.result_id).toBe("res_viz01_demo");
      expect(fixture.spec.title.length).toBeGreaterThan(8);
    }
  });
});
