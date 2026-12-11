# meta developer: @ReMMods
# meta banner: https://raw.githubusercontent.com/Remiuc0ff/ii-bot-tupa/main/1796996614035.jpg
# requires: steamio

import asyncio
import inspect
import json
import sys
import time
import traceback

import aiohttp.streams
import compression.zstd
from telethon.errors.rpcerrorlist import UserNotParticipantError
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.types import ChannelParticipantBanned, ChannelParticipantLeft

sys.modules.setdefault("compression.zstandard", compression.zstd)
if not hasattr(aiohttp.streams, "AsyncStreamReaderMixin"):
    aiohttp.streams.AsyncStreamReaderMixin = type("AsyncStreamReaderMixin", (), {})

import steam

try:
    import steam.http as steam_http
except ImportError:
    steam_http = None

from .. import loader, utils

CHANNEL = "ReMMods"


def _fmt_err(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return "\n".join(
            f"[{i}] {_fmt_err(sub)}" for i, sub in enumerate(exc.exceptions, 1)
        )
    tb = traceback.extract_tb(exc.__traceback__)
    loc = f" ({tb[-1].filename.split('/')[-1]}:{tb[-1].lineno})" if tb else ""
    return f"{type(exc).__name__}: {exc}{loc}"


@loader.tds
class SteamBoosterMod(loader.Module):
    """Накрутка времени в играх Steam"""

    strings = {
        "name": "SteamBooster",
        "not_sub": "<b>❌ Для использования модуля подпишитесь на канал @ReMMods</b>",
        "no_creds": "<b>❌ Укажите логин и пароль Steam в <code>.config SteamBooster</code></b>",
        "no_games": "<b>❌ Не указаны AppID игр.</b>\nУкажите в конфиге или через <code>.steamstart 4150720</code>",
        "already_running": "<b>⚠️ Накрутка уже запущена.</b>\nОстановите её через <code>.steamstop</code>",
        "starting": "<b>🔄 Подключаюсь к Steam...</b>",
        "need_code": "<b>🔐 Нужен код Steam Guard / 2FA.</b>\nВведите: <code>.steamcode КОД</code>",
        "code_sent": "<b>⏳ Код отправлен, завершаю вход...</b>",
        "no_wait_code": "<b>ℹ️ Сейчас код не требуется.</b>",
        "started": "<b>🎮 Вход выполнен! Накрутка запущена.</b>\n<b>AppID:</b> <code>{}</code>",
        "stopped": "<b>🛑 Накрутка остановлена.</b>",
        "not_running": "<b>ℹ️ Накрутка не активна.</b>",
        "error": "<b>❌ Ошибка Steam:</b>\n<code>{}</code>",
        "status_active": (
            "<b>🟢 Накрутка активна</b>\n"
            "<b>AppID:</b> <code>{}</code>\n"
            "<b>Сессия:</b> <code>{} ч. {} мин.</code>"
        ),
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "username",
                "",
                "Логин Steam",
                validator=loader.validators.String(),
            ),
            loader.ConfigValue(
                "password",
                "",
                "Пароль Steam",
                validator=loader.validators.String(),
            ),
            loader.ConfigValue(
                "shared_secret",
                "",
                "Shared Secret (опционально)",
                validator=loader.validators.String(),
            ),
            loader.ConfigValue(
                "app_ids",
                [4150720],
                "Список AppID игр",
                validator=loader.validators.Series(
                    validator=loader.validators.Integer()
                ),
            ),
        )
        self._client = None
        self._task = None
        self._running = False
        self._start_time = None
        self._active_apps = []
        self._code_future = None

    async def client_ready(self, client, db):
        self._db = db

    def _get_sessions(self) -> dict:
        raw = self._db.get(self.strings["name"], "sessions", {}) if hasattr(self, "_db") else {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return {}
        return raw if isinstance(raw, dict) else {}

    def _load_session(self, username: str) -> dict:
        data = self._get_sessions().get(username.lower(), {})
        return data if isinstance(data, dict) else {}

    def _save_session(self, username: str, client: steam.Client):
        if not hasattr(self, "_db") or not username:
            return
        sessions = self._get_sessions()
        entry = dict(sessions.get(username.lower(), {}))
        for obj in (client, getattr(client, "http", None)):
            if not obj:
                continue
            for key in ("refresh_token", "access_token", "steam_id", "account_name"):
                val = getattr(obj, key, None)
                if val is not None:
                    entry[key] = val
        if entry:
            sessions[username.lower()] = entry
            self._db.set(self.strings["name"], "sessions", sessions)

    def _clear_session(self, username: str):
        if not hasattr(self, "_db"):
            return
        sessions = self._get_sessions()
        if sessions.pop(username.lower(), None) is not None:
            self._db.set(self.strings["name"], "sessions", sessions)

    async def _check_sub(self, message) -> bool:
        try:
            me = await message.client.get_me()
            res = await message.client(
                GetParticipantRequest(channel=CHANNEL, participant=me.id)
            )
            if isinstance(res.participant, (ChannelParticipantLeft, ChannelParticipantBanned)):
                await utils.answer(message, self.strings["not_sub"])
                return False
            return True
        except (UserNotParticipantError, Exception):
            await utils.answer(message, self.strings["not_sub"])
            return False

    async def _cleanup(self):
        self._running = False
        self._start_time = None
        if self._code_future and not self._code_future.done():
            self._code_future.cancel()
        self._code_future = None
        if self._client:
            try:
                await self._client.close()
            except Exception:
                pass
            self._client = None

    async def _set_apps(self, client: steam.Client, app_ids: list[int]):
        cls = getattr(steam, "App", None) or getattr(steam, "Game", None)
        objs = [cls(id=i) for i in app_ids]
        params = inspect.signature(client.change_presence).parameters
        if "apps" in params:
            await client.change_presence(apps=objs)
        elif "games" in params:
            await client.change_presence(games=objs)
        elif "app" in params:
            await client.change_presence(app=objs[0])
        else:
            await client.change_presence(game=objs[0])

    async def _login(self, client: steam.Client, username: str, password: str, secret: str | None):
        saved = self._load_session(username)
        params = inspect.signature(client.login).parameters

        if saved.get("refresh_token") and "refresh_token" in params:
            kw = {"refresh_token": saved["refresh_token"]}
            if "username" in params:
                kw["username"] = username
            elif "account_name" in params:
                kw["account_name"] = username
            try:
                await client.login(**kw)
                self._save_session(username, client)
                return
            except Exception:
                self._clear_session(username)

        kw = {"username": username, "password": password}
        if secret:
            kw["shared_secret"] = secret
        await client.login(**kw)
        self._save_session(username, client)

    @loader.command(ru_doc="[app_id ...] — Запустить накрутку часов в Steam")
    async def steamstart(self, message):
        """[app_id ...] - Start idling Steam games"""
        if not await self._check_sub(message):
            return
        if self._running:
            await utils.answer(message, self.strings["already_running"])
            return

        username = self.config["username"].strip()
        password = self.config["password"]
        secret = self.config["shared_secret"].strip() or None

        if not username or not password:
            await utils.answer(message, self.strings["no_creds"])
            return

        args = utils.get_args(message)
        if args:
            try:
                app_ids = [int(x) for x in args]
            except ValueError:
                await utils.answer(message, self.strings["no_games"])
                return
        else:
            app_ids = list(self.config["app_ids"])

        if not app_ids:
            await utils.answer(message, self.strings["no_games"])
            return

        await self._cleanup()
        await utils.answer(message, self.strings["starting"])

        client = steam.Client()
        self._client = client
        self._active_apps = app_ids[:32]

        async def _ainput(prompt: str = "") -> str:
            self._code_future = asyncio.get_running_loop().create_future()
            await message.client.send_message(
                message.peer_id,
                self.strings["need_code"],
                reply_to=message.id,
            )
            return await asyncio.wait_for(self._code_future, timeout=180)

        if hasattr(steam, "utils") and hasattr(steam.utils, "ainput"):
            steam.utils.ainput = _ainput
        if steam_http and hasattr(steam_http, "ainput"):
            steam_http.ainput = _ainput

        @client.event
        async def on_ready():
            try:
                self._save_session(username, client)
                await self._set_apps(client, self._active_apps)
                self._running = True
                self._start_time = time.time()
                await utils.answer(
                    message,
                    self.strings["started"].format(", ".join(map(str, self._active_apps))),
                )
            except Exception as e:
                await utils.answer(
                    message,
                    self.strings["error"].format(utils.escape_html(_fmt_err(e))),
                )

        async def _run():
            try:
                await self._login(client, username, password, secret)
            except asyncio.TimeoutError:
                await utils.answer(
                    message,
                    self.strings["error"].format("Время ожидания кода истекло (3 мин)."),
                )
                await self._cleanup()
            except asyncio.CancelledError:
                await self._cleanup()
            except Exception as e:
                await utils.answer(
                    message,
                    self.strings["error"].format(utils.escape_html(_fmt_err(e))),
                )
                await self._cleanup()

        self._task = asyncio.create_task(_run())

    @loader.command(ru_doc="<код> — Ввести код Steam Guard / 2FA")
    async def steamcode(self, message):
        """<code> - Submit Steam Guard / 2FA code"""
        if not await self._check_sub(message):
            return
        code = utils.get_args_raw(message).strip()
        if not code:
            await utils.answer(message, self.strings["need_code"])
            return

        if self._code_future and not self._code_future.done():
            self._code_future.set_result(code)
            await utils.answer(message, self.strings["code_sent"])
        else:
            await utils.answer(message, self.strings["no_wait_code"])

    @loader.command(ru_doc="Остановить накрутку часов")
    async def steamstop(self, message):
        """Stop idling Steam games"""
        if not await self._check_sub(message):
            return
        if not self._running and not self._client:
            await utils.answer(message, self.strings["not_running"])
            return

        if self._task and not self._task.done():
            self._task.cancel()
        await self._cleanup()
        await utils.answer(message, self.strings["stopped"])

    @loader.command(ru_doc="Проверить статус накрутки и время текущей сессии")
    async def steamstatus(self, message):
        """Check current idling status"""
        if not await self._check_sub(message):
            return
        if not self._running or not self._start_time:
            await utils.answer(message, self.strings["not_running"])
            return

        elapsed = int(time.time() - self._start_time)
        hours, rem = divmod(elapsed, 3600)
        minutes = rem // 60

        await utils.answer(
            message,
            self.strings["status_active"].format(
                ", ".join(map(str, self._active_apps)),
                hours,
                minutes,
            ),
        )

    async def on_unload(self):
        if self._task and not self._task.done():
            self._task.cancel()
        await self._cleanup()
