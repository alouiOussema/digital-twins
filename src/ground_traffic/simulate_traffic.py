"""Simulate one hour of road traffic on the city network with SUMO.

Steps:
    1. Generate random car and delivery-van trips (randomTrips.py)
    2. Run SUMO on the network built by import_city_map.py
    3. Save the results: traffic_stats (per street, every 5 min) and vehicle_trips

Run it from the project root, inside the container:
    python -m src.ground_traffic.simulate_traffic                    # peak hour, S1
    python -m src.ground_traffic.simulate_traffic --level offpeak
    python -m src.ground_traffic.simulate_traffic --seed 7           # another random day
    python -m src.ground_traffic.simulate_traffic --no-db            # don't write results

Output files (ignored by Git), in generated/traffic/<level>_seed<seed>/:
    trips.xml  vtypes.xml  edgedata.xml  tripinfo.xml
"""

import argparse
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd

from src.shared.settings import PROJECT_ROOT, load_config

SUMO_TOOLS = Path(os.environ["SUMO_HOME"]) / "tools"

# Share of generated vehicles that are delivery vans (the ones S2/S3 can replace)
DEFAULT_VAN_SHARE = 0.15

VEHICLE_TYPES = """<additional>
    <vType id="car" vClass="passenger" length="4.5" maxSpeed="50" accel="2.6" decel="4.5"/>
    <vType id="delivery_van" vClass="passenger" length="6.5" maxSpeed="30" accel="1.8" decel="4.0"
           guiShape="delivery" color="1,0.6,0"/>
</additional>
"""


def generate_trips(net_file: Path, out_dir: Path, vtypes_file: Path, duration_s: int,
                   vehicle_every_s: float | list[float], van_share: float,
                   seed: int) -> list[Path]:
    """Create random trips: cars and delivery vans, one new vehicle every X seconds.

    vehicle_every_s can be a list: SUMO then splits the duration into equal
    blocks and uses one value per block (e.g. off-peak -> peak -> off-peak).
    """
    rates = vehicle_every_s if isinstance(vehicle_every_s, list) else [vehicle_every_s]
    trips_files = []
    for vtype, share in (("car", 1 - van_share), ("delivery_van", van_share)):
        if share <= 0:
            continue
        trips_file = out_dir / f"trips_{vtype}.xml"
        subprocess.run([
            sys.executable, str(SUMO_TOOLS / "randomTrips.py"),
            "--net-file", str(net_file),
            "--output-trip-file", str(trips_file),
            "--additional-files", str(vtypes_file),
            "--begin", "0",
            "--end", str(duration_s),
            # the two types together add up to one vehicle every vehicle_every_s
            "--period", *[f"{rate / share:.3f}" for rate in rates],
            "--seed", str(seed if vtype == "car" else seed + 1),
            "--prefix", f"{vtype}_",
            "--trip-attributes", f'type="{vtype}"',
            "--fringe-factor", "5",       # most trips start/end at the edge of the area
            "--min-distance", "300",      # no trips shorter than 300 m
            "--validate",                 # drop trips that have no possible route
        ], check=True, stdout=subprocess.DEVNULL)
        trips_files.append(trips_file)
    return trips_files


def run_sumo(net_file: Path, trips_files: list[Path], vtypes_file: Path, out_dir: Path,
             duration_s: int, stats_interval_s: int, seed: int,
             log_file: Path | None = None,
             extra_args: list[str] | None = None, runner=None) -> tuple[Path, Path]:
    """Run SUMO and return the paths of its two output files.

    log_file: if given, SUMO's report goes there instead of the screen.
    extra_args: more SUMO options (e.g. a weight file for AI routing in S3).
    runner: if given, runner(command, out_dir, duration_s, log) runs SUMO instead,
        to control traffic lights while it runs (src/traffic_control/city_lights.py).
    """
    edgedata_file = out_dir / "edgedata.xml"
    tripinfo_file = out_dir / "tripinfo.xml"
    detectors_file = out_dir / "detectors.xml"
    # Ask SUMO to summarize every street over each interval
    detectors_file.write_text(
        f'<additional>\n'
        f'    <edgeData id="stats" period="{stats_interval_s}" file="{edgedata_file.name}" '
        f'excludeEmpty="true"/>\n'
        f'</additional>\n',
        encoding="utf-8",
    )
    log = open(log_file, "w") if log_file else None
    if not log:
        print(f"Running SUMO for {duration_s} simulated seconds...")
    cmd = [
        "sumo",
        "--net-file", str(net_file),
        "--route-files", ",".join(str(f) for f in trips_files),
        "--additional-files", f"{vtypes_file},{detectors_file}",
        "--tripinfo-output", str(tripinfo_file),
        "--begin", "0",
        "--end", str(duration_s),
        "--seed", str(seed),
        "--time-to-teleport", "300",   # unblock vehicles stuck for 5 minutes
        "--ignore-route-errors",
        "--no-step-log",
        "--no-warnings",
        "--duration-log.statistics",
        *(extra_args or []),
    ]
    if runner is not None:
        runner(cmd, out_dir, duration_s, log)
    else:
        subprocess.run(cmd, check=True, stdout=log, stderr=subprocess.STDOUT if log else None)
    if log:
        log.close()
    return edgedata_file, tripinfo_file


