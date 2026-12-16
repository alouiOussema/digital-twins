"""Calculations behind the dashboard, used by the API (src/api/main.py).

    scenario_summary   mean and spread of each indicator, per scenario, over seeds
    change_vs_baseline how much better or worse each scenario is than S1
    street_congestion  congestion level of every street in one 5-minute interval
    decision_scores    weighted ranking of the scenarios for the decision tab
"""

import re

import pandas as pd

SCENARIOS = ["S1_ground_only", "S2_ground_drones", "S3a_ai_dispatch_only", "S3_ai_optimized"]
SCENARIO_LABELS = {
    "S1_ground_only": "S1 · Ground only",
    "S2_ground_drones": "S2 · Ground + drones",
    "S3a_ai_dispatch_only": "S3a · AI dispatch only",
    "S3_ai_optimized": "S3 · AI-optimized",
}
BASELINE = "S1_ground_only"

# S4 (under cyber-attack) is a stress test, not a choice: it has its own page
# (Alerts) and stays out of the comparison and the decision.
SECURITY_SCENARIOS = ["S4_no_attack", "S4_attacked", "S4_defended"]
SECURITY_LABELS = {"S4_no_attack": "No attack", "S4_attacked": "Attacked, no defence",
                   "S4_defended": "Attacked, defended"}


def is_security(scenario: str) -> bool:
    return str(scenario).startswith("S4")

# Same threshold as the scenarios and the AI evaluation:
# a street is congested when its speed is below 50% of the speed limit
CONGESTION_RATIO = 0.5

# indicator -> (label, unit shown, lower is better?)
# Must match the names written by src/scenarios/run_scenarios.py
INDICATORS = {
    "mean_travel_time_s": ("Mean trip time", "s", True),
    "mean_car_travel_time_s": ("Mean car trip time", "s", True),
    "mean_waiting_time_s": ("Mean time stopped", "s", True),
    "congested_street_intervals_pct": ("Congested streets", "%", True),
    "vehicle_km": ("Vehicle-km driven", "km", True),
    "vans_in_traffic": ("Vans in traffic", "", True),
    "deliveries_completed": ("Deliveries completed", "", False),
    "deliveries_by_drone": ("Deliveries by drone", "", False),
    "drone_share_pct": ("Drone share", "%", False),
    "mean_delivery_time_s": ("Mean delivery time", "s", True),
    "mean_van_delivery_time_s": ("Mean van delivery time", "s", True),
    "mean_drone_delivery_time_s": ("Mean drone delivery time", "s", True),
    "mean_drone_wait_s": ("Mean wait for a drone", "s", True),
    "drone_km": ("Drone-km flown", "km", True),
}

# Criteria offered in the decision tab, with their default weights (0-5)
DECISION_CRITERIA = {
    "mean_travel_time_s": 3,
    "congested_street_intervals_pct": 3,
    "mean_delivery_time_s": 4,
    "vehicle_km": 2,
}

# Street colours, from free flow to jam
CONGESTION_BANDS = [
    ("Free flow", 0.8, "#34e39b"),       # speed >= 80% of the limit
    ("Moderate", CONGESTION_RATIO, "#ffc53d"),
    ("Congested", 0.25, "#ff7a3d"),
    ("Jam", 0.0, "#ff3d71"),
]

NOTES_PATTERN = re.compile(r"level=(\w+), seed=(\d+)")


def label(scenario: str) -> str:
    return SCENARIO_LABELS.get(scenario, scenario)


def parse_notes(notes: str | None) -> tuple[str | None, int | None]:
    """'scenario run, level=peak, seed=3' -> ('peak', 3)."""
    match = NOTES_PATTERN.search(notes or "")
    if not match:
        return None, None
    return match.group(1), int(match.group(2))


def ordered_scenarios(names) -> list[str]:
    """The scenarios present, S1 -> S2 -> S3a -> S3 first, any others after."""
    names = list(dict.fromkeys(names))
    return [s for s in SCENARIOS if s in names] + [s for s in names if s not in SCENARIOS]


def scenario_summary(indicators: pd.DataFrame) -> pd.DataFrame:
    """Mean, standard deviation and number of seeds of every indicator, per scenario.

    indicators: one row per (run_id, scenario, seed, indicator, value).
    Returns columns: scenario, indicator, mean, std, seeds.
    """
    if indicators.empty:
        return pd.DataFrame(columns=["scenario", "indicator", "mean", "std", "seeds"])
    summary = (indicators.groupby(["scenario", "indicator"])["value"]
               .agg(mean="mean", std="std", seeds="count")
               .reset_index())
    summary["std"] = summary["std"].fillna(0.0)
    return summary


def summary_table(summary: pd.DataFrame) -> pd.DataFrame:
    """Indicators as rows, scenarios as columns (means only)."""
    if summary.empty:
        return pd.DataFrame()
    table = summary.pivot(index="indicator", columns="scenario", values="mean")
    table = table[ordered_scenarios(table.columns)]
    known = [i for i in INDICATORS if i in table.index]
    return table.loc[known + [i for i in table.index if i not in INDICATORS]]


