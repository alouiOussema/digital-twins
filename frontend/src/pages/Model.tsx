import { useMemo, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { color, useTheme } from "../components/theme";
import type { Meta, ModelRow, Prediction } from "../types";

const MODEL_COLORS = ["--model-lstm", "--model-gru", "--model-gb", "--model-rf"];
const METRICS = ["MAE", "RMSE", "MAE_peak", "MAE_offpeak"];
const METRIC_LABELS: Record<string, string> = {
  MAE: "Average<br>error",
  RMSE: "Large misses<br>(RMSE)",
  MAE_peak: "Average error<br>at peak",
  MAE_offpeak: "Average error<br>off-peak",
};

const pretty = (name: string) =>
  name === "baseline" ? "Baseline (speed stays the same)" : name.replace(/_v(\d+)$/, " v$1").replace(/_/g, " ");

const num = (v: unknown) => (typeof v === "number" ? v : null);

export default function Model({ meta }: { meta: Meta }) {
  const theme = useTheme();
  const models = useApi<{ models: ModelRow[]; best: string | null }>("/models");
  const [picked, setPicked] = useState<string | null>(null);
  const best = models.data?.best ?? null;
  const selected = picked ?? best;
  const preds = useApi<Prediction[]>(selected ? `/models/${selected}/predictions` : null, { limit: 2500 });

  const colorOf = useMemo(() => {
    const map: Record<string, string> = { baseline: color("--model-base") };
    (models.data?.models ?? []).filter((m) => m.model_name !== "baseline")
      .forEach((m, i) => (map[m.model_name] = color(MODEL_COLORS[i % MODEL_COLORS.length])));
    return map;
  }, [models.data, theme]);

  if (models.loading) return <p className="loading">Loading the model scores…</p>;
  if (!models.data || models.data.models.length === 0)
    return (
      <div className="empty">
        <h2>No model evaluated yet</h2>
        <p>Run <code>python -m src.congestion_prediction.evaluate_model</code>, then reload.</p>
      </div>
    );

  const rows = models.data.models;
  const bestRow = rows[0];
  const base = rows.find((m) => m.model_name === "baseline");
  const bestMae = num(bestRow.MAE);
  const baseMae = num(base?.MAE);
  const gain = bestMae !== null && baseMae ? 1 - bestMae / baseMae : null;

  const scatter = preds.data
    ? (() => {
        const limitRatio = meta.congestion_ratio;
        const split = (congested: boolean) => preds.data!.filter(
          (p) => (p.actual_speed_ms < limitRatio * p.speed_limit_ms) === congested);
        const top = Math.max(...preds.data.map((p) => Math.max(p.actual_speed_ms, p.predicted_speed_ms)));
        return [
          ...[false, true].map((congested) => {
            const part = split(congested);
            return {
              type: "scattergl", mode: "markers", name: congested ? "Congested in reality" : "Flowing in reality",
              x: part.map((p) => p.actual_speed_ms), y: part.map((p) => p.predicted_speed_ms),
              marker: { size: 5, opacity: 0.45, color: congested ? color("--band-3") : color("--model-lstm") },
              hovertemplate: "real %{x:.1f} m/s · predicted %{y:.1f} m/s<extra></extra>",
            };
          }),
          { type: "scatter", mode: "lines", name: "Perfect prediction", x: [0, top], y: [0, top],
            line: { color: theme.muted, dash: "dash", width: 1 }, hoverinfo: "skip" },
        ];
      })()
    : null;

  return (
    <article className="page">
      <header className="page-head">
        <h1>Congestion prediction</h1>
        <p className="lede">
          The models predict the speed of every street five minutes ahead, and are tested on simulated days they
          never saw. They are only useful if they beat the baseline, which assumes the speed stays the same.
        </p>
      </header>

      <section className="verdict">
        <p className="verdict-main">
          <strong>{pretty(bestRow.model_name)}</strong> is the most accurate
          {gain !== null && (
            <> — its error is <strong>{Math.round(gain * 100)} % lower</strong> than the baseline</>
          )}
          .
        </p>
        <dl className="readout readout-row">
          <div><dt>Average error</dt><dd>{bestMae?.toFixed(2)} m/s</dd></div>
          {num(bestRow.R2) !== null && <div><dt>Variation explained (R²)</dt><dd>{num(bestRow.R2)!.toFixed(2)}</dd></div>}
          {num(bestRow.congestion_F1) !== null && (
            <div><dt>Spots congested streets (F1)</dt><dd>{num(bestRow.congestion_F1)!.toFixed(2)}</dd></div>
          )}
        </dl>
      </section>

      <div className="two-col">
        <figure className="chart">
          <figcaption>Prediction error by model<span className="dir">m/s, lower is better</span></figcaption>
          <Plot height={320} label="Prediction error of each model"
            data={rows.map((m) => ({
              type: "bar", name: pretty(m.model_name),
              x: METRICS.filter((k) => num(m[k]) !== null).map((k) => METRIC_LABELS[k]),
              y: METRICS.map((k) => num(m[k])).filter((v) => v !== null),
              marker: { color: colorOf[m.model_name] },
              hovertemplate: "%{y:.2f} m/s<extra>" + pretty(m.model_name) + "</extra>",
            }))}
            layout={{ barmode: "group", bargap: 0.3, margin: { l: 40, r: 8, t: 40, b: 48 },
              legend: { orientation: "h", x: 0, y: 1.14 } }} />
        </figure>

        <figure className="chart">
          <figcaption>
            Predicted vs real speed
            <select aria-label="Model" value={selected ?? ""} onChange={(e) => setPicked(e.target.value)}>
              {rows.map((m) => (
                <option key={m.model_name} value={m.model_name}>{pretty(m.model_name)}</option>
              ))}
            </select>
          </figcaption>
          {scatter ? (
            <Plot height={320} label="Predicted against real street speed" data={scatter}
              layout={{ margin: { l: 48, r: 8, t: 40, b: 48 }, legend: { orientation: "h", x: 0, y: 1.14 },
                xaxis: { title: { text: "Real speed (m/s)" } }, yaxis: { title: { text: "Predicted (m/s)" } } }} />
          ) : (
            <p className="loading">{preds.error ?? "Loading predictions…"}</p>
          )}
        </figure>
      </div>

      <section>
        <h2>All scores</h2>
        <div className="table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th scope="col">Model</th>
                {["MAE", "RMSE", "R2", "MAE_peak", "MAE_offpeak", "congestion_F1"].map((k) => (
                  <th scope="col" key={k} className="num">{k.replace("_", " ")}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((m) => (
                <tr key={m.model_name} className={m.model_name === best ? "is-best-row" : undefined}>
                  <th scope="row">{pretty(m.model_name)}</th>
                  {["MAE", "RMSE", "R2", "MAE_peak", "MAE_offpeak", "congestion_F1"].map((k) => (
                    <td key={k} className="num">{num(m[k])?.toFixed(3) ?? "—"}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="note">
          MAE and RMSE are errors on the speed in m/s. R² is the share of speed variation the model explains
          (1 is perfect). F1 measures how well it flags streets below half their speed limit.
        </p>
      </section>
    </article>
  );
}
