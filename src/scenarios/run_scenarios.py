"""Run and compare the mobility scenarios.

    S1_ground_only    all deliveries by van
    S2_ground_drones  same traffic, but eligible deliveries are flown by drones
                      (see drone_routes.py) and those vans are removed from SUMO
    S3a_ai_dispatch_only
                      the AI model forecasts street speeds; an optimizer (OR-Tools)
                      chooses drone or van for each delivery to minimise total
                      delivery time (ai_dispatch); vehicles keep normal routing
    S3_ai_optimized   as S3a, and vehicles also route around streets forecast
                      slow (ai_routing; see src/route_planning/)

Comparing S3a with S3 separates the gain of smart dispatch from the effect of
AI routing. The two flags are set per scenario in config.yaml.

For each seed, every scenario uses exactly the same random trips, so the only
differences are the drones and the AI. Each scenario run is saved to the database
(traffic_stats, vehicle_trips, drone_missions, drone_positions and
scenario_indicators), and a comparison table is printed.

Run it from the project root, inside the container:
    python -m src.scenarios.run_scenarios                   # all scenarios, seeds 1-5
    python -m src.scenarios.run_scenarios --scenarios S3a_ai_dispatch_only S3_ai_optimized
    python -m src.scenarios.run_scenarios --seeds 1 2       # quicker
    python -m src.scenarios.run_scenarios --no-db

Output (ignored by Git): generated/scenarios/comparison.csv
"""

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd

from src.air_mobility.drone_entities import load_world, local_map_for_area
from src.ground_traffic.simulate_traffic import (
    VEHICLE_TYPES, generate_trips, read_traffic_stats, read_vehicle_trips, run_sumo,
)
from src.route_planning.assign_deliveries import Delivery, optimize
from src.route_planning.speed_forecast import (
    TravelTimeEstimator, build_forecast, write_weight_file,
)
from src.scenarios.drone_routes import (
    dispatch_settings, dispatch_to_drones, read_van_deliveries, write_remaining_vans,
)
from src.shared.settings import PROJECT_ROOT, load_config

sys.path.append(str(Path(os.environ["SUMO_HOME"]) / "tools"))
import sumolib  # noqa: E402

CONGESTION_RATIO = 0.5

# indicator name -> unit (order used in the comparison table)
INDICATORS = {
    "mean_travel_time_s": "s",
    "mean_car_travel_time_s": "s",
    "mean_waiting_time_s": "s",
    "congested_street_intervals_pct": "pct",
    "vehicle_km": "km",
    "vans_in_traffic": "count",
    "deliveries_completed": "count",
    "deliveries_by_drone": "count",
    "drone_share_pct": "pct",
    "mean_delivery_time_s": "s",
    "mean_van_delivery_time_s": "s",
    "mean_drone_delivery_time_s": "s",
    "mean_drone_wait_s": "s",
    "drone_km": "km",
}


def count_trips(trips_files: list[Path]) -> int:
    return sum(sum(1 for _ in ET.parse(f).getroot().iter("trip")) for f in trips_files)


def compute_indicators(stats: pd.DataFrame, trips: pd.DataFrame, drones: pd.DataFrame,
                       speed_limits: pd.Series, vans_in_traffic: int) -> dict:
    """The numbers that compare the scenarios (one value per indicator)."""
    limits = stats["segment_id"].map(speed_limits)
    congested = (stats["mean_speed_ms"] < CONGESTION_RATIO * limits).mean()
    cars = trips[trips["vehicle_type"] == "car"]
    vans = trips[trips["vehicle_type"] == "delivery_van"]

    van_times = vans["duration_s"]
    drone_times = (drones["arrival_s"] - drones["request_s"]) if not drones.empty else pd.Series(dtype=float)
    all_deliveries = pd.concat([van_times, drone_times])

    return {
        "mean_travel_time_s": trips["duration_s"].mean(),
        "mean_car_travel_time_s": cars["duration_s"].mean(),
        "mean_waiting_time_s": trips["waiting_time_s"].mean(),
        "congested_street_intervals_pct": 100 * congested,
        "vehicle_km": trips["route_length_m"].sum() / 1000,
        "vans_in_traffic": vans_in_traffic,
        "deliveries_completed": len(all_deliveries),
        "deliveries_by_drone": len(drone_times),
        "drone_share_pct": 100 * len(drone_times) / max(1, len(all_deliveries)),
        "mean_delivery_time_s": all_deliveries.mean(),
        "mean_van_delivery_time_s": van_times.mean(),
        "mean_drone_delivery_time_s": drone_times.mean() if len(drone_times) else None,
        # time between the order and the drone taking off (waiting for a free drone)
        "mean_drone_wait_s": (drones["depart_s"] - drones["request_s"]).mean()
                             if not drones.empty else None,
        "drone_km": 2 * drones["distance_m"].sum() / 1000 if not drones.empty else 0.0,
    }


