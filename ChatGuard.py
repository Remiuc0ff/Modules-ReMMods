# meta developer: @KaguraReMM
# meta banner: https://github.com/KaguraReMM/presidential/raw/refs/heads/main/1797771578206.jpg

import re
from .. import loader, utils
from telethon.tl.types import ChatBannedRights, DocumentAttributeSticker, InputStickerSetID
from telethon.tl.functions.channels import EditBannedRequest, GetParticipantRequest
from telethon.tl.functions.contacts import BlockRequest
from telethon.tl.functions.messages import GetStickerSetRequest
from telethon.errors.rpcerrorlist import UserNotParticipantError

@loader.tds
class ChatGuardMod(loader.Module):
    """Умная защита чатов и лс от спама, ссылок, стикерпаков и запрещенных слов с защитой от обходов."""

    strings = {
        "name": "ChatGuard",
        "cfg_enabled": "Включить/выключить защиту везде",
        "cfg_action": "Действие: none (только удалять), mute, ban или block (для лс)",
        "cfg_links": "Блокировать ссылки",
        "cfg_mentions": "Блокировать упоминания (@username)",
        "cfg_stickers": "Блокировать ВСЕ стикеры подряд",
        "off": "Защита выключена в этом чате (исключение добавлено)",
        "on": "Защита снова работает в этом чате",
        "global_on": "Защита включена для ВСЕХ групп и лс (исключения сброшены)",
        "global_off": "Защита полностью выключена везде",
        "added": "Слово добавлено в фильтр: {}",
        "removed": "Слово удалено из фильтра: {}",
        "not_found": "Не найдено в списке",
        "list": "Запрещенные слова:\n{}",
        "empty": "Список пуст",
        "no_args": "Укажи текст",
        "pack_added": "Стикерпак добавлен в бан: <code>{}</code>",
        "pack_removed": "Стикерпак убран из бана: <code>{}</code>",
        "pack_list": "Забаненные стикерпаки:\n{}",
        "reply_sticker": "Ответь этой командой на стикер из нужного пака (или укажи его id)",
        "not_sub": "Чтобы использовать модуль, подпишись на канал @ReMMods",
    }

    _channel = "ReMMods"

    _homoglyphs = str.maketrans({
        "a": "а", "b": "в", "c": "с", "e": "е", "h": "н", "k": "к",
        "m": "м", "o": "о", "p": "р", "t": "т", "x": "х", "y": "у",
        "0": "о", "3": "з", "4": "ч", "6": "б", "ё": "е", "й": "й",
    })

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "enabled",
                True,
                lambda: self.strings("cfg_enabled"),
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "action",
                "none",
                lambda: self.strings("cfg_action"),
                validator=loader.validators.Choice(["none", "mute", "ban", "block"]),
            ),
            loader.ConfigValue(
                "links",
                True,
                lambda: self.strings("cfg_links"),
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "mentions",
                False,
                lambda: self.strings("cfg_mentions"),
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "stickers",
                False,
                lambda: self.strings("cfg_stickers"),
                validator=loader.validators.Boolean(),
            ),
        )

    async def client_ready(self, client, db):
        self.client = client
        self.db = db
        self.me = await client.get_me()
        self.disabled_chats = self.db.get("ChatGuard", "disabled_chats", [])
        self.words = self.db.get("ChatGuard", "words", [])
        self.banned_packs = self.db.get("ChatGuard", "banned_packs", [])

    async def _check_sub(self):
        try:
            await self.client(GetParticipantRequest(self._channel, self.me.id))
            return True
        except UserNotParticipantError:
            return False
        except Exception:
            return True

    def _save(self):
        self.db.set("ChatGuard", "disabled_chats", self.disabled_chats)
        self.db.set("ChatGuard", "words", self.words)
        self.db.set("ChatGuard", "banned_packs", self.banned_packs)

    def _norm(self, text):
        text = text.lower().translate(self._homoglyphs)
        return re.sub(r"[^a-zа-я0-9]", "", text)

    async def _get_pack_id(self, message):
        if not message.sticker:
            return None
        for attr in message.sticker.attributes:
            if isinstance(attr, DocumentAttributeSticker) and attr.stickerset:
                ss = attr.stickerset
                if hasattr(ss, "id") and hasattr(ss, "access_hash"):
                    return str(ss.id)
        return None

    async def _get_pack_name(self, ss):
        try:
            res = await self.client(
                GetStickerSetRequest(
                    stickerset=InputStickerSetID(id=ss.id, access_hash=ss.access_hash),
                    hash=0,
                )
            )
            return res.set.short_name
        except Exception:
            return str(ss.id)

    @loader.command()
    async def asall(self, message):
        """Включить защиту для всех групп и лс (аргумент off чтобы выключить везде)"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        args = utils.get_args_raw(message).lower().strip()
        if args == "off":
            self.config["enabled"] = False
            await utils.answer(message, self.strings("global_off"))
        else:
            self.config["enabled"] = True
            self.disabled_chats = []
            self._save()
            await utils.answer(message, self.strings("global_on"))

    @loader.command()
    async def astoggle(self, message):
        """Включить или выключить защиту в этом чате"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        chat_id = message.chat_id
        if chat_id in self.disabled_chats:
            self.disabled_chats.remove(chat_id)
            self._save()
            await utils.answer(message, self.strings("on"))
        else:
            self.disabled_chats.append(chat_id)
            self._save()
            await utils.answer(message, self.strings("off"))

    @loader.command()
    async def asadd(self, message):
        """Добавить запрещенное слово"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        args = utils.get_args_raw(message).lower().strip()
        if not args:
            await utils.answer(message, self.strings("no_args"))
            return
        if args not in self.words:
            self.words.append(args)
            self._save()
        await utils.answer(message, self.strings("added").format(args))

    @loader.command()
    async def asdel(self, message):
        """Удалить запрещенное слово"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        args = utils.get_args_raw(message).lower().strip()
        if not args:
            await utils.answer(message, self.strings("no_args"))
            return
        if args in self.words:
            self.words.remove(args)
            self._save()
            await utils.answer(message, self.strings("removed").format(args))
        else:
            await utils.answer(message, self.strings("not_found"))

    @loader.command()
    async def aslist(self, message):
        """Показать список запрещенных слов"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        if not self.words:
            await utils.answer(message, self.strings("empty"))
            return
        text = "\n".join([f"- {w}" for w in self.words])
        await utils.answer(message, self.strings("list").format(text))

    @loader.command()
    async def aspack(self, message):
        """Добавить стикерпак в бан (ответом на стикер)"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        reply = await message.get_reply_message()
        if not reply or not reply.sticker:
            await utils.answer(message, self.strings("reply_sticker"))
            return
        pack_id = None
        pack_name = None
        for attr in reply.sticker.attributes:
            if isinstance(attr, DocumentAttributeSticker) and attr.stickerset:
                ss = attr.stickerset
                if hasattr(ss, "id") and hasattr(ss, "access_hash"):
                    pack_id = str(ss.id)
                    pack_name = await self._get_pack_name(ss)
                    break
        if not pack_id:
            await utils.answer(message, self.strings("reply_sticker"))
            return
        entry = pack_name if pack_name else pack_id
        if pack_id not in self.banned_packs:
            self.banned_packs.append(pack_id)
            self._save()
        await utils.answer(message, self.strings("pack_added").format(entry))

    @loader.command()
    async def aspackdel(self, message):
        """Убрать стикерпак из бана (ответом на стикер или по id)"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        reply = await message.get_reply_message()
        args = utils.get_args_raw(message).strip()
        target = None
        if reply and reply.sticker:
            target = await self._get_pack_id(reply)
        elif args:
            target = args
        if not target:
            await utils.answer(message, self.strings("reply_sticker"))
            return
        if target in self.banned_packs:
            self.banned_packs.remove(target)
            self._save()
            await utils.answer(message, self.strings("pack_removed").format(target))
        else:
            await utils.answer(message, self.strings("not_found"))

    @loader.command()
    async def aspacklist(self, message):
        """Список забаненных id стикерпаков"""
        if not await self._check_sub():
            await utils.answer(message, self.strings("not_sub"))
            return
        if not self.banned_packs:
            await utils.answer(message, self.strings("empty"))
            return
        text = "\n".join([f"- <code>{p}</code>" for p in self.banned_packs])
        await utils.answer(message, self.strings("pack_list").format(text))

    @loader.watcher()
    async def watcher(self, message):
        if not self.config["enabled"]:
            return
        if not message.sender_id or message.out:
            return
        if message.chat_id in self.disabled_chats:
            return
        if not (message.is_group or message.is_private):
            return
        if not await self._check_sub():
            return

        bad = False
        raw_text = (message.raw_text or "").lower()

        if self.config["links"] and re.search(r"(https?://\S+|t\.me/\S+)", raw_text):
            bad = True

        if not bad and self.config["mentions"] and re.search(r"@\w{5,}", raw_text):
            bad = True

        if not bad and message.sticker:
            if self.config["stickers"]:
                bad = True
            elif self.banned_packs:
                pack_id = await self._get_pack_id(message)
                if pack_id and pack_id in self.banned_packs:
                    bad = True

        if not bad and raw_text and self.words:
            norm_text = self._norm(raw_text)
            for w in self.words:
                norm_w = self._norm(w)
                if w in raw_text or (norm_w and norm_w in norm_text):
                    bad = True
                    break

        if not bad:
            return

        try:
            await message.delete()
        except Exception:
            pass

        action = self.config["action"]
        if action == "none":
            return

        try:
            if message.is_private and action == "block":
                await self.client(BlockRequest(message.sender_id))
            elif message.is_group:
                if action == "mute":
                    await self.client(
                        EditBannedRequest(
                            message.chat_id,
                            message.sender_id,
                            ChatBannedRights(until_date=None, send_messages=True),
                        )
                    )
                elif action == "ban":
                    await self.client(
                        EditBannedRequest(
                            message.chat_id,
                            message.sender_id,
                            ChatBannedRights(until_date=None, view_messages=True),
                        )
                    )
        except Exception:
            pass
