#!/usr/bin/env python3
"""Merge property JSON files, deduplicating by zpid."""

import argparse
import json
import time
from pathlib import Path
from typing import Any, Dict, List

from extract_zillow import merge_listing
from scan_markets import sorted_rows
from scan_us import write_csv


def load_properties(path: Path) -> List[Dict[str, Any]]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(obj, dict):
        return list(obj.get("properties", []))
    return list(obj)


def main() -> int:
    parser = argparse.ArgumentParser(description="Merge property JSON files.")
    parser.add_argument("--inputs", nargs="+", required=True, help="Input JSON files.")
    parser.add_argument("--out", required=True, help="Output merged JSON.")
    parser.add_argument("--csv", help="Optional output CSV.")
    args = parser.parse_args()

    properties: Dict[str, Dict[str, Any]] = {}
    source_counts: Dict[str, int] = {}
    for raw_path in args.inputs:
        path = Path(raw_path)
        rows = load_properties(path)
        source_counts[str(path)] = len(rows)
        for row in rows:
            key = str(row.get("zpid") or row.get("url") or row.get("address"))
            if not key:
                continue
            row = dict(row)
            sources = set(str(row.get("mergedSources") or "").split(",")) if row.get("mergedSources") else set()
            sources.add(path.stem)
            row["mergedSources"] = ",".join(sorted(item for item in sources if item))
            properties[key] = merge_listing(properties[key], row) if key in properties else row

    rows = sorted_rows(properties)
    payload = {
        "count": len(rows),
        "sources": source_counts,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "properties": rows,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.csv:
        write_csv(Path(args.csv), rows)
    print(f"Merged {sum(source_counts.values())} input rows into {len(rows)} unique properties -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
