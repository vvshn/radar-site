#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# backup-pg.sh — pg_dump → S3/MinIO с ротацией по дням.
#
# Переменные окружения (обязательные):
#   PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD
#   S3_ENDPOINT   — URL S3/MinIO (например http://minio:9000)
#   S3_BUCKET     — имя бакета (например radar-backups)
#   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY
#
# Переменные окружения (опциональные):
#   S3_REGION         — регион (default: us-east-1)
#   BACKUP_RETENTION  — дней хранения (default: 30)
#   BACKUP_PREFIX     — префикс ключа в S3 (default: db)
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

S3_REGION="${S3_REGION:-us-east-1}"
BACKUP_RETENTION="${BACKUP_RETENTION:-30}"
BACKUP_PREFIX="${BACKUP_PREFIX:-db}"

TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
DATE_ONLY=$(date +"%Y%m%d")
DUMP_FILE="/tmp/radar_${TIMESTAMP}.sql.gz"
S3_KEY="${BACKUP_PREFIX}/${DATE_ONLY}/radar_${TIMESTAMP}.sql.gz"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') [backup] $*"; }

cleanup() {
    rm -f "${DUMP_FILE}"
}
trap cleanup EXIT

# ── 1. pg_dump ────────────────────────────────────────────────────────────────
log "Начинаю pg_dump: ${PGDATABASE}@${PGHOST}:${PGPORT}"
pg_dump \
    -h "${PGHOST}" \
    -p "${PGPORT}" \
    -U "${PGUSER}" \
    -d "${PGDATABASE}" \
    --no-password \
    --format=plain \
    --serializable-deferrable \
    --quote-all-identifiers \
    | gzip -9 > "${DUMP_FILE}"

SIZE=$(stat -f%z "${DUMP_FILE}" 2>/dev/null || stat -c%s "${DUMP_FILE}" 2>/dev/null || echo "unknown")
log "Дамп создан: ${DUMP_FILE} (${SIZE} байт)"

# ── 2. Загрузка в S3/MinIO ───────────────────────────────────────────────────
log "Загружаю в S3: ${S3_BUCKET}/${S3_KEY}"
AWS_CLI_AUTO_PROMPT=off aws s3 cp \
    "${DUMP_FILE}" \
    "s3://${S3_BUCKET}/${S3_KEY}" \
    --endpoint-url "${S3_ENDPOINT}" \
    --region "${S3_REGION}" \
    --no-progress

log "Загрузка завершена: s3://${S3_BUCKET}/${S3_KEY}"

# ── 3. Ротация: удаление бэкапов старше BACKUP_RETENTION дней ────────────────
CUTOFF_DATE=$(date -d "-${BACKUP_RETENTION} days" +"%Y%m%d" 2>/dev/null \
    || date -v-${BACKUP_RETENTION}d +"%Y%m%d" 2>/dev/null)

if [ -n "${CUTOFF_DATE}" ]; then
    log "Ротация: удаление бэкапов старше ${CUTOFF_DATE} (${BACKUP_RETENTION} дней)"

    aws s3 ls \
        "s3://${S3_BUCKET}/${BACKUP_PREFIX}/" \
        --endpoint-url "${S3_ENDPOINT}" \
        --region "${S3_REGION}" \
        --recursive \
        | awk '{print $4}' \
        | while read -r key; do
            key_date=$(echo "${key}" | grep -oP '\d{8}' | head -1)
            if [ -n "${key_date}" ] && [ "${key_date}" -lt "${CUTOFF_DATE}" ]; then
                log "Удаляю: ${key}"
                aws s3 rm "s3://${S3_BUCKET}/${key}" \
                    --endpoint-url "${S3_ENDPOINT}" \
                    --region "${S3_REGION}" \
                    --quiet
            fi
        done
    log "Ротация завершена"
else
    log "ПРЕДУПРЕЖДЕНИЕ: ротация пропущена (невозможно вычислить дату)"
fi

log "Бэкап успешно завершён"
