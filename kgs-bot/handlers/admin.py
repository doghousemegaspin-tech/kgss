"""Админ-панель: тексты, ресурсы, пулы ссылок, защита, статистика, рассылка."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Optional

from aiogram import Bot, F, Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import BaseFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, TelegramObject

from config import (
    DEFAULT_SETTINGS,
    RESOURCE_TYPES,
    TEXT_META,
    TYPE_INVITE,
    TYPE_STATIC,
    Config,
    normalize_type,
)
from database import Database
from keyboards import (
    admin_main_kb,
    admins_kb,
    back_kb,
    cancel_kb,
    confirm_kb,
    pool_kb,
    pool_list_kb,
    resource_kb,
    resources_kb,
    settings_kb,
    text_edit_kb,
    texts_kb,
    type_kb,
)
from utils import safe_delete

log = logging.getLogger(__name__)
router = Router(name="admin")


class IsAdmin(BaseFilter):
    async def __call__(self, event: TelegramObject, db: Database) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user) and await db.is_admin(user.id)


router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

# Сообщения-команды не должны попадать в FSM-ввод
NOT_COMMAND = ~F.text.startswith("/")


# ------------------------------------------------------------------ состояния
class TextEdit(StatesGroup):
    waiting = State()


class ResAdd(StatesGroup):
    title = State()
    button_text = State()
    description = State()
    type = State()
    chat_id = State()
    ttl_hours = State()
    member_limit = State()


class ResEdit(StatesGroup):
    waiting = State()


class PoolAdd(StatesGroup):
    waiting = State()


class CooldownEdit(StatesGroup):
    waiting = State()


class BanState(StatesGroup):
    waiting = State()


class AdminState(StatesGroup):
    waiting = State()


class Broadcast(StatesGroup):
    waiting = State()
    confirm = State()


# -------------------------------------------------------------------- helpers
async def show(event: Message | CallbackQuery, text: str, kb: Any = None) -> None:
    """Показать экран: редактируем сообщение при callback, иначе отправляем новое."""
    text = text[:4000]
    if isinstance(event, CallbackQuery):
        msg = event.message
        if isinstance(msg, Message):
            try:
                await msg.edit_text(text, reply_markup=kb)
                return
            except TelegramBadRequest as exc:
                if "not modified" in str(exc).lower():
                    return
                await safe_delete(msg)
            await msg.answer(text, reply_markup=kb)
        else:
            await event.bot.send_message(event.from_user.id, text, reply_markup=kb)  # type: ignore[union-attr]
        return
    await event.answer(text, reply_markup=kb)


def _int_arg(cb: CallbackQuery, index: int) -> int:
    return int((cb.data or "").split(":")[index])


FIELDS: dict[str, str] = {
    "title": "Название",
    "button_text": "Текст кнопки",
    "description": "Описание ресурса",
    "chat_id": "Chat ID (например -1001234567890 или @channel)",
    "ttl_hours": "TTL ссылки в часах (1–8760)",
    "member_limit": "Лимит входов по ссылке (1–99999)",
}


def parse_field(field: str, raw: str) -> tuple[Any, Optional[str]]:
    """Валидация значения поля ресурса. Возвращает (значение, ошибка)."""
    raw = raw.strip()
    if field in ("title", "button_text"):
        if not 1 <= len(raw) <= 64:
            return None, "Длина должна быть от 1 до 64 символов."
        return raw, None
    if field == "description":
        if raw == "-":
            return "", None
        if len(raw) > 2000:
            return None, "Слишком длинное описание (максимум 2000 символов)."
        return raw, None
    if field == "chat_id":
        if re.fullmatch(r"-?\d{5,20}", raw) or re.fullmatch(r"@[A-Za-z0-9_]{4,}", raw):
            return raw, None
        return None, "Укажите числовой ID (например -1001234567890) или @username."
    if field in ("ttl_hours", "member_limit"):
        hi = 8760 if field == "ttl_hours" else 99999
        if not raw.isdigit() or not 1 <= int(raw) <= hi:
            return None, f"Введите целое число от 1 до {hi}."
        return int(raw), None
    return None, "Неизвестное поле."


def resource_card(res: dict[str, Any], total: int = 0, unused: int = 0) -> str:
    rtype = normalize_type(res["type"])
    lines = [
        f"📦 Ресурс #{res['id']}",
        f"Название: {res['title']}",
        f"Кнопка: {res['button_text']}",
        f"Описание: {res['description'] or '—'}",
        f"Тип: {RESOURCE_TYPES.get(rtype, rtype)}",
    ]
    if rtype == TYPE_INVITE:
        lines += [
            f"Chat ID: {res['chat_id'] or '— не задан —'}",
            f"TTL ссылки: {res['ttl_hours']} ч.",
            f"Лимит входов: {res['member_limit']}",
        ]
    else:
        lines.append(f"Ссылок в пуле: {total} (свободно: {unused})")
        if rtype == TYPE_STATIC:
            lines.append("Для статического типа выдаётся первая ссылка из списка.")
    lines.append(f"Статус: {'✅ активен' if res['is_active'] else '⛔ неактивен'}")
    return "\n".join(lines)


async def show_resource(event: Message | CallbackQuery, db: Database, rid: int) -> None:
    res = await db.get_resource(rid)
    if res is None:
        await show(event, "Ресурс не найден.", back_kb("adm:res"))
        return
    total = await db.pool_total(rid)
    unused = await db.pool_unused(rid)
    await show(event, resource_card(res, total, unused), resource_kb(res))


async def show_pool(event: Message | CallbackQuery, db: Database, rid: int) -> None:
    res = await db.get_resource(rid)
    if res is None:
        await show(event, "Ресурс не найден.", back_kb("adm:res"))
        return
    total = await db.pool_total(rid)
    unused = await db.pool_unused(rid)
    text = (
        f"🔗 Пул ссылок ресурса «{res['title']}»\n\n"
        f"Всего: {total}\nСвободно: {unused}\nИспользовано: {total - unused}"
    )
    if normalize_type(res["type"]) == TYPE_STATIC:
        text += "\n\nТип «статическая ссылка»: выдаётся первая ссылка списка."
    await show(event, text, pool_kb(rid))


async def show_settings(event: Message | CallbackQuery, db: Database) -> None:
    kb = settings_kb(
        await db.get_bool("captcha_enabled"),
        await db.get_bool("protect_content"),
        await db.get_bool("pool_recycle"),
        await db.get_int("cooldown_seconds", 60),
    )
    banned = await db.count_banned()
    await show(
        event,
        "🛡 Настройки защиты\n\n"
        f"Забанено пользователей: {banned}\n\n"
        "• Капча — проверка перед доступом к меню.\n"
        "• protect_content — запрет пересылки/копирования сообщений бота.\n"
        "• Выдача пула по кругу — когда все ссылки использованы, пул сбрасывается.\n"
        "• Кулдаун — пауза между запросами ссылок (админы не ограничены).",
        kb,
    )


async def show_admins(event: Message | CallbackQuery, db: Database) -> None:
    env_ids = sorted(db.env_admin_ids)
    db_ids = await db.db_admin_ids()
    text = (
        "👮 Администраторы\n\n"
        f"Из .env (ADMIN_IDS): {', '.join(map(str, env_ids)) or '—'}\n"
        f"Из базы: {', '.join(map(str, db_ids)) or '—'}\n\n"
        "Админов из .env можно удалить только правкой файла .env."
    )
    await show(event, text, admins_kb())


# ---------------------------------------------------------------- вход/отмена
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("🛠 Админ-панель «kgs»", reply_markup=admin_main_kb())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=admin_main_kb())


@router.callback_query(F.data.in_({"adm:main", "adm:cancel"}))
async def cb_main(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    await show(cb, "🛠 Админ-панель «kgs»", admin_main_kb())


# --------------------------------------------------------------------- тексты
@router.callback_query(F.data == "adm:texts")
async def cb_texts(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    await show(cb, "📝 Какой текст изменить?", texts_kb())


@router.callback_query(F.data.startswith("adm:text:"))
async def cb_text_open(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    name = (cb.data or "").split(":")[2]
    meta = TEXT_META.get(name)
    if meta is None:
        return
    current = await db.get_setting(meta["key"])
    await state.set_state(TextEdit.waiting)
    await state.update_data(name=name)
    await show(
        cb,
        f"{meta['title']}\n\nПлейсхолдеры: {meta['hint']}\n\n"
        f"Текущий текст:\n———\n{current[:1800]}\n———\n\n"
        "Отправьте новый текст одним сообщением.",
        text_edit_kb(name),
    )


@router.callback_query(F.data.startswith("adm:textreset:"))
async def cb_text_reset(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    name = (cb.data or "").split(":")[2]
    meta = TEXT_META.get(name)
    if meta is None:
        await cb.answer()
        return
    await db.set_setting(meta["key"], DEFAULT_SETTINGS[meta["key"]])
    await state.clear()
    await cb.answer("Сброшено к умолчанию", show_alert=True)
    await show(cb, "📝 Какой текст изменить?", texts_kb())


@router.message(TextEdit.waiting, F.text, NOT_COMMAND)
async def msg_text_save(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    meta = TEXT_META.get(data.get("name", ""))
    if meta is None or not message.text:
        await state.clear()
        return
    await db.set_setting(meta["key"], message.text)
    await state.clear()
    await message.answer("✅ Текст сохранён.", reply_markup=back_kb("adm:texts"))


# -------------------------------------------------------------------- ресурсы
@router.callback_query(F.data == "adm:res")
async def cb_resources(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    resources = await db.list_resources()
    text = "📦 Ресурсы" if resources else "📦 Ресурсов пока нет. Добавьте первый."
    await show(cb, text, resources_kb(resources))


@router.callback_query(F.data.regexp(r"^adm:r:\d+$"))
async def cb_resource(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    await show_resource(cb, db, _int_arg(cb, 2))


@router.callback_query(F.data.regexp(r"^adm:rt:\d+$"))
async def cb_resource_toggle(cb: CallbackQuery, db: Database) -> None:
    rid = _int_arg(cb, 2)
    res = await db.get_resource(rid)
    if res:
        await db.update_resource(rid, is_active=0 if res["is_active"] else 1)
    await cb.answer("Готово")
    await show_resource(cb, db, rid)


@router.callback_query(F.data.regexp(r"^adm:rty:\d+$"))
async def cb_resource_type(cb: CallbackQuery) -> None:
    await cb.answer()
    await show(cb, "Выберите новый тип ресурса:", type_kb(_int_arg(cb, 2)))


@router.callback_query(F.data.regexp(r"^adm:rsty:\d+:\w+$"))
async def cb_resource_set_type(cb: CallbackQuery, db: Database) -> None:
    rid = _int_arg(cb, 2)
    rtype = (cb.data or "").split(":")[3]
    if rtype not in RESOURCE_TYPES:
        await cb.answer("Неизвестный тип", show_alert=True)
        return
    await db.update_resource(rid, type=rtype)
    await cb.answer("Тип изменён")
    await show_resource(cb, db, rid)


@router.callback_query(F.data.regexp(r"^adm:rd:\d+$"))
async def cb_resource_delete(cb: CallbackQuery) -> None:
    await cb.answer()
    rid = _int_arg(cb, 2)
    await show(
        cb,
        f"Удалить ресурс #{rid} вместе с пулом ссылок? Это действие необратимо.",
        confirm_kb(f"adm:rdok:{rid}", f"adm:r:{rid}", "🗑 Да, удалить"),
    )


@router.callback_query(F.data.regexp(r"^adm:rdok:\d+$"))
async def cb_resource_delete_ok(cb: CallbackQuery, db: Database) -> None:
    await db.delete_resource(_int_arg(cb, 2))
    await cb.answer("Удалено")
    resources = await db.list_resources()
    await show(cb, "📦 Ресурсы", resources_kb(resources))


# -- редактирование поля
@router.callback_query(F.data.regexp(r"^adm:re:\d+:\w+$"))
async def cb_resource_edit(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    rid = _int_arg(cb, 2)
    field = (cb.data or "").split(":")[3]
    if field not in FIELDS:
        return
    await state.set_state(ResEdit.waiting)
    await state.update_data(rid=rid, field=field)
    extra = "\nОтправьте «-», чтобы очистить описание." if field == "description" else ""
    await show(cb, f"✏️ {FIELDS[field]}\n\nОтправьте новое значение.{extra}", back_kb(f"adm:r:{rid}", "✖️ Отмена"))


@router.message(ResEdit.waiting, F.text, NOT_COMMAND)
async def msg_resource_edit(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    field, rid = data["field"], data["rid"]
    value, error = parse_field(field, message.text or "")
    if error:
        await message.answer(f"⚠️ {error}\nПопробуйте ещё раз или нажмите «Отмена».")
        return
    await db.update_resource(rid, **{field: value})
    await state.clear()
    await message.answer("✅ Сохранено.")
    await show_resource(message, db, rid)


# -- создание ресурса
@router.callback_query(F.data == "adm:rnew")
async def cb_resource_new(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    await state.set_state(ResAdd.title)
    await show(cb, "➕ Новый ресурс\n\nШаг 1/6. Введите название ресурса (например «Основной чат»).", cancel_kb())


@router.message(ResAdd.title, F.text, NOT_COMMAND)
async def add_title(message: Message, state: FSMContext) -> None:
    value, error = parse_field("title", message.text or "")
    if error:
        await message.answer(f"⚠️ {error}")
        return
    await state.update_data(title=value)
    await state.set_state(ResAdd.button_text)
    await message.answer(
        "Шаг 2/6. Введите текст кнопки (например «Вступить в чат»). «-» — использовать название.",
        reply_markup=cancel_kb(),
    )


@router.message(ResAdd.button_text, F.text, NOT_COMMAND)
async def add_button(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    raw = data["title"] if (message.text or "").strip() == "-" else (message.text or "")
    value, error = parse_field("button_text", raw)
    if error:
        await message.answer(f"⚠️ {error}")
        return
    await state.update_data(button_text=value)
    await state.set_state(ResAdd.description)
    await message.answer(
        "Шаг 3/6. Введите описание ресурса (показывается вместе со ссылкой). «-» — без описания.",
        reply_markup=cancel_kb(),
    )


@router.message(ResAdd.description, F.text, NOT_COMMAND)
async def add_description(message: Message, state: FSMContext) -> None:
    value, error = parse_field("description", message.text or "")
    if error:
        await message.answer(f"⚠️ {error}")
        return
    await state.update_data(description=value)
    await state.set_state(ResAdd.type)
    await message.answer("Шаг 4/6. Выберите тип ресурса:", reply_markup=type_kb())


@router.callback_query(ResAdd.type, F.data.startswith("adm:rnewtype:"))
async def add_type(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    rtype = (cb.data or "").split(":")[2]
    if rtype not in RESOURCE_TYPES:
        return
    await state.update_data(type=rtype)
    if rtype == TYPE_INVITE:
        await state.set_state(ResAdd.chat_id)
        await show(
            cb,
            "Шаг 5/6. Введите chat_id чата/канала (например -1001234567890) или @username.\n"
            "Бот должен быть админом с правом «Приглашать пользователей».",
            cancel_kb(),
        )
    else:
        await _finish_add(cb, state, db)


@router.message(ResAdd.chat_id, F.text, NOT_COMMAND)
async def add_chat_id(message: Message, state: FSMContext) -> None:
    value, error = parse_field("chat_id", message.text or "")
    if error:
        await message.answer(f"⚠️ {error}")
        return
    await state.update_data(chat_id=value)
    await state.set_state(ResAdd.ttl_hours)
    await message.answer("Шаг 6/6. TTL ссылки в часах (1–8760). «-» — 24 часа.", reply_markup=cancel_kb())


@router.message(ResAdd.ttl_hours, F.text, NOT_COMMAND)
async def add_ttl(message: Message, state: FSMContext) -> None:
    raw = "24" if (message.text or "").strip() == "-" else (message.text or "")
    value, error = parse_field("ttl_hours", raw)
    if error:
        await message.answer(f"⚠️ {error}")
        return
    await state.update_data(ttl_hours=value)
    await state.set_state(ResAdd.member_limit)
    await message.answer("Лимит входов по одной ссылке (1–99999). «-» — 1.", reply_markup=cancel_kb())


@router.message(ResAdd.member_limit, F.text, NOT_COMMAND)
async def add_limit(message: Message, state: FSMContext, db: Database) -> None:
    raw = "1" if (message.text or "").strip() == "-" else (message.text or "")
    value, error = parse_field("member_limit", raw)
    if error:
        await message.answer(f"⚠️ {error}")
        return
    await state.update_data(member_limit=value)
    await _finish_add(message, state, db)


async def _finish_add(event: Message | CallbackQuery, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    await state.clear()
    rid = await db.add_resource(
        title=data["title"],
        button_text=data["button_text"],
        description=data.get("description", ""),
        rtype=data["type"],
        chat_id=data.get("chat_id"),
        ttl_hours=data.get("ttl_hours", 24),
        member_limit=data.get("member_limit", 1),
    )
    log.info("Создан ресурс #%s (%s)", rid, data["title"])
    if isinstance(event, CallbackQuery) and event.message:
        await event.message.answer("✅ Ресурс создан. Для внешних ссылок добавьте их в «Пул ссылок».")
    else:
        await show(event, "✅ Ресурс создан.")
    await show_resource(event if isinstance(event, Message) else event, db, rid)


# ----------------------------------------------------------------- пул ссылок
@router.callback_query(F.data.regexp(r"^adm:p:\d+$"))
async def cb_pool(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    await show_pool(cb, db, _int_arg(cb, 2))


@router.callback_query(F.data.regexp(r"^adm:pa:\d+$"))
async def cb_pool_add(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    rid = _int_arg(cb, 2)
    await state.set_state(PoolAdd.waiting)
    await state.update_data(rid=rid)
    await show(
        cb,
        "Отправьте одну или несколько ссылок (по одной в строке или через пробел/запятую).\n"
        "Допустимы http://, https:// и tg://. Дубликаты игнорируются.",
        back_kb(f"adm:p:{rid}", "✖️ Отмена"),
    )


@router.message(PoolAdd.waiting, F.text, NOT_COMMAND)
async def msg_pool_add(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    rid = data["rid"]
    tokens = re.split(r"[\s,;]+", message.text or "")
    urls = list(dict.fromkeys(t for t in tokens if re.match(r"^(https?://|tg://)\S+$", t)))
    if not urls:
        await message.answer("⚠️ Не нашёл ни одной корректной ссылки. Попробуйте ещё раз.")
        return
    added = await db.add_links(rid, urls)
    await state.clear()
    await message.answer(f"✅ Добавлено: {added} из {len(urls)} (остальные — дубликаты).")
    await show_pool(message, db, rid)


@router.callback_query(F.data.regexp(r"^adm:pl:\d+:\d+$"))
async def cb_pool_list(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    rid, page = _int_arg(cb, 2), _int_arg(cb, 3)
    links, has_next = await db.pool_page(rid, page)
    if not links and page > 0:
        links, has_next = await db.pool_page(rid, 0)
        page = 0
    total = await db.pool_total(rid)
    lines = [f"📋 Список ссылок (стр. {page + 1}, всего {total})", "🆕 — свободна, ✔️ — использована", ""]
    for link in links:
        lines.append(f"{'✔️' if link['is_used'] else '🆕'} #{link['id']} {link['url']}")
    if not links:
        lines.append("Список пуст.")
    lines.append("\nНажмите на кнопку, чтобы удалить ссылку.")
    await show(cb, "\n".join(lines), pool_list_kb(rid, links, page, has_next))


@router.callback_query(F.data.regexp(r"^adm:pd:\d+:\d+:\d+$"))
async def cb_pool_delete(cb: CallbackQuery, db: Database) -> None:
    rid, link_id, page = _int_arg(cb, 2), _int_arg(cb, 3), _int_arg(cb, 4)
    await db.delete_pool_link(link_id)
    await cb.answer("Удалено")
    links, has_next = await db.pool_page(rid, page)
    if not links and page > 0:
        page -= 1
        links, has_next = await db.pool_page(rid, page)
    total = await db.pool_total(rid)
    lines = [f"📋 Список ссылок (стр. {page + 1}, всего {total})", "🆕 — свободна, ✔️ — использована", ""]
    for link in links:
        lines.append(f"{'✔️' if link['is_used'] else '🆕'} #{link['id']} {link['url']}")
    if not links:
        lines.append("Список пуст.")
    await show(cb, "\n".join(lines), pool_list_kb(rid, links, page, has_next))


@router.callback_query(F.data.regexp(r"^adm:pc:\d+$"))
async def cb_pool_clear(cb: CallbackQuery, db: Database) -> None:
    rid = _int_arg(cb, 2)
    count = await db.clear_used_links(rid)
    await cb.answer(f"Удалено использованных: {count}", show_alert=True)
    await show_pool(cb, db, rid)


# -------------------------------------------------------------------- защита
@router.callback_query(F.data == "adm:set")
async def cb_settings(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    await show_settings(cb, db)


@router.callback_query(F.data.startswith("adm:tg:"))
async def cb_toggle(cb: CallbackQuery, db: Database) -> None:
    mapping = {
        "captcha": "captcha_enabled",
        "protect": "protect_content",
        "recycle": "pool_recycle",
    }
    key = mapping.get((cb.data or "").split(":")[2])
    if key:
        await db.toggle_bool(key)
    await cb.answer("Готово")
    await show_settings(cb, db)


@router.callback_query(F.data == "adm:cd")
async def cb_cooldown(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    current = await db.get_int("cooldown_seconds", 60)
    await state.set_state(CooldownEdit.waiting)
    await show(
        cb,
        f"⏱ Текущий кулдаун: {current} сек.\nВведите новое значение в секундах (0 — без ограничений).",
        back_kb("adm:set", "✖️ Отмена"),
    )


@router.message(CooldownEdit.waiting, F.text, NOT_COMMAND)
async def msg_cooldown(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) > 86400:
        await message.answer("⚠️ Введите целое число секунд от 0 до 86400.")
        return
    await db.set_setting("cooldown_seconds", raw)
    await state.clear()
    await message.answer(f"✅ Кулдаун: {raw} сек.")
    await show_settings(message, db)


@router.callback_query(F.data.in_({"adm:ban", "adm:unban"}))
async def cb_ban(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    action = (cb.data or "").split(":")[1]
    await state.set_state(BanState.waiting)
    await state.update_data(action=action)
    title = "🚫 Бан" if action == "ban" else "♻️ Разбан"
    await show(cb, f"{title}: отправьте user_id пользователя.", back_kb("adm:set", "✖️ Отмена"))


@router.message(BanState.waiting, F.text, NOT_COMMAND)
async def msg_ban(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").strip()
    if not re.fullmatch(r"\d{1,15}", raw):
        await message.answer("⚠️ user_id должен быть числом.")
        return
    uid = int(raw)
    data = await state.get_data()
    ban = data.get("action") == "ban"
    if ban and await db.is_admin(uid):
        await message.answer("⚠️ Нельзя забанить администратора.")
        return
    await db.set_banned(uid, ban)
    await state.clear()
    await message.answer(f"✅ Пользователь {uid} {'забанен' if ban else 'разбанен'}.")
    await show_settings(message, db)


# ----------------------------------------------------------------- статистика
@router.callback_query(F.data == "adm:stats")
async def cb_stats(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    lines = [
        "📊 Статистика",
        "",
        f"Пользователей всего: {await db.count_users()}",
        f"Прошли капчу: {await db.count_verified()}",
        f"Забанено: {await db.count_banned()}",
        f"Выдано ссылок: {await db.count_issued()}",
        "",
        "Последние выданные ссылки (UTC):",
    ]
    rows = await db.last_issued(10)
    if not rows:
        lines.append("— пока нет —")
    for row in rows:
        who = f"{row['user_id']}" + (f" (@{row['username']})" if row["username"] else "")
        lines.append(f"• {row['created_at']} | {who} | {row['title']}")
    await show(cb, "\n".join(lines), back_kb("adm:main"))


# -------------------------------------------------------------------- админы
@router.callback_query(F.data == "adm:admins")
async def cb_admins(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    await show_admins(cb, db)


@router.callback_query(F.data.in_({"adm:aadd", "adm:adel"}))
async def cb_admin_action(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    action = "add" if cb.data == "adm:aadd" else "del"
    await state.set_state(AdminState.waiting)
    await state.update_data(action=action)
    await show(
        cb,
        f"Отправьте user_id пользователя, которого нужно {'добавить в админы' if action == 'add' else 'удалить из админов'}.",
        back_kb("adm:admins", "✖️ Отмена"),
    )


@router.message(AdminState.waiting, F.text, NOT_COMMAND)
async def msg_admin_action(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").strip()
    if not re.fullmatch(r"\d{1,15}", raw):
        await message.answer("⚠️ user_id должен быть числом.")
        return
    uid = int(raw)
    data = await state.get_data()
    await state.clear()
    if data.get("action") == "add":
        await db.add_admin(uid)
        await message.answer(f"✅ {uid} добавлен в админы.")
    else:
        if uid in db.env_admin_ids:
            await message.answer("⚠️ Этот админ задан в .env — удалите его оттуда.")
        elif await db.remove_admin(uid):
            await message.answer(f"✅ {uid} удалён из админов.")
        else:
            await message.answer("Такого админа в базе нет.")
    await show_admins(message, db)


# ------------------------------------------------------------------- рассылка
@router.callback_query(F.data == "adm:bc")
async def cb_broadcast(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    await state.clear()
    await state.set_state(Broadcast.waiting)
    count = len(await db.verified_user_ids())
    await show(
        cb,
        f"📣 Рассылка получателям: {count} (прошли капчу, не забанены).\n\n"
        "Отправьте сообщение для рассылки (текст, фото и т.п.). Перед отправкой будет предпросмотр.",
        cancel_kb(),
    )


@router.message(Broadcast.waiting, F.func(lambda m: not (m.text or "").startswith("/")))
async def msg_broadcast(message: Message, state: FSMContext, db: Database) -> None:
    await state.update_data(chat_id=message.chat.id, message_id=message.message_id)
    await state.set_state(Broadcast.confirm)
    count = len(await db.verified_user_ids())
    await message.answer("👆 Так будет выглядеть сообщение.")
    await message.answer(
        f"Отправить это сообщение {count} пользователям?",
        reply_markup=confirm_kb("adm:bcok", "adm:cancel", "✅ Отправить"),
    )


@router.callback_query(Broadcast.confirm, F.data == "adm:bcok")
async def cb_broadcast_confirm(cb: CallbackQuery, state: FSMContext, bot: Bot, db: Database) -> None:
    await cb.answer("Рассылка запущена")
    data = await state.get_data()
    await state.clear()
    recipients = await db.verified_user_ids()
    protect = await db.get_bool("protect_content")
    await show(cb, f"📣 Рассылка запущена… получателей: {len(recipients)}")

    sent = failed = 0
    for uid in recipients:
        for attempt in range(2):
            try:
                await bot.copy_message(
                    chat_id=uid,
                    from_chat_id=data["chat_id"],
                    message_id=data["message_id"],
                    protect_content=protect,
                )
                sent += 1
                break
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
                if attempt == 1:
                    failed += 1
            except (TelegramForbiddenError, TelegramBadRequest):
                failed += 1
                break
            except TelegramAPIError as exc:
                log.warning("Рассылка: ошибка для %s: %s", uid, exc)
                failed += 1
                break
        await asyncio.sleep(0.05)  # ~20 сообщений/сек, в пределах лимитов Telegram

    log.info("Рассылка завершена: отправлено=%s, ошибок=%s", sent, failed)
    await bot.send_message(
        cb.from_user.id,
        f"✅ Рассылка завершена.\nДоставлено: {sent}\nНе доставлено: {failed}",
        reply_markup=admin_main_kb(),
    )
