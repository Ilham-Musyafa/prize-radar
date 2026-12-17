"""
Prize Radar — Full Pipeline Runner (update_all.py)
Runs the complete sequence:
  1. Jalur A: fetch_web.py -> raw_web.json
  2. Jalur B: fetch_x.py -> raw_x.json
  3. Process & Enrich: process_data.py -> enrich_details.py (cached) -> data.json, data.js, history.json, details_cache.json

Usage:
  python update_all.py              # Full Web + X + Process + Enrich
  python update_all.py --skip-x     # Web + Process + Enrich only
  python update_all.py --only-enrich # Re-run Process + Enrich without scraping
  python update_all.py --x-login    # Sign in to X first, then run all
"""

from __future__ import annotations

import argparse
import subprocess
from datetime import datetime, timezone

import fetch_search
import fetch_web
import fetch_x
import process_data


def publish_to_github() -> None:
    """Commit and push updated dashboard data files to GitHub Pages."""
    files = ["data.json", "data.js", "history.json", "details_cache.json", "index.html"]
    subprocess.run(["git", "add", *files], check=False)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        print("[Publish] Tidak ada perubahan data untuk di-push.")
        return
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    subprocess.run(["git", "commit", "-m", f"Update Prize Radar data ({stamp})"], check=True)
    subprocess.run(["git", "push", "origin", "main"], check=True)
    print("[Publish] Berhasil push ke GitHub Pages!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prize Radar — Full pipeline runner")
    parser.add_argument("--skip-web", action="store_true", help="Skip Jalur A (Web scraper)")
    parser.add_argument("--skip-search", action="store_true", help="Skip Jalur C (Google News RSS + Web Search)")
    parser.add_argument("--skip-x", action="store_true", help="Skip Jalur B (X scraper)")
    parser.add_argument("--only-enrich", action="store_true", help="Skip both scrapers; only run process + cached enrich")
    parser.add_argument("--x-login", action="store_true", help="Open Chrome to log in to X before scraping")
    parser.add_argument("--cdp", type=str, default=None, help="Chrome DevTools CDP URL for Jalur B")
    parser.add_argument("--headless-x", action="store_true", help="Run X scraper headless")
    parser.add_argument("--publish", action="store_true", help="Commit & push updated data to GitHub Pages")
    args = parser.parse_args()

    if args.x_login:
        fetch_x.do_login()

    if not args.only_enrich:
        if not args.skip_web:
            fetch_web.run_all()
        if not args.skip_search:
            fetch_search.run_all()
        if not args.skip_x:
            fetch_x.run_scrape(cdp_url=args.cdp, headless=args.headless_x)

    # process_data.process() automatically calls enrich_details.enrich_all() with details_cache.json
    process_data.process()

    if args.publish:
        publish_to_github()


if __name__ == "__main__":
    main()
