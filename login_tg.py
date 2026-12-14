# -*- coding: utf-8 -*-
"""One-time login of YOUR Telegram account so the bot can read groups / channels without web preview.
Run:  python login_tg.py      (turn your VPN on first)
Get api_id + api_hash at https://my.telegram.org -> API development tools."""
import asyncio, getpass, os
from urllib.parse import urlparse
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def save_env(k, v):
    txt = open(".env", encoding="utf-8").read() if os.path.exists(".env") else ""
    lines = [l for l in txt.splitlines() if not l.startswith(k + "=")]
    lines.append(f"{k}={v}")
    open(".env", "w", encoding="utf-8").write("\n".join(lines) + "\n")


api_id = os.getenv("TG_API_ID", "").strip() or input("api_id: ").strip()
api_hash = os.getenv("TG_API_HASH", "").strip() or input("api_hash: ").strip()
save_env("TG_API_ID", api_id)
save_env("TG_API_HASH", api_hash)
SESSION = os.getenv("TG_SESSION", "user").strip() or "user"

cands = [os.getenv("PROXY", "").strip()] + [f"socks5://127.0.0.1:{p}" for p in (10808, 10809, 7890, 2080, 1080)] + [""]


async def main():
    from telethon import TelegramClient
    client = None
    for px in dict.fromkeys(cands):
        proxy = None
        if px:
            u = urlparse(px)
            proxy = ("http" if u.scheme.startswith("http") else "socks5", u.hostname, u.port)
        c = TelegramClient(SESSION, int(api_id), api_hash, proxy=proxy)
        try:
            await asyncio.wait_for(c.connect(), 15)
            client = c
            print("connected via", px or "direct")
            break
        except Exception as e:
            print("  no luck via", px or "direct", "-", type(e).__name__)
            try:
                await c.disconnect()
            except Exception:
                pass
    if client is None:
        print("Cannot reach Telegram. Turn your VPN on (or set PROXY=socks5://127.0.0.1:PORT in .env) and retry.")
        return
    if not await client.is_user_authorized():
        phone = input("Phone number with country code (e.g. +98912...): ").strip()
        await client.send_code_request(phone)
        code = input("Code Telegram sent you: ").strip()
        try:
            await client.sign_in(phone, code)
        except Exception as e:
            if type(e).__name__ == "SessionPasswordNeededError":
                await client.sign_in(password=getpass.getpass("2-step password: "))
            else:
                raise
    me = await client.get_me()
    print("Logged in as", me.first_name, "- done. Restart the bot (bash run.sh).")
    await client.disconnect()


asyncio.run(main())
