#!/usr/bin/env python3
"""Run repeated scan_zones.py batches with cooldowns."""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict


ROOT_RE = re.compile(r"^r\d\dc\d\d$")


def load_checkpoint(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def audit(checkpoint_path: Path, out_path: Path) -> Dict[str, int]:
    checkpoint = load_checkpoint(checkpoint_path)
    completed = checkpoint.get("completedZones", [])
    failed = checkpoint.get("failedZones", [])
    root_completed = [zone for zone in completed if ROOT_RE.match(zone)]
    root_failed = [zone for zone in failed if ROOT_RE.match(zone)]
    total_roots = int(checkpoint.get("gridCols", 8) or 8) * int(checkpoint.get("gridRows", 10) or 10)
    properties = checkpoint.get("properties", {})
    if not properties and out_path.exists():
        try:
            obj = json.loads(out_path.read_text(encoding="utf-8"))
            properties = {str(row.get("zpid")): row for row in obj.get("properties", []) if row.get("zpid")}
        except Exception:
            properties = {}
    return {
        "properties": len(properties),
        "root_completed": len(root_completed),
        "root_failed": len(root_failed),
        "root_remaining": max(0, total_roots - len(root_completed) - len(root_failed)),
    }


def print_audit(label: str, stats: Dict[str, int]) -> None:
    print(label + ": " + ", ".join(f"{key}={value}" for key, value in stats.items()), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run repeated Zillow zone scan batches.")
    parser.add_argument("--cycles", type=int, default=10)
    parser.add_argument("--cooldown", type=float, default=900)
    parser.add_argument("--stop-when-blocked", action="store_true")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--grid-cols", type=int, default=8)
    parser.add_argument("--grid-rows", type=int, default=10)
    parser.add_argument("--max-depth", type=int, default=4)
    parser.add_argument("--split-threshold", type=int, default=450)
    parser.add_argument("--pages", type=int, default=24)
    parser.add_argument("--delay", type=float, default=2)
    parser.add_argument("--retries", type=int, default=1)
    parser.add_argument("--backoff", type=float, default=30)
    parser.add_argument("--stop-after-failures", type=int, default=3)
    parser.add_argument("--retry-failed", action="store_true", help="Retry failed top-level zones instead of skipping them.")
    parser.add_argument("--checkpoint", default="illinois_zone_checkpoint.json")
    parser.add_argument("--out", default="illinois_zone_properties.json")
    parser.add_argument("--csv", default="illinois_zone_properties.csv")
    args = parser.parse_args()

    checkpoint_path = Path(args.checkpoint)
    out_path = Path(args.out)
    command = [
        sys.executable,
        "scan_zones.py",
        "--grid-cols",
        str(args.grid_cols),
        "--grid-rows",
        str(args.grid_rows),
        "--max-depth",
        str(args.max_depth),
        "--split-threshold",
        str(args.split_threshold),
        "--pages",
        str(args.pages),
        "--delay",
        str(args.delay),
        "--retries",
        str(args.retries),
        "--backoff",
        str(args.backoff),
        "--stop-after-failures",
        str(args.stop_after_failures),
        "--resume",
        "--max-zones",
        str(args.batch_size),
        "--checkpoint",
        args.checkpoint,
        "--out",
        args.out,
        "--csv",
        args.csv,
    ]
    if not args.retry_failed:
        command.insert(command.index("--max-zones"), "--skip-failed")

    for cycle in range(1, max(1, args.cycles) + 1):
        before = audit(checkpoint_path, out_path)
        print_audit(f"before cycle {cycle}", before)
        subprocess.run(command, check=False)
        after = audit(checkpoint_path, out_path)
        print_audit(f"after cycle {cycle}", after)

        if after["root_remaining"] <= 0:
            print("All root zones are completed or failed.", flush=True)
            return 0

        added_completed = after["root_completed"] - before["root_completed"]
        added_properties = after["properties"] - before["properties"]
        if added_completed <= 0 and added_properties <= 0:
            print("No progress in this cycle; Zillow is likely blocking.", flush=True)
            if args.stop_when_blocked:
                return 1

        if cycle < args.cycles:
            print(f"Cooling down for {args.cooldown:.0f}s.", flush=True)
            time.sleep(max(0, args.cooldown))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
