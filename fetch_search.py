"""
Jalur C — Prize Radar Search Discovery (fetch_search.py)
Discovers global USD competitions hosted on company blogs, Luma, Devfolio, Taikai,
HackerEarth, and independent AI video/crypto contest pages using:
  1. Google News RSS (free, no API key, no CAPTCHA, recent 14-21 days)
  2. DuckDuckGo Web Search via ddgs (free, no API key, site: & keyword discovery)

Outputs raw_search.json.
"""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateparser

BASE_DIR = Path(__file__).resolve().parent
RAW_SEARCH_PATH = BASE_DIR / "raw_search.json"

NOW_UTC = datetime.now(timezone.utc)

GOOGLE_NEWS_QUERIES = [
    {
        "name": "gnews_ai",
        "label": "Google News: AI Hackathons",
        "default_category": "AI Build",
        "query": '("AI hackathon" OR "AI buildathon" OR "agent hackathon" OR "AI competition" OR "AI challenge") ("$" OR "prize" OR "prizes") when:30d',
    },
    {
        "name": "gnews_video",
        "label": "Google News: AI Video Contests",
        "default_category": "Video Contest",
        "query": '("AI film contest" OR "AI video contest" OR "AI video challenge" OR "AI film festival") ("$" OR "prize" OR "awards") when:21d',
    },
    {
        "name": "gnews_crypto",
        "label": "Google News: Crypto & Web3 Hackathons",
        "default_category": "Crypto",
        "query": '("Web3 hackathon" OR "Solana hackathon" OR "Ethereum hackathon" OR "blockchain hackathon") ("$" OR "prize pool") when:14d',
    },
    {
        "name": "gnews_grants",
        "label": "Google News: Developer, AI & Indie Grants",
        "default_category": "Grants",
        "query": '("developer grant" OR "AI grant" OR "builder grant" OR "microgrant" OR "indie game grant" OR "ecosystem grant") ("$" OR "funding") when:21d',
    },
    {
        "name": "gnews_gamedev",
        "label": "Google News: Game Dev Contests & Jams",
        "default_category": "Game Dev",
        "query": '("game jam" OR "game dev contest" OR "game development competition" OR "indie game contest" OR "game challenge") ("$" OR "prize pool" OR "cash prize") when:21d',
    },
    {
        "name": "gnews_security",
        "label": "Google News: AI Red Teaming, Audits & CTFs",
        "default_category": "Security",
        "query": '("AI red teaming" OR "bug bounty competition" OR "audit competition" OR "security audit contest" OR "CTF" OR "jailbreak challenge") ("$" OR "prize pool") when:21d',
    },
    {
        "name": "gnews_writing",
        "label": "Google News: Tech Writing & Forecasting Contests",
        "default_category": "Writing",
        "query": '("writing contest" OR "blogging contest" OR "technical writing challenge" OR "forecasting tournament" OR "essay contest") ("$" OR "prize pool" OR "cash prize") (developer OR AI OR tech) when:21d',
    },
    {
        "name": "gnews_training",
        "label": "Google News: Free Global Tech Training, Cert Vouchers & Cloud Credits",
        "default_category": "Free Training",
        "query": '("AWS" OR "Microsoft Learn" OR "Google Cloud" OR "AMD" OR "NVIDIA" OR "Oracle" OR "Hugging Face") ("free certification" OR "certification voucher" OR "cloud skills challenge" OR "free AI course" OR "free developer training" OR "GPU credits") when:21d',
    },
]

