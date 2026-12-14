# -*- coding: utf-8 -*-
"""Modern control window: the web UI (HTML/CSS/JS below) rendered inside a NATIVE window by pywebview.
No browser, no local web server. If pywebview / WebView2 is missing, panel.py falls back to the Tk window."""
import asyncio, html, re, time

import panel as _p


class Api:
    """Methods of this class are callable from the page as window.pywebview.api.<name>().
    Everything private starts with '_' so pywebview does not try to introspect aiohttp sessions etc."""

    def __init__(self, q, ctl, bot_get, ready):
        self._q, self._ctl, self._bot_get, self._ready = q, ctl, bot_get, ready
        self._cache = {"t": 0, "v": None}

    # ---------- state (polled by the page ~every second) ----------
    def _stats(self):
        now = time.time()
        if self._cache["v"] is not None and now - self._cache["t"] < 4:
            return self._cache["v"]
        q = self._q
        c = {x["status"]: x["c"] for x in q("SELECT status, COUNT(*) c FROM configs GROUP BY status")}
        g_ok = q("SELECT COUNT(*) c FROM configs WHERE gemini_status='ok' AND status IN ('free','premium') AND COALESCE(gemini_fails,0)<2", one=True)["c"]
        g_dead = q("SELECT COUNT(*) c FROM configs WHERE gemini_status='dead' OR COALESCE(gemini_fails,0)>=2", one=True)["c"]
        last = q("SELECT MAX(last_test) t FROM configs", one=True)["t"]
        v = _p.live_stats(q)
        base = int(now) // 3600
        hourly = [0] * 24
        for r in q("SELECT added/3600 h, COUNT(*) c FROM configs WHERE added>? GROUP BY h", (int(now) - 86400,)):
            i = 23 - (base - r["h"])
            if 0 <= i < 24:
                hourly[i] = r["c"]
        out = {"npv": self._ctl.npv(),
               "npv_recent": self._ctl.npv_recent(12),
               "users": q("SELECT COUNT(*) c FROM users", one=True)["c"],
               "prem_users": q("SELECT COUNT(*) c FROM users WHERE premium_until>? AND COALESCE(legend_until,0)<=?", (now, now), one=True)["c"],
               "legend_users": q("SELECT COUNT(*) c FROM users WHERE COALESCE(legend_until,0)>?", (now,), one=True)["c"],
               "free": c.get("free", 0), "premium": c.get("premium", 0), "gemini": g_ok or 0, "gemini_dead": g_dead or 0, "new": c.get("new", 0), "dead": c.get("dead", 0),
               "last": time.strftime("%H:%M:%S", time.localtime(last)) if last else "-",
               "hourly": hourly, "net": v["net"], **{k: v[k] for k in (
                   "added_1h", "added_24h", "tg_24h", "gh_24h", "npv_24h", "tested_15m", "alive_1h", "dead_1h")}}
        self._cache.update(t=now, v=out)
        return out

    def state(self, last_id=0):
        ctl, j = self._ctl, self._ctl.job
        try:
            last_id = int(last_id)
        except (TypeError, ValueError):
            last_id = 0
        cs, n = ctl.cs, ctl.net
        via = ctl.get("test_via")
        bp = ctl.bot_proxy() if hasattr(ctl, "bot_proxy") else ""
        if via == "system":
            ttxt, tok = "مسیر سیستم (هر چه این کامپیوتر دارد، VPN هم شامل می‌شود)", None
        elif n["ok"] is True:
            ttxt, tok = f"مستقیم و بدون VPN — IP تست {n['ip']} | IP وی‌پی‌ان {n['vpn_ip'] or '-'} | کارت: {n['iface'] or 'پیش‌فرض'}", True
        elif n["ok"] is False:
            ttxt, tok = ("مسیر تست از VPN می‌گذرد یا اینترنت ندارد — Tun را در v2rayN خاموش کن یا کارت شبکه را انتخاب کن "
                         f"(IP تست {n['ip'] or '-'})"), False
        else:
            ttxt, tok = "هنوز بررسی نشده", None
        try:
            ifs = list(ctl.ifaces(True))
        except Exception:
            ifs = []
        return {
            "ready": bool(self._ready["ok"]),
            "job": {k: j[k] for k in ("busy", "kind", "phase", "msg", "c_new", "c_seen", "c_done", "c_total", "c_cur",
                                     "t_done", "t_total", "t_alive", "t_dead")} | {"wait_left": max(0, j["wait_until"] - time.time())},
            "settings": {k: ctl.get(k) for k in ctl.keys},
            "imp": ctl.imp(), "npv_recent": self._stats().get("npv_recent", []),
            "stats": self._stats(), "last_test": ctl.last_test(),
            "report": ctl.report(), "unit": list(ctl.unit()), "targets": ctl.targets(), "srcs": list(ctl.src_stats()),
            "ifaces": ifs, "tun": (ctl.tun() if hasattr(ctl, "tun") else {}),
            "traffic": (ctl.traffic_map() if hasattr(ctl, "traffic_map") else []),
            "paths": {"collect_ok": cs.get("sess") is not None and not cs.get("bad"), "collect": cs.get("name") or "",
                      "bot": bp, "test_text": ttxt, "test_ok": tok,
                      "user": ctl.tg_user() if hasattr(ctl, "tg_user") else "off"},
            "logs": [x for x in list(_p.LOGS) if x["id"] > last_id][-400:],
        }

    # ---------- actions ----------
    def action(self, kind):
        busy = self._ctl.job["busy"]
        if self._ctl.start(kind):
            return {"ok": True, "msg": ("کار قبلی متوقف شد و شروع شد" if busy else "شروع شد")}
        return {"ok": False, "msg": "موتور هنوز آماده نیست (در حال اتصال به تلگرام)"}

    def tun_next(self):
        if self._ctl.tun_next():
            return {"ok": True, "msg": "در حال رفتن به کانفیگ بعدی برای اتصال تلگرام…"}
        return {"ok": False, "msg": "موتور هنوز آماده نیست"}

    def tun_check_now(self):
        if hasattr(self._ctl, "tun_check_now") and self._ctl.tun_check_now():
            return {"ok": True, "msg": "درخواست تست فوری کانفیگ تونل ارسال شد"}
        return {"ok": False, "msg": "موتور هنوز آماده نیست"}

    def tun_link(self):
        try:
            link = self._ctl.tun_link()
        except Exception:
            link = ""
        if not link:
            return {"ok": False, "msg": "هنوز کانفیگی برای اتصال تلگرام انتخاب نشده"}
        return {"ok": True, "link": link, "msg": "کانفیگ فعلی کپی شد"}

    def set_tun_custom(self, link, fallback=True):
        if hasattr(self._ctl, "set_tun_custom"):
            return self._ctl.set_tun_custom(str(link or ""), bool(fallback), True)
        return {"ok": False, "msg": "موتور هنوز آماده نیست"}

    def start_auto(self):
        if self._ctl.start_auto():
            return {"ok": True, "msg": "حالت خودکار روشن شد و چرخه همین الان شروع می‌شود"}
        return {"ok": False, "msg": "موتور هنوز آماده نیست (در حال اتصال به تلگرام)"}

    def stop(self):
        if self._ctl.stop():
            return {"ok": True, "msg": "توقف ارسال شد — کار لغو و xray/curl کشته می‌شود"}
        return {"ok": False, "msg": "موتور هنوز آماده نیست"}

    def set(self, key, value):
        if key not in self._ctl.keys:
            return {"ok": False, "msg": "کلید نامعتبر"}
        self._ctl.set(key, str(value).strip())
        if key == "mode" and value == "manual" and self._ctl.job["busy"] and self._ctl.job["kind"] == "cycle":
            self._ctl.stop()          # turning auto off also stops the running auto cycle
        return {"ok": True, "msg": "ذخیره شد"}

    # ---------- import a Telegram chat export ----------
    def _dialog(self, folder):
        import webview
        w = webview.windows[0]
        FD = getattr(webview, "FileDialog", None)
        if FD is not None:
            kind = FD.FOLDER if folder else FD.OPEN
        else:
            kind = webview.FOLDER_DIALOG if folder else webview.OPEN_DIALOG
        r = w.create_file_dialog(kind, allow_multiple=not folder)
        if isinstance(r, str):
            return [r]
        return list(r) if r else []

    def import_pick(self, folder, test=True):
        try:
            paths = self._dialog(bool(folder))
        except Exception as e:
            return {"ok": False, "msg": f"پنجرهٔ انتخاب فایل باز نشد: {e}"}
        if not paths:
            return {"ok": False, "msg": "چیزی انتخاب نشد"}
        return self.import_paths("\n".join(paths), test)

    def import_paths(self, text, test=True):
        paths = [x.strip().strip('"').strip("'") for x in str(text).splitlines() if x.strip()]
        if not paths:
            return {"ok": False, "msg": "مسیری وارد نشده"}
        if self._ctl.start_import(paths, bool(test)):
            return {"ok": True, "msg": f"ایمپورت شروع شد ({len(paths)} مورد)"}
        return {"ok": False, "msg": "یک ایمپورت دیگر در حال اجراست"}

    # ---------- convert every NPV file of a folder ----------
    def pick_folder(self):
        try:
            paths = self._dialog(True)
        except Exception as e:
            return {"ok": False, "msg": f"پنجرهٔ انتخاب پوشه باز نشد: {e}"}
        if not paths:
            return {"ok": False, "msg": "پوشه‌ای انتخاب نشد"}
        return {"ok": True, "path": str(paths[0]), "msg": "پوشه انتخاب شد — حالا «تبدیل همهٔ NPVها» را بزن"}

    def npv_folder_pick(self, force=False, test=True):
        try:
            paths = self._dialog(True)
        except Exception as e:
            return {"ok": False, "msg": f"پنجرهٔ انتخاب پوشه باز نشد: {e}"}
        if not paths:
            return {"ok": False, "msg": "پوشه‌ای انتخاب نشد"}
        return self.npv_folder(paths[0], force, test)

    def npv_folder(self, path, force=False, test=True):
        path = str(path).strip().strip('"').strip("'")
        if not path:
            return {"ok": False, "msg": "مسیر پوشه را وارد کن"}
        if self._ctl.start_npv_folder(path, bool(force), bool(test)):
            return {"ok": True, "msg": "تبدیل فایل‌های NPV شروع شد"}
        return {"ok": False, "msg": "یک ایمپورت/تبدیل دیگر در حال اجراست"}

    def check_path(self):
        ok = self._ctl.bg(self._ctl.check)
        return {"ok": ok, "msg": "در حال بررسی مسیر تست…" if ok else "موتور هنوز آماده نیست"}

    # ---------- sources / configs / users ----------
    def sources(self):
        try:
            st = {x["name"]: x for x in self._ctl.src_stats()}
        except Exception:
            st = {}
        out = []
        for r in self._q("SELECT id, kind, url, COALESCE(enabled,1) enabled, COALESCE(links_cnt,0) links_cnt, COALESCE(new_cnt,0) new_cnt, COALESCE(dup_cnt,0) dup_cnt FROM sources ORDER BY id DESC"):
            d = dict(r)
            key = ("gh:" if d["kind"] == "github" else "tg:") + str(d["url"])
            db_st = self._q("SELECT COUNT(*) c, COALESCE(SUM(status IN ('free','premium')),0) a FROM configs WHERE source=? OR id IN (SELECT cid FROM seen WHERE src=?)", (key, key), one=True)
            d["total_db"] = db_st["c"] or 0
            d["alive_db"] = db_st["a"] or 0
            live = st.get(d["url"])
            if live:
                d["links_cnt"] = live.get("links", d["links_cnt"])
                d["new_cnt"] = live.get("new", d["new_cnt"])
                d["dup_cnt"] = live.get("dup", max(0, d["links_cnt"] - d["new_cnt"]))
                d["stat"] = live
            else:
                sl = self._q("SELECT ok, msgs, links, new, kind FROM scan_log WHERE src=? ORDER BY id DESC LIMIT 1", (d["url"],), one=True)
                if sl:
                    lnk = sl["links"] or 0
                    nw = sl["new"] or 0
                    dp = max(0, lnk - nw)
                    if d["links_cnt"] == 0 and lnk > 0:
                        d["links_cnt"], d["new_cnt"], d["dup_cnt"] = lnk, nw, dp
                    d["stat"] = {"ok": bool(sl["ok"]), "msgs": sl["msgs"] or 0, "links": lnk, "new": nw, "dup": dp, "kind": sl["kind"] or d["kind"]}
                else:
                    d["stat"] = None
            out.append(d)
        return out

    def _start_add_test(self, r):
        """Test right after adding: 'new' mode tests ONLY the configs of this paste; 'alive' mode tests the last-healthy ones."""
        if self._ctl.get("add_test_mode") == "alive":
            return self._ctl.start("test_lastok")
        self._ctl.set_test_ids(r.get("ids") or [])
        return self._ctl.start("test_ids")

    def toggle_source(self, sid, enabled):
        self._ctl.toggle_source(int(sid), bool(enabled))
        return {"ok": True, "msg": "وضعیت منبع ذخیره شد"}

    def toggle_all_sources(self, enabled, kind=""):
        self._ctl.toggle_all_sources(bool(enabled), kind if kind else None)
        return {"ok": True, "msg": "وضعیت منابع بروزرسانی شد"}

    def pastes(self):
        return self._ctl.list_pastes()

    def toggle_paste(self, pid, enabled):
        self._ctl.toggle_paste(int(pid), bool(enabled))
        return {"ok": True, "msg": "وضعیت کپی‌پیست ذخیره شد"}

    def toggle_all_pastes(self, enabled):
        self._ctl.toggle_all_pastes(bool(enabled))
        return {"ok": True, "msg": "وضعیت همهٔ کپی‌پیست‌ها بروزرسانی شد"}

    def del_paste(self, pid):
        self._ctl.del_paste(int(pid))
        return {"ok": True, "msg": "کپی‌پیست حذف شد"}

    def reingest_paste(self, pid, test=False):
        r = self._ctl.reingest_paste(int(pid))
        if not r.get("ok"):
            return {"ok": False, "msg": "لینکی پیدا نشد"}
        msg = f"استخراج مجدد: {r['new']} جدید · {r['revived']} احیا شده · {r['dup']} تکراری"
        if test and (r["new"] or r["revived"]):
            self._start_add_test(r)
            msg += " — تست شروع شد"
        return {"ok": True, "msg": msg}

    def set_test_speed_preset(self, preset):
        presets = {
            "slow":   ("4",  "1", "6",   "1.0"),
            "normal": ("12", "2", "4",   "0.2"),
            "fast":   ("24", "4", "3",   "0"),
            "turbo":  ("40", "8", "2.5", "0"),
        }
        if preset not in presets:
            return {"ok": False, "msg": "حالت نامعتبر"}
        xp, sp, pt, td = presets[preset]
        self._ctl.set("test_speed_preset", preset)
        self._ctl.set("xray_par", xp)
        self._ctl.set("speed_par", sp)
        self._ctl.set("ping_timeout", pt)
        self._ctl.set("test_delay", td)
        names = {"slow": "🐢 کند (سبک)", "normal": "🚶 معمولی", "fast": "🏃 سریع", "turbo": "⚡ خیلی سریع"}
        return {"ok": True, "msg": f"سرعت تست روی «{names[preset]}» تنظیم شد"}

    def premium_users(self):
        import math
        now = int(time.time())
        rows = self._q(
            "SELECT id, name, lang, COALESCE(premium_until,0) premium_until, COALESCE(legend_until,0) legend_until, joined, bonus "
            "FROM users WHERE COALESCE(premium_until,0) > ? OR COALESCE(legend_until,0) > ? "
            "ORDER BY CASE WHEN COALESCE(legend_until,0) > ? THEN COALESCE(legend_until,0) ELSE COALESCE(premium_until,0) END DESC",
            (now, now, now)
        )
        out = []
        for r in rows:
            is_leg = (r["legend_until"] or 0) > now
            exp_ts = r["legend_until"] if is_leg else r["premium_until"]
            rem = max(0, exp_ts - now)
            days = max(1, int(math.ceil(rem / 86400.0)))
            try:
                exp_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(exp_ts))
            except Exception:
                exp_str = "نامحدود"
            out.append({
                "id": r["id"],
                "name": r["name"] or "بدون نام",
                "lang": r["lang"] or "fa",
                "rank": "legend" if is_leg else "premium",
                "rank_fa": "👑 لجند" if is_leg else "💎 پریمیوم",
                "days": days,
                "exp": exp_str,
                "bonus": r["bonus"] or 0,
            })
        return out

    def free_users(self, search=""):
        now = int(time.time())
        s = str(search or "").strip()
        args, cond = [now, now], ""
        if s:
            cond = " AND (CAST(id AS TEXT) LIKE ? OR COALESCE(name,'') LIKE ?)"
            args += [f"%{s}%", f"%{s}%"]
        base_w = " WHERE COALESCE(premium_until,0) <= ? AND COALESCE(legend_until,0) <= ?"
        total = self._q("SELECT COUNT(*) c FROM users" + base_w + cond, tuple(args), one=True)["c"]
        rows = self._q("SELECT id, name, lang, joined, bonus FROM users" + base_w + cond +
                       " ORDER BY joined DESC LIMIT 300", tuple(args))
        out = []
        for r in rows:
            try:
                j = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["joined"])) if r["joined"] else "-"
            except Exception:
                j = "-"
            out.append({"id": r["id"], "name": r["name"] or "بدون نام", "lang": r["lang"] or "fa", "joined": j, "bonus": r["bonus"] or 0})
        return {"total": total, "rows": out}

    def revoke_premium(self, uid):
        self._q("UPDATE users SET premium_until=0, legend_until=0 WHERE id=?", (int(uid),))
        self._cache["v"] = None
        return {"ok": True, "msg": f"اشتراک کاربر {uid} لغو شد"}

    def add_sources(self, text):
        r = self._ctl.add_sources(str(text))
        if not (r["added"] or r["dup"] or r["bad"]):
            return {"ok": False, "msg": "چیزی وارد نشده"}
        parts = []
        if r["added"]:
            parts.append(f"{len(r['added'])} منبع اضافه شد")
        if r["dup"]:
            parts.append(f"{len(r['dup'])} تکراری رد شد")
        if r["bad"]:
            parts.append(f"{len(r['bad'])} نامعتبر")
        return {"ok": bool(r["added"]), "msg": " · ".join(parts), "detail": r}

    def add_configs(self, text, test=False, title=""):
        r = self._ctl.add_manual(str(text), str(title or "").strip())
        if not r["found"]:
            return {"ok": False, "msg": "هیچ لینک کانفیگی پیدا نشد"}
        self._cache["v"] = None                      # refresh the counters right away
        parts = [f"{r['new']} جدید"]
        if r["revived"]:
            parts.append(f"{r['revived']} مردهٔ قبلی دوباره وارد شد")
        if r["dup"]:
            parts.append(f"{r['dup']} تکراری")
        if r["bad"]:
            parts.append(f"{r['bad']} نامعتبر")
        msg = "از " + str(r["found"]) + " لینک: " + " · ".join(parts)
        if test and (r["new"] or r["revived"]):
            msg += " — تست شروع شد" if self._start_add_test(r) else " — موتور آماده نیست"
        return {"ok": True, "msg": msg, "detail": r}

    def wipe(self):
        n = self._ctl.wipe()
        self._cache["v"] = None
        return {"ok": True, "msg": f"{n} کانفیگ حذف شد"}

    def del_source(self, sid):
        self._q("DELETE FROM sources WHERE id=?", (int(sid),))
        return {"ok": True, "msg": "حذف شد"}

    def reset_gemini(self):
        if hasattr(self._ctl, "reset_gemini"):
            n = self._ctl.reset_gemini()
            self._cache["v"] = None
            return {"ok": True, "msg": f"وضعیت جمنای برای {n} کانفیگ ریست شد"}
        return {"ok": False, "msg": "در دسترس نیست"}

    def configs(self, only_gemini=False):
        try:
            last_b = int(self._ctl.get("last_batch_id") or 0)
        except ValueError:
            last_b = 0
        g_cond = " AND gemini_status='ok' AND COALESCE(gemini_fails,0)<2 " if only_gemini else ""
        rows = self._q(
            "SELECT id,proto,source,status,ping,speed,COALESCE(fails,0) fails,COALESCE(last_batch,0) lb,"
            "COALESCE(gemini_status,'none') gs,COALESCE(gemini_fails,0) gf,gemini_ping,link "
            "FROM configs WHERE status IN ('free','premium')" + g_cond +
            "ORDER BY (COALESCE(fails,0)>0) ASC, COALESCE(last_batch,0) DESC, COALESCE(ping,99999) ASC, COALESCE(speed,0) DESC LIMIT 100"
        )
        out = []
        for r in rows:
            d = dict(r)
            d["is_latest_bench"] = bool(last_b > 0 and d["lb"] == last_b and d["fails"] == 0)
            d["is_gemini"] = bool(d["gs"] == "ok" and d["gf"] < 2)
            out.append(d)
        return out

    def grant(self, uid, days, rank="premium"):
        try:
            uid, days = int(str(uid).strip()), int(str(days).strip())
        except ValueError:
            return {"ok": False, "msg": "آیدی و تعداد روز باید عدد باشند"}
        rank = "legend" if str(rank).strip().lower() == "legend" else "premium"
        col = "legend_until" if rank == "legend" else "premium_until"
        now = int(time.time())
        u = self._q(f"SELECT COALESCE({col},0) cur_exp FROM users WHERE id=?", (uid,), one=True)
        if not u:
            p_exp = (now + days * 86400) if rank == "premium" else 0
            l_exp = (now + days * 86400) if rank == "legend" else 0
            self._q("INSERT INTO users(id,name,lang,premium_until,legend_until,joined) VALUES(?,?,?,?,?,?)",
                    (uid, str(uid), "fa", p_exp, l_exp, now))
        else:
            self._q(f"UPDATE users SET {col}=? WHERE id=?", (max(u["cur_exp"] or 0, now) + days * 86400, uid))
        self._cache["v"] = None
        bot, loop = self._bot_get(), self._ctl.loop
        r_fa = "👑 لجند (Legend)" if rank == "legend" else "💎 پریمیوم (Premium)"
        r_en = "👑 Legend" if rank == "legend" else "💎 Premium"
        if bot is not None and loop is not None:
            asyncio.run_coroutine_threadsafe(
                bot.send_message(uid, f"{r_en} activated for {days} days! / اشتراک {r_fa} به مدت {days} روز فعال شد 🎉"),
                loop
            )
        return {"ok": True, "msg": f"اشتراک {r_fa} ({days} روز) فعال شد"}

    def grant_all(self, days, notify=True, rank="premium"):
        try:
            days = int(str(days).strip())
        except ValueError:
            return {"ok": False, "msg": "تعداد روز باید عدد باشد"}
        if days < 1 or days > 3650:
            return {"ok": False, "msg": "تعداد روز باید بین ۱ تا ۳۶۵۰ باشد"}
        rank = "legend" if str(rank).strip().lower() == "legend" else "premium"
        col = "legend_until" if rank == "legend" else "premium_until"
        ids = [x["id"] for x in self._q("SELECT id FROM users")]
        if not ids:
            return {"ok": False, "msg": "هنوز هیچ کاربری ندارید"}
        self._q(f"UPDATE users SET {col} = MAX(COALESCE({col},0), ?) + ? WHERE 1=1",
                (int(time.time()), days * 86400))
        self._cache["v"] = None
        bot, loop = self._bot_get(), self._ctl.loop
        sent = False
        r_fa = "👑 لجند (Legend)" if rank == "legend" else "💎 پریمیوم (Premium)"
        r_en = "👑 Legend" if rank == "legend" else "💎 Premium"
        if notify and bot is not None and loop is not None:
            msg = f"🎁 {r_en} activated for {days} days for everyone! / اشتراک {r_fa} به مدت {days} روز برای همه فعال شد 🎉"

            async def run():
                for i in ids:
                    try:
                        await bot.send_message(i, msg)
                    except Exception:
                        pass
                    await asyncio.sleep(0.05)
            asyncio.run_coroutine_threadsafe(run(), loop)
            sent = True
        return {"ok": True, "msg": f"اشتراک {r_fa} ({days} روزه) به {len(ids)} کاربر داده شد" + (" · در حال ارسال پیام…" if sent else "")}

    def broadcast(self, text):
        text = html.escape(str(text).strip())
        bot, loop = self._bot_get(), self._ctl.loop
        if not text:
            return {"ok": False, "msg": "متن خالی است"}
        if bot is None or loop is None:
            return {"ok": False, "msg": "بات هنوز به تلگرام وصل نیست"}
        ids = [x["id"] for x in self._q("SELECT id FROM users")]

        async def run():
            for i in ids:
                try:
                    await bot.send_message(i, text)
                except Exception:
                    pass
                await asyncio.sleep(0.05)
        asyncio.run_coroutine_threadsafe(run(), loop)
        return {"ok": True, "msg": f"در حال ارسال به {len(ids)} کاربر…"}


