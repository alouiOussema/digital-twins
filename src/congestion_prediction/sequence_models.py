"""Sequence data and LSTM / GRU models for congestion forecasting.

The data of one simulated day becomes an array  [street, minute, feature].
A training example ("window") is one street at one moment:
    input   the last `history` minutes of that street      [history, N_FEATURES]
    target  its speed ratio 5, 10 and 15 minutes later       [n_horizons]
The speed ratio is speed / speed limit (1 = free flow, near 0 = jam).

Features of each minute (all scaled to roughly 0-1):
    measured on the street itself      0 speed_ratio  1 vehicles (log)
                                       2 occupancy    3 waiting time (log)
    neighbour streets (optional, v2)   4 upstream mean speed ratio
                                       5 downstream mean speed ratio
                                       6 slowest downstream speed ratio (a jam ahead spills back)
                                       7 vehicles arriving from upstream (log)
    then                               time of day (0 -> 1)
    fixed for the street               length (log), speed limit, lanes
Upstream = the streets that feed into this one; downstream = the ones it leads to
(read from the SUMO network).

The networks predict the CHANGE from the current speed ratio: "the speed stays
the same" is already a good guess, so they only learn the correction.
"""

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

N_DYNAMIC = 4        # features measured on the street every minute (0-3)
N_NEIGHBOUR = 4      # features from the neighbour streets (4-7)
N_STATIC = 3
N_FEATURES = N_DYNAMIC + 1 + N_STATIC    # without neighbours (v1): 8


def n_features(neighbours: bool) -> int:
    return N_FEATURES + (N_NEIGHBOUR if neighbours else 0)
EMPTY_RATIO = 1.0    # a street with no vehicles: free flow, as in prepare_data.py
MAX_RATIO = 1.5


# ---------------------------------------------------------------- data

def read_streets(net_file: Path) -> pd.DataFrame:
    """Length, speed limit, lanes and neighbours of every street, from the SUMO network."""
    sys.path.append(str(Path(os.environ["SUMO_HOME"]) / "tools"))
    import sumolib

    net = sumolib.net.readNet(str(net_file))
    return pd.DataFrame([{"segment_id": e.getID(), "length_m": e.getLength(),
                          "speed_limit_ms": e.getSpeed(), "lanes": e.getLaneNumber(),
                          "upstream": [i.getID() for i in e.getIncoming()],
                          "downstream": [o.getID() for o in e.getOutgoing()]}
                         for e in net.getEdges()])


