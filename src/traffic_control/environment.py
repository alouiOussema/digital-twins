"""The junction as a learning environment (Gymnasium interface).

SUMO plays a whole hour of Cergy traffic. Every few seconds the agent looks at
the queues on the roads entering ONE junction and chooses which green to show.
All the other traffic lights keep their normal fixed plans.

    observation  current green (one-hot), whether the minimum green is over,
                 and for each incoming lane: stopped vehicles and all vehicles
                 on its approach (the lane and up to 150 m of the streets
                 feeding it), each divided by what the approach can hold.
                 With watch_exits, also the same two numbers for each lane
                 LEAVING the junction (it and up to 150 m after it): the agent
                 then sees when a street it would send cars to is already full.
    action       index of the green phase to show next (same green = keep it)
    reward       minus the number of stopped vehicles on the approaches (divided
                 by 100). Summed over an hour, it is minus the total waiting time
                 the light caused, which is exactly what evaluate_lights.py measures.
                 With watch_exits, the stopped vehicles on the exits count too,
                 so sending cars into a blocked street is punished.

Changing green always goes through an amber of `yellow_s` seconds, and a green
is kept at least `min_green_s` seconds: the agent cannot make unsafe switches.
"""

import itertools
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import gymnasium as gym
import numpy as np

sys.path.append(os.path.join(os.environ["SUMO_HOME"], "tools"))
import sumolib  # noqa: E402  (shipped with SUMO, not a pip package)
import traci  # noqa: E402

VEHICLE_SPACE_M = 7.5          # a stopped car plus the gap behind it
_labels = itertools.count()    # each SUMO run gets its own traci connection name


APPROACH_M = 150              # how far back from the stop line the agent looks


@dataclass
class JunctionLayout:
    """What the agent needs to know about the junction, read from the map."""
    tls_id: str
    greens: list[str]          # the signal states of the green phases
    entering: list[str]        # the lanes that stop at the junction's stop lines
    approaches: list[list[str]]  # per entering lane: it and the lanes feeding it, up to APPROACH_M
    capacity: np.ndarray       # vehicles each approach can hold
    exiting: list[str]         # the lanes the junction sends vehicles to
    departures: list[list[str]]  # per exiting lane: it and the lanes after it, up to APPROACH_M
    exit_capacity: np.ndarray  # vehicles each departure can hold

    @property
    def lanes(self) -> list[str]:
        """Every lane watched, once (an upstream lane can feed two approaches)."""
        return sorted({lane for approach in self.approaches for lane in approach})

    @property
    def exit_lanes(self) -> list[str]:
        """Every lane watched after the junction, once."""
        return sorted({lane for departure in self.departures for lane in departure})


def _upstream(lane, distance_m: float, downstream: bool = False) -> list:
    """The lane and the lanes leading into it, walking back distance_m metres
    (or the lanes it leads to, walking forward, with downstream=True).
    Entering lanes are often only 10-20 m long here: queues spill further back."""
    found, frontier = {lane.getID(): lane}, [(lane, lane.getLength())]
    while frontier:
        current, covered = frontier.pop()
        if covered >= distance_m:
            continue
        neighbours = ([c.getToLane() for c in current.getOutgoing()] if downstream
                      else current.getIncoming())
        for previous in neighbours:
            if previous.getID() not in found and not previous.getID().startswith(":"):
                found[previous.getID()] = previous
                frontier.append((previous, covered + previous.getLength()))
    return list(found.values())


def read_layout(net_file: Path, tls_id: str) -> JunctionLayout:
    net = sumolib.net.readNet(str(net_file), withPrograms=True)
    tls = net.getTLS(tls_id)
    program = next(iter(tls.getPrograms().values()))
    greens = [p.state for p in program.getPhases()
              if "y" not in p.state.lower() and any(c in "Gg" for c in p.state)]
    entering = sorted({conn[0].getID() for conn in tls.getConnections()})
    approaches, capacity = [], []
    for lane_id in entering:
        lanes = _upstream(net.getLane(lane_id), APPROACH_M)
        approaches.append(sorted(l.getID() for l in lanes))
        capacity.append(max(1.0, sum(l.getLength() for l in lanes) / VEHICLE_SPACE_M))
    exiting = sorted({conn[1].getID() for conn in tls.getConnections()})
    departures, exit_capacity = [], []
    for lane_id in exiting:
        lanes = _upstream(net.getLane(lane_id), APPROACH_M, downstream=True)
        departures.append(sorted(l.getID() for l in lanes))
        exit_capacity.append(max(1.0, sum(l.getLength() for l in lanes) / VEHICLE_SPACE_M))
    return JunctionLayout(tls_id, greens, entering, approaches, np.array(capacity),
                          exiting, departures, np.array(exit_capacity))


def amber(current: str, following: str) -> str:
    """Signal state between two greens: links losing their green turn amber."""
    return "".join("y" if c in "Gg" and n not in "Gg" else c
                   for c, n in zip(current, following))


