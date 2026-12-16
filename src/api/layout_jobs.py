"""Drone layouts in the dashboard: a live preview, and simulations that run in the background.

    GET  /api/layouts/sites        the official layout, real candidate sites, the limits
    POST /api/layouts/preview      routes and counts for a layout (instant, geometry only)
    POST /api/layouts/jobs         simulate a layout's traffic (one day, in the background)
    GET  /api/layouts/jobs?ids=..  the status and results of the browser's own jobs
    GET  /api/layouts/jobs/{id}    one job (the report)

A job runs src.scenarios.run_scenarios for one simulated day, with a copy of
config.yaml holding the user's layout, in its own folder (generated/layout_jobs/<id>).
It never writes to the database: the official results only come from the full
scenario runs. One job runs at a time; a few more can wait in line.

The values a user sends are checked here again (types, finite numbers, bounds,
the layout rules of src/air_mobility/layouts.py): the sliders are not a guarantee.
"""

import json
import os
import re
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Literal

import pandas as pd
import yaml
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.air_mobility import layouts
from src.shared.settings import PROJECT_ROOT, load_config

router = APIRouter(prefix="/api/layouts", tags=["layouts"])

JOBS_DIR = PROJECT_ROOT / "generated" / "layout_jobs"
OFFICIAL_DIR = JOBS_DIR / "_official"
MAX_WAITING = 4                     # jobs allowed in line behind the running one
JOB_TIMEOUT_S = 20 * 60
SEED = 1                            # one simulated day, the same for every layout
# rough duration of one scenario for one day, to tell the user how long to wait
SECONDS = {"S1_ground_only": 25, "S2_ground_drones": 25, "S3_ai_optimized": 60}
JOB_ID = re.compile(r"^[0-9a-f]{12}$")

_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=1)


# ---------------------------------------------------------------- request models

Coordinate = Field(allow_inf_nan=False)


class HubIn(BaseModel):
    id: Literal["HUB_A", "HUB_B"]
    lat: float = Coordinate
    lon: float = Coordinate


class ZoneIn(BaseModel):
    lat: float = Coordinate
    lon: float = Coordinate
    radius_m: float = Field(ge=layouts.RADIUS_MIN_M, le=layouts.RADIUS_MAX_M, allow_inf_nan=False)


class LayoutIn(BaseModel):
    hubs: list[HubIn] = Field(min_length=2, max_length=2)
    zone: ZoneIn


class JobIn(BaseModel):
    layout: LayoutIn
    level: Literal["peak", "offpeak"] = "peak"
    include_ai: bool = False


# ---------------------------------------------------------------- job storage

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _job_file(job_id: str):
    return JOBS_DIR / job_id / "job.json"


def _read(job_id: str) -> dict | None:
    f = _job_file(job_id)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def _write(job: dict) -> None:
    f = _job_file(job["id"])
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def _update(job_id: str, **changes) -> dict:
    with _lock:
        job = _read(job_id)
        job.update(changes)
        _write(job)
        return job


def _all_jobs() -> list[dict]:
    if not JOBS_DIR.exists():
        return []
    jobs = [_read(d.name) for d in JOBS_DIR.iterdir() if JOB_ID.match(d.name)]
    return [j for j in jobs if j]


def _mark_interrupted() -> None:
    """Jobs left queued or running when the server stopped will never finish."""
    for job in _all_jobs():
        if job["status"] in ("queued", "running"):
            job.update(status="failed", finished_at=_now(),
                       error="The server restarted during the simulation. Please send the layout again.")
            _write(job)


_mark_interrupted()


def _scenarios(include_ai: bool) -> list[str]:
    return ["S1_ground_only", "S2_ground_drones"] + (["S3_ai_optimized"] if include_ai else [])


def _estimate_s(job: dict) -> int:
    return sum(SECONDS[s] for s in _scenarios(job["include_ai"])) + 15


def _public(job: dict) -> dict:
    """What the dashboard sees of a job, with its place in the line."""
    out = {k: job.get(k) for k in ("id", "status", "step", "created_at", "started_at", "finished_at",
                                   "level", "include_ai", "layout", "preview", "results", "error")}
    out["estimate_s"] = _estimate_s(job)
    if job["status"] == "queued":
        ahead = [j for j in _all_jobs()
                 if j["status"] in ("queued", "running") and j["created_at"] < job["created_at"]]
        out["position"] = len(ahead) + 1
        out["wait_s"] = sum(_estimate_s(j) for j in ahead) + out["estimate_s"]
    return out


# ---------------------------------------------------------------- running a job

