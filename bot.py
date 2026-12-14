#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram bot: collect, live-update, test and distribute proxy configs.
Sources: public Telegram channels (t.me/s/...) + GitHub repos/files + uploaded NPV files.
Testing: xray-core + curl (Instagram ping + Cloudflare speed).
"""
import asyncio, base64, contextvars, hashlib, html, json, logging, os, re, shutil, socket, sqlite3, tempfile, threading, time
import urllib.request
from types import SimpleNamespace
from asyncio.subprocess import DEVNULL, PIPE
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, unquote, urlparse
from zoneinfo import ZoneInfo

import aiohttp
import panel
try:
    from aiohttp_socks import ProxyConnector
except ImportError:
    ProxyConnector = None
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ───────────────────────── Settings ─────────────────────────
TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])          # main admin (also receives every notification)
# extra admins: ADMIN_IDS=111,222 in .env (comma / space separated). Everyone listed here has full admin rights.
ADMIN_IDS = {ADMIN_ID} | {int(x) for x in re.split(r"[\s,;]+", os.getenv("ADMIN_IDS", "")) if x.strip().lstrip("-").isdigit()}
XRAY = os.getenv("XRAY_PATH", "xray")


def _isolate_xray(path):
    """Windows: run the test core under its own process name (xray_test.exe) so ONE rule
    'process name xray_test.exe -> direct' in v2rayN keeps every benchmark test off the VPN."""
    if os.name != "nt" or os.getenv("XRAY_ISOLATE", "1") == "0":
        return path
    dst = ""
    try:
        src = shutil.which(path) or (path if os.path.isfile(path) else "")
        if not src:
            return path
        if os.path.basename(src).lower() == "xray_test.exe":
            return src
        dst = os.path.join(os.path.dirname(os.path.abspath(src)), "xray_test.exe")
        if (not os.path.isfile(dst) or os.path.getsize(dst) != os.path.getsize(src)
                or os.path.getmtime(dst) < os.path.getmtime(src)):
            shutil.copy2(src, dst)
        return dst
    except Exception:
        return dst if dst and os.path.isfile(dst) else path


XRAY = _isolate_xray(XRAY)
PROXY = os.getenv("PROXY", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
SUPPORT_USER = os.getenv("SUPPORT_USER", "")   # support username without @ (optional)
STICKER_WELCOME = os.getenv("STICKER_WELCOME", "")   # sticker file_id (optional)
STICKER_OK = os.getenv("STICKER_OK", "")

CHUNK = int(os.getenv("CHUNK", "20"))                # configs per batch (google ping after each batch)
FULL_TEST_EVERY = 15 * 60                            # full retest interval
GITHUB_EVERY = 5 * 60                                # github refresh interval
CHANNEL_EVERY = 60                                   # live channel polling interval
MIN_SPEED = 0.1                                      # Mbit/s -> normal pool
PREMIUM_SPEED = 0.6                                  # Mbit/s -> premium pool
PREMIUM_PING = 600                                   # ms, must be <= this for premium
FREE_DAILY = 8
PREM_FREE_DAILY, PREM_PREM_DAILY = 50, 15
LEGEND_FREE_DAILY, LEGEND_PREM_DAILY, LEGEND_GEMINI_DAILY = 100, 40, 40
GEMINI_URL = "https://gemini.google.com/app"
_LOWPRI = {"creationflags": 0x00004000} if os.name == "nt" else {}   # tests run at BELOW_NORMAL priority so they never starve the bot
PING_URL = "https://www.instagram.com/favicon.ico"
SPEED_URL = "https://speed.cloudflare.com/__down?bytes=2000000"
GOOGLE_URL = "http://www.google.com/generate_204"
SUPPORTED = ("vless", "vmess", "trojan", "ss")
NULL_OUT = "NUL" if os.name == "nt" else "/dev/null"
try:
    TZ = ZoneInfo("Asia/Tehran")
except Exception:
    TZ = timezone(timedelta(hours=3, minutes=30))
NOVCO_DIR = "novco"
os.makedirs(NOVCO_DIR, exist_ok=True)

import logging.handlers as _lh, queue as _queue
_LOG_FMT = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
_console = logging.StreamHandler()
_console.setFormatter(_LOG_FMT)
_log_handlers = [_console]
try:   # keep a real log file (bot.log) next to bot.py
    _fh = logging.FileHandler("bot.log", encoding="utf-8")
    _fh.setFormatter(_LOG_FMT)
    _log_handlers.append(_fh)
except Exception:
    pass
_log_q = _queue.SimpleQueue()
logging.basicConfig(level=logging.INFO, handlers=[_lh.QueueHandler(_log_q)], force=True)
_log_listener = _lh.QueueListener(_log_q, *_log_handlers, respect_handler_level=True)
_log_listener.start()   # console/file writes happen in this thread, never in the event loop
log = logging.getLogger("bot")

# ───────────────────────── Database ─────────────────────────
db = sqlite3.connect("bot.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, lang TEXT, premium_until INTEGER DEFAULT 0,
  joined INTEGER, bonus INTEGER DEFAULT 0, ref_by INTEGER);
CREATE TABLE IF NOT EXISTS usage(user_id INTEGER, day TEXT, free_cnt INTEGER DEFAULT 0, prem_cnt INTEGER DEFAULT 0,
  PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS configs(id INTEGER PRIMARY KEY AUTOINCREMENT, hash TEXT UNIQUE, link TEXT, proto TEXT,
  source TEXT, added INTEGER, status TEXT DEFAULT 'new', ping INTEGER, speed REAL, last_test INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS given(user_id INTEGER, config_id INTEGER, PRIMARY KEY(user_id, config_id));
CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, url TEXT UNIQUE, last_id INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS support_map(msg_id INTEGER PRIMARY KEY, user_id INTEGER);
CREATE TABLE IF NOT EXISTS support_map2(chat_id INTEGER, msg_id INTEGER, user_id INTEGER, PRIMARY KEY(chat_id, msg_id));
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS npv_log(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, name TEXT, source TEXT, t INTEGER, ok INTEGER, links INTEGER, new INTEGER, note TEXT);
""")


for _pragma in (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA cache_size=-32000",
    "PRAGMA busy_timeout=15000",
):
    try:
        db.execute(_pragma)
    except Exception:
        pass

for _alter in (
    "ALTER TABLE configs ADD COLUMN fails INTEGER DEFAULT 0",
    "ALTER TABLE configs ADD COLUMN ever_ok INTEGER DEFAULT 0",
    "ALTER TABLE configs ADD COLUMN last_batch INTEGER DEFAULT 0",
    "ALTER TABLE sources ADD COLUMN enabled INTEGER DEFAULT 1",
    "ALTER TABLE sources ADD COLUMN new_cnt INTEGER DEFAULT 0",
    "ALTER TABLE sources ADD COLUMN dup_cnt INTEGER DEFAULT 0",
    "ALTER TABLE sources ADD COLUMN links_cnt INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN legend_until INTEGER DEFAULT 0",
    "ALTER TABLE configs ADD COLUMN gemini_status TEXT DEFAULT 'none'",
    "ALTER TABLE configs ADD COLUMN gemini_fails INTEGER DEFAULT 0",
    "ALTER TABLE configs ADD COLUMN gemini_ping INTEGER",
    "ALTER TABLE configs ADD COLUMN gemini_last_test INTEGER DEFAULT 0",
    "ALTER TABLE configs ADD COLUMN web_ok INTEGER",
    "ALTER TABLE usage ADD COLUMN gemini_cnt INTEGER DEFAULT 0",
):
    try:
        db.execute(_alter)
        db.commit()
    except sqlite3.OperationalError:
        pass
db.executescript("""
CREATE TABLE IF NOT EXISTS manual_pastes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    raw_text TEXT,
    enabled INTEGER DEFAULT 1,
    links_cnt INTEGER DEFAULT 0,
    new_cnt INTEGER DEFAULT 0,
    dup_cnt INTEGER DEFAULT 0,
    revived_cnt INTEGER DEFAULT 0,
    added_at INTEGER DEFAULT 0
);
UPDATE configs SET ever_ok=1 WHERE status IN ('free','premium','out') OR (ping IS NOT NULL AND ping>0);
UPDATE configs SET last_batch=COALESCE(last_test, 1) WHERE COALESCE(last_batch, 0)=0 AND status IN ('free','premium','out');
""")
db.executescript("""
CREATE TABLE IF NOT EXISTS seen(src TEXT, cid INTEGER, t INTEGER, PRIMARY KEY(src, cid));
CREATE TABLE IF NOT EXISTS scan_log(id INTEGER PRIMARY KEY AUTOINCREMENT, t INTEGER, src TEXT, kind TEXT, ok INTEGER, msgs INTEGER,
  links INTEGER, new INTEGER, types TEXT, win INTEGER, win_alive INTEGER, window_h REAL);
""")
DEAD_AFTER = 3        # a config must fail this many tests in a row before it is really dead

db.executescript("""
CREATE INDEX IF NOT EXISTS idx_configs_status_fails ON configs(status, fails, ping, speed);
CREATE INDEX IF NOT EXISTS idx_configs_added ON configs(added);
CREATE INDEX IF NOT EXISTS idx_configs_last_test ON configs(last_test);
CREATE INDEX IF NOT EXISTS idx_configs_source ON configs(source);
CREATE INDEX IF NOT EXISTS idx_seen_src_t ON seen(src, t);
CREATE INDEX IF NOT EXISTS idx_seen_cid ON seen(cid);
CREATE INDEX IF NOT EXISTS idx_given_user ON given(user_id, config_id);
CREATE INDEX IF NOT EXISTS idx_configs_gemini ON configs(gemini_status, gemini_fails, gemini_ping);
""")

DBL = threading.RLock()      # the GUI (main thread) and the engine (asyncio thread) share this connection
_CFG_CNT_CACHE = {"t": 0.0, "c": {}}
_BOT_USERNAME = {"v": ""}
_SET_CACHE = {}


def invalidate_cfg_cache():
    _CFG_CNT_CACHE["t"] = 0.0


def q(sql, args=(), one=False):
    s_up = sql.lstrip()[:7].upper()
    is_write = not s_up.startswith(("SELECT", "PRAGMA"))
    with DBL:
        cur = db.execute(sql, args)
        if is_write:
            db.commit()
        rows = cur.fetchall()
    if is_write and ("configs" in sql):
        invalidate_cfg_cache()
    if one:
        return rows[0] if rows else None
    return rows


def cached_cfg_counts():
    now = time.time()
    if now - _CFG_CNT_CACHE["t"] < 2.0 and _CFG_CNT_CACHE["c"]:
        return _CFG_CNT_CACHE["c"]
    c = {r["status"]: r["c"] for r in q("SELECT status, COUNT(*) c FROM configs GROUP BY status")}
    g_ok = q("SELECT COUNT(*) c FROM configs WHERE gemini_status='ok' AND web_ok=1 AND status IN ('free','premium') AND COALESCE(gemini_fails,0)<2", one=True)
    g_dead = q("SELECT COUNT(*) c FROM configs WHERE gemini_status='dead' OR COALESCE(gemini_fails,0)>=2", one=True)
    c["gemini"] = (g_ok["c"] or 0) if g_ok else 0
    c["gemini_dead"] = (g_dead["c"] or 0) if g_dead else 0
    _CFG_CNT_CACHE.update(t=now, c=c)
    return c


def today():
    return datetime.now(TZ).strftime("%Y-%m-%d")


# ───────────────────────── Config parsing ─────────────────────────
LINK_RE = re.compile(r"(?:vless|vmess|trojan|ss|hysteria2|hy2|tuic)://[^\s<>\"'`]+", re.I)


def b64d(s):
    s = s.strip().replace("-", "+").replace("_", "/")
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s).decode("utf-8", "ignore")


def extract_links(text):
    text = html.unescape(text)
    return {re.split(r"[^\x00-\x7f]", m, 1)[0].strip().rstrip(".,;)") for m in LINK_RE.findall(text)}


def build_stream(p):
    net = p.get("type") or "tcp"
    net = {"h2": "http", "splithttp": "xhttp", "raw": "tcp"}.get(net, net)
    sec = p.get("security") or "none"
    host, path = p.get("host", ""), p.get("path", "/") or "/"
    ss = {"network": net, "security": sec}
    if net == "ws":
        ss["wsSettings"] = {"path": path, "headers": {"Host": host} if host else {}}
    elif net == "grpc":
        ss["grpcSettings"] = {"serviceName": p.get("serviceName") or p.get("path", ""), "multiMode": p.get("mode") == "multi"}
    elif net == "httpupgrade":
        ss["httpupgradeSettings"] = {"path": path, "host": host}
    elif net == "xhttp":
        ss["xhttpSettings"] = {"path": path, "host": host, "mode": p.get("mode", "auto")}
        try:
            _ex = json.loads(p.get("extra") or "{}")
            if isinstance(_ex, dict) and _ex:
                ss["xhttpSettings"]["extra"] = _ex
        except ValueError:
            pass
    elif net == "http":
        ss["httpSettings"] = {"path": path, "host": [host] if host else []}
    elif net == "tcp" and p.get("headerType") == "http":
        ss["tcpSettings"] = {"header": {"type": "http", "request": {"path": [path], "headers": {"Host": [host] if host else []}}}}
    if sec == "tls":
        t = {"serverName": p.get("sni") or host or p["_host"]}
        if p.get("pcs"):
            t["pinnedPeerCertSha256"] = p["pcs"]
        if p.get("vcn"):
            t["verifyPeerCertByName"] = p["vcn"]
        if p.get("alpn"):
            t["alpn"] = p["alpn"].split(",")
        if p.get("fp"):
            t["fingerprint"] = p["fp"]
        # patch_v12: new xray removed allowInsecure (it refuses to start) -> the flag is ignored, the certificate is verified
        # (a config that only works with verification turned off simply fails the test and is not handed out)
        ss["tlsSettings"] = t
    elif sec == "reality":
        ss["realitySettings"] = {"serverName": p.get("sni", ""), "fingerprint": p.get("fp") or "chrome",
                                 "publicKey": p.get("pbk", ""), "shortId": p.get("sid", ""), "spiderX": p.get("spx", "")}
    return ss


def is_public_ip(host):
    """True only for a literal public IP address (a domain name or a private IP gives False)."""
    import ipaddress
    try:
        ip = ipaddress.ip_address((host or "").strip("[]"))
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local)


def to_outbound(link):
    """Convert a share link to an xray outbound dict (None if unsupported/invalid)."""
    try:
        scheme = link.split("://", 1)[0].lower()
        if scheme == "vmess":
            j = json.loads(b64d(link[8:].split("#")[0]))
            p = {"type": j.get("net", "tcp"), "security": "tls" if j.get("tls") in ("tls", True) else "none",
                 "host": j.get("host", ""), "path": j.get("path", "/"), "sni": j.get("sni", ""), "alpn": j.get("alpn", ""),
                 "fp": j.get("fp", ""), "headerType": j.get("type", ""), "_host": j["add"], "serviceName": j.get("path", "")}
            return {"protocol": "vmess", "streamSettings": build_stream(p),
                    "settings": {"vnext": [{"address": j["add"], "port": int(j["port"]),
                                            "users": [{"id": j["id"], "alterId": int(j.get("aid", 0) or 0), "security": j.get("scy", "auto")}]}]}}
        if scheme == "ss":
            if "plugin=" in link.lower():
                return None                    # xray has no SIP003 plugins: it can never be tested the way the user connects
            rest = unquote(link[5:].split("#")[0].split("?")[0])
            if "@" in rest:
                ui, hp = rest.rsplit("@", 1)
                if ":" not in ui:
                    ui = b64d(ui)
            else:
                ui, hp = b64d(rest).rsplit("@", 1)
            method, pw = ui.split(":", 1)
            host, port = hp.rsplit(":", 1)
            host = host.strip("[]")
            return {"protocol": "shadowsocks", "settings": {"servers": [{"address": host, "port": int(port), "method": method, "password": pw}]}}
        u = urlparse(link)
        p = {k: v[0] for k, v in parse_qs(u.query).items()}
        p["_host"] = u.hostname
        if not u.hostname or not u.port:
            return None
        secret = unquote(u.username or "")
        if scheme == "vless":
            # new xray refuses vless without TLS/Reality/encryption to a public IP address -> it can never be tested here
            if (p.get("encryption") or "none") == "none" and (p.get("security") or "none") == "none" and is_public_ip(u.hostname):
                return None
            return {"protocol": "vless", "streamSettings": build_stream(p),
                    "settings": {"vnext": [{"address": u.hostname, "port": u.port,
                                            "users": [{"id": secret, "encryption": p.get("encryption", "none"), "flow": p.get("flow", "")}]}]}}
        if scheme == "trojan":
            if not p.get("security"):
                p["security"] = "tls"          # trojan without the parameter is TLS in v2rayN / v2rayNG
            return {"protocol": "trojan", "streamSettings": build_stream(p),
                    "settings": {"servers": [{"address": u.hostname, "port": u.port, "password": secret}]}}
    except Exception:
        return None
    return None


def ingest(links, source):
    _t_ing = time.time()
    new = 0
    now = int(time.time())
    parsed = []
    for link in links:
        scheme = link.split("://", 1)[0].lower()
        ob = to_outbound(link) if scheme in SUPPORTED else None
        if not ob:
            continue
        h = hashlib.md5(json.dumps(ob, sort_keys=True).encode()).hexdigest()
        parsed.append((h, link, scheme))
    for i in range(0, len(parsed), 150):
        chunk = parsed[i:i + 150]
        with DBL:
            for h, link, scheme in chunk:
                cur = db.execute("INSERT OR IGNORE INTO configs(hash,link,proto,source,added) VALUES(?,?,?,?,?)",
                                 (h, link, scheme, source, now))
                new += cur.rowcount
                _r = db.execute("SELECT id FROM configs WHERE hash=?", (h,)).fetchone()
                if _r:
                    db.execute("INSERT INTO seen(src,cid,t) VALUES(?,?,?) ON CONFLICT(src,cid) DO UPDATE SET t=excluded.t",
                               (source, _r[0], now))
            db.commit()
    _cst_ing(time.time() - _t_ing)
    invalidate_cfg_cache()
    if JOB["phase"] == "collect":            # live counters for the panel
        JOB["c_new"] += new
        JOB["c_seen"] += len(links)
    return new


def add_manual(text, title=""):
    """Bulk add: paste any text containing config links, save as a distinct row in manual_pastes with new/dup stats."""
    raw_unesc = html.unescape(text or "")
    all_links = [re.split(r"[^\x00-\x7f]", m, 1)[0].strip().rstrip(".,;)") for m in LINK_RE.findall(raw_unesc)]
    if not all_links:
        return {"found": 0, "valid": 0, "new": 0, "revived": 0, "dup": 0, "bad": 0, "paste_id": 0}
    now = int(time.time())
    with DBL:
        cur = db.execute(
            "INSERT INTO manual_pastes(title, raw_text, enabled, links_cnt, new_cnt, dup_cnt, revived_cnt, added_at) VALUES(?,?,?,?,?,?,?,?)",
            ("", str(text or ""), 1, 0, 0, 0, 0, now)
        )
        pid = cur.lastrowid
        db.commit()
    r = add_links(all_links, f"mn:{pid}")
    protos = sorted({l.split("://", 1)[0].lower() for l in all_links if "://" in l})
    first_line = next((ln.strip() for ln in str(text or "").splitlines() if ln.strip() and "://" not in ln.strip()), "")
    if not title:
        title = (first_line[:40] + " — " if first_line else "") + f"کپی‌پیست #{pid} ({r['valid']} لینک: {', '.join(protos[:3])})"
    with DBL:
        db.execute(
            "UPDATE manual_pastes SET title=?, links_cnt=?, new_cnt=?, dup_cnt=?, revived_cnt=? WHERE id=?",
            (title, r["valid"], r["new"] + r["revived"], r["dup"], r["revived"], pid)
        )
        db.commit()
    r["paste_id"] = pid
    r["title"] = title
    return r


def list_manual_pastes():
    out = []
    for r in q("SELECT id, title, raw_text, COALESCE(enabled,1) enabled, links_cnt, new_cnt, dup_cnt, revived_cnt, added_at FROM manual_pastes ORDER BY id DESC"):
        d = dict(r)
        key = f"mn:{d['id']}"
        st = q("SELECT COUNT(*) c, COALESCE(SUM(status IN ('free','premium')),0) a FROM configs WHERE source=? OR id IN (SELECT cid FROM seen WHERE src=?)", (key, key), one=True)
        d["total_db"] = st["c"] or 0
        d["alive_db"] = st["a"] or 0
        Preview = [ln.strip()[:65] for ln in (d.get("raw_text") or "").splitlines() if ln.strip()][:2]
        d["preview"] = " | ".join(Preview)
        d.pop("raw_text", None)
        out.append(d)
    return out


def toggle_source(sid, enabled):
    q("UPDATE sources SET enabled=? WHERE id=?", (1 if enabled else 0, int(sid)))
    return True


def toggle_all_sources(enabled, kind=None):
    if kind:
        q("UPDATE sources SET enabled=? WHERE kind=?", (1 if enabled else 0, str(kind)))
    else:
        q("UPDATE sources SET enabled=?", (1 if enabled else 0,))
    return True


def toggle_paste(pid, enabled):
    q("UPDATE manual_pastes SET enabled=? WHERE id=?", (1 if enabled else 0, int(pid)))
    return True


def toggle_all_pastes(enabled):
    q("UPDATE manual_pastes SET enabled=?", (1 if enabled else 0,))
    return True


def del_paste(pid):
    pid = int(pid)
    q("DELETE FROM manual_pastes WHERE id=?", (pid,))
    return True


def reingest_paste(pid):
    r = q("SELECT id, raw_text FROM manual_pastes WHERE id=?", (int(pid),), one=True)
    if not r or not r["raw_text"]:
        return {"ok": False, "new": 0, "dup": 0}
    raw_unesc = html.unescape(r["raw_text"] or "")
    links = [re.split(r"[^\x00-\x7f]", m, 1)[0].strip().rstrip(".,;)") for m in LINK_RE.findall(raw_unesc)]
    res = add_links(links, f"mn:{r['id']}", revive=True)
    q("UPDATE manual_pastes SET links_cnt=?, new_cnt=?, dup_cnt=?, revived_cnt=?, added_at=? WHERE id=?",
      (res["valid"], res["new"] + res["revived"], res["dup"], res["revived"], int(time.time()), r["id"]))
    return {"ok": True, **res}


def norm_source(tok):
    """'@Foo', 'https://t.me/s/foo?x', 'github.com/a/b.git/' ... -> (kind, canonical_url, dedupe_key) or None."""
    t = tok.strip().strip(",;()[]<>\"'")
    if not t:
        return None
    low = t.lower()
    if "github.com" in low or "githubusercontent.com" in low or low.startswith("github:"):
        u = re.split(r"[?#]", t, 1)[0].rstrip("/")
        if u.lower().endswith(".git"):
            u = u[:-4]
        if not u.lower().startswith("http"):
            u = "https://" + u.split(":", 1)[-1].lstrip("/")
        m = re.match(r"https?://(?:www\.)?(github\.com|raw\.githubusercontent\.com)/(.+)", u, re.I)
        if not m:
            return None
        u = f"https://{m.group(1).lower()}/{m.group(2)}"
        return "github", u, u.lower()
    name = re.sub(r"^(https?://)?(www\.)?(t\.me/|telegram\.me/)?(s/)?@?", "", t, flags=re.I)
    name = re.split(r"[/?#]", name, 1)[0]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", name):
        return None
    return "channel", name, name.lower()


def add_sources(text):
    """Bulk add channels / GitHub repos (one per line, or separated by spaces/commas). Duplicates are skipped."""
    have = set()
    for r in q("SELECT url FROM sources"):
        n = norm_source(r["url"])
        have.add(n[2] if n else r["url"].lower())
    out = {"added": [], "dup": [], "bad": []}
    for tok in re.split(r"[\s,;]+", text or ""):
        if not tok.strip():
            continue
        n = norm_source(tok)
        if not n:
            out["bad"].append(tok)
        elif n[2] in have:
            out["dup"].append(n[1])
        else:
            q("INSERT OR IGNORE INTO sources(kind,url) VALUES(?,?)", (n[0], n[1]))
            have.add(n[2])
            out["added"].append(n[1])
            if n[0] == "channel" and get_set("mode") == "auto" and CTL.loop is not None:
                src = q("SELECT * FROM sources WHERE url=?", (n[1],), one=True)
                if src:
                    CTL.bg(CTL.poll_channel, src)
    return out


def rename_link(link, name):
    """Give a config a new display name (vmess: the 'ps' field, others: the #fragment)."""
    if not name:
        return link
    try:
        if link.lower().startswith("vmess://"):
            j = json.loads(b64d(link[8:].split("#")[0]))
            j["ps"] = name
            return "vmess://" + base64.b64encode(json.dumps(j, ensure_ascii=False).encode()).decode()
        return link.split("#", 1)[0] + "#" + quote(name, safe="")
    except Exception:
        return link


def make_name(cfg, tier, ping, speed, uid):
    tpl = (get_set("cfg_name") or "").strip()
    if not tpl:
        return ""
    n = q("SELECT COUNT(*) c FROM given WHERE user_id=?", (uid,), one=True)["c"]
    try:
        return tpl.format_map({"n": n, "proto": cfg["proto"], "tier": tier, "ping": ping, "speed": speed, "id": cfg["id"]}).strip()
    except Exception:
        return tpl


# ───────────────────────── Tester ─────────────────────────
PORTS: asyncio.Queue = None  # created in main()


PROCS = set()   # every xray / curl started by a collect/test JOB -> the STOP button kills them all


def _kill(p):
    try:
        if p.returncode is None:
            p.kill()
    except (ProcessLookupError, OSError):
        pass


def kill_job_procs():
    for p in list(PROCS):
        _kill(p)


async def curl(args, timeout, job=True):
    p = await asyncio.create_subprocess_exec("curl", *args, stdout=PIPE, stderr=DEVNULL, **_LOWPRI)
    if job:
        PROCS.add(p)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
        return out.decode()
    except asyncio.TimeoutError:
        return ""
    finally:                       # also runs when the task is cancelled by STOP -> no orphan curl left behind
        PROCS.discard(p)
        _kill(p)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


async def wait_port(port, timeout=10, proc=None):
    t = time.time()
    while time.time() - t < timeout:
        if proc is not None and proc.returncode is not None:
            return False
        try:
            _, w = await asyncio.open_connection("127.0.0.1", port)
            w.close()
            return True
        except OSError:
            await asyncio.sleep(0.2)
    return False


IFACE = os.getenv("TEST_IFACE", "").strip()      # real network card name for tests (e.g. Wi-Fi / Ethernet)
BIND_IP = os.getenv("TEST_BIND_IP", "").strip()  # or the local IP of that card


_RI = {"t": 0, "v": ""}
_HW_NET_CACHE = {"t": 0.0, "busy": False, "all": [], "real": [], "ips": {}, "tun_up": False}


def _refresh_hw_net_sync():
    if _HW_NET_CACHE["busy"]:
        return
    _HW_NET_CACHE["busy"] = True
    try:
        import psutil
        bad = re.compile(r"tun|tap|wintun|v2ray|xray|sing|vpn|virtual|vmware|vbox|vethernet|hyper-v|loopback|wsl|docker|"
                         r"bluetooth|pseudo|wireguard|wg\d|nord|proton|clash|npcap", re.I)
        tun_pat = re.compile(r"tun|wintun|sing-?box|clash|wireguard|wg\d|nord|proton|openvpn|tap-", re.I)
        stats = psutil.net_if_stats()
        addrs_map = psutil.net_if_addrs()
        out_all, out_real, ips = [], [], {}
        tun_up = False
        for name, addrs in addrs_map.items():
            out_all.append(name)
            is_up = (name in stats and stats[name].isup)
            ip4 = ""
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith(("169.254.", "127.")):
                    ip4 = a.address
                    break
            if ip4:
                ips[name] = ip4
            if is_up and ip4 and tun_pat.search(name):
                tun_up = True
            if not bad.search(name) and is_up and ip4:
                out_real.append(name)
        sort_fn = lambda n: 0 if re.search(r"wi-?fi|wlan|wireless|ethernet|eth|en\d|local area", n, re.I) else 1
        out_all.sort(key=sort_fn)
        out_real.sort(key=sort_fn)
        _HW_NET_CACHE.update(t=time.time(), all=out_all, real=out_real[:4], ips=ips, tun_up=tun_up)
    except Exception:
        _HW_NET_CACHE["t"] = time.time()
    finally:
        _HW_NET_CACHE["busy"] = False


def _ensure_hw_net_cache():
    now = time.time()
    if now - _HW_NET_CACHE["t"] < 20.0:
        return
    if _HW_NET_CACHE["t"] == 0.0 and threading.get_ident() != _HB.get("tid", 0):
        _refresh_hw_net_sync()
    elif not _HW_NET_CACHE["busy"]:
        threading.Thread(target=_refresh_hw_net_sync, daemon=True, name="hw_net").start()


def real_iface():
    """Network card to bind to: panel setting / TEST_IFACE, else the first real (non-VPN, non-virtual) card that is up."""
    sel = (get_set("iface") or "").strip() or IFACE
    if sel:
        return sel
    if time.time() - _RI["t"] > 20:
        ifs = list_ifaces()
        _RI.update(t=time.time(), v=ifs[0] if ifs else "")
    return _RI["v"]


def _iface_ip(name):
    """IPv4 of a network card (cached from psutil in background thread so it never stalls the asyncio event loop)."""
    if not name or os.getenv("AUTO_BIND_IP", "1").strip() == "0":
        return ""
    _ensure_hw_net_cache()
    return _HW_NET_CACHE["ips"].get(name, "")


def bind_direct(ob, iface=None, force_direct=False):
    """Make the test xray send traffic out of the real network card, not through a system-wide VPN/TUN.
    When force_direct=True (used for direct no-VPN Google checks and tunnel outbound), ALWAYS bind to the physical card."""
    if not force_direct and get_set("test_via") == "system":
        return ob
    ifc = (iface if iface is not None else (TEST_NET["iface"] or real_iface()))
    if ifc:
        ob.setdefault("streamSettings", {}).setdefault("sockopt", {})["interface"] = ifc
    bip = BIND_IP or _iface_ip(ifc)
    if bip:
        ob["sendThrough"] = bip
    return ob


async def get_ip(session):
    for u in ("https://api.ipify.org", "https://ipv4.icanhazip.com"):
        try:
            async with session.get(u, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status == 200:
                    return (await r.text()).strip()
        except Exception:
            continue
    return None


TARGETS = {"instagram": ("Instagram", "https://www.instagram.com/favicon.ico"),
           "youtube": ("YouTube", "https://www.youtube.com/generate_204"),
           "google": ("Google", "https://www.google.com/generate_204"),
           "telegram": ("Telegram", "https://web.telegram.org/"),
           "cloudflare": ("Cloudflare", "https://www.cloudflare.com/cdn-cgi/trace"),
           "x": ("X", "https://x.com/favicon.ico"),
           "whatsapp": ("WhatsApp", "https://web.whatsapp.com/"),
           "netflix": ("Netflix", "https://www.netflix.com/favicon.ico"),
           "spotify": ("Spotify", "https://open.spotify.com/"),
           "chatgpt": ("ChatGPT", "https://chatgpt.com/"),
           "github": ("GitHub", "https://github.com/favicon.ico"),
           "tiktok": ("TikTok", "https://www.tiktok.com/favicon.ico")}


def ping_url():
    t = get_set("target")
    if t == "custom":
        u = get_set("target_url").strip()
        if u.startswith("http"):
            return u
    return TARGETS.get(t, TARGETS["instagram"])[1]


def unit_div():
    return 8.0 if get_set("unit") == "mbyte" else 1.0


def unit_name():
    return "MB/s" if get_set("unit") == "mbyte" else "Mbit/s"


def u_show(v):          # internal Mbit/s -> number in the chosen unit (text)
    try:
        s = f"{float(v) / unit_div():.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(v)
    return s or "0"


def u_parse(x):         # number typed in the chosen unit -> internal Mbit/s
    return float(x) * unit_div()


def speed_test_plan():
    u = get_set("speed_url").strip()
    if u.startswith("http"):
        return u, 12
    try:
        mb = min(max(float(get_set("speed_mb")), 0.01), 100.0)
    except ValueError:
        mb = 2.0
    return f"https://speed.cloudflare.com/__down?bytes={int(mb * 1000000)}", int(min(60, max(12, mb * 4)))


_SEM = {}


class Limiter:
    """Concurrency limit that reads its number from the panel setting every time -> changes apply live."""
    def __init__(self, key, default):
        self.key, self.default, self.active = key, default, 0

    def limit(self):
        try:
            return min(max(int(float(get_set(self.key))), 1), 64)
        except Exception:
            return self.default

    async def __aenter__(self):
        while self.active >= self.limit():
            await asyncio.sleep(0.2)
        self.active += 1

    async def __aexit__(self, *a):
        self.active -= 1


LIM_XRAY = Limiter("xray_par", 8)       # how many xray run at the same time
LIM_SPEED = Limiter("speed_par", 1)     # how many speed downloads run at the same time


async def test_config_ex(link, speed=True, job=False):      # patch_v5: only a few xray at the same time
    async with LIM_XRAY:
        res, why = await _test_config_ex(link, speed, job)
        if why == "core":                                    # xray did not start: wait a bit and try once more
            await asyncio.sleep(1.5)
            res, why = await _test_config_ex(link, speed, job)
        return res, why


FORCE_REAL = {"on": False}      # True while the panel's "real test" button job runs

WEB_RANK = "(CASE COALESCE(web_ok,-1) WHEN 1 THEN 0 ELSE 2 END)"   # really-opens-sites first, ping-only last

def _real_on_now():
    if FORCE_REAL["on"]:
        return True                                   # the panel's "real test" button always tests for real
    if get_set("real_check") == "0":
        return False
    return True


REAL_SITES = (  # (name, url, wanted http code or 0 = any 2xx, text that must be in the body, min body bytes)
    ("google",   "https://www.google.com/generate_204",   204, "", 0),
    ("youtube",  "https://www.youtube.com/generate_204",  204, "", 0),
    ("telegram", "https://telegram.org/",                 200, "telegram", 3000),
)


async def _real_open_check(proxy, tmp, job):
    """Ping alone proves nothing: many servers answer a tiny request but cannot carry real traffic (block pages,
    fake 200/302 answers, dead outbound). Here several REAL https sites are fetched through the config and the
    answer must be correct: right status code, right content, enough bytes. Returns (passed, names_ok)."""
    need = max(1, min(len(REAL_SITES), int(fnum("real_need", 2))))
    tmo = max(4, int(round(fnum("real_timeout", 6))))

    async def one(i, spec):
        name, url, want, marker, minb = spec
        bp = os.path.join(tmp, "rc%d.bin" % i)
        out = await curl(["-s", "-L", "--max-redirs", "3", "-o", bp, "-x", proxy, "--max-time", str(tmo), "-A", _GEM_UA,
                          "-w", "%{http_code} %{size_download}", url], tmo + 3, job)
        try:
            code, size = (int(x) for x in out.split()[:2])
        except (ValueError, TypeError):
            return None
        if (code != want) if want else not (200 <= code < 300):
            return None
        if size < minb:
            return None
        if marker:
            try:
                with open(bp, "r", encoding="utf-8", errors="ignore") as bf:
                    if marker not in bf.read(300000).lower():
                        return None
            except OSError:
                return None
        return name

    idx = list(enumerate(REAL_SITES))
    ok = [r for r in await asyncio.gather(*[one(i, s) for i, s in idx[:need]]) if r]      # first only `need` sites
    if len(ok) < need:                                                                    # the rest only when needed
        ok += [r for r in await asyncio.gather(*[one(i, s) for i, s in idx[need:]]) if r]
    return len(ok) >= need, ok


async def _test_config_ex(link, speed=True, job=False):
    # returns (result or None, why). why: ok / link / core / connect / xray_missing
    ob = to_outbound(link)
    if not ob:
        return None, "link"
    if not (shutil.which(XRAY) or os.path.isfile(XRAY)):
        return None, "xray_missing"
    ob = bind_direct(ob)
    port = await PORTS.get()
    tmp = tempfile.mkdtemp()
    proc = None
    try:
        cfg = {"log": {"loglevel": "error"},
               "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": False}}],
               "outbounds": [ob]}
        path = os.path.join(tmp, "c.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        proc = await asyncio.create_subprocess_exec(XRAY, "run", "-c", path, stdout=DEVNULL, stderr=PIPE, **_LOWPRI)
        if job:
            PROCS.add(proc)
        if not await wait_port(port, 25, proc):
            err = ""
            try:
                if proc.returncode is not None:
                    err = (await asyncio.wait_for(proc.stderr.read(600), 2)).decode("utf-8", "ignore").strip()
                    if not err:          # xray said nothing: ask it to validate this exact config
                        tp = await asyncio.create_subprocess_exec(XRAY, "run", "-test", "-c", path, stdout=PIPE, stderr=asyncio.subprocess.STDOUT)
                        out, _ = await asyncio.wait_for(tp.communicate(), 10)
                        err = out.decode("utf-8", "ignore").strip()
            except Exception as e:
                err = f"(could not read reason: {e!r})"
            k = err.find("Failed to start")
            if k > 0:
                err = err[k:]                      # drop the harmless deprecation warnings that come before the real error
            if "is prohibited unless the server address" in err:      # xray rejects this config for good (not a PC problem)
                log.info("config rejected by xray (vless without TLS to a public IP): %s", link[:60])
                return None, "link"
            log.warning("xray did not start (exit=%s) link=%s | reason: %s", proc.returncode, link[:70], " / ".join(err.split("\n"))[-500:])
            return None, "core"
        tdelay = fnum("test_delay", 0.0)
        if tdelay > 0 and job:
            await asyncio.sleep(min(3.0, tdelay * 0.25))
        else:
            await asyncio.sleep(0.15)
        proxy = f"socks5h://127.0.0.1:{port}"
        mode = test_mode()
        do_ping = mode != "speed" or not speed          # quick user-delivery tests (speed=False) always need a liveness check
        do_speed = speed and mode != "ping"
        max_p = max_allowed_ping()
        p_tmo = max(3, int(round(fnum("ping_timeout", 5))))
        best = None
        if do_ping:
            url = ping_url()
            want204 = url.endswith("generate_204")
            for _n in range(2):
                out = await curl(["-s", "-o", NULL_OUT, "-x", proxy, "--max-time", str(p_tmo), "-w", "%{http_code} %{time_total} %{time_starttransfer}", url], p_tmo + 2, job)
                try:
                    parts_p = out.split()
                    code_i = int(parts_p[0])
                    t_tot = float(parts_p[1]) * 1000.0
                    t_ttf = float(parts_p[2]) * 1000.0 if len(parts_p) > 2 else t_tot
                    if (code_i == 204) if want204 else (200 <= code_i < 400):
                        ms = t_ttf if (0 < t_ttf < t_tot) else t_tot
                        best = ms if best is None else min(best, ms)
                        if best <= max_p:
                            break
                except (ValueError, IndexError):
                    pass
            if best is None or best > max_p:
                return None, "connect"
        web = None
        if speed and _real_on_now():
            real_ok, real_names = await _real_open_check(proxy, tmp, job)
            web = 1 if real_ok else 0
            if not real_ok:
                log.info("PING-ONLY: answers ping but real sites do not open (%s) %s", ",".join(real_names) or "none", link[:60])
                if best is None:
                    return None, "noweb"
                return {"ping": round(best), "speed": 0.0, "web": 0}, "ok"      # stays alive (free list), but is handed out last
        sp = None
        if do_speed:
            surl, smax = speed_test_plan()
            async with LIM_SPEED:
                out = await curl(["-s", "-o", NULL_OUT, "-x", proxy, "--max-time", str(smax), "-w", "%{speed_download} %{time_starttransfer} %{http_code} %{size_download}", surl], smax + 3, job)
            parts = (out or "").split()
            try:
                sp = round(float(parts[0]) * 8 / 1e6, 2)
                if not (200 <= int(parts[2]) < 300) or int(float(parts[3])) < 16384:
                    sp = 0.0                                  # error page / empty answer is NOT a download
            except (ValueError, IndexError):
                sp = 0.0
            if best is None:                                # speed-only mode: the download itself proves the config works
                if sp <= 0:
                    return None, "connect"
                try:
                    best = float(parts[1]) * 1000
                except (ValueError, IndexError):
                    best = 0.0
                if best > max_p:
                    return None, "connect"
        return {"ping": round(best), "speed": sp, "web": web}, "ok"
    except Exception as e:
        log.warning("test error: %r", e)
        return None, "core"
    finally:
        if proc:
            PROCS.discard(proc)
            _kill(proc)
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)
        PORTS.put_nowait(port)


