"""IG8[PRE RELEASE] - control your Windows PC from a private IG8[PRE RELEASE] bot."""
import asyncio
import ctypes
import functools
import json
import logging
import os
import platform
import re
import subprocess
import sys
import webbrowser
from urllib.parse import urlparse

import mss
import mss.tools
import psutil
from telegram import BotCommand, Update
from telegram.error import BadRequest
from telegram.ext import Application, CommandHandler, ContextTypes, filters

CREATE_NO_WINDOW = 0x08000000

# When packaged with PyInstaller, files live next to the .exe, not in the temp dir.
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

logging.basicConfig(
    filename=os.path.join(BASE_DIR, "bot.log"),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("pcbot")

try:
    ctypes.windll.user32.SetProcessDPIAware()  # full-resolution screenshots, crisp dialogs
except Exception:
    pass


def load_config():
    """Read config.json next to the program, or BOT_TOKEN / OWNER_ID env variables."""
    path = os.path.join(BASE_DIR, "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data["bot_token"], int(data["owner_id"])
    return os.environ.get("BOT_TOKEN", ""), int(os.environ.get("OWNER_ID", "0"))


BOT_TOKEN, OWNER_ID = load_config()

# The bot reacts ONLY to messages from the owner
owner_only = filters.User(user_id=OWNER_ID)


def safe(fn):
    """Catch errors, log them and report them to the chat instead of failing silently."""
    @functools.wraps(fn)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        try:
            await fn(update, ctx)
        except Exception as e:
            log.exception("/%s failed", fn.__name__)
            try:
                await update.message.reply_text(f"Error in /{fn.__name__}: {type(e).__name__}: {e}")
            except Exception:
                pass
    return wrapper


def run_hidden(command, timeout=30):
    """Run a shell command without flashing a console window."""
    return subprocess.run(
        command, shell=True, stdin=subprocess.DEVNULL, capture_output=True,
        creationflags=CREATE_NO_WINDOW, timeout=timeout,
    )


def oem_encoding():
    try:
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    except Exception:
        return "utf-8"


HELP = (
    "Commands:\n"
    "/screenshot - take a screenshot\n"
    "/status - CPU, RAM, disk, battery\n"
    "/msg <text> - show a message on the PC screen\n"
    "/open <url> - open a website in the browser\n"
    "/cmd <command> - run a console command\n"
    "/lock - lock the PC\n"
    "/shutdown - shut down in 30 sec\n"
    "/restart - restart in 30 sec\n"
    "/cancel - cancel shutdown/restart"
)


@safe
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP)


def grab_screen() -> bytes:
    # mss must be created and used in the same thread
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[0])  # all monitors combined
        return mss.tools.to_png(shot.rgb, shot.size)


@safe
async def screenshot(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    png = await asyncio.to_thread(grab_screen)
    try:
        await update.message.reply_photo(png)
    except BadRequest:
        # too large for a photo (e.g. several 4K monitors) - send as a file
        await update.message.reply_document(png, filename="screenshot.png")


@safe
async def status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
    text = (
        f"PC: {platform.node()}\n"
        f"OS: {platform.system()} {platform.release()}\n"
        f"CPU: {psutil.cpu_percent(interval=1)}%\n"
        f"RAM: {mem.percent}% ({mem.used // 2**20} / {mem.total // 2**20} MB)\n"
        f"Disk: {disk.percent}% used"
    )
    battery = psutil.sensors_battery()
    if battery:
        text += f"\nBattery: {battery.percent}%"
    await update.message.reply_text(text)


def show_message_box(text: str):
    MB_ICONINFORMATION, MB_SETFOREGROUND, MB_TOPMOST = 0x40, 0x10000, 0x40000
    ctypes.windll.user32.MessageBoxW(
        0, text, "Message from IG8[PRE RELEASE]", MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST
    )


@safe
async def msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parts = update.message.text.split(maxsplit=1)
    if len(parts) < 2:
        await update.message.reply_text("Usage: /msg Hello, dinner is ready!")
        return
    text = parts[1][:1000]

    async def show_and_report():
        await asyncio.to_thread(show_message_box, text)  # blocks until the user clicks OK
        await update.message.reply_text("Message was closed on the PC.")

    # run in the background so the bot keeps handling other commands
    ctx.application.create_task(show_and_report())
    await update.message.reply_text("Message shown on the PC screen.")


@safe
async def open(update: Update, ctx: ContextTypes.DEFAULT_TYPE):  # noqa: A001
    if not ctx.args:
        await update.message.reply_text("Usage: /open example.com")
        return
    url = ctx.args[0]
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        await update.message.reply_text("Only valid http/https links are allowed.")
        return
    webbrowser.open(url)
    await update.message.reply_text(f"Opened: {url}")


@safe
async def cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    command = " ".join(ctx.args)
    if not command:
        await update.message.reply_text("Usage: /cmd dir")
        return
    try:
        result = await asyncio.to_thread(run_hidden, command, 30)
        out = (result.stdout + result.stderr).decode(oem_encoding(), errors="replace")
    except subprocess.TimeoutExpired:
        out = "Timeout: the command ran for more than 30 seconds."
    await update.message.reply_text((out.strip() or "(empty output)")[:4000])


@safe
async def lock(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctypes.windll.user32.LockWorkStation()
    await update.message.reply_text("PC locked.")


@safe
async def shutdown(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    run_hidden("shutdown /s /t 30", 10)
    await update.message.reply_text("Shutting down in 30 sec. Cancel with /cancel")


@safe
async def restart(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    run_hidden("shutdown /r /t 30", 10)
    await update.message.reply_text("Restarting in 30 sec. Cancel with /cancel")


@safe
async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    run_hidden("shutdown /a", 10)
    await update.message.reply_text("Cancelled.")


async def post_init(app: Application):
    await app.bot.set_my_commands([
        BotCommand("screenshot", "Take a screenshot"),
        BotCommand("status", "CPU, RAM, disk, battery"),
        BotCommand("msg", "Show a message on the PC screen"),
        BotCommand("open", "Open a website"),
        BotCommand("cmd", "Run a console command"),
        BotCommand("lock", "Lock the PC"),
        BotCommand("shutdown", "Shut down in 30 sec"),
        BotCommand("restart", "Restart in 30 sec"),
        BotCommand("cancel", "Cancel shutdown/restart"),
    ])
    try:
        await app.bot.send_message(OWNER_ID, f"{platform.node()} is online. Send /start for commands.")
    except Exception:
        log.warning("Could not send the startup message (send /start to the bot once).")


def main():
    if not BOT_TOKEN or OWNER_ID == 0:
        raise SystemExit("Bot token or owner ID is not set. Reinstall the program.")
    log.info("Starting bot")
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    handlers = {
        "start": start, "help": start, "screenshot": screenshot, "status": status,
        "msg": msg, "open": open, "cmd": cmd, "lock": lock,
        "shutdown": shutdown, "restart": restart, "cancel": cancel,
    }
    for name, fn in handlers.items():
        app.add_handler(CommandHandler(name, fn, filters=owner_only))
    app.run_polling()


if __name__ == "__main__":
    main()
