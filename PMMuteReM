# meta developer: @ReMMods

import re
import time
from telethon.tl.functions.channels import GetChannelsRequest, JoinChannelRequest
from .. import loader, utils

TIME_MULTIPLIERS = {"m": 60, "h": 3600, "d": 86400}
E_ERR = '<tg-emoji emoji-id="5408830797513784663">🚫</tg-emoji>'
E_OK = '<tg-emoji emoji-id="5330561907671727296">✅</tg-emoji>'
E_WARN = '<tg-emoji emoji-id="5409235172979672859">⚠️</tg-emoji>'
E_MUTE = '<tg-emoji emoji-id="5409003906170651374">🔇</tg-emoji>'
CHANNEL_USERNAME = "ReMMods"
CHANNEL_LINK = "https://t.me/ReMMods"


@loader.tds
class PMMuteMod(loader.Module):
    """Модуль для мута в ЛС. Требует обязательную подписку на @ReMMods"""

    strings = {"name": "PMMute"}

    async def client_ready(self, client, db):
        self.muted_users = {}
        self.client = client
        try:
            await self.client(JoinChannelRequest(CHANNEL_USERNAME))
        except Exception:
            pass

    async def check_subscription(self, message=None):
        """Жесткая проверка статуса напрямую через сервер Telegram (в обход кэша)"""
        try:
            res = await self.client(GetChannelsRequest(id=[CHANNEL_USERNAME]))
            chat = res.chats[0]
            if getattr(chat, "left", True):
                if message:
                    await utils.answer(
                        message,
                        f"{E_ERR} <b>Доступ запрещен!</b>\nДля использования модуля необходимо подписаться на канал: <a href='{CHANNEL_LINK}'>@ReMMods</a>",
                    )
                return False
            return True
        except Exception:
            if message:
                await utils.answer(
                    message,
                    f"{E_ERR} <b>Доступ запрещен!</b>\nПодпишитесь на канал <a href='{CHANNEL_LINK}'>@ReMMods</a>, чтобы команды заработали.",
                )
            return False

    @loader.command()
    async def pmute(self, message):
        """<время> (например 2h) - Замутить собеседника в ЛС"""
        if not await self.check_subscription(message):
            return
        if not getattr(message, "is_private", False):
            await utils.answer(message, f"{E_ERR} Эта команда работает только в личных сообщениях.")
            return
        arg = utils.get_args_raw(message)
        if not arg:
            await utils.answer(message, f"{E_ERR} Укажите время. Формат: .pmute 1h, 30m, 2d")
            return
        match = re.match(r"(\d+)([mhd])", arg.lower().strip())
        if not match:
            await utils.answer(message, f"{E_ERR} Неверный формат времени. Используйте m, h, d.")
            return
        val, unit = match.groups()
        duration = int(val) * TIME_MULTIPLIERS[unit]
        chat_id = message.chat_id
        self.muted_users[chat_id] = time.time() + duration
        await utils.answer(
            message,
            f"{E_OK} Пользователь заглушен на <b>{arg}</b>. Его сообщения будут моментально удаляться.",
        )

    @loader.command()
    async def punmute(self, message):
        """Снять мут в ЛС"""
        if not await self.check_subscription(message):
            return
        if not getattr(message, "is_private", False):
            await utils.answer(message, f"{E_ERR} Эта команда работает только в личных сообщениях.")
            return
        chat_id = message.chat_id
        if chat_id in self.muted_users:
            del self.muted_users[chat_id]
            await utils.answer(message, f"{E_MUTE} Мут снят. Сообщения больше не удаляются.")
        else:
            await utils.answer(message, f"{E_WARN} Этот пользователь не в муте.")

    @loader.command()
    async def pmutelist(self, message):
        """Показать список замученных пользователей"""
        if not await self.check_subscription(message):
            return
        if not self.muted_users:
            await utils.answer(message, f"{E_WARN} Список замученных пользователей пуст.")
            return
        text = f"{E_MUTE} <b>Список замученных в ЛС:</b>\n\n"
        now = time.time()
        expired = []
        for uid, end_ts in self.muted_users.items():
            if now >= end_ts:
                expired.append(uid)
                continue
            rem = int(end_ts - now)
            mins, secs = divmod(rem, 60)
            hours, mins = divmod(mins, 60)
            days, hours = divmod(hours, 24)
            parts = []
            if days > 0:
                parts.append(f"{days}д")
            if hours > 0:
                parts.append(f"{hours}ч")
            if mins > 0:
                parts.append(f"{mins}м")
            if secs > 0:
                parts.append(f"{secs}с")
            try:
                user = await message.client.get_entity(uid)
                name = f"<a href='tg://user?id={uid}'>{user.first_name or 'User'}</a>"
            except Exception:
                name = f"<code>{uid}</code>"
            text += f"• {name} — осталось: <b>{' '.join(parts)}</b>\n"
        for uid in expired:
            del self.muted_users[uid]
        if not self.muted_users:
            await utils.answer(message, f"{E_WARN} Список замученных пользователей пуст.")
            return
        await utils.answer(message, text)

    @loader.watcher()
    async def watcher(self, message):
        """Перехватчик входящих сообщений"""
        try:
            chat_id = message.chat_id
            if chat_id not in self.muted_users:
                return
            if getattr(message, "out", True) or not getattr(message, "is_private", False):
                return
            if time.time() >= self.muted_users[chat_id]:
                del self.muted_users[chat_id]
                return
            if not await self.check_subscription():
                return
            await message.client.delete_messages(chat_id, [message.id], revoke=True)
        except Exception:
            pass
