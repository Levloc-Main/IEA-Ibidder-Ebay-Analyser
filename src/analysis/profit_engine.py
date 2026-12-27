"""Generate profitability analysis from scraped catalogue data and eBay market data."""

from __future__ import annotations

import argparse
import csv
import difflib
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import logging
from pathlib import Path
import re
from statistics import median
import sys
import time
import threading
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

try:
    from ..ebay.browse_api import search_listings
    from ..ebay.finding_api import search_sold_items
except ImportError:
    from ebay.browse_api import search_listings
    from ebay.finding_api import search_sold_items

logger = logging.getLogger(__name__)

# Cache directories — kept separate so each can be cleared independently
BROWSE_CACHE_DIR = ROOT / "data" / "cache" / "ebay_browse"
FINDING_CACHE_DIR = ROOT / "data" / "cache" / "ebay_finding"

# i-bidder fees: commission percentages in T&Cs are quoted ex-VAT
VAT_RATE = 0.20

# eBay UK selling costs (most categories)
EBAY_FVF_RATE = 0.128       # Final value fee
EBAY_FIXED_FEE_GBP = 0.30  # Per-transaction fee
DEFAULT_SHIPPING_COST_GBP = 4.00  # Outbound shipping to eBay buyer

# RRP recovery rates used for reference price targets
DEFAULT_RECOVERY_RATES = (0.40, 0.60)

# eBay results fetched per query for each source
EBAY_RESULTS_PER_QUERY = 50

# Parallel workers for Browse API pre-fetch (high limit, safe to parallelise heavily)
PREFETCH_WORKERS = 12

# Finding API has a low/unpublished daily quota — run slowly to avoid exhaustion.
# At 1 call/s with 2 workers, 434 queries takes ~4 minutes and uses ~434 calls/day.
FINDING_WORKERS = 2
FINDING_RATE_LIMIT_S = 1.0  # minimum seconds between Finding API calls

# Minimum matched sold items required to use sold prices as primary source.
# Below this threshold we fall back to active Browse listings.
MIN_SOLD_FOR_PRICING = 2

# Demand thresholds (matched sold items in the ~50-item sample window)
DEMAND_HIGH_THRESHOLD = 10
DEMAND_MODERATE_THRESHOLD = 4

_BROWSE_CACHE: dict[str, list[dict[str, Any]]] = {}
_SOLD_CACHE: dict[str, dict[str, Any]] = {}   # query → {listings, total_sold_count}
_TITLE_SNAPSHOT_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()
_FINDING_RATE_LOCK = threading.Lock()   # serialises the 1-per-second Finding API calls
_FINDING_LAST_CALL: list[float] = [0.0]  # mutable singleton for last-call timestamp

TOKEN_RE = re.compile(r"[a-z0-9]+")

STOP_WORDS = {
    "a", "an", "and", "by", "for", "from", "in", "includes",
    "of", "on", "set", "the", "to", "with",
}
NON_BRAND_LEADING_WORDS = {
    "absolute", "always", "heated", "premium", "rechargeable", "upgraded", "womens",
}
GENERIC_PRODUCT_TOKENS = {
    "aid", "aids", "amplifier", "ankle", "ball", "boots", "brace", "brush",
    "camera", "cleaner", "desk", "digital", "drone", "earbuds", "flooring",
    "goggles", "hearing", "lamp", "retainer", "robot", "set", "shelves",
    "socks", "steam", "styler", "tap", "winter",
}
# Brands shorter than the generic length check that are known real brands
SHORT_BRAND_ALLOWLIST = {
    "aeg", "akg", "dji", "ge", "hp", "jbl", "jvc", "kef", "lg", "msi", "vax",
}
GENERIC_TITLE_PATTERNS = (
    re.compile(r"\btotal,\s*lot consisting of \d+ items\b", re.IGNORECASE),
    re.compile(r"\bsee description\b", re.IGNORECASE),
    re.compile(r"\bimage depicts the stock\b", re.IGNORECASE),
)


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return float(text)


