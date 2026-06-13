#!/usr/bin/env python3
"""
Build a Zillow market list for Illinois ZIP/ZCTA searches.

The Census ZCTA gazetteer does not include a state column. Illinois ZIP codes
live in the 600xx-629xx range, so this filters national ZCTAs by that prefix.
ZCTAs are not a perfect USPS ZIP list, but they are a good residential search
universe for Zillow-style property discovery.
"""

import argparse
import csv
import io
import json
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List


CENSUS_ZCTA_URL = (
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/"
    "2025_Gazetteer/2025_Gaz_zcta_national.zip"
)
ILLINOIS_PREFIXES = ("60", "61", "62")


def download_bytes(url: str, timeout: int) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 real-estate-deal-finder/1.0",
            "Accept": "application/zip,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read()


def read_zcta_rows(raw: bytes) -> List[Dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith(".txt")]
        if not members:
            raise ValueError("No .txt file found inside Census ZCTA zip.")
        text = archive.read(members[0]).decode("utf-8-sig", errors="replace")

    first_line = text.splitlines()[0]
    delimiter = "|" if "|" in first_line else "\t"
    return list(csv.DictReader(io.StringIO(text), delimiter=delimiter))


def load_zcta_rows(source_file: Path, timeout: int) -> List[Dict[str, str]]:
    if source_file:
        raw = source_file.read_bytes()
    else:
        raw = download_bytes(CENSUS_ZCTA_URL, timeout)
    return read_zcta_rows(raw)


def illinois_zips(rows: Iterable[Dict[str, str]]) -> List[str]:
    values = set()
    for row in rows:
        geoid = (row.get("GEOID") or row.get("GEOID20") or row.get("ZCTA5CE20") or "").strip()
        if len(geoid) == 5 and geoid.startswith(ILLINOIS_PREFIXES):
            values.add(geoid)
    return sorted(values)


def write_market_file(path: Path, zips: List[str]) -> None:
    lines = [
        "# Illinois Zillow markets generated from Census 2025 ZCTA Gazetteer.",
        f"# Source: {CENSUS_ZCTA_URL}",
        "# Note: ZCTAs approximate ZIP service areas and exclude some PO-box-only ZIPs.",
        *zips,
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Illinois ZIP/ZCTA market file.")
    parser.add_argument("--out", default="illinois_zips.txt", help="Output market file.")
    parser.add_argument("--metadata", default="illinois_zips_metadata.json", help="Output metadata JSON.")
    parser.add_argument("--source-file", type=Path, help="Optional local Census ZCTA zip file.")
    parser.add_argument("--timeout", type=int, default=30, help="Download timeout in seconds.")
    args = parser.parse_args()

    rows = load_zcta_rows(args.source_file, args.timeout)
    zips = illinois_zips(rows)
    if not zips:
        raise SystemExit("No Illinois ZIP/ZCTA values found.")

    write_market_file(Path(args.out), zips)
    metadata = {
        "count": len(zips),
        "source": str(args.source_file) if args.source_file else CENSUS_ZCTA_URL,
        "prefixes": list(ILLINOIS_PREFIXES),
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    Path(args.metadata).write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"Wrote {len(zips)} Illinois markets -> {args.out}")
    print(f"Metadata -> {args.metadata}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
