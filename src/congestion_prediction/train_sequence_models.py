"""Train and compare the sequence forecasting models (LSTM, GRU) against simpler ones.

All models see the same history (the last 15 minutes of a street) and predict
its speed 5, 10 and 15 minutes ahead. They are tested on simulated days they
never saw (the last `test_seeds` days of config.yaml):

    baseline                  "the speed stays the same"
    random_forest_seq_<tag>   RandomForestRegressor on the flattened history
    gradient_boosting_seq_<tag>  HistGradientBoostingRegressor on the flattened history
    lstm_<tag>, gru_<tag>     LSTM / GRU networks

Versions (--tag): v1 = the street's own history only; v2 (default) = plus the
upstream and downstream neighbour streets.

Run it from the project root, inside the container (after collect_sequences):
    python -m src.congestion_prediction.train_sequence_models                # v2
    python -m src.congestion_prediction.train_sequence_models --no-neighbours --tag v1
    python -m src.congestion_prediction.train_sequence_models --models gru --skip-trees \
        --lr 1e-3 --hidden 128 --tag gru_lr1e-3_h128                          # one tuning try

Output (ignored by Git), in generated/ml/sequence/:
    <cell>_<tag>.pt             trained networks (with the settings used)
    results_<tag>.csv           every metric on the test days, per model and horizon
    learning_curves_<tag>.csv   training loss and validation error per epoch
"""

import argparse
import time

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.metrics import f1_score, mean_absolute_error, mean_squared_error, r2_score

from src.congestion_prediction.collect_sequences import sequences_dir
from src.congestion_prediction.sequence_models import (
    all_windows, build_arrays, make_network, make_windows, n_features, random_windows,
    read_streets, tabular_features,
)
from src.shared.settings import PROJECT_ROOT, load_config

CONGESTION_RATIO = 0.5   # same definition as the rest of the project


# ---------------------------------------------------------------- scoring

def score(pred_ratio: np.ndarray, true_ratio: np.ndarray, limits: np.ndarray,
          peak: np.ndarray) -> dict:
    """Errors in m/s, as for the other models of the project."""
    pred, true = pred_ratio * limits, true_ratio * limits
    return {
        "MAE": mean_absolute_error(true, pred),
        "RMSE": float(np.sqrt(mean_squared_error(true, pred))),
        "R2": r2_score(true, pred),
        "MAE_peak": mean_absolute_error(true[peak], pred[peak]),
        "congestion_F1": f1_score(true_ratio < CONGESTION_RATIO, pred_ratio < CONGESTION_RATIO,
                                  zero_division=0),
    }


# ---------------------------------------------------------------- networks

def train_network(cell: str, arrays: dict, train_days: list[int], val_day: int,
                  history: int, horizons: list[int], hp: dict, name: str, seed: int = 42):
    """hp: epochs, steps, batch, lr, hidden, layers, dropout, weight_decay."""
    import torch

    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    epochs, steps, batch = hp["epochs"], hp["steps"], hp["batch"]
    model = make_network(cell, len(horizons), n_inputs=arrays["n_features"],
                         hidden=hp["hidden"], layers=hp["layers"], dropout=hp["dropout"])
    optimizer = torch.optim.AdamW(model.parameters(), lr=hp["lr"],
                                  weight_decay=hp["weight_decay"])
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)
    loss_fn = torch.nn.MSELoss()

    # a fixed validation sample from a day kept out of training: picks the best epoch
    vd, vs, vt = random_windows(arrays, [val_day], 100_000, history, horizons, rng)
    vx, vy = make_windows(arrays, vd, vs, vt, history, horizons)
    v_limits = arrays["limits"][vs][:, None]

    best, best_state, curve = np.inf, None, []
    for epoch in range(1, epochs + 1):
        start = time.time()
        model.train()
        losses = []
        for _ in range(steps):
            d, s, t = random_windows(arrays, train_days, batch, history, horizons, rng)
            x, y = make_windows(arrays, d, s, t, history, horizons)
            optimizer.zero_grad()
            loss = loss_fn(model(torch.from_numpy(x)), torch.from_numpy(y))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            losses.append(loss.item())
        scheduler.step()

        model.eval()
        with torch.no_grad():
            val_mae = float(np.abs((predict_network(model, vx) - vy) * v_limits).mean())
        curve.append({"model": name, "epoch": epoch,
                      "train_loss": float(np.mean(losses)), "val_MAE_ms": val_mae})
        marker = ""
        if val_mae < best:
            best, marker = val_mae, "  <- best"
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        print(f"   epoch {epoch:2d}: train loss {np.mean(losses):.5f}, "
              f"validation MAE {val_mae:.3f} m/s ({time.time() - start:.0f} s){marker}")

    model.load_state_dict(best_state)
    model.eval()
    return model, curve


