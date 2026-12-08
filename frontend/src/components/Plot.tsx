import Plotly from "plotly.js-dist-min";
import { useEffect, useRef } from "react";
import { useTheme } from "./theme";

const SANS = "IBM Plex Sans, system-ui, sans-serif";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Props {
  data: any[];
  layout?: any;
  height?: number;
  className?: string;
  label: string; // accessible description of the chart
}

/** A Plotly chart that follows the page's colours (light and dark). */
export default function Plot({ data, layout, height = 320, className, label }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const theme = useTheme();

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const base = {
      height,
      margin: { l: 48, r: 16, t: 16, b: 40 },
      paper_bgcolor: "rgba(0,0,0,0)",
      plot_bgcolor: "rgba(0,0,0,0)",
      font: { family: SANS, size: 12.5, color: theme.ink },
      xaxis: { gridcolor: theme.rule, zerolinecolor: theme.rule, linecolor: theme.rule,
        tickfont: { family: SANS, size: 11.5, color: theme.muted } },
      yaxis: { gridcolor: theme.rule, zerolinecolor: theme.rule, linecolor: theme.rule,
        tickfont: { family: SANS, size: 11.5, color: theme.muted } },
      legend: { orientation: "h", y: -0.18, x: 0 },
      hoverlabel: { bgcolor: theme.panel, bordercolor: theme.rule,
        font: { family: SANS, color: theme.ink } },
    };
    const merged = {
      ...base,
      ...layout,
      xaxis: { ...base.xaxis, ...(layout?.xaxis ?? {}) },
      yaxis: { ...base.yaxis, ...(layout?.yaxis ?? {}) },
    };
    Plotly.react(el, data, merged, { displayModeBar: false, responsive: true }).then(() => {
      // the first draw can happen before the container has its final width
      if (el.offsetWidth && el.querySelector(".plot-container")) Plotly.Plots.resize(el);
    });
  }, [data, layout, height, theme]);

  // follow the size of the container (sidebar, window, grid changes)
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(() => {
      if (el.querySelector(".plot-container")) Plotly.Plots.resize(el);
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      Plotly.purge(el);
    };
  }, []);

  return <div ref={ref} className={className} role="img" aria-label={label} style={{ minHeight: height }} />;
}
