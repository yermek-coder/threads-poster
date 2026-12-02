#!/usr/bin/env bash
# Деплой на сервер по SSH: rsync кода + docker compose (project threads-poster).
# Секреты: локальный ./.env.server (gitignored) копируется на сервер как /opt/threads-poster/.env.
set -euo pipefail
cd "$(dirname "$0")/.."
# Куда деплоить: DEPLOY_HOST (SSH-хост или алиас) из окружения или из ./.env.deploy (gitignored).
if [ -f .env.deploy ]; then . ./.env.deploy; fi
HOST=${DEPLOY_HOST:?"Задайте DEPLOY_HOST (в окружении или в .env.deploy)"}
DIR=${DEPLOY_DIR:-/opt/threads-poster}

[ -f .env.server ] || { echo "Нет .env.server (см. .env.example)"; exit 1; }

rsync -az --delete \
  --exclude .git --exclude node_modules --exclude .next --exclude .venv \
  --exclude __pycache__ --exclude 'data/' --exclude '.env*' --exclude '*.db' \
  ./ "$HOST:$DIR/"
scp -q .env.server "$HOST:$DIR/.env" && ssh "$HOST" chmod 600 "$DIR/.env"

ssh "$HOST" "cd $DIR && docker compose -p threads-poster -f docker-compose.yml -f docker-compose.server.yml up -d --build --remove-orphans && docker image prune -f >/dev/null && docker compose -p threads-poster ps"
