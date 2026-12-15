# The production server

`core.talqin.app` runs the core API (`talqin/core`): the Quran's text and sounds, the streaming model's files (each
phone follows its reciter itself), and each signed-in reader's progress (statistics, daily wird, memorization plans)
in PostgreSQL (`talqin/core/accounts.py`). No GPU, no big model, no PyTorch.

Checking mistakes is relayed to the judging server (`talqin/api`, on a GPU, at `JUDGE_URL`), through the waiting line
(the `line` service); each account has an hour a day (`CHECK_MINUTES_DAY`). Keep the judging server off the internet (a
private tunnel, like WireGuard): it answers whoever reaches it, unless `JUDGE_ALLOW` names the addresses it may answer.

`core.talqin.app` below is ours: put your own address in `Caddyfile` and `.env`.

It runs in Docker: the same Python and packages everywhere, restarted by itself if it stops, HTTPS by Caddy
(a Let's Encrypt certificate, renewed by itself), and an update is one command.

## The first time (a fresh Ubuntu or Debian server)

1. DNS: an `A` record `core.talqin.app` pointing to the server's IP address.
2. On the server:

   ```bash
   curl -fsSL https://get.docker.com | sh          # Docker and its compose plugin
   ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw --force enable
   git clone <the talqin-api repo> /opt/talqin-api && cd /opt/talqin-api
   cp deploy/.env.example deploy/.env               # then set WORKERS and DB_PASSWORD (openssl rand -hex 24)
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

3. Check: `https://core.talqin.app/health` says `{"ok": true}`, and `https://core.talqin.app/v1/riwayat/warsh`
   answers.

`WORKERS`: server processes, about one per CPU core (leave one for the rest): 5 on a 6-core server.

## Updating

```bash
cd /opt/talqin-api && git pull && docker compose -f deploy/docker-compose.yml up -d --build
```

The texts the server sends (`data/<riwayah>/core/`) come from `python -m talqin.core.export`, run on a computer with
the judging model; commit them when they change.

## The readers' progress

Kept in the `db_data` volume. Each night, a copy (compressed, the last 14 kept here), sent off the server: over SSH
when `BACKUP_SSH`, `BACKUP_SSH_PORT` and `BACKUP_DIR` are set in `deploy/.env` (the last 30 kept there; this server's
SSH key must be allowed there), and to R2 when rclone has an `r2` remote. A failure is told on Discord when
`DISCORD_WEBHOOK_ALERTS` is set:

```bash
crontab -e      # then:  30 3 * * * /opt/talqin-api/deploy/backup.sh >> /var/log/talqin-backup.log 2>&1
```

To put a copy back: `gunzip -c backups/talqin-<day>.sql.gz | docker compose -f deploy/docker-compose.yml exec -T db
psql -U talqin talqin` (into an empty database).

`docker compose -f deploy/docker-compose.yml exec api python -m talqin.core.accounts report` shows how many readers
there are and the last days' recitations. A deletion asked for by email: find the account's uid in the Firebase
console (Authentication, by the email), then `... exec api python -m talqin.core.accounts delete <uid>`, and delete
the account there too.

## Looking at it

```bash
docker compose -f deploy/docker-compose.yml logs -f api     # what the API prints
docker compose -f deploy/docker-compose.yml ps              # is it running
docker stats                                               # CPU and memory
```
