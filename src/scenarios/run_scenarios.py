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
    S4_no_attack, S4_attacked, S4_defended
                      S3 with the AI traffic light, under cyber-attack or not, with
                      the detectors on or not (see src/security/scenario.py). They
                      also fill the attacks and alerts tables.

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
    python -m src.scenarios.run_scenarios --lights ai      # AI traffic light switched on

--lights chooses how the traffic lights run (src/traffic_control/city_lights.py):
fixed (default: the map's plans), ai (the AI runs the busiest junction) or mixed
(AI there, sensor-based lights everywhere else). Runs with ai or mixed are never
written to the database, so the official results stay those of today's lights;
they go to <scenario>_lights-<mode>/ and comparison_lights-<mode>.csv.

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
from src.security import scenario as security
from src.traffic_control.city_lights import LIGHT_MODES, LightRunner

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
    **security.SECURITY_INDICATORS,
}


def count_trips(trips_files: list[Path]) -> int:
    return sum(sum(1 for _ in ET.parse(f).getroot().iter("trip")) for f in trips_files)


def compute_indicators(stats: pd.DataFrame, trips: pd.DataFrame, drones: pd.DataFrame,
                       speed_limits: pd.Series, vans_in_traffic: int,
                       van_extra_s: dict | None = None) -> dict:
    """The numbers that compare the scenarios (one value per indicator).

    van_extra_s: seconds to add to some van deliveries (vehicle_id -> s): a parcel
    a drone failed to deliver (S4) waited that long before its van left.
    """
    limits = stats["segment_id"].map(speed_limits)
    congested = (stats["mean_speed_ms"] < CONGESTION_RATIO * limits).mean()
    cars = trips[trips["vehicle_type"] == "car"]
    vans = trips[trips["vehicle_type"] == "delivery_van"]

    van_times = vans["duration_s"]
    if van_extra_s:
        van_times = van_times + vans["vehicle_id"].map(van_extra_s).fillna(0)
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
             indicators: dict, attacks: list[dict] | None = None,
             alerts: list[dict] | None = None) -> int:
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
        if attacks:
            write_table(pd.DataFrame(attacks).assign(run_id=run_id), "attacks")
        if alerts:
            write_table(pd.DataFrame(alerts).assign(run_id=run_id)
                        .reindex(columns=["run_id", "t_s", "detector", "target", "attack_id",
                                          "lat", "lon", "message"]), "alerts")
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
             ai: dict | None = None, light_runner=None) -> list[dict]:
    config = load_config()
    traffic = config["traffic"]
    net_file = PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml"
    base_dir = scenarios_dir(config) / f"{level}_seed{seed}"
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
        lights = getattr(args, "lights", "fixed")
        out_dir = base_dir / (scenario if lights == "fixed" else f"{scenario}_lights-{lights}")
        out_dir.mkdir(exist_ok=True)
        drones = positions = pd.DataFrame()
        trips_files = [car_file, van_file]
        scenario_cfg = config["scenarios"][scenario]
        extra_args = []
        # S4: its own forecast (attacked and/or checked), lights, attacks and alerts
        v = security.variant(scenario_cfg)
        scenario_ai = ai["variants"][v] if v else ai
        runner = light_runner
        if scenario_cfg.get("ai_lights"):
            runner = LightRunner("ai", config, attacked=bool(scenario_cfg.get("attacks")),
                                 defended=bool(scenario_cfg.get("defence")), seed=seed)
        db_missions, redeliver, alerts, extra = None, {}, [], {}

        if scenario_cfg.get("drones"):
            world = load_world(config)
            settings = dispatch_settings(config["drones"])
            if scenario_cfg.get("ai_dispatch"):
                # S3a, S3: the optimizer decides, using van times forecast by the AI model
                deliveries = van_deliveries_with_estimates(van_file, net, seed, settings,
                                                           scenario_ai["estimator"])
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
            if v:
                db_missions, drones, redeliver, alerts, extra = security.drone_attacks(
                    drones, positions, config, seed, defended=bool(scenario_cfg.get("defence")),
                    attacks_on=bool(scenario_cfg.get("attacks")))
                requested = dict(zip(db_missions["vehicle_id"], db_missions["request_s"])) if len(db_missions) else {}
                security.redeliver_vans(van_file, remaining_file, removed, redeliver, requested)
                if redeliver:
                    print(f"   {scenario}: {len(redeliver)} drone deliveries failed, back to vans")
            else:
                write_remaining_vans(van_file, remaining_file, removed)
            trips_files = [car_file, remaining_file]

        if scenario_cfg.get("ai_routing"):
            # vehicles choose their route with the travel times forecast by the AI model.
            # SUMO only uses loaded weights through its rerouting device: without it the
            # weight file is read but every route stays the same (checked: 0 of 2,000
            # routes changed). Each vehicle plans its route once, when it leaves, with
            # the forecast only (adaptation-steps 0: no live traffic information).
            extra_args = ["--weight-files", str(scenario_ai["weight_file"]),
                          "--weight-attribute", "traveltime",
                          "--device.rerouting.probability", "1",
                          "--device.rerouting.period", "0",
                          "--device.rerouting.adaptation-steps", "0"]

        print(f"   {scenario}: running SUMO...", end=" ", flush=True)
        # SUMO's own report is long: keep it in a file instead of the screen
        edgedata, tripinfo = run_sumo(net_file, trips_files, vtypes_file, out_dir,
                                      traffic["sim_duration_s"], traffic["stats_interval_s"],
                                      seed, log_file=out_dir / "sumo_log.txt",
                                      extra_args=extra_args, runner=runner)
        stats = read_traffic_stats(edgedata)
        trips = read_vehicle_trips(tripinfo)
        vans_in_traffic = count_trips([trips_files[1]])
        indicators = compute_indicators(stats, trips, drones, speed_limits, vans_in_traffic,
                                        van_extra_s=redeliver)
        if v:
            alerts = alerts + scenario_ai["info"]["alerts"] + (runner.alerts if runner else [])
            indicators.update(extra)
            indicators.update(scenario_ai["info"]["indicators"])
            if runner is not None:
                indicators.update(runner.indicators)
            indicators["alerts_raised"] = len(alerts)
        print(f"mean trip {indicators['mean_travel_time_s']:.0f} s, "
              f"{indicators['deliveries_by_drone']} drone deliveries")

        if not args.no_db:
            run_id = save_run(scenario, level, seed, stats, trips,
                              db_missions if db_missions is not None else drones, positions, indicators,
                              attacks=security.attack_rows(config) if scenario_cfg.get("attacks") else None,
                              alerts=alerts if v else None)
            print(f"      saved as run_id {run_id}")
        results.append({"scenario": scenario, "seed": seed, **indicators})
    return results


