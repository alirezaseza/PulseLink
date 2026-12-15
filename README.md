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

## 🧩 Runtime architecture and consistency model

PulseLink is a **single-process, multi-threaded application with one primary asyncio event loop**, not a distributed service. The engine is started in a dedicated background thread; the desktop control surface remains on the main thread. The two surfaces share the same controller API and SQLite connection. This keeps the deployment footprint small, but also means the database file and process lifetime are part of the application boundary.

### Runtime topology

```mermaid
flowchart TB
    subgraph Main["Main thread"]
        GUI["pywebview dashboard"]
        FALLBACK["Tkinter fallback"]
    end
    subgraph Engine["Engine thread · asyncio event loop"]
        POLL["aiogram polling + handlers"]
        COLLECT["Source collectors"]
        TEST["Xray test workers"]
        WATCH["Auto-cycle + health watchdogs"]
        TUN["Bot Telegram tunnel supervisor"]
        POLL --> DBAPI["Controller / query layer"]
        COLLECT --> DBAPI
        TEST --> DBAPI
        WATCH --> DBAPI
        TUN --> DBAPI
    end
    GUI <--> CTRL["Panel controller API"]
    FALLBACK <--> CTRL
    CTRL <--> DBAPI
    DBAPI <--> SQLITE[("SQLite · WAL")]
    TEST --> XRAY["Temporary Xray processes"]
    TUN --> XRAY
    XRAY --> SOCKS["127.0.0.1 SOCKS inbound"]
    SOCKS --> NET["Selected physical network"]
```

The desktop layer does not directly own benchmark logic. It calls the controller surface exposed by the engine (start/stop jobs, read progress, change settings, inspect sources, manage imports and tunnel state). UI callbacks that need to enter the asyncio loop are marshalled back to that loop. The engine also publishes live progress structures for the dashboard and bot handlers.

### Threading, event-loop and database discipline

- The bot, collector, benchmark scheduler and tunnel watchdog share one asyncio loop. Network operations use asynchronous subprocesses and HTTP clients where possible.
- CPU-bound or blocking filesystem/import work is moved to worker threads. NPV folder conversion and Telegram Desktop export parsing use bounded thread pools.
- A single SQLite connection is shared across the GUI and engine threads with cross-thread access enabled; database operations are serialized by a re-entrant lock. Writes are committed through the query helper, and WAL mode plus a busy timeout reduce reader/writer contention.
- Logging uses a queue handler and a listener thread. File and console I/O therefore do not run synchronously inside the event loop.
- The Xray and speed-test concurrency limits are adjustable at runtime. A port pool allocates local loopback SOCKS ports, and each temporary process/configuration is cleaned up in a finally path.

This is a compact single-host architecture, not a horizontally scalable worker system. Running multiple independent PulseLink processes against the same database is not a supported coordination model.

### Ingestion and canonical configuration identity

All source adapters converge on one ingestion path:

1. Extract candidate share URIs from source-specific payloads.
2. Parse supported protocols into Xray outbound objects.
3. Reject links that cannot be represented or tested by the configured Xray core.
4. Serialize the normalized outbound with stable key ordering and hash it to form the configuration identity.
5. Insert new rows idempotently and associate each observed configuration with its source.
6. Revive previously dead entries when a newly ingested copy is seen, resetting the consecutive-failure state so it can be tested again.

The hash is derived from the normalized outbound rather than the raw share-link string. This avoids treating harmless textual differences as distinct configurations, while retaining material differences in transport, TLS/REALITY, credentials and endpoint settings.

Source adapters include public Telegram preview pages, GitHub-hosted lists, manual text/paste input, Telegram Desktop exports (JSON/HTML/ZIP/folders), and NPV files. Optional Telethon access is used when a channel cannot be read through its public preview. The NPV watcher can independently monitor a configured download folder and convert new files without waiting for a manual collection action.

### Benchmark transaction: from share URI to evidence

