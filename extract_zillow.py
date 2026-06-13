#!/usr/bin/env python3
"""
Best-effort Zillow search extractor.

This script intentionally has no third-party dependencies. It can either fetch a
Zillow search URL or parse an HTML file you saved from your browser. Zillow
changes its page shape often, so the parser walks any embedded JSON it can find
and keeps objects that look like listing cards.
"""

import argparse
import csv
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlsplit, urlunsplit


USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def fetch_url(url: str, timeout: int) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as res:
        encoding = res.headers.get_content_charset() or "utf-8"
        return res.read().decode(encoding, errors="replace")


def paginated_url(url: str, page_number: int) -> str:
    if page_number <= 1:
        return url

    parts = urlsplit(url)
    path = parts.path or "/"
    if re.search(r"/\d+_p/?$", path):
        path = re.sub(r"/\d+_p/?$", f"/{page_number}_p/", path)
    else:
        path = path.rstrip("/") + f"/{page_number}_p/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def parse_json_lenient(raw: str) -> Optional[Any]:
    raw = html.unescape(raw).strip()
    if not raw:
        return None

    # Some pages HTML-escape JSON inside comments or script tags.
    if raw.startswith("<!--"):
        raw = raw[4:].strip()
    if raw.endswith("-->"):
        raw = raw[:-3].strip()
    raw = raw.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def balanced_object_at(text: str, start: int) -> Optional[str]:
    depth = 0
    in_string = False
    quote = ""
    escape = False

    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                in_string = False
            continue

        if ch in ("'", '"'):
            in_string = True
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def extract_json_candidates(page: str) -> List[Any]:
    candidates: List[Any] = []

    next_data = re.findall(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        page,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for raw in next_data:
        parsed = parse_json_lenient(raw)
        if parsed is not None:
            candidates.append(parsed)

    for script in re.findall(r"<script[^>]*>(.*?)</script>", page, flags=re.IGNORECASE | re.DOTALL):
        if "zpid" not in script and "searchResults" not in script:
            continue

        parsed = parse_json_lenient(script)
        if parsed is not None:
            candidates.append(parsed)
            continue

        # Common pattern: window.something = { ... };
        for marker in ("window.__INITIAL_STATE__", "window.App", "window.__PRELOADED_STATE__"):
            idx = script.find(marker)
            if idx == -1:
                continue
            brace = script.find("{", idx)
            if brace == -1:
                continue
            raw_obj = balanced_object_at(script, brace)
            if raw_obj:
                parsed = parse_json_lenient(raw_obj)
                if parsed is not None:
                    candidates.append(parsed)

    return candidates


def first_value(data: Dict[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        val = data.get(key)
        if val not in (None, "", [], {}):
            return val
    return None


def parse_money(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value)
    if text.lower() in {"none", "null", "price unavailable"}:
        return None
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0).replace(",", ""))


def parse_number(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value)
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0).replace(",", ""))


def normalize_url(url: Any) -> str:
    if not url:
        return ""
    url = str(url)
    if url.startswith("http"):
        return url
    if url.startswith("/"):
        return "https://www.zillow.com" + url
    return url


def normalize_address(item: Dict[str, Any]) -> str:
    address = first_value(item, ("address", "addressStreet", "streetAddress"))
    if isinstance(address, dict):
        parts = [
            address.get("streetAddress"),
            address.get("city"),
            address.get("state"),
            address.get("zipcode") or address.get("zipCode"),
        ]
        return ", ".join(str(part) for part in parts if part)
    if address:
        return str(address)

    parts = [
        item.get("streetAddress"),
        item.get("city"),
        item.get("state"),
        item.get("zipcode") or item.get("zipCode"),
    ]
    return ", ".join(str(part) for part in parts if part)


