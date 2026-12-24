"""
Prize Radar — Detail Enricher with Caching (enrich_details.py)

Reads competitions from data.json, checks details_cache.json (keyed by item id),
and ONLY fetches/processes items not yet cached (unless --force is used).

Extracts structured Indonesian details per competition:
  - summary (2-3 sentences in Indonesian)
  - prize_type ("Cash" | "Cash + Credits" | "Credits/Grants" | "Token/Crypto")
  - prize_breakdown (list[str])
  - requirements (list[str])
  - deliverables (list[str])
  - key_dates (list[str])
  - detail_status ("complete" | "partial")
  - resolved_url (str)

Saves to details_cache.json and merges details into data.json & data.js.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DATA_JSON_PATH = BASE_DIR / "data.json"
DATA_JS_PATH = BASE_DIR / "data.js"
RAW_X_PATH = BASE_DIR / "raw_x.json"
CACHE_PATH = BASE_DIR / "details_cache.json"

DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")


class GeminiCompetitionDetails(BaseModel):
    clean_title: str = Field(
        description="Nama resmi kompetisi yang ringkas dan jelas (bukan kalimat hook/clickbait)."
    )
    summary: str = Field(
        description="Ringkasan 2-3 kalimat dalam Bahasa Indonesia yang jelas tentang apa yang dilombakan, siapa penyelenggaranya, dan hadiahnya."
    )
    prize_type: Literal["Cash", "Cash + Credits", "Credits/Grants", "Token/Crypto"]
    prize_breakdown: list[str] = Field(
        description="Daftar singkat pembagian hadiah (maks 6 poin, pertahankan angka USD/token aslinya)."
    )
    requirements: list[str] = Field(
        description="Daftar 2-5 poin syarat utama peserta (solo/tim, tool wajib, syarat teknis, batasan wilayah) dalam Bahasa Indonesia."
    )
    deliverables: list[str] = Field(
        description="Daftar 2-5 poin materi yang wajib dikumpulkan (video demo, repo GitHub, live URL, post X, dll.) dalam Bahasa Indonesia."
    )
    key_dates: list[str] = Field(
        description="Daftar 1-4 jadwal penting (deadline submit, pengumuman pemenang, dll.) dalam Bahasa Indonesia."
    )
    difficulty: Literal["Easy", "Medium", "Hard"] = Field(
        description="Easy untuk pemula/konten ringan, Medium untuk tingkat lanjut/prototipe AI/film AI, Hard untuk pro/protokol/ML/hadiah sangat besar."
    )
    difficulty_reason: str = Field(
        description="1 kalimat Bahasa Indonesia menjelaskan alasan estimasi tingkat kesulitan tersebut."
    )
    required_tools: list[str] = Field(
        default_factory=list,
        description="Daftar nama tool, API, SDK, atau platform yang WAJIB digunakan/diintegrasikan peserta jika disebutkan (maks 6 item, kosongkan jika bebas).",
    )
    allowed_tools: list[str] = Field(
        default_factory=list,
        description="Daftar nama tool, framework, model AI, atau platform yang BOLEH atau disarankan dipakai peserta (maks 6 item).",
    )
    sponsors: list[str] = Field(
        default_factory=list,
        description="Daftar nama sponsor, partner, atau penyelenggara resmi kompetisi yang disebut di teks (maks 8 item).",
    )


_GEMINI_CLIENT: Any = None


def get_gemini_client() -> Any:
    """Lazily initialize google-genai Client when GEMINI_API_KEY is available."""
    global _GEMINI_CLIENT
    if _GEMINI_CLIENT is not None:
        return _GEMINI_CLIENT
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from google import genai
        _GEMINI_CLIENT = genai.Client(api_key=api_key)
        return _GEMINI_CLIENT
    except Exception as exc:
        print(f"  [Gemini] Init warning (falling back to heuristic): {exc}")
        return None


def enrich_with_gemini(
    item: dict[str, Any],
    combined_text: str,
    detail_status: str,
    resolved_url: str,
) -> dict[str, Any] | None:
    """Use Gemini Interactions API with structured JSON output to extract crisp Indonesian details."""
    client = get_gemini_client()
    if client is None:
        return None

    prompt = (
        f"Judul mentah: {item.get('title', '')}\n"
        f"Kategori: {item.get('category', '')}\n"
        f"Platform/Sumber: {item.get('platform', '')} ({'+'.join(item.get('sources') or [])})\n"
        f"Penyelenggara: {item.get('organizer', '')}\n"
        f"Hadiah terdeteksi: {item.get('prize_display', '')} (${item.get('prize_usd', 0):,.0f})\n"
        f"Deadline ISO: {item.get('deadline_iso') or 'Belum pasti'}\n"
        f"Deadline raw: {item.get('deadline_raw', '')}\n"
        f"Lokasi: {item.get('location', 'Online')}\n"
        f"Status ekstraksi halaman: {detail_status}\n\n"
        f"Teks sumber:\n{combined_text[:3600]}"
    )

    try:
        interaction = client.interactions.create(
            model=DEFAULT_GEMINI_MODEL,
            store=False,
            system_instruction=(
                "Kamu adalah analis kompetisi global (hackathon AI, kontes video AI, dan kompetisi kripto/Web3). "
                "Ekstrak informasi akurat dari teks sumber ke dalam Bahasa Indonesia yang natural, ringkas, dan faktual. "
                "Jangan mengarang angka hadiah atau tanggal yang tidak ada di teks."
            ),
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": GeminiCompetitionDetails.model_json_schema(),
            },
        )
        raw_json = interaction.output_text
        if not raw_json:
            return None
        parsed = GeminiCompetitionDetails.model_validate_json(raw_json)
        return {
            "clean_title": parsed.clean_title.strip(),
            "summary": parsed.summary.strip(),
            "difficulty": parsed.difficulty,
            "difficulty_reason": parsed.difficulty_reason.strip(),
            "prize_type": parsed.prize_type,
            "prize_breakdown": parsed.prize_breakdown[:8],
            "requirements": parsed.requirements[:5],
            "deliverables": parsed.deliverables[:5],
            "key_dates": parsed.key_dates[:4],
            "required_tools": parsed.required_tools[:6],
            "allowed_tools": parsed.allowed_tools[:6],
            "sponsors": parsed.sponsors[:8],
            "detail_status": detail_status,
            "resolved_url": resolved_url,
            "enriched_by": f"gemini:{DEFAULT_GEMINI_MODEL}",
            "enriched_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        print(f"  [Gemini] Fallback to heuristic ({exc})")
        return None

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0",
}

BLOCKED_SIGNALS = (
    "just a moment",
    "attention required",
    "cloudflare",
    "enable javascript",
    "access denied",
    "verify you are human",
    "checking your browser",
)


def clean_ws(text: str | None) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def load_raw_x_map() -> dict[str, str]:
    """Map tweet_url -> full raw tweet text."""
    if not RAW_X_PATH.exists():
        return {}
    try:
        raw = json.loads(RAW_X_PATH.read_text(encoding="utf-8"))
        return {
            (it.get("tweet_url") or ""): (it.get("text") or "")
            for it in (raw.get("items") or [])
            if it.get("tweet_url")
        }
    except Exception:
        return {}


def is_blocked_html(html: str, status_code: int) -> bool:
    if status_code in (401, 403, 429, 503):
        return True
    if len(html.strip()) < 250:
        return True
    # Only check challenge signatures on small pages or <title> so full SSR pages with CDN links aren't falsely flagged
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html[:4000], flags=re.I | re.S)
    title_low = (title_m.group(1) if title_m else "").lower()
    if any(sig in title_low for sig in ("just a moment", "attention required", "access denied", "verify you are human")):
        return True
    if len(html) < 12000:
        low = html[:3000].lower()
        if any(sig in low for sig in BLOCKED_SIGNALS):
            return True
    return False


def fetch_page(url: str, timeout: int = 14) -> tuple[str, str, bool]:
    """Return (final_url, html_or_text, ok)."""
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, allow_redirects=True)
        final_url = resp.url or url
        if is_blocked_html(resp.text, resp.status_code):
            return final_url, "", False
        return final_url, resp.text, resp.status_code == 200
    except Exception:
        return url, "", False


# ---------------------------------------------------------------------------
# SOURCE-SPECIFIC EXTRACTORS
# ---------------------------------------------------------------------------
def extract_devpost(url: str) -> dict[str, Any]:
    final_url, html, ok = fetch_page(url)
    if not ok:
        return {"ok": False, "resolved_url": final_url}

    soup = BeautifulSoup(html, "html.parser")
    desc_el = soup.select_one("#challenge-description") or soup.select_one(".challenge-description")
    desc_text = clean_ws(desc_el.get_text(" ", strip=True)) if desc_el else ""

    # Prizes breakdown
    prize_breakdown: list[str] = []
    for p_el in soup.select("#prizes .prize, .prizes .prize"):
        title_el = p_el.select_one("h6, h5, .prize-title")
        val_el = p_el.select_one(".prize-value, strong")
        p_title = clean_ws(title_el.get_text(" ", strip=True)) if title_el else ""
        p_val = clean_ws(val_el.get_text(" ", strip=True)) if val_el else ""
        line = f"{p_title} — {p_val}".strip(" —") if p_val and p_val not in p_title else p_title
        if line and line not in prize_breakdown:
            prize_breakdown.append(line[:140])

    # Requirements & eligibility
    req_el = soup.select_one("#challenge-requirements") or soup.select_one("#eligibility")
    req_text = clean_ws(req_el.get_text("\n", strip=True)) if req_el else ""

    # Sponsors from Devpost sponsor section
    sponsors: list[str] = []
    for sp_el in soup.select("#sponsors img[alt], .sponsors img[alt], .sponsor-logo img[alt], #challenge-sponsors img[alt]"):
        alt = clean_ws(sp_el.get("alt") or "")
        if alt and len(alt) <= 60 and alt.lower() not in ("sponsor", "logo", "devpost") and alt not in sponsors:
            sponsors.append(alt)

    # Full page body fallback
    main_text = clean_ws((desc_text + "\n" + req_text).strip())
    if not main_text:
        meta = soup.find("meta", attrs={"name": "description"})
        main_text = clean_ws(meta.get("content", "")) if meta else ""

    return {
        "ok": bool(main_text or prize_breakdown),
        "resolved_url": final_url,
        "raw_text": main_text[:4000],
        "prize_breakdown": prize_breakdown[:8],
        "sponsors": sponsors[:8],
    }


def extract_superteam(url: str) -> dict[str, Any]:
    slug_m = re.search(r"/listing/([^/?#]+)", url)
    slug = slug_m.group(1) if slug_m else ""
    if slug:
        # Try Superteam listing detail API
        for api_url in (
            f"https://superteam.fun/api/listings/details/{slug}",
            f"https://superteam.fun/api/listings/{slug}",
        ):
            try:
                r = requests.get(api_url, headers=HTTP_HEADERS, timeout=12)
                if r.status_code == 200 and "json" in r.headers.get("content-type", ""):
                    data = r.json()
                    if isinstance(data, dict) and (data.get("description") or data.get("title")):
                        desc_html = data.get("description") or ""
                        desc_text = clean_ws(BeautifulSoup(desc_html, "html.parser").get_text("\n", strip=True))
                        rewards = data.get("rewards") or {}
                        token = data.get("token") or "USDC"
                        breakdown = []
                        if isinstance(rewards, dict):
                            for k, v in rewards.items():
                                breakdown.append(f"{k.title()}: {v:,} {token}" if isinstance(v, (int, float)) else f"{k.title()}: {v} {token}")
                        elif isinstance(rewards, list):
                            for idx, v in enumerate(rewards, 1):
                                breakdown.append(f"Juara {idx}: {v:,} {token}" if isinstance(v, (int, float)) else f"Juara {idx}: {v}")
                        elig = clean_ws(BeautifulSoup(data.get("eligibility") or "", "html.parser").get_text(" ", strip=True))
                        return {
                            "ok": True,
                            "resolved_url": url,
                            "raw_text": f"{desc_text}\n{elig}".strip()[:4000],
                            "prize_breakdown": breakdown[:8],
                        }
            except Exception:
                pass

    # HTML fallback
    final_url, html, ok = fetch_page(url)
    if not ok:
        return {"ok": False, "resolved_url": final_url}
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", attrs={"name": "description"})
    body = clean_ws(soup.get_text("\n", strip=True))
    desc = clean_ws(meta.get("content", "")) if meta else ""
    return {
        "ok": len(body) > 300,
        "resolved_url": final_url,
        "raw_text": f"{desc}\n{body[:3000]}".strip(),
        "prize_breakdown": [],
    }


def extract_generic_landing(url: str) -> dict[str, Any]:
    final_url, html, ok = fetch_page(url)
    if not ok:
        return {"ok": False, "resolved_url": final_url}
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()
    meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
    meta_desc = clean_ws(meta.get("content", "")) if meta else ""
    blocks = []
    for el in soup.select("h1, h2, h3, p, li"):
        t = clean_ws(el.get_text(" ", strip=True))
        if 15 <= len(t) <= 400 and t not in blocks:
            blocks.append(t)
        if len(blocks) >= 35:
            break
    raw_text = "\n".join(([meta_desc] if meta_desc else []) + blocks)
    return {
        "ok": len(raw_text) >= 120,
        "resolved_url": final_url,
        "raw_text": raw_text[:4000],
        "prize_breakdown": [],
    }


# ---------------------------------------------------------------------------
# STRUCTURED INDONESIAN SYNTHESIZER
# ---------------------------------------------------------------------------
def detect_prize_type(item: dict[str, Any], text: str) -> str:
    if item.get("category") == "Free Training":
        return "Credits/Grants"
    prize_blob = f"{item.get('prize_display', '')} {item.get('platform', '')}".lower()
    full_blob = f"{prize_blob} {text}".lower()

    # Explicitly flag non-cash / credit-only prizes (e.g. ForgeHacks, Ryze Hacks, Zyrelyx)
    if any(
        k in full_blob
        for k in (
            "this is not a cash prize",
            "cash portion is $0",
            "total value includes non-cash items",
            "allocated as live enterprise infrastructure",
            "non-cash prizes",
        )
    ):
        return "Credits/Grants"

    has_token = (
        any(k in prize_blob for k in ("usdc", "usdt", "usdg", "pyusd", " sol", " eth", "superteam"))
        or bool(re.search(r"\b\d[\d,]*\s*(?:usdc|usdt|usdg|sol|eth)\b", full_blob))
        or (item.get("category") == "Crypto" and any(k in full_blob for k in ("usdc", "usdt", "onchain bounty", "crypto prize", "token reward")))
    )
    has_credits = any(k in full_blob for k in ("credit", "credits", "subscription", "mac studio", "macbook", "vision pro", "api credit", "gpu credit", "free generation"))
    has_grant = any(k in full_blob for k in ("pre-seed", "accelerator", "grant", "funding"))
    has_cash = any(k in full_blob for k in ("in cash", "cash prize", "prize pool", "$", "usd"))

    if has_token and not has_credits:
        return "Token/Crypto"
    if has_grant and not any(k in full_blob for k in ("in cash", "cash prize", "prize pool", "bounty")):
        return "Credits/Grants"
    if has_cash and has_credits:
        return "Cash + Credits"
    if has_credits and not has_cash:
        return "Credits/Grants"
    if has_token:
        return "Token/Crypto"
    return "Cash"


def extract_prize_breakdown_from_text(text: str) -> list[str]:
    out: list[str] = []
    patterns = [
        r"(?:1st|2nd|3rd|4th|5th|first|second|third|grand\s+prize|top\s+prize|gold\s+prize|silver\s+prize|bronze\s+prize|fan\s+favou?rite|\d+\s+(?:more\s+)?winners?)[^\n.;]{0,75}(?:\$[\d,]+(?:\.\d+)?[kKmM]?|\d[\d,]*\s*(?:USD|USDC|USDT|SOL|ETH))",
        r"(?:\$[\d,]+(?:\.\d+)?[kKmM]?|\d[\d,]*\s*(?:USD|USDC|USDT|SOL|ETH))\s+(?:for|each|per)\s+[^\n.;]{3,65}",
        r"(?:Engagement Rewards|Content Rewards|Top Prize|Total Prize Pool)\s*:\s*[^\n]{3,60}",
    ]
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.I):
            s = clean_ws(m.group(0)).lstrip("•▪▸>→-🥇🥈🥉🎖🏆💰🔥 ")
            if 6 <= len(s) <= 130 and s not in out:
                out.append(s)
            if len(out) >= 6:
                return out
    return out


def extract_requirements(item: dict[str, Any], text: str) -> list[str]:
    low = text.lower()
    reqs: list[str] = []

    # Location / global scope
    loc = item.get("location") or "Online"
    if "online" in loc.lower() or "global" in low or "worldwide" in low:
        reqs.append("Terbuka secara global / online untuk peserta internasional.")
    else:
        reqs.append(f"Lokasi / cakupan: {loc}.")

    # Team / solo
    if re.search(r"\b(solo|individual)\b", low) and re.search(r"\bteam\b", low):
        reqs.append("Dapat diikuti secara individu (solo) maupun tim.")
    elif re.search(r"\bteam\b", low):
        team_m = re.search(r"(?:teams?\s+of\s+(?:up\s+to\s+)?\d+(?:\s*[-–]\s*\d+)?)", low)
        reqs.append(f"Format tim ({team_m.group(0)}) — cek detail aturan anggota di halaman resmi." if team_m else "Terbuka untuk pendaftaran tim maupun builder.")
    else:
        reqs.append("Terbuka untuk kreator/developer individu maupun tim (cek batas anggota di rules).")

    # Tool / platform / ecosystem requirements
    tools = []
    for kw, label in [
        ("higgsfield", "platform Higgsfield"),
        ("kling", "Kling AI"),
        ("runway", "Runway"),
        ("happywan", "model HappyWan / Topview"),
        ("elevenlabs", "ElevenLabs API"),
        ("twilio", "Twilio Voice/AI API"),
        ("coingecko", "CoinGecko API"),
        ("solana", "ekosistem Solana"),
        ("ethereum", "ekosistem Ethereum"),
        ("bnb chain", "BNB Chain / Binance Wallet"),
        ("kaggle", "platform Kaggle"),
        ("atlassian", "Atlassian Forge / Rovo"),
        ("jetbrains", "JetBrains"),
        ("fireworks", "Fireworks AI / Nexus"),
        ("mcp", "API atau MCP Server"),
    ]:
        if kw in low and label not in tools:
            tools.append(label)
    if tools:
        reqs.append(f"Wajib menggunakan / berintegrasi dengan: {', '.join(tools[:3])}.")

    # Eligibility restrictions
    if re.search(r"\b(student|college|high\s+school|teen|university)\b", low):
        reqs.append("Perhatikan syarat status peserta (terdapat ketentuan pelajar/mahasiswa pada halaman lomba).")
    if re.search(r"\b(18\+|18\s+years|age\s+of\s+majority)\b", low):
        reqs.append("Peserta minimal berusia 18 tahun (atau sesuai batas usia legal di negara masing-masing).")
    if re.search(r"\b(ofac|sanction|us\s+only|connecticut|united\s+states\s+only)\b", low):
        reqs.append("Terdapat batasan wilayah tertentu — pastikan negara Anda termasuk dalam daftar eligible di rules.")
    if re.search(r"\b(45-90\s+second|1–5\s+minute|short\s+film|green\s+color)\b", low):
        m_spec = re.search(r"(45-90\s+seconds?|1[–-]5\s+minutes?|green\s+color[^.\n]*)", text, flags=re.I)
        if m_spec:
            reqs.append(f"Ketentuan kreatif khusus: {clean_ws(m_spec.group(0))}.")

    return reqs[:5]


def extract_deliverables(item: dict[str, Any], text: str) -> list[str]:
    low = text.lower()
    delivs: list[str] = []

    if re.search(r"\b(github|open[- ]source|repository|repo|source\s+code)\b", low):
        delivs.append("Repositori kode sumber (GitHub / public repo).")
    if re.search(r"\b(video\s+demo|demo\s+video|youtube|vimeo|loom)\b", low):
        delivs.append("Video demo proyek / presentasi singkat.")
    if re.search(r"\b(short\s+film|film|teaser|trailer|pilot|45-90\s+second|video\s+contest|video\s+challenge|animation)\b", low) or item.get("category") == "Video Contest":
        delivs.append("Karya video / film AI sesuai tema dan durasi lomba.")
    if re.search(r"\b(post\s+it\s+on\s+x|x\s+thread|tweet|article|blog|writing)\b", low):
        delivs.append("Publikasi thread/post di X atau artikel sesuai instruksi, lalu kirim tautannya.")
    if re.search(r"\b(live\s+url|deployed|working\s+app|live\s+demo|prototype|submission\s+form|devpost)\b", low):
        delivs.append("Tautan aplikasi/prototipe aktif (Live URL) dan deskripsi proyek di form pendaftaran.")

    if not delivs:
        if item.get("category") == "Crypto":
            delivs.append("Prototipe / smart contract / produk Web3 beserta link demo dan repositori.")
        elif item.get("category") == "Video Contest":
            delivs.append("Karya video AI yang dipublikasikan dan dikirimkan lewat halaman kontes.")
        elif item.get("category") == "Grants":
            delivs.append("Proposal proyek, roadmap/milestone, estimasi dana, serta prototipe atau repositori GitHub.")
        elif item.get("category") == "Game Dev":
            delivs.append("Build game yang bisa dimainkan (WebGL/PC/itch.io), video gameplay singkat, serta deskripsi/kode sumber.")
        elif item.get("category") == "Dev Bounties":
            delivs.append("Pull Request (PR) yang lolos review & test pada issue GitHub terkait.")
        elif item.get("category") == "Security":
            delivs.append("Laporan kerentanan (PoC / exploit / audit report) yang valid sesuai ruang lingkup kompetisi.")
        elif item.get("category") == "Writing":
            delivs.append("Artikel teknis / tutorial / thread yang dipublikasikan sesuai tema dan tag resmi kontes.")
        else:
            delivs.append("Aplikasi/agen AI fungsional, video demo, serta repositori kode atau live URL.")

    return delivs[:5]


def extract_key_dates(item: dict[str, Any], text: str) -> list[str]:
    dates: list[str] = []
    if item.get("deadline_iso"):
        try:
            dt = datetime.fromisoformat(item["deadline_iso"].replace("Z", "+00:00"))
            dates.append(f"Batas akhir pengumpulan (Deadline): {dt.strftime('%d %b %Y, %H:%M UTC')}")
        except Exception:
            pass
    if item.get("deadline_raw") and item["deadline_raw"] not in str(dates):
        dates.append(f"Periode jadwal: {item['deadline_raw']}")

    # Additional date mentions from text (e.g. Results on Dec 16, Dec 10: Entries Open)
    for pat in (
        r"(?:results?|winners?|judging)\s+(?:on|announced)?\s*[:\-]?\s*[A-Z][a-z]{2,8}\s+\d{1,2}(?:,?\s*202\d)?(?:\s*,?\s*\d{1,2}:\d{2}\s*UTC)?",
        r"(?:submissions?\s+close|closes?|ends?|runs?)\s*[:\-]?\s*[A-Z][a-z]{2,8}\s+\d{1,2}(?:\s*[-–]\s*(?:[A-Z][a-z]{2,8}\s+)?\d{1,2})?(?:,?\s*202\d)?",
    ):
        for m in re.finditer(pat, text, flags=re.I):
            s = clean_ws(m.group(0))
            if s and not any(s.lower() in d.lower() for d in dates):
                dates.append(s)
            if len(dates) >= 4:
                break

    if not dates:
        dates.append("Tanggal deadline pasti belum tercantum — cek pengumuman terbaru di halaman resmi.")
    return dates[:4]


def build_indonesian_summary(item: dict[str, Any], prize_type: str, raw_text: str, detail_status: str) -> str:
    title = item.get("title", "Kompetisi ini")
    org = item.get("organizer") or item.get("platform") or "penyelenggara internasional"
    cat = item.get("category", "AI Build")
    prize = item.get("prize_display") or f"${item.get('prize_usd', 0):,.0f}"
    platform = item.get("platform", "Web")

    cat_desc = {
        "AI Build": "kompetisi pengembangan AI / hackathon",
        "Video Contest": "kontes video & film kreatif berbasis AI",
        "Crypto": "kompetisi / bounty ekosistem Web3 & kripto",
        "Grants": "program dana hibah (grant) pengembangan proyek",
        "Game Dev": "game jam / kompetisi pengembangan game berhadiah",
        "Dev Bounties": "bounty open-source berbayar per Pull Request / task",
        "Security": "kompetisi audit keamanan / AI red teaming / CTF",
        "Writing": "kontes penulisan teknis, tutorial developer, atau forecasting",
    }.get(cat, "kompetisi internasional")

    s1 = f"{title} adalah {cat_desc} yang diselenggarakan oleh {org} (via {platform}) dengan total hadiah {prize} ({prize_type})."

    # Extract a short focus snippet from raw_text or description
    snippet = ""
    candidates = [ln.strip() for ln in raw_text.splitlines() if 35 <= len(ln.strip()) <= 220]
    for c in candidates:
        if c.lower() != title.lower() and not c.lower().startswith(("http", "cookie", "sign in", "log in")):
            snippet = c
            break
    if not snippet:
        snippet = item.get("description", "")

    if snippet:
        snippet_short = snippet[:170].rstrip(" ,;:")
        s2 = f"Fokus utama tantangan ini meliputi: \"{snippet_short}\"."
    else:
        s2 = "Peserta diminta membangun karya orisinal sesuai tema lomba dan mengirimkannya sebelum tenggat waktu."

    if detail_status == "partial":
        s3 = "Sebagian detail diambil dari ringkasan post/sumber utama karena halaman detail dibatasi; silakan cek tautan resmi untuk aturan lengkap."
    else:
        s3 = "Detail hadiah, syarat, dan jadwal telah diekstrak dari halaman resmi kompetisi."

    return f"{s1} {s2} {s3}"


def estimate_difficulty(item: dict[str, Any], text: str) -> tuple[str, str]:
    """Estimate competition difficulty: Easy (Pemula), Medium (Lanjut), or Hard (Pro)."""
    title = (item.get("title") or "").lower()
    tags = " ".join(item.get("tags") or []).lower()
    platform = (item.get("platform") or "").lower()
    cat = item.get("category") or ""
    if cat == "Free Training":
        return (
            "Easy",
            "Ramah pemula hingga menengah: materi pelatihan resmi terstruktur, gratis diakses global, dan bisa dikerjakan mandiri sesuai kecepatan sendiri.",
        )
    prize = float(item.get("prize_usd") or 0)
    blob = f" {title} {tags} {platform} {text} ".lower()

    score = 0
    reasons_easy: list[str] = []
    reasons_hard: list[str] = []

    # Easy / Beginner-friendly signals
    if "beginner friendly" in blob or "no-code" in blob or "no coding" in blob or "vibe coding" in blob:
        score -= 3
        reasons_easy.append("berlabel ramah pemula / no-code")
    if any(k in blob for k in ("x thread", "article", "writing", "drawing challenge", "prompt battle", "meme", "share our")):
        score -= 3
        reasons_easy.append("format konten kreatif / tulisan / prompt tanpa coding berat")
    if any(k in blob for k in ("high school", "teen", "student")) and prize < 30_000:
        score -= 2
        reasons_easy.append("ditujukan untuk pelajar/mahasiswa")
    if prize <= 1_500 and not any(k in blob for k in ("smart contract", "zk", "protocol", "mainnet")):
        score -= 1

    # Hard / Pro signals
    if any(k in blob for k in ("kaggle", "quantum", "qnx", "embedded", "firmware", "zero-knowledge", " zk ", "mainnet", "perps", "pre-seed", "accelerator", "autonomous capital", "trading engine")):
        score += 3
        reasons_hard.append("membutuhkan keahlian teknis mendalam (protokol/ML/sistem kompleks)")
    if any(k in blob for k in ("smart contract", "multi-agent", "production", "enterprise", "defi", "onchain", "nas", "agent harness", "generalist gaming agent")):
        score += 2
        reasons_hard.append("mencakup arsitektur produksi / smart contract / multi-agent")
    if prize >= 100_000:
        score += 2
        reasons_hard.append(f"prize pool besar (${prize:,.0f}) dengan persaingan global ketat")
    elif prize >= 50_000:
        score += 1

    # Classify
    if score <= -2:
        reason = (
            f"Cocok untuk pemula: {', '.join(reasons_easy[:2])}."
            if reasons_easy
            else "Cocok untuk pemula dengan ruang lingkup tugas yang ringan dan cepat dikerjakan."
        )
        return "Easy", reason

    if score >= 3:
        reason = (
            f"Tingkat Pro: {', '.join(reasons_hard[:2])}."
            if reasons_hard
            else "Tingkat Pro karena kompleksitas teknis tinggi dan persaingan internasional yang ketat."
        )
        return "Hard", reason

    # Medium default
    if cat == "Video Contest":
        reason = "Tingkat lanjut: perlu produksi video/film AI yang rapi, storytelling kuat, dan penguasaan tool generatif."
    elif cat == "Crypto":
        reason = "Tingkat lanjut: membutuhkan pemahaman dasar Web3/API blockchain dan pengiriman prototipe/konten yang solid."
    elif cat == "Grants":
        reason = "Tingkat lanjut: membutuhkan proposal proyek yang jelas, rencana eksekusi/milestone, dan bukti kemampuan teknis (MVP/repo)."
    elif cat == "Game Dev":
        reason = "Tingkat lanjut: membutuhkan pengembangan game playable (Unity/Godot/Unreal/WebGL) yang rapi sesuai tema jam/kontes."
    elif cat == "Dev Bounties":
        reason = "Tingkat lanjut: perlu memahami codebase open-source terkait dan mengirimkan Pull Request yang bersih serta teruji."
    elif cat == "Security":
        reason = "Tingkat lanjut: membutuhkan analisis keamanan / red teaming mendalam dan bukti eksploitasi (PoC) yang terverifikasi."
    elif cat == "Writing":
        reason = "Tingkat lanjut: perlu penulisan teknis yang terstruktur, contoh kode/demo nyata, dan penyajian yang jelas."
    else:
        reason = "Tingkat lanjut: perlu membangun prototipe aplikasi atau agen AI fungsional dengan integrasi API/SDK."
    return "Medium", reason


TOOL_CATALOG: list[tuple[str, str]] = [
    (r"\bgemini\b", "Gemini API"),
    (r"\bgoogle\s+cloud\b|\bgcp\b|\bcloud\s+run\b", "Google Cloud"),
    (r"\bvertex\s+ai\b", "Vertex AI"),
    (r"\bgoogle\s+ai\s+studio\b", "Google AI Studio"),
    (r"\bantigravity\b", "Antigravity"),
    (r"\bopenai\b|\bgpt-?4\b|\bgpt-?5\b|\bchatgpt\b", "OpenAI API"),
    (r"\bclaude\b|\banthropic\b", "Claude / Anthropic"),
    (r"\batlassian\b|\bforge\b|\brovo\b|\bjira\b", "Atlassian Forge"),
    (r"\baws\b|\bamazon\s+web\s+services\b|\bbedrock\b", "AWS / Bedrock"),
    (r"\bazure\b|\bmicrosoft\s+foundry\b|\bcopilot\s+studio\b", "Microsoft Azure"),
    (r"\bnvidia\b|\bcuda\b|\bnim\b", "NVIDIA"),
    (r"\bhugging\s*face\b|\bgradio\b", "Hugging Face"),
    (r"\blangchain\b|\blanggraph\b", "LangChain"),
    (r"\bcrewai\b", "CrewAI"),
    (r"\bmcp\b|\bmodel\s+context\s+protocol\b", "MCP"),
    (r"\belevenlabs\b", "ElevenLabs"),
    (r"\blivekit\b", "LiveKit"),
    (r"\bsupabase\b", "Supabase"),
    (r"\bvercel\b|\bv0\b", "Vercel"),
    (r"\bcloudflare\b", "Cloudflare"),
    (r"\bfirebase\b", "Firebase"),
    (r"\bdocker\b", "Docker"),
    (r"\bnext\.?js\b", "Next.js"),
    (r"\breact\b", "React"),
    (r"\bpython\b", "Python"),
    (r"\bpytorch\b", "PyTorch"),
    (r"\btensorflow\b", "TensorFlow"),
    (r"\bstreamlit\b", "Streamlit"),
    (r"\bsolana\b|\banchor\b", "Solana"),
    (r"\bethereum\b|\bsolidity\b|\bfoundry\b", "Ethereum / Solidity"),
    (r"\bbase\s+(?:chain|network|mainnet|sepolia|onchain)\b|\bonchainkit\b", "Base"),
    (r"\bsui\s+(?:network|blockchain|move|sdk)\b", "Sui"),
    (r"\baptos\b", "Aptos"),
    (r"\barbitrum\b", "Arbitrum"),
    (r"\bpolygon\b", "Polygon"),
    (r"\bstarknet\b|\bcairo\b", "Starknet"),
    (r"\brunway\b|\bgen-?[234]\b", "Runway"),
    (r"\bkling\b", "Kling AI"),
    (r"\bpixverse\b", "PixVerse"),
    (r"\bhiggsfield\b", "Higgsfield"),
    (r"\bveo\b", "Google Veo"),
    (r"\bsora\b", "OpenAI Sora"),
    (r"\bpika\s+(?:labs|art|video)\b|\bpika\s+2\b", "Pika"),
    (r"\bhailuo\b|\bminimax\b", "Hailuo / MiniMax"),
    (r"\bluma\s+(?:dream\s+machine|labs|ray)\b", "Luma Dream Machine"),
    (r"\bflova\b", "Flova AI"),
    (r"\bsandbase\b", "SandBase"),
    (r"\bpicsart\b", "Picsart"),
    (r"\bmeshy\b", "Meshy 3D"),
    (r"\bunity\b", "Unity"),
    (r"\bunreal\s+engine\b|\buefn\b", "Unreal Engine"),
    (r"\bgodot\b", "Godot"),
    (r"\broblox\b", "Roblox Studio"),
    (r"\bthree\.?js\b", "Three.js"),
    (r"\bphaser\b", "Phaser"),
    (r"\bgithub\b", "GitHub"),
    (r"\bstripe\b", "Stripe"),
    (r"\btwilio\b", "Twilio"),
    (r"\bmongodb\b", "MongoDB"),
    (r"\bredis\b", "Redis"),
    (r"\bsnowflake\b", "Snowflake"),
    (r"\bdatabricks\b", "Databricks"),
    (r"\bdigitalocean\b", "DigitalOcean"),
    (r"\bgroq\b", "Groq"),
    (r"\bperplexity\b", "Perplexity"),
    (r"\bmistral\b", "Mistral"),
    (r"\bdeepseek\b", "DeepSeek"),
    (r"\bn8n\b", "n8n"),
    (r"\bfigma\b", "Figma"),
    (r"\bkaggle\b", "Kaggle"),
    (r"\bcursor\b", "Cursor"),
    (r"\bamd\b|\brocm\b|\binstinct\b", "AMD ROCm / Instinct"),
    (r"\boracle\b|\boci\b", "Oracle Cloud (OCI)"),
]

CATEGORY_DEFAULT_ALLOWED_TOOLS: dict[str, list[str]] = {
    "AI Build": ["Gemini / Claude / OpenAI API", "Python / Next.js", "Vercel / Cloud Run"],
    "Video Contest": ["Runway / Kling / Veo / PixVerse", "ElevenLabs", "CapCut / DaVinci Resolve"],
    "Crypto": ["Solana / EVM SDK", "Foundry / Anchor", "Next.js + TypeScript"],
    "Grants": ["Open-Source Stack", "GitHub Repo", "Live Web Demo"],
    "Game Dev": ["Godot / Unity / Unreal", "Phaser / Three.js", "WebGL / itch.io"],
    "Dev Bounties": ["GitHub PR / Git", "TypeScript / Python / Rust", "Unit Tests"],
    "Security": ["Foundry / Hardhat", "Slither / Echidna", "Python PoC"],
    "Writing": ["Markdown / MDX", "Diagrams & Code Snippets", "Live Demo / GitHub"],
    "Free Training": ["Cloud Console / Free Sandbox", "GitHub Account", "Browser / CLI"],
}

GENERIC_ORGANIZER_SKIP = {
    "web", "online", "x", "devpost", "dorahacks", "hacklist", "greenroll",
    "unstop", "hackerearth", "superteam", "superteam earn", "itch.io", "dev.to",
    "curious refuge", "taikai", "luma", "google news", "unknown",
}


def extract_tools_and_sponsors(
    item: dict[str, Any],
    text: str,
    dom_sponsors: list[str] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Extract required_tools, allowed_tools, and sponsors from competition metadata and text."""
    title_org = f"{item.get('title', '')} {item.get('organizer', '')}".lower()
    full_blob = f"{title_org}\n{text or ''}".lower()

    required_tools: list[str] = []
    allowed_tools: list[str] = []

    req_signal_re = re.compile(
        r"(?:must\s+use|required\s+to\s+use|built\s+(?:with|on|using)|powered\s+by|"
        r"wajib\s+(?:menggunakan|pakai)|using\s+the|integrate\s+with|sdk|api)",
        flags=re.I,
    )

    for pattern, label in TOOL_CATALOG:
        m_title = re.search(pattern, title_org, flags=re.I)
        if m_title:
            if label not in required_tools:
                required_tools.append(label)
            continue
        m_full = re.search(pattern, full_blob, flags=re.I)
        if m_full:
            start = max(0, m_full.start() - 70)
            end = min(len(full_blob), m_full.end() + 70)
            window = full_blob[start:end]
            if req_signal_re.search(window):
                if label not in required_tools:
                    required_tools.append(label)
            else:
                if label not in allowed_tools and label not in required_tools:
                    allowed_tools.append(label)

    # Supplement allowed_tools with practical category defaults if very sparse
    cat = item.get("category") or "AI Build"
    if len(allowed_tools) < 2:
        for fallback_tool in CATEGORY_DEFAULT_ALLOWED_TOOLS.get(cat, []):
            if fallback_tool not in allowed_tools and fallback_tool not in required_tools:
                allowed_tools.append(fallback_tool)
            if len(allowed_tools) >= 4:
                break

    # Extract sponsors from DOM + organizer + text patterns
    sponsors: list[str] = []
    for sp in dom_sponsors or []:
        sp_clean = clean_ws(sp)
        if sp_clean and sp_clean.lower() not in GENERIC_ORGANIZER_SKIP and sp_clean not in sponsors:
            sponsors.append(sp_clean)

    org = clean_ws(item.get("organizer") or "")
    if org and org.lower() not in GENERIC_ORGANIZER_SKIP and org not in sponsors:
        sponsors.append(org)

    raw_text = text or ""
    for sp_pat in (
        r"(?:sponsored\s+by|powered\s+by|presented\s+by|hosted\s+by|in\s+partnership\s+with|co-?hosted\s+by|backed\s+by)\s+([A-Z][A-Za-z0-9&.\- ]{2,42})",
    ):
        for m in re.finditer(sp_pat, raw_text):
            cand = re.split(r"\b(?:to|for|with|and\s+the|on|in|at|featuring|offering|is|are)\b|[.,;:\n|]", m.group(1), maxsplit=1)[0].strip(" -–—")
            if 2 <= len(cand) <= 40 and cand.lower() not in GENERIC_ORGANIZER_SKIP and cand not in sponsors:
                sponsors.append(cand)

    return required_tools[:6], allowed_tools[:6], sponsors[:8]


