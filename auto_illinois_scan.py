#!/usr/bin/env python3
"""Run repeated Illinois Zillow scan batches with cooldowns."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

from audit_market_scan import names
from scan_markets import read_markets


DEFAULT_CMD = [
    sys.executable,
    "scan_markets.py",
    "--mode",
    "api",
    "--market-file",
    "illinois_zips.txt",
    "--pages",
    "24",
    "--resume",
    "--retry-capped",
    "--skip-partial",
    "--skip-failed",
    "--workers",
    "2",
    "--delay",
    "1.5",
    "--stagger",
    "2",
    "--retries",
    "1",
    "--backoff",
    "12",
    "--stop-after-page1-failures",
    "3",
    "--max-markets",
    "50",
    "--checkpoint",
    "illinois_zip_checkpoint.json",
    "--out",
    "illinois_properties.json",
    "--csv",
    "illinois_properties.csv",
]


def load_checkpoint(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def audit(market_file: Path, checkpoint_path: Path) -> Dict[str, int]:
    markets = names(read_markets(market_file))
    checkpoint = load_checkpoint(checkpoint_path)
    completed = set(checkpoint.get("completedMarkets", []))
    properties = checkpoint.get("properties", {})
    return {
        "markets_total": len(markets),
        "properties_unique": len(properties),
        "completed": len(completed),
        "remaining": len(markets - completed),
        "partial": len(checkpoint.get("partialMarkets", [])),
        "failed": len(checkpoint.get("failedMarkets", [])),
        "capped": len(checkpoint.get("cappedMarkets", [])),
    }


def print_audit(label: str, stats: Dict[str, int]) -> None:
    parts = [f"{key}={value}" for key, value in stats.items()]
    print(f"{label}: " + ", ".join(parts), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run repeated Illinois scan batches.")
    parser.add_argument("--cycles", type=int, default=10, help="Max scan cycles to run.")
    parser.add_argument("--cooldown", type=float, default=900, help="Seconds to wait between cycles.")
    parser.add_argument("--stop-when-blocked", action="store_true", help="Stop instead of sleeping when a cycle adds no completed markets.")
    parser.add_argument("--market-file", default="illinois_zips.txt", help="Market file used by the scan.")
    parser.add_argument("--checkpoint", default="illinois_zip_checkpoint.json", help="Checkpoint path.")
    parser.add_argument("--out", default="illinois_properties.json", help="Scan JSON output path.")
    parser.add_argument("--csv", default="illinois_properties.csv", help="Scan CSV output path.")
    parser.add_argument("--mode", choices=("api", "api-split"), default="api", help="Scanner mode to use.")
    parser.add_argument("--split-max-results", type=int, default=700, help="Forwarded to scan_markets.py in api-split mode.")
    parser.add_argument("--split-depth", type=int, default=3, help="Forwarded to scan_markets.py in api-split mode.")
    parser.add_argument("--batch-size", type=int, default=50, help="Markets to request per cycle.")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent markets per cycle.")
    args = parser.parse_args()

    command = list(DEFAULT_CMD)
    command[command.index("--market-file") + 1] = args.market_file
    command[command.index("--checkpoint") + 1] = args.checkpoint
    command[command.index("--out") + 1] = args.out
    command[command.index("--csv") + 1] = args.csv
    command[command.index("--mode") + 1] = args.mode
    command[command.index("--max-markets") + 1] = str(args.batch_size)
    command[command.index("--workers") + 1] = str(args.workers)
    if args.mode == "api-split":
        command.extend(["--split-max-results", str(args.split_max_results)])
        command.extend(["--split-depth", str(args.split_depth)])

    market_file = Path(args.market_file)
    checkpoint_path = Path(args.checkpoint)

    for cycle in range(1, max(1, args.cycles) + 1):
        before = audit(market_file, checkpoint_path)
        print_audit(f"before cycle {cycle}", before)
        subprocess.run(command, check=False)
        after = audit(market_file, checkpoint_path)
        print_audit(f"after cycle {cycle}", after)

        if after["remaining"] <= 0:
            print("All markets completed.", flush=True)
            return 0

        added_completed = after["completed"] - before["completed"]
        if added_completed <= 0:
            print("No completed markets added in this cycle; Zillow is likely blocking.", flush=True)
            if args.stop_when_blocked:
                return 1

        if cycle < args.cycles:
            print(f"Cooling down for {args.cooldown:.0f}s.", flush=True)
            time.sleep(max(0, args.cooldown))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
