import { NetieChart, NetieChartRefuse } from "@/components/studio/NetieChart";
import { MISSING_COLUMN_SPEC, NETIE_FIXTURES } from "@/components/studio/netieChartFixtures";
import { validateNetieSpec, type NetieChartType } from "@/components/studio/netieChartSpec";

function param(name: string): string {
  if (typeof window === "undefined") return "";
  return new URLSearchParams(window.location.search).get(name) ?? "";
}

/** Playwright-only page. Not in the product nav. */
export function NetieChartHarnessPage() {
  const type = param("type") as NetieChartType;
  const missing = param("case") === "missing-column";
  if (missing) {
    const rows = NETIE_FIXTURES.bar.rows;
    const checked = validateNetieSpec(MISSING_COLUMN_SPEC, rows, "res_viz01_demo");
    const error = checked.ok ? "expected a refusal" : checked.error;
    return (
      <main data-testid="netie-chart-harness" className="min-h-screen bg-[var(--color-paper)] p-4">
        <NetieChartRefuse error={error} />
      </main>
    );
  }
  const fixture = NETIE_FIXTURES[type];
  if (!fixture) {
    return (
      <main data-testid="netie-chart-harness" className="p-4">
        <p>unknown type</p>
      </main>
    );
  }
  return (
    <main data-testid="netie-chart-harness" className="min-h-screen bg-[var(--color-paper)] p-4">
      <NetieChart spec={fixture.spec} rows={fixture.rows} />
    </main>
  );
}
