"""HTTP API of the digital twin, used by the React dashboard (frontend/).

It reads the database (or the sample data when the database can't be reached,
see src/dashboard/data.py) and the calculations of src/dashboard/analysis.py.
It never writes to the database. The drone-layout endpoints (src/api/layout_jobs.py)
run simulations in the background, in their own folder under generated/.

Run it from the project root:
    uvicorn src.api.main:app --reload --port 8000
then open http://localhost:8000/docs to try every endpoint.

When the React app has been built (cd frontend && npm run build), this server
also serves it at http://localhost:8000, so one command runs the whole dashboard.
"""

import math
import time
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src.api import layout_jobs
from src.dashboard import analysis as an
from src.dashboard.data import get_source
from src.shared.settings import PROJECT_ROOT, load_config

CACHE_SECONDS = 600
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"

app = FastAPI(title="Cergy digital twin API",
              description="Read-only access to the simulation results, for the dashboard.")

_source = None
_warning = None
_cache: dict[tuple, tuple[float, object]] = {}


def source():
    """The data source, chosen once (database, or sample data as a fallback)."""
    global _source, _warning
    if _source is None:
        _source, _warning = get_source()
    return _source


def cached(key: tuple, compute):
    """Keep expensive results for 10 minutes (the database is on the internet)."""
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = compute()
    _cache[key] = (now, value)
    return value


