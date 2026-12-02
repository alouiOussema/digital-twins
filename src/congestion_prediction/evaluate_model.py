"""Evaluate the congestion prediction models on the test days.

Metrics, for each model:
    MAE, RMSE        prediction error on the speed, in m/s (lower is better)
    R2               share of the speed variation explained (1 = perfect)
    MAE_peak / MAE_offpeak
    congestion_F1    how well the model spots congested streets
                     (congested = speed below 50% of the speed limit)

Results go to model_evaluations and congestion_predictions.

Run it from the project root, inside the container (after train_model):
    python -m src.congestion_prediction.evaluate_model
    python -m src.congestion_prediction.evaluate_model --no-db
"""

import argparse
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.metrics import f1_score, mean_absolute_error, mean_squared_error, r2_score

from src.congestion_prediction.prepare_data import dataset_path

CONGESTION_RATIO = 0.5


def compute_metrics(group: pd.DataFrame) -> dict:
    actual, predicted = group["actual_speed_ms"], group["predicted_speed_ms"]
    limit = group["speed_limit_ms"]
    metrics = {
        "MAE": mean_absolute_error(actual, predicted),
        "RMSE": float(np.sqrt(mean_squared_error(actual, predicted))),
        "R2": r2_score(actual, predicted),
    }
    for level in ("peak", "offpeak"):
        part = group[group["level"] == level]
        if not part.empty:
            metrics[f"MAE_{level}"] = mean_absolute_error(part["actual_speed_ms"],
                                                          part["predicted_speed_ms"])
    metrics["congestion_F1"] = f1_score(actual < CONGESTION_RATIO * limit,
                                        predicted < CONGESTION_RATIO * limit,
                                        zero_division=0)
    return metrics


def save_results(metrics: pd.DataFrame, predictions: pd.DataFrame) -> None:
    from sqlalchemy import text

    from src.shared.database import get_engine, write_table

    trained_at = datetime.now(timezone.utc)
    evaluations = (metrics.reset_index()
                   .melt(id_vars="model_name", var_name="metric", value_name="value")
                   .assign(trained_at=trained_at))
    write_table(evaluations, "model_evaluations")

    # Replace the previous predictions of these models
    names = predictions["model_name"].unique().tolist()
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM congestion_predictions WHERE model_name = ANY(:names)"),
                     {"names": names})
    columns = ["run_id", "segment_id", "interval_start_s", "model_name",
               "predicted_speed_ms", "actual_speed_ms"]
    written = write_table(predictions[columns], "congestion_predictions")
    print(f"   {len(evaluations)} rows in model_evaluations, "
          f"{written} rows in congestion_predictions")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-db", action="store_true",
                        help="print the metrics without writing to the database")
    args = parser.parse_args()

    path = dataset_path().parent / "test_predictions.csv.gz"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run train_model first")
    predictions = pd.read_csv(path)

    metrics = pd.DataFrame({
        name: compute_metrics(group) for name, group in predictions.groupby("model_name")
    }).T.sort_values("MAE")
    metrics.index.name = "model_name"

    print("Results on the test days (speeds in m/s):")
    print(metrics.round(3).to_string())
    best = metrics.index[0]
    baseline_mae = metrics.loc["baseline", "MAE"]
    gain = 1 - metrics.loc[best, "MAE"] / baseline_mae
    print(f"Best model: {best} ({gain:.0%} lower error than the baseline)")

    if args.no_db:
        print("Skipping the database (--no-db)")
    else:
        print("Saving results to the database...")
        save_results(metrics, predictions)
    print("Evaluation OK")


if __name__ == "__main__":
    main()
