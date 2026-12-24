/** Laptop-ASCII cell text — never ``[object Object]`` for structs / arrays. */

function formatSrcList(items: unknown[]): string {
  return items
    .map((item) => {
      if (item && typeof item === "object" && !Array.isArray(item)) {
        const o = item as Record<string, unknown>;
        const ref = o.ref_id ?? o.ref ?? "";
        const row = o.row ?? o.line ?? "";
        if (ref !== "" && row !== "") return `${ref}:${row}`;
      }
      return formatCellValue(item);
    })
    .join(", ");
}

const MAX_DECIMALS = 4;

/**
 * Decimals every number in one column is shown with, so the points line up: none for whole
 * numbers, else at least 2 (money reads 184,320.50) and at most 4. Display only: exports and
 * stored values never pass through here.
 */
export function columnDecimals(values: unknown[]): number | undefined {
  const used = values
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v))
    .map((v) => (v.toLocaleString("en-US", { maximumFractionDigits: MAX_DECIMALS }).split(".")[1] ?? "").length);
  if (!used.length) return undefined;
  const most = Math.max(...used);
  return most === 0 ? 0 : Math.max(2, most);
}

export function formatCellValue(v: unknown, decimals?: number): string {
  if (v == null) return "";
  if (typeof v === "number") {
    return Number.isFinite(v)
      ? v.toLocaleString("en-MY", { minimumFractionDigits: decimals ?? 0, maximumFractionDigits: decimals || MAX_DECIMALS })
      : String(v);
  }
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "string") return v;
  if (Array.isArray(v)) {
    if (!v.length) return "[]";
    if (
      v.every(
        (item) =>
          item &&
          typeof item === "object" &&
          !Array.isArray(item) &&
          ("ref_id" in item || "ref" in item),
      )
    ) {
      return formatSrcList(v);
    }
    return v.map((item) => formatCellValue(item)).join(", ");
  }
  if (typeof v === "object") {
    try {
      return JSON.stringify(v);
    } catch {
      return "[unserializable]";
    }
  }
  return String(v);
}
