# meta developer: @ReMMods, @KaguraReMM
# meta banner: https://github.com/KaguraReMM/presidential/raw/refs/heads/main/Picsart_26-12-23_13-39-58-824.png

import asyncio
import logging
import math
import random
import re
import time
from collections import deque
from functools import wraps

from telethon.errors import (
    ChannelPrivateError,
    ChatWriteForbiddenError,
    FileReferenceExpiredError,
    FloodWaitError,
    MsgIdInvalidError,
    UserBannedInChannelError,
    UserNotParticipantError,
)
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.functions.messages import GetDiscussionMessageRequest
from telethon.tl.types import (
    Channel,
    DocumentAttributeSticker,
    InputDocument,
    MessageEntityCustomEmoji,
)
from telethon.utils import get_peer_id

from .. import loader, utils

logger = logging.getLogger(__name__)
SUB_CHANNEL = "ReMMods"
DB_KEY = "FirstComment"
SUB_CACHE_TTL = 120.0

EMOJI = {
    "rocket": ("🚀", 5408942187490610930),
    "top": ("🔝", 5411132595041765682),
    "bolt": ("⚡️", 5411113989243437844),
    "check": ("✅", 5409234309691244951),
    "warn": ("⚠️", 5409235172979672859),
    "cross": ("🚫", 5408830797513784663),
    "gear": ("⚙️", 5409017826159656138),
    "bell": ("🔔", 5408901642999335517),
    "mute": ("🔇", 5409003906170651374),
    "pin": ("📌", 5411141601588185159),
    "folder": ("📁", 5409332664442324482),
    "box": ("📦", 5404723589008101395),
    "bulb": ("💡", 5411134407517964108),
    "pencil": ("✏️", 5411145621677574008),
    "clock": ("⌛", 5332597404342449486),
    "star": ("🌟", 5397889432751735081),
    "sparkles": ("✨", 5397985743098381815),
    "fire": ("🔥", 5409210524162360818),
    "gem": ("💎", 5398071363271426906),
    "link": ("🔗", 5411527152212411235),
}

_CUSTOM_EMOJI_RE = re.compile(
    r'<tg-emoji\s+emoji-id=["\']?(\d+)["\']?\s*>(.*?)</tg-emoji>', re.S
)
_TAG_RE = re.compile(r"<[^>]+>")


def _ce(key: str) -> str:
    char, doc_id = EMOJI[key]
    return f'<tg-emoji emoji-id="{doc_id}">{char}</tg-emoji>'


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _extract_arg_with_emoji(message, skip_tokens: int = 0) -> str:
    """Берёт текст аргумента из message.raw_text и сохраняет Telegram Premium emoji
    в виде <tg-emoji emoji-id="ID">символ</tg-emoji>."""
    raw = message.raw_text or ""
    parts = raw.split(maxsplit=skip_tokens + 1)
    if len(parts) <= skip_tokens + 1:
        return ""

    arg = parts[skip_tokens + 1]
    start_char = raw.find(arg)
    if start_char == -1:
        return arg

    entities = message.entities or []
    customs = [
        e for e in entities if isinstance(e, MessageEntityCustomEmoji)
    ]
    if not customs:
        return arg

    base_u16 = _utf16_len(raw[:start_char])
    arg_u16_end = base_u16 + _utf16_len(arg)
    arg_u16 = arg.encode("utf-16-le")

    repls = []
    for e in sorted(customs, key=lambda x: x.offset):
        e_start = e.offset
        e_end = e.offset + e.length
        if e_start < base_u16 or e_end > arg_u16_end:
            continue
        rel_start = (e_start - base_u16) * 2
        rel_end = (e_end - base_u16) * 2
        char = arg_u16[rel_start:rel_end].decode("utf-16-le", errors="replace")
        repls.append((rel_start, rel_end, e.document_id, char))

    if not repls:
        return arg

    chunks = []
    cursor = 0
    for rel_start, rel_end, doc_id, char in repls:
        chunks.append(arg_u16[cursor:rel_start].decode("utf-16-le", errors="replace"))
        chunks.append(f'<tg-emoji emoji-id="{doc_id}">{char}</tg-emoji>')
        cursor = rel_end
    chunks.append(arg_u16[cursor:].decode("utf-16-le", errors="replace"))
    return "".join(chunks)


