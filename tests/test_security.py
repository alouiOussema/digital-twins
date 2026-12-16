"""Tests of the cyber-attacks and their detection (src/security/)."""

import math

import numpy as np
import pandas as pd
import pytest

from src.air_mobility.drone_entities import LocalMap, load_world
from src.shared.settings import load_config

pytest.importorskip("sklearn")
from src.congestion_prediction.prepare_data import FEATURES  # noqa: E402
from src.security.attacks import attack_drones, inject_traffic  # noqa: E402
from src.security.detection import (SensorCrossCheck, TrafficDetector, check_drones,  # noqa: E402
                                    drone_outcomes, rates, repair)

LOCAL = LocalMap(49.036, 2.073)
DETECT = {"speed_margin": 0.2, "position_residual_m": 60, "gap_factor": 3,
          "isolation_contamination": 0.005, "street_z": 4, "z_floor": 2,
          "cusum_slack": 1.5, "cusum_limit": 3.0, "sensor_disagree_veh": 4,
          "sensor_disagree_steps": 3, "safe_mode_release_steps": 12}


def flight(mission_id: str, start_xy=(0.0, 0.0), heading_deg=0.0, seconds=200, speed=15.0):
    """A straight flight at cruise speed, one report every 5 s."""
    a = math.radians(heading_deg)
    rows = []
    for t in range(0, seconds + 1, 5):
        x, y = start_xy[0] + speed * t * math.sin(a), start_xy[1] + speed * t * math.cos(a)
        lat, lon = LOCAL.to_latlon(x, y)
        rows.append({"mission_id": mission_id, "t_s": float(t), "lat": lat, "lon": lon, "altitude_m": 60.0})
    return pd.DataFrame(rows)


def zone(**kw):
    lat, lon = LOCAL.to_latlon(*kw.pop("xy", (0.0, 0.0)))
    return {"enabled": True, "lat": lat, "lon": lon, "radius_m": 10_000, "start_s": 0, "end_s": 10_000, **kw}


def spec():
    return load_world(load_config()).spec


def test_slow_spoofing_beats_the_speed_check_but_not_inertial_navigation():
    true = flight("D1")
    security = {"gps_spoofing": zone(drift_ms=3, direction_deg=90, fail_distance_m=100)}
    attacked = attack_drones(true, security, LOCAL)
    assert set(attacked.exposed) == {"D1"}
    alerts = check_drones(true, attacked.reported, LOCAL, spec(), DETECT, seed=0)
    kinds = {a["detector"] for a in alerts}
    # 3 m/s sideways on top of 15 m/s forward stays under 1.2 x cruise speed...
    assert "drone_speed" not in kinds
    # ...but after about 20 s the GPS is 60 m away from the inertial estimate
    residual = [a for a in alerts if a["detector"] == "drone_residual"]
    assert residual and 15 <= residual[0]["t_s"] <= 35


def test_a_jump_is_caught_by_the_speed_check():
    true = flight("D1")
    reported = true.copy()
    lat, lon = LOCAL.to_latlon(*LOCAL.to_xy(reported.loc[10, "lat"], reported.loc[10, "lon"]))
    x, y = LOCAL.to_xy(lat, lon)
    reported.loc[10, ["lat", "lon"]] = LOCAL.to_latlon(x + 500, y)
    alerts = check_drones(true, reported, LOCAL, spec(), DETECT, seed=0)
    assert any(a["detector"] == "drone_speed" and a["t_s"] == 50 for a in alerts)


def test_jamming_removes_reports_and_is_caught_as_a_gap():
    true = flight("D1")
    attacked = attack_drones(true, {"gps_jamming": zone(radius_m=10_000, jammed_speed_factor=0.6)}, LOCAL)
    assert attacked.reported.empty and attacked.exposed["D1"]["kind"] == "gps_jamming"
    alerts = check_drones(true, attacked.reported, LOCAL, spec(), DETECT, seed=0)
    assert [a["detector"] for a in alerts] == ["drone_gap"]


