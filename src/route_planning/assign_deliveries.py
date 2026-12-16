"""Decide which deliveries go by drone and which by van (scenario S3).

In S2, drones take deliveries first come, first served, even when the
customer would have been served faster by the van. Here an optimizer
(Google OR-Tools CP-SAT) looks at the whole hour at once and chooses,
for every delivery:
    - van, with the travel time forecast by the AI model, or
    - drone from one of the hubs, with a take-off time
so that the TOTAL delivery time is as small as possible, while each hub
never has more drones in the air than its fleet.

A drone is busy from take-off until it is back at the hub and ready
again: 2 x (flight one way) + turnaround.
"""

from dataclasses import dataclass

import pandas as pd
from ortools.sat.python import cp_model

from src.air_mobility.drone_entities import DroneWorld, LocalMap, Mission, path_length
from src.air_mobility.simulate_flights import check_and_plan, fly


@dataclass(frozen=True)
class Delivery:
    vehicle_id: str
    request_s: float
    dest_lat: float
    dest_lon: float
    payload_kg: float
    van_time_s: float    # forecast door-to-door time by van


def drone_options(delivery: Delivery, world: DroneWorld, local: LocalMap) -> list[dict]:
    """Every hub that can serve this delivery, with its flight path and times."""
    spec = world.spec
    options = []
    for hub_id in world.hubs:
        mission = Mission(id=f"D_{delivery.vehicle_id}", type="parcel", hub=hub_id,
                          lat=delivery.dest_lat, lon=delivery.dest_lon,
                          payload_kg=delivery.payload_kg, depart_s=delivery.request_s)
        path, reason = check_and_plan(mission, world, local)
        if reason:
            continue
        one_way = 2 * spec.takeoff_landing_s + path_length(path) / spec.cruise_speed_ms
        options.append({"hub_id": hub_id, "path": path, "one_way_s": one_way})
    return options


def optimize(deliveries: list[Delivery], world: DroneWorld, local: LocalMap, settings: dict,
             work_limit: float = 60) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Choose van or drone for each delivery. Returns (missions, positions, solver info)."""
    model = cp_model.CpModel()
    max_wait = int(settings["max_wait_s"])
    turnaround = int(settings["turnaround_s"])
    intervals = {hub_id: [] for hub_id in world.hubs}
    objective = []
    choices = []   # (delivery, option, chosen bool var, take-off time var)

    for d in deliveries:
        options = drone_options(d, world, local)
        request = int(round(d.request_s))
        chosen_vars = []
        for opt in options:
            one_way = int(round(opt["one_way_s"]))
            if one_way >= d.van_time_s:
                continue            # this drone could never beat the van
            chosen = model.NewBoolVar(f"x_{d.vehicle_id}_{opt['hub_id']}")
            takeoff = model.NewIntVar(request, request + max_wait,
                                      f"t_{d.vehicle_id}_{opt['hub_id']}")
            busy = model.NewOptionalFixedSizeIntervalVar(
                takeoff, 2 * one_way + turnaround, chosen,
                f"busy_{d.vehicle_id}_{opt['hub_id']}")
            intervals[opt["hub_id"]].append(busy)
            # delivery time if this option is chosen: wait + flight
            objective.append(one_way * chosen + (takeoff - request))
            chosen_vars.append(chosen)
            choices.append((d, opt, chosen, takeoff))
        if chosen_vars:
            model.Add(sum(chosen_vars) <= 1)
        # delivery time if no drone is chosen: the van
        van_time = int(round(d.van_time_s))
        objective.append(van_time * (1 - sum(chosen_vars)) if chosen_vars else van_time)

    for hub_id, hub_intervals in intervals.items():
        if hub_intervals:
            model.AddCumulative(hub_intervals, [1] * len(hub_intervals),
                                settings["fleet_per_hub"])
    model.Minimize(sum(objective))

    solver = cp_model.CpSolver()
    # Stop after a fixed amount of solver WORK, not of clock time, with the 8 workers
    # taking turns (interleave_search): the same deliveries always get the same plan,
    # however busy the computer is. A 30 s clock limit gave different S3 results
    # from one run to the next. work_limit 60 takes about 55 s here.
    solver.parameters.num_workers = 8
    solver.parameters.interleave_search = True
    solver.parameters.max_deterministic_time = work_limit
    solver.parameters.max_time_in_seconds = 20 * work_limit   # safety net only
    status = solver.Solve(model)
    info = {"status": solver.StatusName(status), "objective": solver.ObjectiveValue()
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
            "candidates": len(choices)}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return pd.DataFrame(), pd.DataFrame(), info

    missions, positions = [], []
    for d, opt, chosen, takeoff in choices:
        if not solver.Value(chosen):
            continue
        start = float(solver.Value(takeoff))
        mission = Mission(id=f"D_{d.vehicle_id}", type="parcel", hub=opt["hub_id"],
                          lat=d.dest_lat, lon=d.dest_lon, payload_kg=d.payload_kg,
                          depart_s=start)
        arrival, mission_positions = fly(mission, opt["path"], world, local)
        positions.extend(mission_positions)
        missions.append({
            "mission_id": mission.id,
            "vehicle_id": d.vehicle_id,
            "mission_type": "parcel",
            "hub_id": opt["hub_id"],
            "dest_lat": round(d.dest_lat, 6),
            "dest_lon": round(d.dest_lon, 6),
            "payload_kg": d.payload_kg,
            "status": "completed",
            "reject_reason": None,
            "request_s": d.request_s,
            "depart_s": start,
            "arrival_s": round(arrival, 1),
            "distance_m": round(path_length(opt["path"]), 1),
        })
    return pd.DataFrame(missions), pd.DataFrame(positions), info