def _render_custom_emojis(text: str):
    entities = []
    out = []
    pos = 0

    for m in _CUSTOM_EMOJI_RE.finditer(text):
        before = _TAG_RE.sub("", text[pos : m.start()])
        out.append(before)

        doc_id = int(m.group(1))
        inner = _TAG_RE.sub("", m.group(2)) or "✨"
        offset = _utf16_len("".join(out))
        out.append(inner)
        entities.append(
            MessageEntityCustomEmoji(
                offset=offset,
                length=_utf16_len(inner),
                document_id=doc_id,
            )
        )
        pos = m.end()

    out.append(_TAG_RE.sub("", text[pos:]))
    return "".join(out), entities


def require_sub(func):
    @wraps(func)
    async def wrapper(self, message, *args, **kwargs):
        if not await self._check_sub():
            await utils.answer(message, self.strings["no_sub"])
            return
        return await func(self, message, *args, **kwargs)

    return wrapper


def _bare_id(cid) -> str:
    s = str(int(cid))
    if s.startswith("-100"):
        return s[4:]
    return str(abs(int(cid)))


def _marked_id(cid) -> int:
    return int(f"-100{_bare_id(cid)}")


@loader.tds
class FirstCommentMod(loader.Module):
    """Автокомментарии под постами в каналах"""

    strings = {
        "name": "FirstComment",
        "no_sub": (
            f"{_ce('warn')} <b>Для использования модуля нужна подписка на канал разработчика!</b>\n"
            f"{_ce('link')} Подпишись: https://t.me/{SUB_CHANNEL}"
        ),
        "enabled": f"{_ce('check')} <b>Автокомментарии включены.</b>",
        "disabled": f"{_ce('mute')} <b>Автокомментарии выключены.</b>",
        "added": f"{_ce('check')} <b>Канал <code>{{}}</code> добавлен.</b>",
        "already": f"{_ce('warn')} <b>Канал <code>{{}}</code> уже в списке.</b>",
        "removed": f"{_ce('cross')} <b>Канал <code>{{}}</code> удалён.</b>",
        "not_found": f"{_ce('warn')} <b>Канал не найден в списке.</b>",
        "not_channel": f"{_ce('warn')} <b>Указанный чат не является каналом.</b>",
        "no_args": f"{_ce('bulb')} <b>Укажи @username или ID канала.</b>",
        "text_set": f"{_ce('pencil')} <b>Общий текст обновлён (режим: текст):</b>\n<code>{{}}</code>",
        "text_added": f"{_ce('sparkles')} <b>Текст добавлен в общий пул (<code>{{}}</code>):</b>\n<code>{{}}</code>",
        "texts_cleared": f"{_ce('cross')} <b>Общий список текстов очищен.</b>",
        "texts_list": f"{_ce('folder')} <b>Общие тексты:</b>\n{{}}",
        "texts_empty": f"{_ce('bulb')} <b>Общий список текстов пуст.</b>",
        "ch_text_set": f"{_ce('pencil')} <b>Текст для <code>{{}}</code> задан:</b>\n<code>{{}}</code>",
        "ch_text_added": f"{_ce('sparkles')} <b>Текст добавлен для <code>{{}}</code> (<code>{{}}</code>):</b>\n<code>{{}}</code>",
        "ch_texts_cleared": f"{_ce('cross')} <b>Личные тексты для <code>{{}}</code> очищены.</b>",
        "ch_texts_list": f"{_ce('folder')} <b>Тексты для <code>{{}}</code>:</b>\n{{}}",
        "ch_texts_empty": f"{_ce('bulb')} <b>Для <code>{{}}</code> нет своих текстов (берутся общие).</b>",
        "delay_set": f"{_ce('clock')} <b>Задержка: <code>{{}}</code> сек.</b>",
        "list_empty": f"{_ce('box')} <b>Список каналов пуст.</b>",
        "list_header": f"{_ce('pin')} <b>Каналы:</b>\n",
        "bad_delay": f"{_ce('warn')} <b>Укажи число от 0 до 60 (например, 0 или 1.5).</b>",
        "sticker_set": f"{_ce('star')} <b>Стикер сохранён. Режим переключён на sticker.</b>",
        "sticker_added": f"{_ce('star')} <b>Стикер добавлен (всего: <code>{{}}</code>).</b>",
        "sticker_cleared": f"{_ce('cross')} <b>Стикеры очищены. Режим: text.</b>",
        "no_reply_sticker": f"{_ce('warn')} <b>Ответь на стикер.</b>",
        "mode_changed": f"{_ce('gear')} <b>Режим: <code>{{}}</code></b>",
        "bad_mode": f"{_ce('warn')} <b>Доступно: <code>text</code>, <code>sticker</code>, <code>both</code>.</b>",
        "help": (
            f"{_ce('rocket')} <b>Инструкция FirstComment</b>\n\n"
            f"{_ce('pin')} <b>Каналы:</b>\n"
            "• <code>.fcadd @chan / id</code> - добавить канал\n"
            "• <code>.fcdel @chan / id</code> - удалить канал\n"
            "• <code>.fclist</code> - список каналов\n"
            "• <code>.fctoggle</code> - вкл/выкл автокомменты\n\n"
            f"{_ce('pencil')} <b>Тексты:</b>\n"
            "• <code>.fctext текст</code> - заменить общий пул на один текст\n"
            "• <code>.fcaddtext текст</code> - дописать текст в общий пул\n"
            "• <code>.fctexts</code> / <code>.fccleartexts</code> - список / очистка\n"
            "• <code>.fcchtext @chan текст</code> - заменить тексты канала на один\n"
            "• <code>.fcchaddtext @chan текст</code> - дописать текст в пул канала\n"
            "• <code>.fcchtexts @chan</code> / <code>.fcchcleartexts @chan</code>\n\n"
            f"{_ce('star')} <b>Стикеры и режим:</b>\n"
            "• <code>.fcsticker</code> - заменить список на один стикер (реплаем)\n"
            "• <code>.fcaddsticker</code> - дописать стикер в пул (реплаем)\n"
            "• <code>.fcclearstickers</code> - очистить пул стикеров (режим <code>text</code>)\n"
            "• <code>.fcmode text|sticker|both</code> - режим отправки\n"
            "• <code>.fcdelay сек</code> - задержка (0-60)\n\n"
            f"{_ce('bulb')} <b>Примеры текстов:</b>\n"
            "• Без прем-эмодзи: <code>.fctext Первый пост</code>\n"
            f"• С прем-эмодзи: <code>.fctext Первый</code> {_ce('rocket')} - просто вставь прем-эмодзи прямо в сообщение, модуль сам сохранит его\n\n"
            f"{_ce('star')} <b>Примеры со стикерами:</b>\n"
            "• Один стикер: реплай на стикер + <code>.fcsticker</code>\n"
            "• Набор случайных стикеров: <code>.fcsticker</code> на первый, затем <code>.fcaddsticker</code> на следующие\n"
            "• Чередовать текст и стикеры: <code>.fcmode both</code>\n"
            "• Вернуться только на текст: <code>.fcclearstickers</code> или <code>.fcmode text</code>"
        ),
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "texts",
                [
                    f"Первый! {_ce('rocket')}",
                    f"Топ пост {_ce('fire')}",
                    f"Интересно {_ce('gem')}",
                ],
                lambda: "Общий список текстов",
                validator=loader.validators.Series(),
            ),
            loader.ConfigValue(
                "delay",
                0.0,
                lambda: "Задержка перед отправкой (сек)",
                validator=loader.validators.Float(minimum=0.0, maximum=60.0),
            ),
            loader.ConfigValue(
                "mode",
                "text",
                lambda: "Режим: text, sticker, both",
                validator=loader.validators.Choice(["text", "sticker", "both"]),
            ),
        )
        self._seen_groups = deque(maxlen=64)
        self._sub_ok_until = 0.0
        self._me_id = None

    async def client_ready(self, client, db):
        self.client = client
        self.db = db
        me = await client.get_me()
        self._me_id = me.id
        self.channels = [int(x) for x in db.get(DB_KEY, "channels", [])]
        self.active = bool(db.get(DB_KEY, "active", True))
        self.stickers = list(db.get(DB_KEY, "stickers", []))
        self.channel_texts = dict(db.get(DB_KEY, "channel_texts", {}))

    async def _check_sub(self) -> bool:
        now = time.monotonic()
        if now < self._sub_ok_until:
            return True
        try:
            me_id = self._me_id or (await self.client.get_me()).id
            self._me_id = me_id
            await self.client(GetParticipantRequest(SUB_CHANNEL, me_id))
            self._sub_ok_until = now + SUB_CACHE_TTL
            return True
        except UserNotParticipantError:
            self._sub_ok_until = 0.0
            return False
        except Exception as e:
            logger.warning("FirstComment sub check: %s", e)
            return True

    async def _parse_channel(self, raw: str, fallback_int: bool = False):
        raw = raw.strip()
        if raw.startswith("-100") and raw[4:].isdigit():
            return int(raw)
        if raw.isdigit():
            return int(f"-100{raw}")
        try:
            ent = await self.client.get_entity(raw)
            if not isinstance(ent, Channel):
                raise TypeError("not_channel")
            return get_peer_id(ent)
        except TypeError:
            raise
        except Exception:
            if fallback_int and raw.lstrip("-").isdigit():
                return _marked_id(int(raw))
            raise

    def _has_channel(self, chat_id: int) -> bool:
        target = _bare_id(chat_id)
        return any(_bare_id(c) == target for c in self.channels)

    def _ch_key(self, chat_id: int) -> str:
        target = _bare_id(chat_id)
        for k in self.channel_texts:
            try:
                if _bare_id(k) == target:
                    return k
            except (ValueError, TypeError):
                continue
        return str(_marked_id(chat_id))

    @staticmethod
    def _pack_sticker(msg):
        if not msg or not msg.document:
            return None
        doc = msg.document
        if not msg.sticker and not any(
            isinstance(a, DocumentAttributeSticker) for a in doc.attributes
        ):
            return None
        return {
            "id": doc.id,
            "access_hash": doc.access_hash,
            "file_reference": doc.file_reference.hex() if doc.file_reference else "",
            "chat_id": msg.chat_id,
            "msg_id": msg.id,
        }

    @staticmethod
    def _to_input_doc(st: dict) -> InputDocument:
        raw_ref = st.get("file_reference", "")
        try:
            ref = bytes.fromhex(raw_ref) if raw_ref else b""
        except ValueError:
            ref = b""
        return InputDocument(
            id=int(st["id"]),
            access_hash=int(st["access_hash"]),
            file_reference=ref,
        )

    async def _refresh_sticker(self, st: dict) -> bool:
        chat_id = st.get("chat_id")
        msg_id = st.get("msg_id")
        if not chat_id or not msg_id:
            return False
        try:
            msg = await self.client.get_messages(chat_id, ids=msg_id)
            if not msg or not msg.document or not msg.document.file_reference:
                return False
            st["file_reference"] = msg.document.file_reference.hex()
            self.db.set(DB_KEY, "stickers", self.stickers)
            return True
        except Exception as e:
            logger.warning("FirstComment sticker refresh failed: %s", e)
            return False

    @loader.command(ru_doc="Инструкция по использованию модуля")
    @require_sub
    async def fchelp(self, message):
        await utils.answer(message, self.strings["help"])

    @loader.command(ru_doc="Вкл/выкл автокомментирование")
    @require_sub
    async def fctoggle(self, message):
        self.active = not self.active
        self.db.set(DB_KEY, "active", self.active)
        await utils.answer(
            message, self.strings["enabled" if self.active else "disabled"]
        )

    @loader.command(ru_doc="<@username/id> - добавить канал")
    @require_sub
    async def fcadd(self, message):
        args = utils.get_args_raw(message)
        if not args:
            return await utils.answer(message, self.strings["no_args"])

        try:
            cid = await self._parse_channel(args)
        except TypeError:
            return await utils.answer(message, self.strings["not_channel"])
        except Exception as e:
            return await utils.answer(
                message, f"<b>Ошибка:</b> <code>{utils.escape_html(str(e))}</code>"
            )

        if self._has_channel(cid):
            return await utils.answer(message, self.strings["already"].format(cid))

        self.channels.append(cid)
        self.db.set(DB_KEY, "channels", self.channels)
        await utils.answer(message, self.strings["added"].format(cid))

    @loader.command(ru_doc="<@username/id> - удалить канал")
    @require_sub
    async def fcdel(self, message):
        args = utils.get_args_raw(message)
        if not args:
            return await utils.answer(message, self.strings["no_args"])

        try:
            cid = await self._parse_channel(args, fallback_int=True)
        except Exception:
            cid = None

        if cid is None:
            return await utils.answer(message, self.strings["not_found"])

        target = _bare_id(cid)
        match = next((c for c in self.channels if _bare_id(c) == target), None)
        if match is None:
            return await utils.answer(message, self.strings["not_found"])

        self.channels.remove(match)
        self.db.set(DB_KEY, "channels", self.channels)
        await utils.answer(message, self.strings["removed"].format(match))

    @loader.command(ru_doc="Список отслеживаемых каналов")
    @require_sub
    async def fclist(self, message):
        if not self.channels:
            return await utils.answer(message, self.strings["list_empty"])

        lines = []
        for cid in self.channels:
            custom = self.channel_texts.get(self._ch_key(cid))
            tag = f" (свои: {len(custom)})" if custom else " (общие)"
            lines.append(f"• <code>{cid}</code>{tag}")
        await utils.answer(message, self.strings["list_header"] + "\n".join(lines))

    @loader.command(ru_doc="<текст> - заменить общий текст")
    @require_sub
    async def fctext(self, message):
        text = _extract_arg_with_emoji(message, skip_tokens=0)
        if not text:
            return await utils.answer(message, "<b>Укажи текст.</b>")

        self.config["texts"] = [text]
        self.config["mode"] = "text"
        await utils.answer(
            message, self.strings["text_set"].format(utils.escape_html(text))
        )

    @loader.command(ru_doc="<текст> - добавить текст в общий пул")
    @require_sub
    async def fcaddtext(self, message):
        text = _extract_arg_with_emoji(message, skip_tokens=0)
        if not text:
            return await utils.answer(message, "<b>Укажи текст.</b>")

        texts = list(self.config["texts"] or [])
        texts.append(text)
        self.config["texts"] = texts
        self.config["mode"] = "text"
        await utils.answer(
            message,
            self.strings["text_added"].format(len(texts), utils.escape_html(text)),
        )

    @loader.command(ru_doc="Показать общие тексты")
    @require_sub
    async def fctexts(self, message):
        texts = list(self.config["texts"] or [])
        if not texts:
            return await utils.answer(message, self.strings["texts_empty"])

        body = "\n".join(
            f"{i}. <code>{utils.escape_html(str(t))}</code>"
            for i, t in enumerate(texts, 1)
        )
        await utils.answer(message, self.strings["texts_list"].format(body))

    @loader.command(ru_doc="Очистить общие тексты")
    @require_sub
    async def fccleartexts(self, message):
        self.config["texts"] = []
        await utils.answer(message, self.strings["texts_cleared"])

    @loader.command(ru_doc="<@username/id> <текст> - заменить текст для канала")
    @require_sub
    async def fcchtext(self, message):
        parts = utils.get_args_raw(message).split(maxsplit=1)
        if len(parts) < 2:
            return await utils.answer(message, "<code>.fcchtext @channel текст</code>")

        text = _extract_arg_with_emoji(message, skip_tokens=1)
        try:
            cid = await self._parse_channel(parts[0])
        except TypeError:
            return await utils.answer(message, self.strings["not_channel"])
        except Exception as e:
            return await utils.answer(
                message, f"<b>Ошибка:</b> <code>{utils.escape_html(str(e))}</code>"
            )

        self.channel_texts[self._ch_key(cid)] = [text]
        self.db.set(DB_KEY, "channel_texts", self.channel_texts)
        await utils.answer(
            message,
            self.strings["ch_text_set"].format(cid, utils.escape_html(text)),
        )

    @loader.command(ru_doc="<@username/id> <текст> - добавить текст для канала")
    @require_sub
    async def fcchaddtext(self, message):
        parts = utils.get_args_raw(message).split(maxsplit=1)
        if len(parts) < 2:
            return await utils.answer(message, "<code>.fcchaddtext @channel текст</code>")

        text = _extract_arg_with_emoji(message, skip_tokens=1)
        try:
            cid = await self._parse_channel(parts[0])
        except TypeError:
            return await utils.answer(message, self.strings["not_channel"])
        except Exception as e:
            return await utils.answer(
                message, f"<b>Ошибка:</b> <code>{utils.escape_html(str(e))}</code>"
            )

        key = self._ch_key(cid)
        pool = list(self.channel_texts.get(key, []))
        pool.append(text)
        self.channel_texts[key] = pool
        self.db.set(DB_KEY, "channel_texts", self.channel_texts)
        await utils.answer(
            message,
            self.strings["ch_text_added"].format(
                cid, len(pool), utils.escape_html(text)
            ),
        )

    @loader.command(ru_doc="<@username/id> - тексты канала")
    @require_sub
    async def fcchtexts(self, message):
        args = utils.get_args_raw(message)
        if not args:
            return await utils.answer(message, self.strings["no_args"])

        try:
            cid = await self._parse_channel(args, fallback_int=True)
        except Exception:
            return await utils.answer(message, self.strings["no_args"])

        pool = self.channel_texts.get(self._ch_key(cid), [])
        if not pool:
            return await utils.answer(message, self.strings["ch_texts_empty"].format(cid))

        body = "\n".join(
            f"{i}. <code>{utils.escape_html(str(t))}</code>"
            for i, t in enumerate(pool, 1)
        )
        await utils.answer(message, self.strings["ch_texts_list"].format(cid, body))

    @loader.command(ru_doc="<@username/id> - очистить тексты канала")
    @require_sub
    async def fcchcleartexts(self, message):
        args = utils.get_args_raw(message)
        if not args:
            return await utils.answer(message, self.strings["no_args"])

        try:
            cid = await self._parse_channel(args, fallback_int=True)
        except Exception:
            return await utils.answer(message, self.strings["no_args"])

        key = self._ch_key(cid)
        if key in self.channel_texts:
            del self.channel_texts[key]
            self.db.set(DB_KEY, "channel_texts", self.channel_texts)
        await utils.answer(message, self.strings["ch_texts_cleared"].format(cid))

    @loader.command(ru_doc="Ответом на стикер - заменить список на один стикер")
    @require_sub
    async def fcsticker(self, message):
        data = self._pack_sticker(await message.get_reply_message())
        if not data:
            return await utils.answer(message, self.strings["no_reply_sticker"])

        self.stickers = [data]
        self.db.set(DB_KEY, "stickers", self.stickers)
        self.config["mode"] = "sticker"
        await utils.answer(message, self.strings["sticker_set"])

    @loader.command(ru_doc="Ответом на стикер - дописать стикер в пул")
    @require_sub
    async def fcaddsticker(self, message):
        data = self._pack_sticker(await message.get_reply_message())
        if not data:
            return await utils.answer(message, self.strings["no_reply_sticker"])

        self.stickers.append(data)
        self.db.set(DB_KEY, "stickers", self.stickers)
        await utils.answer(
            message, self.strings["sticker_added"].format(len(self.stickers))
        )

    @loader.command(ru_doc="Очистить пул стикеров")
    @require_sub
    async def fcclearstickers(self, message):
        self.stickers = []
        self.db.set(DB_KEY, "stickers", self.stickers)
        self.config["mode"] = "text"
        await utils.answer(message, self.strings["sticker_cleared"])

    @loader.command(ru_doc="<text|sticker|both> - режим отправки")
    @require_sub
    async def fcmode(self, message):
        args = utils.get_args_raw(message).strip().lower()
        if args not in ("text", "sticker", "both"):
            return await utils.answer(message, self.strings["bad_mode"])

        self.config["mode"] = args
        await utils.answer(message, self.strings["mode_changed"].format(args))

    @loader.command(ru_doc="<сек> - задержка")
    @require_sub
    async def fcdelay(self, message):
        args = utils.get_args_raw(message).strip()
        try:
            val = float(args.replace(",", "."))
            if not math.isfinite(val) or not (0.0 <= val <= 60.0):
                raise ValueError
        except (ValueError, AttributeError):
            return await utils.answer(message, self.strings["bad_delay"])

        self.config["delay"] = val
        await utils.answer(message, self.strings["delay_set"].format(val))

    async def _send_comment(self, msg_obj, use_sticker: bool, texts: list):
        if use_sticker:
            st = random.choice(self.stickers)
            try:
                await self.client.send_file(
                    msg_obj.peer_id, self._to_input_doc(st), reply_to=msg_obj.id
                )
            except FileReferenceExpiredError:
                if await self._refresh_sticker(st):
                    await self.client.send_file(
                        msg_obj.peer_id, self._to_input_doc(st), reply_to=msg_obj.id
                    )
                elif texts:
                    chosen = random.choice(texts)
                    plain, ents = _render_custom_emojis(chosen)
                    await self.client.send_message(
                        msg_obj.peer_id,
                        plain,
                        formatting_entities=ents or None,
                        reply_to=msg_obj.id,
                    )
        else:
            chosen = random.choice(texts)
            plain, ents = _render_custom_emojis(chosen)
            await self.client.send_message(
                msg_obj.peer_id,
                plain,
                formatting_entities=ents or None,
                reply_to=msg_obj.id,
            )

    async def _get_discussion(self, peer, msg_id: int, retry: bool):
        for attempt in range(2 if retry else 1):
            try:
                disc = await self.client(
                    GetDiscussionMessageRequest(peer=peer, msg_id=msg_id)
                )
                if disc.messages:
                    return disc.messages[0]
            except MsgIdInvalidError:
                if attempt == 0 and retry:
                    await asyncio.sleep(0.5)
                    continue
                return None
            if attempt == 0 and retry:
                await asyncio.sleep(0.5)
        return None

    @loader.watcher("only_channels")
    async def watcher(self, message):
        if not self.active or not self.channels or getattr(message, "action", None):
            return

        chat_id = int(utils.get_chat_id(message))
        if not self._has_channel(chat_id):
            return

        if message.grouped_id:
            if message.grouped_id in self._seen_groups:
                return
            self._seen_groups.append(message.grouped_id)

        if not await self._check_sub():
            return

        ch_texts = self.channel_texts.get(self._ch_key(chat_id))
        texts = list(ch_texts) if ch_texts else list(self.config["texts"] or [])
        has_stickers = bool(self.stickers)
        mode = self.config["mode"]

        if mode == "sticker":
            use_sticker = has_stickers
        elif mode == "both":
            if has_stickers and texts:
                use_sticker = bool(random.getrandbits(1))
            else:
                use_sticker = has_stickers
        else:
            use_sticker = False

        if not use_sticker and not texts:
            return

        delay = self.config["delay"]
        if delay > 0:
            await asyncio.sleep(delay)

        try:
            msg_obj = await self._get_discussion(
                message.chat_id, message.id, retry=(delay == 0)
            )
            if not msg_obj:
                return
            try:
                await self._send_comment(msg_obj, use_sticker, texts)
            except FloodWaitError as e:
                if e.seconds <= 60:
                    await asyncio.sleep(e.seconds)
                    await self._send_comment(msg_obj, use_sticker, texts)
        except FloodWaitError as e:
            if e.seconds <= 60:
                await asyncio.sleep(e.seconds)
                try:
                    msg_obj = await self._get_discussion(
                        message.chat_id, message.id, retry=False
                    )
                    if msg_obj:
                        await self._send_comment(msg_obj, use_sticker, texts)
                except (
                    ChatWriteForbiddenError,
                    MsgIdInvalidError,
                    ChannelPrivateError,
                    UserBannedInChannelError,
                    FloodWaitError,
                ):
                    pass
        except (
            ChatWriteForbiddenError,
            MsgIdInvalidError,
            ChannelPrivateError,
            UserBannedInChannelError,
        ):
            pass
        except Exception as e:
            logger.exception("FirstComment error in %s: %s", chat_id, e)
