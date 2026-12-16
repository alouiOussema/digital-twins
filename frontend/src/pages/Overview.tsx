import { useApi } from "../api";
import Plot from "../components/Plot";
import type { Meta, Segment, Summary } from "../types";
import { useTheme } from "../components/theme";
import { bandColor, formatChange, formatValue, isImprovement, longLabel, scenarioColor, shortLabel } from "../format";
import { bestScenario, cell, hasIndicator, scenarioLabel } from "../summary";

// the three numbers each scenario card shows
const CARD_METRICS = ["mean_delivery_time_s", "congested_street_intervals_pct", "mean_travel_time_s"];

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
  const theme = useTheme();
  const lines = findings(meta, summary);
  const segments = useApi<Segment[]>("/segments");
  const metrics = CARD_METRICS.filter((i) => hasIndicator(summary, i));

  // the twin's vital signs, for the most advanced scenario available
  const last = summary.scenarios[summary.scenarios.length - 1];
  const lastName = shortLabel(scenarioLabel(meta, last));
  const v = (i: string, s = last) => cell(summary, i, s);
  const vansBase = v("vans_in_traffic", meta.baseline)?.mean;
  const vansLast = v("vans_in_traffic")?.mean;
  const vitals = [
    { label: "Streets in the twin", value: segments.data ? segments.data.length.toLocaleString("en") : "…",
      note: meta.area.name.replace("-", " "), tone: "steel" },
    { label: "Drone deliveries per hour", value: formatValue(v("deliveries_by_drone")?.mean),
      note: `in ${lastName}`, tone: "cyan" },
    { label: "Vans taken off the road", value: vansBase != null && vansLast != null ? formatValue(vansBase - vansLast) : "—",
      note: `${lastName} compared with S1`, tone: "flow" },
    { label: "Faster parcel delivery", value: formatChange(v("mean_delivery_time_s")?.change_pct) || "—",
      note: `${lastName} compared with S1`, tone: "violet" },
  ];

  const delivery = summary.scenarios.map((s) => ({ s, c: cell(summary, "mean_delivery_time_s", s) }))
    .filter((d) => d.c?.mean != null).reverse();
  const deliveryInfo = meta.indicators["mean_delivery_time_s"];

  return (
    <article className="page">
      <header className="hero">
        <h1>If some deliveries move from vans to drones, what happens to the streets of Cergy?</h1>
        <p className="lede">
          The same simulated peak hour, played {summary.seeds.length} times with different traffic, under{" "}
          {summary.scenarios.length} strategies.
        </p>
      </header>

      <section className="vitals" aria-label="The digital twin at a glance">
        <dl>
          {vitals.map((x) => (
            <div key={x.label} className={`vital vital-${x.tone}`}>
              <dt>{x.label}</dt>
              <dd>{x.value}</dd>
              <p className="vital-note">{x.note}</p>
            </div>
          ))}
        </dl>
      </section>

      {lines.length > 0 && (
        <ul className="findings" aria-label="Main findings">
          {lines.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      )}

      <section className="scenario-cards" aria-label="The strategies compared">
        {summary.scenarios.map((s) => {
          const label = scenarioLabel(meta, s);
          const description = meta.scenarios.find((x) => x.id === s)?.description;
          return (
            <article key={s} className="scenario-card" style={{ ["--accent" as string]: scenarioColor(s) }}>
              <header>
                <span className="scen-badge">{shortLabel(label)}</span>
                <h3>{longLabel(label)}</h3>
                {description && <p>{description}</p>}
              </header>
              <dl className="metrics">
                {metrics.map((indicator) => {
                  const info = meta.indicators[indicator];
                  const c = cell(summary, indicator, s);
                  const good = isImprovement(c?.change_pct, info);
                  const best = bestScenario(meta, summary, indicator) === s;
                  return (
                    <div key={indicator} className={`metric${best ? " is-best" : ""}`}>
                      <dt>{info?.label ?? indicator}</dt>
                      <dd>
                        <span className="metric-value">{formatValue(c?.mean, info)}</span>
                        {s === meta.baseline ? (
                          <span className="delta">the reference</span>
                        ) : c?.change_pct != null ? (
                          <span className={`delta ${good === true ? "good" : good === false ? "bad" : ""}`}>
                            {formatChange(c.change_pct)} vs S1
                          </span>
                        ) : null}
                      </dd>
                    </div>
                  );
                })}
              </dl>
            </article>
          );
        })}
      </section>

      <div className="overview-split">
        {delivery.length > 0 && (
          <figure className="chart">
            <figcaption>
              How long a parcel takes to arrive
              <span className="dir">mean over {summary.seeds.length} days, lower is better</span>
            </figcaption>
            <Plot height={Math.max(280, 60 + delivery.length * 64)} label="Mean parcel delivery time by scenario"
              data={[{
                type: "bar", orientation: "h",
                y: delivery.map((d) => shortLabel(scenarioLabel(meta, d.s))),
                x: delivery.map((d) => d.c!.mean! / 60),   // minutes, like the labels
                marker: { color: delivery.map((d) => scenarioColor(d.s)) },
                text: delivery.map((d) => "  " + formatValue(d.c!.mean, deliveryInfo)),
                textposition: "outside", cliponaxis: false,
                textfont: { size: 13 },
                hovertemplate: "%{y}: %{text}<extra></extra>",
              }]}
              layout={{ margin: { l: 44, r: 56, t: 4, b: 32 }, showlegend: false, bargap: 0.38,
                xaxis: { ticksuffix: " min", rangemode: "tozero" },
                yaxis: { tickfont: { size: 13, color: theme.ink } } }} />
          </figure>
        )}

        <section className="panel">
          <h2>Reading the city map</h2>
          <ul className="legend-list">
            {meta.congestion_bands.map((b, i, all) => {
              const lo = Math.round(b.min_ratio * 100);
              const hi = i > 0 ? Math.round(all[i - 1].min_ratio * 100) : null;
              const range = hi === null ? `${lo} % of the speed limit or faster`
                : lo === 0 ? `below ${hi} % of the speed limit` : `${lo} to ${hi} % of the speed limit`;
              return (
                <li key={b.name}>
                  <span className="swatch" style={{ ["--c" as string]: bandColor(i) }} />
                  <span>{b.name}<small>{range}</small></span>
                </li>
              );
            })}
            <li>
              <span className="swatch ring" style={{ ["--c" as string]: "var(--hub)" }} />
              <span>Drone hub<small>where drones take off and land</small></span>
            </li>
            <li>
              <span className="swatch dot" style={{ ["--c" as string]: "var(--drone)" }} />
              <span>Drone in the air<small>with its recent trail</small></span>
            </li>
          </ul>
          <div className="actions" style={{ marginTop: "1.25rem" }}>
            <a className="button primary" href="#map">Open the city map</a>
            <a className="button" href="#scenarios">See every indicator</a>
          </div>
        </section>
      </div>
    </article>
  );
}
