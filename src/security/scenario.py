"""Scenario S4 "under attack": the attacks of attacks.py inside a scenario run.

S4 is S3 (AI dispatch + AI routing) with the AI traffic light switched on,
run three ways (flags in config.yaml, scenarios: block):

    S4_no_attack   no attack, detectors on    -> their false alarms cost something?
    S4_attacked    attacks, no detectors      -> what the attacks do
    S4_defended    attacks, detectors on      -> how much the defence wins back

Used by src/scenarios/run_scenarios.py; writes the `attacks` and `alerts` tables.
"""

import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

from src.air_mobility.drone_entities import load_world, local_map_for_area
from src.security.attacks import attack_drones, attack_list, inject_traffic
from src.security.detection import TrafficDetector, check_drones, drone_outcomes, rates, repair

# extra indicators of an S4 run -> unit (added to run_scenarios.INDICATORS)
SECURITY_INDICATORS = {
    "alerts_raised": "count",
    "drone_flights_attacked": "count",
    "drone_deliveries_failed": "count",
    "drone_detection_rate_pct": "pct",
    "drone_false_alarms": "count",
    "drone_detection_delay_s": "s",
    "traffic_detection_rate_pct": "pct",
    "traffic_false_alarm_rate_pct": "pct",
    "traffic_detection_delay_s": "s",
    "light_detection_delay_s": "s",
    "light_safe_mode_s": "s",
    "light_false_alarms": "count",
}


def variant(scenario_cfg: dict) -> str | None:
    """Which forecast an S4 scenario uses: clean, attacked or attacked-and-repaired."""
    if not (scenario_cfg.get("attacks") or scenario_cfg.get("defence")):
        return None
    return {(False, True): "checked", (True, False): "attacked",
            (True, True): "defended"}[(bool(scenario_cfg.get("attacks")), bool(scenario_cfg.get("defence")))]