def _simulate(config: dict, out_dir, scenarios: list[str], level: str, log_file) -> dict:
    """Run the scenarios for one day with this configuration; indicators per scenario."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = {**config, "paths": {**config["paths"],
                               "scenarios": str(out_dir.relative_to(PROJECT_ROOT).as_posix())}}
    cfg_file = out_dir / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    cmd = [sys.executable, "-m", "src.scenarios.run_scenarios", "--seeds", str(SEED),
           "--level", level, "--scenarios", *scenarios, "--no-db"]
    with open(log_file, "a", encoding="utf-8") as log:
        done = subprocess.run(cmd, cwd=PROJECT_ROOT, env={**os.environ, "TWIN_CONFIG": str(cfg_file)},
                              stdout=log, stderr=subprocess.STDOUT, timeout=JOB_TIMEOUT_S)
    if done.returncode != 0:
        raise RuntimeError("the simulation stopped with an error (see run.log in the job folder)")
    table = pd.read_csv(out_dir / "results_per_seed.csv")
    return {row["scenario"]: {k: (None if pd.isna(v) else float(v))
                              for k, v in row.items() if k not in ("scenario", "seed")}
            for _, row in table.iterrows()}


def _official_results(config: dict, scenarios: list[str], level: str, log_file) -> dict:
    """The official layout's results for the same day, computed once and kept."""
    key = json.dumps(layouts.official_layout(config), sort_keys=True)
    cache_file = OFFICIAL_DIR / f"{level}.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    if cache.get("layout") != key:
        cache = {"layout": key, "results": {}}
    missing = [s for s in scenarios if s not in cache["results"]]
    if missing:
        cache["results"].update(_simulate(config, OFFICIAL_DIR / level, missing, level, log_file))
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache), encoding="utf-8")
    return {s: cache["results"][s] for s in scenarios}


def _run(job_id: str) -> None:
    job = _update(job_id, status="running", started_at=_now(), step="Simulating your layout")
    folder = JOBS_DIR / job_id
    log_file = folder / "run.log"
    try:
        config = load_config()
        scenarios = _scenarios(job["include_ai"])
        mine = _simulate(layouts.config_with_layout(config, job["layout"]), folder / "runs",
                         scenarios, job["level"], log_file)
        # S1 has no drones: the official layout's S1 is the same run as ours
        drone_scenarios = [s for s in scenarios if s != "S1_ground_only"]
        _update(job_id, step="Comparing with the official layout")
        official = _official_results(config, drone_scenarios, job["level"], log_file)
        official["S1_ground_only"] = mine["S1_ground_only"]
        _update(job_id, status="done", step=None, finished_at=_now(),
                results={"mine": mine, "official": official})
    except Exception as exc:  # the user sees a plain message; details stay in run.log
        _update(job_id, status="failed", step=None, finished_at=_now(),
                error=f"The simulation failed: {exc}.")


# ---------------------------------------------------------------- endpoints

def _layout_dict(layout: LayoutIn) -> dict:
    return {"hubs": [h.model_dump() for h in layout.hubs], "zone": layout.zone.model_dump()}


@router.get("/sites")
def sites():
    config = load_config()
    return {"official": layouts.official_layout(config), "area": config["area"],
            "sites": layouts.SITES,
            "limits": {"radius_min_m": layouts.RADIUS_MIN_M, "radius_max_m": layouts.RADIUS_MAX_M}}


@router.post("/preview")
def preview(layout: LayoutIn):
    config = load_config()
    lay = _layout_dict(layout)
    errors = layouts.validate(lay, config)
    if errors:
        return {"errors": errors, "stats": None, "routes": []}
    return {"errors": [], **layouts.preview(lay, config)}


@router.post("/jobs", status_code=201)
def create_job(request: JobIn):
    config = load_config()
    lay = _layout_dict(request.layout)
    errors = layouts.validate(lay, config)
    if errors:
        raise HTTPException(400, detail={"errors": errors})
    with _lock:
        waiting = sum(1 for j in _all_jobs() if j["status"] == "queued")
        if waiting >= MAX_WAITING:
            raise HTTPException(429, detail="Too many simulations are waiting. Try again in a few minutes.")
        job = {"id": uuid.uuid4().hex[:12], "status": "queued", "step": "Waiting for its turn",
               "created_at": _now(), "level": request.level, "include_ai": request.include_ai,
               "layout": lay, "preview": layouts.preview(lay, config), "results": None, "error": None}
        _write(job)
    _executor.submit(_run, job["id"])
    return _public(job)


@router.get("/jobs")
def list_jobs(ids: str = Query("", max_length=1000)):
    """Only the jobs whose ids the browser already knows (there are no accounts yet)."""
    wanted = [i for i in ids.split(",") if JOB_ID.match(i)][:50]
    jobs = [_read(i) for i in wanted]
    return [_public(j) for j in jobs if j]


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = _read(job_id) if JOB_ID.match(job_id) else None
    if job is None:
        raise HTTPException(404, detail="No simulation with this id.")
    return _public(job)
