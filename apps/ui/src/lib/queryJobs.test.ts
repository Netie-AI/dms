import { describe, expect, it } from "vitest";

import { emptyJobView, foldJobEvent, jobEventsUrl, type JobEvent } from "./queryJobs";

function fold(events: JobEvent[]) {
  return events.reduce(foldJobEvent, emptyJobView());
}

describe("foldJobEvent", () => {
  it("keeps engine progress apart from the job's own edges", () => {
    const view = fold([
      { seq: 0, stage: "queued", t_ms: 0 },
      { seq: 1, stage: "running", t_ms: 5, progress: 0, source: "boundary" },
      { seq: 2, stage: "running", t_ms: 9, progress: 42.5, source: "engine", spill_bytes: 10 },
      { seq: 3, stage: "writing", t_ms: 12, progress: 100, source: "boundary", rows: 7 },
    ]);
    expect(view.started).toBe(true);
    expect(view.executed).toBe(true);
    expect(view.engineProgress).toBe(42.5);
    expect(view.rowsWritten).toBe(7);
    expect(view.spillBytes).toBe(10);
  });

  it("records the exact result on done and ignores anything after it", () => {
    const view = fold([
      { seq: 0, stage: "queued", t_ms: 0 },
      { seq: 1, stage: "done", t_ms: 20, row_count: 2500, sha256: "abc", spill_peak_bytes: 99 },
      { seq: 2, stage: "running", t_ms: 21, progress: 3, source: "engine" },
    ]);
    expect(view.stage).toBe("done");
    expect(view.rowCount).toBe(2500);
    expect(view.sha256).toBe("abc");
    expect(view.spillBytes).toBe(99);
    expect(view.engineProgress).toBeNull();
  });

  it("drops repeated or out-of-order events", () => {
    const view = fold([
      { seq: 0, stage: "queued", t_ms: 0 },
      { seq: 1, stage: "running", t_ms: 1, progress: 50, source: "engine" },
      { seq: 1, stage: "running", t_ms: 1, progress: 10, source: "engine" },
    ]);
    expect(view.engineProgress).toBe(50);
  });

  it("names a failure and a timeout", () => {
    expect(fold([{ seq: 0, stage: "failed", t_ms: 0, error: "execute:OutOfMemoryException" }]).error)
      .toBe("execute:OutOfMemoryException");
    expect(fold([{ seq: 0, stage: "timeout", t_ms: 0, timeout_s: 1 }]).stage).toBe("timeout");
  });
});

describe("jobEventsUrl", () => {
  it("escapes the job and Space ids", () => {
    expect(jobEventsUrl("a/b", "sp x")).toBe("/api/v1/query-jobs/a%2Fb/events?space_id=sp%20x");
  });
});
