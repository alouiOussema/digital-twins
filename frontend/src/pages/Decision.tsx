import { useEffect, useState } from "react";
import { useApi } from "../api";
import Plot from "../components/Plot";
import { formatValue, longLabel, scenarioColor, shortLabel } from "../format";
import { cell, scenarioLabel } from "../summary";
import type { DecisionResult, Meta, Summary } from "../types";

const IMPORTANCE = ["Ignore", "Minor", "Some", "Important", "Very important", "Essential"];

export default function Decision({ meta, summary }: { meta: Meta; summary: Summary }) {
  const criteria = Object.keys(meta.decision_criteria).filter((c) =>
    summary.indicators.some((r) => r.indicator === c));
  const [weights, setWeights] = useState<Record<string, number>>(() =>
    Object.fromEntries(criteria.map((c) => [c, meta.decision_criteria[c]])));
  const [sent, setSent] = useState(weights);

  // wait until the slider stops moving before asking the API
  useEffect(() => {
    const id = window.setTimeout(() => setSent(weights), 200);
    return () => window.clearTimeout(id);
  }, [weights]);

  const result = useApi<DecisionResult>("/decision", { level: summary.level, ...sent });
  const total = Object.values(weights).reduce((a, b) => a + b, 0);
  const scores = result.data?.scores ?? [];
  const winner = scores[0];
  const runnerUp = scores[1];
  const margin = winner && runnerUp ? winner.score - runnerUp.score : null;
  const verdict = margin === null ? "" : margin >= 15 ? "a clear choice" : margin >= 5 ? "a slight edge" : "almost a tie";
  const name = (s: string) => scenarioLabel(meta, s);

  if (summary.scenarios.length < 2) return <p className="empty">Run at least two scenarios to compare them.</p>;

  return (
    <article className="page">
      <header className="page-head">
        <h1>Which strategy should Cergy choose?</h1>
        <p className="lede">
          It depends on what matters most. Set the importance of each goal: every strategy is scored from 0 (worst
          of the three on everything) to 100 (best on everything).
        </p>
      </header>

      <section className="weights" aria-label="Importance of each goal">
        {criteria.map((c) => (
          <label key={c} className="weight">
            <span className="weight-name">{meta.indicators[c]?.label ?? c}</span>
            <input type="range" min={0} max={5} step={1} value={weights[c]}
              onChange={(e) => setWeights({ ...weights, [c]: Number(e.target.value) })} />
            <span className="weight-value">{IMPORTANCE[weights[c]]}</span>
          </label>
        ))}
      </section>

      {total === 0 ? (
        <p className="empty">Give at least one goal some importance to rank the strategies.</p>
      ) : winner ? (
        <>
          <section className="recommendation" style={{ ["--accent" as string]: scenarioColor(winner.scenario) }}>
            <p className="rec-label">Recommended with these priorities</p>
            <p className="rec-name">{name(winner.scenario)}</p>
            <p className="rec-why">
              Score {Math.round(winner.score)} out of 100 — {verdict}
              {runnerUp && `, ${Math.round(margin!)} points ahead of ${shortLabel(name(runnerUp.scenario))}`}.
            </p>
          </section>

          <div className="two-col">
            <figure className="chart">
              <figcaption>Overall score</figcaption>
              <Plot height={220} label="Overall score of each strategy"
                data={[{
                  type: "bar", orientation: "h",
                  y: [...scores].reverse().map((s) => shortLabel(name(s.scenario))),
                  x: [...scores].reverse().map((s) => s.score),
                  marker: { color: [...scores].reverse().map((s) => scenarioColor(s.scenario)) },
                  text: [...scores].reverse().map((s) => Math.round(s.score).toString()),
                  textposition: "outside", cliponaxis: false, hovertemplate: "%{x:.0f}<extra></extra>",
                }]}
                layout={{ margin: { l: 40, r: 32, t: 8, b: 32 }, xaxis: { range: [0, 110] }, showlegend: false }} />
            </figure>

            <figure className="chart">
              <figcaption>Where each strategy gains its points</figcaption>
              <table className="breakdown">
                <thead>
                  <tr>
                    <th scope="col">Goal</th>
                    {scores.map((s) => (
                      <th scope="col" key={s.scenario} className="num">{shortLabel(name(s.scenario))}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {criteria.filter((c) => weights[c] > 0).map((c) => (
                    <tr key={c}>
                      <th scope="row">{meta.indicators[c]?.label}</th>
                      {scores.map((s) => {
                        const part = Number(s[c] ?? 0);
                        return (
                          <td key={s.scenario} className="num">
                            <span className="meter" style={{ ["--fill" as string]: `${part * 100}%`, ["--accent" as string]: scenarioColor(s.scenario) }} />
                            {formatValue(cell(summary, c, s.scenario)?.mean, meta.indicators[c])}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="note">The bar under each value shows how close it is to the best of the three.</p>
            </figure>
          </div>

          <p className="note">
            Scores compare these strategies with each other, not with an absolute target. Limits: simulated traffic,
            one district and one simulated hour. {longLabel(name(meta.baseline))} is the reference.
          </p>
        </>
      ) : (
        <p className="loading">{result.error ?? "Scoring…"}</p>
      )}
    </article>
  );
}
