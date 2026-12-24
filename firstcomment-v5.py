# meta developer: @ReMMods, @KaguraReMM, @remiuc
# meta banner: https://github.com/KaguraReMM/presidential/raw/refs/heads/main/Picsart_26-12-24_01-52-46-154.png

import asyncio
import logging
import math
import random
import re
import time
from collections import deque
from datetime import datetime
from functools import wraps

from telethon.errors import (
    ChannelPrivateError,
    ChatWriteForbiddenError,
    FloodWaitError,
    MsgIdInvalidError,
    UserBannedInChannelError,
    UserNotParticipantError,
)
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.functions.messages import GetDiscussionMessageRequest
from telethon.tl.types import Channel, MessageEntityCustomEmoji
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
    raw = message.raw_text or ""
    parts = raw.split(maxsplit=skip_tokens + 1)
    if len(parts) <= skip_tokens + 1:
        return ""

    arg = parts[skip_tokens + 1]
    start_char = raw.find(arg)
    if start_char == -1:
        return arg

    entities = message.entities or []
    customs = [e for e in entities if isinstance(e, MessageEntityCustomEmoji)]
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


def _format_preview(text: str) -> str:
    out = []
    pos = 0
    for m in _CUSTOM_EMOJI_RE.finditer(text):
        out.append(utils.escape_html(text[pos : m.start()]))
        doc_id = m.group(1)
        inner = utils.escape_html(_TAG_RE.sub("", m.group(2)) or "✨")
        out.append(f'<tg-emoji emoji-id="{doc_id}">{inner}</tg-emoji>')
        pos = m.end()
    out.append(utils.escape_html(text[pos:]))
    return "".join(out)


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