def build_arrays(days: list[pd.DataFrame], streets: pd.DataFrame,
                 duration_s: int, interval_s: int, neighbours: bool = False) -> dict:
    """Turn per-minute street statistics into arrays.

    days: one DataFrame per simulated day (columns of collect_sequences.COLUMNS).
    Streets that never carry a vehicle are dropped: their speed never changes.
    neighbours: add the 4 neighbour features (streets needs upstream/downstream).
    Returns dynamic [day, street, minute, 4 or 8], static [street, 3], limits [street].
    """
    used = set().union(*(set(d["segment_id"]) for d in days))
    streets = streets[streets["segment_id"].isin(used)].reset_index(drop=True)
    row_of = pd.Series(np.arange(len(streets)), index=streets["segment_id"])
    limits = streets["speed_limit_ms"].to_numpy(dtype=np.float32)
    n_steps = duration_s // interval_s

    dynamic = np.zeros((len(days), len(streets), n_steps, N_DYNAMIC), dtype=np.float32)
    dynamic[..., 0] = EMPTY_RATIO   # missing = empty street at the speed limit
    for d, df in enumerate(days):
        df = df[df["segment_id"].isin(row_of.index)]
        s = row_of[df["segment_id"]].to_numpy()
        t = (df["interval_start_s"].to_numpy() // interval_s).astype(int)
        keep = t < n_steps
        s, t, df = s[keep], t[keep], df[keep]
        speed = df["mean_speed_ms"].fillna(pd.Series(limits[s], index=df.index)).to_numpy()
        dynamic[d, s, t, 0] = np.clip(speed / limits[s], 0, MAX_RATIO)
        dynamic[d, s, t, 1] = np.log1p(df["vehicle_count"].to_numpy()) / 3
        dynamic[d, s, t, 2] = df["occupancy_pct"].to_numpy() / 100
        dynamic[d, s, t, 3] = np.log1p(df["waiting_time_s"].to_numpy()) / 5

    if neighbours:
        dynamic = np.concatenate([dynamic, neighbour_features(dynamic, streets, row_of)],
                                 axis=3)

    static = np.stack([np.log(streets["length_m"].clip(lower=1)) / 7,
                       streets["speed_limit_ms"] / 20,
                       streets["lanes"] / 3], axis=1).astype(np.float32)
    return {"dynamic": dynamic, "static": static, "limits": limits,
            "segment_ids": streets["segment_id"].tolist(), "n_steps": n_steps}


def neighbour_features(dynamic: np.ndarray, streets: pd.DataFrame,
                       row_of: pd.Series) -> np.ndarray:
    """Upstream mean, downstream mean and downstream minimum speed ratio, and the
    vehicles arriving from upstream, for every street and minute: [day, street, minute, 4].
    A street with no neighbour on one side sees free flow (ratio 1) and no vehicles."""
    ratio, vehicles = dynamic[..., 0], dynamic[..., 1]
    out = np.zeros(dynamic.shape[:3] + (N_NEIGHBOUR,), dtype=np.float32)
    out[..., 0:3] = EMPTY_RATIO
    for s, (ups, downs) in enumerate(zip(streets["upstream"], streets["downstream"])):
        up = [row_of[u] for u in ups if u in row_of.index]
        down = [row_of[d] for d in downs if d in row_of.index]
        if up:
            out[:, s, :, 0] = ratio[:, up, :].mean(axis=1)
            out[:, s, :, 3] = vehicles[:, up, :].mean(axis=1)
        if down:
            out[:, s, :, 1] = ratio[:, down, :].mean(axis=1)
            out[:, s, :, 2] = ratio[:, down, :].min(axis=1)
    return out


def window_range(n_steps: int, history: int, horizons: list[int]) -> tuple[int, int]:
    """First and last minute a window can end at (it needs history before, horizon after)."""
    return history - 1, n_steps - 1 - max(horizons)


def make_windows(arrays: dict, day: np.ndarray, street: np.ndarray, t_end: np.ndarray,
                 history: int, horizons: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """Inputs [n, history, N_FEATURES] and targets [n, n_horizons] for the given windows.

    Each target is strictly after the last input minute: no future data leaks in.
    """
    steps = t_end[:, None] + np.arange(-history + 1, 1)                 # [n, history]
    dyn = arrays["dynamic"][day[:, None], street[:, None], steps]      # [n, history, 4]
    time = (steps / arrays["n_steps"]).astype(np.float32)[..., None]
    static = np.broadcast_to(arrays["static"][street][:, None, :],
                             (len(street), history, N_STATIC))
    x = np.concatenate([dyn, time, static], axis=2)
    y = arrays["dynamic"][day[:, None], street[:, None],
                          t_end[:, None] + np.asarray(horizons), 0]
    return x, y


def all_windows(arrays: dict, days: list[int], history: int,
                horizons: list[int]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every (day, street, end minute) combination of the given days."""
    first, last = window_range(arrays["n_steps"], history, horizons)
    n_streets = arrays["dynamic"].shape[1]
    grid = np.array(np.meshgrid(days, np.arange(n_streets), np.arange(first, last + 1),
                                indexing="ij")).reshape(3, -1)
    return grid[0], grid[1], grid[2]


def random_windows(arrays: dict, days: list[int], n: int, history: int,
                   horizons: list[int], rng: np.random.Generator):
    first, last = window_range(arrays["n_steps"], history, horizons)
    return (rng.choice(days, n), rng.integers(0, arrays["dynamic"].shape[1], n),
            rng.integers(first, last + 1, n))


def tabular_features(x: np.ndarray) -> np.ndarray:
    """The same history, flattened for random forest / gradient boosting:
    the last minute in full, plus the recent speed ratios and their trend."""
    ratio = x[:, :, 0]
    recent = min(5, ratio.shape[1])     # up to 5 minutes, if the history is that long
    return np.column_stack([
        x[:, -1, :],                    # every feature of the last minute
        ratio[:, -2], ratio[:, -3],     # the two minutes before
        ratio[:, -recent:].mean(axis=1),
        ratio.mean(axis=1),             # whole history
        ratio[:, -1] - ratio[:, -recent],   # recent trend
    ])


# ---------------------------------------------------------------- models

def make_network(cell: str, n_horizons: int, n_inputs: int = N_FEATURES, hidden: int = 64,
                 layers: int = 2, dropout: float = 0.1):
    """An LSTM or GRU that reads a street's recent history and predicts its speed ratio."""
    import torch
    from torch import nn

    rnn_class = {"lstm": nn.LSTM, "gru": nn.GRU}[cell]

    class SequenceForecaster(nn.Module):
        def __init__(self):
            super().__init__()
            self.cell = cell
            self.rnn = rnn_class(n_inputs, hidden, num_layers=layers, batch_first=True,
                                 dropout=dropout if layers > 1 else 0.0)
            self.head = nn.Sequential(nn.Linear(hidden, hidden), nn.ReLU(),
                                      nn.Linear(hidden, n_horizons))

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            out, _ = self.rnn(x)                       # [batch, history, hidden]
            change = self.head(out[:, -1, :])          # read the last minute's state
            current = x[:, -1, 0:1]                    # current speed ratio
            return current + change                    # [batch, n_horizons]

    return SequenceForecaster()
