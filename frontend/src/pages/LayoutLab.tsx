import { useEffect, useMemo, useRef, useState } from "react";
import { postJSON, useApi } from "../api";
import LayoutMap from "../components/LayoutMap";
import { minutes, useJobs } from "../jobs";
import type { Layout, LayoutHub, LayoutJob, LayoutPreview, LayoutSites, Site } from "../types";

const HUB_NAMES: Record<string, string> = { HUB_A: "Hub A", HUB_B: "Hub B" };
const STEP = 0.0001;                       // about 10 m
const near = (a: number, b: number) => Math.abs(a - b) < 0.00005;
const samePlace = (p: { lat: number; lon: number }, s: Site) => near(p.lat, s.lat) && near(p.lon, s.lon);

const STATUS_TEXT: Record<LayoutJob["status"], string> = {
  queued: "Waiting", running: "Simulating", done: "Ready", failed: "Failed",
};

function Slider({ label, value, min, max, step, format, onChange }: {
  label: string; value: number; min: number; max: number; step: number;
  format: (v: number) => string; onChange: (v: number) => void;
}) {
  return (
    <label className="slider">
      <span className="slider-head"><span>{label}</span><output>{format(value)}</output></span>
      <input type="range" min={min} max={max} step={step} value={value}
        onChange={(e) => onChange(Number(e.target.value))} />
    </label>
  );
}

