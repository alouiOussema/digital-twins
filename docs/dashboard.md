# Dashboard: design notes

## Why React + an API

The dashboard is the demo of the project: it must show the S1/S2/S3 trade-off clearly
and let the audience explore it (play the hour on the map, change priorities).
React gives full control of the interface; a small FastAPI layer sits between it and
the database because a browser page must never hold the database password.

```
frontend/ (React, Vite, Plotly)  --HTTP /api-->  src/api/main.py (FastAPI)
                                                    |-- src/dashboard/analysis.py   calculations (tested)
                                                    |-- src/dashboard/data.py       database or sample data
                                                    '-- Neon PostgreSQL (read only)
```

Approaches considered:

| Approach | Trade-off | Decision |
|---|---|---|
| React + FastAPI, live database | two processes, most work; live data, reuses tested Python | **chosen** |
| React reading exported JSON files | simplest, could be hosted statically; data frozen until re-exported | rejected |
| Keep Streamlit next to React | two dashboards to maintain | rejected (Streamlit version removed) |

## API (all GET, read only)

| Endpoint | Returns |
|---|---|
| `/api/meta` | data source, study area, hubs, no-fly zones, scenarios, indicator labels/units |
| `/api/summary?level=peak` | every indicator per scenario: mean, std, seeds, % change vs S1 |
| `/api/indicators/{name}` | one indicator, one value per scenario and seed |
| `/api/segments` | streets with their shape |
| `/api/runs/{id}/traffic` | speed ratio of every street per 5-min interval + congestion timeline |
| `/api/runs/{id}/drones` | missions and flight positions |
| `/api/models`, `/api/models/{name}/predictions` | model scores, sample of predicted vs real speeds |
| `/api/decision?<criterion>=0..5` | weighted ranking of the scenarios |

`POST /api/reload` empties the 10-minute cache. Interactive docs: `/docs`.

## Rules followed

- Same definitions as the rest of the project: congested = speed below 50 % of the limit
  (as in `run_scenarios.py` and `evaluate_model.py`); results averaged over seeds.
- Missing values are sent as `null`, never `NaN`.
- Sample data (same columns as the data contract) whenever the database is unreachable,
  always labelled as such in the interface.

## Limits

- The Plotly bundle is large (~1.5 MB gzipped); acceptable for a local demo.
- The map background tiles come from CARTO over the internet; without a connection the
  streets and drones still draw, on a blank background.
