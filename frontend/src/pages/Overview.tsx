import type { Meta, Summary } from "../types";
import { formatChange, formatValue, isImprovement, longLabel, scenarioColor, shortLabel } from "../format";
import { bestScenario, cell, hasIndicator, scenarioLabel } from "../summary";

const HEADLINE = [
  "mean_delivery_time_s",
  "congested_street_intervals_pct",
  "mean_travel_time_s",
  "vans_in_traffic",
  "drone_share_pct",
];

/** One plain sentence per finding, built from the numbers. */
function findings(meta: Meta, summary: Summary): string[] {
  const out: string[] = [];
  const name = (s: string) => shortLabel(scenarioLabel(meta, s));
  const delivery = bestScenario(meta, summary, "mean_delivery_time_s");
  if (delivery && delivery !== meta.baseline) {
    const c = cell(summary, "mean_delivery_time_s", delivery)?.change_pct;
    if (c != null) out.push(`${name(delivery)} delivers fastest: parcels arrive ${Math.abs(c).toFixed(0)} % sooner than with vans alone.`);
  }
  const roads = bestScenario(meta, summary, "congested_street_intervals_pct");
  if (roads && roads !== meta.baseline) {
    const c = cell(summary, "congested_street_intervals_pct", roads)?.change_pct;
    const vans = cell(summary, "vans_in_traffic", roads)?.change_pct;
    if (c != null)
      out.push(
        `${name(roads)} frees the roads most: ${Math.abs(c).toFixed(1)} % fewer congested streets` +
          (vans != null ? `, with ${Math.abs(vans).toFixed(0)} % fewer vans in traffic.` : "."),
      );
  }
  if (delivery && roads && delivery !== roads)
    out.push("No single strategy wins everywhere: the Decision view ranks them by what matters to you.");
  return out;
}

export default function Overview({ meta, summary }: { meta: Meta; summary: Summary }) {
  const rows = HEADLINE.filter((i) => hasIndicator(summary, i));
  const lines = findings(meta, summary);

  return (
    <article className="page">
      <header className="hero">
        <h1>If some deliveries move from vans to drones, what happens to the streets of Cergy?</h1>
        <p className="lede">
          The same simulated peak hour, played {summary.seeds.length} times with different traffic,
          under three strategies.
        </p>
      </header>

      {lines.length > 0 && (
        <section className="findings" aria-label="Main findings">
          {lines.map((l) => (
            <p key={l}>{l}</p>
          ))}
        </section>
      )}

      <section aria-label="Key indicators">
        <table className="league">
          <thead>
            <tr>
              <th scope="col">
                <span className="visually-hidden">Indicator</span>
              </th>
              {summary.scenarios.map((s) => (
                <th scope="col" key={s} style={{ ["--accent" as string]: scenarioColor(s) }}>
                  <span className="scen-code">{shortLabel(scenarioLabel(meta, s))}</span>
                  <span className="scen-name">{longLabel(scenarioLabel(meta, s))}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((indicator) => {
              const info = meta.indicators[indicator];
              const best = bestScenario(meta, summary, indicator);
              return (
                <tr key={indicator}>
                  <th scope="row">
                    {info?.label ?? indicator}
                    <span className="dir">{info?.lower_is_better ? "lower is better" : "higher is better"}</span>
                  </th>
                  {summary.scenarios.map((s) => {
                    const v = cell(summary, indicator, s);
                    const good = isImprovement(v?.change_pct, info);
                    return (
                      <td key={s} className={best === s ? "is-best" : undefined}>
                        <span className="figure">{formatValue(v?.mean, info)}</span>
                        {v?.change_pct != null && (
                          <span className={`delta ${good === true ? "good" : good === false ? "bad" : ""}`}>
                            {formatChange(v.change_pct)} vs S1
                          </span>
                        )}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className="note">
          Means over {summary.seeds.length} simulated days. The best scenario on each line is marked.
        </p>
      </section>

      <section className="scenario-defs" aria-label="The three strategies">
        {meta.scenarios.map((s) => (
          <div key={s.id} style={{ ["--accent" as string]: scenarioColor(s.id) }}>
            <h2>{s.label}</h2>
            <p>{s.description}</p>
          </div>
        ))}
      </section>
    </article>
  );
}
