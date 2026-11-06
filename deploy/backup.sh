#!/bin/sh
# A copy of the readers' progress (deploy/README.md): compressed into backups/, the last 14 kept, and sent to R2 when
# rclone has an "r2" remote (R2_BUCKET: its bucket, talqin-backups unless set).
set -e
cd "$(dirname "$0")/.."
mkdir -p backups
f="backups/talqin-$(date +%F).sql.gz"
docker compose -f deploy/docker-compose.yml exec -T db pg_dump -U talqin talqin | gzip > "$f.part"
mv "$f.part" "$f"
ls -1t backups/talqin-*.sql.gz | tail -n +15 | xargs -r rm --
if command -v rclone >/dev/null && rclone listremotes | grep -q '^r2:'; then
  rclone copy "$f" "r2:${R2_BUCKET:-talqin-backups}/db/"
fi
echo "$(date -Is) $f"
