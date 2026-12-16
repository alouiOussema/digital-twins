"""Compare three ways of running the junction on the test days (seeds 1-5):

    fixed     the plan in the map: each green 12 s, in a fixed order (today's S1)
    actuated  SUMO's sensor-based control: a green lasts 5-45 s, depending on
              whether cars keep arriving (what a modern city would install)
    ai        the trained agent (train_lights.py) chooses the greens

Same traffic for all three on a given day, so the only difference is the light.
The other 18 lights keep their fixed plans in all three cases.

Run it from the project root, inside the container:
    python -m src.traffic_control.evaluate_lights              # the config's version
    python -m src.traffic_control.evaluate_lights --name v3

Output (ignored by Git), in generated/traffic_lights/runs/<name>/:
    evaluation.csv     one row per day and method
    summary.json       means over the days
The config's version is also copied to generated/traffic_lights/, for the dashboard.
"""

import argparse
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd

from src.ground_traffic.simulate_traffic import read_vehicle_trips
from src.shared.settings import load_config
from src.traffic_control.environment import (Controller, read_layout, sumo_command, sumolib,
                                             traci)
from src.traffic_control.train_lights import (net_file, output_dir, prepare_days, run_dir,
                                              run_settings)

METHODS = ["fixed", "actuated", "ai"]


def actuated_program(net: Path, tls_id: str, out_file: Path) -> Path:
    """The map's own phases, as an actuated program (loaded last, so it is used)."""
    program = next(iter(sumolib.net.readNet(str(net), withPrograms=True)
                        .getTLS(tls_id).getPrograms().values()))
    phases = []
    for p in program.getPhases():
        if "y" in p.state.lower():
            phases.append(f'        <phase duration="3" state="{p.state}"/>')
        else:
            phases.append(f'        <phase duration="12" minDur="5" maxDur="45" state="{p.state}"/>')
    out_file.write_text(
        '<additional>\n'
        f'    <tlLogic id="{tls_id}" type="actuated" programID="actuated" offset="0">\n'
        '        <param key="detector-gap" value="2.0"/>\n'
        + "\n".join(phases) +
        '\n    </tlLogic>\n</additional>\n', encoding="utf-8")
    return out_file


def light_ranking(config: dict, level: str = "peak", seed: int = 1) -> list[dict]:
    """Every traffic light of the map, ranked by waiting time on its entering
    streets in the S1 run (why the agent controls the junction it controls)."""
    from src.scenarios.run_scenarios import scenarios_dir

    edgedata = scenarios_dir(config) / f"{level}_seed{seed}" / "S1_ground_only" / "edgedata.xml"
    wait: dict[str, float] = {}
    for e in ET.parse(edgedata).iter("edge") if edgedata.exists() else []:
        wait[e.get("id")] = wait.get(e.get("id"), 0.0) + float(e.get("waitingTime", 0))
    net = sumolib.net.readNet(str(net_file(config)), withPrograms=True)
    lights = []
    for tls in net.getTrafficLights():
        conns = tls.getConnections()
        edges = {c[0].getEdge() for c in conns}
        x, y = conns[0][0].getEdge().getToNode().getCoord()
        lon, lat = net.convertXY2LonLat(x, y)
        names = sorted({e.getName() for e in edges if e.getName()})
        lights.append({"id": tls.getID(), "name": " / ".join(names) or "Unnamed street",
                       "lat": round(lat, 6), "lon": round(lon, 6), "approaches": len(edges),
                       "waiting_veh_h": round(sum(wait.get(e.getID(), 0.0) for e in edges) / 3600, 2)})
    return sorted(lights, key=lambda l: -l["waiting_veh_h"])


