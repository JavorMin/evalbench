// Icons drawn for evalbench. Each one is a single line path in a 24x24 box.
const PATHS = {
  chart: "M4 3v18h17 M8.5 17v-5 M13 17V7 M17.5 17v-8",
  check: "M5 12.5l4.5 4.5L19 7",
  compare: "M12 3v18 M4 7h5 M4 11h5 M4 15h3 M15 7h5 M15 11h3 M15 15h5",
  cross: "M6 6l12 12 M18 6L6 18",
  dataset: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6 M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  eye: "M2.5 12C5 7.5 8.3 5.5 12 5.5s7 2 9.5 6.5c-2.5 4.5-5.8 6.5-9.5 6.5S5 16.5 2.5 12zM9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0",
  minus: "M5 12h14",
  run: "M4 5l7 7-7 7z M13 5l7 7-7 7z",
  sliders: "M4 7h9 M17 7h3 M4 17h3 M11 17h9M13 7a2 2 0 1 0 4 0a2 2 0 1 0 -4 0M7 17a2 2 0 1 0 4 0a2 2 0 1 0 -4 0",
  timeline: "M3 20h18 M4 15l5-4 4 2.5L20 6",
} as const;

export type IconName = keyof typeof PATHS;
export const LOGO = new URL("./logo.svg", import.meta.url).href;

export function Icon({ name, className = "size-4" }: { name: IconName; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={`inline-block shrink-0 ${className}`} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}
