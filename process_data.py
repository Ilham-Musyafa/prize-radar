"""
Prize Radar — Filter, Deduplikasi, Klasifikasi & History Tracking (process_data.py)

Combines raw_web.json and raw_x.json, applies strict USD & global-only filtering,
classifies into [AI Build | Video Contest | Crypto], deduplicates across Web & X,
tracks new items via history.json ("is_new": true), sorts by nearest deadline,
and writes data.json + data.js (for zero-CORS local file:// dashboard loading).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dateutil import parser as dateparser

BASE_DIR = Path(__file__).resolve().parent
RAW_WEB_PATH = BASE_DIR / "raw_web.json"
RAW_X_PATH = BASE_DIR / "raw_x.json"
RAW_SEARCH_PATH = BASE_DIR / "raw_search.json"
HISTORY_PATH = BASE_DIR / "history.json"
DATA_JSON_PATH = BASE_DIR / "data.json"
DATA_JS_PATH = BASE_DIR / "data.js"

NOW_UTC = datetime.now(timezone.utc)

# Conservative USD reference rates for token/foreign prize estimation
TOKEN_TO_USD = {
    "USD": 1.0,
    "USDC": 1.0,
    "USDT": 1.0,
    "USDG": 1.0,
    "PYUSD": 1.0,
    "DAI": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "SOL": 150.0,
    "ETH": 2500.0,
    "BTC": 90000.0,
}

# Patterns that MUST be excluded (Indonesian local competitions)
INDONESIA_REJECT_PATTERNS = [
    r"\b(?:rp\.?\s*\d|idr\s*\d|\d+\s*idr|\d+\s*rupiah|rupiah)\b",
    r"\b(?:khusus\s+wni|warga\s+negara\s+indonesia|mahasiswa\s+indonesia|pelajar\s+indonesia)\b",
    r"\b(?:se-?indonesia|nasional\s+indonesia|lomba\s+nasional|kompetisi\s+nasional)\b",
    r"\b(?:kemkominfo|kominfo|kemdikbud|bumn|bem\s+[a-z]+|hima\s+[a-z]+)\b",
    r"\b(?:universitas\s+indonesia|institut\s+teknologi\s+bandung|ugm|binus|telkom\s+university|unpad|undip|ub\s+malang)\b",
    r"\b(?:hadiah\s+jutaan|total\s+hadiah\s+rp|pendaftaran\s+gratis\s+wni)\b",
]

# Patterns for spam / non-active competition tweets
SPAM_OR_INACTIVE_PATTERNS = [
    r"\bwinners?\s+(?:are\s+)?announced\b",
    r"\b(?:meet|presenting|announce)\s+the\s+winners?\b",
    r"\bthe\s+winners?\s+of\s+(?:the\s+)?\b",
    r"\bcongrat(?:s|ulations)\s+to\s+(?:all\s+)?(?:the\s+)?winners?\b",
    r"\b(?:i|we)\s+(?:just\s+)?(?:won|submitted|built\s+this\s+for|sent\s+in)\b",
    r"\brecently\s+won\b",
    r"\bplaced\s+(?:1st|2nd|3rd)\b",
    r"\bcheck\s+out\s+(?:my|our)\s+(?:submission|entry|project)\b",
    r"\b(?:retweet|rt)\s+(?:and|&)\s+(?:follow|like)\b",
    r"\b(?:claim\s+your\s+airdrop|free\s+airdrop|presale\s+live|whitelist\s+spot|mint\s+now)\b",
    r"\b(?:throwback|recap\s+of\s+last|was\s+a\s+huge\s+success)\b",
    r"\b(?:top\s+\d+\s+crypto\s*&\s*web3\s+updates|morning\s+money\s+roundup|i['’]m\s+thinking\s+about\s+organizing)\b",
    r"\b(?:colosseum\s+fund\s+i|products\s+launched|powers\s+crypto['’]s\s+premier)\b",
    # Voting-only / judging-phase posts (submission already closed)
    r"\b(?:people['’]s\s+vote\s+is\s+live|how\s+to\s+vote|voting\s+is\s+(?:now\s+)?(?:live|open))\b",
    # Multi-list roundups / weekly digests (not a single direct competition)
    r"\b(?:weekly\s+digest|top\s+\d+\s+hackathons?|few\s+more\s+for\s+the\s+\w+\s+hack\s+list|\d+\s+web3\s+opportunities|\d+\s+creator\s+opportunities|three\s+doors\s+left|closing\s+this\s+week\s*:|worth\s+shipping\s+in\s+right\s+now|looking\s+for\s+a\s+way\s+into\s+web3)\b",
    # Local non-global regional/in-person-only contests & meetups
    r"\b(?:high\s+school\s+students\s+in\s+connecticut|teen\s+safe\s+driving\s+video\s+contest|builder\s+meetup\s+shanghai|media\s+partner\s+for\s+the)\b",
    # Generic landing-page CTA headings, guide articles, market reports & archived old-year challenges
    r"^(?:discover\s+opportunities|launch\s+your\s+hackathon|hackathon\s+name)\b|\b202[0-4]\b|\bhow[\s-]+to[\s-]+get\b|funding\s+for\s+indie\s+developers.*program\s+faqs|\bmarket\s+worth\b|marketsandmarkets",
]

MAX_REALISTIC_PRIZE_USD = 25_000_000.0  # Reject obvious fake/spam prize numbers like $15B

VIDEO_KEYWORDS = [
    "video contest", "video challenge", "ai film", "film contest", "film festival",
    "short film", "higgsfield", "runway", "kling", "sora", "veo", "luma", "pika",
    "prompt battle", "cinema", "filmmaker", "commercial contest", "music video",
    "animation contest", "animation bounty", "video & animation", "creative challenge",
    "elevenlabs",
]

GRANT_KEYWORDS = [
    "microgrant", "micro-grant", "micro grant", "grant program", "grants program",
    "developer grant", "builder grant", "ecosystem grant", "agentic grant",
    "accelerator grant", "foundation grant", "indie game grant", "game dev grant",
    "megagrants", "fellowship grant", "unity grant", "touching grass fund",
    "open grant", "superteam grants", "ai grant", "open source grant",
]

GAMEDEV_KEYWORDS = [
    "game jam", "gamejam", "game dev", "gamedev", "game development",
    "indie game", "games for good", "unreal engine", "godot", "unity game",
    "roblox", "playable game", "browser game", "itch.io", "gamedev.js",
    "game contest", "game competition", "game challenge",
]

DEV_BOUNTY_KEYWORDS = [
    "algora", "opire", "issuehunt", "open source bounty", "github bounty",
    "pr bounty", "issue bounty", "open pr bounty",
]

SECURITY_KEYWORDS = [
    "red teaming", "red-teaming", "jailbreak", "audit competition", "audit contest",
    "security audit", "smart contract audit", "bug bounty", "capture the flag",
    "code4rena", "sherlock", "cantina", "immunefi", "gray swan", "hats finance",
]

WRITING_KEYWORDS = [
    "writing contest", "blogging contest", "technical writing", "essay contest",
    "forecasting tournament", "metaculus", "hackernoon", "hashnode", "dev.to",
    "write a twitter thread", "deep dive into", "article contest",
]

CRYPTO_KEYWORDS = [
    "solana", "ethereum", "web3", "defi", "onchain", "on-chain", "blockchain",
    "smart contract", "superteam", "dorahacks", "ethglobal", "colosseum",
    "taikai", "akindo", "encode club",
    "usdc", "usdt", "usdg", "sol ", " eth ", "zk", "sui", "aptos", "starknet",
    "arbitrum", "optimism", "polygon", "base chain", "monad", "ton ", "crypto",
    "nft", "dao", "dapp", "bounty", "protocol",
]

FREE_TRAINING_KEYWORDS = [
    "free certification", "certification voucher", "exam voucher", "free voucher",
    "cloud skills challenge", "ai skills fest", "aws skill builder", "aws educate",
    "google cloud arcade", "cloud skills boost", "amd developer cloud", "nvidia dli",
    "deep learning institute", "huggingface.co/learn", "oracle university",
    "race to certification", "mongodb university", "github skills", "deeplearning.ai",
    "free developer training", "free ai course", "free self-paced", "free short courses",
]

VALID_CATEGORIES = (
    "AI Build",
    "Video Contest",
    "Crypto",
    "Grants",
    "Game Dev",
    "Dev Bounties",
    "Security",
    "Writing",
    "Free Training",
)

STOPWORDS = {
    "the", "and", "for", "with", "from", "this", "that", "your", "our", "are",
    "join", "now", "open", "new", "global", "official", "2025", "2026", "2027",
    "hackathon", "contest", "challenge", "competition", "prize", "pool",
}


def parse_prize_usd(prize_raw: str, fallback_text: str = "", explicit_usd: float | None = None, currency: str = "USD") -> tuple[float, str]:
    """Extract estimated USD prize value and clean display string."""
    if explicit_usd and explicit_usd > 0:
        disp = f"${explicit_usd:,.0f}" if currency.upper() in ("USD", "USDC", "USDT", "USDG") else f"${explicit_usd:,.0f} ({prize_raw})"
        return float(explicit_usd), disp

    combined = f"{prize_raw} {fallback_text}"

    # 1. Explicit dollar sign: $120,000 / $50K / $1.5M (require word boundary after k/m so '\nmore_vert' never matches 'm')
    dollar_matches = re.findall(r"\$\s*([\d,]+(?:\.\d+)?)(?:[ \t]*([kKmM])\b)?", combined)
    best_usd = 0.0
    best_raw = ""
    for num_s, mult in dollar_matches:
        try:
            val = float(num_s.replace(",", ""))
            if mult.lower() == "k":
                val *= 1_000
            elif mult.lower() == "m":
                val *= 1_000_000
            if val > best_usd:
                best_usd = val
                best_raw = f"${val:,.0f}"
        except ValueError:
            continue

    # 2. Token / currency amounts: 13,000 USDC / 50 SOL / 10 ETH / 25,000 USD
    token_matches = re.findall(
        r"\b([\d,]+(?:\.\d+)?)\s*([kKmM])?\s*(USD|USDC|USDT|USDG|PYUSD|DAI|SOL|ETH|EUR|GBP)\b",
        combined,
        flags=re.I,
    )
    for num_s, mult, tok in token_matches:
        try:
            val = float(num_s.replace(",", ""))
            if mult.lower() == "k":
                val *= 1_000
            elif mult.lower() == "m":
                val *= 1_000_000
            tok_u = tok.upper()
            rate = TOKEN_TO_USD.get(tok_u, 1.0)
            usd_est = val * rate
            if usd_est > best_usd:
                best_usd = usd_est
                if tok_u in ("USD", "USDC", "USDT", "USDG", "PYUSD", "DAI"):
                    best_raw = f"${val:,.0f} {tok_u}" if tok_u != "USD" else f"${val:,.0f}"
                else:
                    best_raw = f"{val:,.0f} {tok_u} (~${usd_est:,.0f})"
        except ValueError:
            continue

    return best_usd, (best_raw or prize_raw.strip())


def is_indonesian_local(text: str, location: str = "") -> bool:
    blob = f"{text} {location}".lower()
    for pat in INDONESIA_REJECT_PATTERNS:
        if re.search(pat, blob, flags=re.I):
            return True
    # Reject if explicitly located in Indonesia AND mentions Indonesian-only terms
    if "indonesia" in location.lower() and any(w in blob for w in ("jakarta", "bandung", "surabaya", "mahasiswa", "nasional")):
        return True
    return False


def is_spam_or_inactive(text: str, source_type: str) -> bool:
    low = text.lower()
    for pat in SPAM_OR_INACTIVE_PATTERNS:
        if re.search(pat, low, flags=re.I):
            return True
    if source_type == "X":
        # Must look like an actual competition/bounty/hackathon/contest announcement
        if not re.search(r"\b(hackathon|buildathon|contest|challenge|bounty|festival|prize\s*pool|prizes|grant|award|submit|apply|register)\b", low):
            return True
    return False


def classify_category(title: str, description: str, tags: list[str], source_site: str, default_cat: str) -> str:
    title_low = title.lower()
    tags_low = [t.lower() for t in tags]
    blob = f" {title} {description} {' '.join(tags)} {source_site} ".lower()

    # 0. Strong Free Global Developer Training / Cert Vouchers / Cloud Credits signals
    if default_cat == "Free Training" or source_site in (
        "AMD Developer", "AWS Training", "AWS Educate", "Google Cloud",
        "Microsoft Learn", "NVIDIA DLI", "Hugging Face", "Oracle University",
        "DeepLearning.AI", "MongoDB University", "GitHub Skills",
    ):
        return "Free Training"
    if any(kw in blob for kw in FREE_TRAINING_KEYWORDS):
        return "Free Training"

    # 1. Strong Open Source Dev Bounties signals (by platform first)
    if source_site in ("Algora / GitHub", "Algora", "Opire", "IssueHunt"):
        return "Dev Bounties"

    # 2. Strong Security / Audit / Red Teaming signals
    if source_site in ("Sherlock", "Code4rena", "Cantina", "Immunefi", "Gray Swan"):
        return "Security"
    if any(kw in blob for kw in SECURITY_KEYWORDS) or re.search(r"\bctf\b", title_low):
        return "Security"

    if any(kw in blob for kw in DEV_BOUNTY_KEYWORDS):
        return "Dev Bounties"

    # 3. Strong Writing / Forecasting Contest signals
    if source_site in ("DEV.to", "HackerNoon", "Hashnode", "Metaculus"):
        return "Writing"
    if any(kw in blob for kw in WRITING_KEYWORDS):
        return "Writing"

    # 4. Strong Grants signals (check before Crypto so Web3/Solana grants land in Grants)
    if source_site in ("Superteam Grants", "Questbook", "Gitcoin Grants"):
        return "Grants"
    if any(kw in blob for kw in GRANT_KEYWORDS):
        return "Grants"
    if re.search(r"\bgrants?\b", title_low) and not re.search(r"\b(hackathon|buildathon)\b", title_low):
        return "Grants"

    # 5. Strong Game Dev signals
    if source_site in ("itch.io", "GameDev.js"):
        return "Game Dev"
    if any(kw in blob for kw in GAMEDEV_KEYWORDS):
        return "Game Dev"
    if "gaming" in tags_low and source_site != "Kaggle":
        return "Game Dev"

    # 6. Strong Video Contest signals
    if source_site in ("Higgsfield", "Runway", "Greenroll", "SandBase", "Flova AI", "Picsart"):
        return "Video Contest"
    if any(kw in blob for kw in VIDEO_KEYWORDS):
        # Distinguish ElevenLabs developer hackathons vs video/creative challenges
        if "elevenlabs" in blob and "hackathon" in blob and not any(v in blob for v in ("video", "film", "creative")):
            return "AI Build"
        return "Video Contest"

    # 7. Strong Crypto signals
    if source_site in ("Superteam Earn", "ETHGlobal", "Colosseum"):
        return "Crypto"
    if any(kw in blob for kw in CRYPTO_KEYWORDS):
        return "Crypto"

    if default_cat in VALID_CATEGORIES:
        return default_cat
    return "AI Build"


def canonicalize_url(url: str) -> str:
    if not url:
        return ""
    try:
        p = urlparse(url.strip())
        host = p.netloc.lower().removeprefix("www.")
        path = re.sub(r"/(detail|overview|register)/?$", "", p.path.rstrip("/"))
        return f"{host}{path}"
    except Exception:
        return url.strip().lower()


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", title.lower())
    return {w for w in words if w not in STOPWORDS}


WEEKDAY_MAP = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}


def extract_deadline_from_text(text: str, posted_at: str | None = None) -> str | None:
    """Extract explicit OR relative deadline dates (anchored to posted_at) from tweet/description text."""
    # Anchor timestamp for relative expressions like 'closes in 2 days' or '48 hours to submit'
    anchor = NOW_UTC
    if posted_at:
        try:
            pdt = dateparser.parse(posted_at)
            if pdt:
                anchor = pdt if pdt.tzinfo else pdt.replace(tzinfo=timezone.utc)
        except Exception:
            pass

    # 1. Explicit date patterns
    patterns = [
        r"(?:deadline|ends?|closes?|due|submit\s+by|until|submissions?\s+close)\s*[:\-]?\s*([A-Z][a-z]{2,8}\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*202\d)?(?:\s*,?\s*\d{1,2}:\d{2}\s*UTC)?)",
        r"(?:deadline|ends?|closes?|due|submit\s+by|until)\s*[:\-]?\s*(\d{1,2}\s+[A-Z][a-z]{2,8}(?:,?\s*202\d)?)",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.I)
        if m:
            try:
                dt = dateparser.parse(m.group(1), default=datetime(anchor.year, 1, 1, 23, 59, tzinfo=timezone.utc), fuzzy=True)
                if dt:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if (anchor - dt).days > 60:
                        dt = dt.replace(year=dt.year + 1)
                    return dt.isoformat()
            except Exception:
                continue

    # 2. Relative day/hour expressions anchored to posted_at
    m_days = re.search(r"\b(?:closes?|ends?|left|in)\s+(?:in\s+)?(\d{1,2})\s+days?\b|\b(\d{1,2})\s+days?\s+(?:left|to\s+submit)\b", text, flags=re.I)
    if m_days:
        n = int(m_days.group(1) or m_days.group(2))
        if 1 <= n <= 60:
            return (anchor + timedelta(days=n)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()

    m_hrs = re.search(r"\b(?:closes?|ends?|final)\s+(?:in\s+)?(\d{1,2})\s*(?:h|hrs?|hours?)\b|\b(\d{1,2})\s+hours?\s+to\s+submit\b", text, flags=re.I)
    if m_hrs:
        h = int(m_hrs.group(1) or m_hrs.group(2))
        if 1 <= h <= 168:
            return (anchor + timedelta(hours=h)).isoformat()

    if re.search(r"\b(?:closes?|ends?)\s+tomorrow\b", text, flags=re.I):
        return (anchor + timedelta(days=1)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()

    if re.search(r"\b(?:closes?|ends?|deadline\s+is)\s+today\b", text, flags=re.I):
        return anchor.replace(hour=23, minute=59, second=0, microsecond=0).isoformat()

    m_wd = re.search(r"\b(?:closes?|ends?)\s+(?:this\s+|on\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", text, flags=re.I)
    if m_wd:
        target_wd = WEEKDAY_MAP[m_wd.group(1).lower()]
        delta = (target_wd - anchor.weekday()) % 7
        if delta == 0:
            delta = 7
        return (anchor + timedelta(days=delta)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()

    return None


GENERIC_HOOK_RE = re.compile(
    r"^(?:this\s+is\s+more\s+than|you['’]re\s+not\s+late|the\s+clock\s+is\s+ticking|"
    r"free\s+\$\d+|ready\s+to\s+unwrap|crypto\s+is\s+dead|if\s+you['’]?ve\s+been\s+waiting|"
    r"more\s+time\s+to\s+build|thanks\s+@|another\s+hackathon\s+added|are\s+you\s+a\s+seasoned|"
    r"new\s+hackathon\s+alert|last\s+call|did\s+someone\s+say|we['’]re\s+(?:extending|paying|putting)|"
    r"what\s+would\s+you\s+build)",
    flags=re.I,
)


def extract_clean_x_title(raw_text: str, main_part: str) -> str:
    """Pick the most descriptive competition name from a tweet instead of a clickbait hook."""
    lines = [
        re.sub(r"https?://\S+", "", ln).strip(" -|:#🏆💰🔥🚨🎬⏳🤖🗳️")
        for ln in raw_text.replace("[Quoted]:", "\n").splitlines()
    ]
    lines = [ln for ln in lines if 10 <= len(ln) <= 130]
    if not lines:
        return re.sub(r"\s+", " ", main_part).strip()[:115]

    first = lines[0]
    if not GENERIC_HOOK_RE.search(first):
        return first[:115]

    # Search subsequent lines for a real competition / hackathon / contest / bounty name
    for ln in lines[1:8]:
        if re.search(r"\b(hackathon|buildathon|contest|challenge|competition|bounty|cup|arena|battle|festival|grant)\b", ln, flags=re.I):
            if not GENERIC_HOOK_RE.search(ln):
                return ln[:115]
    return first[:115]


def make_stable_id(url: str, title: str) -> str:
    canon = canonicalize_url(url)
    base = canon if canon and "x.com/" not in canon else re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80]
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:14]


def normalize_web_item(raw: dict[str, Any], source_label: str = "Web") -> dict[str, Any] | None:
    title = (raw.get("title") or "").strip()
    url = (raw.get("url") or "").strip()
    if not title or not url:
        return None
    desc = (raw.get("description") or "").strip()
    loc = (raw.get("location") or "Online").strip()
    full_text = f"{title} {desc} {raw.get('organizer', '')} {raw.get('prize_raw', '')}"

    if is_indonesian_local(full_text, loc):
        return None
    if is_spam_or_inactive(full_text, "Web"):
        return None

    category = classify_category(
        title, desc, raw.get("tags") or [], raw.get("source_site", ""), raw.get("default_category", "")
    )

    prize_usd, prize_display = parse_prize_usd(
        raw.get("prize_raw", ""),
        fallback_text=desc,
        explicit_usd=raw.get("prize_usd"),
        currency=raw.get("currency", "USD"),
    )
    if category == "Free Training":
        if prize_usd <= 0:
            prize_usd = 0.0
            prize_display = (raw.get("prize_raw") or "Free Training & Cert").strip()
        elif prize_usd > MAX_REALISTIC_PRIZE_USD:
            prize_usd = 0.0
            prize_display = (raw.get("prize_raw") or "Free Training & Cert").strip()
    elif prize_usd <= 0 or prize_usd > MAX_REALISTIC_PRIZE_USD:
        return None

    deadline_iso = raw.get("deadline_iso")
    if deadline_iso:
        try:
            dt = dateparser.parse(deadline_iso)
            if dt:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt < NOW_UTC:
                    return None
                deadline_iso = dt.isoformat()
        except Exception:
            deadline_iso = None

    return {
        "id": make_stable_id(url, title),
        "title": title,
        "category": category,
        "prize_usd": round(prize_usd, 2),
        "prize_display": prize_display,
        "deadline_iso": deadline_iso,
        "deadline_raw": raw.get("deadline_raw", ""),
        "status": raw.get("status", "open"),
        "url": url,
        "canonical_url": canonicalize_url(url),
        "organizer": raw.get("organizer") or raw.get("source_site") or "",
        "platform": raw.get("source_site") or source_label,
        "sources": [source_label],
        "x_url": None,
        "description": desc[:320],
        "tags": (raw.get("tags") or [])[:6],
        "location": loc,
        "posted_at": raw.get("posted_at") or NOW_UTC.isoformat(),
    }


def normalize_x_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    raw_text = (raw.get("text") or "").strip()
    text = re.sub(r"\s+", " ", raw_text).strip()
    tweet_url = (raw.get("tweet_url") or "").strip()
    username = (raw.get("username") or "").strip()
    if not text or not tweet_url:
        return None

    # Split main tweet from [Quoted]: so unrelated quoted job posts don't pollute prize parsing
    main_part, _, quoted_part = raw_text.partition("[Quoted]:")
    main_clean = re.sub(r"\s+", " ", main_part).strip()

    if is_indonesian_local(text):
        return None
    if is_spam_or_inactive(main_clean or text, "X"):
        return None

    # Prefer external registration link over tweet link if present
    ext_links = [u for u in (raw.get("external_links") or []) if u and not any(x in u.lower() for x in ("pic.twitter", "x.com", "twitter.com"))]
    primary_url = ext_links[0] if ext_links else tweet_url

    # Derive a clean competition title instead of generic clickbait hooks
    title = extract_clean_x_title(raw_text, main_part)
    category = classify_category(title, text, [], "X", raw.get("default_category", ""))

    # Prefer prize found in main tweet; only fall back to quoted text if main tweet has none
    prize_usd, prize_display = parse_prize_usd("", fallback_text=main_clean)
    if prize_usd <= 0 and quoted_part:
        prize_usd, prize_display = parse_prize_usd("", fallback_text=quoted_part)
    if category == "Free Training":
        if prize_usd <= 0 or prize_usd > MAX_REALISTIC_PRIZE_USD:
            prize_usd = 0.0
            prize_display = "Free Training & Cert"
    elif prize_usd <= 0 or prize_usd > MAX_REALISTIC_PRIZE_USD:
        return None

    posted_at = raw.get("posted_at") or NOW_UTC.isoformat()
    deadline_iso = extract_deadline_from_text(main_clean, posted_at) or extract_deadline_from_text(text, posted_at)
    if deadline_iso:
        try:
            if dateparser.parse(deadline_iso) < NOW_UTC:
                return None
        except Exception:
            deadline_iso = None

    return {
        "id": make_stable_id(primary_url, title),
        "title": title,
        "category": category,
        "prize_usd": round(prize_usd, 2),
        "prize_display": prize_display,
        "deadline_iso": deadline_iso,
        "deadline_raw": "",
        "status": "open",
        "url": primary_url,
        "canonical_url": canonicalize_url(primary_url),
        "organizer": username or "X",
        "platform": f"X ({username})" if username else "X",
        "sources": ["X"],
        "x_url": tweet_url,
        "description": main_clean[:320] if main_clean else text[:320],
        "tags": [raw.get("query_label", "X Radar")],
        "location": "Online",
        "posted_at": raw.get("posted_at") or NOW_UTC.isoformat(),
    }


DIRECT_PLATFORMS = {
    "Devpost", "Kaggle", "DoraHacks", "Superteam Earn", "Superteam Grants",
    "itch.io", "DEV.to", "Zindi", "DrivenData", "HeroX", "Higgsfield",
    "lablab.ai", "Flova AI", "SandBase", "Microsoft", "Algora / GitHub",
    "CrunchDAO", "HackerEarth", "Unstop",
}


def completeness_score(item: dict[str, Any]) -> int:
    score = 0
    if "Web" in item["sources"]:
        score += 5
    if item.get("platform") in DIRECT_PLATFORMS:
        score += 3
    if item.get("deadline_iso"):
        score += 4
    if item.get("prize_usd", 0) > 0:
        score += 3
    if item.get("description"):
        score += 1
    if "x.com/" not in (item.get("url") or ""):
        score += 2
    return score


def is_past_event_blob(text: str) -> bool:
    """Detect clearly ended 2026 events in dateless search/news snippets (e.g., 'runs November 12-15', 'Ended Dec 5')."""
    if not text:
        return False
    low = text.lower()
    if re.search(r"\bended\s+(?:on\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", low):
        return True
    # Check explicit 'runs <Month> <day>' or '<Month> <day>-<day>, 2026' that is > 3 days in the past
    for m in re.finditer(
        r"\b(?:runs?|held|took\s+place|dates?)\s*[:\-]?\s*((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(?:\s*[-–]\s*\d{1,2})?(?:,?\s*2026)?)",
        low,
    ):
        part = re.sub(r"[-–]\s*\d{1,2}", "", m.group(1))
        if "202" not in part:
            part = f"{part} {NOW_UTC.year}"
        try:
            dt = dateparser.parse(part, fuzzy=True)
            if dt:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if (NOW_UTC - dt).days > 4:
                    return True
        except Exception:
            continue
    return False


def event_signature(item: dict[str, Any]) -> str | None:
    """Detect well-known multi-tweet recurring campaign signatures so multiple X posts merge cleanly."""
    blob = f"{item.get('title', '')} {item.get('description', '')}".lower()
    known_patterns = [
        ("higgsfield_runtime", r"higgsfield.*run:?time|run:?time.*hackathon"),
        ("higgsfield_prompt_battle", r"higgsfield.*prompt\s*battle|prompt\s*battle.*higgsfield"),
        ("coingecko_long_tail", r"long\s*tail.*coingecko|coingecko.*long\s*tail"),
        ("fireworks_buildathon", r"fireworks.*buildathon|ultra-?fast\s*buildathon"),
        ("bifu_video_r2", r"bifu\s*ai\s*video\s*contest"),
        ("teen_safe_driving", r"teen\s*safe\s*driving\s*video\s*contest"),
        ("tapeout_accelerate", r"tapeout\s*accelerate"),
        ("raenest_bounty", r"raenest\s*global\s*(?:creator\s*)?bounty"),
        ("twilio_voice_ai", r"twilio\s*voice\s*ai\s*hackathon"),
        ("codegeist_2026", r"codegeist\s*2026"),
        ("mozilla_fellowship_2027", r"mozilla(?:\s+foundation)?\s+fellowships?\s*2027"),
    ]
    for sig, pat in known_patterns:
        if re.search(pat, blob, flags=re.I):
            return sig
    return None


def _deadlines_close(d1: str | None, d2: str | None, max_days: int = 5) -> bool:
    if not d1 or not d2:
        return True
    try:
        dt1 = dateparser.parse(d1)
        dt2 = dateparser.parse(d2)
        if not dt1 or not dt2:
            return True
        if dt1.tzinfo is None:
            dt1 = dt1.replace(tzinfo=timezone.utc)
        if dt2.tzinfo is None:
            dt2 = dt2.replace(tzinfo=timezone.utc)
        return abs((dt1 - dt2).days) <= max_days
    except Exception:
        return True


def deduplicate(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for item in items:
        # Drop clearly ended dateless news articles (e.g. Epic AI MegaJam Nov 12-15)
        if not item.get("deadline_iso") and is_past_event_blob(f"{item.get('title', '')} {item.get('description', '')}"):
            continue
        toks = title_tokens(item["title"])
        sig = event_signature(item)
        matched_idx = None
        for idx, existing in enumerate(merged):
            # 1. Same canonical URL
            if item["canonical_url"] and item["canonical_url"] == existing["canonical_url"]:
                matched_idx = idx
                break
            # 2. Same known campaign signature (merges multiple tweets & Web+X entries for the same event)
            if sig and sig == event_signature(existing):
                matched_idx = idx
                break
            # 3. High title token overlap or subset containment (merges Devpost + HackList + X duplicates)
            ex_toks = title_tokens(existing["title"])
            if toks and ex_toks and len(toks) >= 2 and len(ex_toks) >= 2:
                inter = len(toks & ex_toks)
                union = len(toks | ex_toks)
                min_len = min(len(toks), len(ex_toks))
                jaccard = inter / union
                contain = inter / min_len
                if (inter >= 2 and jaccard >= 0.65) or (
                    inter >= 2 and contain >= 0.80 and _deadlines_close(item.get("deadline_iso"), existing.get("deadline_iso"))
                ):
                    matched_idx = idx
                    break

        if matched_idx is None:
            merged.append(item)
        else:
            existing = merged[matched_idx]
            winner, loser = (
                (item, existing) if completeness_score(item) > completeness_score(existing) else (existing, item)
            )
            # Merge sources & fill missing fields — NEVER drop x_url during deduplication
            combined_sources = sorted(set(winner["sources"]) | set(loser["sources"]))
            winner["sources"] = combined_sources
            preserved_x = winner.get("x_url") or loser.get("x_url")
            if not preserved_x:
                for cand_u in (winner.get("url") or "", loser.get("url") or ""):
                    if "x.com/" in cand_u.lower() or "twitter.com/" in cand_u.lower():
                        preserved_x = cand_u
                        break
            winner["x_url"] = preserved_x
            if not winner.get("deadline_iso") and loser.get("deadline_iso"):
                winner["deadline_iso"] = loser["deadline_iso"]
                winner["deadline_raw"] = loser.get("deadline_raw", "")
            if loser.get("prize_usd", 0) > winner.get("prize_usd", 0):
                winner["prize_usd"] = loser["prize_usd"]
                winner["prize_display"] = loser["prize_display"]
            merged[matched_idx] = winner
    return merged


def apply_history(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    history: dict[str, Any] = {}
    if HISTORY_PATH.exists():
        try:
            history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        except Exception:
            history = {}

    now_str = NOW_UTC.isoformat()
    for item in items:
        iid = item["id"]
        if iid not in history:
            item["is_new"] = True
            history[iid] = {
                "first_seen": now_str,
                "last_seen": now_str,
                "title": item["title"],
                "url": item["url"],
            }
        else:
            item["is_new"] = False
            history[iid]["last_seen"] = now_str

    HISTORY_PATH.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")
    return items


def sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    with_deadline = [x for x in items if x.get("deadline_iso")]
    without_deadline = [x for x in items if not x.get("deadline_iso")]

    with_deadline.sort(key=lambda x: x["deadline_iso"])
    without_deadline.sort(key=lambda x: x.get("posted_at") or "", reverse=True)
    return with_deadline + without_deadline


def load_active_x_fallback() -> list[dict[str, Any]]:
    """
    When raw_x.json is absent (e.g. during GitHub Actions daily Web-only runs),
    preserve still-active X items from the previous data.json so they aren't wiped out.
    Expired items (deadline < now) and dateless tweets older than 14 days are dropped.
    """
    if not DATA_JSON_PATH.exists():
        return []
    try:
        prev = json.loads(DATA_JSON_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []

    kept: list[dict[str, Any]] = []
    for it in prev.get("items") or []:
        if "X" not in (it.get("sources") or []):
            continue
        deadline_iso = it.get("deadline_iso")
        if deadline_iso:
            try:
                dt = dateparser.parse(deadline_iso)
                if dt:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if dt < NOW_UTC:
                        continue
            except Exception:
                pass
        else:
            # Drop dateless X posts older than 14 days
            posted_at = it.get("posted_at")
            if posted_at:
                try:
                    pdt = dateparser.parse(posted_at)
                    if pdt:
                        if pdt.tzinfo is None:
                            pdt = pdt.replace(tzinfo=timezone.utc)
                        if (NOW_UTC - pdt).days > 14:
                            continue
                except Exception:
                    pass
        clone = dict(it)
        clone["sources"] = ["X"]
        clone["category"] = classify_category(
            clone.get("title") or "",
            clone.get("description") or "",
            clone.get("tags") or [],
            clone.get("platform") or "X",
            clone.get("category") or "",
        )
        clone["canonical_url"] = canonicalize_url(clone.get("url") or "")
        kept.append(clone)
    return kept


def process() -> dict[str, Any]:
    web_raw = []
    x_raw = []
    search_raw = []
    web_fetched_at = None
    x_fetched_at = None
    search_fetched_at = None
    x_auth_required = False

    if RAW_WEB_PATH.exists():
        w_data = json.loads(RAW_WEB_PATH.read_text(encoding="utf-8"))
        web_raw = w_data.get("items") or []
        web_fetched_at = w_data.get("fetched_at")

    if RAW_SEARCH_PATH.exists():
        s_data = json.loads(RAW_SEARCH_PATH.read_text(encoding="utf-8"))
        search_raw = s_data.get("items") or []
        search_fetched_at = s_data.get("fetched_at")

    if RAW_X_PATH.exists():
        x_data = json.loads(RAW_X_PATH.read_text(encoding="utf-8"))
        x_raw = x_data.get("items") or []
        x_fetched_at = x_data.get("fetched_at")
        x_auth_required = bool(x_data.get("auth_required"))

    normalized: list[dict[str, Any]] = []
    for r in web_raw:
        item = normalize_web_item(r, source_label="Web")
        if item:
            normalized.append(item)

    for r in search_raw:
        item = normalize_web_item(r, source_label="Search")
        if item:
            normalized.append(item)

    preserved_x_count = 0
    if x_raw:
        for r in x_raw:
            item = normalize_x_item(r)
            if item:
                normalized.append(item)
    else:
        preserved = load_active_x_fallback()
        preserved_x_count = len(preserved)
        normalized.extend(preserved)
        if preserved_x_count:
            print(f"[Process] raw_x.json tidak ditemukan -> mempertahankan {preserved_x_count} lomba X aktif dari data.json sebelumnya.")

    deduped = deduplicate(normalized)
    tracked = apply_history(deduped)
    ordered = sort_items(tracked)

    # Remove internal helper key before output
    for it in ordered:
        it.pop("canonical_url", None)

    total_prize_usd = round(sum(x["prize_usd"] for x in ordered), 2)
    new_count = sum(1 for x in ordered if x.get("is_new"))
    cat_counts = {
        cat: sum(1 for x in ordered if x["category"] == cat)
        for cat in VALID_CATEGORIES
    }

    output = {
        "generated_at": NOW_UTC.isoformat(),
        "stats": {
            "total_active": len(ordered),
            "new_count": new_count,
            "total_prize_usd": total_prize_usd,
            "by_category": cat_counts,
            "raw_web_count": len(web_raw),
            "raw_search_count": len(search_raw),
            "raw_x_count": len(x_raw) if x_raw else preserved_x_count,
            "web_fetched_at": web_fetched_at,
            "search_fetched_at": search_fetched_at,
            "x_fetched_at": x_fetched_at,
            "x_auth_required": x_auth_required,
            "x_preserved_from_prev": preserved_x_count,
        },
        "items": ordered,
    }

    json_str = json.dumps(output, indent=2, ensure_ascii=False)
    DATA_JSON_PATH.write_text(json_str, encoding="utf-8")
    DATA_JS_PATH.write_text(f"window.PRIZE_RADAR_DATA = {json_str};\n", encoding="utf-8")

    print(
        f"[Process] Done! {len(ordered)} active USD competitions "
        f"({new_count} NEW | Total Prize Pool: ${total_prize_usd:,.0f})"
    )
    print(f"          Categories: {cat_counts}")
    print(f"          Written -> {DATA_JSON_PATH.name} & {DATA_JS_PATH.name}")

    # Automatically enrich any uncached competitions and merge cached details into data.json & data.js
    try:
        import enrich_details
        enrich_details.enrich_all()
    except Exception as exc:
        print(f"[Process] Enricher warning: {exc}")

    return output


if __name__ == "__main__":
    process()