def scenarios_dir(config: dict) -> Path:
    """Where runs are written: generated/scenarios, unless paths.scenarios says
    otherwise (a layout simulation from the dashboard writes into its own folder)."""
    folder = config["paths"].get("scenarios") or Path(config["paths"]["generated"]) / "scenarios"
    return PROJECT_ROOT / folder


def print_comparison(results: pd.DataFrame, scenarios: list[str]) -> pd.DataFrame:
    columns = [c for c in INDICATORS if c in results]   # S4 adds security indicators
    table = results.groupby("scenario")[columns].mean().T[scenarios]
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
    parser.add_argument("--lights", default="fixed", choices=LIGHT_MODES,
                        help="how the traffic lights run (default: fixed plans)")
    args = parser.parse_args()
    light_runner = None
    if args.lights != "fixed":
        args.no_db = True   # the database keeps the official runs, with today's lights
        light_runner = LightRunner(args.lights, config)
        print(f"Traffic lights: {args.lights} (AI version {light_runner.version})")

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
        out_dir = scenarios_dir(config)
        out_dir.mkdir(parents=True, exist_ok=True)
        ai = {
            "weight_file": write_weight_file(forecast, out_dir / f"forecast_{args.level}.xml",
                                             traffic["stats_interval_s"]),
            "estimator": TravelTimeEstimator(net, forecast, traffic["stats_interval_s"]),
            "variants": {},
        }
        if any(security.variant(config["scenarios"][s]) for s in args.scenarios):
            # S4: the same forecast, from attacked and/or checked street readings
            from src.congestion_prediction.prepare_data import dataset_path

            variants = security.traffic_variants(config, net, pd.read_csv(dataset_path()), args.level)
            for name, v in variants.items():
                f = build_forecast(net, args.model, traffic["sim_duration_s"],
                                   traffic["stats_interval_s"], args.level, tamper=v["tamper"])
                ai["variants"][name] = {
                    "weight_file": write_weight_file(f, out_dir / f"forecast_{args.level}_{name}.xml",
                                                     traffic["stats_interval_s"]),
                    "estimator": TravelTimeEstimator(net, f, traffic["stats_interval_s"]),
                    "info": v["info"]}
                print(f"   forecast {name}: {len(v['info']['alerts'])} streets flagged")
        slow = (forecast["speed_ms"] < 5).mean()
        print(f"   {len(forecast)} forecasts, {slow:.1%} below 18 km/h")

    results = []
    for seed in args.seeds:
        print(f"Seed {seed} ({args.level}):")
        results.extend(run_seed(seed, args.level, args.scenarios, net, speed_limits, args, ai,
                                light_runner))

    results = pd.DataFrame(results)
    out_dir = scenarios_dir(config)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = "" if args.lights == "fixed" else f"_lights-{args.lights}"
    if all(security.variant(config["scenarios"][s]) for s in args.scenarios):
        suffix += "_security"   # S4 alone: keep the official comparison of S1-S3
    results.to_csv(out_dir / f"results_per_seed{suffix}.csv", index=False)
    table = print_comparison(results, args.scenarios)
    table.to_csv(out_dir / f"comparison{suffix}.csv")
    print(f"\nSaved {out_dir / f'comparison{suffix}.csv'}")
    print("Scenarios OK")


if __name__ == "__main__":
    main()
