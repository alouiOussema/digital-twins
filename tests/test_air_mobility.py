"""Tests of the drone module (no database needed).

Run inside the container:
    python -m pytest tests/test_air_mobility.py -v
"""

from src.air_mobility.drone_entities import (
    DroneSpec, DroneWorld, Hub, LocalMap, Mission, NoFlyZone,
    path_length, plan_path, segment_hits_circle,
)
from src.air_mobility.simulate_flights import check_and_plan, simulate_all

LOCAL = LocalMap(49.036, 2.073)
SPEC = DroneSpec(cruise_speed_ms=15, cruise_altitude_m=60, takeoff_landing_s=30,
                 max_range_m=10_000, max_payload_kg=2.5, position_log_every_s=5)


def make_world(missions, zones=()):
    return DroneWorld(spec=SPEC, hubs={"H": Hub("H", 49.036, 2.060)},
                      no_fly_zones=list(zones), missions=list(missions))


def test_straight_path_when_nothing_in_the_way():
    assert plan_path((0, 0), (1000, 0), []) == [(0, 0), (1000, 0)]


def test_path_goes_around_a_zone():
    zone = ((0, 0), 250)
    path = plan_path((-1000, 0), (1000, 0), [zone])
    assert len(path) > 2
    for a, b in zip(path, path[1:]):
        assert not segment_hits_circle(a, b, *zone)
    assert path_length(path) > 2000


def test_heavy_payload_is_rejected():
    world = make_world([Mission("M", "parcel", "H", 49.037, 2.065, 3.0, 0)])
    path, reason = check_and_plan(world.missions[0], world, LOCAL)
    assert path is None and reason == "payload_too_heavy"


def test_far_destination_is_rejected():
    # about 7 km away: 14 km round trip > 10 km range
    world = make_world([Mission("M", "parcel", "H", 49.036, 2.156, 1.0, 0)])
    _, reason = check_and_plan(world.missions[0], world, LOCAL)
    assert reason == "out_of_range"


def test_destination_inside_zone_is_rejected():
    zone = NoFlyZone("Z", 49.037, 2.065, 200)
    world = make_world([Mission("M", "medical", "H", 49.037, 2.065, 1.0, 0)], [zone])
    _, reason = check_and_plan(world.missions[0], world, LOCAL)
    assert reason == "destination_in_no_fly_zone"


def test_flight_timing_and_positions():
    world = make_world([Mission("M", "parcel", "H", 49.036, 2.0737, 1.0, 100)])
    missions, positions = simulate_all(world, LOCAL)
    m = missions.iloc[0]
    assert m["status"] == "completed"
    expected = 100 + 30 + m["distance_m"] / 15 + 30
    assert abs(m["arrival_s"] - expected) < 0.2
    assert positions["altitude_m"].iloc[0] == 0
    assert positions["altitude_m"].max() == 60
    assert positions["altitude_m"].iloc[-1] == 0
    assert positions["t_s"].is_unique
