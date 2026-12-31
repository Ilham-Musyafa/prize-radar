"""
Jalur A — Prize Radar Web & API Scraper (fetch_web.py)
Collects Open / Upcoming competitions with USD ($) prizes from:
  - AI Build: devpost.com, lablab.ai (starfieldlabs.ai), mlh.io, hacklist.io
  - Video Contest: higgsfield.ai/contests, ElevenLabs (hacks.elevenlabs.io), Runway (aif.runwayml.com)
  - Crypto: earn.superteam.fun (superteam.fun/earn), dorahacks.io, ethglobal.com, colosseum.org (colosseum.com)

Uses direct JSON APIs where available (Devpost, Superteam Earn, DoraHacks via Chrome Network)
and falls back to Chrome/Playwright DOM extraction for SPA/SSR pages.
Outputs raw_web.json.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateparser
from playwright.sync_api import BrowserContext, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
RAW_WEB_PATH = BASE_DIR / "raw_web.json"

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

NOW_UTC = datetime.now(timezone.utc)


def clean_html(text: str | None) -> str:
    if not text:
        return ""
    return BeautifulSoup(str(text), "html.parser").get_text(" ", strip=True)


WIB_TZ = timezone(timedelta(hours=7))
_HAS_CLOCK_TIME_RE = re.compile(r"(?:T\d{1,2}:\d{2}|\b\d{1,2}:\d{2}|\b\d{1,2}\s*(?:am|pm)\b)", re.I)


def parse_date_iso(date_str: str | None) -> str | None:
    """Parse a single date string into a UTC ISO timestamp.
    Preserves exact clock times; date-only strings default conservatively to 23:59:59 WIB (16:59:59 UTC)
    so competitions never appear active in WIB after their calendar end date has passed."""
    if not date_str:
        return None
    raw = str(date_str).strip()
    try:
        dt = dateparser.parse(raw, fuzzy=True)
        if not dt:
            return None
        has_time = bool(_HAS_CLOCK_TIME_RE.search(raw))
        if not has_time and dt.hour == 0 and dt.minute == 0 and dt.second == 0:
            dt = dt.replace(hour=23, minute=59, second=59, tzinfo=WIB_TZ)
        elif dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def parse_end_date_from_range(range_str: str | None) -> str | None:
    """Parse end date from strings like 'Oct 27 - Dec 22, 2026', 'Dec 01 - 31, 2026', or 'Nov 03, 2026 - Feb 01, 2027'.
    Defaults date-only ranges conservatively to 23:59:59 WIB (16:59:59 UTC)."""
    if not range_str:
        return None
    s = re.sub(r"\s+", " ", range_str).strip()
    # Remove trailing parentheticals like '(22 days left)'
    s = re.sub(r"\([^)]*\)", "", s).strip()
    parts = re.split(r"\s*(?:-|–|—|\bto\b)\s*", s, maxsplit=1)
    start_part = parts[0].strip() if parts else s
    end_part = parts[-1].strip() if parts else s

    # If end_part starts with a day number without a month (e.g. '31, 2026'), borrow month from start_part
    if re.match(r"^\d{1,2}\b", end_part):
        month_m = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\b", start_part, flags=re.I)
        if month_m:
            end_part = f"{month_m.group(0)} {end_part}"

    # Extract year from end_part first, else whole string
    year_match = re.search(r"\b(202[5-9]|203\d)\b", end_part) or re.search(r"\b(202[5-9]|203\d)\b", s)
    default_dt = datetime(
        int(year_match.group(1)) if year_match else NOW_UTC.year,
        1,
        1,
        23,
        59,
        59,
        tzinfo=WIB_TZ,
    )
    try:
        dt = dateparser.parse(end_part, default=default_dt, fuzzy=True)
        if dt:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=WIB_TZ)
            return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        pass
    return None


def parse_devpost_deadline(sub_dates: str | None, time_left_str: str | None) -> str | None:
    """Compute accurate UTC deadline for Devpost using time_left_to_submission when hours/minutes are given."""
    tl = (time_left_str or "").strip().lower()
    if any(w in tl for w in ("closed", "ended", "submission period ended")):
        return None
    now_now = datetime.now(timezone.utc)
    if "less than a minute" in tl:
        return (now_now + timedelta(minutes=1)).replace(second=0, microsecond=0).isoformat()
    m_min = re.search(r"\b(\d+)\s*minutes?\b", tl)
    if m_min and "hour" not in tl and "day" not in tl:
        return (now_now + timedelta(minutes=int(m_min.group(1)))).replace(second=0, microsecond=0).isoformat()
    m_hr = re.search(r"\b(\d+)\s*hours?\b", tl)
    if m_hr and "day" not in tl:
        return (now_now + timedelta(hours=int(m_hr.group(1)))).replace(minute=0, second=0, microsecond=0).isoformat()
    return parse_end_date_from_range(sub_dates)


def make_item(
    *,
    source_site: str,
    title: str,
    url: str,
    prize_raw: str = "",
    prize_usd: float | None = None,
    currency: str = "USD",
    deadline_iso: str | None = None,
    deadline_raw: str = "",
    status: str = "open",
    organizer: str = "",
    description: str = "",
    tags: list[str] | None = None,
    default_category: str = "",
    posted_at: str | None = None,
    location: str = "Online",
) -> dict[str, Any]:
    return {
        "source_type": "Web",
        "source_site": source_site,
        "title": title.strip(),
        "url": url.strip(),
        "prize_raw": str(prize_raw or "").strip(),
        "prize_usd": prize_usd,
        "currency": currency,
        "deadline_iso": deadline_iso,
        "deadline_raw": str(deadline_raw or "").strip(),
        "status": status.lower(),
        "organizer": organizer.strip(),
        "description": description.strip()[:600],
        "tags": tags or [],
        "default_category": default_category,
        "posted_at": posted_at or NOW_UTC.isoformat(),
        "location": location.strip(),
    }


# ---------------------------------------------------------------------------
# 1. DEVPOST (Direct JSON API)
# ---------------------------------------------------------------------------
def fetch_devpost(max_pages: int = 14) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    queries = [
        ("", max_pages, "AI Build"),
        ("&order_by=recently-added", 3, "AI Build"),
        ("&themes[]=Gaming", 3, "Game Dev"),
    ]
    for extra_qs, pages, default_cat in queries:
        for page in range(1, pages + 1):
            url = (
                "https://devpost.com/api/hackathons"
                f"?open_to[]=public&status[]=open&status[]=upcoming{extra_qs}&page={page}"
            )
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=20)
            resp.raise_for_status()
            data = resp.json()
            hacks = data.get("hackathons") or []
            if not hacks:
                break
            for h in hacks:
                hid = h.get("id")
                if hid in seen_ids:
                    continue
                seen_ids.add(hid)
                open_state = (h.get("open_state") or "").lower()
                if open_state not in ("open", "upcoming") or h.get("winners_announced"):
                    continue
                prize_raw = clean_html(h.get("prize_amount"))
                sub_dates = h.get("submission_period_dates") or ""
                time_left_str = h.get("time_left_to_submission") or ""
                if any(w in time_left_str.lower() for w in ("closed", "ended")):
                    continue
                deadline_iso = parse_devpost_deadline(sub_dates, time_left_str)
                themes = [t.get("name", "") for t in (h.get("themes") or []) if t.get("name")]
                loc = (h.get("displayed_location") or {}).get("location", "Online")
                items.append(
                    make_item(
                        source_site="Devpost",
                        title=h.get("title", ""),
                        url=h.get("url", ""),
                        prize_raw=prize_raw,
                        deadline_iso=deadline_iso,
                        deadline_raw=f"{sub_dates} ({h.get('time_left_to_submission', '')})".strip(),
                        status=open_state,
                        organizer=h.get("organization_name") or "Devpost",
                        description=", ".join(themes),
                        tags=themes,
                        default_category=default_cat,
                        location=loc,
                    )
                )
    return items


# ---------------------------------------------------------------------------
# 2. SUPERTEAM EARN (Direct JSON API)
# ---------------------------------------------------------------------------
def fetch_superteam() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    endpoints = [
        "https://superteam.fun/api/listings?context=all&tab=all&category=All&status=open&sortBy=Date&order=asc&take=100",
        "https://superteam.fun/api/listings?context=all&tab=bounties&category=All&status=open&sortBy=Date&order=asc&take=100",
        "https://superteam.fun/api/listings?context=all&tab=projects&category=All&status=open&sortBy=Date&order=asc&take=100",
        "https://superteam.fun/api/listings?context=all&tab=hackathons&category=All&status=open&sortBy=Date&order=asc&take=100",
    ]
    for ep in endpoints:
        try:
            resp = requests.get(ep, headers=HTTP_HEADERS, timeout=20)
            if resp.status_code != 200:
                continue
            rows = resp.json()
            if not isinstance(rows, list):
                continue
            for r in rows:
                rid = str(r.get("id") or r.get("slug") or "")
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                if r.get("isWinnersAnnounced") or (r.get("status") or "").upper() not in ("OPEN", "UPCOMING", ""):
                    continue
                reward = r.get("rewardAmount")
                token = (r.get("token") or "USDC").upper()
                prize_raw = f"{reward:,} {token}" if isinstance(reward, (int, float)) and reward else ""
                if not prize_raw and r.get("maxRewardAsk"):
                    prize_raw = f"Up to {r['maxRewardAsk']:,} {token}"
                slug = r.get("slug") or ""
                listing_url = f"https://superteam.fun/earn/listing/{slug}" if slug else "https://superteam.fun/earn/all"
                sponsor = (r.get("sponsor") or {}).get("name") or "Superteam Earn"
                ltype = r.get("type") or "bounty"
                items.append(
                    make_item(
                        source_site="Superteam Earn",
                        title=r.get("title", ""),
                        url=listing_url,
                        prize_raw=prize_raw,
                        prize_usd=float(reward) if isinstance(reward, (int, float)) and token in ("USD", "USDC", "USDT", "USDG", "PYUSD") else None,
                        currency=token,
                        deadline_iso=r.get("deadline"),
                        deadline_raw=r.get("deadline") or "",
                        status="open",
                        organizer=sponsor,
                        description=f"Superteam Earn {ltype} by {sponsor}",
                        tags=["Solana", "Web3", ltype, token],
                        default_category="Crypto",
                    )
                )
        except Exception as exc:
            print(f"  [Superteam] endpoint warning: {exc}")
    return items


# ---------------------------------------------------------------------------
# 2A. SUPERTEAM GRANTS (Direct JSON API — Global & Indonesia-eligible USD Grants)
# ---------------------------------------------------------------------------
SUPERTEAM_FOREIGN_CHAPTERS = (
    "vietnam", "thailand", "usa", "singapore", "balkan", "malaysia", "nigeria",
    "germany", "uk", "india", "canada", "korea", "ireland", "georgia",
    "netherlands", "spain", "japan", "brazil", "mexico", "turkey", "france",
    "poland", "philippines", "uae", "dubai", "africa", "latam", "europe",
    "kazakhstan", "australia", "ukraine", "argentina", "colombia", "pakistan",
)


def fetch_superteam_grants() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    url = "https://superteam.fun/api/grants?take=100"
    resp = requests.get(url, headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        return items

    for g in rows:
        slug = str(g.get("slug") or "").strip()
        if not slug or slug in seen_slugs:
            continue
        seen_slugs.add(slug)

        title = (g.get("title") or "").strip()
        sponsor = (g.get("sponsor") or {}).get("name") or "Superteam"
        blob = f" {title} {sponsor} ".lower()

        # Skip foreign country-specific regional grants (keep Global & Indonesia-eligible USD grants)
        if any(re.search(rf"\b{re.escape(c)}\b", blob) for c in SUPERTEAM_FOREIGN_CHAPTERS):
            continue

        max_reward = g.get("maxReward") or 0
        min_reward = g.get("minReward") or 0
        if not isinstance(max_reward, (int, float)) or max_reward <= 0:
            continue
        token = (g.get("token") or "USDC").upper()
        if min_reward and min_reward < max_reward:
            prize_raw = f"{int(min_reward):,}–{int(max_reward):,} {token}"
        else:
            prize_raw = f"Up to {int(max_reward):,} {token}"

        grant_url = f"https://superteam.fun/earn/grants/{slug}"
        items.append(
            make_item(
                source_site="Superteam Grants",
                title=title,
                url=grant_url,
                prize_raw=prize_raw,
                prize_usd=float(max_reward) if token in ("USD", "USDC", "USDT", "USDG", "PYUSD") else None,
                currency=token,
                deadline_iso=None,
                deadline_raw="Rolling / Open Grant",
                status="open",
                organizer=sponsor,
                description=f"Open USD grant program by {sponsor} ({prize_raw}). Rolling applications via Superteam Earn.",
                tags=["Grants", "Solana", token, "Rolling"],
                default_category="Grants",
                location="Online",
            )
        )
    return items


# ---------------------------------------------------------------------------
# 2B. ZINDI AI COMPETITIONS (Direct JSON API)
# ---------------------------------------------------------------------------
def fetch_zindi(max_pages: int = 5) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for page_idx in range(max_pages):
        url = f"https://api.zindi.world/v1/competitions?page={page_idx}&per_page=20&active=true"
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
        if resp.status_code != 200:
            break
        rows = (resp.json() or {}).get("data") or []
        if not rows:
            break
        for c in rows:
            cid = str(c.get("id") or "")
            if not cid or cid in seen_ids:
                continue
            seen_ids.add(cid)
            if c.get("secret_code_required") or c.get("is_access_restricted") or not c.get("open", True):
                continue
            reward_raw = str(c.get("reward") or "").strip()
            # Zindi formats like '$10 000 USD' -> '$10,000 USD'
            reward_norm = re.sub(r"(\d)\s+(\d{3})\b", r"\1,\2", reward_raw)
            if not re.search(r"(\$|USD)", reward_norm, re.I):
                continue
            tags = ["Zindi", "AI", "Machine Learning"]
            if c.get("is_beginner_friendly"):
                tags.append("Beginner Friendly")
            org = c.get("organization")
            org_name = org.get("name") if isinstance(org, dict) else (str(org) if org else "Zindi")
            items.append(
                make_item(
                    source_site="Zindi",
                    title=c.get("title") or cid,
                    url=f"https://zindi.africa/competitions/{cid}",
                    prize_raw=reward_norm,
                    deadline_iso=c.get("end_time"),
                    deadline_raw=str(c.get("end_time") or ""),
                    status="open",
                    organizer=org_name or "Zindi",
                    description=clean_html(c.get("subtitle") or f"Zindi AI competition ({c.get('kind', 'competition')})"),
                    tags=tags,
                    default_category="AI Build",
                )
            )
    return items


# ---------------------------------------------------------------------------
# 2C. DRIVENDATA AI COMPETITIONS (Direct HTML Scraper)
# ---------------------------------------------------------------------------
def fetch_drivendata() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    resp = requests.get("https://www.drivendata.org/competitions/", headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
    resp.raise_for_status()
    # Strictly keep only HTML BEFORE "Completed competitions" heading so past contests are never included
    active_html = re.split(r"Completed\s+competitions", resp.text, maxsplit=1, flags=re.I)[0]
    soup = BeautifulSoup(active_html, "html.parser")
    seen_urls: set[str] = set()

    for a in soup.select("a[href*='/competitions/']"):
        href = a.get("href") or ""
        if "/competitions/search/" in href or "/accounts/" in href or href.rstrip("/") == "/competitions":
            continue
        full_url = href if href.startswith("http") else f"https://www.drivendata.org{href}"
        if full_url in seen_urls:
            continue
        card = a.find_parent(["div", "article", "li", "section"]) or a
        text = clean_html(card.get_text(" ", strip=True))
        low = text.lower()
        if any(x in low for x in ("completed", "closed", "ended", "practice", "benchmark")):
            continue
        prize_m = re.search(r"(\$[\d,]+(?:\.\d+)?\s*[kKmM]?)", text)
        if not prize_m:
            continue
        title_el = card.select_one("h2, h3, h4, .title") or a
        title = clean_html(title_el.get_text(" ", strip=True))
        if not title or len(title) < 6 or title.lower() in ("view competition", "learn more", "competitions"):
            continue
        seen_urls.add(full_url)
        items.append(
            make_item(
                source_site="DrivenData",
                title=title[:130],
                url=full_url,
                prize_raw=prize_m.group(1),
                status="open",
                organizer="DrivenData",
                description=text[:340],
                tags=["DrivenData", "AI", "Data Science"],
                default_category="AI Build",
            )
        )
    return items


# ---------------------------------------------------------------------------
# 2D. SHERLOCK WEB3 AUDIT CONTESTS (Direct JSON API)
# ---------------------------------------------------------------------------
def fetch_sherlock(max_pages: int = 3) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()
    for page_num in range(1, max_pages + 1):
        resp = requests.get(
            f"https://mainnet-contest.sherlock.xyz/contests?page={page_num}&per_page=20",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15,
        )
        if resp.status_code != 200:
            break
        data = resp.json() or {}
        rows = data.get("items") or []
        if not rows:
            break
        for c in rows:
            cid = c.get("id")
            if not cid or cid in seen_ids or c.get("private"):
                continue
            seen_ids.add(cid)
            status = str(c.get("status") or "").upper()
            # Keep only active / upcoming contests (skip FINISHED, JUDGING, ESCALATING, SENDING_FUNDS)
            if status not in ("RUNNING", "CREATED", "ACTIVE", "UPCOMING", "OPEN"):
                continue
            prize_pool = c.get("prize_pool") or 0
            if not (isinstance(prize_pool, (int, float)) and prize_pool > 0):
                continue
            token = (c.get("token") or "USDC").upper()
            ends_at = c.get("ends_at")
            deadline_iso = None
            if isinstance(ends_at, (int, float)) and ends_at > 1_000_000_000:
                dt = datetime.fromtimestamp(ends_at, tz=timezone.utc)
                if dt < NOW_UTC:
                    continue
                deadline_iso = dt.isoformat()
            items.append(
                make_item(
                    source_site="Sherlock",
                    title=f"Sherlock Audit: {c.get('title') or cid}",
                    url=f"https://audits.sherlock.xyz/contests/{cid}",
                    prize_raw=f"${prize_pool:,.0f} {token}",
                    prize_usd=float(prize_pool) if token in ("USD", "USDC", "USDT") else None,
                    currency=token,
                    deadline_iso=deadline_iso,
                    deadline_raw=str(ends_at or ""),
                    status="upcoming" if status in ("CREATED", "UPCOMING") else "open",
                    organizer="Sherlock",
                    description=f"Web3 Smart Contract Security Audit Contest ({c.get('type_label', 'Audit Contest')})",
                    tags=["Web3", "Smart Contract", "Security Audit", token],
                    default_category="Crypto",
                )
            )
        if not data.get("has_next"):
            break
    return items


# ---------------------------------------------------------------------------
# 7B. HEROX CROWDSOURCING CHALLENGES (API via Chrome Network context)
# ---------------------------------------------------------------------------
def fetch_herox(context: BrowserContext, max_pages: int = 8) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()
    page = context.new_page()
    captured: list[dict[str, Any]] = []

    def on_resp(resp):
        if "public/challenge/search" in resp.url and resp.status == 200:
            try:
                captured.append(resp.json())
            except Exception:
                pass

    page.on("response", on_resp)
    try:
        page.goto("https://www.herox.com/crowdsourcing-projects", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4500)
        for order in ("popularity", "recent"):
            for p_num in range(1, max_pages + 1):
                res = page.evaluate(
                    """async ([pNum, ord]) => {
                        try {
                            const r = await fetch(`/async/api-internals/public/challenge/search?page=${pNum}&page_size=18&order=${ord}`);
                            if (r.ok) return await r.json();
                        } catch (e) {}
                        return null;
                    }""",
                    [p_num, order],
                )
                if res and res.get("results"):
                    captured.append(res)
                else:
                    break

        for payload in captured:
            for ch in payload.get("results") or []:
                cid = ch.get("id")
                if not cid or cid in seen_ids:
                    continue
                seen_ids.add(cid)
                stage = str(ch.get("stage_title") or "").strip().lower()
                # Keep only open/active/upcoming stages ('enter', 'open', 'upcoming', 'register', 'pre-register')
                if stage and not any(k in stage for k in ("enter", "open", "upcoming", "register", "submit", "launch")):
                    continue
                prize_short = str(ch.get("prize_short") or "").strip()
                if not prize_short or "$" not in prize_short:
                    continue
                days_left = ch.get("days_left")
                deadline_iso = None
                if isinstance(days_left, (int, float)) and days_left > 0:
                    deadline_iso = (NOW_UTC + timedelta(days=int(days_left))).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
                else:
                    # Skip archived/expired HeroX challenges without active days_left
                    continue
                full_url = ch.get("url") or ""
                if not full_url:
                    continue
                items.append(
                    make_item(
                        source_site="HeroX",
                        title=ch.get("title") or str(cid),
                        url=full_url,
                        prize_raw=prize_short,
                        deadline_iso=deadline_iso,
                        deadline_raw=f"{days_left} days left ({ch.get('stage_title', '')})" if days_left else str(ch.get("stage_title", "")),
                        status="upcoming" if "upcoming" in stage or "pre" in stage else "open",
                        organizer=ch.get("creator_title") or "HeroX",
                        description=f"HeroX Global Challenge by {ch.get('creator_title') or 'HeroX'} — Stage: {ch.get('stage_title') or 'Open'}",
                        tags=["HeroX", "Global Challenge", "Innovation"],
                        default_category="AI Build",
                    )
                )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 7C. CODE4RENA AUDIT CONTESTS (DOM Scraper)
# ---------------------------------------------------------------------------
def fetch_code4rena(context: BrowserContext) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    try:
        page.goto("https://code4rena.com/audits", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4500)
        cards = page.evaluate(
            """() => {
                const out = [];
                const seen = new Set();
                for (const a of document.querySelectorAll('a[href*="/audits/"]')) {
                    const href = a.href || '';
                    if (seen.has(href) || /\\/audits\\/?$/.test(href)) continue;
                    const box = a.closest('article, li, section, div[class*="card"], div[class*="audit"], div') || a;
                    const text = (box.innerText || a.innerText || '').trim();
                    if (!/\\$[\\d,]+/.test(text) || text.length > 500) continue;
                    seen.add(href);
                    out.push({ href, text });
                }
                return out.slice(0, 30);
            }"""
        )
        for c in cards:
            text = re.sub(r"\s+", " ", c["text"]).strip()
            low = text.lower()
            if any(x in low for x in ("completed", "judging", "awarding", "finished", "ended", "closed")):
                continue
            if not any(x in low for x in ("live", "active", "upcoming", "soon", "ends", "starts", "days", "hours")):
                continue
            prize_m = re.search(r"(\$[\d,]+(?:\.\d+)?\s*[kKmM]?)", text)
            if not prize_m:
                continue
            lines = [ln.strip() for ln in c["text"].splitlines() if ln.strip() and len(ln.strip()) >= 4]
            title = next((ln for ln in lines if "$" not in ln and not re.match(r"^(live|active|upcoming)$", ln, re.I)), lines[0])
            items.append(
                make_item(
                    source_site="Code4rena",
                    title=f"Code4rena Audit: {title[:100]}",
                    url=c["href"],
                    prize_raw=prize_m.group(1),
                    status="upcoming" if "upcoming" in low or "soon" in low else "open",
                    organizer="Code4rena",
                    description=text[:300],
                    tags=["Code4rena", "Web3", "Smart Contract", "Security Audit"],
                    default_category="Crypto",
                )
            )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 7D. AICROWD AI/ML CHALLENGES (DOM Scraper)
# ---------------------------------------------------------------------------
def fetch_aicrowd(context: BrowserContext) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    try:
        page.goto("https://www.aicrowd.com/challenges?status=active", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4500)
        cards = page.evaluate(
            """() => {
                const out = [];
                const seen = new Set();
                for (const a of document.querySelectorAll('a[href*="/challenges/"]')) {
                    const href = a.href || '';
                    if (seen.has(href) || /\\/challenges\\/?(\\?|$)/.test(href)) continue;
                    const box = a.closest('article, li, div[class*="card"], div[class*="challenge"], div') || a;
                    const text = (box.innerText || a.innerText || '').trim();
                    if (!/\\$[\\d,]+/.test(text) || text.length > 600) continue;
                    seen.add(href);
                    out.push({ href, text });
                }
                return out.slice(0, 30);
            }"""
        )
        for c in cards:
            text = re.sub(r"\s+", " ", c["text"]).strip()
            low = text.lower()
            if any(x in low for x in ("completed", "closed", "ended", "past", "finished")):
                continue
            prize_m = re.search(r"(\$[\d,]+(?:\.\d+)?\s*[kKmM]?)", text)
            if not prize_m:
                continue
            lines = [ln.strip() for ln in c["text"].splitlines() if ln.strip() and len(ln.strip()) >= 6]
            title = next((ln for ln in lines if "$" not in ln and "prize" not in ln.lower()), lines[0])
            items.append(
                make_item(
                    source_site="AIcrowd",
                    title=title[:120],
                    url=c["href"],
                    prize_raw=prize_m.group(1),
                    status="open",
                    organizer="AIcrowd",
                    description=text[:320],
                    tags=["AIcrowd", "AI", "Machine Learning"],
                    default_category="AI Build",
                )
            )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 3. DORAHACKS (API via Chrome Network context)
# ---------------------------------------------------------------------------
def fetch_dorahacks(context: BrowserContext, max_pages: int = 4) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()
    page = context.new_page()
    captured: list[dict[str, Any]] = []

    def on_response(resp):
        if "/api/v1/hub/hackathons" in resp.url and resp.status == 200:
            try:
                captured.append(resp.json())
            except Exception:
                pass

    page.on("response", on_response)
    try:
        page.goto("https://dorahacks.io/hackathon", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4000)

        # Fetch pages 1..max_pages directly from the hub hackathons endpoint
        for p_num in range(1, max_pages + 1):
            res = page.evaluate(
                """async (pNum) => {
                    try {
                        const r = await fetch(`/api/v1/hub/hackathons?page=${pNum}&page_size=24`);
                        if (r.ok) return await r.json();
                    } catch (e) {}
                    return null;
                }""",
                p_num,
            )
            if res and res.get("results"):
                captured.append(res)

        for payload in captured:
            for h in payload.get("results") or []:
                hid = h.get("id") or h.get("uname")
                if not hid or hid in seen_ids:
                    continue
                seen_ids.add(hid)
                if h.get("winner_announced"):
                    continue
                status = str(h.get("status") or "").lower()
                if status in ("ended", "closed", "2", "finished"):
                    continue
                end_ts = h.get("timeline_end") or h.get("end_time") or h.get("submission_end_time")
                deadline_iso = None
                if isinstance(end_ts, (int, float)) and end_ts > 1_000_000_000:
                    dt = datetime.fromtimestamp(end_ts / 1000 if end_ts > 10_000_000_000 else end_ts, tz=timezone.utc)
                    if dt < NOW_UTC:
                        continue
                    deadline_iso = dt.isoformat()
                elif isinstance(end_ts, str) and end_ts:
                    try:
                        dt = dateparser.parse(end_ts)
                        if dt:
                            if dt.tzinfo is None:
                                dt = dt.replace(tzinfo=timezone.utc)
                            if dt < NOW_UTC:
                                continue
                            deadline_iso = dt.isoformat()
                    except Exception:
                        pass

                prize_val = (
                    h.get("bonus_price")
                    or h.get("prize_pool")
                    or h.get("total_prize")
                    or h.get("prize")
                    or h.get("bounty")
                    or ""
                )
                token = h.get("bonus_token") or h.get("token") or "USD"
                prize_usd = None
                prize_raw = ""
                if isinstance(prize_val, (int, float)) and prize_val > 0:
                    prize_raw = f"${prize_val:,.0f}" if str(token).upper() in ("USD", "USDC", "USDT", "") else f"{prize_val:,.0f} {token}"
                    if str(token).upper() in ("USD", "USDC", "USDT", ""):
                        prize_usd = float(prize_val)
                elif isinstance(prize_val, str) and prize_val.strip():
                    prize_raw = prize_val.strip()
                elif h.get("bonus_description"):
                    bd_txt = json.dumps(h.get("bonus_description"), ensure_ascii=False)
                    pm = re.search(r"(\$[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?|\b[\d,]+\s*(?:USD|USDC|USDT|SOL|ETH)\b)", bd_txt, re.I)
                    if pm:
                        prize_raw = pm.group(1)

                uname = h.get("uname") or ""
                url = f"https://dorahacks.io/hackathon/{uname}/detail" if uname else "https://dorahacks.io/hackathon"
                tags = []
                for tf in (h.get("field") or [], h.get("tags") or [], h.get("ecosystem") or []):
                    if isinstance(tf, list):
                        tags.extend([str(x) for x in tf if x])
                    elif isinstance(tf, str) and tf:
                        tags.append(tf)

                items.append(
                    make_item(
                        source_site="DoraHacks",
                        title=h.get("title") or uname,
                        url=url,
                        prize_raw=prize_raw,
                        prize_usd=prize_usd,
                        currency=str(token or "USD"),
                        deadline_iso=deadline_iso,
                        deadline_raw=str(end_ts or ""),
                        status="upcoming" if status in ("upcoming", "0") else "open",
                        organizer=h.get("org_name") or h.get("organization") or "DoraHacks",
                        description=clean_html(h.get("description") or h.get("short_desc") or ", ".join(tags[:5])),
                        tags=tags,
                        default_category="Crypto",
                        location=h.get("venue_name") or "Online",
                    )
                )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 4. HIGGSFIELD CONTESTS (DOM + datetime-settings API)
# ---------------------------------------------------------------------------
def fetch_higgsfield(context: BrowserContext) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    datetime_map: dict[str, dict[str, Any]] = {}

    def on_resp(resp):
        if "datetime-settings" in resp.url and resp.status == 200:
            try:
                for entry in resp.json():
                    src = (entry.get("source") or "").lower()
                    if src:
                        datetime_map[src] = entry.get("datetimes") or {}
            except Exception:
                pass

    page.on("response", on_resp)
    try:
        page.goto("https://higgsfield.ai/contests", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(5000)
        cards = page.evaluate(
            """() => {
                const results = [];
                const seen = new Set();
                const links = Array.from(document.querySelectorAll('a[href]'));
                for (const a of links) {
                    const href = a.href || '';
                    if (!href.includes('higgsfield.ai')) continue;
                    const text = (a.innerText || '').trim();
                    if (!text || text.length < 8 || text.length > 500) continue;
                    if (!/(contest|battle|hackathon|challenge|prize|\\$)/i.test(text + ' ' + href)) continue;
                    const key = href + '|' + text.slice(0, 60);
                    if (seen.has(key)) continue;
                    seen.add(key);
                    results.push({ href, text });
                }
                // Also inspect card containers around headings
                const headings = Array.from(document.querySelectorAll('h1,h2,h3'));
                for (const h of headings) {
                    const t = (h.innerText || '').trim();
                    if (!/(prize|contest|battle|hackathon|wcc)/i.test(t)) continue;
                    const card = h.closest('a, section, article, div[class*="card"], div');
                    const linkEl = h.closest('a') || (card ? card.querySelector('a[href]') : null);
                    const href = linkEl ? linkEl.href : window.location.href;
                    const fullText = card ? (card.innerText || t).trim().slice(0, 400) : t;
                    const key = 'H|' + t.slice(0, 60);
                    if (seen.has(key)) continue;
                    seen.add(key);
                    results.push({ href, text: fullText, heading: t });
                }
                return results;
            }"""
        )

        seen_titles: set[str] = set()
        for c in cards:
            text = re.sub(r"\s+", " ", c.get("text", "")).strip()
            low = text.lower()
            if any(x in low for x in ("winners announced", "ended", "past contest", "closed", "win awards and credits")):
                continue
            if low in ("contests", "contest"):
                continue
            heading = re.sub(r"\s+", " ", c.get("heading") or text.split("\n")[0]).strip()
            # Clean title if it contains prize pool inline
            title = re.sub(r"\$[\d,]+(?:\s*k|\s*m)?\s*prize\s*pool", "", heading, flags=re.I).strip(" -|:")
            if not title or len(title) < 4 or title.lower() in seen_titles:
                continue
            prize_match = re.search(r"(\$[\d,]+(?:\.\d+)?\s*[kKmM]?)", text)
            if not prize_match and "contest" not in low and "hackathon" not in low:
                continue
            seen_titles.add(title.lower())

            # Match deadline from datetime_map if available
            deadline_iso = None
            for k, dt_obj in datetime_map.items():
                if any(w in k for w in title.lower().split() if len(w) >= 4):
                    deadline_iso = dt_obj.get("ends_at")
                    break

            items.append(
                make_item(
                    source_site="Higgsfield",
                    title=f"Higgsfield {title}" if "higgsfield" not in title.lower() else title,
                    url=c.get("href") or "https://higgsfield.ai/community/contests",
                    prize_raw=prize_match.group(1) if prize_match else "",
                    deadline_iso=deadline_iso,
                    status="open",
                    organizer="Higgsfield AI",
                    description=text[:300],
                    tags=["AI Video", "Higgsfield", "Contest"],
                    default_category="Video Contest",
                )
            )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 5. LABLAB.AI / STARFIELD LABS (DOM List + Detail Page Prize/Date Fetcher)
# ---------------------------------------------------------------------------
def fetch_lablab(context: BrowserContext, max_events: int = 12) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    try:
        cards: list[dict[str, str]] = []
        for list_url in ("https://lablab.build/ai-hackathons", "https://lablab.ai/event"):
            try:
                page.goto(list_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)
                batch = page.evaluate(
                    """() => {
                        const out = [];
                        const seen = new Set();
                        const anchors = Array.from(document.querySelectorAll('a[href]'));
                        for (const a of anchors) {
                            const href = (a.href || '').split('#')[0].split('?')[0];
                            if (!/\\/(?:ai-hackathons|event)\\/[^\\/]+$/i.test(href)) continue;
                            const text = (a.innerText || '').trim();
                            if (!text || text.length < 5 || seen.has(href)) continue;
                            seen.add(href);
                            out.push({ href, text: text.slice(0, 400) });
                        }
                        return out;
                    }"""
                )
                seen_h = {x["href"] for x in cards}
                for item in batch:
                    if item["href"] not in seen_h:
                        seen_h.add(item["href"])
                        cards.append(item)
            except Exception:
                continue
        for c in cards[:max_events]:
            lines = [ln.strip() for ln in c["text"].splitlines() if ln.strip()]
            if not lines:
                continue
            title = max(lines[:3], key=len)
            if title.lower() in ("ai hackathons", "hackathons", "view all", "learn more"):
                continue

            # Fetch detail page via fast HTTP to get exact USD prize & dates
            detail_txt = ""
            try:
                r = requests.get(c["href"], headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
                if r.status_code == 200:
                    detail_txt = clean_html(r.text)
            except Exception:
                pass

            combined = f"{c['text']} {detail_txt}"
            low = combined.lower()
            if any(x in low for x in ("this hackathon has ended", "winners announced", "submission closed", "past event")):
                continue

            # Extract largest $ prize on the page (ignore tiny unrelated numbers)
            prize_vals = re.findall(r"\$\s*([\d,]+(?:\.\d+)?)(?:[ \t]*([kKmM])\b)?", combined)
            best_prize_raw = ""
            best_num = 0.0
            for num_s, mult in prize_vals:
                try:
                    val = float(num_s.replace(",", ""))
                    if mult and mult.lower() == "k":
                        val *= 1_000
                    elif mult and mult.lower() == "m":
                        val *= 1_000_000
                    if 50 <= val <= 5_000_000 and val > best_num:
                        best_num = val
                        best_prize_raw = f"${val:,.0f}"
                except ValueError:
                    continue

            # Parse latest future date on the detail page as submission deadline
            date_matches = re.findall(
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:\s*[-–\u2009]+\s*(?:[A-Z][a-z]+\s+)?\d{1,2})?,?\s*202\d",
                combined,
            )
            deadline_iso = None
            deadline_raw = ""
            future_dts = []
            for dm in date_matches:
                iso = parse_end_date_from_range(dm.replace("\u2009", " "))
                if iso:
                    try:
                        dt = dateparser.parse(iso)
                        if dt and dt >= NOW_UTC:
                            future_dts.append((dt, iso, dm.replace("\u2009", " ")))
                    except Exception:
                        pass
            if future_dts:
                future_dts.sort(key=lambda x: x[0])
                deadline_iso = future_dts[-1][1]
                deadline_raw = future_dts[-1][2]
            elif date_matches:
                # All dates on page are in the past -> hackathon already ended
                continue

            items.append(
                make_item(
                    source_site="lablab.ai",
                    title=title,
                    url=c["href"],
                    prize_raw=best_prize_raw,
                    prize_usd=best_num if best_num > 0 else None,
                    deadline_iso=deadline_iso,
                    deadline_raw=deadline_raw,
                    status="open",
                    organizer="lablab.ai / Starfield Labs",
                    description=(detail_txt[:320] if detail_txt else " ".join(lines)[:320]),
                    tags=["lablab.ai", "AI", "Hackathon"],
                    default_category="AI Build",
                )
            )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 6. MLH SEASONS (HTML/DOM Scraper)
# ---------------------------------------------------------------------------
def fetch_mlh(context: BrowserContext) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    try:
        # Check current + next MLH season year
        season_year = NOW_UTC.year + 1 if NOW_UTC.month >= 7 else NOW_UTC.year
        url = f"https://www.mlh.com/seasons/{season_year}/events"
        page.goto(url, wait_until="domcontentloaded", timeout=25000)
        page.wait_for_timeout(3000)
        events = page.evaluate(
            """() => {
                const out = [];
                // Upcoming events appear before "Past Events" heading
                const cards = Array.from(document.querySelectorAll('.event, [class*="event-wrapper"], a.event-link'));
                for (const el of cards) {
                    const text = (el.innerText || '').trim();
                    const a = el.tagName === 'A' ? el : el.querySelector('a[href]');
                    if (!a || !text) continue;
                    const titleEl = el.querySelector('h3, h4, .event-name');
                    const dateEl = el.querySelector('.event-date, [class*="date"]');
                    const locEl = el.querySelector('.event-location, [class*="location"]');
                    out.push({
                        title: titleEl ? titleEl.innerText.trim() : text.split('\\n')[0],
                        url: a.href,
                        date: dateEl ? dateEl.innerText.trim() : '',
                        location: locEl ? locEl.innerText.trim() : 'Online',
                        text: text.slice(0, 300),
                    });
                }
                return out;
            }"""
        )
        for ev in events[:40]:
            d_iso = parse_end_date_from_range(ev.get("date"))
            if d_iso:
                try:
                    if dateparser.parse(d_iso) < NOW_UTC:
                        continue
                except Exception:
                    pass
            items.append(
                make_item(
                    source_site="MLH",
                    title=ev["title"],
                    url=ev["url"],
                    prize_raw="",  # MLH listing rarely shows $ directly; processor filters USD unless specified
                    deadline_iso=d_iso,
                    deadline_raw=ev.get("date", ""),
                    status="upcoming",
                    organizer="Major League Hacking",
                    description=ev.get("text", ""),
                    tags=["MLH", "Hackathon"],
                    default_category="AI Build",
                    location=ev.get("location", "Online"),
                )
            )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 7. KAGGLE COMPETITIONS (Active USD Prize Competitions via Chrome Network/DOM)
# ---------------------------------------------------------------------------
def fetch_kaggle(context: BrowserContext, max_pages: int = 3) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    api_comps: list[dict[str, Any]] = []

    def on_resp(resp):
        if "ListCompetitions" in resp.url and resp.status == 200:
            try:
                data = resp.json()
                comps = data.get("competitions") or []
                if isinstance(comps, list):
                    api_comps.extend(comps)
            except Exception:
                pass

    page.on("response", on_resp)
    dom_cards: list[dict[str, str]] = []
    seen_dom_hrefs: set[str] = set()
    try:
        # Visit default active list first (proven reliable), then sortBy=prize to catch additional prize competitions
        for url in (
            "https://www.kaggle.com/competitions?listOption=active",
            "https://www.kaggle.com/competitions?listOption=active&sortBy=prize",
        ):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4500)
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(1200)
                page_cards = page.evaluate(
                    """() => {
                        const out = [];
                        const seen = new Set();
                        for (const a of document.querySelectorAll('a[href*="/competitions/"]')) {
                            const href = a.href || '';
                            if (seen.has(href) || /\\/competitions\\/?(\\?|$)/.test(href)) continue;
                            const box = a.closest('li, div[role="listitem"], div') || a;
                            const text = (box.innerText || a.innerText || '').trim();
                            if (!/\\$[\\d,]+/.test(text)) continue;
                            seen.add(href);
                            out.push({ href, text: text.slice(0, 400) });
                        }
                        return out.slice(0, 50);
                    }"""
                )
                for pc in page_cards:
                    if pc["href"] not in seen_dom_hrefs:
                        seen_dom_hrefs.add(pc["href"])
                        dom_cards.append(pc)
            except Exception:
                continue

        seen_urls: set[str] = set()
        for c in api_comps:
            reward_qty = c.get("rewardQuantity") or 0
            reward_type = str(c.get("rewardTypeName") or c.get("rewardDisplay") or "")
            if not (isinstance(reward_qty, (int, float)) and reward_qty > 0 and ("usd" in reward_type.lower() or "$" in reward_type or reward_type == "")):
                continue
            title = c.get("competitionTitle") or c.get("title") or ""
            comp_url = c.get("competitionUrl") or ""
            if comp_url and not comp_url.startswith("http"):
                comp_url = f"https://www.kaggle.com{comp_url}"
            if not title or not comp_url or comp_url in seen_urls:
                continue
            seen_urls.add(comp_url)
            deadline = c.get("deadline")
            items.append(
                make_item(
                    source_site="Kaggle",
                    title=title,
                    url=comp_url,
                    prize_raw=f"${reward_qty:,.0f}",
                    prize_usd=float(reward_qty),
                    currency="USD",
                    deadline_iso=deadline,
                    deadline_raw=str(deadline or ""),
                    status="open",
                    organizer=c.get("organizationName") or "Kaggle",
                    description=clean_html(c.get("briefDescription") or ""),
                    tags=["Kaggle", "AI", "Machine Learning"],
                    default_category="AI Build",
                )
            )

        # DOM fallback if API response wasn't intercepted
        if not items and dom_cards:
            for c in dom_cards:
                lines = [ln.strip() for ln in c["text"].splitlines() if ln.strip()]
                if not lines:
                    continue
                prize_m = re.search(r"(\$[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?)", c["text"])
                if not prize_m:
                    continue
                title = lines[0][:120]
                # Parse relative deadlines including singular 'a month to go', 'a day to go', 'weeks to go', 'hours to go'
                deadline_iso = None
                txt_c = c["text"]
                m_hours = re.search(r"\b(\d+|an?)\s+hours?\s+to\s+go\b", txt_c, re.I)
                m_days = re.search(r"\b(\d+|a)\s+days?\s+to\s+go\b", txt_c, re.I)
                m_weeks = re.search(r"\b(\d+|a)\s+weeks?\s+to\s+go\b", txt_c, re.I)
                m_months = re.search(r"\b(\d+|a)\s+months?\s+to\s+go\b", txt_c, re.I)
                if m_hours:
                    deadline_iso = (NOW_UTC + timedelta(days=1)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
                elif m_days:
                    n = 1 if m_days.group(1).lower() == "a" else int(m_days.group(1))
                    deadline_iso = (NOW_UTC + timedelta(days=n)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
                elif m_weeks:
                    n = 1 if m_weeks.group(1).lower() == "a" else int(m_weeks.group(1))
                    deadline_iso = (NOW_UTC + timedelta(days=n * 7)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
                elif m_months:
                    n = 1 if m_months.group(1).lower() == "a" else int(m_months.group(1))
                    deadline_iso = (NOW_UTC + timedelta(days=n * 30)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
                items.append(
                    make_item(
                        source_site="Kaggle",
                        title=title,
                        url=c["href"],
                        prize_raw=prize_m.group(1),
                        deadline_iso=deadline_iso,
                        status="open",
                        organizer="Kaggle",
                        description=" ".join(lines[1:4])[:320],
                        tags=["Kaggle", "AI", "Machine Learning"],
                        default_category="AI Build",
                    )
                )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 8. GENERIC DOM SCRAPER FOR HACKLIST, COLOSSEUM, ELEVENLABS, RUNWAY, ETHGLOBAL,
#    TAIKAI, ENCODE CLUB, AKINDO
# ---------------------------------------------------------------------------
def fetch_generic_dom(
    context: BrowserContext,
    *,
    source_site: str,
    url: str,
    default_category: str,
    organizer: str,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=25000)
        page.wait_for_timeout(4000)
        title_page = page.title()
        if "just a moment" in title_page.lower() or "attention required" in title_page.lower():
            print(f"  [{source_site}] Skipped: anti-bot verification page detected (no bypass).")
            return []

        blocks = page.evaluate(
            """() => {
                const out = [];
                const seen = new Set();
                const els = Array.from(document.querySelectorAll('a[href], article, section, [class*="card"], [class*="event"], [class*="hackathon"]'));
                for (const el of els) {
                    const text = (el.innerText || '').trim();
                    if (!text || text.length < 15 || text.length > 700) continue;
                    if (!/(\\$[\\d,]+|prize|hackathon|contest|challenge|festival|bounty|grant|award|buildathon)/i.test(text)) continue;
                    const a = el.tagName === 'A' ? el : el.querySelector('a[href]');
                    const href = a ? a.href : window.location.href;
                    const key = href + '|' + text.slice(0, 60);
                    if (seen.has(key)) continue;
                    seen.add(key);
                    const h = el.querySelector('h1,h2,h3,h4');
                    out.push({
                        title: h ? h.innerText.trim() : text.split('\\n')[0].trim(),
                        href,
                        text,
                    });
                }
                return out.slice(0, 40);
            }"""
        )
        seen_t: set[str] = set()
        for b in blocks:
            title = re.sub(r"\s+", " ", b["title"]).strip()
            text = re.sub(r"\s+", " ", b["text"]).strip()
            low = text.lower()
            if not title or len(title) < 5 or len(title) > 140:
                continue
            if any(x in low for x in ("winners announced", "past event", "ended", "cookie", "privacy policy", "sign in")):
                continue
            if title.lower() in seen_t:
                continue
            prize_m = re.search(r"(\$[\d,]+(?:\.\d+)?\s*[kKmM]?|\d[\d,]*\s*(?:USDC|USDT|USD|SOL|ETH))", text, re.I)
            if not prize_m:
                continue
            seen_t.add(title.lower())
            date_m = re.search(r"([A-Z][a-z]{2,8}\s+\d{1,2}(?:\s*[-–]\s*(?:[A-Z][a-z]{2,8}\s+)?\d{1,2})?,?\s*202\d)", text)
            items.append(
                make_item(
                    source_site=source_site,
                    title=title,
                    url=b["href"] or url,
                    prize_raw=prize_m.group(1),
                    deadline_iso=parse_end_date_from_range(date_m.group(1)) if date_m else None,
                    deadline_raw=date_m.group(1) if date_m else "",
                    status="open",
                    organizer=organizer,
                    description=text[:350],
                    tags=[source_site, default_category],
                    default_category=default_category,
                )
            )
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 10. ITCH.IO PRIZE GAME JAMS (Playwright DOM + Detail Prize Verification)
# ---------------------------------------------------------------------------
def fetch_itch_jams(context: BrowserContext, max_detail_checks: int = 18) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    candidates: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    page = context.new_page()
    try:
        for list_url in ("https://itch.io/jams/in-progress", "https://itch.io/jams/upcoming"):
            try:
                page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1500)
                rows = page.evaluate(
                    """() => {
                        const out = [];
                        for (const cell of document.querySelectorAll('.jam_grid_widget .jam')) {
                            const a = cell.querySelector('h3 a');
                            if (!a) continue;
                            const hostEl = cell.querySelector('.hosted_by a');
                            const timeEl = cell.querySelector('.date_format, .countdown_row [title]');
                            out.push({
                                title: (a.innerText || '').trim(),
                                url: a.href || '',
                                host: hostEl ? (hostEl.innerText || '').trim() : 'itch.io',
                                meta: (cell.innerText || '').replace(/\\s+/g, ' ').trim(),
                                date_title: timeEl ? (timeEl.getAttribute('title') || timeEl.innerText || '') : '',
                            });
                        }
                        return out;
                    }"""
                )
                for r in rows:
                    u = (r.get("url") or "").strip()
                    if not u or u in seen_urls:
                        continue
                    seen_urls.add(u)
                    candidates.append(r)
            except Exception as exc:
                print(f"  [itch.io] list warning ({list_url}): {exc}")

        # Prioritize jams with prize/cash/usd/$ hints in title/meta, then top popular ranked jams
        def priority_key(c: dict[str, str]) -> tuple[int, int]:
            blob = f"{c.get('title', '')} {c.get('meta', '')}".lower()
            has_hint = 0 if re.search(r"(\$|prize|cash|reward|usd|award|bounty)", blob) else 1
            is_ranked = 0 if "ranked" in blob else 1
            return (has_hint, is_ranked)

        candidates.sort(key=priority_key)
        checked = 0
        for cand in candidates:
            if checked >= max_detail_checks:
                break
            checked += 1
            try:
                page.goto(cand["url"], wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(700)
                detail = page.evaluate(
                    """() => {
                        const content = document.querySelector('.jam_content, .jam_body, main') || document.body;
                        const text = (content.innerText || '').trim();
                        const dates = Array.from(document.querySelectorAll('.date_format')).map(el => el.getAttribute('title') || el.innerText || '');
                        return { text: text.slice(0, 8000), dates };
                    }"""
                )
                body = detail.get("text") or ""
                if not re.search(r"(prize|cash|reward|award|1st\s+place|winner|pool)", body, flags=re.I):
                    continue
                prize_m = re.search(
                    r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?|\b[\d,]+\s*(?:USD|USDC|USDT)\b)",
                    body,
                    flags=re.I,
                )
                if not prize_m:
                    continue

                # Parse end date from itch.io date_format elements (usually [start, end])
                deadline_iso = None
                dates = detail.get("dates") or []
                for ds in reversed(dates):
                    parsed = parse_date_iso(ds)
                    if parsed:
                        deadline_iso = parsed
                        break

                items.append(
                    make_item(
                        source_site="itch.io",
                        title=cand["title"],
                        url=cand["url"],
                        prize_raw=prize_m.group(1),
                        deadline_iso=deadline_iso,
                        deadline_raw=" | ".join([d for d in dates if d][:2]),
                        status="open",
                        organizer=cand.get("host") or "itch.io",
                        description=re.sub(r"\s+", " ", body)[:320],
                        tags=["Game Dev", "Game Jam", "itch.io"],
                        default_category="Game Dev",
                        location="Online",
                    )
                )
            except Exception:
                continue
    finally:
        page.close()
    return items


# ---------------------------------------------------------------------------
# 11. GITHUB OPEN SOURCE BOUNTIES (Algora via GitHub Search API — Cash per PR)
# ---------------------------------------------------------------------------
def fetch_github_bounties(max_items: int = 15) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    q = 'is:issue is:open "💎 Bounty" "algora.io" -label:"💰 Rewarded"'
    url = f"https://api.github.com/search/issues?q={requests.utils.quote(q)}&sort=updated&order=desc&per_page=25"
    resp = requests.get(
        url,
        headers={**HTTP_HEADERS, "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    if resp.status_code != 200:
        return items

    for it in (resp.json().get("items") or []):
        if len(items) >= max_items:
            break
        issue_url = (it.get("html_url") or "").strip()
        if not issue_url or issue_url in seen_urls:
            continue
        if any(skip in issue_url.lower() for skip in ("e2e-verify", "bounty-plaza", "test-bounty")):
            continue

        title = (it.get("title") or "").strip()
        body = (it.get("body") or "")[:1500]
        labels = [str(l.get("name") or "") for l in (it.get("labels") or [])]
        if any("rewarded" in l.lower() or "paid" in l.lower() or "closed" in l.lower() for l in labels):
            continue

        blob = f"{title} {' '.join(labels)} {body}"
        m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", blob)
        if not m:
            continue
        try:
            amt = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if amt < 100 or amt > 100_000:
            continue

        repo_path = "/".join(issue_url.split("/")[3:5]) if len(issue_url.split("/")) >= 5 else "GitHub"
        seen_urls.add(issue_url)
        items.append(
            make_item(
                source_site="Algora / GitHub",
                title=f"{title} ({repo_path})",
                url=issue_url,
                prize_raw=f"${amt:,.0f}",
                prize_usd=amt,
                currency="USD",
                deadline_iso=None,
                deadline_raw="Open PR Bounty",
                status="open",
                organizer=repo_path,
                description=re.sub(r"\s+", " ", body)[:300],
                tags=["Dev Bounties", "Open Source", "Algora", *labels[:3]],
                default_category="Dev Bounties",
                posted_at=it.get("created_at"),
                location="Online",
            )
        )
    return items


# ---------------------------------------------------------------------------
# 12. DEV.TO CHALLENGES (Live Cash-Prize Writing & Dev Challenges)
# ---------------------------------------------------------------------------
def fetch_devto_challenges() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    resp = requests.get("https://dev.to/challenges", headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for a in soup.select('a[href*="/challenges/"]'):
        card_text = " ".join(a.get_text(" ", strip=True).split())
        if "live" not in card_text.lower():
            continue
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full_url = f"https://dev.to{href}" if href.startswith("/") else href
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        try:
            dr = requests.get(full_url, headers=HTTP_HEADERS, timeout=15)
            if dr.status_code != 200:
                continue
            dsoup = BeautifulSoup(dr.text, "html.parser")
            h1 = dsoup.select_one("h1")
            title = h1.get_text(" ", strip=True) if h1 else card_text[:100]
            main_el = dsoup.select_one("main, article, #main-content") or dsoup
            page_text = " ".join(main_el.get_text(" ", strip=True).split())
            prize_m = re.search(r"(\$\s*[\d,]+(?:\.\d+)?)", page_text)
            if not prize_m:
                continue
            deadline_iso = None
            dl_m = re.search(
                r"(?:due|ends?|closes?|deadline|by|through|until)\s*[:\-]?\s*([A-Z][a-z]{2,8}\s+\d{1,2}(?:st|nd|rd|th)?,?\s*202[6-7])",
                page_text,
                flags=re.I,
            )
            if dl_m:
                cand_iso = parse_date_iso(dl_m.group(1))
                if cand_iso and cand_iso > NOW_UTC.isoformat():
                    deadline_iso = cand_iso
            items.append(
                make_item(
                    source_site="DEV.to",
                    title=title,
                    url=full_url,
                    prize_raw=prize_m.group(1),
                    deadline_iso=deadline_iso,
                    deadline_raw=dl_m.group(1) if dl_m else "Live on DEV.to",
                    status="open",
                    organizer="DEV.to",
                    description=card_text[:300],
                    tags=["Writing", "DEV.to", "Developer Challenge"],
                    default_category="Writing",
                    location="Online",
                )
            )
        except Exception:
            continue
    return items


# ---------------------------------------------------------------------------
# 13. CANTINA SECURITY AUDIT COMPETITIONS (Direct HTML Scraper)
# ---------------------------------------------------------------------------
def fetch_cantina() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    resp = requests.get("https://cantina.xyz/competitions", headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for a in soup.select('a[href*="/competitions/"]'):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full_url = f"https://cantina.xyz{href}" if href.startswith("/") else href
        if full_url in seen_urls:
            continue
        txt = " ".join(a.get_text(" ", strip=True).split())
        low = txt.lower()
        if any(w in low for w in ("ended", "reviewing", "completed", "judging")):
            continue
        prize_m = re.search(r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?)", txt)
        if not prize_m:
            continue
        seen_urls.add(full_url)
        title = txt.split("$")[0].strip(" -–|") or "Cantina Security Competition"
        items.append(
            make_item(
                source_site="Cantina",
                title=title[:120],
                url=full_url,
                prize_raw=prize_m.group(1),
                deadline_iso=None,
                deadline_raw=txt[-80:],
                status="open",
                organizer="Cantina",
                description=txt[:300],
                tags=["Security", "Audit", "Cantina"],
                default_category="Security",
                location="Online",
            )
        )
    return items


# ---------------------------------------------------------------------------
# 14. HACKLIST.IO (Direct SSR HTML Scraper — #discover Opportunities)
# ---------------------------------------------------------------------------
def fetch_hacklist() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    resp = requests.get("https://hacklist.io/", headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    disc = soup.select_one("#discover")
    if not disc:
        return items

    links = disc.select(
        'a[href^="/hackathon/"], a[href^="/grant/"], a[href^="/bounty/"], a[href^="/program/"]'
    )
    for a in links:
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full_url = f"https://hacklist.io{href}"
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        title = a.get_text(" ", strip=True)
        if not title or title.lower() in ("hackathon name", "discover opportunities", "launch your hackathon"):
            continue

        card = a.find_parent("article") or a.find_parent("li") or a.parent.parent
        parts = [s.strip() for s in card.stripped_strings if s.strip()]
        full_text = " ".join(parts)

        # Organizer is usually right after title (skipping "Spotlight" / 2-letter avatar initials)
        organizer = "HackList"
        try:
            t_idx = parts.index(title)
            for p in parts[t_idx + 1 : t_idx + 4]:
                if p not in ("Spotlight", "Verified") and len(p) <= 60:
                    organizer = p
                    break
        except ValueError:
            pass

        # Description is typically the longest text segment in the card
        desc_candidates = [p for p in parts if len(p) >= 60]
        description = desc_candidates[0][:340] if desc_candidates else full_text[:340]

        # Extract prize string (segment before "Total prizes"/"Stipend" or regex fallback)
        prize_raw = ""
        for idx, p in enumerate(parts):
            if p.lower() in ("total prizes", "stipend", "grant", "bounty") and idx > 0:
                prize_raw = parts[idx - 1]
                break
        if not prize_raw:
            pm = re.search(
                r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?|\b[\d,]+\s*(?:USD|USDC|USDT|ETH|SOL)\b)",
                full_text,
                flags=re.I,
            )
            prize_raw = pm.group(1) if pm else ""

        # Extract deadline date (e.g. "Mar 31, 2027" / "Dec 17, 2026")
        deadline_iso = None
        deadline_raw = ""
        for p in parts:
            if re.match(r"^[A-Z][a-z]{2}\s+\d{1,2},\s*202[6-7]$", p):
                deadline_raw = p
                deadline_iso = parse_date_iso(p)
                break

        location = parts[-1] if parts else "Online"
        # Skip purely in-person city events if not Online/Remote/Global/Hybrid
        if location and not re.search(r"\b(online|remote|global|worldwide|hybrid|virtual)\b", f"{location} {full_text[:200]}", flags=re.I):
            if re.search(r"\b(vienna|warsaw|london|paris|berlin|san francisco|new york|austin|bangalore|mumbai|tokyo)\b", f"{title} {location}", flags=re.I):
                continue

        if href.startswith("/grant/") or href.startswith("/program/") or "fellowship" in full_text.lower():
            default_cat = "Grants"
        elif href.startswith("/bounty/"):
            default_cat = "Dev Bounties"
        elif "web3" in [p.lower() for p in parts]:
            default_cat = "Crypto"
        else:
            default_cat = "AI Build"

        tags = ["HackList"]
        for p in parts:
            if p in ("Hackathon", "Program", "Grant", "Bounty", "AI", "Web3", "Fellowship", "Gaming", "Free to enter"):
                tags.append(p)

        items.append(
            make_item(
                source_site="HackList",
                title=title,
                url=full_url,
                prize_raw=prize_raw,
                deadline_iso=deadline_iso,
                deadline_raw=deadline_raw,
                status="open",
                organizer=organizer,
                description=description,
                tags=tags,
                default_category=default_cat,
                location=location,
            )
        )
    return items


# ---------------------------------------------------------------------------
# 15. GREENROLL AI VIDEO COMPETITIONS (Direct SSR HTML — Open Contests Aggregator)
# ---------------------------------------------------------------------------
def fetch_greenroll() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    resp = requests.get("https://greenroll.app/ai-competitions", headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for a in soup.select('a[href*="/competitions/"]'):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full_url = f"https://greenroll.app{href}" if href.startswith("/") else href
        if full_url in seen_urls:
            continue
        card = a.find_parent("article") or a.find_parent("li") or a.parent.parent
        parts = [s.strip() for s in card.stripped_strings if s.strip()]
        full_text = " ".join(parts)
        # Skip closed competitions
        if any(p.lower() == "closed" for p in parts[:5]):
            continue
        prize_m = re.search(
            r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?)",
            full_text,
            flags=re.I,
        )
        if not prize_m:
            continue
        seen_urls.add(full_url)

        organizer = parts[0] if parts else "Greenroll"
        # Title is typically the link text or the 4th segment after Org | Cash | Open
        title = a.get_text(" ", strip=True)
        if not title or len(title) < 4:
            title = parts[3] if len(parts) > 3 else organizer

        deadline_iso = None
        deadline_raw = ""
        dl_m = re.search(
            r"(?:Closes|Next:)\s*([A-Z][a-z]{2,8}\s+\d{1,2},?\s*202[6-7]|202[6-7]-\d{2}-\d{2})",
            full_text,
            flags=re.I,
        )
        if dl_m:
            deadline_raw = dl_m.group(1)
            deadline_iso = parse_date_iso(deadline_raw)

        items.append(
            make_item(
                source_site="Greenroll",
                title=f"{organizer} — {title}" if organizer.lower() not in title.lower() else title,
                url=full_url,
                prize_raw=prize_m.group(1),
                deadline_iso=deadline_iso,
                deadline_raw=deadline_raw or "Open on Greenroll",
                status="open",
                organizer=organizer,
                description=full_text[:340],
                tags=["Video Contest", "AI Video", "Greenroll"],
                default_category="Video Contest",
                location="Online",
            )
        )
    return items


# ---------------------------------------------------------------------------
# 16. SANDBASE AI EVENTS & REWARDS (Direct SSR HTML — e.g. HappyWan $5,000)
# ---------------------------------------------------------------------------
def fetch_sandbase_events() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for page_url in ("https://www.sandbase.ai/", "https://www.sandbase.ai/event"):
        try:
            resp = requests.get(page_url, headers=HTTP_HEADERS, timeout=20)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.select('a[href*="/event/"]'):
                href = (a.get("href") or "").strip().split("?")[0]
                if not href or href.rstrip("/").endswith("/event"):
                    continue
                full_url = f"https://www.sandbase.ai{href}" if href.startswith("/") else href
                if full_url in seen_urls:
                    continue
                txt = " ".join(a.get_text(" ", strip=True).split())
                prize_m = re.search(r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?\s*(?:Rewards?|Prize|Pool)?)", txt, flags=re.I)
                if not prize_m:
                    continue
                # Extract largest dollar figure (e.g. $5,000 rather than $10 credits)
                all_dollars = re.findall(r"\$\s*([\d,]+(?:\.\d+)?)", txt)
                best_val = max((float(x.replace(",", "")) for x in all_dollars), default=0.0)
                if best_val < 100:
                    continue
                seen_urls.add(full_url)
                slug_name = href.rstrip("/").split("/")[-1].replace("-", " ").title()
                items.append(
                    make_item(
                        source_site="SandBase",
                        title=f"SandBase {slug_name} Video Challenge",
                        url=full_url,
                        prize_raw=f"${best_val:,.0f}",
                        prize_usd=best_val,
                        currency="USD",
                        deadline_iso=None,
                        deadline_raw="Limited-time SandBase Event",
                        status="open",
                        organizer="SandBase AI",
                        description=txt[:300],
                        tags=["Video Contest", "AI Video", "SandBase", slug_name],
                        default_category="Video Contest",
                        location="Online",
                    )
                )
        except Exception:
            continue
    return items


# ---------------------------------------------------------------------------
# 17. FLOVA AI OFFICIAL VIDEO CONTESTS (Direct SSR HTML)
# ---------------------------------------------------------------------------
def fetch_flova_events() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    # Check Flova homepage for /activity/ links + known active Flova event pages
    candidate_urls: list[str] = [
        "https://www.flova.ai/en/activity/flova-happywan-aliyun-video-creation/",
    ]
    try:
        r_home = requests.get("https://www.flova.ai/en/", headers=HTTP_HEADERS, timeout=15)
        if r_home.status_code == 200:
            for m in re.findall(r'https?://(?:www\.)?flova\.ai/en/activity/[a-zA-Z0-9_-]+/?|/en/activity/[a-zA-Z0-9_-]+/?', r_home.text):
                u = f"https://www.flova.ai{m}" if m.startswith("/") else m
                if u not in candidate_urls:
                    candidate_urls.append(u)
    except Exception:
        pass

    for url in candidate_urls[:6]:
        if url in seen_urls:
            continue
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=15)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else "Flova AI Video Contest"
            txt = " ".join(soup.get_text(" ", strip=True).split())
            all_dollars = re.findall(r"\$\s*([\d,]+(?:\.\d+)?)", txt)
            best_val = max((float(x.replace(",", "")) for x in all_dollars), default=0.0)
            if best_val < 500:
                continue
            # Find future submission deadline date (e.g. December 31, 2026)
            deadline_iso = None
            deadline_raw = ""
            for dm in re.findall(r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s*202[6-7]", txt):
                cand = parse_date_iso(dm)
                if cand and cand >= NOW_UTC.isoformat():
                    deadline_iso = cand
                    deadline_raw = dm
                    break
            if not deadline_iso:
                continue
            seen_urls.add(url)
            items.append(
                make_item(
                    source_site="Flova AI",
                    title=title[:120],
                    url=url,
                    prize_raw=f"${best_val:,.0f}",
                    prize_usd=best_val,
                    currency="USD",
                    deadline_iso=deadline_iso,
                    deadline_raw=deadline_raw,
                    status="open",
                    organizer="Flova AI",
                    description=txt[:340],
                    tags=["Video Contest", "AI Video", "Flova AI"],
                    default_category="Video Contest",
                    location="Online",
                )
            )
        except Exception:
            continue
    return items


# ---------------------------------------------------------------------------
# 18. MICROSOFT IMAGINE CUP (Direct SSR HTML)
# ---------------------------------------------------------------------------
def fetch_microsoft_imaginecup() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    try:
        resp = requests.get("https://imaginecup.microsoft.com/", headers=HTTP_HEADERS, timeout=20)
        if resp.status_code != 200:
            return items
        soup = BeautifulSoup(resp.text, "html.parser")
        txt = " ".join(soup.get_text(" ", strip=True).split())
        if "imagine cup 2027" not in txt.lower() and "imagine cup" not in txt.lower():
            return items
        prize_m = re.search(r"(\$\s*(?:250,000|250K|100,000|100K|1,000,000|1M))", txt, flags=re.I)
        if not prize_m:
            return items
        items.append(
            make_item(
                source_site="Microsoft",
                title="Microsoft Imagine Cup 2027 — Global AI & Startup Competition",
                url="https://imaginecup.microsoft.com/",
                prize_raw=prize_m.group(1),
                deadline_iso=None,
                deadline_raw="2026–2027 Season Open",
                status="open",
                organizer="Microsoft for Startups",
                description="Global startup and builder competition presented by Microsoft for Startups with cash prizes, Azure credits, and mentorship.",
                tags=["AI Build", "Microsoft", "Startup", "Global"],
                default_category="AI Build",
                location="Online",
            )
        )
    except Exception:
        pass
    return items


# ---------------------------------------------------------------------------
# 19. CRUNCHDAO ML & QUANT COMPETITIONS (Direct JSON API)
# ---------------------------------------------------------------------------
def fetch_crunchdao() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    resp = requests.get("https://api.hub.crunchdao.com/v1/competitions", headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        return items

    for c in rows:
        status = str(c.get("status") or "").upper()
        if status not in ("OPEN", "ACTIVE", "UPCOMING"):
            continue
        prize_usd = c.get("prizePoolUsd")
        prize_text = (c.get("prizePoolText") or c.get("prizePoolShortText") or "").strip()
        if not prize_usd and not prize_text:
            continue
        slug = (c.get("name") or "").strip()
        title = re.sub(r"\s+", " ", (c.get("displayName") or c.get("fullName") or slug)).strip()
        url = f"https://hub.crunchdao.com/competitions/{slug}" if slug else (c.get("url") or "https://hub.crunchdao.com/")
        end_raw = c.get("end")
        deadline_iso = parse_date_iso(end_raw) if end_raw else None
        items.append(
            make_item(
                source_site="CrunchDAO",
                title=title,
                url=url,
                prize_raw=prize_text or (f"${float(prize_usd):,.0f}" if prize_usd else ""),
                prize_usd=float(prize_usd) if isinstance(prize_usd, (int, float)) and prize_usd > 0 else None,
                currency="USD",
                deadline_iso=deadline_iso,
                deadline_raw=str(end_raw)[:10] if end_raw else "Ongoing / Weekly Rewards",
                status="open",
                organizer=c.get("hostedByName") or "CrunchDAO",
                description=(c.get("shortDescription") or prize_text)[:320],
                tags=["AI Build", "ML", "Quant", "CrunchDAO"],
                default_category="AI Build",
                location="Online",
            )
        )
    return items


# ---------------------------------------------------------------------------
# 20. HACKEREARTH HACKATHONS (Official Events JSON API + Prize Verification)
# ---------------------------------------------------------------------------
def fetch_hackerearth() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    resp = requests.get("https://www.hackerearth.com/chrome-extension/events/", headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    rows = (resp.json() or {}).get("response") or []
    for e in rows:
        if str(e.get("status") or "").upper() not in ("ONGOING", "UPCOMING"):
            continue
        if str(e.get("challenge_type") or "").lower() == "hiring":
            continue
        url = (e.get("url") or "").strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        try:
            rp = requests.get(url, headers=HTTP_HEADERS, timeout=15)
            if rp.status_code != 200:
                continue
            dollars = re.findall(r"\$\s*([\d,]+(?:\.\d+)?)", rp.text)
            best_val = max((float(x.replace(",", "")) for x in dollars), default=0.0)
            if best_val < 100:
                continue
            end_raw = e.get("end_utc_tz") or e.get("end_timestamp") or ""
            deadline_iso = parse_date_iso(end_raw) if end_raw else None
            items.append(
                make_item(
                    source_site="HackerEarth",
                    title=(e.get("title") or "").strip(),
                    url=url,
                    prize_raw=f"${best_val:,.0f}",
                    prize_usd=best_val,
                    currency="USD",
                    deadline_iso=deadline_iso,
                    deadline_raw=str(end_raw)[:16],
                    status="open",
                    organizer="HackerEarth",
                    description=(e.get("description") or f"HackerEarth {e.get('challenge_type', 'Hackathon')}")[:320],
                    tags=["AI Build", "HackerEarth", "Hackathon"],
                    default_category="AI Build",
                    location="Online",
                )
            )
        except Exception:
            continue
    return items


# ---------------------------------------------------------------------------
# 21. UNSTOP ONLINE GLOBAL USD HACKATHONS (Direct Public JSON API)
# ---------------------------------------------------------------------------
def fetch_unstop_usd(max_pages: int = 3) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()
    for page in range(1, max_pages + 1):
        url = (
            "https://unstop.com/api/public/opportunity/search-result"
            f"?opportunity=hackathons&page={page}&per_page=30&oppstatus=open"
        )
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=20)
        if resp.status_code != 200:
            break
        rows = ((resp.json() or {}).get("data") or {}).get("data") or []
        if not rows:
            break
        for x in rows:
            oid = x.get("id") or x.get("seo_url")
            if not oid or oid in seen_ids:
                continue
            seen_ids.add(oid)
            if str(x.get("region") or "").lower() != "online":
                continue
            prizes = x.get("prizes") or []
            usd_total = 0.0
            for p in prizes:
                curr = str(p.get("currency") or "").lower()
                if curr in ("fa-dollar", "usd", "$"):
                    cash = p.get("cash")
                    if isinstance(cash, (int, float)) and cash > 0:
                        usd_total += float(cash)
            if usd_total < 100:
                continue
            seo_url = (x.get("seo_url") or x.get("public_url") or "").strip()
            if seo_url and not seo_url.startswith("http"):
                seo_url = f"https://unstop.com/{seo_url.lstrip('/')}"
            org = (x.get("organisation") or {}).get("name") or "Unstop"
            end_raw = x.get("end_date") or ""
            deadline_iso = parse_date_iso(end_raw) if end_raw else None
            items.append(
                make_item(
                    source_site="Unstop",
                    title=(x.get("title") or "").strip(),
                    url=seo_url or "https://unstop.com/hackathons",
                    prize_raw=f"${usd_total:,.0f}",
                    prize_usd=usd_total,
                    currency="USD",
                    deadline_iso=deadline_iso,
                    deadline_raw=str(end_raw)[:10],
                    status="open",
                    organizer=org,
                    description=f"Global online USD hackathon by {org} on Unstop.",
                    tags=["AI Build", "Unstop", "Hackathon"],
                    default_category="AI Build",
                    location="Online",
                )
            )
    return items


def fetch_taikai(max_pages: int = 5) -> list[dict[str, Any]]:
    """Fetch active/open hackathons from TAIKAI public GraphQL API."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_utc = datetime.now(timezone.utc)
    endpoint = "https://api.taikai.network/api/graphql"

    for page in range(1, max_pages + 1):
        query = (
            f"{{ challenges(page: {page}) {{ id name slug shortDescription prize "
            "prizeCurrency { name } isClosed organization { name slug } steps { name startDate } } }"
        )
        try:
            r = requests.post(endpoint, json={"query": query}, headers=HTTP_HEADERS, timeout=15)
            if not r.ok:
                break
            challenges = (r.json().get("data") or {}).get("challenges") or []
        except Exception:
            break
        if not challenges:
            break

        for ch in challenges:
            if ch.get("isClosed"):
                continue
            cid = str(ch.get("id") or "")
            if not cid or cid in seen:
                continue
            seen.add(cid)

            title = (ch.get("name") or "").strip()
            slug = (ch.get("slug") or "").strip()
            if not title or not slug:
                continue

            org_obj = ch.get("organization") or {}
            org_name = (org_obj.get("name") or "TAIKAI").strip()
            org_slug = (org_obj.get("slug") or "").strip()
            url = f"https://taikai.network/{org_slug}/hackathons/{slug}" if org_slug else f"https://taikai.network/hackathons"

            # Determine latest deadline from steps
            deadline_iso = None
            deadline_raw = ""
            steps = ch.get("steps") or []
            future_dates: list[tuple[datetime, str]] = []
            for st in steps:
                sd = st.get("startDate")
                if not sd:
                    continue
                iso = parse_date_iso(sd)
                if iso:
                    try:
                        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
                        future_dates.append((dt, iso))
                    except Exception:
                        pass
            if future_dates:
                future_dates.sort(key=lambda t: t[0])
                # Pick latest step date (or first future submission deadline)
                latest_dt, latest_iso = future_dates[-1]
                if latest_dt < now_utc:
                    continue
                deadline_iso = latest_iso
                deadline_raw = latest_iso[:10]

            prize_val = float(ch.get("prize") or 0)
            currency = ((ch.get("prizeCurrency") or {}).get("name") or "USD").upper()
            if currency in ("EUR", "€"):
                prize_usd = round(prize_val * 1.08, 2)
                prize_raw = f"€{prize_val:,.0f}" if prize_val > 0 else "See Details"
            else:
                prize_usd = prize_val
                prize_raw = f"${prize_val:,.0f}" if prize_val > 0 else "See Details"

            desc = (ch.get("shortDescription") or f"Open hackathon by {org_name} on TAIKAI.").strip()
            low = (title + " " + desc).lower()
            default_cat = "AI Build" if any(k in low for k in ("ai", "agent", "llm", "machine learning", "genai")) else "Crypto"

            items.append(
                make_item(
                    source_site="Taikai",
                    title=title,
                    url=url,
                    prize_raw=prize_raw,
                    prize_usd=prize_usd,
                    currency="USD" if currency not in ("EUR", "€") else "EUR",
                    deadline_iso=deadline_iso,
                    deadline_raw=deadline_raw,
                    status="open",
                    organizer=org_name,
                    description=desc[:320],
                    tags=[default_cat, "Taikai", "Hackathon"],
                    default_category=default_cat,
                    location="Online",
                )
            )
    return items


