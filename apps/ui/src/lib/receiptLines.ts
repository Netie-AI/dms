/*
 * Words the Studio receipt adds for a phone (PHONE-PATH-01, #513). Pure, so the wording is testable
 * without a browser. The API's own text is shown as it came, apart from what would mislead a reader:
 * a second full stop, and characters that reorder the text around them.
 */

// Bidirectional overrides and isolates (U+202A to U+202E, U+2066 to U+2069) can flip the words that follow.
const BIDI = /[‪-‮⁦-⁩]/g;

export type ReceiptVisibility = {
  ingested: number;
  serving_sync_detail?: string | null;
};

/** The one sentence that tells a phone user whether Chat can see the upload (shown when the API says it cannot confirm). */
export function chatVisibilityLine(r: ReceiptVisibility): string {
  if (r.ingested === 0) return "Nothing was ingested, so Chat cannot see this upload.";
  const detail = (r.serving_sync_detail ?? "").replace(BIDI, "").replace(/[.\s]+$/, "");
  // A detail that already ends in "!", "?" or an ellipsis keeps its own mark: no "!." or "....".
  const closed = /[!?…]$/.test(detail);
  return `Not confirmed that Chat can see this upload${detail ? `: ${detail}` : ""}${closed ? "" : "."}`;
}

export type ReceiptFile = {
  table?: string | null;
  ingested?: boolean | null;
  reason?: string | null;
  fix?: string | null;
  classification?: string | null;
};

/** A row is "not ingested" when the API says so; with no flag, when it names no table. A landed row is never called refused. */
export function isRefused(f: ReceiptFile): boolean {
  return f.ingested === false || (f.ingested == null && !f.table);
}

// Codes on a file that still loads. The words say what was seen; none asks for a second upload.
const SEEN: Record<string, string> = {
  header_and_types_ok: "",
  numbers_as_text_thousands_separators: "Some numbers are written as text with separators, such as 1,200.",
  trailing_notes_rows: "There are note rows under the table.",
  title_or_merged_row_above_header: "There is a title row above the column names.",
  column_type_inconsistency: "A column mixes different kinds of values, such as numbers and text.",
  blank_band_regions: "The sheet holds more than one table, with blank rows between them.",
};

// Codes on a file that did not become a table. Each says what to do next.
const STOPPED: Record<string, string> = {
  empty_or_blank_sheet: "The sheet is empty.",
  empty_file: "The file is empty.",
  prose_or_notes_not_tabular: "This reads as text, not a table, so it was not loaded as one.",
  no_header_row_scored: "No row of column names was found. Add one at the top, then add the file again.",
  no_extractable_grid: "No table was found in this sheet.",
  xlsx_no_sheets: "The workbook has no sheets.",
  xlsx_read_error: "The workbook could not be read. Save the sheet as CSV, then add it.",
  xls_legacy_unsupported: "Old .xls files cannot be loaded. Save it as .xlsx or CSV, then add it.",
  unreadable_bytes: "The file could not be read.",
  unsupported_kind: "This file type cannot be loaded. Save it as CSV or Excel, then add it.",
  parse_error: "The file could not be read as a table. Check that it opens, then add it again.",
  ingest_error: "The file could not be loaded. Check that it opens, then add it again.",
  ingest_failed: "The file could not be loaded. Check that it opens, then add it again.",
};

// Storage naming the server joins onto a reason. It can name another Space, so it is never shown.
const HELD_NAME = /(^|\+)\s*name (?:'|").*? already holds .*; stored separately/gs;

const own = (map: Record<string, string>, code: string) => (Object.hasOwn(map, code) ? map[code] : undefined);

/**
 * What a receipt row says about one file, in plain sentences. Codes arrive joined with "+" and may
 * carry a detail after ":"; neither is shown. With no known code, only the server's fix is shown.
 * Empty means there is nothing to say.
 */
export function fileNote(f: ReceiptFile): string {
  const codes = (f.reason ?? "")
    .replace(HELD_NAME, "")
    .split("+")
    .map((part) => part.split(":")[0].trim())
    .filter(Boolean);
  const fix = (f.fix ?? "").replace(BIDI, "").trim();
  if (f.ingested !== true) {
    const stops = codes.map((c) => own(STOPPED, c)).filter((s): s is string => !!s);
    if (stops.length) return [...new Set(stops)].join(" ");
    // The API said it did not load, and its fix describes a shape that does: that fix is not the reason.
    if (f.ingested === false && (/^(TABULAR_|MULTI_TABLE)/.test(f.classification ?? "") || codes.some((c) => own(SEEN, c) !== undefined)))
      return STOPPED.ingest_failed;
  }
  const seen = codes.map((c) => own(SEEN, c)).filter((s): s is string => s !== undefined);
  if (seen.length) return ["Loaded.", ...seen].filter(Boolean).join(" ");
  if (codes.length === 0 && f.ingested === true) return "Loaded.";
  return fix;
}

const SHAPE: Record<string, string> = {
  TABULAR_CLEAN: "Table",
  TABULAR_DIRTY: "Table, worth a check",
  MULTI_TABLE: "Several tables",
  HEADERLESS: "No column names",
  UNSTRUCTURED: "Document",
  NEED_ATTENTION: "Needs attention",
};

/** The Class column in words. */
export function shapeLabel(code: string | null | undefined): string {
  return code ? (own(SHAPE, code) ?? code) : "—";
}
