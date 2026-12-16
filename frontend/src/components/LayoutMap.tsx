import { useMemo } from "react";
import { useApi } from "../api";
import Plot from "./Plot";
import { circle } from "./geo";
import { color, useTheme } from "./theme";
import type { Layout, LayoutRoute, Segment } from "../types";

const HUB_NAMES: Record<string, string> = { HUB_A: "Hub A", HUB_B: "Hub B" };

/** A drone layout on the map: the streets for context, the drone routes, the hubs and the zone. */
export default function LayoutMap({ layout, routes, height, label }: {
  layout: Layout;
  routes: LayoutRoute[];
  height: number;
  label: string;
}) {
  const theme = useTheme();
  const segments = useApi<Segment[]>("/segments");

  const streets = useMemo(() => {
    if (!segments.data) return null;
    const lat: (number | null)[] = [];
    const lon: (number | null)[] = [];
    for (const s of segments.data) {
      for (const [a, b] of s.shape) {
        lat.push(a);
        lon.push(b);
      }
      lat.push(null);
      lon.push(null);
    }
    return { type: "scattermap", mode: "lines", lat, lon, hoverinfo: "skip", name: "Streets",
      line: { color: color("--no-traffic"), width: 1.2 } };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [segments.data, theme]);

  const data = useMemo(() => {
    const join = (rs: LayoutRoute[], key: "lat" | "lon") => rs.flatMap((r) => [...r[key], null]);
    const direct = routes.filter((r) => !r.detour);
    const around = routes.filter((r) => r.detour);
    const zone = circle(layout.zone.lat, layout.zone.lon, layout.zone.radius_m);
    const nofly = color("--no-fly");
    return [
      ...(streets ? [streets] : []),
      { type: "scattermap", mode: "lines", fill: "toself", name: "No-fly zone", lat: zone.lats, lon: zone.lons,
        line: { color: nofly, width: 2 }, fillcolor: nofly + "26", hoverinfo: "name" },
      { type: "scattermap", mode: "lines", name: "Direct flights", lat: join(direct, "lat"), lon: join(direct, "lon"),
        line: { color: color("--drone"), width: 2 }, opacity: 0.75, hoverinfo: "skip" },
      { type: "scattermap", mode: "lines", name: "Flights around the zone", lat: join(around, "lat"),
        lon: join(around, "lon"), line: { color: color("--band-2"), width: 3 }, hoverinfo: "skip" },
      { type: "scattermap", mode: "markers+text", name: "Hubs", lat: layout.hubs.map((h) => h.lat),
        lon: layout.hubs.map((h) => h.lon), text: layout.hubs.map((h) => HUB_NAMES[h.id] ?? h.id),
        textposition: "top right", textfont: { size: 14, color: color("--ink") },
        marker: { size: 17, color: color("--hub") }, hoverinfo: "text" },
    ];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout, routes, streets, theme]);

  const layoutConfig = useMemo(() => ({
    margin: { l: 0, r: 0, t: 0, b: 0 },
    uirevision: "keep-zoom",
    showlegend: false,
    map: {
      style: theme.mode === "dark" ? "carto-darkmatter" : "carto-positron",
      zoom: 14.2,
      center: { lat: 49.036, lon: 2.073 },
    },
  }), [theme.mode]);

  return <Plot height={height} label={label} data={data} layout={layoutConfig} />;
}