A benchmark candidate is not classified from a TCP handshake alone. PulseLink translates the share URI into an Xray outbound, starts a temporary Xray process with a loopback-only SOCKS inbound, and sends test requests through that local proxy.

The result pipeline distinguishes several kinds of evidence:

- **Core startup:** whether the installed Xray build accepts the generated outbound and starts successfully.
- **Reachability / latency:** a configurable HTTP(S) target is requested through the SOCKS proxy. The measured response timing is used as the latency signal.
- **Real-site verification:** when enabled, the tester checks actual HTTPS responses from the configured site set. It validates expected HTTP status, minimum response size and, where configured, expected body markers. A proxy that answers a tiny ping but cannot open real sites is retained as a ping-only/free candidate and is not promoted to Premium.
- **Throughput:** a configurable download is performed through the same proxy. The result is accepted only when the HTTP response is successful and a minimum amount of data was received; an error page is not treated as speed.
- **Classification:** current test mode and editable thresholds determine Premium, Free, out-of-tier or Dead status. Consecutive failure thresholds distinguish new entries from configurations that have worked before.

The engine limits concurrent Xray processes separately from concurrent downloads. This prevents a large number of simultaneous throughput tests from competing for the same bandwidth and distorting each other's measurements. On Windows, the test executable can be isolated under a distinct process name and bound to the selected physical interface so benchmark traffic can be routed outside a system VPN when the host's routing setup supports that policy.

A successful benchmark is a point-in-time observation from the machine's network path. It is not a guarantee of future uptime, anonymity or operator trustworthiness.

### Database lifecycle and delivery fairness

The SQLite schema separates configuration state from user delivery state:

| Data group | Role |
|---|---|
| configs | Canonical hash, original share link, source, status, ping, speed, failure history, last benchmark batch, real-site evidence and Gemini-specific state |
| sources, seen, scan_log | Source definitions, per-source observation history and collection diagnostics |
| users, usage | Account language, subscription expiry, referral bonus and daily quota counters |
| given | Per-user configuration delivery history; prevents repeatedly returning the same endpoint to one user |
| settings, manual_pastes, npv_log | Runtime configuration, imported paste metadata and NPV conversion history |

Delivery is a query-and-record operation: the bot selects candidates according to plan/tier, benchmark freshness, health evidence and the user's prior delivery history, then records the selected configuration in the per-user history table. Optional live delivery checks can test a small candidate batch before choosing the best current result. The selection logic prefers current healthy benchmark results, then older healthy results, and only later entries with a recent failure history. Premium requests may fall back to the Free pool when no Premium candidate is available.

Daily quota accounting is separate for Free, Premium and Gemini deliveries. Subscription rank is derived from expiry timestamps; referral bonuses increase the daily Free allowance. The database is local to the host, so backups and filesystem permissions are the operator's responsibility.

### Telegram tunnel as an independent supervised subsystem

The optional bot tunnel is separate from the per-candidate benchmark workers. It can use either a manually supplied configuration or the best candidates from the benchmark database. In automatic mode it probes the five highest-ranked candidates in parallel, then tries them in measured order and verifies access to the Telegram Bot API through the selected tunnel.

The watchdog follows a critical failure-disambiguation rule: before declaring the active proxy dead, it checks direct connectivity without the VPN. If the physical Internet is down, it waits and retries rather than discarding a working proxy because the host temporarily lost upstream connectivity. If direct connectivity is healthy and the tunnel still fails, it moves to the next candidate. A manually configured tunnel can optionally fall back to the benchmark-ranked pool.

### Operational boundaries

- SQLite is the system of record; the application does not require Redis, PostgreSQL or an external queue.
- The dashboard and bot are control surfaces for the same engine and should be operated as one process.
- The configured Xray binary determines which outbound features can be tested. A share link accepted by a source extractor is not necessarily supported by the installed Xray version.
- Public proxy endpoints are untrusted third-party infrastructure. Benchmark success is not a security audit, and the proxy operator may observe traffic metadata or unencrypted content.
- Telegram session files, bot tokens, database files and environment configuration must be protected as credentials or user data.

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
