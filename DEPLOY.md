# Установка автоответчика на сервер (`/opt/wel-bot`)

Бот стоит **отдельно от CRM**. В `/opt/bibarys-crm` (compose, Caddyfile, update.sh) ничего не меняется.

| Требование | Как сделано |
|---|---|
| Своя папка и свой compose | `/opt/wel-bot`, `docker-compose.yml`, compose-проект `wel-bot` |
| Порты не открываются | в compose нет `ports`. Telegram работает через long polling, Instagram через опрос API (раз в 20 с) |
| Токены только в `/opt/wel-bot/.env` | `chmod 600`, файл в `.gitignore`, в образ не копируется (`.dockerignore`) |
| `restart: unless-stopped`, `mem_limit: 256m`, логи 10m × 3 | есть (плюс `cpus: 0.5`) |
| Не root | контейнер запускается от пользователя `bot` (uid 1000) |
| База CRM не используется | своя SQLite в docker-томе `wel-bot_wel-bot-data`. Сети CRM бот не видит |

## 1. Установка (один раз)
Репозиторий приватный: серверу нужен доступ на чтение (GitHub → репозиторий → Settings → Deploy keys → ключ сервера, только чтение).
```bash
git clone -b claude/happy-franklin-6wzx0g git@github.com:bibarysoryntay-oss/telegrambotwel.git /opt/wel-bot
cd /opt/wel-bot
cp .env.bot.example .env && chmod 600 .env
nano .env                       # вписать токены (см. ниже)
docker compose -f /opt/wel-bot/docker-compose.yml up -d --build
```

Что вписать в `.env`:
| Переменная | Где взять |
|---|---|
| `RESPONDER_BOT_TOKEN` | @BotFather → токен бота для менеджеров |
| `RESPONDER_CHAT_IDS` | после запуска написать боту `/start`, он пришлёт ID. Вписать его и выполнить `docker compose up -d` |
| `IG_USER_ID` | Graph API Explorer: `me/accounts?fields=instagram_business_account` → `instagram_business_account.id` |
| `IG_PAGE_ID`, `IG_PAGE_ACCESS_TOKEN` | Graph API Explorer: `me/accounts` → `id` и `access_token` страницы |

Токен страницы нужен с разрешениями `instagram_basic`, `instagram_manage_comments`, `instagram_manage_messages`, `pages_show_list`, `pages_read_engagement`, `pages_manage_metadata`. Если взять его из **долгоживущего** токена пользователя, токен страницы не истекает. Если токен перестанет работать, бот сам напишет об этом в Telegram.

В приложении Instagram Welcome Travel включите: Настройки → Сообщения и ответы на истории → Инструменты для сообщений → **Разрешить доступ к сообщениям**.

## 2. Обновление
```bash
cd /opt/wel-bot && git pull && docker compose up -d --build
```
Данные (история диалогов) хранятся в docker-томе и при обновлении не теряются.

## 3. Проверка
```bash
docker compose -f /opt/wel-bot/docker-compose.yml logs --tail 50
docker compose -f /opt/wel-bot/docker-compose.yml ps        # через ~1 мин статус (healthy)
```
- В логах должно быть: `Бот запущен · правил: 3` и `Опрос Instagram каждые 20 с`.
- `healthy` означает, что опрос Instagram успешно прошёл за последние 5 минут. `unhealthy` означает, что Instagram не отвечает (чаще всего проблема в токене, причина видна в логах).
- В Telegram: `/status` показывает правила и время последнего опроса Instagram.
- Живая проверка: с другого аккаунта напишите «Ташкент» в комментарии под постом. Через ~20 с должны появиться ответ под комментарием и сообщение в директ. Затем отправьте в директ номер: должна прийти заявка в Telegram.

При первом запуске бот запоминает время и **не отвечает на старые** комментарии и сообщения, только на новые.

## Правка текстов
`replies.yaml` подключён в контейнер как файл: правите `/opt/wel-bot/replies.yaml`, затем `/reload` в Telegram. Пересборка не нужна.
(Если обновляете через `git pull`, сначала закоммитьте свои правки в репозиторий, иначе `git pull` может отказаться.)

## Остановка
```bash
docker compose -f /opt/wel-bot/docker-compose.yml down        # остановить (данные остаются в томе)
```