async def test_config(link, speed=True, job=False):
    res, why = await test_config_ex(link, speed, job)
    if why == "xray_missing":
        raise RuntimeError("xray not found - set XRAY_PATH in .env")
    return res


def fnum(k, d):
    try:
        return float(get_set(k))
    except Exception:
        return d


def tiers():
    return fnum("free_min", 0.1), fnum("free_max", 0.6), fnum("prem_min", 0.6), fnum("prem_ping", 600)


MODE_FA = {"both": "پینگ + سرعت", "ping": "فقط پینگ", "speed": "فقط سرعت"}


def test_mode():
    m = get_set("test_mode")
    return m if m in MODE_FA else "both"


def tier_ranges():
    """(free text, premium text) describing the rules of the CURRENT test mode."""
    fmin, fmax, pmin, pping = tiers()
    fping = fnum("free_ping", 0)
    un, mode = unit_name(), test_mode()
    pg = lambda v: "بدون محدودیت" if v <= 0 else f"≤ {v:g} ms"
    f_parts, p_parts = [], []
    if mode != "ping":
        f_parts.append(f"{u_show(fmin)} – {u_show(fmax)} {un}")
        p_parts.append(f"≥ {u_show(pmin)} {un}")
    if mode != "speed":
        f_parts.append("پینگ " + pg(fping))
        p_parts.append("پینگ " + pg(pping))
    return " و ".join(f_parts), " و ".join(p_parts)


def max_allowed_ping():
    fp = fnum("free_ping", 1500)
    pp = fnum("prem_ping", 600)
    if fp <= 0:
        fp = 1500.0
    return max(fp, pp if pp > 0 else 0.0)


def classify(res):
    """dead = no connection, ping > max_allowed_ping, or slower than free_min | premium | free | out."""
    if not res:
        return "dead"
    mode = test_mode()
    fmin, fmax, pmin, pping = tiers()
    fping = fnum("free_ping", 1500)
    max_p = max_allowed_ping()
    pg, sp = res["ping"], res.get("speed")
    if pg is not None and pg > max_p:
        return "dead"
    if res.get("web") == 0:          # answers ping but does not open real sites: keep it alive in the free list (never premium)
        return "free"
    use_sp, use_pg = mode != "ping", mode != "speed"
    if use_sp and (sp is None or sp < fmin):
        return "dead"
    if (not use_sp or sp >= pmin) and (not use_pg or pping <= 0 or pg <= pping):
        return "premium"
    if (not use_sp or sp <= fmax) and (not use_pg or fping <= 0 or pg <= fping):
        return "free"
    return "out"


def wipe_configs():
    """Delete every config (and who got which). Returns how many were deleted."""
    if JOB["busy"]:
        stop_job()
    with DBL:
        n = db.execute("SELECT COUNT(*) FROM configs").fetchone()[0]
        db.execute("DELETE FROM configs")
        db.execute("DELETE FROM given")
        db.execute("DELETE FROM npv_log")
        db.execute("DELETE FROM seen")
        db.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('src_cov','{}')")
        _SET_CACHE["src_cov"] = "{}"
        # NPV_RESET_ON_WIPE: panel counters / status card / run counters back to zero
        IMP.update(state="idle", msg="", done=0, total=0, files=0, msgs=0, links=0, new=0, revived=0, dup=0,
                   npv_files=0, npv_ok=0, npv_fail=0, npv_links=0, npv_missing=0, note="")
        for _k in NPV_RUN:
            NPV_RUN[_k] = 0
        _SCANNED.clear()
        db.execute("UPDATE sources SET last_id=0")          # channels are read again from scratch
        db.commit()
    log.info("WIPE: %d configs deleted", n)
    return n


def mark_dead(cid):
    """Configurable consecutive failure thresholds: fail_new for new configs, fail_ok for previously working configs."""
    r = q("SELECT status, fails, COALESCE(ever_ok, 0) ever_ok FROM configs WHERE id=?", (cid,), one=True)
    if not r:
        return
    f = (r["fails"] or 0) + 1
    healthy = r["status"] in ("free", "premium")
    worked_before = healthy or bool(r["ever_ok"]) or r["status"] == "out"
    limit = max(1, int(fnum("fail_ok", 2))) if worked_before else max(1, int(fnum("fail_new", 3)))
    if r["status"] == "dead" or f >= limit:
        st = "dead"
    elif healthy:
        st = r["status"]
    else:
        st = "new"
    q("UPDATE configs SET status=?, fails=?, last_test=? WHERE id=?", (st, f, int(time.time()), cid))


CURRENT_BATCH_ID = 0


def apply_result(cid, res):
    now = int(time.time())
    st = classify(res)
    if st == "dead":
        mark_dead(cid)
    elif st == "out":
        q("UPDATE configs SET status='out', fails=0, ever_ok=1, ping=?, speed=?, last_test=?, last_batch=?, web_ok=? WHERE id=?",
          (res["ping"], res["speed"], now, CURRENT_BATCH_ID, res.get("web"), cid))
    else:
        q("UPDATE configs SET status=?, fails=0, ever_ok=1, ping=?, speed=?, last_test=?, last_batch=?, web_ok=? WHERE id=?",
          (st, res["ping"], res["speed"], now, CURRENT_BATCH_ID, res.get("web"), cid))


def cap_premium():
    """At most `prem_cap` (default 40) premium configs, and they are the BEST ones (speed first, then ping).
    Candidates = current premium + free configs that qualify for premium (fails=0, speed/ping inside the premium rules).
    The top `prem_cap` become/stay premium, every other candidate goes to the free pool."""
    try:
        cap = max(0, int(fnum("prem_cap", 40)))
        fmin, fmax, pmin, pping = tiers()
        mode = test_mode()
        rows = list(q("SELECT id, status, COALESCE(fails,0) fails, COALESCE(speed,0) speed, COALESCE(ping,0) ping FROM configs "
                      "WHERE status IN ('premium','free') AND link!=''"))
        cand = []
        for r in rows:
            if r["status"] == "premium":
                cand.append(r)
                continue
            if r["fails"] > 0:
                continue
            if mode != "ping" and r["speed"] < pmin:
                continue
            if mode != "speed" and pping > 0 and not (0 < r["ping"] <= pping):
                continue
            cand.append(r)
        cand.sort(key=lambda r: (r["fails"] > 0, -r["speed"], r["ping"] if r["ping"] > 0 else 99999, r["id"]))
        keep = {r["id"] for r in cand[:cap]}
        up = [r["id"] for r in cand if r["id"] in keep and r["status"] != "premium"]
        down = [r["id"] for r in cand if r["id"] not in keep and r["status"] == "premium"]
        for ids, st in ((up, "premium"), (down, "free")):
            for k in range(0, len(ids), 500):
                part = ids[k:k + 500]
                q("UPDATE configs SET status=? WHERE id IN (%s)" % ",".join("?" * len(part)), (st, *part))
        try:        # FILL: free pool is big (>= prem_fill_free) but premium is not full -> the best WORKING free configs become premium
            thr = int(fnum("prem_fill_free", 100))
            if thr > 0:
                pc = q("SELECT COUNT(*) c FROM configs WHERE status='premium' AND link!=''", one=True)["c"]
                fc = q("SELECT COUNT(*) c FROM configs WHERE status='free' AND link!=''", one=True)["c"]
                if pc < cap and fc >= thr:
                    fill = [r["id"] for r in q(
                        "SELECT id FROM configs WHERE status='free' AND link!='' AND COALESCE(fails,0)=0 "
                        "ORDER BY (CASE WHEN web_ok=1 THEN 0 ELSE 1 END), COALESCE(speed,0) DESC, CASE WHEN COALESCE(ping,0)>0 THEN ping ELSE 99999 END, id LIMIT ?", (cap - pc,))]
                    for k in range(0, len(fill), 500):
                        part = fill[k:k + 500]
                        q("UPDATE configs SET status='premium' WHERE id IN (%s)" % ",".join("?" * len(part)), tuple(part))
                    if fill:
                        log.info("PREMIUM FILL: free=%d (>= %d) and premium=%d (< %d) -> %d best working free configs promoted to premium",
                                 fc, thr, pc, cap, len(fill))
        except Exception:
            log.exception("premium fill")
        if up or down:
            log.info("PREMIUM CAP (%d): %d promoted to premium, %d moved to free", cap, len(up), len(down))
        return len(down)
    except Exception:
        log.exception("cap_premium")
        return 0


_GEM_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
_GEM_BLOCK_URL = ("/faq", "unsupported", "/sorry", "support.google.com", "consent.google", "accounts.google.com/signin/v2/identifier?")
_GEM_BLOCK_BODY = ("isn't currently supported", "not currently supported", "not available in your country",
                   "isn't available in your", "not available in your region", "unusual traffic",
                   "gemini.google.com/faq", "g.co/gemini/availability", "/sorry/index",
                   "location is not supported", "not supported for the api use")


async def _gem_get(proxy, url, tmo, job, body_path=None):
    # one GET through the test proxy; returns None on timeout / connection failure
    if body_path and os.path.isfile(body_path):
        try:
            os.remove(body_path)
        except OSError:
            pass
    args = ["-s", "-L", "--max-redirs", "3", "-o", (body_path or NULL_OUT), "-x", proxy,
            "--max-time", str(tmo), "-A", _GEM_UA, "-H", "Accept-Language: en-US,en;q=0.9",
            "-w", "%{http_code} %{time_total} %{time_starttransfer} %{url_effective}", url]
    out = await curl(args, tmo + 3, job)
    try:
        parts = out.split(None, 3)
        code = int(parts[0])
        t_tot = float(parts[1]) * 1000.0
        t_ttf = float(parts[2]) * 1000.0
        eff = (parts[3] if len(parts) > 3 else "").lower()
    except (ValueError, IndexError):
        return None
    if code == 0:
        return None
    body = ""
    if body_path and os.path.isfile(body_path):
        with open(body_path, "r", encoding="utf-8", errors="ignore") as bf:
            body = bf.read(250000)
    n = len(body)
    # Google uses the curly apostrophe -> normalise, otherwise the geo-block page is NOT detected
    body = body.replace("\u2019", "'").replace("\u2018", "'").lower()
    return {"code": code, "ms": (t_ttf if 0 < t_ttf < t_tot else t_tot), "eff": eff, "body": body, "len": n}


async def _gem_exit_ip(proxy, tmo, job):
    for u in ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://ifconfig.me/ip"):
        out = (await curl(["-s", "-x", proxy, "--max-time", str(tmo), u], tmo + 3, job)).strip()
        if out and len(out) <= 45 and re.fullmatch(r"[0-9a-fA-F:.]+", out):
            return out
    return None


async def _gem_countries(proxy, tmo, job):
    # ask several geo-IP services; a rate-limited / empty answer is NOT accepted as "ok"
    found = []
    for u in ("https://ipinfo.io/country", "https://ifconfig.co/country-iso", "https://ipapi.co/country/", "https://api.country.is/"):
        out = (await curl(["-s", "-x", proxy, "--max-time", str(tmo), u], tmo + 3, job)).strip()
        m = re.search(r'"country"\s*:\s*"([A-Za-z]{2})"', out) or re.fullmatch(r"([A-Za-z]{2})", out)
        if m:
            found.append(m.group(1).upper())
        if len(found) >= 2:
            break
    return found


async def _test_gemini_ex(link, job=False, rounds=None):
    # STRICT Gemini test. All of these must pass, in several rounds inside the same xray session:
    #  - exit IP answers and stays the SAME in every round (rotating exits are rejected)
    #  - exit country is known (geo-IP services), not in the bad list (and in the allow list if one is set)
    #  - gemini.google.com/app: HTTP 200 + real app markers, no 403/404/451, no geo-block text, fast enough
    #  - Google API backend does not answer "location is not supported"
    #  - accounts.google.com answers normally (sign-in works)
    # return: ({"ping": ms}, "ok") | (None, "connect") = real block / unstable | (None, "core") = unknown, never "ok"
    ob = to_outbound(link)
    if not ob:
        return None, "link"
    if not (shutil.which(XRAY) or os.path.isfile(XRAY)):
        return None, "xray_missing"
    ob = bind_direct(ob)
    port = await PORTS.get()
    tmp = tempfile.mkdtemp()
    proc = None
    try:
        cfg = {"log": {"loglevel": "error"},
               "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": False}}],
               "outbounds": [ob]}
        path = os.path.join(tmp, "c.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        proc = await asyncio.create_subprocess_exec(XRAY, "run", "-c", path, stdout=DEVNULL, stderr=DEVNULL, **_LOWPRI)
        if job:
            PROCS.add(proc)
        if not await wait_port(port, 20, proc):
            return None, "core"
        await asyncio.sleep(0.15)
        proxy = f"socks5h://127.0.0.1:{port}"
        max_p = max(max_allowed_ping(), fnum("gemini_max_ms", 4000.0))
        p_tmo = max(8, int(round(fnum("gemini_timeout", 10.0))))
        n_rounds = max(1, min(6, int(rounds if rounds else fnum("gemini_rounds", 3))))
        gap = max(0.0, min(30.0, fnum("gemini_gap", 3.0)))
        bad_cc = {c.strip().upper() for c in (get_set("gemini_bad_cc") or "IR,CN,HK,MO,RU,KP,SY,CU,BY").split(",") if c.strip()}
        ok_cc = {c.strip().upper() for c in (get_set("gemini_ok_cc") or "").split(",") if c.strip()}
        f_app = os.path.join(tmp, "gem_app.html")
        f_api = os.path.join(tmp, "gem_api.json")
        f_acc = os.path.join(tmp, "gem_acc.html")
        first_ip = None
        pings = []
        for n in range(n_rounds):
            if n:
                await asyncio.sleep(gap)
            ip = await _gem_exit_ip(proxy, p_tmo, job)
            if not ip:
                return None, "core"
            if first_ip is None:
                first_ip = ip
                ccs = await _gem_countries(proxy, p_tmo, job)
                if not ccs:
                    log.info("GEMINI TEST reject (exit country unknown)")
                    return None, "core"
                if any(c in bad_cc for c in ccs) or (ok_cc and not all(c in ok_cc for c in ccs)):
                    log.info("GEMINI TEST reject (exit country %s)", ",".join(ccs))
                    return None, "connect"
            elif ip != first_ip:
                log.info("GEMINI TEST reject (exit IP changes: %s -> %s)", first_ip, ip)
                return None, "connect"
            # 1) the Gemini web app
            r = None
            for _a in range(2):
                r = await _gem_get(proxy, "https://gemini.google.com/app?hl=en", p_tmo, job, f_app)
                if r:
                    break
            if not r:
                return None, "core"
            blocked_url = any(b in r["eff"] for b in _GEM_BLOCK_URL)
            blocked_body = any(b in r["body"] for b in _GEM_BLOCK_BODY)
            if r["code"] in (403, 404, 451) or blocked_url or blocked_body:
                log.info("GEMINI TEST reject (blocked: code=%s eff_url=%s)", r["code"], r["eff"][:80])
                return None, "connect"
            has_app = (("wiz_global_data" in r["body"] or "bardchatui" in r["body"]) and r["len"] > 1500)
            if r["code"] != 200 or not has_app:
                log.info("GEMINI TEST reject (code=%s len=%d no app markers)", r["code"], r["len"])
                return None, "core"
            if r["ms"] > max_p:
                log.info("GEMINI TEST reject (too slow %d ms)", r["ms"])
                return None, "connect"
            pings.append(r["ms"])
            # 1b) real download: the whole file must arrive in time (small size = easy and quick, e.g. 0.05 - 0.1 MB)
            if get_set("gemini_dl") != "0":
                dmb = min(max(fnum("gemini_dl_mb", 0.1), 0.01), 50.0)
                dtmo = max(5, int(fnum("gemini_dl_timeout", 15.0)))
                durl = get_set("speed_url").strip()
                if durl.startswith("http"):
                    want = 1
                else:
                    durl = "https://speed.cloudflare.com/__down?bytes=%d" % int(dmb * 1000000)
                    want = int(dmb * 1000000 * 0.95)
                async with LIM_SPEED:
                    dout = await curl(["-s", "-L", "-o", NULL_OUT, "-x", proxy, "--max-time", str(dtmo),
                                       "-w", "%{http_code} %{size_download} %{speed_download}", durl], dtmo + 3, job)
                try:
                    dp = dout.split()
                    d_code, d_size = int(dp[0]), float(dp[1])
                except (ValueError, IndexError):
                    d_code, d_size = 0, 0.0
                if d_code != 200 or d_size < want:
                    log.info("GEMINI TEST reject (download %.0f of %d bytes, code=%s)", d_size, want, d_code)
                    return None, "connect"
            # 2) Google API backend (clear "location is not supported" message in blocked regions)
            a = await _gem_get(proxy, "https://generativelanguage.googleapis.com/v1beta/models?key=gemini-check", p_tmo, job, f_api)
            if not a:
                return None, "core"
            if a["code"] == 451 or any(b in a["body"] for b in _GEM_BLOCK_BODY):
                log.info("GEMINI TEST reject (api: code=%s)", a["code"])
                return None, "connect"
            # 3) Google sign-in
            g = await _gem_get(proxy, "https://accounts.google.com/", p_tmo, job, f_acc)
            if not g or g["code"] != 200 or "/sorry" in g["eff"] or "unusual traffic" in g["body"]:
                log.info("GEMINI TEST reject (accounts.google.com: %s)", (g or {}).get("code"))
                return None, "core"
        return {"ping": round(min(pings))}, "ok"
    except Exception as e:
        log.debug("gemini test error: %r", e)
        return None, "core"
    finally:
        if proc:
            PROCS.discard(proc)
            _kill(proc)
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)
        PORTS.put_nowait(port)


async def test_gemini_ex(link, job=False):
    async with LIM_XRAY:
        res, why = await _test_gemini_ex(link, job)
        if why == "core":
            await asyncio.sleep(1.0)
            res, why = await _test_gemini_ex(link, job)
        return res, why


def apply_gemini_result(cid, res):
    """Update ONLY Gemini columns (`gemini_status`, `gemini_fails`, `gemini_ping`, `gemini_last_test`).
    NEVER touches the main `status` or `fails`!
    If a config fails 2 times in the Gemini test (`gemini_fails >= 2`), `gemini_status` becomes `'dead'`
    and it is permanently excluded from future Gemini tests."""
    now = int(time.time())
    r = q("SELECT COALESCE(gemini_fails, 0) gf, COALESCE(gemini_status, 'none') gs FROM configs WHERE id=?", (cid,), one=True)
    if not r:
        return "dead"
    if r["gs"] == "dead" or r["gf"] >= 2:
        return "dead"
    if res and res.get("ping") is not None:
        q("UPDATE configs SET gemini_status='ok', gemini_ping=?, gemini_last_test=? WHERE id=?",
          (res["ping"], now, cid))
        return "ok"
    gf = (r["gf"] or 0) + 1
    if gf >= 2:
        q("UPDATE configs SET gemini_status='dead', gemini_fails=?, gemini_last_test=? WHERE id=?",
          (gf, now, cid))
        return "dead_perm"
    q("UPDATE configs SET gemini_status='none', gemini_fails=?, gemini_last_test=? WHERE id=?",
      (gf, now, cid))
    return "fail_once"


def reset_gemini_dead():
    """Optional helper for admin panel to reset Gemini dead configs if ever requested."""
    with DBL:
        cur = db.execute("UPDATE configs SET gemini_status='none', gemini_fails=0 WHERE gemini_status='dead' OR COALESCE(gemini_fails,0)>0")
        db.commit()
        n = cur.rowcount
    invalidate_cfg_cache()
    return n


# ───────────────────────── Collectors ─────────────────────────
SESSION: aiohttp.ClientSession = None
DIRECT: aiohttp.ClientSession = None
HDR = {"User-Agent": "Mozilla/5.0"}


def parse_channel_html(h):
    msgs = []
    for blk in h.split("tgme_widget_message_wrap")[1:]:
        m = re.search(r'data-post="[^/"]+/(\d+)"', blk)
        t = re.search(r'datetime="([^"]+)"', blk)
        if not m:
            continue
        parts = re.findall(r'js-message_text[^>]*>(.*?)</div>', blk, re.S)
        joined = re.sub(r'<a\s[^>]*?href="([^"]+)"[^>]*>', r" \1 ", " ".join(parts))
        text = re.sub(r"<[^>]+>", " ", re.sub(r"<br\s*/?>", "\n", joined))
        ts = datetime.fromisoformat(t.group(1)) if t else datetime.now(timezone.utc)
        msgs.append((int(m.group(1)), ts, text))
    return msgs


def srv_now():
    """Current UTC time corrected by the measured clock error of this PC (CS['skew'] = PC minus server, seconds).
    Used for the 'last N hours' window, so a wrong system clock cannot shift the window."""
    n = datetime.now(timezone.utc)
    sk = CS.get("skew")
    if isinstance(sk, (int, float)) and abs(sk) < 30 * 86400:
        return n - timedelta(seconds=sk)
    return n


def _skew(date_header):
    """Seconds between the server's clock (HTTP Date header) and this PC's clock; None if unknown."""
    if not date_header:
        return None
    try:
        from email.utils import parsedate_to_datetime
        return round((datetime.now(timezone.utc) - parsedate_to_datetime(date_header)).total_seconds())
    except Exception:
        return None


ENV_PROXY = os.getenv("PROXY", "").strip()
CS = {"sess": None, "name": "", "bad": True}      # session used ONLY for collecting (t.me / github) - always via your VPN/proxy


def _rdns(p):
    # socks5:// resolves DNS locally (poisoned for t.me in some networks); socks5h:// lets the proxy resolve it
    return p.replace("socks5://", "socks5h://", 1) if p.startswith("socks5://") else p


LOCAL_PORTS = (10808, 10809, 10810, 10811, 10814, 7890, 7891, 2080, 1080, 8080, 58097)


def system_proxies():
    """Proxy the VPN app (v2rayN/Nekoray/Clash...) set in Windows / the environment, e.g. http://127.0.0.1:10809."""
    out = []
    try:
        px = urllib.request.getproxies()
        for k in ("https", "http", "socks", "socks5", "all"):
            v = (px.get(k) or "").strip()
            if v and "://" not in v:
                v = "http://" + v
            if v and v not in out:
                out.append(v)
    except Exception:
        pass
    return out


def proxy_candidates(socks_first=True):
    """Where the computer's VPN listens: .env PROXY first, then the system proxy, then the usual local ports."""
    if tun_mode():        # Telegram goes ONLY through the bot's own xray tunnel - never the system VPN / local VPN ports
        return [tun_url()] if TUN["port"] and tun_alive() else []
    cands = []
    for p in (ENV_PROXY, PROXY, *system_proxies()):
        if p and p not in cands:
            cands.append(p)
    for port in LOCAL_PORTS:
        for sch in (("socks5h", "http") if socks_first else ("http", "socks5h")):
            u = f"{sch}://127.0.0.1:{port}"
            if u not in cands:
                cands.append(u)
    return cands


async def _pick_collect_once():
    cands = proxy_candidates()
    if not tun_mode():
        cands.append("")       # direct only as the very last resort (works when the VPN is a system-wide TUN)
    if ProxyConnector is None:
        log.error("aiohttp-socks is NOT installed in this venv -> run: pip install aiohttp-socks")

    async def probe(c):
        if c and ProxyConnector is None:
            return None
        sess = None
        try:
            conn = ProxyConnector.from_url(_rdns(c)) if c else None
            sess = aiohttp.ClientSession(connector=conn)
            async with sess.get("https://t.me/s/telegram", headers=HDR, timeout=aiohttp.ClientTimeout(total=10)) as r:
                body = await r.text()
                if r.status == 200 and "tgme_widget_message_wrap" in body:
                    return sess, _skew(r.headers.get("Date"))
        except asyncio.CancelledError:
            if sess:
                await sess.close()
            raise
        except Exception as e:
            log.debug("collect path %s failed: %r", c or "direct", e)
        if sess:
            await sess.close()
        return None

    tasks = [asyncio.ensure_future(probe(c)) for c in cands]
    win = None
    try:
        for c, t in zip(cands, tasks):
            res = await t
            if res:
                win = (c, res)
                break
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.sleep(0)
        for t in tasks:
            if t.done() and not t.cancelled() and t.exception() is None and t.result():
                if win is None or t.result()[0] is not win[1][0]:
                    await t.result()[0].close()
    if win:
        c, (sess, sk) = win
        old = CS["sess"]
        CS.update(sess=sess, name=c or "direct", bad=False)
        if sk is not None:
            CS["skew"] = sk
        if old and not old.closed:
            await old.close()
        log.info("COLLECT path OK: t.me reachable via %s", CS["name"])
        return True
    CS["bad"] = True
    if tun_mode():
        log.error("COLLECT path BAD: t.me is not reachable through the bot tunnel (config #%s). Press 'next config' in the panel", TUN["cid"])
    else:
        log.error("COLLECT path BAD: t.me is not reachable. Turn ON your VPN, and set PROXY=socks5://127.0.0.1:<port> in .env")
    return False


async def pick_collect_session():
    """Find a path to t.me for the collector. In tunnel mode, if the tunnel is already connected to Telegram, use it directly
    without kicking out the working tunnel config."""
    if await _pick_collect_once():
        return True
    if tun_mode() and TUN["port"] and tun_alive() and ProxyConnector is not None:
        if await _tg_ping(max(tun_tg_timeout(), 8.0)) is not None:
            try:
                old = CS["sess"]
                CS.update(sess=aiohttp.ClientSession(connector=ProxyConnector.from_url(_rdns(tun_url()))), name=tun_url(), bad=False)
                if old and not old.closed:
                    await old.close()
                log.info("COLLECT path bound to active bot tunnel %s (config #%s)", tun_url(), TUN["cid"])
                return True
            except Exception as e:
                log.debug("collect fallback bind failed: %r", e)
    return False


def _why(e):
    n, m = type(e).__name__, str(e)
    low = (n + " " + m).lower()
    if "proxy" in low and ("connect" in low or "refused" in low):
        return f"PROXY UNREACHABLE - your VPN/proxy app is OFF or the port is wrong [{n}: {m[:90]}]"
    if isinstance(e, asyncio.TimeoutError) or "timeout" in low or "timed out" in low:
        return f"TIMEOUT - no answer (internet down / VPN dead / blocked) [{n}]"
    if "name or service" in low or "getaddrinfo" in low or "nodename" in low or "11001" in low or "dns" in low:
        return f"DNS FAILURE - cannot resolve the name [{n}: {m[:80]}]"
    if "refused" in low or "10061" in low:
        return f"CONNECTION REFUSED - nothing is listening there (proxy/VPN off or wrong port) [{n}]"
    if "unreachable" in low or "no route" in low or "10051" in low or "10065" in low:
        return f"NO NETWORK ROUTE - the internet is DOWN [{n}: {m[:80]}]"
    if "ssl" in low or "certificate" in low:
        return f"TLS/SSL ERROR - connection blocked or intercepted [{n}: {m[:80]}]"
    if "proxy" in low or "socks" in low:
        return f"PROXY ERROR [{n}: {m[:100]}]"
    return f"{n}: {m[:120]}"


async def _probe(sess, url, name):
    t0 = time.time()
    try:
        async with sess.get(url, headers=HDR, timeout=aiohttp.ClientTimeout(total=8)) as r:
            await r.read()
            return True, f"{name}=OK({r.status}, {time.time() - t0:.1f}s)"
    except Exception as e:
        return False, f"{name}=FAIL[{_why(e)}]"


async def net_diag():
    now = time.time()
    if now - CS.get("diag_t", 0) < 20:
        return
    CS["diag_t"] = now
    sess = CS["sess"] or SESSION
    via = CS["name"] or "default"

    async def direct():
        ok = await internet_ok()          # through the real network card - NOT the system route (VPN)
        return ok, f"internet(real card, no VPN)={'OK' if ok else 'FAIL'}"
    jobs = [direct()]
    if sess:
        jobs += [_probe(sess, "https://t.me", f"t.me via {via}"),
                 _probe(sess, "https://api.telegram.org", f"api.telegram.org via {via}")]
    res = await asyncio.gather(*jobs)
    parts = [t for _, t in res]
    ok_direct = res[0][0]
    ok_tme = res[1][0] if sess else False
    if not ok_direct and not ok_tme:
        verdict = "=> INTERNET IS DOWN (or VPN is off and nothing works)"
    elif ok_direct and not ok_tme:
        verdict = "=> internet is OK but Telegram is NOT reachable: your VPN/proxy is not working for t.me"
    elif ok_tme and not ok_direct:
        verdict = "=> OK (works only through your VPN/proxy)"
    else:
        verdict = "=> internet OK and Telegram reachable"
    log.info("NET CHECK: %s  %s", " | ".join(parts), verdict)


def describe_page(h):
    last = CS.get("last") or {}
    if not h:
        return f"EMPTY RESPONSE (HTTP {last.get('status')}) - see the GET line above for the reason"

    def meta(p):
        m = re.search(r'<meta property="og:%s" content="([^"]*)"' % p, h)
        return html.unescape(m.group(1)).strip() if m else ""
    tm = re.search(r"<title>(.*?)</title>", h, re.S)
    title = meta("title") or (html.unescape(tm.group(1)).strip() if tm else "")
    ex = re.search(r'tgme_page_extra">(.*?)</div>', h, re.S)
    extra = re.sub(r"<[^>]+>", "", ex.group(1)).strip() if ex else ""
    ab = re.search(r'tgme_action_button_new[^>]*>(.*?)</a>', h, re.S)
    button = re.sub(r"<[^>]+>", "", ab.group(1)).strip() if ab else ""
    if "tgme_widget_message_wrap" in h or "tgme_channel_info" in h:
        kind = "CHANNEL - public preview works, messages are readable"
        sub = re.search(r'counter_value">([^<]*)</span>\s*<span class="counter_type">subscribers', h)
        if sub:
            extra = sub.group(1) + " subscribers"
    elif "subscribers" in extra.lower():
        if "tgme_page_context_link" in h:
            kind = "CHANNEL - got the landing page although a 'Preview channel' link exists (unexpected, see debug html)"
        else:
            kind = "CHANNEL but its web preview is DISABLED (bot cannot read it)"
    elif "members" in extra.lower() or "join group" in button.lower():
        kind = "GROUP / SUPERGROUP (not readable through web preview)"
    elif "start bot" in button.lower():
        kind = "BOT (not a channel)"
    elif "send message" in button.lower() or "contact @" in title.lower():
        kind = "USER ACCOUNT, BOT, or the username does NOT EXIST (not a readable channel)"
    else:
        kind = "UNKNOWN page type"
    redir = f" | redirected to {last.get('final')}" if last.get("redirects") else ""
    return f"{kind} | title={title[:60]!r} | info={extra!r} | button={button!r} | preview_link={'tgme_page_context_link' in h}{redir}"


async def get_text(url, headers=None):
    t0 = time.time()
    via = CS["name"] or "default"
    lvl = logging.DEBUG if "?before=" in url else logging.INFO
    try:
        async with (CS["sess"] or SESSION).get(url, headers=headers or HDR, timeout=aiohttp.ClientTimeout(total=30)) as r:
            body = await r.text() if r.status == 200 else ""
            final = str(r.url)
            CS["last"] = {"status": r.status, "final": final, "redirects": len(r.history)}
            log.log(lvl, "GET %s -> HTTP %s%s | %d bytes | %.1fs | via %s", url, r.status,
                    f" | REDIRECTED to {final}" if final != url else "", len(body), time.time() - t0, via)
            if r.status != 200:
                CS["bad"] = True
                asyncio.ensure_future(net_diag())      # diagnosis runs in the background, the collect never waits for it
                return ""
            sk = _skew(r.headers.get("Date"))
            if sk is not None:
                CS["skew"] = sk
            _cst_add(len(body), time.time() - t0)
            return body
    except Exception as e:
        CS["last"] = {"status": None, "final": url, "redirects": 0}
        log.warning("GET %s FAILED after %.1fs via %s: %s", url, time.time() - t0, via, _why(e))
        CS["bad"] = True
        asyncio.ensure_future(net_diag())
        return ""


# ───────── Reading groups / preview-less channels with YOUR Telegram account (Telethon) ─────────
TG_API_ID = os.getenv("TG_API_ID", "").strip()
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
TG_SESSION = os.getenv("TG_SESSION", "user").strip() or "user"
TGU = {"client": None, "state": ""}


def user_enabled():
    return bool(TG_API_ID and TG_API_HASH and os.path.exists(TG_SESSION + ".session"))


async def user_client():
    c = TGU["client"]
    if c is not None and c.is_connected():
        return c
    try:
        from telethon import TelegramClient
    except ImportError:
        TGU["state"] = "telethon not installed"
        log.error("USER ACCOUNT: telethon is not installed -> run: pip install telethon python-socks[asyncio]")
        return None
    proxy = None
    px = PROXY or (CS["name"] if CS.get("name") and CS["name"] != "direct" else "")
    if tun_mode() and not px:
        TGU["state"] = "tunnel down"
        log.warning("USER ACCOUNT: the bot tunnel is not up -> NOT connecting (it would bypass the tunnel and use the system route / VPN)")
        return None
    if px:
        u = urlparse(px)
        proxy = ("http" if u.scheme.startswith("http") else "socks5", u.hostname, u.port)
    try:
        c = TelegramClient(TG_SESSION, int(TG_API_ID), TG_API_HASH, proxy=proxy,
                           flood_sleep_threshold=5, connection_retries=3, request_retries=3)
        await asyncio.wait_for(c.connect(), 25)
        if not await c.is_user_authorized():
            await c.disconnect()
            TGU["state"] = "not logged in"
            log.error("USER ACCOUNT: not logged in -> run once:  python login_tg.py")
            return None
    except Exception as e:
        TGU["state"] = f"error: {e!r}"[:120]
        log.error("USER ACCOUNT: cannot connect (%r) via %s", e, px or "direct")
        return None
    TGU.update(client=c, state="ready")
    log.info("USER ACCOUNT: connected via %s", px or "direct")
    return c


_CUR_SRC = contextvars.ContextVar("cur_src", default="")
CST = {"pages": 0, "bytes": 0, "net": 0.0, "ingest": 0.0, "src": {}}      # collect timing, shown as COLLECT TIMING in the log


def _cst_reset():
    CST.update(pages=0, bytes=0, net=0.0, ingest=0.0, src={})


def _cst_src():
    return CST["src"].setdefault(_CUR_SRC.get() or "?", {"pages": 0, "bytes": 0, "net": 0.0, "ingest": 0.0, "wall": 0.0})


def _cst_add(nbytes, secs):
    CST["pages"] += 1
    CST["bytes"] += nbytes
    CST["net"] += secs
    d = _cst_src()
    d["pages"] += 1
    d["bytes"] += nbytes
    d["net"] += secs


def _cst_ing(secs):
    CST["ingest"] += secs
    _cst_src()["ingest"] += secs


ENT = {}            # Telethon entity cache: ResolveUsername is flood-limited, resolve each channel only once
NPV_QUEUE = []      # (channel, cutoff) NPV scans, run in parallel AFTER all the text sources of a collect