def enrich_single(item: dict[str, Any], raw_x_map: dict[str, str]) -> dict[str, Any]:
    url = item.get("url") or ""
    x_url = item.get("x_url") or ""
    platform = item.get("platform") or ""
    sources = item.get("sources") or ["Web"]

    full_tweet = raw_x_map.get(x_url, "") if x_url else ""
    fetched: dict[str, Any] = {"ok": False, "resolved_url": url, "raw_text": "", "prize_breakdown": [], "sponsors": []}

    is_x_only_link = "x.com/" in url.lower() or "twitter.com/" in url.lower()

    if "devpost.com" in url.lower():
        fetched = extract_devpost(url)
    elif "superteam.fun" in url.lower():
        fetched = extract_superteam(url)
    elif not is_x_only_link and url.startswith("http"):
        fetched = extract_generic_landing(url)

    # Combine extracted page text with full tweet text / existing description
    combined_text = "\n".join(
        p for p in [fetched.get("raw_text", ""), full_tweet, item.get("description", "")] if p
    ).strip()

    detail_status = "complete" if fetched.get("ok") else "partial"
    resolved_url = fetched.get("resolved_url") or url

    h_req_tools, h_allowed_tools, h_sponsors = extract_tools_and_sponsors(
        item, combined_text, dom_sponsors=fetched.get("sponsors")
    )

    # Try Gemini AI Enricher first when GEMINI_API_KEY is configured; fall back cleanly to heuristic
    ai_result = enrich_with_gemini(item, combined_text, detail_status, resolved_url)
    if ai_result:
        # Ensure at least one prize breakdown item exists
        if not ai_result.get("prize_breakdown"):
            ai_result["prize_breakdown"] = [f"Total Prize Pool: {item.get('prize_display', '')} ({ai_result['prize_type']})"]
        if not ai_result.get("required_tools"):
            ai_result["required_tools"] = h_req_tools
        if not ai_result.get("allowed_tools"):
            ai_result["allowed_tools"] = h_allowed_tools
        if not ai_result.get("sponsors"):
            ai_result["sponsors"] = h_sponsors
        return ai_result

    prize_type = detect_prize_type(item, combined_text)
    breakdown = fetched.get("prize_breakdown") or extract_prize_breakdown_from_text(combined_text)
    if not breakdown:
        breakdown = [f"Total Prize Pool: {item.get('prize_display', '')} ({prize_type})"]

    requirements = extract_requirements(item, combined_text)
    deliverables = extract_deliverables(item, combined_text)
    key_dates = extract_key_dates(item, combined_text)
    summary = build_indonesian_summary(item, prize_type, combined_text, detail_status)
    difficulty, difficulty_reason = estimate_difficulty(item, combined_text)

    return {
        "summary": summary,
        "difficulty": difficulty,
        "difficulty_reason": difficulty_reason,
        "prize_type": prize_type,
        "prize_breakdown": breakdown,
        "requirements": requirements,
        "deliverables": deliverables,
        "key_dates": key_dates,
        "required_tools": h_req_tools,
        "allowed_tools": h_allowed_tools,
        "sponsors": h_sponsors,
        "detail_status": detail_status,
        "resolved_url": resolved_url,
        "enriched_by": "heuristic",
        "enriched_at": datetime.now(timezone.utc).isoformat(),
    }


