# kgs — Telegram-бот с капчей и выдачей персональных ссылок

Бот защищает доступ к закрытым чатам/каналам и внешним ресурсам:

1. пользователь проходит математическую капчу (картинка Pillow + 4 inline-кнопки);
2. получает персональную одноразовую инвайт-ссылку (TTL по умолчанию 24 часа) или ссылку из пула / статическую ссылку;
3. всё настраивается из админ-панели `/admin` без перезапуска: тексты, ресурсы, пулы ссылок, кулдаун, `protect_content`, баны, статистика, рассылка.

Стек: Python 3.10+, aiogram 3.x, aiosqlite, Pillow, python-dotenv.

## Структура

```
kgs-bot/
├── main.py            # точка входа, логирование, запуск polling
├── config.py          # .env, константы, тексты по умолчанию
├── database.py        # SQLite: схема (автосоздание) и запросы
├── keyboards.py       # inline-клавиатуры
├── captcha.py         # генерация капчи (Pillow)
├── middlewares.py     # учёт пользователей, бан, антифлуд
├── utils.py           # уведомления админам и т.п.
├── handlers/
│   ├── user.py        # /start, капча, меню, выдача ссылок
│   └── admin.py       # админ-панель
├── requirements.txt
├── .env.example
├── kgs-bot.service    # unit-файл systemd
└── Dockerfile
```

## Установка на Ubuntu / Debian

### 1. Python и venv

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git fonts-dejavu-core
python3 --version   # нужен 3.10 или новее
```

Создайте пользователя и каталог (для systemd):

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin kgs
sudo mkdir -p /opt/kgs-bot
sudo cp -r ./kgs-bot/. /opt/kgs-bot/
sudo chown -R kgs:kgs /opt/kgs-bot
cd /opt/kgs-bot
sudo -u kgs python3 -m venv venv
```

> Для быстрого теста можно работать в любой папке без пользователя `kgs`.

### 2. Зависимости

```bash
sudo -u kgs /opt/kgs-bot/venv/bin/pip install --upgrade pip
sudo -u kgs /opt/kgs-bot/venv/bin/pip install -r requirements.txt
```

(Без sudo: `source venv/bin/activate && pip install -r requirements.txt`.)

### 3. Файл `.env`

```bash
cd /opt/kgs-bot
sudo -u kgs cp .env.example .env
sudo -u kgs nano .env
```

```env
BOT_TOKEN=123456789:AA...        # токен от @BotFather
BOT_USERNAME=kgs_bot             # username бота без @
ADMIN_IDS=123456789,987654321    # ID админов через запятую
DB_PATH=data/kgs.db
```

