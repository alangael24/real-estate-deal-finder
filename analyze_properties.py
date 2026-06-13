#!/usr/bin/env python3
"""Analyze scraped Zillow properties for flip and rental screening."""

import argparse
import csv
import json
import math
import re
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any, DefaultDict, Dict, Iterable, Iterator, List, Optional, Tuple


UNIT_RE = re.compile(r"(\bAPT\b|\bUNIT\b|\bCONDO\b|\bSTE\b|\bSUITE\b|#\s*\w+)", re.I)
LAND_RE = re.compile(r"(\bLOT\b|\bLAND\b|\bACRE\b|\bPARCEL\b|\bOUTLOT\b|\bVACANT\b)", re.I)


def value(row: Dict[str, Any], key: str) -> float:
    val = row.get(key)
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        text = re.sub(r"[^0-9.\-]", "", val)
        if text:
            try:
                return float(text)
            except ValueError:
                return 0.0
    return 0.0


def load_rows(path: Path) -> List[Dict[str, Any]]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(obj, dict):
        return list(obj.get("properties", []))
    return list(obj)


def distance_mi(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    lat1 = math.radians(value(a, "latitude"))
    lat2 = math.radians(value(b, "latitude"))
    dlat = lat2 - lat1
    dlon = math.radians(value(b, "longitude") - value(a, "longitude"))
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def spatial_cell(row: Dict[str, Any], cell_deg: float) -> Tuple[int, int]:
    return (math.floor(value(row, "latitude") / cell_deg), math.floor(value(row, "longitude") / cell_deg))


def build_spatial_index(
    rows: Iterable[Dict[str, Any]], cell_deg: float
) -> DefaultDict[Tuple[int, int], List[Dict[str, Any]]]:
    index: DefaultDict[Tuple[int, int], List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        index[spatial_cell(row, cell_deg)].append(row)
    return index


def nearby_candidates(
    subject: Dict[str, Any],
    index: Dict[Tuple[int, int], List[Dict[str, Any]]],
    cell_deg: float,
    radius: float,
) -> Iterator[Dict[str, Any]]:
    lat = value(subject, "latitude")
    center = spatial_cell(subject, cell_deg)
    lon_miles_per_deg = 69.0 * max(math.cos(math.radians(lat)), 0.2)
    lat_span = math.ceil(radius / (69.0 * cell_deg)) + 1
    lon_span = math.ceil(radius / (lon_miles_per_deg * cell_deg)) + 1

    for lat_offset in range(-lat_span, lat_span + 1):
        for lon_offset in range(-lon_span, lon_span + 1):
            yield from index.get((center[0] + lat_offset, center[1] + lon_offset), [])


def quantile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=4, method="inclusive")[0] if q == 0.25 else statistics.median(values)


def is_unit(row: Dict[str, Any]) -> bool:
    return bool(UNIT_RE.search(str(row.get("address") or "")))


def is_land(row: Dict[str, Any]) -> bool:
    address = str(row.get("address") or "")
    status = str(row.get("status") or "")
    sqft = value(row, "sqft")
    beds = value(row, "beds")
    baths = value(row, "baths")
    return bool(LAND_RE.search(address + " " + status)) and (sqft <= 0 or beds <= 0 or baths <= 0)


def residential_candidate(row: Dict[str, Any], include_units: bool) -> bool:
    if value(row, "price") <= 0:
        return False
    if value(row, "sqft") < 500:
        return False
    if not value(row, "latitude") or not value(row, "longitude"):
        return False
    if is_land(row):
        return False
    if not include_units and is_unit(row):
        return False
    return True


def find_comps(
    subject: Dict[str, Any],
    candidates: Iterable[Dict[str, Any]],
    radius: float,
    sqft_tolerance: float,
    include_units: bool,
    max_comps: int,
) -> List[Tuple[float, float, Dict[str, Any]]]:
    subject_sqft = value(subject, "sqft")
    subject_beds = value(subject, "beds")
    subject_is_unit = is_unit(subject)
    comps: List[Tuple[float, float, Dict[str, Any]]] = []

    for comp in candidates:
        if comp is subject or comp.get("zpid") == subject.get("zpid"):
            continue
        if not residential_candidate(comp, include_units):
            continue
        if is_unit(comp) != subject_is_unit:
            continue
        comp_sqft = value(comp, "sqft")
        if subject_sqft and abs(comp_sqft - subject_sqft) / subject_sqft > sqft_tolerance:
            continue
        comp_beds = value(comp, "beds")
        if subject_beds and comp_beds and abs(comp_beds - subject_beds) > 2:
            continue
        dist = distance_mi(subject, comp)
        if dist > radius:
            continue
        ppsf = value(comp, "price") / comp_sqft if comp_sqft else 0
        if 20 <= ppsf <= 1500:
            comps.append((dist, ppsf, comp))

    return sorted(comps, key=lambda item: item[0])[:max_comps]


def analyze(rows: List[Dict[str, Any]], args: argparse.Namespace) -> List[Dict[str, Any]]:
    candidates = [row for row in rows if residential_candidate(row, args.include_units)]
    cell_deg = max(args.radius / 69.0, 0.005)
    spatial_index = build_spatial_index(candidates, cell_deg)
    results: List[Dict[str, Any]] = []

    for row in candidates:
        pool = nearby_candidates(row, spatial_index, cell_deg, args.radius)
        comps = find_comps(row, pool, args.radius, args.sqft_tolerance, args.include_units, args.max_comps)
        if len(comps) < args.min_comps:
            continue

        ppsfs = [item[1] for item in comps]
        med_ppsf = statistics.median(ppsfs)
        p25_ppsf = quantile(ppsfs, 0.25)
        ask = value(row, "price")
        sqft = value(row, "sqft")
        rent = value(row, "rentZestimate")
        zestimate = value(row, "zestimate")
        arv_med = med_ppsf * sqft
        arv_cons = p25_ppsf * sqft

        rehab = args.rehab_per_sqft * sqft
        buy_close = args.buy_close_pct * ask
        sell_cost = args.sell_cost_pct * arv_cons
        holding = args.holding_monthly * args.holding_months
        carry = ask * args.apr * (args.holding_months / 12)
        all_in = ask + rehab + buy_close + sell_cost + holding + carry
        cons_profit = arv_cons - all_in
        med_profit = arv_med - (ask + rehab + buy_close + args.sell_cost_pct * arv_med + holding + carry)
        cons_roi = cons_profit / max(all_in - ask, 1) * 100
        med_roi = med_profit / max((ask + rehab + buy_close + args.sell_cost_pct * arv_med + holding + carry) - ask, 1) * 100

        monthly_ti = args.tax_insurance_monthly
        noi = rent * (1 - args.vacancy_pct - args.management_pct - args.maintenance_pct) - monthly_ti
        debt = (ask * args.loan_to_value) * (args.mortgage_rate / 12) / (
            1 - (1 + args.mortgage_rate / 12) ** (-args.loan_years * 12)
        )
        cashflow = noi - debt
        cap = noi * 12 / max(ask + rehab + buy_close, 1) * 100
        rent_ratio = rent / ask * 100 if ask else 0
        zestimate_discount = (zestimate - ask) / zestimate * 100 if zestimate else 0

        results.append(
            {
                "address": row.get("address", ""),
                "marketSearch": row.get("marketSearch", ""),
                "ask": round(ask),
                "sqft": round(sqft),
                "beds": value(row, "beds"),
                "baths": value(row, "baths"),
                "ask_ppsf": round(ask / sqft, 2) if sqft else 0,
                "zestimate": round(zestimate) if zestimate else "",
                "zestimate_discount": round(zestimate_discount, 1) if zestimate_discount else "",
                "rent": round(rent) if rent else "",
                "comps": len(comps),
                "median_ppsf": round(med_ppsf, 2),
                "p25_ppsf": round(p25_ppsf, 2),
                "arv_med": round(arv_med),
                "arv_cons": round(arv_cons),
                "med_profit": round(med_profit),
                "med_roi": round(med_roi, 1),
                "cons_profit": round(cons_profit),
                "cons_roi": round(cons_roi, 1),
                "cap": round(cap, 1) if rent else "",
                "cashflow": round(cashflow) if rent else "",
                "rent_ratio": round(rent_ratio, 2) if rent else "",
                "is_unit": is_unit(row),
                "is_land": is_land(row),
                "daysOnMarket": value(row, "daysOnMarket"),
                "url": row.get("url", ""),
            }
        )
    return results


def write_csv(path: Path, rows: List[Dict[str, Any]]) -> None:
    fields = [
        "address",
        "marketSearch",
        "ask",
        "sqft",
        "beds",
        "baths",
        "ask_ppsf",
        "zestimate",
        "zestimate_discount",
        "rent",
        "comps",
        "median_ppsf",
        "p25_ppsf",
        "arv_med",
        "arv_cons",
        "med_profit",
        "med_roi",
        "cons_profit",
        "cons_roi",
        "cap",
        "cashflow",
        "rent_ratio",
        "is_unit",
        "is_land",
        "daysOnMarket",
        "url",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze scraped Zillow properties.")
    parser.add_argument("--input", required=True, help="Input properties JSON.")
    parser.add_argument("--out", required=True, help="Output analysis CSV.")
    parser.add_argument("--radius", type=float, default=1.0, help="Comp radius in miles.")
    parser.add_argument("--sqft-tolerance", type=float, default=0.35, help="Allowed sqft difference ratio.")
    parser.add_argument("--min-comps", type=int, default=3, help="Minimum comps required.")
    parser.add_argument("--max-comps", type=int, default=12, help="Maximum nearest comps used.")
    parser.add_argument("--include-units", action="store_true", help="Include condos/units.")
    parser.add_argument("--rehab-per-sqft", type=float, default=35.0)
    parser.add_argument("--buy-close-pct", type=float, default=0.025)
    parser.add_argument("--sell-cost-pct", type=float, default=0.08)
    parser.add_argument("--holding-monthly", type=float, default=900.0)
    parser.add_argument("--holding-months", type=float, default=6.0)
    parser.add_argument("--apr", type=float, default=0.11)
    parser.add_argument("--tax-insurance-monthly", type=float, default=450.0)
    parser.add_argument("--vacancy-pct", type=float, default=0.08)
    parser.add_argument("--management-pct", type=float, default=0.08)
    parser.add_argument("--maintenance-pct", type=float, default=0.08)
    parser.add_argument("--loan-to-value", type=float, default=0.75)
    parser.add_argument("--mortgage-rate", type=float, default=0.075)
    parser.add_argument("--loan-years", type=int, default=30)
    args = parser.parse_args()

    rows = load_rows(Path(args.input))
    analysis = analyze(rows, args)
    analysis.sort(key=lambda row: (float(row["cons_profit"]), float(row["cons_roi"])), reverse=True)
    write_csv(Path(args.out), analysis)
    print(f"Loaded {len(rows)} properties")
    print(f"Analyzed {len(analysis)} properties with >= {args.min_comps} comps")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