def fetch_ethglobal() -> list[dict[str, Any]]:
    """Fetch upcoming online/async hackathons from ETHGlobal events page."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_utc = datetime.now(timezone.utc)

    r = requests.get("https://ethglobal.com/events", headers=HTTP_HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    for a in soup.select('a[href^="/events/"]'):
        href = (a.get("href") or "").strip()
        if not href or href in seen:
            continue
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        low = txt.lower()
        # Keep only Online / Async / Virtual hackathons (skip IRL cities & Pragma conferences)
        if "conference" in low or "pragma" in low or "irl hackathon" in low:
            continue
        if not any(k in low for k in ("online", "async", "virtual")):
            continue

        # Parse date from text (e.g. "Dec 3rd – Dec 10th, 2026" or "Feb 12 - Feb 28, 2027")
        m_date = re.search(
            r"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:st|nd|rd|th)?,?\s+202[6-9])",
            txt,
            re.I,
        )
        # Prefer the LAST date match (end date of range)
        all_dates = re.findall(
            r"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:st|nd|rd|th)?,?\s+202[6-9])",
            txt,
            re.I,
        )
        deadline_iso = None
        deadline_raw = ""
        if all_dates:
            deadline_raw = all_dates[-1]
            deadline_iso = parse_date_iso(deadline_raw)
            if deadline_iso:
                try:
                    dt = datetime.fromisoformat(deadline_iso.replace("Z", "+00:00"))
                    if dt < now_utc:
                        continue
                except Exception:
                    pass
        elif not any(y in txt for y in ("2026", "2027", "2028")):
            continue

        seen.add(href)
        # Extract clean title (strip date/trailing labels)
        title = re.split(
            r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d",
            txt,
            maxsplit=1,
            flags=re.I,
        )[0].strip(" -–—·|")
        if len(title) < 4:
            title = href.split("/")[-1].replace("-", " ").title()
        if "ethglobal" not in title.lower():
            title = f"ETHGlobal {title}"

        default_cat = "AI Build" if any(k in low for k in ("ai", "agent")) else "Crypto"
        items.append(
            make_item(
                source_site="ETHGlobal",
                title=title,
                url=f"https://ethglobal.com{href}",
                prize_raw="$50,000+ (ETHGlobal Pool)",
                prize_usd=50000.0,
                currency="USD",
                deadline_iso=deadline_iso,
                deadline_raw=deadline_raw,
                status="open",
                organizer="ETHGlobal",
                description=f"Global online hackathon by ETHGlobal ({txt[:180]}).",
                tags=[default_cat, "ETHGlobal", "Online Hackathon"],
                default_category=default_cat,
                location="Online",
            )
        )
    return items


def fetch_curious_refuge(max_events: int = 12) -> list[dict[str, Any]]:
    """Fetch active global AI film/video contests listed on Curious Refuge."""
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    now_utc = datetime.now(timezone.utc)

    r = requests.get("https://curiousrefuge.com/ai-contests", headers=HTTP_HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    event_links: list[tuple[str, str]] = []
    for a in soup.select('a[href^="/all-events/"]'):
        href = (a.get("href") or "").strip()
        if not href or href in seen_urls:
            continue
        txt = a.get_text(" ", strip=True)
        if not txt or txt.lower().startswith("read more"):
            continue
        seen_urls.add(href)
        event_links.append((txt, f"https://curiousrefuge.com{href}"))

    for title, url in event_links[:max_events]:
        try:
            dr = requests.get(url, headers=HTTP_HEADERS, timeout=15)
            if not dr.ok:
                continue
            dsoup = BeautifulSoup(dr.text, "html.parser")
            h1 = dsoup.select_one("h1")
            if h1 and len(h1.get_text(" ", strip=True)) > 4:
                title = h1.get_text(" ", strip=True)
            else:
                og_t = dsoup.select_one('meta[property="og:title"]')
                if og_t and og_t.get("content"):
                    title = str(og_t.get("content")).split("—")[0].split("|")[0].strip()
            main = dsoup.select_one("main") or dsoup.body
            body_text = re.sub(r"\s+", " ", main.get_text(" ", strip=True)) if main else ""
        except Exception:
            continue

        # Parse deadline date ("until January 7th, 2027" or event header date)
        m_until = re.search(
            r"(?:open until|deadline[:\s]+|closes[:\s]+|ends[:\s]+)"
            r"([A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,?\s+202[6-9])",
            body_text,
            re.I,
        )
        m_any = re.search(
            r"((?:January|February|March|April|May|June|July|August|September|October|November|December)"
            r"\s+\d{1,2}(?:st|nd|rd|th)?,?\s+202[6-9])",
            body_text,
            re.I,
        )
        deadline_raw = (m_until.group(1) if m_until else (m_any.group(1) if m_any else "")).strip()
        deadline_iso = parse_date_iso(deadline_raw) if deadline_raw else None
        if deadline_iso:
            try:
                dt = datetime.fromisoformat(deadline_iso.replace("Z", "+00:00"))
                if dt < now_utc:
                    continue
            except Exception:
                pass
        else:
            continue

        # Parse prize amount if mentioned (e.g. "$50,000", "$10K", "$5,000")
        prize_usd = 0.0
        for m_p in re.finditer(r"\$\s*([\d,]+(?:\.\d+)?)\s*([KkMm])?", body_text):
            try:
                val = float(m_p.group(1).replace(",", ""))
                suf = (m_p.group(2) or "").lower()
                if suf == "k":
                    val *= 1_000
                elif suf == "m":
                    val *= 1_000_000
                if 100 <= val <= 10_000_000 and val > prize_usd:
                    prize_usd = val
            except Exception:
                pass
        prize_raw = f"${prize_usd:,.0f}" if prize_usd > 0 else "Cash Prizes & Awards"
        if prize_usd <= 0 and any(k in body_text.lower() for k in ("cash prize", "prize pool", "awards", "prize")):
            prize_usd = 1000.0

        # Clean summary snippet
        snippet = re.sub(r"^Back to All Events\s*", "", body_text)[:280].strip()

        items.append(
            make_item(
                source_site="Curious Refuge",
                title=title,
                url=url,
                prize_raw=prize_raw,
                prize_usd=prize_usd,
                currency="USD",
                deadline_iso=deadline_iso,
                deadline_raw=deadline_raw,
                status="open",
                organizer="Curious Refuge",
                description=snippet or f"Global AI film & video competition listed on Curious Refuge: {title}.",
                tags=["Video Contest", "AI Film", "Curious Refuge"],
                default_category="Video Contest",
                location="Online",
            )
        )
    return items


def fetch_free_training_programs() -> list[dict[str, Any]]:
    """Fetch & verify live global free developer training, certification, and cloud/GPU credit programs."""
    catalog = [
        {
            "source_site": "AMD Developer",
            "title": "AMD Developer Cloud & ROCm AI Developer Program",
            "url": "https://www.amd.com/en/developer/resources/cloud-access/amd-developer-cloud.html",
            "prize_raw": "Free GPU Credits & Training",
            "organizer": "AMD",
            "description": "Program global gratis dari AMD Developer: akses AMD Instinct GPU cloud credits, workshop ROCm/AI, dan materi training developer resmi.",
            "tags": ["Free Training", "AMD", "GPU Credits", "ROCm"],
        },
        {
            "source_site": "AWS Training",
            "title": "AWS Skill Builder — Free Cloud & Generative AI Training + Exam Prep",
            "url": "https://aws.amazon.com/training/digital/",
            "prize_raw": "Free Courses & Cert Prep",
            "organizer": "AWS",
            "description": "600+ kursus digital gratis resmi AWS (Cloud, Generative AI, Bedrock, Serverless), AWS Cloud Quest, dan persiapan sertifikasi global.",
            "tags": ["Free Training", "AWS", "Cloud", "AI"],
        },
        {
            "source_site": "AWS Educate",
            "title": "AWS Educate — Free Self-Paced Cloud & AI Labs + Digital Badges",
            "url": "https://aws.amazon.com/education/awseducate/",
            "prize_raw": "Free Labs & Badges",
            "organizer": "AWS",
            "description": "Pelatihan cloud & AI gratis terbuka global tanpa kartu kredit, dilengkapi hands-on labs dan digital badge resmi dari Amazon Web Services.",
            "tags": ["Free Training", "AWS", "Hands-On Labs"],
        },
        {
            "source_site": "Google Cloud",
            "title": "Google Cloud Skills Boost & Cloud Arcade (Free Labs, Badges & Swag)",
            "url": "https://www.cloudskillsboost.google/",
            "prize_raw": "Free Labs, Badges & Perks",
            "organizer": "Google Cloud",
            "description": "Program pelatihan resmi Google Cloud & Gemini/Vertex AI gratis (termasuk Cloud Arcade & Study Jams) dengan skill badges dan poin hadiah/perks.",
            "tags": ["Free Training", "Google Cloud", "Gemini", "Vertex AI"],
        },
        {
            "source_site": "Microsoft Learn",
            "title": "Microsoft Learn — Free Azure, AI Skills & Applied Skills Credentials",
            "url": "https://learn.microsoft.com/en-us/training/",
            "prize_raw": "Free Credentials & Challenges",
            "organizer": "Microsoft",
            "description": "Jalur belajar gratis resmi Microsoft Learn (Azure AI, Copilot, GitHub, Python) plus kredensial Applied Skills gratis & Cloud Skills Challenge berkala.",
            "tags": ["Free Training", "Microsoft Azure", "AI", "Cert"],
        },
        {
            "source_site": "NVIDIA DLI",
            "title": "NVIDIA Deep Learning Institute (DLI) — Free Self-Paced AI & GPU Courses",
            "url": "https://www.nvidia.com/en-us/training/self-paced-courses/",
            "prize_raw": "Free AI Courses & Certs",
            "organizer": "NVIDIA",
            "description": "Kursus self-paced gratis dari NVIDIA DLI mencakup Generative AI, LLM, RAG, CUDA, dan Robotics beserta sertifikat kompetensi resmi.",
            "tags": ["Free Training", "NVIDIA", "LLM", "CUDA"],
        },
        {
            "source_site": "Hugging Face",
            "title": "Hugging Face Learn — Free LLM, AI Agents, MCP & Diffusion Courses",
            "url": "https://huggingface.co/learn",
            "prize_raw": "Free Courses + Official Cert",
            "organizer": "Hugging Face",
            "description": "Kursus open-source gratis berstandar industri (LLM Course, AI Agents Course, MCP Course, Deep RL, Diffusion) dengan sertifikat resmi Hugging Face.",
            "tags": ["Free Training", "Hugging Face", "AI Agents", "MCP"],
        },
        {
            "source_site": "Oracle University",
            "title": "Oracle University — Free OCI & Generative AI Training / Cert Programs",
            "url": "https://education.oracle.com/learning-explorer",
            "prize_raw": "Free Training & Cert Promos",
            "organizer": "Oracle",
            "description": "Pelatihan gratis Oracle Cloud Infrastructure (OCI), Generative AI, dan Database — sering membuka program Race to Certification dengan voucher ujian gratis.",
            "tags": ["Free Training", "Oracle", "Cloud", "Cert"],
        },
        {
            "source_site": "DeepLearning.AI",
            "title": "DeepLearning.AI — Free Short Courses (Agents, RAG, Fine-Tuning & AI Coding)",
            "url": "https://www.deeplearning.ai/short-courses/",
            "prize_raw": "Free Short Courses",
            "organizer": "DeepLearning.AI",
            "description": "Puluhan kursus praktis gratis kolaborasi langsung dengan OpenAI, Anthropic, Google, LangChain, dan CrewAI untuk membangun aplikasi AI modern.",
            "tags": ["Free Training", "AI Agents", "LLM", "RAG"],
        },
        {
            "source_site": "MongoDB University",
            "title": "MongoDB University — Free Developer Courses & Certification Prep",
            "url": "https://learn.mongodb.com/",
            "prize_raw": "Free Courses & Cert Prep",
            "organizer": "MongoDB",
            "description": "Kursus gratis resmi MongoDB (Atlas Vector Search, AI Apps, Node.js, Python) lengkap dengan lab interaktif dan jalur sertifikasi developer.",
            "tags": ["Free Training", "MongoDB", "Vector Search", "Backend"],
        },
        {
            "source_site": "GitHub Skills",
            "title": "GitHub Skills — Free Interactive Git, Actions & Copilot Courses",
            "url": "https://skills.github.com/",
            "prize_raw": "Free Interactive Courses",
            "organizer": "GitHub",
            "description": "Pelatihan interaktif langsung di repositori GitHub secara gratis: CI/CD GitHub Actions, Copilot, Security, dan kolaborasi open-source.",
            "tags": ["Free Training", "GitHub", "CI/CD", "DevOps"],
        },
    ]

    items: list[dict[str, Any]] = []
    for entry in catalog:
        # Lightweight HEAD/GET liveness check (never blocks pipeline if one vendor times out)
        live_ok = True
        try:
            r = requests.head(entry["url"], headers=HTTP_HEADERS, timeout=8, allow_redirects=True)
            if r.status_code >= 500:
                live_ok = False
        except Exception:
            live_ok = True  # Keep official evergreen URL even on transient timeout

        if not live_ok:
            continue

        items.append(
            make_item(
                source_site=entry["source_site"],
                title=entry["title"],
                url=entry["url"],
                prize_raw=entry["prize_raw"],
                prize_usd=0.0,
                currency="USD",
                deadline_iso=None,
                deadline_raw="Open / Rolling",
                status="open",
                organizer=entry["organizer"],
                description=entry["description"],
                tags=entry["tags"],
                default_category="Free Training",
                location="Online",
            )
        )
    return items


def fetch_mlcontests() -> list[dict[str, Any]]:
    """Fetch active global ML/AI USD prize competitions from MLContests JSON feed."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_utc = datetime.now(timezone.utc)

    r = requests.get(
        "https://raw.githubusercontent.com/mlcontests/mlcontests.github.io/master/competitions.json",
        headers=HTTP_HEADERS,
        timeout=20,
    )
    r.raise_for_status()
    comps = (r.json() or {}).get("data") or []

    for c in comps:
        url = re.sub(r"[?&]ref=mlcontests\b", "", (c.get("url") or "").strip()).rstrip("?&")
        title = (c.get("name") or "").strip()
        if not url or not title or url in seen:
            continue
        prize_raw = str(c.get("prize") or "").strip()
        if "$" not in prize_raw:
            continue
        m_p = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?", prize_raw)
        if not m_p:
            continue
        prize_usd = float(m_p.group(1).replace(",", ""))
        suf = (m_p.group(2) or "").lower()
        if suf == "k":
            prize_usd *= 1_000
        elif suf == "m":
            prize_usd *= 1_000_000
        if prize_usd <= 0:
            continue

        dl_raw = str(c.get("deadline") or "").strip()
        dl_iso = parse_date_iso(dl_raw) if dl_raw else None
        if not dl_iso:
            continue
        try:
            dt = datetime.fromisoformat(dl_iso.replace("Z", "+00:00"))
            if dt < now_utc:
                continue
        except Exception:
            continue

        seen.add(url)
        platform = (c.get("platform") or "MLContests").strip()
        sponsor = (c.get("sponsor") or platform).strip()
        tags = list(c.get("tags") or []) + ["MLContests", platform]
        note = (c.get("note") or f"Global ML/AI competition on {platform} sponsored by {sponsor}.").strip()

        items.append(
            make_item(
                source_site=platform,
                title=title,
                url=url,
                prize_raw=f"${prize_usd:,.0f}",
                prize_usd=prize_usd,
                currency="USD",
                deadline_iso=dl_iso,
                deadline_raw=dl_raw,
                status="open",
                organizer=sponsor,
                description=note[:320],
                tags=tags[:6],
                default_category="AI Build",
                location="Online",
            )
        )
    return items


