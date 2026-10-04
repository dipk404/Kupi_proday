#!/usr/bin/env bash
#
# scripts/backup_db.sh — резервное копирование базы данных «Купи-Продай».
#
# Что делает:
#   1. Создаёт временный файл с параметрами подключения (chmod 600) и
#      удаляет его при выходе, чтобы пароль не попадал в список процессов.
#   2. Делает дамп через mysqldump --single-transaction (согласованный
#      снимок InnoDB без блокировки таблиц) и сжимает gzip.
#   3. Шифрует копию: age (рекомендуется) либо gpg — открытый ключ шифрования
#      лежит в BACKUP_PUBLIC_KEY_FILE и не является секретом.
#   4. Удаляет незашифрованные промежуточные файлы.
#   5. Ротирует копии: хранит последние BACKUP_KEEP штук (по умолчанию 14).
#   6. Пишет лог в LOG_FILE, не раскрывая пароль.
#
# Пароль берётся из переменной окружения DB_PASSWORD (или из BACKUP_ENV_FILE).
# Каталог хранения по умолчанию — ВНЕ репозитория: /var/backups/kupi_prodai
#
# Запуск:
#   DB_PASSWORD='...' ./scripts/backup_db.sh
#   BACKUP_ENV_FILE=/etc/kupi_prodai/backup.env ./scripts/backup_db.sh
#   ./scripts/backup_db.sh --help
#
# cron (пример, ежедневно в 3:15):
#   15 3 * * * BACKUP_ENV_FILE=/etc/kupi_prodai/backup.env \
#           /opt/kupi_prodai/scripts/backup_db.sh >> /var/log/kupi_prodai/backup.log 2>&1

set -Eeuo pipefail

# --- Значения по умолчанию (переопределяются окружением или .env) -------------
DB_NAME="${DB_NAME:-kupi_prodai}"
DB_USER="${DB_USER:-root}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"

# Каталог хранения копий: по умолчанию вне репозитория.
BACKUP_DIR="${BACKUP_DIR:-/var/backups/kupi_prodai}"
LOG_FILE="${LOG_FILE:-/var/log/kupi_prodai/backup.log}"

# Количество хранимых копий (ротация).
BACKUP_KEEP="${BACKUP_KEEP:-14}"

# Метод шифрования: age | gpg | none (none оставляет копию без шифрования
# и допустим только для локальной отладки на тестовых данных).
BACKUP_ENCRYPT="${BACKUP_ENCRYPT:-age}"

# Открытый ключ age (нужен только для чтения, секретом не является).
BACKUP_PUBLIC_KEY_FILE="${BACKUP_PUBLIC_KEY_FILE:-}"

# GPG: идентификатор открытого ключа, которому шифруем.
BACKUP_GPG_RECIPIENT="${BACKUP_GPG_RECIPIENT:-}"

# Файл с переменными окружения, если пароль не передан в окружении.
BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-}"

SCRIPT_NAME="$(basename "$0")"
umask 077

log() {
    local level="$1"
    shift
    local line
    line="$(date '+%Y-%m-%d %H:%M:%S') [${level}] ${SCRIPT_NAME}: $*"
    printf '%s\n' "${line}"
    if [ -d "$(dirname "${LOG_FILE}")" ]; then
        printf '%s\n' "${line}" >>"${LOG_FILE}" 2>/dev/null || true
    fi
}

die() {
    log ERROR "$*"
    exit 1
}

usage() {
    sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
}

cleanup() {
    local code=$?
    if [ -n "${CNF_FILE:-}" ] && [ -f "${CNF_FILE:-}" ]; then
        shred -u "${CNF_FILE}" 2>/dev/null || rm -f "${CNF_FILE}"
    fi
    if [ -n "${PLAIN_DUMP:-}" ] && [ -f "${PLAIN_DUMP:-}" ]; then
        shred -u "${PLAIN_DUMP}" 2>/dev/null || rm -f "${PLAIN_DUMP}"
    fi
    if [ -n "${GZ_DUMP:-}" ] && [ -f "${GZ_DUMP:-}" ]; then
        shred -u "${GZ_DUMP}" 2>/dev/null || rm -f "${GZ_DUMP}"
    fi
    exit "${code}"
}
trap cleanup EXIT

require_command() {
    command -v "$1" >/dev/null 2>&1 || die "Не найдена утилита $1 — установите её."
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h | --help)
            usage
            exit 0
            ;;
        *)
            die "Неизвестный аргумент: $1 (см. --help)"
            ;;
    esac
done

# --- Подключение параметров окружения ----------------------------------------
if [ -n "${BACKUP_ENV_FILE}" ]; then
    [ -r "${BACKUP_ENV_FILE}" ] || die "Файл ${BACKUP_ENV_FILE} недоступен для чтения."
    log INFO "Читаю переменные окружения из ${BACKUP_ENV_FILE}"
    # shellcheck disable=SC1090
    set -a
    . "${BACKUP_ENV_FILE}"
    set +a
fi

DB_PASSWORD="${DB_PASSWORD:-}"
[ -n "${DB_PASSWORD}" ] || die "Не задан DB_PASSWORD (передайте переменной или через BACKUP_ENV_FILE)."

