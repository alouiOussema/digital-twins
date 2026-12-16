"""Tests of the AI traffic light environment (src/traffic_control/)."""

from pathlib import Path

import numpy as np
import pytest

from src.shared.settings import PROJECT_ROOT, load_config

env_mod = pytest.importorskip("src.traffic_control.environment")

NET = PROJECT_ROOT / "generated/city_map/city.net.xml"
DAY = PROJECT_ROOT / "generated/traffic_lights/days/peak_seed101"
needs_map = pytest.mark.skipif(not NET.exists(), reason="city map not imported")


def test_amber_only_on_links_losing_green():
    assert env_mod.amber("GGrr", "rrGG") == "yyrr"
    # a link green in both phases stays green; red stays red
    assert env_mod.amber("GGrr", "rGGr") == "yGrr"
    assert env_mod.amber("rgrr", "rrrG") == "ryrr"


@needs_map
def test_layout_of_the_chosen_junction():
    layout = env_mod.read_layout(NET, load_config()["traffic_lights"]["junction"])
    assert len(layout.greens) == 6
    assert all("y" not in g.lower() for g in layout.greens)
    assert len(layout.entering) == len(layout.approaches) == len(layout.capacity)
    # every approach starts from its own entering lane and looks further back
    for lane, approach in zip(layout.entering, layout.approaches):
        assert lane in approach
    assert len(layout.lanes) > len(layout.entering)
    assert (layout.capacity >= 1).all()


@needs_map
@pytest.mark.skipif(not DAY.exists(), reason="training traffic not prepared")
def test_short_episode_keeps_the_safety_rules():
    config = load_config()
    layout = env_mod.read_layout(NET, config["traffic_lights"]["junction"])
    routes = [DAY / "trips_car.xml", DAY / "trips_delivery_van.xml"]
    vtypes = DAY.parent / "vtypes.xml"
    env = env_mod.JunctionEnv(NET, vtypes, layout, [(101, routes)], duration_s=120,
                              decision_every_s=5, min_green_s=10, yellow_s=3)
    try:
        obs, _ = env.reset(seed=0)
        assert env.observation_space.contains(obs)
        changes, done, steps = [], False, 0
        while not done:
            before = env.control.green
            obs, reward, done, _, _ = env.step((steps + 1) % len(layout.greens))
            assert np.isfinite(reward) and env.observation_space.contains(obs)
            if env.control.green != before:
                changes.append(env.conn.simulation.getTime())
            steps += 1
        # asking for a new green every 5 s still gives greens of at least 10 s
        assert changes and all(b - a >= 10 for a, b in zip(changes, changes[1:]))
    finally:
        env.close()


@needs_map
@pytest.mark.skipif(not DAY.exists(), reason="training traffic not prepared")
def test_watching_the_exits_adds_them_to_what_the_agent_sees():
    config = load_config()
    layout = env_mod.read_layout(NET, config["traffic_lights"]["junction"])
    # the exits add new lanes to watch (a few lanes inside this joined junction are both
    # an exit of one stop line and the entrance of the next), each from its own exit lane
    assert set(layout.exit_lanes) - set(layout.lanes)
    for lane, departure in zip(layout.exiting, layout.departures):
        assert lane in departure
    routes = [DAY / "trips_car.xml", DAY / "trips_delivery_van.xml"]
    env = env_mod.JunctionEnv(NET, DAY.parent / "vtypes.xml", layout, [(101, routes)],
                              duration_s=60, decision_every_s=5, min_green_s=5, yellow_s=3,
                              watch_exits=True)
    try:
        obs, _ = env.reset(seed=0)
        assert obs.shape == (len(layout.greens) + 1 + 2 * len(layout.entering)
                             + 2 * len(layout.exiting),)
        assert env.observation_space.contains(obs)
        _, reward, _, _, _ = env.step(0)
        assert np.isfinite(reward) and reward <= 0
    finally:
        env.close()


def test_api_without_and_with_results(tmp_path, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from src.api import main

    config = {**load_config(), "paths": {**load_config()["paths"], "generated": str(tmp_path)}}
    monkeypatch.setattr(main, "load_config", lambda: config)
    client = TestClient(main.app)
    assert client.get("/api/traffic-lights").json() == {"summary": None, "per_day": [], "curve": []}

    folder = tmp_path / "traffic_lights"
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps({"junction": "J", "model": "v9", "lights": []}))
    (folder / "evaluation.csv").write_text("seed,method,junction_waiting_veh_h\n1,fixed,8.5\n1,ai,6.0\n")
    # Monitor file: a comment line, then episodes; reward -36 = 36*100 stopped-vehicle decisions
    (folder / "runs" / "v9").mkdir(parents=True)
    (folder / "runs" / "v9" / "training.monitor.csv").write_text('#{"t_start": 0}\nr,l,t\n-36.0,720,10\n-18.0,720,20\n')
    body = client.get("/api/traffic-lights").json()
    assert body["summary"]["junction"] == "J"
    assert [r["method"] for r in body["per_day"]] == ["fixed", "ai"]
    every = config["traffic_lights"]["decision_every_s"]
    assert body["curve"][0]["waiting_veh_h"] == pytest.approx(36 * 100 * every / 3600)
    assert body["curve"][1]["trend"] == pytest.approx(27 * 100 * every / 3600)


@needs_map
def test_mixed_mode_turns_the_other_lights_into_sensor_lights(tmp_path):
    import xml.etree.ElementTree as ET

    from src.traffic_control.city_lights import actuated_programs

    others = [t.getID() for t in env_mod.sumolib.net.readNet(str(NET)).getTrafficLights()
              if t.getID() != load_config()["traffic_lights"]["junction"]]
    logics = ET.parse(actuated_programs(NET, others, tmp_path / "a.xml")).getroot().findall("tlLogic")
    assert sorted(l.get("id") for l in logics) == sorted(others)
    for logic in logics:
        assert logic.get("type") == "actuated"
        greens = [p for p in logic.findall("phase") if "y" not in p.get("state").lower()
                  and any(c in "Gg" for c in p.get("state"))]
        assert greens and all(p.get("minDur") == "5" and p.get("maxDur") == "45" for p in greens)