async def get_ent(c, ch):
    e = ENT.get(ch)
    if e is None:
        e = await c.get_entity(ch)
        ENT[ch] = e
    return e


def _cov_load():
    try:
        return json.loads(get_set("src_cov") or "{}")
    except Exception:
        return {}


def _cov_ok(cov, url, hours):
    """True when this source was already read completely for a window at least as long as the one asked now."""
    c = cov.get(url)
    return bool(c) and float(c.get("h", 0)) >= float(hours)


def _cov_mark(cov, url, hours):
    c = cov.get(url) or {}
    cov[url] = {"h": max(float(c.get("h", 0)), float(hours)), "t": int(time.time())}


def _cov_save(cov):
    set_set("src_cov", json.dumps(cov))


SRC_STATS = []
LAST_TEST = {"text": ""}
KIND_FA = {"channel": "کانال", "group": "گروه", "private": "پی‌وی", "github": "گیت‌هاب", "channel/group": "کانال/گروه"}
_LAST = {}


LAST_REPORT = {"collect": None, "test": None}


def src_total(name, kind):
    key = ("gh:" if kind == "github" else "tg:") + str(name)
    r = q("SELECT COUNT(*) c, SUM(status IN ('free','premium')) a FROM configs WHERE source=? OR id IN (SELECT cid FROM seen WHERE src=?)", (key, key), one=True)
    return (r["c"] or 0, r["a"] or 0)


def src_log(name, kind, ok, msgs, links, new, note="", types=None, t0=None):
    try:
        tot, alive = src_total(name, kind)
    except Exception:
        tot = alive = 0
    win = walive = 0
    if t0:
        try:
            key = ("gh:" if kind == "github" else "tg:") + str(name)
            r = q("SELECT COUNT(*) c, SUM(c2.status IN ('free','premium')) a FROM seen s JOIN configs c2 ON c2.id=s.cid WHERE s.src=? AND s.t>=?", (key, t0), one=True)
            win, walive = r["c"] or 0, r["a"] or 0
        except Exception:
            pass
    dup = max(0, int(links or 0) - int(new or 0))
    SRC_STATS.append({"name": name, "kind": kind, "ok": ok, "msgs": msgs, "links": links, "new": new, "dup": dup, "note": note,
                      "total": tot, "alive": alive, "types": types or {}, "win": win, "win_alive": walive})
    try:
        q("UPDATE sources SET links_cnt=?, new_cnt=?, dup_cnt=? WHERE url=?", (int(links or 0), int(new or 0), dup, str(name)))
    except Exception:
        pass
    try:
        q("INSERT INTO scan_log(t,src,kind,ok,msgs,links,new,types,win,win_alive,window_h) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
          (int(time.time()), str(name), kind, int(bool(ok)), msgs, links, new, json.dumps(types or {}), win, walive, window_hours()))
        q("DELETE FROM scan_log WHERE id < (SELECT MAX(id) FROM scan_log) - 5000")
    except Exception:
        log.exception("scan_log")
    log.info("SRC %s | type=%s | connected=%s | msgs=%d links=%d taken(new)=%d | in-db=%d alive=%d | window=%d alive=%d | %s %s",
             name, kind, "yes" if ok else "NO", msgs, links, new, tot, alive, win, walive, types or {}, note)


def _types_line(x):
    ty = x.get("types") or {}
    s = " · ".join(f"{k} {v}" for k, v in sorted(ty.items(), key=lambda kv: -kv[1]))
    w = f"\n    🕒 پنجره: {x.get('win', 0)} کانفیگ (زنده {x.get('win_alive', 0)})" if x.get("ok") else ""
    return (f"\n    🧩 {s}" if s else "") + w


def _tg_kind(ent):
    try:
        from telethon.tl.types import User, Chat
        if isinstance(ent, User):
            return "private"
        if isinstance(ent, Chat) or getattr(ent, "megagroup", False):
            return "group"
    except Exception:
        pass
    return "channel"


async def notify_admin(text, key="x", every=0):
    if every and time.time() - _LAST.get(key, 0) < every:
        return
    _LAST[key] = time.time()
    if bot is None:
        return
    chunk = ""
    for line in text.split("\n"):
        if len(chunk) + len(line) > 3500:
            for _a in ADMIN_IDS:
                try:
                    await bot.send_message(_a, chunk)
                except Exception as e:
                    log.warning("notify admin %s failed: %r", _a, e)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        for _a in ADMIN_IDS:
            try:
                await bot.send_message(_a, chunk)
            except Exception as e:
                log.warning("notify admin %s failed: %r", _a, e)


def collect_text():
    st = list(SRC_STATS)
    okn = sum(1 for x in st if x["ok"])
    seen, new = JOB["c_seen"], JOB["c_new"]
    kinds = {}
    for x in st:
        kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
    lines = ["📡 <b>گزارش جمع‌آوری</b>", "━━━━━━━━━━━━━━",
             f"✅ وصل شد: <b>{okn}</b>   ❌ وصل نشد: <b>{len(st) - okn}</b>",
             "🗂 " + " · ".join(f"{KIND_FA.get(k, k)}: <b>{n}</b>" for k, n in kinds.items()),
             f"🔗 لینک دیده‌شده: <b>{seen}</b>   🆕 جدید: <b>{new}</b>   ♻️ تکراری: <b>{max(seen - new, 0)}</b>",
             npv_text(),
             "━━━━━━━━━━━━━━"]
    for x in st:
        nm = html.escape(str(x["name"]))
        kd = KIND_FA.get(x["kind"], x["kind"])
        if x["ok"]:
            lines.append(f"✅ <code>{nm}</code> · {kd}\n    {x['msgs']} پیام · {x['links']} لینک · 🆕 برداشته: <b>{x['new']}</b> · 📦 کل: {x.get('total', 0)} (زنده {x.get('alive', 0)})" + _types_line(x))
        else:
            lines.append(f"❌ <code>{nm}</code> · {kd} · <b>وصل نشد</b> {html.escape(x['note'])}")
    return "\n".join(lines)


async def collect_report():
    if not SRC_STATS:
        return
    text = collect_text()
    LAST_REPORT["collect"] = {"t": time.strftime("%H:%M:%S"), "ok": sum(1 for x in SRC_STATS if x["ok"]),
                              "bad": sum(1 for x in SRC_STATS if not x["ok"]), "seen": JOB["c_seen"], "new": JOB["c_new"]}
    log.info("COLLECT REPORT\n%s", re.sub(r"<[^>]+>", "", text))
    await notify_admin(text, "collect", 0 if JOB["kind"] == "collect" else 3600)


def _avg(lst, i):
    v = [x[i] for x in lst if x[i] is not None]
    return sum(v) / len(v) if v else 0


async def test_report(R, secs):
    fmin, fmax, pmin, pping = tiers()
    un = unit_name()
    t = get_set("target")
    tname = TARGETS[t][0] if t in TARGETS else "Custom"
    surl, _ = speed_test_plan()
    size = "custom file" if get_set("speed_url").strip().startswith("http") else f"{get_set('speed_mb')} MB"
    ftxt, ptxt = tier_ranges()
    tiers_ = [("slow", "🐌", "کمتر از معمولی", f"&lt; {u_show(fmin)} {un}", R["slow_l"], R["slow"]),
              ("free", "🟢", "معمولی (رایگان)", ftxt, R["free"], len(R["free"])),
              ("premium", "💎", "پریمیوم", ptxt, R["premium"], len(R["premium"])),
              ("out", "⚪️", "خارج از بازه‌ها", "کنار گذاشته شد، حذف نشد", R["out_l"], R["out"])]
    lines = [f"📋 <b>گزارش تست</b>  ({int(secs)}s)", "━━━━━━━━━━━━━━",
             f"🎯 هدف: <b>{tname}</b>   📏 دانلود: <b>{size}</b>   🧪 <b>{MODE_FA[test_mode()]}</b>",
             f"🔢 تست‌شده: <b>{R['n']}</b>",
             f"❌ <b>وصل نشد: {R['connect']}</b>"]
    if R.get("error"):
        lines.append(f"⚠️ خطای اجرا (حذف نشدن): <b>{R['error']}</b>")
    rows = [{"key": "connect", "label": "وصل نشد", "n": R["connect"], "ping": None, "speed": None, "note": ""}]
    for key, em, label, rng, lst, n in tiers_:
        ping = round(_avg(lst, 0))
        spd = u_show(_avg(lst, 1)) if any(x[1] is not None for x in lst) else None
        lines.append(f"\n{em} <b>{label}</b> ({rng}): <b>{n}</b> تا")
        if lst:
            bits = []
            if test_mode() != "speed":
                bits.append(f"📶 پینگ میانگین: <b>{ping} ms</b>")
            if spd is not None:
                bits.append(f"🚀 سرعت میانگین: <b>{spd} {un}</b>")
            lines.append("    " + "   ".join(bits))
        rows.append({"key": key, "label": label, "n": n, "ping": ping if (lst and test_mode() != "speed") else None, "speed": spd if lst else None,
                     "note": re.sub(r"&lt;", "<", rng)})
    if R.get("web_ok") or R.get("web_ping"):
        lines.append(f"\n🌐 <b>تست واقعی (باز شدن سایت)</b>: ✅ <b>{R['web_ok']}</b> واقعاً کار می‌کنند · ⚠️ <b>{R['web_ping']}</b> فقط پینگ")
    text = "\n".join(lines)
    LAST_REPORT["test"] = {"when": time.strftime("%H:%M:%S"), "secs": int(secs), "target": tname, "size": size, "unit": un,
                           "n": R["n"], "error": R.get("error", 0), "rows": rows}
    log.info("TEST REPORT\n%s", re.sub(r"<[^>]+>", "", text).replace("&lt;", "<"))
    LAST_TEST["text"] = re.sub(r"<[^>]+>", "", text).replace("&lt;", "<")
    await notify_admin(text, "test", 0 if JOB["kind"] != "cycle" else 3600)


async def poll_user(src, cutoff, deep):
    """Read the last messages of a channel OR GROUP with the user's own account. True = worked."""
    ch, last = src["url"], src["last_id"]
    c = await user_client()
    if c is None:
        return False
    total = n_msgs = n_links = 0
    max_id = last
    skind = "channel"
    try:
        ent = await get_ent(c, ch)
        skind = _tg_kind(ent)
        kw = {} if deep else {"min_id": last}
        async for m in c.iter_messages(ent, **kw):          # newest first
            if JOB["stop"]:
                break
            ts = m.date if m.date.tzinfo else m.date.replace(tzinfo=timezone.utc)
            if ts < cutoff:
                break
            n_msgs += 1
            max_id = max(max_id, m.id)
            links = extract_links(m.raw_text or "")
            n_links += len(links)
            total += ingest(links, f"tg:{ch}")
            if False and m.file and NPV_RE.search(m.file.name or "") and (m.file.size or 0) < 30_000_000:
                await npv_from_tg(c, m, ch)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.error("USER ACCOUNT: reading %s failed: %r", ch, e)
        src_log(ch, skind, False, n_msgs, n_links, total, f"(account: {type(e).__name__})")
        return False
    q("UPDATE sources SET last_id=? WHERE id=?", (max_id, src["id"]))
    log.info("USER ACCOUNT %s: msgs=%d links=%d new=%d", ch, n_msgs, n_links, total)
    src_log(ch, skind, True, n_msgs, n_links, total)
    return True


async def poll_channel(src, hours=None, force=False):
    ch, last = src["url"], src["last_id"]
    total, max_id = 0, last
    n_msgs = n_win = n_links = 0
    n_npv_seen = 0
    newest = None
    types, t0 = {}, int(time.time())
    cutoff = srv_now() - timedelta(hours=hours or window_hours())
    deep = force or last == 0
    before = None
    for _ in range(300):
        h = await get_text(f"https://t.me/s/{ch}" + (f"?before={before}" if before else ""))
        if before is None:
            log.info("PAGE %s (asked https://t.me/s/%s): %s", ch, ch, describe_page(h))
        n_npv_seen += len(re.findall(r'document_title[^>]*>[^<]*\.npv\w*\s*<', h, re.I))
        msgs = parse_channel_html(h)
        if not msgs:
            if before is None and user_enabled():
                log.info("channel %s has no web preview (group / disabled) -> reading it with your Telegram account", ch)
                if await poll_user(src, cutoff, deep):
                    return
            src_log(ch, "channel/group", False, 0, 0, 0, "(no web preview / unreachable)")
            tm = re.search(r"<title>(.*?)</title>", h, re.S)
            log.warning("channel %s: NO messages parsed | title=%r | preview_link=%s | html_len=%d",
                        ch, (tm.group(1).strip()[:80] if tm else None), "tgme_page_context_link" in h, len(h))
            try:
                with open(f"debug_{ch}.html", "w", encoding="utf-8") as f:
                    f.write(h)
            except Exception:
                pass
            break
        msgs = [(i, (t if t.tzinfo else t.replace(tzinfo=timezone.utc)), x) for i, t, x in msgs]
        oldest = min(m[0] for m in msgs)
        for mid, ts, text in msgs:
            n_msgs += 1
            newest = ts if newest is None or ts > newest else newest
            max_id = max(max_id, mid)
            if ts >= cutoff and (deep or mid > last):
                n_win += 1
                links = extract_links(text)
                n_links += len(links)
                for _l in links:
                    _t = _l.split("://", 1)[0].lower()
                    types[_t] = types.get(_t, 0) + 1
                total += ingest(links, f"tg:{ch}")
        if (not deep and oldest <= last) or min(m[1] for m in msgs) < cutoff or oldest <= 1 or JOB["stop"]:
            break
        before = oldest
        await asyncio.sleep(0.2)
    q("UPDATE sources SET last_id=? WHERE id=?", (max_id, src["id"]))
    if False:      # downloading .npv files through the Telegram account (off by default)
        if user_enabled():
            if JOB["phase"] == "collect":
                NPV_QUEUE.append((ch, cutoff))          # scanned after all the text sources, in parallel
            else:
                await poll_npv_user(ch, cutoff)
        elif n_npv_seen:
            NPV_RUN["seen"] += n_npv_seen
            log.warning("NPV: channel %s has %d .npv file(s) but the public preview cannot download files -> run  python login_tg.py  "
                        "(your Telegram account) and restart; then they are downloaded and converted automatically", ch, n_npv_seen)
    if n_msgs:
        src_log(ch, "channel", True, n_win, n_links, total, f"(window {n_win}/{n_msgs} msgs)", types, t0)
    log.info("channel %s: msgs=%d in_window=%d links=%d new=%d | newest_msg=%s cutoff=%s",
             ch, n_msgs, n_win, n_links, total, newest, cutoff)


def to_raw(url):
    return url.replace("github.com", "raw.githubusercontent.com").replace("/blob/", "/") if "/blob/" in url else url


async def fetch_github(url):
    texts = []
    gh = {"Authorization": f"Bearer {GITHUB_TOKEN}"} if GITHUB_TOKEN else {}
    if "raw.githubusercontent.com" in url or "/blob/" in url:
        texts.append(await get_text(to_raw(url), {**HDR, **gh}))
    else:
        m = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", url)
        if not m:
            return texts
        o, r = m.group(1), m.group(2).removesuffix(".git")
        tree = await get_text(f"https://api.github.com/repos/{o}/{r}/git/trees/HEAD?recursive=1", {**HDR, **gh})
        try:
            files = [f for f in json.loads(tree).get("tree", []) if f["type"] == "blob" and f.get("size", 0) < 3_000_000
                     and re.search(r"\.(txt|json|ya?ml|conf|md|sub)$|/[^./]+$|^[^./]+$", f["path"])][:40]
        except Exception:
            files = []
        for f in files:
            texts.append(await get_text(f"https://raw.githubusercontent.com/{o}/{r}/HEAD/{f['path']}", {**HDR, **gh}))
    return texts


NPV_INDEX_URL = "https://raw.githubusercontent.com/TheLouisMahdi/npvt-terminal-converter/main/Index.html"


async def ensure_npv_converter():
    """Download the open-source converter page + install jsdom once, so .npvt files can be converted headless."""
    here = os.path.dirname(os.path.abspath(__file__))
    idx = os.path.join(here, "npvt-converter", "Index.html")
    try:
        if not os.path.isfile(os.path.join(here, "npv_bridge.cjs")):
            log.warning("NPV: npv_bridge.cjs missing - run patch_v3.sh again")
            return
        if not os.path.isfile(idx) or os.path.getsize(idx) < 100000:
            h = await get_text(NPV_INDEX_URL, HDR)
            if h and len(h) > 100000 and "<html" in h[:2000].lower():
                os.makedirs(os.path.dirname(idx), exist_ok=True)
                with open(idx, "w", encoding="utf-8") as f:
                    f.write(h)
                log.info("NPV: converter downloaded (%d KB)", len(h) // 1024)
            else:
                log.warning("NPV: could not download the converter from GitHub (turn on VPN / retry later)")
        if not shutil.which("node"):
            log.warning("NPV: Node.js is not installed - install it from nodejs.org, then restart the bot")
            return
        if not os.path.isdir(os.path.join(here, "node_modules", "jsdom")):
            log.info("NPV: installing jsdom (one time, ~1 min)...")
            p = await asyncio.create_subprocess_shell("npm install jsdom@24 --no-audit --no-fund", cwd=here, stdout=PIPE, stderr=PIPE)
            out, err = await asyncio.wait_for(p.communicate(), 300)
            log.info("NPV: npm finished (code %s) %s", p.returncode, (err or b"").decode("utf-8", "ignore")[-200:])
        ready = os.path.isfile(idx) and os.path.isdir(os.path.join(here, "node_modules", "jsdom"))
        (log.info if ready else log.warning)("NPV converter: %s | Telegram account for downloading files: %s",
                                             "READY" if ready else "NOT READY (see warnings above)", "ON" if user_enabled() else "OFF - run python login_tg.py")
    except Exception as e:
        log.warning("NPV setup failed: %r", e)


def npv_bridge(path):
    # runs the open-source converter (TheLouisMahdi/npvt-terminal-converter Index.html) headless through node + jsdom
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    js = os.path.join(here, "npv_bridge.cjs")
    idx = os.path.join(here, "npvt-converter", "Index.html")
    node = shutil.which("node")
    if not (node and os.path.isfile(js) and os.path.isfile(idx)):
        log.warning("NPV: converter bridge not installed (need node + npv_bridge.cjs + npvt-converter/Index.html)")
        return []
    try:
        r = subprocess.run([node, js, path], capture_output=True, text=True, timeout=90, cwd=here, encoding="utf-8", errors="ignore")
    except Exception as e:
        log.warning("NPV bridge failed to run: %r", e)
        return []
    if r.stderr.strip():
        log.info("NPV bridge: %s", r.stderr.strip()[:400])
    return extract_links(r.stdout)


def convert_npv(path):
    raw = open(path, "rb").read()
    txt = raw.decode("utf-8", "ignore")
    head = txt.strip()[:6]
    links, how = extract_links(txt), "plain text"
    if not links:
        try:
            links, how = extract_links(b64d(txt)), "base64"
        except Exception:
            pass
    if not links:
        links, how = npv_bridge(path), "NPVT converter"
    cmd = os.getenv("NPV_CONVERTER_CMD")
    if not links and cmd:
        import subprocess
        out = subprocess.run(cmd.split() + [path], capture_output=True, text=True, timeout=120).stdout
        links, how = extract_links(out), "NPV_CONVERTER_CMD"
    if links:
        log.info("NPV %s: %d links via %s", os.path.basename(path), len(links), how)
    elif head.upper().startswith("NPVS"):
        log.warning("NPV %s: NPVS file is locked by its creator (passphrase needed) - cannot convert", os.path.basename(path))
    else:
        log.warning("NPV %s: no links found (format %r)", os.path.basename(path), head)
    return links



# ───────────────────────── NPV counters + Telegram export import ─────────────────────────
NPV_RE = re.compile(r"\.npv\w*$", re.I)
NPV_RUN = {"files": 0, "ok": 0, "fail": 0, "links": 0, "new": 0, "seen": 0}     # this collect run (shown in the terminal / panel)
IMP = {"state": "idle", "msg": "", "t0": 0, "done": 0, "total": 0, "files": 0, "msgs": 0, "links": 0, "new": 0, "revived": 0, "dup": 0,
       "npv_files": 0, "npv_ok": 0, "npv_fail": 0, "npv_links": 0, "npv_missing": 0, "test": False, "note": ""}


def npv_stats():
    r = q("SELECT COUNT(*) f, COALESCE(SUM(ok),0) ok, COALESCE(SUM(links),0) l, COALESCE(SUM(new),0) n FROM npv_log", one=True)
    d = q("SELECT COUNT(*) f, COALESCE(SUM(ok),0) ok FROM npv_log WHERE t>?", (int(time.time()) - 86400,), one=True)
    h = q("SELECT COUNT(*) f, COALESCE(SUM(ok),0) ok, COALESCE(SUM(links),0) l, COALESCE(SUM(new),0) n FROM npv_log WHERE t>?",
          (int(time.time()) - 3600,), one=True)
    return {"files": r["f"], "ok": r["ok"], "fail": r["f"] - r["ok"], "links": r["l"], "new": r["n"],
            "files_24h": d["f"], "ok_24h": d["ok"], "run": dict(NPV_RUN),
            "h1": {"files": h["f"], "ok": h["ok"], "fail": h["f"] - h["ok"], "links": h["l"], "new": h["n"]}}


def npv_recent(n=30):
    return [dict(x) for x in q("SELECT name,source,t,ok,links,new,note FROM npv_log ORDER BY id DESC LIMIT ?", (n,))]


def npv_text():
    st = npv_stats()
    return (f"📦 NPV: فایل جمع‌شده <b>{st['files']}</b> · تبدیل موفق <b>{st['ok']}</b> · ناموفق <b>{st['fail']}</b> · "
            f"لینک درآمده <b>{st['links']}</b> · جدید <b>{st['new']}</b>")


def npv_line(prefix="NPV"):
    st = npv_stats()
    r = st["run"]
    return (f"{prefix}: files collected={st['files']} (this run +{r['files']}) | converted OK={st['ok']} (this run +{r['ok']}) | "
            f"failed={st['fail']} (this run +{r['fail']}) | links={st['links']} | new configs from NPV={st['new']}"
            + (f" | seen in channels but NOT downloadable (no Telegram account): {r['seen']}" if r.get("seen") else ""))


def npv_process(path, source, key=None, force=False):
    """Convert ONE npv file, add its links to the DB, remember the result. Same file is never converted twice
    (a failed one is retried after 6 hours). Safe to call from any thread."""
    name = os.path.basename(path)
    if key is None:
        h = hashlib.sha1()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        key = "sha1:" + h.hexdigest()
    old = q("SELECT ok,t FROM npv_log WHERE key=?", (key,), one=True)
    if old and not force and old["ok"]:
        return {"skip": True, "ok": bool(old["ok"]), "links": 0, "new": 0}
    try:
        links = convert_npv(path)
    except Exception as e:
        log.warning("NPV %s: converter crashed: %r", name, e)
        links = []
    new = revived = 0
    if links:
        r = add_links(list(links), f"npv:{source}")
        new, revived = r["new"], r["revived"]
    ok = 1 if links else 0
    with DBL:
        db.execute("INSERT OR REPLACE INTO npv_log(key,name,source,t,ok,links,new,note) VALUES(?,?,?,?,?,?,?,?)",
                   (key, name, str(source)[:80], int(time.time()), ok, len(links), new + revived, "" if ok else "no links (locked / unknown format)"))
        db.commit()
    NPV_RUN["files"] += 1
    NPV_RUN["ok" if ok else "fail"] += 1
    NPV_RUN["links"] += len(links)
    NPV_RUN["new"] += new + revived
    log.info("NPV %s [%s]: %s - %d links, %d new", name, source, "CONVERTED OK" if ok else "FAILED", len(links), new + revived)
    return {"skip": False, "ok": bool(ok), "links": len(links), "new": new + revived}


async def npv_from_tg(c, m, ch):
    """A .npv* document in a channel/group read with the user's account -> download -> convert."""
    key = f"tg:{ch}:{m.id}"
    old = q("SELECT ok,t FROM npv_log WHERE key=?", (key,), one=True)
    if old and (old["ok"] or old["t"] > time.time() - 6 * 3600):
        return
    safe = re.sub(r"[^\w.\-]+", "_", (m.file.name or "x.npvt"))
    path = os.path.join(NOVCO_DIR, f"{int(time.time())}_{m.id}_{safe}")
    try:
        await asyncio.wait_for(c.download_media(m, file=path), 120)
        await asyncio.to_thread(npv_process, path, ch, key)
    except Exception as e:
        log.warning("NPV download from %s failed: %r", ch, e)


async def poll_npv_user(ch, cutoff):
    """The web preview can never download files. With your Telegram account (login_tg.py) every .npv* document
    of the channel/group inside the time window is downloaded and converted - even if the preview works."""
    c = await user_client()
    if c is None:
        return
    seen = 0
    try:
        from telethon.tl.types import InputMessagesFilterDocument
        ent = await get_ent(c, ch)
        async for m in c.iter_messages(ent, filter=InputMessagesFilterDocument()):
            if JOB["stop"]:
                break
            ts = m.date if m.date.tzinfo else m.date.replace(tzinfo=timezone.utc)
            if ts < cutoff:
                break
            if m.file and NPV_RE.search(m.file.name or "") and (m.file.size or 0) < 30_000_000:
                seen += 1
                await npv_from_tg(c, m, ch)
        log.info("NPV scan %s with your account: %d .npv files in the window", ch, seen)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("NPV scan %s failed: %r", ch, e)


_SCANNED = {}      # (path, size, mtime) -> time it was tried. Only OK/converted files are final; failures are retried later


def scan_npv_dir():
    """Every .npv* file in the folder (sub-folders too) is converted, several at a time (npv_par). Same file is never
    converted twice (sha1 in npv_log). A failed file (still downloading, converter not ready) is retried after 10 minutes."""
    from concurrent.futures import ThreadPoolExecutor
    d = (get_set("npv_dir") or "").strip().strip('"')
    if get_set("npv") != "1" or not d or not os.path.isdir(d):
        return 0
    now = time.time()
    todo = []
    for root, _, files in os.walk(d):
        for f in files:
            if not NPV_RE.search(f):
                continue
            path = os.path.join(root, f)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if now - st.st_mtime < 3:          # still being written by Telegram
                continue
            sig = (path, st.st_size, int(st.st_mtime))
            t = _SCANNED.get(sig)
            if t is not None and (t == 0 or now - t < 600):
                continue
            todo.append((path, sig))
    if not todo:
        return 0
    try:
        workers = max(1, min(16, int(get_set("npv_par") or 4)))
    except ValueError:
        workers = 4
    n = [0]

    def one(item):
        path, sig = item
        try:
            r = npv_process(path, "folder")
            _SCANNED[sig] = 0 if (r.get("ok") or r.get("skip")) else time.time()
            if not r.get("skip"):
                n[0] += 1
        except Exception as e:
            _SCANNED[sig] = time.time()
            log.warning("NPV folder %s: %r", os.path.basename(path), e)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, todo))
    if n[0]:
        log.info("NPV folder %s: %d new file(s) processed", d, n[0])
    return n[0]


async def npv_watch_loop():
    """Background watcher: converts new .npv* files of the download folder within ~15 s, no need to press Collect.
    Independent of the Telegram connection and of any running job."""
    last_why = None
    log.info("NPV watcher started")
    while True:
        try:
            await asyncio.sleep(15)
            d = (get_set("npv_dir") or "").strip().strip('"')
            why = None
            if get_set("npv") != "1":
                why = "the NPV switch is OFF in the panel (Settings -> NPV files)"
            elif not d or not os.path.isdir(d):
                why = f"folder not found: {d!r}"
            if why:
                if why != last_why:
                    log.warning("NPV watcher idle: %s", why)
                last_why = why
                continue
            if last_why is not None:
                log.info("NPV watcher active on %s", d)
            last_why = None
            n = await asyncio.to_thread(scan_npv_dir)
            if n:
                JOB_NPV_NEW[0] += n
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("npv_watch_loop")


JOB_NPV_NEW = [0]


def add_links(links, source, revive=True):
    """links -> DB. Returns counts. A config that was dead before is queued for testing again (revive)."""
    ok = []
    for l in links:
        ob = to_outbound(l) if l.split("://", 1)[0].lower() in SUPPORTED else None
        if ob:
            ok.append((l, hashlib.md5(json.dumps(ob, sort_keys=True).encode()).hexdigest()))
    new = ingest([l for l, _ in ok], source)
    revived = 0
    if revive and ok:
        for i in range(0, len(ok), 150):
            chunk = ok[i:i + 150]
            with DBL:
                for l, h in chunk:
                    cur = db.execute("UPDATE configs SET link=?, status='new', fails=0, last_test=0 WHERE hash=? AND status='dead'", (l, h))
                    revived += cur.rowcount
                db.commit()
        invalidate_cfg_cache()
    ids = []
    hs = list({h for _, h in ok})
    for k in range(0, len(hs), 500):
        part = hs[k:k + 500]
        ids += [r["id"] for r in q("SELECT id FROM configs WHERE status='new' AND hash IN (%s)" % ",".join("?" * len(part)), tuple(part))]
    return {"found": len(links), "valid": len(ok), "new": new, "revived": revived,
            "dup": len(ok) - new - revived, "bad": len(links) - len(ok), "ids": ids}


# ---- Telegram Desktop "Export chat history" (JSON or HTML, a folder, a .zip, or single files) ----
class _Dir:
    def __init__(self, base):
        self.base = base
        self.names = []
        for root, _, fs in os.walk(base):
            for f in fs:
                self.names.append(os.path.relpath(os.path.join(root, f), base).replace("\\", "/"))

    def read(self, n):
        with open(os.path.join(self.base, n), "rb") as f:
            return f.read()

    def size(self, n):
        return os.path.getsize(os.path.join(self.base, n))


class _Zip:
    def __init__(self, path):
        import zipfile
        self.z = zipfile.ZipFile(path)
        self.names = [i.filename for i in self.z.infolist() if not i.is_dir()]
        self._sz = {i.filename: i.file_size for i in self.z.infolist()}

    def read(self, n):
        return self.z.read(n)

    def size(self, n):
        return self._sz.get(n, 0)


def _tg_json_links(raw):
    """result.json of Telegram Desktop -> (set of links, message count, count of npv documents that were NOT downloaded)."""
    data = json.loads(raw.decode("utf-8", "ignore"))
    msgs = []
    if isinstance(data, dict) and isinstance(data.get("messages"), list):
        msgs = data["messages"]
    elif isinstance(data, dict) and isinstance(data.get("chats"), dict):
        for ch in data["chats"].get("list", []):
            msgs += ch.get("messages", [])
    elif isinstance(data, list):
        msgs = data
    links, missing = set(), 0
    for m in msgs:
        if not isinstance(m, dict):
            continue
        t = m.get("text", "")
        parts = [t] if isinstance(t, str) else [(x if isinstance(x, str) else str(x.get("text", ""))) for x in t if x]
        if not isinstance(t, str):
            for x in t:
                if isinstance(x, dict) and x.get("href"):
                    parts.append("\n" + x["href"] + "\n")
        for e in m.get("text_entities", []) or []:
            if isinstance(e, dict) and e.get("href"):
                parts.append("\n" + str(e["href"]) + "\n")
            elif isinstance(e, dict) and e.get("type") in ("link", "code", "pre") and e.get("text"):
                parts.append("\n" + str(e["text"]) + "\n")
        links |= extract_links("".join(parts))
        fn = str(m.get("file_name") or m.get("file") or "")
        if NPV_RE.search(fn.split("(File not included")[0].strip()) and "not included" in str(m.get("file", "")).lower():
            missing += 1
    return links, len(msgs), missing


def _text_links(raw):
    txt = raw.decode("utf-8", "ignore")
    links = extract_links(txt)
    if not links and len(txt) < 5_000_000:
        try:
            links = extract_links(b64d(txt))
        except Exception:
            pass
    return links


def import_export(paths, test=True):
    """Worker thread: read everything the user gave us, take configs + npv files out, add to DB, optionally test."""
    from concurrent.futures import ThreadPoolExecutor
    IMP.update(state="running", msg="reading...", t0=time.time(), done=0, total=0, files=0, msgs=0, links=0, new=0, revived=0, dup=0,
               npv_files=0, npv_ok=0, npv_fail=0, npv_links=0, npv_missing=0, test=bool(test), note="")
    log.info("IMPORT start: %d input(s): %s", len(paths), ", ".join(os.path.basename(x.rstrip("/\\")) for x in paths))
    try:
        readers = []
        for p in paths:
            p = p.strip().strip('"').strip("'")
            if os.path.isdir(p):
                readers.append((os.path.basename(p.rstrip("/\\")), _Dir(p), None))
            elif p.lower().endswith(".zip") and os.path.isfile(p):
                readers.append((os.path.basename(p), _Zip(p), None))
            elif os.path.isfile(p):
                d = _Dir.__new__(_Dir)
                d.base, d.names = os.path.dirname(p) or ".", [os.path.basename(p)]
                readers.append((os.path.basename(p), d, None))
            else:
                log.warning("IMPORT: not found: %s", p)
        total = sum(len(r.names) for _, r, _ in readers)
        IMP["total"] = total
        pool = ThreadPoolExecutor(max_workers=4)
        futs = []
        tmpdir = os.path.join(NOVCO_DIR, "import_%d" % int(time.time()))
        os.makedirs(tmpdir, exist_ok=True)
        for label, rd, _ in readers:
            names = rd.names
            has_json = any(os.path.basename(n).lower() == "result.json" for n in names)
            for n in names:
                IMP["done"] += 1
                base = os.path.basename(n)
                low = base.lower()
                IMP["files"] += 1
                try:
                    if NPV_RE.search(low):
                        if get_set("npv") == "0":
                            continue
                        _safe_b = re.sub(r'[^\w.\-]+', '_', base); dst = os.path.join(tmpdir, f'{len(futs)}_{_safe_b}')
                        with open(dst, "wb") as f:
                            f.write(rd.read(n))
                        IMP["npv_files"] += 1
                        futs.append(pool.submit(npv_process, dst, f"export:{label}"))
                        continue
                    if low.endswith(".json") and (low == "result.json" or rd.size(n) < 200_000_000):
                        raw = rd.read(n)
                        try:
                            links, nm, miss = _tg_json_links(raw)
                            IMP["msgs"] += nm
                            IMP["npv_missing"] += miss
                        except Exception:
                            links = _text_links(raw)
                    elif low.endswith((".html", ".htm")):
                        if has_json and low.startswith("messages"):
                            continue                      # the JSON already holds the same messages
                        raw = rd.read(n)
                        links = _text_links(raw)
                        IMP["msgs"] += raw.count(b'class="message ')
                        for hm in re.findall(rb'href="([^"]+)"', raw):
                            hm = hm.decode("utf-8", "ignore")
                            if NPV_RE.search(hm) and hm.replace("\\", "/").lstrip("./") not in names:
                                IMP["npv_missing"] += 1
                    elif low.endswith((".txt", ".csv", ".conf", ".md", ".yaml", ".yml", ".log")) and rd.size(n) < 100_000_000:
                        links = _text_links(rd.read(n))
                    else:
                        continue
                except Exception as e:
                    log.warning("IMPORT: could not read %s: %r", n, e)
                    continue
                if links:
                    r = add_links(list(links), f"export:{label}")
                    IMP["links"] += len(links)
                    IMP["new"] += r["new"]
                    IMP["revived"] += r["revived"]
                    IMP["dup"] += r["dup"]
                    log.info("IMPORT %s: %d links (%d new, %d queued again, %d already known)", n, len(links), r["new"], r["revived"], r["dup"])
                IMP["msg"] = f"{IMP['done']}/{IMP['total']} files"
        IMP["msg"] = f"converting {len(futs)} NPV files..."
        for f in futs:
            try:
                r = f.result()
                IMP["npv_ok" if r["ok"] else "npv_fail"] += 1
                IMP["npv_links"] += r["links"]
                IMP["new"] += r["new"]
            except Exception as e:
                IMP["npv_fail"] += 1
                log.warning("IMPORT: npv worker: %r", e)
        pool.shutdown(wait=False)
        IMP.update(state="done", msg="")
        miss = f" | NPV files named in the chat but NOT downloaded in the export: {IMP['npv_missing']}" if IMP["npv_missing"] else ""
        log.info("IMPORT DONE in %ds: %d files read, %d messages | links found=%d, NEW=%d, queued again=%d, already known=%d | "
                 "NPV files=%d, converted OK=%d, failed=%d, links from NPV=%d%s",
                 time.time() - IMP["t0"], IMP["files"], IMP["msgs"], IMP["links"], IMP["new"], IMP["revived"], IMP["dup"],
                 IMP["npv_files"], IMP["npv_ok"], IMP["npv_fail"], IMP["npv_links"], miss)
        _threadsafe(_after_import)
    except Exception as e:
        log.exception("import")
        IMP.update(state="error", msg=repr(e))


async def _after_import():
    if not IMP["test"]:
        return
    n = q("SELECT COUNT(*) c FROM configs WHERE status='new'" + _src_f(), one=True)["c"]
    if not n:
        IMP["note"] = "nothing new to test"
        return
    if JOB["busy"]:
        IMP["note"] = f"{n} configs wait for the next test (a job is running right now - it was not interrupted)"
        log.info("IMPORT: %s", IMP["note"])
        return
    IMP["note"] = f"testing {n} configs"
    log.info("IMPORT: testing %d configs now", n)
    await _launch("test")


def start_import(paths, test=True):
    if IMP["state"] == "running":
        return False
    paths = [x for x in paths if x]
    if not paths:
        return False
    threading.Thread(target=import_export, args=(paths, test), daemon=True, name="import").start()
    return True


