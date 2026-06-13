#!/usr/bin/env python3
"""Scan Zillow by map zones instead of ZIP/state searches."""

import argparse
import json
import re
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from extract_zillow import merge_listing
from scan_markets import extract_listings_from_json, fetch_api_json_with_retries
from scan_us import write_csv


ILLINOIS_BOUNDS = {
    "west": -91.6,
    "east": -87.0,
    "south": 36.9,
    "north": 42.6,
}


def zone_query(bounds: Dict[str, float], listing_type: str) -> Dict[str, Any]:
    filter_state: Dict[str, Any] = {"sortSelection": {"value": "globalrelevanceex"}}
    if listing_type == "rent":
        filter_state.update(
            {
                "isForRent": {"value": True},
                "isForSaleByAgent": {"value": False},
                "isForSaleByOwner": {"value": False},
                "isNewConstruction": {"value": False},
                "isComingSoon": {"value": False},
                "isAuction": {"value": False},
                "isForSaleForeclosure": {"value": False},
            }
        )
    return {
        "isMapVisible": True,
        "isListVisible": True,
        "mapBounds": bounds,
        "filterState": filter_state,
    }


def parse_bounds(raw: str) -> Dict[str, float]:
    parts = [float(part.strip()) for part in raw.split(",") if part.strip()]
    if len(parts) != 4:
        raise ValueError("--bounds must be west,east,south,north")
    west, east, south, north = parts
    return {"west": west, "east": east, "south": south, "north": north}


def initial_zones(bounds: Dict[str, float], cols: int, rows: int) -> List[Tuple[str, Dict[str, float]]]:
    zones: List[Tuple[str, Dict[str, float]]] = []
    width = (bounds["east"] - bounds["west"]) / cols
    height = (bounds["north"] - bounds["south"]) / rows
    for row in range(rows):
        for col in range(cols):
            west = bounds["west"] + col * width
            east = west + width
            south = bounds["south"] + row * height
            north = south + height
            zones.append((f"r{row:02d}c{col:02d}", {"west": west, "east": east, "south": south, "north": north}))
    return zones


def split_zone(zone_id: str, bounds: Dict[str, float]) -> List[Tuple[str, Dict[str, float]]]:
    mid_lon = (bounds["west"] + bounds["east"]) / 2
    mid_lat = (bounds["south"] + bounds["north"]) / 2
    children = [
        ("sw", {"west": bounds["west"], "east": mid_lon, "south": bounds["south"], "north": mid_lat}),
        ("se", {"west": mid_lon, "east": bounds["east"], "south": bounds["south"], "north": mid_lat}),
        ("nw", {"west": bounds["west"], "east": mid_lon, "south": mid_lat, "north": bounds["north"]}),
        ("ne", {"west": mid_lon, "east": bounds["east"], "south": mid_lat, "north": bounds["north"]}),
    ]
    return [(f"{zone_id}_{label}", child) for label, child in children]


def extract_totals(data: Dict[str, Any]) -> Tuple[int, int, int, int]:
    cat = data.get("cat1", {}) if isinstance(data, dict) else {}
    search_list = cat.get("searchList", {}) if isinstance(cat, dict) else {}
    search_results = cat.get("searchResults", {}) if isinstance(cat, dict) else {}
    total_count = search_list.get("totalResultCount") if isinstance(search_list.get("totalResultCount"), int) else 0
    total_pages = search_list.get("totalPages") if isinstance(search_list.get("totalPages"), int) else 0
    list_count = len(search_results.get("listResults", []) or [])
    map_count = len(search_results.get("mapResults", []) or [])
    return total_count, total_pages, list_count, map_count


def is_illinois(row: Dict[str, Any]) -> bool:
    address = str(row.get("address") or "")
    if re.search(r",\s*IL\b", address, flags=re.I):
        return True
    match = re.search(r"\b(6[0-2]\d{3})\b", address)
    return bool(match)


def matches_location(row: Dict[str, Any], state_filter: str, city_filter: str) -> bool:
    address = str(row.get("address") or "")
    state = str(row.get("state") or "")
    city = str(row.get("city") or "")

    if state_filter:
        wanted = state_filter.upper()
        if wanted == "IL" and is_illinois(row):
            pass
        elif state.upper() != wanted and not re.search(rf",\s*{re.escape(wanted)}\b", address, flags=re.I):
            return False

    if city_filter:
        wanted_city = city_filter.lower()
        if wanted_city not in city.lower() and wanted_city not in address.lower():
            return False

    return True


def merge_rows(target: Dict[str, Dict[str, Any]], rows: Iterable[Dict[str, Any]]) -> int:
    before = len(target)
    for row in rows:
        zpid = row.get("zpid")
        if not zpid:
            continue
        target[zpid] = merge_listing(target[zpid], row) if zpid in target else row
    return len(target) - before


