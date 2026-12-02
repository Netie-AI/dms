export const PROOF_TABS = ["data", "query", "stats", "sources"] as const;
export type ProofTab = (typeof PROOF_TABS)[number];

export const PROOF_TAB_LABEL: Record<ProofTab, string> = {
  data: "Data",
  query: "Query",
  stats: "Stats",
  sources: "Sources",
};

export function defaultProofTab(hasRows: boolean, hasSql: boolean): ProofTab {
  if (hasRows) return "data";
  if (hasSql) return "query";
  return "stats";
}

/** Arrow keys, Home, and End move the selected tab. Other keys leave it. */
export function tabFromKey(current: ProofTab, key: string): ProofTab {
  const i = PROOF_TABS.indexOf(current);
  const last = PROOF_TABS.length - 1;
  if (key === "ArrowRight" || key === "ArrowDown") return PROOF_TABS[(i + 1) % PROOF_TABS.length];
  if (key === "ArrowLeft" || key === "ArrowUp") return PROOF_TABS[i <= 0 ? last : i - 1];
  if (key === "Home") return PROOF_TABS[0];
  if (key === "End") return PROOF_TABS[last];
  return current;
}