def npv_folder_run(folder, force=False, test=True):
    """Panel button: convert EVERY .npv* file of a folder (sub-folders included) in parallel, no Telegram export needed.
    Progress goes into IMP (the same status card as the chat import)."""
    from concurrent.futures import ThreadPoolExecutor
    folder = (folder or "").strip().strip('"').strip("'")
    if not JOB["busy"]:
        JOB["stop"] = False                                  # a STOP pressed earlier must not cancel this new run
    IMP.update(state="running", msg="searching files...", t0=time.time(), done=0, total=0, files=0, msgs=0, links=0, new=0, revived=0, dup=0,
               npv_files=0, npv_ok=0, npv_fail=0, npv_links=0, npv_missing=0, test=bool(test), note="")
    try:
        if not os.path.isdir(folder):
            IMP.update(state="error", msg=f"folder not found: {folder}")
            return
        files = []
        for root, _, fs in os.walk(folder):
            for f in fs:
                if NPV_RE.search(f):
                    files.append(os.path.join(root, f))
        try:
            workers = max(1, min(16, int(get_set("npv_par") or 4)))
        except ValueError:
            workers = 4
        IMP.update(total=len(files), files=len(files), npv_files=len(files), msg=f"converting {len(files)} files ({workers} at a time)")
        log.info("NPV FOLDER %s: %d files, %d workers, force=%s", folder, len(files), workers, force)
        lock = threading.Lock()
        locked = [0]

        def one(p):
            if JOB["stop"]:
                return
            try:
                r = npv_process(p, "folder", force=force)
                with lock:
                    if r.get("skip"):
                        IMP["npv_ok" if r["ok"] else "npv_fail"] += 1
                    else:
                        IMP["npv_ok" if r["ok"] else "npv_fail"] += 1
                        IMP["npv_links"] += r["links"]
                        IMP["links"] += r["links"]
                        IMP["new"] += r["new"]
                    if not r["ok"] and p.lower().endswith(".npvs"):
                        locked[0] += 1
            except Exception as e:
                with lock:
                    IMP["npv_fail"] += 1
                log.warning("NPV FOLDER worker: %r", e)
            finally:
                with lock:
                    IMP["done"] += 1
                    IMP["msg"] = f"{IMP['done']}/{IMP['total']}"

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(one, files))
        stopped = " (stopped)" if JOB["stop"] else ""
        IMP.update(state="done", msg="")
        extra = f" | {locked[0]} .npvs files are locked (need the creator passphrase)" if locked[0] else ""
        log.info("NPV FOLDER DONE in %ds: files=%d OK=%d failed=%d links=%d new=%d%s%s", time.time() - IMP["t0"], len(files),
                 IMP["npv_ok"], IMP["npv_fail"], IMP["npv_links"], IMP["new"], extra, stopped)
        IMP["note"] = (f"{locked[0]} .npvs locked (need passphrase)" if locked[0] else "") + stopped
        _threadsafe(_after_import)
    except Exception as e:
        log.exception("npv folder")
        IMP.update(state="error", msg=repr(e))


def start_npv_folder(folder, force=False, test=True):
    if IMP["state"] == "running":
        return False
    threading.Thread(target=npv_folder_run, args=(folder, force, test), daemon=True, name="npvfolder").start()
    return True


# ───────────────────────── Texts ─────────────────────────
TX = {
    "fa": {
        "welcome": (
            "✨ <b>سلام {name} عزیز، خوش اومدی!</b> 🚀\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🛰 <b>رادار هوشمند کانفیگ‌های پرسرعت و ضد فیلتر</b>\n\n"
            "🟢 سرورهای رایگان آماده: <b>{n_free}</b>\n"
            "💎 سرورهای پریمیوم: <b>{n_prem}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⚡️ <b>اتصال آنی با پینگ فوق‌العاده پایین</b>\n"
            "🛡 پشتیبانی کامل از <b>VLESS • VMess • Trojan • SS</b>\n"
            "🎯 بهینه‌شده برای <b>اینستاگرام، یوتیوب، تلگرام و وب‌گردی</b>\n"
            "🎁 سهمیه رایگان روزانه + پاداش دعوت از دوستان\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👇 <b>یکی از گزینه‌های زیر رو انتخاب کن:</b>"
        ),
        "menu": (
            "🏠 <b>منوی اصلی رادار کانفیگ</b> ⚡️\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🟢 سرورهای رایگان فعال: <b>{n_free}</b>\n"
            "💎 سرورهای پریمیوم: <b>{n_prem}</b>\n"
            "🛡 وضعیت شبکه: <b>آنلاین و پرسرعت ✨</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👇 <b>گزینه مورد نظرت رو انتخاب کن:</b>"
        ),
        "choose_lang": "🌐 <b>زبان خودت رو انتخاب کن</b>\nChoose your preferred language 👇",
        "searching": "🔎 <b>در حال انتخاب بهترین سرور پرسرعت برای شما...</b> ⚡️",
        "none": "😕 <b>در حال حاضر کانفیگ تازه‌ای نداریم!</b>\n⏳ همهٔ کانفیگ‌های سالم این بخش قبلاً به شما داده شده. رادار در حال شکار کانفیگ‌های جدیده، بعداً دوباره سر بزن 🔄",
        "quota_free": (
            "⛔️ <b>سهمیه رایگان امروزت تموم شد!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📊 مصرف امروز: <b>{used} از {lim}</b>\n"
            "🎁 با دعوت هر دوست، <b>+۲ سهمیه دائمی روزانه</b> هدیه بگیر!\n"
            "💎 با خرید <b>پریمیوم</b> روزی <b>۵۰ رایگان + ۱۵ پریمیوم</b> و با <b>لجند 👑</b> روزی <b>۱۰۰ رایگان + ۴۰ پریمیوم</b> بگیر 🚀\n"
            "👇 با دکمهٔ «خرید اشتراک» همین الان فعالش کن"
        ),
        "quota_prem": (
            "⛔️ <b>سهمیه سرورهای پریمیوم امروزت تکمیل شد!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📊 مصرف امروز: <b>{used} از {lim}</b>\n"
            "👑 با ارتقا به رنک <b>لجند (Legend)</b> می‌تونی روزی <b>۴۰ کانفیگ پریمیوم + ۱۰۰ کانفیگ رایگان</b> بگیری!\n"
            "🟢 همچنین می‌تونی از بخش <b>کانفیگ رایگان</b> استفاده کنی ⚡️"
        ),
        "need_prem": (
            "💎👑 <b>بخش ویژه مشترکین پریمیوم و لجند</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🚀 سرورهای دست‌چین‌شده با <b>بالاترین سرعت دانلود</b> و <b>کمترین پینگ</b>\n"
            "💎 <b>پلن پریمیوم:</b> روزی <b>۵۰ کانفیگ رایگان + ۱۵ سرور پریمیوم</b>\n"
            "👑 <b>پلن لجند (Legend):</b> روزی <b>۱۰۰ کانفیگ رایگان + ۴۰ سرور پریمیوم + دسترسی به کانفیگ جمنای ✨</b>\n\n"
            "👇 برای فعال‌سازی آنی، دکمهٔ «خرید اشتراک» رو بزن:"
        ),
        "need_legend": (
            "✨👑 <b>بخش کانفیگ جمنای (ویژه رنک لجند)</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🤖 سرورهای تست‌شده و مخصوص باز کردن بدون محدودیت <b>Google Gemini</b> با بالاترین سرعت و پینگ پایین!\n"
            "👑 این بخش <b>فقط مخصوص مشترکین رنک لجند (Legend)</b> است.\n\n"
            "👇 برای تهیه یا ارتقا به <b>اشتراک لجند</b> از بخش زیر اقدام کن:"
        ),
        "quota_gemini": (
            "⛔️ <b>سهمیه کانفیگ جمنای امروزت تکمیل شد!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📊 مصرف جمنای امروز: <b>{used} از {lim}</b>\n"
            "💎🟢 همچنان می‌تونی از بخش‌های <b>کانفیگ پریمیوم</b> و <b>کانفیگ رایگان</b> استفاده کنی ⚡️"
        ),
        "cfg": (
            "{emoji} <b>سرور {tier} آمادهٔ اتصال</b>\n\n"
            "<code>{link}</code>\n\n"
            "<blockquote>🧬 پروتکل: <b>{proto}</b>\n"
            "🏅 کیفیت: <b>{badge}</b>\n"
            "📶 پینگ: <b>{ping} ms</b>\n"
            "🎟 سهمیهٔ امروز: <b>{left}</b></blockquote>\n\n"
            "👆 <b>روی کد بزن تا کپی بشه</b>\n"
            "💡 <i>وصل نشد؟ دکمهٔ «🔄 یکی دیگه بده» رو بزن.</i>"
        ),
        "acct": (
            "👤 <b>حساب من</b>\n\n"
            "<blockquote>🆔 شناسه: <b>{id}</b>\n"
            "⭐️ رنک اشتراک: <b>{plan}</b>\n"
            "📅 اعتبار اشتراک: <b>{exp}</b></blockquote>\n\n"
            "<blockquote>🟢 رایگان امروز: <b>{fu} از {fl}</b>\n"
            "💎 پریمیوم امروز: <b>{pu} از {pl}</b>\n"
            "🎁 دعوت‌شده‌ها: <b>{inv} نفر (+{bonus} سهمیهٔ هدیه)</b></blockquote>"
        ),
        "status": (
            "🛰 <b>رادار زندهٔ سرورها</b>\n\n"
            "<blockquote>🟢 رایگان آماده: <b>{free} سرور</b>\n"
            "💎 پریمیوم: <b>{prem} سرور</b></blockquote>\n\n"
            "<blockquote>⚡️ کمترین پینگ: <b>{min_pg} ms</b>\n"
            "📶 میانگین پینگ: <b>{avg_pg} ms</b>\n"
            "🧬 پروتکل‌ها: <b>{protos}</b></blockquote>\n\n"
            "🛡 <b>رادار فعال و آمادهٔ تحویل آنی</b> 🟢"
        ),
        "buy": (
            "🛒 <b>خرید اشتراک</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💎 <b>پلن پریمیوم:</b> روزی <b>۵۰ کانفیگ رایگان + ۱۵ کانفیگ پریمیوم</b>\n"
            "👑 <b>پلن لجند:</b> روزی <b>۱۰۰ کانفیگ رایگان + ۴۰ کانفیگ پریمیوم + دسترسی به کانفیگ جمنای ✨</b>\n"
            "🚀 گلچین سریع‌ترین سرورها با پینگ پایین و بدون افت سرعت\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📸 بعد از واریز، عکس رسید رو همین‌جا برای ربات بفرست"
        ),
        "support": (
            "🎧 <b>مرکز پشتیبانی مستقیم</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💬 هر سوال، پیشنهاد یا مشکلی داری همین الان بنویس (متن، عکس یا فایل) تا مستقیم برای ادمین ارسال بشه ✉️"
        ),
        "support_sent": "✅ <b>پیام شما با موفقیت به پشتیبانی ارسال شد!</b>\n⏳ همکاران ما در سریع‌ترین زمان ممکن پاسخ می‌دهند 🙏",
        "support_reply": "📨 <b>پاسخ جدید از طرف پشتیبانی:</b>",
        "tut": (
            "📚 <b>راهنمای گام‌به‌گام اتصال سریع</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "1️⃣ بسته به دستگاهت یکی از برنامه‌های زیر رو نصب کن:\n"
            "   • 📱 <b>اندروید:</b> v2rayNG یا Hiddify\n"
            "   • 🍏 <b>آیفون (iOS):</b> Streisand یا V2Box\n"
            "   • 💻 <b>ویندوز:</b> v2rayN یا Hiddify\n\n"
            "2️⃣ از منوی ربات کانفیگ رو بگیر و یک‌بار روی کدش بزن تا <b>کپی</b> بشه 📋\n"
            "3️⃣ داخل برنامه علامت <b>➕</b> رو بزن و گزینه <b>Import config from Clipboard</b> رو انتخاب کن\n"
            "4️⃣ دکمه اتصال ▶️ رو بزن و از اینترنت آزاد لذت ببر 🚀\n"
            "5️⃣ <i>نکته: اگر کانفیگی با اپراتور خط شما سازگار نبود، دکمه «🔄 یکی دیگه بده» رو بزن!</i>"
        ),
        "ref": (
            "🎁 <b>کسب سهمیه رایگان با دعوت دوستان!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🔥 به ازای هر دوستی که با لینک اختصاصی تو وارد ربات بشه، <b>+۲ کانفیگ روزانه دائمی</b> به سهمیه‌ات اضافه می‌شه!\n\n"
            "🔗 <b>لینک اختصاصی دعوت تو:</b>\n"
            "<code>{link}</code>\n\n"
            "👥 دوستان دعوت‌شده تا الان: <b>{n} نفر</b>\n"
            "🎉 سهمیه هدیه فعال تو: <b>+{bonus} کانفیگ در روز</b>"
        ),
        "wait_receipt_remind": "📸 <b>لطفاً تصویر رسید پرداخت رو به صورت «عکس» بفرست</b> یا اگر منصرف شدی روی دکمه بازگشت بزن 👇",
        "free": "رایگان", "premium": "پریمیوم", "gemini": "جمنای ✨", "plan_free": "رایگان 🆓", "plan_prem": "پریمیوم 💎", "plan_legend": "لجند 👑", "never": "—",
        "b_free": "🟢 کانفیگ رایگان", "b_prem": "💎 کانفیگ پریمیوم", "b_gemini": "✨ کانفیگ جمنای (ویژه لجند 👑)", "b_acct": "👤 حساب من", "b_status": "🛰 رادار سرورها",
        "b_buy": "🛒 خرید اشتراک", "b_support": "🎧 پشتیبانی", "b_tut": "📚 راهنمای اتصال", "b_ref": "🎁 دعوت دوستان (+هدیه)",
        "b_lang": "🌐 تغییر زبان / Language", "b_back": "🔙 بازگشت به منو", "b_more": "🔄 یکی دیگه بده", "b_cancel": "❌ انصراف و بازگشت", "b_pm": "📩 پشتیبانی",
    },
    "en": {
        "welcome": (
            "✨ <b>Welcome {name}!</b> 🚀\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🛰 <b>Smart High-Speed Proxy Radar</b>\n\n"
            "🟢 Active Free Servers: <b>{n_free}</b>\n"
            "💎 Active Premium Servers: <b>{n_prem}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⚡️ <b>Instant delivery with ultra-low latency</b>\n"
            "🛡 Supports <b>VLESS • VMess • Trojan • Shadowsocks</b>\n"
            "🎯 Optimized for <b>Streaming, Gaming & Web Browsing</b>\n"
            "🎁 Daily free quota + referral bonus rewards\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👇 <b>Choose an option below:</b>"
        ),
        "menu": (
            "🏠 <b>Main Radar Menu</b> ⚡️\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🟢 Free Servers Ready: <b>{n_free}</b>\n"
            "💎 Premium Servers: <b>{n_prem}</b>\n"
            "🛡 Network Status: <b>Online & Fast ✨</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👇 <b>Select an option below:</b>"
        ),
        "choose_lang": "🌐 <b>Choose your language</b>\nزبان خودت رو انتخاب کن 👇",
        "searching": "🔎 <b>Selecting the fastest server for you...</b> ⚡️",
        "none": "😕 <b>We have no new configs right now!</b>\n⏳ You've already received every healthy config in this section. The radar is hunting new ones, check back later 🔄",
        "quota_free": (
            "⛔️ <b>Daily Free Limit Reached!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📊 Used today: <b>{used}/{lim}</b>\n"
            "🎁 Invite friends to earn <b>+2 permanent daily configs</b> per friend!\n"
            "💎 Get <b>Premium</b> (<b>50 free + 15 premium/day</b>) or <b>Legend 👑</b> (<b>100 free + 40 premium/day</b>) 🚀\n"
            "👇 Tap “Buy Subscription” to activate it right now"
        ),
        "quota_prem": (
            "⛔️ <b>Daily Premium Limit Reached!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📊 Used today: <b>{used}/{lim}</b>\n"
            "👑 Upgrade to <b>Legend</b> for <b>40 premium + 100 free configs/day</b>!\n"
            "🟢 You can still grab servers from the <b>Free Config</b> section ⚡️"
        ),
        "need_prem": (
            "💎👑 <b>Premium & Legend Exclusive Section</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🚀 Hand-picked servers with <b>top download speeds</b> & <b>lowest ping</b>\n"
            "💎 <b>Premium Plan:</b> <b>50 free + 15 premium servers/day</b>\n"
            "👑 <b>Legend Plan:</b> <b>100 free + 40 premium + Gemini ✨ servers/day</b>\n\n"
            "👇 Tap “Buy Subscription” to activate it right now:"
        ),
        "need_legend": (
            "✨👑 <b>Gemini Config Section (Legend Exclusive)</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🤖 Dedicated servers verified to unlock <b>Google Gemini</b> with top speed & low latency!\n"
            "👑 This section is <b>exclusively for Legend 👑 subscribers</b>.\n\n"
            "👇 Upgrade to <b>Legend</b> below:"
        ),
        "quota_gemini": (
            "⛔️ <b>Daily Gemini Config Limit Reached!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📊 Used today: <b>{used}/{lim}</b>\n"
            "💎🟢 You can still grab servers from <b>Premium Config</b> and <b>Free Config</b> ⚡️"
        ),
        "cfg": (
            "{emoji} <b>{tier} server ready</b>\n\n"
            "<code>{link}</code>\n\n"
            "<blockquote>🧬 Protocol: <b>{proto}</b>\n"
            "🏅 Quality: <b>{badge}</b>\n"
            "📶 Ping: <b>{ping} ms</b>\n"
            "🎟 Left today: <b>{left}</b></blockquote>\n\n"
            "👆 <b>Tap the code to copy it</b>\n"
            "💡 <i>Not connecting? Tap “🔄 Another one”.</i>"
        ),
        "acct": (
            "👤 <b>My account</b>\n\n"
            "<blockquote>🆔 ID: <b>{id}</b>\n"
            "⭐️ Rank: <b>{plan}</b>\n"
            "📅 Subscription expiry: <b>{exp}</b></blockquote>\n\n"
            "<blockquote>🟢 Free today: <b>{fu} / {fl}</b>\n"
            "💎 Premium today: <b>{pu} / {pl}</b>\n"
            "🎁 Invited: <b>{inv} (+{bonus} bonus/day)</b></blockquote>"
        ),
        "status": (
            "🛰 <b>Live server radar</b>\n\n"
            "<blockquote>🟢 Free ready: <b>{free}</b>\n"
            "💎 Premium: <b>{prem}</b></blockquote>\n\n"
            "<blockquote>⚡️ Best ping: <b>{min_pg} ms</b>\n"
            "📶 Average ping: <b>{avg_pg} ms</b>\n"
            "🧬 Protocols: <b>{protos}</b></blockquote>\n\n"
            "🛡 <b>Radar online and ready</b> 🟢"
        ),
        "buy": (
            "🛒 <b>Buy Subscription</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💎 <b>Premium:</b> 50 free + 15 premium configs per day\n"
            "👑 <b>Legend:</b> 100 free + 40 premium configs per day\n"
            "🚀 Fastest speed & lowest ping\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📸 After paying, send the receipt photo right here"
        ),
        "support": (
            "🎧 <b>Direct Support Center</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💬 Send your message, photo, or file right now and our admin will reply shortly ✉️"
        ),
        "support_sent": "✅ <b>Your message has been sent to support!</b>\n⏳ Please wait for a reply 🙏",
        "support_reply": "📨 <b>Support Reply:</b>",
        "tut": (
            "📚 <b>Quick Connection Guide</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "1️⃣ Install a client app for your device:\n"
            "   • 📱 <b>Android:</b> v2rayNG or Hiddify\n"
            "   • 🍏 <b>iOS:</b> Streisand or V2Box\n"
            "   • 💻 <b>Windows:</b> v2rayN or Hiddify\n\n"
            "2️⃣ Grab a config from the bot and tap the code block to <b>copy</b> it 📋\n"
            "3️⃣ Open the app, tap <b>➕</b> and select <b>Import config from Clipboard</b>\n"
            "4️⃣ Tap Connect ▶️ and enjoy open internet 🚀\n"
            "5️⃣ <i>Tip: If a server doesn't match your ISP, tap “🔄 Another one”!</i>"
        ),
        "ref": (
            "🎁 <b>Invite Friends & Earn Free Quota!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🔥 Get <b>+2 permanent daily configs</b> for every friend who joins via your link!\n\n"
            "🔗 <b>Your Personal Referral Link:</b>\n"
            "<code>{link}</code>\n\n"
            "👥 Friends Joined: <b>{n}</b>\n"
            "🎉 Active Daily Bonus: <b>+{bonus} configs/day</b>"
        ),
        "wait_receipt_remind": "📸 <b>Please send your payment receipt as a PHOTO</b>, or tap Back below to cancel 👇",
        "free": "Free", "premium": "Premium", "gemini": "Gemini ✨", "plan_free": "Free 🆓", "plan_prem": "Premium 💎", "plan_legend": "Legend 👑", "never": "—",
        "b_free": "🟢 Free Config", "b_prem": "💎 Premium Config", "b_gemini": "✨ Gemini Config (Legend 👑)", "b_acct": "👤 My Account", "b_status": "🛰 Server Radar",
        "b_buy": "🛒 Buy Subscription", "b_support": "🎧 Support", "b_tut": "📚 Guide", "b_ref": "🎁 Invite Friends",
        "b_lang": "🌐 زبان / Language", "b_back": "🔙 Back to Menu", "b_more": "🔄 Another one", "b_cancel": "❌ Cancel", "b_pm": "📩 Support",
    },
}
LANG = {}
STATE = {}   # user_id -> state string


def get_user(uid):
    return q("SELECT * FROM users WHERE id=?", (uid,), one=True)


def lang(uid):
    if uid not in LANG:
        u = get_user(uid)
        LANG[uid] = u["lang"] if u and u["lang"] else "fa"
    return LANG[uid]


def T(uid, key, **kw):
    s = TX[lang(uid)][key]
    if "{n_free}" in s or "{n_prem}" in s:
        c = cached_cfg_counts()
        kw.setdefault("n_free", c.get("free", 0))
        kw.setdefault("n_prem", c.get("premium", 0))
    return s.format(**kw) if kw else s


def speed_bars(sp):
    try:
        v = float(sp)
    except (TypeError, ValueError):
        return "▱▱▱▱▱"
    n = 1 if v < 0.3 else 2 if v < 0.6 else 3 if v < 2 else 4 if v < 5 else 5
    return "▰" * n + "▱" * (5 - n)


def cfg_badge(ping, speed, lg="fa"):
    try:
        p = float(ping) if ping is not None else 999
    except (TypeError, ValueError):
        p = 999
    try:
        s = float(speed) if speed is not None else 0
    except (TypeError, ValueError):
        s = 0
    if lg == "en":
        if p <= 250 and s >= 2.0:
            return "🔥 Ultra Turbo"
        if p <= 450 or s >= 0.8:
            return "⚡️ High Speed"
        return "✅ Stable"
    if p <= 250 and s >= 2.0:
        return "🔥 سوپر توربو"
    if p <= 450 or s >= 0.8:
        return "⚡️ پرسرعت"
    return "✅ پایدار"


async def send_fx_sticker(target_msg, kind="welcome"):
    """Disabled on purpose: no separate sticker / big-emoji message next to the real messages."""
    return


def user_rank(uid):
    if uid in ADMIN_IDS:
        return "legend"
    u = get_user(uid)
    if not u:
        return "free"
    now = time.time()
    leg = u["legend_until"] if "legend_until" in u.keys() and u["legend_until"] else 0
    if leg > now:
        return "legend"
    if (u["premium_until"] or 0) > now:
        return "premium"
    return "free"


def is_premium(uid):
    return user_rank(uid) in ("premium", "legend")


def grant_user_rank(uid, days, rank="premium"):
    now = int(time.time())
    u = get_user(uid)
    col = "legend_until" if rank == "legend" else "premium_until"
    if u:
        cur_exp = (u[col] if col in u.keys() and u[col] else 0)
        base = max(cur_exp, now)
        q(f"UPDATE users SET {col}=? WHERE id=?", (base + int(days) * 86400, int(uid)))
    else:
        p_exp = (now + int(days) * 86400) if rank != "legend" else 0
        l_exp = (now + int(days) * 86400) if rank == "legend" else 0
        q("INSERT INTO users(id,name,lang,premium_until,legend_until,joined) VALUES(?,?,?,?,?,?)",
          (int(uid), str(uid), "fa", p_exp, l_exp, now))


def ack(cb: CallbackQuery, text=None, show_alert=False):
    """Non-blocking callback acknowledgement: runs in background and never crashes the handler if query expired."""
    async def _do():
        try:
            await cb.answer(text=text, show_alert=show_alert)
        except Exception as e:
            log.debug("cb.answer ignored: %r", e)
    asyncio.create_task(_do())


def B(text, data=None, url=None, style=None):
    """Inline button. `style` (primary/success/danger) = colored buttons (Bot API 9.4+); emoji is the fallback."""
    extra = {"style": style} if style else {}
    return InlineKeyboardButton(text=text, callback_data=data, url=url, **extra)


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def gemini_min_show():
    try:
        return max(1, int(float(get_set("gemini_min_show") or 1)))
    except Exception:
        return 1


def gemini_visible_in_bot():
    c = cached_cfg_counts()
    avail = int(c.get("gemini", 0) or 0)
    return avail >= gemini_min_show()


def main_menu(uid):
    t = lambda k: T(uid, k)
    rows = [[B(t("b_free"), "get:free", style="success"), B(t("b_prem"), "get:premium", style="primary")]]
    if gemini_visible_in_bot():
        rows.append([B(t("b_gemini"), "get:gemini", style="primary")])
    rows.extend([
        [B(t("b_acct"), "acct"), B(t("b_status"), "status")],
        [B(t("b_ref"), "ref", style="success"), B(t("b_buy"), "buy", style="primary")],
        [B(t("b_tut"), "tut"), B(t("b_support"), "support")],
        [B(t("b_lang"), "lang")],
    ])
    return kb(*rows)


def back_kb(uid):
    return kb([B(T(uid, "b_back"), "menu", style="danger")])


def adm_cancel_kb():
    return kb([B("❌ انصراف و بازگشت به پنل ادمین", "adm:cancel", style="danger")])


def limits(uid):
    u = get_user(uid)
    bonus = (u["bonus"] or 0) if u else 0
    rk = user_rank(uid)
    if rk == "legend":
        return (LEGEND_FREE_DAILY + bonus, LEGEND_PREM_DAILY)
    if rk == "premium":
        return (PREM_FREE_DAILY + bonus, PREM_PREM_DAILY)
    return (FREE_DAILY + bonus, 0)


def gemini_limit(uid):
    return LEGEND_GEMINI_DAILY if user_rank(uid) == "legend" else 0


def used(uid):
    r = q("SELECT free_cnt,prem_cnt,COALESCE(gemini_cnt,0) gemini_cnt FROM usage WHERE user_id=? AND day=?", (uid, today()), one=True)
    return (r["free_cnt"], r["prem_cnt"]) if r else (0, 0)


def used_gemini(uid):
    r = q("SELECT COALESCE(gemini_cnt,0) gemini_cnt FROM usage WHERE user_id=? AND day=?", (uid, today()), one=True)
    return (r["gemini_cnt"] or 0) if r else 0


# ───────────────────────── Delivery ─────────────────────────
def _benchmark_running():
    return bool(JOB.get("busy")) and JOB.get("phase") == "test"


async def _quick_deliver_ping(link):
    """Fast lightweight check when deliver_test=='1': never blocks on LIM_XRAY or internet_ok()."""
    ob = to_outbound(link)
    if not ob:
        return None, "link"
    if not (shutil.which(XRAY) or os.path.isfile(XRAY)):
        return None, "xray_missing"
    ob = bind_direct(ob)
    port = await PORTS.get()
    tmp = tempfile.mkdtemp()
    proc = None
    try:
        cfg = {"log": {"loglevel": "none"},
               "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": False}}],
               "outbounds": [ob]}
        path = os.path.join(tmp, "c.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        proc = await asyncio.create_subprocess_exec(XRAY, "run", "-c", path, stdout=DEVNULL, stderr=DEVNULL)
        if not await wait_port(port, 4, proc):
            return None, "core"
        proxy = f"socks5h://127.0.0.1:{port}"
        url = ping_url()
        want204 = url.endswith("generate_204")
        out = await curl(["-s", "-o", NULL_OUT, "-x", proxy, "--max-time", "3", "-w", "%{http_code} %{time_total}", url], 4, False)
        try:
            code_s, t = out.split()
            code_i = int(code_s)
            if (code_i == 204) if want204 else (200 <= code_i < 400):
                ms = round(float(t) * 1000)
                if ms <= max_allowed_ping():
                    return {"ping": ms}, "ok"
        except ValueError:
            pass
        return None, "connect"
    except Exception:
        return None, "core"
    finally:
        if proc:
            _kill(proc)
            try:
                await asyncio.wait_for(proc.wait(), 1)
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)
        PORTS.put_nowait(port)


def deliver_test_count():
    try:
        return min(max(int(float(get_set("deliver_test_cnt") or 3)), 1), 20)
    except Exception:
        return 3


async def deliver(uid, tier):
    g = await _deliver_inner(uid, tier)
    try:
        if g is not None and g["web_ok"] == 0:
            log.info("DELIVER: user %s got a PING-ONLY config #%s (all working configs are used up for this user)", uid, g["id"])
    except Exception:
        pass
    return g


async def _deliver_inner(uid, tier):
    """Pick a config the user hasn't had yet.
    For tier == 'gemini': picks from configs with `gemini_status='ok'` and `COALESCE(gemini_fails,0)<2` and `status IN ('free','premium')`.
    For tier in ('free','premium'):
      1) Healthy configs from the LATEST benchmark (fails=0, highest last_batch), ordered by best ping & speed.
      2) When those run out for this user -> healthy configs from PREVIOUS benchmarks (fails=0, older last_batch).
      3) When those also run out -> configs healthy in previous benchmarks that had a recent fail (fails>0) but are still active.
    If deliver_test == '1' (and no full benchmark is running), tests `deliver_test_cnt()` candidates in parallel and delivers the best one."""
    failed_ids = set()
    do_live_test = ((get_set("deliver_test") == "1") and not _benchmark_running()) or (tier == "gemini" and get_set("gemini_deliver_test") != "0")
    batch_cnt = deliver_test_count() if do_live_test else 1
    for _ in range(3):
        excl = (" AND id NOT IN (%s)" % ",".join(str(int(i)) for i in failed_ids)) if failed_ids else ""
        _lb = int(CURRENT_BATCH_ID or 0)
        _grp = f"(CASE WHEN COALESCE(fails,0)>0 THEN 2 WHEN COALESCE(last_batch,0)={_lb} THEN 0 ELSE 1 END)"
        _wr = f"(CASE WHEN COALESCE(fails,0)>0 THEN 3 WHEN web_ok=1 THEN 0 ELSE 2 END)"
        if tier == "gemini":
            sql_pick_g = (
                "SELECT * FROM configs WHERE gemini_status='ok' AND web_ok=1 AND COALESCE(gemini_fails,0)<2 "
                "AND status IN ('free','premium') AND id NOT IN (SELECT config_id FROM given WHERE user_id=?)" + excl +
                f" ORDER BY {_grp} ASC, COALESCE(gemini_fails, 0) ASC, COALESCE(gemini_ping, ping, 99999) ASC, COALESCE(speed, 0) DESC LIMIT ?"
            )
            rows = q(sql_pick_g, (uid, batch_cnt))
        else:
            sql_pick = (
                "SELECT * FROM configs WHERE status=? AND id NOT IN (SELECT config_id FROM given WHERE user_id=?)" + excl +
                f" ORDER BY {_wr} ASC, (CASE WHEN {_wr}=0 THEN 0 ELSE {_grp} END) ASC, (CASE WHEN {_wr}!=0 AND {_grp}=1 THEN -COALESCE(last_batch,0) ELSE 0 END) ASC, "
                "COALESCE(fails, 0) ASC, COALESCE(ping, 99999) ASC, COALESCE(speed, 0) DESC LIMIT ?"
            )
            rows = q(sql_pick, (tier, uid, batch_cnt))
            if not rows and tier == "premium":
                alt_tier = "free"
                rows = q(sql_pick, (alt_tier, uid, batch_cnt))
        if not rows and tier != "gemini":
            rows = q("SELECT * FROM configs WHERE status='dead' AND COALESCE(ever_ok,0)=1 AND COALESCE(fails,0)<99 AND link!='' "
                     "AND id NOT IN (SELECT config_id FROM given WHERE user_id=?)" + excl +
                     " ORDER BY (CASE WHEN web_ok=1 THEN 0 ELSE 1 END) ASC, COALESCE(last_test,0) DESC, COALESCE(ping,99999) ASC LIMIT ?",
                     (uid, batch_cnt))
        if not rows:
            return None
        if not do_live_test:
            good = rows[0]
            q("INSERT OR IGNORE INTO given VALUES(?,?)", (uid, good["id"]))
            return good
        probe_fn = (lambda lk: _test_gemini_ex(lk, False, rounds=int(fnum("gemini_deliver_rounds", 2)))) if tier == "gemini" else _quick_deliver_ping
        pairs = await asyncio.gather(*[probe_fn(r["link"]) for r in rows])
        if any(w == "xray_missing" for _, w in pairs):
            good = rows[0]
            q("INSERT OR IGNORE INTO given VALUES(?,?)", (uid, good["id"]))
            return good
        passed = []
        now = int(time.time())
        for r, (res, why) in zip(rows, pairs):
            if res:
                if tier == "gemini":
                    apply_gemini_result(r["id"], res)
                else:
                    q("UPDATE configs SET ping=?, fails=0, last_test=?, status=CASE WHEN status='dead' THEN ? ELSE status END WHERE id=?",
                      (res["ping"], now, tier, r["id"]))
                passed.append((res["ping"], r))
            elif why in ("connect", "link"):
                if tier == "gemini":
                    if TEST_NET.get("ok") is not False:
                        apply_gemini_result(r["id"], None)
                    failed_ids.add(r["id"])
                elif why == "link":
                    q("UPDATE configs SET status='dead', fails=99, last_test=? WHERE id=?", (now, r["id"]))
                    failed_ids.add(r["id"])
                elif TEST_NET.get("ok") is not False:
                    mark_dead(r["id"])
                    failed_ids.add(r["id"])
            else:
                if tier == "gemini":
                    q("UPDATE configs SET gemini_status='none' WHERE id=?", (r["id"],))
                failed_ids.add(r["id"])
        if passed:
            def _dkey(x):
                rr = x[1]
                grp = 4 if rr["status"] == "dead" else 3 if (rr["fails"] or 0) > 0 else (0 if rr["web_ok"] == 1 else 2)
                return (grp, x[0])
            passed.sort(key=_dkey)
            good = passed[0][1]
            q("INSERT OR IGNORE INTO given VALUES(?,?)", (uid, good["id"]))
            return good
    return None


def _strip_kb_styles(markup):
    if not markup or not getattr(markup, "inline_keyboard", None):
        return markup
    new_rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            new_row.append(InlineKeyboardButton(text=b.text, callback_data=b.callback_data, url=b.url))
        new_rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=new_rows)


async def safe_answer(msg: Message, text: str, markup=None):
    try:
        return await msg.answer(text, reply_markup=markup)
    except Exception as e:
        if markup is not None and "style" in str(e).lower():
            return await msg.answer(text, reply_markup=_strip_kb_styles(markup))
        log.warning("safe_answer failed: %r", e)
        raise


def safe_edit(cb, text, markup):
    async def go():
        try:
            await cb.message.edit_text(text, reply_markup=markup)
            return
        except Exception as e:
            es = str(e).lower()
            if "message is not modified" in es:
                return
            if markup is not None and "style" in es:
                try:
                    await cb.message.edit_text(text, reply_markup=_strip_kb_styles(markup))
                    return
                except Exception:
                    pass
            log.debug("edit_text fallback to answer (%r)", e)
        try:
            await safe_answer(cb.message, text, markup)
        except Exception as e2:
            log.error("safe_edit answer failed for user %s: %r", cb.from_user.id if cb.from_user else "?", e2)
    return go()


# ───────────────────────── Bot handlers ─────────────────────────
bot = None
dp = Dispatcher()


def admin_kb():
    return kb([B("➕ کانال تلگرام", "adm:chan", style="success"), B("➕ مخزن گیت‌هاب", "adm:git", style="success")],
              [B("📋 مدیریت منابع", "adm:src", style="primary"), B("📊 آمار جامع", "adm:stats", style="primary")],
              [B("🛰 نقشه مسیر ترافیک‌ها", "adm:traffic", style="primary")],
              [B("📢 پیام همگانی", "adm:bc"), B("💎 اعطای پریمیوم", "adm:grant"), B("👑 اعطای لجند", "adm:grant_leg")],
              [B("🎁 پریمیوم همگانی", "adm:grantall", style="success"), B("👑 لجند همگانی", "adm:grantall_leg", style="primary")],
              [B("🔄 تست فوری همه", "adm:test", style="danger"), B("♻️ تست مجدد مرده‌ها", "cfg:revive")],
              [B("📋 گزارش تست", "cfg:rep_t", style="primary"), B("📡 گزارش جمع‌آوری", "cfg:rep_c", style="primary")],
              [B("🗑 حذف همهٔ کانفیگ‌ها", "adm:wipe", style="danger")],
              [B("⚙️ تنظیمات تست (بازه سرعت / سایت هدف)", "cfg:open", style="success")])


