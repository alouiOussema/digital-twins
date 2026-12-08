import { useEffect, useState } from "react";
import { useApi } from "./api";
import type { Meta, Summary } from "./types";
import { useThemeMode } from "./components/theme";
import Overview from "./pages/Overview";
import CityMap from "./pages/CityMap";
import Scenarios from "./pages/Scenarios";
import Model from "./pages/Model";
import Forecast from "./pages/Forecast";
import Decision from "./pages/Decision";

const VIEWS = [
  { id: "overview", label: "Overview", hint: "The answer in a few numbers" },
  { id: "map", label: "City map", hint: "Streets and drones through the hour" },
  { id: "scenarios", label: "Scenarios", hint: "Every indicator, side by side" },
  { id: "model", label: "AI model", hint: "Speed 5 minutes ahead" },
  { id: "forecast", label: "Forecast", hint: "LSTM and GRU, up to 15 minutes", tag: "New" },
  { id: "decision", label: "Decision", hint: "Rank the strategies yourself" },
] as const;
type ViewId = (typeof VIEWS)[number]["id"];

const viewFromHash = (): ViewId => {
  const id = window.location.hash.replace("#", "");
  return (VIEWS.find((v) => v.id === id)?.id ?? "overview") as ViewId;
};

const levelName = (l: string) => (l === "peak" ? "Peak hour" : l === "offpeak" ? "Off-peak" : l);

export default function App() {
  const [view, setView] = useState<ViewId>(viewFromHash);
  const [level, setLevel] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const [mode, setMode] = useThemeMode();
  const meta = useApi<Meta>(`/meta`, { r: reloads });
  const lvl = level ?? meta.data?.levels[0] ?? null;
  const summary = useApi<Summary>(lvl ? `/summary` : null, { level: lvl ?? "", r: reloads });

  useEffect(() => {
    const onHash = () => {
      setView(viewFromHash());
      window.scrollTo({ top: 0 });
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const reload = async () => {
    await fetch("/api/reload", { method: "POST" }).catch(() => undefined);
    setReloads((n) => n + 1);
  };

  if (meta.error) {
    return (
      <main className="fatal">
        <h1>The dashboard can't reach its API</h1>
        <p>{meta.error}</p>
        <p>
          Start it from the project root with <code>uvicorn src.api.main:app --port 8000</code>, then
          refresh this page.
        </p>
      </main>
    );
  }

  const current = VIEWS.find((v) => v.id === view)!;

  return (
    <div className="shell">
      <aside className="rail">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          <div>
            <p className="brand-name">Cergy Digital Twin</p>
            <p className="brand-sub">{meta.data?.area.name.replace("-", " ") ?? "…"}</p>
          </div>
        </div>

        <nav aria-label="Views">
          <ul>
            {VIEWS.map((v) => (
              <li key={v.id}>
                <a href={`#${v.id}`} aria-current={view === v.id ? "page" : undefined}>
                  <span className="nav-label">{v.label}</span>
                  {"tag" in v && <span className="nav-tag">{v.tag}</span>}
                  <span className="nav-hint">{v.hint}</span>
                </a>
              </li>
            ))}
          </ul>
        </nav>

        <p className="rail-foot">CY Tech project, supervised by Prof. Besma Zeddini</p>
      </aside>

      <div className="main">
        <header className="topbar">
          <p className="crumb">
            Cergy twin / <strong>{current.label}</strong>
          </p>
          {meta.data && (
            <p className={`source source-${meta.data.source}`}>
              {meta.data.source === "database" ? "Live results from the team database" : "Sample data, not real results"}
            </p>
          )}
          {meta.data && meta.data.levels.length > 1 && (
            <label className="field inline">
              <span className="visually-hidden">Traffic level</span>
              <select value={lvl ?? ""} onChange={(e) => setLevel(e.target.value)}>
                {meta.data.levels.map((l) => (
                  <option key={l} value={l}>{levelName(l)}</option>
                ))}
              </select>
            </label>
          )}
          <button type="button" className="quiet" onClick={reload}>
            Reload results
          </button>
          <span className="divider" aria-hidden="true" />
          <div className="theme-switch" role="group" aria-label="Colour theme">
            {(["light", "dark"] as const).map((m) => (
              <button key={m} type="button" aria-pressed={mode === m} onClick={() => setMode(m)}>
                {m === "light" ? "Light" : "Dark"}
              </button>
            ))}
          </div>
          {meta.data?.warning && <p className="source-note">{meta.data.warning}</p>}
        </header>

        <main className="content">
          {view === "forecast" && meta.data ? (
            <Forecast />
          ) : !meta.data || summary.loading ? (
            <p className="loading">Loading the simulation results…</p>
          ) : summary.error ? (
            <div className="empty">
              <h2>No scenario results yet</h2>
              <p>
                Run <code>python -m src.scenarios.run_scenarios</code>, then press <em>Reload results</em>.
              </p>
              <p className="muted">{summary.error}</p>
            </div>
          ) : summary.data ? (
            <>
              {view === "overview" && <Overview meta={meta.data} summary={summary.data} />}
              {view === "map" && <CityMap meta={meta.data} summary={summary.data} />}
              {view === "scenarios" && <Scenarios meta={meta.data} summary={summary.data} />}
              {view === "model" && <Model meta={meta.data} />}
              {view === "decision" && <Decision meta={meta.data} summary={summary.data} />}
            </>
          ) : null}
        </main>
      </div>
    </div>
  );
}
