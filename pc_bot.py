"""IG8 - control your Windows PC from a private Telegram bot."""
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
import tempfile
import urllib.request
import webbrowser
from urllib.parse import urlparse

import mss
import mss.tools
import psutil
from telegram import BotCommand, Update
from telegram.error import BadRequest
from telegram.ext import Application, CommandHandler, ContextTypes, filters

VERSION = "1.1.0"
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
# httpx logs full request URLs at INFO, which would leak the bot token into bot.log
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("pcbot")

try:
    ctypes.windll.user32.SetProcessDPIAware()  # full-resolution screenshots, crisp dialogs
except Exception:
    pass


def load_config():
    """Read config.json next to the program, or env variables.

    update_repo: "owner/repo" on GitHub - used by /update to find new releases.
    plugin_url:  raw URL to a Python file defining COMMANDS = {name: fn} -
                 used by /reload to add or change commands without reinstalling.
                 WARNING: whatever this URL serves is executed as-is. Only ever
                 point it at a file you control yourself (e.g. your own repo).
    """
    path = os.path.join(BASE_DIR, "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return (
            data["bot_token"],
            int(data["owner_id"]),
            data.get("update_repo", ""),
            data.get("plugin_url", ""),
        )
    return (
        os.environ.get("BOT_TOKEN", ""),
        int(os.environ.get("OWNER_ID", "0")),
        os.environ.get("UPDATE_REPO", ""),
        os.environ.get("PLUGIN_URL", ""),
    )


BOT_TOKEN, OWNER_ID, UPDATE_REPO, PLUGIN_URL = load_config()

# The bot reacts ONLY to messages from the owner, in a private chat
owner_only = filters.User(user_id=OWNER_ID) & filters.ChatType.PRIVATE

# CommandHandlers added at runtime by /reload, tracked so /reload can replace them cleanly
_plugin_handlers = []


def safe(fn):
    """Catch errors, log them and report them to the chat instead of failing silently."""
    @functools.wraps(fn)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        try:
            await fn(update, ctx)
        except Exception as e:
            log.exception("/%s failed", getattr(fn, "__name__", "command"))
            try:
                await update.message.reply_text(f"Error: {type(e).__name__}: {e}")
            except Exception:
                pass
    return wrapper


