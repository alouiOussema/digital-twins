# Threat model of the digital twin

This page lists the data flows of the twin that an attacker could falsify, what
each attack would do, how the twin detects it and how it reacts. Scenario S4
simulates four of these attacks (`security:` block of `config.yaml`, code in
`src/security/`), and the dashboard's Security page shows the results.

## What we protect

The twin makes three kinds of decisions from live data:

| Decision | Made by | From which data |
|---|---|---|
| Which deliveries go by drone, and the drones' flights | the optimizer (`route_planning/assign_deliveries.py`) and each drone's navigation | drone GPS positions, van travel times forecast by the AI |
| Which route vehicles take (S3) | SUMO, with the AI forecast as street weights | street readings (`traffic_stats`) fed to the forecast model |
| Which green the busiest junction shows | the AI traffic light (`traffic_control/`) | the junction's queue sensors |

An attacker who falsifies these data can make the twin take bad decisions
without touching the twin itself. That is the risk modelled here.

## Data flows and attacks

| # | Data flow | Attack | Target | Expected effect | Simulated in S4 |
|---|---|---|---|---|---|
| A1 | GPS satellites → drone | **GPS spoofing**: a fake transmitter slowly drags the position a drone believes it is at | drones flying near hub A | the drone corrects towards a false position and drifts off course; parcels land in the wrong place and go back to a van | yes |
| A2 | GPS satellites → drone | **GPS jamming**: radio noise hides the GPS signal | drones flying near hub B | a drone without GPS gives up and flies home; the parcel goes back to a van | yes |
| A3 | street sensors → `traffic_stats` → AI forecast | **False data injection**: the busiest streets report "empty, free-flowing" while they are busy | the 15 busiest streets, 15 min to 45 min into the hour | the forecast sends vehicles onto these streets (more jams) and thinks vans are faster (fewer drones) | yes |
| A4 | junction sensors → AI traffic light | **Sensor spoofing**: the longest approaches report no vehicles | the AI light's 3 longest approaches, 20 min to 40 min into the hour | the agent stops giving them green; queues build up | yes |
| A5 | dashboard / API → operators | Unauthorised access to the API or database | the FastAPI server, PostgreSQL | results changed or read by outsiders | no (see "Not covered") |
| A6 | trained models on disk | Model replacement (poisoned `.joblib` / `.zip`) | `generated/ml/`, `generated/traffic_lights/` | the AI makes deliberately bad decisions | no |

The attacks A1 to A4 run at the same time in S4, with the same settings on every
simulated day, so the days only differ by their traffic.

## Detection and response

| Attack | How it is detected | What the twin then does |
|---|---|---|
| A1 GPS spoofing | the drone compares GPS with its own inertial navigation (IMU): more than 60 m apart means GPS is not trusted. A second check flags reports implying a speed above 1.2 × cruise speed (catches crude jump-style spoofing and the jump when a drone leaves the spoofed area). | the drone flies on inertial navigation and returns to its planned path: it still delivers, a little late |
| A2 GPS jamming | no GPS report for 3 report periods (15 s) | the drone carries on with inertial navigation, at 60 % speed, instead of flying home |
| A3 False traffic data | each reading is compared with that street's usual readings at that time of day (z-score). One odd reading on a busy street proves little, so a CUSUM sum flags streets whose readings stay odd; an Isolation Forest trained on normal readings catches readings unlike any normal street | a flagged reading is replaced by the last trusted reading of that street before the forecast uses it |
| A4 Sensor spoofing | the light's sensors are compared with an independent camera count; more than 4 vehicles apart on an approach at 3 decisions in a row (15 s) raises an alert | the light goes back to its fixed plan (safe mode) until sensors and camera agree for 60 s |

Every alert is stored in the `alerts` table with its time, detector, target and
position; the attacks of a run are stored in `attacks`. An alert with no
`attack_id` is a false alarm.

### How well it works

Measured on the 5 test days of S4 (see the Security page for the current
numbers): the share of attacked flights, readings and attack windows that were
caught (detection rate), the share of normal ones wrongly flagged (false alarm
rate), and how long after the attack started the first alert came (delay).

The traffic-data detector was tuned on the normal runs: it flags 100 % of the
injected readings and about 1.4 % of normal single-day readings. Lowering the
false alarms further (a stricter CUSUM) let 20 % of the injected readings
through.

## Limits of this model

- **The attacker is simple.** Each attack follows a fixed plan. An attacker who
  knows the detectors could drift a drone more slowly than the inertial error,
  or inject readings that stay just under the CUSUM limit. The numbers show
  what these defences do against these attacks, not against any attack.
- **The camera is trusted.** The light's defence assumes the attacker controls
  the loop sensors but not the camera. If both are compromised, the cross-check
  sees nothing.
- **The inertial navigation is modelled simply**: a random error of about 1.5 m
  per 5 s report. Real IMU drift depends on the hardware.
- **Safe mode costs something.** While the light runs its fixed plan it is no
  better than today's light. Feeding the agent the camera count instead would
  keep more of the AI's gain; it is not implemented.
- **The traffic repair uses old data.** The last trusted reading can be up to
  30 minutes old by the end of the attack.

## Not covered (A5, A6 and the platform)

These are ordinary IT security, outside the simulation:

- The API has no login. It must only run on a trusted network, or behind a
  reverse proxy with authentication, before anyone outside the team uses it.
- Database credentials are read from `.env`, which is git-ignored; never
  commit it. Each team member should use their own database user.
- Model files are loaded with `joblib` / `stable-baselines3`, which can run
  code: only load models the team trained itself.
