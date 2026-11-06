# The production server

`core.talqin.app` runs the core API (`talqin/core`): the Quran's text and sounds, the streaming model's files, and
recitations followed with the small model for the phones that cannot run it. No GPU, no big model, no PyTorch.
Checking mistakes needs the judging server (`talqin/api`, on a GPU), later.

It runs in Docker: the same Python and packages everywhere, restarted by itself if it stops, HTTPS by Caddy
(a Let's Encrypt certificate, renewed by itself), and an update is one command.

## The first time (a fresh Ubuntu or Debian server)

1. DNS: an `A` record `core.talqin.app` pointing to the server's IP address.
2. On the server:

   ```bash
   curl -fsSL https://get.docker.com | sh          # Docker and its compose plugin
   ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw --force enable
   git clone <the talqin-api repo> /opt/talqin-api && cd /opt/talqin-api
   cp deploy/.env.example deploy/.env               # then set TALQIN_CONTACT (shown on /privacy) and WORKERS
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

3. Check: `https://core.talqin.app/health` says `{"ok": true}`, and `https://core.talqin.app/v1/riwayat/warsh`
   answers.

`WORKERS`: server processes, about one per CPU core (leave one for the rest): 5 on a 6-core server. Each one follows
many recitations at once (the small model runs about 25 times faster than real time on one core).

## Updating

```bash
cd /opt/talqin-api && git pull && docker compose -f deploy/docker-compose.yml up -d --build
```

The texts the server sends (`data/<riwayah>/core/`) come from `python -m talqin.core.export`, run on a computer with
the judging model; commit them when they change.

## Looking at it

```bash
docker compose -f deploy/docker-compose.yml logs -f api     # what the API prints
docker compose -f deploy/docker-compose.yml ps              # is it running
docker stats                                               # CPU and memory
```