def save_run(scenario: str, level: str, seed: int, stats, trips, drones, positions,
             indicators: dict) -> int:
    from sqlalchemy import text

    from src.shared.database import finish_run, get_engine, start_run, write_table

    notes = f"scenario run, level={level}, seed={seed}"
    # Running the same scenario and seed again replaces the old run
    # (its rows in the other tables are deleted with it)
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM runs WHERE scenario = :s AND notes = :n"),
                     {"s": scenario, "n": notes})
    run_id = start_run(scenario, config=load_config(), notes=notes)
    try:
        write_table(stats.assign(run_id=run_id), "traffic_stats")
        write_table(trips.assign(run_id=run_id), "vehicle_trips")
        if not drones.empty:
            write_table(drones.drop(columns=["vehicle_id", "request_s"])
                        .assign(run_id=run_id), "drone_missions")
            write_table(positions.assign(run_id=run_id), "drone_positions")
        rows = pd.DataFrame([
            {"run_id": run_id, "indicator": name, "value": float(value), "unit": INDICATORS[name]}
            for name, value in indicators.items() if value is not None and pd.notna(value)
        ])
        write_table(rows, "scenario_indicators")
        finish_run(run_id, "completed")
    except Exception:
        finish_run(run_id, "failed")
        raise
    return run_id


def van_deliveries_with_estimates(van_file: Path, net, seed: int, settings: dict,
                                  estimator: TravelTimeEstimator) -> list[Delivery]:
    """The van deliveries, each with its van travel time forecast by the AI model."""
    edges = {t.get("id"): (t.get("from"), t.get("to"))
             for t in ET.parse(van_file).getroot().iter("trip")}
    deliveries = []
    for req in read_van_deliveries(van_file, net, seed, settings["parcel_weight_kg"]):
        from_edge, to_edge = edges[req.vehicle_id]
        van_time = estimator.estimate(from_edge, to_edge, req.request_s)
        if van_time is None:
            continue
        deliveries.append(Delivery(req.vehicle_id, req.request_s, req.dest_lat,
                                   req.dest_lon, req.payload_kg, van_time))
    return deliveries


def run_seed(seed: int, level: str, scenarios: list[str], net, speed_limits, args,
             ai: dict | None = None) -> list[dict]:
    config = load_config()
    traffic = config["traffic"]
    net_file = PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml"
    base_dir = PROJECT_ROOT / config["paths"]["generated"] / "scenarios" / f"{level}_seed{seed}"
    base_dir.mkdir(parents=True, exist_ok=True)
    vtypes_file = base_dir / "vtypes.xml"
    vtypes_file.write_text(VEHICLE_TYPES, encoding="utf-8")

    # Same random trips for every scenario of this seed
    car_file, van_file = generate_trips(
        net_file, base_dir, vtypes_file, traffic["sim_duration_s"],
        traffic["vehicle_every_s"][level],
        traffic.get("delivery_van_share", 0.15), seed,
    )

    results = []
    for scenario in scenarios:
        out_dir = base_dir / scenario
        out_dir.mkdir(exist_ok=True)
        drones = positions = pd.DataFrame()
        trips_files = [car_file, van_file]
        scenario_cfg = config["scenarios"][scenario]
        extra_args = []

        if scenario_cfg.get("drones"):
            world = load_world(config)
            settings = dispatch_settings(config["drones"])
            if scenario_cfg.get("ai_dispatch"):
                # S3a, S3: the optimizer decides, using van times forecast by the AI model
                deliveries = van_deliveries_with_estimates(van_file, net, seed, settings,
                                                           ai["estimator"])
                drones, positions, info = optimize(
                    deliveries, world, local_map_for_area(config),
                    {**settings, "max_wait_s": settings["max_wait_s"] * 2})
                print(f"   {scenario}: optimizer {info['status']}, "
                      f"{len(drones)}/{len(deliveries)} deliveries by drone")
            else:
                requests = read_van_deliveries(van_file, net, seed, settings["parcel_weight_kg"])
                drones, positions = dispatch_to_drones(requests, world,
                                                       local_map_for_area(config), settings)
            remaining_file = out_dir / "trips_delivery_van.xml"
            removed = set(drones["vehicle_id"]) if not drones.empty else set()
            write_remaining_vans(van_file, remaining_file, removed)
            trips_files = [car_file, remaining_file]

        if scenario_cfg.get("ai_routing"):
            # vehicles choose their route with the travel times forecast by the AI model
            extra_args = ["--weight-files", str(ai["weight_file"]),
                          "--weight-attribute", "traveltime"]

        print(f"   {scenario}: running SUMO...", end=" ", flush=True)
        # SUMO's own report is long: keep it in a file instead of the screen
        edgedata, tripinfo = run_sumo(net_file, trips_files, vtypes_file, out_dir,
                                      traffic["sim_duration_s"], traffic["stats_interval_s"],
                                      seed, log_file=out_dir / "sumo_log.txt",
                                      extra_args=extra_args)
        stats = read_traffic_stats(edgedata)
        trips = read_vehicle_trips(tripinfo)
        vans_in_traffic = count_trips([trips_files[1]])
        indicators = compute_indicators(stats, trips, drones, speed_limits, vans_in_traffic)
        print(f"mean trip {indicators['mean_travel_time_s']:.0f} s, "
              f"{indicators['deliveries_by_drone']} drone deliveries")

        if not args.no_db:
            run_id = save_run(scenario, level, seed, stats, trips, drones, positions, indicators)
            print(f"      saved as run_id {run_id}")
        results.append({"scenario": scenario, "seed": seed, **indicators})
    return results


