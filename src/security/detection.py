"""Detecting the attacks of attacks.py, and what the twin does once it has.

    drones            three checks on each drone's reported GPS positions:
                        speed     two reports further apart than the drone can fly
                        residual  GPS more than `position_residual_m` away from the
                                  drone's own inertial navigation (IMU) estimate
                        gap       no GPS report for `gap_factor` report periods
                      Defence: a drone that raises an alert stops trusting GPS and
                      flies on inertial navigation, so it still delivers, a bit late.
    traffic data      every reading fed to the forecast is checked against what that
                      street normally shows at that time (z-score), and by an
                      Isolation Forest trained on normal readings.
                      Defence: a suspicious reading is replaced by the last trusted
                      reading of the same street.
    AI traffic light  its sensors are compared with a second, independent count
                      (a camera). If they disagree on an approach for a few decisions
                      in a row, the light goes back to its fixed plan (safe mode)
                      until they agree again.

Every check produces alerts; metrics.py-style numbers (detection rate, false
alarm rate, delay) are computed in security_indicators().
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from src.air_mobility.drone_entities import LocalMap
from src.congestion_prediction.prepare_data import FEATURES

# ---------------------------------------------------------------- drones

IMU_STEP_M = 1.5   # inertial navigation error added at each 5 s report (random walk)


def inertial_estimate(true_positions: pd.DataFrame, local: LocalMap, seed: int) -> pd.DataFrame:
    """Where each drone's inertial navigation thinks it is: the true position plus
    a slowly growing error. GPS spoofing cannot touch it."""
    rng = np.random.default_rng(seed)
    out = []
    for _, rows in true_positions.sort_values(["mission_id", "t_s"]).groupby("mission_id"):
        error = np.cumsum(rng.normal(0, IMU_STEP_M, (len(rows), 2)), axis=0)
        xy = np.array([local.to_xy(a, b) for a, b in zip(rows["lat"], rows["lon"])]) + error
        out.append(rows.assign(x=xy[:, 0], y=xy[:, 1]))
    return pd.concat(out) if out else true_positions.assign(x=[], y=[])


def check_drones(true_positions: pd.DataFrame, reported: pd.DataFrame, local: LocalMap,
                 spec, settings: dict, seed: int) -> list[dict]:
    """Alerts on the drone flights (at most one per mission and check)."""
    if true_positions.empty:
        return []
    imu = inertial_estimate(true_positions, local, seed).set_index(["mission_id", "t_s"])
    max_speed = spec.cruise_speed_ms * (1 + settings["speed_margin"])
    max_gap = settings["gap_factor"] * spec.position_log_every_s
    alerts = []
    reported_by_mission = dict(tuple(reported.sort_values("t_s").groupby("mission_id")))
    for mission_id, expected in true_positions.sort_values("t_s").groupby("mission_id"):
        got = reported_by_mission.get(mission_id, expected.iloc[0:0])
        raised = set()

        def alert(check, t_s, lat, lon, message):
            if check not in raised:
                raised.add(check)
                alerts.append({"t_s": float(t_s), "detector": f"drone_{check}", "target": mission_id,
                               "lat": float(lat), "lon": float(lon), "message": message})

        xy = [local.to_xy(a, b) for a, b in zip(got["lat"], got["lon"])]
        times = got["t_s"].to_numpy()
        for i in range(1, len(times)):
            dt = times[i] - times[i - 1]
            d = np.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1])
            if dt > 0 and d / dt > max_speed:
                alert("speed", times[i], got["lat"].iloc[i], got["lon"].iloc[i],
                      f"GPS says the drone moved at {d / dt:.0f} m/s (it can fly {spec.cruise_speed_ms:g})")
        for i, t in enumerate(times):
            e = imu.loc[(mission_id, t)]
            residual = np.hypot(xy[i][0] - e["x"], xy[i][1] - e["y"])
            if residual > settings["position_residual_m"]:
                alert("residual", t, got["lat"].iloc[i], got["lon"].iloc[i],
                      f"GPS is {residual:.0f} m away from the drone's inertial navigation")
        # the drone should report at every expected time: look for long silences
        reported_times = set(np.round(times, 1))
        last_seen = expected["t_s"].iloc[0]
        for row in expected.itertuples():
            if round(row.t_s, 1) in reported_times:
                last_seen = row.t_s
            elif row.t_s - last_seen >= max_gap:
                alert("gap", row.t_s, row.lat, row.lon,
                      f"no GPS position for {row.t_s - last_seen:.0f} s (signal lost or jammed)")
    return alerts


def drone_outcomes(missions: pd.DataFrame, exposed: dict, alerts: list[dict], security: dict,
                   spec, defended: bool) -> pd.DataFrame:
    """What happens to each attacked flight, with or without the defence.

    Spoofed: the drone corrects towards where GPS says it should be, so it really
    drifts `drift_ms` m/s off course. More than `fail_distance_m` off: the parcel
    is dropped in the wrong place. Defended and detected: it stops at the deviation
    it had when the alert came, and flies back on course (delay only).
    Jammed: undefended drones give up and return; defended ones fly on inertial
    navigation, slower (`jammed_speed_factor`).

    Returns one row per attacked mission: status (completed / failed), delay_s,
    failure_known_s (when the parcel has to go back to a van).
    """
    first_alert = {}
    for a in sorted(alerts, key=lambda a: a["t_s"]):
        first_alert.setdefault(a["target"], a["t_s"])
    spoof, jam = security.get("gps_spoofing", {}), security.get("gps_jamming", {})
    rows = []
    by_id = missions.set_index("mission_id") if not missions.empty else None
    for mission_id, e in exposed.items():
        m = by_id.loc[mission_id]
        caught = first_alert.get(mission_id) if defended else None
        if e["kind"] == "gps_spoofing":
            end = min(e["end_s"], caught) if caught is not None else e["end_s"]
            deviation = spoof["drift_ms"] * max(0.0, end - e["start_s"])
            if deviation > spoof["fail_distance_m"]:
                rows.append({"mission_id": mission_id, "attack": e["kind"], "status": "failed",
                             "delay_s": 0.0, "failure_known_s": float(m["arrival_s"]),
                             "detected_s": caught})
            else:
                rows.append({"mission_id": mission_id, "attack": e["kind"], "status": "completed",
                             "delay_s": 2 * deviation / spec.cruise_speed_ms,
                             "failure_known_s": None, "detected_s": caught})
        else:
            if caught is not None:
                jammed_s = e["end_s"] - e["start_s"] + spec.position_log_every_s
                rows.append({"mission_id": mission_id, "attack": e["kind"], "status": "completed",
                             "delay_s": jammed_s * (1 / jam["jammed_speed_factor"] - 1),
                             "failure_known_s": None, "detected_s": caught})
            else:
                # return to hub: the parcel goes back to a van once the drone is home
                back = e["start_s"] + (e["start_s"] - float(m["depart_s"]))
                rows.append({"mission_id": mission_id, "attack": e["kind"], "status": "failed",
                             "delay_s": 0.0, "failure_known_s": back, "detected_s": caught})
    return pd.DataFrame(rows, columns=["mission_id", "attack", "status", "delay_s",
                                       "failure_known_s", "detected_s"])


# ---------------------------------------------------------------- traffic data

class TrafficDetector:
    """Learns what normal street readings look like, then flags the odd ones."""

    def __init__(self, settings: dict, seed: int = 0):
        self.settings = settings
        self.forest = IsolationForest(n_estimators=200, contamination=settings["isolation_contamination"],
                                      random_state=seed)

    def fit(self, normal: pd.DataFrame) -> "TrafficDetector":
        """normal: rows of the training dataset (one per street, interval and run)."""
        self.forest.fit(normal[FEATURES])
        g = normal.groupby(["segment_id", "interval_start_s"])
        self.usual = g[["vehicle_count", "speed_ms"]].agg(["mean", "std"])
        self.usual.columns = ["count_mean", "count_std", "speed_mean", "speed_std"]
        return self

    def check(self, readings: pd.DataFrame) -> pd.DataFrame:
        """For each reading: z-scores, forest verdict, and whether it is flagged."""
        r = readings.join(self.usual, on=["segment_id", "interval_start_s"])
        floor = self.settings["z_floor"]   # a street that never varies must not raise alarms for 1 car
        z_count = (r["vehicle_count"] - r["count_mean"]) / np.maximum(r["count_std"].fillna(0), floor)
        z_speed = (r["speed_ms"] - r["speed_mean"]) / np.maximum(r["speed_std"].fillna(0), floor / 5)
        z = np.maximum(z_count.abs(), z_speed.abs()).fillna(0)
        odd_street = z > self.settings["street_z"]
        # Busy streets vary a lot from day to day, so one odd reading proves little.
        # An odd reading that keeps coming back does: CUSUM adds up how far each
        # reading is beyond the normal (above cusum_slack), street by street.
        cusum = pd.Series(0.0, index=readings.index)
        keys = ["run_id", "segment_id"] if "run_id" in readings else "segment_id"
        slack = self.settings["cusum_slack"]
        odd_series = pd.Series(False, index=readings.index)
        for _, idx in readings.sort_values("interval_start_s").groupby(keys).groups.items():
            s, run = 0.0, []          # run: readings since the sum was last back at 0
            for i in idx:
                s = max(0.0, s + z.loc[i] - slack)
                cusum.loc[i] = s
                run = run + [i] if s > 0 else []
                if s > self.settings["cusum_limit"]:
                    # the change started where the sum left 0: distrust the odd readings of
                    # that run too, but not the normal ones that come once it is over
                    odd_series.loc[[j for j in run if z.loc[j] > slack]] = True
        odd_forest = self.forest.predict(readings[FEATURES]) == -1
        out = pd.DataFrame({"z_count": z_count, "z_speed": z_speed, "cusum": cusum,
                            "odd_street": odd_street, "odd_series": odd_series,
                            "odd_forest": odd_forest}, index=readings.index)
        out["flagged"] = out["odd_street"] | out["odd_series"] | out["odd_forest"]
        return out


def repair(readings: pd.DataFrame, flagged: pd.Series) -> pd.DataFrame:
    """Replace each flagged reading by the last trusted reading of the same street."""
    out = readings.copy()
    trusted = readings[FEATURES].where(~flagged, np.nan)
    trusted["segment_id"] = readings["segment_id"]
    trusted["interval_start_s"] = readings["interval_start_s"]
    trusted = trusted.sort_values(["segment_id", "interval_start_s"])
    held = trusted.groupby("segment_id")[FEATURES].ffill()
    held = held.fillna(trusted.groupby("segment_id")[FEATURES].transform("mean"))
    keep = ["interval_start_s"]   # the time of day is not a sensor reading
    changed = [f for f in FEATURES if f not in keep]
    out.loc[flagged, changed] = held.loc[flagged[flagged].index, changed]
    return out


# ---------------------------------------------------------------- AI traffic light

@dataclass
class SensorCrossCheck:
    """Compares the light's sensors with an independent camera count."""
    layout: object
    settings: dict
    seed: int
    disagreeing: int = 0
    agreeing: int = 0
    safe_mode: bool = False

    def __post_init__(self):
        self.rng = np.random.default_rng(self.seed)
        n_greens, n = len(self.layout.greens), len(self.layout.approaches)
        self.present = slice(n_greens + 1 + n, n_greens + 1 + 2 * n)

    def step(self, received: np.ndarray, true: np.ndarray) -> str | None:
        """Called at each decision. Returns "enter" / "leave" when safe mode changes."""
        cap = np.asarray(self.layout.capacity)
        sensors = received[self.present] * cap
        camera = np.maximum(0, np.round(true[self.present] * cap + self.rng.normal(0, 1, len(cap))))
        if (np.abs(sensors - camera) > self.settings["sensor_disagree_veh"]).any():
            self.disagreeing, self.agreeing = self.disagreeing + 1, 0
        else:
            self.disagreeing, self.agreeing = 0, self.agreeing + 1
        if not self.safe_mode and self.disagreeing >= self.settings["sensor_disagree_steps"]:
            self.safe_mode = True
            return "enter"
        if self.safe_mode and self.agreeing >= self.settings["safe_mode_release_steps"]:
            self.safe_mode = False
            return "leave"
        return None


# ---------------------------------------------------------------- scores

def rates(attacked: pd.Series, flagged: pd.Series) -> dict:
    """Detection rate (attacked items flagged) and false alarm rate (clean items flagged), in %."""
    attacked, flagged = attacked.astype(bool), flagged.astype(bool)
    return {
        "detection_rate_pct": 100 * (flagged & attacked).sum() / attacked.sum() if attacked.any() else None,
        "false_alarm_rate_pct": 100 * (flagged & ~attacked).sum() / (~attacked).sum() if (~attacked).any() else None,
    }
