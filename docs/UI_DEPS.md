# UI packages (rule 6)

New UI dependencies need a stated swap scenario. These two ship behind `DMS_PROOF_PANEL` (GET `/v1/features` key `proof_panel`). Only the exact digit 1 turns the flag on. Off, Studio and Chat keep the previous DOM: `AnswerRowsTable` and `SimpleChart`.

| Package | License | Why | Swap |
|---------|---------|-----|------|
| `@tanstack/react-table` | MIT | Rows grid in `components/proof/ProofTable.tsx`: sort, page at 25, column widths, sticky header, copy cell, CSV of the shown page. | If its license or API changes, swap for the existing `AnswerRowsTable`. Adapter is one file. |
| `echarts` | Apache-2.0 | Chart in `components/proof/chartAdapter.tsx` / `echartsSetup.ts`. | Swap back to `SimpleChart` via the adapter. Bundle size cap is in the table below. |

## Bundle size

Measured with `npx vite build` in `apps/ui` (Vite's gzip column).

| Build | JS | gzip |
|-------|----|------|
| before (origin/main, no these packages) | `index.js` 644.4 kB | 183.5 kB |
| after (this PR) | `index.js` 707.3 kB + `echartsSetup.js` 528.9 kB | 200.6 kB + 177.8 kB |

TanStack Table sits in the main chunk (~17 kB gzip). ECharts is a separate chunk via `import("./echartsSetup")`, so a flag-off first parse does not load it.

ECharts adapter chunk cap: 220 kB gzip (177.8 kB measured, plus 20% headroom). Swap back to SimpleChart if a release exceeds that.
