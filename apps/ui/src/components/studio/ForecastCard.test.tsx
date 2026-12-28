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
import { MlSteps, monthLabel, monthSpan, stepResult, type MlStep } from "./MlSteps";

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
      why: "Straight trend line was off by 58.75 on average on the months used to test it, Oct to Dec 2024, less than the best simple guess's 150.00.",
      range_rule: "forecast plus or minus 1.96 x the root mean square miss on the test months",
    },
    sentence: "Sales are likely to be about 1,795 in Jan 2025, 1,870 in Feb and 1,910 in Mar.",
    range_sentence: "The likely range is 1,667 to 1,923 in Jan 2025, 1,742 to 1,998 in Feb and 1,782 to 2,038 in Mar.",
    sure: ["Tested on Oct to Dec 2024: it was off by 58.75 on average.", "The best simple guess was off by 150.00."],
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
      { model: "Simple guess: same month last year", name: "same_month_last_year", role: "baseline", status: "ran", held_out_miss: 240, held_out_months: "Oct to Dec 2024", picked: false },
      { model: "Simple guess: last month's value", name: "last_month_value", role: "baseline", status: "ran", held_out_miss: 150, held_out_months: "Oct to Dec 2024", picked: false },
      { model: "Straight trend line", name: "trend_line", role: "candidate", status: "ran", held_out_miss: 58.75, held_out_months: "Oct to Dec 2024", picked: true },
      { model: "Trend plus month of year", name: "trend_and_season", role: "candidate", status: "skipped", held_out_miss: null, held_out_months: "Oct to Dec 2024", picked: false, skipped_because: "needs 24 months to learn from" },
    ],
    notes: ["Jan 2025 is left out as a part month: its data ends on 14 Jan 2025."],
    score_note: "The model was picked on these same 3 months, so it may be further off than this on new months.",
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
    expect(out).toContain("Sales are likely to be about 1,795 in Jan 2025, 1,870 in Feb and 1,910 in Mar.");
    expect(out).toContain("The likely range is 1,667 to 1,923 in Jan 2025");
    expect(out).toContain("Jan 2025 is left out as a part month: its data ends on 14 Jan 2025.");
    expect(out).toContain(
      "How sure is this? Tested on Oct to Dec 2024: it was off by 58.75 on average. The best simple guess was off by 150.00.",
    );
    expect(out).toContain("SQL written by the AI model to read the history");
    expect(out).toContain("FROM bronze.sales GROUP BY 1");
    expect(out).toContain("Simple guess: same month last year");
    expect(out).toContain("How far off, on average");
    expect(out).toContain("Months used to test it");
    expect(out).toContain("58.75");
    expect(out).toContain("picked");
    expect(out).toContain("skipped: needs 24 months to learn from");
    expect(out).toContain("Show the code");
    // Steps come from the record: real durations, real results.
    expect(out).toContain("37 rows read");
    expect(out).toContain("Read the table's own first and last date — 2022-01-01 to 2025-01-14 in sold_on");
    expect(out).toContain("36 full months, Jan 2022 to Dec 2024, part month Jan 2025 left out");
    expect(out).toContain("Set the last months aside to test it — learns from 33 months, tested on Oct to Dec 2024");
    // The note that the model was picked on the months it is scored on stays, in plain words.
    expect(out).toContain("so it may be further off than this on new months");
    expect(out).toContain("13 ms");
    for (const word of ["Held-out", "held-out", "Baseline", "baseline", "Average miss", "fit last month value"]) {
      expect(out).not.toContain(word);
    }
    const html = renderToStaticMarkup(<ForecastCardView run={run()} error={null} />);
    expect(html).toContain('data-mark="history"');
    expect(html).toContain('data-mark="held-out"');
    expect(html).toContain('data-mark="forecast"');
    expect(html).toContain('data-mark="range"');
    expect(html).toContain('tabindex="0"');
    expect(html).not.toContain("<img");
  }, 30000);

  it("puts the sentence first, then the chart, then how sure, then how it was made, folded", () => {
    const html = renderToStaticMarkup(<ForecastCardView run={run()} error={null} />);
    const at = (id: string) => html.indexOf(`data-testid="${id}"`);
    const order = ["forecast-sentence", "forecast-range", "forecast-chart", "forecast-sure", "forecast-made"].map(at);
    for (const i of order) expect(i).toBeGreaterThan(-1);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    // The steps, the models, the SQL and the code are inside "How it was made".
    for (const id of ["ml-steps", "forecast-models", "forecast-sql", "forecast-show-code"]) {
      expect(at(id)).toBeGreaterThan(at("forecast-made"));
    }
    // A finished run shows it folded.
    const made = /<details[^>]*data-testid="forecast-made"[^>]*>/.exec(html)?.[0] ?? "";
    expect(made).not.toMatch(/\sopen/);
    // While the run goes on it is open, so the steps tick off as the server writes them.
    const going = renderToStaticMarkup(
      <ForecastCardView run={run({ status: "running", steps: STEPS.slice(0, 2), sentence: null })} error={null} />,
    );
    const openMade = /<details[^>]*data-testid="forecast-made"[^>]*>/.exec(going)?.[0] ?? "";
    expect(openMade).toMatch(/\sopen/);
    expect(going).not.toContain('data-testid="forecast-sure"');
    expect(going).not.toContain('data-testid="forecast-chart"');
  });

  it("opens the exact code, the call and the output of the run, labelled as Netie's", () => {
    const out = text(renderToStaticMarkup(<ForecastCardView run={run()} error={null} startOpen />));
    expect(out).toContain(
      "Netie's fitting code, shipped with the app. The AI does not write or change it while you ask. · ml_forecast_script.py",
    );
    expect(out).not.toContain("not by AI");
    expect(out).toContain("Table's own dates 2022-01-01 to 2025-01-14, read by the server from sold_on");
    expect(out).toContain("Part months Jan 2025 (data ends 2025-01-14, 17 days short): left out");
    expect(out).toContain("sha256 ab12");
    expect(out).toContain("def forecast(rows): return rows");
    expect(out).toContain(
      "forecast(rows, month='month', value='sales', months_ahead=3, first_day='2022-01-01', last_day='2025-01-14')",
    );
    expect(out).toContain("Rows read 37");
    expect(out).toContain("Jan 2022 to Dec 2024 (36 full months)");
    expect(out).toContain("Picked Straight trend line");
    // Both simple guesses, each with its own miss in the model table, shown once.
    expect(out).toContain("Simple guesses Simple guess: same month last year and Simple guess: last month's value");
    expect(out).toContain("Simple guess: last month's value 150.00");
    expect(out).toContain("less than the best simple guess's 150.00");
    expect(out.split("How far off each model was").length - 1).toBe(1);
    expect(out).toContain("Copy the code");
    // Table view: every month with its figures.
    expect(out).toContain("Used to test it");
    expect(out).toContain("1,629.17");
    expect(out).toContain("1,667.00");
  });

  it("draws no forecast line when nothing beat the simple guesses, and says so", () => {
    const none = run({
      output: { ...run().output, status: "no_better_than_baseline", winner: null },
      sentence:
        "No model was less off than the simple guesses on the months used to test it, Oct to Dec 2024 (same month last year was off by 0.00 on average), so no forecast line is drawn.",
      rows: run().rows!.filter((r) => r.part !== "forecast").map((r) => ({ ...r, forecast: null })),
      model_rows: run().model_rows!.map((m) => ({ ...m, picked: false })),
    });
    const html = renderToStaticMarkup(<ForecastCardView run={none} error={null} />);
    const out = text(html);
    expect(out).toContain("No model was less off than the simple guesses");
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
    expect(text(html)).toContain("stopped Check every month — Reason: too short");
    expect(html).not.toContain('data-testid="forecast-chart"');
  });

  it("while the run is open shows only the steps the server wrote, no guessed stage", () => {
    const open = run({ status: "running", steps: [{ name: "read_history", status: "running", started: "t0" }], sentence: null });
    const out = text(renderToStaticMarkup(<ForecastCardView run={open} error={null} />));
    expect(out).toContain("running Read the history");
    expect(out).not.toContain("Check every month");
    expect(out).not.toContain("likely to be");
    const waiting = text(renderToStaticMarkup(<ForecastCardView run={null} error={null} />));
    expect(waiting).toContain("Waiting for the server to start the first step.");
  });

  it("a failed step shows as failed with its reason", () => {
    const steps: MlStep[] = [
      { name: "fit:trend_line", status: "failed", ended: "t", result: { reason: "step_failed" } },
    ];
    const out = text(renderToStaticMarkup(<MlSteps steps={steps} open={false} />));
    expect(out).toContain("failed Fit a straight trend line — Reason: step failed");
    expect(stepResult({ name: "pick", status: "done", result: { why: "it missed less" } })).toBe("it missed less");
    const fit: MlStep[] = [{ name: "fit:last_month_value", status: "done", result: { training_months: 33 } }];
    expect(text(renderToStaticMarkup(<MlSteps steps={fit} open={false} />))).toContain(
      "Simple guess: last month's value — learned from 33 months",
    );
    expect(
      stepResult({ name: "test", status: "done", result: { average_miss: { last_month_value: 150, trend_line: 58.75 } } }),
    ).toBe("how far off, on average: last month's value 150, straight trend line 58.75");
    expect(monthLabel("2025-01")).toBe("Jan 2025");
    expect(monthSpan("2024-10", "2024-12")).toBe("Oct to Dec 2024");
    expect(monthSpan("2024-11", "2025-01")).toBe("Nov 2024 to Jan 2025");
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
    expect(p.name).toBe("Feb 2025 · Forecast");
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
      expect(html).toContain(`>${monthLabel(months(n)[n - 1].month)}</text>`);
      for (let i = 1; i < xs.length; i += 1) expect(xs[i] - xs[i - 1]).toBeGreaterThanOrEqual(64);
    }
    expect(labelledMonths(37, 7)).toEqual([1, 8, 15, 22, 29, 36]);
  });

  it("chart text is at least 12 px on a 390 px phone and unchanged on a laptop", () => {
    expect(chartScale(undefined)).toBe(1);
    expect(chartScale(1200)).toBe(1);
    // 390 px screen, the card's padding leaves about 358 px for the chart.
    for (const width of [358, 390]) {
      const k = chartScale(width);
      const html = renderToStaticMarkup(<ForecastChart rows={months(37)} drawn={false} widthPx={width} />);
      const sizes = [...html.matchAll(/font-size="([0-9.]+)"/g)].map((m) => Number(m[1]));
      expect(sizes.length).toBeGreaterThan(0);
      for (const size of sizes) expect((size * width) / 640).toBeGreaterThanOrEqual(11.99);
      const xs = [...html.matchAll(/data-mark="month-label" x="([0-9.]+)"/g)].map((m) => Number(m[1]));
      for (let i = 1; i < xs.length; i += 1) expect(xs[i] - xs[i - 1]).toBeGreaterThanOrEqual(64 * k);
      // No text in the chart names the test months: the legend under it does.
      expect(html).not.toContain("Held-ou");
    }
    const wide = renderToStaticMarkup(<ForecastChart rows={months(37)} drawn={false} widthPx={1100} />);
    expect(wide).toContain('font-size="12"');
    expect(text(wide)).toContain("Jan 2025");
  });

  it("names part months plainly, one day or many", () => {
    expect(partMonths([])).toBe("none");
    expect(
      partMonths([
        { month: "2024-12", edge: "end", day: "2024-12-30", missing_days: 1, used: true },
        { month: "2022-01", edge: "start", day: "2022-01-15", missing_days: 14, used: false },
      ]),
    ).toBe(
      "Dec 2024 (data ends 2024-12-30, 1 day short): may be a part month, used; Jan 2022 (data starts 2022-01-15, 14 days short): left out",
    );
    expect(SCRIPT_LABEL).toBe(
      "Netie's fitting code, shipped with the app. The AI does not write or change it while you ask.",
    );
  });
});

