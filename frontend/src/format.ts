import type { IndicatorInfo } from "./types";

export const SCENARIO_COLORS: Record<string, string> = {
  S1_ground_only: "#8fa8d6",   // steel: the reference
  S2_ground_drones: "#22d3ee", // cyan: drones
  S3_ai_optimized: "#b57cff",  // violet: AI
};

export const scenarioColor = (id: string) => SCENARIO_COLORS[id] ?? "#888888";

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
