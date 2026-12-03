"""Interactive dashboard of the digital twin (Streamlit).

Tabs:
    Overview   the answer in four numbers: what drones and AI change compared with S1
    City map   streets coloured by congestion, drone flights, hubs and no-fly zones
    Scenarios  every indicator, S1 vs S2 vs S3, averaged over the seeds
    AI model   accuracy of the congestion models against the baseline
    Decision   rank the scenarios with your own priorities

Run it from the project root, inside the container:
    streamlit run src/dashboard/app.py --server.address 0.0.0.0
then open http://localhost:8501

Without a database (.env missing), it shows sample data: see src/dashboard/data.py.
"""

import math
import sys
from pathlib import Path

# "streamlit run" puts this file's folder on the path, not the project root
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402
import plotly.express as px  # noqa: E402
import plotly.graph_objects as go  # noqa: E402
import streamlit as st  # noqa: E402

from src.dashboard import analysis as an  # noqa: E402
from src.dashboard.data import get_source  # noqa: E402
from src.shared.settings import load_config  # noqa: E402

SCENARIO_COLORS = {
    "S1_ground_only": "#6c757d",
    "S2_ground_drones": "#2f7ed8",
    "S3_ai_optimized": "#1aa37a",
}
DRONE_COLOR = "#7b3fe4"
HEADLINE = ["mean_travel_time_s", "congested_street_intervals_pct",
            "mean_delivery_time_s", "vans_in_traffic"]

st.set_page_config(page_title="Cergy Digital Twin", page_icon="🛰️", layout="wide")


# ---------------------------------------------------------------- data loading

@st.cache_resource
def source_and_warning():
    return get_source()


SOURCE, SOURCE_WARNING = source_and_warning()


@st.cache_data(ttl=600, show_spinner=False)
def load(kind: str, *args):
    """Read from the data source once, then keep it for 10 minutes."""
    return getattr(SOURCE, kind)(*args)


def color_of(scenario: str) -> str:
    return SCENARIO_COLORS.get(scenario, "#999999")


def minutes(seconds: float) -> str:
    return f"{int(seconds // 60):02d}:{int(seconds % 60):02d}"


# ---------------------------------------------------------------- sidebar

config = load_config()
runs = load("scenario_runs")
indicators = load("indicators")

st.sidebar.title("🛰️ Cergy Digital Twin")
st.sidebar.caption(f"Study area: {config['area']['name']}")
if SOURCE.name == "sample":
    st.sidebar.warning("Sample data: not real simulation results.", icon="🧪")
else:
    st.sidebar.success("Live data from the shared database", icon="🗄️")
if SOURCE_WARNING:
    st.sidebar.caption(SOURCE_WARNING)

if runs.empty:
    st.title("Cergy Digital Twin")
    st.info("No scenario runs in the database yet. Run "
            "`python -m src.scenarios.run_scenarios` first, then refresh this page.")
    st.stop()

levels = sorted(runs["level"].dropna().unique(), key=lambda l: (l != "peak", l))
level = st.sidebar.selectbox("Traffic level", levels,
                             help="Scenario runs are grouped by traffic level (config.yaml)")
runs = runs[runs["level"] == level]
indicators = indicators[indicators["level"] == level]
scenarios = an.ordered_scenarios(runs["scenario"])
seeds = sorted(runs["seed"].dropna().astype(int).unique())
st.sidebar.caption(f"{len(scenarios)} scenarios × {len(seeds)} simulated days (seeds) "
                   f"· results are averaged over the seeds")

if st.sidebar.button("Reload data", help="Fetch the latest results from the database"):
    st.cache_data.clear()
    st.rerun()

summary = an.scenario_summary(indicators)
table = an.summary_table(summary)
changes = an.change_vs_baseline(table)

st.title("AI-Enhanced Digital Twin · Cergy")
st.markdown("**If some deliveries move from vans to drones, what happens to congestion "
            "and delivery time?** Three strategies, same simulated traffic, "
            f"{len(seeds)} simulated days each.")

