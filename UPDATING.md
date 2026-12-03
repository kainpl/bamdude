# Updating BamDude

Short version. The full guide — including migration from Bambuddy, switching install method, and rollback — lives at **<https://docs.bamdude.top/getting-started/upgrading/>** ([українською](https://docs.bamdude.top/uk/getting-started/upgrading/)).

> **Always back up `data/` (or the `bamdude_data` Docker volume) before any upgrade.** The DB schema advances forward only — there is no built-in downgrade path. See the Rollback section of the [upgrade guide](https://docs.bamdude.top/getting-started/upgrading/#7-rollback-if-things-break) for the reverse procedure.

---

## 1. Back up first

### UI (recommended)

Open **Settings → Backup → Local Backup → Download Backup → Download** and keep the zip. It holds the database (as a portable SQLite file, whatever backend you run), the archive, the library, thumbnails, uploads and the key file for encrypted secrets. Restore it from the same page — **Restore Backup → Restore** — on SQLite or PostgreSQL alike.

### Shell (service stopped)

```bash
# Native / self-install — use your install path and --data-dir if you changed them
sudo systemctl stop bamdude
sudo tar czf ~/bamdude-data-$(date +%Y%m%d).tar.gz -C /opt/bamdude data .env
sudo systemctl start bamdude

# Docker — run from the folder that holds docker-compose.yml
docker compose stop
docker run --rm --volumes-from bamdude -v "$(pwd)/backup":/to \
  alpine tar czf /to/bamdude-data-$(date +%Y%m%d).tar.gz -C /app/data .
docker compose start
```

A copy of a running SQLite (WAL) or bundled PostgreSQL is not consistent — stop BamDude first, or use the UI backup.

---

## 2. Pull the new version

### Docker (recommended)

```bash
docker compose pull
docker compose up -d
```

`:latest` is the latest stable release. To pin a release, edit your `docker-compose.yml`:

```yaml
# ghcr.io/kainpl/bamdude:latest         → latest stable release
# ghcr.io/kainpl/bamdude:0.7.4          → pinned release
# ghcr.io/kainpl/bamdude:dev            → latest beta
# kainpl/bamdude:<tag>                  → Docker Hub mirror (same tags)
```

### Native / self-install — scripted

```bash
sudo /opt/bamdude/install/update.sh
```

`update.sh` (run as root) checks the install's owner and Python → `git fetch` → asks before it changes anything → stops the service → backs up the data directory and `.env` → `git reset --hard origin/<branch>` → `pip install -r requirements.lock` → the pinned Node.js for part thumbnails → the STEP component (if enabled) → `npm ci && npm run build` (web interface and AI client packages) → starts the service; migrations run on that start. A failure after the stop puts the code back on the previous commit. Env vars: `INSTALL_DIR`, `SERVICE_NAME`, `BRANCH`, `BACKUP_DIR`, `BACKUP_KEEP_COUNT`, `BACKUP_MODE`, `FORCE` (see [install/README.md](install/README.md)).

> **The backup it takes** is a `.tar.gz` of the whole data directory (database, the bundled PostgreSQL cluster, archive, library, keys) plus `.env`, written to `backups/` with the service stopped; the newest three are kept and the log prints the restore commands. It checks the free space first. A database on a PostgreSQL server of its own is not in the data directory — back it up there.

Or, from the web interface: **Settings → General → Updates → Install Update**, then `sudo systemctl restart bamdude`.

### Native / self-install — manual

```bash
cd /opt/bamdude
sudo systemctl stop bamdude
sudo -H -u bamdude git fetch origin
sudo -H -u bamdude git reset --hard origin/main
sudo -H -u bamdude ./venv/bin/pip install -r requirements.lock
sudo -H -u bamdude ./venv/bin/python -m backend.app.services.render_runtime provision --runtime runtime
# The release commit carries the built web interface; build only your own branch:
sudo -H -u bamdude bash -c 'cd frontend && npm ci && npm run build'
sudo systemctl start bamdude
```

---

## 3. Verify

Check the startup log for migration output:

```bash
# Docker
docker compose logs -f bamdude | head -200

# Native
sudo journalctl -u bamdude -f | head -200
```

You should see `Found N pending migration(s)`, an `Applying migration NNN: …` / `Migration NNN applied successfully` pair for each one (0.7.4 ends at 278), and then `Application startup complete.` `no such column` / `no such table` means a migration did not run — usually a filesystem permissions issue on `data/`; `sudo chown -R bamdude:bamdude /opt/bamdude/data` and restart.

---

## Switching the database backend

`DATABASE_URL` picks the storage and switching it is its own migration:

| `DATABASE_URL` | Backend |
|----------------|---------|
| *empty / unset* | SQLite at `data/bamdude.db` (default) |
| `embedded` | the PostgreSQL 18 bundled with BamDude, under `DATA_DIR/postgres/18` |
| `postgresql+asyncpg://…` | your own PostgreSQL server (the database must already exist) |

**SQLite → PostgreSQL** is a one-shot automatic copy. Back up first, set `DATABASE_URL`, restart. BamDude sees an empty PostgreSQL next to `bamdude.db`, copies every table across, then renames the file to `bamdude.db.migrated`:

```text
Found local SQLite database: /…/bamdude.db - migrating to PostgreSQL...
SQLite → PostgreSQL migration complete (N tables). Original renamed to bamdude.db.migrated
```

Two things to read in that log. PostgreSQL enforces foreign keys SQLite never did, so **unreachable orphan rows are deleted or unlinked and counted** (`Purged N orphaned row(s) in …` / `Nulled N orphaned row(s) in …`) — expected, but check the numbers look sane for your install. And a **failed import aborts the start**: PostgreSQL is left alone and `bamdude.db` is *not* renamed, so unsetting `DATABASE_URL` and restarting puts you back exactly where you were.

**Going back:** unset `DATABASE_URL` and `mv data/bamdude.db.migrated data/bamdude.db`. Anything written after the switch lives only in PostgreSQL — take a backup first if you want to keep it (the UI backup format restores onto either backend).

**Upgrading with the bundled server:** stop BamDude before `pip install -r requirements.lock`, or pip cannot replace the PostgreSQL package while a server from it is running (`update.sh` already stops the service first). Its cluster, password and port files live in `DATA_DIR/postgres/` — back them up with the rest of `data/`, service stopped. BamDude refuses to open a cluster from a different PostgreSQL major rather than touching it; a major bump ships as its own release with an explicit step.

Full guide, including the Windows service layouts and Docker: <https://docs.bamdude.top/features/postgresql/> and the [upgrade guide](https://docs.bamdude.top/getting-started/upgrading/).

---

## Migrating FROM Bambuddy (source project)

No longer supported since 0.6.0. BamDude forked at Bambuddy v0.2.2.2 and the two schemas have diverged too far for a one-time import: start BamDude with an empty data directory and re-add printers and spools. A Bambuddy database left in the data directory is not touched; BamDude only notes it in the log at start-up. See the [upgrade guide](https://docs.bamdude.top/getting-started/upgrading/).

## Switching install method

Native ↔ Docker ↔ GHCR/Docker Hub swaps don't touch data — just point the new instance at the existing `data/` directory or copy the volume contents. The exception is a native install on the bundled PostgreSQL (`DATABASE_URL=embedded`), which Docker cannot run: move it with a **Settings → Backup** zip. Full commands in [Switching install method](https://docs.bamdude.top/getting-started/upgrading/#switching-install-method).
