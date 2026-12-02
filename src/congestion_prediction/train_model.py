"""Train the congestion prediction models.

Predicts the mean speed of each street 5 minutes ahead. Compares:
    baseline              "the speed stays the same" (what we must beat)
    random_forest_v1      scikit-learn RandomForestRegressor
    gradient_boosting_v1  scikit-learn HistGradientBoostingRegressor

Runs are split by seed: the model is tested on simulated days it never saw.

Run it from the project root, inside the container (after prepare_data):
    python -m src.congestion_prediction.train_model
    python -m src.congestion_prediction.train_model --test-seeds 9 10

Output (ignored by Git), in generated/ml/:
    <model>.joblib          trained models
    test_predictions.csv.gz predictions on the test days, read by evaluate_model
"""

import argparse
import time

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor

from src.congestion_prediction.prepare_data import FEATURES, TARGET, dataset_path
from src.shared.settings import PROJECT_ROOT, load_config


def make_models() -> dict:
    return {
        "random_forest_v1": RandomForestRegressor(
            n_estimators=100, max_depth=18, min_samples_leaf=3,
            n_jobs=-1, random_state=42,
        ),
        "gradient_boosting_v1": HistGradientBoostingRegressor(
            max_iter=300, learning_rate=0.1, random_state=42,
        ),
    }


def split_by_seed(df: pd.DataFrame, test_seeds: list[int] | None):
    """Keep whole simulated days together: test days are never seen in training."""
    seeds = sorted(int(s) for s in df["seed"].unique())
    if not test_seeds:
        # default: the 2 highest seeds (about 20% of the days) are kept for testing
        test_seeds = seeds[-2:]
    test_mask = df["seed"].isin(test_seeds)
    return df[~test_mask], df[test_mask], test_seeds


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--test-seeds", type=int, nargs="+",
                        help="seeds kept for testing (default: the 2 highest)")
    args = parser.parse_args()

    path = dataset_path()
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run prepare_data first")
    df = pd.read_csv(path)
    train, test, test_seeds = split_by_seed(df, args.test_seeds)
    print(f"Train: {len(train)} examples (seeds {sorted(int(s) for s in train['seed'].unique())})")
    print(f"Test:  {len(test)} examples (seeds {sorted(test_seeds)})")

    interval_s = load_config()["traffic"]["stats_interval_s"]
    out_dir = path.parent
    predictions = {"baseline": test["speed_ms"].to_numpy()}

    for name, model in make_models().items():
        start = time.time()
        print(f"Training {name}...", end=" ", flush=True)
        model.fit(train[FEATURES], train[TARGET])
        predictions[name] = model.predict(test[FEATURES])
        joblib.dump(model, out_dir / f"{name}.joblib")
        print(f"done in {time.time() - start:.0f} s")

        if hasattr(model, "feature_importances_"):
            top = pd.Series(model.feature_importances_, index=FEATURES).nlargest(5)
            print("   most useful features: " +
                  ", ".join(f"{f} ({v:.2f})" for f, v in top.items()))

    # One row per (test example, model), with the interval that was predicted
    base = test[["run_id", "seed", "level", "segment_id", "speed_limit_ms"]].copy()
    base["interval_start_s"] = test["interval_start_s"] + interval_s
    base["actual_speed_ms"] = test[TARGET].to_numpy()
    rows = [base.assign(model_name=name, predicted_speed_ms=pred)
            for name, pred in predictions.items()]
    result = pd.concat(rows, ignore_index=True)
    result.to_csv(out_dir / "test_predictions.csv.gz", index=False)

    print("Quick check (mean absolute error, m/s):")
    for name, pred in predictions.items():
        mae = np.abs(pred - test[TARGET].to_numpy()).mean()
        print(f"   {name:22s} {mae:.3f}")
    print(f"Saved models and test predictions in {out_dir.relative_to(PROJECT_ROOT)}")
    print("Training OK")


if __name__ == "__main__":
    main()
