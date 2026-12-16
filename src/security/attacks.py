"""Simulated cyber-attacks on the digital twin (scenario S4, see docs/threat_model.md).

Three data flows of the twin can be attacked. Each attack is set in the
`security:` block of config.yaml and is the same on every simulated day,
so that the days only differ by their traffic.

    gps_spoofing      a fake GPS transmitter near hub A slowly drags the position
                      the drones believe they are at (drift_ms metres per second).
                      A drone that trusts it ends up off course and drops the
                      parcel in the wrong place.
    gps_jamming       a jammer near hub B: drones lose GPS inside a circle.
                      By default a drone that loses GPS gives up and lands.
    traffic_injection false readings on the busiest streets: they look empty and
                      free-flowing while they are jammed. The AI forecast then
                      sends vehicles onto them, and thinks vans are faster.
    light_sensors     the sensors of the AI traffic light report the busiest
                      approaches as empty: the agent stops giving them green.

Each function only changes data; detection.py decides whether it is noticed.
"""

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.air_mobility.drone_entities import LocalMap


@dataclass
class DroneAttackResult:
    """What GPS spoofing and jamming did to the drone flights."""
    reported: pd.DataFrame           # positions the drones report (what the operator sees)
    exposed: dict = field(default_factory=dict)   # mission_id -> {"kind", "start_s", "end_s"}


def attack_list(security: dict) -> list[dict]:
    """The attacks switched on, as rows for the `attacks` table."""
    rows = []
    for kind in ["gps_spoofing", "gps_jamming", "traffic_injection", "light_sensors"]:
        a = security.get(kind, {})
        if not a.get("enabled"):
            continue
        target = {"gps_spoofing": "drone GPS", "gps_jamming": "drone GPS",
                  "traffic_injection": f"traffic data of the {a.get('streets')} busiest streets",
                  "light_sensors": f"sensors of the {a.get('approaches')} busiest approaches "
                                   "of the AI light"}[kind]
        rows.append({"attack_id": kind, "kind": kind, "target": target,
                     "start_s": a["start_s"], "end_s": a["end_s"],
                     "lat": a.get("lat"), "lon": a.get("lon"), "radius_m": a.get("radius_m")})
    return rows


# ---------------------------------------------------------------- drones

def _inside(positions: pd.DataFrame, attack: dict, local: LocalMap) -> np.ndarray:
    cx, cy = local.to_xy(attack["lat"], attack["lon"])
    xy = np.array([local.to_xy(la, lo) for la, lo in zip(positions["lat"], positions["lon"])])
    if len(xy) == 0:
        return np.zeros(0, dtype=bool)
    in_circle = np.hypot(xy[:, 0] - cx, xy[:, 1] - cy) <= attack["radius_m"]
    in_time = positions["t_s"].between(attack["start_s"], attack["end_s"]).to_numpy()
    return in_circle & in_time


def attack_drones(positions: pd.DataFrame, security: dict, local: LocalMap) -> DroneAttackResult:
    """Positions as the drones report them under spoofing and jamming.

    Spoofing: from the first report inside the spoofing circle, the reported
    position is pushed `drift_ms` m/s towards `direction_deg` (0 = north),
    for as long as the drone stays inside. Slow on purpose: a jump would be
    seen at once by a speed check.
    Jamming: reports inside the jamming circle are missing.
    """
    reported = positions.copy()
    exposed: dict = {}
    if reported.empty:
        return DroneAttackResult(reported, exposed)
    reported = reported.sort_values(["mission_id", "t_s"]).reset_index(drop=True)

    spoof = security.get("gps_spoofing", {})
    if spoof.get("enabled"):
        inside = _inside(reported, spoof, local)
        angle = math.radians(spoof["direction_deg"])
        for mission_id, rows in reported[inside].groupby("mission_id"):
            t0 = rows["t_s"].min()
            exposed[mission_id] = {"kind": "gps_spoofing", "start_s": float(t0),
                                   "end_s": float(rows["t_s"].max())}
            for i, row in rows.iterrows():
                offset = spoof["drift_ms"] * (row["t_s"] - t0)
                x, y = local.to_xy(row["lat"], row["lon"])
                lat, lon = local.to_latlon(x + offset * math.sin(angle), y + offset * math.cos(angle))
                reported.loc[i, ["lat", "lon"]] = [round(lat, 6), round(lon, 6)]

    jam = security.get("gps_jamming", {})
    if jam.get("enabled"):
        # jamming is decided on the TRUE positions (where the drone physically is)
        inside = _inside(positions.sort_values(["mission_id", "t_s"]).reset_index(drop=True), jam, local)
        for mission_id, rows in reported[inside].groupby("mission_id"):
            exposed.setdefault(mission_id, {"kind": "gps_jamming", "start_s": float(rows["t_s"].min()),
                                            "end_s": float(rows["t_s"].max())})
        reported = reported[~inside].reset_index(drop=True)
    return DroneAttackResult(reported, exposed)


# ---------------------------------------------------------------- traffic data

def target_streets(profile: pd.DataFrame, count: int) -> list[str]:
    """The streets with the most vehicles in the typical peak hour."""
    return list(profile.groupby("segment_id")["vehicle_count"].sum()
                .sort_values(ascending=False).index[:count])


def inject_traffic(profile: pd.DataFrame, security: dict) -> tuple[pd.DataFrame, pd.Series]:
    """False readings: the target streets look empty and free-flowing during the attack.

    Returns (tampered profile, boolean Series marking the rows that were changed).
    """
    attack = security.get("traffic_injection", {})
    tampered = profile.copy()
    changed = pd.Series(False, index=profile.index)
    if not attack.get("enabled"):
        return tampered, changed
    streets = target_streets(profile, attack["streets"])
    changed = (profile["segment_id"].isin(streets)
               & profile["interval_start_s"].between(attack["start_s"], attack["end_s"] - 1))
    rows = changed[changed].index
    limit = tampered.loc[rows, "speed_limit_ms"]
    tampered.loc[rows, "speed_ms"] = limit * 0.95
    tampered.loc[rows, "prev_speed_ms"] = limit * 0.95
    tampered.loc[rows, "speed_ratio"] = 0.95
    tampered.loc[rows, "vehicle_count"] = 1
    tampered.loc[rows, "occupancy_pct"] = 0.5
    tampered.loc[rows, "waiting_time_s"] = 0.0
    return tampered, changed


# ---------------------------------------------------------------- AI traffic light

class LightSensorAttack:
    """Makes the busiest approaches of the AI light read empty during the attack.

    The observation is [phase one-hot, can_switch, halted per approach,
    present per approach, (exits...)]: the attacked approaches get 0 in both.
    """

    def __init__(self, layout, security: dict):
        self.attack = security.get("light_sensors", {})
        n_greens, n = len(layout.greens), len(layout.approaches)
        busiest = np.argsort(-np.asarray(layout.capacity))[: self.attack.get("approaches", 0)]
        self.halted_idx = n_greens + 1 + busiest
        self.present_idx = n_greens + 1 + n + busiest
        self.approaches = [layout.entering[i] for i in busiest]

    def active(self, t_s: float) -> bool:
        a = self.attack
        return bool(a.get("enabled")) and a["start_s"] <= t_s < a["end_s"]

    def __call__(self, observation: np.ndarray, t_s: float) -> np.ndarray:
        if not self.active(t_s):
            return observation
        out = observation.copy()
        out[self.halted_idx] = 0.0
        out[self.present_idx] = 0.0
        return out