def sumo_command(net_file: Path, route_files: list[Path], vtypes_file: Path, seed: int,
                 end_s: int, extra: list[str] | None = None) -> list[str]:
    """Same SUMO options as the scenarios (see simulate_traffic.run_sumo)."""
    return [
        "sumo", "--net-file", str(net_file),
        "--route-files", ",".join(str(f) for f in route_files),
        "--additional-files", str(vtypes_file),
        "--begin", "0", "--end", str(end_s), "--seed", str(seed),
        "--time-to-teleport", "300", "--ignore-route-errors",
        "--no-step-log", "--no-warnings",
        *(extra or []),
    ]


class Controller:
    """Drives one junction inside a running SUMO: the safety rules live here,
    so training and evaluation apply exactly the same ones."""

    def __init__(self, conn, layout: JunctionLayout, min_green_s: int, yellow_s: int,
                 watch_exits: bool = False):
        self.conn, self.layout = conn, layout
        self.min_green_s, self.yellow_s = min_green_s, yellow_s
        self.watch_exits = watch_exits
        self.green = 0
        self.green_since = conn.simulation.getTime()
        conn.trafficlight.setRedYellowGreenState(layout.tls_id, layout.greens[0])

    def can_switch(self) -> bool:
        return self.conn.simulation.getTime() - self.green_since >= self.min_green_s

    def apply(self, action: int, until_s: float) -> None:
        """Show green `action` (through amber if it changes), then run to until_s."""
        conn, tls = self.conn, self.layout.tls_id
        if action != self.green and self.can_switch():
            following = self.layout.greens[action]
            conn.trafficlight.setRedYellowGreenState(
                tls, amber(self.layout.greens[self.green], following))
            conn.simulationStep(conn.simulation.getTime() + self.yellow_s)
            conn.trafficlight.setRedYellowGreenState(tls, following)
            self.green, self.green_since = action, conn.simulation.getTime()
        if until_s > conn.simulation.getTime():
            conn.simulationStep(float(until_s))

    def _counts(self, groups: list[list[str]], capacity: np.ndarray) -> list[np.ndarray]:
        """Stopped and present vehicles of each group of lanes, divided by its capacity."""
        lane = self.conn.lane
        every = {l for group in groups for l in group}
        halted_by_lane = {l: lane.getLastStepHaltingNumber(l) for l in every}
        present_by_lane = {l: lane.getLastStepVehicleNumber(l) for l in every}
        halted = np.array([sum(halted_by_lane[l] for l in g) for g in groups]) / capacity
        present = np.array([sum(present_by_lane[l] for l in g) for g in groups]) / capacity
        return [np.clip(halted, 0, 1), np.clip(present, 0, 1)]

    def observe(self) -> np.ndarray:
        phase = np.zeros(len(self.layout.greens))
        phase[self.green] = 1.0
        parts = [phase, [float(self.can_switch())],
                 *self._counts(self.layout.approaches, self.layout.capacity)]
        if self.watch_exits:
            parts += self._counts(self.layout.departures, self.layout.exit_capacity)
        return np.concatenate(parts).astype(np.float32)

    def stopped(self) -> int:
        """Stopped vehicles on all the approaches (each lane counted once),
        and on the exits too with watch_exits."""
        lanes = set(self.layout.lanes)
        if self.watch_exits:
            lanes |= set(self.layout.exit_lanes)
        return sum(self.conn.lane.getLastStepHaltingNumber(l) for l in lanes)


def observation_size(layout: JunctionLayout, watch_exits: bool) -> int:
    return (len(layout.greens) + 1 + 2 * len(layout.approaches)
            + (2 * len(layout.departures) if watch_exits else 0))


class JunctionEnv(gym.Env):
    """One episode = one simulated hour, on a day picked from `days`.

    days: list of (seed, route_files) prepared beforehand (see train_lights.py).
    """

    metadata = {"render_modes": []}

    def __init__(self, net_file: Path, vtypes_file: Path, layout: JunctionLayout,
                 days: list[tuple[int, list[Path]]], duration_s: int,
                 decision_every_s: int, min_green_s: int, yellow_s: int,
                 watch_exits: bool = False):
        super().__init__()
        self.net_file, self.vtypes_file, self.layout = net_file, vtypes_file, layout
        self.days, self.duration_s = days, duration_s
        self.decision_every_s, self.min_green_s, self.yellow_s = decision_every_s, min_green_s, yellow_s
        self.watch_exits = watch_exits
        self.action_space = gym.spaces.Discrete(len(layout.greens))
        self.observation_space = gym.spaces.Box(
            0.0, 1.0, (observation_size(layout, watch_exits),), dtype=np.float32)
        self.conn = None
        self.label = f"junction{next(_labels)}"

    def reset(self, *, seed=None, options=None):
        super().reset(seed=seed)
        self.close()
        day_seed, routes = self.days[self.np_random.integers(len(self.days))]
        traci.start(sumo_command(self.net_file, routes, self.vtypes_file, day_seed,
                                 self.duration_s), label=self.label)
        self.conn = traci.getConnection(self.label)
        self.control = Controller(self.conn, self.layout, self.min_green_s, self.yellow_s,
                                  self.watch_exits)
        self.control.apply(0, self.decision_every_s)
        return self.control.observe(), {"day": day_seed}

    def step(self, action):
        now = self.conn.simulation.getTime()
        self.control.apply(int(action), now + self.decision_every_s)
        reward = -self.control.stopped() / 100.0
        done = self.conn.simulation.getTime() >= self.duration_s
        return self.control.observe(), reward, done, False, {}

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None
