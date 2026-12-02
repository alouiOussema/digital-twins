"""Drone world: hubs, no-fly zones, missions, and flight path planning.

Everything is read from the `drones` section of config.yaml.

Distances are computed on a flat local map in metres (accurate to a few
centimetres over a few kilometres), then converted back to GPS coordinates.

Path planning: a drone flies in a straight line unless that line crosses a
no-fly zone. In that case it goes around the zone through waypoints placed
on a polygon just outside the circle, and the shortest safe path is chosen
with Dijkstra's algorithm (NetworkX).
"""

import math
from dataclasses import dataclass

import networkx as nx

from src.shared.settings import load_config

EARTH_RADIUS_M = 6_371_000
SAFETY_MARGIN = 1.10        # fly 10% further from a no-fly zone than its radius
WAYPOINTS_PER_ZONE = 16     # corners of the polygon drawn around each zone


@dataclass(frozen=True)
class DroneSpec:
    cruise_speed_ms: float
    cruise_altitude_m: float
    takeoff_landing_s: float
    max_range_m: float
    max_payload_kg: float
    position_log_every_s: float


@dataclass(frozen=True)
class Hub:
    id: str
    lat: float
    lon: float


@dataclass(frozen=True)
class NoFlyZone:
    id: str
    lat: float
    lon: float
    radius_m: float


@dataclass(frozen=True)
class Mission:
    id: str
    type: str
    hub: str
    lat: float
    lon: float
    payload_kg: float
    depart_s: float


@dataclass
class DroneWorld:
    spec: DroneSpec
    hubs: dict[str, Hub]
    no_fly_zones: list[NoFlyZone]
    missions: list[Mission]


def load_world(config: dict | None = None) -> DroneWorld:
    """Build the drone world from config.yaml."""
    drones = (config or load_config())["drones"]
    spec = DroneSpec(**{field: drones[field] for field in DroneSpec.__dataclass_fields__})
    return DroneWorld(
        spec=spec,
        hubs={h["id"]: Hub(**h) for h in drones["hubs"]},
        no_fly_zones=[NoFlyZone(**z) for z in drones.get("no_fly_zones", [])],
        missions=[Mission(**m) for m in drones["missions"]],
    )


class LocalMap:
    """Converts GPS coordinates to metres on a flat map centred on the area, and back."""

    def __init__(self, lat0: float, lon0: float):
        self.lat0, self.lon0 = lat0, lon0
        self.m_per_deg_lat = math.pi / 180 * EARTH_RADIUS_M
        self.m_per_deg_lon = self.m_per_deg_lat * math.cos(math.radians(lat0))

    def to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self.m_per_deg_lon,
                (lat - self.lat0) * self.m_per_deg_lat)

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        return (self.lat0 + y / self.m_per_deg_lat,
                self.lon0 + x / self.m_per_deg_lon)


def local_map_for_area(config: dict | None = None) -> LocalMap:
    area = (config or load_config())["area"]
    return LocalMap((area["south"] + area["north"]) / 2, (area["west"] + area["east"]) / 2)


# ---------------------------------------------------------------- geometry

def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def path_length(points: list[tuple[float, float]]) -> float:
    return sum(distance(p, q) for p, q in zip(points, points[1:]))


def segment_hits_circle(a, b, center, radius) -> bool:
    """True if the straight segment a-b passes inside the circle."""
    ax, ay = a
    bx, by = b
    cx, cy = center
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return distance(a, center) < radius
    # closest point of the segment to the centre
    t = max(0.0, min(1.0, ((cx - ax) * dx + (cy - ay) * dy) / length_sq))
    closest = (ax + t * dx, ay + t * dy)
    return distance(closest, center) < radius


def plan_path(start, goal, zones: list[tuple[tuple[float, float], float]]):
    """Shortest path from start to goal (metres) that avoids every circular zone.

    zones: list of (centre_xy, radius_m). Returns a list of points, or None
    if no safe path exists.
    """
    def is_safe(a, b):
        return not any(segment_hits_circle(a, b, c, r) for c, r in zones)

    if is_safe(start, goal):
        return [start, goal]

    # Waypoints on a polygon around each zone. The polygon's corners are pushed
    # out so that its edges (not just its corners) stay outside the circle.
    waypoints = []
    for center, radius in zones:
        corner_radius = radius * SAFETY_MARGIN / math.cos(math.pi / WAYPOINTS_PER_ZONE)
        for k in range(WAYPOINTS_PER_ZONE):
            angle = 2 * math.pi * k / WAYPOINTS_PER_ZONE
            point = (center[0] + corner_radius * math.cos(angle),
                     center[1] + corner_radius * math.sin(angle))
            # skip corners that fall inside another zone
            if all(distance(point, c) >= r for c, r in zones):
                waypoints.append(point)

    nodes = [start, goal] + waypoints
    graph = nx.Graph()
    for i, a in enumerate(nodes):
        for j in range(i + 1, len(nodes)):
            b = nodes[j]
            if is_safe(a, b):
                graph.add_edge(i, j, weight=distance(a, b))
    try:
        route = nx.shortest_path(graph, 0, 1, weight="weight")
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return None
    return [nodes[i] for i in route]
