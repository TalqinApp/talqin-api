#!/bin/sh
# A message to the team's Discord alerts channel (DISCORD_WEBHOOK_ALERTS in deploy/.env); nothing when it is not set.
# Used by backup.sh and watch.sh:  deploy/alert.sh "text"
cd "$(dirname "$0")/.."
[ -f deploy/.env ] && { set -a; . deploy/.env; set +a; }
[ -n "${DISCORD_WEBHOOK_ALERTS:-}" ] || exit 0
body=$(python3 -c 'import json, sys; print(json.dumps({"content": sys.argv[1][:1900]}))' "${ALERT_PREFIX:-}$1")
curl -fsS --max-time 20 -H "Content-Type: application/json" -d "$body" "$DISCORD_WEBHOOK_ALERTS" >/dev/null
