import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  listRows,
  resolveChart,
  resolveMainChart,
  resolvePanelChart,
  type ChartEnvelope,
} from "./resolveChart";

const here = dirname(fileURLToPath(import.meta.url));

const rows = [
  { month: "Jan", rev: 10, extra: "a" },
  { month: "Feb", rev: 4, extra: "b" },
];

describe("resolveChart", () => {
  it("main and panel are the same function", () => {
    expect(resolveMainChart).toBe(resolveChart);
    expect(resolvePanelChart).toBe(resolveChart);
  });

  it("main and panel match when envelope.chart, chart_spec, and row shape disagree", () => {
    const envelope: ChartEnvelope = {
      chart: { kind: "line", x: "month", y: "rev", title: "Served" },
      chart_spec: { kind: "bar", x: "month", y: ["rev"], series: null },
    };
    const main = resolveMainChart(envelope, rows);
    const panel = resolvePanelChart(envelope, rows);
    expect(main).toEqual(panel);
    expect(main).toEqual({ kind: "line", x: "month", y: "rev", title: "Served" });
  });

  it("falls through to chart_spec when envelope.chart has no kind", () => {
    const got = resolveChart({ chart: { kind: "" as "bar" }, chart_spec: { kind: "bar", x: "month", y: ["rev"], series: null } }, rows);
    expect(got?.kind).toBe("bar");
    expect(Array.isArray((got as { y: unknown }).y) ? (got as { y: string[] }).y : [(got as { y: string }).y]).toEqual(["rev"]);
  });

  it("falls through to row shape when spec names a missing column", () => {
    const got = resolveChart(
      { chart_spec: { kind: "pie", x: "missing", y: ["rev"], series: null } },
      rows,
    );
    expect(got?.kind).toBe("bar");
    expect(got?.x).toBe("month");
  });

  it("a user pick wins", () => {
    const pick = { kind: "pie" as const, x: "month", y: ["rev"], series: null };
    const got = resolveChart(
      { chart: { kind: "line", x: "month", y: "rev" } },
      rows,
      pick,
    );
    expect(got).toEqual(pick);
  });

  it("listRows drops non-objects", () => {
    expect(listRows([{ a: 1 }, null, "x"])).toEqual([{ a: 1 }]);
    expect(listRows(null)).toEqual([]);
  });
});

describe("call sites", () => {
  it("the answer and the panel import the shared resolver; sell does not", () => {
    const answer = readFileSync(join(here, "../AnswerMessage.tsx"), "utf8");
    const panel = readFileSync(join(here, "ProofPanel.tsx"), "utf8");
    const sell = readFileSync(join(here, "../studio/SellAnswerCard.tsx"), "utf8");
    const result = readFileSync(join(here, "../studio/ResultView.tsx"), "utf8");
    expect(answer).toContain("resolveMainChart");
    expect(panel).toContain("resolvePanelChart");
    expect(result).toContain("resolveChart");
    expect(sell).not.toContain("resolveChart");
    expect(sell).toContain("chartFromRows");
  });
});