def format_money(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else ""


def load_catalogue_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def limit_catalogue_rows(rows: list[dict[str, str]], max_lots: int | None) -> list[dict[str, str]]:
    if max_lots is None or max_lots <= 0:
        return rows
    return rows[:max_lots]


def normalize_query(title: str) -> str:
    words = title.replace("/", " ").split()
    return " ".join(words[:8]).strip()


def normalize_text(text: str) -> str:
    return " ".join(TOKEN_RE.findall(text.lower()))


def tokenize_title(title: str) -> list[str]:
    return [token for token in TOKEN_RE.findall(title.lower()) if token not in STOP_WORDS]


def extract_number_tokens(title: str) -> set[str]:
    return {token for token in TOKEN_RE.findall(title.lower()) if any(ch.isdigit() for ch in token)}


def leading_brand_token(title: str) -> str | None:
    tokens = tokenize_title(title)
    if not tokens:
        return None
    token = tokens[0]
    if token in SHORT_BRAND_ALLOWLIST:
        return token
    if (
        len(token) < 3
        or any(ch.isdigit() for ch in token)
        or token in NON_BRAND_LEADING_WORDS
        or token in GENERIC_PRODUCT_TOKENS
    ):
        return None
    return token


def is_ambiguous_short_title(title: str) -> bool:
    tokens = tokenize_title(title)
    if len(tokens) > 2:
        return False
    return not any(token in GENERIC_PRODUCT_TOKENS for token in tokens)


def is_generic_lot_title(title: str) -> bool:
    normalized_title = title.strip()
    if not normalized_title:
        return True
    return (
        any(pattern.search(normalized_title) for pattern in GENERIC_TITLE_PATTERNS)
        or is_ambiguous_short_title(normalized_title)
    )


def classify_demand(matched_sold_count: int) -> str:
    """Label sold frequency from a ~50-item sample of recent eBay sales."""
    if matched_sold_count >= DEMAND_HIGH_THRESHOLD:
        return "high"
    if matched_sold_count >= DEMAND_MODERATE_THRESHOLD:
        return "moderate"
    if matched_sold_count >= 2:
        return "low"
    if matched_sold_count == 1:
        return "single_sale"
    return "no_recent_sales"


# ---------------------------------------------------------------------------
# eBay cost model helpers
# ---------------------------------------------------------------------------

def net_ebay_revenue(ebay_price: float) -> float:
    """eBay price after UK final value fee and per-transaction fee."""
    return ebay_price * (1.0 - EBAY_FVF_RATE) - EBAY_FIXED_FEE_GBP


def cost_multiplier_incl_vat(total_commission_pct: float, vat_on_hammer: bool = True) -> float:
    """Total cost per £1 of hammer price (fees are quoted ex-VAT).

    VAT always applies to the fees. It also applies to the hammer price unless
    the lot is marked as having no VAT.
    """
    hammer = 1.0 + VAT_RATE if vat_on_hammer else 1.0
    return hammer + (total_commission_pct / 100.0) * (1.0 + VAT_RATE)


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

def _cache_path(cache_dir: Path, query: str) -> Path:
    digest = hashlib.sha1(query.encode("utf-8")).hexdigest()
    return cache_dir / f"{digest}.json"


# ---------------------------------------------------------------------------
# Browse API cache + fetch
# ---------------------------------------------------------------------------

def load_market_listings(query: str) -> list[dict[str, Any]]:
    with _CACHE_LOCK:
        if query in _BROWSE_CACHE:
            return _BROWSE_CACHE[query]

    BROWSE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = _cache_path(BROWSE_CACHE_DIR, query)
    if cache_path.exists():
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if "listings" in payload:
            listings = payload["listings"]
            with _CACHE_LOCK:
                _BROWSE_CACHE[query] = listings
            return listings

    listings = search_listings(query=query, limit=EBAY_RESULTS_PER_QUERY)
    cache_path.write_text(
        json.dumps({"query": query, "listings": listings}, indent=2),
        encoding="utf-8",
    )
    with _CACHE_LOCK:
        _BROWSE_CACHE[query] = listings
    return listings


# ---------------------------------------------------------------------------
# Finding API (sold items) cache + fetch
# ---------------------------------------------------------------------------

def load_sold_listings(query: str) -> dict[str, Any]:
    """Return {listings, total_sold_count} for *query*, using disk cache if available.

    Returns an empty result dict on API failure so callers can fall back gracefully.
    Failed calls are not cached so they are retried on the next run.
    """
    _EMPTY: dict[str, Any] = {"listings": [], "total_sold_count": 0}

    with _CACHE_LOCK:
        if query in _SOLD_CACHE:
            return _SOLD_CACHE[query]

    FINDING_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = _cache_path(FINDING_CACHE_DIR, query)
    if cache_path.exists():
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if "listings" in payload:
            with _CACHE_LOCK:
                _SOLD_CACHE[query] = payload
            return payload

    # Rate-limit: enforce a minimum gap between consecutive Finding API calls.
    with _FINDING_RATE_LOCK:
        elapsed = time.monotonic() - _FINDING_LAST_CALL[0]
        if elapsed < FINDING_RATE_LIMIT_S:
            time.sleep(FINDING_RATE_LIMIT_S - elapsed)
        _FINDING_LAST_CALL[0] = time.monotonic()

    try:
        result = search_sold_items(query=query, limit=EBAY_RESULTS_PER_QUERY)
    except Exception as exc:
        logger.warning("Finding API failed for '%s': %s", query, exc)
        # Cache the miss in-memory so this query isn't retried during the same run.
        # Do NOT write to disk — let the next run retry when quota may have reset.
        with _CACHE_LOCK:
            _SOLD_CACHE[query] = _EMPTY
        return _EMPTY

    cache_path.write_text(
        json.dumps({"query": query, **result}, indent=2),
        encoding="utf-8",
    )
    with _CACHE_LOCK:
        _SOLD_CACHE[query] = result
    return result


# ---------------------------------------------------------------------------
# Parallel pre-fetch — both APIs in one worker pool
# ---------------------------------------------------------------------------

def prefetch_all_listings(
    catalogue_rows: list[dict],
    max_workers: int = PREFETCH_WORKERS,
) -> None:
    """Pre-populate caches for both APIs before the analysis loop.

    Browse API runs first (high quota, safe to parallelise).
    Finding API runs second, restricted to queries that returned Browse matches
    (conserves the low Finding API daily quota) and throttled to 1 call/second.
    """
    queries: set[str] = set()
    for row in catalogue_rows:
        title = row.get("lot_title", "")
        if not is_generic_lot_title(title):
            query = normalize_query(title)
            if query:
                queries.add(query)

    if not queries:
        return

    # --- Phase 1: Browse API (parallel, high quota) ---
    browse_uncached = [
        q for q in queries
        if q not in _BROWSE_CACHE and not _cache_path(BROWSE_CACHE_DIR, q).exists()
    ]
    if browse_uncached:
        logger.info("Phase 1: Browse API — %d uncached queries (%d workers)...", len(browse_uncached), max_workers)
        errors = 0
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(load_market_listings, q): q for q in browse_uncached}
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    logger.warning("Browse API failed for '%s': %s", futures[future], exc)
                    errors += 1
        logger.info("Phase 1 complete: %d/%d succeeded.", len(browse_uncached) - errors, len(browse_uncached))
    else:
        logger.info("Phase 1: Browse API — all %d queries already cached.", len(queries))

    # --- Phase 2: Finding API (throttled, low quota) ---
    # Only query Finding API for lots where Browse returned at least one result —
    # if Browse found nothing, sold items are equally unlikely and quota is wasted.
    queries_with_browse_results = {
        q for q in queries
        if _BROWSE_CACHE.get(q) or (
            _cache_path(BROWSE_CACHE_DIR, q).exists()
            and json.loads(_cache_path(BROWSE_CACHE_DIR, q).read_text())
               .get("listings")
        )
    }
    finding_uncached = [
        q for q in queries_with_browse_results
        if q not in _SOLD_CACHE and not _cache_path(FINDING_CACHE_DIR, q).exists()
    ]
    skipped = len(queries) - len(queries_with_browse_results)
    if finding_uncached:
        logger.info(
            "Phase 2: Finding API — %d uncached queries (%d workers, ~%.0fs, %d skipped — no Browse results)...",
            len(finding_uncached), FINDING_WORKERS,
            len(finding_uncached) * FINDING_RATE_LIMIT_S / FINDING_WORKERS,
            skipped,
        )
        errors = 0
        with ThreadPoolExecutor(max_workers=FINDING_WORKERS) as executor:
            futures = {executor.submit(load_sold_listings, q): q for q in finding_uncached}
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    logger.warning("Finding API failed for '%s': %s", futures[future], exc)
                    errors += 1
        logger.info("Phase 2 complete: %d/%d succeeded.", len(finding_uncached) - errors, len(finding_uncached))
    else:
        logger.info(
            "Phase 2: Finding API — all eligible queries already cached (%d skipped — no Browse results).",
            skipped,
        )


