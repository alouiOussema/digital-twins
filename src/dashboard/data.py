"""Where the dashboard gets its data.

Two sources, with the same functions and the same columns (docs/data_contract.md):
    DatabaseSource  the shared PostgreSQL database (normal use)
    SampleSource    made-up data in the same format, used when there is no .env
                    or the database can't be reached, so the dashboard can always
                    be opened, demoed and tested

Choose with the DASHBOARD_DATA environment variable:
    DASHBOARD_DATA=db       always the database (error if it fails)
    DASHBOARD_DATA=sample   always the sample data
    (not set)               the database if it answers, otherwise the sample data
"""

import json
import math
import os

import numpy as np
import pandas as pd

from src.dashboard.analysis import parse_notes
from src.shared.settings import load_config

SCENARIO_RUN_PREFIX = "scenario run,"   # notes written by run_scenarios.py


def _parse_shape(shape) -> list:
    """A street shape as a list of [lat, lon], whether it comes as JSON text or a list."""
    if shape is None:
        return []
    if isinstance(shape, str):
        return json.loads(shape)
    return list(shape)


def _add_level_and_seed(df: pd.DataFrame) -> pd.DataFrame:
    parsed = df["notes"].map(parse_notes)
    return df.assign(level=parsed.str[0], seed=parsed.str[1])


class DatabaseSource:
    name = "database"

    def __init__(self):
        from src.shared.database import read_query
        self._q = read_query

    def check(self) -> None:
        self._q("SELECT 1 AS ok")

    def scenario_runs(self) -> pd.DataFrame:
        runs = self._q(
            "SELECT run_id, scenario, created_by, created_at, notes FROM runs "
            "WHERE status = 'completed' AND notes LIKE :prefix ORDER BY run_id",
            {"prefix": SCENARIO_RUN_PREFIX + "%"},
        )
        return _add_level_and_seed(runs)

    def indicators(self) -> pd.DataFrame:
        df = self._q(
            "SELECT i.run_id, r.scenario, r.notes, i.indicator, i.value, i.unit "
            "FROM scenario_indicators i JOIN runs r USING (run_id) "
            "WHERE r.status = 'completed' AND r.notes LIKE :prefix",
            {"prefix": SCENARIO_RUN_PREFIX + "%"},
        )
        return _add_level_and_seed(df)

    def segments(self) -> pd.DataFrame:
        df = self._q("SELECT segment_id, name, length_m, speed_limit_ms, lanes, shape "
                     "FROM road_segments")
        df["shape"] = df["shape"].map(_parse_shape)
        return df

    def traffic(self, run_id: int) -> pd.DataFrame:
        return self._q(
            "SELECT segment_id, interval_start_s, interval_end_s, vehicle_count, "
            "mean_speed_ms, occupancy_pct, waiting_time_s "
            "FROM traffic_stats WHERE run_id = :r",
            {"r": int(run_id)},
        )

    def drone_missions(self, run_id: int) -> pd.DataFrame:
        return self._q(
            "SELECT mission_id, mission_type, hub_id, dest_lat, dest_lon, payload_kg, "
            "status, reject_reason, depart_s, arrival_s, distance_m "
            "FROM drone_missions WHERE run_id = :r ORDER BY depart_s",
            {"r": int(run_id)},
        )

    def drone_positions(self, run_id: int) -> pd.DataFrame:
        return self._q(
            "SELECT mission_id, t_s, lat, lon, altitude_m FROM drone_positions "
            "WHERE run_id = :r ORDER BY mission_id, t_s",
            {"r": int(run_id)},
        )

    def model_evaluations(self) -> pd.DataFrame:
        """The latest evaluation of every model."""
        return self._q(
            "SELECT e.model_name, e.metric, e.value, e.trained_at FROM model_evaluations e "
            "JOIN (SELECT model_name, max(trained_at) AS trained_at FROM model_evaluations "
            "      GROUP BY model_name) latest USING (model_name, trained_at)"
        )

    def alerts(self, run_ids: list[int]) -> pd.DataFrame:
        """Alerts raised by the attack detectors in these runs (S4)."""
        if not run_ids:
            return pd.DataFrame(columns=["run_id", "t_s", "detector", "target", "attack_id",
                                         "lat", "lon", "message"])
        return self._q(
            "SELECT run_id, t_s, detector, target, attack_id, lat, lon, message FROM alerts "
            "WHERE run_id = ANY(:ids) ORDER BY run_id, t_s",
            {"ids": [int(r) for r in run_ids]},
        )

    def predictions(self, model_name: str, limit: int = 4000) -> pd.DataFrame:
        """A random sample of predictions with their real value (for the scatter plot)."""
        return self._q(
            "SELECT p.segment_id, p.interval_start_s, p.predicted_speed_ms, "
            "p.actual_speed_ms, s.speed_limit_ms "
            "FROM congestion_predictions p JOIN road_segments s USING (segment_id) "
            "WHERE p.model_name = :m AND p.actual_speed_ms IS NOT NULL "
            "ORDER BY random() LIMIT :n",
            {"m": model_name, "n": int(limit)},
        )