DDG_QUERIES = [
    {
        "name": "ddg_free_training_cloud",
        "label": "Search: Free Cloud, GPU & Cert Programs (AMD, AWS, GCP, Azure, Oracle, NVIDIA)",
        "default_category": "Free Training",
        "query": '("AMD Developer" OR "AWS Skill Builder" OR "Microsoft Learn" OR "Google Cloud Arcade" OR "Oracle" OR "NVIDIA DLI") ("free certification" OR "free voucher" OR "cloud skills challenge" OR "free training" OR "GPU credits") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_free_training_ai",
        "label": "Search: Free AI & Developer Courses/Certs (Hugging Face, DeepLearning.AI, Databricks)",
        "default_category": "Free Training",
        "query": '("Hugging Face" OR "DeepLearning.AI" OR "Databricks" OR "Snowflake" OR "MongoDB" OR "GitHub") ("free course" OR "free certification" OR "certification voucher" OR "free bootcamp") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_luma",
        "label": "Search: Luma Hackathons",
        "default_category": "AI Build",
        "query": '(site:lu.ma OR site:luma.com) hackathon prize (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_luma_ai_online",
        "label": "Search: Luma Online AI & Startup Hackathons",
        "default_category": "AI Build",
        "query": '(site:lu.ma OR site:luma.com) ("AI hackathon" OR "virtual hackathon" OR "online hackathon" OR "buildathon") ("$" OR "prize") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_devfolio",
        "label": "Search: Devfolio Hackathons",
        "default_category": "AI Build",
        "query": 'site:devfolio.co hackathon prize USD (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_taikai",
        "label": "Search: Taikai Hackathons",
        "default_category": "Crypto",
        "query": 'site:taikai.network hackathon prize (2026 OR 2027)',
        "max_results": 12,
    },
    {
        "name": "ddg_ethglobal",
        "label": "Search: ETHGlobal Online Hackathons",
        "default_category": "Crypto",
        "query": 'site:ethglobal.com/events ("online" OR "async" OR "agentic") hackathon (2026 OR 2027)',
        "max_results": 10,
    },
    {
        "name": "ddg_hackerearth",
        "label": "Search: HackerEarth Challenges",
        "default_category": "AI Build",
        "query": 'site:hackerearth.com/challenges hackathon prize (2026 OR 2027)',
        "max_results": 12,
    },
    {
        "name": "ddg_video_contests",
        "label": "Search: Global AI Video Contests",
        "default_category": "Video Contest",
        "query": '"AI video contest" OR "AI film contest" prize pool (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_ai_video_tools",
        "label": "Search: Runway, Kling, Hailuo, Pika & Curious Refuge Contests",
        "default_category": "Video Contest",
        "query": '("Runway Gen:48" OR "Kling AI" OR "Hailuo AI" OR "Luma Dream Machine" OR "Pika" OR "Curious Refuge") ("contest" OR "competition" OR "challenge" OR "film festival") ("$" OR "prize") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_global_ai",
        "label": "Search: Independent AI Hackathons",
        "default_category": "AI Build",
        "query": '"AI hackathon" "prize pool" register (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_grants_dev",
        "label": "Search: AI, Developer & Web3 Grants",
        "default_category": "Grants",
        "query": '("AI grant" OR "developer grant" OR "builder grant" OR "microgrant" OR "ecosystem grant") "$" apply (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_grants_game",
        "label": "Search: Indie Game Dev Grants",
        "default_category": "Grants",
        "query": '("indie game grant" OR "game dev grant" OR "Unity grant" OR "MegaGrants") "$" apply (2026 OR 2027)',
        "max_results": 12,
    },
    {
        "name": "ddg_itch_jams",
        "label": "Search: itch.io Prize Game Jams",
        "default_category": "Game Dev",
        "query": 'site:itch.io/jam ("prize" OR "cash") "$" (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_gamedev_contests",
        "label": "Search: Global Game Dev Contests",
        "default_category": "Game Dev",
        "query": '("game jam" OR "game dev competition" OR "indie game contest" OR "game development challenge") "prize pool" "$" (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_dev_bounties",
        "label": "Search: Open Source Dev Bounties",
        "default_category": "Dev Bounties",
        "query": '("open source bounty" OR "github bounty" OR "algora.io" OR "opire.dev") "$" (2026 OR 2027)',
        "max_results": 12,
    },
    {
        "name": "ddg_security_audits",
        "label": "Search: AI Red Teaming & Security Audits",
        "default_category": "Security",
        "query": '("AI red teaming" OR "audit competition" OR "security audit contest" OR "Gray Swan" OR "Cantina" OR "Immunefi") "$" (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_writing_contests",
        "label": "Search: Tech Writing & Forecasting Contests",
        "default_category": "Writing",
        "query": '("writing contest" OR "blogging contest" OR "DEV challenge" OR "Hashnode" OR "HackerNoon" OR "Metaculus tournament") "$" (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_picsart_challenges",
        "label": "Search: Picsart AI Image & Video Challenges",
        "default_category": "Video Contest",
        "query": 'site:picsart.com/challenges ("$" OR "prize pool" OR "$25,000" OR "USD") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_kaggle_prizes",
        "label": "Search: Kaggle Active USD Competitions",
        "default_category": "AI Build",
        "query": 'site:kaggle.com/competitions ("$25,000" OR "$40,000" OR "$50,000" OR "$100,000" OR "Prizes") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_niche_innovation",
        "label": "Search: Solafune, Agorize, Wazoku & Topcoder",
        "default_category": "AI Build",
        "query": '(site:solafune.com OR site:agorize.com OR site:topcoder.com OR "Wazoku Crowd") (challenge OR competition OR hackathon) "$" (2026 OR 2027)',
        "max_results": 12,
    },
    {
        "name": "ddg_security_codehawks",
        "label": "Search: CodeHawks, HackenProof & Immunefi Attackathons",
        "default_category": "Security",
        "query": '(site:codehawks.cyfrin.io OR site:hackenproof.com OR site:immunefi.com) ("audit" OR "attackathon" OR "competition" OR "contest") ("$" OR "USDC") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_bounties_onlydust",
        "label": "Search: OnlyDust, Opire, IssueHunt & Bountycaster",
        "default_category": "Dev Bounties",
        "query": '(site:app.onlydust.com OR site:opire.dev OR site:issuehunt.io OR "onlydust" OR "bountycaster") ("bounty" OR "rewards" OR "USDC") "$" (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_grants_questbook",
        "label": "Search: Questbook, Gitcoin & Karma GAP Ecosystem Grants",
        "default_category": "Grants",
        "query": '(site:questbook.app OR site:grants.gitcoin.co OR "Karma GAP" OR "Optimism grant" OR "Arbitrum grant" OR "Base grant") ("$" OR "USDC" OR "grant") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_hackernoon_contests",
        "label": "Search: HackerNoon Writing Contests",
        "default_category": "Writing",
        "query": 'site:hackernoon.com ("writing contest" OR "contests") ("$" OR "prize") (2026 OR 2027)',
        "max_results": 15,
    },
    {
        "name": "ddg_ai_build_aggregators",
        "label": "Search: AI Build Aggregators (AgentDeadlines, AINave, Hack-Nation, Daker, Hackster, lablab.build)",
        "default_category": "AI Build",
        "query": '(site:lablab.build OR site:hack-nation.ai OR site:daker.ai OR site:hackster.io/contests OR site:hackmas.dev) (hackathon OR competition OR challenge) ("$" OR "prize") (2026 OR 2027)',
        "max_results": 15,
    },
]

