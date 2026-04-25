# IEA-IBIDDER-EBAY-ANALYSER

Scaffold for scraping i-bidder catalogue data, querying eBay APIs, and analysing potential resale profit.

## eBay setup

Create a repo-root `.env` file from `.env.example` and set:

- `EBAY_CLIENT_ID`
- `EBAY_CLIENT_SECRET`
- `EBAY_RUNAME`

The `.env` file is gitignored and is used by the local eBay auth scripts.

## Structure

- `src/scraper/ibidder_catalogue_scraper.py`: i-bidder catalogue scraping entry point.
- `src/ebay/app_auth.py`: app-level eBay authentication helpers.
- `src/ebay/user_auth.py`: user token handling helpers.
- `src/ebay/browse_api.py`: eBay Browse API client wrapper.
- `src/analysis/profit_engine.py`: profit analysis logic.
- `src/main.py`: top-level orchestration script.
- `data/input/ibidder_catalogue.csv`: input catalogue data.
- `data/output/analysis_results.csv`: output analysis results.
- `secrets/`: local secret material, excluded from git.
