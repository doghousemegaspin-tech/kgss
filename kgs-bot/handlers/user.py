"""Пользовательские хендлеры: капча, главное меню, выдача ссылок."""
from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    LinkPreviewOptions,
    Message,
    User,
)

from captcha import generate_captcha
from config import Config, TYPE_INVITE, TYPE_STATIC, normalize_type, render
from database import Database
from keyboards import captcha_kb, link_kb, main_menu_kb
from utils import notify_admins, safe_delete

log = logging.getLogger(__name__)
router = Router(name="user")

CAPTCHA_TTL = 600  # секунд на решение капчи
# user_id -> (nonce, правильный ответ, время создания)
_pending: dict[int, tuple[str, int, float]] = {}
# пользователи, у которых прямо сейчас выдаётся ссылка (защита от двойного клика)
_busy: set[int] = set()


# ------------------------------------------------------------------- хелперы
async def _protect(db: Database) -> bool:
    return await db.get_bool("protect_content")


async def _needs_captcha(db: Database, user_id: int) -> bool:
    if not await db.get_bool("captcha_enabled"):
        return False
    row = await db.get_user(user_id)
    return not (row and row["is_verified"])


async def send_captcha(
    bot: Bot, db: Database, chat_id: int, user_id: int, notice: Optional[str] = None
) -> None:
    cap = await generate_captcha()
    nonce = secrets.token_hex(3)
    _pending[user_id] = (nonce, cap.answer, time.time())

    template = await db.get_setting("text_captcha")
    caption = render(template, question=cap.question)
    if "{question}" not in template:
        caption += f"\n\nПример: {cap.question}"
    if notice:
        caption = f"{notice}\n\n{caption}"

    await bot.send_photo(
        chat_id,
        BufferedInputFile(cap.image, filename="captcha.png"),
        caption=caption[:1024],
        reply_markup=captcha_kb(cap.options, nonce),
        protect_content=await _protect(db),
    )


async def show_menu(bot: Bot, db: Database, chat_id: int, user: User) -> None:
    resources = await db.list_resources(active_only=True)
    text = render(await db.get_setting("text_welcome"), first_name=user.first_name or "")
    if not resources:
        text += "\n\nℹ️ Ресурсы пока не добавлены."
    await bot.send_message(
        chat_id,
        text,
        reply_markup=main_menu_kb(resources, show_admin=await db.is_admin(user.id)),
        protect_content=await _protect(db),
    )


def _parse_chat_id(raw: str) -> int | str:
    raw = raw.strip()
    try:
        return int(raw)
    except ValueError:
        return raw


def _human_hours(hours: int) -> str:
    if hours % 24 == 0:
        days = hours // 24
        if days == 1:
            return "24 часа"
        return f"{hours} ч. ({days} дн.)"
    return f"{hours} ч."


# --------------------------------------------------------------------- /start
@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot, db: Database, state: FSMContext) -> None:
    await state.clear()
    user = message.from_user
    if user is None:
        return
    if await _needs_captcha(db, user.id):
        await send_captcha(bot, db, message.chat.id, user.id)
    else:
        await show_menu(bot, db, message.chat.id, user)


