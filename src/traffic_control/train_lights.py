"""Train the AI traffic light (reinforcement learning, DQN).

The agent learns on 20 simulated peak hours (seeds 101-120), never on the
test days 1-5 used by the scenarios and by evaluate_lights.py. Each day's
traffic is made exactly like the scenarios' (same generator, same settings).

Each trained version has its own name and folder, so versions can be compared:
    v1  sees only the roads entering the junction, greens of at least 10 s
    v2  also sees the roads leaving it (watch_exits), greens of at least 10 s
    v3  like v2, with greens of at least 5 s, the same rule as the sensor light

Run it from the project root, inside the container:
    python -m src.traffic_control.train_lights                       # config's version, 30-40 min
    python -m src.traffic_control.train_lights --name v3 --min-green 5
    python -m src.traffic_control.train_lights --name try --steps 5000   # quick check

Output (ignored by Git), in generated/traffic_lights/runs/<name>/:
    model.zip             the trained agent
    settings.json         what it sees and the rules it was trained with
    training.monitor.csv  reward and length of every training episode
"""

import argparse
import json
import time
from pathlib import Path

from src.ground_traffic.simulate_traffic import VEHICLE_TYPES, generate_trips
from src.shared.settings import PROJECT_ROOT, load_config


def output_dir(config: dict) -> Path:
    out = PROJECT_ROOT / config["paths"]["generated"] / "traffic_lights"
    out.mkdir(parents=True, exist_ok=True)
    return out


def run_dir(config: dict, name: str) -> Path:
    out = output_dir(config) / "runs" / name
    out.mkdir(parents=True, exist_ok=True)
    return out


def run_settings(config: dict, name: str) -> dict:
    """The settings a version was trained with (v1 predates settings.json)."""
    file = output_dir(config) / "runs" / name / "settings.json"
    if file.exists():
        return json.loads(file.read_text(encoding="utf-8"))
    lights = config["traffic_lights"]
    return {"name": name, "watch_exits": False, "min_green_s": lights["min_green_s"],
            "decision_every_s": lights["decision_every_s"], "yellow_s": lights["yellow_s"],
            "train_seeds": lights["train_seeds"], "train_steps": lights["train_steps"]}


def net_file(config: dict) -> Path:
    return PROJECT_ROOT / config["paths"]["city_map"] / "city.net.xml"


def prepare_days(config: dict, seeds: range, level: str = "peak") -> tuple[Path, list]:
    """Traffic for each seed (made once, then reused): (vtypes_file, [(seed, routes)])."""
    traffic = config["traffic"]
    base = output_dir(config) / "days"
    base.mkdir(exist_ok=True)
    vtypes_file = base / "vtypes.xml"
    vtypes_file.write_text(VEHICLE_TYPES, encoding="utf-8")
    days = []
    for seed in seeds:
        day_dir = base / f"{level}_seed{seed}"
        routes = [day_dir / "trips_car.xml", day_dir / "trips_delivery_van.xml"]
        if not all(r.exists() for r in routes):
            day_dir.mkdir(exist_ok=True)
            routes = generate_trips(net_file(config), day_dir, vtypes_file,
                                    traffic["sim_duration_s"], traffic["vehicle_every_s"][level],
                                    traffic.get("delivery_van_share", 0.15), seed)
        days.append((seed, routes))
    return vtypes_file, days


def make_env(config: dict, days: list, vtypes_file: Path, settings: dict):
    from src.traffic_control.environment import JunctionEnv, read_layout

    layout = read_layout(net_file(config), config["traffic_lights"]["junction"])
    return JunctionEnv(net_file(config), vtypes_file, layout, days,
                       config["traffic"]["sim_duration_s"], settings["decision_every_s"],
                       settings["min_green_s"], settings["yellow_s"], settings["watch_exits"])


def main() -> None:
    from stable_baselines3 import DQN
    from stable_baselines3.common.monitor import Monitor

    config = load_config()
    lights = config["traffic_lights"]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", default=lights["model"])
    parser.add_argument("--steps", type=int, default=lights["train_steps"])
    parser.add_argument("--min-green", type=int, default=lights["min_green_s"])
    parser.add_argument("--no-exits", action="store_true",
                        help="see only the entering roads, like v1")
    args = parser.parse_args()

    settings = {"name": args.name, "watch_exits": not args.no_exits,
                "min_green_s": args.min_green, "decision_every_s": lights["decision_every_s"],
                "yellow_s": lights["yellow_s"], "train_seeds": lights["train_seeds"],
                "train_steps": args.steps}
    first, last = lights["train_seeds"]
    print(f"Preparing training traffic (seeds {first}-{last})...")
    vtypes_file, days = prepare_days(config, range(first, last + 1))

    out = run_dir(config, args.name)
    (out / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    env = Monitor(make_env(config, days, vtypes_file, settings), str(out / "training"))
    layout = env.unwrapped.layout
    print(f"Version {args.name}: junction {layout.tls_id[:40]}...: {len(layout.greens)} greens, "
          f"{len(layout.lanes)} lanes before it, "
          f"{len(layout.exit_lanes) if settings['watch_exits'] else 0} after it, "
          f"greens of at least {settings['min_green_s']} s")

    model = DQN(
        "MlpPolicy", env, seed=0, verbose=0,
        learning_rate=1e-3, buffer_size=50_000, learning_starts=2_000,
        batch_size=64, gamma=0.99, train_freq=4, target_update_interval=1_000,
        exploration_fraction=0.3, exploration_final_eps=0.02,
        policy_kwargs={"net_arch": [64, 64]},
    )
    started = time.time()
    print(f"Training for {args.steps} decisions "
          f"(one simulated hour = {config['traffic']['sim_duration_s'] // lights['decision_every_s']})...")
    model.learn(total_timesteps=args.steps, progress_bar=False, log_interval=None,
                callback=_ProgressPrinter(every=10_000))
    env.close()
    model.save(out / "model.zip")
    print(f"Saved {out / 'model.zip'} after {(time.time() - started) / 60:.1f} min")


def _ProgressPrinter(every: int):
    from stable_baselines3.common.callbacks import BaseCallback

    class Printer(BaseCallback):
        def _on_step(self) -> bool:
            if self.num_timesteps % every == 0:
                rewards = [e["r"] for e in self.model.ep_info_buffer]
                mean = sum(rewards) / len(rewards) if rewards else float("nan")
                print(f"   {self.num_timesteps} decisions, mean episode reward "
                      f"(last {len(rewards)}): {mean:.1f}", flush=True)
            return True

    return Printer()


if __name__ == "__main__":
    main()
