"""Tests of the dashboard calculations and sample data (no database needed).

Run inside the container:
    python -m pytest tests/test_dashboard.py -v
"""

import pandas as pd
import pytest

from src.dashboard import analysis as an
from src.dashboard.data import SampleSource


def make_indicators(rows):
    return pd.DataFrame(rows, columns=["scenario", "seed", "indicator", "value"])


def test_parse_notes():
    assert an.parse_notes("scenario run, level=peak, seed=3") == ("peak", 3)
    assert an.parse_notes("connection test") == (None, None)
    assert an.parse_notes(None) == (None, None)


def test_summary_averages_over_seeds():
    ind = make_indicators([
        ("S1_ground_only", 1, "mean_travel_time_s", 400),
        ("S1_ground_only", 2, "mean_travel_time_s", 420),
        ("S2_ground_drones", 1, "mean_travel_time_s", 380),
    ])
    summary = an.scenario_summary(ind).set_index(["scenario", "indicator"])
    assert summary.loc[("S1_ground_only", "mean_travel_time_s"), "mean"] == 410
    assert summary.loc[("S1_ground_only", "mean_travel_time_s"), "seeds"] == 2
    # one seed only: no spread, not NaN
    assert summary.loc[("S2_ground_drones", "mean_travel_time_s"), "std"] == 0


def test_table_orders_scenarios_and_change_vs_s1():
    ind = make_indicators([
        ("S3_ai_optimized", 1, "mean_travel_time_s", 300),
        ("S1_ground_only", 1, "mean_travel_time_s", 400),
        ("S2_ground_drones", 1, "mean_travel_time_s", 360),
        ("S1_ground_only", 1, "deliveries_by_drone", 0),
        ("S2_ground_drones", 1, "deliveries_by_drone", 50),
    ])
    table = an.summary_table(an.scenario_summary(ind))
    assert list(table.columns) == ["S1_ground_only", "S2_ground_drones", "S3_ai_optimized"]
    changes = an.change_vs_baseline(table)
    assert changes.loc["mean_travel_time_s", "S2_ground_drones"] == pytest.approx(-10)
    assert changes.loc["mean_travel_time_s", "S3_ai_optimized"] == pytest.approx(-25)
    # baseline is 0: a percentage change would be meaningless
    assert pd.isna(changes.loc["deliveries_by_drone", "S2_ground_drones"])


def test_is_improvement_respects_direction():
    assert an.is_improvement("mean_travel_time_s", -5) is True
    assert an.is_improvement("mean_travel_time_s", 5) is False
    assert an.is_improvement("deliveries_completed", 5) is True
    assert an.is_improvement("mean_travel_time_s", 0) is None


def test_congestion_band_thresholds():
    assert an.congestion_band(1.0) == "Free flow"
    assert an.congestion_band(0.6) == "Moderate"
    assert an.congestion_band(0.3) == "Congested"
    assert an.congestion_band(0.1) == "Jam"
    assert an.congestion_band(float("nan")) == "No data"


def test_street_congestion_keeps_streets_without_traffic():
    segments = pd.DataFrame({"segment_id": ["a", "b"], "name": [None, None],
                             "speed_limit_ms": [10.0, 10.0], "shape": [[], []]})
    traffic = pd.DataFrame({"segment_id": ["a"], "interval_start_s": [0],
                            "mean_speed_ms": [2.0], "vehicle_count": [5],
                            "waiting_time_s": [30.0]})
    streets = an.street_congestion(traffic, segments, 0).set_index("segment_id")
    assert streets.loc["a", "band"] == "Jam"
    assert streets.loc["b", "band"] == "No data"


def test_decision_scores_rank_best_first():
    table = pd.DataFrame({
        "S1_ground_only": {"mean_delivery_time_s": 450, "deliveries_completed": 300},
        "S2_ground_drones": {"mean_delivery_time_s": 370, "deliveries_completed": 290},
        "S3_ai_optimized": {"mean_delivery_time_s": 320, "deliveries_completed": 310},
    })
    scores = an.decision_scores(table, {"mean_delivery_time_s": 1})
    assert list(scores["scenario"]) == ["S3_ai_optimized", "S2_ground_drones", "S1_ground_only"]
    assert scores["score"].iloc[0] == pytest.approx(100)
    assert scores["score"].iloc[-1] == pytest.approx(0)

    # higher is better for deliveries_completed
    scores = an.decision_scores(table, {"deliveries_completed": 1})
    assert scores["scenario"].iloc[0] == "S3_ai_optimized"
    assert scores["scenario"].iloc[-1] == "S2_ground_drones"


def test_decision_scores_ignore_zero_weights_and_ties():
    table = pd.DataFrame({"S1_ground_only": {"vehicle_km": 10.0},
                          "S2_ground_drones": {"vehicle_km": 10.0}})
    scores = an.decision_scores(table, {"vehicle_km": 2, "mean_travel_time_s": 0})
    assert (scores["score"] == 100).all()


def test_sample_data_follows_the_data_contract():
    source = SampleSource()
    runs = source.scenario_runs()
    # the sample covers S1, S2 and S3 only, all of them known to the dashboard
    assert set(runs["scenario"]) == set(SampleSource.SCENARIOS)
    assert set(SampleSource.SCENARIOS) <= set(an.SCENARIOS)
    assert runs["seed"].notna().all() and (runs["level"] == "peak").all()

    ind = source.indicators()
    assert set(ind["indicator"]) <= set(an.INDICATORS)

    segments = source.segments()
    assert segments["segment_id"].is_unique
    assert (segments["length_m"] > 0).all()

    s1 = int(runs.loc[runs["scenario"] == "S1_ground_only", "run_id"].iloc[0])
    s3 = int(runs.loc[runs["scenario"] == "S3_ai_optimized", "run_id"].iloc[0])
    traffic = source.traffic(s3)
    assert set(traffic["segment_id"]) <= set(segments["segment_id"])
    assert (traffic["interval_end_s"] > traffic["interval_start_s"]).all()
    assert traffic["occupancy_pct"].between(0, 100).all()

    assert source.drone_missions(s1).empty          # no drones in S1
    missions, positions = source.drone_missions(s3), source.drone_positions(s3)
    assert set(missions["status"]) <= {"completed", "rejected"}
    rejected = missions[missions["status"] == "rejected"]
    assert rejected["reject_reason"].notna().all()
    assert not positions.duplicated(["mission_id", "t_s"]).any()
    assert set(positions["mission_id"]) <= set(missions["mission_id"])
