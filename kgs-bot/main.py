"""Точка входа бота «kgs»."""
from __future__ import annotations

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent

from config import BASE_DIR, load_config
from database import Database
from handlers import admin, user
from middlewares import ThrottleMiddleware, UserBanMiddleware
from utils import notify_admins

log = logging.getLogger("kgs")


def setup_logging() -> None:
    logs_dir = BASE_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")

    file_handler = RotatingFileHandler(
        logs_dir / "bot.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(console)


async def main() -> None:
    setup_logging()
    config = load_config()
    if not config.admin_ids:
        log.warning("ADMIN_IDS пуст: админ-панель будет доступна только админам из таблицы admins.")

    db = Database(config.db_path, config.admin_ids)
    await db.connect()

    bot = Bot(token=config.bot_token)
    dp = Dispatcher(storage=MemoryStorage())

    # Порядок: антифлуд -> учёт пользователя и бан
    for observer in (dp.message, dp.callback_query):
        observer.outer_middleware(ThrottleMiddleware(db))
        observer.outer_middleware(UserBanMiddleware(db))

    dp.include_router(admin.router)  # сначала админка (FSM-ввод)
    dp.include_router(user.router)

    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        log.exception("Необработанная ошибка в хендлере: %s", event.exception, exc_info=event.exception)
        try:
            await notify_admins(
                bot,
                db,
                f"⚠️ Ошибка в боте: {type(event.exception).__name__}: {event.exception}",
                dedup_key=f"err:{type(event.exception).__name__}",
                dedup_seconds=300,
            )
        except Exception:  # noqa: BLE001 — уведомление не должно ронять бота
            pass
        return True

    try:
        me = await bot.get_me()
        log.info("Бот запущен: @%s (id=%s)", me.username, me.id)
        if config.bot_username and config.bot_username.lower() != (me.username or "").lower():
            log.warning(
                "BOT_USERNAME в .env (%s) не совпадает с реальным (%s)",
                config.bot_username,
                me.username,
            )
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(
            bot,
            db=db,
            config=config,
            allowed_updates=dp.resolve_used_update_types(),
        )
    except TelegramAPIError:
        log.exception("Критическая ошибка Telegram API при запуске")
        raise
    finally:
        await db.close()
        await bot.session.close()
        log.info("Бот остановлен")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
