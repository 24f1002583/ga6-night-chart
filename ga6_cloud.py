"""Runs the GA6 watcher on GitHub Actions, so no laptop is needed.
One run polls for ~5h40m and exits; the cron schedule in watch.yml starts the next run.
Optional phone alerts through a Telegram BOT (BotFather): set secrets TG_BOT_TOKEN and TG_BOT_CHAT_ID."""
import asyncio
import datetime
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import ga6
from tools import scrub, secret_values

RUN_SECONDS = int(os.getenv("RUN_SECONDS", "20400"))
STOP_AFTER = os.getenv("GA6_STOP_AFTER", "").strip()      # e.g. 2026-12-20T18:30:00Z (optional)


def tg_send(text):
    tok, chat = os.getenv("TG_BOT_TOKEN", "").strip(), os.getenv("TG_BOT_CHAT_ID", "").strip()
    if not tok or not chat:
        return
    base = os.getenv("TELEGRAM_API", "https://api.telegram.org").rstrip("/")
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:3500]}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(f"{base}/bot{tok}/sendMessage", data=data), timeout=15).read()
    except Exception as e:  # noqa: BLE001
        print("phone alert failed:", type(e).__name__, flush=True)    # never print e: it could echo the URL


async def notify(text):
    text = scrub(text)
    print(time.strftime("%H:%M:%S"), "|", text, flush=True)
    await asyncio.to_thread(tg_send, "GA6 (cloud): " + text)


def poll_line(text):
    print(time.strftime("%H:%M:%S"), "|", scrub(text), flush=True)      # one short line per check, so you can see it is alive


async def ticker(state):
    while True:
        await asyncio.sleep(600)
        print(time.strftime("%H:%M:%S"), "| still polling:", state.get("ga6"), flush=True)


async def watch_done(state):
    while not state.get("done"):
        await asyncio.sleep(20)
    await notify("Score is 1: full mark recorded. Stopping this run.")


async def main():
    c = ga6.cfg()
    if not c:
        print("GA6_URL secret is missing or has no email/quizSign. Add it under Settings > Secrets > Actions.", flush=True)
        sys.exit(2)
    for v in secret_values():                      # hide every form of every secret in the public log
        if v and "\n" not in v:
            print(f"::add-mask::{v}", flush=True)
    if STOP_AFTER:
        end = datetime.datetime.fromisoformat(STOP_AFTER.replace("Z", "+00:00"))
        if datetime.datetime.now(datetime.timezone.utc) > end:
            print("Past GA6_STOP_AFTER, nothing to do.", flush=True)
            return
    if os.getenv("SKIP_BROWSER_INSTALL") != "1":   # installs the browser in the background; polling starts at once
        ga6.INSTALL_PROC = subprocess.Popen([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"])
    state = {"paused": False}
    tasks = [asyncio.create_task(ga6.ga6_loop(notify, state, on_poll=poll_line)), asyncio.create_task(watch_done(state)),
             asyncio.create_task(ticker(state)), asyncio.create_task(asyncio.sleep(RUN_SECONDS))]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()
    for t in done:
        if t.exception():
            raise t.exception()
    print("Run finished. The next scheduled run continues watching.", flush=True)

asyncio.run(main())
