"""Main entry point for the IEA i-bidder/eBay analyser."""

import argparse
import logging
from pathlib import Path
import subprocess
import sys

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
SCRAPER = ROOT / "src" / "scraper" / "ibidder_catalogue_scraper.py"
PROFIT_ENGINE = ROOT / "src" / "analysis" / "profit_engine.py"

PAGES_DIR = ROOT / "data" / "input" / "pages"
INPUT_CSV = ROOT / "data" / "input" / "ibidder_catalogue.csv"
OUTPUT_CSV = ROOT / "data" / "output" / "analysis_results.csv"


def run_script(script: Path, extra_args: list[str] | None = None) -> None:
    if not script.exists():
        raise FileNotFoundError(f"Missing script: {script}")
    subprocess.run(
        [sys.executable, str(script)] + (extra_args or []),
        cwd=ROOT,
        check=True,
    )


def ensure_dirs() -> None:
    PAGES_DIR.mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "output").mkdir(parents=True, exist_ok=True)
    (ROOT / "secrets").mkdir(parents=True, exist_ok=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Maximum lots to analyse (default: all)",
    )
    parser.add_argument(
        "--workers", type=int, default=12,
        help="Parallel workers for eBay API pre-fetch (default: 12)",
    )
    parser.add_argument(
        "--pages", type=Path, default=PAGES_DIR,
        help="Folder of saved i-bidder pages (default: data/input/pages)",
    )
    parser.add_argument(
        "--skip-scrape", action="store_true",
        help="Skip parsing saved pages and use existing data/input/ibidder_catalogue.csv",
    )
    return parser


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args()
    ensure_dirs()

    if not args.skip_scrape:
        logger.info("Step 1: reading saved i-bidder pages...")
        run_script(SCRAPER, ["--pages", str(args.pages.resolve()), "--output", str(INPUT_CSV)])
    else:
        logger.info("Skipping saved pages; using existing %s", INPUT_CSV)

    engine_args = [
        "--input", str(INPUT_CSV),
        "--output", str(OUTPUT_CSV),
        "--workers", str(args.workers),
    ]
    if args.limit is not None:
        engine_args += ["--limit", str(args.limit)]

    logger.info("Step 2: running eBay profitability analyser...")
    run_script(PROFIT_ENGINE, engine_args)
    logger.info("Done. Output written to: %s", OUTPUT_CSV)


if __name__ == "__main__":
    main()
