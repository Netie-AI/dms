/**
 * Create surface sentences. This is not an ask reason table and not a
 * rule about the question. It maps a token the Create API already chose.
 */

const FALLBACK = "Create could not finish.";

export const CREATE_COPY: Record<string, string> = {
  create_failed: FALLBACK,
  cursor_repo_missing: "The Create repo is not set, so nothing was sent to Cursor.",
  cursor_direct_refused: "Direct Cursor Create is refused while the harness lock is on.",
  cursor_failed: "The Cursor run failed, so no file was made.",
  cursor_unauthorized: "Cursor rejected the credentials.",
  cursor_key_missing: "Cursor is not configured.",
  cursor_unreachable: "Cursor could not be reached.",
  cursor_key_leaked: "Create stopped because a secret was about to leave the machine.",
  generator_unknown: "Create is not configured for this generator.",
  session_missing: "That Create session was not found.",
  ov_busy: "The model is busy. Try again in a moment.",
  ov_api_key_required: "An OpenVault key is required.",
  dms_api_key_required: "A DMS key is required.",
  kind_required: "Pick app, slides, or a doc first.",
  unsupported_claim: "A figure in the draft is not in the result rows, so it was not shown.",
  below_direct: "The draft did not hold up against a direct reading, so it was not shown.",
  model_unreadable: "The generator reply could not be read, so no file was made.",
  budget_exceeded: "Spend stopped. Saved versions stay.",
};

function extract(detail: unknown): string {
  if (typeof detail === "string") return detail.trim();
  if (detail && typeof detail === "object" && "detail" in detail) {
    const inner = (detail as { detail: unknown }).detail;
    if (typeof inner === "string") return inner.trim();
  }
  return "";
}

function looksSecret(text: string): boolean {
  const low = text.toLowerCase();
  return (
    low.includes("cursor_api_key") ||
    low.includes("authorization") ||
    low.includes("bearer ") ||
    text.includes("sk-") ||
    text.includes("crsr_") ||
    /ov_[A-Za-z0-9]{8,}/.test(text)
  );
}

function looksJson(text: string): boolean {
  const trimmed = text.trim();
  return trimmed.startsWith("{") || trimmed.startsWith("[");
}

/** One sentence. Provider JSON and key material never print. */
export function createFailure(detail: unknown): string {
  const raw = extract(detail);
  if (!raw) return FALLBACK;
  if (looksSecret(raw) || looksJson(raw)) return FALLBACK;
  if (CREATE_COPY[raw]) return CREATE_COPY[raw];
  if (raw.startsWith("cursor_http_")) return CREATE_COPY.cursor_failed;
  if (/^[A-Za-z][A-Za-z0-9_]{2,}$/.test(raw)) return FALLBACK;
  return raw;
}