def print_comparison(results: pd.DataFrame, scenarios: list[str]) -> pd.DataFrame:
    table = results.groupby("scenario")[list(INDICATORS)].mean().T[scenarios]
    if len(scenarios) > 1:
        first = scenarios[0]
        for other in scenarios[1:]:
            change = (table[other] - table[first]) / table[first].abs() * 100
            table[f"{other} vs {first}"] = change.map(
                lambda v: f"{v:+.1f}%" if pd.notna(v) and abs(v) != float("inf") else "")
    print(f"\nComparison (mean over {results['seed'].nunique()} seeds):")
    print(table.to_string(float_format=lambda v: f"{v:,.1f}"))
    return table


def main() -> None:
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    parser.add_argument("--level", default="peak",
                        choices=list(config["traffic"]["vehicle_every_s"]))
    parser.add_argument("--scenarios", nargs="+", default=list(config["scenarios"]),
                        choices=list(config["scenarios"]))
    parser.add_argument("--model", default="random_forest_v1",
                        help="congestion model used by S3a and S3 (default: random_forest_v1)")
    parser.add_argument("--no-db", action="store_true", help="don't write to the database")
    args = parser.parse_args()

    net_file = PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml"
    net = sumolib.net.readNet(str(net_file))
    speed_limits = pd.Series({e.getID(): e.getSpeed() for e in net.getEdges()})

    ai = None
    if any(config["scenarios"][s].get("ai_dispatch") or config["scenarios"][s].get("ai_routing")
           for s in args.scenarios):
        traffic = config["traffic"]
        print(f"Forecasting street speeds with {args.model}...")
        forecast = build_forecast(net, args.model, traffic["sim_duration_s"],
                                  traffic["stats_interval_s"], args.level)
        out_dir = PROJECT_ROOT / config["paths"]["generated"] / "scenarios"
        out_dir.mkdir(parents=True, exist_ok=True)
        ai = {
            "weight_file": write_weight_file(forecast, out_dir / f"forecast_{args.level}.xml",
                                             traffic["stats_interval_s"]),
            "estimator": TravelTimeEstimator(net, forecast, traffic["stats_interval_s"]),
        }
        slow = (forecast["speed_ms"] < 5).mean()
        print(f"   {len(forecast)} forecasts, {slow:.1%} below 18 km/h")

    results = []
    for seed in args.seeds:
        print(f"Seed {seed} ({args.level}):")
        results.extend(run_seed(seed, args.level, args.scenarios, net, speed_limits, args, ai))

    results = pd.DataFrame(results)
    out_dir = PROJECT_ROOT / config["paths"]["generated"] / "scenarios"
    results.to_csv(out_dir / "results_per_seed.csv", index=False)
    table = print_comparison(results, args.scenarios)
    table.to_csv(out_dir / "comparison.csv")
    print(f"\nSaved {(out_dir / 'comparison.csv').relative_to(PROJECT_ROOT)}")
    print("Scenarios OK")


if __name__ == "__main__":
    main()
