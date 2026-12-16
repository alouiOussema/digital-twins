"""Drone layouts: where the two hubs and the no-fly zone are.

The dashboard lets a user move them and see, at once, how the drones would fly
(routes, detours, which destinations can be reached). This module checks a
layout and computes that preview; it only uses geometry, so it answers in a
fraction of a second. Simulating the traffic for a layout takes minutes: see
src/api/layout_jobs.py.

A layout is a plain dictionary:
    {"hubs": [{"id": "HUB_A", "lat": ..., "lon": ...}, {"id": "HUB_B", ...}],
     "zone": {"lat": ..., "lon": ..., "radius_m": ...}}
"""

import copy
import math
import statistics

from src.air_mobility.drone_entities import (
    SAFETY_MARGIN, Mission, distance, load_world, local_map_for_area, path_length,
)
from src.air_mobility.simulate_flights import check_and_plan

HUB_IDS = ("HUB_A", "HUB_B")
RADIUS_MIN_M, RADIUS_MAX_M = 50, 400
HUB_CLEARANCE_M = 10        # a hub must stand this far outside the zone's safety ring
HUBS_MIN_APART_M = 150

# Real places inside the area, from the OpenStreetMap download (generated/city_map).
# Hubs need open ground or a roof; no-fly zones are places drones would be kept out of.
SITES = {
    "hubs": [
        {"name": "Surface car park next to CY Tech", "lat": 49.03198, "lon": 2.06666},
        {"name": "Multi-storey car park, Les 3 Fontaines", "lat": 49.03905, "lon": 2.08025},
        {"name": "Multi-storey car park, Grand Centre", "lat": 49.03864, "lon": 2.08242},
        {"name": "Rooftop car park, Marché Neuf", "lat": 49.03789, "lon": 2.07767},
        {"name": "Car park near ENSEA", "lat": 49.03953, "lon": 2.07201},
        {"name": "Commercial zone, south-west", "lat": 49.03087, "lon": 2.06935},
        {"name": "Car park, Les Linandes", "lat": 49.04373, "lon": 2.07015},
        {"name": "Surface car park, east (Tribunal administratif)", "lat": 49.03732, "lon": 2.08769},
    ],
    "zones": [
        {"name": "Cergy-Préfecture station and square", "lat": 49.0366, "lon": 2.0796, "radius_m": 200},
        {"name": "Gendarmerie and Tribunal administratif", "lat": 49.0373, "lon": 2.0862, "radius_m": 150},
        {"name": "CY Tech and ENSEA campuses", "lat": 49.0372, "lon": 2.0712, "radius_m": 250},
        {"name": "Lycée Alfred Kastler", "lat": 49.03438, "lon": 2.08549, "radius_m": 150},
    ],
}

# The preview: counts over an even grid of destinations, routes drawn to a coarser one
GRID_STATS = (20, 25)
GRID_ROUTES = (7, 9)
TEST_PAYLOAD_KG = 1.0


def official_layout(config: dict) -> dict:
    """The layout written in config.yaml (the one the official results use)."""
    drones = config["drones"]
    zone = drones["no_fly_zones"][0]
    return {
        "hubs": [{"id": h["id"], "lat": h["lat"], "lon": h["lon"]} for h in drones["hubs"]],
        "zone": {"lat": zone["lat"], "lon": zone["lon"], "radius_m": zone["radius_m"]},
    }


def config_with_layout(config: dict, layout: dict) -> dict:
    """A copy of the configuration with this layout's hubs and no-fly zone."""
    out = copy.deepcopy(config)
    out["drones"]["hubs"] = [dict(h) for h in layout["hubs"]]
    out["drones"]["no_fly_zones"] = [{"id": "NFZ_1", **layout["zone"]}]
    return out


