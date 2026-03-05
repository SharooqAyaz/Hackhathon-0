#!/usr/bin/env bash
# =============================================================================
# backup_odoo.sh — Daily PostgreSQL backup for Odoo
#
# Installed by cloud_setup.sh to /usr/local/bin/backup_odoo.sh
# Crontab: 0 2 * * * /usr/local/bin/backup_odoo.sh >> /var/log/odoo/backup.log 2>&1
#
# Variables are substituted by cloud_setup.sh via sed:
#   __BACKUP_DIR__   → /var/backups/odoo
#   __ODOO_DB__      → odoo_ai
#   __KEEP_DAYS__    → 30
# =============================================================================
set -euo pipefail

BACKUP_DIR="__BACKUP_DIR__"
ODOO_DB="__ODOO_DB__"
KEEP_DAYS="__KEEP_DAYS__"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_FILE="$BACKUP_DIR/${ODOO_DB}_${TIMESTAMP}.sql.gz"

mkdir -p "$BACKUP_DIR"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting backup: $ODOO_DB → $BACKUP_FILE"

# pg_dump | gzip — uses peer authentication (runs as postgres user)
# Switch to postgres user to avoid password prompt
su - postgres -c "pg_dump --no-owner --no-acl $ODOO_DB" | gzip > "$BACKUP_FILE"

SIZE="$(du -sh "$BACKUP_FILE" | cut -f1)"
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Backup complete: $BACKUP_FILE ($SIZE)"

# ── Rotate old backups ────────────────────────────────────────────────────────
DELETED=$(find "$BACKUP_DIR" -name "${ODOO_DB}_*.sql.gz" -mtime +"$KEEP_DAYS" -print -delete | wc -l)
if [[ "$DELETED" -gt 0 ]]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Rotated $DELETED backup(s) older than ${KEEP_DAYS} days"
fi

# ── Integrity check — verify the gzip archive ─────────────────────────────────
if gzip -t "$BACKUP_FILE" 2>/dev/null; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Integrity check: OK"
else
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: Integrity check FAILED for $BACKUP_FILE"
    exit 1
fi

# ── List current backups ──────────────────────────────────────────────────────
COUNT=$(find "$BACKUP_DIR" -name "${ODOO_DB}_*.sql.gz" | wc -l)
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Total backups on disk: $COUNT"
