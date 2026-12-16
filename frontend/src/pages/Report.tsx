import { useEffect, useState } from "react";
import { getJSON } from "../api";
import LayoutMap from "../components/LayoutMap";
import { formatChange, formatValue, isImprovement } from "../format";
import { minutes } from "../jobs";
import type { LayoutJob, Meta } from "../types";

const KEY_INDICATORS = ["mean_delivery_time_s", "deliveries_by_drone", "vans_in_traffic",
  "congested_street_intervals_pct"];
const SCENARIO_NAMES: Record<string, string> = {
  S1_ground_only: "S1 · Ground only",
  S2_ground_drones: "S2 · Ground + drones",
  S3_ai_optimized: "S3 · AI optimized",
};

const change = (mine: number | null | undefined, ref: number | null | undefined) =>
  mine == null || ref == null || ref === 0 ? null : ((mine - ref) / Math.abs(ref)) * 100;

/** A finished layout simulation: the layout, then its results next to the official layout's. */
export default function Report({ id, meta }: { id: string; meta: Meta }) {
  const [job, setJob] = useState<LayoutJob | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let timer = 0;
    let stopped = false;
    const load = () => getJSON<LayoutJob>(`/layouts/jobs/${id}`)
      .then((j) => {
        if (stopped) return;
        setJob(j);
        if (j.status === "queued" || j.status === "running") timer = window.setTimeout(load, 2000);
      })
      .catch((e: Error) => !stopped && setError(e.message));
    load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [id]);

  if (error) return <div className="empty"><h2>Report not found</h2><p>{error}</p></div>;
  if (!job) return <p className="loading">Loading the report…</p>;

  const sent = new Date(job.created_at).toLocaleString("en-GB", { dateStyle: "long", timeStyle: "short" });
  const traffic = job.level === "peak" ? "peak hour" : "off-peak";

  if (job.status !== "done" || !job.results)
    return (
      <article className="page">
        <header className="page-head">
          <h1>Layout report</h1>
          <p className="lede">Sent on {sent}.</p>
        </header>
        {job.status === "failed" ? (
          <div className="empty"><h2>The simulation failed</h2><p>{job.error}</p>
            <p><a className="button" href="#layout">Back to the drone layout</a></p></div>
        ) : (
          <div className="panel progress">
            <span className="live-tag">{job.status === "queued" ? "Waiting" : "Simulating"}</span>
            <p>{job.step}{job.status === "queued" && job.position ? `: number ${job.position} in line` : ""}.</p>
            <p className="muted">Ready in {minutes(job.wait_s ?? job.estimate_s)}. This page updates by itself.</p>
          </div>
        )}
      </article>
    );

  const { mine, official } = job.results;
  const s1 = mine.S1_ground_only;
  const droneScenarios = Object.keys(mine).filter((s) => s !== "S1_ground_only");
  const s2Mine = mine.S2_ground_drones;
  const s2Official = official.S2_ground_drones;
  const stats = job.preview.stats;
  const hubs = job.layout.hubs;
  const indicatorList = Object.keys(s1).filter((k) => meta.indicators[k]);

  return (
    <article className="page report">
      <header className="page-head report-head">
        <div>
          <h1>Layout report</h1>
          <p className="lede">
            One simulated {traffic}, sent on {sent}. Your layout is compared with the official layout from the
            project's configuration, on exactly the same traffic.
          </p>
        </div>
        <div className="actions no-print">
          <button type="button" className="button" onClick={() => window.print()}>Print or save as PDF</button>
          <a className="button" href="#layout">Back to the drone layout</a>
        </div>
      </header>

      <div className="report-split">
        <div className="screen">
          <LayoutMap layout={job.layout} routes={job.preview.routes} height={460} label="Map of the simulated layout" />
        </div>
        <section className="panel">
          <h2>The layout</h2>
          <dl className="facts">
            {hubs.map((h) => (
              <div key={h.id}><dt>{h.id === "HUB_A" ? "Hub A" : "Hub B"}</dt>
                <dd>{h.lat.toFixed(5)}° N, {h.lon.toFixed(5)}° E</dd></div>
            ))}
            <div><dt>No-fly zone</dt>
              <dd>{job.layout.zone.lat.toFixed(5)}° N, {job.layout.zone.lon.toFixed(5)}° E, radius {job.layout.zone.radius_m} m</dd></div>
            <div><dt>Destinations drones can reach</dt><dd>{stats.reachable} of {stats.destinations} test points</dd></div>
            <div><dt>Flights around the zone</dt>
              <dd>{stats.detours}{stats.detours ? `, ${stats.median_detour_pct} % longer (median)` : ""}</dd></div>
          </dl>
        </section>
      </div>

      {s2Mine && s2Official && (
        <section className="vitals" aria-label="Your layout against the official layout, S2">
          <dl>
            {KEY_INDICATORS.filter((k) => meta.indicators[k]).map((k) => {
              const info = meta.indicators[k];
              const c = change(s2Mine[k], s2Official[k]);
              const good = isImprovement(c, info);
              return (
                <div key={k} className="vital">
                  <dt>{info.label}</dt>
                  <dd>{formatValue(s2Mine[k], info)}</dd>
                  <p className={`vital-note ${good === true ? "good" : good === false ? "bad" : ""}`}>
                    {c === null || Math.abs(c) < 0.05 ? "same as the official layout"
                      : `${formatChange(c)} vs the official layout (${formatValue(s2Official[k], info)})`}
                  </p>
                </div>
              );
            })}
          </dl>
        </section>
      )}

      {droneScenarios.map((s) => (
        <section key={s}>
          <h2>{SCENARIO_NAMES[s] ?? s}</h2>
          <div className="table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th scope="col">Indicator</th>
                  <th scope="col" className="num">Vans only (S1)</th>
                  <th scope="col" className="num">Official layout</th>
                  <th scope="col" className="num">Your layout</th>
                  <th scope="col" className="num">Yours vs official</th>
                </tr>
              </thead>
              <tbody>
                {indicatorList.map((k) => {
                  const info = meta.indicators[k];
                  const c = change(mine[s][k], official[s]?.[k]);
                  const good = isImprovement(c, info);
                  return (
                    <tr key={k}>
                      <th scope="row">{info.label}<span className="dir">{info.lower_is_better ? "lower is better" : "higher is better"}</span></th>
                      <td className="num">{formatValue(s1[k], info)}</td>
                      <td className="num">{formatValue(official[s]?.[k], info)}</td>
                      <td className="num">{formatValue(mine[s][k], info)}</td>
                      <td className={`num delta-cell ${good === true ? "good" : good === false ? "bad" : ""}`}>
                        {c === null ? "—" : Math.abs(c) < 0.05 ? "same" : formatChange(c)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      ))}

      <p className="note">
        One simulated day only, so small differences can come from chance. The official results on the other pages
        use 5 days and the official layout; this report does not change them.
      </p>
    </article>
  );
}
