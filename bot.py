"""
Student Bot
-----------
User link bhejta hai -> bot usko TARGET_BOT (@Nick_Bypass_Bot) ko bhejta hai
(Telethon user session se) -> target bot ka jawab (text ya file) user ko deliver
-> AUTO_DELETE seconds baad bot ka message + user ka message dono delete.

Env vars:
  BOT_TOKEN, API_ID, API_HASH, SESSION_STR
  TARGET_BOT      default @Nick_Bypass_Bot
  FSUB_CHANNELS   default @ModAppsKing,@EduAppsKing
  AUTO_DELETE     default 60   (0 = delete nahi)
  WAIT_TIMEOUT    default 60
  OWNER_ID, START_PIC (optional URL)
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Iterable

from PIL import Image, ImageDraw
import httpx

from telegram import (
    ChatMemberAdministrator,
    ChatMemberMember,
    ChatMemberOwner,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MessageEntity,
    Update,
)
from telegram.constants import ChatAction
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
for noisy in ("telethon", "httpx", "telegram.ext.Application"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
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
WAIT_TIMEOUT = _int_env("WAIT_TIMEOUT", 60)
START_PIC = os.environ.get(
    "START_PIC", "https://i.ibb.co/W4vBpPxB/banner.jpg"
).strip()
BANNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "banner.jpg")

FSUB_CHANNELS = [
    c.strip()
    for c in os.environ.get("FSUB_CHANNELS", "@ModAppsKing,@EduAppsKing").split(",")
    if c.strip()
]

START_TEXT = os.environ.get(
    "START_TEXT",
    "🌸 <b>Welcome! I'm your Link Bypasser Bot</b>\n\n"
    "⚡ Send me any shortened link and I'll bypass it instantly!\n\n"
    "📣 Channel: <b>@ModAppsKing</b>",
).strip()

ABOUT_TEXT = (
    "<b>ℹ️ About This Bot</b>\n\n"
    "Tired of endless redirects, pop-ups and waiting just to open a simple link?\n\n"
    "This bot was built to solve exactly that — bypass shortened links instantly, "
    "with zero hassle.\n\n"
    "⚡ <b>Fast</b>  •  🔒 <b>Secure</b>  •  🆓 <b>Free</b>\n\n"
    "📣 Channel: <b>@ModAppsKing</b>"
)

CHANNEL_URL = os.environ.get("CHANNEL_URL", "https://t.me/ModAppsKing").strip()

WAIT_TEXT = "🔗 <b>Bypassing…</b>"
FAIL_TEXT = ("❌ <b>No response from the service.</b>\n"
             "Try again in a minute, or send /status.")

# ------------------------------------------------------------------ state

bridge: "TargetBridge | None" = None
tclient: TelegramClient | None = None

STATUS_WORDS = (
    "fetching", "processing", "please wait", "wait a", "downloading",
    "uploading", "loading", "bypassing", "checking", "working on",
)


# ------------------------------------------------------------------ rebrand

def rebrand(text: str) -> str:
    """Target bot ka naam apne naam se badlo."""
    if not text:
        return text
    for old in ("@Nick_Bypass_Bot", "@nick_bypass_bot", "@nickbypassbot",
                "Nick_Bypass_Bot", "Nick Bypass Bot"):
        text = text.replace(old, "@ModAppsKing")
    return text


def _utf16_len(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def _u16_to_py(text: str, u16: int) -> int:
    """UTF-16 offset -> python string index."""
    acc = 0
    for i, ch in enumerate(text):
        if acc >= u16:
            return i
        acc += 2 if ord(ch) > 0xFFFF else 1
    return len(text)


def _py_to_u16(text: str, py: int) -> int:
    return _utf16_len(text[:max(0, min(py, len(text)))])


def rebrand_with_entities(text: str, entities):
    """Text replace karo aur entity offsets (UTF-16) sahi se remap karo."""
    OLD_NAMES = ("@Nick_Bypass_Bot", "@nick_bypass_bot", "@nickbypassbot",
                 "Nick_Bypass_Bot", "Nick Bypass Bot")
    NEW_NAME = "@ModAppsKing"

    patterns = sorted(OLD_NAMES, key=len, reverse=True)
    repls = []          # (py_start, old_len, new_len)
    pieces = []
    i = 0
    while i < len(text):
        for pat in patterns:
            if text.startswith(pat, i):
                repls.append((i, len(pat), len(NEW_NAME)))
                pieces.append(NEW_NAME)
                i += len(pat)
                break
        else:
            pieces.append(text[i])
            i += 1

    if not repls:
        return text, entities

    new_text = "".join(pieces)

    def map_py(pos: int) -> int:
        shift = 0
        for s, ol, nl in repls:
            if pos >= s + ol:
                shift += nl - ol
            elif pos > s:
                return s + shift
        return pos + shift

    out = []
    for e in entities or []:
        a_py = _u16_to_py(text, e.offset)
        b_py = _u16_to_py(text, e.offset + e.length)
        a_new = map_py(a_py)
        b_new = map_py(b_py)
        a16 = _py_to_u16(new_text, a_new)
        b16 = _py_to_u16(new_text, b_new)
        if b16 <= a16:
            continue
        kwargs = {}
        for attr in ("url", "user", "language", "custom_emoji_id"):
            val = getattr(e, attr, None)
            if val:
                kwargs[attr] = val
        try:
            out.append(MessageEntity(e.type, a16, b16 - a16, **kwargs))
        except Exception:
            log.debug("entity rebuild failed: %s", e.type, exc_info=True)

    out.sort(key=lambda x: (x.offset, x.length))
    return new_text, out


# Telethon class name -> PTB entity type
_ENTITY_MAP = {
    name: getattr(MessageEntity, name, None)
    for name in (
        "BOLD", "ITALIC", "UNDERLINE", "STRIKETHROUGH", "CODE", "PRE",
        "SPOILER", "BLOCKQUOTE", "EXPANDABLE_BLOCKQUOTE", "URL", "TEXT_LINK",
        "MENTION", "HASHTAG", "CASHTAG", "BOT_COMMAND",
    )
}

_TL_TO_PTB = {
    "MessageEntityBold": "BOLD",
    "MessageEntityItalic": "ITALIC",
    "MessageEntityUnderline": "UNDERLINE",
    "MessageEntityStrike": "STRIKETHROUGH",
    "MessageEntityCode": "CODE",
    "MessageEntityPre": "PRE",
    "MessageEntitySpoiler": "SPOILER",
    "MessageEntityBlockquote": "BLOCKQUOTE",
    "MessageEntityExpandableBlockquote": "EXPANDABLE_BLOCKQUOTE",
    "MessageEntityUrl": "URL",
    "MessageEntityTextUrl": "TEXT_LINK",
    "MessageEntityMention": "MENTION",
    "MessageEntityHashtag": "HASHTAG",
    "MessageEntityCashtag": "CASHTAG",
    "MessageEntityBotCommand": "BOT_COMMAND",
}


def convert_entities(tg_entities) -> list[MessageEntity]:
    """Telethon entities -> PTB entities (blockquote/bold/links waisa hi rahe)."""
    out: list[MessageEntity] = []
    for e in tg_entities or []:
        key = _TL_TO_PTB.get(type(e).__name__)
        kind = _ENTITY_MAP.get(key) if key else None
        if not kind:
            continue
        try:
            if key == "PRE":
                out.append(MessageEntity(kind, e.offset, e.length,
                                         language=getattr(e, "language", None) or ""))
            elif key == "TEXT_LINK":
                out.append(MessageEntity(kind, e.offset, e.length, url=e.url))
            else:
                out.append(MessageEntity(kind, e.offset, e.length))
        except Exception:
            log.debug("entity convert failed: %s", type(e).__name__, exc_info=True)
    return out


# ------------------------------------------------------------------ bridge


class TargetBridge:
    """TARGET_BOT bridge — poll + event dono, jo pehle mile woh use karo."""

    def __init__(self, client: TelegramClient, target: str) -> None:
        self.client = client
        self.target = target
        self.lock = asyncio.Lock()
        self.queue: asyncio.Queue = asyncio.Queue()
        client.add_event_handler(
            self._on_message,
            events.NewMessage(from_users=target, incoming=True),
        )

    async def _on_message(self, event) -> None:
        try:
            await self.queue.put(event.message)
        except Exception:
            log.exception("queue put failed")

    @staticmethod
    def _classify(m):
        """Final jawab ho to message return karo, warna None."""
        if m is None:
            return None
        if getattr(m, "media", None):
            log.info("← media received (id %s)", m.id)
            return m
        text = (m.message or "").strip()
        if not text:
            return None
        low = text.lower()
        log.info("← target text: %s", text[:100])
        if "join" in low or "subscribe" in low:
            return m
        if any(w in low for w in STATUS_WORDS) and not (
            "http://" in low or "https://" in low
        ):
            return None
        return m

    async def ask(self, link: str, timeout: int = WAIT_TIMEOUT):
        async with self.lock:
            while not self.queue.empty():
                self.queue.get_nowait()

            log.info("→ sending to %s: %s", self.target, link[:60])
            sent = await self.client.send_message(self.target, link)
            start_id = sent.id

            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            seen: set[int] = set()

            while loop.time() < deadline:
                # 1) event se aaya kuch?
                try:
                    m = await asyncio.wait_for(self.queue.get(), timeout=1.2)
                    if m.id not in seen:
                        seen.add(m.id)
                        res = self._classify(m)
                        if res is not None:
                            return res
                except asyncio.TimeoutError:
                    pass

                # 2) chat seedha poll karo
                try:
                    msgs = await self.client.get_messages(self.target, min_id=start_id, limit=20)
                except Exception as exc:
                    log.warning("get_messages failed: %s", exc)
                    continue

                for m in reversed(msgs or []):
                    if m is None or m.id in seen:
                        continue
                    seen.add(m.id)
                    res = self._classify(m)
                    if res is not None:
                        return res

            raise asyncio.TimeoutError("target bot reply timeout")


# ------------------------------------------------------------------ helpers


async def is_joined(bot, user_id: int, channel: str) -> bool:
    try:
        member = await bot.get_chat_member(channel, user_id)
    except BadRequest:
        return False
    except TelegramError:
        return True
    return isinstance(member, (ChatMemberMember, ChatMemberAdministrator, ChatMemberOwner))


async def check_fsub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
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
        [InlineKeyboardButton(f"📣 Join {ch}", url=f"https://t.me/{ch.lstrip('@')}",
                              style="primary")]
        for ch in missing
    ]
    buttons.append([InlineKeyboardButton("✅ I have joined", callback_data="check_join",
                                         style="success")])

    await update.effective_message.reply_text(
        "<b>🔒 Join required</b>\n\n"
        "Please join the channels below, then tap <b>I have joined</b>.",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="HTML",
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


URL_RE = re.compile(
    r"(https?://[^\s]+"
    r"|(?:www\.)?[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}(?:/[^\s]*)?)"
)


def extract_link(text: str) -> str | None:
    """Message me se pehla link nikaalo (scheme na ho to https:// laga do)."""
    if not text:
        return None
    m = URL_RE.search(text)
    if not m:
        return None
    link = m.group(1).strip().strip(".,);]'\"")
    if not link.startswith(("http://", "https://")):
        link = "https://" + link
    return link if "." in link else None


def url_buttons(reply_markup):
    rows = []
    try:
        for row in getattr(reply_markup, "rows", []) or []:
            btn_row = []
            for b in getattr(row, "buttons", []) or []:
                url = getattr(b, "url", None)
                if url:
                    btn_row.append(InlineKeyboardButton(b.text, url=url))
            if btn_row:
                rows.append(btn_row)
    except Exception:
        log.debug("button parse failed", exc_info=True)
    return InlineKeyboardMarkup(rows) if rows else None


async def send_media(chat_id: int, message, reply_to: int | None, bot):
    buf = io.BytesIO()
    await message.download_media(file=buf)
    buf.seek(0)
    if not buf.getbuffer().nbytes:
        raise ValueError("empty download")

    raw = (message.message or "").strip()
    caption, ents = rebrand_with_entities(raw, convert_entities(message.entities))
    caption = caption[:1024] or None
    if caption and len(ents) and ents[-1].offset + ents[-1].length > len(caption):
        ents = [e for e in ents if e.offset + e.length <= len(caption)]

    name = getattr(getattr(message, "file", None), "name", None) or f"file_{int(time.time())}"
    mime = getattr(getattr(message, "file", None), "mime_type", "") or ""
    kwargs = dict(caption=caption, entities=ents, reply_to_message_id=reply_to)

    if getattr(message, "photo", None):
        return await bot.send_photo(chat_id=chat_id, photo=buf, **kwargs)
    if getattr(message, "video", None) or "video" in mime:
        return await bot.send_video(chat_id=chat_id, video=buf, supports_streaming=True, **kwargs)
    if getattr(message, "voice", None):
        return await bot.send_voice(chat_id=chat_id, voice=buf, **kwargs)
    if getattr(message, "audio", None) or "audio" in mime:
        return await bot.send_audio(chat_id=chat_id, audio=buf, **kwargs)
    return await bot.send_document(chat_id=chat_id, document=buf, filename=name, **kwargs)


# ------------------------------------------------------------------ handlers


_FRAMED_CACHE: bytes | None = None


def _rounded_mask(size, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1],
                                        radius=radius, fill=255)
    return m


