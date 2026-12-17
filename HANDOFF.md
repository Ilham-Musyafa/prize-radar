# HANDOFF — Prize Radar Project Context

Gunakan dokumen ini untuk langsung melanjutkan pekerjaan dari sesi **Antigravity Web (Cloud)** tanpa perlu membaca ulang seluruh riwayat percakapan sebelumnya.

---

## 1. Ringkasan Proyek
- **Nama Tool:** **Prize Radar** — agregator otomatis hackathon AI, kontes video AI, dan kompetisi kripto/Web3 global berhadiah USD (`$`).
- **Live Dashboard (PC & Smartphone, 24/7):** https://ilham-musyafa.github.io/prize-radar/
- **Repository GitHub:** https://github.com/Ilham-Musyafa/prize-radar
- **Bahasa Komunikasi User:** Bahasa Indonesia (ringkas, praktis, langsung to-the-point).

---

## 2. Arsitektur File & Pipeline

| File | Fungsi |
| :--- | :--- |
| `fetch_web.py` | **Jalur A (Web & API Scraper):** Devpost (14 halaman API), Superteam Earn (API), DoraHacks (6 halaman API), Kaggle (8 kompetisi aktif), HeroX (8 halaman API), Zindi (5 halaman API), DrivenData (khusus aktif), Higgsfield, lablab.ai/Starfield Labs (dengan detail fetcher), AKINDO, HackList, Colosseum, Sherlock, Code4rena, AIcrowd. Output: `raw_web.json` *(gitignored)*. |
| `fetch_x.py` | **Jalur B (Radar X via Playwright/Chrome):** 5 query X tab *Latest* (1A Core, 1B Extended, AI/Video, Crypto, Luma/Global), 40 tweet/query, mendukung `main li article` + Snowflake timestamp decoding. Dijalankan dari PC lokal karena butuh sesi login X. Output: `raw_x.json` *(gitignored)*. |
| `fetch_search.py` | **Jalur C (Search Discovery — 24/7):** Google News RSS + DuckDuckGo (`ddgs`) untuk menangkap hackathon di Devfolio, Luma, Taikai, HackerEarth, dan blog independen dengan filter relevansi topik ketat. Output: `raw_search.json` *(gitignored)*. |
| `process_data.py` | Menggabungkan Web + Search + X, filter wajib USD (`$`, USDC, USDT, SOL, ETH), buang lomba lokal Indonesia & noise (voting-only, roundup/digest, arsip 2020–2024), parse deadline relatif dari `posted_at`, rapikan judul clickbait X, deduplikasi Web+X tanpa menghapus `x_url`, history tracking (`history.json`, flag `is_new`), **pengaman `load_active_x_fallback()`** agar lomba X aktif tidak terhapus saat GitHub Actions berjalan tanpa `raw_x.json`, lalu otomatis memanggil `enrich_details.enrich_all()`. Output: `data.json` & `data.js`. |
| `enrich_details.py` | Enricher detail kompetisi dengan cache permanen di `details_cache.json` (hanya memproses lomba baru). Menghasilkan `summary` (ID), `prize_type` (`Cash`, `Cash + Credits`, `Credits/Grants`, `Token/Crypto`), `prize_breakdown`, `requirements`, `deliverables`, `key_dates`, `difficulty` (`Easy`/`Medium`/`Hard`), dan `difficulty_reason`. Mendukung **Gemini Interactions API** (`google-genai >= 3.5.0`, model default `gemini-3.5-flash-lite`, fallback otomatis ke heuristik jika `GEMINI_API_KEY` belum diset). |
| `update_all.py` | Orchestrator utama (`fetch_web` → `fetch_search` → `fetch_x` → `process_data` → `enrich_details`). Mendukung `--skip-x`, `--skip-search`, `--only-enrich`, dan `--publish`. |
| `.github/workflows/daily-web-radar.yml` | Auto-update harian pukul `00:00 UTC` (`07:00 WIB`) + `workflow_dispatch` manual (`python update_all.py --skip-x`), otomatis commit & deploy ke GitHub Pages. |
| `index.html` | Dashboard statis **Opsi 2 (Bento Spotlight + Mobile Bottom Nav)** — light-mode bersih, tombol ber-border warna tema (tanpa panah `→`), quick bookmark `☆/★`, progress bar urgensi deadline, Centered Large Modal 2 kolom di desktop (1 kolom bottom-sheet di HP), tombol **Lihat di X / Cari di X**, filter Kategori / Tipe Hadiah (`Cash & Token Murni`) / Kesulitan (`Easy`/`Medium`/`Hard`) / Rentang Deadline / Urutkan, status personal di `localStorage` (`Target`, `On Progress`, `Submitted`, `Hide`), dan modal **`↻ Update Data`** (reload tanpa cache + trigger 1-klik GitHub Actions). |

---

## 3. Status Data Terakhir (per 17 Des 2026)
- **Total Lomba Aktif:** **134 kompetisi USD** (`81 AI Build`, `10 Video Contest`, `43 Crypto`)
- **Total Estimasi Prize Pool:** **\$22.59M**
- **GitHub Actions harian:** terkonfirmasi berjalan otomatis dengan sukses setiap hari.

---

## 4. Shortlist Kompetisi Target User (`my_targets.md`)
User sedang memantau kompetisi `AI Build` bulan ini (< 30 hari). Hasil bedah halaman resmi sebelumnya:

- **Hadiah Uang Tunai Murni (REAL CASH USD):**
  1. **Cloud9 × JetBrains: Sky's The Limit 2026** — \$25,000 Cash (\$6K/kategori + trip GDC + JetBrains Pack) · wajib pakai minimal 1 tool JetBrains.
  2. **Open Agentic Web Challenge (Cognizant + MIT NANDA + Mozilla Otari + AWS)** — \$10,000 Cash (\$5K / \$3K / \$2K + kredit Otari) · bangun open agentic web di browser.
  3. **Codegeist 2026 (Atlassian)** — \$120,000+ Cash (\$15K × 3 juara 1, dst.) · wajib Atlassian Forge + Jira/Confluence/Rovo.
  4. **Google — Agent Harness on Physical-Engineering's Last Exam (Kaggle)** — \$400,000 Cash · evaluasi leaderboard otomatis.
  5. **DARK FACTORY HACKATHON (lablab.ai / Starfield Labs)** — \$3,500 · multi-agent (3+ agen) via BAND.
- **Dominan Kredit Sponsor / Non-Cash (sudah diinformasikan ke user):**
  - *ForgeHacks December 2026* (\$29,961 mayoritas kredit; cash juara 1 hanya \$93; khusus pelajar/mahasiswa).
  - *Zyrelyx Global AI Hackathon* (\$15,000 kredit infrastruktur Adaption Labs).
  - *Arbiter Hacks V1* (\$100 cash juara 1 + kredit).
  - *Ryze Hacks 2026* (non-cash CodeCrafters VIP; khusus pelajar).

---

## 5. Arahan untuk Sesi Cloud Berikutnya
- **Preferensi UI User:** suka tampilan rapi, modern, mobile-friendly, dan **hindari tanda panah `→` berlebihan** (gunakan tombol ber-border warna sesuai tema).
- **Yang kemungkinan ingin dilanjutkan user saat shift malam:**
  - Memilih 1 hackathon utama dari daftar target (mis. *Open Agentic Web Challenge* atau *Cloud9 × JetBrains*) lalu merancang ide proyek + MVP.
  - Atau menyempurnakan fitur/sumber Prize Radar langsung dari HP dan push ke `main` (GitHub Pages otomatis update dalam ~30–60 detik).
