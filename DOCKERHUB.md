# BamDude

![BamDude](https://raw.githubusercontent.com/kainpl/bamdude/main/static/img/brand/readme-banner-1600x400.png)

**Self-hosted print archive, management and automation system for Bambu Lab 3D printers.**

Hard fork of [Bambuddy](https://github.com/maziggy/bambuddy) by maziggy, with Telegram bot, multi-chat auth, and print farm automation.

## Quick Start

### From Docker Hub

```bash
docker run -d \
  --name bamdude \
  --network host \
  -e TZ=Europe/Kyiv \
  -v bamdude_data:/app/data \
  -v bamdude_logs:/app/logs \
  --restart unless-stopped \
  kainpl/bamdude:latest
```

### From GitHub Container Registry

Same image, different registry — `ghcr.io/kainpl/bamdude:latest` is the CI-built mirror:

```bash
docker run -d \
  --name bamdude \
  --network host \
  -e TZ=Europe/Kyiv \
  -v bamdude_data:/app/data \
  -v bamdude_logs:/app/logs \
  --restart unless-stopped \
  ghcr.io/kainpl/bamdude:latest
```

### From source (docker compose)

```bash
git clone https://github.com/kainpl/bamdude.git
cd bamdude
docker compose up -d --build
```

Open **http://localhost:8000** and add your printer.

> **Requirements:** Bambu Lab printer with Developer Mode enabled, on the same local network.
>
> **macOS/Windows:** Docker Desktop doesn't support `--network host`. Use `-p 8000:8000` instead and add printers manually by IP.

## Features

- **Real-Time Monitoring** — Live printer status, camera streaming, HMS error tracking, multi-printer dashboard
- **Telegram Bot** — Full printer control, status, maintenance, queue from Telegram with multi-chat auth and actionable notifications
- **Print Archive** — Automatic 3MF archiving, 3D model viewer, timelapse editor, re-print with AMS mapping
- **Print Scheduling** — Per-printer queues, staggered start for farms, error-pause, clear plate confirmation
- **Smart Automation** — Smart plug control, auto power-on/off, energy monitoring, maintenance reminders
- **Notifications** — an in-app inbox plus Telegram, Discord, Email, Pushover, ntfy, Gotify, Bark, Notify!, CallMeBot, Home Assistant, webhooks and Signal CLI API (self-hosted via signal-cli-rest-api — `docker-compose.signal.yml` runs one next to BamDude) with per-chat settings, quiet hours, actionable buttons
- **File Manager** — Upload sliced files, folder structure, external mounts, print directly, assemble STL / OBJ / STEP models into project 3MF files
- **Integrations** — Spoolman, MQTT, Prometheus, Bambu Cloud, Orca Cloud, MakerWorld, Manyfold, WLED, Obico / OctoEverywhere failure detection, REST API, Home Assistant
- **Virtual Printer** — File Manager, Printer Queue, Auto-Queue or Proxy mode
- **Security** — Sign-in always on, 130+ granular permissions, groups limited to printers and locations, OIDC, LDAP, 2FA, JWT, API keys

## What's different from Bambuddy?

- Full Telegram bot (aiogram 3.x) with inline menus and reply keyboard
- Multi-chat authorization with per-chat roles and permissions
- Actionable notification buttons (clear plate, mark maintenance done)
- Per-chat notification events, quiet hours, daily digest
- Maintenance management from bot (view, mark done, edit hours)
- Ukrainian locale (full UI + bot + templates)
- Backend i18n system for bot translations
- MarkdownV2 Telegram formatting
- Various fixes: ghost prints, MQTT freshness, SD cleanup, server-side pagination

## Configuration

| Variable | Default | Description |
|---|---|---|
| `TZ` | `UTC` | Timezone (e.g. `Europe/Kyiv`) |
| `PORT` | `8000` | Web UI port |
| `DEBUG` | `false` | Development only: logs every SQL statement and re-runs the newest migration on each start. Never on a production database; for verbose logs use `LOG_LEVEL=DEBUG`. |

## Volumes

| Path | Purpose |
|---|---|
| `/app/data` | Database, archived prints, thumbnails |
| `/app/logs` | Application logs |

## Docker Compose

```yaml
services:
  bamdude:
    image: kainpl/bamdude:latest
    container_name: bamdude
    network_mode: host
    cap_add:
      - NET_BIND_SERVICE   # virtual printer ports 322 / 990
    environment:
      - TZ=Europe/Kyiv
      - PUID=1000
      - PGID=1000
    volumes:
      - bamdude_data:/app/data
      - bamdude_logs:/app/logs
    restart: unless-stopped
    stop_grace_period: 60s

volumes:
  bamdude_data:
  bamdude_logs:
```

## Upgrading & migration

Full manual (every source version × every install method, backup/rollback, troubleshooting):
**https://docs.bamdude.top/getting-started/upgrading/**

Short version:

- **From Bambuddy** — no longer supported since 0.6.0. BamDude forked at Bambuddy v0.2.2.2 and the two schemas have diverged too far for a one-time import; start BamDude with an empty data directory and re-add printers and spools.
- **From Bambuddy-HE / BamDude 0.2.x** (tested & supported) — run the one-shot volume migration script, then start:
    ```bash
    # from the folder that holds docker-compose.yml:
    bash install/migrate-volumes.sh   # copies bambuddy_he_* into <folder>_bamdude_*
    docker compose up -d
    ```
- **Between BamDude versions** — routine `docker compose pull && docker compose up -d` (or `docker pull ghcr.io/kainpl/bamdude:latest` + recreate).

## Telegram Bot Setup

1. Create a bot via [@BotFather](https://t.me/BotFather)
2. In Settings > Notifications, add Telegram provider with bot token
3. Enable Registration Mode, send `/start` to the bot
4. Assign a role to your chat in Settings > Telegram Chats
5. Control printers, view maintenance, confirm plate clears from Telegram

## Supported Printers

| Series | Models |
|---|---|
| X1 | X1, X1 Carbon, X1E |
| H2 | H2D, H2D Pro, H2C, H2S |
| H3 | H3C (not yet verified on a printer) |
| P1 | P1P, P1S |
| P2 | P2S |
| P3 | P3C (not yet verified on a printer) |
| X2 | X2D |
| A2 | A2L |
| A1 | A1, A1 Mini |

All printers require **Developer Mode** for LAN access.

## License

AGPL-3.0 License