def load_cache() -> dict[str, Any]:
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_cache(cache: dict[str, Any]) -> None:
    CACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


IN_PERSON_CITIES_RE = re.compile(
    r"\b(in-person|san\s+francisco|vietnam|tokyo|london|new\s+york|paris|berlin|"
    r"singapore|austin|texas|california|bremen|syria|shanghai|warsaw|vienna|mumbai|bangalore)\b",
    flags=re.I,
)

STUDENT_ONLY_RE = re.compile(
    r"\b(pelajar/mahasiswa|student\s+only|students\s+only|high\s+school\s+students|"
    r"student\s+challenge|student\s+hackathon|university\s+students\s+only|undergraduate\s+only|khusus\s+pelajar)\b",
    flags=re.I,
)


def compute_match_profile(item: dict[str, Any]) -> tuple[int, bool, bool]:
    """Compute personal Match Score (0-100), is_student_only, and is_online_global."""
    det = item.get("details") or {}
    reqs = " ".join(det.get("requirements") or [])
    blob = f"{item.get('title', '')} {item.get('description', '')} {reqs}".lower()
    loc = (item.get("location") or "Online").lower()

    is_student_only = bool(STUDENT_ONLY_RE.search(blob))
    is_online_global = True
    if IN_PERSON_CITIES_RE.search(loc) and not any(w in loc for w in ("online", "remote", "global", "virtual", "hybrid")):
        is_online_global = False
    elif "lokasi / cakupan:" in reqs.lower() and IN_PERSON_CITIES_RE.search(reqs.lower()) and "online" not in reqs.lower():
        is_online_global = False

    score = 0
    # 1. Prize type (max 30)
    pt = det.get("prize_type") or "Cash"
    score += {"Cash": 30, "Token/Crypto": 25, "Cash + Credits": 16, "Credits/Grants": 10}.get(pt, 15)

    # 2. Time window (max 25)
    dl = item.get("deadline_iso")
    if dl:
        try:
            dt = datetime.fromisoformat(dl.replace("Z", "+00:00"))
            days = (dt - datetime.now(timezone.utc)).total_seconds() / 86400.0
            if 7 <= days <= 35:
                score += 25
            elif 3 <= days < 7 or 35 < days <= 60:
                score += 16
            elif days > 60:
                score += 12
            else:
                score += 6
        except Exception:
            score += 12
    else:
        score += 12

    # 3. Difficulty fit for solo + AI coding (max 20)
    diff = item.get("difficulty") or det.get("difficulty") or "Medium"
    score += {"Medium": 20, "Easy": 18, "Hard": 11}.get(diff, 15)

    # 4. Prize pool size (max 15)
    prize = float(item.get("prize_usd") or 0)
    if prize >= 25_000:
        score += 15
    elif prize >= 5_000:
        score += 12
    elif prize >= 1_000:
        score += 8
    else:
        score += 4

    # 5. Global & eligibility fit (max 10)
    if is_online_global:
        score += 10
    else:
        score -= 25
    if is_student_only:
        score -= 18

    return max(0, min(100, int(round(score)))), is_student_only, is_online_global


