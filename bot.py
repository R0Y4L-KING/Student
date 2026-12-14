"""
Student Bot
-----------
User link bhejta hai -> bot usko TARGET_BOT (@Nick_Bypass_Bot) ko forward karta hai
(Telethon user session se) -> target bot jo file bhejta hai wo user ko deliver hoti hai
-> AUTO_DELETE seconds baad bot ka message + user ka message dono delete.

Env vars (Render pe set karo):
  BOT_TOKEN      - bot token (@BotFather)
  API_ID         - my.telegram.org se
  API_HASH       - my.telegram.org se
  SESSION_STR    - Telethon StringSession (user account)
  TARGET_BOT     - default @Nick_Bypass_Bot
  FSUB_CHANNELS  - @ModAppsKing,@EduAppsKing
  AUTO_DELETE    - 60 (seconds)
  OWNER_ID       - aapki numeric user id
"""

from __future__ import annotations

import asyncio
import html
import io
import logging
import re
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Iterable

from telegram import (
    ChatMemberAdministrator,
    ChatMemberMember,
    ChatMemberOwner,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telethon import TelegramClient, events
from telethon.sessions import StringSession

# ------------------------------------------------------------------ config

logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("telethon").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("student-bot")


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
API_ID = _int_env("API_ID", 0)
API_HASH = os.environ.get("API_HASH", "").strip()
SESSION_STR = os.environ.get("SESSION_STR", "").strip()

TARGET_BOT = os.environ.get("TARGET_BOT", "@Nick_Bypass_Bot").strip()
OWNER_ID = _int_env("OWNER_ID", 0)
AUTO_DELETE = _int_env("AUTO_DELETE", 60)
WAIT_TIMEOUT = _int_env("WAIT_TIMEOUT", 180)

FSUB_CHANNELS = [
    c.strip()
    for c in os.environ.get("FSUB_CHANNELS", "@ModAppsKing,@EduAppsKing").split(",")
    if c.strip()
]

START_TEXT = os.environ.get(
    "START_TEXT",
    "<b>👋 Welcome!</b>\n\n"
    "Send me any link and I will fetch the file for you.",
).strip()

WAIT_TEXT = "⏳ <b>Fetching your file…</b>\n<code>{link}</code>"
FAIL_TEXT = "❌ <b>Could not fetch this link.</b>\n<code>{link}</code>\n\nPlease try again later."

# ------------------------------------------------------------------ state

bridge: "TargetBridge | None" = None
tclient: TelegramClient | None = None


class TargetBridge:
    """TARGET_BOT se baat karne ka bridge (Telethon)."""

    def __init__(self, client: TelegramClient, target: str) -> None:
        self.client = client
        self.target = target
        self.queue: asyncio.Queue = asyncio.Queue()
        self.lock = asyncio.Lock()
        client.add_event_handler(
            self._on_message,
            events.NewMessage(from_users=target, incoming=True),
        )

    async def _on_message(self, event) -> None:
        try:
            await self.queue.put(event.message)
        except Exception:  # pragma: no cover
            log.exception("queue put failed")

    async def ask(self, link: str, timeout: int = WAIT_TIMEOUT):
        """Link bhejo. Media mile to woh, warna target bot ka text reply return karo."""
        async with self.lock:
            while not self.queue.empty():
                self.queue.get_nowait()

            await self.client.send_message(self.target, link)

            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            last_text = None

            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    if last_text is not None:
                        return last_text
                    raise asyncio.TimeoutError("target bot reply timeout")

                try:
                    msg = await asyncio.wait_for(self.queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    if last_text is not None:
                        return last_text
                    raise

                if getattr(msg, "media", None):
                    return msg

                text = (msg.message or "").strip()
                log.info("target bot text reply: %s", text[:120])
                last_text = msg

                low = text.lower()

                # join / subscribe wali demand -> user ko dikhana hai
                if any(k in low for k in ("join", "subscribe", "must join")):
                    return msg

                # status / waiting messages -> ignore karke aage wait karo
                if any(k in low for k in ("fetching", "processing", "please wait",
                                          "downloading", "uploading", "loading")):
                    continue

                # bypass result / koi bhi final text -> turant return
                if ("bypassed link" in low or "original link" in low
                        or "http://" in low or "https://" in low):
                    return msg


# ------------------------------------------------------------------ helpers


async def is_joined(bot, user_id: int, channel: str) -> bool:
    try:
        member = await bot.get_chat_member(channel, user_id)
    except BadRequest:
        return False
    except TelegramError:
        return True  # check fail ho to user ko block mat karo
    return isinstance(
        member, (ChatMemberMember, ChatMemberAdministrator, ChatMemberOwner)
    )


async def check_fsub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """False return karta hai agar user ko join karna hai (aur prompt bhej deta hai)."""
    if not FSUB_CHANNELS:
        return True
    user = update.effective_user
    if not user:
        return True

    missing = []
    for ch in FSUB_CHANNELS:
        if not await is_joined(context.bot, user.id, ch):
            missing.append(ch)

    if not missing:
        return True

    buttons = [
        [InlineKeyboardButton(f"Join {ch}", url=f"https://t.me/{ch.lstrip('@')}")]
        for ch in missing
    ]
    buttons.append([InlineKeyboardButton("✅ I have joined", callback_data="check_join")])

    await update.effective_message.reply_text(
        "<b>🔒 Join required</b>\n\n"
        "Please join the channels below, then tap <b>I have joined</b>.",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )
    return False


async def delete_later(messages: Iterable, delay: int) -> None:
    if delay <= 0:
        return
    await asyncio.sleep(delay)
    for m in messages:
        if not m:
            continue
        try:
            await m.delete()
        except (BadRequest, Forbidden):
            pass
        except Exception:
            log.debug("delete failed", exc_info=True)


def rebrand(text: str) -> str:
    """Target bot ke naam ko apne naam se badlo."""
    if not text:
        return text
    out = text.replace("@Nick_Bypass_Bot", "@ModAppsKing")
    out = out.replace("Nick_Bypass_Bot", "ModAppsKing")
    out = out.replace("@nickbypassbot", "@ModAppsKing")
    return out


def to_html(text: str) -> str:
    """Escape karo aur links ko bold banao."""
    esc = html.escape(rebrand(text))
    esc = re.sub(r"(https?://[^\s<]+)", r"<b>\1</b>", esc)
    return esc


def looks_like_link(text: str) -> bool:
    t = (text or "").strip()
    return t.startswith(("http://", "https://", "t.me/", "www.")) or "://" in t


async def send_media(chat_id: int, message, reply_to: int | None, bot):
    """Telethon message ka media PTB se bhejo."""
    raw_caption = (message.message or "").strip()
    caption = rebrand(raw_caption)[:1024] or None
    buf = io.BytesIO()
    await message.download_media(file=buf)
    buf.seek(0)
    size = buf.getbuffer().nbytes
    if not size:
        raise ValueError("empty download")

    name = None
    try:
        if message.file and message.file.name:
            name = message.file.name
    except Exception:
        name = None
    name = name or f"file_{int(time.time())}"

    kwargs = dict(caption=caption, parse_mode=ParseMode.HTML, reply_to_message_id=reply_to)

    if getattr(message, "photo", None):
        return await bot.send_photo(chat_id=chat_id, photo=buf, **kwargs)
    if getattr(message, "video", None) or (message.file and "video" in (message.file.mime_type or "")):
        return await bot.send_video(chat_id=chat_id, video=buf, supports_streaming=True, **kwargs)
    if getattr(message, "voice", None):
        return await bot.send_voice(chat_id=chat_id, voice=buf, **kwargs)
    if getattr(message, "audio", None):
        return await bot.send_audio(chat_id=chat_id, audio=buf, **kwargs)
    return await bot.send_document(chat_id=chat_id, document=buf, filename=name, **kwargs)


# ------------------------------------------------------------------ handlers


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await check_fsub(update, context):
        return
    await update.effective_message.reply_text(
        START_TEXT, parse_mode=ParseMode.HTML, disable_web_page_preview=True
    )


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u = update.effective_user
    if u:
        await update.effective_message.reply_text(f"<code>{u.id}</code>", parse_mode=ParseMode.HTML)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user and update.effective_user.id != OWNER_ID:
        return
    ready = bool(bridge and tclient and tclient.is_connected())
    await update.effective_message.reply_text(
        f"<b>Status</b>\n"
        f"Target bot: <code>{TARGET_BOT}</code>\n"
        f"Session: {'✅ connected' if ready else '❌ not connected'}\n"
        f"Auto delete: {AUTO_DELETE}s",
        parse_mode=ParseMode.HTML,
    )


async def on_join_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if await check_fsub(update, context):
        try:
            await query.message.delete()
        except TelegramError:
            pass
        await query.message.chat.send_message(START_TEXT, parse_mode=ParseMode.HTML)


async def on_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.text:
        return

    link = message.text.strip()
    if not looks_like_link(link):
        await message.reply_text("Send me a valid link.")
        return

    if not await check_fsub(update, context):
        return

    if not (bridge and tclient and tclient.is_connected()):
        await message.reply_text("⚠️ Service is starting, please try again in a moment.")
        return

    wait_msg = await message.reply_text(
        WAIT_TEXT.format(link=link), parse_mode=ParseMode.HTML, disable_web_page_preview=True
    )
    try:
        await context.bot.send_chat_action(message.chat_id, ChatAction.UPLOAD_DOCUMENT)
    except TelegramError:
        pass

    try:
        target_msg = await bridge.ask(link)
    except asyncio.TimeoutError:
        await wait_msg.edit_text(FAIL_TEXT.format(link=link), parse_mode=ParseMode.HTML)
        asyncio.create_task(delete_later([wait_msg], AUTO_DELETE))
        return
    except Exception:
        log.exception("target request failed")
        await wait_msg.edit_text(FAIL_TEXT.format(link=link), parse_mode=ParseMode.HTML)
        asyncio.create_task(delete_later([wait_msg], AUTO_DELETE))
        return

    if not getattr(target_msg, "media", None):
        # target bot ne file nahi, koi message bheja (join-required / error)
        txt = (target_msg.message or "").strip() or "No response from the service."
        markup = None
        try:
            rows, urls = [], []
            rm = getattr(target_msg, "reply_markup", None)
            if rm is not None:
                for row in getattr(rm, "rows", []):
                    btn_row = []
                    for b in getattr(row, "buttons", []):
                        url = getattr(b, "url", None)
                        if url:
                            btn_row.append(InlineKeyboardButton(b.text, url=url))
                            urls.append(url)
                    if btn_row:
                        rows.append(btn_row)
                if rows:
                    markup = InlineKeyboardMarkup(rows)
            log.info("returning target text to user (%d buttons)", len(urls))
        except Exception:
            log.debug("button parse failed", exc_info=True)

        try:
            await wait_msg.delete()
        except TelegramError:
            pass
        notice = await message.reply_text(
            to_html(txt),
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        asyncio.create_task(delete_later([notice, message], AUTO_DELETE))
        return

    try:
        sent = await send_media(message.chat_id, target_msg, message.message_id, context.bot)
    except Exception:
        log.exception("media send failed")
        await wait_msg.edit_text(FAIL_TEXT.format(link=link), parse_mode=ParseMode.HTML)
        asyncio.create_task(delete_later([wait_msg], AUTO_DELETE))
        return

    try:
        await wait_msg.delete()
    except TelegramError:
        pass

    asyncio.create_task(delete_later([sent, message], AUTO_DELETE))


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("handler error", exc_info=context.error)


# ------------------------------------------------------------------ boot


async def post_init(app: Application) -> None:
    """PTB ke same event loop me Telethon connect karo."""
    global bridge, tclient

    if not (API_ID and API_HASH and SESSION_STR):
        log.error("API_ID / API_HASH / SESSION_STR missing — target bridge OFF")
        return

    client = TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            log.error("SESSION_STR not authorised — target bridge OFF")
            await client.disconnect()
            return
        me = await client.get_me()
        log.info("Telethon connected as %s (%s)", me.id, me.first_name)
        tclient = client
        bridge = TargetBridge(client, TARGET_BOT)
    except Exception:
        log.exception("Telethon connect failed — target bridge OFF")
        try:
            await client.disconnect()
        except Exception:
            pass


async def post_shutdown(app: Application) -> None:
    global tclient
    if tclient:
        try:
            await tclient.disconnect()
        except Exception:
            pass


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start_health_server() -> None:
    """Render ke port scan ke liye chhota HTTP server."""
    port = _int_env("PORT", 8080)
    try:
        srv = HTTPServer(("0.0.0.0", port), _HealthHandler)
    except OSError:
        log.warning("health server port %s busy — skip", port)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("health server listening on :%s", port)


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN missing")

    start_health_server()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_link))
    app.add_handler(CallbackQueryHandler(on_join_check, pattern="^check_join$"))
    app.add_error_handler(on_error)

    log.info("Student bot starting (target=%s)", TARGET_BOT)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
