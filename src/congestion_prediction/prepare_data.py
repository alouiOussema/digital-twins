"""Prepare the training data for congestion prediction.

Reads traffic_stats from the database and builds one example per street and
per 5-minute interval: what the street looks like now -> its speed 5 minutes later.

Run it from the project root, inside the container:
    python -m src.congestion_prediction.prepare_data

Output (ignored by Git): generated/ml/dataset.csv.gz
"""

import re

import numpy as np
import pandas as pd

from src.shared.settings import PROJECT_ROOT, load_config

# Columns given to the model, and the value it must predict
FEATURES = [
    "speed_ms",          # mean speed during the current interval
    "speed_ratio",       # speed / speed limit (1 = free flow, near 0 = jam)
    "prev_speed_ms",     # mean speed during the previous interval
    "vehicle_count",
    "occupancy_pct",
    "waiting_time_s",
    "interval_start_s",  # time within the simulated hour
    "is_peak",           # 1 = peak hour, 0 = off-peak
    "length_m",
    "speed_limit_ms",
    "lanes",
]
TARGET = "next_speed_ms"

NOTES_PATTERN = re.compile(r"level=(\w+), seed=(\d+)")


def dataset_path():
    return PROJECT_ROOT / load_config()["paths"]["generated"] / "ml" / "dataset.csv.gz"


def load_runs() -> pd.DataFrame:
    """Ground-traffic runs usable for training.

    A run is kept only if it used the traffic rates currently in config.yaml,
    so old runs made before tuning (e.g. peak = 1.0 s) are left out.
    """
    from src.shared.database import read_query

    current_rates = load_config()["traffic"]["vehicle_every_s"]
    runs = read_query(
        "SELECT run_id, notes, config_snapshot FROM runs "
        "WHERE status = 'completed' AND notes LIKE 'ground traffic,%' ORDER BY run_id"
    )
    rows = []
    for run in runs.itertuples():
        match = NOTES_PATTERN.search(run.notes)
        if not match:
            continue
        level, seed = match.group(1), int(match.group(2))
        used_rate = (run.config_snapshot or {}).get("traffic", {}) \
                                               .get("vehicle_every_s", {}).get(level)
        if used_rate != current_rates.get(level):
            print(f"   skipping run {run.run_id}: {level} rate {used_rate} "
                  f"(current: {current_rates.get(level)})")
            continue
        rows.append({"run_id": run.run_id, "level": level, "seed": seed})
    return pd.DataFrame(rows)


def load_traffic(run_ids: list[int]) -> pd.DataFrame:
    from src.shared.database import read_query

    return read_query(
        "SELECT run_id, segment_id, interval_start_s, vehicle_count, mean_speed_ms, "
        "occupancy_pct, waiting_time_s FROM traffic_stats WHERE run_id = ANY(:ids)",
        {"ids": [int(i) for i in run_ids]},
    )


def load_segments() -> pd.DataFrame:
    from src.shared.database import read_query

    return read_query("SELECT segment_id, length_m, speed_limit_ms, lanes FROM road_segments")


def build_dataset(traffic: pd.DataFrame, runs: pd.DataFrame, segments: pd.DataFrame,
                  duration_s: int, interval_s: int) -> pd.DataFrame:
    """Turn raw traffic_stats rows into training examples.

    SUMO writes nothing for a street with no vehicles in an interval, so we
    rebuild the full grid (every run x street x interval) and treat missing
    intervals as an empty street: no vehicles, driving at the speed limit.
    """
    used_segments = traffic["segment_id"].unique()
    intervals = np.arange(0, duration_s, interval_s)
    grid = pd.MultiIndex.from_product(
        [runs["run_id"], used_segments, intervals],
        names=["run_id", "segment_id", "interval_start_s"],
    ).to_frame(index=False)

    df = (grid
          .merge(traffic, on=["run_id", "segment_id", "interval_start_s"], how="left")
          .merge(segments, on="segment_id", how="left")
          .merge(runs, on="run_id", how="left"))
    df = df.dropna(subset=["speed_limit_ms"])  # streets missing from road_segments

    for col in ("vehicle_count", "occupancy_pct", "waiting_time_s"):
        df[col] = df[col].fillna(0)
    df["speed_ms"] = df["mean_speed_ms"].fillna(df["speed_limit_ms"])
    df["speed_ratio"] = (df["speed_ms"] / df["speed_limit_ms"]).clip(0, 1.5)
    df["is_peak"] = (df["level"] == "peak").astype(int)
    df["lanes"] = df["lanes"].fillna(1)

    df = df.sort_values(["run_id", "segment_id", "interval_start_s"])
    by_street = df.groupby(["run_id", "segment_id"])["speed_ms"]
    df["prev_speed_ms"] = by_street.shift(1).fillna(df["speed_ms"])
    df[TARGET] = by_street.shift(-1)

    # The last interval of each run has no "next" speed to learn from
    df = df.dropna(subset=[TARGET])
    keep = ["run_id", "seed", "level", "segment_id"] + FEATURES + [TARGET]
    return df[keep].reset_index(drop=True)


def main() -> None:
    traffic_cfg = load_config()["traffic"]

    print("Loading runs...")
    runs = load_runs()
    if runs.empty:
        raise RuntimeError("No usable runs: run python -m src.ground_traffic.collect_data first")
    print(f"   {len(runs)} runs: {runs['level'].value_counts().to_dict()}, "
          f"seeds {sorted(int(s) for s in runs['seed'].unique())}")

    print("Loading traffic_stats and road_segments...")
    traffic = load_traffic(runs["run_id"].tolist())
    segments = load_segments()
    print(f"   {len(traffic)} traffic rows, {len(segments)} streets")

    print("Building the dataset...")
    df = build_dataset(traffic, runs, segments,
                       traffic_cfg["sim_duration_s"], traffic_cfg["stats_interval_s"])
    path = dataset_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    congested = (df["speed_ratio"] < 0.5).mean()
    print(f"   {len(df)} examples, {df['segment_id'].nunique()} streets, "
          f"{congested:.1%} congested (speed < 50% of the limit)")
    print(f"   saved {path.relative_to(PROJECT_ROOT)}")
    print("Data preparation OK")


if __name__ == "__main__":
    main()