SKIP_SEARCH_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "linkedin.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "reddit.com",
    "wikipedia.org",
    "medium.com",
)

NOISE_TITLE_PATTERNS = (
    r"\b(?:how\s+to\s+(?:win|get)|how-to-get|tips\s+for|guide\s+to|what\s+is\s+a\s+hackathon)\b",
    r"\b(?:winners?\s+announced|named\s+winners?|took\s+home|wins\s+\$|won\s+\$|recap|highlights\s+from)\b",
    r"\b(?:top\s+\d+\s+hackathons?|best\s+\d+\s+hackathons?|list\s+of\s+hackathons?)\b",
    # Directory / roundup / listicle articles (not a single competition page)
    r"\b(?:best\s+ai\s+film\s+festivals|every\s+ai\s+video\s+contest|where\s+to\s+submit|definitive\s+ranking|\d+\s+open\s+calls|\d+\s+no-?fee\s+calls|\d+\s+opportunities|festival\s+deadlines|open\s+calls\s+202\d|\d+\s+open\s+\(|grants\s+for\s+developers:\s*\d+)\b",
    # Non-tech esports, gambling, sports, referral/trading promos, market reports, or ended contests
    r"\b(?:pubg|cs2|iem\s+beijing|call\s+of\s+duty|iron\s+gauntlet|wpt\s+prime|poker|solitaire\s+clash|8\s+ball\s+strike|hoosier\s+racing|all\s+star\s+match|referral\s+rush|trading\s+campaign|silver\s+will\s+be\s+worth|dementia\s+support|higgsfield\s+talent\s+contest|nobel\s+prize|booker\s+prize|turner\s+prize|earthshot\s+prize|market\s+worth|marketsandmarkets|exclusive\s+report)\b",
)