def read_traffic_stats(edgedata_file: Path) -> pd.DataFrame:
    """Read SUMO's per-street summaries, in the format of traffic_stats."""
    rows = []
    for interval in ET.parse(edgedata_file).getroot().iter("interval"):
        start, end = int(float(interval.get("begin"))), int(float(interval.get("end")))
        for edge in interval.iter("edge"):
            if edge.get("id").startswith(":"):   # internal junction lanes
                continue
            speed = edge.get("speed")
            rows.append({
                "segment_id": edge.get("id"),
                "interval_start_s": start,
                "interval_end_s": end,
                "vehicle_count": int(float(edge.get("entered", 0))),
                "mean_speed_ms": float(speed) if speed is not None else None,
                "occupancy_pct": min(100.0, float(edge.get("occupancy", 0))),
                "waiting_time_s": float(edge.get("waitingTime", 0)),
            })
    return pd.DataFrame(rows)


def read_vehicle_trips(tripinfo_file: Path) -> pd.DataFrame:
    """Read the finished trips, in the format of vehicle_trips."""
    rows = []
    for trip in ET.parse(tripinfo_file).getroot().iter("tripinfo"):
        rows.append({
            "vehicle_id": trip.get("id"),
            "vehicle_type": trip.get("vType"),
            "depart_s": float(trip.get("depart")),
            "arrival_s": float(trip.get("arrival")),
            "duration_s": float(trip.get("duration")),
            "route_length_m": float(trip.get("routeLength")),
            "waiting_time_s": float(trip.get("waitingTime")),
        })
    return pd.DataFrame(rows)


def print_summary(stats: pd.DataFrame, trips: pd.DataFrame) -> None:
    print("Results:")
    print(f"   {len(trips)} finished trips "
          f"({(trips['vehicle_type'] == 'delivery_van').sum()} delivery vans)")
    print(f"   mean trip time: {trips['duration_s'].mean():.0f} s, "
          f"mean waiting time: {trips['waiting_time_s'].mean():.0f} s")
    speed_kmh = stats["mean_speed_ms"].mean() * 3.6
    print(f"   {len(stats)} traffic_stats rows, mean street speed: {speed_kmh:.1f} km/h")


def save_results(scenario: str, level: str, seed: int, stats: pd.DataFrame,
                 trips: pd.DataFrame) -> int:
    from src.shared.database import finish_run, start_run, write_table

    run_id = start_run(scenario, config=load_config(),
                       notes=f"ground traffic, level={level}, seed={seed}")
    try:
        write_table(stats.assign(run_id=run_id), "traffic_stats")
        write_table(trips.assign(run_id=run_id), "vehicle_trips")
        finish_run(run_id, "completed")
    except Exception:
        finish_run(run_id, "failed")
        raise
    return run_id


def main() -> None:
    config = load_config()
    traffic = config["traffic"]

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--level", choices=list(traffic["vehicle_every_s"]), default="peak",
                        help="traffic level from config.yaml (default: peak)")
    parser.add_argument("--scenario", default="S1_ground_only",
                        help="scenario name saved with the run (default: S1_ground_only)")
    parser.add_argument("--seed", type=int, default=traffic["random_seed"],
                        help="random seed: change it to simulate a different day")
    parser.add_argument("--van-share", type=float,
                        default=traffic.get("delivery_van_share", DEFAULT_VAN_SHARE),
                        help="share of vehicles that are delivery vans (default: 0.15)")
    parser.add_argument("--no-db", action="store_true",
                        help="run the simulation without writing to the database")
    args = parser.parse_args()

    net_file = PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml"
    if not net_file.exists():
        raise FileNotFoundError(
            f"{net_file} not found: run python -m src.ground_traffic.import_city_map first"
        )
    out_dir = PROJECT_ROOT / config["paths"]["generated"] / "traffic" / f"{args.level}_seed{args.seed}"
    out_dir.mkdir(parents=True, exist_ok=True)
    vtypes_file = out_dir / "vtypes.xml"
    vtypes_file.write_text(VEHICLE_TYPES, encoding="utf-8")

    duration_s = traffic["sim_duration_s"]
    every_s = traffic["vehicle_every_s"][args.level]
    print(f"Generating {args.level} traffic: one vehicle every {every_s} s, "
          f"{args.van_share:.0%} delivery vans, seed {args.seed}...")
    trips_files = generate_trips(net_file, out_dir, vtypes_file, duration_s,
                                 every_s, args.van_share, args.seed)

    edgedata_file, tripinfo_file = run_sumo(net_file, trips_files, vtypes_file, out_dir,
                                            duration_s, traffic["stats_interval_s"], args.seed)

    stats = read_traffic_stats(edgedata_file)
    trips = read_vehicle_trips(tripinfo_file)
    print_summary(stats, trips)

    if args.no_db:
        print("Skipping the database (--no-db)")
    else:
        print("Saving results to the database...")
        run_id = save_results(args.scenario, args.level, args.seed, stats, trips)
        print(f"   run_id {run_id}: {len(stats)} traffic_stats rows, "
              f"{len(trips)} vehicle_trips rows")

    print("Traffic simulation OK")


if __name__ == "__main__":
    main()