def validate(layout: dict, config: dict) -> list[dict]:
    """Every rule the layout breaks, as {field, message}; an empty list means valid."""
    errors = []
    area = config["area"]
    local = local_map_for_area(config)

    def inside(p):
        return area["south"] <= p["lat"] <= area["north"] and area["west"] <= p["lon"] <= area["east"]

    hubs = layout.get("hubs", [])
    if sorted(h.get("id") for h in hubs) != sorted(HUB_IDS):
        errors.append({"field": "hubs", "message": "A layout has exactly two hubs, HUB_A and HUB_B."})
        return errors
    zone = layout["zone"]
    for p in [*hubs, zone]:
        if not all(isinstance(p.get(k), (int, float)) and math.isfinite(p[k]) for k in ("lat", "lon")):
            errors.append({"field": p.get("id", "zone"), "message": "Positions must be numbers."})
            return errors
    if not (RADIUS_MIN_M <= zone.get("radius_m", 0) <= RADIUS_MAX_M):
        errors.append({"field": "zone", "message":
                       f"The zone's radius must be between {RADIUS_MIN_M} and {RADIUS_MAX_M} m."})
    if not inside(zone):
        errors.append({"field": "zone", "message": "The zone's centre must be inside the map area."})

    centre = local.to_xy(zone["lat"], zone["lon"])
    keep_out = zone.get("radius_m", 0) * SAFETY_MARGIN + HUB_CLEARANCE_M
    for h in hubs:
        name = h["id"].replace("_", " ").title()
        if not inside(h):
            errors.append({"field": h["id"], "message": f"{name} must be inside the map area."})
        elif distance(local.to_xy(h["lat"], h["lon"]), centre) < keep_out:
            errors.append({"field": h["id"], "message":
                           f"{name} is inside the no-fly zone, or too close to it: "
                           f"drones must take off at least {keep_out:.0f} m from its centre."})
    a, b = (local.to_xy(h["lat"], h["lon"]) for h in hubs)
    if distance(a, b) < HUBS_MIN_APART_M:
        errors.append({"field": "hubs", "message":
                       f"The two hubs must be at least {HUBS_MIN_APART_M} m apart."})
    return errors


def _grid(area: dict, rows: int, cols: int, inset: float = 0.0):
    dlat = (area["north"] - area["south"]) * inset
    dlon = (area["east"] - area["west"]) * inset
    s, n = area["south"] + dlat, area["north"] - dlat
    w, e = area["west"] + dlon, area["east"] - dlon
    for i in range(rows):
        for j in range(cols):
            yield (s + (n - s) * i / (rows - 1), w + (e - w) * j / (cols - 1))


def _best_route(world, local, lat, lon):
    """The shortest possible flight to (lat, lon) from either hub, or a reason it fails."""
    best, reason = None, None
    for hub_id in world.hubs:
        mission = Mission(id="preview", type="parcel", hub=hub_id, lat=lat, lon=lon,
                          payload_kg=TEST_PAYLOAD_KG, depart_s=0)
        path, why = check_and_plan(mission, world, local)
        if why == "destination_in_no_fly_zone":
            return None, None, why
        if path and (best is None or path_length(path) < path_length(best[1])):
            best = (hub_id, path)
        reason = reason or why
    if best is None:
        return None, None, reason
    return best[0], best[1], None


def preview(layout: dict, config: dict) -> dict:
    """How the drones would fly with this layout (call validate first)."""
    cfg = config_with_layout(config, layout)
    world, local = load_world(cfg), local_map_for_area(cfg)
    area = cfg["area"]

    reachable = in_zone = 0
    detours, lengths = [], []
    for lat, lon in _grid(area, *GRID_STATS):
        hub, path, why = _best_route(world, local, lat, lon)
        if why == "destination_in_no_fly_zone":
            in_zone += 1
        if path is None:
            continue
        reachable += 1
        length = path_length(path)
        lengths.append(length)
        extra = length / max(distance(path[0], path[-1]), 1e-6) - 1
        if extra > 0.005:
            detours.append(extra)

    routes = []
    for lat, lon in _grid(area, *GRID_ROUTES, inset=0.04):
        hub, path, _ = _best_route(world, local, lat, lon)
        if path is None:
            continue
        points = [local.to_latlon(x, y) for x, y in path]
        extra = path_length(path) / max(distance(path[0], path[-1]), 1e-6) - 1
        routes.append({"hub": hub, "detour": extra > 0.005,
                       "lat": [p[0] for p in points], "lon": [p[1] for p in points]})

    total = GRID_STATS[0] * GRID_STATS[1]
    return {
        "stats": {
            "destinations": total,
            "reachable": reachable,
            "in_zone": in_zone,
            "detours": len(detours),
            "median_detour_pct": round(100 * statistics.median(detours), 1) if detours else 0.0,
            "mean_flight_m": round(statistics.mean(lengths)) if lengths else None,
        },
        "routes": routes,
    }
