import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AnswerEnvelope } from "@/lib/types";
import {
  ForecastCard,
  ForecastCardView,
  ForecastChart,
  chartScale,
  forecastRequest,
  labelledMonths,
  partMonths,
  pointText,
  SCRIPT_LABEL,
  startError,
  valueTicks,
  type ForecastRow,
  type ForecastRun,
} from "./ForecastCard";
import { MlSteps, stepResult, type MlStep } from "./MlSteps";

const SQL = "SELECT DATE_TRUNC('month', sold_on) AS month, SUM(amount) AS sales FROM bronze.sales GROUP BY 1";

const STEPS: MlStep[] = [
  { name: "read_history", status: "done", started: "t0", ended: "t1", ms: 12.5, result: { rows_read: 37 } },
  { name: "read_dates", status: "done", ms: 1, result: { column: "sold_on", first_day: "2022-01-01", last_day: "2025-01-14" } },
  {
    name: "clean",
    status: "done",
    ms: 2,
    result: {
      full_months: 36,
      first: "2022-01",
      last: "2024-12",
      part_months: [{ month: "2025-01", edge: "end", day: "2025-01-14", missing_days: 17, used: false }],
    },
  },
  { name: "split", status: "done", ms: 0.1, result: { training_months: 33, held_out_first: "2024-10", held_out_last: "2024-12" } },
  { name: "fit:trend_line", status: "done", ms: 8, result: { training_months: 33 } },
  { name: "test", status: "done", ms: 3, result: { average_miss: { trend_line: 58.75 } } },
];

function run(overrides: Partial<ForecastRun> = {}): ForecastRun {
  return {
    run_id: "r1",
    status: "succeeded",
    sql: SQL,
    sql_author: "model",
    script: { file: "ml_forecast_script.py", author: "netie", sha256: "ab12", source: "def forecast(rows):\n    return rows\n" },
    call: "forecast(rows, month='month', value='sales', months_ahead=3, first_day='2022-01-01', last_day='2025-01-14')",
    steps: STEPS,
    output: {
      status: "forecast",
      rows_read: 37,
      months: { first: "2022-01", last: "2024-12", count: 36 },
      part_months: [{ month: "2025-01", edge: "end", day: "2025-01-14", missing_days: 17, used: false }],
      days_known: true,
      baseline: "same_month_last_year",
      winner: "trend_line",
      why: "Straight trend line missed 58.75 on average on the held-out months 2024-10 to 2024-12, less than the baseline's 240.0.",
      range_rule: "forecast plus or minus 1.96 x held-out root mean square miss",
    },
    sentence:
      "Forecast of sales for 2025-01 to 2025-03: 1,795.00, 1,869.90 and 1,910.00, from straight trend line, which missed 58.75 on average on the held-out months 2024-10 to 2024-12 against 240.00 for the same month last year.",
    rows: [
      { month: "2024-09", part: "history", actual: 1500, forecast: null, low: null, high: null },
      { month: "2024-10", part: "held_out", actual: 1530.1, forecast: 1629.17, low: null, high: null },
      { month: "2024-11", part: "held_out", actual: 1605, forecast: 1647, low: null, high: null },
      { month: "2024-12", part: "held_out", actual: 1700, forecast: 1664.82, low: null, high: null },
      { month: "2025-01", part: "forecast", actual: null, forecast: 1795, low: 1667, high: 1923 },
      { month: "2025-02", part: "forecast", actual: null, forecast: 1869.9, low: 1741.9, high: 1997.9 },
      { month: "2025-03", part: "forecast", actual: null, forecast: 1910, low: 1782, high: 2038 },
    ],
    model_rows: [
      { model: "Same month last year (baseline)", name: "same_month_last_year", role: "baseline", status: "ran", held_out_miss: 240, held_out_months: "2024-10 to 2024-12", picked: false },
      { model: "Last month's value (baseline)", name: "last_month_value", role: "baseline", status: "ran", held_out_miss: 150, held_out_months: "2024-10 to 2024-12", picked: false },
      { model: "Straight trend line", name: "trend_line", role: "candidate", status: "ran", held_out_miss: 58.75, held_out_months: "2024-10 to 2024-12", picked: true },
      { model: "Trend plus month of year", name: "trend_and_season", role: "candidate", status: "skipped", held_out_miss: null, held_out_months: "2024-10 to 2024-12", picked: false, skipped_because: "needs 24 training months" },
    ],
    notes: ["2025-01 is left out as a part month: its data ends on 2025-01-14."],
    score_note: "The model was picked on these same 3 months, so its real miss may be larger.",
    dates: { column: "sold_on", first_day: "2022-01-01", last_day: "2025-01-14" },
    ...overrides,
  };
}

