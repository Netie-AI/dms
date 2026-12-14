/**
 * DMS-JOBS-01: follow an async query job's progress (`DMS_QUERY_JOBS`, default off).
 *
 * The API streams one JSON event per SSE `data:` line from
 * `GET /v1/query-jobs/{id}/events?space_id=`. `foldJobEvent` is the pure
 * reducer a view renders from; `followJob` wires it to an EventSource.
 *
 * `progress` is DuckDB's own percent only when `source` is `engine`. A
 * `boundary` event is the job's own edge (0 when execution starts, 100 when
 * the result is drained), so a view can show "started" and "finished"
 * without presenting an edge as a measured sample.
 */

export type JobStage =
  | "queued"
  | "estimate"
  | "running"
  | "writing"
  | "done"
  | "failed"
  | "cancelled"
  | "timeout";

export interface JobEstimate {
  operators: number;
  scans: { table: string; table_rows: number | null; rows_out: number | null }[];
  scan_rows: number;
  max_operator_rows: number;
  result_rows: number | null;
}

export interface JobEvent {
  seq: number;
  stage: JobStage;
  t_ms: number;
  progress?: number | null;
  source?: "engine" | "boundary";
  rows?: number;
  spill_bytes?: number;
  rss_bytes?: number;
  estimate?: JobEstimate;
  row_count?: number;
  sha256?: string;
  error?: string;
  reason?: string;
  peak_rss_bytes?: number;
  spill_peak_bytes?: number;
  elapsed_ms?: number;
  timeout_s?: number;
}

export interface JobView {
  stage: JobStage | null;
  /** Last DuckDB-reported percent, or null before the engine reported one. */
  engineProgress: number | null;
  started: boolean;
  executed: boolean;
  rowsWritten: number;
  spillBytes: number;
  rssBytes: number;
  estimate: JobEstimate | null;
  rowCount: number | null;
  sha256: string | null;
  error: string | null;
  elapsedMs: number | null;
  lastSeq: number;
}

export const TERMINAL_STAGES: ReadonlySet<JobStage> = new Set([
  "done",
  "failed",
  "cancelled",
  "timeout",
]);

export function emptyJobView(): JobView {
  return {
    stage: null,
    engineProgress: null,
    started: false,
    executed: false,
    rowsWritten: 0,
    spillBytes: 0,
    rssBytes: 0,
    estimate: null,
    rowCount: null,
    sha256: null,
    error: null,
    elapsedMs: null,
    lastSeq: -1,
  };
}

/** Fold one event into the view. Out-of-order or repeated events are ignored. */
export function foldJobEvent(view: JobView, event: JobEvent): JobView {
  if (typeof event.seq !== "number" || event.seq <= view.lastSeq) return view;
  if (view.stage && TERMINAL_STAGES.has(view.stage)) return view;
  const next: JobView = { ...view, stage: event.stage, lastSeq: event.seq };
  if (event.estimate) next.estimate = event.estimate;
  if (event.stage === "running" || event.stage === "writing") {
    if (event.source === "boundary") {
      if (event.progress === 0) next.started = true;
      if (event.progress === 100) next.executed = true;
    } else if (typeof event.progress === "number") {
      next.engineProgress = event.progress;
    }
    if (typeof event.rows === "number") next.rowsWritten = event.rows;
    if (typeof event.spill_bytes === "number") {
      next.spillBytes = Math.max(next.spillBytes, event.spill_bytes);
    }
    if (typeof event.rss_bytes === "number") next.rssBytes = event.rss_bytes;
  }
  if (TERMINAL_STAGES.has(event.stage)) {
    if (typeof event.row_count === "number") next.rowCount = event.row_count;
    if (event.sha256) next.sha256 = event.sha256;
    if (event.error) next.error = event.error;
    if (typeof event.spill_peak_bytes === "number") next.spillBytes = event.spill_peak_bytes;
    if (typeof event.elapsed_ms === "number") next.elapsedMs = event.elapsed_ms;
  }
  return next;
}

export function jobEventsUrl(jobId: string, spaceId: string): string {
  return (
    `/api/v1/query-jobs/${encodeURIComponent(jobId)}/events` +
    `?space_id=${encodeURIComponent(spaceId)}`
  );
}

/** Follow a job until it ends. Returns a function that stops following. */
export function followJob(
  jobId: string,
  spaceId: string,
  onView: (view: JobView) => void,
): () => void {
  let view = emptyJobView();
  const source = new EventSource(jobEventsUrl(jobId, spaceId));
  source.onmessage = (msg) => {
    let event: JobEvent;
    try {
      event = JSON.parse(msg.data) as JobEvent;
    } catch {
      return;
    }
    view = foldJobEvent(view, event);
    onView(view);
    if (view.stage && TERMINAL_STAGES.has(view.stage)) source.close();
  };
  source.onerror = () => source.close();
  return () => source.close();
}