def street_point(net, segment_id: str) -> tuple[float | None, float | None]:
    """Middle of a street (None for a street the data knows but the map no longer has)."""
    if not net.hasEdge(segment_id):
        return None, None
    shape = net.getEdge(segment_id).getShape()
    x, y = shape[len(shape) // 2]
    lon, lat = net.convertXY2LonLat(x, y)
    return lat, lon


def traffic_variants(config: dict, net, data: pd.DataFrame, level: str) -> dict:
    """For each variant: a tamper function for build_forecast, its alerts and scores.

    The detector learns from the normal readings of every collected run (data),
    then checks the readings fed to the forecast.
    """
    security = config["security"]
    detector = TrafficDetector(security["detection"]).fit(data)
    out = {}
    for name in ["checked", "attacked", "defended"]:
        info = {"alerts": [], "indicators": {}}

        def tamper(readings, name=name, info=info):
            changed = pd.Series(False, index=readings.index)
            if name in ("attacked", "defended"):
                readings, changed = inject_traffic(readings, security)
            if name == "attacked":
                return readings
            verdict = detector.check(readings)
            flagged = verdict["flagged"]
            r = rates(changed, flagged)
            info["indicators"] = {"traffic_detection_rate_pct": r["detection_rate_pct"],
                                  "traffic_false_alarm_rate_pct": r["false_alarm_rate_pct"]}
            first = readings[flagged].sort_values("interval_start_s").groupby("segment_id").head(1)
            for row in first.itertuples():
                lat, lon = street_point(net, row.segment_id)
                attacked = bool(changed.loc[row.Index])
                why = ("keeps reporting far fewer vehicles than usual" if verdict.loc[row.Index, "z_count"] < 0
                       else "readings far from what it usually shows")
                info["alerts"].append({
                    "t_s": float(row.interval_start_s), "detector": "traffic_data", "target": row.segment_id,
                    "lat": lat, "lon": lon, "attack_id": "traffic_injection" if attacked else None,
                    "message": f"Street {row.segment_id} {why}: reading replaced by the last trusted one"})
            if changed.any():
                start = security["traffic_injection"]["start_s"]
                caught = readings[flagged & changed]["interval_start_s"]
                # a reading is known at the END of its interval
                info["indicators"]["traffic_detection_delay_s"] = (
                    float(caught.groupby(readings["segment_id"]).min().mean() - start
                          + config["traffic"]["stats_interval_s"]) if len(caught) else None)
            return repair(readings, flagged)

        out[name] = {"tamper": tamper, "info": info}
    return out


def drone_attacks(drones: pd.DataFrame, positions: pd.DataFrame, config: dict, seed: int,
                  defended: bool, attacks_on: bool):
    """Apply GPS attacks (and the defence) to the drone missions of one run.

    Returns (missions for the database, completed missions for the indicators,
    {van vehicle_id: extra seconds} for parcels sent back to a van, alerts, indicators).
    """
    security = config["security"]
    world, local = load_world(config), local_map_for_area(config)
    if drones.empty:
        return drones, drones, {}, [], {}
    result = attack_drones(positions, security, local) if attacks_on else None
    reported = result.reported if result else positions
    exposed = result.exposed if result else {}
    alerts = check_drones(positions, reported, local, world.spec, security["detection"], seed) if defended else []
    outcomes = drone_outcomes(drones, exposed, alerts, security, world.spec, defended)

    missions = drones.copy()
    redeliver = {}
    by_id = outcomes.set_index("mission_id") if not outcomes.empty else pd.DataFrame()
    for i, m in missions.iterrows():
        if m["mission_id"] not in by_id.index:
            continue
        o = by_id.loc[m["mission_id"]]
        if o["status"] == "failed":
            missions.loc[i, "status"] = "rejected"
            missions.loc[i, "reject_reason"] = (
                f"{o['attack']}: parcel not delivered, sent back to a van")
            redeliver[m["vehicle_id"]] = float(o["failure_known_s"]) - float(m["request_s"])
        else:
            missions.loc[i, "arrival_s"] = round(float(m["arrival_s"]) + float(o["delay_s"]), 1)
    completed = missions[missions["status"] == "completed"]

    attacked = pd.Series({m: m in exposed for m in drones["mission_id"]})
    flagged = pd.Series({m: any(a["target"] == m for a in alerts) for m in drones["mission_id"]})
    first = {}
    for a in sorted(alerts, key=lambda a: a["t_s"]):
        first.setdefault(a["target"], a["t_s"])
        a["attack_id"] = exposed.get(a["target"], {}).get("kind")
    delays = [first[m] - e["start_s"] for m, e in exposed.items() if m in first]
    indicators = {
        "drone_flights_attacked": len(exposed),
        "drone_deliveries_failed": len(redeliver),
        "drone_false_alarms": int((flagged & ~attacked).sum()) if defended else None,
        "drone_detection_rate_pct": rates(attacked, flagged)["detection_rate_pct"] if defended else None,
        "drone_detection_delay_s": float(np.mean(delays)) if delays else None,
    }
    for a in alerts:
        a["message"] = f"Drone {a['target']}: {a['message']}"
    return missions, completed, redeliver, alerts, indicators


def redeliver_vans(van_file: Path, out_file: Path, removed: set[str], redeliver: dict,
                   request_s: dict) -> None:
    """Van trips without the drone deliveries; a parcel a drone failed to deliver
    is put back in a van that leaves when the failure is known."""
    tree = ET.parse(van_file)
    root = tree.getroot()
    for trip in list(root.iter("trip")):
        vid = trip.get("id")
        if vid in redeliver:
            trip.set("depart", f"{request_s[vid] + redeliver[vid]:.2f}")
        elif vid in removed:
            root.remove(trip)
    # SUMO needs the trips in departure order
    trips = sorted(root.findall("trip"), key=lambda t: float(t.get("depart")))
    others = [c for c in root if c.tag != "trip"]
    root[:] = others + trips
    tree.write(out_file, encoding="utf-8", xml_declaration=True)


def attack_rows(config: dict) -> list[dict]:
    return attack_list(config["security"])
