#!/usr/bin/env bash
# Daily automated backup for DenialsDoctor and Dharma Solutions CRM databases & uploaded documents.
# Install via cron (e.g. 02:30 UTC daily):
#   30 2 * * * /opt/sales-crm/deploy/backup_profiles.sh >> /var/log/crm_backup.log 2>&1
set -euo pipefail

STAMP="$(date -u +%Y-%m-%d_%H%M%S)"
BACKUP_ROOT="${BACKUP_ROOT:-/opt/crm-backups}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"

mkdir -p "${BACKUP_ROOT}/denialsdoctor" "${BACKUP_ROOT}/dharmasolutions"

echo "[${STAMP}] Backing up DenialsDoctor Postgres DB and documents..."
docker exec crm-pg-denialsdoctor pg_dump -U denialsdoctor -Fc denialsdoctor_crm \
  > "${BACKUP_ROOT}/denialsdoctor/db_${STAMP}.dump"
docker run --rm -v dd_profile_storage:/src:ro -v "${BACKUP_ROOT}/denialsdoctor:/dst" alpine \
  tar -czf "/dst/docs_${STAMP}.tar.gz" -C /src .

echo "[${STAMP}] Backing up Dharma Solutions Postgres DB and documents..."
docker exec crm-pg-dharmasolutions pg_dump -U dharmasolutions -Fc dharmasolutions_crm \
  > "${BACKUP_ROOT}/dharmasolutions/db_${STAMP}.dump"
docker run --rm -v ds_profile_storage:/src:ro -v "${BACKUP_ROOT}/dharmasolutions:/dst" alpine \
  tar -czf "/dst/docs_${STAMP}.tar.gz" -C /src .

echo "[${STAMP}] Pruning backups older than ${RETENTION_DAYS} days..."
find "${BACKUP_ROOT}" -type f -mtime +"${RETENTION_DAYS}" -delete
echo "[${STAMP}] Backup completed cleanly."
