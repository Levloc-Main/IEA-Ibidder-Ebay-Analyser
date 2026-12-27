# IEA-IBIDDER-EBAY-ANALYSER

Scaffold for scraping i-bidder catalogue data, querying eBay APIs, and analysing potential resale profit.

## eBay setup

Create a repo-root `.env` file from `.env.example` and set:

- `EBAY_CLIENT_ID`
- `EBAY_CLIENT_SECRET`
- `EBAY_RUNAME`

The `.env` file is gitignored and is used by the local eBay auth scripts.

## Getting catalogue data

i-bidder shows a human-verification check to automated browsers, so the scraper reads pages you save yourself.

1. In your browser, open one catalogue and save every page of it (Ctrl+S) into `data/input/pages/`.
2. Save that catalogue's terms-and-conditions page there too (it holds the fee percentages).
3. Run `python3 src/main.py`, or `python3 src/main.py --pages <folder>` to read from elsewhere.

Remove the old pages before starting a different catalogue.

`bid_price_gbp` is the minimum bid shown, falling back to the current bid and then the opening price; `bid_type` records which. Prices are as of when you saved the page.

The analyser adds VAT to the hammer price as well as the fees. A lot whose card says "NO VAT" gets `vat_on_hammer` = `no` and VAT on the fees only. Check the lot page before bidding.

## Structure

- `src/scraper/ibidder_catalogue_scraper.py`: i-bidder parses saved catalogue pages into CSV.
- `src/ebay/app_auth.py`: app-level eBay authentication helpers.
- `src/ebay/user_auth.py`: user token handling helpers.
- `src/ebay/browse_api.py`: eBay Browse API client wrapper.
- `src/analysis/profit_engine.py`: profit analysis logic.
- `src/main.py`: top-level orchestration script.
- `data/input/ibidder_catalogue.csv`: input catalogue data.
- `data/output/analysis_results.csv`: output analysis results.
- `secrets/`: local secret material, excluded from git.