def clean(value):
    """Make pandas/numpy values JSON-friendly: NaN and infinity become null."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        value = float(value)
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if value is pd.NA or value is pd.NaT:
        return None
    return value


def records(df: pd.DataFrame) -> list[dict]:
    return clean(df.to_dict(orient="records"))


def runs_for(level: str, security: bool = False) -> pd.DataFrame:
    """The runs of a level: S1-S3, or only the S4 security runs (security=True)."""
    runs = cached(("runs",), lambda: source().scenario_runs())
    runs = runs[runs["level"] == level]
    return runs[runs["scenario"].map(an.is_security) == security]


def indicators_for(level: str, security: bool = False) -> pd.DataFrame:
    ind = cached(("indicators",), lambda: source().indicators())
    ind = ind[ind["level"] == level]
    return ind[ind["scenario"].map(an.is_security) == security]


def table_for(level: str) -> pd.DataFrame:
    return an.summary_table(an.scenario_summary(indicators_for(level)))


# ---------------------------------------------------------------- endpoints

@app.get("/api/meta")
def meta():
    """Everything the page needs to draw its frame: data source, area, hubs, scenarios."""
    config = load_config()
    src = source()
    runs = cached(("runs",), lambda: src.scenario_runs())
    levels = sorted(runs["level"].dropna().unique(), key=lambda l: (l != "peak", l))
    return clean({
        "source": src.name,
        "warning": _warning,
        "area": config["area"],
        "hubs": config["drones"]["hubs"],
        "no_fly_zones": config["drones"].get("no_fly_zones", []),
        "scenarios": [
            {"id": s, "label": an.label(s),
             "description": config["scenarios"].get(s, {}).get("description", "")}
            for s in an.ordered_scenarios(runs["scenario"]) if not an.is_security(s)
        ],
        "levels": levels,
        "indicators": {k: {"label": v[0], "unit": v[1], "lower_is_better": v[2]}
                       for k, v in an.INDICATORS.items()},
        "decision_criteria": an.DECISION_CRITERIA,
        "congestion_bands": [{"name": n, "min_ratio": t, "color": c}
                             for n, t, c in an.CONGESTION_BANDS],
        "congestion_ratio": an.CONGESTION_RATIO,
        "baseline": an.BASELINE,
    })


@app.get("/api/summary")
def summary(level: str = "peak"):
    """Every indicator, per scenario: mean and spread over the seeds, change vs S1."""
    runs = runs_for(level)
    if runs.empty:
        raise HTTPException(404, f"No scenario runs for level '{level}'")
    summary = an.scenario_summary(indicators_for(level))
    table = an.summary_table(summary)
    changes = an.change_vs_baseline(table)
    rows = []
    for indicator in table.index:
        row = {"indicator": indicator, "values": {}}
        for scenario in table.columns:
            s = summary[(summary["indicator"] == indicator) & (summary["scenario"] == scenario)]
            row["values"][scenario] = {
                "mean": table.loc[indicator, scenario],
                "std": s["std"].iloc[0] if len(s) else None,
                "seeds": s["seeds"].iloc[0] if len(s) else 0,
                "change_pct": changes.loc[indicator, scenario] if scenario in changes.columns else None,
            }
        rows.append(row)
    return clean({
        "level": level,
        "scenarios": list(table.columns),
        "seeds": sorted(runs["seed"].dropna().astype(int).unique().tolist()),
        "runs": records(runs[["run_id", "scenario", "seed"]].sort_values(["scenario", "seed"])),
        "indicators": rows,
    })


@app.get("/api/indicators/{indicator}")
def indicator_per_seed(indicator: str, level: str = "peak"):
    """One indicator, day by day (one value per scenario and seed)."""
    ind = indicators_for(level)
    part = ind[ind["indicator"] == indicator]
    if part.empty:
        raise HTTPException(404, f"Unknown indicator '{indicator}'")
    return records(part[["scenario", "seed", "value"]].sort_values(["scenario", "seed"]))


@app.get("/api/segments")
def segments():
    """The streets: id, name, speed limit and shape ([lat, lon] points)."""
    segs = cached(("segments",), lambda: source().segments())
    return records(segs[["segment_id", "name", "speed_limit_ms", "lanes", "shape"]])


@app.get("/api/runs/{run_id}/traffic")
def traffic(run_id: int):
    """Speed of every street in every interval of one run, plus the congestion timeline."""
    def compute():
        traffic = source().traffic(run_id)
        if traffic.empty:
            raise HTTPException(404, f"No traffic data for run {run_id}")
        segs = cached(("segments",), lambda: source().segments())
        limits = segs.set_index("segment_id")["speed_limit_ms"]
        traffic = traffic.assign(
            ratio=(traffic["mean_speed_ms"] / traffic["segment_id"].map(limits)).clip(upper=1.0))
        intervals = sorted(traffic["interval_start_s"].unique().tolist())
        # compact form: for each interval, segment_id -> speed ratio
        by_interval = {
            int(t): {r.segment_id: round(r.ratio, 3) for r in part.itertuples()
                     if pd.notna(r.ratio)}
            for t, part in traffic.groupby("interval_start_s")
        }
        return clean({
            "run_id": run_id,
            "intervals": intervals,
            "interval_s": int(intervals[1] - intervals[0]) if len(intervals) > 1 else 300,
            "ratios": by_interval,
            "timeline": records(an.congestion_over_time(traffic, segs)),
        })
    return cached(("traffic", run_id), compute)


@app.get("/api/runs/{run_id}/drones")
def drones(run_id: int):
    """The drone missions of one run and the positions of each flight."""
    def compute():
        missions = source().drone_missions(run_id)
        positions = source().drone_positions(run_id)
        flights = []
        if not positions.empty:
            for mission_id, f in positions.sort_values("t_s").groupby("mission_id"):
                flights.append({"mission_id": mission_id,
                                "t": f["t_s"].round(1).tolist(),
                                "lat": f["lat"].round(6).tolist(),
                                "lon": f["lon"].round(6).tolist(),
                                "alt": f["altitude_m"].round(1).tolist()})
        return clean({"missions": records(missions) if not missions.empty else [],
                      "flights": flights})
    return cached(("drones", run_id), compute)


@app.get("/api/models")
def models():
    """Latest scores of every congestion model, best first."""
    ev = cached(("evaluations",), lambda: source().model_evaluations())
    # the sequence models (metrics with a horizon, "MAE@5min") have their own endpoint
    ev = ev[~ev["metric"].str.contains("@", regex=False)] if not ev.empty else ev
    if ev.empty:
        return {"models": [], "best": None}
    metrics = ev.pivot_table(index="model_name", columns="metric", values="value")
    if "MAE" in metrics:
        metrics = metrics.sort_values("MAE")
    trained = ev.groupby("model_name")["trained_at"].max()
    rows = [{"model_name": m, "trained_at": trained.get(m), **metrics.loc[m].to_dict()}
            for m in metrics.index]
    return clean({"models": rows, "best": metrics.index[0]})


@app.get("/api/models/{model_name}/predictions")
def predictions(model_name: str, limit: int = Query(2500, ge=100, le=10000)):
    """A random sample of predicted vs real street speeds for one model."""
    preds = cached(("predictions", model_name, limit),
                   lambda: source().predictions(model_name, limit))
    return records(preds)


@app.get("/api/forecasting")
def forecasting():
    """LSTM / GRU and the models they are compared with: scores per horizon, learning curves."""
    ev = cached(("evaluations",), lambda: source().model_evaluations())
    seq = ev[ev["metric"].str.contains("@", regex=False)] if not ev.empty else ev
    if seq.empty:
        return {"horizons": [], "models": [], "curves": []}
    parts = seq["metric"].str.split("@", n=1, expand=True)
    seq = seq.assign(name=parts[0], at=parts[1])

    scores = seq[seq["at"].str.endswith("min")].copy()
    scores["horizon_min"] = scores["at"].str.removesuffix("min").astype(int)
    table = scores.pivot_table(index=["model_name", "horizon_min"], columns="name",
                               values="value").reset_index()
    trained = seq.groupby("model_name")["trained_at"].max()

    curves = seq[seq["at"].str.startswith("epoch")].copy()
    curves["epoch"] = curves["at"].str.removeprefix("epoch").astype(int)
    curves = curves.pivot_table(index=["model_name", "epoch"], columns="name",
                                values="value").reset_index().sort_values(["model_name", "epoch"])
    return clean({
        "horizons": sorted(table["horizon_min"].unique().tolist()),
        "models": [{"model_name": m, "trained_at": trained.get(m),
                    "scores": records(part.drop(columns="model_name").sort_values("horizon_min"))}
                   for m, part in table.groupby("model_name")],
        "curves": records(curves),
    })


@app.get("/api/decision")
def decision(level: str = "peak",
             mean_travel_time_s: float = 3, congested_street_intervals_pct: float = 3,
             mean_delivery_time_s: float = 4, vehicle_km: float = 2):
    """Rank the scenarios with the given importance (0-5) of each criterion."""
    weights = {"mean_travel_time_s": mean_travel_time_s,
               "congested_street_intervals_pct": congested_street_intervals_pct,
               "mean_delivery_time_s": mean_delivery_time_s,
               "vehicle_km": vehicle_km}
    table = table_for(level)
    weights = {k: max(0.0, min(5.0, v)) for k, v in weights.items() if k in table.index}
    scores = an.decision_scores(table, weights)
    return clean({"weights": weights, "scores": records(scores)})


@app.post("/api/reload")
def reload():
    """Forget the cached results, so the next requests read the database again."""
    _cache.clear()
    return {"ok": True}


# ---------------------------------------------------------------- AI traffic light

@app.get("/api/traffic-lights")
def traffic_lights():
    """The AI traffic light: test results against the fixed and actuated plans,
    the learning curve, and every light of the map ranked by waiting time.
    Read from the files of src/traffic_control/ (generated/traffic_lights/)."""
    config = load_config()
    folder = PROJECT_ROOT / config["paths"]["generated"] / "traffic_lights"
    import json

    # the learning curve is shown while training runs, before any test result exists
    summary_file = folder / "summary.json"
    summary = json.loads(summary_file.read_text(encoding="utf-8")) if summary_file.exists() else None
    if summary is not None and "lights" not in summary:
        summary = None    # written by an older version of evaluate_lights.py
    per_day = (pd.read_csv(folder / "evaluation.csv")
               if summary is not None and (folder / "evaluation.csv").exists() else pd.DataFrame())
    curve = []
    # each trained version has its folder (runs/<name>/); show the one tested, else the config's
    version = (summary or {}).get("model", config["traffic_lights"].get("model", "v1"))
    monitor = folder / "runs" / version / "training.monitor.csv"
    if monitor.exists():
        episodes = pd.read_csv(monitor, skiprows=1)   # first line is Monitor's own header
        # reward = -(stopped vehicles / 100) at each decision: back to vehicle-hours of waiting
        # (from v2 on, the stopped vehicles on the exits count too)
        every_s = config["traffic_lights"]["decision_every_s"]
        waiting = -episodes["r"] * 100 * every_s / 3600
        curve = [{"episode": i + 1, "waiting_veh_h": w, "trend": t} for i, (w, t) in enumerate(zip(
            waiting, waiting.rolling(10, min_periods=1).mean()))]
    return clean({"summary": summary, "per_day": records(per_day), "curve": curve})


# ---------------------------------------------------------------- cyber-security (S4)

@app.get("/api/security")
def security(level: str = "peak"):
    """Scenario S4: what the attacks do, how well they are detected, and the alerts.
    Read from the S4 runs of the database (src/security/, src/scenarios/run_scenarios.py)."""
    from src.security.attacks import attack_list

    config = load_config()
    runs = runs_for(level, security=True)
    attacks = attack_list(config.get("security", {}))
    if runs.empty or not hasattr(source(), "alerts"):
        return clean({"available": False, "attacks": attacks, "scenarios": [], "indicators": {},
                      "per_seed": [], "alerts": []})
    ind = indicators_for(level, security=True)
    scenarios = [s for s in an.SECURITY_SCENARIOS if s in set(runs["scenario"])]
    means = ind.groupby(["scenario", "indicator"])["value"].mean().unstack("indicator")
    per_seed = ind.pivot_table(index=["scenario", "seed"], columns="indicator", values="value").reset_index()
    alerts = cached(("alerts", level), lambda: source().alerts(runs["run_id"].tolist()))
    alerts = alerts.merge(runs[["run_id", "scenario", "seed"]], on="run_id")
    return clean({
        "available": True,
        "attacks": attacks,
        "scenarios": [{"id": s, "label": an.SECURITY_LABELS.get(s, s),
                       "description": config["scenarios"].get(s, {}).get("description", "")}
                      for s in scenarios],
        "seeds": sorted(runs["seed"].dropna().astype(int).unique().tolist()),
        "indicators": {s: {k: v for k, v in means.loc[s].items() if pd.notna(v)}
                       for s in scenarios if s in means.index},
        "per_seed": records(per_seed),
        "alerts": records(alerts.drop(columns="run_id")),
    })


# ---------------------------------------------------------------- drone layouts

# preview and background simulations of a user's drone layout (never written to the database)
app.include_router(layout_jobs.router)


# ---------------------------------------------------------------- the built React app

if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        file = FRONTEND_DIST / path
        if path and file.is_file() and FRONTEND_DIST in file.resolve().parents:
            return FileResponse(file)
        return FileResponse(FRONTEND_DIST / "index.html")
