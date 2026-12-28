"""Validate the reviewed nationwide land-only grid from its single CSV source."""
import csv
import hashlib
from pathlib import Path

EXPECTED_POINTS = 6696
EXPECTED_COORDINATES_SHA256 = "cc6cbe2a3548ef490e88429d19b312a17e1ab2d1a77883beda351737baf3af56"
EXPECTED_COUNTIES = set("台北市 新北市 基隆市 桃園市 新竹市 新竹縣 苗栗縣 台中市 彰化縣 南投縣 雲林縣 嘉義市 嘉義縣 台南市 高雄市 屏東縣 宜蘭縣 花蓮縣 台東縣 澎湖縣 金門縣 連江縣".split())


def points_from_ue_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as stream:
        records = list(csv.DictReader(stream))
    if len(records) != EXPECTED_POINTS:
        raise ValueError(f"UE scan grid must contain {EXPECTED_POINTS} rows; got {len(records)}")
    result = []
    coordinates = set()
    coordinate_digest = hashlib.sha256()
    for index, row in enumerate(records, start=100001):
        ident = str(int(row["id"]))
        if ident != str(index):
            raise ValueError(f"Unexpected v2 UE coordinate ID {ident}")
        lat, lon = float(row["latitude"]), float(row["longitude"])
        if not (10 <= lat <= 27 and 114 <= lon <= 125):
            raise ValueError(f"Invalid Taiwan coordinate {ident}")
        if (lat, lon) in coordinates:
            raise ValueError(f"Duplicate UE coordinate {ident}")
        if row["radius_km"] != "1.5" or row["is_on_land"].upper() != "TRUE":
            raise ValueError(f"Invalid land-only scan point {ident}")
        coordinates.add((lat, lon))
        coordinate_digest.update(f"{lat:.8f},{lon:.8f}\n".encode("ascii"))
        result.append({
            "id": ident,
            "latitude": lat,
            "longitude": lon,
            "county": row["county"],
        })
    if coordinate_digest.hexdigest() != EXPECTED_COORDINATES_SHA256:
        raise ValueError("UE scan grid differs from the reviewed 6,696-point coverage model")
    if {p["county"] for p in result} != EXPECTED_COUNTIES:
        raise ValueError("UE scan grid must include all 22 counties")
    return result