# ---------------------------------------------------------------------- капча
@router.callback_query(F.data.startswith("cap:"))
async def on_captcha(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    user = cb.from_user
    try:
        _, nonce, value = (cb.data or "").split(":")
        chosen = int(value)
    except ValueError:
        await cb.answer()
        return

    pending = _pending.get(user.id)
    chat_id = cb.message.chat.id if cb.message else user.id

    if not pending or pending[0] != nonce or time.time() - pending[2] > CAPTCHA_TTL:
        await cb.answer("Капча устарела — отправляю новую.")
        await safe_delete(cb.message)
        await send_captcha(bot, db, chat_id, user.id)
        return

    _pending.pop(user.id, None)
    await safe_delete(cb.message)

    if chosen == pending[1]:
        await db.set_verified(user.id, True)
        await cb.answer("✅ Верно!")
        await show_menu(bot, db, chat_id, user)
    else:
        await cb.answer("❌ Неверно")
        await send_captcha(
            bot, db, chat_id, user.id, notice="❌ Неверный ответ. Попробуйте ещё раз."
        )


# ----------------------------------------------------------------------- меню
@router.callback_query(F.data == "menu")
async def on_menu(cb: CallbackQuery, bot: Bot, db: Database, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    chat_id = cb.message.chat.id if cb.message else cb.from_user.id
    await safe_delete(cb.message)
    if await _needs_captcha(db, cb.from_user.id):
        await send_captcha(bot, db, chat_id, cb.from_user.id)
    else:
        await show_menu(bot, db, chat_id, cb.from_user)


@router.callback_query(F.data == "newlink")
async def on_new_link(cb: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    last = await db.last_issued_for_user(cb.from_user.id)
    resource = await db.get_resource(last["resource_id"]) if last else None
    if resource is None or not resource["is_active"]:
        active = await db.list_resources(active_only=True)
        if len(active) == 1:
            resource = active[0]
        else:
            await cb.answer("Сначала выберите ресурс из списка выше.", show_alert=True)
            return
    await issue_link(cb, bot, db, config, resource["id"])


@router.callback_query(F.data.regexp(r"^res:\d+$"))
async def on_resource(cb: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    await issue_link(cb, bot, db, config, int((cb.data or "res:0").split(":")[1]))


# ------------------------------------------------------------- выдача ссылки
async def issue_link(
    cb: CallbackQuery, bot: Bot, db: Database, config: Config, resource_id: int
) -> None:
    user = cb.from_user
    chat_id = cb.message.chat.id if cb.message else user.id

    if await _needs_captcha(db, user.id):
        await cb.answer("Сначала пройдите проверку.", show_alert=True)
        await send_captcha(bot, db, chat_id, user.id)
        return

    resource = await db.get_resource(resource_id)
    if resource is None or not resource["is_active"]:
        await cb.answer("Этот ресурс сейчас недоступен.", show_alert=True)
        return

    # Кулдаун (админы не ограничиваются)
    if not await db.is_admin(user.id):
        cooldown = await db.get_int("cooldown_seconds", 60)
        row = await db.get_user(user.id)
        last_request = int(row["last_link_request"]) if row else 0
        remaining = cooldown - (int(time.time()) - last_request)
        if cooldown > 0 and remaining > 0:
            await cb.answer(
                f"⏳ Новую ссылку можно запросить через {remaining} сек.", show_alert=True
            )
            return

    if user.id in _busy:
        await cb.answer("⏳ Запрос уже обрабатывается…")
        return
    _busy.add(user.id)
    try:
        await cb.answer()
        rtype = normalize_type(resource["type"])
        expire_at: Optional[datetime] = None
        link: Optional[str] = None

        if rtype == TYPE_INVITE:
            link, expire_at = await _create_invite(bot, db, resource, user)
            if link is None:
                await bot.send_message(
                    chat_id,
                    "😔 Не удалось создать ссылку. Администратор уже уведомлён — "
                    "попробуйте позже.",
                )
                return
        else:
            row = await db.take_link(
                resource["id"], rtype, recycle=await db.get_bool("pool_recycle")
            )
            if row is None:
                await bot.send_message(
                    chat_id, "😔 Свободные ссылки закончились. Попробуйте позже."
                )
                await notify_admins(
                    bot,
                    db,
                    f"⚠️ В пуле ресурса #{resource['id']} «{resource['title']}» "
                    "закончились ссылки. Добавьте новые в админке.",
                    dedup_key=f"pool-empty:{resource['id']}",
                )
                return
            link = row["url"]

        await db.log_issued(user.id, resource["id"], link, expire_at)
        await db.touch_link_request(user.id)

        if expire_at is not None:
            expires = _human_hours(int(resource["ttl_hours"]))
            if int(resource["member_limit"]) == 1:
                expires += ", одно вступление"
        else:
            expires = "без ограничения по времени"

        template = await db.get_setting("text_link")
        text = render(
            template,
            resource=resource["title"],
            link=link,
            expires=expires,
            hours=resource["ttl_hours"] if rtype == TYPE_INVITE else "—",
            limit=resource["member_limit"] if rtype == TYPE_INVITE else "—",
            description=resource["description"] or "",
        )
        if "{link}" not in template:
            text += f"\n\n{link}"
        text = "\n".join(line.rstrip() for line in text.strip().splitlines())

        await bot.send_message(
            chat_id,
            text[:4096],
            reply_markup=link_kb(link, resource["id"]),
            protect_content=await _protect(db),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        log.info("Выдана ссылка user=%s resource=%s type=%s", user.id, resource["id"], rtype)
    except TelegramAPIError as exc:
        log.exception("Ошибка Telegram при выдаче ссылки: %s", exc)
    finally:
        _busy.discard(user.id)


async def _create_invite(
    bot: Bot, db: Database, resource: dict[str, Any], user: User
) -> tuple[Optional[str], Optional[datetime]]:
    """Создать одноразовую инвайт-ссылку. При ошибке — лог + уведомление админам."""
    chat_ref = (resource["chat_id"] or "").strip()
    if not chat_ref:
        await notify_admins(
            bot,
            db,
            f"⚠️ У ресурса #{resource['id']} «{resource['title']}» не задан chat_id. "
            "Укажите его в админке.",
            dedup_key=f"nochat:{resource['id']}",
        )
        return None, None

    expire = datetime.now(timezone.utc) + timedelta(hours=int(resource["ttl_hours"]))
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=_parse_chat_id(chat_ref),
            member_limit=int(resource["member_limit"]),
            expire_date=expire,
            name=f"kgs:{user.id}"[:32],
        )
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        hint = (
            "Проверьте, что бот добавлен в чат/канал администратором с правом "
            "«Приглашать пользователей», и что chat_id указан верно."
        )
        log.error(
            "Не удалось создать инвайт-ссылку для ресурса #%s (chat_id=%s): %s. %s",
            resource["id"],
            chat_ref,
            exc,
            hint,
        )
        await notify_admins(
            bot,
            db,
            f"❌ Не удалось создать инвайт-ссылку для ресурса #{resource['id']} "
            f"«{resource['title']}» (chat_id={chat_ref}).\n\nОшибка: {exc}\n\n{hint}",
            dedup_key=f"invite-fail:{resource['id']}",
        )
        return None, None
    except TelegramAPIError as exc:
        log.exception("Ошибка Telegram API при создании инвайта: %s", exc)
        await notify_admins(
            bot,
            db,
            f"❌ Ошибка Telegram API при создании ссылки для ресурса "
            f"#{resource['id']}: {exc}",
            dedup_key=f"invite-api:{resource['id']}",
        )
        return None, None

    # Отзываем предыдущую ссылку этого пользователя для этого ресурса (если была)
    previous = await db.last_issued_for_user(user.id, resource["id"])
    if previous and previous["link"] != invite.invite_link:
        try:
            await bot.revoke_chat_invite_link(
                chat_id=_parse_chat_id(chat_ref), invite_link=previous["link"]
            )
        except TelegramAPIError:
            pass  # уже истекла/отозвана/не наша — не критично
    return invite.invite_link, expire


# ------------------------------------------------------------------- fallback
@router.callback_query()
async def fallback_callback(cb: CallbackQuery) -> None:
    await cb.answer("Кнопка устарела или недоступна. Нажмите /start.", show_alert=True)
