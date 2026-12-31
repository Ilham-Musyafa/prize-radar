"""
Jalur B — Prize Radar X Scraper via Chrome DevTools / Playwright (fetch_x.py)
Opens 3 targeted X Latest searches directly (no X List):
  1. Query Akun Utama
  2. Query AI Build & Video Contest
  3. Query Crypto

Scrolls slowly with random 2-4s delays to avoid rate limits, extracts 25-30 latest tweets
from the DOM, and saves raw results to raw_x.json.

Usage:
  1. First time login (saves session in .chrome-profile/):
       python fetch_x.py --login
  2. Normal scrape:
       python fetch_x.py
  3. Attach to an already-running Chrome with DevTools (--remote-debugging-port=9222):
       python fetch_x.py --cdp http://127.0.0.1:9222
"""

from __future__ import annotations

import argparse
import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from playwright.sync_api import BrowserContext, Page, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
RAW_X_PATH = BASE_DIR / "raw_x.json"
PROFILE_DIR = BASE_DIR / ".chrome-profile"

X_QUERIES = [
    {
        "name": "akun_utama_1a",
        "label": "Query Akun Utama 1A (Core)",
        "default_category": "",
        "query": (
            "(from:HackListHQ OR from:devpost OR from:lablabai OR from:dorahacks "
            "OR from:SuperteamEarn OR from:higgsfield_ai OR from:elevenlabsio "
            "OR from:runwayml OR from:Kling_ai OR from:colosseum) -filter:replies"
        ),
    },
    {
        "name": "akun_utama_1b",
        "label": "Query Akun Utama 1B (AI Video, Creative, Kaggle, Microsoft & Web3)",
        "default_category": "",
        "query": (
            "(from:CuriousRefuge OR from:LumaLabsAI OR from:Hailuo_AI OR from:pika_labs "
            "OR from:SandbaseAI OR from:flova_ai OR from:Picsart OR from:PixVerse_ "
            "OR from:MeshyAI OR from:Krea_AI OR from:OpenArt_AI OR from:MSFTReactor "
            "OR from:encodeclub OR from:akindo_io OR from:taikainetwork OR from:devfolio "
            "OR from:kaggle OR from:ETHGlobal) -filter:replies"
        ),
    },
    {
        "name": "ai_video",
        "label": "Query AI Build, Image & Video Contest",
        "default_category": "AI Build",
        "query": (
            '("AI hackathon" OR "video contest" OR "AI film contest" OR "buildathon" OR "video challenge" OR "image challenge") '
            '("$" OR "prize pool" OR "prizes" OR "in rewards") -filter:replies lang:en'
        ),
    },
    {
        "name": "crypto",
        "label": "Query Crypto",
        "default_category": "Crypto",
        "query": (
            '(hackathon OR bounty OR buildathon) (Solana OR USDC OR Web3 OR ETH) '
            '("$" OR "prize pool") -filter:replies lang:en'
        ),
    },
    {
        "name": "luma_global",
        "label": "Query Luma, Devfolio & Hackathon AI/Global",
        "default_category": "AI Build",
        "query": (
            '("lu.ma" OR "luma.com" OR "devfolio.co" OR "devpost.com" OR "dorahacks.io") (hackathon OR "buildathon" OR "ai contest") '
            '("$" OR "prize") -filter:replies lang:en'
        ),
    },
    {
        "name": "grants",
        "label": "Query Grants (AI, Dev, Web3 & Indie)",
        "default_category": "Grants",
        "query": (
            '("developer grant" OR "AI grant" OR "builder grant" OR "microgrant" OR "grant program" OR "indie game grant" OR from:questbookapp OR from:gitcoin) '
            '("$" OR "USDC" OR "funding") (apply OR open OR applications OR grant) -filter:replies lang:en'
        ),
    },
    {
        "name": "gamedev",
        "label": "Query Game Dev Contests & Jams",
        "default_category": "Game Dev",
        "query": (
            '("game jam" OR "game dev contest" OR "indie game contest" OR "gamedev challenge" OR "itch.io/jam") '
            '("$" OR "prize pool" OR "cash prize") -filter:replies lang:en'
        ),
    },
    {
        "name": "dev_bounties",
        "label": "Query Open Source Dev Bounties",
        "default_category": "Dev Bounties",
        "query": (
            '("algora.io" OR "opire.dev" OR "onlydust" OR from:OnlyDust_com OR "open source bounty" OR "github bounty" OR "PR bounty") '
            '("$" OR "USD" OR "USDC") -filter:replies lang:en'
        ),
    },
    {
        "name": "security",
        "label": "Query AI Red Teaming & Security Audits",
        "default_category": "Security",
        "query": (
            '("AI red teaming" OR "audit competition" OR "audit contest" OR "attackathon" OR "jailbreak challenge" OR from:code4rena OR from:sherlockdefi OR from:cantinaxyz OR from:immunefi OR from:CodeHawks OR from:HackenProof) '
            '("$" OR "USDC" OR "prize pool") -filter:replies lang:en'
        ),
    },
    {
        "name": "writing",
        "label": "Query Technical Writing & Forecasting Contests",
        "default_category": "Writing",
        "query": (
            '("writing contest" OR "blogging contest" OR "DEV challenge" OR "Hashnode" OR "HackerNoon" OR "Metaculus" OR from:hackernoon OR from:metaculus) '
            '("$" OR "prize pool" OR "cash prize") -filter:replies lang:en'
        ),
    },
    {
        "name": "ai_build_radar",
        "label": "Query AI Build Platforms & Agent Hackathons",
        "default_category": "AI Build",
        "query": (
            '(from:lablabai OR from:hacknation_ai OR from:hacksterio OR from:zindi_africa OR from:DrivenDataOrg OR from:mlcontests OR from:replicate OR from:mistralai) '
            '(hackathon OR challenge OR competition OR bounty OR "$") -filter:replies lang:en'
        ),
    },
    {
        "name": "free_training",
        "label": "Query Free Global Developer Training, Cert Vouchers & Cloud Credits",
        "default_category": "Free Training",
        "query": (
            '(from:AMDDevCentral OR from:awscloud OR from:googlecloud OR from:MicrosoftLearn OR from:NVIDIAAIDev OR from:huggingface OR from:Oracle) '
            '("free certification" OR "free voucher" OR "free course" OR "cloud skills challenge" OR "free credits" OR "free training") -filter:replies lang:en'
        ),
    },
]

