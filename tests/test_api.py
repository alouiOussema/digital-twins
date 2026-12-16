"""Tests of the dashboard API, on the sample data (no database needed).

Run inside the container:
    python -m pytest tests/test_api.py -v
"""

import os

os.environ["DASHBOARD_DATA"] = "sample"

from fastapi.testclient import TestClient  # noqa: E402

from src.api import main  # noqa: E402

client = TestClient(main.app)


def test_meta_describes_the_frame():
    data = client.get("/api/meta").json()
    assert data["source"] == "sample"
    assert [s["id"] for s in data["scenarios"]] == [
        "S1_ground_only", "S2_ground_drones", "S3_ai_optimized"]
    assert data["levels"] == ["peak"]
    assert data["hubs"] and "mean_delivery_time_s" in data["indicators"]


def test_summary_has_means_and_changes():
    data = client.get("/api/summary", params={"level": "peak"}).json()
    assert data["seeds"] == [1, 2, 3, 4, 5]
    row = next(r for r in data["indicators"] if r["indicator"] == "mean_travel_time_s")
    s1, s3 = row["values"]["S1_ground_only"], row["values"]["S3_ai_optimized"]
    assert s1["seeds"] == 5 and s1["change_pct"] is None
    assert s3["change_pct"] < 0          # S3 is faster in the sample data
    # missing values are sent as null, never NaN (which is not valid JSON)
    drone = next(r for r in data["indicators"] if r["indicator"] == "mean_drone_delivery_time_s")
    assert drone["values"]["S1_ground_only"]["mean"] is None


def test_unknown_level_is_404():
    assert client.get("/api/summary", params={"level": "night"}).status_code == 404


def test_traffic_and_drones_of_a_run():
    runs = client.get("/api/summary").json()["runs"]
    s3 = next(r["run_id"] for r in runs if r["scenario"] == "S3_ai_optimized")
    traffic = client.get(f"/api/runs/{s3}/traffic").json()
    assert traffic["interval_s"] == 300
    first = traffic["ratios"][str(traffic["intervals"][0])]
    assert all(0 <= v <= 1 for v in first.values())
    assert len(traffic["timeline"]) == len(traffic["intervals"])

    drones = client.get(f"/api/runs/{s3}/drones").json()
    assert drones["flights"]
    flight = drones["flights"][0]
    assert len(flight["t"]) == len(flight["lat"]) == len(flight["alt"])

    s1 = next(r["run_id"] for r in runs if r["scenario"] == "S1_ground_only")
    assert client.get(f"/api/runs/{s1}/drones").json() == {"missions": [], "flights": []}


def test_models_best_first():
    data = client.get("/api/models").json()
    assert data["best"] == data["models"][0]["model_name"]
    assert any(m["model_name"] == "baseline" for m in data["models"])
    preds = client.get(f"/api/models/{data['best']}/predictions", params={"limit": 200}).json()
    assert len(preds) == 200


def test_decision_follows_the_weights():
    only_delivery = client.get("/api/decision", params={
        "mean_travel_time_s": 0, "congested_street_intervals_pct": 0,
        "mean_delivery_time_s": 5, "vehicle_km": 0}).json()
    scores = only_delivery["scores"]
    assert scores[0]["scenario"] == "S3_ai_optimized"
    assert scores[0]["score"] == 100 and scores[-1]["score"] == 0
    # weights are kept between 0 and 5
    clipped = client.get("/api/decision", params={"vehicle_km": 50}).json()
    assert clipped["weights"]["vehicle_km"] == 5


def test_forecasting_scores_per_horizon():
    data = client.get("/api/forecasting").json()
    assert data["horizons"] == [5, 10, 15]
    names = {m["model_name"] for m in data["models"]}
    assert {"gru_v2", "lstm_v2", "baseline_seq"} <= names
    gru = next(m for m in data["models"] if m["model_name"] == "gru_v2")
    assert [s["horizon_min"] for s in gru["scores"]] == [5, 10, 15]
    assert all(s["MAE"] > 0 for s in gru["scores"])
    assert any(c["model_name"] == "gru_v2" and c["epoch"] == 1 for c in data["curves"])


def test_models_endpoint_leaves_out_the_sequence_models():
    names = {m["model_name"] for m in client.get("/api/models").json()["models"]}
    assert not any(n.endswith("_seq") or n.startswith(("gru", "lstm")) for n in names)
