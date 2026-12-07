import type { CellValue, Meta, Summary } from "./types";

export function cell(summary: Summary, indicator: string, scenario: string): CellValue | null {
  return summary.indicators.find((r) => r.indicator === indicator)?.values[scenario] ?? null;
}

export function hasIndicator(summary: Summary, indicator: string) {
  return summary.indicators.some((r) => r.indicator === indicator);
}

export function scenarioLabel(meta: Meta, id: string) {
  return meta.scenarios.find((s) => s.id === id)?.label ?? id;
}

/** Which scenario does best on an indicator (by mean). */
export function bestScenario(meta: Meta, summary: Summary, indicator: string): string | null {
  const info = meta.indicators[indicator];
  let best: string | null = null;
  let bestValue = 0;
  for (const s of summary.scenarios) {
    const v = cell(summary, indicator, s)?.mean;
    if (v === null || v === undefined) continue;
    if (best === null || (info?.lower_is_better ? v < bestValue : v > bestValue)) {
      best = s;
      bestValue = v;
    }
  }
  return best;
}
