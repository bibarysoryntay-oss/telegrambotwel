#!/usr/bin/env bash
# Установка и обновление автоответчика. Запускать из /opt/welcome-responder: ./deploy/update.sh
# CRM не трогает: свой compose-проект welcome-responder.
set -euo pipefail
cd "$(dirname "$0")/.."

COMPOSE="docker compose -f deploy/docker-compose.yml"

[ -f .env ] || { echo "Нет .env — скопируйте .env.example в .env и заполните."; exit 1; }
set -a; . ./.env; set +a
NET="${CRM_NETWORK:-deploy_default}"
docker network inspect "$NET" >/dev/null 2>&1 || {
  echo "Не найдена docker-сеть CRM «$NET». Посмотрите имя: docker network ls — и впишите CRM_NETWORK=... в .env"; exit 1; }

echo "→ git pull"
git pull --ff-only

mkdir -p data
chown 1000:1000 data 2>/dev/null || true

echo "→ сборка и запуск"
$COMPOSE up -d --build

echo "→ проверка здоровья контейнера"
for i in $(seq 1 30); do
  status=$(docker inspect -f '{{.State.Health.Status}}' welcome-responder 2>/dev/null || echo "none")
  [ "$status" = "healthy" ] && break
  sleep 2
done
if [ "$status" != "healthy" ]; then
  echo "✗ Контейнер не стал healthy (статус: $status). Логи:"; $COMPOSE logs --tail 50 responder; exit 1
fi
echo "✓ Контейнер работает"

if [ -n "${PUBLIC_URL:-}" ]; then
  if curl -fsS --max-time 10 "$PUBLIC_URL/health" | grep -q ok; then
    echo "✓ Снаружи доступен: $PUBLIC_URL/health"
  else
    echo "⚠ $PUBLIC_URL/health не отвечает — проверьте DNS и блок в Caddyfile CRM"
  fi
fi
docker stats --no-stream --format "Память: {{.MemUsage}}" welcome-responder