tab_overview, tab_map, tab_scen, tab_ai, tab_decide = st.tabs(
    ["Overview", "City map", "Scenarios", "AI model", "Decision"])


# ---------------------------------------------------------------- overview

with tab_overview:
    cols = st.columns(len(scenarios))
    for col, scenario in zip(cols, scenarios):
        with col:
            st.subheader(an.label(scenario))
            st.caption(config["scenarios"].get(scenario, {}).get("description", ""))
            for indicator in HEADLINE:
                if indicator not in table.index:
                    continue
                name, _, lower_better = an.INDICATORS[indicator]
                value = table.loc[indicator, scenario]
                delta = None
                if scenario != an.BASELINE and scenario in changes.columns:
                    change = changes.loc[indicator, scenario]
                    delta = f"{change:+.1f} % vs S1" if pd.notna(change) else None
                st.metric(name, an.format_value(indicator, value), delta,
                          delta_color="inverse" if lower_better else "normal")

    st.divider()
    st.subheader("What the simulation says")
    findings = []
    for scenario in scenarios:
        if scenario == an.BASELINE or scenario not in changes.columns:
            continue
        parts = []
        for indicator in ["mean_delivery_time_s", "congested_street_intervals_pct",
                          "mean_travel_time_s"]:
            if indicator in changes.index and pd.notna(changes.loc[indicator, scenario]):
                c = changes.loc[indicator, scenario]
                word = "lower" if c < 0 else "higher"
                parts.append(f"{an.INDICATORS[indicator][0].lower()} **{abs(c):.0f} % {word}**")
        if "drone_share_pct" in table.index:
            share = table.loc["drone_share_pct", scenario]
            parts.append(f"{share:.0f} % of deliveries flown by drone")
        if parts:
            findings.append(f"- **{an.label(scenario)}**: " + ", ".join(parts) + ".")
    st.markdown("\n".join(findings) if findings else "Run at least two scenarios to compare them.")
    st.caption("Compared with S1 (ground only), mean over the simulated days. "
               "See the Decision tab to rank the strategies with your own priorities.")


# ---------------------------------------------------------------- city map

def circle(lat: float, lon: float, radius_m: float, points: int = 48):
    lats, lons = [], []
    for k in range(points + 1):
        a = 2 * math.pi * k / points
        lats.append(lat + (radius_m * math.sin(a)) / 111_320)
        lons.append(lon + (radius_m * math.cos(a)) / (111_320 * math.cos(math.radians(lat))))
    return lats, lons


