import { useEffect, useMemo, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { clock, scenarioColor, shortLabel, longLabel } from "../format";
import { scenarioLabel } from "../summary";
import type { Drones, Flight, Meta, Segment, Summary, Traffic } from "../types";

const DRONE = "#22d3ee";
const NO_DATA = "#2c4a80";
const TICK_MS = 100; // animation frame
const SIM_SECONDS_PER_TICK = 15; // one simulated hour plays in 24 s

function bandOf(meta: Meta, ratio: number | undefined) {
  if (ratio === undefined) return { name: "No traffic", color: NO_DATA };
  for (const b of meta.congestion_bands) if (ratio >= b.min_ratio) return b;
  return meta.congestion_bands[meta.congestion_bands.length - 1];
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
  const [time, setTime] = useState(1800);
  const [playing, setPlaying] = useState(false);

  const run = summary.runs.find((r) => r.scenario === scenario && r.seed === seed);
  const segments = useApi<Segment[]>("/segments");
  const traffic = useApi<Traffic>(run ? `/runs/${run.run_id}/traffic` : null);
  const drones = useApi<Drones>(run ? `/runs/${run.run_id}/drones` : null);

  const step = traffic.data?.interval_s ?? 300;
  const intervals = traffic.data?.intervals ?? [];
  const end = intervals.length ? intervals[intervals.length - 1] + step : 3600;
  const interval = Math.min(Math.floor(time / step) * step, intervals[intervals.length - 1] ?? 0);

  // play: advance the clock, stop at the end of the hour
  useEffect(() => {
    if (!playing) return;
    const id = window.setInterval(() => {
      setTime((t) => {
        const next = t + SIM_SECONDS_PER_TICK;
        if (next >= end) {
          setPlaying(false);
          return end;
        }
        return next;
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
  }, [segments.data, traffic.data, interval, meta]);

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
        line: { color: "#ff3d71", width: 2 },
        fillcolor: "rgba(255,61,113,0.16)",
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
      textfont: { size: 13, color: "#e8f1ff" },
      marker: { size: 16, color: "#ffffff" },
      hoverinfo: "text",
    };
    return [...zones, hubs];
  }, [meta]);

  // drones in the air at the current time, each with a short trail
  const { droneTraces, inAir } = useMemo(() => {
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
        // a soft halo under each drone so it glows on the dark map
        { type: "scattermap", mode: "markers", name: "Drone glow", lat: pos.lat, lon: pos.lon,
          marker: { size: 26, color: DRONE, opacity: 0.25 }, hoverinfo: "skip", showlegend: false },
        { type: "scattermap", mode: "markers", name: "Drones in the air", lat: pos.lat, lon: pos.lon,
          text: pos.text, hoverinfo: "text",
          marker: { size: 11, color: DRONE } },
      ],
    };
  }, [drones.data, time]);

  const area = meta.area;
  const layout = useMemo(
    () => ({
      margin: { l: 0, r: 0, t: 0, b: 0 },
      uirevision: "keep-zoom",
      showlegend: true,
      legend: { x: 0.01, y: 0.99, bgcolor: "rgba(10,26,58,0.85)", bordercolor: "#23437e", borderwidth: 1,
        font: { color: "#e8f1ff" } },
      map: {
        style: "carto-darkmatter",
        zoom: 14,
        pitch: 45, // tilted, like looking over the district from a drone
        bearing: -12,
        center: { lat: (area.south + area.north) / 2, lon: (area.west + area.east) / 2 },
      },
    }),
    [area],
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
  }, [traffic.data, scenario]);

  return (
    <article className="page page-wide">
      <header className="page-head">
        <h1>City map</h1>
        <p className="lede">Each street is coloured by its speed compared with its limit. Press play to watch the hour unfold.</p>
      </header>

      <div className="controls">
        <div className="segmented" role="radiogroup" aria-label="Scenario">
          {summary.scenarios.map((s) => (
            <button key={s} type="button" role="radio" aria-checked={scenario === s}
              style={{ ["--accent" as string]: scenarioColor(s) }} onClick={() => setScenario(s)}>
              <strong>{shortLabel(scenarioLabel(meta, s))}</strong> {longLabel(scenarioLabel(meta, s))}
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
          <div className="map-frame">
            {segments.data && traffic.data ? (
              <Plot height={600} label={`Map of Cergy at ${clock(time)}`}
                data={[...streetTraces, ...fixedTraces, ...droneTraces]} layout={layout} />
            ) : (
              <p className="loading">Loading the streets…</p>
            )}
            <div className="player">
              <button type="button" className="play" onClick={() => {
                if (time >= end) setTime(0);
                setPlaying((p) => !p);
              }} aria-label={playing ? "Pause" : "Play the hour"}>
                {playing ? "❚❚" : "▶"}
              </button>
              <input type="range" min={0} max={end} step={5} value={time} aria-label="Time in the simulated hour"
                onChange={(e) => { setPlaying(false); setTime(Number(e.target.value)); }} />
              <output className="clock">{clock(time)}</output>
            </div>
          </div>

          <aside className="map-side" aria-live="polite">
            <dl className="readout">
              <div><dt>Congested streets</dt><dd>{now ? `${now.congested_pct.toFixed(0)} %` : "—"}</dd></div>
              <div><dt>Mean street speed</dt><dd>{now ? `${now.mean_speed_kmh.toFixed(0)} km/h` : "—"}</dd></div>
              <div><dt>Drones in the air</dt><dd>{drones.data?.flights.length ? inAir : "none"}</dd></div>
              <div>
                <dt>Drone missions this hour</dt>
                <dd>{drones.data?.missions.length ? `${completed} flown` : "none"}</dd>
                {rejected > 0 && <p className="dd-note">{rejected} rejected (too heavy or too far)</p>}
              </div>
            </dl>
            {timeline && (
              <div>
                <p className="chart-title">Congested streets through the hour</p>
                <Plot height={190} label="Share of congested streets over the simulated hour" data={timeline}
                  layout={{
                    margin: { l: 36, r: 8, t: 8, b: 32 },
                    showlegend: false,
                    xaxis: { title: { text: "minutes" }, range: [0, end / 60] },
                    yaxis: { ticksuffix: " %", rangemode: "tozero" },
                    shapes: [{ type: "line", x0: time / 60, x1: time / 60, y0: 0, y1: 1, yref: "paper",
                      line: { color: "#22d3ee", width: 1.5, dash: "dot" } }],
                  }} />
              </div>
            )}
          </aside>
        </div>
      )}
    </article>
  );
}