def merge_into_data(payload: dict[str, Any], cache: dict[str, Any]) -> None:
    enriched_count = 0
    cache_updated = False
    for item in payload.get("items") or []:
        det = cache.get(item["id"])
        if det:
            # Backfill difficulty into cached entries without re-fetching network
            if not det.get("difficulty"):
                blob = " ".join([
                    det.get("summary", ""),
                    " ".join(det.get("requirements") or []),
                    " ".join(det.get("deliverables") or []),
                    item.get("description", ""),
                ])
                diff, diff_reason = estimate_difficulty(item, blob)
                det["difficulty"] = diff
                det["difficulty_reason"] = diff_reason
                cache_updated = True
            if "required_tools" not in det or "allowed_tools" not in det or "sponsors" not in det:
                blob = " ".join([
                    det.get("summary", ""),
                    " ".join(det.get("requirements") or []),
                    " ".join(det.get("deliverables") or []),
                    item.get("description", ""),
                ])
                req_t, allow_t, sps = extract_tools_and_sponsors(item, blob)
                det.setdefault("required_tools", req_t)
                det.setdefault("allowed_tools", allow_t)
                det.setdefault("sponsors", sps)
                cache_updated = True
            item["difficulty"] = det["difficulty"]
            item["details"] = det
            # Apply Gemini-cleaned title for X-only posts so cards show the real competition name
            if det.get("clean_title") and "Web" not in (item.get("sources") or []):
                item["title"] = det["clean_title"]
            # Upgrade t.co / short URL if resolved cleanly
            res_u = det.get("resolved_url") or ""
            if res_u and "t.co/" in (item.get("url") or "") and "t.co/" not in res_u:
                item["url"] = res_u
            enriched_count += 1
        else:
            diff, _ = estimate_difficulty(item, item.get("description", ""))
            item["difficulty"] = diff

        match_score, is_student_only, is_online_global = compute_match_profile(item)
        item["match_score"] = match_score
        item["is_student_only"] = is_student_only
        item["is_online_global"] = is_online_global

    if cache_updated:
        save_cache(cache)
    payload.setdefault("stats", {})["enriched_count"] = enriched_count
    payload["stats"]["by_difficulty"] = {
        "Easy": sum(1 for x in (payload.get("items") or []) if x.get("difficulty") == "Easy"),
        "Medium": sum(1 for x in (payload.get("items") or []) if x.get("difficulty") == "Medium"),
        "Hard": sum(1 for x in (payload.get("items") or []) if x.get("difficulty") == "Hard"),
    }
    json_str = json.dumps(payload, indent=2, ensure_ascii=False)
    DATA_JSON_PATH.write_text(json_str, encoding="utf-8")
    DATA_JS_PATH.write_text(f"window.PRIZE_RADAR_DATA = {json_str};\n", encoding="utf-8")