def make_framed_banner(raw: bytes, width: int = 900) -> bytes:
    """Image ko chhota karke border/frame laga do."""
    src = Image.open(io.BytesIO(raw)).convert("RGB")
    w = min(width, src.width)
    h = int(src.height * w / src.width)
    img = src.resize((w, h), Image.LANCZOS)

    border = 5
    gap = 14
    pad = gap + border
    W, H = w + pad * 2, h + pad * 2

    canvas = Image.new("RGB", (W, H), (12, 16, 24))
    draw = ImageDraw.Draw(canvas)
    # accent frame
    draw.rounded_rectangle([gap // 2, gap // 2, W - gap // 2 - 1, H - gap // 2 - 1],
                           radius=26, outline=(56, 232, 255), width=border)
    # image rounded corners
    mask = _rounded_mask((w, h), 16)
    canvas.paste(img, (pad, pad), mask)

    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()


async def get_banner_bytes() -> bytes | None:
    """START_PIC ya local banner ko download karke framed bytes do (cached)."""
    global _FRAMED_CACHE
    if _FRAMED_CACHE:
        return _FRAMED_CACHE

    raw = None
    if START_PIC:
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
                r = await c.get(START_PIC)
                if r.status_code == 200 and r.content:
                    raw = r.content
        except Exception:
            log.warning("banner download failed", exc_info=True)

    if raw is None and os.path.exists(BANNER_PATH):
        try:
            with open(BANNER_PATH, "rb") as f:
                raw = f.read()
        except Exception:
            log.warning("local banner read failed", exc_info=True)

    if raw is None:
        return None

    try:
        _FRAMED_CACHE = make_framed_banner(raw)
        log.info("banner framed (%d bytes)", len(_FRAMED_CACHE))
        return _FRAMED_CACHE
    except Exception:
        log.warning("banner framing failed", exc_info=True)
        return raw


def start_text() -> str:
    """Start caption (+ chhupa hua preview link)."""
    if START_PIC:
        return f'{START_TEXT}\n<a href="{START_PIC}">\u200b</a>'
    return START_TEXT


async def start_markup():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📣 Channel", url=CHANNEL_URL, style="primary"),
         InlineKeyboardButton("ℹ️ About", callback_data="about", style="success")],
    ])