/** 24 months of history, the last 3 used to test it, then 3 forecast months. */
function drawnRows(): ForecastRow[] {
  const out: ForecastRow[] = months(24).map((r, i) =>
    i >= 21 ? { ...r, part: "held_out", forecast: (r.actual as number) + 10 } : r,
  );
  for (const month of ["2024-01", "2024-02", "2024-03"]) {
    out.push({ month, part: "forecast", actual: null, forecast: 1700, low: 1600, high: 1800 });
  }
  return out;
}

/** The attributes of the first element in ``html`` that carries ``data-mark="<mark>"``. */
function attrsOf(html: string, mark: string, tag = "[a-z]+"): Record<string, string> {
  const found = html.match(new RegExp(`<(${tag})\\b[^>]*data-mark="${mark}"[^>]*>`));
  expect(found, mark).not.toBeNull();
  return Object.fromEntries([...(found as RegExpMatchArray)[0].matchAll(/([a-z-]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
}

/** The inside of the legend mark ``name``: one small SVG. */
function legendMark(html: string, name: string): string {
  const found = html.match(new RegExp(`<svg[^>]*data-mark="legend-${name}"[^>]*>(.*?)</svg>`));
  expect(found, name).not.toBeNull();
  return (found as RegExpMatchArray)[1];
}

function lineIn(svg: string): Record<string, string> {
  const found = svg.match(/<line\b[^>]*>/);
  expect(found).not.toBeNull();
  return Object.fromEntries([...(found as RegExpMatchArray)[0].matchAll(/([a-z-]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
}

describe("last repair: the page", () => {
  it("draws each legend mark as a small SVG piece of its own line, no letters", () => {
    const html = renderToStaticMarkup(<ForecastChart rows={drawnRows()} drawn widthPx={1100} />);
    const legend = html.slice(html.indexOf('data-testid="forecast-legend"'));
    // No box-drawing or block letters: a page without a fitting font shows them as empty boxes.
    expect(legend).not.toMatch(/[─-▟]/);
    for (const name of ["history", "tested", "forecast"]) {
      const chart = attrsOf(html, name, "polyline");
      const mark = lineIn(legendMark(html, name));
      expect(mark.stroke, name).toBe(chart.stroke);
      expect(mark["stroke-width"], name).toBe(chart["stroke-width"]);
      expect(mark["stroke-dasharray"], name).toBe(chart["stroke-dasharray"]);
    }
    // History is solid; the two forecast lines keep their own dashes.
    expect(lineIn(legendMark(html, "history"))["stroke-dasharray"]).toBeUndefined();
    expect(lineIn(legendMark(html, "tested"))["stroke-dasharray"]).toBe("2 3");
    expect(lineIn(legendMark(html, "forecast"))["stroke-dasharray"]).toBe("7 4");
    // The shaded areas: the test months' band and the forecast's range.
    const band = html.match(/<g data-mark="held-out"><rect[^>]*fill="([^"]+)"/);
    expect(band).not.toBeNull();
    expect(legendMark(html, "held-out")).toContain(`fill="${(band as RegExpMatchArray)[1]}"`);
    expect(legendMark(html, "forecast")).toContain(`fill="${attrsOf(html, "range", "polygon").fill}"`);
    // The words stay, and the marks are hidden from a screen reader.
    expect(text(legend)).toContain("History");
    expect(text(legend)).toContain("Months used to test it");
    expect(text(legend)).toContain("Tested forecast");
    expect(text(legend)).toContain("Forecast, shaded range");
    for (const name of ["history", "held-out", "tested", "forecast"]) {
      expect(attrsOf(html, `legend-${name}`, "svg")["aria-hidden"]).toBe("true");
    }
  });

  it("with no line drawn the legend has only the history mark", () => {
    const html = renderToStaticMarkup(<ForecastChart rows={months(24)} drawn={false} />);
    expect(html).toContain('data-mark="legend-history"');
    expect(html).not.toContain('data-mark="legend-forecast"');
    expect(text(html)).toContain("No forecast line: see the sentence above");
  });

  it('"How it was made" has an arrow that turns when it opens', () => {
    const closed = renderToStaticMarkup(<ForecastCardView run={run()} error={null} />);
    const arrow = (html: string) => {
      const found = html.match(/<summary[^>]*>\s*<svg[^>]*data-testid="forecast-made-arrow"[^>]*>/);
      expect(found).not.toBeNull();
      return (found as RegExpMatchArray)[0];
    };
    expect(arrow(closed)).toContain('data-open="false"');
    expect(arrow(closed)).not.toMatch(/class="[^"]*\brotate-90\b/);
    const opened = renderToStaticMarkup(<ForecastCardView run={run()} error={null} startOpen />);
    expect(arrow(opened)).toContain('data-open="true"');
    expect(arrow(opened)).toMatch(/class="[^"]*\brotate-90\b/);
    expect(arrow(opened)).toContain('aria-hidden="true"');
    // The words a person reads stay the same.
    expect(text(opened)).toContain("How it was made");
  });

  it("on a touch screen the hint reads: Tap the chart to read a month.", () => {
    const touch = text(renderToStaticMarkup(<ForecastChart rows={months(24)} drawn={false} touch />));
    expect(touch).toContain("Tap the chart to read a month.");
    expect(touch).not.toContain("arrow keys");
    const mouse = text(renderToStaticMarkup(<ForecastChart rows={months(24)} drawn={false} touch={false} />));
    expect(mouse).toContain("Point at the chart or use the arrow keys to read each month.");
    expect(mouse).not.toContain("Tap the chart");
  });
});