def run_day(method: str, seed: int, routes: list[Path], vtypes_file: Path, config: dict,
            layout, model, work: Path, settings: dict) -> dict:
    duration = config["traffic"]["sim_duration_s"]
    run_dir = work / f"seed{seed}_{method}"
    run_dir.mkdir(parents=True, exist_ok=True)
    edgedata, tripinfo = run_dir / "edgedata.xml", run_dir / "tripinfo.xml"
    (run_dir / "detectors.xml").write_text(
        f'<additional><edgeData id="stats" period="{duration}" file="edgedata.xml" '
        f'excludeEmpty="true"/></additional>\n', encoding="utf-8")
    extra_files = [run_dir / "detectors.xml"]
    if method == "actuated":
        extra_files.append(actuated_program(net_file(config), layout.tls_id,
                                            run_dir / "actuated.xml"))
    cmd = sumo_command(net_file(config), routes, vtypes_file, seed, duration,
                       ["--tripinfo-output", str(tripinfo)])
    add = cmd.index("--additional-files") + 1
    cmd[add] = ",".join([cmd[add], *map(str, extra_files)])

    label = f"eval_{method}_{seed}"
    traci.start(cmd, label=label)
    conn = traci.getConnection(label)
    try:
        if method == "ai":
            control = Controller(conn, layout, settings["min_green_s"], settings["yellow_s"],
                                 settings["watch_exits"])
            step = settings["decision_every_s"]
            control.apply(0, step)
            while conn.simulation.getTime() < duration:
                action, _ = model.predict(control.observe(), deterministic=True)
                control.apply(int(action), conn.simulation.getTime() + step)
        else:
            if method == "actuated":
                assert conn.trafficlight.getProgram(layout.tls_id) == "actuated"
            while conn.simulation.getTime() < duration:
                conn.simulationStep(float(min(duration, conn.simulation.getTime() + 60)))
    finally:
        conn.close()

    # the junction and up to 150 m of every street leading into it (queues spill back)
    incoming = {lane.rsplit("_", 1)[0] for lane in layout.lanes}
    junction_wait = sum(float(e.get("waitingTime", 0)) for e in ET.parse(edgedata).iter("edge")
                        if e.get("id") in incoming)
    # vehicles counted once, on the lanes that stop at the junction
    entering = {lane.rsplit("_", 1)[0] for lane in layout.entering}
    junction_veh = sum(float(e.get("entered", 0)) for e in ET.parse(edgedata).iter("edge")
                       if e.get("id") in entering)
    trips = read_vehicle_trips(tripinfo)
    return {
        "seed": seed, "method": method,
        "junction_waiting_veh_h": junction_wait / 3600,
        "junction_wait_per_vehicle_s": junction_wait / max(junction_veh, 1),
        "network_waiting_veh_h": trips["waiting_time_s"].sum() / 3600,
        "mean_trip_time_s": trips["duration_s"].mean(),
        "mean_waiting_time_s": trips["waiting_time_s"].mean(),
        "finished_trips": len(trips),
    }


def main() -> None:
    from stable_baselines3 import DQN

    config = load_config()
    lights = config["traffic_lights"]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", default=lights["model"])
    args = parser.parse_args()

    out = run_dir(config, args.name)
    settings = run_settings(config, args.name)
    layout = read_layout(net_file(config), lights["junction"])
    model = DQN.load(out / "model.zip")
    first, last = lights["test_seeds"]
    vtypes_file, days = prepare_days(config, range(first, last + 1))
    print(f"Testing version {args.name} on days {first}-{last}")

    rows = []
    for seed, routes in days:
        for method in METHODS:
            row = run_day(method, seed, routes, vtypes_file, config, layout, model,
                          out / "eval", settings)
            rows.append(row)
            print(f"   seed {seed} {method:8s} junction wait {row['junction_waiting_veh_h']:5.2f} "
                  f"veh-h ({row['junction_wait_per_vehicle_s']:4.1f} s/veh), "
                  f"mean trip {row['mean_trip_time_s']:5.1f} s", flush=True)

    table = pd.DataFrame(rows)
    table.to_csv(out / "evaluation.csv", index=False)
    means = table.drop(columns="seed").groupby("method").mean().reindex(METHODS)
    print("\nMeans over the test days:")
    print(means.round(2).to_string())
    fixed = means.loc["fixed"]
    ranking = light_ranking(config)
    summary = {
        "junction": lights["junction"],
        "model": args.name,
        "lights": ranking,
        "settings": settings,
        "test_seeds": [s for s, _ in days],
        "methods": {m: {k: round(float(v), 3) for k, v in means.loc[m].items()} for m in METHODS},
        "change_vs_fixed_pct": {
            m: {k: round(100 * (means.loc[m, k] - fixed[k]) / fixed[k], 1)
                for k in ["junction_waiting_veh_h", "mean_trip_time_s", "network_waiting_veh_h"]}
            for m in ["actuated", "ai"]},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nSaved {out / 'evaluation.csv'} and summary.json")
    if args.name == lights["model"]:
        for name in ["evaluation.csv", "summary.json"]:
            shutil.copy(out / name, output_dir(config) / name)
        print("Copied to the dashboard (it is the config's version)")


if __name__ == "__main__":
    main()
