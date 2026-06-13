#!/usr/bin/env python3
"""
Generic Zillow market scanner.

Input file format:
  name,url
  60601,https://www.zillow.com/homes/60601_rb/

Lines without a comma are treated as ZIP codes or Zillow market slugs:
  60601
  Chicago,-IL
"""

import argparse
import copy
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from extract_zillow import extract_json_candidates, extract_listings, fetch_url, merge_listing, paginated_url, walk_json
from scan_us import write_csv


ZILLOW_API_URL = "https://www.zillow.com/async-create-search-page-state"
DEFAULT_PRICE_BREAKS = [
    50_000,
    100_000,
    150_000,
    200_000,
    250_000,
    300_000,
    400_000,
    500_000,
    750_000,
    1_000_000,
    1_500_000,
    2_000_000,
    3_000_000,
    5_000_000,
    10_000_000,
]


def market_url(token: str) -> str:
    token = token.strip()
    if token.startswith("http"):
        return token
    if token.isdigit():
        return f"https://www.zillow.com/homes/{token}_rb/"
    token = token.strip("/")
    return f"https://www.zillow.com/homes/{token}_rb/"


def read_markets(path: Path) -> List[Tuple[str, str]]:
    markets: List[Tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "," in line and line.lower() not in {"name,url", "market,url"}:
            left, right = line.split(",", 1)
            name = left.strip()
            url = right.strip()
            markets.append((name, market_url(url)))
        else:
            markets.append((line, market_url(line)))
    return markets


def extract_listings_from_json(data: Any) -> List[Dict[str, Any]]:
    listings_by_id: Dict[str, Dict[str, Any]] = {}
    for listing in walk_json(data):
        zpid = listing.get("zpid")
        if not zpid:
            continue
        listings_by_id[zpid] = merge_listing(listings_by_id[zpid], listing) if zpid in listings_by_id else listing
    return sorted(
        listings_by_id.values(),
        key=lambda item: (item.get("price") is None, item.get("price") or 0),
    )


def find_query_state(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict):
        if isinstance(data.get("regionSelection"), list) and isinstance(data.get("mapBounds"), dict):
            return copy.deepcopy(data)
        for value in data.values():
            found = find_query_state(value)
            if found:
                return found
    elif isinstance(data, list):
        for value in data:
            found = find_query_state(value)
            if found:
                return found
    return {}


def find_total_pages(data: Any) -> Tuple[int, int]:
    if isinstance(data, dict):
        total_pages = data.get("totalPages")
        total_count = data.get("totalResultCount")
        if isinstance(total_pages, int):
            return total_pages, total_count if isinstance(total_count, int) else 0
        for value in data.values():
            found_pages, found_count = find_total_pages(value)
            if found_pages:
                return found_pages, found_count
    elif isinstance(data, list):
        for value in data:
            found_pages, found_count = find_total_pages(value)
            if found_pages:
                return found_pages, found_count
    return 0, 0


def html_search_state(page: str) -> Tuple[Dict[str, Any], int, int]:
    query_state: Dict[str, Any] = {}
    total_pages = 0
    total_count = 0
    for candidate in extract_json_candidates(page):
        if not query_state:
            query_state = find_query_state(candidate)
        if not total_pages:
            total_pages, total_count = find_total_pages(candidate)
        if query_state and total_pages:
            break
    return query_state, total_pages, total_count


def fetch_page_with_retries(
    name: str,
    page_number: int,
    page_url: str,
    timeout: int,
    retries: int,
    backoff: float,
) -> str:
    for attempt in range(max(0, retries) + 1):
        try:
            return fetch_url(page_url, timeout)
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            if attempt >= max(0, retries):
                raise
            wait = max(0, backoff) * (attempt + 1)
            print(
                f"{name}: page {page_number} failed attempt {attempt + 1}/{retries + 1}: {exc}; retrying in {wait:.1f}s",
                file=sys.stderr,
            )
            time.sleep(wait)
    raise RuntimeError("unreachable retry state")


def fetch_api_json(
    name: str,
    page_number: int,
    referer: str,
    query_state: Dict[str, Any],
    timeout: int,
) -> Dict[str, Any]:
    state = copy.deepcopy(query_state)
    state["pagination"] = {"currentPage": page_number} if page_number > 1 else {}
    state["isMapVisible"] = True
    state["isListVisible"] = True
    payload = {
        "searchQueryState": state,
        "wants": {"cat1": ["listResults", "mapResults"], "cat2": ["total"]},
        "requestId": page_number,
    }
    req = urllib.request.Request(
        ZILLOW_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        method="PUT",
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json,text/plain,*/*",
            "Content-Type": "application/json",
            "Origin": "https://www.zillow.com",
            "Referer": referer,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as res:
        raw = res.read().decode(res.headers.get_content_charset() or "utf-8", errors="replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name}: page {page_number} returned invalid JSON") from exc


def fetch_api_json_with_retries(
    name: str,
    page_number: int,
    referer: str,
    query_state: Dict[str, Any],
    timeout: int,
    retries: int,
    backoff: float,
) -> Dict[str, Any]:
    for attempt in range(max(0, retries) + 1):
        try:
            return fetch_api_json(name, page_number, referer, query_state, timeout)
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
            if attempt >= max(0, retries):
                raise
            wait = max(0, backoff) * (attempt + 1)
            print(
                f"{name}: api page {page_number} failed attempt {attempt + 1}/{retries + 1}: {exc}; retrying in {wait:.1f}s",
                file=sys.stderr,
            )
            time.sleep(wait)
    raise RuntimeError("unreachable retry state")


def price_label(min_price: Optional[int], max_price: Optional[int]) -> str:
    if min_price is None and max_price is None:
        return "all"
    if min_price is None:
        return f"under-{max_price}"
    if max_price is None:
        return f"{min_price}-plus"
    return f"{min_price}-{max_price}"


def with_price_filter(query_state: Dict[str, Any], min_price: Optional[int], max_price: Optional[int]) -> Dict[str, Any]:
    state = copy.deepcopy(query_state)
    filter_state = copy.deepcopy(state.get("filterState") or {})
    price: Dict[str, int] = {}
    if min_price is not None:
        price["min"] = int(min_price)
    if max_price is not None:
        price["max"] = int(max_price)
    if price:
        filter_state["price"] = price
    else:
        filter_state.pop("price", None)
    state["filterState"] = filter_state
    return state


def initial_price_ranges() -> List[Tuple[Optional[int], Optional[int]]]:
    ranges: List[Tuple[Optional[int], Optional[int]]] = []
    lower: Optional[int] = None
    for upper in DEFAULT_PRICE_BREAKS:
        ranges.append((lower, upper))
        lower = upper
    ranges.append((lower, None))
    return ranges


def bisect_price_range(min_price: Optional[int], max_price: Optional[int]) -> List[Tuple[Optional[int], Optional[int]]]:
    if min_price is None and max_price is None:
        return initial_price_ranges()
    if min_price is None and max_price is not None:
        mid = max(1, max_price // 2)
        return [(None, mid), (mid, max_price)]
    if min_price is not None and max_price is not None:
        if max_price - min_price <= 10_000:
            return []
        mid = min_price + ((max_price - min_price) // 2)
        return [(min_price, mid), (mid, max_price)]
    if min_price is not None and max_price is None:
        step = max(50_000, min_price)
        mid = min_price + step
        return [(min_price, mid), (mid, None)]
    return []


def is_bucket_too_large(
    total_pages: int,
    total_count: int,
    pages: int,
    first_page_count: int,
    split_max_results: int,
) -> bool:
    if split_max_results and total_count and total_count > split_max_results:
        return True
    if total_pages and total_pages > max(1, pages):
        return True
    if total_pages and total_count and first_page_count:
        return total_count > total_pages * max(1, first_page_count)
    return False


def scan_api_bucket(
    name: str,
    url: str,
    query_state: Dict[str, Any],
    pages: int,
    delay: float,
    timeout: int,
    retries: int,
    backoff: float,
    min_price: Optional[int],
    max_price: Optional[int],
    split_max_results: int,
    split_depth: int,
    page1_html: Optional[str] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    label = price_label(min_price, max_price)
    bucket_query = with_price_filter(query_state, min_price, max_price)

    if page1_html is not None and min_price is None and max_price is None:
        page1_listings = extract_listings(page1_html)
        _, total_pages, total_count = html_search_state(page1_html)
    else:
        data = fetch_api_json_with_retries(name, 1, url, bucket_query, timeout, retries, backoff)
        cat = data.get("cat1", {}) if isinstance(data, dict) else {}
        search_list = cat.get("searchList", {}) if isinstance(cat, dict) else {}
        total_pages = search_list.get("totalPages") if isinstance(search_list.get("totalPages"), int) else 0
        total_count = search_list.get("totalResultCount") if isinstance(search_list.get("totalResultCount"), int) else 0
        page1_listings = extract_listings_from_json(data)

    page1_count = len(page1_listings)
    bucket_status = {
        "bucket": label,
        "minPrice": min_price,
        "maxPrice": max_price,
        "totalPages": total_pages,
        "totalResultCount": total_count,
        "page1Count": page1_count,
        "split": False,
    }

    if split_depth > 0 and is_bucket_too_large(total_pages, total_count, pages, page1_count, split_max_results):
        child_ranges = bisect_price_range(min_price, max_price)
        if child_ranges:
            bucket_status["split"] = True
            bucket_status["children"] = [price_label(lo, hi) for lo, hi in child_ranges]
            print(
                f"{name}: split bucket {label} total {total_count}, pages {total_pages} -> {bucket_status['children']}",
                file=sys.stderr,
            )
            combined: Dict[str, Dict[str, Any]] = {}
            statuses = [bucket_status]
            failure: Optional[Dict[str, Any]] = None
            for lo, hi in child_ranges:
                rows, child_statuses, child_failure = scan_api_bucket(
                    name,
                    url,
                    query_state,
                    pages,
                    delay,
                    timeout,
                    retries,
                    backoff,
                    lo,
                    hi,
                    split_max_results,
                    split_depth - 1,
                )
                for zpid, row in rows.items():
                    combined[zpid] = merge_listing(combined[zpid], row) if zpid in combined else row
                statuses.extend(child_statuses)
                if child_failure and not failure:
                    failure = child_failure
                if delay:
                    time.sleep(max(0, delay))
            return combined, statuses, failure

    by_id: Dict[str, Dict[str, Any]] = {}
    for listing in page1_listings:
        zpid = listing.get("zpid")
        if not zpid:
            continue
        listing["marketSearch"] = name
        listing["priceBucket"] = label
        by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

    print(
        f"{name}: bucket {label} page 1 -> {page1_count} new, {len(by_id)} total"
        + (f", totalPages {total_pages}" if total_pages else ""),
        file=sys.stderr,
    )

    final_page = min(max(1, pages), total_pages) if total_pages else max(1, pages)
    failure = None
    pages_fetched = 1 if page1_count or total_pages else 0
    for page_number in range(2, final_page + 1):
        try:
            data = fetch_api_json_with_retries(name, page_number, url, bucket_query, timeout, retries, backoff)
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
            print(f"{name}: bucket {label} api page {page_number} failed: {exc}", file=sys.stderr)
            failure = {"bucket": label, "failedPage": page_number, "error": str(exc)}
            break

        pages_fetched = page_number
        before = len(by_id)
        for listing in extract_listings_from_json(data):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            listing["marketSearch"] = name
            listing["priceBucket"] = label
            by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing
        new_count = len(by_id) - before
        print(f"{name}: bucket {label} api page {page_number} -> {new_count} new, {len(by_id)} total", file=sys.stderr)
        if page_number > 1 and new_count == 0:
            break
        if page_number < final_page:
            time.sleep(max(0, delay))

    bucket_status["fetched"] = len(by_id)
    bucket_status["pagesFetched"] = pages_fetched
    if failure:
        bucket_status["partial"] = True
    elif is_bucket_too_large(total_pages, total_count, pages, page1_count, split_max_results):
        bucket_status["capped"] = True
    return by_id, [bucket_status], failure


def scan_market(
    name: str,
    url: str,
    pages: int,
    delay: float,
    timeout: int,
    retries: int,
    backoff: float,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    status: Dict[str, Any] = {
        "started": False,
        "completed": False,
        "exhausted": False,
        "capped": False,
        "partial": False,
        "pagesFetched": 0,
        "lastNewCount": 0,
        "stopReason": "",
    }
    for page_number in range(1, max(1, pages) + 1):
        page_url = paginated_url(url, page_number)
        try:
            page = fetch_page_with_retries(name, page_number, page_url, timeout, retries, backoff)
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            print(f"{name}: page {page_number} failed: {exc}", file=sys.stderr)
            status["failedPage"] = page_number
            status["error"] = str(exc)
            status["partial"] = status["started"]
            status["stopReason"] = f"fetch failed on page {page_number}"
            break

        status["started"] = True
        status["pagesFetched"] = page_number
        before = len(by_id)
        for listing in extract_listings(page):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            listing["marketSearch"] = name
            by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

        new_count = len(by_id) - before
        status["lastNewCount"] = new_count
        print(f"{name}: page {page_number} -> {new_count} new, {len(by_id)} total", file=sys.stderr)
        if page_number > 1 and new_count == 0:
            status["completed"] = True
            status["exhausted"] = True
            status["stopReason"] = f"page {page_number} added no new listings"
            break
        if page_number < pages:
            time.sleep(max(0, delay))

    if status["started"] and not status["partial"] and not status["completed"]:
        status["completed"] = True
        if status["lastNewCount"] > 0 and status["pagesFetched"] >= max(1, pages):
            status["capped"] = True
            status["stopReason"] = f"hit max pages ({pages}) while still finding listings"
        else:
            status["stopReason"] = status["stopReason"] or "finished requested pages"
    return by_id, status


def scan_market_api(
    name: str,
    url: str,
    pages: int,
    delay: float,
    timeout: int,
    retries: int,
    backoff: float,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    status: Dict[str, Any] = {
        "started": False,
        "completed": False,
        "exhausted": False,
        "capped": False,
        "partial": False,
        "pagesFetched": 0,
        "lastNewCount": 0,
        "stopReason": "",
        "mode": "api",
    }

    try:
        seed_page = fetch_page_with_retries(name, 1, url, timeout, retries, backoff)
    except (urllib.error.URLError, urllib.error.HTTPError) as exc:
        print(f"{name}: seed page failed: {exc}", file=sys.stderr)
        status["failedPage"] = 1
        status["error"] = str(exc)
        status["stopReason"] = "seed page failed"
        return by_id, status

    status["started"] = True
    status["pagesFetched"] = 1
    query_state, total_pages, total_count = html_search_state(seed_page)
    status["totalPages"] = total_pages
    status["totalResultCount"] = total_count

    before = len(by_id)
    for listing in extract_listings(seed_page):
        zpid = listing.get("zpid")
        if not zpid:
            continue
        listing["marketSearch"] = name
        by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing
    status["lastNewCount"] = len(by_id) - before
    print(
        f"{name}: seed html -> {status['lastNewCount']} new, {len(by_id)} total"
        + (f", totalPages {total_pages}" if total_pages else ""),
        file=sys.stderr,
    )

    if not query_state:
        status["partial"] = True
        status["stopReason"] = "could not find Zillow queryState in seed HTML"
        return by_id, status

    max_pages = max(1, pages)
    if total_pages and total_pages <= 1:
        status["completed"] = True
        status["exhausted"] = True
        status["stopReason"] = "seed HTML showed one result page"
        return by_id, status

    final_page = min(max_pages, total_pages) if total_pages else max_pages
    for page_number in range(2, final_page + 1):
        try:
            data = fetch_api_json_with_retries(name, page_number, url, query_state, timeout, retries, backoff)
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
            print(f"{name}: api page {page_number} failed: {exc}", file=sys.stderr)
            status["failedPage"] = page_number
            status["error"] = str(exc)
            status["partial"] = True
            status["stopReason"] = f"api fetch failed on page {page_number}"
            break

        status["pagesFetched"] = page_number
        before = len(by_id)
        for listing in extract_listings_from_json(data):
            zpid = listing.get("zpid")
            if not zpid:
                continue
            listing["marketSearch"] = name
            by_id[zpid] = merge_listing(by_id[zpid], listing) if zpid in by_id else listing

        new_count = len(by_id) - before
        status["lastNewCount"] = new_count
        print(f"{name}: api page {page_number} -> {new_count} new, {len(by_id)} total", file=sys.stderr)
        if page_number > 1 and new_count == 0:
            status["completed"] = True
            status["exhausted"] = True
            status["stopReason"] = f"api page {page_number} added no new listings"
            break
        if page_number < final_page:
            time.sleep(max(0, delay))

    if status["started"] and not status["partial"] and not status["completed"]:
        status["completed"] = True
        if total_pages and max_pages < total_pages:
            status["capped"] = True
            status["stopReason"] = f"hit max pages ({pages}) before Zillow totalPages ({total_pages})"
        else:
            status["exhausted"] = True
            status["stopReason"] = f"fetched Zillow totalPages ({total_pages or status['pagesFetched']})"
    return by_id, status


def scan_market_api_split(
    name: str,
    url: str,
    pages: int,
    delay: float,
    timeout: int,
    retries: int,
    backoff: float,
    split_max_results: int,
    split_depth: int,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    status: Dict[str, Any] = {
        "started": False,
        "completed": False,
        "exhausted": False,
        "capped": False,
        "partial": False,
        "pagesFetched": 0,
        "lastNewCount": 0,
        "stopReason": "",
        "mode": "api-split",
        "splitMaxResults": split_max_results,
    }
    try:
        seed_page = fetch_page_with_retries(name, 1, url, timeout, retries, backoff)
    except (urllib.error.URLError, urllib.error.HTTPError) as exc:
        print(f"{name}: seed page failed: {exc}", file=sys.stderr)
        status["failedPage"] = 1
        status["error"] = str(exc)
        status["stopReason"] = "seed page failed"
        return {}, status

    status["started"] = True
    query_state, total_pages, total_count = html_search_state(seed_page)
    status["totalPages"] = total_pages
    status["totalResultCount"] = total_count
    if not query_state:
        status["partial"] = True
        status["stopReason"] = "could not find Zillow queryState in seed HTML"
        return {}, status

    try:
        rows, bucket_statuses, failure = scan_api_bucket(
            name,
            url,
            query_state,
            pages,
            delay,
            timeout,
            retries,
            backoff,
            None,
            None,
            split_max_results,
            split_depth,
            page1_html=seed_page,
        )
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
        status["partial"] = True
        status["error"] = str(exc)
        status["stopReason"] = "bucket scan failed"
        return {}, status

    status["bucketStatuses"] = bucket_statuses
    status["lastNewCount"] = len(rows)
    status["pagesFetched"] = sum(item.get("pagesFetched", 0) for item in bucket_statuses)
    if failure:
        status["partial"] = True
        status["failedPage"] = failure.get("failedPage")
        status["error"] = failure.get("error")
        status["stopReason"] = f"bucket {failure.get('bucket')} failed"
    else:
        capped_buckets = [item.get("bucket") for item in bucket_statuses if item.get("capped")]
        status["completed"] = True
        status["exhausted"] = not capped_buckets
        status["capped"] = bool(capped_buckets)
        status["cappedBuckets"] = capped_buckets
        status["stopReason"] = "price-split scan completed" if not capped_buckets else "some price buckets still capped"
    return rows, status


def load_checkpoint(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {
            "completedMarkets": [],
            "properties": {},
            "marketCounts": {},
            "marketStatuses": {},
            "cappedMarkets": [],
            "exhaustedMarkets": [],
            "partialMarkets": [],
            "failedMarkets": [],
        }
    return json.loads(path.read_text(encoding="utf-8"))


def save_checkpoint(path: Path, checkpoint: Dict[str, Any]) -> None:
    path.write_text(json.dumps(checkpoint, indent=2, ensure_ascii=False), encoding="utf-8")


def sorted_rows(properties: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(properties.values(), key=lambda item: (item.get("price") is None, item.get("price") or 0))


def failed_status(exc: BaseException) -> Dict[str, Any]:
    return {
        "started": False,
        "completed": False,
        "exhausted": False,
        "capped": False,
        "partial": False,
        "pagesFetched": 0,
        "lastNewCount": 0,
        "stopReason": "worker failed before page 1",
        "error": str(exc),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan Zillow markets from a file.")
    parser.add_argument("--market-file", required=True, help="Text/CSV file with ZIPs or market URLs.")
    parser.add_argument("--mode", choices=("html", "api", "api-split"), default="html", help="Fetch HTML pages, Zillow JSON API pages, or API pages with price splitting.")
    parser.add_argument("--pages", type=int, default=24, help="Max pages per market.")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between page fetches.")
    parser.add_argument("--market-delay", type=float, default=0.0, help="Delay between markets.")
    parser.add_argument("--timeout", type=int, default=25, help="Fetch timeout in seconds.")
    parser.add_argument("--retries", type=int, default=0, help="Retries per page fetch before marking the market partial/failed.")
    parser.add_argument("--backoff", type=float, default=10.0, help="Seconds to wait between retries, multiplied by attempt number.")
    parser.add_argument("--workers", type=int, default=1, help="Markets to scan concurrently. Keep low to reduce Zillow 403s.")
    parser.add_argument("--stagger", type=float, default=0.0, help="Seconds to wait between starting workers when --workers > 1.")
    parser.add_argument(
        "--stop-after-page1-failures",
        type=int,
        default=0,
        help="Stop launching new markets after this many consecutive page-1 failures. 0 disables.",
    )
    parser.add_argument("--split-max-results", type=int, default=700, help="With --mode api-split, split price buckets above this Zillow total count.")
    parser.add_argument("--split-depth", type=int, default=3, help="With --mode api-split, max recursive price split depth.")
    parser.add_argument("--checkpoint", default="market_scan_checkpoint.json", help="Checkpoint JSON path.")
    parser.add_argument("--out", default="market_properties.json", help="Output JSON path.")
    parser.add_argument("--csv", default="market_properties.csv", help="Output CSV path.")
    parser.add_argument("--resume", action="store_true", help="Skip completed markets in checkpoint.")
    parser.add_argument("--retry-capped", action="store_true", help="With --resume, revisit completed markets that previously hit the page cap.")
    parser.add_argument("--skip-partial", action="store_true", help="With --resume, skip markets that partially loaded and failed earlier.")
    parser.add_argument("--skip-failed", action="store_true", help="With --resume, skip markets that failed from page 1 earlier.")
    parser.add_argument("--only-capped", action="store_true", help="Scan only markets previously marked capped.")
    parser.add_argument("--only-partial", action="store_true", help="Scan only markets previously marked partial.")
    parser.add_argument("--only-failed", action="store_true", help="Scan only markets previously marked failed.")
    parser.add_argument("--max-markets", type=int, help="Optional batch size cap for this run.")
    args = parser.parse_args()

    markets = read_markets(Path(args.market_file))
    checkpoint_path = Path(args.checkpoint)
    checkpoint = load_checkpoint(checkpoint_path)
    completed = set(checkpoint.setdefault("completedMarkets", []))
    properties: Dict[str, Dict[str, Any]] = checkpoint.setdefault("properties", {})
    market_counts = checkpoint.setdefault("marketCounts", {})
    market_statuses = checkpoint.setdefault("marketStatuses", {})
    capped_markets = set(checkpoint.setdefault("cappedMarkets", []))
    exhausted_markets = set(checkpoint.setdefault("exhaustedMarkets", []))
    partial_markets = set(checkpoint.setdefault("partialMarkets", []))
    failed_markets = set(checkpoint.setdefault("failedMarkets", []))

    only_markets = set()
    if args.only_capped:
        only_markets.update(capped_markets)
    if args.only_partial:
        only_markets.update(partial_markets)
    if args.only_failed:
        only_markets.update(failed_markets)

    if only_markets:
        markets = [(name, url) for name, url in markets if name in only_markets]
    elif args.resume:
        markets = [
            (name, url)
            for name, url in markets
            if name not in completed or (args.retry_capped and name in capped_markets)
        ]
        if args.skip_partial:
            markets = [(name, url) for name, url in markets if name not in partial_markets]
        if args.skip_failed:
            markets = [(name, url) for name, url in markets if name not in failed_markets]
    if args.max_markets:
        markets = markets[: max(0, args.max_markets)]

    def record_result(name: str, rows: Dict[str, Dict[str, Any]], status: Dict[str, Any]) -> None:
        market_statuses[name] = status
        if not status["started"]:
            print(f"{name}: not marked complete because page 1 did not load", file=sys.stderr)
            failed_markets.add(name)
            partial_markets.discard(name)
            checkpoint["failedMarkets"] = sorted(failed_markets)
            checkpoint["partialMarkets"] = sorted(partial_markets)
            checkpoint["marketStatuses"] = market_statuses
            save_checkpoint(checkpoint_path, checkpoint)
            return

        market_counts[name] = len(rows)
        for zpid, row in rows.items():
            properties[zpid] = merge_listing(properties[zpid], row) if zpid in properties else row

        if status.get("partial"):
            partial_markets.add(name)
            completed.discard(name)
        else:
            completed.add(name)
            partial_markets.discard(name)
            failed_markets.discard(name)
        if status.get("capped"):
            capped_markets.add(name)
        else:
            capped_markets.discard(name)
        if status.get("exhausted"):
            exhausted_markets.add(name)
        else:
            exhausted_markets.discard(name)
        checkpoint["completedMarkets"] = sorted(completed)
        checkpoint["cappedMarkets"] = sorted(capped_markets)
        checkpoint["exhaustedMarkets"] = sorted(exhausted_markets)
        checkpoint["partialMarkets"] = sorted(partial_markets)
        checkpoint["failedMarkets"] = sorted(failed_markets)
        checkpoint["marketStatuses"] = market_statuses
        checkpoint["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        save_checkpoint(checkpoint_path, checkpoint)

    workers = max(1, args.workers)

    def run_scan(name: str, url: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
        if args.mode == "html":
            return scan_market(name, url, args.pages, args.delay, args.timeout, args.retries, args.backoff)
        if args.mode == "api":
            return scan_market_api(name, url, args.pages, args.delay, args.timeout, args.retries, args.backoff)
        return scan_market_api_split(
            name,
            url,
            args.pages,
            args.delay,
            args.timeout,
            args.retries,
            args.backoff,
            args.split_max_results,
            args.split_depth,
        )

    page1_failure_streak = 0
    if workers == 1:
        for name, url in markets:
            rows, status = run_scan(name, url)
            record_result(name, rows, status)
            if status.get("started"):
                page1_failure_streak = 0
            else:
                page1_failure_streak += 1
                if args.stop_after_page1_failures and page1_failure_streak >= args.stop_after_page1_failures:
                    print(
                        f"Stopping after {page1_failure_streak} consecutive page-1 failures.",
                        file=sys.stderr,
                    )
                    break
            if args.market_delay:
                time.sleep(max(0, args.market_delay))
    else:
        if args.market_delay:
            print("--market-delay is ignored when --workers > 1; use --stagger to slow worker starts.", file=sys.stderr)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            market_iter = iter(markets)
            future_to_market: Dict[Any, str] = {}
            stop_submitting = False

            def submit_next() -> bool:
                nonlocal stop_submitting
                if stop_submitting:
                    return False
                try:
                    name, url = next(market_iter)
                except StopIteration:
                    return False
                future = executor.submit(
                    run_scan,
                    name,
                    url,
                )
                future_to_market[future] = name
                if args.stagger:
                    time.sleep(max(0, args.stagger))
                return True

            for _ in range(workers):
                if not submit_next():
                    break

            while future_to_market:
                done, _ = wait(future_to_market, return_when=FIRST_COMPLETED)
                for future in done:
                    name = future_to_market.pop(future)
                    try:
                        rows, status = future.result()
                    except Exception as exc:
                        rows, status = {}, failed_status(exc)
                    record_result(name, rows, status)
                    if status.get("started"):
                        page1_failure_streak = 0
                    else:
                        page1_failure_streak += 1
                        if args.stop_after_page1_failures and page1_failure_streak >= args.stop_after_page1_failures:
                            stop_submitting = True
                            print(
                                f"Stopping new submissions after {page1_failure_streak} consecutive page-1 failures.",
                                file=sys.stderr,
                            )
                    submit_next()

    rows = sorted_rows(properties)
    payload = {
        "count": len(rows),
        "marketsRequested": [name for name, _ in markets],
        "completedMarkets": checkpoint.get("completedMarkets", []),
        "cappedMarkets": checkpoint.get("cappedMarkets", []),
        "exhaustedMarkets": checkpoint.get("exhaustedMarkets", []),
        "partialMarkets": checkpoint.get("partialMarkets", []),
        "failedMarkets": checkpoint.get("failedMarkets", []),
        "marketCountsBeforeDedupe": market_counts,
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
