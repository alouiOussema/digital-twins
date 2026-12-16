"""Tune the LSTM / GRU settings, one change at a time.

Starts from the default settings, then changes ONE setting per try (learning
rate, layer size, number of layers, dropout, weight decay, history length), so
the effect of each is visible on its own. Every try is judged on the
VALIDATION day only: the test days stay unseen until the final model is
trained with train_sequence_models.py.

Run it from the project root, inside the container (after collect_sequences):
    python -m src.congestion_prediction.tune_sequence_model                 # GRU
    python -m src.congestion_prediction.tune_sequence_model --cell lstm --epochs 6
    python -m src.congestion_prediction.tune_sequence_model --no-neighbours  # v1 inputs

Output (ignored by Git): generated/ml/sequence/tuning_<cell>_<v1|v2>.csv
Then train the final model with the best settings, for example:
    python -m src.congestion_prediction.train_sequence_models --models gru \\
        --lr 1e-3 --hidden 128 --tag v3
"""

import argparse
import time

import pandas as pd

from src.congestion_prediction.collect_sequences import sequences_dir
from src.congestion_prediction.sequence_models import build_arrays, n_features, read_streets
from src.congestion_prediction.train_sequence_models import train_network
from src.shared.settings import PROJECT_ROOT, load_config

DEFAULTS = {"lr": 2e-3, "hidden": 64, "layers": 2, "dropout": 0.1, "weight_decay": 0.0,
            "history": 15}

# one setting changed per try
TRIES = [
    {},                              # the defaults (= v2)
    {"lr": 1e-3},
    {"lr": 5e-4},
    {"hidden": 128},
    {"hidden": 32},
    {"layers": 1},
    {"layers": 3},
    {"dropout": 0.3},
    {"weight_decay": 1e-4},
    {"history": 30},
]


def main() -> None:
    config = load_config()
    fc = config["forecasting"]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cell", choices=["lstm", "gru"], default="gru")
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--steps", type=int, default=300)
    parser.add_argument("--batch", type=int, default=1024)
    parser.add_argument("--no-neighbours", action="store_true",
                        help="tune the version without neighbour streets (v1)")
    args = parser.parse_args()
    neighbours = not args.no_neighbours
    version = "v2" if neighbours else "v1"

    files = sorted(sequences_dir().glob("seed*.csv.gz"),
                   key=lambda f: int(f.name[4:].split(".")[0]))
    n_test = min(fc["test_seeds"], len(files) // 4)
    print(f"Loading {len(files)} simulated days "
          f"({'with' if neighbours else 'without'} neighbour streets)...")
    streets = read_streets(PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml")
    arrays = build_arrays([pd.read_csv(f) for f in files], streets,
                          fc["sim_duration_s"], fc["interval_s"], neighbours=neighbours)
    arrays["n_features"] = n_features(neighbours)
    days = list(range(len(files)))
    val_day, train_days = days[-n_test - 1], days[:-n_test - 1]
    horizons = list(fc["horizons_steps"])
    print(f"   {len(train_days)} training days, validation day = seed index {val_day}; "
          f"test days not used here")

    out_file = PROJECT_ROOT / config["paths"]["generated"] / "ml" / "sequence" / \
        f"tuning_{args.cell}_{version}.csv"
    rows = []
    for i, change in enumerate(TRIES, start=1):
        settings = {**DEFAULTS, **change}
        label = ", ".join(f"{k}={v}" for k, v in change.items()) or "defaults"
        print(f"\n[{i}/{len(TRIES)}] {args.cell.upper()} {label}")
        hp = {"epochs": args.epochs, "steps": args.steps, "batch": args.batch,
              **{k: settings[k] for k in ("lr", "hidden", "layers", "dropout",
                                          "weight_decay")}}
        start = time.time()
        _, curve = train_network(args.cell, arrays, train_days, val_day,
                                 settings["history"], horizons, hp, f"{args.cell}_{label}")
        best = min(curve, key=lambda c: c["val_MAE_ms"])
        rows.append({"try": label, **settings, "best_val_MAE_ms": best["val_MAE_ms"],
                     "best_epoch": best["epoch"], "minutes": (time.time() - start) / 60})
        pd.DataFrame(rows).to_csv(out_file, index=False)   # saved after every try

    table = pd.DataFrame(rows).sort_values("best_val_MAE_ms")
    base = table.loc[table["try"] == "defaults", "best_val_MAE_ms"].iloc[0]
    table["vs_defaults"] = (table["best_val_MAE_ms"] / base - 1).map(lambda v: f"{v:+.1%}")
    print("\nValidation error (m/s, all horizons together), best first:")
    print(table[["try", "best_val_MAE_ms", "vs_defaults", "best_epoch", "minutes"]]
          .round(3).to_string(index=False))
    print(f"\nSaved {out_file.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
