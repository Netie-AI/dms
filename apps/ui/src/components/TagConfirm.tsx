import { useEffect, useState } from "react";
import { CONSEQUENCE, confirmTag, previewTag } from "@/lib/tagPreview";

/**
 * 124c TAG-PREVIEW: the confirm screen for marking ONE column as not personal.
 *
 * It lists every stored value the tag would release, says what the tag does, and
 * enables Confirm only after those values are on screen. One column per confirm: there
 * is no select-all and no bulk path. A refused column shows the kind found, never a value.
 */

export type TagConfirmState =
  | { kind: "loading" }
  | { kind: "refused"; message: string }
  | { kind: "preview"; values: string[]; digest: string }
  | { kind: "confirming"; values: string[]; digest: string }
  | { kind: "done" };

type ViewProps = {
  table: string;
  column: string;
  state: TagConfirmState;
  /** True once the value list has been committed to the screen. */
  rendered: boolean;
  onConfirm: () => void;
  onCancel: () => void;
};

const BUTTON =
  "h-8 border px-3 text-sm max-lg:min-h-11 disabled:cursor-not-allowed disabled:opacity-50";

export function TagConfirmView({ table, column, state, rendered, onConfirm, onCancel }: ViewProps) {
  const where = `${table}.${column}`;
  const listing = state.kind === "preview" || state.kind === "confirming";
  return (
    <div
      data-testid="tag-confirm"
      role="group"
      aria-label={`Mark ${where} as not personal`}
      className="mt-2 border border-[var(--color-line)] bg-[var(--color-paper-2)]/40 px-3 py-3 text-sm"
    >
      <p className="font-medium text-[var(--color-ink)]">
        Mark <span className="font-mono">{where}</span> as not personal
      </p>
      {state.kind === "loading" && (
        <p data-testid="tag-confirm-loading" className="mt-2 text-[var(--color-ink-muted)]">
          Reading the stored values…
        </p>
      )}
      {state.kind === "refused" && (
        <p data-testid="tag-confirm-refused" role="alert" className="mt-2 text-[var(--color-warn)]">
          {state.message}
        </p>
      )}
      {state.kind === "done" && (
        <p data-testid="tag-confirm-done" role="status" className="mt-2 text-[var(--color-ink)]">
          Marked. Answers in this Space can now list these values.
        </p>
      )}
      {listing && (
        <>
          <p data-testid="tag-confirm-consequence" className="mt-2 text-[var(--color-ink)]">
            {CONSEQUENCE}
          </p>
          <p className="mt-2 text-xs text-[var(--color-ink-muted)]">
            {state.values.length
              ? `All ${state.values.length} stored value${state.values.length === 1 ? "" : "s"} it would show:`
              : "This column holds no stored values yet."}
          </p>
          <ul
            data-testid="tag-confirm-values"
            className="mt-1 max-h-64 overflow-auto border border-[var(--color-line)]/60 bg-[var(--color-surface)]/60 px-2 py-1 font-mono text-xs"
          >
            {state.values.map((v) => (
              <li key={v} className="py-0.5">
                {v}
              </li>
            ))}
          </ul>
        </>
      )}
      <div className="mt-3 flex gap-2">
        {listing && (
          <button
            type="button"
            data-testid="tag-confirm-submit"
            disabled={!rendered || state.kind === "confirming"}
            onClick={onConfirm}
            className={`${BUTTON} border-[var(--color-accent)] text-[var(--color-accent)]`}
          >
            {state.kind === "confirming" ? "Marking…" : `Confirm: ${column} is not personal`}
          </button>
        )}
        <button
          type="button"
          data-testid="tag-confirm-cancel"
          onClick={onCancel}
          className={`${BUTTON} border-[var(--color-line)] text-[var(--color-ink-muted)]`}
        >
          {state.kind === "done" ? "Close" : "Cancel"}
        </button>
      </div>
    </div>
  );
}

export function TagConfirm({
  spaceId,
  table,
  column,
  onClose,
}: {
  spaceId: string;
  table: string;
  column: string;
  onClose: () => void;
}) {
  const [state, setState] = useState<TagConfirmState>({ kind: "loading" });
  const [rendered, setRendered] = useState(false);

  useEffect(() => {
    const ctl = new AbortController();
    setState({ kind: "loading" });
    setRendered(false);
    previewTag({ spaceId, table, column }, ctl.signal)
      .then((got) => {
        if (ctl.signal.aborted) return;
        setState(
          got.kind === "preview"
            ? { kind: "preview", values: got.values, digest: got.digest }
            : { kind: "refused", message: got.message },
        );
      })
      .catch(() => undefined);
    return () => ctl.abort();
  }, [spaceId, table, column]);

  // Effects run after the commit: by now the value list is on screen.
  useEffect(() => {
    if (state.kind === "preview") setRendered(true);
  }, [state]);

  const onConfirm = () => {
    if (state.kind !== "preview" || !rendered) return;
    const { values, digest } = state;
    setState({ kind: "confirming", values, digest });
    confirmTag({ spaceId, table, column }, digest).then((res) => {
      setState(res.kind === "tagged" ? { kind: "done" } : { kind: "refused", message: res.message });
    });
  };

  return (
    <TagConfirmView
      table={table}
      column={column}
      state={state}
      rendered={rendered}
      onConfirm={onConfirm}
      onCancel={onClose}
    />
  );
}
