#!/usr/bin/env bash
# Запуск на сервері: sudo bash deploy.sh crm.example.com
# Чужі сервіси не чіпає: якщо порти 80/443 зайняті, лише показує, ким.
set -euo pipefail
cd "$(dirname "$0")"
export DOMAIN="${1:?Вкажіть домен: sudo bash deploy.sh crm.example.com}"
export APP_PORT="${APP_PORT:-8010}"

docker compose up -d --build app
for _ in $(seq 30); do
  curl -fs "http://127.0.0.1:$APP_PORT/health" >/dev/null && ok=1 && break
  sleep 1
done
[ "${ok:-}" ] || { docker compose logs app; echo "Застосунок не запустився"; exit 1; }
echo "Застосунок працює на 127.0.0.1:$APP_PORT"

own=$(docker compose --profile caddy ps -q caddy)
busy=$(ss -ltnpH '( sport = :80 or sport = :443 )')
if [ -z "$busy" ] || [ -n "$own" ]; then
  docker compose --profile caddy up -d caddy
  echo "Готово: https://$DOMAIN (сертифікат з'явиться приблизно за хвилину)"
else
  echo "Порти 80/443 вже зайняті, додайте $DOMAIN у наявний проксі (приклади в README):"
  echo "$busy"
  docker ps --format '{{.Names}}  {{.Image}}  {{.Ports}}' | grep -E ':(80|443)->' || true
fi
