"""Import the road network of the study area.

Steps:
    1. Download the OpenStreetMap data inside the area of config.yaml
    2. Convert it into a SUMO road network with netconvert
    3. Save every street into the road_segments table

Run it from the project root, inside the container:
    python -m src.ground_traffic.import_city_map             # everything
    python -m src.ground_traffic.import_city_map --no-db     # skip the database
    python -m src.ground_traffic.import_city_map --offline   # reuse the downloaded map

Output files (ignored by Git), in generated/city_map/:
    city.osm.xml   raw OpenStreetMap data
    city.net.xml   SUMO road network, used by the traffic simulation
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import requests
from sqlalchemy import text

from src.shared.settings import PROJECT_ROOT, load_config

# sumolib (SUMO's Python library) lives in SUMO's tools folder
sys.path.append(str(Path(os.environ["SUMO_HOME"]) / "tools"))
import sumolib  # noqa: E402

OVERPASS_URL = "https://overpass-api.de/api/map"


def get_area() -> dict:
    """Read the study area from config.yaml and check that it makes sense."""
    area = load_config()["area"]
    if area["south"] >= area["north"] or area["west"] >= area["east"]:
        raise ValueError(
            "Invalid area in config.yaml: south must be smaller than north "
            "and west smaller than east."
        )
    return area


def download_osm(area: dict, osm_file: Path) -> None:
    """Download all OpenStreetMap data inside the area (streets, buildings, ...)."""
    bbox = f"{area['west']},{area['south']},{area['east']},{area['north']}"
    print(f"Downloading OpenStreetMap data for {area['name']} ({bbox})...")
    response = requests.get(
        OVERPASS_URL,
        params={"bbox": bbox},
        headers={"User-Agent": "cytech-digital-twin/1.0 (student project)"},
        timeout=180,
    )
    response.raise_for_status()
    osm_file.write_bytes(response.content)
    print(f"   saved {osm_file.relative_to(PROJECT_ROOT)} "
          f"({len(response.content) / 1e6:.1f} MB)")


def build_sumo_network(osm_file: Path, net_file: Path) -> None:
    """Convert the OpenStreetMap file into a SUMO network.

    We keep only the roads cars can use, and let netconvert guess
    traffic lights, highway ramps and complex intersections.
    """
    print("Building the SUMO network with netconvert...")
    command = [
        "netconvert",
        "--osm-files", str(osm_file),
        "--output-file", str(net_file),
        "--keep-edges.by-vclass", "passenger",  # only roads for cars
        "--remove-edges.isolated",              # drop streets connected to nothing
        "--geometry.remove",                    # simplify straight streets
        "--ramps.guess",
        "--junctions.join",                     # merge intersections split in OSM
        "--tls.guess-signals",                  # traffic lights
        "--tls.discard-simple",
        "--tls.join",
        "--output.street-names",
        "--no-warnings",
    ]
    subprocess.run(command, check=True)
    print(f"   saved {net_file.relative_to(PROJECT_ROOT)}")


def read_segments(net_file: Path) -> list[dict]:
    """Read the streets of the SUMO network, in the format of road_segments."""
    net = sumolib.net.readNet(str(net_file))
    segments = []
    for edge in net.getEdges():
        if edge.getLength() <= 0:
            continue
        # SUMO stores positions in metres: convert them back to GPS coordinates
        shape = []
        for x, y in edge.getShape():
            lon, lat = net.convertXY2LonLat(x, y)
            shape.append([round(lat, 6), round(lon, 6)])
        segments.append({
            "segment_id": edge.getID(),
            "name": edge.getName() or None,
            "length_m": round(edge.getLength(), 2),
            "speed_limit_ms": round(edge.getSpeed(), 2),
            "lanes": edge.getLaneNumber(),
            "shape": json.dumps(shape),
        })
    return segments


def save_segments(segments: list[dict]) -> None:
    """Write the streets into road_segments.

    Existing streets are updated instead of deleted, because traffic_stats
    rows may already point to them.
    """
    from src.shared.database import create_tables, get_engine

    create_tables()
    query = text(
        """
        INSERT INTO road_segments (segment_id, name, length_m, speed_limit_ms, lanes, shape)
        VALUES (:segment_id, :name, :length_m, :speed_limit_ms, :lanes, CAST(:shape AS JSONB))
        ON CONFLICT (segment_id) DO UPDATE SET
            name = EXCLUDED.name,
            length_m = EXCLUDED.length_m,
            speed_limit_ms = EXCLUDED.speed_limit_ms,
            lanes = EXCLUDED.lanes,
            shape = EXCLUDED.shape
        """
    )
    with get_engine().begin() as conn:
        conn.execute(query, segments)
    print(f"   {len(segments)} streets saved in road_segments")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true",
                        help="reuse city.osm.xml instead of downloading it again")
    parser.add_argument("--no-db", action="store_true",
                        help="build the network without writing to the database")
    args = parser.parse_args()

    out_dir = PROJECT_ROOT / load_config()["paths"]["city_map"]
    out_dir.mkdir(parents=True, exist_ok=True)
    osm_file = out_dir / "city.osm.xml"
    net_file = out_dir / "city.net.xml"

    if args.offline:
        if not osm_file.exists():
            raise FileNotFoundError(f"{osm_file} not found: run once without --offline")
    else:
        download_osm(get_area(), osm_file)

    build_sumo_network(osm_file, net_file)

    segments = read_segments(net_file)
    total_km = sum(s["length_m"] for s in segments) / 1000
    named = sum(1 for s in segments if s["name"])
    print(f"Network: {len(segments)} streets, {total_km:.1f} km of road, "
          f"{named} with a name")

    if args.no_db:
        print("Skipping the database (--no-db)")
    else:
        print("Saving streets to the database...")
        save_segments(segments)

    print("City map OK")


if __name__ == "__main__":
    main()