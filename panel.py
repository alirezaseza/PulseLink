# -*- coding: utf-8 -*-
"""Control window for PulseLink - a normal Python (Tkinter) window, NOT a web page.

bot.py runs the engine in a background thread and calls run_gui() from the main thread.
Nothing to install: tkinter ships with Python on Windows (and `sudo apt install python3-tk` on Linux).
The labels are English on purpose: Tk on Windows cannot shape/connect Persian letters properly.
"""
import asyncio, html, logging, re, time
from collections import deque

# ───────── live log buffer (feeds the terminal in the window) ─────────
LOGS = deque(maxlen=2000)
NET = {"down": False, "since": 0.0, "count": 0, "total": 0.0}
CTR = {"n": 0}


class RingHandler(logging.Handler):
    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)[-1500:]
            CTR["n"] += 1
            LOGS.append({"id": CTR["n"], "t": time.strftime("%H:%M:%S", time.localtime(record.created)),
                         "lvl": record.levelname, "msg": msg})
            if msg.startswith("Internet down"):
                NET["down"], NET["since"] = True, time.time()
                NET["count"] += 1
            elif msg.startswith("Internet back"):
                if NET["down"]:
                    NET["total"] += time.time() - NET["since"]
                NET["down"] = False
        except Exception:
            pass


# attach to both "bot" and "aiogram" loggers so any Telegram/network error is immediately visible in the panel terminal
_rh = RingHandler()
logging.getLogger("bot").addHandler(_rh)
logging.getLogger("aiogram").addHandler(_rh)


def live_stats(q):
    now = int(time.time())
    r_add = q(
        "SELECT COALESCE(SUM(added > ?), 0) a1h, COUNT(*) a24h FROM configs WHERE added > ?",
        (now - 3600, now - 86400),
        one=True,
    )
    r_tst = q(
        "SELECT COALESCE(SUM(last_test > ?), 0) t15m, COUNT(*) t1h, "
        "COALESCE(SUM(status IN ('free','premium')), 0) ok1h, "
        "COALESCE(SUM(status = 'dead'), 0) dead1h "
        "FROM configs WHERE last_test > ?",
        (now - 900, now - 3600),
        one=True,
    )
    out = {
        "added_1h": (r_add["a1h"] or 0) if r_add else 0,
        "added_24h": (r_add["a24h"] or 0) if r_add else 0,
        "tested_15m": (r_tst["t15m"] or 0) if r_tst else 0,
        "tested_1h": (r_tst["t1h"] or 0) if r_tst else 0,
        "alive_1h": (r_tst["ok1h"] or 0) if r_tst else 0,
        "dead_1h": (r_tst["dead1h"] or 0) if r_tst else 0,
    }
    by = {r["k"]: r["c"] for r in q("SELECT substr(source,1,2) k, COUNT(*) c FROM configs WHERE added>? GROUP BY k", (now - 86400,))}
    out["tg_24h"], out["gh_24h"], out["npv_24h"] = by.get("tg", 0), by.get("gh", 0), by.get("np", 0)
    total = NET["total"] + ((time.time() - NET["since"]) if NET["down"] else 0)
    out["net"] = {"down": NET["down"], "count": NET["count"], "total": int(total)}
    return out


def fmt_dur(s):
    s = int(round(s))
    return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


# ───────── colours ─────────
BG, PANEL, FG, MUTED = "#0f1220", "#1a1f36", "#e8eaf6", "#9aa3c7"
GREEN, BLUE, RED, PURPLE, GRAY = "#16a34a", "#2563eb", "#dc2626", "#7c3aed", "#374151"
OKC, BADC, WARNC = "#4ade80", "#f87171", "#fbbf24"
LOGCOL = {"INFO": "#86efac", "WARNING": "#fbbf24", "ERROR": "#f87171", "CRITICAL": "#f87171", "DEBUG": "#94a3b8"}
PHASE = {"idle": "Idle", "collect": "COLLECTING", "test": "TESTING", "wait": "Waiting for next cycle", "blocked": "BLOCKED"}


def run_gui(q, ctl, bot_get, ready):
    try:                                    # 1) modern window (pywebview)  2) simple Tk window  3) console only
        import panel_web
        if panel_web.run_web(q, ctl, bot_get, ready):
            return
    except Exception as e:
        print("PANEL: modern window unavailable (%r)" % (e,))
    try:
        import tkinter as tk
        from tkinter import ttk
    except ImportError:
        print("PANEL: tkinter is not installed -> no window. Windows: reinstall Python (tcl/tk is included). "
              "Linux: sudo apt install python3-tk. The bot itself keeps running; press Ctrl+C to quit.")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    try:
        app = App(tk, ttk, q, ctl, bot_get, ready)
    except Exception as e:                    # no display (ssh / server) etc.
        print("PANEL: could not open the window:", e, "- the bot keeps running, press Ctrl+C to quit.")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    app.run()


