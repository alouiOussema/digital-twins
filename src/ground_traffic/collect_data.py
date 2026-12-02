"""Collect training data: run the traffic simulation many times.

Each run uses a different random seed (a "different day") at each traffic level.
Runs already in the database are skipped, so you can stop and restart safely.

Run it from the project root, inside the container:
    python -m src.ground_traffic.collect_data                    # 10 seeds x peak/offpeak
    python -m src.ground_traffic.collect_data --seeds 5          # fewer runs
    python -m src.ground_traffic.collect_data --levels peak      # one level only
"""

import argparse
import subprocess
import sys
import time

from src.shared.database import read_query
from src.shared.settings import load_config


def completed_runs() -> set[str]:
    """Notes of the ground-traffic runs already completed (e.g. 'level=peak, seed=3')."""
    df = read_query(
        "SELECT notes FROM runs WHERE status = 'completed' AND notes LIKE 'ground traffic,%'"
    )
    return {note.removeprefix("ground traffic, ") for note in df["notes"]}


def main() -> None:
    levels_available = list(load_config()["traffic"]["vehicle_every_s"])

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, default=10,
                        help="number of different days per level (default: 10)")
    parser.add_argument("--first-seed", type=int, default=1,
                        help="first seed to use (default: 1)")
    parser.add_argument("--levels", nargs="+", choices=levels_available,
                        default=levels_available, help="traffic levels to simulate")
    args = parser.parse_args()

    done = completed_runs()
    plan = [(level, seed)
            for seed in range(args.first_seed, args.first_seed + args.seeds)
            for level in args.levels]
    todo = [(level, seed) for level, seed in plan if f"level={level}, seed={seed}" not in done]
    print(f"{len(plan)} runs planned, {len(plan) - len(todo)} already in the database, "
          f"{len(todo)} to do")

    failed = []
    for i, (level, seed) in enumerate(todo, start=1):
        start = time.time()
        print(f"[{i}/{len(todo)}] level={level}, seed={seed} ...", end=" ", flush=True)
        result = subprocess.run(
            [sys.executable, "-m", "src.ground_traffic.simulate_traffic",
             "--level", level, "--seed", str(seed)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print("FAILED")
            print(result.stderr[-1500:])
            failed.append((level, seed))
            continue
        # Show only the short summary of each run
        summary = [line.strip() for line in result.stdout.splitlines()
                   if "mean trip time" in line or line.strip().startswith("run_id")]
        print(f"done in {time.time() - start:.0f} s | " + " | ".join(summary))

    print(f"Finished: {len(todo) - len(failed)} runs OK, {len(failed)} failed")
    if failed:
        print("Failed runs (run the command again to retry them):", failed)


if __name__ == "__main__":
    main()