def back_markup():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Back", callback_data="back", style="primary")],
    ])


async def send_start(target, context):
    """Start message — webview style link preview (photo file nahi)."""
    markup = await start_markup()

    # text + chhupa hua direct image link -> Telegram preview card banata hai
    if START_PIC:
        text = start_text()
        try:
            return await target.reply_text(
                text,
                parse_mode="HTML",
                disable_web_page_preview=False,
                reply_markup=markup,
            )
        except TelegramError:
            log.warning("preview start failed, photo fallback", exc_info=True)

    # fallback 1: framed photo
    data = await get_banner_bytes()
    if data:
        try:
            return await target.reply_photo(
                data, caption=START_TEXT, parse_mode="HTML", reply_markup=markup
            )
        except TelegramError:
            log.warning("framed banner send failed", exc_info=True)

    # fallback 2: plain text
    return await target.reply_text(
        START_TEXT, parse_mode="HTML", reply_markup=markup,
        disable_web_page_preview=True,
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await check_fsub(update, context):
        return
    await send_start(update.effective_message, context)


async def cmd_about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    try:
        await q.message.edit_text(
            ABOUT_TEXT,
            parse_mode="HTML",
            reply_markup=back_markup(),
            disable_web_page_preview=True,
        )
    except TelegramError:
        log.warning("about edit failed", exc_info=True)


async def on_back(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    try:
        await q.message.edit_text(
            start_text(),
            parse_mode="HTML",
            reply_markup=await start_markup(),
            disable_web_page_preview=False,
        )
    except TelegramError:
        log.warning("back edit failed", exc_info=True)


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u = update.effective_user
    if u:
        await update.effective_message.reply_text(f"<code>{u.id}</code>", parse_mode="HTML")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user and update.effective_user.id != OWNER_ID:
        return

    ready = bool(bridge and tclient and tclient.is_connected())
    try:
        me = await context.bot.get_me()
        bot_name = f"@{me.username}"
    except Exception:
        bot_name = "?"

    target_id = "-"
    if ready:
        try:
            ent = await tclient.get_entity(TARGET_BOT)
            target_id = str(ent.id)
        except Exception as exc:
            target_id = f"resolve failed: {exc}"

    await update.effective_message.reply_text(
        f"<b>Status</b>\n"
        f"Bot: <code>{bot_name}</code>\n"
        f"Target: <code>{TARGET_BOT}</code> (id {target_id})\n"
        f"Bridge: {'✅ ready' if bridge else '❌ none'}\n"
        f"Session: {'✅ connected' if ready else '❌ not connected'}\n"
        f"Auto delete: {AUTO_DELETE}s | Timeout: {WAIT_TIMEOUT}s",
        parse_mode="HTML",
    )


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/debug <link> — target bot se seedha baat karke raw jawab dikhata hai."""
    if OWNER_ID and update.effective_user and update.effective_user.id != OWNER_ID:
        return

    if not context.args:
        await update.effective_message.reply_text("Usage: /debug <link>")
        return

    if not (bridge and tclient and tclient.is_connected()):
        await update.effective_message.reply_text("❌ bridge not ready")
        return

    link = extract_link(context.args[0]) or context.args[0].strip()
    msg = await update.effective_message.reply_text("🔍 debug: sending to target…")

    try:
        ent = await tclient.get_entity(TARGET_BOT)
        info = f"target: {getattr(ent, 'username', TARGET_BOT)} (id {ent.id})"
    except Exception as exc:
        info = f"target resolve failed: {exc}"

    try:
        res = await bridge.ask(link, timeout=30)
    except asyncio.TimeoutError:
        await msg.edit_text(f"❌ No reply from target in 30s\n{info}")
        return
    except Exception as exc:
        await msg.edit_text(f"❌ Error: {exc}\n{info}")
        return

    has_media = bool(getattr(res, "media", None))
    text = (res.message or "").strip()[:900] or "(no text)"
    await msg.edit_text(
        f"{info}\nmedia: {has_media}\n\n{text}",
        disable_web_page_preview=True,
    )


async def on_join_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if await check_fsub(update, context):
        try:
            await query.message.delete()
        except TelegramError:
            pass
        await send_start(query.message.chat, context)


async def on_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.text:
        return

    log.info("incoming text: %r", message.text[:120])
    link = extract_link(message.text)
    if not link:
        await message.reply_text("Send me a valid link.")
        return
    log.info("extracted link: %s", link)

    if not await check_fsub(update, context):
        return

    if not (bridge and tclient and tclient.is_connected()):
        await message.reply_text("⚠️ Service is starting, please try again in a moment.")
        return

    wait_msg = await message.reply_text(
        WAIT_TEXT.format(link=link), parse_mode="HTML", disable_web_page_preview=True
    )
    try:
        await context.bot.send_chat_action(message.chat_id, ChatAction.TYPING)
    except TelegramError:
        pass

    try:
        target_msg = await bridge.ask(link)
    except asyncio.TimeoutError:
        await wait_msg.edit_text(FAIL_TEXT.format(link=link), parse_mode="HTML",
                                 disable_web_page_preview=True)
        asyncio.create_task(delete_later([wait_msg], AUTO_DELETE))
        return
    except Exception:
        log.exception("target request failed")
        await wait_msg.edit_text(FAIL_TEXT.format(link=link), parse_mode="HTML",
                                 disable_web_page_preview=True)
        asyncio.create_task(delete_later([wait_msg], AUTO_DELETE))
        return

    # ---- text result (bypass link / join demand) ----
    if not getattr(target_msg, "media", None):
        raw = (target_msg.message or "").strip() or "No response from the service."
        text, ents = rebrand_with_entities(raw, convert_entities(target_msg.entities))
        markup = url_buttons(getattr(target_msg, "reply_markup", None))
        log.info("sending text: len=%d entities=%d", len(text), len(ents))
        sent = None
        try:
            sent = await message.reply_text(
                text, entities=ents or None, reply_markup=markup,
                disable_web_page_preview=True,
            )
        except TelegramError as exc:
            log.warning("entity send failed (%s) — plain retry", exc)
            try:
                sent = await message.reply_text(
                    text, reply_markup=markup, disable_web_page_preview=True
                )
            except TelegramError as exc2:
                log.error("plain send also failed: %s", exc2)
                sent = await message.reply_text(rebrand(raw)[:3900])

        try:
            await wait_msg.delete()
        except TelegramError:
            pass
        asyncio.create_task(delete_later([sent, message], AUTO_DELETE))
        return

    # ---- media ----
    try:
        sent = await send_media(message.chat_id, target_msg, message.message_id, context.bot)
        try:
            await wait_msg.delete()
        except TelegramError:
            pass
    except Exception:
        log.exception("media send failed")
        notice = await message.reply_text(FAIL_TEXT.format(link=link), parse_mode="HTML",
                                          disable_web_page_preview=True)
        asyncio.create_task(delete_later([notice], AUTO_DELETE))
        return

    asyncio.create_task(delete_later([sent, message], AUTO_DELETE))


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("handler error", exc_info=context.error)


# ------------------------------------------------------------------ health


START_TIME = time.time()


class _HealthHandler(BaseHTTPRequestHandler):
    server_version = "StudentBot/1.0"

    def _status(self):
        up = int(time.time() - START_TIME)
        h, rem = divmod(up, 3600)
        m, s = divmod(rem, 60)
        session = "connected" if (tclient and tclient.is_connected()) else "offline"
        return h, m, s, session

    def do_GET(self):
        if self.path.rstrip("/") in ("/health", "/ping"):
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        h, m, s, session = self._status()
        online = session == "connected"
        colour = "#22d39a" if online else "#ff5c5c"
        body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Student Bot</title>
<style>
  *{{box-sizing:border-box}}
  body{{margin:0;min-height:100vh;display:grid;place-items:center;
       font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
       background:radial-gradient(700px 500px at 50% -10%,#0d2b25,#06110f 70%);color:#e9fbf4;
       padding:24px}}
  .card{{width:100%;max-width:420px;background:rgba(255,255,255,.05);
        border:1px solid rgba(126,255,214,.16);border-radius:20px;padding:26px 22px;text-align:center}}
  .dot{{width:11px;height:11px;border-radius:50%;background:{colour};display:inline-block;
       margin-right:7px;box-shadow:0 0 12px {colour}}}
  h1{{margin:0 0 4px;font-size:21px;letter-spacing:-.02em}}
  .sub{{margin:0 0 20px;color:#7f9c93;font-size:13px}}
  .row{{display:flex;justify-content:space-between;padding:11px 0;font-size:13.5px;
       border-top:1px solid rgba(126,255,214,.12)}}
  .row span:first-child{{color:#7f9c93}}
  .row span:last-child{{font-weight:700}}
  .foot{{margin-top:18px;font-size:11.5px;color:#5f7f76}}
</style></head>
<body><div class="card">
  <h1>Student Bot</h1>
  <p class="sub"><span class="dot"></span>{'Service online' if online else 'Service starting'}</p>
  <div class="row"><span>Status</span><span>{'✅ Running' if online else '⏳ Connecting'}</span></div>
  <div class="row"><span>Uptime</span><span>{h}h {m}m {s}s</span></div>
  <div class="row"><span>Target bot</span><span>{TARGET_BOT}</span></div>
  <div class="row"><span>Session</span><span>{session}</span></div>
  <div class="row"><span>Auto delete</span><span>{AUTO_DELETE}s</span></div>
  <p class="foot">Powered by @ModAppsKing</p>
</div></body></html>"""
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def start_health_server() -> None:
    port = _int_env("PORT", 8080)
    try:
        srv = HTTPServer(("0.0.0.0", port), _HealthHandler)
    except OSError:
        log.warning("health server port %s busy — skip", port)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("health server listening on :%s", port)


# ------------------------------------------------------------------ boot


async def post_init(app: Application) -> None:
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
        try:
            ent = await client.get_entity(TARGET_BOT)
            log.info("target resolved: %s (id %s)", getattr(ent, "username", TARGET_BOT), ent.id)
        except Exception as exc:
            log.error("target resolve failed for %s: %s", TARGET_BOT, exc)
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
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_link))
    app.add_handler(CallbackQueryHandler(on_join_check, pattern="^check_join$"))
    app.add_handler(CallbackQueryHandler(cmd_about, pattern="^about$"))
    app.add_handler(CallbackQueryHandler(on_back, pattern="^back$"))
    app.add_error_handler(on_error)

    log.info("Student bot starting (target=%s)", TARGET_BOT)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()