def change_vs_baseline(table: pd.DataFrame, baseline: str = BASELINE) -> pd.DataFrame:
    """Relative change (%) of every scenario compared with the baseline scenario.

    Empty where the baseline is zero or missing (a change would be meaningless).
    """
    if baseline not in table.columns:
        return pd.DataFrame(index=table.index)
    base = table[baseline]
    others = [c for c in table.columns if c != baseline]
    safe_base = base.where(base.abs() > 1e-9)
    return table[others].sub(base, axis=0).div(safe_base.abs(), axis=0) * 100


def is_improvement(indicator: str, change_pct: float) -> bool | None:
    """True if the change goes in the good direction for this indicator."""
    if pd.isna(change_pct) or indicator not in INDICATORS or abs(change_pct) < 1e-9:
        return None
    lower_is_better = INDICATORS[indicator][2]
    return (change_pct < 0) if lower_is_better else (change_pct > 0)


def congestion_band(speed_ratio: float) -> str:
    """Name of the colour band for a speed / speed-limit ratio."""
    if pd.isna(speed_ratio):
        return "No data"
    for name, threshold, _ in CONGESTION_BANDS:
        if speed_ratio >= threshold:
            return name
    return CONGESTION_BANDS[-1][0]


def street_congestion(traffic: pd.DataFrame, segments: pd.DataFrame,
                      interval_start_s: int) -> pd.DataFrame:
    """Every street with its speed ratio and congestion band during one interval.

    Streets without traffic in that interval are kept, with band 'No data'.
    """
    current = traffic[traffic["interval_start_s"] == interval_start_s]
    streets = segments.merge(
        current[["segment_id", "mean_speed_ms", "vehicle_count", "waiting_time_s"]],
        on="segment_id", how="left",
    )
    streets["speed_ratio"] = (streets["mean_speed_ms"] / streets["speed_limit_ms"]).clip(upper=1.0)
    streets["band"] = streets["speed_ratio"].map(congestion_band)
    return streets


def congestion_over_time(traffic: pd.DataFrame, segments: pd.DataFrame) -> pd.DataFrame:
    """Share of congested streets in each interval (for the timeline chart)."""
    data = traffic.merge(segments[["segment_id", "speed_limit_ms"]], on="segment_id")
    data["congested"] = data["mean_speed_ms"] < CONGESTION_RATIO * data["speed_limit_ms"]
    return (data.groupby("interval_start_s")
            .agg(congested_pct=("congested", lambda s: 100 * s.mean()),
                 vehicles=("vehicle_count", "sum"),
                 mean_speed_kmh=("mean_speed_ms", lambda s: 3.6 * s.mean()))
            .reset_index())


def decision_scores(table: pd.DataFrame, weights: dict[str, float]) -> pd.DataFrame:
    """Rank the scenarios with a weighted score between 0 and 100.

    For each criterion, the best scenario gets 1 and the worst 0 (linear in between);
    criteria where every scenario is equal give everyone 1. The score is the weighted
    average of these, times 100.

    Returns one row per scenario: score, plus one column per criterion (0-1), best first.
    """
    criteria = [c for c, w in weights.items() if w > 0 and c in table.index]
    scenarios = list(table.columns)
    if not criteria or not scenarios:
        return pd.DataFrame({"scenario": scenarios, "score": [0.0] * len(scenarios)})

    parts = {}
    for criterion in criteria:
        values = table.loc[criterion].astype(float)
        if values.isna().any():
            # a scenario without this indicator can't be compared on it
            values = values.fillna(values.max() if INDICATORS[criterion][2] else values.min())
        spread = values.max() - values.min()
        if spread < 1e-9:
            parts[criterion] = pd.Series(1.0, index=scenarios)
            continue
        lower_is_better = INDICATORS.get(criterion, ("", "", True))[2]
        norm = (values.max() - values) / spread if lower_is_better else (values - values.min()) / spread
        parts[criterion] = norm

    total_weight = sum(weights[c] for c in criteria)
    score = sum(parts[c] * weights[c] for c in criteria) / total_weight * 100
    result = pd.DataFrame(parts)
    result.insert(0, "score", score)
    result.index.name = "scenario"
    return result.sort_values("score", ascending=False).reset_index()


def format_value(indicator: str, value: float) -> str:
    """Human-friendly value with its unit, e.g. '312 s (5.2 min)'."""
    if pd.isna(value):
        return "—"
    unit = INDICATORS.get(indicator, ("", "", True))[1]
    if unit == "s":
        return f"{value:,.0f} s" if value < 120 else f"{value / 60:,.1f} min"
    if unit == "%":
        return f"{value:.1f} %"
    if unit == "km":
        return f"{value:,.1f} km"
    return f"{value:,.0f}"
