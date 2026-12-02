"""Move delivery-van trips to drones (used by scenarios S2 and S3).

Every delivery van in the traffic simulation is one parcel delivery: it leaves
at `depart` and delivers at the end of its route. Each parcel gets a random
weight. A delivery is given to a drone when:
    - the parcel is light enough (max_payload_kg)
    - a hub can reach the destination and come back (range, no-fly zones)
    - a drone at that hub is free within max_wait_s of the request

Each hub has a small fleet. After a delivery the drone flies back and needs
turnaround_s (battery swap, loading) before its next mission.

Settings come from config.yaml (drones section) with these defaults:
    fleet_per_hub: 5, turnaround_s: 60, max_wait_s: 300,
    parcel_weight_kg: [0.5, 5.0]  (random weight range of a parcel)
"""

import heapq
import random
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from src.air_mobility.drone_entities import DroneWorld, LocalMap, Mission, path_length
from src.air_mobility.simulate_flights import check_and_plan, fly

DEFAULTS = {"fleet_per_hub": 5, "turnaround_s": 60, "max_wait_s": 300,
            "parcel_weight_kg": [0.5, 5.0]}


def dispatch_settings(drones_config: dict) -> dict:
    return {key: drones_config.get(key, value) for key, value in DEFAULTS.items()}


@dataclass(frozen=True)
class DeliveryRequest:
    vehicle_id: str
    request_s: float
    dest_lat: float
    dest_lon: float
    payload_kg: float


def read_van_deliveries(trips_file: Path, net, seed: int,
                        weight_range: tuple[float, float]) -> list[DeliveryRequest]:
    """One delivery per van trip: destination = end of the van's last street."""
    rng = random.Random(seed)
    requests = []
    for trip in ET.parse(trips_file).getroot().iter("trip"):
        edge = net.getEdge(trip.get("to"))
        x, y = edge.getShape()[-1]
        lon, lat = net.convertXY2LonLat(x, y)
        requests.append(DeliveryRequest(
            vehicle_id=trip.get("id"),
            request_s=float(trip.get("depart")),
            dest_lat=lat,
            dest_lon=lon,
            payload_kg=round(rng.uniform(*weight_range), 2),
        ))
    return sorted(requests, key=lambda r: r.request_s)


def dispatch_to_drones(requests: list[DeliveryRequest], world: DroneWorld, local: LocalMap,
                       settings: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Give each delivery to a drone when possible (first come, first served).

    Returns (missions, positions). Missions has one row per drone delivery,
    with a request_s column used to compute delivery times.
    """
    spec = world.spec
    # free_at[hub] = heap of the times at which each drone of the hub is free
    free_at = {hub_id: [0.0] * settings["fleet_per_hub"] for hub_id in world.hubs}
    missions, positions = [], []

    for req in requests:
        if req.payload_kg > spec.max_payload_kg:
            continue
        best = None
        for hub_id in world.hubs:
            mission = Mission(id=f"D_{req.vehicle_id}", type="parcel", hub=hub_id,
                              lat=req.dest_lat, lon=req.dest_lon,
                              payload_kg=req.payload_kg, depart_s=req.request_s)
            path, reason = check_and_plan(mission, world, local)
            if reason:
                continue
            start = max(req.request_s, free_at[hub_id][0])
            if start - req.request_s > settings["max_wait_s"]:
                continue
            one_way_s = 2 * spec.takeoff_landing_s + path_length(path) / spec.cruise_speed_ms
            arrival = start + one_way_s
            if best is None or arrival < best[0]:
                best = (arrival, start, one_way_s, hub_id, path)
        if best is None:
            continue   # stays a van delivery

        arrival, start, one_way_s, hub_id, path = best
        heapq.heapreplace(free_at[hub_id], start + 2 * one_way_s + settings["turnaround_s"])
        mission = Mission(id=f"D_{req.vehicle_id}", type="parcel", hub=hub_id,
                          lat=req.dest_lat, lon=req.dest_lon,
                          payload_kg=req.payload_kg, depart_s=start)
        arrival, mission_positions = fly(mission, path, world, local)
        positions.extend(mission_positions)
        missions.append({
            "mission_id": mission.id,
            "vehicle_id": req.vehicle_id,
            "mission_type": "parcel",
            "hub_id": hub_id,
            "dest_lat": round(req.dest_lat, 6),
            "dest_lon": round(req.dest_lon, 6),
            "payload_kg": req.payload_kg,
            "status": "completed",
            "reject_reason": None,
            "request_s": req.request_s,
            "depart_s": round(start, 1),
            "arrival_s": round(arrival, 1),
            "distance_m": round(path_length(path), 1),
        })
    return pd.DataFrame(missions), pd.DataFrame(positions)


def write_remaining_vans(trips_file: Path, out_file: Path, removed_ids: set[str]) -> int:
    """Copy the van trips file without the deliveries handed to drones."""
    tree = ET.parse(trips_file)
    root = tree.getroot()
    for trip in list(root.iter("trip")):
        if trip.get("id") in removed_ids:
            root.remove(trip)
    tree.write(out_file, encoding="utf-8", xml_declaration=True)
    return sum(1 for _ in root.iter("trip"))