Свой числовой ID можно узнать у [@userinfobot](https://t.me/userinfobot).

### 4. Токен у @BotFather

1. Откройте [@BotFather](https://t.me/BotFather), отправьте `/newbot`.
2. Укажите имя и username бота (оканчивается на `bot`).
3. Скопируйте выданный токен в `BOT_TOKEN`.
4. (Рекомендуется) `/setprivacy` → Enable; `/setjoingroups` → Disable, чтобы бота не добавляли куда попало.

### 5. Добавьте бота админом в целевой чат/канал

1. Откройте чат или канал → «Управление» → «Администраторы» → «Добавить администратора» → выберите бота.
2. Обязательно включите право **«Приглашать пользователей» (Invite users via link)**. Остальные права не нужны.
3. Узнайте `chat_id`:
   - для приватных чатов/каналов: перешлите любое сообщение из чата боту [@getidsbot](https://t.me/getidsbot) или [@username_to_id_bot](https://t.me/username_to_id_bot). ID выглядит как `-1001234567890`;
   - для публичных — можно указать `@username` канала.
4. В боте: `/admin` → «Ресурсы» → «Добавить ресурс» → тип «Telegram-инвайт» → укажите `chat_id`.

Если бот не админ или нет права приглашать, бот **не упадёт**: ошибка запишется в `logs/bot.log` и придёт сообщением всем админам, а пользователь увидит вежливый отказ.

### 6. Запуск

```bash
cd /opt/kgs-bot
sudo -u kgs ./venv/bin/python main.py
```

Откройте бота, отправьте `/start`. Админ-панель: `/admin` или кнопка «🛠 Админка» в главном меню.
Логи: консоль и `logs/bot.log` (ротация 5 МБ × 3). База: `data/kgs.db` (таблицы создаются автоматически).

### 7. Автозапуск через systemd

Файл `kgs-bot.service` лежит в проекте:

```ini
[Unit]
Description=kgs Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=kgs
Group=kgs
WorkingDirectory=/opt/kgs-bot
ExecStart=/opt/kgs-bot/venv/bin/python main.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=/opt/kgs-bot

[Install]
WantedBy=multi-user.target
```

Установка:

```bash
sudo cp /opt/kgs-bot/kgs-bot.service /etc/systemd/system/kgs-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now kgs-bot
sudo systemctl status kgs-bot
journalctl -u kgs-bot -f          # живые логи
sudo systemctl restart kgs-bot    # перезапуск после правки .env
```

### 8. Docker (опционально)

```bash
cd kgs-bot
docker build -t kgs-bot .
docker run -d --name kgs-bot --restart unless-stopped \
  --env-file .env \
  -v $(pwd)/data:/app/data -v $(pwd)/logs:/app/logs \
  kgs-bot
```

Для `DB_PATH` внутри контейнера оставьте `data/kgs.db`.

## Как это работает

### Пользователь
- `/start` → если капча включена и пользователь не верифицирован, приходит картинка с примером вида `2 + 97` (цифры разных цветов, шумовые линии), пример дублируется текстом и 4 кнопками-ответами. Неверный ответ → ошибка и новая капча. Верный → `is_verified=1` и главное меню.
- Главное меню: описание из БД, кнопки активных ресурсов, «🔄 Получить новую ссылку», «⬅️ Назад».
- Типы ресурсов:
  - `telegram_invite` — `create_chat_invite_link(member_limit=…, expire_date=now+TTL)`; прежняя ссылка пользователя для этого ресурса отзывается;
  - `external_pool` — случайная неиспользованная ссылка из пула (когда пул исчерпан и включена «выдача по кругу», он сбрасывается; иначе админам приходит предупреждение);
  - `external_static` — всегда первая ссылка из списка ресурса + описание.
- Каждая выданная ссылка пишется в `issued_links`. Кулдаун между запросами — по умолчанию 60 сек (админы не ограничены). Все сообщения с меню/ссылками отправляются с `protect_content` (настройка включается/выключается в админке).

### Админ-панель (`/admin`)
- **Тексты**: приветствие/описание меню, текст капчи, текст ссылки. Плейсхолдеры: `{question}`, `{resource}`, `{link}`, `{expires}`, `{hours}`, `{limit}`, `{description}`, `{first_name}`. Есть сброс к умолчанию.
- **Ресурсы**: создание, редактирование (название, кнопка, описание, тип, chat_id, TTL, лимит), включение/выключение, удаление. Для внешних типов — пул ссылок: добавление списком, просмотр с пагинацией, удаление по одной, очистка использованных.
- **Защита**: капча вкл/выкл, `protect_content` вкл/выкл, выдача пула по кругу, кулдаун, бан/разбан по user_id.
- **Статистика**: пользователи, прошедшие капчу, забаненные, всего выдано, последние 10 выданных ссылок.
- **Рассылка** всем верифицированным (с предпросмотром и подтверждением; поддерживает любые типы сообщений).
- **Админы**: добавление/удаление админов в таблице `admins` (админы из `.env` задаются только там).

## Устранение неполадок

| Симптом | Решение |
|---|---|
| `Не задан BOT_TOKEN` | Создайте `.env` из `.env.example` |
| «Не удалось создать ссылку» | Бот должен быть админом чата с правом «Приглашать пользователей»; проверьте `chat_id` (приватные чаты: `-100…`) |
| Капча с мелким шрифтом | `sudo apt install fonts-dejavu-core` |
| Ошибки импорта aiogram на новых версиях | Используйте версию из `requirements.txt` (`aiogram==3.13.1`) |
