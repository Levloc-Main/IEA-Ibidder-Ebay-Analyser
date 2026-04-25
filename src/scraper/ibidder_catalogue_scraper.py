"""
Scrape an i-bidder auction catalogue to CSV using Playwright.

Setup (once):
    pip install playwright playwright-stealth
    playwright install chromium
"""

import csv
import logging
import re
import time
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
from playwright_stealth import Stealth

logger = logging.getLogger(__name__)

CATALOGUE_URL = "https://www.i-bidder.com/en-gb/auction-catalogues/internationalauctions/catalogue-id-intern1-11606"
TC_URL = CATALOGUE_URL + "/terms-and-conditions"
BASE_URL = "https://www.i-bidder.com"
OUTPUT_CSV = "ibidder_catalogue.csv"

NAV_TIMEOUT_MS = 30_000
PAGE_RETRY_ATTEMPTS = 3
PAGE_RETRY_DELAY_S = 3


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def parse_price(text: str):
    """Parse a price string like '6 GBP', '£78.38', '1,234.56 GBP'."""
    if not text:
        return None
    m = re.search(r"([0-9,]+(?:\.[0-9]{1,2})?)", text.replace(",", ""))
    return float(m.group(1)) if m else None


def _goto_with_retry(page, url: str, wait_until: str = "domcontentloaded") -> bool:
    """Navigate to url, retrying up to PAGE_RETRY_ATTEMPTS times on timeout."""
    for attempt in range(1, PAGE_RETRY_ATTEMPTS + 1):
        try:
            page.goto(url, wait_until=wait_until, timeout=NAV_TIMEOUT_MS)
            return True
        except PlaywrightTimeoutError:
            logger.warning("Timeout navigating to %s (attempt %d/%d)", url, attempt, PAGE_RETRY_ATTEMPTS)
            if attempt < PAGE_RETRY_ATTEMPTS:
                time.sleep(PAGE_RETRY_DELAY_S)
    return False


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    rows = []

    with Stealth().use_sync(sync_playwright()) as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        # Fetch T&Cs to extract fee structure
        logger.info("Fetching T&Cs: %s", TC_URL)
        if not _goto_with_retry(page, TC_URL):
            logger.error("Could not load T&Cs page after %d attempts", PAGE_RETRY_ATTEMPTS)
            browser.close()
            return

        # Wait for body text to be populated before reading
        page.wait_for_selector("body", timeout=NAV_TIMEOUT_MS)
        tc_text = page.locator("body").inner_text()

        buyer_premium_pct = None
        surcharge_pct = None
        total_commission_pct = None

        m_bp = re.search(r"(\d+(?:\.\d+)?)\s*%\s*\+\s*VAT\s+Buyer Premium", tc_text, re.I)
        if m_bp:
            buyer_premium_pct = float(m_bp.group(1))

        m_sc = re.search(r"(\d+(?:\.\d+)?)\s*%\s*\+\s*VAT\s+(?:Ibidder\s+)?Auction Surcharge", tc_text, re.I)
        if m_sc:
            surcharge_pct = float(m_sc.group(1))

        m_tot = re.search(r"Total-?\s*(\d+(?:\.\d+)?)\s*%\s*\+\s*VAT", tc_text, re.I)
        if m_tot:
            total_commission_pct = float(m_tot.group(1))

        logger.info(
            "Fees — buyer premium: %s%%, surcharge: %s%%, total: %s%%",
            buyer_premium_pct, surcharge_pct, total_commission_pct,
        )

        # Scrape catalogue pages
        logger.info("Loading catalogue: %s", CATALOGUE_URL)
        if not _goto_with_retry(page, CATALOGUE_URL):
            logger.error("Could not load catalogue page after %d attempts", PAGE_RETRY_ATTEMPTS)
            browser.close()
            return

        # Wait for at least one lot card before proceeding
        try:
            page.wait_for_selector(".lot-single", timeout=NAV_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            logger.error("No .lot-single elements found on catalogue page")
            browser.close()
            return

        auction_title = clean_text(page.locator("h1, h2").first.inner_text())

        page_num = 1
        while True:
            cards = page.locator(".lot-single")
            count = cards.count()
            logger.info("Page %d: %d lots", page_num, count)

            for i in range(count):
                card = cards.nth(i)

                lot_number_el = card.locator(".lot-number")
                lot_number = int(clean_text(lot_number_el.inner_text())) if lot_number_el.count() else 0

                lot_title_raw = (
                    clean_text(card.locator(".lot-title").inner_text())
                    if card.locator(".lot-title").count() else ""
                )
                m_rrp = re.match(r"RRP\s+£([\d,]+(?:\.\d{1,2})?)\s+(.*)", lot_title_raw)
                rrp_gbp = float(m_rrp.group(1).replace(",", "")) if m_rrp else None
                title = m_rrp.group(2) if m_rrp else lot_title_raw

                lot_link_el = card.locator(".lot-link")
                href = lot_link_el.first.get_attribute("href") if lot_link_el.count() else ""
                lot_url = urljoin(BASE_URL, href) if href else ""

                lot_details_raw = (
                    clean_text(card.locator(".lot-details").inner_text())
                    if card.locator(".lot-details").count() else ""
                )
                m_bid = re.search(
                    r"(Current bid|Opening bid)\s+([\d,]+(?:\.\d{1,2})?)\s*GBP",
                    lot_details_raw, re.I,
                )
                bid_type = clean_text(m_bid.group(1)) if m_bid else None
                bid_price_gbp = float(m_bid.group(2).replace(",", "")) if m_bid else None

                location_raw = (
                    clean_text(card.locator(".lotlocation").inner_text())
                    if card.locator(".lotlocation").count() else ""
                )
                location = re.sub(r"^Location:\s*", "", location_raw, flags=re.I)

                rows.append({
                    "auction_url": CATALOGUE_URL,
                    "auction_title": auction_title,
                    "buyer_premium_pct": buyer_premium_pct,
                    "surcharge_pct": surcharge_pct,
                    "total_commission_pct": total_commission_pct,
                    "lot_number": lot_number,
                    "lot_title": title,
                    "rrp_gbp": rrp_gbp,
                    "bid_type": bid_type,
                    "bid_price_gbp": bid_price_gbp,
                    "location": location,
                    "lot_url": lot_url,
                })

            next_btn = page.locator("a[rel='next']")
            if next_btn.count() == 0 or not next_btn.first.is_enabled():
                break

            next_btn.first.click()
            try:
                page.wait_for_selector(".lot-single", timeout=NAV_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                logger.warning("Timed out waiting for lots on page %d — stopping pagination", page_num + 1)
                break
            page_num += 1

        browser.close()

    if not rows:
        logger.warning("No rows found.")
        return

    rows = sorted({r["lot_number"]: r for r in rows}.values(), key=lambda r: r["lot_number"])

    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    logger.info("Wrote %d rows to %s", len(rows), OUTPUT_CSV)


if __name__ == "__main__":
    main()