REQUIRED_TOPIC_RE = re.compile(
    r"\b(hackathon|buildathon|ai\s+film|ai\s+video|video\s+contest|video\s+challenge|"
    r"film\s+contest|film\s+challenge|image\s+challenge|picsart|ai\s+challenge|ai\s+competition|developer\s+challenge|"
    r"web3\s+bounty|solana\s+bounty|crypto\s+bounty|coding\s+challenge|agent\s+challenge|"
    r"developer\s+grant|ai\s+grant|builder\s+grant|ecosystem\s+grant|indie\s+game\s+grant|"
    r"game\s+dev\s+grant|micro-?grant|megagrants|grant\s+program|fellowship\s+program|"
    r"game\s+jam|gamejam|game\s+dev\s+contest|game\s+dev\s+competition|game\s+development\s+competition|"
    r"indie\s+game\s+contest|game\s+challenge|gamedev\.js|unreal\s+engine\s+challenge|unity\s+grant|"
    r"open\s+source\s+bounty|github\s+bounty|algora|opire|onlydust|issuehunt|bountycaster|pr\s+bounty|issue\s+bounty|"
    r"red\s+teaming|audit\s+competition|audit\s+contest|attackathon|bug\s+bounty|jailbreak\s+challenge|capture\s+the\s+flag|\bctf\b|cantina|immunefi|codehawks|hackenproof|gray\s+swan|"
    r"questbook|gitcoin|karma\s+gap|optimism\s+grant|arbitrum\s+grant|base\s+grant|"
    r"writing\s+contest|blogging\s+contest|technical\s+writing|essay\s+contest|forecasting\s+tournament|metaculus|dev\.to\s+challenge|hackernoon|"
    r"solafune|agorize|wazoku|topcoder|crunchdao|innovation\s+challenge|"
    r"free\s+certification|certification\s+voucher|free\s+voucher|cloud\s+skills\s+challenge|ai\s+skills\s+fest|"
    r"free\s+course|free\s+ai\s+course|free\s+training|developer\s+training|gpu\s+credits|cloud\s+credits|"
    r"aws\s+skill\s+builder|aws\s+educate|cloud\s+arcade|amd\s+developer|nvidia\s+dli|oracle.*certification|huggingface\.co/learn)\b",
    flags=re.I,
)

FREE_TRAINING_BENEFIT_RE = re.compile(
    r"\b(free\s+certification|certification\s+voucher|exam\s+voucher|free\s+voucher|free\s+course|free\s+training|"
    r"cloud\s+skills\s+challenge|ai\s+skills\s+fest|gpu\s+credits|cloud\s+credits|developer\s+credits|"
    r"free\s+labs|skill\s+badge|free\s+bootcamp|scholarship|cloud\s+arcade|race\s+to\s+certification)\b",
    flags=re.I,
)


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", BeautifulSoup(str(text), "html.parser").get_text(" ", strip=True)).strip()


def is_noise_search_item(title: str, snippet: str, url: str, default_category: str = "") -> bool:
    if not url.startswith(("http://", "https://")):
        return True
    host = (urlparse(url).netloc or "").lower().removeprefix("www.")
    if any(host.endswith(d) for d in SKIP_SEARCH_DOMAINS):
        return True
    blob = f"{title} {snippet}".lower()
    if not REQUIRED_TOPIC_RE.search(blob):
        return True
    for pat in NOISE_TITLE_PATTERNS:
        if re.search(pat, blob, flags=re.I):
            return True
    # Reject clearly old-year-only articles (2020-2025 without 2026/2027)
    if re.search(r"\b202[0-5]\b", blob) and not re.search(r"\b202[6-7]\b", blob):
        return True
    if default_category == "Free Training":
        if not FREE_TRAINING_BENEFIT_RE.search(blob):
            return True
        return False
    # Must mention a prize amount in $ / USD / USDC / USDT / SOL / ETH
    if not re.search(r"(\$\s*[\d,]+|\b[\d,]+\s*(?:USD|USDC|USDT|SOL|ETH)\b)", blob, flags=re.I):
        return True
    return False


