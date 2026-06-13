#!/usr/bin/env python3
"""
Best-effort state-by-state Zillow scanner for the United States.

This is intentionally conservative and resumable. A full national scrape can be
very large and Zillow may cap, block, or change result pages, so this script
uses checkpoints after every state and lets you run batches such as:

  python3 scan_us.py --states IN,OH,KY --pages 10
  python3 scan_us.py --resume --pages 20
"""

import argparse
import csv
import json
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from extract_zillow import extract_listings, fetch_url, merge_listing, paginated_url


STATES: List[Tuple[str, str]] = [
    ("AL", "Alabama"),
    ("AK", "Alaska"),
    ("AZ", "Arizona"),
    ("AR", "Arkansas"),
    ("CA", "California"),
    ("CO", "Colorado"),
    ("CT", "Connecticut"),
    ("DE", "Delaware"),
    ("DC", "District of Columbia"),
    ("FL", "Florida"),
    ("GA", "Georgia"),
    ("HI", "Hawaii"),
    ("ID", "Idaho"),
    ("IL", "Illinois"),
    ("IN", "Indiana"),
    ("IA", "Iowa"),
    ("KS", "Kansas"),
    ("KY", "Kentucky"),
    ("LA", "Louisiana"),
    ("ME", "Maine"),
    ("MD", "Maryland"),
    ("MA", "Massachusetts"),
    ("MI", "Michigan"),
    ("MN", "Minnesota"),
    ("MS", "Mississippi"),
    ("MO", "Missouri"),
    ("MT", "Montana"),
    ("NE", "Nebraska"),
    ("NV", "Nevada"),
    ("NH", "New Hampshire"),
    ("NJ", "New Jersey"),
    ("NM", "New Mexico"),
    ("NY", "New York"),
    ("NC", "North Carolina"),
    ("ND", "North Dakota"),
    ("OH", "Ohio"),
    ("OK", "Oklahoma"),
    ("OR", "Oregon"),
    ("PA", "Pennsylvania"),
    ("RI", "Rhode Island"),
    ("SC", "South Carolina"),
    ("SD", "South Dakota"),
    ("TN", "Tennessee"),
    ("TX", "Texas"),
    ("UT", "Utah"),
    ("VT", "Vermont"),
    ("VA", "Virginia"),
    ("WA", "Washington"),
    ("WV", "West Virginia"),
    ("WI", "Wisconsin"),
    ("WY", "Wyoming"),
]


def state_url(abbr: str) -> str:
    return f"https://www.zillow.com/{abbr.lower()}/"


def selected_states(raw: str) -> List[Tuple[str, str]]:
    if raw.lower() == "all":
        return STATES
    wanted = {part.strip().upper() for part in raw.split(",") if part.strip()}
    return [(abbr, name) for abbr, name in STATES if abbr in wanted or name.upper() in wanted]


def scan_state(
    abbr: str,
    name: str,
    start_page: int,
    pages: int,
    delay: float,
    timeout: int,
) -> Tuple[Dict[str, Dict[str, Any]], bool]:
    by_id: Dict[str, Dict[str, Any]] = {}
    started = False
    base_url = state_url(abbr)

    for page_number in range(max(1, start_page), max(1, pages) + 1):
        url = paginated_url(base_url, page_number)
        try:
            page = fetch_url(url, timeout)
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            print(f"{abbr}: page {page_number} failed: {exc}", file=sys.stderr)
            break

        started = True
        before = len(by_id)
        for listing in extract_listings(page):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            listing["stateSearch"] = abbr
            listing["stateSearchName"] = name
            by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

        new_count = len(by_id) - before
        print(f"{abbr}: page {page_number} -> {new_count} new, {len(by_id)} total", file=sys.stderr)
        if page_number > start_page and new_count == 0:
            break
        if page_number < pages:
            time.sleep(max(0, delay))

    return by_id, started


def load_checkpoint(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {"completedStates": [], "properties": {}, "stateCounts": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_checkpoint(path: Path, checkpoint: Dict[str, Any]) -> None:
    path.write_text(json.dumps(checkpoint, indent=2, ensure_ascii=False), encoding="utf-8")


def rows_from_checkpoint(checkpoint: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = list(checkpoint.get("properties", {}).values())
    return sorted(rows, key=lambda item: (item.get("price") is None, item.get("price") or 0))


def write_csv(path: Path, rows: Iterable[Dict[str, Any]]) -> None:
    fields = [
        "source",
        "marketSearch",
        "priceBucket",
        "stateSearch",
        "stateSearchName",
        "zpid",
        "address",
        "city",
        "state",
        "zipcode",
        "price",
        "zestimate",
        "rentZestimate",
        "beds",
        "baths",
        "sqft",
        "homeType",
        "unit",
        "lotArea",
        "status",
        "daysOnMarket",
        "url",
        "brokerName",
        "latitude",
        "longitude",
        "scrapedAt",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def main() -> int:
    parser = argparse.ArgumentParser(description="Best-effort Zillow scanner across US states.")
    parser.add_argument("--states", default="all", help="Comma-separated states, e.g. IN,OH,KY, or all.")
    parser.add_argument("--start-page", type=int, default=1, help="First result page to fetch for each state.")
    parser.add_argument("--pages", type=int, default=10, help="Max pages per state.")
    parser.add_argument("--delay", type=float, default=2.0, help="Delay between page fetches.")
    parser.add_argument("--timeout", type=int, default=25, help="Fetch timeout in seconds.")
    parser.add_argument("--checkpoint", default="us_scan_checkpoint.json", help="Checkpoint JSON path.")
    parser.add_argument("--out", default="us_properties.json", help="Output JSON path.")
    parser.add_argument("--csv", default="us_properties.csv", help="Output CSV path.")
    parser.add_argument("--resume", action="store_true", help="Skip states already completed in checkpoint.")
    parser.add_argument("--max-states", type=int, help="Optional batch size cap for this run.")
    args = parser.parse_args()

    states = selected_states(args.states)
    if not states:
        print("No states selected.", file=sys.stderr)
        return 2

    checkpoint_path = Path(args.checkpoint)
    checkpoint = load_checkpoint(checkpoint_path)
    properties: Dict[str, Dict[str, Any]] = checkpoint.setdefault("properties", {})
    completed = set(checkpoint.setdefault("completedStates", []))
    state_counts = checkpoint.setdefault("stateCounts", {})

    if args.resume:
        states = [(abbr, name) for abbr, name in states if abbr not in completed]
    if args.max_states:
        states = states[: max(0, args.max_states)]

    for abbr, name in states:
        rows, started = scan_state(abbr, name, args.start_page, args.pages, args.delay, args.timeout)
        if not started:
            print(f"{abbr}: not marked complete because page 1 did not load", file=sys.stderr)
            continue

        state_counts[abbr] = len(rows)
        for zpid, row in rows.items():
            properties[zpid] = merge_listing(properties[zpid], row) if zpid in properties else row

        completed.add(abbr)
        checkpoint["completedStates"] = sorted(completed)
        checkpoint["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        save_checkpoint(checkpoint_path, checkpoint)

    rows = rows_from_checkpoint(checkpoint)
    payload = {
        "count": len(rows),
        "statesRequested": [abbr for abbr, _ in states],
        "completedStates": checkpoint.get("completedStates", []),
        "stateCountsBeforeDedupe": state_counts,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "properties": rows,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.csv:
        write_csv(Path(args.csv), rows)

    print(f"Extracted {len(rows)} unique listings -> {args.out}")
    print(f"Checkpoint -> {checkpoint_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
