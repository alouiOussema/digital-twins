"""Tests of the S3 delivery optimizer (no database, no SUMO needed).

Run inside the container:
    python -m pytest tests/test_route_planning.py -v
"""

from src.air_mobility.drone_entities import DroneSpec, DroneWorld, Hub, LocalMap
from src.route_planning.assign_deliveries import Delivery, optimize

LOCAL = LocalMap(49.036, 2.073)
SPEC = DroneSpec(cruise_speed_ms=15, cruise_altitude_m=60, takeoff_landing_s=30,
                 max_range_m=10_000, max_payload_kg=2.5, position_log_every_s=5)
WORLD = DroneWorld(spec=SPEC, hubs={"H": Hub("H", 49.036, 2.060)}, no_fly_zones=[], missions=[])
SETTINGS = {"fleet_per_hub": 1, "turnaround_s": 60, "max_wait_s": 600}

# about 750 m from the hub: one-way flight = 60 s vertical + 50 s cruise = 110 s
NEAR = (49.036, 2.0703)


def delivery(vid, request_s, van_time_s, payload=1.0):
    return Delivery(vid, request_s, *NEAR, payload, van_time_s)


def test_drone_chosen_when_faster_than_van():
    missions, _, info = optimize([delivery("v1", 0, 400)], WORLD, LOCAL, SETTINGS)
    assert info["status"] == "OPTIMAL"
    assert list(missions["vehicle_id"]) == ["v1"]
    assert missions["depart_s"].iloc[0] == 0


def test_van_kept_when_faster_than_drone():
    missions, _, _ = optimize([delivery("v1", 0, 90)], WORLD, LOCAL, SETTINGS)
    assert missions.empty


def test_heavy_parcel_stays_in_van():
    missions, _, _ = optimize([delivery("v1", 0, 400, payload=4.0)], WORLD, LOCAL, SETTINGS)
    assert missions.empty


def test_one_drone_cannot_fly_two_missions_at_once():
    # two orders at the same time, one drone: the second one must wait for the
    # drone to come back (2 x 110 s + 60 s turnaround = 280 s)
    missions, _, _ = optimize([delivery("v1", 0, 400), delivery("v2", 0, 1000)],
                              WORLD, LOCAL, SETTINGS)
    assert len(missions) == 2
    starts = sorted(missions["depart_s"])
    assert starts[1] - starts[0] >= 280


def test_drone_goes_where_it_saves_most_time():
    # waiting for the drone would make v1 slower (280 + 110 s) than its van (350 s),
    # so the drone serves v2 (van 1000 s) and v1 keeps its van
    missions, _, _ = optimize([delivery("v1", 0, 350), delivery("v2", 0, 1000)],
                              WORLD, LOCAL, SETTINGS)
    assert list(missions["vehicle_id"]) == ["v2"]