def _fmt_time(ts) -> str:
    if not ts:
        return "ещё не отправлялось"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y %H:%M:%S")
    except (ValueError, TypeError, OSError):
        return "ещё не отправлялось"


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
        "added": f"{_ce('check')} <b>Канал {{}} добавлен.</b>",
        "already": f"{_ce('warn')} <b>Канал {{}} уже в списке.</b>",
        "removed": f"{_ce('cross')} <b>Канал {{}} и его личные тексты удалены.</b>",
        "not_found": f"{_ce('warn')} <b>Канал не найден в списке.</b>",
        "not_channel": f"{_ce('warn')} <b>Указанный чат не является каналом.</b>",
        "no_args": f"{_ce('bulb')} <b>Укажи @username или ID канала.</b>",
        "text_set": f"{_ce('pencil')} <b>Общий текст обновлён:</b>\n{{}}",
        "text_added": f"{_ce('sparkles')} <b>Текст добавлен в общий пул (<code>{{}}</code>):</b>\n{{}}",
        "texts_cleared": f"{_ce('cross')} <b>Общий список текстов очищен.</b>",
        "all_texts_cleared": f"{_ce('cross')} <b>Все тексты (общие и по всем каналам) полностью очищены.</b>",
        "ch_text_added": f"{_ce('sparkles')} <b>Текст добавлен для {{}} (<code>{{}}</code>):</b>\n{{}}",
        "ch_texts_cleared": f"{_ce('cross')} <b>Личные тексты для {{}} очищены.</b>",
        "delay_set": f"{_ce('clock')} <b>Задержка: <code>{{}}</code> сек.</b>",
        "list_empty": f"{_ce('box')} <b>Список каналов пуст.</b>",
        "bad_delay": f"{_ce('warn')} <b>Укажи число от 0 до 60 (например, 0 или 1.5).</b>",
        "del_panel": f"{_ce('cross')} <b>Выбери канал для удаления</b>\n<i>Вместе с каналом очистятся и его личные тексты.</i>",
        "help": (
            f"{_ce('rocket')} <b>Инструкция FirstComment</b>\n\n"
            f"{_ce('pin')} <b>Каналы:</b>\n"
            "• <code>.fcadd @chan / id</code> - добавить канал\n"
            "• <code>.fcdel</code> - панель удаления каналов\n"
            "• <code>.fcdel @chan / id</code> - сразу удалить канал и его тексты\n"
            "• <code>.fclist</code> - полная информация: каналы, тексты, последняя отправка\n"
            "• <code>.fctoggle</code> - вкл/выкл автокомменты\n\n"
            f"{_ce('pencil')} <b>Тексты:</b>\n"
            "• <code>.fctext текст</code> - заменить общий пул на один текст\n"
            "• <code>.fcaddtext текст</code> - дописать текст в общий пул\n"
            "• <code>.fccleartexts</code> - очистить общие тексты\n"
            "• <code>.fcchaddtext @chan текст</code> - дописать личный текст каналу\n"
            "• <code>.fcchcleartexts @chan</code> - очистить личные тексты канала\n"
            "• <code>.fcclearalltexts</code> - очистить вообще все тексты (общие и всех каналов)\n\n"
            f"{_ce('gear')} <b>Настройки:</b>\n"
            "• <code>.fcdelay сек</code> - задержка перед отправкой (0-60)\n\n"
            f"{_ce('bulb')} <b>Примеры:</b>\n"
            "• Обычный текст: <code>.fctext Первый пост</code>\n"
            f"• С прем-эмодзи: <code>.fctext Первый</code> {_ce('rocket')} - просто вставь эмодзи прямо в сообщение"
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
        self.channel_texts = dict(db.get(DB_KEY, "channel_texts", {}))
        self.channel_meta = dict(db.get(DB_KEY, "channel_meta", {}))
        self.last_sent = dict(db.get(DB_KEY, "last_sent", {}))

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

    def _save_meta(self, cid: int, ent):
        key = str(_marked_id(cid))
        meta = {
            "title": getattr(ent, "title", None) or "",
            "username": getattr(ent, "username", None) or "",
        }
        self.channel_meta[key] = meta
        self.db.set(DB_KEY, "channel_meta", self.channel_meta)
        return meta

    async def _get_meta(self, cid: int) -> dict:
        key = str(_marked_id(cid))
        meta = self.channel_meta.get(key)
        if meta and (meta.get("title") or meta.get("username")):
            return meta
        try:
            ent = await self.client.get_entity(cid)
            return self._save_meta(cid, ent)
        except Exception:
            return {"title": "", "username": ""}

    async def _channel_display(self, cid: int) -> str:
        meta = await self._get_meta(cid)
        title = meta.get("title") or ""
        username = meta.get("username") or ""
        if title and username:
            return f"<b>{utils.escape_html(title)}</b> (@{utils.escape_html(username)})"
        if username:
            return f"<b>@{utils.escape_html(username)}</b>"
        if title:
            return f"<b>{utils.escape_html(title)}</b>"
        return f"<code>{cid}</code>"

    async def _channel_btn_label(self, cid: int) -> str:
        meta = await self._get_meta(cid)
        username = meta.get("username") or ""
        title = meta.get("title") or ""
        if username:
            label = f"@{username}"
        elif title:
            label = title
        else:
            label = str(cid)
        if len(label) > 28:
            label = label[:27] + "…"
        return f"🗑 {label}"

    async def _parse_channel(self, raw: str, fallback_int: bool = False):
        raw = raw.strip()
        if raw.startswith("-100") and raw[4:].isdigit():
            cid = int(raw)
            try:
                ent = await self.client.get_entity(cid)
                if isinstance(ent, Channel):
                    self._save_meta(cid, ent)
            except Exception:
                pass
            return cid
        if raw.isdigit():
            cid = int(f"-100{raw}")
            try:
                ent = await self.client.get_entity(cid)
                if isinstance(ent, Channel):
                    self._save_meta(cid, ent)
            except Exception:
                pass
            return cid
        try:
            ent = await self.client.get_entity(raw)
            if not isinstance(ent, Channel):
                raise TypeError("not_channel")
            cid = get_peer_id(ent)
            self._save_meta(cid, ent)
            return cid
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

    def _remove_channel_data(self, cid: int) -> bool:
        target = _bare_id(cid)
        match = next((c for c in self.channels if _bare_id(c) == target), None)
        if match is None:
            return False

        self.channels.remove(match)
        self.db.set(DB_KEY, "channels", self.channels)

        for store, key_name in (
            (self.channel_texts, "channel_texts"),
            (self.channel_meta, "channel_meta"),
            (self.last_sent, "last_sent"),
        ):
            to_del = []
            for k in store:
                if k == "_global":
                    continue
                try:
                    if _bare_id(k) == target:
                        to_del.append(k)
                except (ValueError, TypeError):
                    continue
            if to_del:
                for k in to_del:
                    del store[k]
                self.db.set(DB_KEY, key_name, store)

        return True

    async def _build_del_markup(self):
        rows = []
        for cid in self.channels:
            label = await self._channel_btn_label(cid)
            rows.append([{"text": label, "callback": self._cb_del, "args": (cid,)}])
        rows.append([{"text": "❌ Закрыть", "callback": self._cb_close}])
        return rows

    async def _cb_del(self, call, cid: int):
        label = await self._channel_display(cid)
        self._remove_channel_data(cid)

        if not self.channels:
            await call.edit(
                text=f"{self.strings['removed'].format(label)}\n\n{self.strings['list_empty']}",
                reply_markup=None,
            )
            return

        markup = await self._build_del_markup()
        await call.edit(
            text=f"{self.strings['removed'].format(label)}\n\n{self.strings['del_panel']}",
            reply_markup=markup,
        )

    async def _cb_close(self, call):
        await call.delete()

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

        label = await self._channel_display(cid)
        if self._has_channel(cid):
            return await utils.answer(message, self.strings["already"].format(label))

        self.channels.append(cid)
        self.db.set(DB_KEY, "channels", self.channels)
        await utils.answer(message, self.strings["added"].format(label))

    @loader.command(ru_doc="[<@username/id>] - панель удаления или удалить канал")
    @require_sub
    async def fcdel(self, message):
        args = utils.get_args_raw(message).strip()
        if not args:
            if not self.channels:
                return await utils.answer(message, self.strings["list_empty"])
            markup = await self._build_del_markup()
            await self.inline.form(
                text=self.strings["del_panel"],
                message=message,
                reply_markup=markup,
            )
            return

        try:
            cid = await self._parse_channel(args, fallback_int=True)
        except Exception:
            cid = None

        if cid is None:
            return await utils.answer(message, self.strings["not_found"])

        label = await self._channel_display(cid)
        if not self._remove_channel_data(cid):
            return await utils.answer(message, self.strings["not_found"])

        await utils.answer(message, self.strings["removed"].format(label))

    @loader.command(ru_doc="Полная информация о каналах и текстах")
    @require_sub
    async def fclist(self, message):
        status = (
            f"{_ce('check')} Включено" if self.active else f"{_ce('mute')} Выключено"
        )
        delay = self.config["delay"]
        global_last = _fmt_time(self.last_sent.get("_global"))

        parts = [
            f"{_ce('rocket')} <b>FirstComment - Сводка</b>",
            f"• <b>Статус:</b> {status}",
            f"• <b>Задержка:</b> <code>{delay}</code> сек.",
            f"• <b>Последняя отправка:</b> <code>{global_last}</code>",
        ]

        global_texts = list(self.config["texts"] or [])
        parts.append("")
        parts.append(
            f"{_ce('folder')} <b>Общие тексты (<code>{len(global_texts)}</code>):</b>"
        )
        if global_texts:
            for i, t in enumerate(global_texts, 1):
                parts.append(f"  {i}. {_format_preview(str(t))}")
        else:
            parts.append("  <i>Пусто</i>")

        parts.append("")
        parts.append(
            f"{_ce('pin')} <b>Каналы (<code>{len(self.channels)}</code>):</b>"
        )
        if not self.channels:
            parts.append("  <i>Список каналов пуст</i>")
        else:
            for idx, cid in enumerate(self.channels, 1):
                label = await self._channel_display(cid)
                key = self._ch_key(cid)
                ch_last = _fmt_time(
                    self.last_sent.get(str(_marked_id(cid)))
                    or self.last_sent.get(key)
                )
                custom = self.channel_texts.get(key) or []

                parts.append(f"\n<b>{idx}.</b> {label} [<code>{cid}</code>]")
                parts.append(f"  {_ce('clock')} <b>Последнее соо:</b> <code>{ch_last}</code>")
                if custom:
                    parts.append(
                        f"  {_ce('pencil')} <b>Свои тексты (<code>{len(custom)}</code>):</b>"
                    )
                    for i, t in enumerate(custom, 1):
                        parts.append(f"    {i}. {_format_preview(str(t))}")
                else:
                    parts.append(
                        f"  {_ce('pencil')} <b>Тексты:</b> <i>общие ({len(global_texts)})</i>"
                    )

        await utils.answer(message, "\n".join(parts))

    @loader.command(ru_doc="<текст> - заменить общий текст")
    @require_sub
    async def fctext(self, message):
        text = _extract_arg_with_emoji(message, skip_tokens=0)
        if not text:
            return await utils.answer(message, "<b>Укажи текст.</b>")

        self.config["texts"] = [text]
        await utils.answer(
            message, self.strings["text_set"].format(_format_preview(text))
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
        await utils.answer(
            message,
            self.strings["text_added"].format(len(texts), _format_preview(text)),
        )

    @loader.command(ru_doc="Очистить общие тексты")
    @require_sub
    async def fccleartexts(self, message):
        self.config["texts"] = []
        await utils.answer(message, self.strings["texts_cleared"])

    @loader.command(ru_doc="Очистить вообще все тексты (общие и всех каналов)")
    @require_sub
    async def fcclearalltexts(self, message):
        self.config["texts"] = []
        self.channel_texts = {}
        self.db.set(DB_KEY, "channel_texts", self.channel_texts)
        await utils.answer(message, self.strings["all_texts_cleared"])

    @loader.command(ru_doc="<@username/id> <текст> - добавить текст для канала")
    @require_sub
    async def fcchaddtext(self, message):
        parts = utils.get_args_raw(message).split(maxsplit=1)
        if len(parts) < 2:
            return await utils.answer(
                message, "<code>.fcchaddtext @channel текст</code>"
            )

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
        label = await self._channel_display(cid)
        await utils.answer(
            message,
            self.strings["ch_text_added"].format(
                label, len(pool), _format_preview(text)
            ),
        )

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
        label = await self._channel_display(cid)
        await utils.answer(message, self.strings["ch_texts_cleared"].format(label))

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

    async def _send_comment(self, msg_obj, texts: list, chat_id: int):
        chosen = random.choice(texts)
        plain, ents = _render_custom_emojis(chosen)
        await self.client.send_message(
            msg_obj.peer_id,
            plain,
            formatting_entities=ents or None,
            reply_to=msg_obj.id,
        )
        now = time.time()
        self.last_sent[str(_marked_id(chat_id))] = now
        self.last_sent["_global"] = now
        self.db.set(DB_KEY, "last_sent", self.last_sent)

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
        if not texts:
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
                await self._send_comment(msg_obj, texts, chat_id)
            except FloodWaitError as e:
                if e.seconds <= 60:
                    await asyncio.sleep(e.seconds)
                    await self._send_comment(msg_obj, texts, chat_id)
        except FloodWaitError as e:
            if e.seconds <= 60:
                await asyncio.sleep(e.seconds)
                try:
                    msg_obj = await self._get_discussion(
                        message.chat_id, message.id, retry=False
                    )
                    if msg_obj:
                        await self._send_comment(msg_obj, texts, chat_id)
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