def run_web(q, ctl, bot_get, ready):
    """True = the window was shown and closed normally. False = unavailable -> caller falls back to Tk."""
    try:
        import webview
    except ImportError:
        print("PANEL: pywebview is not installed (pip install pywebview) -> using the simple window instead.")
        return False
    try:
        webview.create_window("پنل PulseLink", html=HTML, js_api=Api(q, ctl, bot_get, ready), width=1300, height=880,
                              min_size=(980, 640), background_color="#080b16")
        webview.start()
        return True
    except Exception as e:
        print("PANEL: modern window failed (%r) -> using the simple window instead." % (e,))
        return False


HTML = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>پنل PulseLink</title>
<style>
:root{
  --bg:#080b16; --bg2:#0d1226; --card:rgba(255,255,255,.045); --card2:rgba(255,255,255,.075);
  --line:rgba(255,255,255,.08); --text:#e9ecfb; --muted:#8e97bd; --faint:#5d6690;
  --a1:#7c8cff; --a2:#22d3ee; --ok:#34d399; --warn:#fbbf24; --bad:#fb7185; --vio:#a78bfa;
  --r:18px; --font:"Vazirmatn","Segoe UI Variable","Segoe UI",Tahoma,system-ui,sans-serif;
}
*{box-sizing:border-box;margin:0}
html,body{height:100%}
body{font-family:var(--font);color:var(--text);font-size:14px;line-height:1.5;overflow:hidden;
  background:radial-gradient(900px 500px at 85% -10%,rgba(124,140,255,.20),transparent 60%),
             radial-gradient(700px 480px at -5% 105%,rgba(34,211,238,.12),transparent 60%),var(--bg);}