def test_clean_flights_raise_no_alarm():
    true = pd.concat([flight(f"D{i}", heading_deg=30 * i, seconds=400) for i in range(10)])
    assert check_drones(true, true, LOCAL, spec(), DETECT, seed=3) == []


def test_defence_turns_failed_deliveries_into_late_ones():
    true = flight("D1", seconds=200)
    security = {"gps_spoofing": zone(drift_ms=3, direction_deg=90, fail_distance_m=100),
                "gps_jamming": {}}
    attacked = attack_drones(true, security, LOCAL)
    alerts = check_drones(true, attacked.reported, LOCAL, spec(), DETECT, seed=0)
    missions = pd.DataFrame([{"mission_id": "D1", "depart_s": 0.0, "arrival_s": 260.0}])
    open_ = drone_outcomes(missions, attacked.exposed, alerts, security, spec(), defended=False)
    guarded = drone_outcomes(missions, attacked.exposed, alerts, security, spec(), defended=True)
    assert open_["status"].tolist() == ["failed"]          # 200 s x 3 m/s = 600 m off course
    assert guarded["status"].tolist() == ["completed"] and guarded["delay_s"].iloc[0] > 0


def readings(days: int = 6) -> pd.DataFrame:
    """Normal readings of 4 streets over 12 intervals, on several days."""
    rng = np.random.default_rng(0)
    rows = []
    for run in range(days):
        for street, busy in [("A", 40), ("B", 30), ("C", 5), ("D", 2)]:
            for k in range(12):
                count = max(0, busy + rng.normal(0, busy * 0.2))
                speed = 13.9 * (1 - min(0.8, count / 60)) + rng.normal(0, 0.5)
                rows.append({"run_id": run, "segment_id": street, "interval_start_s": 300 * k,
                             "speed_ms": speed, "speed_ratio": speed / 13.9, "prev_speed_ms": speed,
                             "vehicle_count": count, "occupancy_pct": count / 2, "waiting_time_s": count * 3,
                             "is_peak": 1, "length_m": 200.0, "speed_limit_ms": 13.9, "lanes": 2})
    return pd.DataFrame(rows)


def test_injected_readings_are_caught_and_repaired():
    normal = readings()
    profile = normal.groupby(["segment_id", "interval_start_s"], as_index=False)[FEATURES].mean()
    security = {"traffic_injection": {"enabled": True, "streets": 2, "start_s": 1200, "end_s": 2700}}
    tampered, changed = inject_traffic(profile, security)
    assert set(tampered.loc[changed, "segment_id"]) == {"A", "B"}      # the two busiest
    assert (tampered.loc[changed, "vehicle_count"] == 1).all()
    verdict = TrafficDetector(DETECT).fit(normal).check(tampered)
    r = rates(changed, verdict["flagged"])
    assert r["detection_rate_pct"] == 100 and r["false_alarm_rate_pct"] < 10
    fixed = repair(tampered, verdict["flagged"])
    # back to the last trusted reading: close to the real traffic again
    error_before = (tampered.loc[changed, "vehicle_count"] - profile.loc[changed, "vehicle_count"]).abs().mean()
    error_after = (fixed.loc[changed, "vehicle_count"] - profile.loc[changed, "vehicle_count"]).abs().mean()
    assert error_after < error_before / 3


class _Layout:
    greens = ["GGrr", "rrGG"]
    approaches = [["a"], ["b"]]
    capacity = np.array([20.0, 20.0])


def test_light_goes_to_safe_mode_when_sensors_and_camera_disagree_then_comes_back():
    check = SensorCrossCheck(_Layout(), DETECT, seed=0)
    true = np.array([1, 0, 1, 0.5, 0.5, 0.6, 0.6], dtype=np.float32)   # 12 vehicles on each approach
    spoofed = true.copy()
    spoofed[3:7] = 0.0                                                  # the sensors say empty
    changes = [check.step(true, true) for _ in range(5)]
    assert changes == [None] * 5 and not check.safe_mode
    changes = [check.step(spoofed, true) for _ in range(3)]
    assert changes[-1] == "enter" and check.safe_mode
    changes = [check.step(true, true) for _ in range(12)]
    assert changes[-1] == "leave" and not check.safe_mode
