# Team guide: get and run the dashboard

This page explains how to get the dashboard branch, set it up and run it.
For the full explanation of the project (architecture, modules, results, every dashboard feature),
open **`docs/project-guide.html`** in a browser.

---

## 1. Get the code

### You don't have the project yet
```
git clone https://github.com/alouiOussema/digital-twins.git
cd digital-twins
```

### You already have it
```
git fetch origin
```

### Choose the version
| You want | Command |
|---|---|
| To try or review the dashboard **before** it is merged | `git switch feature/dashboard` |
| The official version **after** the pull request is merged | `git switch main` then `git pull` |

> Until the pull request is merged, `main` does **not** contain the dashboard.

---

## 2. Database connection (`.env`)

The results are in the shared Neon database. Create your private `.env` file:

```
copy .env.example .env        # Windows
cp .env.example .env          # Mac / Linux
```

Open `.env` and fill in `DB_NAME`, `DB_USER` and `DB_PASSWORD` (ask the team in private),
and put **your own name** in `TEAM_MEMBER`.

- Never commit `.env` (it is already in `.gitignore`).
- Never paste the password in a group chat or on GitHub.
- Without a `.env`, the dashboard still opens, but shows **sample data**, marked in amber in the side menu.

---

## 3. Run the dashboard

Pick **one** of the two ways.

### A. Without Docker (quickest)

Needs **Python 3.12** and **Node.js 20 or newer** (`node --version` to check).

```
pip install -r requirements.txt          # requirements changed: run it once
cd frontend
npm install                              # first time only
npm run build                            # builds the React app
cd ..
python -m uvicorn src.api.main:app --port 8000
```

Open **http://localhost:8000**. Stop it with `Ctrl+C`.

### B. With Docker

```
docker compose up -d --build                                              # rebuild: requirements changed
docker compose exec app uvicorn src.api.main:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:5173** (the `web` container serves the React app).

### Check it works
- The side menu shows a **green dot: "Live results from the team database"**.
- The **Overview** shows 779 streets and the S1 / S2 / S3 comparison.
- **City map**: press ▶, the streets change colour and the drones move.

---

## 4. Simulation results

The database already contains everything (15 scenario runs, 3 AI models).
**Do not re-run the simulations** unless settings in `config.yaml` change. If needed, in this order:

```
python -m src.ground_traffic.import_city_map
python -m src.ground_traffic.collect_data
python -m src.congestion_prediction.prepare_data
python -m src.congestion_prediction.train_model
python -m src.congestion_prediction.evaluate_model
python -m src.scenarios.run_scenarios
```

These need SUMO and OR-Tools, so run them **inside Docker** (`docker compose exec app ...`).
Then press **"Reload results"** in the dashboard.

---

## 5. Reviewing the pull request

1. Switch to the branch: `git switch feature/dashboard`, then run the dashboard (section 3).
2. Open each view: Overview, City map (press ▶), Scenarios, AI model, Decision.
3. Run the tests: `python -m pytest -v`.
4. On GitHub, in the pull request: **Files changed** → comment on lines if needed → **Review changes** → *Approve* or *Request changes*.
5. To merge: **Merge pull request** → choose **"Create a merge commit"** so everyone's commits keep their author.

Shared files changed by this branch (check them carefully):
- `requirements.txt`: Streamlit replaced by FastAPI and uvicorn
- `docker-compose.yml`: API on port 8000, new `web` service
- `Readme.md`: new Dashboard section

---

## 6. Common problems

| Problem | Fix |
|---|---|
| Side menu says **sample data** | `.env` is missing or wrong. Check the 3 database values, then restart the API. |
| `ModuleNotFoundError: fastapi` (or `uvicorn`) | `pip install -r requirements.txt` |
| `'npm' is not recognized` | Install Node.js 20+ from nodejs.org, then reopen the terminal. |
| Page says **"The dashboard can't reach its API"** | The API isn't running: start `python -m uvicorn src.api.main:app --port 8000`. |
| `localhost:8000` shows `{"detail":"Not Found"}` | The React app isn't built: `cd frontend && npm run build`, then restart the API. |
| Port 8000 already in use | Stop the other program, or use `--port 8001` and open that port. |
| City map is blank | Check your internet connection (the map background is downloaded), then reload. |
| Old numbers after a new simulation | Press **"Reload results"** in the side menu. |
| `test_route_planning.py` fails to import | It needs OR-Tools: run the tests inside Docker. |

---

## Where things are

| Folder | What it is |
|---|---|
| `frontend/` | React dashboard (screens, charts, map) |
| `src/api/` | API read by the dashboard |
| `src/dashboard/` | dashboard calculations and data loading |
| `src/ground_traffic/`, `src/air_mobility/`, `src/congestion_prediction/`, `src/route_planning/`, `src/scenarios/` | simulation and AI modules |
| `docs/project-guide.html` | full explanation of the project |
| `docs/data_contract.md` | what each module writes in the database |
