"""Tests of the drone layouts: the rules, the preview, and the API around them.

The background simulation is replaced by a stand-in, so no SUMO run starts.
Run inside the container:
    python -m pytest tests/test_layouts.py -v
"""

import os

os.environ["DASHBOARD_DATA"] = "sample"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from src.air_mobility import layouts  # noqa: E402
from src.api import layout_jobs, main  # noqa: E402
from src.shared.settings import load_config  # noqa: E402

client = TestClient(main.app)
CONFIG = load_config()
OFFICIAL = layouts.official_layout(CONFIG)


def moved(hub_a=None, zone=None):
    layout = {"hubs": [dict(h) for h in OFFICIAL["hubs"]], "zone": dict(OFFICIAL["zone"])}
    if hub_a:
        layout["hubs"][0].update(hub_a)
    if zone:
        layout["zone"].update(zone)
    return layout


def test_the_official_layout_is_valid_and_needs_detours():
    assert layouts.validate(OFFICIAL, CONFIG) == []
    stats = layouts.preview(OFFICIAL, CONFIG)["stats"]
    assert stats["destinations"] == 500
    assert 0 < stats["detours"] < stats["reachable"] <= 500


def test_a_hub_inside_the_zone_is_refused():
    layout = moved(hub_a={"lat": OFFICIAL["zone"]["lat"], "lon": OFFICIAL["zone"]["lon"]})
    errors = layouts.validate(layout, CONFIG)
    assert [e["field"] for e in errors] == ["HUB_A"]


def test_positions_outside_the_area_and_bad_radius_are_refused():
    area = CONFIG["area"]
    outside = moved(hub_a={"lat": area["north"] + 0.01})
    assert {e["field"] for e in layouts.validate(outside, CONFIG)} == {"HUB_A"}
    # a huge zone breaks the radius rule (and swallows the hubs too)
    huge = moved(zone={"radius_m": 1000})
    assert "zone" in {e["field"] for e in layouts.validate(huge, CONFIG)}


def test_hubs_too_close_together_are_refused():
    b = OFFICIAL["hubs"][1]
    layout = moved(hub_a={"lat": b["lat"] + 0.0002, "lon": b["lon"]})
    assert any(e["field"] == "hubs" for e in layouts.validate(layout, CONFIG))


def test_a_layout_copy_leaves_the_configuration_untouched():
    cfg = layouts.config_with_layout(CONFIG, moved(zone={"radius_m": 120}))
    assert cfg["drones"]["no_fly_zones"][0]["radius_m"] == 120
    assert CONFIG["drones"]["no_fly_zones"][0]["radius_m"] == OFFICIAL["zone"]["radius_m"]


def test_preview_endpoint_answers_with_routes_or_rule_errors():
    ok = client.post("/api/layouts/preview", json=OFFICIAL).json()
    assert ok["errors"] == [] and ok["routes"] and ok["stats"]["reachable"] > 0
    bad = client.post("/api/layouts/preview",
                      json=moved(hub_a={"lat": OFFICIAL["zone"]["lat"], "lon": OFFICIAL["zone"]["lon"]})).json()
    assert bad["stats"] is None and bad["errors"][0]["field"] == "HUB_A"


@pytest.mark.parametrize("body", [
    moved(zone={"radius_m": 5000}),                                   # radius out of bounds
    {"hubs": OFFICIAL["hubs"][:1], "zone": OFFICIAL["zone"]},         # one hub only
    {**OFFICIAL, "hubs": [{**OFFICIAL["hubs"][0], "id": "HUB_Z"}, OFFICIAL["hubs"][1]]},
])
def test_malformed_layouts_are_refused_before_any_work(body):
    assert client.post("/api/layouts/preview", json=body).status_code == 422


def test_jobs_check_the_rules_queue_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(layout_jobs, "JOBS_DIR", tmp_path)
    ran = []
    monkeypatch.setattr(layout_jobs._executor, "submit", lambda fn, job_id: ran.append(job_id))

    bad = moved(hub_a={"lat": OFFICIAL["zone"]["lat"], "lon": OFFICIAL["zone"]["lon"]})
    assert client.post("/api/layouts/jobs", json={"layout": bad}).status_code == 400

    created = client.post("/api/layouts/jobs", json={"layout": OFFICIAL, "level": "peak"})
    assert created.status_code == 201
    job = created.json()
    assert job["status"] == "queued" and job["position"] == 1 and ran == [job["id"]]

    # the browser only gets back the jobs it names
    assert [j["id"] for j in client.get("/api/layouts/jobs", params={"ids": job["id"]}).json()] == [job["id"]]
    assert client.get("/api/layouts/jobs", params={"ids": "../etc,abc"}).json() == []
    assert client.get("/api/layouts/jobs/not-an-id").status_code == 404

    # the line has a limit
    for _ in range(layout_jobs.MAX_WAITING - 1):
        client.post("/api/layouts/jobs", json={"layout": OFFICIAL})
    assert client.post("/api/layouts/jobs", json={"layout": OFFICIAL}).status_code == 429
