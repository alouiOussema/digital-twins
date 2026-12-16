"""Forecast street speeds with the congestion model, and use them for routing.

The forecast answers: "at peak hour, how fast will each street be in each
5-minute interval?". It is built from the collected peak-hour runs:
    1. average the traffic of each street in each interval over all peak runs
       (a "typical peak hour")
    2. feed it to the trained model, which predicts the speed of the NEXT interval

The forecast is then used in two ways (scenario S3):
    - SUMO weight file: vehicles choose routes that avoid streets predicted slow
    - travel-time graph: estimate how long a van would take for a delivery

Needs the files made by prepare_data and train_model (generated/ml/).
"""

import xml.etree.ElementTree as ET
from pathlib import Path

import joblib
import networkx as nx
import pandas as pd

from src.congestion_prediction.prepare_data import FEATURES, dataset_path

MIN_SPEED_MS = 0.5   # never forecast a full stop: it would make a street "infinitely" slow


def build_forecast(net, model_name: str, duration_s: int, interval_s: int,
                   level: str = "peak", tamper=None) -> pd.DataFrame:
    """Forecast speed of every street, in every interval.

    tamper: if given, tamper(readings) -> readings changes the street readings
        before they reach the model (attacks and their repair, src/security/).
    Returns a DataFrame: segment_id, interval_start_s, speed_ms, traveltime_s.
    """
    data_file = dataset_path()
    model_file = data_file.parent / f"{model_name}.joblib"
    for f in (data_file, model_file):
        if not f.exists():
            raise FileNotFoundError(f"{f} not found: run prepare_data and train_model first")

    data = pd.read_csv(data_file)
    data = data[data["level"] == level]
    # A typical day: mean of each feature, per street and interval
    profile = data.groupby(["segment_id", "interval_start_s"], as_index=False)[FEATURES].mean()
    if tamper is not None:
        profile = tamper(profile)

    model = joblib.load(model_file)
    predicted = profile[["segment_id"]].copy()
    predicted["interval_start_s"] = profile["interval_start_s"] + interval_s
    predicted["speed_ms"] = model.predict(profile[FEATURES])
    # The first interval has nothing before it: use the observed average
    first = profile[profile["interval_start_s"] == 0][["segment_id", "interval_start_s", "speed_ms"]]
    forecast = pd.concat([first, predicted[predicted["interval_start_s"] < duration_s]])

    # Streets never used in the data: assume free flow at the speed limit
    edges = pd.DataFrame([{"segment_id": e.getID(), "length_m": e.getLength(),
                           "speed_limit_ms": e.getSpeed()} for e in net.getEdges()])
    grid = pd.MultiIndex.from_product(
        [edges["segment_id"], range(0, duration_s, interval_s)],
        names=["segment_id", "interval_start_s"]).to_frame(index=False)
    forecast = (grid.merge(forecast, on=["segment_id", "interval_start_s"], how="left")
                    .merge(edges, on="segment_id"))
    forecast["speed_ms"] = (forecast["speed_ms"].fillna(forecast["speed_limit_ms"])
                            .clip(lower=MIN_SPEED_MS))
    forecast["traveltime_s"] = forecast["length_m"] / forecast["speed_ms"]
    return forecast[["segment_id", "interval_start_s", "speed_ms", "traveltime_s"]]


def write_weight_file(forecast: pd.DataFrame, out_file: Path, interval_s: int) -> Path:
    """Write the forecast in SUMO's format (--weight-files): travel time per street."""
    root = ET.Element("meandata")
    for start, group in forecast.groupby("interval_start_s"):
        interval = ET.SubElement(root, "interval", begin=str(start), end=str(start + interval_s))
        for row in group.itertuples():
            ET.SubElement(interval, "edge", id=row.segment_id,
                          traveltime=f"{row.traveltime_s:.2f}")
    ET.ElementTree(root).write(out_file, encoding="utf-8", xml_declaration=True)
    return out_file


class TravelTimeEstimator:
    """Estimates how long a vehicle needs from one street to another,
    using the forecast travel times of the interval in which it leaves."""

    def __init__(self, net, forecast: pd.DataFrame, interval_s: int):
        self.interval_s = interval_s
        self.times = {(r.segment_id, r.interval_start_s): r.traveltime_s
                      for r in forecast.itertuples()}
        self.last_interval = int(forecast["interval_start_s"].max())
        self.graph = nx.DiGraph()
        for edge in net.getEdges():
            for next_edge in edge.getOutgoing():
                self.graph.add_edge(edge.getID(), next_edge.getID())

    def estimate(self, from_edge: str, to_edge: str, depart_s: float) -> float | None:
        interval = min(int(depart_s // self.interval_s) * self.interval_s, self.last_interval)

        def cost(_u, v, _data):
            return self.times[(v, interval)]
        try:
            length = nx.dijkstra_path_length(self.graph, from_edge, to_edge, weight=cost)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None
        return length + self.times[(from_edge, interval)]
