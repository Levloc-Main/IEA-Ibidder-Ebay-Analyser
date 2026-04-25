"""Main entry point for the IEA i-bidder/eBay analyser."""

import argparse
import logging
from pathlib import Path
import shutil
import subprocess
import sys

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
SCRAPER = ROOT / "src" / "scraper" / "ibidder_catalogue_scraper.py"
PROFIT_ENGINE = ROOT / "src" / "analysis" / "profit_engine.py"

RAW_CSV = ROOT / "ibidder_catalogue.csv"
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
    (ROOT / "data" / "input").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "output").mkdir(parents=True, exist_ok=True)
    (ROOT / "secrets").mkdir(parents=True, exist_ok=True)


def move_scraper_output() -> None:
    if not RAW_CSV.exists():
        raise FileNotFoundError(
            "Expected scraper output not found: ibidder_catalogue.csv"
        )
    shutil.move(str(RAW_CSV), str(INPUT_CSV))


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
        "--skip-scrape", action="store_true",
        help="Skip scraping and use existing data/input/ibidder_catalogue.csv",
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
        logger.info("Step 1: scraping i-bidder catalogue...")
        run_script(SCRAPER)
        logger.info("Step 2: moving catalogue CSV into data/input...")
        move_scraper_output()
    else:
        logger.info("Skipping scrape; using existing %s", INPUT_CSV)

    engine_args = [
        "--input", str(INPUT_CSV),
        "--output", str(OUTPUT_CSV),
        "--workers", str(args.workers),
    ]
    if args.limit is not None:
        engine_args += ["--limit", str(args.limit)]

    logger.info("Step 3: running eBay profitability analyser...")
    run_script(PROFIT_ENGINE, engine_args)
    logger.info("Done. Output written to: %s", OUTPUT_CSV)


if __name__ == "__main__":
    main()