# ---------------------------------------------------------------------------
# Title matching
# ---------------------------------------------------------------------------

def score_listing_match(lot_title: str, listing_title: str) -> dict[str, Any]:
    lot_tokens = tokenize_title(lot_title)
    listing_tokens = tokenize_title(listing_title)
    lot_token_set = set(lot_tokens)
    listing_token_set = set(listing_tokens)
    overlap = lot_token_set & listing_token_set
    lot_numbers = extract_number_tokens(lot_title)
    listing_numbers = extract_number_tokens(listing_title)
    matching_numbers = lot_numbers & listing_numbers
    brand_token = leading_brand_token(lot_title)
    has_brand_match = brand_token is None or brand_token in listing_token_set

    coverage = (len(overlap) / len(lot_token_set)) if lot_token_set else 0.0
    jaccard = (
        len(overlap) / len(lot_token_set | listing_token_set)
        if (lot_token_set or listing_token_set) else 0.0
    )
    sequence_ratio = difflib.SequenceMatcher(
        None,
        normalize_text(lot_title),
        normalize_text(listing_title),
    ).ratio()

    score = int(round(100 * ((0.6 * coverage) + (0.15 * jaccard) + (0.25 * sequence_ratio))))
    if lot_tokens and listing_tokens and lot_tokens[0] == listing_tokens[0]:
        score = min(100, score + 8)
    if brand_token and not has_brand_match:
        score -= 18
    if lot_numbers and listing_numbers and not matching_numbers:
        score -= 15
    if len(lot_token_set) <= 2 and coverage < 1.0:
        score -= 20
    score = max(0, min(100, score))

    minimum_overlap = 2 if len(lot_token_set) >= 4 else 1
    obvious_mismatch = (
        len(overlap) < minimum_overlap
        or (len(lot_token_set) >= 3 and coverage < 0.35)
        or (brand_token is not None and not has_brand_match and coverage < 0.85)
        or (lot_numbers and listing_numbers and not matching_numbers and coverage < 0.85)
        or (len(lot_token_set) <= 2 and coverage < 1.0 and score < 85)
        or score < 35
    )

    return {
        "score": score,
        "coverage": coverage,
        "brand_token": brand_token,
        "has_brand_match": has_brand_match,
        "matching_numbers": sorted(matching_numbers),
        "overlap": sorted(overlap),
        "obvious_mismatch": obvious_mismatch,
    }


