#!/usr/bin/env python3
"""Build Marion County distress leads from public tax sale + code data."""

import argparse
import csv
import datetime as dt
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


CODE_URL = "https://gis.indy.gov/server/rest/services/OpenData/OpenData_NonSpatial/MapServer/1/query"
TAXSALE_URL = "https://gis.indy.gov/server/rest/services/TaxSaleViewer/TaxSaleParcels_BuildingBlocks/MapServer/0/query"

STREET_TYPES = {
    "ALY",
    "AVE",
    "AV",
    "BLVD",
    "CIR",
    "CT",
    "DR",
    "HWY",
    "LN",
    "PKWY",
    "PL",
    "RD",
    "ST",
    "TER",
    "TRL",
    "WAY",
}


def fetch_json(url: str, params: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(
        f"{url}?{query}",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8", errors="replace"))


def query_arcgis(
    url: str,
    where: str,
    out_fields: str,
    order_by: str = "",
    page_size: int = 1000,
    max_records: int = 0,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    offset = 0
    while True:
        params: Dict[str, Any] = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "false",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": "json",
        }
        if order_by:
            params["orderByFields"] = order_by
        data = fetch_json(url, params)
        if "error" in data:
            raise RuntimeError(data["error"])
        features = data.get("features") or []
        batch = [feature.get("attributes") or {} for feature in features]
        rows.extend(batch)
        if max_records and len(rows) >= max_records:
            return rows[:max_records]
        if len(batch) < page_size:
            return rows
        offset += page_size
        time.sleep(0.05)


def normalize_street(raw: str) -> str:
    value = (raw or "").upper()
    replacements = {
        "AVENUE": "AVE",
        "STREET": "ST",
        "ROAD": "RD",
        "DRIVE": "DR",
        "BOULEVARD": "BLVD",
        "COURT": "CT",
        "LANE": "LN",
        "PLACE": "PL",
        "TERRACE": "TER",
        "NORTH": "N",
        "SOUTH": "S",
        "EAST": "E",
        "WEST": "W",
    }
    for before, after in replacements.items():
        value = re.sub(rf"\b{before}\b", after, value)
    value = re.sub(r"\b(APT|UNIT|#|TRAILER)\b.*", "", value)
    value = re.sub(r"[^A-Z0-9 ]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def street_base(raw: str) -> str:
    return " ".join(part for part in normalize_street(raw).split() if part not in STREET_TYPES)


def zip5(raw: Any) -> str:
    match = re.search(r"\d{5}", str(raw or ""))
    return match.group(0) if match else ""


def parse_int(raw: str) -> Optional[int]:
    value = (raw or "").strip()
    if value.startswith("N"):
        value = "-" + value[1:]
    try:
        return int(float(value))
    except ValueError:
        return None


def parse_realparcel_line(line: str) -> Dict[str, Any]:
    return {
        "state_parcel": line[0:18].strip(),
        "prop_street": line[89:149].strip(),
        "prop_city": line[152:182].strip(),
        "prop_zip": line[183:193].strip(),
        "owner": line[222:300].strip(),
        "mail_street": line[300:360].strip(),
        "mail_city": line[360:390].strip(),
        "mail_state": line[390:420].strip(),
        "mail_zip": line[423:433].strip(),
        "transfer_date": line[436:446].strip(),
        "assessed": parse_int(line[491:502]) or 0,
    }


def load_owner_index(path: Path) -> Dict[Tuple[str, str], Dict[str, Any]]:
    index: Dict[Tuple[str, str], Dict[str, Any]] = {}
    with path.open(errors="ignore") as fh:
        for line in fh:
            if not line or line.startswith("PARCEL") or len(line) < 502:
                continue
            record = parse_realparcel_line(line.rstrip("\n"))
            street = normalize_street(record["prop_street"])
            city = normalize_street(record["prop_city"])
            if street:
                index[(street, city)] = record
    return index


def full_taxsale_address(row: Dict[str, Any]) -> str:
    parts = [
        str(row.get("STNUMBER") or "").strip(),
        str(row.get("PRE_DIR") or "").strip(),
        str(row.get("FULL_STNAME") or "").strip(),
        str(row.get("SUF_DIR") or "").strip(),
    ]
    street = " ".join(part for part in parts if part)
    city = str(row.get("CITY") or "").strip().title()
    zipcode = zip5(row.get("ZIPCODE"))
    return f"{street.title()}, {city}, IN {zipcode}".strip()


def case_address(row: Dict[str, Any]) -> str:
    street = str(row.get("STREET_ADDRESS") or "").strip()
    city = str(row.get("CITY") or "").strip().title()
    zipcode = zip5(row.get("ZIP"))
    return f"{street.title()}, {city}, IN {zipcode}".strip()


def owner_for_address(
    owner_index: Dict[Tuple[str, str], Dict[str, Any]],
    street: str,
    city: str,
) -> Dict[str, Any]:
    key = (normalize_street(street), normalize_street(city))
    if key in owner_index:
        return owner_index[key]
    return {}


def is_same_place(record: Dict[str, Any]) -> bool:
    if not record:
        return False
    if street_base(record.get("prop_street", "")) != street_base(record.get("mail_street", "")):
        return False
    mail_state = str(record.get("mail_state") or "").strip().upper()
    if mail_state not in {"", "IN"}:
        return False
    return normalize_street(record.get("prop_city", "")) == normalize_street(record.get("mail_city", "")) or (
        zip5(record.get("prop_zip")) and zip5(record.get("prop_zip")) == zip5(record.get("mail_zip"))
    )


def year_from_date(raw: str) -> Optional[int]:
    match = re.search(r"(\d{4})", raw or "")
    if not match:
        return None
    year = int(match.group(1))
    return None if year <= 1901 else year


def ms_to_date(value: Any) -> str:
    if value in {None, ""}:
        return ""
    try:
        return dt.datetime.utcfromtimestamp(float(value) / 1000).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def aggregate_code_cases(rows: Iterable[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    severe_words = ("UNSAFE", "VACANT", "REPAIR", "BUILDING")
    for row in rows:
        street = str(row.get("STREET_ADDRESS") or "").strip()
        city = str(row.get("CITY") or "").strip()
        if not street:
            continue
        key = (normalize_street(street), normalize_street(city))
        target = grouped.setdefault(
            key,
            {
                "code_address": case_address(row),
                "code_case_count": 0,
                "code_severe_count": 0,
                "code_open_count": 0,
                "code_last_open_ms": 0,
                "code_case_types": set(),
                "code_statuses": set(),
                "code_links": [],
                "code_owner": str(row.get("OWNER") or "").strip(),
            },
        )
        case_type = str(row.get("CASE_TYPE") or "")
        case_status = str(row.get("CASE_STATUS") or "")
        target["code_case_count"] += 1
        target["code_case_types"].add(case_type)
        target["code_statuses"].add(case_status)
        if any(word in case_type.upper() for word in severe_words):
            target["code_severe_count"] += 1
        if not case_status.upper().startswith("CLOSED") and "CLOSED" not in case_status.upper():
            target["code_open_count"] += 1
        target["code_last_open_ms"] = max(target["code_last_open_ms"], int(row.get("OPEN_DATE") or 0))
        if row.get("LINK") and len(target["code_links"]) < 3:
            target["code_links"].append(row["LINK"])
    for item in grouped.values():
        item["code_last_open"] = ms_to_date(item["code_last_open_ms"])
        item["code_case_types"] = "; ".join(sorted(item["code_case_types"])[:8])
        item["code_statuses"] = "; ".join(sorted(item["code_statuses"])[:8])
        item["code_links"] = " | ".join(item["code_links"])
    return grouped


def build_leads(args: argparse.Namespace) -> List[Dict[str, Any]]:
    owner_index = load_owner_index(Path(args.owner_file))

    tax_rows = query_arcgis(
        TAXSALE_URL,
        "TAXYEAR = '2024 PAYABLE 2025'",
        "PARCELNUMBER,STNUMBER,PRE_DIR,FULL_STNAME,SUF_DIR,CITY,ZIPCODE,TAXYEAR,SALEID,STATUSNAME,STATUSDATE,DELTAXPEN,DELSATAX,FALLTAX,MINIMUMBID",
        "MINIMUMBID ASC",
        max_records=args.max_taxsale,
    )
    keep_status = {
        "Sold",
        "County Lien",
        "Pending",
        "Payment Plan",
        "Bankruptcy",
        "Owner Redeemed",
        "Encroachment Issues",
    }
    tax_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for row in tax_rows:
        if row.get("STATUSNAME") not in keep_status:
            continue
        street = " ".join(
            part
            for part in [
                str(row.get("STNUMBER") or "").strip(),
                str(row.get("PRE_DIR") or "").strip(),
                str(row.get("FULL_STNAME") or "").strip(),
                str(row.get("SUF_DIR") or "").strip(),
            ]
            if part
        )
        city = str(row.get("CITY") or "").strip()
        if not street:
            continue
        key = (normalize_street(street), normalize_street(city))
        row["taxsale_address"] = full_taxsale_address(row)
        row["status_date"] = ms_to_date(row.get("STATUSDATE"))
        old = tax_by_key.get(key)
        if not old or (row.get("MINIMUMBID") or 0) < (old.get("MINIMUMBID") or 0):
            tax_by_key[key] = row

    code_where = (
        "CASE_TYPE LIKE '%Unsafe Buildings%' OR "
        "CASE_TYPE LIKE '%Vacant Board Order%' OR "
        "CASE_TYPE LIKE '%Repair%' OR "
        "CASE_TYPE LIKE '%Building%' OR "
        "CASE_STATUS IN ('Open','Overdue','Closed - Fees Due','NOV-CIT Review','Inspections','Case Initiated')"
    )
    code_rows = query_arcgis(
        CODE_URL,
        code_where,
        "CASE_NUMBER,CASE_TYPE,CASE_STATUS,OPEN_DATE,STREET_ADDRESS,CITY,ZIP,OWNER,LINK",
        "OPEN_DATE DESC",
        max_records=args.max_code,
    )
    code_by_key = aggregate_code_cases(code_rows)

    all_keys = set(tax_by_key) | set(code_by_key)
    leads: List[Dict[str, Any]] = []
    for key in all_keys:
        tax = tax_by_key.get(key, {})
        code = code_by_key.get(key, {})
        street, city = key
        owner = owner_for_address(owner_index, street, city)
        transfer_year = year_from_date(owner.get("transfer_date", ""))
        years_owned = (args.current_year - transfer_year) if transfer_year else ""
        absentee = bool(owner) and not is_same_place(owner)
        out_of_state = bool(owner) and str(owner.get("mail_state") or "").strip().upper() not in {"", "IN"}

        min_bid = float(tax.get("MINIMUMBID") or 0)
        score = 0.0
        if tax:
            score += 35
            status = str(tax.get("STATUSNAME") or "")
            if status in {"Pending", "County Lien", "Sold"}:
                score += 15
            elif status in {"Payment Plan", "Bankruptcy"}:
                score += 10
            if min_bid and min_bid < 2_500:
                score += 12
            elif min_bid and min_bid < 10_000:
                score += 8
        if code:
            score += min(30, 6 * int(code.get("code_severe_count") or 0))
            score += min(12, 2 * int(code.get("code_open_count") or 0))
        if absentee:
            score += 18
        if out_of_state:
            score += 8
        if isinstance(years_owned, int) and years_owned >= 15:
            score += 10
        elif isinstance(years_owned, int) and years_owned >= 8:
            score += 6
        assessed = int(owner.get("assessed") or 0)
        if assessed and assessed < 125_000:
            score += 6

        address = tax.get("taxsale_address") or code.get("code_address")
        leads.append(
            {
                "lead_score": round(score, 1),
                "address": address,
                "tax_status": tax.get("STATUSNAME", ""),
                "tax_status_date": tax.get("status_date", ""),
                "tax_minimum_bid": tax.get("MINIMUMBID", ""),
                "delinquent_tax_penalty": tax.get("DELTAXPEN", ""),
                "delinquent_special_assessment": tax.get("DELSATAX", ""),
                "fall_tax": tax.get("FALLTAX", ""),
                "tax_sale_id": tax.get("SALEID", ""),
                "code_case_count": code.get("code_case_count", 0),
                "code_severe_count": code.get("code_severe_count", 0),
                "code_open_count": code.get("code_open_count", 0),
                "code_last_open": code.get("code_last_open", ""),
                "code_case_types": code.get("code_case_types", ""),
                "code_statuses": code.get("code_statuses", ""),
                "record_owner": owner.get("owner") or code.get("code_owner", ""),
                "mailing_address": ", ".join(
                    part
                    for part in [
                        str(owner.get("mail_street") or "").title(),
                        str(owner.get("mail_city") or "").title(),
                        str(owner.get("mail_state") or "").strip(),
                        str(owner.get("mail_zip") or "").strip(),
                    ]
                    if part
                ),
                "absentee_owner": absentee,
                "out_of_state_owner": out_of_state,
                "transfer_date": owner.get("transfer_date", ""),
                "years_owned": years_owned,
                "assessed_value": assessed,
                "state_parcel": owner.get("state_parcel", ""),
                "parcel_c": tax.get("PARCELNUMBER", ""),
                "code_links": code.get("code_links", ""),
            }
        )

    leads.sort(
        key=lambda item: (
            float(item["lead_score"]),
            float(item["tax_minimum_bid"] or 999999999) * -1,
            int(item["code_severe_count"] or 0),
        ),
        reverse=True,
    )
    return leads


def write_csv(path: Path, rows: List[Dict[str, Any]]) -> None:
    fieldnames = [
        "lead_score",
        "address",
        "tax_status",
        "tax_status_date",
        "tax_minimum_bid",
        "delinquent_tax_penalty",
        "delinquent_special_assessment",
        "fall_tax",
        "tax_sale_id",
        "code_case_count",
        "code_severe_count",
        "code_open_count",
        "code_last_open",
        "code_case_types",
        "code_statuses",
        "record_owner",
        "mailing_address",
        "absentee_owner",
        "out_of_state_owner",
        "transfer_date",
        "years_owned",
        "assessed_value",
        "state_parcel",
        "parcel_c",
        "code_links",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Marion County distress leads.")
    parser.add_argument("--owner-file", default="RealParcel_Marion_49_2024P2025.txt")
    parser.add_argument("--out", default="marion_distress_leads_current.csv")
    parser.add_argument("--max-taxsale", type=int, default=0)
    parser.add_argument("--max-code", type=int, default=25000)
    parser.add_argument("--current-year", type=int, default=2026)
    args = parser.parse_args()

    leads = build_leads(args)
    write_csv(Path(args.out), leads)
    print(f"Wrote {len(leads)} leads -> {args.out}")
    for lead in leads[:20]:
        print(
            f"{lead['lead_score']:>5} | {lead['address']} | tax={lead['tax_status']} "
            f"min_bid={lead['tax_minimum_bid']} | code={lead['code_severe_count']} severe/"
            f"{lead['code_open_count']} open | absentee={lead['absentee_owner']} | owner={lead['record_owner']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