def guess_platform(url: str, fallback_label: str) -> str:
    host = (urlparse(url).netloc or "").lower().removeprefix("www.")
    mapping = {
        "lu.ma": "Luma",
        "luma.com": "Luma",
        "devfolio.co": "Devfolio",
        "taikai.network": "Taikai",
        "ethglobal.com": "ETHGlobal",
        "curiousrefuge.com": "Curious Refuge",
        "runwayml.com": "Runway",
        "klingai.com": "Kling AI",
        "hailuoai.video": "Hailuo AI",
        "lumalabs.ai": "Luma Labs",
        "pika.art": "Pika",
        "amd.com": "AMD Developer",
        "aws.amazon.com": "AWS Training",
        "skillbuilder.aws": "AWS Training",
        "cloudskillsboost.google": "Google Cloud",
        "cloud.google.com": "Google Cloud",
        "learn.microsoft.com": "Microsoft Learn",
        "nvidia.com": "NVIDIA DLI",
        "huggingface.co": "Hugging Face",
        "oracle.com": "Oracle University",
        "mongodb.com": "MongoDB University",
        "deeplearning.ai": "DeepLearning.AI",
        "databricks.com": "Databricks",
        "snowflake.com": "Snowflake",
        "hackerearth.com": "HackerEarth",
        "devpost.com": "Devpost",
        "dorahacks.io": "DoraHacks",
        "kaggle.com": "Kaggle",
        "itch.io": "itch.io",
        "gamedevjs.com": "GameDev.js",
        "algora.io": "Algora",
        "opire.dev": "Opire",
        "onlydust.com": "OnlyDust",
        "issuehunt.io": "IssueHunt",
        "bountycaster.xyz": "Bountycaster",
        "github.com": "GitHub",
        "cantina.xyz": "Cantina",
        "immunefi.com": "Immunefi",
        "codehawks.cyfrin.io": "CodeHawks",
        "hackenproof.com": "HackenProof",
        "grayswan.ai": "Gray Swan",
        "questbook.app": "Questbook",
        "gitcoin.co": "Gitcoin",
        "karmahq.xyz": "Karma GAP",
        "mlcontests.com": "MLContests",
        "agentdeadlines.com": "AgentDeadlines",
        "ainave.com": "AINave",
        "lablab.build": "lablab.ai",
        "hackster.io": "Hackster.io",
        "daker.ai": "Daker",
        "hack-nation.ai": "Hack-Nation",
        "hackmas.dev": "Hackmas",
        "news.ycombinator.com": "Hacker News",
        "dev.to": "DEV.to",
        "hackernoon.com": "HackerNoon",
        "hashnode.com": "Hashnode",
        "metaculus.com": "Metaculus",
        "greenroll.app": "Greenroll",
        "sandbase.ai": "SandBase",
        "flova.ai": "Flova AI",
        "picsart.com": "Picsart",
        "microsoft.com": "Microsoft",
        "crunchdao.com": "CrunchDAO",
        "unstop.com": "Unstop",
        "solafune.com": "Solafune",
        "agorize.com": "Agorize",
        "wazoku.com": "Wazoku",
        "topcoder.com": "Topcoder",
        "news.google.com": "Google News",
    }
    for k, v in mapping.items():
        if host == k or host.endswith("." + k):
            return v
    return host or fallback_label


def extract_deadline_hint(text: str) -> str | None:
    patterns = [
        r"(?:deadline|ends?|closes?|due|until|through|by)\s*[:\-]?\s*([A-Z][a-z]{2,8}\s+\d{1,2}(?:st|nd|rd|th)?,?\s*202[6-7])",
        r"([A-Z][a-z]{2,8}\s+\d{1,2}\s*[-–]\s*(?:[A-Z][a-z]{2,8}\s+)?\d{1,2},?\s*202[6-7])",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.I)
        if m:
            try:
                part = re.split(r"[-–]", m.group(1))[-1].strip()
                dt = dateparser.parse(part, fuzzy=True)
                if dt:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if dt >= NOW_UTC:
                        return dt.replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
            except Exception:
                continue
    return None


