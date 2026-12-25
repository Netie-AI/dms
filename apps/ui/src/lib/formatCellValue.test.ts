import { describe, expect, it } from "vitest";
import { columnDecimals, formatCellValue } from "./formatCellValue";

describe("formatCellValue", () => {
  it("renders _src STRUCT[] without [object Object]", () => {
    const out = formatCellValue([{ ref_id: "src_q3", row: 12 }]);
    expect(out).not.toContain("[object Object]");
    expect(out).toContain("src_q3");
    expect(out).toContain("12");
  });

  it("stringifies nested objects readably", () => {
    const out = formatCellValue({ a: 1, b: "x" });
    expect(out).not.toContain("[object Object]");
    expect(out).toContain('"a":1');
  });
});

describe("one column, one number of decimals", () => {
  const show = (values: unknown[]) => values.map((v) => formatCellValue(v, columnDecimals(values)));

  it("lines money up at two decimals", () => {
    expect(show([184320.5, 142880, 97410.25])).toEqual(["184,320.50", "142,880.00", "97,410.25"]);
    expect(show([184320.5, 142880])).toEqual(["184,320.50", "142,880.00"]);
  });

  it("leaves whole numbers whole and keeps up to four decimals", () => {
    expect(show([400, 1500, null])).toEqual(["400", "1,500", ""]);
    expect(show([0.1234, 2])).toEqual(["0.1234", "2.0000"]);
    expect(show([1 / 3, 1])).toEqual(["0.3333", "1.0000"]);
  });

  it("does not touch text", () => {
    expect(show(["SKU-1", "7.5"])).toEqual(["SKU-1", "7.5"]);
  });
});
