<div align="center">

# ⚡ PulseLink

**Self-hosted Telegram bot that harvests, benchmarks and delivers proxy configs through Xray-core.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-3.25%2B-2CA5E0?logo=telegram&logoColor=white)
![asyncio](https://img.shields.io/badge/runtime-asyncio-009688)
![SQLite](https://img.shields.io/badge/storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Xray](https://img.shields.io/badge/core-Xray-5C2D91)

[About](#-about) · [Architecture](#-architecture) · [Pipeline](#-testing-pipeline) · [Quick start](#-quick-start) · [Configuration](#%EF%B8%8F-configuration) · [فارسی](#-راهنمای-فارسی)

</div>

---

## 📖 About

**PulseLink** solves a simple problem: public proxy lists are large, noisy and short-lived. Answering a ping does not mean a config works. PulseLink continuously collects configs, proves each one with real traffic through Xray-core, ranks them by latency and throughput, and delivers only the healthy ones over Telegram.

It is a single self-hosted Python application: collector, benchmark engine, bot and desktop dashboard, with SQLite as the only datastore.

## ✨ Highlights

- **Multi-source collector:** public Telegram channels, GitHub repositories, NPV files, chat exports and manual paste
- **Real-world testing:** every config runs in its own Xray process and must carry actual HTTPS traffic
- **Automatic tiering:** latency and throughput decide the pool
- **Self-healing tunnel:** the bot can route its own traffic through the best healthy config
- **Strict Gemini check:** multi-round test with exit-country filtering
- **Two control surfaces:** in-bot admin panel and a desktop dashboard
- **Bilingual:** Persian and English

## 🏗 Architecture

```mermaid
flowchart TB
    subgraph Sources
        TG[Telegram channels]
        GH[GitHub repos]
        FS[NPV / exports / paste]
    end
    subgraph Engine[asyncio engine]
        COL[Collector] --> DEDUP[Parse and dedupe]
        TEST[Tester] --> CLS[Classifier]
        TUN[Tunnel watchdog]
    end
    DB[(SQLite WAL)]
    TG --> COL
    GH --> COL
    FS --> COL
    DEDUP --> DB
    DB --> TEST
    CLS --> DB
    DB --> TUN
    DB --> BOT[aiogram bot] --> U((Users))
    UI[Desktop panel] <--> Engine
```

The asyncio engine runs in a background thread while the native control window runs on the main thread. The preferred window is rendered by **pywebview** (a native WebView window, not a hosted website or local web server); if pywebview/WebView2 is unavailable, the application falls back to a **Tkinter** control window. Set `HEADLESS=1` to run without the desktop window.

## 🔬 Testing pipeline

```mermaid
sequenceDiagram
    participant Q as Queue
    participant X as Xray-core
    participant N as Internet
    participant D as Database
    Q->>X: start local SOCKS inbound for one config
    X->>N: latency probe (configurable target)
    X->>N: throughput download
    X->>N: real HTTPS checks (Google, YouTube, Telegram)
    N-->>D: ping, speed, web status
    D->>D: classify and enforce premium cap
```

### Classification rules (defaults)

| Pool | Rule |
|---|---|
| 💎 Premium | speed ≥ 0.6 Mbit/s **and** ping ≤ 600 ms |
| 🟢 Free | speed 0.1 – 0.6 Mbit/s **and** ping ≤ 1500 ms |
| 💀 Dead | no connection, too slow or ping above the limit |

- A config that answers ping but fails the real-site check is never promoted to Premium.
- The Premium pool is capped at **40** and keeps the fastest ones.
- Failures tolerated: **3** for new configs, **2** for previously working ones.
- Every threshold is editable at runtime.

### Gemini test

Runs on the top **50** healthy configs: **3** rounds that must all pass, a time-to-first-byte limit, a real download and a blocked exit-country list. Configs are re-checked live before delivery.

## 🧠 Engineering notes

| Concern | Approach |
|---|---|
| Isolation | One short-lived Xray process and local SOCKS port per tested config |
| Concurrency | `asyncio` with adjustable limits and a port pool (20000–20249) |
| Deduplication | Unique hash per config |
| Storage | SQLite in WAL mode with indexes on the hot queries |
| Resilience | Proxy auto-detection, polling restart and tunnel watchdog |
| Stability | Tunnel switches only when a candidate scores 10% better |

### Config lifecycle

```mermaid
stateDiagram-v2
    [*] --> New: collected
    New --> Premium: fast and low latency
    New --> Free: meets base limits
    New --> Dead: 3 failures
    Premium --> Free: above the cap or degraded
    Free --> Premium: qualifies
    Premium --> Dead: 2 failures
    Free --> Dead: 2 failures
```

## 🚀 Quick start

**Requirements:** Python 3.10+, [Xray-core](https://github.com/XTLS/Xray-core/releases), `curl`.

```bash
git clone https://github.com/alirezaseza/PulseLink.git
cd PulseLink
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit .env
python bot.py
```

On first run the channels in [`channels.txt`](channels.txt) are loaded into the database. Manage them later from the panel.

For channels whose public web preview is disabled, PulseLink can optionally read sources through your own Telegram account using Telethon. Configure `TG_API_ID`, `TG_API_HASH` and `TG_SESSION` in `.env`, then run `python login_tg.py` once to create the local session. Keep the resulting `*.session` file private; it grants access to your Telegram account.

## ⚙️ Configuration

### Environment

| Variable | Required | Description |
|---|:---:|---|
| `BOT_TOKEN` | ✅ | Token from [@BotFather](https://t.me/BotFather) |
| `ADMIN_ID` | ✅ | Main admin, receives notifications |
| `ADMIN_IDS` | | Extra admins, comma separated |
| `XRAY_PATH` | | Xray binary (default `xray`) |
| `PROXY` | | e.g. `socks5://127.0.0.1:10808` |
| `XRAY_PAR` / `SPEED_PAR` | | Parallel tests / parallel speed tests |
| `GITHUB_TOKEN` | | Higher GitHub API rate limit |
| `TG_API_ID`, `TG_API_HASH` | | Read sources with a Telegram account |
| `SUPPORT_USER` | | Support username |
| `HEADLESS` | | `1` runs without a window |

### Runtime settings (defaults)

| Setting | Default | Meaning |
|---|:---:|---|
| Mode | manual | Switch to auto for scheduled cycles |
| Auto interval | 15 min | Collect and retest cycle |
| Collection window | 24 h | How far back to read |
| Collect concurrency | 4 | Channels read at once |
| Tunnel check | 30 s | Health check interval |

## 👥 Plans

| Plan | Free configs/day | Premium/day | Gemini/day |
|---|:---:|:---:|:---:|
| Free | 8 | – | – |
| Premium | 50 | 15 | – |
| Legend | 100 | 40 | 40 |

Each referral adds **+2** daily configs. Payments are card-to-card with manual receipt approval.

## 🤖 Commands

| Command | Access | Action |
|---|---|---|
| `/start` | all | Main menu |
| `/ping` | all | Response time |
| `/admin` | admins | Admin panel |
| `/stats` | admins | Last scan per source |

## 🗄 Data model

| Table | Content |
|---|---|
| `configs` | Links, protocol, status, ping, speed, failures |
| `sources` | Channels and repositories |
| `users`, `usage`, `given` | Accounts, quotas, delivery history |
| `scan_log`, `seen`, `npv_log` | Collection history |
| `settings` | Runtime configuration |

Supported protocols: `vless` · `vmess` · `trojan` · `ss`

## 📁 Project layout

```
PulseLink/
├── bot.py            # engine: collector, tester, bot
├── panel.py          # panel controller + Tkinter fallback
├── panel_web.py      # pywebview dashboard
├── login_tg.py       # optional Telegram account login
├── channels.txt      # default sources
├── requirements.txt
└── .env.example
```

## 🩺 Troubleshooting

| Problem | Fix |
|---|---|
| `xray not found` | Set `XRAY_PATH` |
| Telegram unreachable | Set `PROXY` or turn your VPN on |
| Nothing collected | Check the collection window and the live log |
| Tests go through your VPN (Windows) | Route `xray_test.exe` as direct |

## 🔒 Security

- `.env`, `*.session` and `*.db` are git-ignored. Never force-add them.
- Revoke any leaked token immediately.
- Public configs are untrusted: their operators can observe connection metadata.

## ⚠️ Disclaimer

For research and education. You are responsible for complying with applicable laws.

---

## 🇮🇷 راهنمای فارسی

### درباره

لیست‌های عمومی کانفیگ شلوغ و زودگذرند و جواب دادن به پینگ یعنی سالم بودن نیست. این برنامه هر کانفیگ را با ترافیک واقعی آزمایش می‌کند و فقط موارد سالم را تحویل می‌دهد.

### اجرا

**PulseLink** ربات تلگرامی است که کانفیگ‌ها را جمع می‌کند، با Xray تست می‌کند و بر اساس پینگ و سرعت دسته‌بندی می‌کند.

1. پایتون ۳٫۱۰ به بالا، Xray-core و curl را نصب کنید.
2. دستور `pip install -r requirements.txt` را بزنید.
3. از روی `.env.example` فایل `.env` بسازید و توکن و آیدی ادمین را وارد کنید.
4. دستور `python bot.py` را اجرا کنید. چنل‌های `channels.txt` خودکار اضافه می‌شوند.
