import { useMemo, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { color, useTheme } from "../components/theme";
import type { ForecastScore, Forecasting } from "../types";

const BASELINE = "baseline_seq";

/** "gru_v2_tuned" -> "v2_tuned"; the baseline has no version. */
const versionOf = (name: string) => name.match(/_(v\d.*)$/)?.[1] ?? null;

const VERSION_TEXT: Record<string, string> = {
  v1: "the street's own history",
  v2: "plus the streets just before and after it",
};
const describeVersion = (v: string) =>
  (VERSION_TEXT[v.replace(/_tuned$/, "")] ?? v) + (v.endsWith("_tuned") ? ", with tuned settings" : "");

function family(name: string): { label: string; color: string } {
  if (name === BASELINE) return { label: "Baseline", color: color("--model-base") };
  if (name.startsWith("gru")) return { label: "GRU", color: color("--model-gru") };
  if (name.startsWith("lstm")) return { label: "LSTM", color: color("--model-lstm") };
  if (name.startsWith("gradient_boosting")) return { label: "Gradient boosting", color: color("--model-gb") };
  if (name.startsWith("random_forest")) return { label: "Random forest", color: color("--model-rf") };
  return { label: name, color: color("--muted") };
}

function pretty(name: string) {
  if (name === BASELINE) return "Baseline (speed stays the same)";
  const v = versionOf(name);
  return `${family(name).label}${v ? ` ${v.replace("_", " ")}` : ""}`;
}

export default function Forecast() {
  const theme = useTheme();
  const data = useApi<Forecasting>("/forecasting");
  const horizons = data.data?.horizons ?? [];
  const [horizon, setHorizon] = useState<number | null>(null);
  const h = horizon ?? horizons[0] ?? 5;

  const versions = useMemo(() => {
    const all = new Set((data.data?.models ?? []).map((m) => versionOf(m.model_name)).filter(Boolean) as string[]);
    return [...all].sort();
  }, [data.data]);
  const [version, setVersion] = useState<string | null>(null);

  const at = (scores: ForecastScore[]) => scores.find((s) => s.horizon_min === h);
  const rows = useMemo(() => (data.data?.models ?? [])
    .map((m) => ({ name: m.model_name, score: at(m.scores), scores: m.scores }))
    .filter((r) => r.score)
    .sort((a, b) => a.score!.MAE - b.score!.MAE),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [data.data, h]);

  if (data.loading) return <p className="loading">Loading the forecasting results…</p>;
  if (!data.data || data.data.models.length === 0)
    return (
      <div className="empty">
        <h2>No forecasting results yet</h2>
        <p>
          Train the models with <code>python -m src.congestion_prediction.train_sequence_models</code>, publish them
          with <code>python -m src.congestion_prediction.publish_sequence_results</code>, then press Reload results.
        </p>
      </div>
    );

  const baseline = rows.find((r) => r.name === BASELINE);
  const best = rows.find((r) => r.name !== BASELINE);
  const gain = best && baseline ? 1 - best.score!.MAE / baseline.score!.MAE : null;

  // the chosen version: by default, the one of the most accurate model
  const shown = version ?? (best ? versionOf(best.name) : versions[versions.length - 1]) ?? null;
  const inVersion = rows.filter((r) => r.name === BASELINE || versionOf(r.name) === shown);
  const bars = [...inVersion].reverse();
  const curveModels = [...new Set(data.data.curves.map((c) => c.model_name))]
    .filter((m) => versionOf(m) === shown);

  return (
    <article className="page">
      <header className="page-head">
        <h1>Forecasting traffic up to 15 minutes ahead</h1>
        <p className="lede">
          Sequence models read the last 15 minutes of a street, minute by minute, and predict its speed 5, 10 and 15
          minutes later. They are tested on simulated days they never saw, against simpler models that see the same
          history.
        </p>
      </header>

      <div className="horizon-picker">
        <div className="segmented" role="radiogroup" aria-label="How far ahead">
          {horizons.map((x) => (
            <button key={x} type="button" role="radio" aria-checked={h === x}
              onClick={() => setHorizon(x)}>
              <strong>+{x}</strong>min
            </button>
          ))}
        </div>
        {versions.length > 1 && (
          <label className="field inline">
            Inputs
            <select value={shown ?? ""} onChange={(e) => setVersion(e.target.value)}>
              {versions.map((v) => (
                <option key={v} value={v}>{v.replace("_", " ")}: {describeVersion(v)}</option>
              ))}
            </select>
          </label>
        )}
      </div>

      {best && (
        <section className="verdict">
          <p className="verdict-main">
            At +{h} minutes, <strong>{pretty(best.name)}</strong> is the most accurate
            {gain !== null && <>: its error is <strong>{(gain * 100).toFixed(1)} % lower</strong> than the baseline</>}.
          </p>
          <dl className="readout readout-row">
            <div><dt>Average error</dt><dd>{best.score!.MAE.toFixed(2)} m/s</dd></div>
            <div><dt>Variation explained (R²)</dt><dd>{best.score!.R2.toFixed(2)}</dd></div>
            <div><dt>Error at peak time</dt><dd>{best.score!.MAE_peak.toFixed(2)} m/s</dd></div>
            <div><dt>Spots congested streets (F1)</dt><dd>{best.score!.congestion_F1.toFixed(2)}</dd></div>
          </dl>
        </section>
      )}

      <div className="two-col">
        <figure className="chart">
          <figcaption>
            Error at +{h} min
            <span className="dir">m/s, lower is better{shown ? ` · inputs ${shown.replace("_", " ")}` : ""}</span>
          </figcaption>
          <Plot height={70 + bars.length * 44} label={`Prediction error of each model at ${h} minutes`}
            data={[{
              type: "bar", orientation: "h",
              y: bars.map((r) => (r.name === BASELINE ? "Baseline" : pretty(r.name))),
              x: bars.map((r) => r.score!.MAE),
              marker: { color: bars.map((r) => family(r.name).color) },
              text: bars.map((r) => "  " + r.score!.MAE.toFixed(3) + (baseline && r.name !== BASELINE
                ? `  (${((r.score!.MAE / baseline.score!.MAE - 1) * 100).toFixed(1)} %)` : "")),
              textposition: "outside", cliponaxis: false,
              textfont: { size: 12 },
              hovertemplate: "%{y}: %{x:.3f} m/s<extra></extra>",
            }]}
            layout={{ margin: { l: 130, r: 120, t: 4, b: 32 }, showlegend: false, bargap: 0.35,
              xaxis: { rangemode: "tozero" },
              yaxis: { tickfont: { size: 12.5, color: theme.ink } } }} />
        </figure>

        <figure className="chart">
          <figcaption>
            How the error grows with the horizon
            <span className="dir">m/s, each line is one model</span>
          </figcaption>
          <Plot height={300} label="Prediction error against how far ahead the models look"
            data={inVersion.map((r) => ({
              type: "scatter", mode: "lines+markers", name: pretty(r.name),
              x: r.scores.map((s) => `+${s.horizon_min} min`), y: r.scores.map((s) => s.MAE),
              line: { color: family(r.name).color, width: r.name.startsWith("gru") || r.name.startsWith("lstm") ? 3 : 1.5,
                dash: r.name === BASELINE ? "dot" : "solid" },
              marker: { size: 7 },
              hovertemplate: "%{x}: %{y:.3f} m/s<extra>" + pretty(r.name) + "</extra>",
            }))}
            layout={{ margin: { l: 48, r: 8, t: 8, b: 64 }, legend: { orientation: "h", y: -0.22, x: 0 } }} />
        </figure>
      </div>

      {curveModels.length > 0 && (
        <figure className="chart">
          <figcaption>
            Learning curves
            <span className="dir">error on a validation day after each epoch; the best epoch is kept</span>
          </figcaption>
          <Plot height={260} label="Validation error after each training epoch"
            data={curveModels.map((m) => {
              const pts = data.data!.curves.filter((c) => c.model_name === m);
              return {
                type: "scatter", mode: "lines+markers", name: pretty(m),
                x: pts.map((c) => c.epoch), y: pts.map((c) => c.val_MAE),
                line: { color: family(m).color, width: 2.5 }, marker: { size: 6 },
                hovertemplate: "epoch %{x}: %{y:.3f} m/s<extra>" + pretty(m) + "</extra>",
              };
            })}
            layout={{ margin: { l: 48, r: 8, t: 8, b: 56 }, legend: { orientation: "h", y: -0.25, x: 0 },
              xaxis: { title: { text: "epoch" }, dtick: 1 }, yaxis: { title: { text: "m/s" } } }} />
        </figure>
      )}

      <section>
        <h2>Every model at +{h} minutes</h2>
        <div className="table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th scope="col">Model</th>
                <th scope="col">Inputs</th>
                {["MAE", "RMSE", "R²", "MAE at peak", "F1", "vs baseline"].map((k) => (
                  <th scope="col" key={k} className="num">{k}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const v = versionOf(r.name);
                const change = baseline ? (r.score!.MAE / baseline.score!.MAE - 1) * 100 : null;
                return (
                  <tr key={r.name} className={best && r.name === best.name ? "is-best-row" : undefined}>
                    <th scope="row">{pretty(r.name)}</th>
                    <td className="muted">{v ? describeVersion(v) : "the current speed"}</td>
                    <td className="num">{r.score!.MAE.toFixed(3)}</td>
                    <td className="num">{r.score!.RMSE.toFixed(3)}</td>
                    <td className="num">{r.score!.R2.toFixed(3)}</td>
                    <td className="num">{r.score!.MAE_peak.toFixed(3)}</td>
                    <td className="num">{r.score!.congestion_F1.toFixed(3)}</td>
                    <td className={`num ${change !== null && change < 0 ? "good" : ""}`}>
                      {r.name === BASELINE || change === null ? "—" : `${change.toFixed(1)} %`}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="note">
          Errors are on the speed of a street, in m/s, over every street and minute of the test days. Peak is the
          middle hour of the three simulated hours. F1 measures how well a model flags streets below half their speed
          limit. These models forecast one-minute values, so their errors can't be compared with the 5-minute models on
          the AI model page.
        </p>
      </section>
    </article>
  );
}
