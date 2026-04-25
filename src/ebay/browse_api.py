"""Helpers for querying the eBay Browse API."""

from __future__ import annotations

import logging
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from .ebay_app_token import get_application_token
except ImportError:
    from ebay_app_token import get_application_token

logger = logging.getLogger(__name__)

BROWSE_SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
MARKETPLACE_ID = "EBAY_GB"


def _build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.0,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


_SESSION = _build_session()


def _auth_headers() -> dict[str, str]:
    token_payload = get_application_token()
    return {
        "Authorization": f"Bearer {token_payload['access_token']}",
        "X-EBAY-C-MARKETPLACE-ID": MARKETPLACE_ID,
    }


def _item_price_gbp(item: dict[str, Any]) -> float | None:
    price = item.get("price") or {}
    value = price.get("value")
    currency = price.get("currency")
    if value is None or currency != "GBP":
        return None
    return float(value)


def search_listings(query: str, limit: int = 50) -> list[dict]:
    """Search eBay GB Browse API and return normalised listing summaries."""
    response = _SESSION.get(
        BROWSE_SEARCH_URL,
        headers=_auth_headers(),
        params={"q": query, "limit": limit},
        timeout=30,
    )
    response.raise_for_status()
    items = response.json().get("itemSummaries", [])
    logger.debug("search_listings('%s', limit=%d) → %d results", query, limit, len(items))

    return [
        {
            "item_id": item.get("itemId"),
            "title": item.get("title"),
            "price_gbp": _item_price_gbp(item),
            "item_web_url": item.get("itemWebUrl"),
            "condition": item.get("condition"),
            "buying_options": "|".join(item.get("buyingOptions", [])),
        }
        for item in items
    ]