def fetch_metaculus(max_days_ahead: int = 365) -> list[dict[str, Any]]:
    """Fetch active USD prize forecasting & AI-bot tournaments from Metaculus public API."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc + timedelta(days=max_days_ahead)

    r = requests.get(
        "https://www.metaculus.com/api/projects/tournaments/?limit=60",
        headers=HTTP_HEADERS,
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    tournaments = data.get("results", data) if isinstance(data, dict) else data

    for t in tournaments or []:
        slug = (t.get("slug") or "").strip()
        title = (t.get("name") or "").strip()
        if not slug or not title or slug in seen:
            continue
        try:
            prize_usd = float(t.get("prize_pool") or 0)
        except Exception:
            prize_usd = 0.0
        if prize_usd <= 0:
            continue

        close_raw = str(t.get("close_date") or "").strip()
        dl_iso = parse_date_iso(close_raw) if close_raw else None
        if dl_iso:
            try:
                dt = datetime.fromisoformat(dl_iso.replace("Z", "+00:00"))
                if dt < now_utc or dt > cutoff_utc:
                    continue
            except Exception:
                continue
        else:
            continue

        seen.add(slug)
        url = f"https://www.metaculus.com/tournament/{slug}/"
        desc = clean_html(t.get("subtitle") or t.get("description") or "")
        if not desc:
            desc = f"Global USD forecasting tournament on Metaculus with ${prize_usd:,.0f} prize pool."
        low = (title + " " + desc).lower()
        default_cat = "AI Build" if any(k in low for k in ("bot", "ai ", "llm", "agent", "futureeval")) else "Writing"

        items.append(
            make_item(
                source_site="Metaculus",
                title=title,
                url=url,
                prize_raw=f"${prize_usd:,.0f}",
                prize_usd=prize_usd,
                currency="USD",
                deadline_iso=dl_iso,
                deadline_raw=close_raw[:10],
                status="open",
                organizer="Metaculus",
                description=desc[:320],
                tags=["Metaculus", "Forecasting", default_cat],
                default_category=default_cat,
                location="Online",
            )
        )
    return items


def fetch_hn_hackathons(days_back: int = 21) -> list[dict[str, Any]]:
    """Fetch recent startup AI hackathons & prize challenges from Hacker News Algolia API."""
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    since_ts = int((datetime.now(timezone.utc) - timedelta(days=days_back)).timestamp())

    queries = [
        ("AI hackathon", "AI Build"),
        ("hackathon prize", "AI Build"),
        ("bug bounty contest", "Security"),
        ("open source bounty", "Dev Bounties"),
    ]
    for q, default_cat in queries:
        try:
            r = requests.get(
                "https://hn.algolia.com/api/v1/search_by_date",
                params={
                    "query": q,
                    "tags": "story",
                    "numericFilters": f"created_at_i>{since_ts}",
                    "hitsPerPage": 15,
                },
                headers=HTTP_HEADERS,
                timeout=12,
            )
            if not r.ok:
                continue
            hits = (r.json() or {}).get("hits") or []
        except Exception:
            continue

        for h in hits:
            title = (h.get("title") or "").strip()
            url = (h.get("url") or "").strip()
            if not title or not url or url in seen_urls:
                continue
            story_txt = f"{title} {clean_html(h.get('story_text') or '')}"
            if not re.search(r"(\$\s*[\d,]+|\b[\d,]+\s*(?:USD|USDC)\b)", story_txt, re.I):
                continue
            if not re.search(r"\b(hackathon|buildathon|bounty|contest|challenge|competition|grant)\b", story_txt, re.I):
                continue
            seen_urls.add(url)
            m_p = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?", story_txt)
            prize_usd = 0.0
            if m_p:
                prize_usd = float(m_p.group(1).replace(",", ""))
                if (m_p.group(2) or "").lower() == "k":
                    prize_usd *= 1_000
                elif (m_p.group(2) or "").lower() == "m":
                    prize_usd *= 1_000_000
            if prize_usd < 100 or prize_usd > 10_000_000:
                continue

            items.append(
                make_item(
                    source_site="Hacker News",
                    title=title[:130],
                    url=url,
                    prize_raw=f"${prize_usd:,.0f}",
                    prize_usd=prize_usd,
                    currency="USD",
                    deadline_iso=None,
                    deadline_raw="",
                    status="open",
                    organizer="Hacker News Discovery",
                    description=f"Discovered on Hacker News: {story_txt[:260]}",
                    tags=["Hacker News", default_cat],
                    default_category=default_cat,
                    location="Online",
                )
            )
    return items


def fetch_agentdeadlines() -> list[dict[str, Any]]:
    """Fetch curated active Online/Hybrid AI competitions & hackathons from agentdeadlines.com."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_utc = datetime.now(timezone.utc)

    r = requests.get("https://agentdeadlines.com/ai-competitions", headers=HTTP_HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    for a in soup.find_all("a", href=True):
        if "Apply" not in a.get_text(" ", strip=True):
            continue
        url = (a.get("href") or "").strip()
        if not url.startswith("http") or url in seen:
            continue
        parent = a.find_parent(["article", "li", "tr", "div"])
        for _ in range(3):
            if parent and ("$" in parent.get_text() or "S$" in parent.get_text()):
                break
            if parent and parent.parent:
                parent = parent.parent
        raw_text = re.sub(r"\s+", " ", parent.get_text(" | ", strip=True)) if parent else ""
        if not raw_text or len(raw_text) > 700:
            continue
        # Skip purely in-person competitions
        if re.search(r"\|\s*In-person\s*\|", raw_text, re.I) and not re.search(r"\b(Online|Hybrid)\b", raw_text, re.I):
            continue

        # Parse prize (USD only, skip non-USD like S$ unless $ USD)
        prize_usd = 0.0
        prize_raw = ""
        m_p = re.search(r"(?<![A-Za-z])(\$\s*[\d,]+(?:\.\d+)?\s*[kKmM]?)", raw_text)
        if m_p:
            prize_raw = m_p.group(1).strip()
            m_num = re.search(r"([\d,]+(?:\.\d+)?)\s*([kKmM])?", prize_raw)
            if m_num:
                prize_usd = float(m_num.group(1).replace(",", ""))
                suf = (m_num.group(2) or "").lower()
                if suf == "k":
                    prize_usd *= 1_000
                elif suf == "m":
                    prize_usd *= 1_000_000
        if prize_usd <= 0:
            continue

        # Parse deadline
        dl_m = re.search(
            r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s*202[6-7])\b",
            raw_text,
            re.I,
        )
        dl_raw = dl_m.group(1) if dl_m else ""
        dl_iso = parse_date_iso(dl_raw) if dl_raw else None
        if dl_iso:
            try:
                if datetime.fromisoformat(dl_iso.replace("Z", "+00:00")) < now_utc:
                    continue
            except Exception:
                continue

        # Extract clean title & organizer from pipe-delimited card text
        parts = [p.strip() for p in raw_text.split("|") if p.strip()]
        # Drop leading countdown tokens like 'D-', '17', 'Later', '1'
        while parts and re.match(r"^(?:D-?|Later|\d+)$", parts[0], re.I):
            parts.pop(0)
        if not parts:
            continue
        title = parts[0][:130]
        organizer = parts[1][:80] if len(parts) > 1 else "AgentDeadlines"
        desc_parts = [p for p in parts[2:] if p not in ("·", "#", "Apply →") and not p.startswith("#")]
        desc = " ".join(desc_parts)[:320]
        low = f"{title} {desc}".lower()
        cat = "Video Contest" if any(k in low for k in ("ai film", "ai-video", "chroma awards", "music video")) else "AI Build"

        from urllib.parse import urlparse
        host = (urlparse(url).netloc or "").lower().removeprefix("www.")
        platform = "AgentDeadlines"
        for dom, label in (
            ("devpost.com", "Devpost"),
            ("kaggle.com", "Kaggle"),
            ("zindi.world", "Zindi"),
            ("hackster.io", "Hackster.io"),
            ("dorahacks.io", "DoraHacks"),
            ("chromaawards.com", "Chroma Awards"),
            ("hackmas.dev", "Hackmas"),
        ):
            if host == dom or host.endswith("." + dom):
                platform = label
                break

        seen.add(url)
        items.append(
            make_item(
                source_site=platform,
                title=title,
                url=url,
                prize_raw=prize_raw,
                prize_usd=prize_usd,
                currency="USD",
                deadline_iso=dl_iso,
                deadline_raw=dl_raw,
                status="open",
                organizer=organizer,
                description=desc or f"Active online AI competition listed on AgentDeadlines ({platform}).",
                tags=["AgentDeadlines", platform, cat],
                default_category=cat,
                location="Hybrid" if "hybrid" in raw_text.lower() else "Online",
            )
        )
    return items


