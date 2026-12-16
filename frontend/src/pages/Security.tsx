import { useMemo, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { color, useTheme } from "../components/theme";
import type { Security as Data, SecurityAlert, Segment } from "../types";

const SCEN_COLOR: Record<string, string> = {
  S4_no_attack: "--good",
  S4_attacked: "--bad",
  S4_defended: "--accent",
};

/** What each attack is, in plain words, how it is caught and what the twin then does. */
const ATTACKS: Record<string, { name: string; effect: string; caught: string; response: string }> = {
  gps_spoofing: {
    name: "GPS spoofing",
    effect: "a fake GPS signal slowly drags the drones off course: parcels land in the wrong place",
    caught: "GPS compared with the drone's own inertial navigation; impossible speeds",
    response: "the drone stops trusting GPS and flies on inertial navigation",
  },
  gps_jamming: {
    name: "GPS jamming",
    effect: "drones lose GPS and, by default, give up and fly home",
    caught: "missing GPS reports",
    response: "the drone carries on with inertial navigation, a little slower",
  },
  traffic_injection: {
    name: "False traffic data",
    effect: "the busiest streets look empty to the AI forecast, so vehicles are sent onto them",
    caught: "each street compared with its usual readings at that time; repeated odd readings",
    response: "the suspicious reading is replaced by the last trusted one",
  },
  light_sensors: {
    name: "Fake light sensors",
    effect: "the AI traffic light sees empty approaches and stops giving them green",
    caught: "the sensors are compared with an independent camera count",
    response: "the light goes back to its fixed plan until both agree again",
  },
};

const DETECTOR_LABEL: Record<string, string> = {
  drone_residual: "Drone: GPS vs inertial",
  drone_speed: "Drone: impossible speed",
  drone_gap: "Drone: GPS lost",
  traffic_data: "Traffic data",
  light_sensors: "Light sensors",
};
const DETECTOR_COLOR: Record<string, string> = {
  drone_residual: "--drone",
  drone_speed: "--warn",
  drone_gap: "--s4",
  traffic_data: "--band-3",
  light_sensors: "--scen-S3",
};

const minutes = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
const pct = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)} %`;
const num = (v: number | undefined, digits = 0) => (v === undefined || v === null ? "–" : v.toFixed(digits));

/** A circle of radius_m metres as a closed line (for the map). */
function circle(lat: number, lon: number, radius_m: number) {
  const lats: number[] = [];
  const lons: number[] = [];
  for (let i = 0; i <= 48; i++) {
    const a = (i / 48) * 2 * Math.PI;
    lats.push(lat + (radius_m * Math.cos(a)) / 111_320);
    lons.push(lon + (radius_m * Math.sin(a)) / (111_320 * Math.cos((lat * Math.PI) / 180)));
  }
  return { lats, lons };
}

export default function SecurityPage() {
  const theme = useTheme();
  const data = useApi<Data>("/security");
  const segments = useApi<Segment[]>("/segments");
  const d = data.data;
  const seeds = d?.seeds ?? [];
  const [seed, setSeed] = useState<number | null>(null);
  const day = seed ?? seeds[0] ?? 1;

  const dayAlerts = useMemo(
    () => (d?.alerts ?? []).filter((a) => a.scenario === "S4_defended" && a.seed === day),
    [d, day],
  );

  const map = useMemo(() => {
    if (!d) return null;
    const lat: (number | null)[] = [];
    const lon: (number | null)[] = [];
    for (const seg of segments.data ?? []) {
      for (const [a, b] of seg.shape) { lat.push(a); lon.push(b); }
      lat.push(null); lon.push(null);
    }
    const traces: object[] = [
      { type: "scattermap", mode: "lines", lat, lon, hoverinfo: "skip", name: "Streets",
        line: { color: color("--no-traffic"), width: 1.1 } },
    ];
    for (const a of d.attacks.filter((x) => x.lat !== null && x.radius_m)) {
      const c = circle(a.lat!, a.lon!, a.radius_m!);
      traces.push({ type: "scattermap", mode: "lines", fill: "toself", lat: c.lats, lon: c.lons,
        name: ATTACKS[a.kind].name, line: { color: color("--bad"), width: 2 },
        fillcolor: "rgba(200, 40, 40, 0.12)", hoverinfo: "name" });
    }
    const located = dayAlerts.filter((a) => a.lat !== null);
    for (const det of Object.keys(DETECTOR_LABEL)) {
      const rows = located.filter((a) => a.detector === det);
      if (rows.length === 0) continue;
      traces.push({ type: "scattermap", mode: "markers", name: DETECTOR_LABEL[det],
        lat: rows.map((a) => a.lat), lon: rows.map((a) => a.lon),
        text: rows.map((a) => `${minutes(a.t_s)} ${a.message}${a.attack_id ? "" : " (false alarm)"}`),
        marker: { size: 10, color: rows.map((a) => (a.attack_id ? color(DETECTOR_COLOR[det]) : color("--muted"))) },
        hovertemplate: "%{text}<extra></extra>" });
    }
    return traces;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [d, dayAlerts, segments.data, theme]);

  if (data.loading) return <p className="loading">Loading the security results…</p>;
  if (!d || !d.available)
    return (
      <div className="empty">
        <h2>No security results yet</h2>
        <p>
          Run the attack scenarios with{" "}
          <code>python -m src.scenarios.run_scenarios --scenarios S4_no_attack S4_attacked S4_defended</code>,
          then press Reload results.
        </p>
      </div>
    );

  const ind = d.indicators;
  const ok = ind.S4_no_attack ?? {};
  const hit = ind.S4_attacked ?? {};
  const def = ind.S4_defended ?? {};
  const change = (s: Record<string, number>, k: string) => ((s[k] - ok[k]) / ok[k]) * 100;
  const days = seeds.length;
  const charts: { key: string; title: string; unit: string }[] = [
    { key: "mean_delivery_time_s", title: "Mean delivery time", unit: "s" },
    { key: "mean_waiting_time_s", title: "Waiting per trip", unit: "s" },
    { key: "drone_deliveries_failed", title: "Drone deliveries failed", unit: "parcels" },
  ];
  const families = [
    { name: "Drones (GPS)", rate: def.drone_detection_rate_pct, delay: def.drone_detection_delay_s,
      falseAlarms: `${num(ok.drone_false_alarms)} flights` },
    { name: "Traffic data", rate: def.traffic_detection_rate_pct, delay: def.traffic_detection_delay_s,
      falseAlarms: `${num(ok.traffic_false_alarm_rate_pct, 1)} % of readings` },
    { name: "Traffic light sensors", rate: def.light_detection_delay_s !== undefined ? 100 : undefined,
      delay: def.light_detection_delay_s, falseAlarms: `${num(ok.light_false_alarms)} times` },
  ];

  return (
    <article className="page">
      <header className="page-head">
        <h1>The twin under cyber-attack</h1>
        <p className="lede">
          Scenario S4 is S3 (AI dispatch and routing) with the AI traffic light switched on. Four attacks hit it at the
          same time, on each of the {days} days: two on the drones' GPS, one on the traffic data the AI forecast reads,
          one on the AI light's sensors. It runs three ways: no attack, attacked with no defence, and attacked with the
          detectors on.
        </p>
      </header>

      <section className="verdict">
        <p className="verdict-main">
          With no defence, the attacks make deliveries <strong>{pct(change(hit, "mean_delivery_time_s"))}</strong> slower
          and waiting <strong>{pct(change(hit, "mean_waiting_time_s"))}</strong> longer, and{" "}
          <strong>{num(hit.drone_deliveries_failed)}</strong> drone deliveries fail per hour. With the detectors on,
          almost no drone delivery fails and deliveries are only{" "}
          <strong>{pct(change(def, "mean_delivery_time_s"))}</strong> slower.{" "}
          {def.mean_waiting_time_s > hit.mean_waiting_time_s
            ? <>Waiting, though, gets worse (<strong>{pct(change(def, "mean_waiting_time_s"))}</strong>): while the
                traffic light runs its fixed plan in safe mode, it loses the AI's gain.</>
            : <>Waiting is back to <strong>{pct(change(def, "mean_waiting_time_s"))}</strong>.</>}
        </p>
        <dl className="readout readout-row">
          {families.map((f) => (
            <div key={f.name}>
              <dt>{f.name}: attacks caught</dt>
              <dd>{f.rate === undefined ? "–" : `${f.rate.toFixed(0)} %`} in {num(f.delay)} s</dd>
            </div>
          ))}
          <div><dt>Alerts with no attack (false alarms)</dt><dd>{num(ok.alerts_raised)} per hour</dd></div>
        </dl>
      </section>

      <div className="three-col">
        {charts.map((c) => (
          <figure className="chart" key={c.key}>
            <figcaption>
              {c.title}
              <span className="dir">{c.unit}, mean of {days} days, lower is better</span>
            </figcaption>
            <Plot height={300} label={c.title}
              data={[{
                type: "bar",
                x: d.scenarios.map((s) => s.label),
                y: d.scenarios.map((s) => ind[s.id]?.[c.key] ?? 0),
                marker: { color: d.scenarios.map((s) => color(SCEN_COLOR[s.id])) },
                text: d.scenarios.map((s) => num(ind[s.id]?.[c.key], c.unit === "s" ? 0 : 1)),
                textposition: "outside", cliponaxis: false,
                hovertemplate: `%{x}: %{y:.1f} ${c.unit}<extra></extra>`,
              }]}
              layout={{ margin: { l: 44, r: 8, t: 24, b: 40 }, showlegend: false, bargap: 0.4,
                yaxis: { rangemode: "tozero" }, xaxis: { tickfont: { size: 12, color: theme.ink } } }} />
          </figure>
        ))}
      </div>

      <section>
        <h2>The four attacks</h2>
        <div className="table-scroll">
          <table className="data">
            <thead>
              <tr><th>Attack</th><th>When</th><th>What it does</th><th>How it is caught</th><th>What the twin does</th></tr>
            </thead>
            <tbody>
              {d.attacks.map((a) => (
                <tr key={a.attack_id}>
                  <td><strong>{ATTACKS[a.kind].name}</strong><br /><span className="muted">{a.target}</span></td>
                  <td className="num">{minutes(a.start_s)}–{minutes(a.end_s)}</td>
                  <td>{ATTACKS[a.kind].effect}</td>
                  <td>{ATTACKS[a.kind].caught}</td>
                  <td>{ATTACKS[a.kind].response}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="two-col">
        <figure className="chart">
          <figcaption>
            Where the alerts came from
            <span className="dir">day {day}, defended run; red circles are the GPS attack zones, grey dots false alarms</span>
          </figcaption>
          {map && (
            <Plot height={420} label="Map of the attack zones and alerts" data={map}
              layout={{ margin: { l: 0, r: 0, t: 0, b: 0 }, showlegend: true, uirevision: "keep",
                legend: { orientation: "h", y: 0, bgcolor: "rgba(0,0,0,0)" },
                map: { style: theme.mode === "dark" ? "carto-darkmatter" : "carto-positron", zoom: 14,
                  center: { lat: 49.036, lon: 2.074 } } }} />
          )}
        </figure>
        <AlertLog alerts={dayAlerts} seeds={seeds} day={day} onDay={setSeed} />
      </div>

      <p className="note">
        The detectors are tuned on normal days: the traffic-data check raises an alarm on about 1 % of normal readings,
        the drone and light checks raised none in the runs without attack. Detection delay is counted from the moment an
        attack starts touching a flight, a street or the light. Settings are in the <code>security:</code> block of
        config.yaml; the threat model is in docs/threat_model.md.
      </p>
    </article>
  );
}

function AlertLog({ alerts, seeds, day, onDay }: {
  alerts: SecurityAlert[]; seeds: number[]; day: number; onDay: (d: number) => void;
}) {
  const [shown, setShown] = useState(25);
  return (
    <section className="chart">
      <figcaption>
        Alert log
        <span className="dir">
          {alerts.length} alerts in the defended run of day{" "}
          <select value={day} onChange={(e) => onDay(Number(e.target.value))} aria-label="Day">
            {seeds.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </span>
      </figcaption>
      <div className="table-scroll" style={{ maxHeight: 400 }}>
        <table className="data">
          <thead><tr><th>Time</th><th>Detector</th><th>Alert</th></tr></thead>
          <tbody>
            {alerts.slice(0, shown).map((a, i) => (
              <tr key={i}>
                <td className="num">{minutes(a.t_s)}</td>
                <td>{DETECTOR_LABEL[a.detector] ?? a.detector}</td>
                <td>{a.message}{a.attack_id ? "" : <strong> (false alarm)</strong>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {alerts.length > shown && (
        <button type="button" className="quiet" onClick={() => setShown(shown + 50)}>Show more alerts</button>
      )}
    </section>
  );
}