@dp.message(CommandStart())
async def start(m: Message):
    uid = m.from_user.id
    new = get_user(uid) is None
    if new:
        ref = None
        parts = (m.text or "").split()
        if len(parts) > 1 and parts[1].startswith("ref_"):
            try:
                ref = int(parts[1][4:])
            except ValueError:
                pass
        dl = "fa" if (m.from_user.language_code or "").startswith("fa") else "en"
        q("INSERT INTO users(id,name,lang,joined,ref_by) VALUES(?,?,?,?,?)", (uid, m.from_user.full_name, dl, int(time.time()), ref))
        if ref and ref != uid and get_user(ref):
            q("UPDATE users SET bonus=bonus+2 WHERE id=?", (ref,))
            try:
                await bot.send_message(ref, "🎉 <b>تبریک! یک دوست با لینک دعوت شما عضو شد و +۲ کانفیگ روزانه دائمی هدیه گرفتید!</b> 🎁")
            except Exception:
                pass
        LANG.pop(uid, None)
        await safe_answer(m, TX["fa"]["choose_lang"], kb([B("🇮🇷 فارسی", "setlang:fa", style="success"), B("🇬🇧 English", "setlang:en", style="primary")]))
        return
    STATE.pop(uid, None)
    await safe_answer(m, T(uid, "welcome", name=html.escape(m.from_user.first_name or "دوست من")), main_menu(uid))
    asyncio.create_task(send_fx_sticker(m, "welcome"))


@dp.message(Command("ping"))
async def cmd_ping(m: Message):
    t0 = time.time()
    sent = await m.answer("🏓 Ping...")
    ms = round((time.time() - t0) * 1000)
    try:
        await sent.edit_text(f"🏓 <b>Pong!</b>\n⚡️ <b>{ms} ms</b>")
    except Exception:
        pass


@dp.message(Command("stats"), F.from_user.id.in_(ADMIN_IDS))
async def stats_cmd(m: Message):
    rows = q("SELECT * FROM scan_log WHERE id IN (SELECT MAX(id) FROM scan_log GROUP BY src) ORDER BY new DESC, links DESC")
    if not rows:
        await m.answer("هنوز اسکنی ذخیره نشده.")
        return
    out = ["📊 <b>آخرین اسکن هر منبع</b>"]
    for r in rows:
        ty = json.loads(r["types"] or "{}")
        ts = datetime.fromtimestamp(r["t"], TZ).strftime("%m-%d %H:%M")
        out.append(f"{'✅' if r['ok'] else '❌'} <code>{html.escape(r['src'])}</code> · {ts} · پنجره {r['window_h']:g}س\n"
                   f"    {r['msgs']} پیام · {r['links']} لینک · 🆕 {r['new']} · پنجره: {r['win']} (زنده {r['win_alive']})"
                   + (("\n    " + " · ".join(f"{k} {v}" for k, v in ty.items())) if ty else ""))
    await notify_admin("\n".join(out), "stats")


@dp.message(Command("admin"), F.from_user.id.in_(ADMIN_IDS))
async def admin(m: Message):
    STATE.pop(m.from_user.id, None)
    await safe_answer(m, "🛠 <b>پنل مدیریت پیشرفته ربات</b>\nیکی از بخش‌های زیر را انتخاب کنید 👇", admin_kb())


@dp.callback_query(F.data.startswith("setlang:"))
async def setlang(cb: CallbackQuery):
    uid, lg = cb.from_user.id, cb.data.split(":")[1]
    ack(cb, "✅")
    q("UPDATE users SET lang=? WHERE id=?", (lg, uid))
    LANG[uid] = lg
    await safe_edit(cb, T(uid, "welcome", name=html.escape(cb.from_user.first_name or "Friend")), main_menu(uid))
    asyncio.create_task(send_fx_sticker(cb.message, "welcome"))


@dp.callback_query(F.data == "lang")
async def lang_pick(cb: CallbackQuery):
    ack(cb)
    await safe_edit(cb, TX["fa"]["choose_lang"], kb([B("🇮🇷 فارسی", "setlang:fa", style="success"), B("🇬🇧 English", "setlang:en", style="primary")],
                                                    [B(T(cb.from_user.id, "b_back"), "menu", style="danger")]))


@dp.callback_query(F.data == "menu")
async def menu(cb: CallbackQuery):
    STATE.pop(cb.from_user.id, None)
    ack(cb)
    await safe_edit(cb, T(cb.from_user.id, "menu"), main_menu(cb.from_user.id))


_INFLIGHT = set()
LAST_CFG_MSG = {}   # user_id -> (chat_id, message_id) of the last config message sent to that user


@dp.callback_query(F.data.startswith("get:"))
async def get_cfg(cb: CallbackQuery):
    if cb.from_user.id in _INFLIGHT:
        ack(cb, "⏳ در حال آماده‌سازی کانفیگ...")
        return
    _INFLIGHT.add(cb.from_user.id)
    try:
        await _get_cfg(cb)
    except Exception as e:
        log.error("خطا در ارسال کانفیگ به کاربر %d: %r", cb.from_user.id, e)
    finally:
        _INFLIGHT.discard(cb.from_user.id)


async def _get_cfg(cb: CallbackQuery):
    uid, tier = cb.from_user.id, cb.data.split(":")[1]
    if not get_user(uid):
        q("INSERT OR IGNORE INTO users(id,name,lang,joined) VALUES(?,?,?,?)",
          (uid, cb.from_user.full_name or str(uid), "fa", int(time.time())))
    if tier == "gemini" and user_rank(uid) != "legend":
        ack(cb, "👑 مخصوص مشترکین رنک لجند (Legend)")
        STATE[uid] = "wait_receipt:legend"
        log.info("👤 USER ID: %d | کاربر غیرلجند روی کانفیگ جمنای زد -> نمایش صفحه خرید اشتراک لجند", uid)
        await safe_edit(cb, T(uid, "need_legend") + "\n\n" + buy_text_for(uid, "legend"), buy_kb(uid, "legend"))
        return
    if tier == "premium" and not is_premium(uid):
        ack(cb, "💎 مخصوص مشترکین پریمیوم و لجند")
        STATE[uid] = "wait_receipt"
        log.info("👤 USER ID: %d | کاربر رایگان روی کانفیگ پریمیوم زد -> نمایش صفحه خرید اشتراک", uid)
        await safe_edit(cb, buy_text_for(uid), buy_kb(uid))
        return
    fl, pl = limits(uid)
    fu, pu = used(uid)
    if tier == "gemini":
        u_, l_ = used_gemini(uid), gemini_limit(uid)
    elif tier == "free":
        u_, l_ = fu, fl
    else:
        u_, l_ = pu, pl
    if uid not in ADMIN_IDS and u_ >= l_:
        ack(cb, "⛔️ سهمیه امروز تمام شد")
        log.info("👤 USER ID: %d | اتمام سهمیه %s (%d/%d)", uid, tier, u_, l_)
        if tier == "free":
            _qkb = kb([B(T(uid, "b_buy"), "buy", style="primary"), B(T(uid, "b_ref"), "ref", style="success")],
                      [B(T(uid, "b_back"), "menu", style="danger")])
            q_key = "quota_free"
        elif tier == "gemini":
            _qkb = kb([B(T(uid, "b_prem"), "get:premium", style="primary"), B(T(uid, "b_free"), "get:free", style="success")],
                      [B(T(uid, "b_back"), "menu", style="danger")])
            q_key = "quota_gemini"
        else:
            _qkb = kb([B(T(uid, "b_buy"), "buy:legend", style="primary"), B(T(uid, "b_free"), "get:free", style="success")],
                      [B(T(uid, "b_back"), "menu", style="danger")])
            q_key = "quota_prem"
        await safe_edit(cb, T(uid, q_key, used=u_, lim=l_), _qkb)
        return
    ack(cb, "⚡️")
    need_wait_msg = (get_set("deliver_test") == "1" and not _benchmark_running())
    wait = None
    if need_wait_msg:
        try:
            wait = await safe_answer(cb.message, T(uid, "searching"))
        except Exception:
            wait = None
    cfg = await deliver(uid, tier)
    if wait is not None:
        try:
            await wait.delete()
        except Exception:
            pass
    if not cfg:
        log.warning("👤 USER ID: %d | کانفیگ سالمی در بخش %s برای تحویل یافت نشد (یا همه کانفیگ‌ها قبلاً به این کاربر داده شده)", uid, tier)
        await safe_answer(cb.message, T(uid, "none"), back_kb(uid))
        return
    col = "gemini_cnt" if tier == "gemini" else ("free_cnt" if tier == "free" else "prem_cnt")
    q("INSERT OR IGNORE INTO usage(user_id,day) VALUES(?,?)", (uid, today()))
    q(f"UPDATE usage SET {col}=COALESCE({col},0)+1 WHERE user_id=? AND day=?", (uid, today()))
    r_fresh = q("SELECT ping, gemini_ping, speed FROM configs WHERE id=?", (cfg["id"],), one=True)
    if tier == "gemini":
        ping = (r_fresh["gemini_ping"] if r_fresh and r_fresh["gemini_ping"] is not None else (r_fresh["ping"] if r_fresh else cfg["ping"])) or "—"
    else:
        ping = (r_fresh["ping"] if r_fresh and r_fresh["ping"] is not None else cfg["ping"]) or "—"
    speed_val = r_fresh["speed"] if r_fresh and r_fresh["speed"] is not None else cfg["speed"]
    speed = speed_val if speed_val is not None else "—"
    proto_str = (cfg["proto"] or "vless").upper()
    lg = lang(uid)
    left_cnt = "♾ (ادمین)" if uid in ADMIN_IDS else max(0, l_ - u_ - 1)
    em_icon = "✨" if tier == "gemini" else ("💎" if tier == "premium" else "🟢")
    _new_msg = await safe_answer(
        cb.message,
        T(uid, "cfg", emoji=em_icon, tier=T(uid, tier),
          link=html.escape(rename_link(cfg["link"], make_name(cfg, tier, ping, speed, uid))),
          ping=ping, speed=speed, left=left_cnt, bars=speed_bars(speed_val),
          proto=proto_str, badge=cfg_badge(ping, speed_val, lg)),
        kb([B(T(uid, "b_more"), f"get:{tier}", style="success"), B(T(uid, "b_tut"), "tut", style="primary")],
           [B(T(uid, "b_back"), "menu", style="danger")])
    )
    # the previous config message is deleted, only the newest one stays in the chat
    _old = LAST_CFG_MSG.get(uid)
    LAST_CFG_MSG[uid] = (_new_msg.chat.id, _new_msg.message_id)
    if _old and _old != LAST_CFG_MSG[uid]:
        try:
            await bot.delete_message(_old[0], _old[1])
        except Exception as e:
            log.debug("delete old config msg: %r", e)
    log.info("👤 USER ID: %d | ✅ تحویل فوری کانفیگ %s (#%d | پینگ=%sms | سرعت=%s)", uid, tier, cfg["id"], ping, speed)
    asyncio.create_task(send_fx_sticker(cb.message, "premium" if tier == "premium" else "free"))


@dp.callback_query(F.data == "acct")
async def acct(cb: CallbackQuery):
    uid = cb.from_user.id
    ack(cb)
    u = get_user(uid)
    fl, pl = limits(uid)
    fu, pu = used(uid)
    rk = user_rank(uid)
    now = time.time()
    if rk == "legend":
        plan_str = T(uid, "plan_legend")
        leg_u = (u["legend_until"] if (u and "legend_until" in u.keys() and u["legend_until"]) else 0)
        exp = "♾ (ادمین)" if (uid in ADMIN_IDS and leg_u <= now) else (datetime.fromtimestamp(leg_u, TZ).strftime("%Y-%m-%d") if leg_u > now else T(uid, "never"))
    elif rk == "premium":
        plan_str = T(uid, "plan_prem")
        exp = datetime.fromtimestamp(u["premium_until"], TZ).strftime("%Y-%m-%d") if (u and u["premium_until"] > now) else T(uid, "never")
    else:
        plan_str = T(uid, "plan_free")
        exp = T(uid, "never")
    inv = q("SELECT COUNT(*) c FROM users WHERE ref_by=?", (uid,), one=True)["c"]
    bonus = u["bonus"] if u else 0
    await safe_edit(cb, T(uid, "acct", id=uid, plan=plan_str, exp=exp,
                          fu=fu, fl=fl, pu=pu, pl=pl, inv=inv, bonus=bonus),
                    kb([B(T(uid, "b_buy"), "buy", style="primary"), B(T(uid, "b_ref"), "ref", style="success")],
                       [B(T(uid, "b_back"), "menu", style="danger")]))


@dp.callback_query(F.data == "status")
async def status(cb: CallbackQuery):
    uid = cb.from_user.id
    ack(cb, "🛰")
    c = cached_cfg_counts()
    agg = q("SELECT MIN(CASE WHEN ping>0 THEN ping END) min_p, AVG(CASE WHEN ping>0 THEN ping END) avg_p, MAX(speed) max_s "
            "FROM configs WHERE status IN ('free','premium')", one=True)
    p_rows = q("SELECT UPPER(proto) p, COUNT(*) c FROM configs WHERE status IN ('free','premium') GROUP BY proto ORDER BY c DESC")
    protos = " • ".join(f"{r['p']} ({r['c']})" for r in p_rows) if p_rows else "VLESS • VMess • Trojan • SS"
    min_pg = int(agg["min_p"]) if agg and agg["min_p"] is not None else "—"
    avg_pg = int(round(agg["avg_p"])) if agg and agg["avg_p"] is not None else "—"
    max_sp = round(float(agg["max_s"]), 1) if agg and agg["max_s"] is not None else "—"
    await safe_edit(cb, T(uid, "status", free=c.get("free", 0), prem=c.get("premium", 0),
                          max_sp=max_sp, min_pg=min_pg, avg_pg=avg_pg, protos=protos),
                    kb([B("🔄 بروزرسانی رادار", "status", style="primary"), B(T(uid, "b_free"), "get:free", style="success")],
                       [B(T(uid, "b_back"), "menu", style="danger")]))


def buy_kb(uid, sel_rank=None):
    p_price = (get_set("prem_price") or "50,000 تومان").strip()
    l_price = (get_set("legend_price") or "90,000 تومان").strip()
    p_mark = "✅ " if sel_rank == "premium" else "💎 "
    l_mark = "✅ " if sel_rank == "legend" else "👑 "
    if lang(uid) == "en":
        return kb(
            [B(f"{p_mark}Premium ({p_price})", "buy:premium", style="primary"),
             B(f"{l_mark}Legend ({l_price})", "buy:legend", style="success")],
            [B(T(uid, "b_back"), "menu", style="danger")]
        )
    return kb(
        [B(f"{p_mark}اشتراک پریمیوم ({p_price})", "buy:premium", style="primary"),
         B(f"{l_mark}اشتراک لجند ({l_price})", "buy:legend", style="success")],
        [B(T(uid, "b_back"), "menu", style="danger")]
    )


def buy_text_for(uid, sel_rank=None):
    p_price = html.escape(get_set("prem_price") or "50,000 تومان")
    l_price = html.escape(get_set("legend_price") or "90,000 تومان")
    card = html.escape(get_set("card_number") or "6037-9975-0000-0000")
    if lang(uid) == "en":
        sel_note = ""
        if sel_rank == "legend":
            sel_note = f"\n🎯 <b>Selected Plan:</b> 👑 <b>Legend ({LEGEND_FREE_DAILY} Free + {LEGEND_PREM_DAILY} Premium/day + Access to Gemini Config ✨) — {l_price}</b>\n"
        elif sel_rank == "premium":
            sel_note = f"\n🎯 <b>Selected Plan:</b> 💎 <b>Premium ({PREM_FREE_DAILY} Free + {PREM_PREM_DAILY} Premium/day) — {p_price}</b>\n"
        return (
            "🛒 <b>Buy Subscription</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"💎 <b>Premium Rank:</b>\n"
            f"   • Daily Quota: <b>{PREM_FREE_DAILY} Free Configs + {PREM_PREM_DAILY} Premium Configs</b>\n"
            f"   • Price: <b>{p_price}</b>\n\n"
            f"👑 <b>Legend Rank:</b>\n"
            f"   • Daily Quota: <b>{LEGEND_FREE_DAILY} Free Configs + {LEGEND_PREM_DAILY} Premium Configs</b>\n"
            f"   • <b>Access to Gemini Config (✨)</b>\n"
            f"   • Price: <b>{l_price}</b>\n"
            f"{sel_note}\n"
            f"💳 <b>Card Number (Tap to copy):</b>\n<code>{card}</code>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📸 <b>Tap your desired rank below, transfer its amount to the card number above, and send the payment receipt as a PHOTO right here.</b>"
        )
    sel_note = ""
    if sel_rank == "legend":
        sel_note = f"\n🎯 <b>اشتراک انتخاب‌شده:</b> 👑 <b>رنک لجند (روزی {LEGEND_FREE_DAILY} رایگان + {LEGEND_PREM_DAILY} پریمیوم + دسترسی به کانفیگ جمنای ✨) — {l_price}</b>\n"
    elif sel_rank == "premium":
        sel_note = f"\n🎯 <b>اشتراک انتخاب‌شده:</b> 💎 <b>رنک پریمیوم (روزی {PREM_FREE_DAILY} رایگان + {PREM_PREM_DAILY} پریمیوم) — {p_price}</b>\n"
    return (
        "🛒 <b>خرید اشتراک</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💎 <b>اشتراک پریمیوم (Premium):</b>\n"
        f"   • سهمیه روزانه: <b>{PREM_FREE_DAILY} کانفیگ رایگان + {PREM_PREM_DAILY} کانفیگ پریمیوم</b>\n"
        f"   • مبلغ اشتراک: <b>{p_price}</b>\n\n"
        f"👑 <b>اشتراک لجند (Legend):</b>\n"
        f"   • سهمیه روزانه: <b>{LEGEND_FREE_DAILY} کانفیگ رایگان + {LEGEND_PREM_DAILY} کانفیگ پریمیوم</b>\n"
        f"   • <b>دسترسی به کانفیگ جمنای ✨</b>\n"
        f"   • مبلغ اشتراک: <b>{l_price}</b>\n"
        f"{sel_note}\n"
        f"💳 <b>شماره کارت جهت واریز (بزن روش تا کپی بشه):</b>\n<code>{card}</code>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📸 <b>لطفاً از دکمه‌های زیر اشتراک مورد نظرت رو انتخاب کن، مبلغش رو واریز کن و عکس رسید پرداخت رو همین‌جا بفرست.</b>"
    )


NPV_PENDING = []


@dp.callback_query(F.data == "npvx", F.from_user.id.in_(ADMIN_IDS))
async def npv_extract_cb(cb: CallbackQuery):
    ack(cb)
    files = list(NPV_PENDING)
    NPV_PENDING.clear()
    if not files:
        await cb.message.answer("📭 صف استخراج خالیه. اول فایل NPV بفرست.")
        return
    msg = await cb.message.answer(f"⏳ در حال استخراج {len(files)} فایل...")
    links = new = bad = skipped = 0
    for p in files:
        try:
            r = await asyncio.to_thread(npv_process, p, "admin")
        except Exception:
            log.exception("npv extract %s", p)
            bad += 1
            continue
        if r.get("skip"):
            skipped += 1
            continue
        links += r.get("links", 0)
        new += r.get("new", 0)
        if not r.get("links"):
            bad += 1
    txt = (f"✅ <b>استخراج تمام شد</b>\n📂 فایل‌ها: {len(files)}\n🔗 لینک پیدا شد: {links}\n🆕 جدید: {new}\n"
           + (f"♻️ قبلاً پردازش‌شده: {skipped}\n" if skipped else "")
           + (f"⚠️ ناموفق (قفل/مبدل): {bad}\n" if bad else "") + "\n" + npv_text())
    try:
        await msg.edit_text(txt)
    except Exception:
        await cb.message.answer(txt)


@dp.callback_query(F.data.startswith("buy"))
async def buy(cb: CallbackQuery):
    uid = cb.from_user.id
    parts = cb.data.split(":")
    sel_rank = parts[1] if len(parts) > 1 and parts[1] in ("premium", "legend") else None
    STATE[uid] = f"wait_receipt:{sel_rank}" if sel_rank else "wait_receipt"
    ack(cb, "👑 اشتراک لجند انتخاب شد — عکس رسید را بفرستید" if sel_rank == "legend" else ("💎 اشتراک پریمیوم انتخاب شد — عکس رسید را بفرستید" if sel_rank == "premium" else None))
    await safe_edit(cb, buy_text_for(uid, sel_rank), buy_kb(uid, sel_rank))


@dp.callback_query(F.data.startswith("rcp:"), F.from_user.id.in_(ADMIN_IDS))
async def rcp_cb(cb: CallbackQuery):
    parts = cb.data.split(":")
    act = parts[1]
    target_uid = int(parts[2])
    ack(cb)
    if act == "ok":
        days = int(parts[3]) if len(parts) > 3 else 30
        rank = parts[4] if len(parts) > 4 and parts[4] in ("premium", "legend") else "premium"
        grant_user_rank(target_uid, days, rank)
        r_label = "👑 لجند (Legend)" if rank == "legend" else "💎 پریمیوم (Premium)"
        log.info("👤 ADMIN [%d] APPROVED receipt (%s) for USER ID [%d] (+%d days)", cb.from_user.id, rank, target_uid, days)
        try:
            await bot.send_message(target_uid, f"🎉 <b>رسید پرداخت شما تایید شد!</b>\n{r_label} شما به مدت <b>{days} روز</b> فعال گردید 🚀")
        except Exception:
            pass
        try:
            await cb.message.edit_caption(caption=(cb.message.caption or "") + f"\n\n✅ <b>تایید شد: {r_label} ({days} روز)</b>")
        except Exception:
            await safe_answer(cb.message, f"✅ اشتراک {r_label} کاربر <code>{target_uid}</code> به مدت {days} روز فعال شد.")
    elif act == "custom":
        rank = parts[3] if len(parts) > 3 and parts[3] in ("premium", "legend") else "premium"
        r_label = "لجند 👑" if rank == "legend" else "پریمیوم 💎"
        STATE[cb.from_user.id] = f"rcp_days:{target_uid}:{rank}"
        await safe_answer(cb.message, f"🔢 تعداد روز اشتراک <b>{r_label}</b> برای کاربر <code>{target_uid}</code> را به صورت عدد بفرستید (مثلاً 30):",
                          adm_cancel_kb())
    elif act == "no":
        log.info("👤 ADMIN [%d] REJECTED receipt for USER ID [%d]", cb.from_user.id, target_uid)
        try:
            await bot.send_message(target_uid, "❌ <b>رسید ارسالی شما مورد تایید قرار نگرفت.</b>\nدر صورت نیاز با پشتیبانی در ارتباط باشید.")
        except Exception:
            pass
        try:
            await cb.message.edit_caption(caption=(cb.message.caption or "") + "\n\n❌ <b>رد شد</b>")
        except Exception:
            await safe_answer(cb.message, f"❌ رسید کاربر <code>{target_uid}</code> رد شد.")


@dp.callback_query(F.data == "tut")
async def tut(cb: CallbackQuery):
    uid = cb.from_user.id
    ack(cb)
    await safe_edit(cb, T(uid, "tut"), kb(
        [B("📱 v2rayNG (اندروید)", url="https://play.google.com/store/apps/details?id=com.v2ray.ang", style="success"),
         B("🍏 Streisand (آیفون)", url="https://apps.apple.com/app/streisand/id6450534064", style="primary")],
        [B("💻 v2rayN (ویندوز)", url="https://github.com/2dust/v2rayN", style="primary"),
         B("🛡 Hiddify (همه پلتفرم‌ها)", url="https://github.com/hiddify/hiddify-next/releases", style="success")],
        [B(T(uid, "b_back"), "menu", style="danger")]))


@dp.callback_query(F.data == "ref")
async def ref(cb: CallbackQuery):
    uid = cb.from_user.id
    ack(cb)
    if not _BOT_USERNAME["v"]:
        try:
            me = await bot.get_me()
            _BOT_USERNAME["v"] = me.username or ""
        except Exception:
            pass
    uname = _BOT_USERNAME["v"]
    n = q("SELECT COUNT(*) c FROM users WHERE ref_by=?", (uid,), one=True)["c"]
    u = get_user(uid)
    bonus = u["bonus"] if u else 0
    await safe_edit(cb, T(uid, "ref", link=f"https://t.me/{uname}?start=ref_{uid}", n=n, bonus=bonus), back_kb(uid))


@dp.callback_query(F.data == "support")
async def support(cb: CallbackQuery):
    uid = cb.from_user.id
    STATE[uid] = "support"
    ack(cb)
    await safe_edit(cb, T(uid, "support"), kb([B(T(uid, "b_cancel"), "menu", style="danger")]))


# ───────── Admin callbacks ─────────
def admin_only(cb):
    return cb.from_user.id in ADMIN_IDS


PROMPTS = {"chan": ("add_channel", "📡 یوزرنیم یا لینک کانال(ها) رو بفرست (می‌تونی چندتا رو زیر هم بفرستی، مثلاً @mychannel):"),
           "git": ("add_git", "🐙 لینک مخزن یا فایل گیت‌هاب رو بفرست:"),
           "bc": ("broadcast", "📢 پیام همگانی رو بفرست (متن، عکس، ویدیو، استیکر یا فایل):"),
           "grantall": ("grant_all:premium", "🎁 تعداد روز <b>پریمیوم 💎</b> برای <b>همهٔ کاربران</b> را به صورت عدد بفرست (۱ تا ۳۶۵۰). مثال: <code>30</code>"),
           "grantall_leg": ("grant_all:legend", "👑 تعداد روز <b>لجند (Legend) 👑</b> برای <b>همهٔ کاربران</b> را به صورت عدد بفرست (۱ تا ۳۶۵۰). مثال: <code>30</code>"),
           "grant": ("grant:premium", "💎 آیدی عددی کاربر و تعداد روز <b>پریمیوم</b> رو با فاصله بفرست. مثال:\n<code>123456789 30</code>"),
           "grant_leg": ("grant:legend", "👑 آیدی عددی کاربر و تعداد روز <b>لجند (Legend)</b> رو با فاصله بفرست. مثال:\n<code>123456789 30</code>")}


def _src_list_view():
    rows = q("SELECT id, kind, url, COALESCE(enabled,1) enabled, COALESCE(new_cnt,0) new_cnt FROM sources ORDER BY id DESC LIMIT 40")
    if not rows:
        return "📋 <b>لیست منابع</b>\n\nهیچ منبعی ثبت نشده است.", kb([B("🔙 بازگشت به پنل ادمین", "adm:home", style="danger")])
    lines = [f"📋 <b>لیست منابع ثبت‌شده ({len(rows)} مورد اخیر)</b>\nبرای حذف یا تغییر وضعیت روی دکمه‌ها بزنید:"]
    btn_rows = []
    for r in rows[:20]:
        ic = "📡" if r["kind"] == "channel" else "🐙"
        st = "✅" if r["enabled"] else "⏸"
        lines.append(f"{st} {ic} <code>{html.escape(r['url'])}</code> (🆕 {r['new_cnt']})")
        btn_rows.append([
            B(f"{st} {r['url'][:22]}", f"tglsrc:{r['id']}", style="success" if r["enabled"] else "primary"),
            B("🗑 حذف", f"delsrc:{r['id']}", style="danger")
        ])
    btn_rows.append([B("🔙 بازگشت به پنل ادمین", "adm:home", style="danger")])
    return "\n".join(lines), kb(*btn_rows)


@dp.callback_query(F.data.startswith("adm:"), F.from_user.id.in_(ADMIN_IDS))
async def adm(cb: CallbackQuery):
    act = cb.data.split(":")[1]
    ack(cb)
    if act in ("home", "cancel"):
        STATE.pop(cb.from_user.id, None)
        await safe_edit(cb, "🛠 <b>پنل مدیریت پیشرفته ربات</b>\nیکی از بخش‌های زیر را انتخاب کنید 👇", admin_kb())
    elif act in PROMPTS:
        STATE[cb.from_user.id], text = PROMPTS[act]
        await safe_answer(cb.message, text, adm_cancel_kb())
    elif act == "gaok":
        parts = cb.data.split(":")
        try:
            days = int(parts[2])
            rank = parts[3] if len(parts) > 3 and parts[3] in ("premium", "legend") else "premium"
            assert 1 <= days <= 3650
        except Exception:
            await safe_answer(cb.message, "❌ تعداد روز نامعتبر است.", admin_kb())
            return
        ids = [r["id"] for r in q("SELECT id FROM users")]
        col = "legend_until" if rank == "legend" else "premium_until"
        q(f"UPDATE users SET {col} = MAX(COALESCE({col},0), ?) + ? WHERE 1=1", (int(time.time()), days * 86400))
        r_fa = "لجند 👑" if rank == "legend" else "پریمیوم 💎"
        r_en = "Legend 👑" if rank == "legend" else "Premium 💎"
        log.info("ADMIN [%d] granted %d days %s to ALL users (%d users)", cb.from_user.id, days, rank, len(ids))

        async def _notify_all():
            for i in ids:
                try:
                    if lang(i) == "en":
                        await bot.send_message(i, f"🎁 <b>You received {days} days of {r_en}!</b> 🎉")
                    else:
                        await bot.send_message(i, f"🎁 <b>اشتراک {r_fa} به مدت {days} روز برای همهٔ کاربران فعال شد!</b> 🎉")
                except Exception:
                    pass
                await asyncio.sleep(0.05)
        spawn(_notify_all())
        await safe_edit(cb, f"✅ <b>{days} روز اشتراک {r_fa} به {len(ids)} کاربر داده شد.</b>\n📨 پیام اطلاع‌رسانی در حال ارسال به کاربران است…",
                        kb([B("🔙 بازگشت به پنل ادمین", "adm:home", style="primary")]))
    elif act == "stats":
        c = cached_cfg_counts()
        now_t = time.time()
        users = q("SELECT COUNT(*) c FROM users", one=True)["c"]
        prem = q("SELECT COUNT(*) c FROM users WHERE premium_until>? AND COALESCE(legend_until,0)<=?", (now_t, now_t), one=True)["c"]
        leg = q("SELECT COUNT(*) c FROM users WHERE COALESCE(legend_until,0)>?", (now_t,), one=True)["c"]
        srcs = q("SELECT COUNT(*) c FROM sources", one=True)["c"]
        last_ok = q("SELECT COUNT(*) c FROM configs WHERE status IN ('free','premium') AND COALESCE(fails,0)=0", one=True)["c"]
        await safe_edit(cb, f"📊 <b>آمار لحظه‌ای ربات</b>\n━━━━━━━━━━━━━━\n"
                            f"👥 کل کاربران: <b>{users}</b>\n💎 مشترکین پریمیوم: <b>{prem}</b>\n👑 مشترکین لجند: <b>{leg}</b>\n🔗 منابع ثبت‌شده: <b>{srcs}</b>\n━━━━━━━━━━━━━━\n"
                            f"🟢 کانفیگ رایگان: <b>{c.get('free', 0)}</b>\n💎 کانفیگ پریمیوم: <b>{c.get('premium', 0)}</b>\n"
                            f"✅ سالم در آخرین تست (بدون خطا): <b>{last_ok}</b>\n"
                            f"🆕 تست‌نشده: <b>{c.get('new', 0)}</b>\n💀 مرده: <b>{c.get('dead', 0)}</b>",
                        kb([B("🔄 بروزرسانی", "adm:stats", style="primary")], [B("🔙 بازگشت", "adm:home", style="danger")]))
    elif act == "traffic":
        tmap = traffic_map()
        lines = ["🛰 <b>نقشه لحظه‌ای مسیر ترافیک‌ها</b>", "━━━━━━━━━━━━━━"]
        for item in tmap:
            lines.append(f"{item['icon']} <b>{html.escape(item['title'])}</b>\n"
                         f"   • مسیر عبور: <code>{html.escape(item['via'])}</code>\n"
                         f"   • حالت/پروتکل: {html.escape(item['mode'])}\n"
                         f"   • مقصد: <code>{html.escape(item['dest'])}</code>\n"
                         f"   • وضعیت: {html.escape(item['status'])}")
        await safe_edit(cb, "\n".join(lines), kb([B("🔄 بروزرسانی نقشه", "adm:traffic", style="primary")], [B("🔙 بازگشت", "adm:home", style="danger")]))
    elif act == "src":
        txt, markup = _src_list_view()
        await safe_edit(cb, txt, markup)
    elif act == "test":
        q("UPDATE configs SET status='new', fails=0 WHERE status IN ('free','premium','out') OR (status='dead' AND link!='')")
        started = start_job("test")
        await safe_answer(cb.message, "🔄 همه کانفیگ‌ها صف شدن و تست شروع شد." if started else "🔄 همه صف شدن ولی موتور آماده نیست.",
                          kb([B("🔙 بازگشت به پنل ادمین", "adm:home", style="primary")]))
    elif act == "wipe":
        await safe_edit(cb, "⚠️ <b>آیا مطمئن هستید؟</b>\nهمهٔ کانفیگ‌ها (رایگان، پریمیوم، مرده، تست‌نشده) حذف می‌شوند.",
                        kb([B("🗑 بله، همه رو حذف کن", "adm:wipe_yes", style="danger"), B("❌ انصراف", "adm:home", style="success")]))
    elif act == "wipe_yes":
        n_del = wipe_configs()
        await safe_edit(cb, f"🗑 <b>{n_del} کانفیگ با موفقیت حذف شد.</b>", kb([B("🔙 بازگشت به پنل ادمین", "adm:home", style="primary")]))
    elif act == "wipe_no":
        await safe_edit(cb, "🛠 <b>پنل مدیریت پیشرفته ربات</b>", admin_kb())


@dp.callback_query(F.data.startswith("tglsrc:"), F.from_user.id.in_(ADMIN_IDS))
async def tglsrc(cb: CallbackQuery):
    sid = int(cb.data.split(":")[1])
    r = q("SELECT COALESCE(enabled,1) enabled FROM sources WHERE id=?", (sid,), one=True)
    if r:
        toggle_source(sid, 0 if r["enabled"] else 1)
    ack(cb, "وضعیت تغییر کرد")
    txt, markup = _src_list_view()
    await safe_edit(cb, txt, markup)


@dp.callback_query(F.data.startswith("delsrc:"), F.from_user.id.in_(ADMIN_IDS))
async def delsrc(cb: CallbackQuery):
    q("DELETE FROM sources WHERE id=?", (int(cb.data.split(":")[1]),))
    ack(cb, "🗑 حذف شد")
    txt, markup = _src_list_view()
    await safe_edit(cb, txt, markup)


# ───────── Admin: test settings ─────────
TGT_EMOJI = {"instagram": "📸", "youtube": "▶️", "google": "🔎", "telegram": "✈️", "cloudflare": "☁️", "x": "🐦",
             "whatsapp": "💬", "netflix": "🎬", "spotify": "🎧", "chatgpt": "🤖", "github": "🐙", "tiktok": "🎵"}


def cfg_text():
    fmin, fmax, pmin, pping = tiers()
    un, mode = unit_name(), test_mode()
    fping = fnum("free_ping", 0)
    t = get_set("target")
    name = TARGETS[t][0] if t in TARGETS else "Custom: " + get_set("target_url")
    surl = get_set("speed_url").strip()
    size = html.escape(surl) if surl else get_set("speed_mb") + " MB"
    pg = lambda v: "بدون محدودیت" if v <= 0 else f"{v:g} ms"
    lines = [f"⚙️ <b>تنظیمات تست</b>\n━━━━━━━━━━━━━━",
             f"🧪 نوع تست: <b>{MODE_FA[mode]}</b>",
             f"🎯 سایت هدف: <b>{html.escape(name)}</b>"]
    if mode != "ping":
        lines += [f"📏 دانلود تست سرعت: <b>{size}</b>", f"🔁 واحد سرعت: <b>{un}</b>"]
    lines.append("━━━━━━━━━━━━━━")
    f_txt = []
    p_txt = []
    if mode != "ping":
        f_txt.append(f"سرعت از <b>{u_show(fmin)}</b> تا <b>{u_show(fmax)}</b> {un}")
        p_txt.append(f"سرعت از <b>{u_show(pmin)}</b> {un} به بالا")
    if mode != "speed":
        f_txt.append(f"پینگ حداکثر <b>{pg(fping)}</b>")
        p_txt.append(f"پینگ حداکثر <b>{pg(pping)}</b>")
    lines.append("🟢 رایگان: " + "، ".join(f_txt))
    lines.append("💎 پریمیوم: " + "، ".join(p_txt))
    if mode != "ping":
        lines.append(f"🐌 کمتر از <b>{u_show(fmin)}</b> {un}: حذف می‌شه")
    lines.append("⚪️ خارج از بازه‌ها: کنار گذاشته می‌شه (حذف نمی‌شه)")
    dt_on = get_set("deliver_test") == "1"
    dt_cnt = deliver_test_count()
    lines.append("━━━━━━━━━━━━━━")
    lines.append(f"🔎 تست قبل از تحویل به کاربر: <b>{'روشن ✅' if dt_on else 'خاموش ❌ (تحویل آنی)'}</b>")
    if dt_on:
        lines.append(f"🔢 تعداد کانفیگ تست‌شونده موقع تحویل: <b>{dt_cnt} عدد</b>")
    lines.append("📦 اولویت تحویل: <b>۱) سالم‌های بنچمارک آخر ← ۲) سالم‌های بنچمارک‌های قبلی</b>\n\n👇 برای تغییر، دکمه رو بزن")
    return "\n".join(lines)


