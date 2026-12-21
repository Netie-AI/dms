import { useEffect, useRef, useState } from "react";
import { describeApiError, postAsk } from "@/lib/api";
import type { AnswerEnvelope } from "@/lib/types";

export type Look = { sql: string; row_count: number };
export type Side = {
  state: "waiting" | "done" | "failed";
  text: string;
  sql?: string;
  refused?: boolean;
  seconds?: number;
  looked?: Look[];
  started: number;
};

/** The product's own ask, timed. */
export async function askLive(question: string, space: string, started: number): Promise<Side> {
  try {
    const env = (await postAsk({ question, space_id: space })) as AnswerEnvelope & { looked_up?: Look[] };
    return {
      state: "done",
      text: env.text,
      sql: env.sql_used,
      refused: env.abstained === true,
      looked: env.looked_up,
      seconds: (Date.now() - started) / 1000,
      started,
    };
  } catch (e) {
    const text = e instanceof Error ? describeApiError(e.message.replace(/^ask \d+: /, "")) : "";
    return { state: "failed", text: text || "The question did not get through. Try again.", started };
  }
}

export function useSeconds(running: boolean, started: number): number {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => tick((n) => n + 1), 500);
    return () => clearInterval(id);
  }, [running]);
  return Math.max(0, Math.round((Date.now() - started) / 1000));
}

export function AnswerBlock({ side, waiting }: { side: Side; waiting: string }) {
  const secs = useSeconds(side.state === "waiting", side.started);
  const box = useRef<HTMLDivElement | null>(null);
  if (side.state === "waiting") {
    return <p className="text-[var(--biz-soft)]" role="status">{waiting} {secs}s</p>;
  }
  return (
    <div ref={box}>
      <p className={`whitespace-pre-line text-[17px] leading-relaxed ${side.state === "failed" ? "text-[var(--biz-bad)]" : ""}`}>
        {side.text || "It gave no answer."}
      </p>
      <p className="mt-2 text-sm text-[var(--biz-soft)]">
        {side.refused ? "It chose not to answer rather than guess. " : ""}
        {side.seconds !== undefined ? `${Math.round(side.seconds)} seconds. ` : ""}
      </p>
      {side.sql ? (
        <details className="mt-1 text-sm">
          <summary className="biz-link cursor-pointer">Show the query</summary>
          <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-words bg-[var(--biz-ground)] p-3 text-[13px]">{side.sql}</pre>
        </details>
      ) : null}
    </div>
  );
}
