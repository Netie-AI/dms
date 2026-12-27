/** SLIDES-STUDIO-01: the events of ``/v1/slides``, read as they arrive. */
export type DeckEvent = {
  type: "deck";
  run_id: string;
  version: number;
  by: "engine" | "model";
  look: string;
  title: string;
  titles: string[];
};
export type SlideEvent =
  | DeckEvent
  | { type: "figures"; parts: number; left_out: string[] }
  | { type: "slide"; n: number; src: string }
  | { type: "kept"; code: string }
  | { type: "failed"; code: string }
  | { type: "end" };

export async function* slideEvents(path: string, body: unknown, signal: AbortSignal): AsyncGenerator<SlideEvent> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    const said = (await res.json().catch(() => null)) as { detail?: unknown } | null;
    yield { type: "failed", code: typeof said?.detail === "string" ? said.detail : `http_${res.status}` };
    return;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let held = "";
  for (;;) {
    const { value, done } = await reader.read();
    held += decoder.decode(value, { stream: !done });
    let cut: number;
    while ((cut = held.indexOf("\n\n")) >= 0) {
      const line = held.slice(0, cut);
      held = held.slice(cut + 2);
      if (line.startsWith("data: ")) yield JSON.parse(line.slice(6)) as SlideEvent;
    }
    if (done) return;
  }
}

const SAID: Record<string, string> = {
  no_figures: "There are no figures to show yet. Ask a question first, then press Create slides.",
  figure_not_in_data: "That needs a figure your data does not have, so the slides stay as they were.",
  design_refused: "The AI's new design did not pass the checks, so the slides stay as they were.",
  budget_exceeded: "Today's AI limit is used up. The slides stay as they were.",
  ov_busy: "The AI is busy. The slides stay as they were. Try again in a minute.",
  nothing_to_undo: "This is the first version.",
  engine_unreachable: "The slide maker does not answer right now. Try again in a minute.",
  run_not_found: "These slides are no longer kept. Make them again.",
};

export function slidesSay(code: string): string {
  return SAID[code] ?? "That did not work. The slides stay as they were. Try again in a minute.";
}
