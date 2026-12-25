/** Scope chip copy — shared by ScopeChip and vitest (SPACE-UI / RAG-04 / UX-STATE-STEADY-01). */

export function scopeChipLabel(
  spaceName: string | null | undefined,
  sourceCount: number | null | undefined,
): string {
  if (!spaceName) {
    return "Asking: Company-wide";
  }
  if (sourceCount == null) {
    return `Asking: ${spaceName} · … sources`;
  }
  return `Asking: ${spaceName} · ${sourceCount} source${sourceCount === 1 ? "" : "s"}`;
}

/** Sources a Space can read. The list holds connected sources; uploaded files count on the Space. */
export function scopedSources(
  listed: number | null | undefined,
  onSpace: number | null | undefined,
): number | null {
  return listed == null ? null : Math.max(listed, onSpace ?? 0);
}