def confidence_label(score: int | None) -> str:
    if score is None:
        return "none"
    if score >= 80:
        return "high"
    if score >= 60:
        return "medium"
    if score >= 40:
        return "low"
    return "very_low"


def is_price_eligible(score: int | None) -> bool:
    """Accept medium+ confidence (>=60) for pricing."""
    return score is not None and score >= 60


def _score_and_filter(lot_title: str, listings: list[dict]) -> list[dict]:
    """Score *listings* against *lot_title* and return trusted matches only."""
    scored: list[dict] = []
    for listing in listings:
        title = listing.get("title") or ""
        scoring = score_listing_match(lot_title, title)
        if not scoring["obvious_mismatch"]:
            scored.append({**listing, **scoring})
    scored.sort(key=lambda item: item["score"], reverse=True)
    return [item for item in scored if is_price_eligible(item.get("score"))]


# ---------------------------------------------------------------------------
# Snapshot builder
# ---------------------------------------------------------------------------

def build_snapshot_for_title(lot_title: str) -> dict[str, Any]:
    snapshot_cache_key = normalize_text(lot_title)
    if snapshot_cache_key in _TITLE_SNAPSHOT_CACHE:
        return _TITLE_SNAPSHOT_CACHE[snapshot_cache_key]

    query = normalize_query(lot_title)
    if is_generic_lot_title(lot_title) or not query:
        snapshot: dict[str, Any] = {
            "query": query,
            "result_count": 0,
            "filtered_result_count": 0,
            "trusted_result_count": 0,
            "best_price_gbp": None,
            "median_price_gbp": None,
            "sold_count_90d": 0,
            "demand_label": "no_recent_sales",
            "price_source": "none",
            "sample_titles": [],
            "sample_urls": [],
            "top_match_confidence": None,
            "match_confidence": "none",
            "match_notes": "generic_or_unsearchable_title",
        }
        _TITLE_SNAPSHOT_CACHE[snapshot_cache_key] = snapshot
        return snapshot

    # --- Active listings (loaded first so we can gate the Finding API call) ---
    active_listings = load_market_listings(query)
    trusted_active = _score_and_filter(lot_title, active_listings)

    # --- Sold items (primary price source) ---
    # Skip the Finding API when Browse already returned nothing — sold data is
    # equally unlikely and calling it wastes quota on queries with no eBay presence.
    if active_listings:
        sold_result = load_sold_listings(query)
    else:
        sold_result = {"listings": [], "total_sold_count": 0}
    trusted_sold = _score_and_filter(lot_title, sold_result.get("listings", []))
    sold_prices = [item["price_gbp"] for item in trusted_sold if item.get("price_gbp") is not None]
    sold_count = len(trusted_sold)
    active_prices = [item["price_gbp"] for item in trusted_active if item.get("price_gbp") is not None]

    # All scored matches (sold + active) for confidence reporting
    all_scored = trusted_sold + [
        item for item in trusted_active
        if item["item_id"] not in {s["item_id"] for s in trusted_sold}
    ]
    top_score = all_scored[0]["score"] if all_scored else None

    # Select price source: prefer sold data if we have enough matched sold items
    if len(sold_prices) >= MIN_SOLD_FOR_PRICING:
        best_price = min(sold_prices)
        med_price = median(sold_prices)
        price_source = "sold_items"
        trusted_result_count = sold_count
        sample_items = trusted_sold
    elif active_prices:
        best_price = min(active_prices)
        med_price = median(active_prices)
        price_source = "active_listings"
        trusted_result_count = len(trusted_active)
        sample_items = trusted_active
    else:
        best_price = None
        med_price = None
        price_source = "none"
        trusted_result_count = 0
        sample_items = all_scored

    # Match notes describe the overall data quality
    total_results = len(active_listings)
    if not total_results and not sold_result.get("listings"):
        notes = "no_ebay_results"
    elif trusted_result_count == 0:
        if all_scored:
            notes = "insufficient_confidence_for_pricing"
        else:
            notes = "all_results_filtered_as_mismatch"
    else:
        notes = "filtered_title_match"

    snapshot = {
        "query": query,
        "result_count": total_results,
        "filtered_result_count": len(all_scored),
        "trusted_result_count": trusted_result_count,
        "best_price_gbp": best_price,
        "median_price_gbp": med_price,
        "sold_count_90d": sold_count,
        "demand_label": classify_demand(sold_count),
        "price_source": price_source,
        "sample_titles": [item["title"] for item in sample_items[:3]],
        "sample_urls": [item.get("item_web_url") for item in sample_items[:3]],
        "top_match_confidence": top_score,
        "match_confidence": confidence_label(top_score),
        "match_notes": notes,
    }
    _TITLE_SNAPSHOT_CACHE[snapshot_cache_key] = snapshot
    return snapshot