# Каталог хранения обязан находиться вне репозитория: копии содержат данные
# пользователей и не должны попадать под контроль версий.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Создаём каталог (в системах сборки он может ещё не существовать) и сразу
# приводим путь к абсолютному, иначе проверка «внутри репозитория» не сработает.
mkdir -p "${BACKUP_DIR}"
BACKUP_DIR="$(cd "${BACKUP_DIR}" && pwd -P)"
case "${BACKUP_DIR}/" in
    "${PROJECT_DIR}/"*)
        rm -rf -- "${BACKUP_DIR}"
        die "BACKUP_DIR (${BACKUP_DIR}) находится внутри репозитория — выберите каталог вне проекта."
        ;;
esac

require_command mysqldump
require_command gzip
case "${BACKUP_ENCRYPT}" in
    age)
        require_command age
        [ -n "${BACKUP_PUBLIC_KEY_FILE}" ] || die "Для age укажите BACKUP_PUBLIC_KEY_FILE."
        [ -r "${BACKUP_PUBLIC_KEY_FILE}" ] || die "Ключ ${BACKUP_PUBLIC_KEY_FILE} недоступен."
        ;;
    gpg)
        require_command gpg
        [ -n "${BACKUP_GPG_RECIPIENT}" ] || die "Для gpg укажите BACKUP_GPG_RECIPIENT."
        ;;
    none)
        log WARN "Шифрование отключено (BACKUP_ENCRYPT=none) — копия остаётся незашифрованной!"
        ;;
    *)
        die "Неизвестный BACKUP_ENCRYPT=${BACKUP_ENCRYPT} (ожидается age, gpg или none)."
        ;;
esac

TIMESTAMP="$(date '+%Y%m%d-%H%M%S')"
BASE_NAME="kupi_prodai-${TIMESTAMP}.sql.gz"
CNF_FILE="$(mktemp "${TMPDIR:-/tmp}/kupi-backup-cnf.XXXXXX")"
PLAIN_DUMP="$(mktemp "${TMPDIR:-/tmp}/kupi-backup-dump.XXXXXX")"
GZ_DUMP="${PLAIN_DUMP}.gz"

# Пароль передаётся через --defaults-extra-file: он не виден в ps и списке
# процессов, в отличие от MYSQL_PWD или -p<пароль> в командной строке.
cat >"${CNF_FILE}" <<EOF
[client]
host=${DB_HOST}
port=${DB_PORT}
user=${DB_USER}
password=${DB_PASSWORD}
EOF
chmod 600 "${CNF_FILE}"

log INFO "Дамп ${DB_NAME} с ${DB_HOST}:${DB_PORT} (пользователь ${DB_USER})"
mysqldump --defaults-extra-file="${CNF_FILE}" \
    --single-transaction \
    --quick \
    --routines \
    --triggers \
    --events \
    --hex-blob \
    --default-character-set=utf8mb4 \
    --set-gtid-purged=OFF \
    "${DB_NAME}" | gzip -9 >"${GZ_DUMP}"

# mysqldump в конвейере может завершиться ошибкой — проверяем размер.
[ -s "${GZ_DUMP}" ] || die "Дамп пуст — проверьте доступ к базе."
GZ_SIZE="$(du -h "${GZ_DUMP}" | cut -f1)"
log INFO "Сжатый дамп готов: ${BASE_NAME} (${GZ_SIZE})"

FINAL_PATH="${BACKUP_DIR}/${BASE_NAME}"
case "${BACKUP_ENCRYPT}" in
    age)
        # age шифрует поток, незашифрованный архив остаётся только во временном
        # каталоге и удаляется в trap-обработчике.
        age --recipient "${BACKUP_PUBLIC_KEY_FILE}" \
            --output "${FINAL_PATH}.age" \
            "${GZ_DUMP}"
        log INFO "Копия зашифрована age: ${FINAL_PATH}.age"
        ;;
    gpg)
        gpg --batch --yes --trust-model always \
            --recipient "${BACKUP_GPG_RECIPIENT}" \
            --encrypt --output "${FINAL_PATH}.gpg" \
            "${GZ_DUMP}"
        log INFO "Копия зашифрована gpg: ${FINAL_PATH}.gpg"
        ;;
    none)
        mv "${GZ_DUMP}" "${FINAL_PATH}"
        log INFO "Копия сохранена без шифрования: ${FINAL_PATH}"
        ;;
esac
chmod 600 "${FINAL_PATH}"* 2>/dev/null || true

# --- Ротация: оставляем последние BACKUP_KEEP копий --------------------------
log INFO "Ротация: храним последние ${BACKUP_KEEP} копий"
find "${BACKUP_DIR}" -maxdepth 1 -type f \
    \( -name 'kupi_prodai-*.sql.gz.age' \
    -o -name 'kupi_prodai-*.sql.gz.gpg' \
    -o -name 'kupi_prodai-*.sql.gz' \) \
    -printf '%T@ %p\n' 2>/dev/null |
    sort -rn |
    tail -n "+$((BACKUP_KEEP + 1))" |
    cut -d' ' -f2- |
    while IFS= read -r old; do
        [ -n "${old}" ] || continue
        rm -f -- "${old}"
        log INFO "Удалена устаревшая копия: $(basename "${old}")"
    done

REMAINING="$(find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'kupi_prodai-*' | wc -l | tr -d ' ')"
log INFO "Готово. Копий в каталоге: ${REMAINING}, каталог: ${BACKUP_DIR}"