def city_map(streets: pd.DataFrame, positions: pd.DataFrame, t_end: float) -> go.Figure:
    fig = go.Figure()
    bands = an.CONGESTION_BANDS + [("No data", None, "#c9ccd1")]
    for band, _, color in reversed(bands):
        part = streets[streets["band"] == band]
        if part.empty:
            continue
        lats, lons, text = [], [], []
        for row in part.itertuples():
            name = row.name or row.segment_id
            ratio = "—" if pd.isna(row.speed_ratio) else f"{row.speed_ratio:.0%} of limit"
            for lat, lon in row.shape:
                lats.append(lat)
                lons.append(lon)
                text.append(f"{name}<br>{band} · {ratio}")
            lats.append(None)
            lons.append(None)
            text.append(None)
        fig.add_trace(go.Scattermap(
            lat=lats, lon=lons, mode="lines", name=band, hoverinfo="text", text=text,
            line=dict(width=2 if band == "No data" else 4, color=color)))

    for zone in config["drones"].get("no_fly_zones", []):
        lats, lons = circle(zone["lat"], zone["lon"], zone["radius_m"])
        fig.add_trace(go.Scattermap(
            lat=lats, lon=lons, mode="lines", fill="toself", name=f"No-fly zone {zone['id']}",
            line=dict(color="#d62728", width=2), fillcolor="rgba(214,39,40,0.15)",
            hoverinfo="name"))

    if not positions.empty:
        lats, lons = [], []
        for _, flight in positions.groupby("mission_id"):
            lats += flight["lat"].tolist() + [None]
            lons += flight["lon"].tolist() + [None]
        fig.add_trace(go.Scattermap(
            lat=lats, lon=lons, mode="lines", name="Drone flight paths",
            line=dict(color=DRONE_COLOR, width=1.5), opacity=0.45, hoverinfo="skip"))
        # drones in the air at the end of the selected interval
        latest = positions[positions["t_s"] <= t_end]
        in_air = latest.sort_values("t_s").groupby("mission_id").tail(1)
        ended = positions.groupby("mission_id")["t_s"].max()
        in_air = in_air[in_air["mission_id"].map(ended) > t_end]
        if not in_air.empty:
            fig.add_trace(go.Scattermap(
                lat=in_air["lat"], lon=in_air["lon"], mode="markers", name="Drones in the air",
                marker=dict(size=11, color=DRONE_COLOR),
                text=[f"{m}<br>altitude {a:.0f} m" for m, a in
                      zip(in_air["mission_id"], in_air["altitude_m"])],
                hoverinfo="text"))

    hubs = config["drones"]["hubs"]
    fig.add_trace(go.Scattermap(
        lat=[h["lat"] for h in hubs], lon=[h["lon"] for h in hubs], mode="markers+text",
        name="Drone hubs", text=[h["id"] for h in hubs], textposition="top right",
        marker=dict(size=16, color="#111111"), hoverinfo="text"))

    area = config["area"]
    fig.update_layout(
        map=dict(style="carto-positron", zoom=13.6,
                 center=dict(lat=(area["south"] + area["north"]) / 2,
                             lon=(area["west"] + area["east"]) / 2)),
        height=620, margin=dict(l=0, r=0, t=0, b=0),
        legend=dict(yanchor="top", y=0.98, xanchor="left", x=0.01,
                    bgcolor="rgba(255,255,255,0.85)", font=dict(color="#222222")),
    )
    return fig