button,input,select,textarea{font:inherit;color:inherit}
::-webkit-scrollbar{width:10px;height:10px}::-webkit-scrollbar-thumb{background:rgba(255,255,255,.12);border-radius:8px;border:2px solid transparent;background-clip:padding-box}
.app{display:flex;flex-direction:column;height:100vh}
/* top bar */
.top{display:flex;align-items:center;gap:14px;padding:14px 22px;border-bottom:1px solid var(--line);backdrop-filter:blur(8px)}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:17px;letter-spacing:.2px}
.logo{width:34px;height:34px;border-radius:11px;background:linear-gradient(135deg,var(--a1),var(--a2));display:grid;place-items:center;box-shadow:0 6px 22px rgba(124,140,255,.45)}
.logo svg{width:18px;height:18px}
.pill{display:inline-flex;align-items:center;gap:8px;padding:6px 13px;border-radius:999px;background:var(--card);border:1px solid var(--line);font-size:12.5px;color:var(--muted);white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--faint);flex:none}
.dot.ok{background:var(--ok);box-shadow:0 0 0 0 rgba(52,211,153,.6)}.dot.bad{background:var(--bad)}.dot.warn{background:var(--warn)}.dot.run{background:var(--a2);animation:pulse 1.4s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(34,211,238,.6)}70%{box-shadow:0 0 0 9px rgba(34,211,238,0)}100%{box-shadow:0 0 0 0 rgba(34,211,238,0)}}
.sp{flex:1}
.stop{background:linear-gradient(135deg,#ef4444,#f43f5e);border:0;color:#fff;font-weight:800;padding:10px 26px;border-radius:13px;cursor:pointer;box-shadow:0 8px 26px rgba(244,63,94,.35);display:flex;align-items:center;gap:8px;transition:.15s}
.stop:hover{transform:translateY(-1px);box-shadow:0 10px 30px rgba(244,63,94,.5)}.stop:active{transform:none}
.stop svg{width:14px;height:14px}
/* tabs */
.tabs{display:flex;gap:4px;padding:12px 22px 0}
.tab{background:none;border:0;color:var(--muted);padding:9px 16px;border-radius:12px 12px 0 0;cursor:pointer;font-weight:600;position:relative}
.tab:hover{color:var(--text)}
.tab.on{color:var(--text)}
.tab.on::after{content:"";position:absolute;inset:auto 14px 0 14px;height:3px;border-radius:3px;background:linear-gradient(90deg,var(--a1),var(--a2))}
.main{flex:1;overflow:auto;padding:18px 22px 26px}
.page{display:none;animation:fade .25s}.page.on{display:block}
@keyframes fade{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
/* cards */
.grid{display:grid;gap:16px}
.g2{grid-template-columns:1.35fr 1fr}
.g3{grid-template-columns:repeat(3,1fr)}
@media(max-width:1050px){.g2,.g3{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:18px 20px}
.card h3{font-size:12.5px;font-weight:700;color:var(--muted);letter-spacing:.3px;margin-bottom:14px;display:flex;align-items:center;gap:8px}
.card h3 i{width:6px;height:6px;border-radius:50%;background:linear-gradient(135deg,var(--a1),var(--a2))}
/* hero */
.hero{position:relative;overflow:hidden}
.hero::before{content:"";position:absolute;inset:0;background:radial-gradient(420px 200px at 10% 0%,rgba(124,140,255,.18),transparent 70%);pointer-events:none}
.phase{font-size:25px;font-weight:800;margin-bottom:2px}
.sub{color:var(--muted);min-height:21px;font-size:13px}
.big{display:flex;align-items:baseline;gap:12px;margin:14px 0 4px}
.big b{font-size:62px;line-height:1;font-weight:800;background:linear-gradient(135deg,#fff,var(--a2));-webkit-background-clip:text;background-clip:text;color:transparent;font-variant-numeric:tabular-nums}
.big span{color:var(--muted)}
.bar{margin-top:14px}
.bar .lab{display:flex;justify-content:space-between;font-size:12.5px;color:var(--muted);margin-bottom:6px}
.track{height:9px;border-radius:9px;background:rgba(255,255,255,.07);overflow:hidden}
.fill{height:100%;width:0;border-radius:9px;background:linear-gradient(90deg,var(--a1),var(--a2));transition:width .5s}
.fill.t{background:linear-gradient(90deg,var(--vio),var(--a1))}
.run .fill{background-size:200% 100%}
/* buttons */
.btns{display:flex;gap:10px;flex-wrap:wrap}
.btn{border:1px solid var(--line);background:var(--card2);color:var(--text);padding:10px 16px;border-radius:12px;cursor:pointer;font-weight:700;transition:.15s;display:inline-flex;align-items:center;gap:8px}
.btn:hover{background:rgba(255,255,255,.12);transform:translateY(-1px)}
.btn.p{background:linear-gradient(135deg,var(--a1),#5b6cf0);border-color:transparent;box-shadow:0 6px 20px rgba(124,140,255,.35)}
.btn.g{background:linear-gradient(135deg,#10b981,#059669);border-color:transparent;box-shadow:0 6px 20px rgba(16,185,129,.28)}
.btn.v{background:linear-gradient(135deg,#8b5cf6,#7c3aed);border-color:transparent}
.btn.sm{padding:6px 12px;font-size:12.5px;border-radius:10px}
.btn.d{color:var(--bad)}
.btn svg{width:15px;height:15px}
/* switch */
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}
.row:last-child{border-bottom:0}
.row .t{font-weight:600}.row .d{color:var(--muted);font-size:12px}
.sw{position:relative;width:44px;height:25px;flex:none}
.sw input{display:none}
.sw label{position:absolute;inset:0;background:rgba(255,255,255,.12);border-radius:25px;cursor:pointer;transition:.2s}
.sw label::after{content:"";position:absolute;top:3px;right:3px;width:19px;height:19px;border-radius:50%;background:#fff;transition:.2s;box-shadow:0 2px 6px rgba(0,0,0,.4)}
.sw input:checked+label{background:linear-gradient(135deg,var(--a1),var(--a2))}
.sw input:checked+label::after{right:22px}
.chips{display:flex;gap:6px;flex-wrap:wrap}
.chip{border:1px solid var(--line);background:var(--card);padding:5px 13px;border-radius:999px;cursor:pointer;font-weight:700;font-size:12.5px;color:var(--muted)}
.chip:hover{color:var(--text)}.chip.on{background:linear-gradient(135deg,var(--a1),#5b6cf0);color:#fff;border-color:transparent}
.seg{display:inline-flex;background:rgba(255,255,255,.06);border-radius:11px;padding:3px}
.seg button{border:0;background:none;padding:6px 14px;border-radius:9px;cursor:pointer;color:var(--muted);font-weight:700;font-size:12.5px}
.seg button.on{background:var(--card2);color:var(--text);box-shadow:0 2px 8px rgba(0,0,0,.3)}
input[type=text],input[type=number],select,textarea{background:rgba(0,0,0,.28);border:1px solid var(--line);border-radius:11px;padding:8px 12px;outline:0;min-width:0}
input:focus,select:focus,textarea:focus{border-color:var(--a1);box-shadow:0 0 0 3px rgba(124,140,255,.18)}
select option{background:#12172e}
.num{width:78px;text-align:center}
.ltr{direction:ltr;unicode-bidi:isolate}
/* stats */
.stats{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:12px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:15px;padding:13px 15px}
.stat small{color:var(--muted);font-size:11.5px;display:block}
.stat b{font-size:24px;font-weight:800;font-variant-numeric:tabular-nums}
.stat b.ok{color:var(--ok)}.stat b.bad{color:var(--bad)}.stat b.warn{color:var(--warn)}
/* paths */
.path{display:flex;gap:11px;padding:9px 0;border-bottom:1px solid var(--line);align-items:flex-start}
.path:last-child{border-bottom:0}
.path .dot{margin-top:7px}
.path b{display:block;font-size:13px}.path span{color:var(--muted);font-size:12px;word-break:break-all}
/* chart */
.chart{display:flex;align-items:flex-end;gap:4px;height:96px}
.chart div{flex:1;border-radius:5px 5px 2px 2px;background:linear-gradient(180deg,var(--a1),rgba(124,140,255,.25));min-height:3px;position:relative;transition:height .4s}
.chart div:hover::after{content:attr(data-t);position:absolute;bottom:105%;left:50%;transform:translateX(-50%);background:#000;color:#fff;padding:2px 7px;border-radius:6px;font-size:11px;white-space:nowrap}
.axis{display:flex;justify-content:space-between;color:var(--faint);font-size:11px;margin-top:6px}
/* terminal */
.term{background:#04060d;border:1px solid var(--line);border-radius:14px;padding:12px 14px;font:12.5px/1.65 Consolas,"Cascadia Mono",monospace;direction:ltr;text-align:left;overflow:auto;height:calc(100vh - 250px);min-height:280px;white-space:pre-wrap;word-break:break-word}
.term .l{display:block}.term .t{color:#4b5578}.term .INFO{color:#86efac}.term .WARNING{color:#fbbf24}.term .ERROR,.term .CRITICAL{color:#fb7185}.term .DEBUG{color:#94a3b8}
.tools{display:flex;gap:10px;align-items:center;margin-bottom:12px;flex-wrap:wrap}
/* tables */
table{width:100%;border-collapse:collapse}
th{color:var(--muted);font-size:12px;text-align:right;padding:9px 10px;border-bottom:1px solid var(--line);font-weight:700}
td{padding:9px 10px;border-bottom:1px solid var(--line);font-size:13px}
tr:hover td{background:rgba(255,255,255,.03)}
.tag{padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:700}
.tag.free{background:rgba(52,211,153,.15);color:var(--ok)}.tag.premium{background:rgba(167,139,250,.18);color:var(--vio)}
.empty{color:var(--faint);text-align:center;padding:36px}
/* toast */
#toast{position:fixed;bottom:22px;left:50%;transform:translate(-50%,30px);background:#161c38;border:1px solid var(--line);padding:11px 20px;border-radius:13px;box-shadow:0 12px 40px rgba(0,0,0,.5);opacity:0;transition:.25s;pointer-events:none;font-weight:600;z-index:9}
#toast.on{opacity:1;transform:translate(-50%,0)}
.hint{color:var(--faint);font-size:12px}

/* ===== v2 visual refresh ===== */
@import url("https://fonts.googleapis.com/css2?family=Vazirmatn:wght@400;500;700;800&display=swap");
:root{--card:rgba(255,255,255,.04);--card2:rgba(255,255,255,.08);--line:rgba(255,255,255,.07);--glow:rgba(124,140,255,.35)}
body{background:
  radial-gradient(1000px 560px at 88% -12%,rgba(124,140,255,.24),transparent 62%),
  radial-gradient(800px 520px at -8% 108%,rgba(34,211,238,.15),transparent 62%),
  radial-gradient(500px 300px at 50% 40%,rgba(167,139,250,.06),transparent 70%),var(--bg)}
.top{position:relative;background:linear-gradient(180deg,rgba(255,255,255,.045),rgba(255,255,255,.01));box-shadow:0 1px 0 rgba(255,255,255,.04),0 10px 30px rgba(0,0,0,.25)}
.brand{font-size:18px}
.logo{width:38px;height:38px;border-radius:13px;box-shadow:0 8px 26px var(--glow),inset 0 1px 0 rgba(255,255,255,.35)}
.pill{background:rgba(255,255,255,.05);backdrop-filter:blur(6px)}
.tabs{gap:6px;padding:14px 22px 2px}
.tab{border-radius:999px;padding:8px 18px;background:rgba(255,255,255,.035);border:1px solid var(--line);font-size:13px;transition:.18s}
.tab:hover{background:rgba(255,255,255,.08)}
.tab.on{background:linear-gradient(135deg,rgba(124,140,255,.28),rgba(34,211,238,.16));border-color:rgba(124,140,255,.45);box-shadow:0 6px 22px rgba(124,140,255,.2)}
.tab.on::after{display:none}
.card{position:relative;background:linear-gradient(180deg,rgba(255,255,255,.055),rgba(255,255,255,.02));border:1px solid var(--line);border-radius:20px;
  box-shadow:0 14px 40px rgba(0,0,0,.28),inset 0 1px 0 rgba(255,255,255,.05);transition:border-color .2s,transform .2s}
.card:hover{border-color:rgba(124,140,255,.25)}
.card h3{font-size:13px;color:#aab3d8;text-transform:none}
.card h3 i{width:8px;height:8px;box-shadow:0 0 12px var(--a2)}
.phase{font-size:28px;background:linear-gradient(90deg,#fff,#b9c3ff);-webkit-background-clip:text;background-clip:text;color:transparent}
.btn{border-radius:13px;padding:10px 17px;box-shadow:0 2px 0 rgba(0,0,0,.18)}
.btn:active{transform:translateY(0) scale(.98)}
.btn.p:hover,.btn.g:hover,.btn.v:hover{filter:brightness(1.12)}
.track{height:10px;background:rgba(255,255,255,.06);box-shadow:inset 0 1px 3px rgba(0,0,0,.4)}
.fill{box-shadow:0 0 14px rgba(34,211,238,.45)}
.stats{grid-template-columns:repeat(auto-fill,minmax(150px,1fr))}
.stat{position:relative;overflow:hidden;border-radius:16px;padding:14px 16px;background:linear-gradient(160deg,rgba(255,255,255,.06),rgba(255,255,255,.015));transition:.18s}
.stat::before{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:linear-gradient(180deg,var(--a1),var(--a2));opacity:.7}
.stat:hover{transform:translateY(-2px);border-color:rgba(124,140,255,.3)}
.stat small{font-size:12px}.stat b{font-size:26px}
.stat b.ok~*,.stat:has(b.ok)::before{background:var(--ok)}.stat:has(b.bad)::before{background:var(--bad)}.stat:has(b.warn)::before{background:var(--warn)}
table{border-radius:12px;overflow:hidden}
th{background:rgba(255,255,255,.03)}
.term{background:linear-gradient(180deg,#05070f,#03050b);box-shadow:inset 0 0 40px rgba(0,0,0,.5)}
#toast{background:rgba(22,28,56,.92);backdrop-filter:blur(10px);border-color:rgba(124,140,255,.3)}
/* NPV tiles */
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.tile{border-radius:16px;padding:14px 16px;border:1px solid var(--line);background:linear-gradient(160deg,rgba(255,255,255,.06),rgba(255,255,255,.015))}
.tile small{display:block;color:var(--muted);font-size:12px}
.tile b{display:block;font-size:30px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.2;margin-top:2px}
.tile em{font-style:normal;color:var(--faint);font-size:11.5px}
.tile.v b{color:var(--vio)}.tile.o b{color:var(--ok)}.tile.x b{color:var(--bad)}.tile.c b{color:var(--a2)}
/* import page */
.dz{border:2px dashed rgba(124,140,255,.4);border-radius:22px;padding:34px 20px;text-align:center;background:linear-gradient(160deg,rgba(124,140,255,.08),rgba(34,211,238,.04));transition:.2s}
.dz.hot{border-color:var(--a2);background:rgba(34,211,238,.1);transform:scale(1.01)}
.dz .ic{width:58px;height:58px;margin:0 auto 12px;border-radius:18px;display:grid;place-items:center;background:linear-gradient(135deg,var(--a1),var(--a2));box-shadow:0 10px 30px var(--glow)}
.dz .ic svg{width:28px;height:28px}
.dz h4{font-size:17px;margin-bottom:4px}
.steps{counter-reset:s;display:grid;gap:8px;margin-top:6px}
.steps div{display:flex;gap:10px;align-items:flex-start;color:var(--muted);font-size:13px}
.steps div::before{counter-increment:s;content:counter(s);flex:none;width:22px;height:22px;border-radius:50%;background:rgba(124,140,255,.2);color:#fff;font-weight:800;font-size:12px;display:grid;place-items:center}
</style>
</head>
<body>
<div class="app">
  <div class="top">
    <div class="brand"><div class="logo"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg></div>پنل PulseLink</div>
    <span class="pill"><span class="dot" id="phDot"></span><span id="phTxt">…</span></span>
    <span class="pill"><span class="dot" id="netDot"></span><span id="netTxt">اینترنت</span></span>
    <div class="sp"></div>
    <button class="stop" onclick="doStop()"><svg viewBox="0 0 14 14" fill="#fff"><rect width="14" height="14" rx="3"/></svg>توقف</button>
  </div>
  <div class="tabs" id="tabs">
    <button class="tab on" data-p="dash">داشبورد</button>
    <button class="tab" data-p="logs">لاگ زنده</button>
    <button class="tab" data-p="add">افزودن کانفیگ</button>
    <button class="tab" data-p="imp">ایمپورت چت تلگرام</button>
    <button class="tab" data-p="src">منابع</button>
    <button class="tab" data-p="cfg">کانفیگ‌های سالم</button>
    <button class="tab" data-p="usr">کاربران</button>
  </div>
  <div class="main">


  <!-- IMPORT TELEGRAM EXPORT -->
  <section class="page" id="p-imp">
    <div class="grid g2">
      <div class="card">
        <h3><i></i>ایمپورت اکسپورت چت تلگرام</h3>
        <div class="dz" id="dz">
          <div class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4m0 0-4 4m4-4 4 4M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/></svg></div>
          <h4>فایل یا پوشهٔ اکسپورت را اینجا بکش</h4>
          <div class="hint">پوشهٔ اکسپورت، فایل ZIP، result.json، فایل‌های messages.html یا خود فایل‌های NPV</div>
          <div class="btns" style="justify-content:center;margin-top:16px">
            <button class="btn p" onclick="call('import_pick',false,$('imp_test').checked)">انتخاب فایل (ZIP / JSON / HTML / NPV)</button>
            <button class="btn v" onclick="call('import_pick',true,$('imp_test').checked)">انتخاب پوشه</button>
          </div>
        </div>
        <div class="row" style="margin-top:12px"><div><div class="t">بعد از ایمپورت، کانفیگ‌های جدید را تست کن</div><div class="d">اگر کار دیگری در حال اجرا باشد قطع نمی‌شود؛ در تست بعدی انجام می‌شود</div></div>
          <div class="sw"><input type="checkbox" id="imp_test" checked><label for="imp_test"></label></div></div>
        <div style="margin-top:12px"><div class="d hint" style="margin-bottom:6px">یا مسیر را بنویس / پیست کن (هر خط یک مسیر)</div>
          <textarea id="imp_paths" class="ltr" rows="2" style="width:100%" placeholder="C:\Users\me\Downloads\Telegram Desktop\ChatExport_2026-11-08"></textarea>
          <div style="margin-top:8px"><button class="btn g" onclick="call('import_paths',$('imp_paths').value,$('imp_test').checked)">شروع ایمپورت</button></div></div>
      </div>
      <div class="card">
        <h3><i></i>تبدیل پوشهٔ فایل‌های NPV (npvt / npvs)</h3>
        <div class="d hint" style="margin-bottom:8px">مسیر پوشه‌ای که فایل‌های NPV داخلش است (زیرپوشه‌ها هم خوانده می‌شود). همهٔ فایل‌ها هم‌زمان تبدیل و لینک‌هایشان به دیتابیس اضافه می‌شود.</div>
        <input type="text" class="ltr" id="npvf_path" style="width:100%" placeholder="D:\npv">
        <div class="btns" style="margin-top:10px">
          <button class="btn g" onclick="call('npv_folder',$('npvf_path').value,$('npvf_force').checked,$('imp_test').checked)">تبدیل همهٔ NPVها</button>
          <button class="btn v" onclick="call('pick_folder').then(r=>{if(r&&r.path)$('npvf_path').value=r.path})">انتخاب پوشه…</button>
        </div>
        <input type="checkbox" id="npvf_force" style="display:none">
        <div class="row"><div><div class="t">تعداد تبدیل هم‌زمان</div><div class="d">بیشتر = سریع‌تر ولی سنگین‌تر (۱ تا ۱۶)</div></div><div style="display:flex;gap:6px"><input type="number" min="1" max="16" class="num" id="npv_par"><button class="btn sm" onclick="setKey('npv_par',$('npv_par').value,true)">ذخیره</button></div></div>
        <div class="hint" style="margin-top:8px">فایل‌های <b>.npvs</b> رمز سازنده می‌خواهند و بدون رمز تبدیل نمی‌شوند؛ فقط .npvt ها تبدیل می‌شوند. دکمهٔ STOP هم کار را متوقف می‌کند.</div>
      </div>
      <div class="card">
        <h3><i></i>راهنما</h3>
        <div class="steps">
          <div>در Telegram Desktop روی چت یا کانال بزن ← سه‌نقطه ← <b>Export chat history</b></div>
          <div>تیک <b>Files</b> یا <b>Documents</b> را بزن تا فایل‌های NPV هم دانلود شوند</div>
          <div>فرمت را <b>JSON</b> (بهتر) یا HTML بگذار و Export کن</div>
          <div>پوشهٔ خروجی (یا ZIP آن) را اینجا بده؛ کانفیگ‌ها و NPVها بیرون کشیده، تبدیل و تست می‌شوند</div>
        </div>
        <div class="hint" style="margin-top:12px">کانفیگ‌های مردهٔ قبلی هم اگر دوباره در چت باشند، دوباره تست می‌شوند. فایل NPV تکراری دوباره تبدیل نمی‌شود.</div>
      </div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3><i></i>وضعیت ایمپورت</h3>
      <div class="sub" id="impMsg">هنوز ایمپورتی انجام نشده</div>
      <div class="bar"><div class="track"><div class="fill t" id="impBar"></div></div></div>
      <div class="tiles" id="impTiles" style="margin-top:14px"></div>
    </div>
  </section>

  <!-- DASHBOARD -->
  <section class="page on" id="p-dash">
    <div class="grid g2">
      <div class="card hero" id="hero">
        <h3><i></i>کار جاری</h3>
        <div class="phase" id="phase">آماده</div>
        <div class="sub" id="jobmsg"></div>
        <div class="big"><b id="cnew">0</b><span>کانفیگ جدید در این دور</span></div>
        <div class="sub" id="cinfo"></div>
        <div class="bar"><div class="lab"><span>جمع‌آوری</span><span class="ltr" id="cpct">0 / 0</span></div><div class="track"><div class="fill" id="cbar"></div></div></div>
        <div class="bar"><div class="lab"><span>تست <span class="hint" id="tinfo"></span></span><span class="ltr" id="tpct">0 / 0</span></div><div class="track"><div class="fill t" id="tbar"></div></div><pre class="sub" id="trep" style="white-space:pre-wrap;margin:8px 0 0"></pre></div>
      </div>
      <div class="card">
        <h3><i></i>کنترل</h3>
        <div class="row"><div><div class="t">حالت خودکار</div><div class="d">اول جمع می‌کند، بعد کانفیگ‌های جدید + همهٔ کانفیگ‌هایی که قبلاً سالم بودند را دوباره تست می‌کند؛ هر چند دقیقه یک بار</div></div>
          <div class="sw"><input type="checkbox" id="mode" onchange="setKey('mode',this.checked?'auto':'manual')"><label for="mode"></label></div></div>
        <div class="row"><div><div class="t">✨ تست جمنای در حالت خودکار</div><div class="d">روشن = در هر چرخهٔ خودکار، بعد از تست اصلی، کانفیگ‌های برتر برای جمنای هم تست می‌شوند · خاموش = در حالت خودکار تست جمنای انجام نمی‌شود</div></div>
          <div class="sw"><input type="checkbox" id="gemini_auto_top" onchange="setKey('gemini_auto',this.checked?'1':'0')"><label for="gemini_auto_top"></label></div></div>
        <div class="row"><div><div class="t">هر چند دقیقه یک بار</div><div class="d">فاصلهٔ شروع هر چرخهٔ خودکار (حداقل ۱ دقیقه)</div></div><div style="display:flex;gap:6px"><input type="number" step="any" min="1" class="num" id="auto_every"><button class="btn sm" onclick="setKey('auto_every',$('auto_every').value,true)">ذخیره</button></div></div>
        <div class="btns" style="margin:14px 0 0"><button class="btn g" onclick="call('start_auto')">▶ شروع خودکار (همین الان)</button></div>
        <div class="btns" style="margin:14px 0">
          <button class="btn g" onclick="act('collect')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 3v12m0 0-4-4m4 4 4-4M5 21h14"/></svg>جمع‌آوری</button>
          <button class="btn p" onclick="act('test')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M5 3l14 9-14 9z"/></svg>تست جدیدها</button>
          <button class="btn g" style="background:linear-gradient(135deg,#059669,#0d9488)" onclick="act('test_alive')" title="فقط کانفیگ‌هایی که هم‌اکنون در لیست سالم‌ها (رایگان و پریمیوم) هستند را تست می‌کند">🟢 تست فقط سالم‌ها</button>
          <button class="btn g" style="background:linear-gradient(135deg,#2563eb,#0891b2)" onclick="act('test_real')" title="فقط کانفیگ‌های سالمِ فعلی را تست می‌کند و هر کدام باید سایت‌های واقعی (گوگل، یوتیوب، کلودفلر، ویکی‌پدیا) را واقعاً باز کند؛ کانفیگ‌هایی که فقط پینگ می‌دهند جدا می‌شوند">🌐 تست واقعی (باز شدن سایت)</button>
          <button class="btn v" onclick="act('recheck')" title="کانفیگ‌های جدید + همهٔ کانفیگ‌هایی که قبلاً سالم بودند">تست جدید + قبلی‌های سالم</button>
          <button class="btn v" onclick="act('retest')"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M3 12a9 9 0 0 1 15-6.7L21 8M21 3v5h-5M21 12a9 9 0 0 1-15 6.7L3 16M3 21v-5h5"/></svg>تست همه (با مرده‌ها)</button>
          <button class="btn p" style="background:linear-gradient(135deg,#ec4899,#8b5cf6)" onclick="act('test_gemini')" title="تست کانفیگ‌های برترِ تست آخر برای باز کردن Google Gemini">✨ تست کانفیگ‌های جمنای</button>
        </div>
        <div class="row" style="padding:10px 12px;background:rgba(167,139,250,.08);border-radius:13px;border:1px solid rgba(167,139,250,.25);margin-bottom:8px;flex-wrap:wrap">
          <div style="width:100%;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <div>
              <div class="t">✨ بخش کانفیگ جمنای (ویژه رنک لجند 👑) — آمار زنده: <b style="color:var(--ok)" id="gemAliveBadge">۰</b> متصل | <span class="hint">حذف‌شده از جمنای (۲ بار خطا): <b id="gemDeadBadge">۰</b></span></div>
              <div class="d">اگر تعداد کانفیگ‌های متصل جمنای صفر یا کمتر از حد تعیین‌شدهٔ زیر باشد، دکمهٔ «کانفیگ جمنای» اصلاً در منوی ربات نشان داده نمی‌شود.</div>
            </div>
            <span class="pill" id="gemVisPill"><span class="dot" id="gemVisDot"></span><span id="gemVisTxt">وضعیت نمایش در ربات</span></span>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px;width:100%;justify-content:space-between">
            <label class="chip" style="display:flex;gap:7px;align-items:center;cursor:pointer">
              <input type="checkbox" id="gemini_auto" onchange="setKey('gemini_auto',this.checked?'1':'0')">
              <span>✨ تست شدن جمنای در حالت خودکار (چرخهٔ اتوماتیک)</span>
            </label>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
              <span class="hint">تعداد کانفیگ برترِ تست آخر برای تست جمنای:</span>
              <div class="chips" id="gemTopChips">
                <button class="chip" data-n="20" onclick="setKey('gemini_test_top_n',20,true)">۲۰</button>
                <button class="chip" data-n="30" onclick="setKey('gemini_test_top_n',30,true)">۳۰</button>
                <button class="chip" data-n="50" onclick="setKey('gemini_test_top_n',50,true)">۵۰</button>
                <button class="chip" data-n="100" onclick="setKey('gemini_test_top_n',100,true)">۱۰۰</button>
                <button class="chip" data-n="200" onclick="setKey('gemini_test_top_n',200,true)">۲۰۰</button>
              </div>
              <input type="number" min="1" max="1000" class="num" style="width:68px" id="gemini_test_top_n">
              <button class="btn sm p" onclick="setKey('gemini_test_top_n',$('gemini_test_top_n').value,true)">ذخیره</button>
              <button class="btn sm" onclick="call('reset_gemini').then(()=>poll())" title="ریست کردن شمارنده ۲ بار خطای جمنای">♻️ ریست حذف‌شده‌های جمنای</button>
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px;padding-top:8px;border-top:1px solid var(--line);width:100%;justify-content:space-between">
            <div class="hint">👁 <b>حداقل تعداد کانفیگ متصل جمنای برای نمایش دکمه در ربات</b> (اگر کمتر از این عدد باشد یا ۰ باشد، در ربات مخفی می‌شود):</div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
              <div class="chips" id="gemMinShowChips">
                <button class="chip" data-m="1" onclick="setKey('gemini_min_show',1,true)">۱</button>
                <button class="chip" data-m="3" onclick="setKey('gemini_min_show',3,true)">۳</button>
                <button class="chip" data-m="5" onclick="setKey('gemini_min_show',5,true)">۵</button>
                <button class="chip" data-m="10" onclick="setKey('gemini_min_show',10,true)">۱۰</button>
                <button class="chip" data-m="20" onclick="setKey('gemini_min_show',20,true)">۲۰</button>
              </div>
              <input type="number" min="1" max="500" class="num" style="width:64px" id="gemini_min_show">
              <span class="hint">عدد</span>
              <button class="btn sm p" onclick="setKey('gemini_min_show',$('gemini_min_show').value,true)">ذخیره</button>
            </div>
          </div>
        </div>
        <div class="row" style="padding:8px 0;border-top:1px solid var(--line)">
          <div><div class="t">⚡ سرعت تست شدن کانفیگ‌ها</div><div class="d">تنظیم سریع یا کند تست شدن کانفیگ‌ها</div></div>
          <div class="seg" id="spdPresetSeg">
            <button data-v="slow" onclick="setSpeedPreset('slow')">🐢 کند</button>
            <button data-v="normal" onclick="setSpeedPreset('normal')">🚶 معمولی</button>
            <button data-v="fast" onclick="setSpeedPreset('fast')">🏃 سریع</button>
            <button data-v="turbo" onclick="setSpeedPreset('turbo')">🚀 خیلی سریع</button>
          </div>
        </div>
        <div class="row" style="padding:8px 0">
          <div><div class="t">🔧 تنظیم دقیق سرعت تست</div><div class="d">همزمانی تست · تست سرعت همزمان (۱ = دقیق‌ترین) · تایم‌اوت پینگ (ثانیه) · مکث بین تست (ثانیه)</div></div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <span class="hint">همزمان:</span><input type="number" min="1" max="64" class="num" style="width:62px" id="xray_par_top">
            <span class="hint" title="۱ = دقیق‌ترین عدد سرعت">تست سرعت همزمان:</span><input type="number" min="1" max="64" class="num" style="width:62px" id="speed_par_top">
            <span class="hint">تایم‌اوت:</span><input type="number" step="0.5" min="1" max="15" class="num" style="width:62px" id="ping_timeout">
            <span class="hint">مکث:</span><input type="number" step="0.1" min="0" max="10" class="num" style="width:62px" id="test_delay">
            <button class="btn sm p" onclick="saveSpeedFine()">ذخیره</button>
          </div>
        </div>
        <div class="row" style="padding:8px 0">
          <div><div class="t">🗑 دفعات خطا تا حذف کانفیگ</div><div class="d">کانفیگ جدید چند بار کار نکنه · کانفیگ کارکرده چند بار خطا بده تا حذف بشه</div></div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <span class="hint">جدید:</span><input type="number" min="1" max="20" class="num" style="width:58px" id="fail_new" title="هر کانفیگ جدید چند بار باید کار نکنه تا حذف بشه">
            <span class="hint">کارکرده:</span><input type="number" min="1" max="20" class="num" style="width:58px" id="fail_ok" title="هر کانفیگی که کار کرده چند بار باید خطا بده تا حذف بشه">
            <button class="btn sm p" onclick="saveFailThresholds()">ذخیره</button>
          </div>
        </div>
        <div class="d hint" style="margin-bottom:6px">جمع‌آوری پیام‌های چند ساعت اخیر</div>
        <div class="chips" id="chips"></div>
        <div style="display:flex;gap:8px;margin-top:10px;align-items:center"><input type="number" step="any" min="0.1" class="num" id="win"><span class="hint">ساعت</span><button class="btn sm" onclick="setKey('window_h',$('win').value,true)">ذخیره</button></div>
      </div>
    </div>

    <div class="grid g2" style="margin:16px 0">
      <div class="card">
        <h3><i></i>گزارش آخرین تست</h3>
        <div id="repT"><div class="empty">هنوز تستی انجام نشده</div></div>
      </div>
      <div class="card">
        <h3><i></i>گزارش جمع‌آوری (هر منبع)</h3>
        <div id="repC"><div class="empty">هنوز جمع‌آوری انجام نشده</div></div>
      </div>
    </div>

    <div class="card" style="margin:16px 0">
      <h3><i></i>اتصال هوشمند ربات به تلگرام (۲ حالته: ۱- تست ۵ کانفیگ برتر بنچمارک | ۲- کانفیگ دستیِ خودم)</h3>
      <div class="sub" id="tunMsg">—</div>
      <div class="tiles" id="tunTiles" style="margin-top:10px"></div>
      <div class="btns" style="margin-top:12px">
        <button class="btn p" onclick="call('tun_next')">🔄 تست ۵ کانفیگ برتر بعدی (از بنچمارک)</button>
        <button class="btn v" onclick="call('tun_check_now')">⚡ تست فوری همین کانفیگ (همین الان)</button>
        <button class="btn g" onclick="copyTunCfg()">📋 کپی کانفیگ فعلی تونل</button>
      </div>
      <div class="row" style="margin-top:12px">
        <div>
          <div class="t">🎛 حالت انتخاب کانفیگ تونل ربات</div>
          <div class="d"><b>حالت ۱:</b> انتخاب خودکار بهترین از بین ۵ کانفیگ برتر بنچمارک · <b>حالت ۲:</b> اتصال با کانفیگی که خودت در کادر زیر می‌دهی</div>
        </div>
        <div class="seg" id="tunSrcModeSeg">
          <button data-v="top5" onclick="setKey('tun_src_mode','top5')">🏆 حالت ۱: تست ۵ کانفیگ برتر بنچمارک</button>
          <button data-v="custom" onclick="setKey('tun_src_mode','custom')">✍️ حالت ۲: کانفیگ دستی خودم</button>
        </div>
      </div>
      <div class="row" style="margin-top:6px;flex-wrap:wrap;background:rgba(124,140,255,.06);padding:12px 14px;border-radius:14px;border:1px solid var(--line)">
        <div style="width:100%;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:8px">
          <div>
            <div class="t">✍️ کانفیگ دستی برای اتصال ربات (حالت ۲)</div>
            <div class="d">لینک کانفیگ خودت (vless / vmess / trojan / ss) را اینجا بگذار تا ربات با همین کانفیگ وصل شود</div>
          </div>
          <label class="chip" style="display:flex;gap:8px;align-items:center;cursor:pointer;background:rgba(52,211,153,.14);border-color:rgba(52,211,153,.35);color:var(--text)">
            <input type="checkbox" id="tun_custom_fallback" onchange="setKey('tun_custom_fallback',this.checked?'1':'0')">
            <span>✅ اگر کانفیگ دستی قطع شد، خودکار برود روی حالت ۱ (تست ۵ برتر بنچمارک)</span>
          </label>
        </div>
        <div style="display:flex;gap:8px;width:100%;flex-wrap:wrap">
          <input type="text" id="tun_custom_link" class="ltr" style="flex:1;min-width:260px" placeholder="vless://... یا vmess://... یا trojan://... یا ss://...">
          <button class="btn g" onclick="saveTunCustom()">🔌 ذخیره و اتصال با این کانفیگ (حالت ۲)</button>
        </div>
      </div>
      <div class="row" style="margin-top:12px">
        <div>
          <div class="t">🔄 زمان تست شدن دوبارهٔ کانفیگ وصل‌کنندهٔ ربات (ثانیه)</div>
          <div class="d">هر چند ثانیه یک‌بار کانفیگی که ربات با آن به تلگرام وصل است تست شود؟ (در صورت قطعی: پینگ مستقیم گوگل بدون هیچ VPN تا زمان وصل شدن ← تست مجدد همین کانفیگ ← در صورت قطعی رفتن به لیست ۵تایی برتر)</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
          <div class="chips" id="tunEvChips">
            <button class="chip" data-s="10" onclick="setKey('tun_check_every',10,true)">۱۰ ثانیه</button>
            <button class="chip" data-s="15" onclick="setKey('tun_check_every',15,true)">۱۵ ثانیه</button>
            <button class="chip" data-s="30" onclick="setKey('tun_check_every',30,true)">۳۰ ثانیه</button>
            <button class="chip" data-s="60" onclick="setKey('tun_check_every',60,true)">۶۰ ثانیه</button>
            <button class="chip" data-s="120" onclick="setKey('tun_check_every',120,true)">۱۲۰ ثانیه</button>
          </div>
          <input type="number" min="5" max="3600" step="1" class="num" id="tun_check_every">
          <span class="hint">ثانیه</span>
          <button class="btn sm p" onclick="setKey('tun_check_every',$('tun_check_every').value,true)">ذخیره</button>
        </div>
      </div>
      <div class="row" style="margin-top:10px"><div><div class="t">⏱ تایم‌اوت وصل‌شدن کانفیگ (ثانیه)</div><div class="d">مرحلهٔ ۱: حداکثر زمان صبر برای بالا آمدن و اتصال اولیه کانفیگ (۲ تا ۳۰)</div></div><div style="display:flex;gap:6px"><input type="number" min="2" max="30" step="0.5" class="num" id="tun_timeout"><button class="btn sm" onclick="setKey('tun_timeout',$('tun_timeout').value,true)">ذخیره</button></div></div>
      <div class="row" style="margin-top:10px"><div><div class="t">⏱ تایم‌اوت وصل‌شدن به تلگرام (ثانیه)</div><div class="d">مرحلهٔ ۲: بعد از وصل شدن کانفیگ، اگر تلگرام تا این زمان جواب ندهد، وارد پروتکل بررسی گوگل بدون VPN می‌شود (۱ تا ۳۰)</div></div><div style="display:flex;gap:6px"><input type="number" min="1" max="30" step="0.5" class="num" id="tun_tg_timeout"><button class="btn sm" onclick="setKey('tun_tg_timeout',$('tun_tg_timeout').value,true)">ذخیره</button></div></div>
      <div class="row" style="margin-top:10px"><div><div class="t">روش کلی اتصال ربات به تلگرام</div><div class="d">تونل خودِ ربات (حالت ۱ یا ۲ بدون VPN سیستم) یا استفاده از VPN سیستم</div></div>
        <div class="seg" id="tgViaSeg"><button data-v="tunnel" onclick="setKey('tg_via','tunnel')">تونل ربات (بدون VPN سیستم)</button><button data-v="system" onclick="setKey('tg_via','system')">VPN سیستم</button></div></div>
      <div class="hint" style="margin-top:8px">⏱ <b>منطق هوشمند تونل:</b> فقط هنگام اتمام بنچمارک «همهٔ سالم‌ها» یا «سالم‌ها + جدیدها»، ۵ کانفیگ برتر بنچمارک تست شده و بهترین وصل می‌شود. در حین کار، اگر اتصال قطع شود ابتدا پینگ مستقیم گوگل (بدون هیچ VPN) بررسی می‌شود؛ اگر گوگل قطع بود تا زمان وصل شدنِ گوگل تلاش می‌کند، سپس کانفیگ فعلی را تست می‌کند و اگر کانفیگ قطع شده بود ۵ کانفیگ برتر از لیست بنچمارک را تست کرده و بهترین را انتخاب می‌نماید.</div>
    </div>
    <div class="card" style="margin:16px 0">
      <h3><i></i>🛰 نقشه لحظه‌ای مسیر ترافیک‌ها (هر ترافیک دقیقاً از کجا رد می‌شود و به کجا می‌رود)</h3>
      <div style="overflow:auto">
        <table>
          <thead>
            <tr>
              <th>بخش / نوع ترافیک</th>
              <th>مسیر عبور (از کجا رد می‌شود؟)</th>
              <th>حالت و پروتکل</th>
              <th>مقصد ترافیک (به کجا می‌رود؟)</th>
              <th>وضعیت لحظه‌ای</th>
            </tr>
          </thead>
          <tbody id="trafficTable"></tbody>
        </table>
      </div>
    </div>
    <div class="card" style="margin:16px 0">
      <h3><i></i>NPV — فایل‌های جمع‌شده و تبدیل‌شده</h3>
      <div class="tiles" id="npvTiles"></div>
      <div class="hint" style="margin:14px 0 6px"><b>⏱ آمار تبدیل NPV در ۱ ساعت گذشته</b></div>
      <div class="tiles" id="npvTiles1h"></div>
      <div id="npvRecent" style="margin-top:14px"></div>
    </div>
    <div class="stats" style="margin:16px 0" id="stats"></div>

    <div class="grid g3">
      <div class="card">
        <h3><i></i>مسیرهای اتصال</h3>
        <div id="paths"></div>
      </div>
      <div class="card">
        <h3><i></i>جمع‌آوری ۲۴ ساعت اخیر</h3>
        <div class="chart" id="chart"></div>
        <div class="axis"><span>۲۴ ساعت پیش</span><span>اکنون</span></div>
      </div>
      <div class="card">
        <h3><i></i>تنظیمات</h3>
        <div class="row"><div class="t">فایل‌های NPV</div><div class="sw"><input type="checkbox" id="npv" onchange="setKey('npv',this.checked?'1':'0')"><label for="npv"></label></div></div>
        <div class="row" style="flex-wrap:wrap"><div><div class="t">پوشهٔ دانلود Telegram Desktop</div><div class="d">هر فایل NPV داخل این پوشه خودکار تبدیل می‌شود (بدون نیاز به api_id)</div></div><div style="display:flex;gap:6px;width:100%"><input type="text" class="ltr" id="npv_dir" style="flex:1"><button class="btn sm" onclick="setKey('npv_dir',$('npv_dir').value)">ذخیره</button></div></div>
        <div class="row"><div><div class="t">مسدود کردن تست از مسیر VPN</div><div class="d">اگر بنچمارک از VPN رد شود، تست نشود</div></div><div class="sw"><input type="checkbox" id="block_vpn" onchange="setKey('block_vpn',this.checked?'1':'0')"><label for="block_vpn"></label></div></div>
        <div class="row"><div><div class="t">🔎 تست کانفیگ قبل از تحویل به کاربر</div><div class="d">روشن = قبل از دادن کانفیگ به فرد، سلامت آن تست می‌شود · خاموش = تحویل آنی بدون تست. اولویت تحویل همیشه ابتدا از <b>بنچمارک آخر</b> است و اگر تمام شد سراغ <b>سالم‌های بنچمارک قبلی</b> می‌رود.</div></div><div class="sw"><input type="checkbox" id="deliver_test" onchange="setKey('deliver_test',this.checked?'1':'0')"><label for="deliver_test"></label></div></div>
        <div class="row" id="delivCntRow"><div><div class="t">🔢 تعداد کانفیگ تست‌شونده قبل از تحویل به فرد</div><div class="d">اگر تست قبل از تحویل روشن باشد، چند کانفیگ همزمان تست شوند تا بهترینش به کاربر داده شود؟ (۱ تا ۲۰)</div></div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <div class="chips" id="delivChips">
              <button class="chip" data-c="1" onclick="setKey('deliver_test_cnt',1,true)">۱</button>
              <button class="chip" data-c="2" onclick="setKey('deliver_test_cnt',2,true)">۲</button>
              <button class="chip" data-c="3" onclick="setKey('deliver_test_cnt',3,true)">۳</button>
              <button class="chip" data-c="5" onclick="setKey('deliver_test_cnt',5,true)">۵</button>
              <button class="chip" data-c="10" onclick="setKey('deliver_test_cnt',10,true)">۱۰</button>
            </div>
            <input type="number" min="1" max="20" class="num" style="width:60px" id="deliver_test_cnt">
            <button class="btn sm p" onclick="setKey('deliver_test_cnt',$('deliver_test_cnt').value,true)">ذخیره</button>
          </div></div>
        <div class="row"><div><div class="t">✨ تست کانفیگ جمنای قبل از تحویل به کاربر</div><div class="d">روشن = قبل از دادن کانفیگ جمنای، دوباره روی جمنای تست می‌شود · خاموش = تحویل آنی بدون تست (ممکن است کانفیگی که بعد از آخرین تست خراب شده به کاربر برسد).</div></div><div class="sw"><input type="checkbox" id="gemini_deliver_test" onchange="setKey('gemini_deliver_test',this.checked?'1':'0')"><label for="gemini_deliver_test"></label></div></div>
        <div class="row" id="gemDelivRow"><div><div class="t">🔁 تعداد دورهای تست جمنای</div><div class="d">هر دور = IP خروجی + کشور + صفحهٔ Gemini + API گوگل + ورود گوگل. همهٔ دورها باید پاس شوند. دور بیشتر = دقیق‌تر ولی کندتر.</div></div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <span class="hint">قبل از تحویل:</span>
            <input type="number" min="1" max="6" class="num" style="width:56px" id="gemini_deliver_rounds">
            <button class="btn sm p" onclick="setKey('gemini_deliver_rounds',$('gemini_deliver_rounds').value,true)">ذخیره</button>
            <span class="hint">تست اصلی:</span>
            <input type="number" min="1" max="6" class="num" style="width:56px" id="gemini_rounds">
            <button class="btn sm p" onclick="setKey('gemini_rounds',$('gemini_rounds').value,true)">ذخیره</button>
          </div></div>
        <div class="row"><div><div class="t">🌍 کشورهای مجاز برای جمنای</div><div class="d">اختیاری، مثلاً US,DE,NL,GB,FI · خالی = همهٔ کشورها به‌جز کشورهای ممنوعه</div></div>
          <div style="display:flex;gap:6px"><input type="text" class="num ltr" style="width:150px" id="gemini_ok_cc"><button class="btn sm p" onclick="setKey('gemini_ok_cc',$('gemini_ok_cc').value)">ذخیره</button></div></div>
        <div class="row"><div><div class="t">📥 تست دانلود در تست جمنای</div><div class="d">روشن = هر کانفیگ باید یک فایل واقعی را کامل دانلود کند (کانفیگ‌هایی که فقط پینگ می‌دهند و چیزی باز نمی‌کنند رد می‌شوند).</div></div><div class="sw"><input type="checkbox" id="gemini_dl" onchange="setKey('gemini_dl',this.checked?'1':'0')"><label for="gemini_dl"></label></div></div>
        <div class="row" id="gemDlRow"><div><div class="t">📏 حجم فایل تست دانلود جمنای</div><div class="d">به مگابایت (مثلاً ۰٫۰۵ یا ۰٫۱) و حداکثر زمان مجاز به ثانیه برای دانلود کامل آن. حجم کمتر = تست سریع‌تر و آسان‌تر.</div></div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <div class="chips" id="gemDlChips">
              <button class="chip" data-g="0.05" onclick="setKey('gemini_dl_mb',0.05,true)">۰٫۰۵</button>
              <button class="chip" data-g="0.1" onclick="setKey('gemini_dl_mb',0.1,true)">۰٫۱</button>
              <button class="chip" data-g="0.25" onclick="setKey('gemini_dl_mb',0.25,true)">۰٫۲۵</button>
              <button class="chip" data-g="0.5" onclick="setKey('gemini_dl_mb',0.5,true)">۰٫۵</button>
              <button class="chip" data-g="1" onclick="setKey('gemini_dl_mb',1,true)">۱</button>
            </div>
            <input type="number" step="any" min="0.01" class="num" style="width:70px" id="gemini_dl_mb"><span class="hint">MB</span>
            <button class="btn sm p" onclick="setKey('gemini_dl_mb',$('gemini_dl_mb').value,true)">ذخیره</button>
            <input type="number" min="5" max="60" class="num" style="width:56px" id="gemini_dl_timeout"><span class="hint">ثانیه</span>
            <button class="btn sm p" onclick="setKey('gemini_dl_timeout',$('gemini_dl_timeout').value,true)">ذخیره</button>
          </div></div>
        <div class="row"><div class="t">مسیر بنچمارک</div><div class="seg" id="via"><button data-v="direct">مستقیم (بدون VPN)</button><button data-v="system">مسیر سیستم</button></div></div>
        <div class="row"><div class="t">کارت شبکه</div><div style="display:flex;gap:6px"><select id="iface" class="ltr" style="max-width:160px"></select><button class="btn sm" onclick="setKey('iface',$('iface').value)">ذخیره</button></div></div>
        <div style="margin-top:12px"><button class="btn sm" onclick="call('check_path')">بررسی مسیر تست</button></div>
      </div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3><i></i>دسته‌بندی سرعت و هدف تست</h3>
      <div class="row"><div><div class="t">واحد سرعت</div><div class="d">همهٔ عددهای پایین با این واحد نمایش داده و ذخیره می‌شوند</div></div>
        <div class="seg" id="unitSeg"><button data-v="mbit" onclick="setKey('unit','mbit')">Mbit/s</button><button data-v="mbyte" onclick="setKey('unit','mbyte')">MB/s</button></div></div>
      <div class="row"><div><div class="t">🧪 نوع تست</div><div class="d">از هر کانفیگ چه چیزی گرفته شود</div></div>
        <div class="seg" id="modeSeg"><button data-v="both" onclick="setKey('test_mode','both')">پینگ + سرعت</button><button data-v="ping" onclick="setKey('test_mode','ping')">فقط پینگ</button><button data-v="speed" onclick="setKey('test_mode','speed')">فقط سرعت</button></div></div>
      <div class="row"><div><div class="t">📦 منبع تست</div><div class="d">کدام کانفیگ‌ها تست شوند</div></div>
        <div class="seg" id="srcSeg"><button data-v="all" onclick="setKey('test_src','all')">همه</button><button data-v="npv" onclick="setKey('test_src','npv')">فقط NPV</button><button data-v="other" onclick="setKey('test_src','other')">بدون NPV</button></div></div>
      <div class="row"><div><div class="t">🟢 رایگان (معمولی)</div><div class="d">کمتر از «از» حذف می‌شود</div></div>
        <div style="display:flex;gap:6px;align-items:center"><span class="hint">از</span><input type="number" step="any" class="num" id="free_min"><span class="hint">تا</span><input type="number" step="any" class="num" id="free_max"><span class="hint unitName">Mbit/s</span></div></div>
      <div class="row"><div><div class="t">🟢 حداکثر پینگ مجاز (سقف قطع تست)</div><div class="d">پینگ بالاتر از این مقدار = وصل نشده تلقی می‌شود و تست سرعت آن بلافاصله قطع می‌شود</div></div>
        <div style="display:flex;gap:6px;align-items:center"><span class="hint">پینگ ≤</span><input type="number" step="any" min="100" class="num" id="free_ping"><span class="hint">ms</span></div></div>
      <div class="row"><div><div class="t">💎 پریمیوم</div><div class="d">از این سرعت به بالا و پینگ کمتر از حد</div></div>
        <div style="display:flex;gap:6px;align-items:center"><span class="hint">از</span><input type="number" step="any" class="num" id="prem_min"><span class="hint unitName">Mbit/s</span><span class="hint">پینگ ≤</span><input type="number" step="any" class="num" id="prem_ping"><span class="hint">ms</span></div></div>
      <div class="row"><div><div class="t">💎 سقف تعداد کانفیگ پریمیوم</div><div class="d">حداکثر این تعداد کانفیگ در بخش پریمیوم می‌ماند و فقط «بهترین‌ها» (اول سرعت، بعد پینگ) هستند؛ بقیه به بخش رایگان می‌روند</div></div>
        <div style="display:flex;gap:6px;align-items:center"><input type="number" min="0" max="1000" class="num" id="prem_cap"><span class="hint">عدد</span><button class="btn sm p" onclick="setKey('prem_cap',$('prem_cap').value,true)">ذخیره</button></div></div>
      <div class="row"><div><div class="t">📏 حجم دانلود تست سرعت</div><div class="d">بین ۰٫۰۱ تا ۱۰۰ مگابایت (بزرگ‌تر = دقیق‌تر ولی کندتر)</div></div>
        <div style="display:flex;gap:6px;align-items:center"><input type="number" step="any" class="num" id="speed_mb"><span class="hint">MB</span></div></div>
      <div style="margin:12px 0"><button class="btn p" onclick="saveTiers()">ذخیرهٔ بازه‌ها</button></div>
      <div class="row"><div><div class="t">🎯 سایت هدف (پینگ و بنچمارک)</div><div class="d">کانفیگ‌ها از طریق همین سایت تست می‌شوند</div></div>
        <select id="tgtSel" class="ltr" style="max-width:170px" onchange="setKey('target',this.value)"></select></div>
      <div class="row"><div class="t">آدرس دلخواه</div>
        <div style="display:flex;gap:6px"><input type="text" id="target_url" class="ltr" style="width:230px" placeholder="https://..."><button class="btn sm" onclick="saveTurl()">ذخیره</button></div></div>
      <div class="row"><div><div class="t">آدرس تست سرعت (اختیاری)</div><div class="d">خالی = دانلود از Cloudflare با حجم بالا</div></div>
        <div style="display:flex;gap:6px"><input type="text" id="speed_url" class="ltr" style="width:230px" placeholder="https://..."><button class="btn sm" onclick="setKey('speed_url',$('speed_url').value)">ذخیره</button></div></div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3><i></i>نام کانفیگ برای کاربر</h3>
      <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
        <input type="text" id="cfg_name" class="ltr" style="flex:1;min-width:260px" placeholder="مثلاً:  MyVPN {n}   (خالی = اسم اصلی کانفیگ)" oninput="namePrev()">
        <button class="btn p" onclick="setKey('cfg_name',$('cfg_name').value)">ذخیره</button>
        <button class="btn sm" onclick="$('cfg_name').value='';namePrev()">خالی کردن</button>
      </div>
      <div class="hint" style="margin-top:10px;display:flex;gap:6px 18px;flex-wrap:wrap"><span>متغیرها:</span>
        <span><b class="ltr">{n}</b> شمارهٔ کانفیگ برای آن کاربر</span><span><b class="ltr">{proto}</b> پروتکل</span><span><b class="ltr">{tier}</b> free یا premium</span><span><b class="ltr">{ping}</b> پینگ</span><span><b class="ltr">{speed}</b> سرعت</span><span><b class="ltr">{id}</b> شناسه</span></div>
      <div style="margin-top:8px">نمونهٔ نامی که کاربر می‌بیند: <b class="ltr" id="nameprev" style="color:var(--a2)">—</b></div>
    </div>
  </section>

  <!-- LOGS -->
  <section class="page" id="p-logs">
    <div class="tools">
      <div class="seg" id="lvl"><button data-l="ALL" class="on">همه</button><button data-l="WARNING">هشدار</button><button data-l="ERROR">خطا</button></div>
      <label class="chip" style="display:flex;gap:7px;align-items:center"><input type="checkbox" id="freeze"> ثابت کردن</label>
      <button class="btn sm d" onclick="$('term').innerHTML=''">پاک کردن</button>
    </div>
    <div class="term" id="term"></div>
  </section>

  <!-- ADD CONFIGS (COPY-PASTE) -->
  <section class="page" id="p-add">
    <div class="card" style="margin-bottom:16px">
      <h3><i></i>چسباندن دسته‌جمعی کانفیگ (کپی‌پیست)</h3>
      <div style="display:flex;gap:10px;margin-bottom:8px;flex-wrap:wrap">
        <input type="text" id="cfgtitle" style="flex:1;min-width:220px" placeholder="عنوان دلخواه برای این کپی‌پیست (اختیاری — مثلاً: کانفیگ‌های اختصاصی ۱)">
      </div>
      <textarea id="cfgtext" class="ltr" rows="7" style="width:100%;resize:vertical;font-family:Consolas,monospace;font-size:12.5px" placeholder="هر متنی که کانفیگ داخلش باشد را اینجا بچسبان، مثلاً:&#10;vless://…&#10;vmess://…&#10;trojan://… ss://…&#10;خودش لینک‌ها را بیرون می‌کشد و در لیست زیر اضافه می‌کند." oninput="countCfgs()"></textarea>
      <div class="row" style="margin-top:10px"><div><div class="t">⚙️ تست بعد از افزودن</div><div class="d">برای دکمهٔ «افزودن و تست فوری» و «استخراج مجدد»</div></div>
        <div class="seg" id="addModeSeg"><button data-v="new" onclick="setKey('add_test_mode','new')">استخراج و تست کانفیگ‌های جدید</button><button data-v="alive" onclick="setKey('add_test_mode','alive')">فقط سالم‌های آخرین تست، تست شوند</button></div></div>
      <div style="display:flex;gap:12px;align-items:center;margin-top:12px;flex-wrap:wrap">
        <button class="btn g" onclick="addCfgs(false)">➕ افزودن به لیست</button>
        <button class="btn p" onclick="addCfgs(true)">⚡ افزودن و تست فوری</button>
        <button class="btn sm d" onclick="$('cfgtext').value='';$('cfgtitle').value='';countCfgs()">پاک کردن کادر</button>
        <span class="pill"><span class="dot ok"></span><span id="cfgcount">۰ لینک پیدا شد</span></span>
      </div>
      <div class="hint" style="margin-top:10px">هر بار که کانفیگ‌ها را می‌چسبانید، مثل بخش کانال‌ها در لیست زیر قرار می‌گیرد؛ جلوی هر کپی‌پیست تعداد کانفیگ‌های <b>جدید</b> و <b>تکراری</b> نمایش داده می‌شود و می‌توانید انتخاب کنید کدام‌ها فعال باشند.</div>
    </div>
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
        <h3 style="margin:0"><i></i>لیست کپی‌پیست‌های من (<span id="pasteSummary">۰</span>)</h3>
        <div class="btns">
          <button class="btn sm g" onclick="toggleAllPastes(true)">✅ انتخاب همه</button>
          <button class="btn sm" onclick="toggleAllPastes(false)">⬜ لغو انتخاب همه</button>
          <button class="btn sm p" onclick="loadPastes()">🔄 تازه‌سازی</button>
        </div>
      </div>
      <table>
        <thead>
          <tr>
            <th style="width:90px">استخراج/تست</th>
            <th>عنوان و پیش‌نمایش کپی‌پیست</th>
            <th>آمار کانفیگ‌ها (جدید و تکراری)</th>
            <th style="width:170px;text-align:left">عملیات</th>
          </tr>
        </thead>
        <tbody id="pastesList"></tbody>
      </table>
    </div>
  </section>

  <!-- SOURCES -->
  <section class="page" id="p-src">
    <div class="card" style="margin-bottom:16px">
      <h3><i></i>افزودن منبع (کانال تلگرام و مخزن GitHub)</h3>
      <textarea id="surl" class="ltr" rows="4" style="width:100%;resize:vertical" placeholder="هر خط یک منبع — کانال‌ها و مخزن‌های گیت‌هاب را قاطی هم بنویس:&#10;@napsternetv&#10;https://t.me/s/somechannel&#10;https://github.com/user/repo"></textarea>
      <div style="display:flex;gap:12px;align-items:center;margin-top:10px"><button class="btn p" onclick="addSrc()">➕ افزودن منابع</button>
        <span class="hint">نوع (تلگرام/گیت‌هاب) خودکار تشخیص داده می‌شود. از لیست زیر می‌توانید دقیقاً انتخاب کنید از کدام کانال‌ها و منابع GitHub استخراج انجام شود یا نشود.</span></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <h3><i></i>تست بعد از استخراج از منابع</h3>
      <div class="row"><div><div class="t">⚙️ بعد از هر جمع‌آوری چه شود؟</div><div class="d">فقط وقتی دکمهٔ «جمع‌آوری» زده شود؛ حالت خودکار برنامهٔ خودش را دارد</div></div>
        <div class="seg" id="srcModeSeg"><button data-v="none" onclick="setKey('src_test_mode','none')">فقط استخراج</button><button data-v="new" onclick="setKey('src_test_mode','new')">استخراج و تست کانفیگ‌های جدید</button><button data-v="alive" onclick="setKey('src_test_mode','alive')">فقط سالم‌های آخرین تست، تست شوند</button></div></div>
    </div>
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
        <h3 style="margin:0"><i></i>لیست کانال‌ها و منابع GitHub (<span id="srcSummary">۰</span>)</h3>
        <div class="btns" style="align-items:center">
          <input type="text" id="srcFilter" placeholder="🔍 جستجو در منابع..." oninput="renderSrcRows()" style="padding:5px 10px;font-size:12.5px;width:170px">
          <button class="btn sm g" onclick="toggleAllSrcs(true,'')">✅ انتخاب همه</button>
          <button class="btn sm" onclick="toggleAllSrcs(false,'')">⬜ لغو انتخاب همه</button>
          <button class="btn sm p" onclick="onlyKindSrcs('channel')">📡 فقط کانال‌ها</button>
          <button class="btn sm v" onclick="onlyKindSrcs('github')">🐙 فقط GitHub</button>
        </div>
      </div>
      <table>
        <thead>
          <tr>
            <th style="width:90px">استخراج شود؟</th>
            <th style="width:95px">نوع</th>
            <th>آدرس کانال / منبع GitHub</th>
            <th>آمار کانفیگ‌ها (جدید و تکراری)</th>
            <th style="width:90px;text-align:left">حذف</th>
          </tr>
        </thead>
        <tbody id="srcs"></tbody>
      </table>
    </div>
  </section>

  <!-- CONFIGS -->
  <section class="page" id="p-cfg">
    <div class="tools">
      <button class="btn sm" onclick="loadCfgs()">تازه‌سازی</button>
      <div class="seg" id="cfgFilterSeg">
        <button data-g="0" class="on" onclick="setCfgFilter(false)">همهٔ کانفیگ‌های سالم</button>
        <button data-g="1" onclick="setCfgFilter(true)">✨ فقط کانفیگ‌های جمنای (<span id="cfgGemCnt">۰</span>)</button>
      </div>
      <button class="btn sm g" onclick="act('test_alive')">🟢 تست فقط سالم‌ها</button>
      <button class="btn sm g" onclick="act('test_real')" title="فقط کانفیگ‌های سالمِ فعلی را تست می‌کند و هر کدام باید سایت‌های واقعی (گوگل، یوتیوب، کلودفلر، ویکی‌پدیا) را واقعاً باز کند؛ کانفیگ‌هایی که فقط پینگ می‌دهند جدا می‌شوند">🌐 تست واقعی</button>
      <button class="btn sm p" onclick="act('test_gemini')">✨ تست جمنای</button>
      <button class="btn sm d" onclick="wipeAll()">🗑 حذف همهٔ کانفیگ‌ها</button>
      <span class="hint">۱۰۰ کانفیگ برتر — روی «کپی» بزن</span>
    </div>
    <div class="card"><table><thead><tr><th>#</th><th>پروتکل</th><th>سطح و وضعیت جمنای</th><th>پینگ</th><th>سرعت (Mbit/s)</th><th>منبع</th><th></th></tr></thead><tbody id="cfgs"></tbody></table></div>
  </section>

  <!-- USERS -->
  <section class="page" id="p-usr">
    <div class="grid g3">
      <div class="card"><h3><i></i>💎👑 فعال‌سازی دستی اشتراک (پریمیوم / لجند)</h3>
        <div style="display:grid;gap:10px">
          <div class="seg" id="grantRankSeg" style="justify-content:center">
            <button data-v="premium" class="on" onclick="setGrantRank('premium')">💎 پریمیوم (۵۰ رایگان + ۱۵ ویژه)</button>
            <button data-v="legend" onclick="setGrantRank('legend')">👑 لجند (۱۰۰ رایگان + ۴۰ ویژه)</button>
          </div>
          <input type="text" id="uid" class="ltr" placeholder="آیدی عددی کاربر (ID)">
          <input type="number" id="udays" value="30" placeholder="تعداد روز (مثلاً 30)">
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn p" style="flex:1" onclick="setGrantRank('premium');grant('premium')">💎 دادن پریمیوم به کاربر</button>
            <button class="btn g" style="flex:1" onclick="setGrantRank('legend');grant('legend')">👑 دادن لجند به کاربر</button>
          </div>
          <div style="height:1px;background:rgba(255,255,255,.08);margin:4px 0"></div>
          <label class="chip" style="display:flex;gap:7px;align-items:center"><input type="checkbox" id="gaNotify" checked> 📢 به همه پیام هم بده</label>
          <input type="number" id="gaDays" min="1" value="30" placeholder="تعداد روز برای همهٔ کاربران">
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button class="btn sm" onclick="$('gaDays').value=7">۷ روز</button>
            <button class="btn sm" onclick="$('gaDays').value=30">۳۰ روز</button>
            <button class="btn sm" onclick="$('gaDays').value=90">۹۰ روز</button>
            <button class="btn sm" onclick="$('gaDays').value=365">۳۶۵ روز</button>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn p" style="flex:1" onclick="grantAll('premium')">🎁 پریمیوم برای همه</button>
            <button class="btn g" style="flex:1" onclick="grantAll('legend')">👑 لجند برای همه</button>
          </div>
          <div class="hint">هر تعداد روز که بنویسی روی اشتراک فعلی هر نفر اضافه می‌شود.</div>
        </div></div>
      <div class="card"><h3><i></i>💳 تنظیم قیمت رنک‌ها و شماره کارت (خرید در ربات)</h3>
        <div style="display:grid;gap:10px">
          <div><div class="hint" style="margin-bottom:4px">💎 مبلغ اشتراک رنک پریمیوم (۵۰ رایگان + ۱۵ پریمیوم در روز):</div>
            <input type="text" id="prem_price" style="width:100%" placeholder="مثلاً: ۵۰,۰۰۰ تومان"></div>
          <div><div class="hint" style="margin-bottom:4px">👑 مبلغ اشتراک رنک لجند (۱۰۰ رایگان + ۴۰ پریمیوم در روز):</div>
            <input type="text" id="legend_price" style="width:100%" placeholder="مثلاً: ۹۰,۰۰۰ تومان"></div>
          <div><div class="hint" style="margin-bottom:4px">💳 شماره کارت جهت واریز:</div>
            <input type="text" id="card_number" class="ltr" style="width:100%" placeholder="6037-9975-XXXX-XXXX"></div>
          <button class="btn g" onclick="savePremInfo()">💾 ذخیره قیمت رنک‌ها و شماره کارت</button>
        </div></div>
      <div class="card"><h3><i></i>📢 پیام همگانی به کاربران</h3>
        <textarea id="bc" rows="4" style="width:100%;resize:vertical" placeholder="متن پیام به همهٔ کاربران…"></textarea>
        <div style="margin-top:10px"><button class="btn p" onclick="broadcast()">ارسال به همه</button></div></div>
    </div>
    <div class="card" style="margin-top:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h3 style="margin:0"><i></i>👑 لیست کاربران دارای اشتراک فعال (پریمیوم 💎 و لجند 👑)</h3>
        <button class="btn sm" onclick="loadPremUsers()">🔄 تازه‌سازی لیست</button>
      </div>
      <table>
        <thead>
          <tr>
            <th>آیدی کاربر (ID)</th>
            <th>نام کاربر</th>
            <th>زبان</th>
            <th>رنک اشتراک</th>
            <th>روزهای باقی‌مانده</th>
            <th>تاریخ انقضا</th>
            <th style="text-align:left">مدیریت اشتراک</th>
          </tr>
        </thead>
        <tbody id="premUsers"></tbody>
      </table>
    </div>
    <div class="card" style="margin-top:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
        <h3 style="margin:0"><i></i>🟢 لیست کاربران پلن رایگان (<span id="freeCount">۰</span>)</h3>
        <div class="btns" style="align-items:center">
          <input type="text" id="freeSearch" class="ltr" placeholder="🔍 آیدی یا نام..." oninput="clearTimeout(window._fs);window._fs=setTimeout(loadFreeUsers,300)" style="padding:5px 10px;font-size:12.5px;width:170px">
          <button class="btn sm" onclick="loadFreeUsers()">🔄 تازه‌سازی لیست</button>
        </div>
      </div>
      <table>
        <thead><tr><th>آیدی کاربر (ID)</th><th>نام کاربر</th><th>زبان</th><th>تاریخ عضویت</th><th>سهمیهٔ جایزه</th><th style="text-align:left">مدیریت اشتراک</th></tr></thead>
        <tbody id="freeUsers"></tbody>
      </table>
    </div>
  </section>
  </div>
</div>
<div id="toast"></div>

<script>
const $=id=>document.getElementById(id);
const PH={idle:"آماده",collect:"در حال جمع‌آوری",test:"در حال تست",wait:"انتظار برای چرخهٔ بعد",blocked:"مسدود شد"};
let lastLog=0, ready=false, curLvl="ALL", cache={};
const fa=n=>String(n).replace(/\d/g,d=>"۰۱۲۳۴۵۶۷۸۹"[d]);
const nf=n=>(n===null||n===undefined||n==="")?"-":(typeof n==="number"?n.toLocaleString("en-US"):n);

function toast(t,bad){const e=$("toast");e.textContent=t;e.style.borderColor=bad?"var(--bad)":"var(--line)";e.classList.add("on");clearTimeout(toast.t);toast.t=setTimeout(()=>e.classList.remove("on"),3200)}
async function call(name,...a){
  try{const r=await window.pywebview.api[name](...a); if(r&&r.msg)toast(r.msg,r.ok===false); return r}
  catch(e){toast("خطا: "+e,true)}
}
function act(k){call("action",k)}
function doStop(){call("stop")}
async function setKey(k,v,num){
  if(num){const x=parseFloat(v); if(!(x>0)){toast("یک عدد بزرگ‌تر از صفر وارد کن",true);return}}
  await call("set",k,String(v)); poll();
}
document.querySelectorAll("#tabs .tab").forEach(b=>b.onclick=()=>{
  document.querySelectorAll("#tabs .tab").forEach(x=>x.classList.toggle("on",x===b));
  document.querySelectorAll(".page").forEach(p=>p.classList.toggle("on",p.id==="p-"+b.dataset.p));
  if(b.dataset.p==="src")loadSrcs(); if(b.dataset.p==="add")loadPastes(); if(b.dataset.p==="cfg")loadCfgs(); if(b.dataset.p==="usr"){loadPremUsers();loadFreeUsers();}
  if(b.dataset.p==="logs"){const t=$("term");t.scrollTop=t.scrollHeight}
});
$("lvl").querySelectorAll("button").forEach(b=>b.onclick=()=>{
  curLvl=b.dataset.l;$("lvl").querySelectorAll("button").forEach(x=>x.classList.toggle("on",x===b));
  document.querySelectorAll("#term .l").forEach(l=>l.style.display=lvlOk(l.dataset.lv)?"":"none");
});
$("via").querySelectorAll("button").forEach(b=>b.onclick=()=>setKey("test_via",b.dataset.v));
const lvlOk=l=>curLvl==="ALL"||(curLvl==="WARNING"&&(l==="WARNING"||l==="ERROR"||l==="CRITICAL"))||(curLvl==="ERROR"&&(l==="ERROR"||l==="CRITICAL"));
[1,2,6,12,24,48].forEach(h=>{const c=document.createElement("button");c.className="chip";c.textContent=fa(h)+" ساعت";c.dataset.h=h;c.onclick=()=>setKey("window_h",h,true);$("chips").appendChild(c)});

function setVal(id,v){const e=$(id);if(document.activeElement!==e)e.value=v}
function dot(c){return `<span class="dot ${c}"></span>`}

function render(s){
  ready=s.ready; const j=s.job, st=s.settings;
  // header
  let ph=PH[j.phase]||j.phase; let dc="";
  if(!s.ready){ph="در حال اتصال به تلگرام از طریق VPN…";dc="warn"}
  else if(j.phase==="collect"||j.phase==="test")dc="run"; else if(j.phase==="blocked")dc="bad"; else if(j.phase==="wait")dc="warn"; else dc="ok";
  if(j.phase==="wait")ph+=` (${fa(Math.max(0,Math.round(j.wait_left)))} ثانیه)`;
  $("phTxt").textContent=ph;$("phDot").className="dot "+dc;
  $("phase").textContent=ph;
  const n=s.stats.net||{};
  $("netDot").className="dot "+(n.down?"bad":"ok");$("netTxt").textContent=n.down?"اینترنت قطع است":"اینترنت وصل است";
  // job
  $("jobmsg").textContent=(j.busy?("کار: "+({collect:"جمع‌آوری",test:"تست جدیدها",test_alive:"تست فقط سالم‌ها",test_real:"تست واقعی (باز شدن سایت)",test_gemini:"تست کانفیگ‌های جمنای ✨",retest:"تست همه (با مرده‌ها)",cycle:"چرخهٔ خودکار",recheck:"تست جدید + قبلی‌ها"}[j.kind]||j.kind)+"  "):"")+(j.msg||"");
  $("cnew").textContent=nf(j.c_new);
  $("cinfo").textContent=`لینک دیده‌شده: ${nf(j.c_seen)}  ·  منبع: ${nf(j.c_done)}/${nf(j.c_total)}`+(j.c_cur?`  ·  اکنون: ${j.c_cur}`:"");
  $("cpct").textContent=`${j.c_done} / ${j.c_total}`;$("cbar").style.width=(j.c_total?j.c_done*100/j.c_total:0)+"%";
  $("tpct").textContent=`${j.t_done} / ${j.t_total}`;$("tbar").style.width=(j.t_total?Math.min(100,j.t_done*100/j.t_total):0)+"%";
  $("tinfo").textContent=` · زنده ${j.t_alive} · مرده ${j.t_dead}`+(j.t_err?` · خطا ${j.t_err}`:"");$("trep").textContent=s.last_test||"";
  $("hero").classList.toggle("run",dc==="run");
  // settings
  $("mode").checked=st.mode==="auto";$("npv").checked=st.npv==="1";$("block_vpn").checked=st.block_vpn==="1";
  $("via").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===st.test_via));
  setVal("win",st.window_h);setVal("auto_every",st.auto_every);setVal("npv_dir",st.npv_dir);setVal("npv_par",st.npv_par);setVal("xray_par_top",st.xray_par);setVal("tun_check_every",st.tun_check_every||"30");setVal("tun_timeout",st.tun_timeout||"5");setVal("tun_tg_timeout",st.tun_tg_timeout||"3");
  document.querySelectorAll("#tunEvChips .chip").forEach(c=>c.classList.toggle("on",parseInt(st.tun_check_every||"30")===parseInt(c.dataset.s)));setVal("speed_par_top",st.speed_par);setVal("ping_timeout",st.ping_timeout||"4");setVal("test_delay",st.test_delay||"0");setVal("fail_new",st.fail_new||"3");setVal("fail_ok",st.fail_ok||"2");setVal("prem_price",st.prem_price||"");setVal("legend_price",st.legend_price||"");setVal("card_number",st.card_number||"");
  if($("spdPresetSeg"))$("spdPresetSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===(st.test_speed_preset||"normal")));
  if(document.activeElement!==$("cfg_name")){$("cfg_name").value=st.cfg_name||"";namePrev()}
  document.querySelectorAll("#chips .chip").forEach(c=>c.classList.toggle("on",parseFloat(st.window_h)===parseFloat(c.dataset.h)));
  const sel=$("iface");
  if(JSON.stringify(s.ifaces)!==cache.ifaces){cache.ifaces=JSON.stringify(s.ifaces);sel.innerHTML=['<option value="">پیش‌فرض</option>'].concat(s.ifaces.map(i=>`<option>${i}</option>`)).join("")}
  if(document.activeElement!==sel)sel.value=st.iface||"";
  // stats
  const S=s.stats, cards=[["کاربران",S.users],["کاربران پریمیوم 💎",S.prem_users],["کاربران لجند 👑",S.legend_users||0,"ok"],["کانفیگ رایگان",S.free,"ok"],["کانفیگ پریمیوم",S.premium,"ok"],["کانفیگ جمنای ✨",S.gemini||0,"ok"],["حذف‌شدهٔ جمنای",S.gemini_dead||0,"warn"],
    ["تست‌نشده",S.new,"warn"],["مرده (اصلی)",S.dead,"bad"],["آخرین تست",S.last],["جمع‌آوری ۱ ساعت",S.added_1h],["جمع‌آوری ۲۴ ساعت",S.added_24h],
    ["تلگرام ۲۴س",S.tg_24h],["گیت‌هاب ۲۴س",S.gh_24h],["NPV ۲۴س",S.npv_24h],["تست‌شده ۱۵ دقیقه",S.tested_15m],["زنده ۱ ساعت",S.alive_1h,"ok"],["مرده ۱ ساعت",S.dead_1h,"bad"]];
  $("stats").innerHTML=cards.map(c=>`<div class="stat"><small>${c[0]}</small><b class="${c[2]||""} ltr">${nf(c[1])}</b></div>`).join("");
  if($("gemAliveBadge"))$("gemAliveBadge").textContent=fa(S.gemini||0);
  if($("gemDeadBadge"))$("gemDeadBadge").textContent=fa(S.gemini_dead||0);
  if($("cfgGemCnt"))$("cfgGemCnt").textContent=fa(S.gemini||0);
  if($("gemini_auto"))$("gemini_auto").checked=(st.gemini_auto!=="0");
  if($("gemini_auto_top"))$("gemini_auto_top").checked=(st.gemini_auto!=="0");
  if($("gemini_test_top_n"))setVal("gemini_test_top_n",st.gemini_test_top_n||"50");
  document.querySelectorAll("#gemTopChips .chip").forEach(c=>c.classList.toggle("on",parseInt(st.gemini_test_top_n||"50")===parseInt(c.dataset.n)));
  const gMin=Math.max(1,parseInt(st.gemini_min_show||"1")||1), gCur=parseInt(S.gemini||0)||0, gVis=(gCur>=gMin);
  if($("gemini_min_show"))setVal("gemini_min_show",String(gMin));
  document.querySelectorAll("#gemMinShowChips .chip").forEach(c=>c.classList.toggle("on",gMin===parseInt(c.dataset.m)));
  if($("gemVisDot"))$("gemVisDot").className="dot "+(gVis?"ok":"bad");
  if($("gemVisTxt"))$("gemVisTxt").textContent=gVis?`نمایش در ربات: فعال (${fa(gCur)} ≥ ${fa(gMin)})`:`در ربات مخفی است (موجود: ${fa(gCur)} از حداقل ${fa(gMin)})`;
  // chart
  const mx=Math.max(1,...S.hourly);
  $("chart").innerHTML=S.hourly.map((v,i)=>`<div style="height:${Math.max(3,v*100/mx)}%" data-t="${v} · ${24-i-1} ساعت پیش"></div>`).join("");
  // paths
  {const T=s.tun||{},SF={ok:"✅ وصل به تلگرام",connecting:"⏳ در حال اتصال",checking:"🔎 بررسی گوگل (بدون VPN)",no_internet:"📵 گوگل قطع (تلاش هر ۵ثانیه)",bad:"❌ کانفیگ بعدی",no_configs:"⚠️ کانفیگ سالمی نیست",switching:"🔄 تعویض کانفیگ",error:"❌ خطا",off:"—"};
  if($("tunMsg")){$("tunMsg").textContent=T.mode==="system"?"حالت VPN سیستم فعال است":(T.msg||"—");
   const chkEv=fa(T.check_every||st.tun_check_every||30);
   const srcMode=(s.settings&&s.settings.tun_src_mode)||T.src_mode||"top5";
   const cidTxt=T.cid==="دستی"?"✍️ کانفیگ دستی":(T.cid?("#"+T.cid):"-");
   const subModeTxt=srcMode==="custom"?(T.custom_fallback?"حالت ۲ (دستی + بازگشت خودکار به حالت ۱)":"حالت ۲ (فقط کانفیگ دستی)"):"حالت ۱ (۵ برتر بنچمارک)";
   $("tunTiles").innerHTML=`<div class="tile ${T.state==="ok"?"o":"x"}"><small>وضعیت تونل</small><b>${SF[T.state]||T.state||"—"}</b><em>${subModeTxt}</em></div>`+
     `<div class="tile c"><small>کانفیگ فعال تونل</small><b class="ltr">${cidTxt}</b><em>${T.cfg_ping!=null?("پینگ بنچمارک: "+T.cfg_ping+" ms"):subModeTxt}</em></div>`+
     `<div class="tile o"><small>پینگ زنده تلگرام</small><b class="ltr">${T.ms!=null?T.ms+" ms":"-"}</b><em>آخرین بررسی: ${T.last_check||"—"}</em></div>`+
     `<div class="tile v"><small>تا تست بعدی تونل (هر ${chkEv}ث)</small><b class="ltr">${T.mode==="tunnel"?(fa(T.next_in||0)+" ثانیه"):"—"}</b><em>رد شده این دور: ${T.tried||0}</em></div>`;
   $("tgViaSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===((s.settings&&s.settings.tg_via)||"tunnel")));
   if($("tunSrcModeSeg"))$("tunSrcModeSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===srcMode));
   if($("tun_custom_fallback"))$("tun_custom_fallback").checked=((s.settings&&s.settings.tun_custom_fallback)!=="0");
   if($("tun_custom_link"))setVal("tun_custom_link",(s.settings&&s.settings.tun_custom_link)||"");}
  if($("trafficTable")&&Array.isArray(s.traffic)){
    $("trafficTable").innerHTML=s.traffic.map(r=>`<tr><td><b>${r.icon||""} ${esc(r.title)}</b></td><td><span dir="auto">${esc(r.via)}</span></td><td><small>${esc(r.mode)}</small></td><td class="ltr"><small>${esc(r.dest)}</small></td><td><b>${esc(r.status)}</b></td></tr>`).join("");
  }}
  const P=s.paths;
  $("paths").innerHTML=[
    [P.collect_ok?"ok":"bad",P.collect_ok?"جمع‌آوری (t.me و گیت‌هاب) از VPN کامپیوتر":"جمع‌آوری (t.me و گیت‌هاب)",P.collect_ok?P.collect:"VPN پیدا نشد — VPN را روشن کن یا PROXY را در .env بگذار"],
    ["ok","اتصال خود بات به تلگرام",P.bot||"مستقیم"],
    [P.test_ok===true?"ok":P.test_ok===false?"bad":"warn","بنچمارک کانفیگ‌ها",P.test_text],
    [P.user==="ready"?"ok":P.user==="off"?"":"bad","اکانت تلگرام (برای گروه‌ها)",P.user==="off"?"خاموش — login_tg.py را اجرا کن":P.user]
  ].map(r=>`<div class="path">${dot(r[0])}<div><b>${r[1]}</b><span dir="auto">${r[2]}</span></div></div>`).join("");
  // logs
  if(!$("freeze").checked&&s.logs.length){
    const t=$("term"), bottom=t.scrollTop+t.clientHeight>=t.scrollHeight-40, f=document.createDocumentFragment();
    for(const l of s.logs){const d=document.createElement("span");d.className="l";d.dataset.lv=l.lvl;d.style.display=lvlOk(l.lvl)?"":"none";
      d.innerHTML=`<span class="t">${l.t}</span>  <span class="${l.lvl}">${l.lvl.padEnd(7," ")}  ${esc(l.msg)}</span>`;f.appendChild(d);lastLog=l.id}
    t.appendChild(f);while(t.children.length>1500)t.removeChild(t.firstChild);
    if(bottom)t.scrollTop=t.scrollHeight;
  }else if(s.logs.length){lastLog=s.logs[s.logs.length-1].id}
  renderNpv(s);
  renderExtra(s);
}
const esc=s=>String(s).replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));

async function poll(){
  try{const s=await window.pywebview.api.state(lastLog);render(s)}catch(e){}
}
let _allSrcs=[];
async function loadSrcs(){
  _allSrcs=(await window.pywebview.api.sources())||[];
  renderSrcRows();
}
function renderSrcRows(){
  const q=(($("srcFilter")&&$("srcFilter").value)||"").trim().toLowerCase();
  const r=_allSrcs.filter(x=>!q||String(x.url).toLowerCase().includes(q)||String(x.kind).toLowerCase().includes(q));
  const enCnt=_allSrcs.filter(x=>x.enabled).length;
  if($("srcSummary"))$("srcSummary").textContent=`${fa(enCnt)} فعال از ${fa(_allSrcs.length)} منبع`;
  $("srcs").innerHTML=r.length?r.map(x=>{
    const nw=x.new_cnt||0, dp=x.dup_cnt||0, lnk=x.links_cnt||(nw+dp);
    const stHtml=x.stat?`<div class="hint" style="margin-top:3px">${x.stat.ok?"✅ وصل":"❌ عدم اتصال"} · ${x.stat.msgs||0} پیام بررسی‌شده</div>`:"";
    return `<tr style="${x.enabled?"":"opacity:.55"}">
      <td><div class="sw"><input type="checkbox" id="sw_s_${x.id}" ${x.enabled?"checked":""} onchange="toggleSrc(${x.id},this.checked)"><label for="sw_s_${x.id}"></label></div></td>
      <td><span class="tag ${x.kind==="channel"?"free":"premium"}">${x.kind==="channel"?"📡 کانال":"🐙 گیت‌هاب"}</span></td>
      <td class="ltr"><b>${esc(x.url)}</b>${stHtml}</td>
      <td>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <span class="tag free">🆕 جدید: <b class="ltr">${nf(nw)}</b></span>
          <span class="tag" style="background:rgba(251,191,36,.16);color:var(--warn)">♻️ تکراری: <b class="ltr">${nf(dp)}</b></span>
          <span class="tag" style="background:rgba(255,255,255,.07)">🔗 کل لینک: <b class="ltr">${nf(lnk)}</b></span>
          <span class="tag premium">📦 در دیتابیس: <b class="ltr">${nf(x.total_db||0)}</b> (سالم: <b class="ltr">${nf(x.alive_db||0)}</b>)</span>
        </div>
      </td>
      <td style="text-align:left"><button class="btn sm d" onclick="delSrc(${x.id})">🗑 حذف</button></td>
    </tr>`;
  }).join(""):'<tr><td colspan="5" class="empty">منبعی پیدا نشد</td></tr>';
}
async function toggleSrc(id,en){await call("toggle_source",id,en);loadSrcs()}
async function toggleAllSrcs(en,kind){await call("toggle_all_sources",en,kind||"");loadSrcs()}
async function onlyKindSrcs(kind){
  await window.pywebview.api.toggle_all_sources(false,"");
  await call("toggle_all_sources",true,kind);
  loadSrcs();
}
async function addSrc(){const r=await call("add_sources",$("surl").value);if(r&&r.ok){$("surl").value="";loadSrcs()}}

const LINKRE=/(?:vless|vmess|trojan|ss):\/\/[^\s<>"'`]+/gi;
function countCfgs(){const n=($("cfgtext").value.match(LINKRE)||[]).length;$("cfgcount").textContent=fa(n)+" لینک پیدا شد"}
async function addCfgs(test){
  const r=await call("add_configs",$("cfgtext").value,test,$("cfgtitle")?$("cfgtitle").value:"");
  if(r&&r.ok){$("cfgtext").value="";if($("cfgtitle"))$("cfgtitle").value="";countCfgs();loadPastes()}
}
async function loadPastes(){
  const r=(await window.pywebview.api.pastes())||[];
  const enCnt=r.filter(x=>x.enabled).length;
  if($("pasteSummary"))$("pasteSummary").textContent=`${fa(enCnt)} فعال از ${fa(r.length)} مورد`;
  $("pastesList").innerHTML=r.length?r.map(x=>`<tr style="${x.enabled?"":"opacity:.55"}">
    <td><div class="sw"><input type="checkbox" id="sw_p_${x.id}" ${x.enabled?"checked":""} onchange="togglePaste(${x.id},this.checked)"><label for="sw_p_${x.id}"></label></div></td>
    <td>
      <b>${esc(x.title||("کپی‌پیست #"+x.id))}</b>
      <div class="hint ltr" style="margin-top:3px;max-width:430px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(x.preview||"")}</div>
    </td>
    <td>
      <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
        <span class="tag free">🆕 جدید: <b class="ltr">${nf(x.new_cnt||0)}</b></span>
        <span class="tag" style="background:rgba(251,191,36,.16);color:var(--warn)">♻️ تکراری: <b class="ltr">${nf(x.dup_cnt||0)}</b></span>
        <span class="tag" style="background:rgba(255,255,255,.07)">🔗 کل لینک: <b class="ltr">${nf(x.links_cnt||0)}</b></span>
        <span class="tag premium">🟢 سالم فعلی: <b class="ltr">${nf(x.alive_db||0)}</b></span>
      </div>
    </td>
    <td style="text-align:left">
      <div style="display:flex;gap:6px;justify-content:flex-end">
        <button class="btn sm p" onclick="reingestPaste(${x.id},true)" title="استخراج و تست مجدد این کپی‌پیست">🔄 تست</button>
        <button class="btn sm d" onclick="delPaste(${x.id})">🗑 حذف</button>
      </div>
    </td>
  </tr>`).join(""):'<tr><td colspan="4" class="empty">هنوز کپی‌پیستی ثبت نشده است</td></tr>';
}
async function togglePaste(id,en){await call("toggle_paste",id,en);loadPastes()}
async function toggleAllPastes(en){await call("toggle_all_pastes",en);loadPastes()}
async function delPaste(id){await call("del_paste",id);loadPastes()}
async function reingestPaste(id,test){await call("reingest_paste",id,test);loadPastes()}

async function setSpeedPreset(p){await call("set_test_speed_preset",p);poll()}
async function saveSpeedFine(){
  const xp=parseInt($("xray_par_top").value)||12, pt=parseFloat($("ping_timeout").value)||4, td=parseFloat($("test_delay").value)||0;
  await call("set","xray_par",String(Math.min(64,Math.max(1,xp))));
  await call("set","speed_par",String(Math.min(64,Math.max(1,parseInt($("speed_par_top").value)||1))));
  await call("set","ping_timeout",String(Math.min(15,Math.max(1,pt))));
  await call("set","test_delay",String(Math.min(10,Math.max(0,td))));
  toast("تنظیمات سرعت تست ذخیره شد");poll();
}
async function saveFailThresholds(){
  const fn=parseInt($("fail_new").value)||3, fo=parseInt($("fail_ok").value)||2;
  await call("set","fail_new",String(Math.max(1,fn)));
  await call("set","fail_ok",String(Math.max(1,fo)));
  toast("تعداد دفعات خطا برای حذف کانفیگ ذخیره شد");poll();
}
let _grantRank="premium";
function setGrantRank(rk){
  _grantRank=rk;
  if($("grantRankSeg"))$("grantRankSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===rk));
}
async function savePremInfo(){
  await call("set","prem_price",$("prem_price").value.trim()||"50,000 تومان");
  await call("set","legend_price",$("legend_price").value.trim()||"90,000 تومان");
  await call("set","card_number",$("card_number").value.trim());
  toast("قیمت رنک‌های پریمیوم و لجند و شماره کارت ذخیره شد");poll();
}
async function loadPremUsers(){
  const r=(await window.pywebview.api.premium_users())||[];
  $("premUsers").innerHTML=r.length?r.map(u=>`<tr>
    <td class="ltr"><code style="cursor:pointer;color:var(--a2)" title="کلیک = کپی آیدی" onclick="copyId('${u.id}')">${u.id}</code></td>
    <td><b>${esc(u.name)}</b></td>
    <td>${u.lang==="en"?"🇬🇧 EN":"🇮🇷 FA"}</td>
    <td><span class="tag ${u.rank==="legend"?"free":"premium"}">${esc(u.rank_fa||(u.rank==="legend"?"👑 لجند":"💎 پریمیوم"))}</span></td>
    <td><span class="tag premium">${fa(u.days)} روز باقی‌مانده</span></td>
    <td class="ltr">${esc(u.exp)}</td>
    <td style="text-align:left">
      <div style="display:flex;gap:6px;justify-content:flex-end">
        <button class="btn sm p" onclick="$('uid').value='${u.id}';$('udays').value='30';setGrantRank('premium');grant('premium')">+۳۰ روز 💎</button>
        <button class="btn sm g" onclick="$('uid').value='${u.id}';$('udays').value='30';setGrantRank('legend');grant('legend')">+۳۰ روز 👑</button>
        <button class="btn sm d" onclick="revokePrem('${u.id}')">لغو اشتراک</button>
      </div>
    </td>
  </tr>`).join(""):'<tr><td colspan="7" class="empty">در حال حاضر هیچ کاربری اشتراک پریمیوم یا لجند فعال ندارد</td></tr>';
}
async function saveTunCustom(){
  const link=($("tun_custom_link")&&$("tun_custom_link").value||"").trim();
  const fb=$("tun_custom_fallback")?$("tun_custom_fallback").checked:true;
  await call("set_tun_custom",link,fb);
  poll();
}
async function copyTunCfg(){
  const r=await window.pywebview.api.tun_link();
  if(!r||!r.ok){toast((r&&r.msg)||"خطا",true);return}
  try{await navigator.clipboard.writeText(r.link)}catch(e){const a=document.createElement("textarea");a.value=r.link;document.body.appendChild(a);a.select();document.execCommand("copy");a.remove()}
  toast(r.msg);
}
async function copyId(id){
  try{await navigator.clipboard.writeText(String(id))}catch(e){const a=document.createElement("textarea");a.value=String(id);document.body.appendChild(a);a.select();document.execCommand("copy");a.remove()}
  if($("uid"))$("uid").value=String(id);
  toast("آیدی "+id+" کپی شد");
}
async function loadFreeUsers(){
  const r=(await window.pywebview.api.free_users(($("freeSearch")&&$("freeSearch").value)||""))||{total:0,rows:[]};
  if($("freeCount"))$("freeCount").textContent=fa(r.total)+(r.total>r.rows.length?" (نمایش "+fa(r.rows.length)+" مورد آخر)":"");
  $("freeUsers").innerHTML=r.rows.length?r.rows.map(u=>`<tr>
    <td class="ltr"><code style="cursor:pointer;color:var(--a2)" title="کلیک = کپی آیدی" onclick="copyId('${u.id}')">${u.id}</code></td>
    <td><b>${esc(u.name)}</b></td>
    <td>${u.lang==="en"?"🇬🇧 EN":"🇮🇷 FA"}</td>
    <td class="ltr">${esc(u.joined)}</td>
    <td class="ltr">${nf(u.bonus)}</td>
    <td style="text-align:left"><div style="display:flex;gap:6px;justify-content:flex-end"><button class="btn sm p" onclick="$('uid').value='${u.id}';$('udays').value='30';setGrantRank('premium');grant('premium')">+۳۰ روز پریمیوم 💎</button><button class="btn sm g" onclick="$('uid').value='${u.id}';$('udays').value='30';setGrantRank('legend');grant('legend')">+۳۰ روز لجند 👑</button></div></td>
  </tr>`).join(""):'<tr><td colspan="6" class="empty">کاربر رایگانی پیدا نشد</td></tr>';
}
async function revokePrem(uid){
  if(!confirm("اشتراک پریمیوم این کاربر لغو شود؟"))return;
  await call("revoke_premium",uid);loadPremUsers();loadFreeUsers();poll();
}
function namePrev(){const t=$("cfg_name").value.trim();
  $("nameprev").textContent=t?t.replace(/\{n\}/g,"1").replace(/\{proto\}/g,"vless").replace(/\{tier\}/g,"free").replace(/\{ping\}/g,"120").replace(/\{speed\}/g,"35").replace(/\{id\}/g,"42"):"(اسم اصلی کانفیگ — بدون تغییر)"}
async function wipeAll(){
  if(!confirm("همهٔ کانفیگ‌ها (رایگان، پریمیوم، مرده، تست‌نشده) حذف شوند؟ این کار برگشت ندارد."))return;
  await call("wipe");loadCfgs();poll();
}
async function delSrc(id){await call("del_source",id);loadSrcs()}
let links={}, _onlyGemini=false;
function setCfgFilter(onlyG){
  _onlyGemini=!!onlyG;
  if($("cfgFilterSeg"))$("cfgFilterSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",(b.dataset.g==="1")===_onlyGemini));
  loadCfgs();
}
async function loadCfgs(){
  const r=await window.pywebview.api.configs(_onlyGemini); links={};
  $("cfgs").innerHTML=r.length?r.map(x=>{links[x.id]=x.link;
    const okBadge=x.fails>0?`<span class="tag" style="background:rgba(251,191,36,.16);color:var(--warn);margin-right:4px" title="در بنچمارک قبلی سالم بوده ولی در تست آخر خطا خورده">⚠️ سالمِ بنچمارک قبل (خطا: ${x.fails})</span>`:(x.is_latest_bench?`<span class="tag free" style="margin-right:4px">🔥 سالم در بنچمارک آخر</span>`:`<span class="tag" style="background:rgba(34,211,238,.15);color:var(--a2);margin-right:4px">✅ سالم در بنچمارک قبلی</span>`);
    const gemBadge=x.is_gemini?`<span class="tag" style="background:rgba(236,72,153,.2);color:#f472b6;margin-right:4px">✨ جمنای (${x.gemini_ping||x.ping||"—"} ms)</span>`:(x.gf===1?`<span class="tag" style="background:rgba(251,191,36,.14);color:var(--warn);margin-right:4px">جمنای: ۱ خطا</span>`:"");
    return `<tr><td>${x.id}</td><td class="ltr">${x.proto}</td><td><span class="tag ${x.status}">${x.status==="premium"?"پریمیوم":"رایگان"}</span> ${okBadge}${gemBadge}</td><td class="ltr">${nf(x.ping)}</td><td class="ltr">${nf(x.speed)}</td><td class="ltr" style="color:var(--muted)">${esc(x.source||"")}</td><td style="text-align:left"><button class="btn sm" onclick="copyCfg(${x.id})">کپی</button></td></tr>`}).join(""):'<tr><td colspan="7" class="empty">هنوز کانفیگ سالمی در این بخش نیست</td></tr>';
}
async function copyCfg(id){
  const t=links[id];
  try{await navigator.clipboard.writeText(t)}catch(e){const a=document.createElement("textarea");a.value=t;document.body.appendChild(a);a.select();document.execCommand("copy");a.remove()}
  toast("لینک کپی شد");
}
async function grant(rk){
  const rank=rk||_grantRank||"premium";
  const r=await call("grant",$("uid").value,$("udays").value,rank);
  loadPremUsers();loadFreeUsers();poll();
}
async function grantAll(rk){
  const rank=rk||_grantRank||"premium";
  const rLabel=rank==="legend"?"لجند 👑":"پریمیوم 💎";
  const d=parseInt(($("gaDays").value||"").trim(),10);
  if(!d||d<1){toast("اول تعداد روز را بنویس",true);return}
  if(!confirm("به «همهٔ کاربران» "+d+" روز اشتراک "+rLabel+" داده شود؟"))return;
  await call("grant_all",d,$("gaNotify").checked,rank);
  loadPremUsers();loadFreeUsers();poll();
}
async function broadcast(){const r=await call("broadcast",$("bc").value);if(r&&r.ok)$("bc").value=""}


function renderNpv(s){
  const N=(s.stats&&s.stats.npv)||{files:0,ok:0,fail:0,links:0,new:0,run:{}}, R=N.run||{};
  const t=(cls,lab,v,sub)=>`<div class="tile ${cls}"><small>${lab}</small><b class="ltr">${nf(v)}</b><em>${sub||"&nbsp;"}</em></div>`;
  $("npvTiles").innerHTML=t("c","فایل NPV جمع‌شده",N.files,`این دور: +${nf(R.files||0)} · ۲۴ ساعت: ${nf(N.files_24h||0)}`)+
    t("o","تبدیل موفق",N.ok,`این دور: +${nf(R.ok||0)}`)+t("x","تبدیل ناموفق",N.fail,`قفل‌شده یا فرمت ناشناخته`)+
    t("v","لینک درآمده از NPV",N.links,`این دور: +${nf(R.links||0)}`)+t("","کانفیگ جدید از NPV",N.new,`این دور: +${nf(R.new||0)}`)+
    (R.seen?t("x","دیده‌شده ولی دانلود نشد",R.seen,"اکانت تلگرام وصل نیست — login_tg.py"):"");
  const H=N.h1||{files:0,ok:0,fail:0,links:0,new:0};
  $("npvTiles1h").innerHTML=t("c","فایل پردازش‌شده",H.files)+t("o","تبدیل موفق",H.ok)+t("x","تبدیل ناموفق",H.fail)+t("v","لینک درآمده",H.links)+t("","کانفیگ جدید",H.new);
  const L=s.npv_recent||[];
  $("npvRecent").innerHTML=L.length?`<div style="max-height:210px;overflow:auto"><table><thead><tr><th>فایل</th><th>منبع</th><th>نتیجه</th><th>لینک</th><th>جدید</th><th>زمان</th></tr></thead><tbody>`+
    L.map(x=>`<tr><td class="ltr">${esc(x.name)}</td><td class="ltr">${esc(x.source)}</td><td>${x.ok?"✅ موفق":"❌ ناموفق"}</td><td class="ltr">${x.links}</td><td class="ltr">${x.new}</td><td class="ltr">${new Date(x.t*1000).toLocaleTimeString("en-GB")}</td></tr>`).join("")+`</tbody></table></div>`:
    `<div class="hint">هنوز فایل NPV پردازش نشده — از ایمپورت چت، ارسال فایل به بات یا اکانت تلگرام (کانال/گروه) استفاده کن.</div>`;
  // import page
  const I=s.imp||{}, run=I.state==="running";
  $("impBar").style.width=(I.total?Math.min(100,I.done*100/I.total):(I.state==="done"?100:0))+"%";
  $("impMsg").textContent=I.state==="running"?("در حال کار… "+(I.msg||"")):I.state==="done"?("تمام شد. "+(I.note||"")):I.state==="error"?("خطا: "+(I.msg||"")):"هنوز ایمپورتی انجام نشده";
  if(I.state&&I.state!=="idle"){
    const t2=(cls,lab,v)=>`<div class="tile ${cls}"><small>${lab}</small><b class="ltr">${nf(v||0)}</b></div>`;
    $("impTiles").innerHTML=t2("","فایل خوانده‌شده",I.files)+t2("","پیام",I.msgs)+t2("c","لینک پیدا شد",I.links)+t2("o","کانفیگ جدید",I.new)+
      t2("v","دوباره در صف تست",I.revived)+t2("","تکراری",I.dup)+t2("c","فایل NPV",I.npv_files)+t2("o","NPV موفق",I.npv_ok)+t2("x","NPV ناموفق",I.npv_fail)+
      (I.npv_missing?t2("x","NPV دانلودنشده در اکسپورت",I.npv_missing):"");
  }
}
const dz=document.getElementById("dz");
["dragenter","dragover"].forEach(ev=>dz.addEventListener(ev,e=>{e.preventDefault();dz.classList.add("hot")}));
["dragleave","drop"].forEach(ev=>dz.addEventListener(ev,e=>{e.preventDefault();dz.classList.remove("hot")}));
dz.addEventListener("drop",e=>{
  const p=[...(e.dataTransfer.files||[])].map(f=>f.pywebviewFullPath||"").filter(Boolean);
  if(p.length)call("import_paths",p.join("\n"),$("imp_test").checked);
  else toast("این نسخه مسیر فایل را هنگام کشیدن نمی‌دهد — از دکمه‌های انتخاب استفاده کن",true);
});
function renderExtra(s){
  const un=s.unit||["Mbit/s",1], UN=un[0], DIV=un[1], st=s.settings;
  window.DIV=DIV;
  const dv=v=>{const x=parseFloat(v)/DIV;return isNaN(x)?v:String(+x.toFixed(3))};
  document.querySelectorAll(".unitName").forEach(e=>e.textContent=UN);
  $("unitSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===st.unit));
  setVal("free_min",dv(st.free_min));setVal("free_max",dv(st.free_max));setVal("prem_min",dv(st.prem_min));setVal("prem_ping",st.prem_ping);setVal("prem_cap",st.prem_cap||"40");setVal("free_ping",st.free_ping);$("modeSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===(st.test_mode||"both")));
  if($("deliver_test"))$("deliver_test").checked=(st.deliver_test==="1");
  if($("deliver_test_cnt"))setVal("deliver_test_cnt",st.deliver_test_cnt||"3");
  if($("delivCntRow"))$("delivCntRow").style.opacity=(st.deliver_test==="1")?"1":"0.5";
  if($("gemini_deliver_test"))$("gemini_deliver_test").checked=(st.gemini_deliver_test!=="0");
  if($("gemini_deliver_rounds"))setVal("gemini_deliver_rounds",st.gemini_deliver_rounds||"2");
  if($("gemini_rounds"))setVal("gemini_rounds",st.gemini_rounds||"3");
  if($("gemini_ok_cc"))setVal("gemini_ok_cc",st.gemini_ok_cc||"");
  if($("gemDelivRow"))$("gemDelivRow").style.opacity=(st.gemini_deliver_test!=="0")?"1":"0.5";
  if($("gemini_dl"))$("gemini_dl").checked=(st.gemini_dl!=="0");
  if($("gemini_dl_mb"))setVal("gemini_dl_mb",st.gemini_dl_mb||"0.1");
  if($("gemini_dl_timeout"))setVal("gemini_dl_timeout",st.gemini_dl_timeout||"15");
  document.querySelectorAll("#gemDlChips .chip").forEach(c=>c.classList.toggle("on",parseFloat(st.gemini_dl_mb||"0.1")===parseFloat(c.dataset.g)));
  if($("gemDlRow"))$("gemDlRow").style.opacity=(st.gemini_dl!=="0")?"1":"0.5";
  document.querySelectorAll("#delivChips .chip").forEach(c=>c.classList.toggle("on",parseInt(st.deliver_test_cnt||"3")===parseInt(c.dataset.c)));
  [["addModeSeg",st.add_test_mode||"new"],["srcModeSeg",st.src_test_mode||"none"]].forEach(([id,v])=>{const e=$(id);if(e)e.querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===v))});
  $("srcSeg").querySelectorAll("button").forEach(b=>b.classList.toggle("on",b.dataset.v===(st.test_src||"all")));
  setVal("speed_mb",st.speed_mb);setVal("target_url",st.target_url);setVal("speed_url",st.speed_url);
  const sel=$("tgtSel"), opts=(s.targets||[]).concat([["custom","Custom"]]), sig=JSON.stringify(opts);
  if(cache.tg!==sig){cache.tg=sig;sel.innerHTML=opts.map(o=>`<option value="${o[0]}">${esc(o[1])}</option>`).join("")}
  if(document.activeElement!==sel)sel.value=st.target;
  const R=s.report||{}, T=R.test, sg=JSON.stringify([T,R.collect,s.srcs]);
  if(cache.rep===sg)return; cache.rep=sg;
  if(T){
    const em={connect:"❌",slow:"🐌",free:"🟢",premium:"💎",out:"⚪️"};
    $("repT").innerHTML=`<div class="hint" style="margin-bottom:8px">هدف: <b>${esc(T.target)}</b> · دانلود: ${esc(T.size)} · ${nf(T.n)} تست‌شده · ${T.secs} ثانیه · ${T.when}</div>
    <table><thead><tr><th>دسته</th><th>تعداد</th><th>پینگ میانگین</th><th>سرعت میانگین (${esc(T.unit)})</th></tr></thead><tbody>`+
    T.rows.map(r=>`<tr><td>${em[r.key]||""} ${r.label}<br><small class="ltr">${esc(r.note||"")}</small></td><td class="ltr">${nf(r.n)}</td><td class="ltr">${r.ping===null?"-":r.ping+" ms"}</td><td class="ltr">${r.speed===null?"-":r.speed}</td></tr>`).join("")+`</tbody></table>`;
  }
  const L=s.srcs||[], C=R.collect;
  if(L.length){
    const ok=L.filter(x=>x.ok).length, kd={channel:"کانال",group:"گروه",private:"پی‌وی",github:"گیت‌هاب","channel/group":"کانال/گروه"};
    $("repC").innerHTML=`<div class="hint" style="margin-bottom:8px">✅ وصل شد <b>${ok}</b> · ❌ وصل نشد <b>${L.length-ok}</b>`+(C?` · لینک دیده‌شده ${nf(C.seen)} · جدید ${nf(C.new)} · تکراری ${nf(Math.max(0,(C.seen||0)-(C.new||0)))}`:"")+`</div>
    <div style="max-height:300px;overflow:auto"><table><thead><tr><th>منبع</th><th>نوع</th><th>پیام</th><th>لینک</th><th>🆕 جدید</th><th>♻️ تکراری</th><th>کل (زنده)</th><th>نوع · پنجره</th></tr></thead><tbody>`+
    L.map(x=>`<tr><td class="ltr">${x.ok?"✅":"❌"} ${esc(x.name)}${x.ok?"":"<br><small>"+esc(x.note||"وصل نشد")+"</small>"}</td><td>${kd[x.kind]||x.kind}</td><td class="ltr">${x.msgs}</td><td class="ltr">${x.links}</td><td class="ltr" style="color:var(--ok)"><b>${x.new}</b></td><td class="ltr" style="color:var(--warn)"><b>${x.dup!==undefined?x.dup:Math.max(0,(x.links||0)-(x.new||0))}</b></td><td class="ltr">${x.total||0} (${x.alive||0})</td><td class="ltr"><small>${Object.entries(x.types||{}).map(([k,v])=>k+" "+v).join(" · ")}<br>${x.win||0} (${x.win_alive||0})</small></td></tr>`).join("")+`</tbody></table></div>`;
  }
}
async function saveTiers(){
  const d=window.DIV||1, g=id=>parseFloat($(id).value);
  const a=g("free_min"),b=g("free_max"),c=g("prem_min"),p=g("prem_ping"),fp=g("free_ping")||0,m=g("speed_mb");
  if([a,b,c,m].some(x=>!(x>0))){toast("سرعت‌ها و حجم تست باید بزرگ‌تر از صفر باشند",true);return}
  if([p,fp].some(x=>isNaN(x)||x<0)){toast("پینگ نمی‌تواند منفی باشد (۰ = بدون محدودیت)",true);return}
  if(a>=b){toast("«از» رایگان باید کمتر از «تا» باشد",true);return}
  for(const [k,v] of [["free_min",a*d],["free_max",b*d],["prem_min",c*d],["prem_ping",p],["free_ping",fp],["speed_mb",Math.min(Math.max(m,0.01),100)]])await call("set",k,String(+v.toFixed(4)));
  toast("بازه‌ها ذخیره شد");poll();
}
async function saveTurl(){
  const u=$("target_url").value.trim();
  if(!u.startsWith("http")){toast("آدرس باید با http شروع شود",true);return}
  await call("set","target_url",u);await setKey("target","custom");
}

window.addEventListener("pywebviewready",()=>{poll();setInterval(poll,800)});
</script>
</body>
</html>
"""