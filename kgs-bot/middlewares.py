"""Middleware: учёт пользователей, проверка бана и антифлуд."""
from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from database import Database

log = logging.getLogger(__name__)


class UserBanMiddleware(BaseMiddleware):
    """Регистрирует/обновляет пользователя в БД и блокирует забаненных."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return await handler(event, data)

        await self.db.upsert_user(user.id, user.username, user.first_name)

        if not await self.db.is_admin(user.id):
            row = await self.db.get_user(user.id)
            if row and row["is_banned"]:
                if isinstance(event, CallbackQuery):
                    await event.answer("🚫 Доступ ограничен.", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer("🚫 Доступ ограничен.")
                return None
        return await handler(event, data)


class ThrottleMiddleware(BaseMiddleware):
    """Простой антифлуд: не чаще одного действия за `rate` секунд от пользователя."""

    def __init__(self, db: Database, rate: float = 0.7) -> None:
        self.db = db
        self.rate = rate
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)

        now = time.monotonic()
        if len(self._last) > 20000:
            self._last = {k: v for k, v in self._last.items() if now - v < 60}
        prev = self._last.get(user.id, 0.0)
        if now - prev < self.rate and not await self.db.is_admin(user.id):
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ Не так быстро!")
            return None
        self._last[user.id] = now
        return await handler(event, data)
