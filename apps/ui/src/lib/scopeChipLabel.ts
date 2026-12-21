/** Scope chip copy — shared by ScopeChip and vitest (SPACE-UI / RAG-04 / UX-STATE-STEADY-01). */

export function scopeChipLabel(
  spaceName: string | null | undefined,
  sourceCount: number | null | undefined,
): string {
  if (!spaceName) {
    return "Asking: Company (default ACL)";
  }
  if (sourceCount == null) {
    return `Asking: ${spaceName} · … sources`;
  }
  return `Asking: ${spaceName} · ${sourceCount} source${sourceCount === 1 ? "" : "s"}`;
}