with tab_map:
    c1, c2 = st.columns([1, 1])
    map_scenario = c1.selectbox("Scenario", scenarios, index=len(scenarios) - 1,
                                format_func=an.label, key="map_scenario")
    map_seed = c2.selectbox("Simulated day (seed)", seeds, key="map_seed")
    run = runs[(runs["scenario"] == map_scenario) & (runs["seed"] == map_seed)]
    if run.empty:
        st.warning("No run for this scenario and seed.")
    else:
        run_id = int(run["run_id"].iloc[0])
        with st.spinner("Loading the run..."):
            segments = load("segments")
            traffic = load("traffic", run_id)
            missions = load("drone_missions", run_id)
            positions = load("drone_positions", run_id)

        if segments.empty or traffic.empty:
            st.warning("This run has no street data (road_segments or traffic_stats is empty).")
        else:
            intervals = sorted(traffic["interval_start_s"].unique())
            step = int(intervals[1] - intervals[0]) if len(intervals) > 1 else 300
            t = st.select_slider(
                "Time in the simulated hour", options=intervals,
                value=intervals[len(intervals) // 2],
                format_func=lambda s: f"{minutes(s)} – {minutes(s + step)}")
            streets = an.street_congestion(traffic, segments, t)
            st.plotly_chart(city_map(streets, positions, t + step), use_container_width=True)

            measured = streets[streets["band"] != "No data"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Streets with traffic", f"{len(measured):,}")
            m2.metric("Congested or jammed",
                      f"{measured['band'].isin(['Congested', 'Jam']).mean():.0%}"
                      if len(measured) else "—")
            m3.metric("Mean speed", f"{3.6 * measured['mean_speed_ms'].mean():.0f} km/h"
                      if len(measured) else "—")
            if not missions.empty:
                done = missions[missions["status"] == "completed"]
                m4.metric("Drone missions", f"{len(done)} flown",
                          f"{len(missions) - len(done)} rejected" if len(done) < len(missions) else None,
                          delta_color="off")
            else:
                m4.metric("Drone missions", "none in this scenario")

            timeline = an.congestion_over_time(traffic, segments)
            fig = px.area(timeline, x="interval_start_s", y="congested_pct",
                          labels={"interval_start_s": "Time (s)",
                                  "congested_pct": "Congested streets (%)"},
                          color_discrete_sequence=[color_of(map_scenario)])
            fig.add_vline(x=t, line_dash="dot", line_color="#333")
            fig.update_layout(height=240, margin=dict(l=0, r=0, t=30, b=0),
                              title="Congestion through the simulated hour")
            st.plotly_chart(fig, use_container_width=True)

            if not missions.empty:
                with st.expander(f"Drone missions of this run ({len(missions)})"):
                    st.dataframe(missions, use_container_width=True, hide_index=True)


# ---------------------------------------------------------------- scenarios

with tab_scen:
    if table.empty:
        st.info("No indicators yet.")
    else:
        names = {i: an.INDICATORS.get(i, (i, "", True))[0] for i in table.index}
        default = [i for i in HEADLINE + ["mean_waiting_time_s", "vehicle_km"] if i in table.index]
        chosen = st.multiselect("Indicators", list(table.index), default=default,
                                format_func=lambda i: names[i])
        cols = st.columns(2)
        for k, indicator in enumerate(chosen):
            part = summary[summary["indicator"] == indicator].set_index("scenario")
            part = part.loc[[s for s in scenarios if s in part.index]]
            unit = an.INDICATORS.get(indicator, ("", "", True))[1]
            fig = go.Figure(go.Bar(
                x=[an.label(s) for s in part.index], y=part["mean"],
                error_y=dict(type="data", array=part["std"], visible=True, color="#555"),
                marker_color=[color_of(s) for s in part.index],
                text=[an.format_value(indicator, v) for v in part["mean"]],
                textposition="outside", cliponaxis=False,
            ))
            better = "lower is better" if an.INDICATORS.get(indicator, ("", "", True))[2] \
                else "higher is better"
            fig.update_layout(title=f"{names[indicator]} ({better})", height=320,
                              yaxis_title=unit, margin=dict(l=0, r=0, t=50, b=0),
                              showlegend=False)
            cols[k % 2].plotly_chart(fig, use_container_width=True)
        st.caption("Bars: mean over the simulated days. Error bars: standard deviation "
                   "between days (how much the result depends on the random traffic).")

        st.subheader("All indicators")
        shown = pd.DataFrame(index=table.index)
        shown.insert(0, "Indicator", [names[i] for i in table.index])
        for scenario in table.columns:
            shown[an.label(scenario)] = [an.format_value(i, v) for i, v in table[scenario].items()]
        for scenario in changes.columns:
            shown[f"{an.label(scenario)} vs S1"] = [
                "" if pd.isna(c) else f"{c:+.1f} %" for c in changes[scenario]]

        def colour(column: pd.Series):
            if not column.name.endswith("vs S1"):
                return [""] * len(column)
            scenario = next(s for s in changes.columns if column.name.startswith(an.label(s)))
            out = []
            for indicator in column.index:
                good = an.is_improvement(indicator, changes.loc[indicator, scenario])
                out.append("" if good is None else
                           f"color: {'#1a7f37' if good else '#cf222e'}; font-weight: 600")
            return out

        st.dataframe(shown.style.apply(colour), use_container_width=True, hide_index=True)

        with st.expander("Day-by-day results"):
            pick = st.selectbox("Indicator", list(table.index), format_func=lambda i: names[i],
                                key="seed_indicator")
            per_seed = indicators[indicators["indicator"] == pick].copy()
            per_seed["Scenario"] = per_seed["scenario"].map(an.label)
            fig = px.strip(per_seed, x="Scenario", y="value", color="scenario",
                           color_discrete_map=SCENARIO_COLORS, hover_data=["seed"],
                           category_orders={"Scenario": [an.label(s) for s in scenarios]})
            fig.update_traces(marker_size=11)
            fig.update_layout(showlegend=False, height=320, yaxis_title=names[pick],
                              margin=dict(l=0, r=0, t=10, b=0))
            st.plotly_chart(fig, use_container_width=True)


# ---------------------------------------------------------------- AI model

with tab_ai:
    evaluations = load("model_evaluations")
    if evaluations.empty:
        st.info("No model evaluated yet. Run `python -m src.congestion_prediction.evaluate_model`.")
    else:
        metrics = evaluations.pivot_table(index="model_name", columns="metric", values="value")
        metrics = metrics.sort_values("MAE") if "MAE" in metrics else metrics
        best = metrics.index[0]
        st.markdown("The models predict the **speed of every street 5 minutes ahead**, and are "
                    "tested on simulated days they never saw. *Baseline* = \"the speed stays "
                    "the same\": a model is only useful if it beats it.")

        if "baseline" in metrics.index and "MAE" in metrics:
            gain = 1 - metrics.loc[best, "MAE"] / metrics.loc["baseline", "MAE"]
            a1, a2, a3 = st.columns(3)
            a1.metric("Best model", best)
            a2.metric("Error (MAE)", f"{metrics.loc[best, 'MAE']:.2f} m/s",
                      f"{-gain:+.0%} vs baseline", delta_color="inverse")
            if "congestion_F1" in metrics:
                a3.metric("Spots congested streets (F1)",
                          f"{metrics.loc[best, 'congestion_F1']:.2f}",
                          f"{metrics.loc[best, 'congestion_F1'] - metrics.loc['baseline', 'congestion_F1']:+.2f} vs baseline")

        c1, c2 = st.columns([1, 1])
        with c1:
            show = [m for m in ["MAE", "RMSE", "MAE_peak", "MAE_offpeak"] if m in metrics]
            long = metrics[show].reset_index().melt(id_vars="model_name", var_name="metric")
            fig = px.bar(long, x="metric", y="value", color="model_name", barmode="group",
                         labels={"value": "Error (m/s, lower is better)", "metric": "",
                                 "model_name": "Model"},
                         color_discrete_map={"baseline": "#adb5bd"},
                         color_discrete_sequence=["#1aa37a", "#2f7ed8", "#f2b134", "#7b3fe4"])
            fig.update_layout(height=360, margin=dict(l=0, r=0, t=30, b=0),
                              title="Prediction error by model")
            st.plotly_chart(fig, use_container_width=True)
        with c2:
            model = st.selectbox("Model", list(metrics.index), key="ai_model")
            preds = load("predictions", model)
            if preds.empty:
                st.info("No stored predictions for this model.")
            else:
                preds = preds.assign(
                    congested=preds["actual_speed_ms"] < an.CONGESTION_RATIO * preds["speed_limit_ms"])
                top = float(max(preds["actual_speed_ms"].max(), preds["predicted_speed_ms"].max()))
                fig = px.scatter(preds, x="actual_speed_ms", y="predicted_speed_ms",
                                 color=preds["congested"].map({True: "Congested", False: "Not congested"}),
                                 opacity=0.35,
                                 color_discrete_map={"Congested": "#e8613c", "Not congested": "#2f7ed8"},
                                 labels={"actual_speed_ms": "Real speed (m/s)",
                                         "predicted_speed_ms": "Predicted speed (m/s)",
                                         "color": ""})
                fig.add_trace(go.Scatter(x=[0, top], y=[0, top], mode="lines",
                                         line=dict(dash="dash", color="#333"),
                                         name="Perfect prediction"))
                fig.update_layout(height=360, margin=dict(l=0, r=0, t=30, b=0),
                                  title=f"Predicted vs real speed · {len(preds):,} test points")
                st.plotly_chart(fig, use_container_width=True)

        st.dataframe(metrics.round(3), use_container_width=True)
        st.caption("MAE / RMSE: average error on the speed, in m/s. R2: share of the speed "
                   "variation explained (1 = perfect). congestion_F1: how well the model flags "
                   "streets below 50 % of their speed limit.")


# ---------------------------------------------------------------- decision

with tab_decide:
    st.markdown("Which strategy should the city choose? It depends on what matters most. "
                "Set the importance of each criterion: every scenario is scored from 0 "
                "(worst on everything) to 100 (best on everything).")
    criteria = {c: w for c, w in an.DECISION_CRITERIA.items() if c in table.index}
    if not criteria or len(table.columns) < 2:
        st.info("Run at least two scenarios to compare them.")
    else:
        weights = {}
        sliders = st.columns(len(criteria))
        for col, (criterion, default) in zip(sliders, criteria.items()):
            weights[criterion] = col.slider(an.INDICATORS[criterion][0], 0, 5, default,
                                            key=f"w_{criterion}")
        scores = an.decision_scores(table, weights)

        if sum(weights.values()) == 0:
            st.warning("Give at least one criterion some importance.")
        else:
            winner = scores.iloc[0]
            runner_up = scores.iloc[1] if len(scores) > 1 else None
            margin = winner["score"] - runner_up["score"] if runner_up is not None else 100
            verdict = "clear choice" if margin >= 15 else "slight edge" if margin >= 5 else "near tie"
            st.success(f"**Recommended: {an.label(winner['scenario'])}** — score "
                       f"{winner['score']:.0f}/100 ({verdict}"
                       + (f", {margin:.0f} points ahead of {an.label(runner_up['scenario'])}"
                          if runner_up is not None else "") + ")")

            c1, c2 = st.columns([1, 1])
            with c1:
                fig = go.Figure(go.Bar(
                    y=[an.label(s) for s in scores["scenario"]][::-1],
                    x=scores["score"][::-1], orientation="h",
                    marker_color=[color_of(s) for s in scores["scenario"]][::-1],
                    text=[f"{v:.0f}" for v in scores["score"]][::-1], textposition="outside",
                    cliponaxis=False))
                fig.update_layout(height=280, xaxis=dict(range=[0, 110], title="Score"),
                                  margin=dict(l=0, r=0, t=30, b=0), title="Overall score")
                st.plotly_chart(fig, use_container_width=True)
            with c2:
                used = [c for c in criteria if weights[c] > 0]
                fig = go.Figure()
                for row in scores.itertuples():
                    values = [getattr(row, c) for c in used]
                    fig.add_trace(go.Scatterpolar(
                        r=values + values[:1],
                        theta=[an.INDICATORS[c][0] for c in used] + [an.INDICATORS[used[0]][0]],
                        name=an.label(row.scenario), line_color=color_of(row.scenario),
                        fill="toself", opacity=0.55))
                fig.update_layout(height=340, margin=dict(l=110, r=110, t=50, b=30),
                                  polar=dict(radialaxis=dict(range=[0, 1], showticklabels=False)),
                                  title="Strengths (outer = best)")
                st.plotly_chart(fig, use_container_width=True)

            st.markdown("**Why:** " + "; ".join(
                f"{an.INDICATORS[c][0].lower()}: "
                + ", ".join(f"{an.label(s).split(' · ')[0]} {an.format_value(c, table.loc[c, s])}"
                            for s in table.columns)
                for c in criteria if weights[c] > 0) + ".")
            st.caption("Scores are relative: the best scenario on a criterion gets full marks, "
                       "the worst gets none. They compare these strategies, not absolute quality. "
                       "Limits: simulated traffic, a small area and one simulated hour.")
