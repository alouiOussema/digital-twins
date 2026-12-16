"""Collect time-series training data for the LSTM / GRU models.

Each run simulates 3 hours on the city network with traffic rising from
off-peak to peak and back (forecasting section of config.yaml), and SUMO
summarizes every street every minute. One run = one simulated day = one file.

The data stays on disk, not in the database: about 100,000 rows per day is
too much for the shared Neon database (0.5 GB). Days already collected are
skipped, so you can stop and restart safely.

Run it from the project root, inside the container:
    python -m src.congestion_prediction.collect_sequences              # all seeds
    python -m src.congestion_prediction.collect_sequences --seeds 4    # quicker test
    python -m src.congestion_prediction.collect_sequences --workers 2  # fewer CPUs

Output (ignored by Git): generated/ml/sequences/seed<N>.csv.gz
"""

import argparse
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from src.ground_traffic.simulate_traffic import (
    DEFAULT_VAN_SHARE, VEHICLE_TYPES, generate_trips, read_traffic_stats, read_vehicle_trips,
    run_sumo,
)
from src.shared.settings import PROJECT_ROOT, load_config

COLUMNS = ["segment_id", "interval_start_s", "vehicle_count", "mean_speed_ms",
           "occupancy_pct", "waiting_time_s"]


def sequences_dir() -> Path:
    return PROJECT_ROOT / load_config()["paths"]["generated"] / "ml" / "sequences"


def simulate_day(seed: int) -> dict:
    """Run one 3-hour simulation and save its per-minute street statistics."""
    config = load_config()
    fc = config["forecasting"]
    net_file = PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml"
    work_dir = PROJECT_ROOT / config["paths"]["generated"] / "ml" / "sumo_runs" / f"seed{seed}"
    work_dir.mkdir(parents=True, exist_ok=True)
    vtypes_file = work_dir / "vtypes.xml"
    vtypes_file.write_text(VEHICLE_TYPES, encoding="utf-8")

    start = time.time()
    van_share = config["traffic"].get("delivery_van_share", DEFAULT_VAN_SHARE)
    trips_files = generate_trips(net_file, work_dir, vtypes_file, fc["sim_duration_s"],
                                 list(fc["vehicle_every_s_profile"]), van_share, seed)
    edgedata, tripinfo = run_sumo(net_file, trips_files, vtypes_file, work_dir,
                                  fc["sim_duration_s"], fc["interval_s"], seed,
                                  log_file=work_dir / "sumo_log.txt")
    stats = read_traffic_stats(edgedata)
    trips = read_vehicle_trips(tripinfo)

    out_file = sequences_dir() / f"seed{seed}.csv.gz"
    stats[COLUMNS].to_csv(out_file, index=False)
    shutil.rmtree(work_dir)   # SUMO's raw XML files are large and no longer needed
    return {"seed": seed, "rows": len(stats), "trips": len(trips),
            "mean_trip_s": trips["duration_s"].mean(), "seconds": time.time() - start}


def main() -> None:
    fc = load_config()["forecasting"]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, default=fc["seeds"],
                        help=f"number of simulated days (default: {fc['seeds']})")
    parser.add_argument("--first-seed", type=int, default=1)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 3),
                        help="simulations run at the same time (default: a third of the CPUs)")
    args = parser.parse_args()

    net_file = PROJECT_ROOT / load_config()["paths"]["city_map"] / "city.net.xml"
    if not net_file.exists():
        raise FileNotFoundError(f"{net_file} not found: run import_city_map first")
    sequences_dir().mkdir(parents=True, exist_ok=True)

    seeds = range(args.first_seed, args.first_seed + args.seeds)
    todo = [s for s in seeds if not (sequences_dir() / f"seed{s}.csv.gz").exists()]
    print(f"{len(seeds)} days planned, {len(seeds) - len(todo)} already collected, "
          f"{len(todo)} to do, {args.workers} at a time")
    print(f"Each day: {fc['sim_duration_s'] // 3600} h, one value per street every "
          f"{fc['interval_s']} s, traffic profile {fc['vehicle_every_s_profile']}")

    failed = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(simulate_day, seed): seed for seed in todo}
        for i, future in enumerate(as_completed(futures), start=1):
            seed = futures[future]
            try:
                r = future.result()
                print(f"[{i}/{len(todo)}] seed {seed}: {r['rows']} rows, {r['trips']} trips, "
                      f"mean trip {r['mean_trip_s']:.0f} s ({r['seconds']:.0f} s)")
            except Exception as error:  # one failed day must not stop the others
                print(f"[{i}/{len(todo)}] seed {seed}: FAILED ({error})")
                failed.append(seed)

    print(f"Finished: {len(todo) - len(failed)} days OK, {len(failed)} failed")
    if failed:
        print("Failed seeds (run the command again to retry them):", failed)


if __name__ == "__main__":
    main()
