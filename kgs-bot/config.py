"""Конфигурация бота «kgs»: переменные окружения и константы по умолчанию."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

log = logging.getLogger(__name__)

# Типы ресурсов
TYPE_INVITE = "telegram_invite"
TYPE_POOL = "external_pool"
TYPE_STATIC = "external_static"
LEGACY_TYPE_POOL = "external_link"  # старое название, трактуется как external_pool

RESOURCE_TYPES: dict[str, str] = {
    TYPE_INVITE: "Telegram-инвайт (чат/канал)",
    TYPE_POOL: "Внешние ссылки (пул)",
    TYPE_STATIC: "Статическая ссылка",
}


def normalize_type(value: str | None) -> str:
    if value == LEGACY_TYPE_POOL:
        return TYPE_POOL
    return value or TYPE_INVITE


DEFAULT_TEXT_WELCOME = (
    "👋 Добро пожаловать!\n\n"
    "Вы успешно прошли проверку. Ниже доступны закрытые ресурсы — "
    "выберите нужный, и я выдам вам персональную ссылку."
)
DEFAULT_TEXT_CAPTCHA = (
    "🤖 Подтвердите, что вы не бот.\n\n"
    "Решите пример: {question}\n"
    "Выберите правильный ответ на кнопках ниже."
)
DEFAULT_TEXT_LINK = (
    "🔗 Ссылка на «{resource}» готова!\n\n"
    "⏳ Срок действия: {expires}.\n"
    "⚠️ Ссылка персональная — не передавайте её другим людям.\n\n"
    "{link}\n\n"
    "{description}"
)

DEFAULT_SETTINGS: dict[str, str] = {
    "captcha_enabled": "1",
    "cooldown_seconds": "60",
    "protect_content": "1",
    "pool_recycle": "1",
    "text_welcome": DEFAULT_TEXT_WELCOME,
    "text_captcha": DEFAULT_TEXT_CAPTCHA,
    "text_link": DEFAULT_TEXT_LINK,
}

# Редактируемые тексты: имя -> (ключ в settings, заголовок, подсказка по плейсхолдерам)
TEXT_META: dict[str, dict[str, str]] = {
    "welcome": {
        "key": "text_welcome",
        "title": "👋 Приветствие / описание главного меню",
        "hint": "{first_name} — имя пользователя",
    },
    "captcha": {
        "key": "text_captcha",
        "title": "🤖 Текст сообщения с капчей",
        "hint": "{question} — пример, например «2 + 97 = ?»",
    },
    "link": {
        "key": "text_link",
        "title": "🔗 Текст сообщения со ссылкой",
        "hint": (
            "{resource} — название ресурса, {link} — ссылка, {expires} — срок действия, "
            "{hours} — TTL в часах, {limit} — лимит входов, {description} — описание ресурса"
        ),
    },
}


def render(template: str, **values: object) -> str:
    """Безопасная подстановка {плейсхолдеров} (без str.format, чтобы не падать на фигурных скобках)."""
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template


@dataclass
class Config:
    bot_token: str
    admin_ids: set[int] = field(default_factory=set)
    db_path: str = "data/kgs.db"
    bot_username: str = ""


def _parse_ids(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.add(int(part))
        except ValueError:
            log.warning("Некорректный ID в ADMIN_IDS пропущен: %r", part)
    return result


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise SystemExit(
            "Не задан BOT_TOKEN. Скопируйте .env.example в .env и укажите токен от @BotFather."
        )
    db_path = os.getenv("DB_PATH", "data/kgs.db").strip() or "data/kgs.db"
    path = Path(db_path)
    if not path.is_absolute():
        path = BASE_DIR / path
    return Config(
        bot_token=token,
        admin_ids=_parse_ids(os.getenv("ADMIN_IDS", "")),
        db_path=str(path),
        bot_username=os.getenv("BOT_USERNAME", "").strip().lstrip("@"),
    )
