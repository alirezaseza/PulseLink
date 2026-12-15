<div align="center">

# PulseLink

**A self-hosted Telegram proxy distribution system with source ingestion, Xray-backed validation, tiered delivery and an operator dashboard.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-3.x-2CA5E0?logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Xray](https://img.shields.io/badge/core-Xray-5C2D91)

[Quick start](#quick-start) · [Architecture](#architecture) · [Testing engine](#testing-engine) · [Operations](#operations) · [فارسی](#راهنمای-فارسی)

</div>

---

## Contents

- [System model](#system-model)
- [Architecture](#architecture)
- [Source ingestion](#source-ingestion)
- [Benchmark engine](#benchmark-engine)
- [Classification and delivery](#classification-and-delivery)
- [Bot tunnel supervisor](#bot-tunnel-supervisor)
- [Persistence model](#persistence-model)
- [Desktop control plane](#desktop-control-plane)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Operations](#operations)
- [Security](#security)
- [Project structure](#project-structure)
- [Operational boundaries](#operational-boundaries)
- [راهنمای فارسی](#راهنمای-فارسی)

## System model

PulseLink is a single-host application that combines four responsibilities:

1. Collect proxy share links from configured sources.
2. Normalize, deduplicate and benchmark candidate configurations through Xray-core.
3. Classify working configurations into delivery pools.
4. Serve users through an aiogram Telegram bot and provide operator controls through a desktop dashboard.

The bot, collector, tester, tunnel watchdog and dashboard are not separate deployable services. They share one application process, one SQLite database and a common controller/query layer.

## Architecture

### Process and runtime topology

~~~mermaid
flowchart TB
    subgraph MAIN["Main OS thread"]
        WEB["pywebview dashboard"]
        TK["Tkinter fallback"]
    end
    subgraph ENGINE["Background engine thread · asyncio loop"]
        BOT["aiogram polling + handlers"]
        COL["Collectors"]
        TEST["Benchmark scheduler"]
        WATCH["Auto-cycle / watchdog"]
        TUN["Bot tunnel supervisor"]
        CTRL["Controller + query layer"]
        BOT --> CTRL
        COL --> CTRL
        TEST --> CTRL
        WATCH --> CTRL
        TUN --> CTRL
    end
    WEB <--> CTRL
    TK <--> CTRL
    CTRL <--> DB[("SQLite · WAL")]
    TEST --> XRAY["Temporary Xray processes"]
    TUN --> XRAY
    XRAY --> SOCKS["Loopback SOCKS inbound"]
    SOCKS --> NET["Selected network path"]
~~~

The engine runs in a dedicated background thread with one primary asyncio event loop. The desktop window runs on the main thread. The preferred control surface is pywebview; panel.py falls back to Tkinter when the modern window cannot be initialized. HEADLESS=1 disables the desktop window.

### Concurrency model

- Telegram polling, async HTTP operations, collectors, benchmark orchestration and watchdog tasks share the engine event loop.
- Blocking file parsing and selected conversion operations are moved to worker threads.
- Xray processes are launched as child processes and are terminated in cleanup paths.
- The GUI communicates through the panel controller API; it does not own benchmark state.
- A single SQLite connection is shared across threads. Cross-thread access is enabled and database operations are serialized with a re-entrant lock. WAL mode and a busy timeout reduce reader/writer contention.
- Queue-based logging keeps routine file/console output away from the event loop.

This model is designed for one application instance on one host. It is not a distributed worker architecture, and multiple independent processes should not be treated as coordinated workers over the same database.

## Source ingestion

### Adapter boundary

The source adapters converge on a shared ingestion path:

~~~mermaid
flowchart TD
    TG["Telegram public preview"] --> EXTRACT["Extract share URIs"]
    GH["GitHub-hosted lists"] --> EXTRACT
    PASTE["Manual paste"] --> EXTRACT
    EXPORT["Telegram Desktop JSON / HTML / ZIP"] --> EXTRACT
    NPV["NPV files and folders"] --> EXTRACT
    TELE["Optional Telethon account reader"] --> EXTRACT
    EXTRACT --> PARSE["Protocol parser"]
    PARSE --> NORMAL["Normalize Xray outbound"]
    NORMAL --> HASH["Stable serialization + hash"]
    HASH --> UPSERT["Idempotent database insert"]
~~~

Supported source paths include public Telegram preview pages, GitHub-hosted lists, manual paste, Telegram Desktop exports (JSON/HTML/ZIP/folders), NPV files and optional Telethon account access. Telethon is useful for channels whose public preview is unavailable; it requires a local Telegram session.

### Canonical configuration identity

The database identity is derived from a normalized Xray outbound rather than the original share-link string:

1. Extract the URI from its source-specific representation.
2. Parse the URI into protocol fields.
3. Convert supported fields into an Xray outbound object.
4. Serialize the normalized object with stable key ordering.
5. Hash the serialization and use it as the configuration identity.
6. Insert idempotently and retain source/observation metadata.

This makes harmless formatting differences collapse into one configuration while preserving meaningful differences in endpoint, credentials, transport and TLS-related settings. When a previously dead configuration is observed again, the ingestion path can revive it for a fresh test cycle.

## Benchmark engine

### Candidate transaction

A configuration is not marked healthy merely because its TCP port accepts a connection. The tester creates an isolated Xray process with a loopback SOCKS inbound and routes test requests through the corresponding outbound.

~~~mermaid
sequenceDiagram
    participant Q as Test scheduler
    participant X as Xray child process
    participant S as SOCKS inbound
    participant T as Test targets
    participant DB as SQLite
    Q->>X: Start temporary config
    X->>S: Bind loopback listener
    Q->>S: Send probe request
    S->>T: Forward through outbound
    T-->>Q: HTTP response / bytes
    Q->>DB: Store evidence and classification
    Q->>X: Terminate process
~~~

### Evidence levels

| Test | Signal | Interpretation |
|---|---|---|
| Core startup | Xray accepts the generated outbound and starts | The installed core can parse and initialize the configuration. |
| Latency | HTTP(S) request through local SOCKS | End-to-end request timing through the proxy. |
| Real-site verification | Status code, minimum response size and optional body markers | The proxy can reach configured real services, not just a tiny probe endpoint. |
| Throughput | Bounded download through the same proxy | Approximate transfer rate for the test window. |
| Classification | Thresholds plus failure history and test mode | Current delivery-pool eligibility. |

Real-site verification prevents a proxy that only answers a lightweight ping from being promoted to Premium. A point-in-time benchmark is evidence about the host's current network route, not a guarantee of future uptime or operator trustworthiness.

### Resource control

The engine has separate limits for concurrent Xray processes and simultaneous speed downloads. A local port pool allocates loopback SOCKS listeners. The configured concurrency can be changed at runtime. On supported Windows setups, test traffic can be isolated under a distinct executable name and bound to a selected physical interface when the host routing policy permits it.

## Classification and delivery

The tester classifies candidates using editable thresholds and failure history. The current documented defaults are:

| Pool | Default condition |
|---|---|
| Premium | Speed ≥ 0.6 Mbit/s and ping ≤ 600 ms |
| Free | Speed 0.1–0.6 Mbit/s and ping ≤ 1500 ms |
| Dead | Connection failure or metrics outside accepted limits |

Additional rules:

- A candidate that passes a ping but fails the real-site check is not promoted to Premium.
- The Premium pool is capped at 40 entries and retains the fastest eligible configurations.
- New candidates tolerate three failures; previously working candidates tolerate two.
- Runtime thresholds can be edited from the operator controls.

Delivery is a query-and-record operation. The bot selects eligible candidates using plan, pool, benchmark freshness, health evidence and each user's delivery history. The selected configuration is then recorded in the per-user history to avoid repeatedly returning the same endpoint.

Premium requests can fall back to the Free pool when no eligible Premium configuration is available. Daily quotas are tracked separately for Free, Premium and Gemini deliveries. Subscription rank is derived from expiry timestamps; referral bonuses increase the daily Free allowance.

### Plans and quotas

| Plan | Free configs/day | Premium/day | Gemini/day |
|---|---:|---:|---:|
| Free | 8 | — | — |
| Premium | 50 | 15 | — |
| Legend | 100 | 40 | 40 |

Each referral adds two daily Free configurations. Payment approval is handled manually by the operator.

## Bot tunnel supervisor

The optional tunnel used by the bot itself is a separate supervised subsystem. It can use a manually configured proxy or select candidates from the benchmark database.

In automatic mode, the supervisor probes a shortlist of up to five high-ranked candidates, attempts them in measured order and verifies Telegram Bot API access through the selected tunnel.

The watchdog distinguishes proxy failure from physical Internet failure. Before declaring the active proxy dead, it checks direct connectivity without the VPN. If the host's upstream Internet is unavailable, the watchdog waits and retries rather than incorrectly discarding a working proxy. If direct connectivity is healthy but the tunnel fails, it can move to another candidate.

## Persistence model

SQLite is the system of record. The main data groups are:

| Tables / records | Responsibility |
|---|---|
| configs | Canonical hash, original link, source, status, ping, speed, failures, timestamps and verification state |
| sources, seen, scan_log | Source definitions, observation history and collection diagnostics |
| users, usage | Language, subscription expiry, referral data and daily quota counters |
| given | Per-user configuration delivery history |
| settings | Runtime configuration |
| manual_pastes, npv_log | Manual imports and NPV conversion history |

The dashboard and bot query the same store. The database is local to the host; backup, access control and retention are operator responsibilities.

## Desktop control plane

panel.py provides the controller-facing desktop application. It tries the pywebview implementation in panel_web.py first and falls back to Tkinter. The dashboard exposes operational views such as collection/test progress, source management, working configurations, users, settings and live logs.

The panel is a control surface for the engine, not a separate web service. In headless mode, the bot and engine continue without opening a desktop window.

## Quick start

### Requirements

- Python 3.10+
- Xray-core binary compatible with the configuration formats used by the project
- Telegram bot token from @BotFather
- Telegram admin user ID

### Install and run

~~~bash
git clone https://github.com/alirezaseza/PulseLink.git
cd PulseLink

python -m venv .venv
source .venv/bin/activate
# Windows: .venv\Scripts\activate

pip install -r requirements.txt
cp .env.example .env
~~~

Edit .env and then run:

~~~bash
python bot.py
~~~

On first startup, configured channels from channels.txt are loaded into the database.

### Optional Telegram account access

For channels that cannot be read through public preview pages, configure TG_API_ID, TG_API_HASH and TG_SESSION. Run login_tg.py once to create the local Telethon session.

~~~bash
python login_tg.py
~~~

Keep the resulting session file private. It grants access to the Telegram account.

## Configuration

### Environment variables

| Variable | Required | Description |
|---|---|---|
| BOT_TOKEN | Yes | Telegram bot token |
| ADMIN_ID | Yes | Primary administrator ID |
| ADMIN_IDS | No | Additional comma-separated admin IDs |
| XRAY_PATH | No | Xray executable path; defaults to xray |
| PROXY | No | Optional proxy for Telegram/network access |
| SUPPORT_USER | No | Support account shown by the bot |
| GITHUB_TOKEN | No | Optional token for GitHub API access |
| TG_API_ID / TG_API_HASH | Optional | Telethon account credentials |
| TG_SESSION | No | Local session name |
| STICKER_WELCOME / STICKER_OK | No | Optional Telegram sticker IDs |
| XRAY_PAR | No | Xray test process concurrency |
| SPEED_PAR | No | Concurrent speed-test limit |
| CHUNK | No | Benchmark scheduling chunk size |
| HEADLESS | No | Set to 1 to disable desktop window |

The repository includes [.env.example](.env.example). Never commit the real .env file, bot token or Telegram session.

## Operations

### Runtime settings

The operator interface exposes manual/automatic mode, collection and test controls, source management and runtime thresholds. The documented default auto interval is 15 minutes; collection and tunnel-check intervals can be adjusted through runtime settings.

### Bot commands

| Command | Access | Purpose |
|---|---|---|
| /start | All users | Main menu |
| /ping | All users | Bot response time |
| /admin | Administrators | Admin controls |
| /stats | Administrators | Source scan status |

### Troubleshooting

| Symptom | Check |
|---|---|
| Xray executable not found | Set XRAY_PATH to the installed binary. |
| Telegram API unreachable | Check outbound network access and optional PROXY. |
| No new configurations | Check channels.txt, collection age window and live logs. |
| Tests route through the host VPN | Review Windows routing/binding configuration for the test executable. |
| Desktop window does not open | Check WebView2/pywebview; Tkinter is the fallback. Use HEADLESS=1 on servers. |

## Security

- Keep .env, Telegram session files and database files private.
- Revoke a leaked bot token immediately.
- Treat public proxy configurations as untrusted third-party infrastructure.
- A successful benchmark does not establish anonymity, confidentiality or operator integrity.
- Protect database backups because they contain user and delivery-history data.

## Project structure

~~~text
PulseLink/
├── bot.py            # bot runtime, orchestration, collectors and benchmark engine
├── panel.py          # panel controller and Tkinter fallback
├── panel_web.py      # pywebview dashboard
├── login_tg.py       # optional Telethon session setup
├── channels.txt      # default collection sources
├── requirements.txt
├── .env.example
└── README.md
~~~

## Operational boundaries

- PulseLink is a single-process, single-host system; it is not horizontally scalable.
- SQLite is local storage, not a distributed coordination layer.
- Xray version determines which outbound features can be initialized and tested.
- Source extraction depends on external formats and service availability.
- Test results are time- and network-dependent.

## License and disclaimer

For research and educational use. Users and operators are responsible for complying with applicable laws and service terms.

---

## راهنمای فارسی

PulseLink یک سامانه خودمیزبان برای جمع‌آوری کانفیگ‌های پراکسی، آزمایش آن‌ها با Xray و تحویل کانفیگ‌های فعال از طریق ربات تلگرام است. پنل دسکتاپ و ربات از یک موتور اجرایی و یک پایگاه داده SQLite استفاده می‌کنند.

### اجرای سریع

1. Python 3.10+ و Xray-core را نصب کنید.
2. وابستگی‌ها را با pip install -r requirements.txt نصب کنید.
3. از .env.example یک فایل .env بسازید و BOT_TOKEN و ADMIN_ID را تنظیم کنید.
4. دستور python bot.py را اجرا کنید.

برای خواندن کانال‌های بدون پیش‌نمایش عمومی، Telethon اختیاری است. فایل session تلگرام را محرمانه نگه دارید.
