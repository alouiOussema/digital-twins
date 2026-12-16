"""Tests of the sequence data and the LSTM / GRU networks (no SUMO needed)."""

import numpy as np
import pandas as pd
import pytest

from src.congestion_prediction.sequence_models import (
    N_FEATURES, all_windows, build_arrays, make_windows, tabular_features, window_range,
)

STREETS = pd.DataFrame({"segment_id": ["a", "b", "unused"], "length_m": [100.0, 200.0, 50.0],
                        "speed_limit_ms": [10.0, 20.0, 10.0], "lanes": [1, 2, 1]})


def day(speeds_a: list[float]) -> pd.DataFrame:
    """One day of 10 minutes: street a at the given speeds, street b only at minute 0."""
    rows = [{"segment_id": "a", "interval_start_s": 60 * t, "vehicle_count": 3,
             "mean_speed_ms": v, "occupancy_pct": 10.0, "waiting_time_s": 5.0}
            for t, v in enumerate(speeds_a)]
    rows.append({"segment_id": "b", "interval_start_s": 0, "vehicle_count": 1,
                 "mean_speed_ms": 10.0, "occupancy_pct": 2.0, "waiting_time_s": 0.0})
    return pd.DataFrame(rows)


@pytest.fixture
def arrays():
    return build_arrays([day(list(range(10))), day([5.0] * 10)], STREETS,
                        duration_s=600, interval_s=60)


def test_unused_streets_are_dropped(arrays):
    assert arrays["segment_ids"] == ["a", "b"]
    assert arrays["dynamic"].shape == (2, 2, 10, 4)


def test_speed_ratio_and_empty_minutes(arrays):
    ratio = arrays["dynamic"][..., 0]
    assert ratio[0, 0, 4] == pytest.approx(0.4)        # street a, 4 m/s of 10
    assert ratio[0, 1, 0] == pytest.approx(0.5)        # street b, 10 m/s of 20
    assert ratio[0, 1, 5] == pytest.approx(1.0)        # no vehicle: free flow


def test_windows_never_see_the_future(arrays):
    history, horizons = 3, [2, 4]
    first, last = window_range(10, history, horizons)
    assert (first, last) == (2, 5)
    x, y = make_windows(arrays, np.array([0]), np.array([0]), np.array([4]), history, horizons)
    assert x.shape == (1, history, N_FEATURES)
    # inputs are minutes 2, 3, 4; targets are minutes 6 and 8
    assert x[0, :, 0] == pytest.approx([0.2, 0.3, 0.4])
    assert y[0] == pytest.approx([0.6, 0.8])


def test_all_windows_covers_every_street_and_minute(arrays):
    d, s, t = all_windows(arrays, [1], history=3, horizons=[2, 4])
    assert len(d) == 2 * 4                              # 2 streets x minutes 2..5
    assert set(t) == {2, 3, 4, 5} and set(d) == {1}


def test_tabular_features_keep_the_history(arrays):
    x, _ = make_windows(arrays, np.array([0]), np.array([0]), np.array([4]), 3, [2])
    tab = tabular_features(x)
    assert tab.shape == (1, N_FEATURES + 5)
    assert tab[0, 0] == pytest.approx(0.4)              # last speed ratio


@pytest.mark.parametrize("cell", ["lstm", "gru"])
def test_network_predicts_every_horizon(cell, arrays):
    torch = pytest.importorskip("torch")
    from src.congestion_prediction.sequence_models import make_network

    model = make_network(cell, n_horizons=2, hidden=8, layers=1)
    x, _ = make_windows(arrays, np.array([0, 1]), np.array([0, 0]), np.array([4, 4]), 3, [2, 4])
    out = model(torch.from_numpy(x))
    assert out.shape == (2, 2)
    assert torch.isfinite(out).all()


def test_neighbour_features_follow_the_network():
    from src.congestion_prediction.sequence_models import n_features

    # a -> b: b is downstream of a, a is upstream of b
    streets = STREETS.assign(upstream=[[], ["a"], []], downstream=[["b"], [], []])
    arrays = build_arrays([day(list(range(10)))], streets, 600, 60, neighbours=True)
    dyn = arrays["dynamic"]
    assert dyn.shape == (1, 2, 10, 8)
    a, b = 0, 1
    assert dyn[0, a, 0, 5] == pytest.approx(0.5)        # downstream of a = b's ratio
    assert dyn[0, a, 0, 6] == pytest.approx(0.5)        # slowest downstream
    assert dyn[0, a, 0, 4] == pytest.approx(1.0)        # nothing upstream: free flow
    assert dyn[0, b, 4, 4] == pytest.approx(0.4)        # upstream of b = a's ratio
    x, _ = make_windows(arrays, np.array([0]), np.array([b]), np.array([4]), 3, [2])
    assert x.shape[2] == n_features(True) == 12