def load_checkpoint(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {
            "completedZones": [],
            "failedZones": [],
            "splitZones": [],
            "zoneStatuses": {},
            "properties": {},
        }
    return json.loads(path.read_text(encoding="utf-8"))


def save_outputs(checkpoint_path: Path, out_path: Path, csv_path: Optional[Path], checkpoint: Dict[str, Any]) -> None:
    checkpoint["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    checkpoint_path.write_text(json.dumps(checkpoint, indent=2, ensure_ascii=False), encoding="utf-8")

    rows = sorted(checkpoint.get("properties", {}).values(), key=lambda item: (item.get("price") is None, item.get("price") or 0))
    payload = {
        "count": len(rows),
        "completedZones": checkpoint.get("completedZones", []),
        "failedZones": checkpoint.get("failedZones", []),
        "splitZones": checkpoint.get("splitZones", []),
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "properties": rows,
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if csv_path:
        write_csv(csv_path, rows)


def scan_zone(
    zone_id: str,
    bounds: Dict[str, float],
    depth: int,
    args: argparse.Namespace,
    checkpoint: Dict[str, Any],
) -> None:
    completed = set(checkpoint.setdefault("completedZones", []))
    failed = set(checkpoint.setdefault("failedZones", []))
    split_zones = set(checkpoint.setdefault("splitZones", []))
    statuses = checkpoint.setdefault("zoneStatuses", {})
    properties = checkpoint.setdefault("properties", {})

    if args.resume and zone_id in completed:
        return
    if args.skip_failed and zone_id in failed:
        return

    query = zone_query(bounds, args.listing_type)
    referer = args.referer or (
        "https://www.zillow.com/homes/" if args.listing_type == "sale" else "https://www.zillow.com/homes/for_rent/"
    )
    try:
        data = fetch_api_json_with_retries(
            zone_id,
            1,
            referer,
            query,
            args.timeout,
            args.retries,
            args.backoff,
        )
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
        print(f"{zone_id}: failed {exc}", file=sys.stderr)
        failed.add(zone_id)
        statuses[zone_id] = {"bounds": bounds, "depth": depth, "error": str(exc), "completed": False}
        checkpoint["failedZones"] = sorted(failed)
        checkpoint["zoneStatuses"] = statuses
        save_outputs(Path(args.checkpoint), Path(args.out), Path(args.csv) if args.csv else None, checkpoint)
        return

    total_count, total_pages, list_count, map_count = extract_totals(data)
    rows = extract_listings_from_json(data)
    if args.state_filter or args.city_filter:
        rows = [row for row in rows if matches_location(row, args.state_filter, args.city_filter)]
    for row in rows:
        row["marketSearch"] = zone_id
        row["zoneSearch"] = zone_id
        row["zoneBounds"] = bounds
        row["listingTypeSearch"] = args.listing_type

    should_split = (
        depth < args.max_depth
        and (
            total_count > args.split_threshold
            or map_count >= args.map_cap
            or (total_pages and total_pages > args.pages)
        )
    )

    print(
        f"{zone_id}: total {total_count}, pages {total_pages}, list {list_count}, map {map_count}, extracted {len(rows)}"
        + (" -> split" if should_split else ""),
        file=sys.stderr,
    )

    if should_split:
        split_zones.add(zone_id)
        checkpoint["splitZones"] = sorted(split_zones)
        statuses[zone_id] = {
            "bounds": bounds,
            "depth": depth,
            "totalResultCount": total_count,
            "totalPages": total_pages,
            "listResults": list_count,
            "mapResults": map_count,
            "split": True,
            "completed": False,
        }
        checkpoint["zoneStatuses"] = statuses
        merge_rows(properties, rows)
        save_outputs(Path(args.checkpoint), Path(args.out), Path(args.csv) if args.csv else None, checkpoint)
        for child_id, child_bounds in split_zone(zone_id, bounds):
            if args.delay:
                time.sleep(max(0, args.delay))
            scan_zone(child_id, child_bounds, depth + 1, args, checkpoint)
        completed.add(zone_id)
        failed.discard(zone_id)
        checkpoint["completedZones"] = sorted(completed)
        checkpoint["failedZones"] = sorted(failed)
        save_outputs(Path(args.checkpoint), Path(args.out), Path(args.csv) if args.csv else None, checkpoint)
        return

    by_zone: Dict[str, Dict[str, Any]] = {}
    merge_rows(by_zone, rows)
    if total_pages and len(by_zone) < total_count:
        final_page = min(max(1, args.pages), total_pages)
        for page_number in range(2, final_page + 1):
            if args.delay:
                time.sleep(max(0, args.delay))
            try:
                page_data = fetch_api_json_with_retries(
                    zone_id,
                    page_number,
                    referer,
                    query,
                    args.timeout,
                    args.retries,
                    args.backoff,
                )
            except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
                print(f"{zone_id}: page {page_number} failed {exc}", file=sys.stderr)
                failed.add(zone_id)
                statuses[zone_id] = {
                    "bounds": bounds,
                    "depth": depth,
                    "totalResultCount": total_count,
                    "totalPages": total_pages,
                    "error": str(exc),
                    "completed": False,
                    "partial": True,
                }
                break
            page_rows = extract_listings_from_json(page_data)
            if args.state_filter or args.city_filter:
                page_rows = [row for row in page_rows if matches_location(row, args.state_filter, args.city_filter)]
            for row in page_rows:
                row["marketSearch"] = zone_id
                row["zoneSearch"] = zone_id
                row["zoneBounds"] = bounds
                row["listingTypeSearch"] = args.listing_type
            new_count = merge_rows(by_zone, page_rows)
            print(f"{zone_id}: page {page_number} -> {new_count} new, {len(by_zone)} zone total", file=sys.stderr)
            if new_count == 0:
                break

    new_global = merge_rows(properties, by_zone.values())
    completed.add(zone_id)
    failed.discard(zone_id)
    statuses[zone_id] = {
        "bounds": bounds,
        "depth": depth,
        "totalResultCount": total_count,
        "totalPages": total_pages,
        "listResults": list_count,
        "mapResults": map_count,
        "zoneProperties": len(by_zone),
        "newGlobal": new_global,
        "completed": True,
    }
    checkpoint["completedZones"] = sorted(completed)
    checkpoint["failedZones"] = sorted(failed)
    checkpoint["zoneStatuses"] = statuses
    save_outputs(Path(args.checkpoint), Path(args.out), Path(args.csv) if args.csv else None, checkpoint)


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan Zillow by map grid zones.")
    parser.add_argument("--bounds", default="", help="west,east,south,north. Defaults to rough Illinois bounds.")
    parser.add_argument("--grid-cols", type=int, default=8)
    parser.add_argument("--grid-rows", type=int, default=10)
    parser.add_argument("--max-depth", type=int, default=4)
    parser.add_argument("--split-threshold", type=int, default=450)
    parser.add_argument("--map-cap", type=int, default=490)
    parser.add_argument("--pages", type=int, default=24)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--timeout", type=int, default=25)
    parser.add_argument("--retries", type=int, default=1)
    parser.add_argument("--backoff", type=float, default=20.0)
    parser.add_argument("--listing-type", choices=["sale", "rent"], default="sale")
    parser.add_argument("--referer", default="", help="Optional Zillow referer URL for API requests.")
    parser.add_argument("--stop-after-failures", type=int, default=0, help="Stop after this many consecutive top-level zone failures. 0 disables.")
    parser.add_argument("--max-zones", type=int, help="Limit initial zones processed this run.")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--skip-failed", action="store_true")
    parser.add_argument("--state-filter", default="IL", help="State abbreviation filter; empty disables.")
    parser.add_argument("--city-filter", default="", help="Optional city substring filter.")
    parser.add_argument("--checkpoint", default="illinois_zone_checkpoint.json")
    parser.add_argument("--out", default="illinois_zone_properties.json")
    parser.add_argument("--csv", default="illinois_zone_properties.csv")
    args = parser.parse_args()

    bounds = parse_bounds(args.bounds) if args.bounds else dict(ILLINOIS_BOUNDS)
    checkpoint = load_checkpoint(Path(args.checkpoint))
    checkpoint["rootBounds"] = bounds
    checkpoint["gridCols"] = args.grid_cols
    checkpoint["gridRows"] = args.grid_rows

    zones = initial_zones(bounds, max(1, args.grid_cols), max(1, args.grid_rows))
    completed = set(checkpoint.get("completedZones", []))
    failed = set(checkpoint.get("failedZones", []))
    if args.resume:
        zones = [(zone_id, zone_bounds) for zone_id, zone_bounds in zones if zone_id not in completed]
    if args.skip_failed:
        zones = [(zone_id, zone_bounds) for zone_id, zone_bounds in zones if zone_id not in failed]
    if args.max_zones:
        zones = zones[: max(0, args.max_zones)]

    failure_streak = 0
    for zone_id, zone_bounds in zones:
        before_failed = set(checkpoint.get("failedZones", []))
        scan_zone(zone_id, zone_bounds, 0, args, checkpoint)
        after_failed = set(checkpoint.get("failedZones", []))
        if zone_id in after_failed and zone_id not in before_failed:
            failure_streak += 1
            if args.stop_after_failures and failure_streak >= args.stop_after_failures:
                print(f"Stopping after {failure_streak} consecutive top-level zone failures.", file=sys.stderr)
                break
        else:
            failure_streak = 0

    save_outputs(Path(args.checkpoint), Path(args.out), Path(args.csv) if args.csv else None, checkpoint)
    print(f"Extracted {len(checkpoint.get('properties', {}))} unique listings -> {args.out}")
    print(f"Checkpoint -> {args.checkpoint}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