def run_hidden(command, timeout=30):
    """Run a shell command without flashing a console window.

    On timeout, kills the WHOLE process tree (taskkill /T), not just cmd.exe -
    otherwise a child that never exits on its own (curl, ping -t, etc.) keeps
    the pipe open and the calling thread hangs forever even though the
    subprocess.run() timeout "fired".
    """
    proc = subprocess.Popen(
        f'cmd /c "{command}"',
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        subprocess.run(
            f"taskkill /F /T /PID {proc.pid}",
            shell=True, creationflags=CREATE_NO_WINDOW, capture_output=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:
            stdout, stderr = b"", b""
        out = stdout + stderr + f"\n[Killed: ran longer than {timeout}s]".encode()
        return subprocess.CompletedProcess(proc.args, -1, out, b"")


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
    "/cancel - cancel shutdown/restart\n"
    "/version - show the running version\n"
    "/update - update to the latest GitHub release\n"
    "/reload - hot-load new/changed commands, no reinstall needed"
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
    cpu = await asyncio.to_thread(psutil.cpu_percent, 1)  # don't block the event loop for 1s
    text = (
        f"PC: {platform.node()}\n"
        f"OS: {platform.system()} {platform.release()}\n"
        f"CPU: {cpu}%\n"
        f"RAM: {mem.percent}% ({mem.used // 2**20} / {mem.total // 2**20} MB)\n"
        f"Disk: {disk.percent}% used\n"
        f"Bot version: {VERSION}"
    )
    battery = psutil.sensors_battery()
    if battery:
        text += f"\nBattery: {battery.percent}%"
    await update.message.reply_text(text)


def show_message_box(text: str):
    MB_ICONINFORMATION, MB_SETFOREGROUND, MB_TOPMOST = 0x40, 0x10000, 0x40000
    ctypes.windll.user32.MessageBoxW(
        0, text, "Message from IG8", MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST
    )


@safe
async def msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parts = update.message.text.split(maxsplit=1)
    if len(parts) < 2:
        await update.message.reply_text("Usage: /msg Hello, dinner is ready!")
        return
    text = parts[1][:1000]

    async def show_and_report():
        try:
            await asyncio.to_thread(show_message_box, text)  # blocks until the user clicks OK
            await update.message.reply_text("Message was closed on the PC.")
        except Exception:
            log.exception("/msg background task failed")

    # run in the background so the bot keeps handling other commands
    ctx.application.create_task(show_and_report())
    await update.message.reply_text("Message shown on the PC screen.")


@safe
async def open_url(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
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
    log.info("cmd: %s", command)
    result = await asyncio.to_thread(run_hidden, command, 30)
    out = (result.stdout + result.stderr).decode(oem_encoding(), errors="replace")
    await update.message.reply_text((out.strip() or "(empty output)")[:4000])


@safe
async def lock(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctypes.windll.user32.LockWorkStation()
    await update.message.reply_text("PC locked.")


@safe
async def shutdown(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await asyncio.to_thread(run_hidden, "shutdown /s /t 30", 10)
    await update.message.reply_text("Shutting down in 30 sec. Cancel with /cancel")


@safe
async def restart(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await asyncio.to_thread(run_hidden, "shutdown /r /t 30", 10)
    await update.message.reply_text("Restarting in 30 sec. Cancel with /cancel")


@safe
async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await asyncio.to_thread(run_hidden, "shutdown /a", 10)
    await update.message.reply_text("Cancelled.")


@safe
async def version_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Version: {VERSION}")


def _github_get_json(url: str) -> dict:
    req = urllib.request.Request(
        url, headers={"User-Agent": "IG8-bot", "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def _download(url: str, dest: str):
    req = urllib.request.Request(url, headers={"User-Agent": "IG8-bot"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        f.write(r.read())


@safe
async def update_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Check GitHub releases for update_repo and silently install a newer one."""
    if not UPDATE_REPO:
        await update.message.reply_text("update_repo is not set in config.json.")
        return

    await update.message.reply_text("Checking for updates...")
    try:
        release = await asyncio.to_thread(
            _github_get_json, f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
        )
    except Exception as e:
        await update.message.reply_text(f"Could not check for updates: {e}")
        return

    latest = release.get("tag_name", "").lstrip("v")
    if not latest or latest == VERSION:
        await update.message.reply_text(f"Already up to date (version {VERSION}).")
        return

    asset = next(
        (a for a in release.get("assets", []) if a["name"].lower().endswith("setup.exe")), None
    )
    if not asset:
        await update.message.reply_text(f"Version {latest} found, but it has no installer asset.")
        return

    await update.message.reply_text(f"Downloading {latest}...")
    dest = os.path.join(tempfile.gettempdir(), asset["name"])
    try:
        await asyncio.to_thread(_download, asset["browser_download_url"], dest)
    except Exception as e:
        await update.message.reply_text(f"Download failed: {e}")
        return

    await update.message.reply_text("Installing and restarting...")
    log.info("Updating %s -> %s", VERSION, latest)
    subprocess.Popen(
        [dest, "/VERYSILENT", "/SP-", "/SUPPRESSMSGBOXES", "/NORESTART"],
        creationflags=CREATE_NO_WINDOW,
    )
    await asyncio.sleep(1)  # let the message send before we disappear
    os._exit(0)  # release the exe file lock so the installer can overwrite it


@safe
async def reload_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Hot-load new or changed commands from plugin_url without reinstalling.

    plugin_url must point to a Python file (raw text) that defines:
        COMMANDS = {"name": async_function, ...}
    Each function has the signature async def fn(update, ctx) and is wrapped
    in `safe` automatically. The helpers `safe`, `run_hidden`, `asyncio`, `os`,
    `ctypes`, `subprocess`, `psutil`, `log`, `BASE_DIR` are available to it.

    SECURITY: this executes whatever that URL returns, verbatim, with full
    access to the PC. Only ever point plugin_url at a file you wrote yourself.
    """
    if not PLUGIN_URL:
        await update.message.reply_text("plugin_url is not set in config.json.")
        return

    await update.message.reply_text("Fetching plugin...")
    req = urllib.request.Request(
        PLUGIN_URL, headers={"User-Agent": "IG8-bot", "Cache-Control": "no-cache"}
    )
    try:
        code = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=15).read().decode("utf-8"))
    except Exception as e:
        await update.message.reply_text(f"Could not fetch plugin: {e}")
        return

    namespace = {
        "safe": safe, "run_hidden": run_hidden, "asyncio": asyncio, "os": os,
        "ctypes": ctypes, "subprocess": subprocess, "psutil": psutil,
        "log": log, "BASE_DIR": BASE_DIR, "CREATE_NO_WINDOW": CREATE_NO_WINDOW,
    }
    try:
        exec(compile(code, "plugin.py", "exec"), namespace)
    except Exception as e:
        log.exception("Plugin failed to compile/run")
        await update.message.reply_text(f"Plugin error: {type(e).__name__}: {e}")
        return

    commands = namespace.get("COMMANDS")
    if not isinstance(commands, dict) or not commands:
        await update.message.reply_text("Plugin must define COMMANDS = {'name': async_func, ...}")
        return

    app = ctx.application
    for h in _plugin_handlers:
        app.remove_handler(h)
    _plugin_handlers.clear()

    names = []
    for name, fn in commands.items():
        handler = CommandHandler(name, safe(fn), filters=owner_only)
        app.add_handler(handler)
        _plugin_handlers.append(handler)
        names.append(name)

    log.info("Reloaded plugin commands: %s", names)
    await update.message.reply_text("Loaded commands: /" + ", /".join(names))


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
        BotCommand("version", "Show bot version"),
        BotCommand("update", "Update to latest release"),
        BotCommand("reload", "Hot-load new commands"),
    ])
    try:
        await app.bot.send_message(OWNER_ID, f"{platform.node()} is online (v{VERSION}). Send /start for commands.")
    except Exception:
        log.warning("Could not send the startup message (send /start to the bot once).")


def main():
    if not BOT_TOKEN or OWNER_ID == 0:
        raise SystemExit("Bot token or owner ID is not set. Reinstall the program.")
    log.info("Starting bot v%s", VERSION)
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    handlers = {
        "start": start, "help": start, "screenshot": screenshot, "status": status,
        "msg": msg, "open": open_url, "cmd": cmd, "lock": lock,
        "shutdown": shutdown, "restart": restart, "cancel": cancel,
        "version": version_cmd, "update": update_cmd, "reload": reload_cmd,
    }
    for name, fn in handlers.items():
        app.add_handler(CommandHandler(name, fn, filters=owner_only))
    # drop commands that piled up while the PC was off/the bot was down,
    # so an old queued /shutdown or /cmd doesn't fire the moment it starts
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