# ---------------------------------------------------------------------------
# Action label — combines profitability + demand signal
# ---------------------------------------------------------------------------

def _action_label(
    snapshot: dict[str, Any],
    bid_price_gbp: float | None,
    profit_median: float | None,
    profit_best: float | None,
) -> str:
    if snapshot.get("match_notes") == "generic_or_unsearchable_title":
        return "skip_generic_title"

    if snapshot.get("trusted_result_count", 0) == 0:
        return "no_ebay_matches"

    if bid_price_gbp is None:
        return "no_live_bid"

    demand = snapshot.get("demand_label", "no_recent_sales")

    if profit_median is not None and profit_median > 0:
        if demand in ("high", "moderate"):
            return "looks_profitable_good_demand"
        if demand in ("low", "single_sale"):
            return "looks_profitable_low_demand"
        # price_source == "active_listings" with 0 sold — profitable on paper only
        return "looks_profitable_no_sold_data"

    if profit_best is not None and profit_best > 0:
        return "only_works_vs_best_case_ebay_price"

    return "avoid_at_current_bid"


# ---------------------------------------------------------------------------
# Main analysis
# ---------------------------------------------------------------------------

def analyse_profit(
    catalogue_rows: list[dict],
    ebay_rows: list[dict] | None = None,
    prefetch_workers: int = PREFETCH_WORKERS,
) -> list[dict]:
    """Build profit estimates from current bids and eBay sold/active market data."""
    del ebay_rows

    prefetch_all_listings(catalogue_rows, max_workers=prefetch_workers)

    analysed_rows: list[dict] = []
    total_rows = len(catalogue_rows)

    for index, row in enumerate(catalogue_rows, start=1):
        lot_title = row.get("lot_title", "")
        rrp_gbp = parse_float(row.get("rrp_gbp"))
        bid_price_gbp = parse_float(row.get("bid_price_gbp"))
        total_commission_pct = parse_float(row.get("total_commission_pct")) or 0.0
        vat_on_hammer = row.get("vat_on_hammer", "").strip().lower() != "no"
        cost_mult = cost_multiplier_incl_vat(total_commission_pct, vat_on_hammer)

        snapshot = build_snapshot_for_title(lot_title)
        query = snapshot.get("query", "")

        # Total i-bidder acquisition cost (bid + commission + VAT)
        ibidder_cost_gbp: float | None = None
        if bid_price_gbp is not None:
            ibidder_cost_gbp = bid_price_gbp * cost_mult

        ebay_best_price = snapshot.get("best_price_gbp")
        ebay_median_price = snapshot.get("median_price_gbp")

        # eBay net revenue after platform fees (before subtracting shipping)
        net_best = net_ebay_revenue(ebay_best_price) if ebay_best_price is not None else None
        net_median = net_ebay_revenue(ebay_median_price) if ebay_median_price is not None else None

        # Profit = net eBay revenue − i-bidder total cost − outbound shipping
        profit_best: float | None = None
        profit_median: float | None = None
        if ibidder_cost_gbp is not None and net_best is not None:
            profit_best = net_best - ibidder_cost_gbp - DEFAULT_SHIPPING_COST_GBP
        if ibidder_cost_gbp is not None and net_median is not None:
            profit_median = net_median - ibidder_cost_gbp - DEFAULT_SHIPPING_COST_GBP

        # Max bid at which the item is still profitable at best-case eBay price
        max_bid_gbp: float | None = None
        if net_best is not None:
            max_bid_gbp = (net_best - DEFAULT_SHIPPING_COST_GBP) / cost_mult

        recovery_40_gbp = rrp_gbp * DEFAULT_RECOVERY_RATES[0] if rrp_gbp is not None else None
        recovery_60_gbp = rrp_gbp * DEFAULT_RECOVERY_RATES[1] if rrp_gbp is not None else None

        action = _action_label(snapshot, bid_price_gbp, profit_median, profit_best)

        analysed_rows.append(
            {
                **row,
                "ebay_search_query": query,
                "ebay_result_count": str(snapshot.get("result_count") or 0),
                "ebay_filtered_result_count": str(snapshot.get("filtered_result_count") or 0),
                "ebay_trusted_result_count": str(snapshot.get("trusted_result_count") or 0),
                "ebay_best_price_gbp": format_money(ebay_best_price),
                "ebay_median_price_gbp": format_money(ebay_median_price),
                "sold_count_90d": str(snapshot.get("sold_count_90d") or 0),
                "demand_label": snapshot.get("demand_label", "no_recent_sales"),
                "price_source": snapshot.get("price_source", "none"),
                "ebay_sample_titles": " | ".join(snapshot.get("sample_titles", [])),
                "ebay_sample_urls": " | ".join(u for u in snapshot.get("sample_urls", []) if u),
                "ebay_match_confidence": snapshot.get("match_confidence", "none"),
                "ebay_match_score": str(snapshot.get("top_match_confidence") or ""),
                "ebay_match_notes": snapshot.get("match_notes", ""),
                "ibidder_total_cost_gbp": format_money(ibidder_cost_gbp),
                "estimated_profit_vs_ebay_best_gbp": format_money(profit_best),
                "estimated_profit_vs_ebay_median_gbp": format_money(profit_median),
                "max_profitable_bid_gbp": format_money(max_bid_gbp),
                "rrp_recovery_40pct_gbp": format_money(recovery_40_gbp),
                "rrp_recovery_60pct_gbp": format_money(recovery_60_gbp),
                "analysis_label": action,
            }
        )

        if index % 25 == 0 or index == total_rows:
            logger.info("Analysed %d/%d lots", index, total_rows)

    return analysed_rows


# ---------------------------------------------------------------------------
# Output + entry point
# ---------------------------------------------------------------------------

def write_analysis_rows(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return

    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Input catalogue CSV path")
    parser.add_argument("--output", required=True, type=Path, help="Output analysis CSV path")
    parser.add_argument("--limit", type=int, default=None, help="Maximum lots to analyse (default: all)")
    parser.add_argument(
        "--workers", type=int, default=PREFETCH_WORKERS,
        help=f"Parallel workers for eBay API pre-fetch (default: {PREFETCH_WORKERS})",
    )
    return parser


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args()
    catalogue_rows = limit_catalogue_rows(load_catalogue_rows(args.input), args.limit)
    analysis_rows = analyse_profit(catalogue_rows, prefetch_workers=args.workers)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_analysis_rows(args.output, analysis_rows)
    logger.info("Wrote %d rows to %s", len(analysis_rows), args.output)


if __name__ == "__main__":
    main()
