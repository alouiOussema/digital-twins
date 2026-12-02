"""Simulate the drone missions of config.yaml.

For each mission:
    1. Check it is possible: known hub, payload, no-fly zones, range
       (the drone must be able to fly there AND back)
    2. Plan the shortest path that avoids the no-fly zones
    3. Fly it: vertical take-off, cruise at constant speed and altitude,
       vertical landing at the destination. A position is logged every few seconds.
    4. Save the results: drone_missions (one row per mission, rejected ones
       included) and drone_positions (the outbound flight)

Run it from the project root, inside the container:
    python -m src.air_mobility.simulate_flights                  # scenario S2
    python -m src.air_mobility.simulate_flights --scenario S3_ai_optimized
    python -m src.air_mobility.simulate_flights --no-db
"""

import argparse

import pandas as pd

from src.air_mobility.drone_entities import (
    DroneWorld, LocalMap, Mission, distance, load_world, local_map_for_area,
    path_length, plan_path,
)
from src.shared.settings import load_config


def check_and_plan(mission: Mission, world: DroneWorld, local: LocalMap):
    """Return (path in metres, None) if the mission is possible, else (None, reason)."""
    spec = world.spec
    hub = world.hubs.get(mission.hub)
    if hub is None:
        return None, "unknown_hub"
    if mission.payload_kg > spec.max_payload_kg:
        return None, "payload_too_heavy"

    start = local.to_xy(hub.lat, hub.lon)
    goal = local.to_xy(mission.lat, mission.lon)
    zones = [(local.to_xy(z.lat, z.lon), z.radius_m) for z in world.no_fly_zones]
    for center, radius in zones:
        if distance(start, center) < radius:
            return None, "hub_in_no_fly_zone"
        if distance(goal, center) < radius:
            return None, "destination_in_no_fly_zone"

    path = plan_path(start, goal, zones)
    if path is None:
        return None, "no_safe_path"
    if 2 * path_length(path) > spec.max_range_m:   # out and back
        return None, "out_of_range"
    return path, None


def fly(mission: Mission, path: list[tuple[float, float]], world: DroneWorld,
        local: LocalMap) -> tuple[float, list[dict]]:
    """Simulate the outbound flight. Returns (arrival time, list of positions)."""
    spec = world.spec
    t0 = mission.depart_s
    climb = spec.takeoff_landing_s
    cruise = path_length(path) / spec.cruise_speed_ms
    arrival = t0 + climb + cruise + climb

    # cumulative distance at each corner of the path
    cumulative = [0.0]
    for p, q in zip(path, path[1:]):
        cumulative.append(cumulative[-1] + distance(p, q))

    def position_at(t: float) -> tuple[float, float, float]:
        """(x, y, altitude) of the drone at time t."""
        elapsed = t - t0
        if elapsed <= climb:                                   # take-off
            return (*path[0], spec.cruise_altitude_m * elapsed / climb)
        if elapsed >= climb + cruise:                          # landing
            remaining = max(0.0, arrival - t)
            return (*path[-1], spec.cruise_altitude_m * remaining / climb)
        travelled = (elapsed - climb) * spec.cruise_speed_ms   # cruise
        for i in range(len(path) - 1):
            if travelled <= cumulative[i + 1]:
                leg = cumulative[i + 1] - cumulative[i]
                f = (travelled - cumulative[i]) / leg if leg else 0.0
                (ax, ay), (bx, by) = path[i], path[i + 1]
                return ax + f * (bx - ax), ay + f * (by - ay), spec.cruise_altitude_m
        return (*path[-1], spec.cruise_altitude_m)

    times = []
    t = t0
    while t < arrival - 0.1:   # stop early enough that the last two times stay distinct
        times.append(t)
        t += spec.position_log_every_s
    times.append(arrival)

    positions = []
    seen = set()
    for t in times:
        if round(t, 1) in seen:   # never log two positions at the same (rounded) time
            continue
        seen.add(round(t, 1))
        x, y, alt = position_at(t)
        lat, lon = local.to_latlon(x, y)
        positions.append({
            "mission_id": mission.id,
            "t_s": round(t, 1),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "altitude_m": round(alt, 1),
        })
    return arrival, positions


def simulate_all(world: DroneWorld, local: LocalMap) -> tuple[pd.DataFrame, pd.DataFrame]:
    missions, positions = [], []
    for mission in world.missions:
        path, reason = check_and_plan(mission, world, local)
        row = {
            "mission_id": mission.id,
            "mission_type": mission.type,
            "hub_id": mission.hub,
            "dest_lat": mission.lat,
            "dest_lon": mission.lon,
            "payload_kg": mission.payload_kg,
            "depart_s": mission.depart_s,
            "status": "rejected" if reason else "completed",
            "reject_reason": reason,
            "arrival_s": None,
            "distance_m": None,
        }
        if path is not None:
            arrival, mission_positions = fly(mission, path, world, local)
            row["arrival_s"] = round(arrival, 1)
            row["distance_m"] = round(path_length(path), 1)
            row["detour_pct"] = round(100 * (path_length(path) / distance(path[0], path[-1]) - 1), 1)
            positions.extend(mission_positions)
        missions.append(row)
    return pd.DataFrame(missions), pd.DataFrame(positions)


def print_summary(missions: pd.DataFrame) -> None:
    print("Missions:")
    for m in missions.itertuples():
        if m.status == "completed":
            duration = m.arrival_s - m.depart_s
            detour = f", detour +{m.detour_pct:.0f}%" if m.detour_pct > 0.5 else ""
            print(f"   {m.mission_id} {m.mission_type:9s} {m.hub_id} -> delivered in "
                  f"{duration:.0f} s, {m.distance_m:.0f} m{detour}")
        else:
            print(f"   {m.mission_id} {m.mission_type:9s} {m.hub_id} -> REJECTED "
                  f"({m.reject_reason})")
    done = missions[missions["status"] == "completed"]
    if not done.empty:
        print(f"   {len(done)}/{len(missions)} completed, mean delivery time "
              f"{(done['arrival_s'] - done['depart_s']).mean():.0f} s")


def save_results(scenario: str, missions: pd.DataFrame, positions: pd.DataFrame) -> int:
    from src.shared.database import finish_run, start_run, write_table

    run_id = start_run(scenario, config=load_config(), notes="air mobility")
    try:
        write_table(missions.drop(columns=["detour_pct"], errors="ignore")
                    .assign(run_id=run_id), "drone_missions")
        write_table(positions.assign(run_id=run_id), "drone_positions")
        finish_run(run_id, "completed")
    except Exception:
        finish_run(run_id, "failed")
        raise
    return run_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", default="S2_ground_drones",
                        help="scenario name saved with the run (default: S2_ground_drones)")
    parser.add_argument("--no-db", action="store_true",
                        help="run the simulation without writing to the database")
    args = parser.parse_args()

    config = load_config()
    world = load_world(config)
    local = local_map_for_area(config)
    print(f"{len(world.missions)} missions, {len(world.hubs)} hubs, "
          f"{len(world.no_fly_zones)} no-fly zones")

    missions, positions = simulate_all(world, local)
    print_summary(missions)

    if args.no_db:
        print("Skipping the database (--no-db)")
    else:
        print("Saving results to the database...")
        run_id = save_results(args.scenario, missions, positions)
        print(f"   run_id {run_id}: {len(missions)} drone_missions rows, "
              f"{len(positions)} drone_positions rows")
    print("Drone simulation OK")


if __name__ == "__main__":
    main()
