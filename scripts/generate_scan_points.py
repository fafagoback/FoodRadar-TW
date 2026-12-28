#!/usr/bin/env python3
"""Reproducibly generate land-only hexagonal scan points for Taiwan (EPSG:3826 / WGS84)."""
import argparse
import csv
import hashlib
import json
import math
import urllib.request
from pathlib import Path

from pyproj import Transformer
from shapely.geometry import Point, shape
from shapely.ops import transform as shp_transform, unary_union
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
TOWNSHIPS_URL = "https://geo.maderaojen.me/datasets/tw-townships/releases/v1/2026-07-04.1/data.geojson"
TOWNSHIPS_SHA256 = "4ab5da8297a75c3e3fd2cb272642693a91f04299a739897dffc8d7ae029d5196"


def load_townships(geojson_path: Path | None) -> dict:
    if geojson_path is not None:
        raw = geojson_path.read_bytes()
    else:
        with urllib.request.urlopen(TOWNSHIPS_URL, timeout=60) as resp:
            raw = resp.read()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != TOWNSHIPS_SHA256:
        raise ValueError(f"Townships GeoJSON SHA256 mismatch: {digest}")
    return json.loads(raw.decode("utf-8"))


def generate_grid(doc: dict, radius_km: float, output_csv: Path) -> tuple[int, str]:
    r_m = radius_km * 1000.0
    dx = math.sqrt(3.0) * r_m
    dy = 1.5 * r_m

    to_twd97 = Transformer.from_crs("EPSG:4326", "EPSG:3826", always_xy=True).transform
    to_wgs84 = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True).transform

    town_geoms_97 = []
    town_meta = []
    for feat in doc["features"]:
        props = {str(k).upper(): v for k, v in feat["properties"].items()}
        county = str(props.get("COUNTYNAME") or props.get("COUNTY") or "").replace("臺", "台").strip()
        town = str(props.get("TOWNNAME") or props.get("TOWN") or "").strip()
        geom_wgs = shape(feat["geometry"])
        if not geom_wgs.is_valid:
            geom_wgs = geom_wgs.buffer(0)
        parts = [geom_wgs] if geom_wgs.geom_type == "Polygon" else list(geom_wgs.geoms)
        kept_parts = []
        for p in parts:
            if p.is_empty:
                continue
            rp = p.representative_point()
            if 21.5 <= rp.y <= 26.6 and 118.0 <= rp.x <= 122.2:
                kept_parts.append(p)
        if not kept_parts:
            continue
        geom_97 = shp_transform(to_twd97, unary_union(kept_parts))
        if not geom_97.is_valid:
            geom_97 = geom_97.buffer(0)
        town_geoms_97.append(geom_97)
        town_meta.append((county, town))

    land_union = unary_union(town_geoms_97)
    land_parts = [land_union] if land_union.geom_type == "Polygon" else list(land_union.geoms)
    mainland_poly = max(land_parts, key=lambda g: g.area)
    tree = STRtree(town_geoms_97)

    def lookup_county_region(pt_97: Point):
        county, town = None, None
        for idx in tree.query(pt_97):
            if town_geoms_97[idx].covers(pt_97):
                county, town = town_meta[idx]
                break
        if county is None:
            county, town = town_meta[tree.nearest(pt_97)]
        lon, lat = to_wgs84(pt_97.x, pt_97.y)
        if county == "澎湖縣":
            region = "澎湖"
        elif county == "金門縣":
            region = "金門"
        elif county == "連江縣":
            region = "馬祖"
        elif county == "台東縣" and town == "綠島鄉":
            region = "綠島"
        elif county == "台東縣" and town == "蘭嶼鄉":
            region = "蘭嶼"
        elif mainland_poly.covers(pt_97) or mainland_poly.distance(pt_97) < 50.0:
            region = "本島"
        else:
            region = "其他近岸島嶼"
        return county, region, lat, lon

    minx, miny, maxx, maxy = land_union.bounds
    kept_pts = []
    row_idx = 0
    y = miny
    while y <= maxy + dy:
        x_offset = (dx / 2.0) if (row_idx % 2 == 1) else 0.0
        x = minx - dx + x_offset
        while x <= maxx + dx:
            pt = Point(x, y)
            if land_union.covers(pt):
                kept_pts.append(pt)
            x += dx
        y += dy
        row_idx += 1

    significant_land = unary_union([p for p in land_parts if p.area >= 50_000.0])
    for _ in range(5):
        covered = unary_union([p.buffer(r_m, quad_segs=12) for p in kept_pts])
        uncovered = significant_land.difference(covered)
        if uncovered.is_empty:
            break
        u_parts = [uncovered] if uncovered.geom_type == "Polygon" else list(uncovered.geoms)
        u_parts = [p for p in u_parts if p.area >= 20_000.0]
        if not u_parts:
            break
        u_parts.sort(key=lambda g: -g.area)
        round_added = []
        for part in u_parts:
            rem = part
            if round_added:
                near_bufs = [ep.buffer(r_m, quad_segs=12) for ep in round_added if ep.distance(part) < r_m * 2.5]
                if near_bufs:
                    rem = part.difference(unary_union(near_bufs))
            if rem.is_empty:
                continue
            sub_parts = [rem] if rem.geom_type == "Polygon" else list(rem.geoms)
            for sp in sub_parts:
                if sp.area < 20_000.0:
                    continue
                rp = sp.representative_point()
                if not land_union.covers(rp):
                    rp = sp.centroid if land_union.covers(sp.centroid) else sp.representative_point()
                round_added.append(rp)
                kept_pts.append(rp)
        if not round_added:
            break

    region_order = {"本島": 0, "澎湖": 1, "金門": 2, "馬祖": 3, "綠島": 4, "蘭嶼": 5, "其他近岸島嶼": 6}
    records = []
    for pt in kept_pts:
        county, region, lat, lon = lookup_county_region(pt)
        records.append({"lat": lat, "lon": lon, "county": county, "region": region, "x": pt.x, "y": pt.y})

    records.sort(key=lambda r: (region_order.get(r["region"], 99), -round(r["y"] / 100.0), r["x"]))

    radius_label = f"{radius_km:g}"
    digest = hashlib.sha256()
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "latitude", "longitude", "radius_km", "is_on_land", "county", "region", "twd97_x", "twd97_y"])
        for idx, r in enumerate(records, start=100001):
            lat_s = f"{r['lat']:.8f}"
            lon_s = f"{r['lon']:.8f}"
            digest.update(f"{lat_s},{lon_s}\n".encode("ascii"))
            writer.writerow([
                str(idx),
                lat_s,
                lon_s,
                radius_label,
                "TRUE",
                r["county"],
                r["region"],
                f"{r['x']:.3f}",
                f"{r['y']:.3f}",
            ])
    return len(records), digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description="Generate Taiwan land-only hexagonal scan points CSV")
    parser.add_argument("--radius-km", type=float, default=1.5, help="Coverage radius in km (default: 1.5)")
    parser.add_argument("--geojson", type=Path, default=None, help="Optional local path to verified tw-townships GeoJSON")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data/seeds/taiwan_scan_points_1.5km_land_only.csv",
        help="Output CSV path",
    )
    args = parser.parse_args()
    doc = load_townships(args.geojson)
    count, sha = generate_grid(doc, args.radius_km, args.output)
    print(f"Generated {count} points -> {args.output} (sha256={sha})")


if __name__ == "__main__":
    main()
