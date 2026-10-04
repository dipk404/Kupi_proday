#!/bin/sh
#
# docker/entrypoint.sh — запуск контейнера приложения «Купи-Продай».
#
# Последовательность: дождаться готовности MySQL → применить миграции →
# собрать статику → (необязательно) заполнить категории и демо-данные →
# передать команду gunicorn. Скрипт не читает и не печатает секреты:
# все параметры приходят через переменные окружения.
set -eu

echo "[entrypoint] Ожидание базы данных ${DB_HOST:-db}:${DB_PORT:-3306} ..."
python - <<'PY'
import os
import sys
import time

import MySQLdb

host = os.environ.get("DB_HOST", "db")
port = int(os.environ.get("DB_PORT", "3306"))
user = os.environ.get("DB_USER", "root")
password = os.environ.get("DB_PASSWORD", "")
name = os.environ.get("DB_NAME", "kupi_prodai")
timeout = int(os.environ.get("DB_WAIT_SECONDS", "60"))

deadline = time.monotonic() + timeout
last_error = None
while time.monotonic() < deadline:
    try:
        connection = MySQLdb.connect(
            host=host, port=port, user=user, passwd=password, db=name
        )
        connection.close()
        print(f"[entrypoint] База данных доступна ({name}@{host}).")
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001 - ожидание готовности БД
        last_error = exc
        time.sleep(2)

sys.stderr.write(f"[entrypoint] База данных недоступна: {last_error}\n")
sys.exit(1)
PY

echo "[entrypoint] Применение миграций..."
python manage.py migrate --noinput

echo "[entrypoint] Сборка статики..."
python manage.py collectstatic --noinput --clear

if [ "${DJANGO_SEED_CATEGORIES:-0}" = "1" ]; then
    echo "[entrypoint] Наполнение справочника категорий..."
    python manage.py seed_categories
fi

if [ "${DJANGO_SEED_DEMO_DATA:-0}" = "1" ]; then
    echo "[entrypoint] Загрузка демонстрационных данных..."
    python manage.py seed_demo_data
fi

echo "[entrypoint] Запуск: $*"
exec "$@"
