"""
Prize Radar — All-in-One Runner (run_radar.py)
Runs Jalur A (fetch_web.py) -> Jalur B (fetch_x.py) -> Process (process_data.py).

Usage:
  python run_radar.py              # Run Web + X + Process
  python run_radar.py --skip-x     # Run Web + Process only
  python run_radar.py --x-login    # Open Chrome to sign in to X first
  python run_radar.py --cdp http://127.0.0.1:9222
"""

from __future__ import annotations

import argparse

import fetch_web
import fetch_x
import process_data


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full Prize Radar pipeline")
    parser.add_argument("--skip-web", action="store_true", help="Skip Jalur A (Web scraper)")
    parser.add_argument("--skip-x", action="store_true", help="Skip Jalur B (X scraper)")
    parser.add_argument("--x-login", action="store_true", help="Open Chrome to log in to X before scraping")
    parser.add_argument("--cdp", type=str, default=None, help="Chrome DevTools CDP URL for Jalur B")
    parser.add_argument("--headless-x", action="store_true", help="Run X scraper headless")
    args = parser.parse_args()

    if args.x_login:
        fetch_x.do_login()

    if not args.skip_web:
        fetch_web.run_all()

    if not args.skip_x:
        fetch_x.run_scrape(cdp_url=args.cdp, headless=args.headless_x)

    process_data.process()


if __name__ == "__main__":
    main()
