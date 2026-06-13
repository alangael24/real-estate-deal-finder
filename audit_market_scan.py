#!/usr/bin/env python3
"""Summarize progress for a scan_markets.py checkpoint."""

import argparse
import json
from pathlib import Path
from typing import List, Set

from scan_markets import read_markets


def names(values: List[tuple[str, str]]) -> Set[str]:
    return {name for name, _ in values}


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit a Zillow market scan checkpoint.")
    parser.add_argument("--market-file", required=True, help="Same market file used by scan_markets.py.")
    parser.add_argument("--checkpoint", required=True, help="Checkpoint JSON path.")
    parser.add_argument("--show", type=int, default=25, help="How many names to print per bucket.")
    parser.add_argument("--write-prefix", help="Write market lists with this prefix, e.g. out -> out_remaining.txt.")
    args = parser.parse_args()

    markets = names(read_markets(Path(args.market_file)))
    checkpoint = json.loads(Path(args.checkpoint).read_text(encoding="utf-8"))

    completed = set(checkpoint.get("completedMarkets", []))
    capped = set(checkpoint.get("cappedMarkets", []))
    exhausted = set(checkpoint.get("exhaustedMarkets", []))
    partial = set(checkpoint.get("partialMarkets", []))
    failed = set(checkpoint.get("failedMarkets", []))
    properties = checkpoint.get("properties", {})
    remaining = markets - completed

    print(f"markets_total: {len(markets)}")
    print(f"properties_unique: {len(properties)}")
    print(f"completed: {len(completed)}")
    print(f"remaining_not_completed: {len(remaining)}")
    print(f"exhausted: {len(exhausted)}")
    print(f"capped: {len(capped)}")
    print(f"partial: {len(partial)}")
    print(f"failed: {len(failed)}")

    buckets = [
        ("remaining_not_completed", remaining),
        ("capped", capped),
        ("partial", partial),
        ("failed", failed),
    ]
    for label, values in buckets:
        shown = sorted(values)[: max(0, args.show)]
        if shown:
            print(f"{label}_sample: {', '.join(shown)}")

    if args.write_prefix:
        outputs = {
            "remaining": remaining,
            "capped": capped,
            "partial": partial,
            "failed": failed,
        }
        for label, values in outputs.items():
            path = Path(f"{args.write_prefix}_{label}.txt")
            path.write_text("\n".join(sorted(values)) + ("\n" if values else ""), encoding="utf-8")
            print(f"wrote_{label}: {path} ({len(values)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
