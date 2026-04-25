"""eBay Finding API client for completed/sold item data.

Uses the EBAY_CLIENT_ID (App ID) directly — no OAuth token required.
Returns sold item prices and total sales count as a demand proxy.
"""

from __future__ import annotations

import logging
from typing import Any
import urllib.parse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from .env_config import get_required_env, load_dotenv_if_present
except ImportError:
    from env_config import get_required_env, load_dotenv_if_present

logger = logging.getLogger(__name__)

FINDING_URL = "https://svcs.ebay.com/services/search/FindingService/v1"
EBAY_GB_SITE_ID = "3"

load_dotenv_if_present()
APP_ID = get_required_env("EBAY_CLIENT_ID")


def _build_session() -> requests.Session:
    session = requests.Session()
    # eBay Finding API uses 500 for rate-limit responses, not just server errors.
    # Retrying on 500 wastes daily quota, so only retry on genuine transient errors.
    retry = Retry(
        total=2,
        backoff_factor=1.0,
        status_forcelist=[429, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


_SESSION = _build_session()


def _parse_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalise a single Finding API item dict into our standard shape."""
    try:
        title = raw["title"][0]
        selling = raw["sellingStatus"][0]
        price_info = selling["currentPrice"][0]
        if price_info.get("@currencyId") != "GBP":
            return None
        price_gbp = float(price_info["__value__"])
        url = raw.get("viewItemURL", [None])[0]
        condition = (
            raw["condition"][0]["conditionDisplayName"][0]
            if raw.get("condition") else None
        )
        listing_type = (
            raw["listingInfo"][0]["listingType"][0]
            if raw.get("listingInfo") else None
        )
        return {
            "item_id": raw["itemId"][0],
            "title": title,
            "price_gbp": price_gbp,
            "item_web_url": url,
            "condition": condition,
            "buying_options": listing_type or "",
        }
    except (KeyError, IndexError, ValueError, TypeError):
        return None


def search_sold_items(query: str, limit: int = 50) -> dict[str, Any]:
    """Query eBay GB for recently sold fixed-price items matching *query*.

    Returns a dict with:
      listings        — normalised sold items (up to *limit*)
      total_sold_count — raw totalEntries from the API (all pages)
    """
    # Standard params are safe to urlencode (handles special chars in keywords)
    base_qs = urllib.parse.urlencode({
        "OPERATION-NAME": "findCompletedItems",
        "SERVICE-VERSION": "1.0.0",
        "SECURITY-APPNAME": APP_ID,
        "RESPONSE-DATA-FORMAT": "JSON",
        "keywords": query,
        "sortOrder": "EndTimeSoonest",
        "siteid": EBAY_GB_SITE_ID,
        "paginationInput.entriesPerPage": str(min(limit, 100)),
        "paginationInput.pageNumber": "1",
    })
    # eBay Finding API uses (n) syntax in filter names — parentheses must NOT be
    # percent-encoded or the server returns 500.
    filter_qs = (
        "itemFilter(0).name=SoldItemsOnly"
        "&itemFilter(0).value=true"
        "&itemFilter(1).name=ListingType"
        "&itemFilter(1).value=FixedPrice"
    )
    url = f"{FINDING_URL}?{base_qs}&{filter_qs}"

    response = _SESSION.get(url, timeout=30)
    response.raise_for_status()
    data = response.json()

    resp_root = data.get("findCompletedItemsResponse", [{}])[0]
    ack = resp_root.get("ack", ["Failure"])[0]
    if ack != "Success":
        logger.warning("Finding API ack=%s for query '%s'", ack, query)
        return {"listings": [], "total_sold_count": 0}

    search_result = resp_root.get("searchResult", [{}])[0]
    raw_items = search_result.get("item", [])

    pagination = resp_root.get("paginationOutput", [{}])[0]
    total_entries = int(pagination.get("totalEntries", ["0"])[0])

    listings = [item for raw in raw_items if (item := _parse_item(raw)) is not None]
    logger.debug(
        "search_sold_items('%s') → %d parsed, total_entries=%d",
        query, len(listings), total_entries,
    )
    return {"listings": listings, "total_sold_count": total_entries}
