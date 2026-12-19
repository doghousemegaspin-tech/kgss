"""Вспомогательные функции."""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

if TYPE_CHECKING:
    from database import Database

log = logging.getLogger(__name__)

_last_notice: dict[str, float] = {}


async def safe_delete(message: object) -> None:
    """Удалить сообщение, игнорируя любые ошибки Telegram."""
    if not isinstance(message, Message):
        return
    try:
        await message.delete()
    except TelegramAPIError:
        pass


async def notify_admins(
    bot: Bot,
    db: "Database",
    text: str,
    dedup_key: str | None = None,
    dedup_seconds: int = 600,
) -> None:
    """Отправить уведомление всем администраторам (с защитой от спама одинаковыми ошибками)."""
    if dedup_key:
        now = time.monotonic()
        if now - _last_notice.get(dedup_key, -1e9) < dedup_seconds:
            return
        _last_notice[dedup_key] = now
    for admin_id in await db.all_admin_ids():
        try:
            await bot.send_message(admin_id, text)
        except TelegramAPIError as exc:
            log.warning("Не удалось уведомить админа %s: %s", admin_id, exc)
