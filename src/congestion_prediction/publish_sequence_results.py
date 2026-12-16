"""Publish the sequence forecasting results (LSTM, GRU...) to the shared database.

Reads the files written by train_sequence_models.py and writes them to
model_evaluations, so the whole team sees them on the dashboard's Forecast page:
    scores           metric "<name>@<h>min"   e.g. MAE@5min, congestion_F1@15min
    learning curves  metric "<name>@epoch<n>" e.g. val_MAE@epoch3, train_loss@epoch3
The "@" keeps them apart from the 5-minute models of evaluate_model.py, whose
metrics have no horizon. Publishing again adds a newer evaluation; the dashboard
shows the latest one of each model.

Run it from the project root, inside the container (after train_sequence_models):
    python -m src.congestion_prediction.publish_sequence_results            # every version
    python -m src.congestion_prediction.publish_sequence_results --tags v2 v2_tuned
    python -m src.congestion_prediction.publish_sequence_results --dry-run  # show, don't write
"""

import argparse
import re
from datetime import datetime, timezone

import pandas as pd

from src.shared.settings import PROJECT_ROOT, load_config

METRICS = ["MAE", "RMSE", "R2", "MAE_peak", "congestion_F1"]


def model_name(name: str, tag: str) -> str:
    """Names as they appear on the dashboard: every model carries its version."""
    if name == "baseline":
        return "baseline_seq"           # "baseline" is already the 5-minute model's name
    return name if name.endswith(f"_{tag}") else f"{name}_{tag}"


def evaluation_rows(results: pd.DataFrame, curves: pd.DataFrame | None, tag: str) -> pd.DataFrame:
    rows = []
    for r in results.itertuples():
        for metric in METRICS:
            rows.append({"model_name": model_name(r.model_name, tag),
                         "metric": f"{metric}@{int(r.horizon_min)}min",
                         "value": float(getattr(r, metric))})
    if curves is not None:
        for c in curves.itertuples():
            name = model_name(c.model, tag)
            rows.append({"model_name": name, "metric": f"val_MAE@epoch{int(c.epoch)}",
                         "value": float(c.val_MAE_ms)})
            rows.append({"model_name": name, "metric": f"train_loss@epoch{int(c.epoch)}",
                         "value": float(c.train_loss)})
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tags", nargs="+", help="versions to publish (default: all)")
    parser.add_argument("--dry-run", action="store_true", help="print, don't write")
    args = parser.parse_args()

    folder = PROJECT_ROOT / load_config()["paths"]["generated"] / "ml" / "sequence"
    files = {re.sub(r"^results_|\.csv$", "", f.name): f for f in folder.glob("results_*.csv")}
    tags = args.tags or sorted(files)
    if not tags:
        raise FileNotFoundError(f"No results in {folder}: run train_sequence_models first")

    frames = []
    for tag in tags:
        if tag not in files:
            raise FileNotFoundError(f"results_{tag}.csv not found in {folder}")
        curves_file = folder / f"learning_curves_{tag}.csv"
        curves = pd.read_csv(curves_file) if curves_file.exists() else None
        rows = evaluation_rows(pd.read_csv(files[tag]), curves, tag)
        print(f"{tag}: {rows['model_name'].nunique()} models, {len(rows)} rows")
        frames.append(rows)

    # baseline_seq appears in every version with the same values: keep it once
    evaluations = (pd.concat(frames).drop_duplicates(["model_name", "metric"], keep="last")
                   .assign(trained_at=datetime.now(timezone.utc)))
    if args.dry_run:
        print(evaluations.head(12).to_string(index=False))
        print("Dry run: nothing written")
        return

    from src.shared.database import write_table
    written = write_table(evaluations, "model_evaluations")
    print(f"{written} rows written to model_evaluations")


if __name__ == "__main__":
    main()