def listing_from_dict(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    zpid = first_value(item, ("zpid", "hdpData", "propertyId", "listingId"))
    if isinstance(zpid, dict):
        zpid = first_value(zpid, ("zpid", "homeInfo"))
        if isinstance(zpid, dict):
            zpid = zpid.get("zpid")

    if not zpid:
        return None

    home_info = item.get("hdpData", {}).get("homeInfo") if isinstance(item.get("hdpData"), dict) else {}
    if isinstance(home_info, dict):
        merged = dict(home_info)
        merged.update(item)
        item = merged

    price = parse_money(first_value(item, ("unformattedPrice", "price", "listPrice", "priceForHDP")))
    zestimate = parse_money(first_value(item, ("zestimate", "zestimateAmount")))
    rent_zestimate = parse_money(first_value(item, ("rentZestimate", "rentZestimateAmount")))
    address = normalize_address(item)
    url = normalize_url(first_value(item, ("detailUrl", "hdpUrl", "url")))

    if not address and not price and not url:
        return None

    lat = parse_number(first_value(item, ("latLong", "latitude", "lat")))
    lng = None
    if isinstance(item.get("latLong"), dict):
        lat = parse_number(item["latLong"].get("latitude"))
        lng = parse_number(item["latLong"].get("longitude"))
    else:
        lng = parse_number(first_value(item, ("longitude", "lng", "lon")))

    beds = parse_number(first_value(item, ("beds", "bedrooms")))
    baths = parse_number(first_value(item, ("baths", "bathrooms")))
    sqft = parse_number(first_value(item, ("area", "livingArea", "sqft")))
    days = parse_number(first_value(item, ("daysOnZillow", "timeOnZillow")))

    listing = {
        "source": "zillow",
        "zpid": str(zpid),
        "address": address,
        "city": first_value(item, ("city", "addressCity")),
        "state": first_value(item, ("state", "addressState")),
        "zipcode": first_value(item, ("zipcode", "zipCode", "addressZipcode")),
        "price": price,
        "zestimate": zestimate,
        "rentZestimate": rent_zestimate,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "homeType": first_value(item, ("homeType", "hdpHomeType", "propertyType")),
        "unit": first_value(item, ("unit", "unitNumber")),
        "lotArea": first_value(item, ("lotAreaString", "lotSize", "lotSizeWithUnits")),
        "status": first_value(item, ("statusText", "homeStatus", "listingStatus")),
        "daysOnMarket": days,
        "url": url,
        "image": first_value(item, ("imgSrc", "image", "carouselPhotos")),
        "brokerName": first_value(item, ("brokerName", "brokerNameOrBuilderName")),
        "latitude": lat,
        "longitude": lng,
        "scrapedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }

    if isinstance(listing["image"], list) and listing["image"]:
        first_image = listing["image"][0]
        if isinstance(first_image, dict):
            listing["image"] = first_value(first_image, ("url", "mixedSources"))
        else:
            listing["image"] = str(first_image)
    if isinstance(listing["image"], dict):
        listing["image"] = first_value(listing["image"], ("url", "jpeg", "webp"))

    return listing


def walk_json(data: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(data, dict):
        maybe = listing_from_dict(data)
        if maybe:
            yield maybe
        for value in data.values():
            yield from walk_json(value)
    elif isinstance(data, list):
        for value in data:
            yield from walk_json(value)


def merge_listing(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(existing)
    for key, value in incoming.items():
        if merged.get(key) in (None, "", [], {}) and value not in (None, "", [], {}):
            merged[key] = value
    return merged


def extract_listings(page: str) -> List[Dict[str, Any]]:
    listings_by_id: Dict[str, Dict[str, Any]] = {}
    for candidate in extract_json_candidates(page):
        for listing in walk_json(candidate):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            if zpid in listings_by_id:
                listings_by_id[zpid] = merge_listing(listings_by_id[zpid], listing)
            else:
                listings_by_id[zpid] = listing

    return sorted(
        listings_by_id.values(),
        key=lambda item: (item.get("price") is None, item.get("price") or 0),
    )


def write_csv(path: Path, rows: List[Dict[str, Any]]) -> None:
    fields = [
        "source",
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
    parser = argparse.ArgumentParser(description="Extract Zillow listings into JSON/CSV.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", help="Zillow search URL to fetch.")
    source.add_argument("--html", help="Saved Zillow HTML file to parse.")
    parser.add_argument("--out", default="zillow_properties.json", help="Output JSON path.")
    parser.add_argument("--csv", dest="csv_path", help="Optional CSV output path.")
    parser.add_argument("--timeout", type=int, default=25, help="Fetch timeout in seconds.")
    parser.add_argument("--pages", type=int, default=1, help="Number of Zillow result pages to try, or max pages with --auto-pages.")
    parser.add_argument("--auto-pages", action="store_true", help="Stop early when a fetched page adds no new zpid values.")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between page fetches for --url.")
    args = parser.parse_args()

    by_id: Dict[str, Dict[str, Any]] = {}
    attempted_pages = 0
    stop_reason = ""

    if args.url:
        for page_number in range(1, max(1, args.pages) + 1):
            url = paginated_url(args.url, page_number)
            try:
                page = fetch_url(url, args.timeout)
                attempted_pages = page_number
                print(f"Fetched page {page_number}: {url}", file=sys.stderr)
            except (urllib.error.URLError, urllib.error.HTTPError) as exc:
                print(f"Could not fetch page {page_number}: {exc}", file=sys.stderr)
                if page_number == 1:
                    print("Fallback: open the Zillow results page in your browser, save it as HTML, then run:", file=sys.stderr)
                    print("  python3 extract_zillow.py --html saved-page.html --out zillow_properties.json", file=sys.stderr)
                    return 2
                stop_reason = f"fetch failed on page {page_number}"
                break

            before_count = len(by_id)
            for listing in extract_listings(page):
                zpid = listing.get("zpid")
                if not zpid:
                    continue
                by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

            new_count = len(by_id) - before_count
            print(f"Page {page_number}: {new_count} new listings, {len(by_id)} total", file=sys.stderr)
            if args.auto_pages and page_number > 1 and new_count == 0:
                stop_reason = f"page {page_number} added no new listings"
                break

            if page_number < args.pages:
                time.sleep(max(0, args.delay))
    else:
        try:
            page = Path(args.html).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"Could not read source: {exc}", file=sys.stderr)
            return 2
        for listing in extract_listings(page):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

    listings = sorted(
        by_id.values(),
        key=lambda item: (item.get("price") is None, item.get("price") or 0),
    )
    payload = {
        "count": len(listings),
        "sourceUrl": args.url or "",
        "attemptedPages": attempted_pages,
        "stopReason": stop_reason,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "properties": listings,
    }

    out_path = Path(args.out)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.csv_path:
        write_csv(Path(args.csv_path), listings)

    print(f"Extracted {len(listings)} listings -> {out_path}")
    if not listings:
        print("No listings found. Zillow may have changed the page shape or served a blocked/captcha page.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
