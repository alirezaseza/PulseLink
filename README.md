<div align="center">

# PulseLink

### Self-Hosted Telegram Proxy Distribution Platform

**Ingest proxy share links from many sources → prove they work with real Xray-core transactions → classify into Premium / Free pools → deliver through a quota-aware Telegram bot, operated from a desktop control panel.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-3.x-2CA5E0?logo=telegram&logoColor=white)
![Xray](https://img.shields.io/badge/core-Xray--core-5C2D91)
![SQLite](https://img.shields.io/badge/storage-SQLite%20(WAL)-003B57?logo=sqlite&logoColor=white)
![UI](https://img.shields.io/badge/panel-pywebview%20%2B%20Tkinter%20fallback-lightgrey)
![i18n](https://img.shields.io/badge/bot%20languages-FA%20%2F%20EN-informational)

[System model](#1-system-model) · [Architecture](#2-architecture) · [Ingestion](#3-source-ingestion) · [Test engine](#4-benchmark-engine) · [Delivery](#5-classification-and-delivery) · [Quick start](#9-quick-start) · [Configuration](#10-configuration-reference) · [فارسی](#راهنمای-فارسی)

</div>

---

## Table of contents

1. [System model](#1-system-model)
2. [Architecture](#2-architecture)
3. [Source ingestion](#3-source-ingestion)
4. [Benchmark engine](#4-benchmark-engine)
5. [Classification and delivery](#5-classification-and-delivery)
6. [Bot tunnel supervisor](#6-bot-tunnel-supervisor)
7. [Persistence model](#7-persistence-model)
8. [Desktop control plane](#8-desktop-control-plane)
9. [Quick start](#9-quick-start)
10. [Configuration reference](#10-configuration-reference)
11. [Operations](#11-operations)
12. [Security](#12-security)
13. [Project structure](#13-project-structure)
14. [Design boundaries](#14-design-boundaries)
15. [License and disclaimer](#15-license-and-disclaimer)
16. [راهنمای فارسی](#راهنمای-فارسی)

---

## 1. System model

PulseLink is **one application process on one host** that fuses four responsibilities:

| # | Responsibility | Implemented by |
|---|---|---|
| 1 | **Collect** proxy share links from configured sources | Collectors in `bot.py` |
| 2 | **Normalise, de-duplicate, prove** candidates through Xray-core | Test scheduler + temporary Xray processes |
| 3 | **Classify** survivors into delivery pools (Premium / Free / Dead, optional Gemini-capable flag) | `classify()` + runtime thresholds |
| 4 | **Serve** users via an aiogram bot and **operate** via a desktop dashboard | aiogram handlers, `panel.py`, `panel_web.py` |

The bot, collectors, tester, tunnel watchdog and dashboard are **not separate services**. They share one process, one SQLite database and one controller/query layer.

## 2. Architecture

```mermaid
flowchart TB
    subgraph MAIN["Main OS thread"]
        WEB["pywebview dashboard<br/>(panel_web.py)"]
        TK["Tkinter fallback<br/>(panel.py)"]
    end
    subgraph ENGINE["Background engine thread · one asyncio loop"]
        BOT["aiogram long-polling<br/>handlers + middleware"]
        COL["Collectors<br/>TG · GitHub · paste · export · NPV · Telethon"]
        TEST["Benchmark scheduler<br/>(LIM_XRAY / LIM_SPEED limiters)"]
        AUTO["Auto-cycle + watchdog"]
        TUN["Bot tunnel supervisor"]
        CTRL["Controller + query layer"]
        BOT --> CTRL
        COL --> CTRL
        TEST --> CTRL
        AUTO --> CTRL
        TUN --> CTRL
    end
    WEB <--> CTRL
    TK <--> CTRL
    CTRL <--> DB[("SQLite · WAL")]
    TEST --> XRAY["Temporary Xray child processes"]
    TUN --> XRAY
    XRAY --> SOCKS["Loopback SOCKS inbound"]
    SOCKS --> NET["Selected network path"]
```

### Concurrency model

* The **engine** runs in a dedicated background thread with one primary asyncio loop; the **desktop window** owns the main thread.
* Telegram polling, async HTTP, collectors, benchmark orchestration and watchdogs share the engine loop. Blocking file parsing / conversion is pushed to worker threads.
* Xray test cores are **child processes**, terminated in cleanup paths. Test processes run at *below-normal* priority on Windows so they never starve the bot.
* **Two live-tunable limiters** gate resource use: `LIM_XRAY` (simultaneous Xray processes, clamped 1–64) and `LIM_SPEED` (simultaneous speed downloads). They read the dashboard setting on every acquisition, so changes apply instantly.
* One SQLite connection is shared across threads (`check_same_thread` disabled) with writes serialised by a re-entrant lock; `PRAGMA journal_mode=WAL` and `busy_timeout=15000` reduce contention.
* Logging is **queue-based** (`QueueHandler` → `QueueListener`) so console/file I/O never blocks the event loop.

> One instance per host. This is not a distributed worker design; do not run several processes against the same database.

## 3. Source ingestion

```mermaid
flowchart TD
    TG["Telegram public preview<br/>t.me/s/&lt;channel&gt; (live poll)"] --> X
    GH["GitHub repos / raw files<br/>(blob URLs rewritten to raw)"] --> X
    PASTE["Manual paste (panel)"] --> X
    EXP["Telegram Desktop export<br/>JSON · HTML · ZIP · folders"] --> X
    NPV["NPV files / folders"] --> X
    TELE["Optional Telethon user-account reader"] --> X
    X["Extract share URIs"] --> P["Protocol parser"]
    P --> N["Normalise → Xray outbound"]
    N --> H["Stable JSON serialisation → hash"]
    H --> U["Idempotent INSERT (UNIQUE hash)"]
```

| Source | Cadence / behaviour |
|---|---|
| Telegram public preview | polled every **60 s** (`CHANNEL_EVERY`); incremental via per-source `last_id` |
| GitHub-hosted lists | refreshed every **5 min** (`GITHUB_EVERY`); optional `GITHUB_TOKEN` raises API limits |
| Manual paste, Telegram Desktop export, NPV | on demand from the panel |
| Telethon account reader | for channels with preview disabled; needs a local session (`login_tg.py`) |

Supported schemes: `vless`, `vmess`, `trojan`, `ss`.

### Canonical identity

1. Extract the URI from its source-specific container.
2. Parse into protocol fields.
3. Convert supported fields into an **Xray outbound object**.
4. Serialise with stable key ordering.
5. Hash → `configs.hash` (`UNIQUE`).
6. Insert idempotently; retain source / observation metadata.

Formatting-only differences collapse into one record; differences in endpoint, credentials, transport or TLS settings stay distinct. A previously **dead** config seen again can be revived for a fresh test cycle.

## 4. Benchmark engine

A config is **never** marked healthy because a TCP port accepted a connection. Each candidate gets an isolated Xray process with a loopback SOCKS inbound.

```mermaid
sequenceDiagram
    participant Q as Test scheduler
    participant X as Xray child
    participant S as SOCKS 127.0.0.1:port
    participant T as Test targets
    participant DB as SQLite
    Q->>X: write temp config, spawn
    X->>S: bind loopback listener
    Q->>S: ping request
    S->>T: via outbound under test
    T-->>Q: response
    Q->>S: real-site checks, speed download
    Q->>DB: store ping / speed / web_ok / gemini evidence
    Q->>X: terminate
```

### Evidence ladder

| Check | Target (defaults) | Meaning |
|---|---|---|
| Core start | Xray accepts the generated outbound | Parseable + initialisable by the installed core. A core-start failure is retried once after 1.5 s. |
| Latency | `https://www.instagram.com/favicon.ico` | End-to-end request time through the proxy |
| **Real-site verification** | `google.com/generate_204` (204) · `youtube.com/generate_204` (204) · `telegram.org` (200, body contains “telegram”, ≥ 3000 B) | At least `real_need` (default **2**) of 3 must answer correctly within `real_timeout` (default 6 s). Defeats servers that answer tiny probes but cannot carry real traffic (block pages, fake 200/302, dead egress). |
| Throughput | `https://speed.cloudflare.com/__down?bytes=2000000` | Bounded download through the same proxy |
| Gemini reachability | `gemini.google.com` availability probe | Marks configs usable for Gemini; detects regional “not available” pages |

Resource knobs: `XRAY_PAR` (default 12 via `.env.example`; code fallback 8), `SPEED_PAR` (default 2 via `.env.example`; code fallback 1), `CHUNK` (default 20 configs per batch). On Windows the test core is copied to `xray_test.exe` so **one** “process name → direct” rule in v2rayN keeps all benchmark traffic off the host VPN (disable with `XRAY_ISOLATE=0`).

## 5. Classification and delivery

### Pools

| Pool | Default rule (all editable at runtime) |
|---|---|
| **Premium** | speed ≥ `prem_min` **0.6 Mbit/s** and ping ≤ `prem_ping` **600 ms** and real-site check passed |
| **Free** | `free_min` **0.1** ≤ speed ≤ `free_max` **0.6** Mbit/s and ping ≤ `free_ping` **1500 ms** — *or* answers ping but fails real-site check (kept alive in Free, **never** Premium) |
| **Out** | alive but outside both windows |
| **Dead** | no connection, ping above the maximum allowed, or slower than `free_min` |

Test mode can be `both` (ping + speed), `ping` only, or `speed` only.

Additional rules:

* **Premium cap = 40.** The pool keeps the *best* eligible configs (real-site first, then speed, then ping).
* **Failure tolerance:** new configs die after **3** consecutive failures (`fail_new`); previously working ones after **2** (`fail_ok`).
* Ordering for delivery prefers configs with `fails = 0` and verified real-site behaviour; ping-only configs sort last.

### Plans and quotas

| Plan | Free / day | Premium / day | Gemini / day |
|---|---:|---:|---:|
| Free | 8 | — | — |
| Premium | 50 | 15 | — |
| Legend | 100 | 40 | 40 |

* Each successful **referral** (`/start ref_<id>`) adds **+2** to the referrer’s daily Free allowance.
* Counters are tracked per user per day (`usage` table), separately for Free, Premium and Gemini.
* Rank derives from expiry timestamps (`premium_until`); payment approval is **manual**, performed by an operator.
* Premium requests can fall back to the Free pool when no Premium config is eligible.
* Selection consults per-user history (`given`) so the same endpoint is not repeatedly returned.

## 6. Bot tunnel supervisor

Telegram itself may be unreachable from the host. An optional, separately supervised tunnel lets the bot reach `api.telegram.org`.

| Setting | Default | Meaning |
|---|---|---|
| `tun_src_mode` | `top5` | `top5`: test the best five benchmark configs and use the first that works; `custom`: use the operator’s own link |
| `tun_custom_fallback` | `1` | If the custom config drops, fall back automatically to `top5` |
| `tun_check_every` | 30 s | Health-check period |
| `tun_timeout` / `tun_tg_timeout` | 5 s / 3 s | General / Telegram probe timeouts |

Health is verified by calling `api.telegram.org/bot<TOKEN>/getMe` **through the tunnel** (any genuine Telegram reply, even 401/429, proves the path).

**Failure discrimination.** Before discarding the active proxy, the watchdog checks direct connectivity without the VPN. If the host’s upstream Internet is down it *waits* rather than burning through good proxies; only when direct access is healthy but the tunnel fails does it rotate to another candidate.

## 7. Persistence model

SQLite is the single system of record.

| Table | Purpose |
|---|---|
| `configs` | canonical `hash` (UNIQUE), original `link`, `proto`, `status`, `ping`, `speed`, `fails`, `ever_ok`, `web_ok`, `last_test`, `last_batch`, Gemini columns (`gemini_status/fails/ping/last_test`) |
| `users` | language, `premium_until`, `joined`, referral `bonus`, `ref_by` |
| `usage` | per-user-per-day counters (free / premium / gemini) |
| `given` | `(user_id, config_id)` delivery history |
| `sources`, `seen`, `scan_log` | source definitions with incremental `last_id`, observation history, scan diagnostics |
| `settings` | runtime key/value configuration (thresholds, intervals, tunnel) |
| `manual_pastes`, `npv_log` | manual imports and NPV conversion log |
| `support_map`, `support_map2` | maps relayed support messages back to the originating user |

Schema evolution uses idempotent `ALTER TABLE … ADD COLUMN` migrations at start-up. Backups, access control and retention are the operator’s responsibility — **the database contains user and delivery-history data**.

## 8. Desktop control plane

`panel.py` is the controller-facing application; it tries the **pywebview** UI in `panel_web.py` first and falls back to **Tkinter**. Views cover collection/test progress, source management, working configs, users, settings and live logs. Set `HEADLESS=1` to run engine + bot with no window (servers).

The panel is a control surface, **not** a web service: it holds no benchmark state of its own.

## 9. Quick start

**Requirements:** Python 3.10+, an [Xray-core](https://github.com/XTLS/Xray-core) binary, a bot token from [@BotFather](https://t.me/BotFather), your numeric Telegram user id.

```bash
git clone https://github.com/alirezaseza/PulseLink.git
cd PulseLink

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env               # then edit BOT_TOKEN, ADMIN_ID, XRAY_PATH
python bot.py                      # HEADLESS=1 python bot.py  → no desktop window
```

On first start the channels in `channels.txt` are loaded into the database.

**Optional — read channels that have no public preview:**

```bash
# set TG_API_ID / TG_API_HASH (from my.telegram.org) in .env first
python login_tg.py                 # creates the local Telethon session
```

The `*.session` file grants access to that Telegram account — keep it private (it is git-ignored).

## 10. Configuration reference

### Environment variables (`.env`)

| Variable | Required | Default | Description |
|---|:---:|---|---|
| `BOT_TOKEN` | ✅ | — | Bot token from BotFather |
| `ADMIN_ID` | ✅ | — | Primary administrator’s Telegram id |
| `ADMIN_IDS` | | empty | Extra admins, comma-separated |
| `XRAY_PATH` | | `xray` | Path to the Xray executable |
| `PROXY` | | empty | Proxy used by the bot to reach Telegram |
| `SUPPORT_USER` | | empty | Support username (no `@`) shown by the bot |
| `GITHUB_TOKEN` | | empty | Raises GitHub API limits for GitHub sources |
| `TG_API_ID`, `TG_API_HASH`, `TG_SESSION` | | `user` | Telethon account access |
| `STICKER_WELCOME`, `STICKER_OK` | | empty | Optional sticker file ids |
| `XRAY_PAR` | | `12` | Concurrent Xray test processes (live-tunable in panel) |
| `SPEED_PAR` | | `2` | Concurrent speed downloads (live-tunable) |
| `CHUNK` | | `20` | Configs per benchmark batch |
| `HEADLESS` | | `0` | `1` = no desktop window |
| `XRAY_ISOLATE` | | `1` | Windows only: `0` disables the `xray_test.exe` copy |

### Runtime settings (editable in the panel, stored in `settings`)

`auto_every` (15 min) · `auto_pause` (60) · `free_min` / `free_max` / `prem_min` / `prem_ping` / `free_ping` · `fail_new` / `fail_ok` · `real_need` / `real_timeout` · `xray_par` / `speed_par` · `npv_par` · `tg_via` · `tun_*` · `deliver_test` / `deliver_test_cnt` · `pre_test` · `add_test_mode`.

Built-in cadences: full retest every **15 min**, GitHub refresh every **5 min**, channel poll every **60 s**.

## 11. Operations

### Bot commands

| Command | Access | Purpose |
|---|---|---|
| `/start [ref_<id>]` | everyone | Main menu; registers user; applies referral |
| `/ping` | everyone | Bot response time |
| `/admin` | admins | Admin controls (plans, broadcast, sources, thresholds) |
| `/stats` | admins | Source scan status |

Messages are bilingual (**Persian / English**); the language defaults from the user’s Telegram locale.

### Troubleshooting

| Symptom | Check |
|---|---|
| “Xray not found” | Set `XRAY_PATH` to the real binary |
| Telegram API unreachable | Outbound network, optional `PROXY`, tunnel supervisor settings |
| No new configs | `channels.txt`, collection age window, live log, `scan_log` |
| Tests go through the host VPN (Windows) | Add one v2rayN rule: process `xray_test.exe` → direct |
| No desktop window | WebView2 / pywebview availability (Tkinter is the fallback); use `HEADLESS=1` on servers |
| Telethon errors | `pip install telethon python-socks[asyncio]`, re-run `login_tg.py` |

## 12. Security

* Keep `.env`, `*.session`, `*.db` private — all are in `.gitignore`. **Revoke** a leaked bot token immediately via BotFather.
* Public proxy configs are **untrusted third-party infrastructure**. A passing benchmark does not establish anonymity, confidentiality or operator integrity.
* Database backups contain user ids, referral graph and delivery history; protect them accordingly.
* Admin-only handlers (`/admin`, `/stats`, admin text/sticker flows) are guarded by an `ADMIN_IDS` filter on each handler.
* The database file is `bot.db` and the log is `bot.log`, both created next to `bot.py` (database and logs are git-ignored).

## 13. Project structure

```text
PulseLink/
├── bot.py          # runtime: DB layer, collectors, benchmark engine, classification,
│                   #   bot handlers, tunnel supervisor, entry point (~6.4k lines)
├── panel.py        # panel controller API + Tkinter fallback UI
├── panel_web.py    # pywebview dashboard (~1.7k lines)
├── login_tg.py     # one-time Telethon session login
├── channels.txt    # default sources, seeded on first run
├── requirements.txt
├── .env.example
└── .gitignore      # secrets, sessions, *.db, logs, binaries
```

## 14. Design boundaries

* Single process, single host; SQLite is local storage, not a coordination layer.
* The installed Xray version defines which outbound features can be tested.
* Source extraction depends on external page formats and availability.
* Results are time- and network-dependent evidence, not guarantees.

## 15. License and disclaimer

For research and educational use. Operators are responsible for complying with applicable laws and the terms of every service they touch. No `LICENSE` file is currently included.

---

## راهنمای فارسی

**PulseLink** یک سامانهٔ خودمیزبان برای جمع‌آوری، آزمایش و توزیع کانفیگ‌های پراکسی از طریق ربات تلگرام است. ربات، جمع‌کننده‌ها، موتور تست، نگهبان تونل و پنل دسکتاپ همگی در **یک فرایند** و روی **یک پایگاه‌دادهٔ SQLite** اجرا می‌شوند.

### چگونه کار می‌کند؟

1. **جمع‌آوری:** کانال‌های عمومی تلگرام (هر ۶۰ ثانیه)، گیت‌هاب (هر ۵ دقیقه)، چسباندن دستی، خروجی Telegram Desktop، فایل‌های NPV و (اختیاری) حساب کاربری با Telethon.
2. **یکتاسازی:** هر کانفیگ به یک outbound استاندارد Xray تبدیل و هش می‌شود؛ تفاوت‌های ظاهری، رکورد تکراری نمی‌سازند.
3. **تست واقعی:** برای هر کانفیگ یک پردازش Xray مجزا با SOCKS محلی اجرا می‌شود؛ پینگ، **باز شدن واقعی سایت‌ها** (گوگل، یوتیوب، تلگرام)، سرعت دانلود و (اختیاری) دسترسی به Gemini سنجیده می‌شود.
4. **دسته‌بندی:**
   - **پریمیوم:** سرعت ≥ ۰٫۶ مگابیت‌بر‌ثانیه، پینگ ≤ ۶۰۰ms و قبولی در تست سایت‌ها (حداکثر ۴۰ کانفیگ برتر)
   - **رایگان:** سرعت ۰٫۱ تا ۰٫۶ و پینگ ≤ ۱۵۰۰ms
   - **مرده:** بدون اتصال یا بسیار کند
5. **توزیع:** سهمیهٔ روزانه — رایگان ۸، پریمیوم ۵۰+۱۵، لجند ۱۰۰+۴۰+۴۰ (Gemini). هر دعوت موفق **۲ کانفیگ اضافه در روز** می‌دهد.

### اجرای سریع

```bash
pip install -r requirements.txt
cp .env.example .env      # BOT_TOKEN و ADMIN_ID را پر کنید و XRAY_PATH را تنظیم کنید
python bot.py             # روی سرور: HEADLESS=1 python bot.py
```

### نکات امنیتی

فایل‌های `.env`، `*.session` و `*.db` را هرگز منتشر نکنید. کانفیگ‌های عمومی زیرساخت شخص ثالث و غیرقابل‌اعتماد هستند و قبولی در تست به معنای ناشناسی یا امنیت نیست.