def enrich_all(
    limit: int | None = None,
    mixed: bool = False,
    force: bool = False,
    ai_upgrade: bool = False,
) -> dict[str, Any]:
    if not DATA_JSON_PATH.exists():
        raise FileNotFoundError("data.json tidak ditemukan. Jalankan process_data.py terlebih dahulu.")

    payload = json.loads(DATA_JSON_PATH.read_text(encoding="utf-8"))
    items: list[dict[str, Any]] = payload.get("items") or []
    cache = {} if force else load_cache()
    raw_x_map = load_raw_x_map()

    if ai_upgrade:
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            print("[Enrich] --ai-upgrade membutuhkan GEMINI_API_KEY di environment.")
            return cache
        pending = [
            it for it in items
            if it["id"] not in cache or not str(cache[it["id"]].get("enriched_by", "")).startswith("gemini:")
        ]
    else:
        pending = [it for it in items if it["id"] not in cache]
    if limit is not None:
        if mixed:
            # Pick a balanced mix of Web and X items for testing
            web_only = [it for it in pending if "Web" in (it.get("sources") or [])]
            x_only = [it for it in pending if "Web" not in (it.get("sources") or [])]
            half = max(1, limit // 2)
            targets = web_only[: limit - half] + x_only[:half]
            if len(targets) < limit:
                rest = [it for it in pending if it not in targets]
                targets.extend(rest[: limit - len(targets)])
        else:
            targets = pending[:limit]
    else:
        targets = pending

    print(
        f"[Enrich] Total items: {len(items)} | Cached: {len(items) - len(pending)} | "
        f"To process now: {len(targets)}"
    )

    processed = 0
    for idx, item in enumerate(targets, 1):
        print(f"  [{idx}/{len(targets)}] ({'+'.join(item.get('sources', []))}) {item['title'][:58]}...")
        details = enrich_single(item, raw_x_map)
        cache[item["id"]] = details
        processed += 1
        print(f"      -> {details['detail_status']} | {details['prize_type']} | breakdown: {len(details['prize_breakdown'])}")
        if processed % 5 == 0:
            save_cache(cache)

    save_cache(cache)
    merge_into_data(payload, cache)
    print(f"[Enrich] Done! Processed {processed} new items. Cache size: {len(cache)}. Updated data.json & data.js.")
    return cache


def main() -> None:
    parser = argparse.ArgumentParser(description="Prize Radar — Enrich competition details with caching")
    parser.add_argument("--limit", type=int, default=None, help="Process at most N uncached items")
    parser.add_argument("--mixed", action="store_true", help="When --limit is set, select a mix of Web and X items")
    parser.add_argument("--force", action="store_true", help="Ignore existing details_cache.json and re-enrich")
    parser.add_argument("--ai-upgrade", action="store_true", help="Upgrade cached heuristic items using Gemini API (requires GEMINI_API_KEY)")
    args = parser.parse_args()
    enrich_all(limit=args.limit, mixed=args.mixed, force=args.force, ai_upgrade=args.ai_upgrade)


if __name__ == "__main__":
    main()
