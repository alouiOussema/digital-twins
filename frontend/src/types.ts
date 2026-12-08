// Shapes of the JSON returned by the API (src/api/main.py)

export type ScenarioId = string;

export interface IndicatorInfo {
  label: string;
  unit: string;
  lower_is_better: boolean;
}

export interface Meta {
  source: "database" | "sample";
  warning: string | null;
  area: { name: string; south: number; west: number; north: number; east: number };
  hubs: { id: string; lat: number; lon: number }[];
  no_fly_zones: { id: string; lat: number; lon: number; radius_m: number }[];
  scenarios: { id: ScenarioId; label: string; description: string }[];
  levels: string[];
  indicators: Record<string, IndicatorInfo>;
  decision_criteria: Record<string, number>;
  congestion_bands: { name: string; min_ratio: number; color: string }[];
  congestion_ratio: number;
  baseline: ScenarioId;
}

export interface CellValue {
  mean: number | null;
  std: number | null;
  seeds: number;
  change_pct: number | null;
}

export interface Summary {
  level: string;
  scenarios: ScenarioId[];
  seeds: number[];
  runs: { run_id: number; scenario: ScenarioId; seed: number }[];
  indicators: { indicator: string; values: Record<ScenarioId, CellValue> }[];
}

export interface Segment {
  segment_id: string;
  name: string | null;
  speed_limit_ms: number;
  lanes: number;
  shape: [number, number][];
}

export interface Traffic {
  run_id: number;
  intervals: number[];
  interval_s: number;
  ratios: Record<string, Record<string, number>>;
  timeline: { interval_start_s: number; congested_pct: number; vehicles: number; mean_speed_kmh: number }[];
}

export interface Flight {
  mission_id: string;
  t: number[];
  lat: number[];
  lon: number[];
  alt: number[];
}

export interface Mission {
  mission_id: string;
  mission_type: string;
  hub_id: string;
  payload_kg: number;
  status: "completed" | "rejected";
  reject_reason: string | null;
  depart_s: number;
  arrival_s: number | null;
  distance_m: number | null;
}

export interface Drones {
  missions: Mission[];
  flights: Flight[];
}

export interface ModelRow {
  model_name: string;
  trained_at: string | null;
  [metric: string]: number | string | null;
}

export interface Prediction {
  predicted_speed_ms: number;
  actual_speed_ms: number;
  speed_limit_ms: number;
}

export interface DecisionResult {
  weights: Record<string, number>;
  scores: ({ scenario: ScenarioId; score: number } & Record<string, number | string>)[];
}

export interface ForecastScore {
  horizon_min: number;
  MAE: number;
  RMSE: number;
  R2: number;
  MAE_peak: number;
  congestion_F1: number;
}

export interface Forecasting {
  horizons: number[];
  models: { model_name: string; trained_at: string | null; scores: ForecastScore[] }[];
  curves: { model_name: string; epoch: number; val_MAE: number; train_loss: number }[];
}
