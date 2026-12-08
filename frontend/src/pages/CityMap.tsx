import { useEffect, useMemo, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { color, useTheme } from "../components/theme";
import { bandColor, clock, scenarioColor, shortLabel, longLabel } from "../format";
import { scenarioLabel } from "../summary";
import type { Drones, Flight, Meta, Segment, Summary, Traffic } from "../types";

const TICK_MS = 100; // animation frame
const SIM_SECONDS_PER_TICK = 15; // one simulated hour plays in 24 s

/** The traffic state of a street, coloured from the theme (free flow ... jam). */
function bandOf(meta: Meta, ratio: number | undefined) {
  if (ratio === undefined) return { name: "No traffic", color: color("--no-traffic") };
  const bands = meta.congestion_bands;
  const i = bands.findIndex((b) => ratio >= b.min_ratio);
  const k = i === -1 ? bands.length - 1 : i;
  return { name: bands[k].name, color: bandColor(k) };
}

/** The map fills the window below the top bar and the controls. */
function useMapHeight() {
  const calc = () => Math.max(460, window.innerHeight - 230);
  const [h, setH] = useState(calc);
  useEffect(() => {
    const onResize = () => setH(calc());
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  return h;
}

function circle(lat: number, lon: number, radius: number) {
  const lats: number[] = [];
  const lons: number[] = [];
  for (let k = 0; k <= 48; k++) {
    const a = (2 * Math.PI * k) / 48;
    lats.push(lat + (radius * Math.sin(a)) / 111320);
    lons.push(lon + (radius * Math.cos(a)) / (111320 * Math.cos((lat * Math.PI) / 180)));
  }
  return { lats, lons };
}

/** Index of the last position at or before time t (binary search). */
function indexAt(f: Flight, t: number) {
  let lo = 0;
  let hi = f.t.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (f.t[mid] <= t) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

export default function CityMap({ meta, summary }: { meta: Meta; summary: Summary }) {
  const [scenario, setScenario] = useState(summary.scenarios[summary.scenarios.length - 1]);
  const [seed, setSeed] = useState(summary.seeds[0]);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(true); // the hour plays as soon as the page opens
  const theme = useTheme();
  const mapHeight = useMapHeight();

  const run = summary.runs.find((r) => r.scenario === scenario && r.seed === seed);
  const segments = useApi<Segment[]>("/segments");
  const traffic = useApi<Traffic>(run ? `/runs/${run.run_id}/traffic` : null);
  const drones = useApi<Drones>(run ? `/runs/${run.run_id}/drones` : null);

  const step = traffic.data?.interval_s ?? 300;
  const intervals = traffic.data?.intervals ?? [];
  const end = intervals.length ? intervals[intervals.length - 1] + step : 3600;
  const interval = Math.min(Math.floor(time / step) * step, intervals[intervals.length - 1] ?? 0);

  // play: advance the clock and start the hour again at the end
  useEffect(() => {
    if (!playing) return;
    const id = window.setInterval(() => {
      setTime((t) => {
        const next = t + SIM_SECONDS_PER_TICK;
        return next >= end ? 0 : next;
      });
    }, TICK_MS);
    return () => window.clearInterval(id);
  }, [playing, end]);

  // streets only change colour when the 5-minute interval changes
  const streetTraces = useMemo(() => {
    if (!segments.data || !traffic.data) return [];
    const ratios = traffic.data.ratios[String(interval)] ?? {};
    const groups = new Map<string, { color: string; lat: (number | null)[]; lon: (number | null)[]; text: (string | null)[] }>();
    for (const seg of segments.data) {
      const ratio = ratios[seg.segment_id];
      const band = bandOf(meta, ratio);
      if (!groups.has(band.name)) groups.set(band.name, { color: band.color, lat: [], lon: [], text: [] });
      const g = groups.get(band.name)!;
      const label = `${seg.name ?? "Unnamed street"}<br>${band.name}${ratio !== undefined ? ` · ${Math.round(ratio * 100)} % of the speed limit` : ""}`;
      for (const [lat, lon] of seg.shape) {
        g.lat.push(lat);
        g.lon.push(lon);
        g.text.push(label);
      }
      g.lat.push(null);
      g.lon.push(null);
      g.text.push(null);
    }
    const order = ["No traffic", ...meta.congestion_bands.map((b) => b.name)];
    return order
      .filter((n) => groups.has(n))
      .map((n) => {
        const g = groups.get(n)!;
        return {
          type: "scattermap",
          mode: "lines",
          name: n,
          lat: g.lat,
          lon: g.lon,
          text: g.text,
          hoverinfo: "text",
          line: { color: g.color, width: n === "No traffic" ? 1.5 : 4 },
        };
      });
  }, [segments.data, traffic.data, interval, meta, theme]);

  const fixedTraces = useMemo(() => {
    const zones = meta.no_fly_zones.map((z) => {
      const c = circle(z.lat, z.lon, z.radius_m);
      return {
        type: "scattermap",
        mode: "lines",
        fill: "toself",
        name: "No-fly zone",
        lat: c.lats,
        lon: c.lons,
        line: { color: color("--no-fly"), width: 2 },
        fillcolor: color("--no-fly") + "29",
        hoverinfo: "name",
      };
    });
    const hubs = {
      type: "scattermap",
      mode: "markers+text",
      name: "Drone hubs",
      lat: meta.hubs.map((h) => h.lat),
      lon: meta.hubs.map((h) => h.lon),
      text: meta.hubs.map((h) => h.id.replace("_", " ")),
      textposition: "top right",
      textfont: { size: 13, color: color("--ink") },
      marker: { size: 16, color: color("--hub") },
      hoverinfo: "text",
    };
    return [...zones, hubs];
  }, [meta, theme]);

  // drones in the air at the current time, each with a short trail
  const { droneTraces, inAir } = useMemo(() => {
    const DRONE = color("--drone");
    const flights = drones.data?.flights ?? [];
    const trailLat: (number | null)[] = [];
    const trailLon: (number | null)[] = [];
    const pos = { lat: [] as number[], lon: [] as number[], text: [] as string[] };
    for (const f of flights) {
      if (time < f.t[0] || time > f.t[f.t.length - 1]) continue;
      const i = indexAt(f, time);
      const from = Math.max(0, i - 10);
      trailLat.push(...f.lat.slice(from, i + 1), null);
      trailLon.push(...f.lon.slice(from, i + 1), null);
      pos.lat.push(f.lat[i]);
      pos.lon.push(f.lon[i]);
      pos.text.push(`${f.mission_id}<br>altitude ${Math.round(f.alt[i])} m`);
    }
    return {
      inAir: pos.lat.length,
      droneTraces: [
        { type: "scattermap", mode: "lines", name: "Drone trails", lat: trailLat, lon: trailLon,
          line: { color: DRONE, width: 2.5 }, opacity: 0.7, hoverinfo: "skip", showlegend: false },
        // a soft halo under each drone so it stands out from the streets
        { type: "scattermap", mode: "markers", name: "Drone glow", lat: pos.lat, lon: pos.lon,
          marker: { size: 26, color: DRONE, opacity: 0.25 }, hoverinfo: "skip", showlegend: false },
        { type: "scattermap", mode: "markers", name: "Drones in the air", lat: pos.lat, lon: pos.lon,
          text: pos.text, hoverinfo: "text",
          marker: { size: 11, color: DRONE } },
      ],
    };
  }, [drones.data, time, theme]);

  const area = meta.area;
  const layout = useMemo(
    () => ({
      margin: { l: 0, r: 0, t: 0, b: 0 },
      uirevision: "keep-zoom",
      showlegend: false, // the legend is drawn over the map as HTML (.hud-legend)
      map: {
        style: theme.mode === "dark" ? "carto-darkmatter" : "carto-positron",
        zoom: 14,
        pitch: 45, // tilted, like looking over the district from a drone
        bearing: -12,
        center: { lat: (area.south + area.north) / 2, lon: (area.west + area.east) / 2 },
      },
    }),
    [area, theme.mode],
  );

  const now = traffic.data?.timeline.find((r) => r.interval_start_s === interval);
  const completed = drones.data?.missions.filter((m) => m.status === "completed").length ?? 0;
  const rejected = (drones.data?.missions.length ?? 0) - completed;

  const timeline = useMemo(() => {
    if (!traffic.data) return null;
    const x = traffic.data.timeline.map((r) => r.interval_start_s / 60);
    return [
      { type: "scatter", mode: "lines", x, y: traffic.data.timeline.map((r) => r.congested_pct),
        line: { color: scenarioColor(scenario), width: 2.5, shape: "hv" }, fill: "tozeroy",
        fillcolor: scenarioColor(scenario) + "22", hovertemplate: "%{y:.1f} % congested<extra></extra>" },
    ];
  }, [traffic.data, scenario, theme]);

  const hudStats = [
    { label: "Congested streets", value: now ? `${now.congested_pct.toFixed(0)} %` : "—" },
    { label: "Mean street speed", value: now ? `${now.mean_speed_kmh.toFixed(0)} km/h` : "—" },
    { label: "Drones in the air", value: drones.data?.flights.length ? String(inAir) : "0" },
    { label: "Vehicles this interval", value: now ? now.vehicles.toLocaleString("en") : "—" },
  ];

  return (
    <article className="page">
      <header className="page-head">
        <h1>City map</h1>
        <p className="lede">Every street is coloured by its speed compared with its limit. The hour plays on a loop; drag the slider to stop at a moment.</p>
      </header>

      <div className="controls">
        <div className="segmented" role="radiogroup" aria-label="Scenario">
          {summary.scenarios.map((s) => (
            <button key={s} type="button" role="radio" aria-checked={scenario === s}
              style={{ ["--accent" as string]: scenarioColor(s) }} onClick={() => setScenario(s)}>
              <strong>{shortLabel(scenarioLabel(meta, s))}</strong>{longLabel(scenarioLabel(meta, s))}
            </button>
          ))}
        </div>
        <label className="field inline">
          Simulated day
          <select value={seed} onChange={(e) => setSeed(Number(e.target.value))}>
            {summary.seeds.map((s) => (
              <option key={s} value={s}>Day {s}</option>
            ))}
          </select>
        </label>
      </div>

      {!run ? (
        <p className="empty">No run for this scenario and day.</p>
      ) : traffic.error ? (
        <p className="empty">{traffic.error}</p>
      ) : (
        <div className="map-layout">
          <div className="screen">
            {segments.data && traffic.data ? (
              <Plot height={mapHeight} label={`Map of Cergy at ${clock(time)}`}
                data={[...streetTraces, ...fixedTraces, ...droneTraces]} layout={layout} />
            ) : (
              <p className="loading" style={{ padding: "2rem", minHeight: mapHeight }}>Loading the streets…</p>
            )}

            <div className="hud hud-legend" aria-label="Map legend">
              <ul className="legend-list">
                {meta.congestion_bands.map((b, i) => (
                  <li key={b.name}><span className="swatch" style={{ ["--c" as string]: bandColor(i) }} />{b.name}</li>
                ))}
                <li><span className="swatch" style={{ ["--c" as string]: "var(--no-traffic)" }} />No traffic</li>
                <li><span className="swatch ring" style={{ ["--c" as string]: "var(--hub)" }} />Drone hub</li>
                <li><span className="swatch dot" style={{ ["--c" as string]: "var(--drone)" }} />Drone</li>
                <li><span className="swatch ring" style={{ ["--c" as string]: "var(--no-fly)" }} />No-fly zone</li>
              </ul>
            </div>

            <div className="hud hud-player">
              <button type="button" className="play" onClick={() => setPlaying((p) => !p)}
                aria-label={playing ? "Pause" : "Play the hour"}>
                {playing ? "❚❚" : "▶"}
              </button>
              <input type="range" min={0} max={end} step={5} value={time} aria-label="Time in the simulated hour"
                onChange={(e) => { setPlaying(false); setTime(Number(e.target.value)); }} />
              <span className={`live-tag${playing ? "" : " paused"}`}>{playing ? "Playing" : "Paused"}</span>
              <output className="clock">{clock(time)}</output>
            </div>
          </div>

          <aside className="side-stack" aria-label="The district at this time">
            <dl className="readout" aria-live="polite">
              {hudStats.map((x) => (
                <div key={x.label}><dt>{x.label}</dt><dd>{x.value}</dd></div>
              ))}
              <div>
                <dt>Drone missions this hour</dt>
                <dd>{drones.data?.missions.length ? `${completed} flown` : "none"}</dd>
                {rejected > 0 && <p className="dd-note">{rejected} rejected: too heavy or too far</p>}
              </div>
            </dl>
            {timeline && (
              <figure className="chart">
                <figcaption>Congested streets<span className="dir">through the hour</span></figcaption>
                <Plot height={170} label="Share of congested streets over the simulated hour" data={timeline}
                  layout={{
                    margin: { l: 36, r: 6, t: 4, b: 28 },
                    showlegend: false,
                    xaxis: { ticksuffix: " min", range: [0, end / 60], nticks: 4 },
                    yaxis: { ticksuffix: " %", rangemode: "tozero", nticks: 4 },
                    shapes: [{ type: "line", x0: time / 60, x1: time / 60, y0: 0, y1: 1, yref: "paper",
                      line: { color: theme.ink, width: 1, dash: "dot" } }],
                  }} />
              </figure>
            )}
          </aside>
        </div>
      )}
    </article>
  );
}