export default function LayoutLab() {
  const sites = useApi<LayoutSites>("/layouts/sites");
  const { jobs, submit } = useJobs();
  const [layout, setLayout] = useState<Layout | null>(null);
  const [preview, setPreview] = useState<LayoutPreview | null>(null);
  const [checking, setChecking] = useState(false);
  const [level, setLevel] = useState("peak");
  const [includeAi, setIncludeAi] = useState(false);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const request = useRef(0);

  useEffect(() => {
    if (sites.data && !layout) setLayout(sites.data.official);
  }, [sites.data, layout]);

  // the preview follows the sliders, a moment after they stop
  useEffect(() => {
    if (!layout) return;
    const mine = ++request.current;
    setChecking(true);
    const timer = window.setTimeout(() => {
      postJSON<LayoutPreview>("/layouts/preview", layout)
        .then((p) => mine === request.current && setPreview(p))
        .catch((e: Error) => mine === request.current
          && setPreview({ errors: [{ field: "", message: e.message }], stats: null, routes: [] }))
        .finally(() => mine === request.current && setChecking(false));
    }, 150);
    return () => window.clearTimeout(timer);
  }, [layout]);

  const official = sites.data?.official;
  const isOfficial = useMemo(() => !!(official && layout
    && layout.hubs.every((h, i) => near(h.lat, official.hubs[i].lat) && near(h.lon, official.hubs[i].lon))
    && near(layout.zone.lat, official.zone.lat) && near(layout.zone.lon, official.zone.lon)
    && layout.zone.radius_m === official.zone.radius_m), [layout, official]);

  const officialStats = useOfficialStats(official);

  if (sites.loading || !layout) return <p className="loading">Loading the drone layout…</p>;
  if (!sites.data) return <p className="empty">{sites.error}</p>;
  const { area, limits } = sites.data;
  const hubSites = sites.data.sites.hubs;
  const zoneSites = sites.data.sites.zones;

  const setHub = (id: string, change: Partial<LayoutHub>) =>
    setLayout((l) => l && { ...l, hubs: l.hubs.map((h) => (h.id === id ? { ...h, ...change } : h)) });
  const setZone = (change: Partial<Layout["zone"]>) => setLayout((l) => l && { ...l, zone: { ...l.zone, ...change } });
  const errorsFor = (field: string) => preview?.errors.filter((e) => e.field === field) ?? [];
  const valid = preview !== null && preview.errors.length === 0 && !checking;
  const stats = preview?.stats;

  const send = async () => {
    setSending(true);
    setSendError(null);
    try {
      await submit(layout, level, includeAi);
    } catch (e) {
      setSendError((e as Error).message);
    } finally {
      setSending(false);
    }
  };

  const latFmt = (v: number) => `${v.toFixed(4)}° N`;
  const lonFmt = (v: number) => `${v.toFixed(4)}° E`;
  const estimate = 25 + 25 + (includeAi ? 60 : 0) + 15;

  return (
    <article className="page">
      <header className="page-head">
        <h1>Drone layout</h1>
        <p className="lede">
          Move the two hubs and the no-fly zone: the map shows at once how drones would fly. When a layout looks
          right, simulate its traffic to see its effect on deliveries and congestion.
        </p>
      </header>

      <div className="lab">
        <form className="lab-form" onSubmit={(e) => { e.preventDefault(); if (valid) send(); }}>
          {layout.hubs.map((hub) => {
            const site = hubSites.find((s) => samePlace(hub, s));
            const errs = errorsFor(hub.id);
            return (
              <fieldset key={hub.id} className={`panel lab-group${errs.length ? " has-error" : ""}`}>
                <legend>{HUB_NAMES[hub.id]}</legend>
                <label className="field">
                  Real site
                  <select value={site?.name ?? ""} onChange={(e) => {
                    const s = hubSites.find((x) => x.name === e.target.value);
                    if (s) setHub(hub.id, { lat: s.lat, lon: s.lon });
                  }}>
                    {!site && <option value="">Custom position</option>}
                    {hubSites.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
                  </select>
                </label>
                <Slider label="South to north" value={hub.lat} min={area.south} max={area.north} step={STEP}
                  format={latFmt} onChange={(v) => setHub(hub.id, { lat: v })} />
                <Slider label="West to east" value={hub.lon} min={area.west} max={area.east} step={STEP}
                  format={lonFmt} onChange={(v) => setHub(hub.id, { lon: v })} />
                {errs.map((e) => <p key={e.message} className="field-error">{e.message}</p>)}
              </fieldset>
            );
          })}

          <fieldset className={`panel lab-group${errorsFor("zone").length ? " has-error" : ""}`}>
            <legend>No-fly zone</legend>
            <label className="field">
              Real site
              <select value={zoneSites.find((s) => samePlace(layout.zone, s))?.name ?? ""} onChange={(e) => {
                const s = zoneSites.find((x) => x.name === e.target.value);
                if (s) setZone({ lat: s.lat, lon: s.lon, radius_m: s.radius_m ?? layout.zone.radius_m });
              }}>
                {!zoneSites.some((s) => samePlace(layout.zone, s)) && <option value="">Custom position</option>}
                {zoneSites.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
              </select>
            </label>
            <Slider label="South to north" value={layout.zone.lat} min={area.south} max={area.north} step={STEP}
              format={latFmt} onChange={(v) => setZone({ lat: v })} />
            <Slider label="West to east" value={layout.zone.lon} min={area.west} max={area.east} step={STEP}
              format={lonFmt} onChange={(v) => setZone({ lon: v })} />
            <Slider label="Radius" value={layout.zone.radius_m} min={limits.radius_min_m} max={limits.radius_max_m}
              step={10} format={(v) => `${v} m`} onChange={(v) => setZone({ radius_m: v })} />
            {errorsFor("zone").map((e) => <p key={e.message} className="field-error">{e.message}</p>)}
          </fieldset>

          {[...errorsFor("hubs"), ...errorsFor("")].map((e) => <p key={e.message} className="field-error">{e.message}</p>)}

          <div className="panel lab-group">
            <p className="lab-title">Simulate the traffic</p>
            <label className="field">
              Traffic
              <select value={level} onChange={(e) => setLevel(e.target.value)}>
                <option value="peak">Peak hour</option>
                <option value="offpeak">Off-peak</option>
              </select>
            </label>
            <label className="check">
              <input type="checkbox" checked={includeAi} onChange={(e) => setIncludeAi(e.target.checked)} />
              Also simulate S3, the AI strategy (about 1 minute more)
            </label>
            <p className="note">One simulated day, {minutes(estimate)}. The official results are not changed.</p>
            <div className="actions">
              <button type="submit" className="button primary" disabled={!valid || sending}>
                {sending ? "Sending…" : "Simulate this layout"}
              </button>
              <button type="button" className="button" disabled={isOfficial}
                onClick={() => official && setLayout(official)}>
                Back to the official layout
              </button>
            </div>
            {sendError && <p className="field-error" role="alert">{sendError}</p>}
          </div>
        </form>

        <div className="lab-map">
          <div className="screen">
            <LayoutMap layout={layout} routes={preview?.routes ?? []} height={620} label="Map of the drone layout" />
            <div className="hud hud-legend">
              <ul className="legend-list">
                <li><span className="swatch" style={{ ["--c" as string]: "var(--drone)" }} />Direct flight</li>
                <li><span className="swatch" style={{ ["--c" as string]: "var(--band-2)" }} />Flight around the zone</li>
                <li><span className="swatch ring" style={{ ["--c" as string]: "var(--hub)" }} />Hub</li>
                <li><span className="swatch ring" style={{ ["--c" as string]: "var(--no-fly)" }} />No-fly zone</li>
              </ul>
            </div>
          </div>
          <dl className="readout readout-row" aria-live="polite">
            <div>
              <dt>Destinations drones can reach</dt>
              <dd>{stats ? `${Math.round((100 * stats.reachable) / stats.destinations)} %` : "—"}</dd>
              <p className="dd-note">{stats ? `${stats.reachable} of ${stats.destinations} test points` : "fix the layout first"}
                {stats && officialStats && !isOfficial ? `, official ${officialStats.reachable}` : ""}</p>
            </div>
            <div>
              <dt>Flights around the zone</dt>
              <dd>{stats ? stats.detours : "—"}</dd>
              <p className="dd-note">{stats && stats.detours ? `${stats.median_detour_pct} % longer (median)` : "none need a detour"}
                {stats && officialStats && !isOfficial ? `, official ${officialStats.detours}` : ""}</p>
            </div>
            <div>
              <dt>Average flight</dt>
              <dd>{stats?.mean_flight_m ? `${stats.mean_flight_m} m` : "—"}</dd>
              <p className="dd-note">from the nearest hub{stats && officialStats?.mean_flight_m && !isOfficial
                ? `, official ${officialStats.mean_flight_m} m` : ""}</p>
            </div>
            <div>
              <dt>Ending inside the zone</dt>
              <dd>{stats ? stats.in_zone : "—"}</dd>
              <p className="dd-note">these stay with a van</p>
            </div>
          </dl>
          <p className="note">
            Test points: {stats?.destinations ?? 500} destinations spread evenly over the district, each flown from
            the hub that reaches it fastest, with a 1 kg parcel. The map draws a sample of them.
          </p>
        </div>
      </div>

      <section>
        <h2>My reports</h2>
        {jobs.length === 0 ? (
          <p className="muted">No simulation yet. Reports are kept in this browser.</p>
        ) : (
          <div className="table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th scope="col">Sent</th>
                  <th scope="col">Traffic</th>
                  <th scope="col">Scenarios</th>
                  <th scope="col">Status</th>
                  <th scope="col"><span className="visually-hidden">Report</span></th>
                </tr>
              </thead>
              <tbody>
                {jobs.map((j) => (
                  <tr key={j.id}>
                    <td>{new Date(j.created_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}</td>
                    <td>{j.level === "peak" ? "Peak hour" : "Off-peak"}</td>
                    <td>{j.include_ai ? "S1, S2, S3" : "S1, S2"}</td>
                    <td>
                      <span className={`status status-${j.status}`}>{STATUS_TEXT[j.status]}</span>
                      {j.status === "queued" && j.position ? <span className="muted"> · number {j.position} in line</span> : null}
                      {j.status === "running" && j.step ? <span className="muted"> · {j.step}</span> : null}
                    </td>
                    <td className="num">{j.status === "done" && <a href={`#report/${j.id}`}>Open the report</a>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </article>
  );
}

/** The official layout's preview numbers, to compare with. */
function useOfficialStats(official: Layout | undefined) {
  const [stats, setStats] = useState<LayoutPreview["stats"]>(null);
  useEffect(() => {
    if (!official) return;
    postJSON<LayoutPreview>("/layouts/preview", official).then((p) => setStats(p.stats)).catch(() => undefined);
  }, [official]);
  return stats;
}
