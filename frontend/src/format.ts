import { color } from "./components/theme";
import type { IndicatorInfo } from "./types";

/** Scenario colours come from the theme (styles.css: --scen-S1, --scen-S2...). */
export const scenarioColor = (id: string) =>
  color(`--scen-${id.split("_")[0]}`) || color("--muted");

/** Congestion band colours, from free flow (0) to jam (3), from the theme. */
export const bandColor = (index: number) => color(`--band-${index}`);

/** "S2 · Ground + drones" -> "S2" */
export const shortLabel = (label: string) => label.split(" · ")[0];
export const longLabel = (label: string) => label.split(" · ")[1] ?? label;

export function formatValue(value: number | null | undefined, info?: IndicatorInfo): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const unit = info?.unit ?? "";
  if (unit === "s") return value < 120 ? `${Math.round(value)} s` : `${(value / 60).toFixed(1)} min`;
  if (unit === "%") return `${value.toFixed(1)} %`;
  if (unit === "km") return `${value.toLocaleString("en", { maximumFractionDigits: 0 })} km`;
  return value.toLocaleString("en", { maximumFractionDigits: 0 });
}

export function formatChange(change: number | null | undefined): string {
  if (change === null || change === undefined) return "";
  const sign = change > 0 ? "+" : change < 0 ? "−" : "±";
  return `${sign}${Math.abs(change).toFixed(1)} %`;
}

/** true = good, false = bad, null = no change / unknown */
export function isImprovement(change: number | null | undefined, info?: IndicatorInfo): boolean | null {
  if (change === null || change === undefined || !info || Math.abs(change) < 1e-9) return null;
  return info.lower_is_better ? change < 0 : change > 0;
}

export const clock = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
