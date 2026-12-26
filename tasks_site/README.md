# Мои задачи — отдельный сайт

Задачи, привычки и питание. Свой вход, свои уведомления, с Telegram не связан.
Один процесс на Python (aiohttp) и один файл SQLite.

## Запуск на своём сервере

Рядом с CRM, которая уже отдаёт адрес сайта через свой Caddy (её `deploy/README.md`):

```
git clone -b claude/my-tasks-site https://github.com/bibarysoryntay-oss/telegrambotwel.git /opt/my-tasks
cd /opt/my-tasks
echo 'APP_URL=https://tasks.ваш-домен' > tasks_site/.env && chmod 600 tasks_site/.env
docker compose -f tasks_site/compose.yml up -d --build
```

Открыть адрес и сразу зарегистрироваться: аккаунт получает только первый.
Ключи дописываются в `tasks_site/.env`, потом та же последняя команда.
Обновление: `git pull` и та же последняя команда. Данные — в томе `my-tasks_data`.

## Запуск на Railway

1. **New Project → Deploy from GitHub repo →** `telegrambotwel`. Это новый проект, бот остаётся в своём.
2. В сервисе **Settings → Source → Branch**: `claude/my-tasks-site`.
3. На схеме проекта: правая кнопка по сервису **→ Attach Volume**, путь `/data`. Без диска сайт не запустится.
4. **Settings → Networking → Generate Domain**, порт `8080`.
5. **Variables**: добавить `PORT` = `8080` и `APP_URL` = адрес из шага 4 вместе с `https://`. Нажать **Deploy**.
6. Открыть адрес и сразу зарегистрироваться: аккаунт получает только первый, потом регистрация закрыта.

Больше ничего не обязательно. Ключи ниже вписываются только в **Variables** (на своём сервере — в `tasks_site/.env`).

## Переменные

| Переменная | Зачем |
| --- | --- |
| `APP_URL` | Адрес сайта. Поменялся (свой домен) — поменять и здесь |
| `GROQ_API_KEY` или `OPENAI_API_KEY` | Голосовой ввод |
| `ANTHROPIC_API_KEY` | Голосом понимать даты и делить фразу на задачи. Без него фраза делится просто: по строкам и «;» |
| `MAIL_FROM` и `RESEND_API_KEY` / `BREVO_API_KEY` / `SMTP_URL` | Письма: подтверждение email, «Забыли пароль?», напоминания |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | «Войти через Google». Адрес возврата: `APP_URL` + `/api/auth/google/callback` |
| `ALLOW_SIGNUP` | `true` — регистрироваться может любой |
| `DEFAULT_TIMEZONE` | Пояс по умолчанию, `Asia/Almaty` |
| `SECRET_KEY`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | Можно не задавать: создаются при первом запуске и лежат на диске |

Когда письма подключат после регистрации, при следующем входе сайт попросит подтвердить email.

## Обслуживание

- Копия базы раз в сутки: `/data/backups`, последние 14. Она на том же диске, поэтому иногда
  скачивайте данные в настройках сайта.
- Забыли пароль, а писем нет: в консоли сервиса `python -m tasks_site password EMAIL`
  (на своём сервере — `docker exec -it my-tasks python -m tasks_site password EMAIL`).

## Проверка

```
pip install -r tasks_site/requirements.txt pytest pytest-asyncio
python -m pytest tests_site
DATABASE_PATH=/tmp/check/app.db PORT=8091 ALLOW_SIGNUP=true python -m tasks_site &
node tests_site/browser.cjs http://localhost:8091
```