function text(html: string): string {
  return html.replace(/<[^>]+>/g, " ").replace(/&#x27;|&#39;/g, "'").replace(/&amp;/g, "&").replace(/\s+/g, " ");
}

describe("ForecastCard", () => {
  it("shows nothing unless the model declared a forecast", () => {
    const env = { answer_id: "a1", text: "History.", values: [], badge: "AI_SQL_RAN", rows: [] } as unknown as AnswerEnvelope;
    expect(forecastRequest(env)).toBeNull();
    expect(renderToStaticMarkup(<ForecastCard envelope={env} spaceId="sp" />)).toBe("");
    const declared = {
      ...env,
      forecast_request: { month_column: "month", value_column: "sales", months_ahead: 3, sql: SQL },
    } as unknown as AnswerEnvelope;
    expect(forecastRequest(declared)?.months_ahead).toBe(3);
    // An abstained answer starts no forecast.
    expect(renderToStaticMarkup(<ForecastCard envelope={{ ...declared, abstained: true }} spaceId="sp" />)).toBe("");
  });

  it("shows the Forecast block, the sentence, the SQL, the chart and the models", () => {
    const out = text(renderToStaticMarkup(<ForecastCardView run={run()} error={null} />));
    expect(out).toContain("Forecast");
    expect(out).toContain("Fitted by Netie's forecasting code");
    expect(out).toContain("Forecast of sales for 2025-01 to 2025-03: 1,795.00, 1,869.90 and 1,910.00");
    expect(out).toContain("2025-01 is left out as a part month: its data ends on 2025-01-14.");
    expect(out).toContain("SQL written by the AI model to read the history");
    expect(out).toContain("FROM bronze.sales GROUP BY 1");
    expect(out).toContain("Same month last year (baseline)");
    expect(out).toContain("58.75");
    expect(out).toContain("picked");
    expect(out).toContain("skipped: needs 24 training months");
    expect(out).toContain("Show the code");
    // Steps come from the record: real durations, real results.
    expect(out).toContain("37 rows read");
    expect(out).toContain("Read the table's own first and last date — 2022-01-01 to 2025-01-14 in sold_on");
    expect(out).toContain("36 months, 2022-01 to 2024-12, part month 2025-01 left out");
    // Next to the score: picked on the same months it is scored on.
    expect(out).toContain(
      "The model was picked on these same 3 months, so its real miss may be larger. Each model's average miss on the held-out months",
    );
    expect(out).toContain("13 ms");
    const html = renderToStaticMarkup(<ForecastCardView run={run()} error={null} />);
    expect(html).toContain('data-mark="history"');
    expect(html).toContain('data-mark="held-out"');
    expect(html).toContain('data-mark="forecast"');
    expect(html).toContain('data-mark="range"');
    expect(html).toContain('tabindex="0"');
    expect(html).not.toContain("<img");
  }, 30000);

  it("opens the exact code, the call and the output of the run, labelled as Netie's", () => {
    const out = text(renderToStaticMarkup(<ForecastCardView run={run()} error={null} startOpen />));
    expect(out).toContain(
      "Netie's fitting code, shipped with the app. The AI does not write or change it while you ask. · ml_forecast_script.py",
    );
    expect(out).not.toContain("not by AI");
    expect(out).toContain("Table's own dates 2022-01-01 to 2025-01-14, read by the server from sold_on");
    expect(out).toContain("Part months 2025-01 (data ends 2025-01-14, 17 days short): left out");
    expect(out).toContain("sha256 ab12");
    expect(out).toContain("def forecast(rows): return rows");
    expect(out).toContain(
      "forecast(rows, month='month', value='sales', months_ahead=3, first_day='2022-01-01', last_day='2025-01-14')",
    );
    expect(out).toContain("Rows read 37");
    expect(out).toContain("2022-01 to 2024-12 (36 full months)");
    expect(out).toContain("Winner Straight trend line");
    // Both baselines, each with its own miss in the model table.
    expect(out).toContain("Baselines Same month last year (baseline) and Last month's value (baseline)");
    expect(out).toContain("Last month's value (baseline) 150.00");
    expect(out).toContain("less than the baseline's 240.0");
    expect(out).toContain("Copy the code");
    // Table view: every month with its figures.
    expect(out).toContain("Held out (test)");
    expect(out).toContain("1,629.17");
    expect(out).toContain("1,667.00");
  });

  it("draws no forecast line when nothing beat the baseline, and says so", () => {
    const none = run({
      output: { ...run().output, status: "no_better_than_baseline", winner: null },
      sentence:
        "No model beat the simple baseline on the held-out months 2024-10 to 2024-12 (same month last year missed 0.00 on average), so no forecast line is drawn.",
      rows: run().rows!.filter((r) => r.part !== "forecast").map((r) => ({ ...r, forecast: null })),
      model_rows: run().model_rows!.map((m) => ({ ...m, picked: false })),
    });
    const html = renderToStaticMarkup(<ForecastCardView run={none} error={null} />);
    const out = text(html);
    expect(out).toContain("No model beat the simple baseline");
    expect(out).toContain("No forecast line: see the sentence above");
    expect(html).not.toContain('data-mark="forecast"');
    expect(html).not.toContain('data-mark="range"');
    expect(html).not.toContain("picked</span>");
  });

  it("a refused run says why in one sentence and draws nothing", () => {
    const refused = run({
      status: "refused",
      output: { status: "refused", reason: "too_short" },
      sentence: "There are 10 full months of history and this forecast needs at least 15, so no forecast line is drawn.",
      rows: [],
      model_rows: [],
      steps: [
        { name: "read_history", status: "done", ms: 3, result: { rows_read: 11 } },
        { name: "clean", status: "refused", ms: 1, result: { reason: "too_short" } },
      ],
    });
    const html = renderToStaticMarkup(<ForecastCardView run={refused} error={null} />);
    expect(text(html)).toContain("There are 10 full months of history and this forecast needs at least 15");
    expect(text(html)).toContain("stopped Clean — Reason: too short");
    expect(html).not.toContain('data-testid="forecast-chart"');
  });

  it("while the run is open shows only the steps the server wrote, no guessed stage", () => {
    const open = run({ status: "running", steps: [{ name: "read_history", status: "running", started: "t0" }], sentence: null });
    const out = text(renderToStaticMarkup(<ForecastCardView run={open} error={null} />));
    expect(out).toContain("running Read history");
    expect(out).not.toContain("Clean");
    expect(out).not.toContain("Forecast of");
    const waiting = text(renderToStaticMarkup(<ForecastCardView run={null} error={null} />));
    expect(waiting).toContain("Waiting for the server to start the first step.");
  });

  it("a failed step shows as failed with its reason", () => {
    const steps: MlStep[] = [
      { name: "fit:trend_line", status: "failed", ended: "t", result: { reason: "step_failed" } },
    ];
    const out = text(renderToStaticMarkup(<MlSteps steps={steps} open={false} />));
    expect(out).toContain("failed Fit: straight trend line — Reason: step failed");
    expect(stepResult({ name: "pick", status: "done", result: { why: "it missed less" } })).toBe("it missed less");
  });

  it("each failure ends in one plain sentence", () => {
    expect(startError(429, "")).toBe("Two forecasts are already running. Wait a moment, then ask again.");
    expect(startError(404, "")).toContain("switched off");
    // An unknown Space is not "switched off": it says what happened and what to do.
    expect(startError(404, "space_not_found")).toBe(
      "This Space was not found, so no forecast was run. Open the Space again, then ask again.",
    );
    expect(startError(403, "gate_unavailable")).toContain("gate_unavailable");
    const out = text(renderToStaticMarkup(<ForecastCardView run={null} error={startError(429, "")} />));
    expect(out).toContain("Two forecasts are already running.");
  });

  it("the readout states the month's stored figures", () => {
    const p = pointText({ month: "2025-02", part: "forecast", actual: null, forecast: 1869.9, low: 1741.9, high: 1997.9 });
    expect(p.name).toBe("2025-02 · Forecast");
    expect(p.shown).toBe("forecast 1,869.90, range 1,741.90 to 1,997.90");
    const h = pointText({ month: "2024-10", part: "held_out", actual: 1530.1, forecast: 1629.17, low: null, high: null });
    expect(h.shown).toBe("actual 1,530.10, tested forecast 1,629.17");
  });
});

function months(n: number): ForecastRow[] {
  return Array.from({ length: n }, (_, i) => {
    const year = 2022 + Math.floor(i / 12);
    const month = String((i % 12) + 1).padStart(2, "0");
    return { month: `${year}-${month}`, part: "history", actual: 1000 + i * 25, forecast: null, low: null, high: null };
  });
}

describe("ForecastChart", () => {
  it("has a value scale with round steps", () => {
    expect(valueTicks(1000, 1900)).toEqual([1000, 1200, 1400, 1600, 1800]);
    expect(valueTicks(5, 5)).toEqual([]);
    const html = renderToStaticMarkup(<ForecastChart rows={months(24)} drawn={false} />);
    expect(html).toContain('data-mark="value-scale"');
    expect(text(html)).toContain("1.2K");
  });

  it("month labels never sit on each other, at any length", () => {
    for (const n of [2, 7, 13, 24, 25, 36, 37, 49]) {
      const html = renderToStaticMarkup(<ForecastChart rows={months(n)} drawn={false} />);
      const xs = [...html.matchAll(/data-mark="month-label" x="([0-9.]+)"/g)].map((m) => Number(m[1]));
      expect(xs.length).toBeGreaterThan(0);
      // The last month is always labelled.
      expect(html).toContain(`>${months(n)[n - 1].month}</text>`);
      for (let i = 1; i < xs.length; i += 1) expect(xs[i] - xs[i - 1]).toBeGreaterThanOrEqual(52);
    }
    expect(labelledMonths(37, 7)).toEqual([1, 8, 15, 22, 29, 36]);
  });

  it("chart text is at least 11 px on a 390 px phone and unchanged on a laptop", () => {
    expect(chartScale(undefined)).toBe(1);
    expect(chartScale(1200)).toBe(1);
    // 390 px screen, the card's padding leaves about 358 px for the chart.
    for (const width of [358, 390]) {
      const k = chartScale(width);
      const html = renderToStaticMarkup(<ForecastChart rows={months(37)} drawn={false} widthPx={width} />);
      const sizes = [...html.matchAll(/font-size="([0-9.]+)"/g)].map((m) => Number(m[1]));
      expect(sizes.length).toBeGreaterThan(0);
      for (const size of sizes) expect((size * width) / 640).toBeGreaterThanOrEqual(10.99);
      const xs = [...html.matchAll(/data-mark="month-label" x="([0-9.]+)"/g)].map((m) => Number(m[1]));
      for (let i = 1; i < xs.length; i += 1) expect(xs[i] - xs[i - 1]).toBeGreaterThanOrEqual(52 * k);
    }
    const wide = renderToStaticMarkup(<ForecastChart rows={months(37)} drawn={false} widthPx={1100} />);
    expect(wide).toContain('font-size="11"');
  });

  it("names part months plainly, one day or many", () => {
    expect(partMonths([])).toBe("none");
    expect(
      partMonths([
        { month: "2024-12", edge: "end", day: "2024-12-30", missing_days: 1, used: true },
        { month: "2022-01", edge: "start", day: "2022-01-15", missing_days: 14, used: false },
      ]),
    ).toBe(
      "2024-12 (data ends 2024-12-30, 1 day short): may be a part month, used; 2022-01 (data starts 2022-01-15, 14 days short): left out",
    );
    expect(SCRIPT_LABEL).toBe(
      "Netie's fitting code, shipped with the app. The AI does not write or change it while you ask.",
    );
  });
});