def cfg_kb():
    cur = get_set("target")
    rows = [[B("🟢 حداقل رایگان", "cfg:set:free_min", style="success"), B("🟢 حداکثر رایگان", "cfg:set:free_max", style="success")],
            [B("💎 شروع پریمیوم", "cfg:set:prem_min", style="primary"), B("💎 حداکثر پینگ", "cfg:set:prem_ping", style="primary")],
            [B(f"📏 حجم تست: {get_set('speed_mb')} MB", "cfg:set:speed_mb"), B(f"🔁 واحد: {unit_name()}", "cfg:unit")]]
    dt_on = get_set("deliver_test") == "1"
    rows.insert(0, [B(f"🔎 تست موقع تحویل: {'روشن ✅' if dt_on else 'خاموش ❌'}", "cfg:deliv_toggle", style="success" if dt_on else "primary"),
                    B(f"🔢 تعداد تست تحویل: {deliver_test_count()} تا", "cfg:set:deliver_test_cnt", style="primary")])
    rows.insert(0, [B(f"🧪 نوع تست: {MODE_FA[test_mode()]}", "cfg:mode", style="primary")])
    rows.insert(2, [B("🟢 حداکثر پینگ رایگان", "cfg:set:free_ping", style="success")])
    keys = list(TARGETS)
    for i in range(0, len(keys), 3):
        rows.append([B(("✅ " if k == cur else TGT_EMOJI.get(k, "🌐") + " ") + TARGETS[k][0], f"cfg:tgt:{k}") for k in keys[i:i + 3]])
    rows.append([B("✏️ آدرس دلخواه" + (" ✅" if cur == "custom" else ""), "cfg:set:target_url"), B("🚀 آدرس تست سرعت", "cfg:set:speed_url")])
    rows.append([B("📋 گزارش تست", "cfg:rep_t", style="primary"), B("📡 گزارش جمع‌آوری", "cfg:rep_c", style="primary")])
    rows.append([B("🔙 بازگشت", "cfg:back", style="danger")])
    return kb(*rows)


def unit_hint(k):
    un = unit_name()
    return {"free_min": f"{un} (مثلا {u_show(0.1)})", "free_max": f"{un} (مثلا {u_show(0.6)})",
            "prem_min": f"{un} (مثلا {u_show(0.6)})", "prem_ping": "میلی‌ثانیه (مثلا 600)",
            "free_ping": "میلی‌ثانیه (مثلا 1500) — 0 = بدون محدودیت", "speed_mb": "حجم دانلود تست به مگابایت (بین 0.01 تا 100، مثلا 2)", "target_url": "آدرس کامل https://...",
            "deliver_test_cnt": "تعداد کانفیگ برای تست قبل از تحویل به کاربر (عددی بین 1 تا 20، مثلاً 3)",
            "speed_url": "آدرس فایل دانلود https://...   (برای برگشت به پیش‌فرض بفرست: -)"}.get(k, "")


@dp.callback_query(F.data.startswith("cfg:"), F.from_user.id.in_(ADMIN_IDS))
async def cfg_cb(cb: CallbackQuery):
    parts = cb.data.split(":")
    act = parts[1]
    await cb.answer()
    if act == "open":
        STATE.pop(cb.from_user.id, None)
        await safe_edit(cb, cfg_text(), cfg_kb())
    elif act == "back":
        STATE.pop(cb.from_user.id, None)
        await safe_edit(cb, "🛠 <b>پنل مدیریت پیشرفته ربات</b>", admin_kb())
    elif act == "tgt":
        set_set("target", parts[2])
        await safe_edit(cb, cfg_text(), cfg_kb())
    elif act == "unit":
        set_set("unit", "mbit" if get_set("unit") == "mbyte" else "mbyte")
        await safe_edit(cb, cfg_text(), cfg_kb())
    elif act == "mode":
        order = ["both", "ping", "speed"]
        set_set("test_mode", order[(order.index(test_mode()) + 1) % 3])
        await safe_edit(cb, cfg_text(), cfg_kb())
    elif act == "deliv_toggle":
        set_set("deliver_test", "0" if get_set("deliver_test") == "1" else "1")
        await safe_edit(cb, cfg_text(), cfg_kb())
    elif act == "set":
        STATE[cb.from_user.id] = "cfgset:" + parts[2]
        await cb.message.answer(f"✏️ مقدار جدید رو بفرست — {unit_hint(parts[2])}",
                                reply_markup=kb([B("❌ انصراف", "cfg:open", style="danger")]))
    elif act == "rep_t":
        await notify_admin(html.escape(LAST_TEST["text"]) if LAST_TEST["text"] else "📋 هنوز تستی انجام نشده", "rep", 0)
    elif act == "rep_c":
        await notify_admin(collect_text() if SRC_STATS else "📡 هنوز جمع‌آوری انجام نشده", "rep", 0)
    elif act == "revive":
        n = q("SELECT COUNT(*) c FROM configs WHERE status='dead' AND link!=''", one=True)["c"]
        q("UPDATE configs SET status='new', fails=0 WHERE status='dead' AND link!=''")
        await cb.message.answer(f"♻️ {n} کانفیگ مرده برای تست مجدد صف شد. (تست بعدی ازشون می‌گیره)")


