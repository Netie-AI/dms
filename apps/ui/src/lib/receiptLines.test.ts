import { describe, expect, it } from "vitest";
import { chatVisibilityLine, fileNote, isRefused, shapeLabel } from "./receiptLines";

describe("chatVisibilityLine", () => {
  it("says it plainly when nothing was ingested", () => {
    expect(chatVisibilityLine({ ingested: 0, serving_sync_detail: "ignored" })).toBe(
      "Nothing was ingested, so Chat cannot see this upload.",
    );
  });
  it("ends with exactly one full stop", () => {
    expect(chatVisibilityLine({ ingested: 1 })).toBe("Not confirmed that Chat can see this upload.");
    expect(chatVisibilityLine({ ingested: 1, serving_sync_detail: "sync did not run" })).toBe(
      "Not confirmed that Chat can see this upload: sync did not run.",
    );
    expect(chatVisibilityLine({ ingested: 1, serving_sync_detail: "sync did not run.  " })).toBe(
      "Not confirmed that Chat can see this upload: sync did not run.",
    );
    expect(chatVisibilityLine({ ingested: 1, serving_sync_detail: "..." })).toBe("Not confirmed that Chat can see this upload.");
  });
  it("keeps a closing mark the detail already has", () => {
    expect(chatVisibilityLine({ ingested: 1, serving_sync_detail: "sync failed!" })).toBe(
      "Not confirmed that Chat can see this upload: sync failed!",
    );
    expect(chatVisibilityLine({ ingested: 1, serving_sync_detail: "pending…" })).toBe(
      "Not confirmed that Chat can see this upload: pending…",
    );
  });
  it("drops characters that reorder the text", () => {
    expect(chatVisibilityLine({ ingested: 1, serving_sync_detail: "a‮b⁦c" })).toBe(
      "Not confirmed that Chat can see this upload: abc.",
    );
  });
});

describe("isRefused", () => {
  it("trusts the ingested flag", () => {
    expect(isRefused({ ingested: false, table: "t" })).toBe(true);
    expect(isRefused({ ingested: true, table: null, reason: "header_and_types_ok" })).toBe(false);
  });
  it("without a flag, no table means refused", () => {
    expect(isRefused({ table: null })).toBe(true);
    expect(isRefused({ table: "t" })).toBe(false);
  });
});

describe("what a receipt says about a file", () => {
  const FIX = "Normalize types (strip thousands separators), drop trailing notes, then re-ingest.";
  const NOTE = "name 'customers' already holds 'customers.csv (another Space)'; stored separately";

  it("a loaded file gets a sentence: no code, no storage note, no second upload", () => {
    const out = fileNote({
      ingested: true,
      classification: "TABULAR_DIRTY",
      reason: `column_type_inconsistency+${NOTE}`,
      fix: FIX,
    });
    expect(out).toBe("Loaded. A column mixes different kinds of values, such as numbers and text.");
    // A held name may itself contain a plus sign.
    expect(fileNote({ ingested: true, reason: `header_and_types_ok+${NOTE.replace("customers.csv", "a+b.csv")}`, fix: FIX })).toBe("Loaded.");
    expect(fileNote({ ingested: true, reason: NOTE })).toBe("Loaded.");
  });

  it("says each joined code once, in order", () => {
    expect(fileNote({ ingested: true, reason: "trailing_notes_rows+title_or_merged_row_above_header" })).toBe(
      "Loaded. There are note rows under the table. There is a title row above the column names.",
    );
    expect(fileNote({ ingested: true, reason: "blank_band_regions:3", fix: "Split the sheet" })).toBe(
      "Loaded. The sheet holds more than one table, with blank rows between them.",
    );
  });

  it("an unknown code shows the fix alone", () => {
    expect(fileNote({ ingested: true, reason: "brand_new_code", fix: "Check the dates." })).toBe("Check the dates.");
    expect(fileNote({ ingested: false, reason: "constructor", fix: "Do this." })).toBe("Do this.");
    expect(fileNote({ ingested: false, reason: "brand_new_code" })).toBe("");
  });

  it("a file that did not load is never called loaded, and shows no raw error", () => {
    expect(fileNote({ ingested: false, reason: "ingest_error:IO Error: /mnt/x+y" })).toBe(
      "The file could not be loaded. Check that it opens, then add it again.",
    );
    expect(fileNote({ ingested: false, reason: "column_type_inconsistency+no_extractable_grid", fix: FIX })).toBe(
      "No table was found in this sheet.",
    );
    expect(fileNote({ ingested: false, reason: "column_type_inconsistency", fix: FIX })).not.toMatch(/^Loaded/);
    const odd = fileNote({ ingested: false, classification: "TABULAR_CLEAN", reason: "odd", fix: "Ready for bronze ingest as-is." });
    expect(odd).toBe("The file could not be loaded. Check that it opens, then add it again.");
  });

  it("a run row carries no ingested flag, so its codes decide", () => {
    expect(fileNote({ reason: `column_type_inconsistency+${NOTE}`, fix: FIX })).toMatch(/^Loaded\. A column mixes/);
    expect(fileNote({ reason: "unsupported_kind", fix: "x" })).toMatch(/^This file type cannot be loaded/);
  });

  it("names the type in words", () => {
    expect(shapeLabel("TABULAR_DIRTY")).toBe("Table, worth a check");
    expect(shapeLabel(null)).toBe("—");
  });
});