EXTRACT_TWEETS_JS = """() => {
    const decodeSnowflake = (statusUrl) => {
        const m = statusUrl.match(/\\/status\\/(\\d+)/);
        if (!m) return null;
        try {
            const ms = Number((BigInt(m[1]) >> 22n) + 1288834974657n);
            return new Date(ms).toISOString();
        } catch (_) { return null; }
    };

    let articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
    if (articles.length === 0) {
        articles = Array.from(document.querySelectorAll('main li article, main article'));
    }
    const out = [];
    for (const art of articles) {
        const textEl = art.querySelector('[data-testid="tweetText"]');
        const text = textEl ? textEl.innerText.trim() : (art.innerText || '').trim();
        const timeEl = art.querySelector('time');
        const statusLink = (timeEl && timeEl.closest('a')) || art.querySelector('a[href*="/status/"]');
        const tweet_url = statusLink ? statusLink.href.split('?')[0] : '';
        const posted_at = (timeEl && timeEl.getAttribute('datetime')) || (tweet_url ? decodeSnowflake(tweet_url) : null);

        let username = '';
        if (tweet_url) {
            const m = tweet_url.match(/x\\.com\\/([^\\/]+)\\/status\\//i);
            if (m) username = '@' + m[1];
        }
        if (!username) {
            const userEl = art.querySelector('[data-testid="User-Name"]');
            if (userEl) {
                const handleMatch = userEl.innerText.match(/@[A-Za-z0-9_]+/);
                if (handleMatch) username = handleMatch[0];
            }
        }

        // Collect external links (excluding x.com / twitter.com internal links)
        const external_links = [];
        const links = Array.from(art.querySelectorAll('a[href]'));
        for (const a of links) {
            const href = a.href || '';
            const titleAttr = (a.getAttribute('title') || '').trim();
            const label = (a.innerText || '').trim();
            if (!href) continue;
            const isInternal = /^https?:\\/\\/(x\\.com|twitter\\.com)\\//i.test(href);
            if (!isInternal) {
                let resolved = titleAttr.startsWith('http') ? titleAttr : href;
                if (resolved.includes('t.co/') && label && /^[a-z0-9.-]+\\.[a-z]{2,}/i.test(label.replace(/^https?:\\/\\//i, ''))) {
                    const clean = label.replace(/…$/, '');
                    if (!clean.includes(' ')) {
                        resolved = clean.startsWith('http') ? clean : 'https://' + clean;
                    }
                }
                if (!external_links.includes(resolved)) {
                    external_links.push(resolved);
                }
            }
        }

        if (tweet_url && (text || external_links.length)) {
            out.push({
                tweet_url,
                username,
                posted_at,
                text,
                external_links,
            });
        }
    }
    return out;
}"""


def build_search_url(query: str) -> str:
    return f"https://x.com/search?q={quote(query, safe='')}&src=typed_query&f=live"


def is_login_wall(page: Page) -> bool:
    url = page.url.lower()
    if any(k in url for k in ("/login", "/i/flow/login", "onboarding", "mode=login")):
        return True
    try:
        has_login_input = page.locator('input[autocomplete="username"]').count() > 0
        has_tweets = page.locator('article[data-testid="tweet"]').count() > 0
        if has_login_input and not has_tweets:
            return True
    except Exception:
        pass
    return False


