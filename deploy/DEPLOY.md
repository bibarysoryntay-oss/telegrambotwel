# Установка автоответчика на сервер wel-crm.space

Бот ставится **отдельно от CRM**: папка `/opt/welcome-responder`, свой compose-проект `welcome-responder`.
CRM, её `docker-compose.yml` и `update.sh` не меняются. Меняется только одно: в Caddyfile CRM добавляется блок для поддомена.

| | |
|---|---|
| Telegram | long polling, ни домен, ни порт не нужны |
| Instagram | Meta присылает вебхуки на `https://bot.wel-crm.space/webhook`. Без этого никак: другого способа Instagram не даёт |
| Порты | контейнер не публикует ни одного порта. Caddy CRM ходит к нему по имени `welcome-responder` через docker-сеть CRM |
| База CRM | не используется. У бота своя SQLite в `/opt/welcome-responder/data` |
| Ресурсы | `mem_limit: 256m`, `cpus: 0.5` (фактически бот занимает около 60–90 МБ) |
| Наружу через Caddy | только `/webhook` и `/health`, остальное отдаёт 404 |

> Почему бот подключается к docker-сети CRM: это единственный способ, при котором Caddy видит бота, а в compose CRM ничего не меняется и порт на хосте не открывается. В этой же сети находится Postgres, но бот к нему не подключается, а база защищена паролем. Если хотите полной изоляции, можно сделать отдельную сеть, но тогда в compose CRM нужно добавить caddy в эту сеть (3 строки).

## 1. DNS
A-запись: `bot.wel-crm.space → 178.105.196.190`. Проверка: `dig +short bot.wel-crm.space`.

## 2. Код
Репозиторий приватный. Дайте серверу доступ на чтение (Deploy key в GitHub → Settings → Deploy keys) или клонируйте с токеном.
```bash
cd /opt
git clone -b claude/happy-franklin-6wzx0g git@github.com:bibarysoryntay-oss/telegrambotwel.git welcome-responder
cd welcome-responder
```

## 3. Настройки
```bash
docker network ls | grep default     # найти сеть CRM, обычно deploy_default
cp .env.example .env && nano .env
chmod 600 .env
```
Заполнить: `RESPONDER_BOT_TOKEN`, `RESPONDER_CHAT_IDS`, `IG_USER_ID`, `IG_PAGE_ID`, `IG_PAGE_ACCESS_TOKEN`,
`META_APP_SECRET`, `WEBHOOK_VERIFY_TOKEN` (придумать), `CRM_NETWORK`, `PUBLIC_URL=https://bot.wel-crm.space`.
`AI_REPLIES=false` (бесплатный режим, ключ Claude не нужен).

## 4. Запуск
```bash
./deploy/update.sh
```
Скрипт делает `git pull` → сборку → запуск → ждёт статус `healthy` → проверяет `PUBLIC_URL/health` → показывает память.
Тем же скриптом бот потом обновляется.

## 5. Caddy (вместе с проверкой)
```bash
cd /opt/bibarys-crm
cp deploy/Caddyfile deploy/Caddyfile.bak-$(date +%F)
cat /opt/welcome-responder/deploy/Caddyfile.snippet >> deploy/Caddyfile
docker compose -f deploy/docker-compose.yml exec caddy caddy validate --config /etc/caddy/Caddyfile
docker compose -f deploy/docker-compose.yml exec caddy caddy reload  --config /etc/caddy/Caddyfile
curl -s https://bot.wel-crm.space/health        # → ok
curl -s https://wel-crm.space/api/health        # CRM жива → "status":"ok"
```
Путь `/etc/caddy/Caddyfile` указан как в стандартном образе. Если в compose CRM Caddyfile подключён по другому пути, укажите его.
Откат: `cp deploy/Caddyfile.bak-<дата> deploy/Caddyfile` и тот же `caddy reload`.

## 6. Проверка
- Напишите боту в Telegram `/start`. Если ID чата ещё не вписан, бот пришлёт его. Впишите ID в `RESPONDER_CHAT_IDS` и снова запустите `./deploy/update.sh`.
- `/status` в Telegram покажет правила и состояние.
- Логи: `docker compose -f deploy/docker-compose.yml logs -f --tail 100`.

## Правка текстов
`replies.yaml` подключён в контейнер как файл. После правки (`nano /opt/welcome-responder/replies.yaml`) отправьте боту `/reload`. Пересобирать ничего не нужно.

## Остановка / удаление
```bash
docker compose -f deploy/docker-compose.yml down     # остановить (данные в data/ сохраняются)
```
Затем удалите блок `bot.wel-crm.space` из Caddyfile CRM и выполните `caddy reload`.
