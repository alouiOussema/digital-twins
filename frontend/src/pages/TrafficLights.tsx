import { useMemo } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { color, useTheme } from "../components/theme";
import type { LightMethod, Segment, TrafficLights as Data } from "../types";

const METHODS: { id: LightMethod; label: string; text: string; colorVar: string }[] = [
  { id: "fixed", label: "Fixed plan", text: "each green 12 s, always in the same order (today)", colorVar: "--scen-S1" },
  { id: "actuated", label: "Sensor-based", text: "a green lasts 5 to 45 s while cars keep arriving", colorVar: "--scen-S2" },
  { id: "ai", label: "AI agent", text: "chooses the next green every 5 s, from the queues before the junction and how full the streets after it are", colorVar: "--scen-S3" },
];
const label = (m: LightMethod) => METHODS.find((x) => x.id === m)!.label;

const pct = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)} %`;

export default function TrafficLights() {
  const theme = useTheme();
  const data = useApi<Data>("/traffic-lights");
  const segments = useApi<Segment[]>("/segments");
  const s = data.data?.summary ?? null;

  const map = useMemo(() => {
    if (!s) return null;
    const lat: (number | null)[] = [];
    const lon: (number | null)[] = [];
    for (const seg of segments.data ?? []) {
      for (const [a, b] of seg.shape) { lat.push(a); lon.push(b); }
      lat.push(null); lon.push(null);
    }
    const others = s.lights.filter((l) => l.id !== s.junction);
    const chosen = s.lights.filter((l) => l.id === s.junction);
    const size = (w: number) => 9 + 5 * Math.sqrt(w);
    const hover = "%{text}<br>%{customdata:.1f} vehicle-hours of waiting<extra></extra>";
    return [
      { type: "scattermap", mode: "lines", lat, lon, hoverinfo: "skip", name: "Streets",
        line: { color: color("--no-traffic"), width: 1.1 } },
      { type: "scattermap", mode: "markers", name: "Traffic lights", lat: others.map((l) => l.lat),
        lon: others.map((l) => l.lon), text: others.map((l) => l.name), customdata: others.map((l) => l.waiting_veh_h),
        marker: { size: others.map((l) => size(l.waiting_veh_h)), color: color("--band-1"), opacity: 0.85 },
        hovertemplate: hover },
      { type: "scattermap", mode: "markers+text", name: "AI-controlled", lat: chosen.map((l) => l.lat),
        lon: chosen.map((l) => l.lon), text: chosen.map((l) => l.name), customdata: chosen.map((l) => l.waiting_veh_h),
        textposition: "top right", textfont: { size: 13, color: color("--ink") },
        marker: { size: chosen.map((l) => size(l.waiting_veh_h)), color: color("--scen-S3") },
        hovertemplate: hover },
    ];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [s, segments.data, theme]);

  if (data.loading) return <p className="loading">Loading the traffic light results…</p>;
  const curve = data.data?.curve ?? [];
  if (!s)
    return curve.length > 0 ? (
      <article className="page">
        <header className="page-head">
          <h1>The AI traffic light is learning</h1>
          <p className="lede">
            The agent is training on simulated peak hours at the busiest junction. Test results against the fixed and
            sensor-based lights appear here once it has been evaluated. Press Reload results to follow its progress.
          </p>
        </header>
        <LearningCurve curve={curve} />
        <p className="note">
          {curve.length} simulated hours of training so far. When it finishes, run{" "}
          <code>python -m src.traffic_control.evaluate_lights</code>.
        </p>
      </article>
    ) : (
      <div className="empty">
        <h2>No traffic light results yet</h2>
        <p>
          Train the agent with <code>python -m src.traffic_control.train_lights</code>, test it with{" "}
          <code>python -m src.traffic_control.evaluate_lights</code>, then press Reload results.
        </p>
      </div>
    );

  const m = s.methods;
  const ai = s.change_vs_fixed_pct.ai;
  const act = s.change_vs_fixed_pct.actuated;
  const chosen = s.lights.find((l) => l.id === s.junction);
  const rank = s.lights.findIndex((l) => l.id === s.junction) + 1;
  const beatsActuated = m.ai.junction_waiting_veh_h < m.actuated.junction_waiting_veh_h;
  const versusActuated = (m.ai.junction_waiting_veh_h / m.actuated.junction_waiting_veh_h - 1) * 100;
  const days = s.test_seeds.length;

  return (
    <article className="page">
      <header className="page-head">
        <h1>An AI traffic light at the busiest junction</h1>
        <p className="lede">
          A learning agent controls the lights of one junction. Every {s.settings.decision_every_s} seconds it looks at
          the queues on the streets leading in and picks the next green. It learned on{" "}
          {s.settings.train_seeds[1] - s.settings.train_seeds[0] + 1} simulated peak hours, and is tested here on the{" "}
          {days} days the scenarios use. The other {s.lights.length - 1} lights keep their fixed plans.
        </p>
      </header>

      <section className="verdict">
        <p className="verdict-main">
          At {chosen?.name ?? "this junction"}, the AI agent changes waiting time by <strong>{pct(ai.junction_waiting_veh_h)}</strong>{" "}
          compared with today's fixed plan.{" "}
          {beatsActuated
            ? <>It also beats sensor-based lights by <strong>{pct(versusActuated)}</strong>.</>
            : <>Sensor-based lights still do better (<strong>{pct(act.junction_waiting_veh_h)}</strong>), so the agent is not yet worth installing over them.</>}
        </p>
        <dl className="readout readout-row">
          {METHODS.map((x) => (
            <div key={x.id}>
              <dt>{x.label}: waiting at the junction</dt>
              <dd>{m[x.id].junction_wait_per_vehicle_s.toFixed(1)} s per vehicle</dd>
            </div>
          ))}
          <div><dt>Whole city, mean trip (AI vs fixed)</dt><dd>{pct(ai.mean_trip_time_s)}</dd></div>
        </dl>
      </section>

      <div className="two-col">
        <figure className="chart">
          <figcaption>
            Why this junction
            <span className="dir">the {s.lights.length} lights of the map, sized by waiting time in the S1 peak hour; it ranks #{rank}</span>
          </figcaption>
          {map && (
            <Plot height={380} label="Traffic lights of the map, sized by waiting time" data={map}
              layout={{ margin: { l: 0, r: 0, t: 0, b: 0 }, showlegend: false, uirevision: "keep",
                map: { style: theme.mode === "dark" ? "carto-darkmatter" : "carto-positron", zoom: 14.2,
                  center: { lat: 49.036, lon: 2.075 } } }} />
          )}
        </figure>

        <figure className="chart">
          <figcaption>
            Waiting time at the junction
            <span className="dir">vehicle-hours in one peak hour, mean of {days} test days, lower is better</span>
          </figcaption>
          <Plot height={380} label="Waiting time at the junction for each way of running the lights"
            data={[{
              type: "bar",
              x: METHODS.map((x) => x.label),
              y: METHODS.map((x) => m[x.id].junction_waiting_veh_h),
              marker: { color: METHODS.map((x) => color(x.colorVar)) },
              text: METHODS.map((x) => m[x.id].junction_waiting_veh_h.toFixed(2)
                + (x.id === "fixed" ? "" : `  (${pct(s.change_vs_fixed_pct[x.id as "ai" | "actuated"].junction_waiting_veh_h)})`)),
              textposition: "outside", cliponaxis: false,
              hovertemplate: "%{x}: %{y:.2f} vehicle-hours<extra></extra>",
            }]}
            layout={{ margin: { l: 48, r: 8, t: 24, b: 40 }, showlegend: false, bargap: 0.45,
              yaxis: { rangemode: "tozero", title: { text: "vehicle-hours" } },
              xaxis: { tickfont: { size: 12.5, color: theme.ink } } }} />
        </figure>
      </div>

      <LearningCurve curve={data.data!.curve} />

      <section>
        <h2>Each test day</h2>
        <div className="table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th scope="col">Day</th>
                <th scope="col">Lights</th>
                <th scope="col" className="num">Waiting at the junction</th>
                <th scope="col" className="num">Per vehicle</th>
                <th scope="col" className="num">Waiting, whole city</th>
                <th scope="col" className="num">Mean trip</th>
                <th scope="col" className="num">Trips finished</th>
              </tr>
            </thead>
            <tbody>
              {data.data!.per_day.map((r) => (
                <tr key={`${r.seed}-${r.method}`}>
                  <th scope="row">{r.method === "fixed" ? `Seed ${r.seed}` : ""}</th>
                  <td>{label(r.method)}</td>
                  <td className="num">{r.junction_waiting_veh_h.toFixed(2)} veh-h</td>
                  <td className="num">{r.junction_wait_per_vehicle_s.toFixed(1)} s</td>
                  <td className="num">{r.network_waiting_veh_h.toFixed(1)} veh-h</td>
                  <td className="num">{r.mean_trip_time_s.toFixed(0)} s</td>
                  <td className="num">{r.finished_trips}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <ul className="note">
          {METHODS.map((x) => <li key={x.id}><strong>{x.label}</strong>: {x.text}.</li>)}
        </ul>
        <p className="note">
          Safety rules are built in, not learned: every green lasts at least {s.settings.min_green_s} s and every change
          goes through {s.settings.yellow_s} s of amber, whatever the agent asks. Waiting at the junction counts the
          streets up to 150 m before it, because queues spill back past the short entry lanes. Same traffic for the
          three methods on a given day, so the only difference is the light.
          {s.settings.watch_exits && <> The agent (version {s.model}) also watches up to 150 m of every street
          leaving the junction, and cars stopped there count against it in training: it learns not to give green
          towards a street that is already full.</>}
        </p>
      </section>
    </article>
  );
}

/** Waiting at the junction in each simulated hour of training: it should go down as the agent learns. */
function LearningCurve({ curve }: { curve: Data["curve"] }) {
  useTheme();
  if (curve.length === 0) return null;
  const x = curve.map((c) => c.episode);
  return (
    <figure className="chart">
      <figcaption>
        Learning curve
        <span className="dir">waiting at the junction in each simulated hour of training, vehicle-hours, lower is better; the line is the average of the last 10</span>
      </figcaption>
      <Plot height={260} label="Waiting at the junction in each training hour"
        data={[
          { type: "scatter", mode: "markers", name: "One hour", x, y: curve.map((c) => c.waiting_veh_h),
            marker: { size: 5, color: color("--scen-S3"), opacity: 0.35 },
            hovertemplate: "hour %{x}: %{y:.2f} vehicle-hours<extra></extra>" },
          { type: "scatter", mode: "lines", name: "Trend", x, y: curve.map((c) => c.trend),
            line: { color: color("--scen-S3"), width: 2.5 },
            hovertemplate: "hour %{x}: %{y:.2f} vehicle-hours<extra>average</extra>" },
        ]}
        layout={{ margin: { l: 48, r: 8, t: 8, b: 40 }, showlegend: false,
          xaxis: { title: { text: "simulated hour of training" } },
          yaxis: { rangemode: "tozero", title: { text: "vehicle-hours" } } }} />
    </figure>
  );
}