def predict_network(model, x: np.ndarray, batch: int = 8192) -> np.ndarray:
    import torch

    model.eval()
    with torch.no_grad():
        return np.concatenate([model(torch.from_numpy(x[i:i + batch])).numpy()
                               for i in range(0, len(x), batch)])


# ---------------------------------------------------------------- main

def main() -> None:
    config = load_config()
    fc = config["forecasting"]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--epochs", type=int, default=15)
    parser.add_argument("--steps", type=int, default=300, help="batches per epoch")
    parser.add_argument("--batch", type=int, default=1024)
    parser.add_argument("--tabular-samples", type=int, default=300_000,
                        help="training windows for random forest / gradient boosting")
    parser.add_argument("--models", nargs="+", default=["lstm", "gru"],
                        choices=["lstm", "gru"], help="networks to train")
    parser.add_argument("--no-neighbours", action="store_true",
                        help="use only the street's own history (version v1)")
    parser.add_argument("--skip-trees", action="store_true",
                        help="don't train random forest / gradient boosting (tuning runs)")
    parser.add_argument("--tag", help="name of this version (default: v2, or v1 without neighbours)")
    # network settings (the defaults are the ones of v1)
    parser.add_argument("--lr", type=float, default=2e-3, help="learning rate")
    parser.add_argument("--hidden", type=int, default=64, help="size of each layer")
    parser.add_argument("--layers", type=int, default=2)
    parser.add_argument("--dropout", type=float, default=0.1)
    parser.add_argument("--weight-decay", type=float, default=0.0)
    args = parser.parse_args()
    neighbours = not args.no_neighbours
    tag = args.tag or ("v2" if neighbours else "v1")
    hp = {k: getattr(args, k) for k in
          ("epochs", "steps", "batch", "lr", "hidden", "layers", "dropout", "weight_decay")}

    history, horizons = fc["history_steps"], list(fc["horizons_steps"])
    files = sorted(sequences_dir().glob("seed*.csv.gz"),
                   key=lambda f: int(f.name[4:].split(".")[0]))
    if len(files) < 3:
        raise FileNotFoundError("Not enough days: run collect_sequences first")
    n_test = min(fc["test_seeds"], len(files) // 4)
    seeds = [int(f.name[4:].split(".")[0]) for f in files]

    print(f"Loading {len(files)} simulated days...")
    streets = read_streets(PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml")
    arrays = build_arrays([pd.read_csv(f) for f in files], streets,
                          fc["sim_duration_s"], fc["interval_s"], neighbours=neighbours)
    arrays["n_features"] = n_features(neighbours)
    days = list(range(len(files)))
    test_days, val_day = days[-n_test:], days[-n_test - 1]
    train_days = days[:-n_test - 1]
    n_streets, n_steps = arrays["dynamic"].shape[1:3]
    print(f"   {n_streets} streets x {n_steps} minutes per day")
    print(f"   train: seeds {[seeds[d] for d in train_days]}")
    print(f"   validation: seed {seeds[val_day]} | test: seeds {[seeds[d] for d in test_days]}")
    print(f"   input: last {history} min, {arrays['n_features']} features "
          f"({'with' if neighbours else 'without'} neighbour streets) | "
          f"predict: +{', +'.join(map(str, horizons))} min | version {tag}")

    # every window of the test days, the same for every model
    td, ts, tt = all_windows(arrays, test_days, history, horizons)
    test_x, test_y = make_windows(arrays, td, ts, tt, history, horizons)
    limits = arrays["limits"][ts]
    peak = (tt >= n_steps // 3) & (tt < 2 * n_steps // 3)   # the middle hour
    print(f"   {len(test_x):,} test windows")

    out_dir = PROJECT_ROOT / config["paths"]["generated"] / "ml" / "sequence"
    out_dir.mkdir(parents=True, exist_ok=True)
    predictions = {"baseline": np.repeat(test_x[:, -1, 0:1], len(horizons), axis=1)}

    # Tree models: one per horizon, on the flattened history
    rng = np.random.default_rng(0)
    d, s, t = random_windows(arrays, train_days, args.tabular_samples, history, horizons, rng)
    x, y = make_windows(arrays, d, s, t, history, horizons)
    train_tab, test_tab = tabular_features(x), tabular_features(test_x)
    trees = {} if args.skip_trees else {
        f"random_forest_seq_{tag}": lambda: RandomForestRegressor(
            n_estimators=100, max_depth=18, min_samples_leaf=3, n_jobs=-1, random_state=42),
        f"gradient_boosting_seq_{tag}": lambda: HistGradientBoostingRegressor(
            max_iter=300, learning_rate=0.1, random_state=42),
    }
    for name, make in trees.items():
        start = time.time()
        print(f"Training {name} ({len(horizons)} horizons)...", end=" ", flush=True)
        predictions[name] = np.column_stack([
            make().fit(train_tab, y[:, h]).predict(test_tab) for h in range(len(horizons))])
        print(f"done in {time.time() - start:.0f} s")

    # Networks
    import torch
    curves = []
    for cell in args.models:
        name = f"{cell}_{tag}"
        print(f"Training {name}: {hp}")
        start = time.time()
        model, curve = train_network(cell, arrays, train_days, val_day, history, horizons,
                                     hp, name)
        torch.save({"state_dict": model.state_dict(), "cell": cell, "history": history,
                    "horizons": horizons, "neighbours": neighbours, "hp": hp,
                    "n_inputs": arrays["n_features"], "segment_ids": arrays["segment_ids"],
                    "best_val_MAE_ms": min(c["val_MAE_ms"] for c in curve)},
                   out_dir / f"{name}.pt")
        print(f"   done in {time.time() - start:.0f} s")
        predictions[name] = predict_network(model, test_x)
        curves.extend(curve)

    # Scores on the test days
    rows = []
    for name, pred in predictions.items():
        for h, minutes in enumerate(horizons):
            rows.append({"model_name": name, "horizon_min": minutes,
                         **score(np.clip(pred[:, h], 0, 1.5), test_y[:, h], limits, peak)})
    results = pd.DataFrame(rows)
    results.to_csv(out_dir / f"results_{tag}.csv", index=False)
    pd.DataFrame(curves).to_csv(out_dir / f"learning_curves_{tag}.csv", index=False)

    print("\nResults on the test days (errors in m/s):")
    for minutes in horizons:
        part = results[results["horizon_min"] == minutes].set_index("model_name")
        part = part.drop(columns="horizon_min").sort_values("MAE")
        base = part.loc["baseline", "MAE"]
        part["vs_baseline"] = (part["MAE"] / base - 1).map(lambda v: f"{v:+.1%}")
        print(f"\n+{minutes} min:")
        print(part.round(3).to_string())
    print(f"\nSaved models and results in {out_dir.relative_to(PROJECT_ROOT)}")
    print("Sequence training OK")


if __name__ == "__main__":
    main()
