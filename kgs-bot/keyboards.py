"""Inline-клавиатуры пользователя и админ-панели."""
from __future__ import annotations

from typing import Any, Iterable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import RESOURCE_TYPES, TEXT_META, TYPE_INVITE, normalize_type


# ---------------------------------------------------------------- пользователь
def captcha_kb(options: list[int], nonce: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for opt in options:
        b.button(text=str(opt), callback_data=f"cap:{nonce}:{opt}")
    b.adjust(2)
    return b.as_markup()


def main_menu_kb(resources: Iterable[dict[str, Any]], show_admin: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for res in resources:
        b.button(text=res["button_text"], callback_data=f"res:{res['id']}")
    b.adjust(1)
    b.row(InlineKeyboardButton(text="🔄 Получить новую ссылку", callback_data="newlink"))
    b.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="menu"))
    if show_admin:
        b.row(InlineKeyboardButton(text="🛠 Админка", callback_data="adm:main"))
    return b.as_markup()


def link_kb(url: str, resource_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🚀 Перейти по ссылке", url=url)
    b.button(text="🔄 Получить новую ссылку", callback_data=f"res:{resource_id}")
    b.button(text="⬅️ Назад", callback_data="menu")
    b.adjust(1)
    return b.as_markup()


# --------------------------------------------------------------------- админка
def _kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    """rows: список рядов из (текст, callback_data)."""
    b = InlineKeyboardBuilder()
    for row in rows:
        b.row(*[InlineKeyboardButton(text=t, callback_data=c) for t, c in row])
    return b.as_markup()


def admin_main_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [("📝 Тексты", "adm:texts"), ("📦 Ресурсы", "adm:res")],
            [("🛡 Защита", "adm:set"), ("📊 Статистика", "adm:stats")],
            [("📣 Рассылка", "adm:bc"), ("👮 Админы", "adm:admins")],
            [("🏠 В главное меню", "menu")],
        ]
    )


def back_kb(callback: str = "adm:main", text: str = "⬅️ Назад") -> InlineKeyboardMarkup:
    return _kb([[(text, callback)]])


def cancel_kb() -> InlineKeyboardMarkup:
    return _kb([[("✖️ Отмена", "adm:cancel")]])


def confirm_kb(yes_cb: str, no_cb: str, yes_text: str = "✅ Подтвердить") -> InlineKeyboardMarkup:
    return _kb([[(yes_text, yes_cb), ("✖️ Отмена", no_cb)]])


def texts_kb() -> InlineKeyboardMarkup:
    rows = [[(meta["title"], f"adm:text:{name}")] for name, meta in TEXT_META.items()]
    rows.append([("⬅️ Назад", "adm:main")])
    return _kb(rows)


def text_edit_kb(name: str) -> InlineKeyboardMarkup:
    return _kb(
        [
            [("♻️ Сбросить к умолчанию", f"adm:textreset:{name}")],
            [("⬅️ Назад", "adm:texts")],
        ]
    )


def resources_kb(resources: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = [
        [(f"{'✅' if r['is_active'] else '⛔'} #{r['id']} {r['title']}", f"adm:r:{r['id']}")]
        for r in resources
    ]
    rows.append([("➕ Добавить ресурс", "adm:rnew")])
    rows.append([("⬅️ Назад", "adm:main")])
    return _kb(rows)


def resource_kb(res: dict[str, Any]) -> InlineKeyboardMarkup:
    rid = res["id"]
    rows = [
        [("✏️ Название", f"adm:re:{rid}:title"), ("✏️ Кнопка", f"adm:re:{rid}:button_text")],
        [("✏️ Описание", f"adm:re:{rid}:description")],
    ]
    if normalize_type(res["type"]) == TYPE_INVITE:
        rows.append([("✏️ Chat ID", f"adm:re:{rid}:chat_id")])
        rows.append(
            [("✏️ TTL (часы)", f"adm:re:{rid}:ttl_hours"), ("✏️ Лимит входов", f"adm:re:{rid}:member_limit")]
        )
    else:
        rows.append([("🔗 Пул ссылок", f"adm:p:{rid}")])
    rows.append([("🔁 Сменить тип", f"adm:rty:{rid}")])
    rows.append(
        [
            ("⛔ Отключить" if res["is_active"] else "✅ Включить", f"adm:rt:{rid}"),
            ("🗑 Удалить", f"adm:rd:{rid}"),
        ]
    )
    rows.append([("⬅️ К списку", "adm:res")])
    return _kb(rows)


def type_kb(resource_id: int | None = None) -> InlineKeyboardMarkup:
    rows = []
    for rtype, label in RESOURCE_TYPES.items():
        cb = f"adm:rsty:{resource_id}:{rtype}" if resource_id else f"adm:rnewtype:{rtype}"
        rows.append([(label, cb)])
    rows.append([("✖️ Отмена", "adm:cancel" if resource_id is None else f"adm:r:{resource_id}")])
    return _kb(rows)


def pool_kb(resource_id: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [("➕ Добавить ссылки", f"adm:pa:{resource_id}")],
            [("📋 Посмотреть список", f"adm:pl:{resource_id}:0")],
            [("🧹 Очистить использованные", f"adm:pc:{resource_id}")],
            [("⬅️ К ресурсу", f"adm:r:{resource_id}")],
        ]
    )


def pool_list_kb(
    resource_id: int, links: list[dict[str, Any]], page: int, has_next: bool
) -> InlineKeyboardMarkup:
    rows = []
    for link in links:
        mark = "✔️" if link["is_used"] else "🆕"
        short = link["url"].replace("https://", "").replace("http://", "")[:34]
        rows.append([(f"🗑 {mark} {short}", f"adm:pd:{resource_id}:{link['id']}:{page}")])
    nav = []
    if page > 0:
        nav.append(("◀️", f"adm:pl:{resource_id}:{page - 1}"))
    if has_next:
        nav.append(("▶️", f"adm:pl:{resource_id}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("⬅️ К пулу", f"adm:p:{resource_id}")])
    return _kb(rows)


def settings_kb(captcha: bool, protect: bool, recycle: bool, cooldown: int) -> InlineKeyboardMarkup:
    def onoff(v: bool) -> str:
        return "✅ вкл" if v else "⛔ выкл"

    return _kb(
        [
            [(f"Капча: {onoff(captcha)}", "adm:tg:captcha")],
            [(f"protect_content: {onoff(protect)}", "adm:tg:protect")],
            [(f"Выдача пула по кругу: {onoff(recycle)}", "adm:tg:recycle")],
            [(f"⏱ Кулдаун: {cooldown} сек.", "adm:cd")],
            [("🚫 Забанить", "adm:ban"), ("♻️ Разбанить", "adm:unban")],
            [("⬅️ Назад", "adm:main")],
        ]
    )


def admins_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [("➕ Добавить админа", "adm:aadd"), ("➖ Удалить админа", "adm:adel")],
            [("⬅️ Назад", "adm:main")],
        ]
    )
