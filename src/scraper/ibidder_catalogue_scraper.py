"""
Turn saved i-bidder catalogue pages into a CSV.

i-bidder shows a human-verification check to automated browsers, so save the
pages from your own browser (Ctrl+S) into data/input/pages/:
  - every page of ONE catalogue
  - that catalogue's terms-and-conditions page (for the fee percentages)

Pages are parsed offline: scripts are disabled and network requests blocked.

Setup (once):
    pip install playwright
    playwright install chromium
"""

import argparse
import csv
import logging
import re
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
PAGES_DIR = ROOT / "data" / "input" / "pages"
OUTPUT_CSV = ROOT / "data" / "input" / "ibidder_catalogue.csv"
BASE_URL = "https://www.i-bidder.com"

# Runs inside the parsed page and returns the raw text of each lot card.
EXTRACT_CARDS_JS = """
cards => cards.map(card => {
    const text = selector => {
        const el = card.querySelector(selector);
        return el ? el.textContent : "";
    };
    const link = card.querySelector(".lot-link");
    return {
        all_text: card.textContent,
        lot_number: text(".lot-number"),
        title: text(".lot-title"),
        href: link ? link.getAttribute("href") : "",
        location: text(".lotlocation"),
        opening: text("[id^='openingPrice-']"),
        opening_currency: text("[id^='openingPriceCurrency-']"),
        current: text("[id^='price-']"),
        current_currency: text("[id^='currency-']"),
        min_bid: text("[id^='minBidPrice-']"),
    };
})
"""


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def parse_price(text: str, currency: str = "GBP"):
    """Parse '14' or '1,234.56'. Returns None if empty or not in GBP."""
    value = clean_text(text).replace(",", "").lstrip("£")
    if clean_text(currency) not in ("GBP", "") or not re.fullmatch(r"\d+(\.\d+)?", value):
        return None
    return float(value)


def parse_fees(text: str) -> dict:
    """Extract ex-VAT fee percentages from terms-and-conditions text."""
    def find(pattern: str):
        m = re.search(pattern, text, re.I)
        return float(m.group(1)) if m else None

    premium = find(r"(\d+(?:\.\d+)?)\s*%\s*\+\s*VAT\s+Buyer Premium")
    surcharge = find(r"(\d+(?:\.\d+)?)\s*%\s*\+\s*VAT\s+(?:Ibidder\s+)?Auction Surcharge")
    total = find(r"Total-?\s*(\d+(?:\.\d+)?)\s*%\s*\+\s*VAT")
    if total is None and premium is not None and surcharge is not None:
        total = premium + surcharge
    return {
        "buyer_premium_pct": premium,
        "surcharge_pct": surcharge,
        "total_commission_pct": total,
    }


def lot_row(card: dict) -> dict:
    title_raw = clean_text(card["title"])
    m_rrp = re.match(r"RRP\s+£([\d,]+(?:\.\d{1,2})?)\s+(.*)", title_raw)

    opening = parse_price(card["opening"], card["opening_currency"])
    current = parse_price(card["current"], card["current_currency"])
    # The minimum-bid figure carries no currency of its own.
    currency = clean_text(card["opening_currency"] or card["current_currency"])
    min_bid = parse_price(card["min_bid"], currency)

    # What you would have to bid now, in order of preference.
    bid_type, bid_price = next(
        (
            (label, price)
            for label, price in (
                ("Min bid", min_bid),
                ("Current bid", current),
                ("Opening price", opening),
            )
            if price is not None
        ),
        (None, None),
    )

    number = clean_text(card["lot_number"])
    return {
        "lot_number": int(number) if number.isdigit() else 0,
        "lot_title": m_rrp.group(2) if m_rrp else title_raw,
        "rrp_gbp": float(m_rrp.group(1).replace(",", "")) if m_rrp else None,
        "bid_type": bid_type,
        "bid_price_gbp": bid_price,
        "vat_on_hammer": "no" if re.search(r"\bNO\s*VAT\b", card["all_text"], re.I) else "yes",
        "opening_price_gbp": opening,
        "current_bid_gbp": current,
        "min_bid_gbp": min_bid,
        "location": re.sub(r"^Location:\s*", "", clean_text(card["location"]), flags=re.I),
        "lot_url": urljoin(BASE_URL, card["href"]) if card["href"] else "",
    }


def parse_pages(files: list) -> tuple:
    """Return (lot rows, fees) from saved catalogue and terms pages."""
    lots: dict = {}
    fees = None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(java_script_enabled=False)
        page.route("**/*", lambda route: route.abort())

        for path in files:
            page.set_content(
                path.read_text(encoding="utf-8", errors="replace"),
                wait_until="domcontentloaded",
            )
            cards = page.locator(".lot-single").evaluate_all(EXTRACT_CARDS_JS)
            if not cards:
                found = parse_fees(page.locator("body").inner_text())
                if found["total_commission_pct"] is None:
                    logger.warning("%s: no lots or fees found — skipped", path.name)
                elif fees and fees != found:
                    raise ValueError(f"{path.name}: fees differ from another terms page")
                else:
                    fees = found
                    logger.info("%s: fees %s", path.name, fees)
                continue

            auction_title = re.sub(r"\s*[|-]\s*i-?bidder(\.com)?\s*$", "", clean_text(page.title()), flags=re.I)
            logger.info("%s: %d lots", path.name, len(cards))
            for card in cards:
                row = lot_row(card)
                if not row["lot_url"]:
                    logger.warning("%s: lot %s has no link — skipped", path.name, row["lot_number"])
                    continue
                auction_url = row["lot_url"].rsplit("/", 1)[0]
                lots[row["lot_url"]] = {"auction_url": auction_url, "auction_title": auction_title, **row}

        browser.close()

    return sorted(lots.values(), key=lambda r: r["lot_number"]), fees


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pages", type=Path, default=PAGES_DIR, help="Folder of saved .html pages")
    parser.add_argument("--output", type=Path, default=OUTPUT_CSV, help="Catalogue CSV to write")
    parser.add_argument(
        "--commission-pct", type=float, default=None,
        help="Total commission ex VAT, if you have no saved terms page",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    files = sorted(f for f in args.pages.glob("*") if f.suffix.lower() in (".html", ".htm"))
    if not files:
        logger.error("No saved .html pages in %s", args.pages)
        return 1

    rows, fees = parse_pages(files)
    if not rows:
        logger.error("No lots found in %s", args.pages)
        return 1

    auctions = sorted({r["auction_url"] for r in rows})
    if len(auctions) > 1:
        logger.error("Pages from more than one catalogue: %s", ", ".join(auctions))
        return 1

    if args.commission_pct is not None:
        fees = {"buyer_premium_pct": None, "surcharge_pct": None, "total_commission_pct": args.commission_pct}
    if not fees:
        # Without fees the analyser would assume 0% and overstate every profit.
        logger.error("No fees found. Save the terms-and-conditions page too, or pass --commission-pct.")
        return 1

    numbers = {r["lot_number"] for r in rows if r["lot_number"]}
    if numbers:
        gaps = max(numbers) - len(numbers)
        if gaps:
            logger.warning("%d lot numbers missing up to lot %d — is a page not saved?", gaps, max(numbers))
    unpriced = sum(r["bid_price_gbp"] is None for r in rows)
    if unpriced:
        logger.warning("%d of %d lots have no price", unpriced, len(rows))

    rows = [{**r, **fees} for r in rows]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    logger.info("Wrote %d rows to %s", len(rows), args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
