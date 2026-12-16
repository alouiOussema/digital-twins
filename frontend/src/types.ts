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

// ------------------------------------------------------------ AI traffic light (/api/traffic-lights)

export type LightMethod = "fixed" | "actuated" | "ai";

export interface LightScores {
  junction_waiting_veh_h: number;
  junction_wait_per_vehicle_s: number;
  network_waiting_veh_h: number;
  mean_trip_time_s: number;
  mean_waiting_time_s: number;
  finished_trips: number;
}

export interface TrafficLight {
  id: string; name: string; lat: number; lon: number; approaches: number; waiting_veh_h: number;
}

export interface TrafficLights {
  summary: null | {
    junction: string;
    lights: TrafficLight[];
    model?: string;
    settings: { decision_every_s: number; min_green_s: number; yellow_s: number;
      train_seeds: [number, number]; train_steps: number; watch_exits?: boolean; name?: string };
    test_seeds: number[];
    methods: Record<LightMethod, LightScores>;
    change_vs_fixed_pct: Record<"actuated" | "ai",
      Record<"junction_waiting_veh_h" | "mean_trip_time_s" | "network_waiting_veh_h", number>>;
  };
  per_day: (LightScores & { seed: number; method: LightMethod })[];
  curve: { episode: number; waiting_veh_h: number; trend: number }[];
}

// ------------------------------------------------------------ drone layouts (/api/layouts)

export interface LayoutHub { id: "HUB_A" | "HUB_B"; lat: number; lon: number }
export interface LayoutZone { lat: number; lon: number; radius_m: number }
export interface Layout { hubs: LayoutHub[]; zone: LayoutZone }

export interface Site { name: string; lat: number; lon: number; radius_m?: number }

export interface LayoutSites {
  official: Layout;
  area: { name: string; south: number; west: number; north: number; east: number };
  sites: { hubs: Site[]; zones: Site[] };
  limits: { radius_min_m: number; radius_max_m: number };
}

export interface LayoutStats {
  destinations: number;
  reachable: number;
  in_zone: number;
  detours: number;
  median_detour_pct: number;
  mean_flight_m: number | null;
}

export interface LayoutRoute { hub: string; detour: boolean; lat: number[]; lon: number[] }

export interface LayoutPreview {
  errors: { field: string; message: string }[];
  stats: LayoutStats | null;
  routes: LayoutRoute[];
}

export type ScenarioResults = Record<string, Record<string, number | null>>;

export interface LayoutJob {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  step: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  level: "peak" | "offpeak";
  include_ai: boolean;
  layout: Layout;
  preview: { stats: LayoutStats; routes: LayoutRoute[] };
  results: { mine: ScenarioResults; official: ScenarioResults } | null;
  error: string | null;
  estimate_s: number;
  position?: number;
  wait_s?: number;
}

/** Scenario S4: cyber-attacks, their detection and the alerts (/api/security). */
export interface SecurityAttack {
  attack_id: string;
  kind: "gps_spoofing" | "gps_jamming" | "traffic_injection" | "light_sensors";
  target: string;
  start_s: number;
  end_s: number;
  lat: number | null;
  lon: number | null;
  radius_m: number | null;
}

export interface SecurityAlert {
  scenario: string;
  seed: number;
  t_s: number;
  detector: string;
  target: string;
  attack_id: string | null;
  lat: number | null;
  lon: number | null;
  message: string;
}

export interface Security {
  available: boolean;
  attacks: SecurityAttack[];
  scenarios: { id: string; label: string; description: string }[];
  seeds?: number[];
  indicators: Record<string, Record<string, number>>;
  per_seed: ({ scenario: string; seed: number } & Record<string, number>)[];
  alerts: SecurityAlert[];
}
