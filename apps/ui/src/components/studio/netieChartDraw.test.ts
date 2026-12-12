import { describe, expect, it } from "vitest";
import { caption, downsample, echartsOption, prepare, CREAM } from "./netieChartDraw";
import { NETIE_FIXTURES } from "./netieChartFixtures";

describe("Netie chart draw", () => {
  it("downsamples only for drawing and keeps exact totals", () => {
    const rows = Array.from({ length: 500 }, (_, i) => ({
      country: `C${i}`,
      spend: 2,
    }));
    const spec = {
      ...NETIE_FIXTURES.bar.spec,
      aggregations: {},
      x: "country" as const,
      y: ["spend"],
    };
    const prepared = prepare(spec, rows);
    expect(prepared.fullCount).toBe(500);
    expect(prepared.sampled).toBe(true);
    expect(prepared.drawn.length).toBeLessThan(500);
    expect(prepared.totals[0]?.value).toBe(1000);
    expect(caption(prepared, "bar")).toContain("n=500");
    expect(caption(prepared, "bar")).toContain("spend=1,000");
    expect(caption(prepared, "bar")).toContain("drawing");
  });

  it("downsample keeps the first and a later point", () => {
    const items = Array.from({ length: 10 }, (_, i) => i);
    expect(downsample(items, 4).drawn).toEqual([0, 2, 5, 7]);
  });

  it("builds an option for cartesian types and none for kpi", () => {
    const bar = NETIE_FIXTURES.bar;
    const option = echartsOption(bar.spec, prepare(bar.spec, bar.rows), CREAM);
    expect(option?.series).toBeTruthy();
    const kpi = NETIE_FIXTURES.kpi;
    expect(echartsOption(kpi.spec, prepare(kpi.spec, kpi.rows), CREAM)).toBeNull();
  });
});
