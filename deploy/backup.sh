#!/bin/sh
# A copy of the readers' progress (deploy/README.md): compressed into backups/ (the last 14 kept), then sent off this
# server, so a dead disk loses nothing: over SSH when BACKUP_SSH and BACKUP_DIR are set in deploy/.env (the last 30
# kept there), and to R2 when rclone has an "r2" remote (R2_BUCKET: its bucket, talqin-backups unless set).
# A failure is told on Discord (deploy/alert.sh).
set -eu
cd "$(dirname "$0")/.."
[ -f deploy/.env ] && { set -a; . deploy/.env; set +a; }
fail() {
  echo "$(date -Is) FAILED: $1"
  deploy/alert.sh "❌ نسخة core الاحتياطية: $1" || true
  exit 1
}

mkdir -p backups
f="backups/talqin-$(date +%F).sql.gz"
docker compose -f deploy/docker-compose.yml exec -T db pg_dump -U talqin talqin | gzip > "$f.part"
# a whole dump ends with this line (pg_dump stopped halfway, or not reached at all, has none)
gzip -dc "$f.part" | tail -c 300 | grep -q 'PostgreSQL database dump complete' || fail "pg_dump did not finish"
mv "$f.part" "$f"
ls -1t backups/talqin-*.sql.gz | tail -n +15 | xargs -r rm --

if [ -n "${BACKUP_SSH:-}" ] && [ -n "${BACKUP_DIR:-}" ]; then
  port="${BACKUP_SSH_PORT:-22}"
  name=$(basename "$f")
  ssh -p "$port" -o BatchMode=yes -o ConnectTimeout=20 "$BACKUP_SSH" "mkdir -p '$BACKUP_DIR'" \
    && scp -q -P "$port" -o BatchMode=yes -o ConnectTimeout=20 "$f" "$BACKUP_SSH:$BACKUP_DIR/$name.part" \
    && ssh -p "$port" -o BatchMode=yes -o ConnectTimeout=20 "$BACKUP_SSH" \
         "cd '$BACKUP_DIR' && mv -f '$name.part' '$name' && ls -1t talqin-*.sql.gz | tail -n +31 | xargs -r rm --" \
    || fail "the copy over SSH to $BACKUP_DIR did not work (the copy here is kept: $f)"
fi
if command -v rclone >/dev/null && rclone listremotes | grep -q '^r2:'; then
  rclone copy "$f" "r2:${R2_BUCKET:-talqin-backups}/db/" || fail "the copy to R2 did not work"
fi
echo "$(date -Is) $f"
