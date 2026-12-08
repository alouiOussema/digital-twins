import { useMemo, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { useTheme } from "../components/theme";
import { formatChange, formatValue, isImprovement, scenarioColor, shortLabel } from "../format";
import { cell, scenarioLabel } from "../summary";
import type { Meta, Summary } from "../types";

const DEFAULT = ["mean_delivery_time_s", "congested_street_intervals_pct", "mean_travel_time_s", "vans_in_traffic"];

export default function Scenarios({ meta, summary }: { meta: Meta; summary: Summary }) {
  const available = summary.indicators.map((r) => r.indicator);
  const [chosen, setChosen] = useState<string[]>(DEFAULT.filter((i) => available.includes(i)));
  const [daily, setDaily] = useState<string>(chosen[0] ?? available[0]);
  const perSeed = useApi<{ scenario: string; seed: number; value: number }[]>(
    `/indicators/${daily}`, { level: summary.level });

  const theme = useTheme();
  const toggle = (i: string) =>
    setChosen((c) => (c.includes(i) ? c.filter((x) => x !== i) : [...c, i]));

  const dailyChart = useMemo(() => {
    if (!perSeed.data) return null;
    return summary.scenarios.map((s) => {
      const rows = perSeed.data!.filter((r) => r.scenario === s);
      return {
        type: "scatter", mode: "markers", name: shortLabel(scenarioLabel(meta, s)),
        x: rows.map(() => shortLabel(scenarioLabel(meta, s))), y: rows.map((r) => r.value),
        text: rows.map((r) => `Day ${r.seed}`), hovertemplate: "%{text}: %{y:,.1f}<extra></extra>",
        marker: { size: 12, color: scenarioColor(s), opacity: 0.9, line: { width: 1, color: theme.panel } },
      };
    });
  }, [perSeed.data, summary, meta, theme]);

  return (
    <article className="page">
      <header className="page-head">
        <h1>Scenarios compared</h1>
        <p className="lede">
          Bars show the mean over {summary.seeds.length} simulated days; the whisker shows how much the result
          moves from one day to another.
        </p>
      </header>

      <fieldset className="chips">
        <legend>Indicators to chart</legend>
        {available.map((i) => (
          <label key={i} className="chip">
            <input type="checkbox" checked={chosen.includes(i)} onChange={() => toggle(i)} />
            {meta.indicators[i]?.label ?? i}
          </label>
        ))}
      </fieldset>

      <div className="chart-grid">
        {chosen.map((indicator) => {
          const info = meta.indicators[indicator];
          const cells = summary.scenarios.map((s) => cell(summary, indicator, s));
          return (
            <figure key={indicator} className="chart">
              <figcaption>
                {info?.label ?? indicator}
                <span className="dir">{info?.lower_is_better ? "lower is better" : "higher is better"}</span>
              </figcaption>
              <Plot height={260} label={`${info?.label} by scenario`}
                data={[{
                  type: "bar",
                  x: summary.scenarios.map((s) => shortLabel(scenarioLabel(meta, s))),
                  // times are charted in minutes, like the labels
                  y: cells.map((c) => (c?.mean == null ? null : info?.unit === "s" ? c.mean / 60 : c.mean)),
                  error_y: { type: "data", array: cells.map((c) => (info?.unit === "s" ? (c?.std ?? 0) / 60 : c?.std ?? 0)),
                    color: theme.ink, thickness: 1.2, width: 6 },
                  marker: { color: summary.scenarios.map(scenarioColor) },
                  text: cells.map((c) => formatValue(c?.mean, info)),
                  textposition: "inside", insidetextanchor: "start",
                  textfont: { color: "#ffffff", size: 13 },
                  hovertemplate: "%{x}: %{text}<extra></extra>",
                }]}
                layout={{ margin: { l: 44, r: 8, t: 16, b: 32 }, showlegend: false, bargap: 0.45,
                  yaxis: { ticksuffix: info?.unit === "s" ? " min" : info?.unit === "%" ? " %" : "" } }} />
            </figure>
          );
        })}
      </div>

      <section>
        <h2>All indicators</h2>
        <div className="table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th scope="col">Indicator</th>
                {summary.scenarios.map((s) => (
                  <th scope="col" key={s} className="num">{shortLabel(scenarioLabel(meta, s))}</th>
                ))}
                {summary.scenarios.filter((s) => s !== meta.baseline).map((s) => (
                  <th scope="col" key={`c${s}`} className="num">{shortLabel(scenarioLabel(meta, s))} vs S1</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {summary.indicators.map((row) => {
                const info = meta.indicators[row.indicator];
                return (
                  <tr key={row.indicator}>
                    <th scope="row">{info?.label ?? row.indicator}</th>
                    {summary.scenarios.map((s) => (
                      <td key={s} className="num">{formatValue(row.values[s]?.mean, info)}</td>
                    ))}
                    {summary.scenarios.filter((s) => s !== meta.baseline).map((s) => {
                      const c = row.values[s]?.change_pct;
                      const good = isImprovement(c, info);
                      return (
                        <td key={`c${s}`} className={`num delta-cell ${good === true ? "good" : good === false ? "bad" : ""}`}>
                          {formatChange(c)}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h2>Day by day</h2>
        <label className="field inline">
          Indicator
          <select value={daily} onChange={(e) => setDaily(e.target.value)}>
            {available.map((i) => (
              <option key={i} value={i}>{meta.indicators[i]?.label ?? i}</option>
            ))}
          </select>
        </label>
        {dailyChart && (
          <figure className="chart" style={{ marginTop: "0.75rem" }}>
            <figcaption>
              {meta.indicators[daily]?.label ?? daily}
              <span className="dir">one dot per simulated day</span>
            </figcaption>
            <Plot height={280} label="Indicator value for each simulated day" data={dailyChart}
              layout={{ showlegend: false, margin: { l: 56, r: 8, t: 16, b: 32 } }} />
          </figure>
        )}
      </section>
    </article>
  );
}