def scrape_query(page: Page, q_cfg: dict[str, str], target_count: int = 40) -> list[dict[str, Any]]:
    url = build_search_url(q_cfg["query"])
    print(f"  [X] Opening {q_cfg['label']}...")
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    time.sleep(random.uniform(3.0, 4.5))

    if is_login_wall(page):
        raise RuntimeError(
            "X meminta login (session belum aktif). Jalankan: python fetch_x.py --login"
        )

    collected: dict[str, dict[str, Any]] = {}
    stagnant_rounds = 0

    for scroll_idx in range(18):
        batch = page.evaluate(EXTRACT_TWEETS_JS)
        before = len(collected)
        for tw in batch:
            turl = tw.get("tweet_url")
            if turl and turl not in collected:
                tw["query_name"] = q_cfg["name"]
                tw["query_label"] = q_cfg["label"]
                tw["default_category"] = q_cfg["default_category"]
                collected[turl] = tw

        print(f"      scroll #{scroll_idx + 1}: {len(collected)}/{target_count} tweets")
        if len(collected) >= target_count:
            break

        if len(collected) == before:
            stagnant_rounds += 1
            if stagnant_rounds >= 3:
                break
        else:
            stagnant_rounds = 0

        # Smooth human-like scroll + random 2-4s delay
        page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.85))")
        time.sleep(random.uniform(2.0, 4.0))

    return list(collected.values())[:target_count]


def do_login() -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    print("[X Login] Membuka Chrome dengan profil persisten (.chrome-profile)...")
    print("          Silakan login ke akun X Anda di jendela Chrome yang muncul.")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            channel="chrome",
            headless=False,
            viewport={"width": 1280, "height": 850},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://x.com/i/flow/login", wait_until="domcontentloaded")
        input("\n>>> Setelah berhasil login & beranda X terbuka, tekan ENTER di sini untuk menyimpan sesi... ")
        ctx.close()
    print("[X Login] Sesi tersimpan! Sekarang Anda bisa menjalankan: python fetch_x.py")


def run_scrape(cdp_url: str | None = None, headless: bool = False, target_per_query: int = 40) -> dict[str, Any]:
    all_tweets: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    auth_blocked = False

    print("[Jalur B] Starting Radar X Scraper...")
    with sync_playwright() as p:
        browser = None
        ctx: BrowserContext
        if cdp_url:
            print(f"  [X] Connecting to Chrome DevTools at {cdp_url}...")
            browser = p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        else:
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                channel="chrome",
                headless=headless,
                viewport={"width": 1280, "height": 900},
            )

        page = ctx.new_page()
        try:
            for q_cfg in X_QUERIES:
                try:
                    tweets = scrape_query(page, q_cfg, target_count=target_per_query)
                    all_tweets.extend(tweets)
                    summary[q_cfg["name"]] = {"count": len(tweets), "status": "ok"}
                    print(f"  [OK] {q_cfg['label']}: {len(tweets)} tweets")
                except RuntimeError as auth_err:
                    summary[q_cfg["name"]] = {"count": 0, "status": "auth_required"}
                    print(f"  [AUTH] {auth_err}")
                    auth_blocked = True
                    break
                except Exception as exc:
                    summary[q_cfg["name"]] = {"count": 0, "status": f"error: {exc}"}
                    print(f"  [ERR] {q_cfg['label']}: {exc}")
                # Pause between queries
                time.sleep(random.uniform(2.5, 4.0))
        finally:
            page.close()
            if browser:
                browser.close()
            else:
                ctx.close()

    # Deduplicate tweets across queries by tweet_url
    deduped: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for tw in all_tweets:
        u = tw.get("tweet_url", "")
        if u and u not in seen_urls:
            seen_urls.add(u)
            deduped.append(tw)

    output = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "auth_required": auth_blocked,
        "total_raw": len(deduped),
        "queries_summary": summary,
        "items": deduped,
    }
    RAW_X_PATH.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Jalur B] Saved {len(deduped)} raw tweets -> {RAW_X_PATH.name}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Prize Radar — Jalur B X Scraper")
    parser.add_argument("--login", action="store_true", help="Open Chrome to sign in to X and save persistent session")
    parser.add_argument("--cdp", type=str, default=None, help="Connect to existing Chrome DevTools URL (e.g. http://127.0.0.1:9222)")
    parser.add_argument("--headless", action="store_true", help="Run Chrome headless (requires existing logged-in profile)")
    parser.add_argument("--limit", type=int, default=40, help="Target tweets per query (default 40)")
    args = parser.parse_args()

    if args.login:
        do_login()
    else:
        run_scrape(cdp_url=args.cdp, headless=args.headless, target_per_query=args.limit)


if __name__ == "__main__":
    main()