def fetch_google_news() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    items: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    seen_urls: set[str] = set()

    for q in GOOGLE_NEWS_QUERIES:
        rss_url = (
            "https://news.google.com/rss/search?q="
            f"{quote(q['query'], safe='')}&hl=en-US&gl=US&ceid=US:en"
        )
        q_count = 0
        try:
            resp = requests.get(rss_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            for node in root.findall(".//item")[:25]:
                title = clean_text(node.findtext("title"))
                # Strip trailing " - Publisher Name" from Google News titles
                source_el = node.find("source")
                publisher = clean_text(source_el.text) if source_el is not None else "Google News"
                if " - " in title and publisher and title.endswith(publisher):
                    title = title[: -(len(publisher) + 3)].strip()
                link = (node.findtext("link") or "").strip()
                desc = clean_text(node.findtext("description"))
                pub_raw = node.findtext("pubDate") or ""
                posted_at = NOW_UTC.isoformat()
                if pub_raw:
                    try:
                        pdt = parsedate_to_datetime(pub_raw)
                        if pdt.tzinfo is None:
                            pdt = pdt.replace(tzinfo=timezone.utc)
                        posted_at = pdt.isoformat()
                    except Exception:
                        pass

                if not link or link in seen_urls:
                    continue
                if is_noise_search_item(title, desc, link, q["default_category"]):
                    continue
                seen_urls.add(link)
                prize_m = re.search(r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?|\b[\d,]+\s*(?:USD|USDC|USDT|SOL|ETH)\b)", f"{title} {desc}", re.I)
                items.append({
                    "source_type": "Search",
                    "source_site": f"Google News ({publisher})",
                    "title": title[:130],
                    "url": link,
                    "prize_raw": prize_m.group(1) if prize_m else ("Free Training / Cert" if q["default_category"] == "Free Training" else ""),
                    "prize_usd": 0.0 if (not prize_m and q["default_category"] == "Free Training") else None,
                    "currency": "USD",
                    "deadline_iso": extract_deadline_hint(f"{title} {desc}"),
                    "deadline_raw": "",
                    "status": "open",
                    "organizer": publisher,
                    "description": desc[:340],
                    "tags": ["Google News", q["default_category"]],
                    "default_category": q["default_category"],
                    "posted_at": posted_at,
                    "location": "Online",
                })
                q_count += 1
            summary[q["name"]] = {"count": q_count, "status": "ok"}
            print(f"  [OK] {q['label']}: {q_count} items")
        except Exception as exc:
            summary[q["name"]] = {"count": 0, "status": f"error: {exc}"}
            print(f"  [ERR] {q['label']}: {exc}")
        time.sleep(1.0)

    return items, summary


def fetch_ddg_search() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    items: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    seen_urls: set[str] = set()

    try:
        from ddgs import DDGS
    except ImportError:
        print("  [WARN] ddgs package not installed; skipping DuckDuckGo search.")
        return items, {"ddgs": {"count": 0, "status": "missing_dependency"}}

    for q in DDG_QUERIES:
        q_count = 0
        try:
            with DDGS() as ddgs:
                results = list(ddgs.text(q["query"], max_results=q.get("max_results", 12)))
            for r in results:
                title = clean_text(r.get("title"))
                url = (r.get("href") or r.get("link") or "").strip()
                body = clean_text(r.get("body") or r.get("snippet"))
                if not url or url in seen_urls or not title:
                    continue
                if is_noise_search_item(title, body, url, q["default_category"]):
                    continue
                seen_urls.add(url)
                platform = guess_platform(url, q["label"])
                prize_m = re.search(r"(\$\s*[\d,]+(?:\.\d+)?(?:[ \t]*[kKmM]\b)?|\b[\d,]+\s*(?:USD|USDC|USDT|SOL|ETH)\b)", f"{title} {body}", re.I)
                items.append({
                    "source_type": "Search",
                    "source_site": platform,
                    "title": title[:130],
                    "url": url,
                    "prize_raw": prize_m.group(1) if prize_m else ("Free Training / Cert" if q["default_category"] == "Free Training" else ""),
                    "prize_usd": 0.0 if (not prize_m and q["default_category"] == "Free Training") else None,
                    "currency": "USD",
                    "deadline_iso": extract_deadline_hint(f"{title} {body}"),
                    "deadline_raw": "",
                    "status": "open",
                    "organizer": platform,
                    "description": body[:340],
                    "tags": ["Web Search", platform, q["default_category"]],
                    "default_category": q["default_category"],
                    "posted_at": NOW_UTC.isoformat(),
                    "location": "Online",
                })
                q_count += 1
            summary[q["name"]] = {"count": q_count, "status": "ok"}
            print(f"  [OK] {q['label']}: {q_count} items")
        except Exception as exc:
            summary[q["name"]] = {"count": 0, "status": f"error: {exc}"}
            print(f"  [ERR] {q['label']}: {exc}")
        time.sleep(2.0)

    return items, summary


def run_all() -> dict[str, Any]:
    print("[Jalur C] Starting Google News RSS + Web Search Discovery...")
    g_items, g_sum = fetch_google_news()
    d_items, d_sum = fetch_ddg_search()

    all_items = g_items + d_items
    summary = {**g_sum, **d_sum}

    output = {
        "fetched_at": NOW_UTC.isoformat(),
        "total_raw": len(all_items),
        "sources_summary": summary,
        "items": all_items,
    }
    RAW_SEARCH_PATH.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[Jalur C] Saved {len(all_items)} raw search items -> {RAW_SEARCH_PATH.name}")
    return output


if __name__ == "__main__":
    run_all()