def fetch_ainave(max_events: int = 16) -> list[dict[str, Any]]:
    """Fetch active Online AI hackathons from ainave.com/events/hackathons/online."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_utc = datetime.now(timezone.utc)

    r = requests.get("https://ainave.com/events/hackathons/online", headers=HTTP_HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    detail_urls: list[tuple[str, str]] = []
    skip_slugs = {"online", "EU", "NA", "AS", "AF", "OC", "SA"}
    for a in soup.select("a[href^='/events/hackathons/']"):
        href = (a.get("href") or "").split("?")[0].split("#")[0].rstrip("/")
        slug = href.rsplit("/", 1)[-1]
        if not slug or slug in skip_slugs:
            continue
        full = f"https://ainave.com{href}"
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        if full in seen or len(title) < 4:
            continue
        if title.lower().startswith(("live now", "mon,", "tue,", "wed,", "thu,", "fri,", "sat,", "sun,")):
            continue
        seen.add(full)
        detail_urls.append((full, title))

    for detail_url, title in detail_urls[:max_events]:
        try:
            dr = requests.get(detail_url, headers=HTTP_HEADERS, timeout=12)
            if dr.status_code != 200:
                continue
            dsoup = BeautifulSoup(dr.text, "html.parser")
            txt = re.sub(r"\s+", " ", dsoup.get_text(" ", strip=True))
        except Exception:
            continue

        # Must mention a USD prize amount
        prize_usd = 0.0
        prize_raw = ""
        for num_s, mult in re.findall(r"\$\s*([\d,]+(?:\.\d+)?)(?:[ \t]*([kKmM])\b)?", txt):
            try:
                val = float(num_s.replace(",", ""))
                if mult and mult.lower() == "k":
                    val *= 1_000
                elif mult and mult.lower() == "m":
                    val *= 1_000_000
                if 100 <= val <= 2_000_000 and val > prize_usd:
                    prize_usd = val
                    prize_raw = f"${val:,.0f}"
            except ValueError:
                continue
        if prize_usd <= 0:
            continue

        # Parse external registration URL if available (prefer Devpost/official site over AINave wrapper)
        reg_url = detail_url
        for a in dsoup.find_all("a", href=True):
            h = (a.get("href") or "").strip()
            if h.startswith("http") and "ainave.com" not in h and any(
                k in a.get_text(" ", strip=True).lower() or k in h.lower()
                for k in ("register", "visit", "website", "devpost", "dorahacks", "lu.ma", "luma.com")
            ):
                reg_url = re.sub(r"[?&]ref=ainave\b", "", h).rstrip("?&")
                break

        # Parse future deadline date
        date_matches = re.findall(
            r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,?\s*202[6-7])?",
            txt,
        )
        future_dts = []
        for dm in date_matches[:20]:
            cand = dm if re.search(r"202[6-7]", dm) else f"{dm}, {now_utc.year + (1 if now_utc.month == 12 and dm.lower().startswith('jan') else 0)}"
            iso = parse_date_iso(cand)
            if iso:
                try:
                    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
                    if dt >= now_utc:
                        future_dts.append((dt, iso, dm))
                except Exception:
                    pass
        if not future_dts:
            continue
        future_dts.sort(key=lambda x: x[0])
        dl_iso = future_dts[-1][1]
        dl_raw = future_dts[-1][2]

        items.append(
            make_item(
                source_site="AINave",
                title=title[:130],
                url=reg_url,
                prize_raw=prize_raw,
                prize_usd=prize_usd,
                currency="USD",
                deadline_iso=dl_iso,
                deadline_raw=dl_raw,
                status="open",
                organizer="AINave",
                description=txt[:300],
                tags=["AINave", "AI Build", "Hackathon"],
                default_category="AI Build",
                location="Online",
            )
        )
    return items


def run_all() -> dict[str, Any]:
    all_items: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}

    print("[Jalur A] Starting Web & API Scraper...")

    # Fast direct APIs first
    for name, fn in [
        ("Devpost", fetch_devpost),
        ("Superteam Earn", fetch_superteam),
        ("Superteam Grants", fetch_superteam_grants),
        ("HackList", fetch_hacklist),
        ("AgentDeadlines AI", fetch_agentdeadlines),
        ("AINave AI Hackathons", fetch_ainave),
        ("MLContests AI/ML", fetch_mlcontests),
        ("Metaculus Forecasting", fetch_metaculus),
        ("Hacker News Radar", fetch_hn_hackathons),
        ("Greenroll AI Video", fetch_greenroll),
        ("Curious Refuge AI Film", fetch_curious_refuge),
        ("Free Global Training & Certs", fetch_free_training_programs),
        ("SandBase AI Events", fetch_sandbase_events),
        ("Flova AI Contests", fetch_flova_events),
        ("Microsoft Imagine Cup", fetch_microsoft_imaginecup),
        ("CrunchDAO ML/Quant", fetch_crunchdao),
        ("HackerEarth", fetch_hackerearth),
        ("Unstop USD Online", fetch_unstop_usd),
        ("TAIKAI GraphQL", fetch_taikai),
        ("ETHGlobal Online", fetch_ethglobal),
        ("Algora / GitHub Bounties", fetch_github_bounties),
        ("DEV.to Challenges", fetch_devto_challenges),
        ("Cantina Security", fetch_cantina),
        ("Sherlock", fetch_sherlock),
        ("Zindi", fetch_zindi),
        ("DrivenData", fetch_drivendata),
    ]:
        try:
            res = fn()
            all_items.extend(res)
            summary[name] = {"count": len(res), "status": "ok"}
            print(f"  [OK] {name}: {len(res)} items")
        except Exception as exc:
            summary[name] = {"count": 0, "status": f"error: {exc}"}
            print(f"  [ERR] {name}: {exc}")

    # Shared Chrome Playwright session for API-intercept + DOM sites
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(user_agent=HTTP_HEADERS["User-Agent"])
        try:
            browser_jobs = [
                ("DoraHacks", lambda: fetch_dorahacks(context, max_pages=6)),
                ("Kaggle", lambda: fetch_kaggle(context)),
                ("HeroX", lambda: fetch_herox(context, max_pages=8)),
                ("Code4rena", lambda: fetch_code4rena(context)),
                (
                    "Immunefi",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="Immunefi",
                        url="https://immunefi.com/audit-competitions/",
                        default_category="Security",
                        organizer="Immunefi",
                    ),
                ),
                ("AIcrowd", lambda: fetch_aicrowd(context)),
                ("Higgsfield", lambda: fetch_higgsfield(context)),
                ("lablab.ai", lambda: fetch_lablab(context, max_events=20)),
                ("MLH", lambda: fetch_mlh(context)),
                ("itch.io Game Jams", lambda: fetch_itch_jams(context)),
                (
                    "Encode Club",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="Encode Club",
                        url="https://www.encode.club/hackathons",
                        default_category="AI Build",
                        organizer="Encode Club",
                    ),
                ),
                (
                    "AKINDO",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="AKINDO",
                        url="https://app.akindo.io/hackathons",
                        default_category="Crypto",
                        organizer="AKINDO",
                    ),
                ),
                (
                    "Colosseum",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="Colosseum",
                        url="https://colosseum.com/",
                        default_category="Crypto",
                        organizer="Colosseum",
                    ),
                ),
                (
                    "ElevenLabs",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="ElevenLabs",
                        url="https://hacks.elevenlabs.io/",
                        default_category="Video Contest",
                        organizer="ElevenLabs",
                    ),
                ),
                (
                    "Runway",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="Runway",
                        url="https://aif.runwayml.com/",
                        default_category="Video Contest",
                        organizer="Runway",
                    ),
                ),
                (
                    "ETHGlobal",
                    lambda: fetch_generic_dom(
                        context,
                        source_site="ETHGlobal",
                        url="https://ethglobal.com/events",
                        default_category="Crypto",
                        organizer="ETHGlobal",
                    ),
                ),
            ]
            for name, fn in browser_jobs:
                try:
                    res = fn()
                    all_items.extend(res)
                    summary[name] = {"count": len(res), "status": "ok"}
                    print(f"  [OK] {name}: {len(res)} items")
                except Exception as exc:
                    summary[name] = {"count": 0, "status": f"error: {exc}"}
                    print(f"  [ERR] {name}: {exc}")
        finally:
            browser.close()

    output = {
        "fetched_at": NOW_UTC.isoformat(),
        "total_raw": len(all_items),
        "sources_summary": summary,
        "items": all_items,
    }
    RAW_WEB_PATH.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Jalur A] Saved {len(all_items)} raw web items -> {RAW_WEB_PATH.name}")
    return output


if __name__ == "__main__":
    run_all()