class SampleSource:
    """Made-up but plausible data: a street grid over the study area of config.yaml,
    three scenarios over five seeds, drone flights from the configured hubs."""

    name = "sample"
    SCENARIOS = ["S1_ground_only", "S2_ground_drones", "S3_ai_optimized"]
    SEEDS = [1, 2, 3, 4, 5]
    INTERVAL_S = 300
    DURATION_S = 3600

    # Mean value of each indicator per scenario: S2 removes vans, S3 also routes
    # around forecast jams, so both reduce congestion and delivery times.
    BASE = {
        "mean_travel_time_s": (412, 389, 361),
        "mean_car_travel_time_s": (398, 381, 352),
        "mean_waiting_time_s": (118, 104, 86),
        "congested_street_intervals_pct": (17.8, 14.9, 11.6),
        "vehicle_km": (2140, 1985, 1952),
        "vans_in_traffic": (315, 212, 176),
        "deliveries_completed": (296, 301, 304),
        "deliveries_by_drone": (0, 103, 139),
        "drone_share_pct": (0.0, 34.2, 45.7),
        "mean_delivery_time_s": (446, 371, 322),
        "mean_van_delivery_time_s": (446, 418, 384),
        "mean_drone_delivery_time_s": (None, 281, 248),
        "mean_drone_wait_s": (None, 74, 39),
        "drone_km": (0.0, 296, 371),
    }
    UNITS = {"s": "s", "pct": "pct", "km": "km"}

    def __init__(self):
        self.config = load_config()
        self._segments = None

    def check(self) -> None:
        pass

    def _run_id(self, scenario: str, seed: int) -> int:
        return self.SCENARIOS.index(scenario) * 100 + seed

    def scenario_runs(self) -> pd.DataFrame:
        rows = [{
            "run_id": self._run_id(s, seed), "scenario": s, "created_by": "sample",
            "created_at": pd.Timestamp("2026-12-02"),
            "notes": f"scenario run, level=peak, seed={seed}",
        } for s in self.SCENARIOS for seed in self.SEEDS]
        return _add_level_and_seed(pd.DataFrame(rows))

    def indicators(self) -> pd.DataFrame:
        rng = np.random.default_rng(7)
        rows = []
        for i, scenario in enumerate(self.SCENARIOS):
            for seed in self.SEEDS:
                for indicator, values in self.BASE.items():
                    value = values[i]
                    if value is None:
                        continue
                    if value:
                        value = value * (1 + rng.normal(0, 0.04))
                    if indicator.endswith("_pct"):
                        value = min(100.0, max(0.0, value))
                    unit = indicator.rsplit("_", 1)[-1]
                    rows.append({
                        "run_id": self._run_id(scenario, seed), "scenario": scenario,
                        "notes": f"scenario run, level=peak, seed={seed}",
                        "indicator": indicator, "value": float(value),
                        "unit": self.UNITS.get(unit, "count"),
                    })
        return _add_level_and_seed(pd.DataFrame(rows))

    def segments(self) -> pd.DataFrame:
        if self._segments is not None:
            return self._segments
        a = self.config["area"]
        n = 11
        lats = np.linspace(a["south"] + 0.001, a["north"] - 0.001, n)
        lons = np.linspace(a["west"] + 0.001, a["east"] - 0.001, n)
        rows = []

        def add(seg_id, p, q, main):
            length = _distance_m(p, q)
            rows.append({
                "segment_id": seg_id,
                "name": "Boulevard de l'Oise" if main else None,
                "length_m": round(length, 1),
                "speed_limit_ms": 13.89 if main else 8.33,
                "lanes": 2 if main else 1,
                "shape": [[round(p[0], 6), round(p[1], 6)], [round(q[0], 6), round(q[1], 6)]],
            })

        for r in range(n):
            for c in range(n - 1):
                add(f"h{r}_{c}", (lats[r], lons[c]), (lats[r], lons[c + 1]), r % 4 == 1)
                add(f"v{c}_{r}", (lats[c], lons[r]), (lats[c + 1], lons[r]), r % 4 == 2)
        self._segments = pd.DataFrame(rows)
        return self._segments

    def _scenario_of(self, run_id: int) -> tuple[str, int]:
        return self.SCENARIOS[run_id // 100], run_id % 100

    def traffic(self, run_id: int) -> pd.DataFrame:
        scenario, seed = self._scenario_of(run_id)
        relief = {"S1_ground_only": 1.0, "S2_ground_drones": 0.82, "S3_ai_optimized": 0.65}[scenario]
        rng = np.random.default_rng(run_id)
        segs = self.segments()
        rows = []
        # a few hot spots where jams form at peak time
        hot = rng.choice(len(segs), size=12, replace=False)
        for t in range(0, self.DURATION_S, self.INTERVAL_S):
            peak = math.exp(-((t - 1800) / 1100) ** 2)      # traffic peaks mid-hour
            for k, seg in enumerate(segs.itertuples()):
                load = peak * (0.55 if seg.lanes == 2 else 0.35) + (0.45 * peak if k in hot else 0)
                load = load * relief + rng.normal(0, 0.06)
                ratio = float(np.clip(1.0 - load, 0.05, 1.0))
                count = int(max(0, rng.poisson(6 + 30 * peak * (2 if seg.lanes == 2 else 1))))
                rows.append({
                    "segment_id": seg.segment_id, "interval_start_s": t,
                    "interval_end_s": t + self.INTERVAL_S, "vehicle_count": count,
                    "mean_speed_ms": round(ratio * seg.speed_limit_ms, 2),
                    "occupancy_pct": round(min(100.0, (1 - ratio) * 60), 1),
                    "waiting_time_s": round(max(0.0, (1 - ratio) * count * 8), 1),
                })
        return pd.DataFrame(rows)

    def _flights(self, run_id: int) -> tuple[pd.DataFrame, pd.DataFrame]:
        scenario, seed = self._scenario_of(run_id)
        if scenario == "S1_ground_only":
            return pd.DataFrame(), pd.DataFrame()
        drones = self.config["drones"]
        hubs = drones["hubs"]
        a = self.config["area"]
        rng = np.random.default_rng(1000 + run_id)
        speed = drones["cruise_speed_ms"]
        alt = drones["cruise_altitude_m"]
        vertical = drones["takeoff_landing_s"]
        step = drones["position_log_every_s"]
        n = 14 if scenario == "S2_ground_drones" else 18
        missions, positions = [], []
        for i in range(n):
            hub = hubs[i % len(hubs)]
            dest = (rng.uniform(a["south"], a["north"]), rng.uniform(a["west"], a["east"]))
            payload = round(float(rng.uniform(0.5, 3.2)), 2)
            depart = float(rng.uniform(0, self.DURATION_S - 600))
            mission_id = f"D_sample_{i:03d}"
            base = {"mission_id": mission_id, "mission_type": "parcel", "hub_id": hub["id"],
                    "dest_lat": dest[0], "dest_lon": dest[1], "payload_kg": payload,
                    "depart_s": depart}
            if payload > drones["max_payload_kg"]:
                missions.append({**base, "status": "rejected",
                                 "reject_reason": "payload_too_heavy",
                                 "arrival_s": None, "distance_m": None})
                continue
            dist = _distance_m((hub["lat"], hub["lon"]), dest)
            cruise = dist / speed
            total = 2 * vertical + cruise
            missions.append({**base, "status": "completed", "reject_reason": None,
                             "arrival_s": depart + total, "distance_m": round(dist, 1)})
            for t in np.arange(0, total + step, step):
                t = min(t, total)
                if t < vertical:
                    frac, z = 0.0, alt * t / vertical
                elif t > vertical + cruise:
                    frac, z = 1.0, alt * (total - t) / vertical
                else:
                    frac, z = (t - vertical) / cruise, alt
                positions.append({
                    "mission_id": mission_id, "t_s": round(depart + t, 1),
                    "lat": hub["lat"] + frac * (dest[0] - hub["lat"]),
                    "lon": hub["lon"] + frac * (dest[1] - hub["lon"]),
                    "altitude_m": round(max(0.0, z), 1),
                })
        return pd.DataFrame(missions), pd.DataFrame(positions).drop_duplicates(["mission_id", "t_s"])

    def drone_missions(self, run_id: int) -> pd.DataFrame:
        return self._flights(run_id)[0]

    def drone_positions(self, run_id: int) -> pd.DataFrame:
        return self._flights(run_id)[1]

    def model_evaluations(self) -> pd.DataFrame:
        scores = {
            "baseline": {"MAE": 1.42, "RMSE": 2.31, "R2": 0.71, "MAE_peak": 1.78,
                         "MAE_offpeak": 1.05, "congestion_F1": 0.62},
            "random_forest_v1": {"MAE": 0.97, "RMSE": 1.58, "R2": 0.86, "MAE_peak": 1.21,
                                 "MAE_offpeak": 0.72, "congestion_F1": 0.78},
            "gradient_boosting_v1": {"MAE": 1.01, "RMSE": 1.63, "R2": 0.85, "MAE_peak": 1.26,
                                     "MAE_offpeak": 0.75, "congestion_F1": 0.76},
        }
        # sequence models (LSTM / GRU): MAE in m/s at +5, +10, +15 min, and learning curves
        seq_mae = {"baseline_seq": (1.76, 1.78, 1.71), "gradient_boosting_seq_v2": (1.52, 1.53, 1.54),
                   "lstm_v2": (1.49, 1.50, 1.51), "gru_v2": (1.48, 1.51, 1.50)}
        for m, maes in seq_mae.items():
            scores[m] = {}
            for h, mae in zip((5, 10, 15), maes):
                scores[m].update({f"MAE@{h}min": mae, f"RMSE@{h}min": mae * 1.7,
                                  f"R2@{h}min": 0.49 if m == "baseline_seq" else 0.73,
                                  f"MAE_peak@{h}min": mae * 1.03,
                                  f"congestion_F1@{h}min": 0.55})
            if m in ("lstm_v2", "gru_v2"):
                for epoch in range(1, 16):
                    scores[m][f"val_MAE@epoch{epoch}"] = 1.56 + 0.06 / epoch
                    scores[m][f"train_loss@epoch{epoch}"] = 0.0303 + 0.005 / epoch
        return pd.DataFrame([
            {"model_name": m, "metric": k, "value": v, "trained_at": pd.Timestamp("2026-12-02")}
            for m, metrics in scores.items() for k, v in metrics.items()
        ])

    def predictions(self, model_name: str, limit: int = 4000) -> pd.DataFrame:
        noise = {"baseline": 2.1, "random_forest_v1": 1.4, "gradient_boosting_v1": 1.45}.get(model_name, 1.8)
        rng = np.random.default_rng(len(model_name))
        limits = rng.choice([8.33, 13.89], size=limit)
        actual = np.clip(limits * rng.beta(4, 1.6, size=limit), 0.2, None)
        predicted = np.clip(actual + rng.normal(0, noise, size=limit) * 0.6, 0.2, None)
        return pd.DataFrame({
            "segment_id": [f"s{i}" for i in range(limit)],
            "interval_start_s": rng.choice(range(0, 3600, 300), size=limit),
            "predicted_speed_ms": predicted.round(2), "actual_speed_ms": actual.round(2),
            "speed_limit_ms": limits,
        })


def _distance_m(p: tuple[float, float], q: tuple[float, float]) -> float:
    """Distance in metres between two (lat, lon) points (fine over a few km)."""
    lat = math.radians((p[0] + q[0]) / 2)
    dy = math.radians(q[0] - p[0]) * 6_371_000
    dx = math.radians(q[1] - p[1]) * 6_371_000 * math.cos(lat)
    return math.hypot(dx, dy)


def get_source() -> tuple[object, str | None]:
    """The data source to use, and a warning to show if we fell back to sample data."""
    choice = os.getenv("DASHBOARD_DATA", "").strip().lower()
    if choice == "sample":
        return SampleSource(), None
    try:
        source = DatabaseSource()
        source.check()
        return source, None
    except Exception as error:      # missing .env, no network, Neon asleep...
        if choice == "db":
            raise
        reason = str(error).splitlines()[0][:200]
        return SampleSource(), f"Database not reachable ({reason}). Showing sample data."