@dp.message(F.from_user.id.in_(ADMIN_IDS), F.text, lambda m: str(STATE.get(m.from_user.id, "")).startswith("cfgset:"))
async def cfg_value(m: Message):
    key = STATE.get(m.from_user.id, "").split(":", 1)[1]
    v = (m.text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789."))
    if key in ("target_url", "speed_url"):
        if key == "speed_url" and v == "-":
            set_set("speed_url", "")
        elif not v.startswith("http"):
            await m.answer("❌ آدرس باید با http شروع بشه (دوباره بفرست یا انصراف بزن):",
                           reply_markup=kb([B("❌ انصراف", "cfg:open", style="danger")]))
            return
        else:
            set_set(key, v)
            if key == "target_url":
                set_set("target", "custom")
    else:
        try:
            x = float(v.replace(",", "."))
            assert x > 0 if key == "speed_mb" else x >= 0
        except Exception:
            await m.answer("❌ فقط عدد معتبر بفرست (دوباره تلاش کن یا انصراف بزن):",
                           reply_markup=kb([B("❌ انصراف", "cfg:open", style="danger")]))
            return
        if key == "speed_mb":
            x = min(max(x, 0.01), 100.0)
        elif key == "deliver_test_cnt":
            x = int(min(max(round(x), 1), 20))
        elif key not in ("prem_ping", "free_ping"):
            x = round(u_parse(x), 4)
        set_set(key, x)
    STATE.pop(m.from_user.id, None)
    await m.answer(cfg_text(), reply_markup=cfg_kb())


STK_LAST = {}


def _stk_menu_text():
    auto_on = get_set("auto_sticker") != "0"
    return (
        "🎭 <b>مدیریت استیکرها و افکت‌های متحرک ربات</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"✨ استیکر متحرک خودکار تلگرام (🎉 / 🚀 / 💎): <b>{'روشن ✅' if auto_on else 'خاموش ❌'}</b>\n"
        f"👋 استیکر اختصاصی خوشامدگویی: <b>{'تنظیم شده ✅' if get_set('sticker_welcome') else 'پیش‌فرض متحرک 🎉'}</b>\n"
        f"🚀 استیکر اختصاصی تحویل کانفیگ: <b>{'تنظیم شده ✅' if get_set('sticker_ok') else 'پیش‌فرض متحرک 🚀'}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "💡 <i>برای گذاشتن استیکر دلخواه، کافیست هر استیکری دوست داری برای ربات بفرستی و بعد جایگاهش رو انتخاب کنی!</i>"
    )


def _stk_menu_kb():
    auto_on = get_set("auto_sticker") != "0"
    return kb(
        [B(f"✨ استیکر متحرک خودکار: {'روشن ✅' if auto_on else 'خاموش ❌'}", "stk:auto", style="success" if auto_on else "primary")],
        [B("🗑 پاک کردن استیکرهای اختصاصی", "stk:off", style="danger")],
        [B("🔙 بازگشت به پنل ادمین", "adm:home", style="primary")]
    )


@dp.message(F.sticker, F.from_user.id.in_(ADMIN_IDS), lambda m: not m.reply_to_message and STATE.get(m.from_user.id) != "broadcast")
async def sticker_id(m: Message):
    STK_LAST[m.from_user.id] = m.sticker.file_id
    await m.answer("🎭 <b>این استیکر رو برای کجا بذارم؟</b>\n\n🆔 <code>" + m.sticker.file_id + "</code>",
                   reply_markup=kb([B("👋 استیکر خوشامد", "stk:welcome", style="success"), B("🚀 استیکر تحویل کانفیگ", "stk:ok", style="primary")],
                                   [B("🗑 حذف استیکرهای اختصاصی", "stk:off", style="danger")],
                                   [B("🔙 بازگشت به پنل ادمین", "adm:home", style="primary")]))


@dp.callback_query(F.data.startswith("stk:"), F.from_user.id.in_(ADMIN_IDS))
async def stk_cb(cb: CallbackQuery):
    act = cb.data.split(":")[1]
    await cb.answer()
    if act == "help":
        await safe_edit(cb, _stk_menu_text(), _stk_menu_kb())
    elif act == "auto":
        cur = get_set("auto_sticker") != "0"
        set_set("auto_sticker", "0" if cur else "1")
        await safe_edit(cb, _stk_menu_text(), _stk_menu_kb())
    elif act == "off":
        set_set("sticker_welcome", "")
        set_set("sticker_ok", "")
        await safe_edit(cb, _stk_menu_text(), _stk_menu_kb())
    else:
        fid = STK_LAST.get(cb.from_user.id)
        if not fid:
            await cb.message.answer("❌ اول یک استیکر در چت بفرست و بعد روی دکمه بزن!")
            return
        set_set("sticker_welcome" if act == "welcome" else "sticker_ok", fid)
        await safe_edit(cb, "✅ <b>استیکر ذخیره شد!</b>\n\n" + _stk_menu_text(), _stk_menu_kb())


# ───────── Terminal Activity Logger (logs every user action with ID) ─────────
ACTION_NAMES = {
    "get:free": "دریافت کانفیگ رایگان",
    "get:premium": "دریافت کانفیگ پریمیوم",
    "get:gemini": "دریافت کانفیگ جمنای (ویژه لجند)",
    "acct": "مشاهده حساب کاربری",
    "status": "مشاهده وضعیت سرورها",
    "buy": "ورود به بخش خرید اشتراک",
    "buy:premium": "انتخاب اشتراک پریمیوم",
    "buy:legend": "انتخاب اشتراک لجند",
    "tut": "مشاهده آموزش اتصال",
    "ref": "مشاهده لینک دعوت دوستان",
    "support": "ورود به بخش پشتیبانی",
    "lang": "تغییر زبان",
    "menu": "بازگشت به منوی اصلی",
}


@dp.message.outer_middleware()
async def _log_msg_mw(handler, event: Message, data: dict):
    try:
        u = event.from_user
        uid = u.id if u else 0
        uname = f"@{u.username}" if (u and u.username) else "-"
        fname = (u.full_name if u else "") or "-"
        st = STATE.get(uid, "")
        if event.text:
            act = f"متن/دستور: {event.text[:80]!r}"
        elif event.photo:
            act = "ارسال عکس" + (" (رسید خرید پریمیوم)" if st == "wait_receipt" else "")
        elif event.document:
            act = f"ارسال فایل ({event.document.file_name})"
        elif event.sticker:
            act = "ارسال استیکر"
        else:
            act = "ارسال پیام"
        if st:
            act += f" [وضعیت: {st}]"
        log.info("👤 USER ID: %d | نام: %s (%s) | کار در ربات: %s", uid, fname, uname, act)
    except Exception:
        pass
    return await handler(event, data)


@dp.callback_query.outer_middleware()
async def _log_cb_mw(handler, event: CallbackQuery, data: dict):
    try:
        u = event.from_user
        uid = u.id if u else 0
        uname = f"@{u.username}" if (u and u.username) else "-"
        fname = (u.full_name if u else "") or "-"
        cb_data = event.data or ""
        desc = ACTION_NAMES.get(cb_data, f"کلیک دکمه {cb_data}")
        log.info("👤 USER ID: %d | نام: %s (%s) | کار در ربات: %s [%s]", uid, fname, uname, desc, cb_data)
    except Exception:
        pass
    return await handler(event, data)


def st_rank_check(s):
    return s if s in ('wait_receipt:premium', 'wait_receipt:legend') else ''


async def _handle_receipt_photo(m: Message):
    uid = m.from_user.id
    st_prev = str(STATE.pop(uid, "") or "")
    sel_rank = st_prev.split(":", 1)[1] if ":" in st_rank_check(st_prev) else ""
    fid = m.photo[-1].file_id if m.photo else m.document.file_id
    p_price = get_set("prem_price") or "50,000 تومان"
    l_price = get_set("legend_price") or "90,000 تومان"
    card = get_set("card_number") or "6037-9975-0000-0000"
    uname = f"@{m.from_user.username}" if m.from_user.username else "بدون یوزرنیم"
    sel_txt = "👑 لجند (Legend)" if sel_rank == "legend" else ("💎 پریمیوم (Premium)" if sel_rank == "premium" else "مشخص‌نشده (انتخاب توسط ادمین)")
    cap_admin = (
        f"🧾 <b>رسید جدید خرید اشتراک</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"👤 کاربر: <b>{html.escape(m.from_user.full_name)}</b> ({uname})\n"
        f"🆔 آیدی عددی: <code>{uid}</code>\n"
        f"🎯 پلن انتخابی کاربر: <b>{sel_txt}</b>\n"
        f"💎 قیمت پریمیوم: <b>{html.escape(p_price)}</b> | 👑 قیمت لجند: <b>{html.escape(l_price)}</b>\n"
        f"💳 شماره کارت: <code>{html.escape(card)}</code>"
    )
    if m.caption:
        cap_admin += f"\n📝 توضیحات: {html.escape(m.caption)}"
    adm_markup = kb(
        [B("💎 تایید پریمیوم (۳۰ روز)", f"rcp:ok:{uid}:30:premium", style="primary"),
         B("👑 تایید لجند (۳۰ روز)", f"rcp:ok:{uid}:30:legend", style="success")],
        [B("🔢 روز دلخواه پریمیوم", f"rcp:custom:{uid}:premium", style="primary"),
         B("🔢 روز دلخواه لجند", f"rcp:custom:{uid}:legend", style="success")],
        [B("❌ رد کردن رسید", f"rcp:no:{uid}", style="danger")]
    )
    for _a in ADMIN_IDS:
        try:
            if m.photo:
                sent_adm = await bot.send_photo(_a, fid, caption=cap_admin, reply_markup=adm_markup)
            else:
                sent_adm = await bot.send_document(_a, fid, caption=cap_admin, reply_markup=adm_markup)
            q("INSERT OR REPLACE INTO support_map2 VALUES(?,?,?)", (_a, sent_adm.message_id, uid))
        except Exception as e:
            log.warning("Failed sending receipt to admin %s: %r", _a, e)

    price_shown = l_price if sel_rank == "legend" else p_price
    cap_user = (
        "✅ <b>تصویر رسید پرداخت شما دریافت شد و برای ادمین ارسال گردید.</b>\n"
        f"🆔 شناسه شما: <code>{uid}</code>\n"
        f"💰 مبلغ پلن: <b>{html.escape(price_shown)}</b>\n"
        "⏳ پس از بررسی توسط ادمین، اشتراک شما فعال خواهد شد 🚀"
    ) if lang(uid) == "fa" else (
        "✅ <b>Your payment receipt photo was received and sent to the admin.</b>\n"
        f"🆔 Your ID: <code>{uid}</code>\n"
        "⏳ Your premium plan will be activated once verified 🚀"
    )
    try:
        if m.photo:
            await m.answer_photo(fid, caption=cap_user, reply_markup=back_kb(uid))
        else:
            await m.answer_document(fid, caption=cap_user, reply_markup=back_kb(uid))
    except Exception:
        await m.answer(cap_user, reply_markup=back_kb(uid))

    try:
        rcp_dir = os.path.join(NOVCO_DIR, "receipts")
        os.makedirs(rcp_dir, exist_ok=True)
        local_rcp = os.path.join(rcp_dir, f"receipt_{uid}_{int(time.time())}.jpg")
        await bot.download(m.photo[-1] if m.photo else m.document, destination=local_rcp)
        if user_enabled() and TGU.get("client") and TGU["client"].is_connected():
            me_tg = await TGU["client"].get_me()
            if me_tg and me_tg.id not in ADMIN_IDS and me_tg.id != uid:
                await TGU["client"].send_file("me", local_rcp, caption=re.sub(r"<[^>]+>", "", cap_admin))
    except Exception as e:
        log.debug("local receipt save/telethon copy: %r", e)
    log.info("👤 USER ID: %d | عکس رسید خرید پریمیوم ثبت شد و برای ادمین‌ها (%s) و کاربر ارسال شد", uid, ",".join(map(str, ADMIN_IDS)))


# ───────── Message router (support / admin flows / NPV upload) ─────────
@dp.message()
async def router(m: Message):
    uid = m.from_user.id
    is_img_doc = bool(m.document and (m.document.mime_type or "").startswith("image/"))
    if (m.photo or is_img_doc) and str(STATE.get(uid, "")).startswith("wait_receipt"):
        await _handle_receipt_photo(m)
        return

    if uid in ADMIN_IDS:
        if str(STATE.get(uid, "")).startswith("rcp_days:") and m.text:
            sp_parts = str(STATE.get(uid)).split(":")
            target_uid = int(sp_parts[1])
            rank = sp_parts[2] if len(sp_parts) > 2 and sp_parts[2] in ("premium", "legend") else "premium"
            r_label = "👑 لجند (Legend)" if rank == "legend" else "💎 پریمیوم (Premium)"
            try:
                days = int((m.text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")))
                assert days > 0
                STATE.pop(uid, None)
                grant_user_rank(target_uid, days, rank)
                await bot.send_message(target_uid, f"🎉 <b>رسید پرداخت شما تایید شد!</b>\n{r_label} شما به مدت <b>{days} روز</b> فعال گردید 🚀")
                await m.reply(f"✅ اشتراک {r_label} کاربر <code>{target_uid}</code> برای {days} روز فعال شد.", reply_markup=admin_kb())
                log.info("👤 ADMIN [%d] APPROVED receipt (%s) for USER ID [%d] (+%d days)", uid, rank, target_uid, days)
            except Exception as e:
                await m.reply(f"❌ لطفاً فقط یک عدد معتبر بزرگ‌تر از صفر بفرستید: {e}", reply_markup=adm_cancel_kb())
            return

        if m.reply_to_message:
            row = q("SELECT user_id FROM support_map2 WHERE chat_id=? AND msg_id=?", (uid, m.reply_to_message.message_id), one=True)
            if row:
                try:
                    await bot.send_message(row["user_id"], T(row["user_id"], "support_reply"))
                    await m.copy_to(row["user_id"])
                    await m.reply("✅ پاسخ برای کاربر ارسال شد")
                except Exception as e:
                    await m.reply(f"❌ خطا در ارسال به کاربر: {e}")
                return

        if m.document and re.search(r"\.npv\w*$", (m.document.file_name or "").lower()) and get_set("npv") == "0":
            await m.reply("🚫 جمع‌کردن NPV خاموشه (از پنل روشنش کن). فایل دانلود نشد.")
            return
        if m.document and re.search(r"\.npv\w*$", (m.document.file_name or "").lower()):
            path = os.path.join(NOVCO_DIR, f"{int(time.time())}_{m.document.file_name}")
            await bot.download(m.document, destination=path)
            NPV_PENDING.append(path)
            await m.reply(f"📥 فایل دریافت شد — <b>{len(NPV_PENDING)}</b> فایل در صف استخراج\nهر تعداد فایل خواستی بفرست، بعد دکمهٔ «استخراج» رو بزن 👇",
                          reply_markup=kb([B(f"📤 استخراج ({len(NPV_PENDING)} فایل)", "npvx", style="success")]))
            return

        st = STATE.get(uid)
        if st in ("add_channel", "add_git"):
            res = add_sources(m.text or "")
            if not (res["added"] or res["dup"]):
                await m.reply("❌ آدرس کانال یا مخزن گیت‌هاب معتبر نیست. دوباره بفرستید:", reply_markup=adm_cancel_kb())
                return
            STATE.pop(uid, None)
            msg_parts = []
            if res["added"]:
                msg_parts.append(f"✅ <b>{len(res['added'])} منبع جدید اضافه شد:</b> <code>{', '.join(res['added'])}</code>")
            if res["dup"]:
                msg_parts.append(f"♻️ قبلاً ثبت شده بود: <code>{', '.join(res['dup'])}</code>")
            await m.reply("\n".join(msg_parts), reply_markup=admin_kb())
            return
        if str(st or "").startswith("grant:"):
            rank = str(st).split(":", 1)[1]
            r_label = "👑 لجند (Legend)" if rank == "legend" else "💎 پریمیوم (Premium)"
            try:
                parts = (m.text or "").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")).split()
                tid, days = int(parts[0]), int(parts[1])
                grant_user_rank(tid, days, rank)
                STATE.pop(uid, None)
                try:
                    await bot.send_message(tid, f"{r_label} <b>شما به مدت {days} روز فعال شد!</b> 🎉")
                except Exception:
                    pass
                await m.reply(f"✅ اشتراک {r_label} کاربر <code>{tid}</code> به مدت <b>{days} روز</b> فعال شد.", reply_markup=admin_kb())
            except Exception as e:
                await m.reply(f"❌ فرمت اشتباه است. لطفاً آیدی و تعداد روز را با فاصله بفرستید (مثال: <code>123456789 30</code>):\n({e})",
                              reply_markup=adm_cancel_kb())
            return
        if str(st or "").startswith("grant_all:"):
            rank = str(st).split(":", 1)[1]
            r_label = "👑 لجند (Legend)" if rank == "legend" else "💎 پریمیوم (Premium)"
            try:
                days = int((m.text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")))
                assert 1 <= days <= 3650
            except Exception:
                await m.reply("❌ فقط یک عدد بین ۱ تا ۳۶۵۰ بفرست:", reply_markup=adm_cancel_kb())
                return
            STATE.pop(uid, None)
            n_users = q("SELECT COUNT(*) c FROM users", one=True)["c"]
            await m.reply(f"⚠️ <b>تایید نهایی</b>\nبه <b>{n_users} کاربر</b> هرکدام <b>{days} روز</b> اشتراک {r_label} داده شود؟",
                          reply_markup=kb([B(f"✅ بله، {days} روز {r_label} به همه بده", f"adm:gaok:{days}:{rank}", style="success")],
                                          [B("❌ انصراف", "adm:cancel", style="danger")]))
            return
        if st == "broadcast":
            STATE.pop(uid, None)
            ok = 0
            for r in q("SELECT id FROM users"):
                try:
                    await m.copy_to(r["id"])
                    ok += 1
                except Exception:
                    pass
                await asyncio.sleep(0.04)
            await m.reply(f"📢 پیام همگانی با موفقیت برای <b>{ok} کاربر</b> ارسال شد.", reply_markup=admin_kb())
            return

    if (m.photo or is_img_doc) and STATE.get(uid) != "support" and uid not in ADMIN_IDS:
        await _handle_receipt_photo(m)
        return

    if str(STATE.get(uid, "")).startswith("wait_receipt"):
        await m.answer(T(uid, "wait_receipt_remind"),
                       reply_markup=kb([B(T(uid, "b_back"), "menu", style="danger")]))
        return

    if STATE.get(uid) == "support":
        STATE.pop(uid, None)
        for _a in ADMIN_IDS:
          try:
            head = await bot.send_message(_a, f"📩 <b>پیام جدید پشتیبانی</b>\n👤 {html.escape(m.from_user.full_name)}\n🆔 <code>{uid}</code>"
                                                f"{' | @' + m.from_user.username if m.from_user.username else ''}\n\n↩️ روی همین پیام یا پیام بعدی ریپلای کن")
            cp = await m.copy_to(_a)
            q("INSERT OR REPLACE INTO support_map2 VALUES(?,?,?)", (_a, head.message_id, uid))
            q("INSERT OR REPLACE INTO support_map2 VALUES(?,?,?)", (_a, cp.message_id, uid))
          except Exception as e:
            log.warning("support message to admin %s failed: %r", _a, e)
        await m.answer(T(uid, "support_sent"), reply_markup=back_kb(uid))
        return

    if get_user(uid):
        await safe_answer(m, T(uid, "menu"), main_menu(uid))
    else:
        await start(m)


# ───────────────────────── Engine: settings / jobs / auto mode ─────────────────────────
DEFAULTS = {
    "mode": "manual",
    "xray_par": os.getenv("XRAY_PAR", "12"),
    "speed_par": os.getenv("SPEED_PAR", "2"),
    "ping_timeout": "4",
    "real_check": "1",          # 1 = a config must really open real HTTPS sites (not just answer ping) to count as healthy
    "real_need": "3",           # all 3 sites (google, youtube, telegram) must open
    "tun_only_after_test": "1", # 1 = the bot's own tunnel searches for a new config only after a healthy / healthy+new test finishes           # how many of the real-site checks must pass
    "real_timeout": "6",        # seconds per real-site check
    "real_auto": "1",           # 1 = the AUTO cycle also runs the real-site test, 0 = auto uses only the normal test
    "test_delay": "0",
    "test_speed_preset": "normal",
    "fail_new": "3",
    "fail_ok": "2",
    "prem_price": "50,000 تومان",
    "legend_price": "90,000 تومان",
    "card_number": "6037-9975-0000-0000",
    "test_mode": "both",
    "free_ping": "1500",
    "window_h": "24",
    "npv": "1",
    "test_src": "all",
    "block_vpn": "1",
    "iface": "",
    "auto_pause": "60",
    "auto_every": "15",
    "npv_par": "4",
    "npv_dir": os.path.join(os.path.expanduser("~"), "Downloads", "Telegram Desktop"),
    "tg_via": "tunnel",
    "tun_src_mode": "top5",     # "top5" = Mode 1 (test top 5 benchmark configs), "custom" = Mode 2 (user's own custom config)
    "tun_custom_link": "",      # custom config link given by the user for Mode 2
    "tun_custom_fallback": "1", # "1" = if custom config disconnects, auto-switch to Mode 1 (top5)
    "tun_check_every": "30",
    "tun_timeout": "5",
    "tun_tg_timeout": "3",
    "deliver_test": "0",
    "deliver_test_cnt": "3",
    "pre_test": "0",
    "add_test_mode": "new",
    "src_test_mode": "none",
    "test_via": "direct",   # direct = benchmark leaves through the real network card (no VPN); system = normal route
    "cfg_name": "",
    "free_min": "0.1", "free_max": "0.6",
    "prem_min": "0.6", "prem_ping": "600",
    "target": "instagram", "target_url": "", "speed_url": "", "unit": "mbit", "speed_mb": "2",
    "sticker_welcome": STICKER_WELCOME, "sticker_ok": STICKER_OK,
    "auto_sticker": "1",
    "last_batch_id": "0",
    "npv_tg": "0",              # 1 = also download .npv files with the Telegram account while collecting (0 = only read the folder npv_dir)
    "npv_bg": "1",              # 1 = NPV file downloads run in the background after the collect (collect does not wait for them)
    "collect_conc": "4",        # how many channels are read at the same time during a collect (1 = one by one)
    "tun_rank": "speed",        # best config for the bot tunnel: "speed" = speed first (then ping), "ping" = ping only
    "prem_fill_free": "100",    # when free >= this and premium < prem_cap: best working free configs fill premium (0 = off)
    "prem_fill_free": "100",    # when free >= this and premium < prem_cap: best working free configs fill premium (0 = off)
    "tun_real_only": "1",       # 1 = the bot tunnel connects only to configs that really open sites (web_ok=1)
    "prem_cap": "40",           # max number of healthy PREMIUM configs; the rest are moved to the free pool
    "tun_switch_gain": "10",    # switch the tunnel to a better config only if its score is better by this many percent
    "gemini_test_top_n": "50",  # how many top healthy configs from the latest test should be tested for Gemini
    "gemini_auto": "1",         # 1 = automatically run Gemini test on top N healthy configs after main test finishes
    "gemini_timeout": "10",     # seconds allowed for the whole Gemini page test
    "gemini_max_ms": "4000",    # max time-to-first-byte (ms) of the Gemini page to count as OK
    "gemini_dl": "1",              # 1 = the Gemini test also downloads a real file (rejects configs that only answer ping)
    "gemini_dl_mb": "0.1",         # size of that test file in MB (0.01 - 50)
    "gemini_dl_timeout": "15",     # seconds allowed to download it completely
    "gemini_rounds": "3",          # how many times the strict Gemini test is repeated for one config (all must pass)
    "gemini_gap": "3",             # seconds between those rounds
    "gemini_deliver_test": "1",    # 1 = test a Gemini config live right before sending it to the user
    "gemini_deliver_rounds": "2",  # rounds of that live test
    "gemini_bad_cc": "IR,CN,HK,MO,RU,KP,SY,CU,BY",   # exit countries that are never accepted
    "gemini_ok_cc": "",            # optional allow list, e.g. US,DE,NL,GB,FI (empty = any country except the bad list)
    "gemini_min_show": "1",     # minimum number of connected Gemini configs required before showing Gemini button in the bot
}


def _init_settings_cache():
    if not _SET_CACHE:
        _SET_CACHE.update(DEFAULTS)
        try:
            for r in q("SELECT k, v FROM settings"):
                _SET_CACHE[r["k"]] = r["v"]
        except Exception:
            pass
        try:
            if not _SET_CACHE.get("prem_cap_v40_migrated"):
                if str(_SET_CACHE.get("prem_cap") or "30").strip() in ("", "30"):
                    _SET_CACHE["prem_cap"] = "40"
                    q("INSERT OR REPLACE INTO settings(k,v) VALUES('prem_cap','40')")
                _SET_CACHE["prem_cap_v40_migrated"] = "1"
                q("INSERT OR REPLACE INTO settings(k,v) VALUES('prem_cap_v40_migrated','1')")
        except Exception:
            pass
    global CURRENT_BATCH_ID
    try:
        CURRENT_BATCH_ID = int(_SET_CACHE.get("last_batch_id") or 0)
    except ValueError:
        CURRENT_BATCH_ID = 0


def get_set(k):
    if not _SET_CACHE:
        _init_settings_cache()
    if k == "pre_test":
        k = "deliver_test"
    return _SET_CACHE.get(k, DEFAULTS.get(k, ""))


def set_set(k, v):
    if not _SET_CACHE:
        _init_settings_cache()
    if k == "pre_test":
        k = "deliver_test"
    sv = str(v)
    _SET_CACHE[k] = sv
    q("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, sv))
    if k == "prem_cap":
        cap_premium()
    if k == "tg_via" and CTL.loop is not None and READY.get("ok"):
        run_bg(_on_tg_via_changed)
    if k == "tun_src_mode" and CTL.loop is not None and READY.get("ok"):
        run_bg(_on_tun_src_mode_changed)


_init_settings_cache()
if _SET_CACHE.get("speed50_v1") != "1":
    set_set("speed_mb", "0.05")          # one download only, 50 KB
    set_set("speed50_v1", "1")


def window_hours():
    try:
        return min(max(float(get_set("window_h")), 1.0), 720.0)
    except ValueError:
        return 24.0


JOB = {"busy": False, "kind": "", "phase": "idle", "stop": False, "msg": "", "wait_until": 0,
       "c_new": 0, "c_seen": 0, "c_done": 0, "c_total": 0, "c_cur": "",
       "t_done": 0, "t_total": 0, "t_alive": 0, "t_dead": 0}
TEST_NET = {"ok": None, "ip": "", "vpn_ip": "", "iface": "", "checked": 0}
_PL = {}
_IFACE_CACHE = {"t": 0.0, "all": [], "real": []}


def probe_lock():
    if "l" not in _PL:
        _PL["l"] = asyncio.Lock()
    return _PL["l"]


def list_ifaces(everything=False):
    """Names of real network cards (cached in _HW_NET_CACHE via background thread so psutil never blocks the event loop)."""
    _ensure_hw_net_cache()
    key = "all" if everything else "real"
    return list(_HW_NET_CACHE.get(key) or [])


class _NoLock:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


class _NoLock3:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


async def direct_fetch(url, extra=(), timeout=8, iface=None, force_direct=False, use_lock=True):
    """Fetch a URL through a throw-away xray whose exit is the physical network card (no VPN)."""
    async with (probe_lock() if use_lock else _NoLock3()):
        port, tmp, proc = free_port(), tempfile.mkdtemp(), None
        try:
            cfg = {"log": {"loglevel": "none"},
                   "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": False}}],
                   "outbounds": [bind_direct({"protocol": "freedom", "settings": {}}, iface, force_direct=force_direct)]}
            path = os.path.join(tmp, "c.json")
            with open(path, "w") as f:
                json.dump(cfg, f)
            proc = await asyncio.create_subprocess_exec(XRAY, "run", "-c", path, stdout=DEVNULL, stderr=DEVNULL)
            PROCS.add(proc)
            if not await wait_port(port, 12, proc):          # Windows + antivirus can need >6s for a cold xray start
                return None
            out = await curl(["-s", "-x", f"socks5h://127.0.0.1:{port}", "--max-time", str(timeout), *extra, url], timeout + 3)
            return out.strip()
        except Exception as e:
            log.debug("direct_fetch error %s", e)
            return None
        finally:
            if proc:
                PROCS.discard(proc)
                _kill(proc)
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except Exception:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)


_NET = {"t": 0.0, "card": "", "warn": 0.0}


def _py_probe_sync(local_ip):
    """Google check in pure Python, socket bound to the physical card's IP (no proxy, no VPN, no xray, no curl).
    On this PC python.exe may connect while curl.exe / powershell.exe get 'Bad access' (per-program firewall/VPN rule)."""
    import socket as _s

    def conn(host, port, t=5.0):
        sk = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
        sk.settimeout(t)
        try:
            if local_ip:
                sk.bind((local_ip, 0))
            sk.connect((host, port))
            return sk
        except Exception:
            sk.close()
            raise

    for host, hdr in (("www.google.com", ""), ("connectivitycheck.gstatic.com", ""),
                      ("216.239.38.120", "www.google.com"), ("cp.cloudflare.com", "")):
        sk = None
        try:
            sk = conn(host, 80)
            sk.sendall(("GET /generate_204 HTTP/1.1\r\nHost: %s\r\nConnection: close\r\nUser-Agent: Mozilla/5.0\r\n\r\n"
                        % (hdr or host)).encode())
            head = sk.recv(64)[:16]
            if b" 204" in head or b" 200" in head:
                return True
        except Exception:
            pass
        finally:
            if sk is not None:
                try:
                    sk.close()
                except Exception:
                    pass
    for ip in ("1.1.1.1", "8.8.8.8"):          # DNS broken / HTTP blocked but TCP out works -> the internet is up
        try:
            conn(ip, 443, 4.0).close()
            return True
        except Exception:
            continue
    return False
PROBE_URLS = ("http://www.google.com/generate_204", "http://connectivitycheck.gstatic.com/generate_204",
              "http://cp.cloudflare.com/generate_204")


async def internet_ok(session=None, force_no_vpn=True, fresh=False):
    """Is the plain internet up? Checked ONLY through a physical network card (socket bound to it) - never the system route / any VPN.
    Tries the last working card first, then the selected card, then the other real cards. A fresh success is cached for 6 s."""
    if not fresh and time.time() - _NET["t"] < 6.0:
        return True
    if not force_no_vpn:
        out = await direct_fetch(PROBE_URLS[0], ["-o", NULL_OUT, "-w", "%{http_code}"], 6, use_lock=False)
        return out in ("204", "200")
    if _HW_NET_CACHE["t"] == 0.0:
        await asyncio.to_thread(_refresh_hw_net_sync)
    else:
        _ensure_hw_net_cache()
    cards = []
    for c in (_NET["card"], get_set("iface").strip(), IFACE, TEST_NET.get("iface"), real_iface(), *list_ifaces()):
        if c and c not in cards:
            cards.append(c)
    if not cards:
        if time.time() - _NET["warn"] > 30:
            _NET["warn"] = time.time()
            log.warning("GOOGLE CHECK: no real network card found - set TEST_IFACE=<card name> in .env (see ipconfig)")
        return False
    # 0) pure-Python socket bound to the physical card's IP (works even when curl.exe is blocked by the firewall)
    _loop = asyncio.get_running_loop()
    for c in cards[:3]:
        cip = _iface_ip(c)
        if cip and await _loop.run_in_executor(None, _py_probe_sync, cip):
            if _NET["card"] != c:
                log.info("GOOGLE CHECK OK via network card %s (python socket bound to %s, no proxy, no VPN)", c, cip)
            _NET.update(t=time.time(), card=c)
            if not TEST_NET.get("iface"):
                TEST_NET["iface"] = c
            return True
    # 1) plain curl, NO xray and NO proxy (--noproxy "*" ignores v2rayN / system / env proxies and the bot tunnel):
    #    the socket is bound to the physical card's own IP, so it can only leave through that card
    for c in cards[:3]:
        cip = _iface_ip(c)
        if not cip:
            continue
        for u in PROBE_URLS:
            out = await curl(["-s", "--noproxy", "*", "--interface", cip, "-o", NULL_OUT, "-w", "%{http_code}",
                              "--max-time", "6", u], 9, job=False)
            if out.strip() in ("204", "200"):
                if _NET["card"] != c:
                    log.info("GOOGLE CHECK OK via network card %s (plain curl bound to %s, no proxy, no VPN)", c, cip)
                _NET.update(t=time.time(), card=c)
                if not TEST_NET.get("iface"):
                    TEST_NET["iface"] = c
                return True
    # 2) no TUN/VPN adapter is up -> the normal route is the physical card, so a plain curl without any proxy is also VPN-free
    if not _tun_up():
        for u in PROBE_URLS:
            out = await curl(["-s", "--noproxy", "*", "-o", NULL_OUT, "-w", "%{http_code}", "--max-time", "6", u], 9, job=False)
            if out.strip() in ("204", "200"):
                log.info("GOOGLE CHECK OK (plain curl, no proxy, no TUN adapter up = no VPN)")
                _NET.update(t=time.time())
                return True
    # 3) last resort: the old method (throw-away xray bound to the card)
    for i, c in enumerate(cards[:3]):
        for u in (PROBE_URLS if i == 0 else PROBE_URLS[:1]):
            out = await direct_fetch(u, ["-o", NULL_OUT, "-w", "%{http_code}"], 6, iface=c, force_direct=True, use_lock=False)
            if out in ("204", "200"):
                if _NET["card"] != c:
                    log.info("GOOGLE CHECK OK via network card %s (direct, no VPN)", c)
                _NET.update(t=time.time(), card=c)
                if not TEST_NET.get("iface"):
                    TEST_NET["iface"] = c
                return True
    if time.time() - _NET["warn"] > 30:
        _NET["warn"] = time.time()
        log.warning("GOOGLE CHECK FAILED (direct, no VPN) on cards %s (their IPs: %s)", cards[:3], [_iface_ip(c) or "?" for c in cards[:3]])
    return False


IP_SERVICES = ("https://api.ipify.org", "https://ipv4.icanhazip.com", "http://checkip.amazonaws.com", "https://ifconfig.me/ip")


def _tun_up():
    """True only if a TUN/VPN adapter with an IPv4 address is up right now (read from non-blocking _HW_NET_CACHE)."""
    _ensure_hw_net_cache()
    return bool(_HW_NET_CACHE.get("tun_up"))


async def check_path(use_cache=False):
    """Make sure the config tests leave through the physical card (NOT a VPN). True = test path is OK.
    1) plain internet must answer through a bound physical card;  2) if both exit IPs are known they must differ
    (an unknown IP is NOT a failure - the socket is bound to the card anyway)."""
    if use_cache and TEST_NET.get("ok") and time.time() - TEST_NET.get("checked", 0) < 180:
        return True
    if get_set("test_via") == "system":
        TEST_NET.update(ok=True, ip="", vpn_ip="", iface="", checked=int(time.time()))
        log.info("TEST PATH: system route (tests follow whatever your PC does, VPN included)")
        return True
    if not await internet_ok(fresh=True):
        TEST_NET.update(ok=False, ip="", vpn_ip="", checked=int(time.time()))
        log.warning("TEST PATH BAD: no internet through any physical network card (direct, no VPN)")
        if _tun_up():
            log.warning("TUN ADAPTER IS UP: Windows sends the card-bound test sockets into the VPN. Turn Tun OFF in v2rayN (the bot only needs the socks port 10808) and restart the bot")
        return False
    card = _NET["card"] or get_set("iface").strip() or IFACE or ""
    # a leak can only exist if a VPN is really in play: the bot proxy, or a TUN adapter that is up.
    vpn_ip, sys_ip = "", ""
    if PROXY:
        vpn_ip = await get_ip(SESSION) or ""
    if _tun_up():
        sys_ip = await get_ip(DIRECT or SESSION) or ""
    ip = ""
    for u in IP_SERVICES:
        ip = await direct_fetch(u, timeout=7, iface=card, force_direct=True, use_lock=False) or ""
        if re.fullmatch(r"[0-9a-fA-F:.]{7,45}", ip):
            break
        ip = ""
    if ip and ip in (vpn_ip, sys_ip):
        TEST_NET.update(ok=False, ip=ip, vpn_ip=vpn_ip, iface=card, checked=int(time.time()))
        log.warning("TEST PATH BAD: card %s exits with the SAME IP as your VPN (%s). In v2rayN add rule: process name xray_test.exe -> direct (or turn Tun off), or pick another card", card, ip)
        return False
    TEST_NET.update(ok=True, ip=ip, vpn_ip=vpn_ip, iface=card, checked=int(time.time()))
    log.info("TEST PATH OK: tests exit via %s (test IP %s, VPN IP %s)", card or "default route", ip or "?", vpn_ip or "-")
    return True


async def startup_check():
    await asyncio.sleep(3)
    if shutil.which(XRAY) or os.path.isfile(XRAY):
        log.info("XRAY OK: %s", shutil.which(XRAY) or XRAY)
    else:
        log.error("XRAY NOT FOUND (%s) - every test would fail. Put xray.exe next to bot.py or set XRAY_PATH in .env", XRAY)
    await ensure_npv_converter()
    await check_path()


async def _net_good(fresh=False):
    if not await internet_ok():
        return False
    if get_set("block_vpn") == "1" and not await check_path(not fresh):
        return False
    return True


async def _wait_net(done, total, fresh=False):
    """True if the network was down (we waited until Google answered again)."""
    if await _net_good(fresh):
        return False
    down_at, tries = time.time(), 0
    log.warning("Google/VPN check FAILED after %d/%d configs - waiting until it is OK again...", done, total)
    while not await _net_good(True):
        tries += 1
        if JOB["stop"]:
            return True
        JOB["msg"] = f"internet/VPN down - pinging Google ({tries})"
        if tries % 6 == 0:
            log.info("still down after %ds (%d pings)", int(time.time() - down_at), tries)
        await asyncio.sleep(5)
    JOB["msg"] = ""
    log.info("Network back after %ds - the last batch is tested again from scratch", int(time.time() - down_at))
    return True


def pool_line():
    r = q("SELECT SUM(CASE WHEN web_ok=1 THEN 1 ELSE 0 END) w, SUM(CASE WHEN web_ok=0 THEN 1 ELSE 0 END) p, "
          "SUM(CASE WHEN web_ok IS NULL THEN 1 ELSE 0 END) u FROM configs WHERE status IN ('free','premium') AND COALESCE(fails,0)=0", one=True)
    return "✅ working: %d | ⚠️ ping-only: %d | ❓ not real-tested: %d" % (r["w"] or 0, r["p"] or 0, r["u"] or 0)


async def run_tests(rows, pick_top5=False):
    global CURRENT_BATCH_ID
    CURRENT_BATCH_ID = int(time.time())
    set_set("last_batch_id", str(CURRENT_BATCH_ID))
    JOB.update(phase="test", t_total=len(rows), t_done=0, t_alive=0, t_dead=0, t_err=0)
    R = {"n": 0, "web_ok": 0, "web_ping": 0, "connect": 0, "slow": 0, "out": 0, "error": 0, "free": [], "premium": [], "slow_l": [], "out_l": []}
    t0 = time.time()
    i = 0
    while i < len(rows):
        if JOB["stop"]:
            log.info("TEST stopped")
            return
        await _wait_net(JOB["t_done"], len(rows), True)
        if JOB["stop"]:
            return
        c_sz = max(10, min(64, int(fnum("xray_par", 12)) * 2))
        chunk = rows[i:i + c_sz]
        if i > 0 and fnum("test_delay", 0) > 0:
            await asyncio.sleep(min(10.0, fnum("test_delay", 0)))
        pairs = list(await asyncio.gather(*[test_config_ex(r["link"], True, True) for r in chunk]))
        if JOB["stop"]:
            log.info("TEST stopped")
            return
        if any(w == "xray_missing" for _, w in pairs):
            log.error("XRAY NOT FOUND (%s): nothing was tested and nothing was marked dead. Put xray.exe next to bot.py or set XRAY_PATH in .env", XRAY)
            JOB.update(msg="xray not found - test aborted")
            await notify_admin("❌ <b>xray پیدا نشد</b>\nتست انجام نشد و هیچ کانفیگی حذف نشد.\nxray.exe رو کنار bot.py بذار یا XRAY_PATH رو توی .env بنویس.", "xray", 600)
            return
        for k, (r, (res, why)) in enumerate(zip(chunk, pairs)):
            if why == "core" and not JOB["stop"]:
                await asyncio.sleep(0.5)
                pairs[k] = await test_config_ex(r["link"], True, True)
        if await _wait_net(JOB["t_done"], len(rows)):
            continue
        alive = err = 0
        for r, (res, why) in zip(chunk, pairs):
            if why == "core":
                err += 1
                R["error"] += 1
                continue
            st = classify(res)
            apply_result(r["id"], res)
            R["n"] += 1
            if res and res.get("web") == 1:
                R["web_ok"] += 1
            elif res and res.get("web") == 0:
                R["web_ping"] += 1
            if st == "dead":
                R["slow" if res else "connect"] += 1
                if res:
                    R["slow_l"].append((res["ping"], res["speed"]))
            elif st == "out":
                R["out"] += 1
                R["out_l"].append((res["ping"], res["speed"]))
                alive += 1
            else:
                R[st].append((res["ping"], res["speed"]))
                alive += 1
        JOB["t_done"] += len(chunk)
        JOB["t_alive"] += alive
        JOB["t_err"] = JOB.get("t_err", 0) + err
        JOB["t_dead"] += len(chunk) - alive - err
        log.info("TEST %d/%d done: %d alive, %d dead, %d could not run", JOB["t_done"], len(rows), alive, len(chunk) - alive - err, err)
        log.info("   %s", pool_line())
        i += c_sz
    cap_premium()
    _t_hw = " AND status IN ('free','premium') AND COALESCE(fails,0)=0"
    _t_ok = q("SELECT COUNT(*) c FROM configs WHERE web_ok=1" + _t_hw, one=True)["c"]
    _t_po = q("SELECT COUNT(*) c FROM configs WHERE web_ok=0" + _t_hw, one=True)["c"]
    _t_all = q("SELECT COUNT(*) c FROM configs WHERE 1=1" + _t_hw, one=True)["c"]
    log.info("=== TEST RESULT (this run): %d tested -> %d REALLY open sites | %d ping only ===", R["n"], R["web_ok"], R["web_ping"])
    log.info("=== ALL healthy configs now: %d really work | %d ping only | %d not real-tested yet ===", _t_ok, _t_po, max(0, _t_all - _t_ok - _t_po))
    log.info("=== NOW: %s ===", pool_line())
    await test_report(R, time.time() - t0)
    if not JOB["stop"] and get_set("gemini_auto") == "1" and (JOB.get("kind") == "cycle" or get_set("mode") == "auto"):
        await run_gemini_tests(CURRENT_BATCH_ID)
    if pick_top5 and not JOB["stop"]:
        spawn(tun_pick_top5())


async def run_gemini_tests(batch_id=None):
    """Take the top `gemini_test_top_n` healthy configs from the latest test (excluding configs that have already failed Gemini 2 times)
    and test them against Google Gemini. Any config that fails 2 times in Gemini is permanently marked `gemini_status='dead'`
    (completely separate from the main config pool)."""
    sf = _src_f()
    top_n = max(1, min(1000, int(fnum("gemini_test_top_n", 50))))
    rows = list(q(
        "SELECT id, link, status, ping, speed, COALESCE(gemini_fails,0) gf, COALESCE(gemini_status,'none') gs, COALESCE(last_batch,0) lb "
        "FROM configs WHERE status IN ('free','premium') AND COALESCE(fails,0)=0 "
        "AND web_ok=1 AND COALESCE(gemini_status,'none')!='dead' AND COALESCE(gemini_fails,0)<2" + sf +
        " ORDER BY COALESCE(last_batch,0) DESC, (status='premium') DESC, COALESCE(speed,0) DESC, COALESCE(ping,99999) ASC LIMIT ?",
        (top_n,)
    ))
    if not rows:
        log.info("GEMINI TEST: no eligible healthy configs to test for Gemini (top_n=%d)", top_n)
        return
    log.info("GEMINI TEST start: testing top %d healthy configs for Google Gemini (max 2 fails allowed)", len(rows))
    JOB.update(phase="test", t_total=len(rows), t_done=0, t_alive=0, t_dead=0, msg=f"تست جمنای (Gemini) روی {len(rows)} کانفیگ برتر...")
    g_ok = g_fail1 = g_dead2 = g_err = 0
    i = 0
    while i < len(rows):
        if JOB["stop"]:
            log.info("GEMINI TEST stopped")
            return
        await _wait_net(JOB["t_done"], len(rows), True)
        if JOB["stop"]:
            return
        c_sz = max(8, min(48, int(fnum("xray_par", 12)) * 2))
        chunk = rows[i:i + c_sz]
        pairs = list(await asyncio.gather(*[test_gemini_ex(r["link"], True) for r in chunk]))
        if JOB["stop"]:
            return
        if any(w == "xray_missing" for _, w in pairs):
            return
        if await _wait_net(JOB["t_done"], len(rows)):
            continue
        for r, (res, why) in zip(chunk, pairs):
            if why == "core":
                g_err += 1
                if r["gs"] == "ok":
                    q("UPDATE configs SET gemini_status='none', gemini_last_test=? WHERE id=?", (int(time.time()), r["id"]))
                continue
            outcome = apply_gemini_result(r["id"], res)
            if outcome == "ok":
                g_ok += 1
            elif outcome == "dead_perm":
                g_dead2 += 1
            else:
                g_fail1 += 1
        JOB["t_done"] += len(chunk)
        JOB["t_alive"] = g_ok
        JOB["t_dead"] = g_fail1 + g_dead2
        i += c_sz
    c_all = cached_cfg_counts()
    log.info("GEMINI TEST done: %d tested | ✨ %d Gemini OK | ⚠️ %d failed once (1 chance left) | 🗑 %d failed twice (permanently removed from Gemini) | total Gemini pool=%d",
             len(rows), g_ok, g_fail1, g_dead2, c_all.get("gemini", 0))


async def poll_github(s):
    n = nl = 0
    texts = await fetch_github(s["url"])
    for text in texts:
        links = extract_links(text)
        if not links:
            try:
                links = extract_links(b64d(text))
            except Exception:
                pass
        nl += len(links)
        n += ingest(links, f"gh:{s['url']}")
    src_log(s["url"], "github", bool(texts), len(texts), nl, n, "" if texts else "(nothing downloaded)")


async def _collect_wait_net():
    """A source failed. If the plain internet is down: wait (check every 5 s) until it is back, bring the tunnel/collect path back
    and return True so the source is retried. If the internet is fine the source itself is the problem -> False."""
    if await internet_ok():
        return False
    t0 = time.time()
    n = 0
    while not await internet_ok():
        n += 1
        if JOB["stop"]:
            return False
        JOB["msg"] = f"internet is down - waiting ({n})"
        if n % 6 == 1:
            log.warning("COLLECT: internet is down - waiting, checking every 5 s")
        await asyncio.sleep(5)
    JOB["msg"] = ""
    log.info("COLLECT: internet is back after %ds - reconnecting and retrying the source", int(time.time() - t0))
    try:
        if tun_mode():
            await tun_ensure()
        await pick_collect_session()
    except Exception:
        log.exception("collect reconnect")
    return True


async def collect_all(hours=None):
    hours = hours or window_hours()
    if CS["bad"] or CS["sess"] is None:
        await pick_collect_session()
    CS["diag_t"] = 0
    asyncio.ensure_future(net_diag())
    srcs = q("SELECT * FROM sources WHERE COALESCE(enabled, 1)=1")
    JOB.update(phase="collect", c_new=0, c_seen=0, c_done=0, c_total=len(srcs), c_cur="", msg=f"window: {hours:g}h")
    SRC_STATS.clear()
    NPV_RUN.update(files=0, ok=0, fail=0, links=0, new=0, seen=0)
    log.info("COLLECT start: %d sources, window %gh", len(srcs), hours)
    NPV_QUEUE.clear()
    _cst_reset()
    t_collect0 = time.time()
    conc = int(min(max(fnum("collect_conc", 4.0), 1.0), 12.0))
    sem = asyncio.Semaphore(conc)
    cov = _cov_load()

    async def _one(s):
        async with sem:
            if JOB["stop"]:
                return
            JOB["c_cur"] = s["url"]
            _CUR_SRC.set(s["url"])
            t_src = time.time()
            log.info("SOURCE %d/%d: type=%s name/url=%s", JOB["c_done"] + 1, len(srcs), s["kind"], s["url"])
            is_ch = s["kind"] == "channel"
            deep = is_ch and not _cov_ok(cov, s["url"], hours)
            ok_run = False
            for _attempt in (1, 2):
                CS["bad"] = False
                try:
                    if is_ch:
                        await poll_channel(s, hours, deep)
                    else:
                        await poll_github(s)
                except Exception:
                    log.exception("collect %s", s["url"])
                if not CS["bad"] or _attempt == 2 or JOB["stop"]:
                    ok_run = not CS["bad"]
                    break
                if not await _collect_wait_net():
                    break
            if is_ch and ok_run and not JOB["stop"]:
                _cov_mark(cov, s["url"], hours)
            _cst_src()["wall"] = time.time() - t_src
            JOB["c_done"] += 1

    try:
        t_all = time.time()
        await asyncio.gather(*[_one(s) for s in srcs])
        t_text = time.time() - t_all
        if JOB["stop"]:
            log.info("COLLECT stopped")
        _cov_save(cov)
        if NPV_QUEUE and not JOB["stop"]:
            todo = list(NPV_QUEUE)
            NPV_QUEUE.clear()
            JOB["msg"] = f"NPV: {len(todo)} channels"
            sem2 = asyncio.Semaphore(3)

            async def _npv(ch, co):
                async with sem2:
                    if not JOB["stop"]:
                        await poll_npv_user(ch, co)

            async def _npv_all():
                t_n = time.time()
                await asyncio.gather(*[_npv(ch, co) for ch, co in todo], return_exceptions=True)
                log.info("NPV scan finished in %.0fs (%d channels) | %s", time.time() - t_n, len(todo), npv_line("NPV"))
            if get_set("npv_bg") == "1":
                log.info("NPV: %d channels are scanned in the BACKGROUND (the collect does not wait for the file downloads)", len(todo))
                spawn(_npv_all())
            else:
                await _npv_all()
        for mp in q("SELECT id, title, raw_text FROM manual_pastes WHERE COALESCE(enabled, 1)=1"):
            if JOB["stop"]:
                break
            if mp["raw_text"]:
                raw_u = html.unescape(mp["raw_text"] or "")
                links_mp = [re.split(r"[^\x00-\x7f]", m, 1)[0].strip().rstrip(".,;)") for m in LINK_RE.findall(raw_u)]
                res_mp = add_links(links_mp, f"mn:{mp['id']}", revive=False)
                q("UPDATE manual_pastes SET links_cnt=?, new_cnt=new_cnt+?, dup_cnt=? WHERE id=?",
                  (res_mp["valid"], res_mp["new"], res_mp["dup"], mp["id"]))
        try:
            slow = sorted(CST["src"].items(), key=lambda kv: -kv[1].get("wall", 0))[:5]
            mbs = (CST["bytes"] / 1048576.0) / CST["net"] if CST["net"] > 0 else 0.0
            log.info("COLLECT TIMING: wall %.0fs (text sources %.0fs, %d at a time) | download: %d pages, %.1f MB, %.0fs summed, %.2f MB/s | "
                     "DB ingest %.1fs | tunnel config #%s (test ping %s, speed %s)",
                     time.time() - t_collect0, t_text, conc, CST["pages"], CST["bytes"] / 1048576.0, CST["net"], mbs,
                     CST["ingest"], TUN.get("cid"), TUN.get("cfg_ping"), TUN.get("cfg_speed"))
            for u, d in slow:
                log.info("   slowest source: %-30s %.1fs | %d pages, %.2f MB, download %.1fs, ingest %.1fs",
                         u[:30], d.get("wall", 0), d.get("pages", 0), d.get("bytes", 0) / 1048576.0, d.get("net", 0), d.get("ingest", 0))
        except Exception:
            pass
        log.info("COLLECT done: +%d new configs (%d links seen)", JOB["c_new"], JOB["c_seen"])
        log.info(npv_line("COLLECT NPV"))
        await collect_report()
    finally:
        JOB.update(c_cur="", msg="")


def _src_f():
    """test_src setting + exclude disabled sources/pastes"""
    v = get_set("test_src")
    cond = ""
    if v == "npv":
        cond += " AND source LIKE 'npv:%'"
    elif v == "other":
        cond += " AND source NOT LIKE 'npv:%'"
    dis_s = [("'" + ("gh:" if r["kind"] == "github" else "tg:") + r["url"].replace("'", "''") + "'")
             for r in q("SELECT kind, url FROM sources WHERE COALESCE(enabled,1)=0")]
    dis_m = [f"'mn:{r['id']}'" for r in q("SELECT id FROM manual_pastes WHERE COALESCE(enabled,1)=0")]
    all_dis = dis_s + dis_m
    if all_dis:
        cond += f" AND source NOT IN ({','.join(all_dis)})"
    return cond


TEST_IDS = []


def set_test_ids(ids):
    TEST_IDS[:] = [int(i) for i in ids]


async def test_all(alive="none"):
    """alive: none = only new configs, only_alive = ONLY currently healthy configs (free/premium), alive = new + previously-OK, stale = new + stale, all = everything."""
    sf = _src_f()
    if alive == "ids":
        ids = list(TEST_IDS)
        rows = []
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            rows += q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status='new' AND id IN (%s) ORDER BY id" % ",".join("?" * len(part)), tuple(part))
    elif alive == "last_ok":
        rows = list(q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status IN ('free','premium') AND COALESCE(fails,0)=0" + sf + " ORDER BY last_test"))
    elif alive == "only_alive":
        rows = list(q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status IN ('free','premium')" + sf + " ORDER BY last_test"))
    else:
        rows = list(q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status='new'" + sf + " ORDER BY id"))
        if alive == "alive":
            rows += q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status IN ('free','premium','out')" + sf + " ORDER BY last_test")
        elif alive == "new_healthy":
            rows += q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status IN ('free','premium')" + sf + " ORDER BY last_test")
        elif alive == "all":
            rows += q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE (status IN ('free','premium','out') OR (status='dead' AND link!=''))" + sf + " ORDER BY last_test")
        elif alive == "stale":
            rows += q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status IN ('free','premium','out') AND last_test<?" + sf + " ORDER BY last_test",
                      (int(time.time()) - FULL_TEST_EVERY,))
        if alive in ("alive", "stale"):
            rows += q("SELECT id,link,status,fails,ever_ok,ping,speed FROM configs WHERE status='dead' AND link!='' AND last_test<?" + sf + " ORDER BY COALESCE(ever_ok,0) DESC, last_test LIMIT 60",
                      (int(time.time()) - 6 * 3600,))
    if alive not in ("none", "ids"):
        def _prio(r):
            st, fl, ok = r["status"], (r["fails"] or 0), (r["ever_ok"] or 0)
            if st in ("free", "premium", "out"):
                k = 0 if fl == 0 else 1
            elif st == "dead":
                k = 2 if ok else 4
            else:
                k = 3
            return (k, r["ping"] if r["ping"] is not None else 99999, -(r["speed"] or 0))
        _seen = set()
        _rows = []
        for r in rows:
            if r["id"] not in _seen:
                _seen.add(r["id"])
                _rows.append(r)
        rows = sorted(_rows, key=_prio)
    JOB.update(phase="test", t_done=0, t_total=len(rows), t_alive=0, t_dead=0, t_err=0, msg="")
    if not rows:
        cnt = cached_cfg_counts()
        log.info("TEST: nothing to test. DB: %s  (collect more, or use the retest buttons)", cnt)
        JOB["msg"] = f"nothing to test | db: {cnt}"
        return
    JOB["msg"] = f"checking test path... ({len(rows)} configs waiting)"
    ok = await check_path(True)
    JOB["msg"] = ""
    if not ok and get_set("block_vpn") == "1":
        JOB.update(phase="blocked", msg=f"test path goes through the VPN - {len(rows)} configs waiting, test NOT run")
        log.warning("TEST BLOCKED: test path goes through the VPN")
        await notify_admin(f"⛔️ <b>تست انجام نشد</b>\nمسیر تست از VPN رد می‌شه (یا اینترنت مستقیم نیست).\n📦 {len(rows)} کانفیگ منتظر تسته.\nتوی v2rayN قانون «process name = xray_test.exe → direct» بذار، یا توی پنل کارت شبکه واقعی رو انتخاب کن، یا Tun رو خاموش کن.", "blocked", 1800)
        return
    pick_top5 = alive in ("only_alive", "last_ok", "new_healthy")      # ONLY: test of healthy configs, or healthy + new
    log.info("TEST start: %d configs (mode=%s, pick_top5=%s)", len(rows), alive, pick_top5)
    await run_tests(rows, pick_top5=pick_top5)


_TASK = {"t": None, "lock": None}
BG = set()


def spawn(coro):
    t = asyncio.ensure_future(coro)
    BG.add(t)
    t.add_done_callback(BG.discard)
    return t


async def _run(kind):
    try:
        if kind == "collect":
            await collect_all()
            _m = get_set("src_test_mode")
            if not JOB["stop"] and _m in ("new", "alive"):
                await test_all("none" if _m == "new" else "last_ok")
        elif kind == "test":
            await test_all("none")
        elif kind == "retest":
            await test_all("all")
        elif kind == "recheck":
            await test_all("alive")
        elif kind == "test_ids":
            await test_all("ids")
        elif kind == "test_lastok":
            await test_all("last_ok")
        elif kind == "test_alive":
            await test_all("only_alive")
        elif kind == "test_real":
            FORCE_REAL["on"] = True
            try:
                await test_all("new_healthy")
            finally:
                FORCE_REAL["on"] = False
        elif kind == "test_gemini":
            await run_gemini_tests()
        elif kind == "cycle":
            await collect_all()
            if not JOB["stop"] and get_set("mode") == "auto":
                await test_all("alive")
            c = cached_cfg_counts()
            log.info("CYCLE SUMMARY: configs free=%d premium=%d out=%d dead=%d untested=%d | %s", c.get("free", 0), c.get("premium", 0),
                     c.get("out", 0), c.get("dead", 0), c.get("new", 0), npv_line("NPV"))
    except asyncio.CancelledError:
        log.info("JOB %s cancelled", kind)
    except Exception:
        log.exception("job %s", kind)
    finally:
        kill_job_procs()
        JOB.update(busy=False, kind="", c_cur="", msg="")
        if JOB["phase"] != "blocked":
            JOB["phase"] = "idle"


async def _cancel_current():
    JOB["stop"] = True
    t = _TASK["t"]
    if t and not t.done():
        t.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(t), 10)
        except BaseException:
            pass
    for b in list(BG):
        b.cancel()
    kill_job_procs()


async def _launch(kind):
    if _TASK["lock"] is None:
        _TASK["lock"] = asyncio.Lock()
    if not READY["ok"] and kind not in ("test", "retest", "recheck", "test_alive", "test_real", "test_lastok", "test_ids", "test_gemini"):
        log.warning("not ready yet - still connecting to Telegram (tests can run now, collecting needs Telegram)")
        return
    async with _TASK["lock"]:
        if JOB["busy"]:
            log.info("%s requested while '%s' is running -> stopping it first", kind, JOB["kind"])
            await _cancel_current()
        JOB.update(busy=True, kind=kind, stop=False, msg="")
        _TASK["t"] = asyncio.ensure_future(_run(kind))


async def _stop():
    if _TASK["lock"] is None:
        _TASK["lock"] = asyncio.Lock()
    async with _TASK["lock"]:
        if get_set("mode") == "auto":
            set_set("mode", "manual")
            log.info("STOP: auto mode switched OFF")
        await _cancel_current()
        JOB.update(busy=False, kind="", c_cur="", msg="")
        if JOB["phase"] != "blocked":
            JOB["phase"] = "idle"
        log.info("STOP: everything stopped")


def _threadsafe(coro_fn, *a):
    loop = CTL.loop
    if loop is None or loop.is_closed():
        return False
    loop.call_soon_threadsafe(lambda: asyncio.ensure_future(coro_fn(*a)))
    return True


def start_job(kind):
    return _threadsafe(_launch, kind)


def stop_job():
    return _threadsafe(_stop)


def run_bg(coro_fn, *a):
    loop = CTL.loop
    if loop is None or loop.is_closed():
        return False
    loop.call_soon_threadsafe(lambda: spawn(coro_fn(*a)))
    return True


def auto_every_sec():
    try:
        return max(60.0, float(get_set("auto_every")) * 60.0)
    except ValueError:
        return 15 * 60.0


async def auto_loop():
    while True:
        try:
            if get_set("mode") == "auto" and not JOB["busy"]:
                t_start = time.time()
                JOB["skip_wait"] = False
                await _launch("cycle")
                while JOB["busy"]:
                    await asyncio.sleep(0.5)
                if get_set("mode") == "auto":
                    blocked = JOB["phase"] == "blocked"
                    JOB["wait_until"] = max(t_start + auto_every_sec(), time.time() + (120.0 if blocked else 5.0))
                    while time.time() < JOB["wait_until"] and get_set("mode") == "auto" and not JOB["busy"] and not JOB.get("skip_wait"):
                        if JOB["phase"] != "blocked":
                            JOB["phase"] = "wait"
                            JOB["wait_until"] = max(t_start + auto_every_sec(), time.time() + 1)
                        await asyncio.sleep(1)
                    JOB["skip_wait"] = False
                    if not JOB["busy"] and JOB["phase"] == "wait":
                        JOB["phase"] = "idle"
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("auto_loop")
            JOB["busy"] = False
        await asyncio.sleep(2)


async def _start_auto():
    set_set("mode", "auto")
    JOB["skip_wait"] = True
    log.info("AUTO: started now (every %g min)", auto_every_sec() / 60)


def start_auto():
    return _threadsafe(_start_auto)


# ───────────────────────── Proxy Helpers & Live Traffic Map ─────────────────────────
def _make_proxy_connector(url):
    """Create a ProxyConnector with socks5h:// (remote DNS resolution) so local ISP DNS never blocks."""
    if not url and tun_mode() and ProxyConnector is not None:
        return ProxyConnector.from_url("socks5://127.0.0.1:9")      # tunnel down: fail instead of leaking through the system VPN
    if not url or ProxyConnector is None:
        return None
    u = _rdns(url)
    try:
        return ProxyConnector.from_url(u)
    except Exception:
        return ProxyConnector.from_url(url.replace("socks5h://", "socks5://", 1))


def _make_proxy_connector_ex(url, force_close=False):
    """Build ProxyConnector using socks5h:// (remote DNS, exact same path as _tg_ping) with optional force_close."""
    if not url and tun_mode() and ProxyConnector is not None:
        return ProxyConnector.from_url("socks5://127.0.0.1:9", force_close=force_close)
    if not url or ProxyConnector is None:
        return aiohttp.TCPConnector(force_close=force_close, enable_cleanup_closed=True)
    u = _rdns(url)
    try:
        return ProxyConnector.from_url(u, force_close=force_close, enable_cleanup_closed=True)
    except Exception:
        try:
            return ProxyConnector.from_url(u)
        except Exception:
            return ProxyConnector.from_url(url.replace("socks5h://", "socks5://", 1))


class FastAiohttpSession(AiohttpSession):
    """Dedicated poll & action sessions over socks5h. Automatically refreshes idle action connections (>8s)
    so half-closed Xray/proxy keep-alive sockets never cause a 10-second timeout before retrying."""
    def __init__(self, proxy_url=None, timeout=8.0):
        super().__init__(proxy=None, timeout=timeout)
        self._raw_proxy = _rdns(proxy_url) if proxy_url else None
        self._poll_session = None
        self._act_session = None
        self._last_act_ts = 0.0
        self._mode = "act"

    def set_proxy(self, proxy_url):
        new_p = _rdns(proxy_url) if proxy_url else None
        self._raw_proxy = new_p
        self._should_reset_connector = True

    async def _reset_act_session(self):
        if self._act_session is not None and not self._act_session.closed:
            try:
                await self._act_session.close()
            except Exception:
                pass
        self._act_session = None
        self._last_act_ts = 0.0

    async def create_session(self) -> aiohttp.ClientSession:
        if self._should_reset_connector:
            await self.close()
            self._should_reset_connector = False
        if self._mode == "poll":
            if self._poll_session is None or self._poll_session.closed:
                self._poll_session = aiohttp.ClientSession(
                    connector=_make_proxy_connector_ex(self._raw_proxy, force_close=False),
                    headers=HDR,
                )
            self._session = self._poll_session
            return self._poll_session
        else:
            now_p = time.perf_counter()
            if self._act_session is not None and not self._act_session.closed and self._last_act_ts > 0 and (now_p - self._last_act_ts > 8.0):
                # Xray / remote VLESS-VMess servers often drop idle keep-alive streams after ~10s without notifying local socket
                await self._reset_act_session()
            if self._act_session is None or self._act_session.closed:
                self._act_session = aiohttp.ClientSession(
                    connector=_make_proxy_connector_ex(self._raw_proxy, force_close=False),
                    headers=HDR,
                )
            self._session = self._act_session
            return self._act_session

    async def close(self) -> None:
        for s in (self._poll_session, self._act_session, getattr(self, "_session", None)):
            if s is not None and not s.closed:
                try:
                    await s.close()
                except Exception:
                    pass
        self._poll_session = None
        self._act_session = None
        self._session = None
        self._last_act_ts = 0.0

    async def _reset_poll_session(self):
        if self._poll_session is not None and not self._poll_session.closed:
            try:
                await self._poll_session.close()
            except Exception:
                pass
        self._poll_session = None

    async def make_request(self, bot, method, timeout=None):
        mname = method.__class__.__name__
        is_poll = (mname == "GetUpdates")
        is_fast_act = mname in ("SendMessage", "EditMessageText", "AnswerCallbackQuery", "DeleteMessage", "EditMessageReplyMarkup")
        for attempt in (1, 2):
            req_timeout = 12 if is_poll else ((3.5 if attempt == 1 else 6.0) if is_fast_act else 15)
            try:
                self._mode = "poll" if is_poll else "act"
                _t0 = time.perf_counter()
                try:
                    res = await super().make_request(bot, method, timeout=req_timeout)
                    if not is_poll:
                        self._last_act_ts = time.perf_counter()
                    return res
                finally:
                    _dt = time.perf_counter() - _t0
                    if not is_poll and _dt > 2.0:
                        log.warning("🐢 تلگرام: %s %.1f ثانیه طول کشید (%s)", mname, _dt, self._raw_proxy or "direct")
            except Exception as e:
                es = str(e).lower()
                if is_poll:
                    await self._reset_poll_session()
                    if attempt == 1 and "timeout" not in es:
                        continue
                    raise
                if "bad request" in es or "forbidden" in es or "not found" in es:
                    raise
                await self._reset_act_session()
                if attempt == 2:
                    log.error("❌ خطا در ارسال پاسخ به تلگرام (%s via %s): %r", mname, self._raw_proxy or "direct", e)
                    raise
                await asyncio.sleep(0.05)


def make_bot_session(proxy_url):
    """Create a FastAiohttpSession with socks5h remote DNS and isolated action session."""
    return FastAiohttpSession(proxy_url=proxy_url, timeout=12.0)


async def _reset_bot_http_pool(new_proxy=None):
    """Update proxy on bot.session and reset action socket pool so new requests open fresh connections immediately."""
    global PROXY, SESSION
    if new_proxy is not None:
        PROXY = new_proxy
    if bot is not None and hasattr(bot, "session") and bot.session is not None:
        try:
            if hasattr(bot.session, "set_proxy"):
                bot.session.set_proxy(PROXY)
                await bot.session._reset_act_session()
                if hasattr(bot.session, "_reset_poll_session"):
                    await bot.session._reset_poll_session()
        except Exception as e:
            log.debug("reset bot session pool: %r", e)
    try:
        old_s = SESSION
        SESSION = aiohttp.ClientSession(connector=_make_proxy_connector(PROXY))
        if old_s and not old_s.closed:
            await old_s.close()
    except Exception as e:
        log.debug("reset SESSION: %r", e)


async def _on_tg_via_changed():
    """Called when the user toggles tg_via between 'tunnel' and 'system' in the panel."""
    try:
        if not tun_mode():
            _tun_kill()
            _tun_set("off", "حالت VPN سیستم فعال شد")
        found = await detect_proxy()
        if found is not None:
            await _reset_bot_http_pool(found)
        await pick_collect_session()
    except Exception:
        log.exception("_on_tg_via_changed")


def traffic_map():
    """Detailed live breakdown of where every single type of traffic in the application goes and how it routes."""
    t_mode = tun_mode()
    ifc_real = get_set("iface").strip() or IFACE or TEST_NET.get("iface") or real_iface() or "کارت شبکه فیزیکی پیش‌فرض"
    if t_mode:
        bot_via = f"تونل اختصاصی Xray ربات (socks5h://127.0.0.1:{TUN['port'] or TUN_PORT} ← کانفیگ #{TUN['cid'] or '—'} ← کارت {ifc_real})"
        bot_st = f"{'🟢 متصل' if TUN['state']=='ok' else '⏳ ' + TUN['state']} (پینگ: {TUN['ms'] if TUN['ms'] is not None else '—'} ms)"
    else:
        bot_via = f"پروکسی/VPN سیستم ({PROXY or 'مستقیم از روت سیستم'})"
        bot_st = "🟢 فعال (حالت VPN سیستم)"
    chk_ev = tun_check_every()
    tun_via = f"فیلتر انتخابی تونل (socks5h://127.0.0.1:{TUN['port'] or TUN_PORT} ← کانفیگ #{TUN['cid'] or '—'} فقط از سالم‌های آخرین تست)"
    tun_st = f"هر {chk_ev} ثانیه یک‌بار | آخرین پینگ: {TUN['ms'] if TUN['ms'] is not None else '—'} ms" if t_mode else "⏸ غیرفعال (روی حالت VPN سیستم است)"
    goog_via = f"Xray Freedom مقید به کارت فیزیکی «{ifc_real}» (بدون هیچ‌گونه VPN سیستم و بدون تونل ربات)"
    goog_st = "🔴 در حال پینگ هر ۵ ثانیه" if TUN["state"] == "no_internet" else "🟢 آماده (فعال هنگام قطعی تلگرام یا بین دسته‌های تست)"
    col_via = CS.get("name") or (f"socks5h://127.0.0.1:{TUN['port'] or TUN_PORT}" if t_mode else "پروکسی سیستم")
    col_st = "🟢 متصل" if (CS.get("sess") is not None and not CS.get("bad")) else "⚠️ نیازمند بررسی"
    if get_set("test_via") == "system":
        bench_via = "مسیر پیش‌فرض سیستم‌عامل (شامل VPN سیستم در صورت روشن بودن)"
    else:
        bench_via = f"مستقیم از کارت شبکه واقعی «{ifc_real}» (دور زدن کامل VPN سیستم) ← سرور کانفیگ مورد تست (پورت‌های 20000 تا 20250)"
    t_key = get_set("target")
    t_name = TARGETS[t_key][0] if t_key in TARGETS else ("Custom: " + get_set("target_url"))
    bench_st = f"{'🔵 در حال تست' if JOB.get('phase')=='test' else '🟢 آماده'} | IP تست: {TEST_NET.get('ip') or '—'} | IP وی‌پی‌ان: {TEST_NET.get('vpn_ip') or '—'}"
    deliv_on = get_set("deliver_test") == "1"
    deliv_cnt = deliver_test_count()
    deliv_via = ("تحویل آنی از دیتابیس (بدون اجرای Xray — اول از سالم‌های بنچمارک آخر، بعد بنچمارک‌های قبلی)"
                 if not deliv_on else f"تست همزمان {deliv_cnt} کانفیگ با Xray روی کارت «{ifc_real}» قبل از تحویل به کاربر")
    u_st = TGU["state"] if user_enabled() else "خاموش"
    return [
        {
            "icon": "🤖",
            "title": "۱. ارتباط اصلی ربات با تلگرام (دریافت و پاسخ به پیام‌ها)",
            "via": bot_via,
            "mode": "HTTPS over SOCKS5h (حل DNS روی سرور پروکسی بدون تاخیر DNS ایران)",
            "dest": "https://api.telegram.org",
            "status": bot_st,
        },
        {
            "icon": "⏱",
            "title": f"۲. پایش دوره‌ای تونل تلگرام (هر {chk_ev} ثانیه یک‌بار)",
            "via": tun_via,
            "mode": f"بررسی هر {chk_ev} ثانیه با سرور تلگرام؛ فقط از کانفیگ‌های سالمِ آخرین تست (fails=0)",
            "dest": "https://api.telegram.org/bot<TOKEN>/getMe",
            "status": tun_st,
        },
        {
            "icon": "🌐",
            "title": "۳. بررسی مستقیم اینترنت با گوگل (در زمان قطعی تونل یا تست)",
            "via": goog_via,
            "mode": "HTTP مستقیم روی کارت شبکه سخت‌افزاری (در صورت قطعی: تکرار هر ۵ ثانیه تا وصل شدن)",
            "dest": "http://www.google.com/generate_204",
            "status": goog_st,
        },
        {
            "icon": "📡",
            "title": "۴. جمع‌آوری کانال‌های تلگرام و مخازن گیت‌هاب (Collector)",
            "via": f"سشن جمع‌آوری از مسیر: {col_via}",
            "mode": "HTTPS over SOCKS5h (وب‌پریویو کانال‌ها + API گیت‌هاب)",
            "dest": "https://t.me/s/<channel> & https://raw.githubusercontent.com",
            "status": col_st,
        },
        {
            "icon": "🧪",
            "title": "۵. بنچمارک و تست پینگ/سرعت کانفیگ‌ها (Tester)",
            "via": bench_via,
            "mode": f"Xray + curl ({MODE_FA.get(test_mode(), 'پینگ + سرعت')})",
            "dest": f"پینگ: {t_name} ({ping_url()}) | سرعت: Cloudflare ({get_set('speed_mb')} MB)",
            "status": bench_st,
        },
        {
            "icon": "⚡",
            "title": "۶. تحویل کانفیگ به کاربران در ربات (Delivery)",
            "via": deliv_via,
            "mode": "اولویت ۱: سالم‌های بنچمارک آخر (last_batch) | اولویت ۲: سالم‌های بنچمارک‌های قبلی",
            "dest": "ارسال مستقیم در چت کاربر تلگرام",
            "status": "⚡ تحویل آنی (بدون تست)" if not deliv_on else f"🔎 تست {deliv_cnt} کانفیگ قبل از تحویل",
        },
        {
            "icon": "👤",
            "title": "۷. اکانت تلگرام کاربر (Telethon — گروه‌ها و دانلود فایل NPV)",
            "via": f"پروکسی: {PROXY or CS.get('name') or 'مستقیم'}",
            "mode": "MTProto (فقط در صورت لاگین بودن با login_tg.py)",
            "dest": "سرورهای MTProto تلگرام",
            "status": u_st,
        },
    ]


# ───────────────────────── Main & Telegram Tunnel ─────────────────────────
async def detect_proxy():
    """The bot's own Telegram connection goes through the tunnel (if tunnel mode) or the computer's VPN."""
    if tun_mode():
        return await tun_ensure()
    cands = [p.replace("socks5h://", "socks5://", 1) for p in proxy_candidates()]
    cands.append("")

    async def probe(c):
        try:
            if c and ProxyConnector is None:
                return False
            conn = _make_proxy_connector(c) if c else None
            async with aiohttp.ClientSession(connector=conn) as t:
                async with t.get("https://api.telegram.org", timeout=aiohttp.ClientTimeout(total=6)):
                    return True
        except Exception:
            return False

    tasks = [asyncio.ensure_future(probe(c)) for c in cands]
    try:
        for c, t in zip(cands, tasks):
            if await t:
                return c
        return None
    finally:
        for t in tasks:
            t.cancel()


# ───────────────────────── Telegram tunnel: the bot's OWN xray (no system VPN) ─────────────────────────
TUN_PORT = int(os.getenv("TUN_PORT", "21999"))
TUN_CHECK_EVERY = 30      # default fallback interval (seconds); live value read via tun_check_every()
TUN = {
    "proc": None, "port": 0, "cid": None, "ms": None, "state": "off", "msg": "",
    "tried": set(), "since": 0, "lock": None, "fails": 0,
    "last_check": 0, "next_check": 0, "cfg_ping": None, "cfg_speed": None, "force_check": False,
}


def tun_check_every():
    return int(min(max(fnum("tun_check_every", 30.0), 5.0), 3600.0))


def tun_mode():
    return get_set("tg_via") != "system"


def tun_url():
    return f"socks5h://127.0.0.1:{TUN['port']}"


def tun_alive():
    p = TUN["proc"]
    return p is not None and p.returncode is None


def tun_src_mode():
    return "custom" if get_set("tun_src_mode") == "custom" else "top5"


def tun_custom_row():
    raw = (get_set("tun_custom_link") or "").strip()
    if not raw:
        return None
    links = list(extract_links(raw))
    link = links[0] if links else raw
    if not to_outbound(link):
        return None
    return {"id": "دستی", "link": link, "ping": None, "speed": None, "status": "custom", "fails": 0, "score": 1.0, "tier": 0}


def set_tun_custom(link_text, fallback=None, activate=True):
    raw = str(link_text or "").strip()
    if not raw:
        set_set("tun_custom_link", "")
        if fallback is not None:
            set_set("tun_custom_fallback", "1" if fallback else "0")
        return {"ok": False, "msg": "لینک کانفیگ خالی است"}
    links = list(extract_links(raw))
    link = links[0] if links else raw
    if not to_outbound(link):
        return {"ok": False, "msg": "لینک کانفیگ معتبر نیست (فقط vless / vmess / trojan / ss پشتیبانی می‌شود)"}
    set_set("tun_custom_link", link)
    if fallback is not None:
        set_set("tun_custom_fallback", "1" if fallback else "0")
    if activate:
        if get_set("tg_via") == "system":
            set_set("tg_via", "tunnel")
        set_set("tun_src_mode", "custom")
        if CTL.loop is not None:
            run_bg(_on_tun_src_mode_changed)
    return {"ok": True, "link": link, "msg": "کانفیگ دستی ذخیره شد و تونل ربات روی حالت ۲ (کانفیگ دستی) قرار گرفت"}


async def _on_tun_src_mode_changed():
    try:
        if not tun_mode():
            return
        await tun_connect(False)
        await pick_collect_session()
    except Exception:
        log.exception("_on_tun_src_mode_changed")


def tun_info():
    now = int(time.time())
    chk_ev = tun_check_every()
    left = max(0, TUN["next_check"] - now) if TUN.get("next_check") else 0
    return {
        "mode": "tunnel" if tun_mode() else "system",
        "src_mode": tun_src_mode(),
        "custom_fallback": get_set("tun_custom_fallback") == "1",
        "custom_has_link": bool(tun_custom_row()),
        "state": TUN["state"],
        "msg": TUN["msg"],
        "cid": TUN["cid"],
        "ms": TUN["ms"],
        "cfg_ping": TUN.get("cfg_ping"),
        "cfg_speed": TUN.get("cfg_speed"),
        "port": TUN["port"],
        "tried": len(TUN["tried"]),
        "alive": tun_alive(),
        "since": TUN["since"],
        "last_check": time.strftime("%H:%M:%S", time.localtime(TUN["last_check"])) if TUN.get("last_check") else "—",
        "next_in": left,
        "check_every": chk_ev,
    }


def _tun_kill():
    p = TUN["proc"]
    TUN["proc"] = None
    if p is not None:
        _kill(p)


def _tun_set(state, msg=""):
    TUN["state"], TUN["msg"] = state, msg
    if msg:
        log.info("TG TUNNEL [%s] %s", state, msg)


def _tun_score(r, mx):
    """0..1, higher = better. speed mode: 65% speed (relative to the fastest candidate) + 35% ping; ping mode: ping only."""
    ping = r["ping"] or 0
    spd = r["speed"] or 0
    pn = 1.0 / (1.0 + ping / 150.0) if ping > 0 else 0.0
    if get_set("tun_rank") == "ping":
        return pn
    sn = (spd / mx) if mx > 0 else 0.0
    return 0.65 * sn + 0.35 * pn


def tun_candidates():
    """STRICTLY only configs healthy in their LAST test (status free/premium and fails=0). Configs of the latest benchmark come first
    (tier 0), then older ones; inside a tier the best score (speed+ping, see _tun_score) wins. Each row gets 'score' and 'tier'."""
    try:
        last_b = int(get_set("last_batch_id") or 0)
    except ValueError:
        last_b = 0
    rows = [dict(r) for r in q(
        "SELECT id, link, ping, speed, status, COALESCE(last_batch, 0) lb, web_ok FROM configs "
        "WHERE status IN ('free','premium') AND COALESCE(fails, 0) = 0 AND link != '' "
        + "AND web_ok=1 " +
        "AND (COALESCE(ping, 0) > 0 OR COALESCE(speed, 0) > 0)"
    )]
    mx = max([(r["speed"] or 0) for r in rows] or [0])
    for r in rows:
        r["score"] = _tun_score(r, mx)
        r["tier"] = 0 if (last_b > 0 and r["lb"] == last_b) else 1
    rows.sort(key=lambda r: (-r["score"], r["ping"] if r["ping"] else 99999, -(r["speed"] or 0), -r["id"]))      # best really-working config first
    return [r for r in rows if r["id"] not in TUN["tried"]]


async def _tun_start(row):
    _tun_kill()
    ob = to_outbound(row["link"])
    if not ob:
        return False
    if not (shutil.which(XRAY) or os.path.isfile(XRAY)):
        _tun_set("error", "xray not found - set XRAY_PATH in .env")
        return False
    if not (get_set("iface").strip() or IFACE or TEST_NET["iface"]) and not TEST_NET["checked"]:
        try:
            await asyncio.wait_for(check_path(), 90)
        except Exception as e:
            log.debug("check_path before tunnel: %r", e)
    ob = bind_direct(ob, (get_set("iface").strip() or IFACE or None), force_direct=True)
    tmp = tempfile.mkdtemp()
    try:
        cfg = {"log": {"loglevel": "error"},
               "inbounds": [{"listen": "127.0.0.1", "port": TUN_PORT, "protocol": "socks", "settings": {"udp": False}}],
               "outbounds": [ob]}
        path = os.path.join(tmp, "tun.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        proc = await asyncio.create_subprocess_exec(XRAY, "run", "-c", path, stdout=DEVNULL, stderr=DEVNULL)
        if not await wait_port(TUN_PORT, max(6, tun_timeout() + 3), proc):
            _kill(proc)
            return False
        TUN.update(proc=proc, port=TUN_PORT)
        return True
    except Exception as e:
        log.warning("tunnel start failed: %r", e)
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def tun_timeout():
    """Stage 1 limit. Floor 8 s: xray cold start + TLS through a proxy needs more than 2-7 s, lower values reject GOOD configs."""
    return min(max(fnum("tun_timeout", 10.0), 8.0), 60.0)


def tun_tg_timeout():
    """Stage 2 limit (Telegram). Floor 8 s for the same reason."""
    return min(max(fnum("tun_tg_timeout", 8.0), 8.0), 60.0)


async def _tun_get(url, timeout, headers=None, want_body=False):
    """One GET through the tunnel on a fresh connection -> (status, body) or (None, '')."""
    if ProxyConnector is None or not tun_alive():
        return None, ""
    try:
        async with aiohttp.ClientSession(connector=_make_proxy_connector(tun_url())) as sess:
            async with sess.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                if want_body:
                    body = await r.text(errors="ignore")
                else:
                    await r.read()
                    body = ""
                return r.status, body
    except Exception:
        return None, ""


async def _conn_ping(timeout=None):
    """Stage 1: does the config connect at all? A tiny request to Google THROUGH the tunnel."""
    t0 = time.time()
    st, _ = await _tun_get(GOOGLE_URL, timeout or tun_timeout())
    return round((time.time() - t0) * 1000) if st is not None else None


async def _tg_ping(timeout=None):
    """ms to api.telegram.org THROUGH the tunnel, or None. Any real Telegram answer (even 401/429) proves the path works."""
    t0 = time.time()
    st, _ = await _tun_get(f"https://api.telegram.org/bot{TOKEN}/getMe", timeout or tun_timeout())
    return round((time.time() - t0) * 1000) if st in (200, 401, 404, 409, 429) else None


async def _tme_ok(timeout=None):
    """Can the collector read t.me/s/<channel> through the tunnel?"""
    st, body = await _tun_get("https://t.me/s/telegram", timeout or tun_timeout(), headers=HDR, want_body=True)
    return st == 200 and "tgme_" in body


async def _retry(fn, tries=3, timeout=None, gap=1.5):
    """Run a probe up to N times; the first good answer wins. Bad only if EVERY attempt failed."""
    for i in range(tries):
        if not tun_alive():
            return None
        r = await fn(timeout) if timeout else await fn()
        if r is not None and r is not False:
            return r
        if i < tries - 1:
            await asyncio.sleep(gap)
    return None


async def _wait_direct_internet(max_wait=None):
    """Poll plain internet (physical card, NO VPN at all) every 5 s until Google answers.
    When max_wait is None (default), keeps trying indefinitely until Google connects (or tunnel mode is turned off)."""
    t0, tries = time.time(), 0
    while True:
        if await internet_ok(fresh=True):
            return True
        tries += 1
        if not tun_mode():
            return False
        if max_wait is not None and (time.time() - t0 >= max_wait):
            return False
        _tun_set("no_internet", f"گوگل (بدون هیچ VPN) قطع است — تلاش مستمر تا وصل شدن پینگ گوگل (#{tries})...")
        await asyncio.sleep(5)


async def _wait_google_no_vpn_and_retry(row):
    """A tunnel config failed to reach Telegram. Follow the exact recovery protocol:
    1) If tunnel process died, restart the same config and re-ping Telegram.
    2) Check Google directly WITHOUT any VPN (physical network card).
    3) If Google (no VPN) is down -> keep pinging Google without any VPN until it connects!
    4) Once Google is connected -> re-ping the current config with Telegram. Returns ms if alive, or None if the config itself is dead."""
    cid = row["id"]
    _tun_set("checking", f"کانفیگ #{cid}: عدم پاسخ — بررسی پینگ مستقیم گوگل (بدون هیچ‌گونه VPN)...")
    if not tun_alive():
        if await _tun_start(row):
            await asyncio.sleep(0.25)
            ms = await _retry(_tg_ping, 2, max(tun_tg_timeout(), 10.0), 1.5)
            if ms is not None:
                return ms
    if await internet_ok(fresh=True):
        # Google without VPN is up right now; give the current config one more fair check before declaring it dead
        if tun_alive():
            ms_recheck = await _retry(_tg_ping, 2, max(tun_tg_timeout(), 10.0), 1.0)
            if ms_recheck is not None:
                return ms_recheck
        _tun_set("bad", f"کانفیگ #{cid}: پینگ گوگل وصل است اما این کانفیگ قطع شده ← تست ۵ کانفیگ برتر بنچمارک")
        return None
    # Google without VPN is down -> keep trying until Google connects!
    if not await _wait_direct_internet(max_wait=None):
        return None
    _tun_set("connecting", f"پینگ گوگل (بدون VPN) وصل شد — تست مجدد کانفیگ فعلی (#{cid})...")
    if not tun_alive() and not await _tun_start(row):
        return None
    await asyncio.sleep(0.25)
    return await _retry(_tg_ping, 3, max(tun_tg_timeout(), 10.0), 1.5)


async def _tun_try(row, known_ms=None):
    """Start the main tunnel on `row` and verify Telegram reachability. Never rejects a working config on t.me web preview."""
    _tun_set("connecting", f"کانفیگ #{row['id']}: در حال اتصال به تونل اصلی (پینگ بنچمارک: {row['ping']} ms، سرعت: {row['speed']})")
    if not await _tun_start(row):
        return False
    await asyncio.sleep(0.25)
    TUN["cid"] = row["id"]
    TUN["cfg_ping"] = row["ping"]
    TUN["cfg_speed"] = row["speed"]
    ms = await _retry(_tg_ping, 3, max(tun_tg_timeout(), 10.0), 1.2)
    if ms is None and known_ms is not None:
        conn = await _retry(_conn_ping, 2, max(tun_timeout(), 8.0), 1.0)
        if conn is not None:
            ms = known_ms
    if ms is None:
        ms = await _wait_google_no_vpn_and_retry(row)
    if ms is not None:
        now = int(time.time())
        TUN.update(ms=ms, since=now, fails=0, last_check=now, next_check=now + tun_check_every())
        _tun_set("ok", f"کانفیگ #{row['id']}: متصل به تلگرام با پینگ {ms} ms (تست دوره‌ای هر {tun_check_every()} ثانیه)")
        await _reset_bot_http_pool(tun_url())
        return True
    return False


def tun_link():
    """The share link of the config the Telegram tunnel is using right now (for the panel's copy button)."""
    if TUN["cid"] is None:
        return ""
    if TUN["cid"] == "دستی":
        crow = tun_custom_row()
        return crow["link"] if crow else (get_set("tun_custom_link") or "")
    r = q("SELECT link FROM configs WHERE id=?", (TUN["cid"],), one=True)
    return (r["link"] if r else "") or ""


async def _probe_cfg(row):
    """Test a candidate config on a temporary xray port and return its live ping (ms) to Telegram (or Google+Telegram), or None."""
    if ProxyConnector is None:
        return None
    ob = to_outbound(row["link"])
    if not ob:
        return None
    proc, tmp, port = None, tempfile.mkdtemp(), free_port()
    try:
        ob = bind_direct(ob, (get_set("iface").strip() or IFACE or None), force_direct=True)
        cfg = {"log": {"loglevel": "error"},
               "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": False}}],
               "outbounds": [ob]}
        path = os.path.join(tmp, "p.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        proc = await asyncio.create_subprocess_exec(XRAY, "run", "-c", path, stdout=DEVNULL, stderr=DEVNULL)
        if not await wait_port(port, max(8, tun_timeout() + 3), proc):
            return None
        await asyncio.sleep(0.25)
        best = None
        px = f"socks5h://127.0.0.1:{port}"
        tmo = max(tun_tg_timeout(), 10.0)
        for _ in range(2):
            t0 = time.time()
            try:
                async with aiohttp.ClientSession(connector=_make_proxy_connector(px)) as sess:
                    async with sess.get(f"https://api.telegram.org/bot{TOKEN}/getMe",
                                        timeout=aiohttp.ClientTimeout(total=tmo)) as r:
                        await r.read()
                        if r.status in (200, 401, 404, 409, 429):
                            ms = round((time.time() - t0) * 1000)
                            best = ms if best is None else min(best, ms)
                            break
            except Exception:
                await asyncio.sleep(0.4)
        return best
    except Exception as e:
        log.debug("probe cfg #%s: %r", row.get("id"), e)
        return None
    finally:
        if proc is not None:
            _kill(proc)
        shutil.rmtree(tmp, ignore_errors=True)


async def _connect_best_of_batch5():
    """Loop over 5-config batches from tun_candidates(), testing each batch of 5 in parallel and connecting to the best one.
    If Google (no VPN) is down, waits until Google connects before testing so working configs are never discarded."""
    while True:
        if not tun_mode():
            return None
        if not await internet_ok(fresh=False):
            if not await _wait_direct_internet(max_wait=None):
                return None
        rows = tun_candidates()
        if not rows:
            TUN["ms"] = None
            _tun_set("no_configs", f"هیچ کانفیگ سالمی در لیست بنچمارک باقی نمانده (امتحان‌شده: {len(TUN['tried'])}) — تلاش مجدد از ابتدای لیست در ۵ ثانیه...")
            TUN["tried"].clear()
            await asyncio.sleep(5)
            continue
        batch = rows[:5]
        ids_str = ", ".join("#" + str(r["id"]) for r in batch)
        _tun_set("checking", f"تست هم‌زمان ۵ کانفیگ برتر بنچمارک ({ids_str}) برای انتخاب بهترین...")
        res = await asyncio.gather(*[_probe_cfg(r) for r in batch], return_exceptions=True)
        ranked = sorted([(ms, r) for ms, r in zip(res, batch) if isinstance(ms, int)], key=lambda x: (x[0], -x[1].get("score", 0)))
        log.info("TG TUNNEL batch-5 test (%s): %s", ids_str, " | ".join(f"#{r['id']}={ms}ms" for ms, r in ranked) or "none answered")
        if not ranked:
            # Before blaming these 5 configs, verify that direct Google (no VPN) didn't drop during the test!
            if not await internet_ok(fresh=True):
                if not await _wait_direct_internet(max_wait=None):
                    return None
                continue
            for r in batch:
                TUN["tried"].add(r["id"])
            continue
        for ms, winner in ranked:
            if not tun_mode():
                return None
            if await _tun_try(winner, known_ms=ms):
                TUN["tried"].clear()
                log.info("TG TUNNEL: connected to best of top-5 batch: #%s (%d ms)", winner["id"], ms)
                return tun_url()
            TUN["tried"].add(winner["id"])
        for r in batch:
            TUN["tried"].add(r["id"])


async def _connect_custom_mode():
    """Mode 2: Connect using the user's manual custom config (`tun_custom_link`).
    If it fails (and Google no-VPN is up):
      - If `tun_custom_fallback == '1'`, automatically switches `tun_src_mode` to `'top5'` (Mode 1) and connects via top-5 benchmark!
      - Otherwise keeps retrying the custom config after checking Google no-VPN."""
    while True:
        if not tun_mode():
            return None
        if tun_src_mode() != "custom":
            return await _connect_best_of_batch5()
        crow = tun_custom_row()
        if not crow:
            if get_set("tun_custom_fallback") == "1":
                log.warning("TG TUNNEL: custom config is empty/invalid and fallback is ON -> switching to Mode 1 (top-5 benchmark)")
                set_set("tun_src_mode", "top5")
                _tun_set("switching", "کانفیگ دستی ثبت نشده ← انتقال خودکار به حالت ۱ (تست ۵ برتر بنچمارک)...")
                return await _connect_best_of_batch5()
            _tun_set("no_configs", "حالت ۲ (کانفیگ دستی) فعال است اما هنوز لینک کانفیگ معتبری وارد نکرده‌اید")
            await asyncio.sleep(5)
            continue
        if not await internet_ok(fresh=False):
            if not await _wait_direct_internet(max_wait=None):
                return None
        if await _tun_try(crow):
            log.info("TG TUNNEL: connected using user's custom config (Mode 2)")
            return tun_url()
        # _tun_try already checked Google no-VPN and retried crow once Google was confirmed up.
        if get_set("tun_custom_fallback") == "1":
            log.warning("TG TUNNEL: custom config failed while Google is UP and fallback is ON -> auto-switching to Mode 1 (top-5 benchmark)")
            _tun_set("switching", "کانفیگ دستی قطع شد ← انتقال خودکار به حالت ۱ (تست ۵ کانفیگ برتر بنچمارک)...")
            set_set("tun_src_mode", "top5")
            return await _connect_best_of_batch5()
        _tun_set("bad", "کانفیگ دستی وصل نشد (تیک رفتن خودکار به حالت ۱ خاموش است) — تلاش مجدد در ۵ ثانیه...")
        await asyncio.sleep(5)


async def tun_connect(next_cfg=False):
    """Connect the bot tunnel according to the selected mode:
    - Mode 2 ('custom'): connect to the user's custom config (and auto-fallback to Mode 1 if enabled and dead).
    - Mode 1 ('top5'): test 5 best benchmark configs at a time and choose the best one."""
    if TUN["lock"] is None:
        TUN["lock"] = asyncio.Lock()
    async with TUN["lock"]:
        if tun_src_mode() == "custom" and not next_cfg:
            return await _connect_custom_mode()
        if next_cfg and TUN["cid"] is not None:
            if TUN["cid"] == "دستی":
                set_set("tun_src_mode", "top5")
            else:
                TUN["tried"].add(TUN["cid"])
        return await _connect_best_of_batch5()


async def tun_pick_top5():
    """Called ONLY after a benchmark of 'all healthy' or 'all healthy + new' finishes:
    - If Mode 2 ('custom') is active and connected, keeps the user's custom config untouched.
    - If Mode 1 ('top5') is active, takes the top 5 best configs from the benchmark, tests all 5 in parallel, and connects to the best one."""
    if not tun_mode():
        return
    if tun_src_mode() == "custom":
        if tun_alive() and TUN["cid"] == "دستی":
            cur_ms = await _retry(_tg_ping, 2, max(tun_tg_timeout(), 8.0), 1.0)
            if cur_ms is not None:
                TUN["ms"] = cur_ms
                _tun_set("ok", f"کانفیگ دستی: متصل و پایدار ({cur_ms} ms)")
                return
        await tun_connect(False)
        return
    if TUN["lock"] is None:
        TUN["lock"] = asyncio.Lock()
    if TUN["lock"].locked():
        return
    async with TUN["lock"]:
        TUN["tried"].clear()
        if not await internet_ok(fresh=False):
            if not await _wait_direct_internet(max_wait=None):
                return
        rows = tun_candidates()[:5]
        if not rows:
            return
        ids_str = ", ".join("#" + str(r["id"]) for r in rows)
        _tun_set("checking", f"بنچمارک تمام شد — تست هم‌زمان ۵ کانفیگ برتر ({ids_str}) و اتصال به بهترین...")
        res = await asyncio.gather(*[_probe_cfg(r) for r in rows], return_exceptions=True)
        ranked = sorted([(ms, r) for ms, r in zip(res, rows) if isinstance(ms, int)], key=lambda x: (x[0], -x[1].get("score", 0)))
        log.info("TG TUNNEL top-5 after benchmark: %s", " | ".join(f"#{r['id']}={ms}ms" for ms, r in ranked) or "none answered")
        if not ranked:
            if not tun_alive():
                await _connect_best_of_batch5()
            else:
                cur_ms = await _retry(_tg_ping, 2, max(tun_tg_timeout(), 8.0), 1.0)
                if cur_ms is not None:
                    TUN["ms"] = cur_ms
                    _tun_set("ok", f"کانفیگ فعلی #{TUN['cid']} حفظ شد (پینگ: {cur_ms} ms)")
                else:
                    await _connect_best_of_batch5()
            return
        if tun_alive() and TUN["cid"] == ranked[0][1]["id"]:
            cur_ms = await _retry(_tg_ping, 2, max(tun_tg_timeout(), 8.0), 1.0)
            if cur_ms is not None:
                now = int(time.time())
                TUN.update(ms=cur_ms, fails=0, last_check=now, next_check=now + tun_check_every())
                _tun_set("ok", f"کانفیگ #{TUN['cid']}: بهترین در بین ۵ کانفیگ برتر بنچمارک ({cur_ms} ms)")
                return
        for ms, row in ranked:
            if await _tun_try(row, known_ms=ms):
                TUN["tried"].clear()
                log.info("TG TUNNEL: connected to the best of top-5 after benchmark: #%s (%d ms)", row["id"], ms)
                return
            TUN["tried"].add(row["id"])
        if not tun_alive():
            await _connect_best_of_batch5()


async def tun_use_best(top5=False):
    if top5:
        await tun_pick_top5()
    elif not tun_alive():
        await tun_connect(False)


async def tun_ensure():
    if tun_alive() and TUN["cid"] is not None:
        if await _retry(_tg_ping, 2, max(tun_tg_timeout(), 8.0), 1.0) is not None:
            return tun_url()
    return await tun_connect(False)


async def tun_next():
    """Panel button: drop the current config and test the next top-5 batch from the benchmark."""
    _tun_set("switching", "در حال تست ۵ کانفیگ برتر بعدی از لیست بنچمارک...")
    return await tun_connect(True)


def tun_check_now():
    """Trigger an immediate check of the current tunnel config without waiting for the timer."""
    TUN["force_check"] = True
    return True


async def tun_watch_loop():
    """Every `tun_check_every()` seconds: check the active tunnel config with Telegram.
    - As long as the current config responds, NEVER drop or replace it!
    - If it fails to respond:
      1) Check Google ping WITHOUT any VPN.
      2) If Google (no VPN) is down, keep trying Google every 5s until it connects, then re-ping the current config.
      3) If Google is up and the current config is still dead:
         - In Mode 2 ('custom'): if `tun_custom_fallback == '1'`, auto-switch to Mode 1 ('top5') and test the 5 best benchmark configs; otherwise retry the custom config.
         - In Mode 1 ('top5'): take a batch of 5 best configs from the benchmark, test all 5, and connect to the best one."""
    while True:
        try:
            t_wait0 = time.time()
            TUN["force_check"] = False
            while True:
                ev = tun_check_every()
                TUN["next_check"] = int(t_wait0 + ev)
                if TUN.get("force_check") or (time.time() - t_wait0 >= ev):
                    TUN["force_check"] = False
                    break
                await asyncio.sleep(1)
            if not (READY["ok"] and tun_mode()) or (TUN["lock"] is not None and TUN["lock"].locked()):
                continue
            cid = TUN["cid"]
            if tun_src_mode() == "custom":
                row = tun_custom_row()
            else:
                row = q("SELECT id, link, ping, speed, status, COALESCE(fails,0) fails FROM configs WHERE id=?", (cid,), one=True) if cid is not None else None
            if not row:
                await tun_connect(False)
                continue
            busy = JOB.get("phase") in ("collect", "test")
            ms = await _retry(_tg_ping, 3, max(tun_tg_timeout(), 12.0 if busy else 8.0), 1.5) if tun_alive() else None
            now = int(time.time())
            ev = tun_check_every()
            TUN["last_check"] = now
            TUN["next_check"] = now + ev
            if ms is not None:
                TUN.update(ms=ms, fails=0)
                lbl = "کانفیگ دستی" if cid == "دستی" else f"کانفیگ #{cid}"
                _tun_set("ok", f"{lbl}: اتصال پایدار است (پینگ تلگرام: {ms} ms — بررسی هر {ev} ثانیه)")
                continue
            if TUN["lock"] is None:
                TUN["lock"] = asyncio.Lock()
            if TUN["lock"].locked():
                continue
            async with TUN["lock"]:
                log.warning("TG TUNNEL: periodic check (%ds) failed on config #%s -> running Google no-VPN check", ev, cid)
                ms_recovered = await _wait_google_no_vpn_and_retry(row)
                if ms_recovered is not None:
                    now2 = int(time.time())
                    TUN.update(ms=ms_recovered, fails=0, last_check=now2, next_check=now2 + tun_check_every())
                    lbl = "کانفیگ دستی" if cid == "دستی" else f"کانفیگ #{cid}"
                    _tun_set("ok", f"{lbl}: پس از وصل شدن پینگ گوگل، اتصال کانفیگ برقرار است ({ms_recovered} ms)")
                    await _reset_bot_http_pool(tun_url())
                    continue
                if tun_src_mode() == "custom":
                    if get_set("tun_custom_fallback") == "1":
                        log.warning("TG TUNNEL: custom config died while Google is UP and fallback checkbox is ON -> auto-switching to Mode 1 (top-5 benchmark)")
                        _tun_set("switching", "کانفیگ دستی قطع شد ← انتقال خودکار به حالت ۱ (تست ۵ کانفیگ برتر بنچمارک)...")
                        set_set("tun_src_mode", "top5")
                        await _connect_best_of_batch5()
                    else:
                        await _connect_custom_mode()
                else:
                    if cid is not None:
                        TUN["tried"].add(cid)
                    await _connect_best_of_batch5()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("tun_watch_loop")


CTL = SimpleNamespace(
    start_import=start_import, start_npv_folder=start_npv_folder, imp=lambda: dict(IMP), npv=npv_stats, npv_recent=npv_recent,
    start_auto=start_auto, get=get_set, set=set_set, job=JOB, net=TEST_NET, start=start_job, stop=stop_job, bg=run_bg,
    check=check_path, src_stats=lambda: list(SRC_STATS), last_test=lambda: LAST_TEST["text"], ifaces=list_ifaces,
    keys=tuple(DEFAULTS), loop=None, cs=CS, report=lambda: dict(LAST_REPORT), wipe=lambda: wipe_configs(), reset_gemini=reset_gemini_dead,
    unit=lambda: (unit_name(), unit_div()), targets=lambda: [(k, v[0]) for k, v in TARGETS.items()],
    tun=lambda: tun_info(), set_test_ids=set_test_ids, tun_link=lambda: tun_link(), tun_next=lambda: _threadsafe(tun_next), tun_check_now=tun_check_now, set_tun_custom=set_tun_custom,
    poll_channel=lambda s: poll_channel(s), bot_proxy=lambda: PROXY, add_sources=lambda t: add_sources(t),
    add_manual=lambda t, title="": add_manual(t, title), list_pastes=list_manual_pastes, toggle_source=toggle_source,
    toggle_all_sources=toggle_all_sources, toggle_paste=toggle_paste, toggle_all_pastes=toggle_all_pastes,
    del_paste=del_paste, reingest_paste=reingest_paste, tg_user=lambda: (TGU["state"] if user_enabled() else "off"),
    traffic_map=traffic_map,
)


READY = {"ok": False}


_HB = {"t": time.perf_counter(), "tid": 0}


async def _hb_loop():
    _HB["tid"] = threading.get_ident()
    while True:
        _HB["t"] = time.perf_counter()
        await asyncio.sleep(0.2)


def _stall_thread():
    import sys as _sys, traceback as _tb
    seen = 0.0
    while True:
        time.sleep(0.5)
        lag = time.perf_counter() - _HB["t"]
        if lag > 1.5 and _HB["tid"] and _HB["t"] != seen:
            seen = _HB["t"]
            fr = _sys._current_frames().get(_HB["tid"])
            if fr:
                log.warning("⚠️ STALL: حلقهٔ ربات %.1f ثانیه قفل است؛ کد مقصر:\n%s", lag, "".join(_tb.format_stack(fr)[-7:]))


def seed_channels():
    """First run only: load the bundled channel list from channels.txt."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "channels.txt")
    if q("SELECT 1 FROM settings WHERE k='channels_seeded'", one=True) or not os.path.isfile(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        names = [x.strip() for x in f if x.strip() and not x.lstrip().startswith("#")]
    add_sources("\n".join(names))
    set_set("channels_seeded", "1")


async def main():
    global SESSION, DIRECT, PORTS, PROXY, bot
    t_main = time.time()
    await asyncio.to_thread(_refresh_hw_net_sync)
    CTL.loop = asyncio.get_running_loop()
    cap_premium()
    seed_channels()
    PORTS = asyncio.Queue()
    for p in range(20000, 20250):
        PORTS.put_nowait(p)
    asyncio.create_task(auto_loop())
    asyncio.create_task(tun_watch_loop())
    asyncio.create_task(_hb_loop())
    threading.Thread(target=_stall_thread, daemon=True, name="stall").start()
    while True:
        found = await detect_proxy()
        if found is not None:
            break
        log.error("Telegram unreachable. Retrying in 5s...")
        await asyncio.sleep(5)
    PROXY = found
    log.info("startup: proxy detection took %.1fs", time.time() - t_main)
    log.info("Telegram reachable %s", f"via {PROXY}" if PROXY else "directly")
    SESSION = aiohttp.ClientSession(connector=_make_proxy_connector(PROXY))
    DIRECT = aiohttp.ClientSession()
    await pick_collect_session()
    log.info("startup: collect path ready after %.1fs - bot is starting", time.time() - t_main)
    bot = Bot(TOKEN, session=make_bot_session(PROXY),
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        me = await bot.get_me()
        _BOT_USERNAME["v"] = me.username or ""
    except Exception:
        pass
    READY["ok"] = True
    asyncio.create_task(startup_check())
    while True:
        try:
            await dp.start_polling(bot, handle_signals=False, polling_timeout=6)
            break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            READY["ok"] = False
            log.error("Telegram connection failed (%s: %s). Retrying in 5s... (tunnel/VPN problem?)", type(e).__name__, str(e)[:120])
            await asyncio.sleep(5)
            try:
                found2 = await detect_proxy()
                if found2 is not None:
                    await _reset_bot_http_pool(found2)
                    log.info("Telegram reachable again via %s", PROXY or "direct")
            except Exception as e2:
                log.debug("re-detect failed: %r", e2)
            READY["ok"] = True


def run_engine():
    try:
        asyncio.run(main())
    except Exception:
        log.exception("engine crashed")


if __name__ == "__main__":
    threading.Thread(target=run_engine, daemon=True, name="engine").start()   # bot + collector + tester
    if os.getenv("HEADLESS", "").strip() == "1":     # headless mode: no window, keep the engine alive (Ctrl+C to stop)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    else:
        panel.run_gui(q, CTL, lambda: bot, READY)                                   # the control window (main thread)
    kill_job_procs()
    _tun_kill()
    os._exit(0)