class App:
    def __init__(self, tk, ttk, q, ctl, bot_get, ready):
        self.tk, self.ttk, self.q, self.ctl, self.bot_get, self.ready = tk, ttk, q, ctl, bot_get, ready
        self.last_log = 0
        self.ticks = 0
        self.cfg_links = {}
        self.root = r = tk.Tk()
        r.title("PulseLink Panel")
        r.geometry("1150x820")
        r.minsize(980, 640)
        r.configure(bg=BG)
        r.protocol("WM_DELETE_WINDOW", self.close)
        self.style()
        self.build()
        self.tick()

    # ───── helpers ─────
    def style(self):
        ttk = self.ttk
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", background=PANEL, foreground=FG, padding=(16, 7), font=("Segoe UI", 10, "bold"))
        s.map("TNotebook.Tab", background=[("selected", "#4f46e5")])
        s.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=24, borderwidth=0)
        s.configure("Treeview.Heading", background="#2a3050", foreground=FG, font=("Segoe UI", 9, "bold"))
        s.map("Treeview", background=[("selected", "#4f46e5")])
        s.configure("Horizontal.TProgressbar", troughcolor=BG, background="#06b6d4", thickness=14)
        s.configure("TCombobox", fieldbackground="#0f1220", background=PANEL, foreground=FG)

    def lab(self, parent, text="", fg=FG, bg=PANEL, **kw):
        return self.tk.Label(parent, text=text, fg=fg, bg=bg, **kw)

    def btn(self, parent, text, color, cmd, padx=12, pady=6, **kw):
        return self.tk.Button(parent, text=text, command=cmd, bg=color, fg="white", activebackground=color,
                              activeforeground="white", relief="flat", padx=padx, pady=pady, cursor="hand2", **kw)

    def entry(self, parent, width=10):
        return self.tk.Entry(parent, width=width, bg=BG, fg=FG, insertbackground=FG, relief="flat",
                             highlightthickness=1, highlightbackground="#333a5e", highlightcolor="#6366f1")

    def row(self, parent):
        f = self.tk.Frame(parent, bg=PANEL)
        f.pack(fill="x", pady=3)
        return f

    def toast(self, text, color=OKC):
        self.status.config(text=text, fg=color)
        self.root.after(5000, lambda: self.status.config(text=""))

    def set_entry(self, e, v):
        if self.root.focus_get() is not e:
            e.delete(0, "end")
            e.insert(0, str(v))

    def close(self):
        self.root.destroy()

    def run(self):
        self.root.mainloop()

    # ───── layout ─────
    def build(self):
        tk, ttk = self.tk, self.ttk
        self.status = tk.Label(self.root, text="", bg=BG, fg=OKC, anchor="w", font=("Segoe UI", 10, "bold"))
        self.status.pack(side="bottom", fill="x", padx=12, pady=(0, 6))
        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self.tab_dash, self.tab_src, self.tab_cfg, self.tab_usr = (tk.Frame(nb, bg=BG) for _ in range(4))
        nb.add(self.tab_dash, text="  Dashboard  ")
        nb.add(self.tab_src, text="  Sources  ")
        nb.add(self.tab_cfg, text="  Working configs  ")
        nb.add(self.tab_usr, text="  Users  ")
        nb.bind("<<NotebookTabChanged>>", lambda e: (self.refresh_slow(), self.refresh_sources(), self.refresh_cfgs()))
        self.build_dash()
        self.build_sources()
        self.build_configs()
        self.build_users()

    def build_dash(self):
        tk, ttk = self.tk, self.ttk
        d = self.tab_dash
        # stat cards
        cards = tk.Frame(d, bg=BG)
        cards.pack(fill="x", pady=(4, 6))
        self.cards = {}
        names = [("users", "Users"), ("prem_users", "Premium users"), ("free", "Free cfgs"), ("premium", "Premium cfgs"), ("gemini", "Gemini cfgs ✨"),
                 ("new", "Untested"), ("dead", "Dead"), ("last", "Last test"),
                 ("added_1h", "Collected 1h"), ("added_24h", "Collected 24h"), ("tg", "Telegram 24h"), ("gh", "GitHub 24h"),
                 ("npv", "NPV cfgs 24h"), ("npv_f", "NPV files"), ("npv_ok", "NPV converted OK"), ("npv_x", "NPV failed"), ("npv_l", "Links from NPV"), ("tested", "Tested 15m"), ("alive", "Alive 1h"), ("deadh", "Dead 1h"), ("net", "Internet")]
        for i, (k, t) in enumerate(names):
            c = tk.Frame(cards, bg=PANEL, padx=8, pady=4)
            c.grid(row=i // 10, column=i % 10, padx=3, pady=3, sticky="nsew")
            cards.grid_columnconfigure(i % 10, weight=1, uniform="c")
            tk.Label(c, text=t, bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack()
            v = tk.Label(c, text="-", bg=PANEL, fg=FG, font=("Segoe UI", 13, "bold"))
            v.pack()
            self.cards[k] = v

        # control
        box = tk.LabelFrame(d, text=" Control ", bg=PANEL, fg=FG, padx=10, pady=6)
        box.pack(fill="x", pady=4)
        r1 = self.row(box)
        self.auto_var = tk.BooleanVar(value=False)
        self.auto_cb = tk.Checkbutton(r1, text="Auto mode (collect, then test, by itself)", variable=self.auto_var,
                                      command=lambda: self.setkey("mode", "auto" if self.auto_var.get() else "manual"),
                                      bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=FG,
                                      font=("Segoe UI", 10, "bold"))
        self.auto_cb.pack(side="left", padx=(0, 8))
        self.gem_auto_var = tk.BooleanVar(value=True)
        tk.Checkbutton(r1, text="Test Gemini in Auto mode ✨", variable=self.gem_auto_var,
                       command=lambda: self.setkey("gemini_auto", "1" if self.gem_auto_var.get() else "0"),
                       bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=FG).pack(side="left", padx=(0, 10))
        self.btn(r1, "Collect now", GREEN, lambda: self.act("collect")).pack(side="left", padx=2)
        self.btn(r1, "Test new", BLUE, lambda: self.act("test")).pack(side="left", padx=2)
        self.btn(r1, "Test new + previously OK", PURPLE, lambda: self.act("recheck")).pack(side="left", padx=2)
        self.btn(r1, "Retest all (incl. dead)", PURPLE, lambda: self.act("retest")).pack(side="left", padx=2)
        self.btn(r1, "Test Gemini ✨", PURPLE, lambda: self.act("test_gemini")).pack(side="left", padx=2)
        self.btn(r1, "Real test 🌐 (sites really open)", BLUE, lambda: self.act("test_real")).pack(side="left", padx=2)
        self.btn(r1, "Start auto now", GREEN, self.start_auto).pack(side="left", padx=2)
        self.btn(r1, "STOP", RED, self.stop, font=("Segoe UI", 11, "bold"), width=10).pack(side="left", padx=(14, 2))

        r1b = self.row(box)
        self.lab(r1b, "Telegram chat export (zip / folder / result.json / html / npv):").pack(side="left")
        self.imp_test = tk.BooleanVar(value=True)
        tk.Checkbutton(r1b, text="test new ones after import", variable=self.imp_test, bg=PANEL, fg=FG, selectcolor=BG,
                       activebackground=PANEL, activeforeground=FG).pack(side="left", padx=8)
        self.btn(r1b, "Import files...", BLUE, lambda: self.import_pick(False), pady=3).pack(side="left", padx=2)
        self.btn(r1b, "Import folder...", PURPLE, lambda: self.import_pick(True), pady=3).pack(side="left", padx=2)
        self.btn(r1b, "Convert NPV folder...", GREEN, self.npv_folder_pick, pady=3).pack(side="left", padx=2)
        self.imp_lbl = self.lab(r1b, "", fg=MUTED)
        self.imp_lbl.pack(side="left", padx=10)

        r2 = self.row(box)
        self.lab(r2, "Collect configs from the last (hours):").pack(side="left")
        self.win = self.entry(r2, 6)
        self.win.pack(side="left", padx=6)
        for h in (1, 2, 6, 12, 24, 48):
            self.btn(r2, str(h), BLUE, lambda h=h: self.set_window(h), padx=8, pady=2).pack(side="left", padx=1)
        self.btn(r2, "Save", GREEN, lambda: self.setkey("window_h", self.win.get(), number=True), pady=2).pack(side="left", padx=6)

        r3 = self.row(box)
        self.npv_var, self.block_var, self.pre_var = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        for var, text, key in ((self.npv_var, "Collect NPV files", "npv"),
                               (self.block_var, "Block tests if they would go through the VPN", "block_vpn"),
                               (self.pre_var, "Test before giving to user", "deliver_test")):
            tk.Checkbutton(r3, text=text, variable=var, command=lambda v=var, k=key: self.setkey(k, "1" if v.get() else "0"),
                           bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=FG).pack(side="left", padx=(0, 10))
        self.lab(r3, "Count:").pack(side="left")
        self.deliv_cnt = self.entry(r3, 4)
        self.deliv_cnt.pack(side="left", padx=4)
        self.btn(r3, "Save", GREEN, lambda: self.setkey("deliver_test_cnt", self.deliv_cnt.get(), number=True), pady=2).pack(side="left", padx=(0, 10))
        self.lab(r3, "Auto cycle (min):").pack(side="left")
        self.pause = self.entry(r3, 5)
        self.pause.pack(side="left", padx=4)
        self.btn(r3, "Save", GREEN, lambda: self.setkey("auto_every", self.pause.get(), number=True), pady=2).pack(side="left", padx=(0, 10))
        self.lab(r3, "Bot tunnel retest (sec):").pack(side="left")
        self.tun_ev = self.entry(r3, 5)
        self.tun_ev.pack(side="left", padx=4)
        self.btn(r3, "Save", GREEN, lambda: self.setkey("tun_check_every", self.tun_ev.get(), number=True), pady=2).pack(side="left")

        r3t = self.row(box)
        self.lab(r3t, "Tunnel mode:").pack(side="left")
        self.tun_src_cb = ttk.Combobox(r3t, state="readonly", width=26, values=["1: Top-5 Benchmark", "2: My Custom Config"])
        self.tun_src_cb.pack(side="left", padx=6)
        self.tun_src_cb.bind("<<ComboboxSelected>>", lambda e: self.setkey("tun_src_mode", "custom" if self.tun_src_cb.current() == 1 else "top5"))
        self.lab(r3t, "Custom cfg:").pack(side="left", padx=(6, 0))
        self.tun_custom_e = self.entry(r3t, 32)
        self.tun_custom_e.pack(side="left", padx=4)
        self.tun_fb_var = tk.BooleanVar(value=True)
        tk.Checkbutton(r3t, text="Auto fallback to Mode 1 if custom disconnects", variable=self.tun_fb_var,
                       command=lambda: self.setkey("tun_custom_fallback", "1" if self.tun_fb_var.get() else "0"),
                       bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=FG).pack(side="left", padx=6)
        self.btn(r3t, "Connect Custom", GREEN, self.save_tun_custom_tk, pady=2).pack(side="left", padx=4)
        self.lab(r3t, "Gemini Top N:").pack(side="left", padx=(8, 0))
        self.gem_top_e = self.entry(r3t, 5)
        self.gem_top_e.pack(side="left", padx=4)
        self.btn(r3t, "Save", GREEN, lambda: self.setkey("gemini_test_top_n", self.gem_top_e.get(), number=True), pady=2).pack(side="left")
        self.lab(r3t, "Min Gemini to Show:").pack(side="left", padx=(8, 0))
        self.gem_min_e = self.entry(r3t, 4)
        self.gem_min_e.pack(side="left", padx=4)
        self.btn(r3t, "Save", GREEN, lambda: self.setkey("gemini_min_show", self.gem_min_e.get(), number=True), pady=2).pack(side="left")

        r3g = self.row(box)
        self.gem_dt_var = tk.BooleanVar(value=True)
        tk.Checkbutton(r3g, text="Test Gemini config before giving to user ✨", variable=self.gem_dt_var,
                       command=lambda: self.setkey("gemini_deliver_test", "1" if self.gem_dt_var.get() else "0"),
                       bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=FG,
                       font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 8))
        self.lab(r3g, "Rounds before giving:").pack(side="left", padx=(8, 0))
        self.gem_dr_e = self.entry(r3g, 4)
        self.gem_dr_e.pack(side="left", padx=4)
        self.btn(r3g, "Save", GREEN, lambda: self.setkey("gemini_deliver_rounds", self.gem_dr_e.get(), number=True), pady=2).pack(side="left")
        self.lab(r3g, "Rounds in main Gemini test:").pack(side="left", padx=(8, 0))
        self.gem_r_e = self.entry(r3g, 4)
        self.gem_r_e.pack(side="left", padx=4)
        self.btn(r3g, "Save", GREEN, lambda: self.setkey("gemini_rounds", self.gem_r_e.get(), number=True), pady=2).pack(side="left")
        self.lab(r3g, "Allowed countries:").pack(side="left", padx=(8, 0))
        self.gem_cc_e = self.entry(r3g, 14)
        self.gem_cc_e.pack(side="left", padx=4)
        self.btn(r3g, "Save", GREEN, lambda: self.setkey("gemini_ok_cc", self.gem_cc_e.get()), pady=2).pack(side="left")

        r4 = self.row(box)
        self.lab(r4, "Benchmark route:").pack(side="left")
        self.via = ttk.Combobox(r4, state="readonly", width=34, values=[
            "direct  (real network card, bypasses the VPN)", "system  (normal route of this PC, VPN included)"])
        self.via.pack(side="left", padx=6)
        self.via.bind("<<ComboboxSelected>>", lambda e: self.setkey("test_via", "direct" if self.via.current() == 0 else "system"))
        self.lab(r4, "Network card:").pack(side="left", padx=(10, 0))
        self.iface = ttk.Combobox(r4, width=22, values=[])
        self.iface.pack(side="left", padx=6)
        self.btn(r4, "Save", GREEN, lambda: self.setkey("iface", self.iface.get().strip()), pady=2).pack(side="left")
        self.btn(r4, "Check test path", BLUE, self.check_path, pady=2).pack(side="left", padx=8)

        r5 = self.row(box)
        self.lab(r5, "Benchmark site:").pack(side="left")
        self.tgt = ttk.Combobox(r5, state="readonly", width=12, values=[k for k, _ in self.ctl.targets()] + ["custom"])
        self.tgt.pack(side="left", padx=6)
        self.tgt.bind("<<ComboboxSelected>>", lambda e: self.setkey("target", self.tgt.get()))
        self.lab(r5, "Custom URL:").pack(side="left", padx=(10, 0))
        self.turl = self.entry(r5, 34)
        self.turl.pack(side="left", padx=6)
        self.btn(r5, "Save", GREEN, lambda: self.save_turl(), pady=2).pack(side="left")
        self.lab(r5, "Speed URL (optional):").pack(side="left", padx=(10, 0))
        self.surl = self.entry(r5, 26)
        self.surl.pack(side="left", padx=6)
        self.btn(r5, "Save", GREEN, lambda: self.setkey("speed_url", self.surl.get()), pady=2).pack(side="left")

        r6 = self.row(box)
        self.tier_e, self.tier_l = {}, {}
        for key, text in (("free_min", "Free from:"), ("free_max", "to:"), ("prem_min", "Premium from:"), ("prem_ping", "max ping (ms):")):
            lb = self.lab(r6, text)
            lb.pack(side="left", padx=(8, 0))
            e = self.entry(r6, 6)
            e.pack(side="left", padx=4)
            self.tier_e[key] = e
            self.tier_l[key] = lb
        self.lab(r6, "Unit:").pack(side="left", padx=(10, 0))
        self.unit_cb = ttk.Combobox(r6, state="readonly", width=8, values=["Mbit/s", "MB/s"])
        self.unit_cb.pack(side="left", padx=4)
        self.unit_cb.bind("<<ComboboxSelected>>", lambda e: self.set_unit())
        self.lab(r6, "Test download (MB):").pack(side="left", padx=(10, 0))
        self.smb = self.entry(r6, 5)
        self.smb.pack(side="left", padx=4)
        self.btn(r6, "Save ranges", GREEN, lambda: self.save_tiers(), pady=2).pack(side="left", padx=8)

        # job status
        js = tk.LabelFrame(d, text=" Job ", bg=PANEL, fg=FG, padx=10, pady=6)
        js.pack(fill="x", pady=4)
        top = self.row(js)
        self.phase = tk.Label(top, text="Idle", bg=BG, fg=FG, font=("Segoe UI", 11, "bold"), padx=12, pady=3)
        self.phase.pack(side="left")
        self.jobmsg = self.lab(top, "", fg=MUTED)
        self.jobmsg.pack(side="left", padx=10)
        mid = self.row(js)
        self.lab(mid, "New configs this round:", fg=MUTED).pack(side="left")
        self.cnew = tk.Label(mid, text="0", bg=PANEL, fg=OKC, font=("Segoe UI", 22, "bold"))
        self.cnew.pack(side="left", padx=10)
        self.cinfo = self.lab(mid, "", fg=MUTED)
        self.cinfo.pack(side="left")
        self.pb_c = ttk.Progressbar(js, maximum=100)
        self.pb_c.pack(fill="x", pady=2)
        self.tinfo = self.lab(js, "", fg=MUTED, anchor="w")
        self.tinfo.pack(fill="x")
        self.trep = self.lab(js, "", fg=MUTED, anchor="w", justify="left")
        self.trep.pack(fill="x")
        self.pb_t = ttk.Progressbar(js, maximum=100)
        self.pb_t.pack(fill="x", pady=2)
        self.p_collect = self.lab(js, "", fg=MUTED, anchor="w")
        self.p_collect.pack(fill="x")
        self.p_test = self.lab(js, "", fg=MUTED, anchor="w", justify="left", wraplength=1050)
        self.p_test.pack(fill="x")

        # terminal
        tb = tk.LabelFrame(d, text=" Live terminal ", bg=PANEL, fg=FG, padx=6, pady=6)
        tb.pack(fill="both", expand=True, pady=4)
        bar = tk.Frame(tb, bg=PANEL)
        bar.pack(fill="x")
        self.pause_log = tk.BooleanVar()
        tk.Checkbutton(bar, text="Freeze", variable=self.pause_log, bg=PANEL, fg=FG, selectcolor=BG,
                       activebackground=PANEL, activeforeground=FG).pack(side="left")
        self.btn(bar, "Clear", RED, lambda: self.term.delete("1.0", "end"), pady=1).pack(side="left", padx=8)
        wrap = tk.Frame(tb, bg=PANEL)
        wrap.pack(fill="both", expand=True)
        self.term = tk.Text(wrap, bg="#05070f", fg="#c9d1d9", font=("Consolas", 9), wrap="word", height=12, relief="flat",
                            insertbackground="#c9d1d9")
        sb = tk.Scrollbar(wrap, command=self.term.yview)
        self.term.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.term.pack(side="left", fill="both", expand=True)
        for lvl, col in LOGCOL.items():
            self.term.tag_config(lvl, foreground=col)

    def build_sources(self):
        tk, ttk = self.tk, self.ttk
        t = self.tab_src
        top = tk.Frame(t, bg=PANEL, padx=10, pady=8)
        top.pack(fill="x", pady=6)
        self.kind = ttk.Combobox(top, state="readonly", width=16, values=["Telegram channel", "GitHub repo/file"])
        self.kind.current(0)
        self.kind.pack(side="left")
        self.url = self.entry(top, 60)
        self.url.pack(side="left", padx=8, ipady=3)
        self.url.bind("<Return>", lambda e: self.add_source())
        self.btn(top, "Add", GREEN, self.add_source).pack(side="left")
        self.lab(top, "  @channel   or   https://github.com/user/repo", fg=MUTED).pack(side="left")
        self.src_tree = ttk.Treeview(t, columns=("id", "kind", "url", "state", "msgs", "links", "taken", "in_db"), show="headings", selectmode="extended")
        for c, w in (("id", 50), ("kind", 90), ("url", 420), ("state", 170), ("msgs", 70), ("links", 70), ("taken", 70), ("in_db", 120)):
            self.src_tree.heading(c, text=c.upper())
            self.src_tree.column(c, width=w, anchor="w")
        self.src_tree.pack(fill="both", expand=True)
        self.btn(t, "Delete selected", RED, self.del_source).pack(anchor="w", pady=6)

    def build_configs(self):
        tk, ttk = self.tk, self.ttk
        t = self.tab_cfg
        bar = tk.Frame(t, bg=BG)
        bar.pack(fill="x", pady=6)
        self.btn(bar, "Copy selected link", BLUE, self.copy_cfg).pack(side="left")
        self.btn(bar, "Refresh", GREEN, self.refresh_cfgs).pack(side="left", padx=6)
        self.btn(bar, "DELETE ALL configs", RED, self.wipe_all).pack(side="left", padx=6)
        self.lab(bar, "Top 100 by speed - double-click a row to copy its link", fg=MUTED, bg=BG).pack(side="left", padx=10)
        cols = ("id", "proto", "tier", "ping", "speed", "source")
        self.cfg_tree = ttk.Treeview(t, columns=cols, show="headings")
        for c, w in zip(cols, (60, 80, 90, 80, 110, 600)):
            self.cfg_tree.heading(c, text=c.upper() if c != "speed" else "SPEED (Mbit/s)")
            self.cfg_tree.column(c, width=w, anchor="w")
        self.cfg_tree.pack(fill="both", expand=True)
        self.cfg_tree.bind("<Double-1>", lambda e: self.copy_cfg())

    def build_users(self):
        tk, ttk = self.tk, self.ttk
        t = self.tab_usr
        g = tk.LabelFrame(t, text=" Grant subscription (Premium / Legend) ", bg=PANEL, fg=FG, padx=10, pady=8)
        g.pack(fill="x", pady=8)
        self.lab(g, "Telegram user ID:").pack(side="left")
        self.uid = self.entry(g, 16)
        self.uid.pack(side="left", padx=6)
        self.lab(g, "Days:").pack(side="left")
        self.days = self.entry(g, 6)
        self.days.pack(side="left", padx=6)
        self.lab(g, "Rank:").pack(side="left")
        self.rank_cb = ttk.Combobox(g, state="readonly", width=10, values=["premium", "legend"])
        self.rank_cb.current(0)
        self.rank_cb.pack(side="left", padx=6)
        self.btn(g, "Grant Selected", PURPLE, self.grant).pack(side="left", padx=4)
        self.btn(g, "Grant Premium 💎", BLUE, lambda: self.grant("premium")).pack(side="left", padx=4)
        self.btn(g, "Grant Legend 👑", GREEN, lambda: self.grant("legend")).pack(side="left", padx=4)

        pr = tk.LabelFrame(t, text=" Rank Prices & Card Number ", bg=PANEL, fg=FG, padx=10, pady=8)
        pr.pack(fill="x", pady=8)
        self.lab(pr, "Premium Price:").pack(side="left")
        self.e_pprice = self.entry(pr, 16)
        self.e_pprice.pack(side="left", padx=6)
        self.set_entry(self.e_pprice, self.ctl.get("prem_price"))
        self.lab(pr, "Legend Price:").pack(side="left")
        self.e_lprice = self.entry(pr, 16)
        self.e_lprice.pack(side="left", padx=6)
        self.set_entry(self.e_lprice, self.ctl.get("legend_price"))
        self.lab(pr, "Card Number:").pack(side="left")
        self.e_card = self.entry(pr, 22)
        self.e_card.pack(side="left", padx=6)
        self.set_entry(self.e_card, self.ctl.get("card_number"))
        self.btn(pr, "Save Prices", GREEN, self.save_prices).pack(side="left", padx=8)

        b = tk.LabelFrame(t, text=" Broadcast to all users ", bg=PANEL, fg=FG, padx=10, pady=8)
        b.pack(fill="both", expand=True, pady=8)
        self.bc = tk.Text(b, height=8, bg=BG, fg=FG, insertbackground=FG, relief="flat", wrap="word")
        self.bc.pack(fill="both", expand=True)
        self.btn(b, "Send to everyone", BLUE, self.broadcast).pack(anchor="w", pady=8)

    # ───── actions ─────
    def setkey(self, k, v, number=False):
        v = str(v).strip()
        if number:
            try:
                if float(v) <= 0:
                    raise ValueError
            except ValueError:
                self.toast("Enter a number greater than 0", BADC)
                return
        self.ctl.set(k, v)
        if k == "mode" and v == "manual" and self.ctl.job["busy"] and self.ctl.job["kind"] == "cycle":
            self.ctl.stop()                       # switching auto off also stops the running auto cycle
        self.toast("Saved")
        self.refresh_fast()

    def save_turl(self):
        u = self.turl.get().strip()
        if not u.startswith("http"):
            self.toast("URL must start with http", BADC)
            return
        self.ctl.set("target_url", u)
        self.setkey("target", "custom")

    def save_tiers(self):
        un, div = self.ctl.unit()
        vals = {}
        for k, e in self.tier_e.items():
            try:
                x = float(e.get().strip().replace(",", "."))
            except ValueError:
                self.toast(f"{k}: enter a number", BADC)
                return
            vals[k] = x if k == "prem_ping" else x * div
        try:
            mb = float(self.smb.get().strip().replace(",", "."))
            assert mb > 0
        except Exception:
            self.toast("Test download size: enter a number > 0", BADC)
            return
        for k, x in vals.items():
            self.ctl.set(k, round(x, 4))
        self.ctl.set("speed_mb", min(max(mb, 0.01), 100))
        self.toast("Saved")

    def set_unit(self):
        self.ctl.set("unit", "mbyte" if self.unit_cb.current() == 1 else "mbit")
        self.toast("Unit changed - ranges are shown in the new unit")

    def set_window(self, h):
        self.win.delete(0, "end")
        self.win.insert(0, str(h))
        self.setkey("window_h", h, number=True)

    def act(self, a):
        if a == "collect":
            try:
                w = float(self.win.get())
                if w > 0:
                    self.ctl.set("window_h", w)
            except ValueError:
                pass
        if self.ctl.start(a):
            busy = self.ctl.job["busy"]
            self.toast(("Stopping the current job and starting: " if busy else "Started: ") + a)
        else:
            self.toast("Engine is not running yet (still connecting)", WARNC)

    def import_pick(self, folder):
        from tkinter import filedialog
        if folder:
            p = filedialog.askdirectory(title="Telegram export folder")
            paths = [p] if p else []
        else:
            paths = list(filedialog.askopenfilenames(title="Telegram export (zip / json / html / npv)"))
        if not paths:
            return
        if self.ctl.start_import(paths, self.imp_test.get()):
            self.toast(f"Import started ({len(paths)} item(s))")
        else:
            self.toast("An import is already running", WARNC)

    def npv_folder_pick(self):
        from tkinter import filedialog
        p = filedialog.askdirectory(title="Folder with .npvt / .npvs files")
        if not p:
            return
        if self.ctl.start_npv_folder(p, False, self.imp_test.get()):
            self.toast("NPV conversion started")
        else:
            self.toast("An import / conversion is already running", WARNC)

    def start_auto(self):
        if self.ctl.start_auto():
            self.toast("Auto mode ON - cycle starts now")
        else:
            self.toast("Engine is not running yet (still connecting)", WARNC)
        self.refresh_fast()

    def stop(self):
        if self.ctl.stop():
            self.toast("STOP sent - cancelling the job and killing xray/curl...", WARNC)
        else:
            self.toast("Engine is not running yet", WARNC)

    def check_path(self):
        if self.ctl.bg(self.ctl.check):
            self.toast("Checking the test path...")

    def add_source(self):
        url = self.url.get().strip()
        kind = "channel" if self.kind.current() == 0 else "github"
        if kind == "channel":
            url = re.sub(r"^(https?://)?(t\.me/)?(s/)?@?", "", url).split("/")[0]
        if not url:
            return
        self.q("INSERT OR IGNORE INTO sources(kind,url) VALUES(?,?)", (kind, url))
        if kind == "channel" and self.ctl.get("mode") == "auto":
            src = self.q("SELECT * FROM sources WHERE url=?", (url,), one=True)
            if src:
                self.ctl.bg(self.ctl.poll_channel, src)
        self.url.delete(0, "end")
        self.toast("Source added")
        self.refresh_sources()

    def del_source(self):
        for iid in self.src_tree.selection():
            self.q("DELETE FROM sources WHERE id=?", (int(self.src_tree.item(iid)["values"][0]),))
        self.toast("Deleted")
        self.refresh_sources()

    def wipe_all(self):
        from tkinter import messagebox
        if messagebox.askyesno("Delete all configs", "Delete ALL configs (free, premium, dead, untested)?\nThis cannot be undone."):
            n = self.ctl.wipe()
            self.toast(f"{n} configs deleted")
            self.refresh_cfgs()

    def copy_cfg(self):
        sel = self.cfg_tree.selection()
        if not sel or sel[0] not in self.cfg_links:
            self.toast("Select a config first", WARNC)
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.cfg_links[sel[0]])
        self.toast("Link copied to the clipboard")

    def _send(self, uid, text):
        bot = self.bot_get()
        if bot is None or self.ctl.loop is None:
            return None
        return asyncio.run_coroutine_threadsafe(bot.send_message(uid, text), self.ctl.loop)

    def save_prices(self):
        self.ctl.set("prem_price", self.e_pprice.get().strip() or "50,000 تومان")
        self.ctl.set("legend_price", self.e_lprice.get().strip() or "90,000 تومان")
        self.ctl.set("card_number", self.e_card.get().strip())
        self.toast("Rank prices and card number saved")

    def save_tun_custom_tk(self):
        if hasattr(self.ctl, "set_tun_custom"):
            r = self.ctl.set_tun_custom(self.tun_custom_e.get().strip(), self.tun_fb_var.get(), True)
            self.toast(r.get("msg", "Saved"), OKC if r.get("ok") else BADC)
            self.refresh_fast()

    def grant(self, force_rank=None):
        try:
            uid, days = int(self.uid.get().strip()), int(self.days.get().strip())
        except ValueError:
            self.toast("User ID and days must be numbers", BADC)
            return
        rk = (force_rank or self.rank_cb.get() or "premium").strip().lower()
        col = "legend_until" if rk == "legend" else "premium_until"
        now = int(time.time())
        u = self.q(f"SELECT COALESCE({col},0) exp FROM users WHERE id=?", (uid,), one=True)
        if not u:
            self.toast("User not found", BADC)
            return
        base = max(u["exp"] or 0, now)
        self.q(f"UPDATE users SET {col}=? WHERE id=?", (base + days * 86400, uid))
        lbl = "👑 Legend / لجند" if rk == "legend" else "💎 Premium / پریمیوم"
        self._send(uid, f"{lbl} activated for {days} days! / اشتراک به مدت {days} روز فعال شد 🎉")
        self.toast(f"{rk.capitalize()} granted")

    def broadcast(self):
        text = html.escape(self.bc.get("1.0", "end").strip())
        if not text:
            return
        ids = [x["id"] for x in self.q("SELECT id FROM users")]
        bot = self.bot_get()
        if bot is None or self.ctl.loop is None:
            self.toast("Bot is not connected yet", WARNC)
            return

        async def run():
            for i in ids:
                try:
                    await bot.send_message(i, text)
                except Exception:
                    pass
                await asyncio.sleep(0.05)
        asyncio.run_coroutine_threadsafe(run(), self.ctl.loop)
        self.bc.delete("1.0", "end")
        self.toast(f"Sending to {len(ids)} users...")

    # ───── refresh ─────
    def refresh_sources(self):
        self.src_tree.delete(*self.src_tree.get_children())
        try:
            st = {x["name"]: x for x in self.ctl.src_stats()}
        except Exception:
            st = {}
        for r in self.q("SELECT id,kind,url FROM sources"):
            s = st.get(r["url"])
            if s:
                vals = (r["id"], r["kind"], r["url"], ("CONNECTED - " if s["ok"] else "NOT CONNECTED - ") + str(s["kind"]), s["msgs"], s["links"], s["new"], f'{s.get("total", 0)} ({s.get("alive", 0)} alive)')
            else:
                vals = (r["id"], r["kind"], r["url"], "-", "", "", "", "")
            self.src_tree.insert("", "end", values=vals)

    def refresh_cfgs(self):
        self.cfg_tree.delete(*self.cfg_tree.get_children())
        self.cfg_links = {}
        rows = self.q("SELECT id,proto,source,status,ping,speed,link FROM configs "
                      "WHERE status IN ('free','premium') ORDER BY speed DESC LIMIT 100")
        for r in rows:
            iid = self.cfg_tree.insert("", "end", values=(r["id"], r["proto"], r["status"], r["ping"], r["speed"], r["source"]))
            self.cfg_links[iid] = r["link"]

    def refresh_slow(self):
        try:
            c = {x["status"]: x["c"] for x in self.q("SELECT status, COUNT(*) c FROM configs GROUP BY status")}
            g_ok = self.q("SELECT COUNT(*) c FROM configs WHERE gemini_status='ok' AND status IN ('free','premium') AND COALESCE(gemini_fails,0)<2", one=True)["c"]
            users = self.q("SELECT COUNT(*) c FROM users", one=True)["c"]
            prem = self.q("SELECT COUNT(*) c FROM users WHERE premium_until>?", (time.time(),), one=True)["c"]
            last = self.q("SELECT MAX(last_test) t FROM configs", one=True)["t"]
            v = live_stats(self.q)
            nv = self.ctl.npv()
            n = v["net"]
            vals = {"users": users, "prem_users": prem, "free": c.get("free", 0), "premium": c.get("premium", 0), "gemini": g_ok or 0,
                    "new": c.get("new", 0), "dead": c.get("dead", 0),
                    "last": time.strftime("%H:%M:%S", time.localtime(last)) if last else "-",
                    "added_1h": v["added_1h"], "added_24h": v["added_24h"], "tg": v["tg_24h"], "gh": v["gh_24h"],
                    "npv": v["npv_24h"], "npv_f": nv["files"], "npv_ok": nv["ok"], "npv_x": nv["fail"], "npv_l": nv["links"], "tested": v["tested_15m"], "alive": v["alive_1h"], "deadh": v["dead_1h"],
                    "net": "DOWN" if n["down"] else "OK"}
            for k, val in vals.items():
                self.cards[k].config(text=str(val), fg=(BADC if (k == "net" and n["down"]) or k in ("dead", "deadh")
                                                         else OKC if k in ("alive", "free", "premium", "net") else FG))
            I = self.ctl.imp()
            if I["state"] == "running":
                self.imp_lbl.config(text=f"importing {I['done']}/{I['total']}  links {I['links']}  new {I['new']}  npv ok {I['npv_ok']}/{I['npv_files']}", fg=WARNC)
            elif I["state"] == "done":
                self.imp_lbl.config(text=f"import done: links {I['links']}, NEW {I['new']}, NPV ok {I['npv_ok']}/{I['npv_files']} {I['note']}", fg=OKC)
            self.cards["net"].config(text=f"{vals['net']}  ({n['count']}x, {fmt_dur(n['total'])})" if n["count"] else vals["net"])
        except Exception as e:
            logging.getLogger("bot").debug("panel refresh: %r", e)

    def refresh_fast(self):
        j, ctl = self.ctl.job, self.ctl
        auto = ctl.get("mode") == "auto"
        self.auto_var.set(auto)
        self.gem_auto_var.set(ctl.get("gemini_auto") != "0")
        self.npv_var.set(ctl.get("npv") == "1")
        self.block_var.set(ctl.get("block_vpn") == "1")
        self.pre_var.set(ctl.get("deliver_test") == "1")
        self.set_entry(self.deliv_cnt, ctl.get("deliver_test_cnt") or "3")
        self.via.current(1 if ctl.get("test_via") == "system" else 0)
        self.set_entry(self.win, ctl.get("window_h"))
        self.set_entry(self.pause, ctl.get("auto_every"))
        self.set_entry(self.tun_ev, ctl.get("tun_check_every") or "30")
        self.tun_src_cb.current(1 if ctl.get("tun_src_mode") == "custom" else 0)
        self.tun_fb_var.set(ctl.get("tun_custom_fallback") != "0")
        self.set_entry(self.tun_custom_e, ctl.get("tun_custom_link") or "")
        self.set_entry(self.gem_top_e, ctl.get("gemini_test_top_n") or "50")
        self.set_entry(self.gem_min_e, ctl.get("gemini_min_show") or "1")
        self.gem_dt_var.set(ctl.get("gemini_deliver_test") != "0")
        self.set_entry(self.gem_dr_e, ctl.get("gemini_deliver_rounds") or "2")
        self.set_entry(self.gem_r_e, ctl.get("gemini_rounds") or "3")
        self.set_entry(self.gem_cc_e, ctl.get("gemini_ok_cc") or "")
        if self.root.focus_get() is not self.tgt:
            self.tgt.set(ctl.get("target"))
        self.set_entry(self.turl, ctl.get("target_url"))
        self.set_entry(self.surl, ctl.get("speed_url"))
        un, div = ctl.unit()
        for k, e in self.tier_e.items():
            raw = ctl.get(k)
            try:
                shown = raw if k == "prem_ping" else (f"{float(raw) / div:.3f}".rstrip("0").rstrip(".") or "0")
            except ValueError:
                shown = raw
            self.set_entry(e, shown)
        self.tier_l["free_min"].config(text=f"Free from ({un}):")
        self.tier_l["prem_min"].config(text=f"Premium from ({un}):")
        self.unit_cb.current(1 if ctl.get("unit") == "mbyte" else 0)
        self.set_entry(self.smb, ctl.get("speed_mb"))
        if self.root.focus_get() is not self.iface:
            self.iface.set(ctl.get("iface"))

        ph = PHASE.get(j["phase"], j["phase"])
        if j["phase"] == "wait":
            ph += f" ({max(0, int(j['wait_until'] - time.time()))}s)"
        if not self.ready["ok"]:
            ph = "Connecting to Telegram through your VPN..."
        col = {"collect": GREEN, "test": BLUE, "blocked": RED, "wait": WARNC}.get(j["phase"], BG)
        self.phase.config(text=ph, bg=col)
        self.jobmsg.config(text=(f"job: {j['kind']}  " if j["busy"] else "") + (j["msg"] or ""))
        self.cnew.config(text=str(j["c_new"]))
        self.cinfo.config(text=f"links seen: {j['c_seen']}   sources: {j['c_done']}/{j['c_total']}"
                               + (f"   now: {j['c_cur']}" if j["c_cur"] else ""))
        self.pb_c["value"] = (j["c_done"] * 100 / j["c_total"]) if j["c_total"] else 0
        self.tinfo.config(text=f"Test: {j['t_done']}/{j['t_total']}    alive {j['t_alive']}    dead {j['t_dead']}")
        self.pb_t["value"] = min(100, j["t_done"] * 100 / j["t_total"]) if j["t_total"] else 0
        try:
            self.trep.config(text=ctl.last_test())
        except Exception:
            pass

        cs = ctl.cs
        if cs.get("sess") is not None and not cs.get("bad"):
            ctext, ccol = f"Collect (t.me / GitHub) goes through your computer's VPN:  {cs.get('name')}", OKC
        else:
            ctext, ccol = "Collect: no working VPN path yet - turn your VPN on (set PROXY=socks5://127.0.0.1:PORT in .env if it is not found)", BADC
        if hasattr(ctl, "tg_user"):
            ctext += f"\nYour Telegram account (reads groups): {ctl.tg_user()}"
        self.p_collect.config(text=ctext, fg=ccol)
        n = ctl.net
        bp = ctl.bot_proxy() if hasattr(ctl, "bot_proxy") else ""
        tele = f"Telegram bot connection: {bp or 'direct'}"
        if ctl.get("test_via") == "system":
            self.p_test.config(text=f"{tele}\nBenchmark: system route (follows whatever this PC does, VPN included)", fg=MUTED)
        elif n["ok"] is True:
            self.p_test.config(text=f"{tele}\nBenchmark goes DIRECT (no VPN) - test IP {n['ip']} | VPN IP {n['vpn_ip'] or '-'} | card: {n['iface'] or 'default'}", fg=OKC)
        elif n["ok"] is False:
            self.p_test.config(text=f"{tele}\nBenchmark path goes through the VPN or has no internet (test IP {n['ip'] or '-'} | VPN IP {n['vpn_ip'] or '-'}). "
                                    "Turn off Tun in v2rayN, or pick the real network card above and press 'Check test path'.", fg=BADC)
        else:
            self.p_test.config(text=f"{tele}\nBenchmark path not checked yet", fg=MUTED)

    def pump_logs(self):
        if self.pause_log.get():
            return
        new = [x for x in list(LOGS) if x["id"] > self.last_log]
        if not new:
            return
        at_bottom = self.term.yview()[1] > 0.97
        for l in new[-300:]:
            self.term.insert("end", f"{l['t']}  {l['lvl']:<7}  {l['msg']}\n", l["lvl"])
            self.last_log = l["id"]
        self.last_log = new[-1]["id"]
        lines = int(self.term.index("end-1c").split(".")[0])
        if lines > 1500:
            self.term.delete("1.0", f"{lines - 1200}.0")
        if at_bottom:
            self.term.see("end")

    def tick(self):
        try:
            self.refresh_fast()
            self.pump_logs()
            if self.ticks % 8 == 0:
                self.refresh_slow()
                try:
                    names = self.ctl.ifaces(True)
                    self.iface["values"] = [""] + list(names)
                except Exception:
                    pass
            self.ticks += 1
        except Exception as e:
            logging.getLogger("bot").debug("panel tick: %r", e)
        self.root.after(700, self.tick)