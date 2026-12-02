import { describe, expect, it } from "vitest";
import {
  DRILL_PAGE_SIZE,
  cellDisplay,
  figureDrillForPoint,
  figureDrillForValue,
  formatRefusalEvidence,
  headerLabel,
  parseDrillPage,
  readFigureDrill,
  readRefusalEvidence,
} from "./drillApi";
import { FAKE_FIGURE_DRILL, FAKE_REFUSAL_EVIDENCE, fakeDrillPage } from "./proofPathFixtures";

describe("drillApi lane 10 shapes", () => {
  it("reads figure_drill by figure_ref and token", () => {
    expect(
      readFigureDrill({
        figure_drill: [
          { figure_ref: "n", token: "dt_fig_n", filter: { column: "n" }, row_count: 1 },
          { figure_ref: "", token: "skip" },
        ],
      }),
    ).toEqual([{ figure_ref: "n", token: "dt_fig_n", row_count: 1 }]);
    expect(readFigureDrill({})).toEqual([]);
    expect(figureDrillForValue(FAKE_FIGURE_DRILL, { id: "v_spend", label: "MY spend" })?.token).toBe(
      "dt_fig_spend",
    );
  });

  it("matches a chart point by column=value in figure_ref", () => {
    const drills = [{ figure_ref: "qty:warehouse_id=1", token: "dt_w1" }];
    expect(figureDrillForPoint(drills, { warehouse_id: 1, qty: 8 })?.token).toBe("dt_w1");
    expect(figureDrillForPoint(drills, { warehouse_id: 2, qty: 4 })).toBeNull();
    expect(
      figureDrillForPoint(
        [{ figure_ref: "qty:warehouse_id=10", token: "dt_w10" }],
        { warehouse_id: 1, qty: 8 },
      ),
    ).toBeNull();
    expect(
      figureDrillForPoint(
        [{ figure_ref: "qty:warehouse_id=10", token: "dt_w10" }],
        { warehouse_id: 10, qty: 8 },
      )?.token,
    ).toBe("dt_w10");
    expect(
      figureDrillForPoint(
        [
          { figure_ref: "qty:warehouse_id=1", token: "dt_w1" },
          { figure_ref: "qty:warehouse_id=2", token: "dt_w2" },
        ],
        { warehouse_id: 9, qty: 4 },
      ),
    ).toBeNull();
  });

  it("formats refusal evidence from the API label and does not invent counts", () => {
    expect(formatRefusalEvidence(FAKE_REFUSAL_EVIDENCE[0])).toBe(
      "596 of 7,433 rows point at a missing location",
    );
    expect(
      formatRefusalEvidence({
        label: "rows point at a missing location",
        numerator: 596,
        denominator: 7433,
      }),
    ).toBe("596 of 7,433 rows point at a missing location");
    expect(formatRefusalEvidence({ label: "ungranted table" })).toBe("ungranted table");
    expect(readRefusalEvidence({ refusal_evidence: [{ numerator: 1, denominator: 2 }] })).toEqual([]);
  });

  it("parses a paged drillthrough body with label_columns and permalink_token", () => {
    const page = fakeDrillPage(25);
    const parsed = parseDrillPage(
      {
        rows: page.rows,
        total: page.total,
        offset: 25,
        limit: 25,
        columns: page.columns,
        label_columns: page.label_columns,
        permalink_token: page.permalink_token,
      },
      { token: "dt_fig_spend", offset: 25, limit: DRILL_PAGE_SIZE },
    );
    expect(parsed?.total).toBe(40);
    expect(parsed?.offset).toBe(25);
    expect(parsed?.rows).toHaveLength(15);
    expect(parsed?.permalink_token?.startsWith("dth1.")).toBe(true);
    expect(headerLabel("location_id", parsed?.label_columns)).toBe("name");
    expect(cellDisplay(page.rows[0], "location_id", parsed?.label_columns)).toBe("Site 26");
  });

  it("parses today's rows-only body without inventing a total", () => {
    const parsed = parseDrillPage({ rows: [{ a: 1 }] }, { token: "dt" });
    expect(parsed).toEqual({
      rows: [{ a: 1 }],
      offset: 0,
      limit: 1,
    });
    expect(parsed).not.toHaveProperty("total");
  });
});
