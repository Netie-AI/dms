import type { StepIcon } from "@/lib/nextSteps";

const PATHS = {
  slides: "M4 5h16v11H4zM12 16v4M8.500 20h7M8 12.500l2.500-3 2 2L16 8",
  report: "M6 3.500h8l4 4V20.500H6zM14 3.500v4h4M9 12h6M9 15.500h6",
  ask: "M5 5v6a3 3 0 0 0 3 3h11M15 10l4 4-4 4",
  plus: "M12 5v14M5 12h14",
  upload: "M12 16V5M7.500 9.500L12 5l4.500 4.500M5 19h14",
  data: "M5 6.500c0-1.700 3.100-3 7-3s7 1.300 7 3-3.100 3-7 3-7-1.300-7-3zM5 6.500v11c0 1.700 3.100 3 7 3s7-1.300 7-3v-11M5 12c0 1.700 3.100 3 7 3s7-1.300 7-3",
  money: "M3.500 6.500h17v11h-17zM12 14.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5zM6.500 12h.01M17.500 12h.01",
  chart: "M4.500 4.500v15h15M8.500 15.500v-4M12.500 15.500v-8M16.500 15.500v-6",
  box: "M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8",
  truck: "M3 6.500h11v10H3zM14 10h4l3 3v3.500h-7M7 19a1.800 1.800 0 1 0 0-3.600A1.800 1.800 0 0 0 7 19zM17.500 19a1.800 1.800 0 1 0 0-3.600 1.800 1.800 0 0 0 0 3.600z",
  deal: "M4 12.500l4-5h3l1.500 1.500L14 7.500h2.500l3.500 5-6 6.500-3-2.500zM12.500 9l-3 3.500",
  people: "M9 11.500a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3.500 19c0-3 2.500-5 5.500-5s5.500 2 5.500 5M16 11.500a2.500 2.500 0 1 0-1-4.800M16.500 14c2.300.300 4 2 4 4.500",
  search: "M10.500 17a6.500 6.500 0 1 0 0-13 6.500 6.500 0 0 0 0 13zM15.500 15.500L20 20",
  play: "M8 5.500v13l10.500-6.500z",
  down: "M12 4.500v11M7.500 11L12 15.500 16.500 11M5 19.500h14",
  back: "M9 7L4.500 11.500 9 16M4.500 11.500H15a4.500 4.500 0 0 1 0 9h-3",
  close: "M6 6l12 12M18 6L6 18",
  prev: "M14.500 5.500L8 12l6.500 6.500",
  next: "M9.500 5.500L16 12l-6.500 6.500",
  send: "M12 19V5.500M6 11.500l6-6 6 6",
} satisfies Record<StepIcon | string, string>;

export function StepGlyph({ name }: { name: keyof typeof PATHS }) {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}
