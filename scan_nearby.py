#!/usr/bin/env python3
"""
Scan several Zillow city searches near Frankfort, IN and merge results.

This wraps extract_zillow.py so the workflow stays dependency-free:
fetch pages, extract listing cards, dedupe by zpid, and export one combined
JSON/CSV file for the dashboard.
"""

import argparse
import json
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any, Dict, List

from extract_zillow import extract_listings, fetch_url, merge_listing, paginated_url, write_csv


DEFAULT_MARKETS = [
    ("Frankfort", "https://www.zillow.com/homes/Frankfort,-IN_rb/"),
    ("Rossville", "https://www.zillow.com/homes/Rossville,-IN_rb/"),
    ("Mulberry", "https://www.zillow.com/homes/Mulberry,-IN_rb/"),
    ("Michigantown", "https://www.zillow.com/homes/Michigantown,-IN_rb/"),
    ("Kirklin", "https://www.zillow.com/homes/Kirklin,-IN_rb/"),
    ("Colfax", "https://www.zillow.com/homes/Colfax,-IN_rb/"),
    ("Thorntown", "https://www.zillow.com/homes/Thorntown,-IN_rb/"),
    ("Delphi", "https://www.zillow.com/homes/Delphi,-IN_rb/"),
    ("Lafayette", "https://www.zillow.com/homes/Lafayette,-IN_rb/"),
    ("West Lafayette", "https://www.zillow.com/homes/West-Lafayette,-IN_rb/"),
    ("Lebanon", "https://www.zillow.com/homes/Lebanon,-IN_rb/"),
    ("Kokomo", "https://www.zillow.com/homes/Kokomo,-IN_rb/"),
    ("Tipton", "https://www.zillow.com/homes/Tipton,-IN_rb/"),
]


def scan_market(name: str, url: str, pages: int, delay: float, timeout: int) -> List[Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    for page_number in range(1, pages + 1):
        page_url = paginated_url(url, page_number)
        try:
            page = fetch_url(page_url, timeout)
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            print(f"{name}: page {page_number} failed: {exc}", file=sys.stderr)
            break

        before = len(by_id)
        for listing in extract_listings(page):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            listing["marketSearch"] = name
            by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

        new_count = len(by_id) - before
        print(f"{name}: page {page_number} -> {new_count} new, {len(by_id)} total", file=sys.stderr)
        if page_number > 1 and new_count == 0:
            break
        if page_number < pages:
            time.sleep(max(0, delay))

    return list(by_id.values())


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan Zillow markets near Frankfort, IN.")
    parser.add_argument("--pages", type=int, default=8, help="Max pages per market.")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between page fetches.")
    parser.add_argument("--timeout", type=int, default=25, help="Fetch timeout in seconds.")
    parser.add_argument("--out", default="frankfort_nearby_properties.json", help="Output JSON path.")
    parser.add_argument("--csv", default="frankfort_nearby_properties.csv", help="Output CSV path.")
    parser.add_argument(
        "--markets",
        help="Optional comma-separated market names from the default list, e.g. Frankfort,Lafayette,Lebanon.",
    )
    args = parser.parse_args()

    selected = DEFAULT_MARKETS
    if args.markets:
        wanted = {name.strip().lower() for name in args.markets.split(",") if name.strip()}
        selected = [(name, url) for name, url in DEFAULT_MARKETS if name.lower() in wanted]
        if not selected:
            print("No matching markets selected.", file=sys.stderr)
            return 2

    combined: Dict[str, Dict[str, Any]] = {}
    market_counts: Dict[str, int] = {}

    for name, url in selected:
        rows = scan_market(name, url, max(1, args.pages), args.delay, args.timeout)
        market_counts[name] = len(rows)
        for row in rows:
            zpid = row.get("zpid")
            if not zpid:
                continue
            combined[zpid] = merge_listing(combined[zpid], row) if zpid in combined else row

    listings = sorted(
        combined.values(),
        key=lambda item: (item.get("price") is None, item.get("price") or 0),
    )
    payload = {
        "count": len(listings),
        "markets": [name for name, _ in selected],
        "marketCountsBeforeDedupe": market_counts,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "properties": listings,
    }

    out_path = Path(args.out)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.csv:
        write_csv(Path(args.csv), listings)

    print(f"Extracted {len(listings)} unique listings -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
