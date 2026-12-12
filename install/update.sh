#!/usr/bin/env bash
set -Eeuo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/bamdude}"
SERVICE_NAME="${SERVICE_NAME:-bamdude}"
BRANCH="${BRANCH:-}"
VENV_PIP="${VENV_PIP:-$INSTALL_DIR/venv/bin/pip}"
VENV_PYTHON="${VENV_PYTHON:-$INSTALL_DIR/venv/bin/python}"

# Lowest Python the application itself can run on. Keep in step with
# `requires-python` in pyproject.toml and the gate in install/install.sh — the
# same floor, enforced from a third place because the updater is the only one
# that runs against an installation that already exists.
REQUIRED_PYTHON_MAJOR=3
REQUIRED_PYTHON_MINOR=12
# Lowest Node.js the frontend is built with: a deliberate pin, the same as
# check_node_version in install/install.sh and `engines` in frontend/package.json
# (test_update_script_node_version.py keeps the three in step).
REQUIRED_NODE_MAJOR=22
REQUIRED_NODE_MINOR=22
FRONTEND_DIR="${FRONTEND_DIR:-$INSTALL_DIR/frontend}"
BACKUP_DIR="${BACKUP_DIR:-$INSTALL_DIR/backups}"
BACKUP_MODE="${BACKUP_MODE:-auto}" # auto|require|skip
# Each backup is a full copy of the data directory, so few are kept.
BACKUP_KEEP_COUNT="${BACKUP_KEEP_COUNT:-3}"
FORCE="${FORCE:-0}"

SERVICE_STOPPED=0
CODE_UPDATED=0
old_commit=""

log() {
  printf '[bamdude-update] %s\n' "$*"
}

warn() {
  printf '[bamdude-update] WARNING: %s\n' "$*" >&2
}

die() {
  printf '[bamdude-update] ERROR: %s\n' "$*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Missing required command: $1"
}

# The install's own files are changed by their owner, never by root: git (the
# rollback included), the venv's pip and npm. Root keeps systemd. A root-run git
# met "dubious ownership" in the service user's tree on every fresh install, and
# root-run writes left files the service could not change later (the in-app
# update runs as the service user). The owner must be the service's user.
# A read that failed is never taken for an empty answer: only a successful
# query of a unit without User= means root.
INSTALL_OWNER=""
resolve_install_owner() {
  local owner service_user
  # -L: a symlinked install belongs to whoever owns the tree, not to whoever made the link.
  if ! owner="$(stat -L -c %U "$INSTALL_DIR" 2>/dev/null)" || [ -z "$owner" ] || [ "$owner" = "UNKNOWN" ]; then
    die "Cannot tell which user owns $INSTALL_DIR. Nothing was changed."
  fi
  if ! service_user="$(systemctl show "$SERVICE_NAME" -p User --value 2>/dev/null)"; then
    die "Cannot read which user $SERVICE_NAME runs as (systemctl show failed). Nothing was changed."
  fi
  [ -n "$service_user" ] || service_user=root # a unit without User= runs as root
  if [ "$owner" != "$service_user" ]; then
    die "$INSTALL_DIR belongs to $owner, but $SERVICE_NAME runs as $service_user. The update changes the install's files as their owner, who must be the service's user. Nothing was changed. Give the install to $service_user (sudo chown -R $service_user: $INSTALL_DIR) or correct the unit's User=, then run the update again."
  fi
  [ "$owner" = root ] || require_cmd sudo
  INSTALL_OWNER="$owner"
}

as_owner() {
  if [ "$INSTALL_OWNER" = root ]; then "$@"; else sudo -H -u "$INSTALL_OWNER" "$@"; fi
}

# Whether the working tree has edits the reset would overwrite. A read that
# failed is no clean tree: the question must not be skipped on it.
local_edits() {
  local out
  out="$(as_owner git status --porcelain)" || die "Could not read the state of $INSTALL_DIR (git status failed as $INSTALL_OWNER). Nothing was changed."
  [ -n "$out" ]
}

# The frontend is built as the owner, through sudo's PATH and the owner's HOME:
# asked before the stop, so an npm only root can find (nvm, asdf) or an owner
# without a usable home stops the update before anything changes, instead of
# failing the build after the stop and rolling back on every update.
FRONTEND_BUILD=0
NODE_NEEDS_INSTALL=0
check_owner_can_build() {
  [ -f "$FRONTEND_DIR/package.json" ] || return 0
  if as_owner npm --version >/dev/null 2>&1; then
    FRONTEND_BUILD=1
    check_owner_node_version || NODE_NEEDS_INSTALL=1
    return 0
  fi
  if command -v npm >/dev/null 2>&1; then
    die "npm runs here, but not as $INSTALL_OWNER (sudo resets PATH to its secure_path, and the build needs a writable HOME), so the frontend could not be built. Nothing was changed. Install Node.js system-wide (from the distribution or NodeSource), then run the update again."
  fi
}

# The Node.js the owner's npm builds with, read as install.sh's
# check_node_version reads its own: only a plain vX.Y.Z at or above the pin
# passes. Fails (with the reason) on an older one, one that does not run and one
# that prints anything else; the caller then installs Node.js 22, as install.sh does.
check_owner_node_version() {
  local version major minor
  if ! version="$(as_owner node --version 2>/dev/null)"; then
    warn "npm runs as $INSTALL_OWNER, but node --version does not (need Node.js ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0+)."
    return 1
  fi
  if [[ ! "$version" =~ ^v([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})$ ]]; then
    warn "Unrecognised Node.js version for $INSTALL_OWNER: '$version' (need ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0+)."
    return 1
  fi
  major=$((10#${BASH_REMATCH[1]}))
  minor=$((10#${BASH_REMATCH[2]}))
  if ((major < REQUIRED_NODE_MAJOR || (major == REQUIRED_NODE_MAJOR && minor < REQUIRED_NODE_MINOR))); then
    warn "Found Node.js $version for $INSTALL_OWNER (need ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0+)."
    return 1
  fi
  log "Node.js $version detected (>= ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0)"
}

# install.sh's own install_nodejs (NodeSource 22 on apt / dnf / yum, the
# distribution's on pacman / zypper). Run in a subshell, like
# refresh_render_runtime: sourcing install.sh brings its globals and `set -e`.
install_nodejs_like_install_sh() {
  # shellcheck source=install.sh
  source "$INSTALL_DIR/install/install.sh"
  detect_os
  install_nodejs
}

# As install.sh's build_frontend: an older Node.js is replaced with Node.js 22
# and read again; only when it still does not pass does the update stop. Run
# after the update was confirmed and before the stop, so a declined update
# installs nothing and a failed install leaves BamDude running untouched.
ensure_owner_node() {
  [ "$NODE_NEEDS_INSTALL" = 1 ] || return 0
  if [ ! -f "$INSTALL_DIR/install/install.sh" ]; then
    die "Node.js ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0+ is needed to build the web interface, and install/install.sh, which installs it, is missing. BamDude was not changed. Install Node.js ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0 or newer manually (https://nodejs.org/), then run the update again."
  fi
  log "Installing Node.js 22, as install.sh does"
  if ! (install_nodejs_like_install_sh); then
    warn "Installing Node.js 22 did not finish."
  fi
  hash -r 2>/dev/null || true
  if ! as_owner npm --version >/dev/null 2>&1 || ! check_owner_node_version; then
    die "Failed to install Node.js ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0+ for $INSTALL_OWNER. BamDude was not changed and keeps running. Install Node.js ${REQUIRED_NODE_MAJOR}.${REQUIRED_NODE_MINOR}.0 or newer manually (https://nodejs.org/), then run the update again."
  fi
  NODE_NEEDS_INSTALL=0
}

# What the owner's git, pip and npm write must already be the owner's: an
# earlier update run as root left root-owned files they cannot replace, which
# would break the update half way, with the service stopped. Data, logs,
# backups and the runtimes are not theirs to write and are left out. Found, the
# update stops before anything changes, with the repair to run — never a
# hidden chown. A scan that did not finish proves nothing, whatever it printed.
check_owner_can_write() {
  local stray scanned=0
  stray="$(find -H "$INSTALL_DIR" -xdev \( -path "$INSTALL_DIR/data" -o -path "$INSTALL_DIR/logs" \
    -o -path "$BACKUP_DIR" -o -path "$INSTALL_DIR/runtime" \) -prune -o ! -user "$INSTALL_OWNER" -print -quit \
    2>/dev/null)" || scanned=$?
  if [ -n "$stray" ]; then
    die "Part of $INSTALL_DIR does not belong to $INSTALL_OWNER (first: ${stray#"$INSTALL_DIR"/}), likely left by an earlier update run as root. Nothing was changed. Give it back with: sudo chown -R $INSTALL_OWNER: $INSTALL_DIR — then run the update again."
  fi
  if [ "$scanned" -ne 0 ]; then
    die "Could not check who owns the files of $INSTALL_DIR (find exited $scanned). Nothing was changed."
  fi
}

# Restore the --loop asyncio pin on a unit file written before it existed
# (upstream 0dfcff59).
#
# install.sh has pinned the loop since 2026-07-08 (Virtual Printer FTP uploads
# truncated on uvloop), but nothing ever rewrote an existing unit file — so an
# install created before that still runs on uvloop however often it is
# updated: uvicorn[standard] puts uvloop in every venv and --loop auto prefers
# it. Only the one flag is ever inserted; everything else in the unit —
# hardening, environment, a hand-edited port — stays byte-identical, and the
# file is copied aside first. Anything but a plain single-line uvicorn unit is
# described, never edited.
repair_loop_flag() {
  local fragment exec_line backup

  # The effective ExecStart, so a drop-in that already pins the loop counts —
  # and a deliberate --loop of any kind is left alone.
  if systemctl show "$SERVICE_NAME" --property=ExecStart --value 2>/dev/null | grep -q -- '--loop'; then
    return 0
  fi

  fragment="$(systemctl show "$SERVICE_NAME" --property=FragmentPath --value 2>/dev/null || true)"
  if [ -z "$fragment" ] || [ ! -f "$fragment" ]; then
    warn "Cannot locate the unit file for $SERVICE_NAME; not repairing the --loop flag."
    return 0
  fi

  # A drop-in, not the fragment, may be what defines ExecStart; editing the
  # fragment would then change nothing while reporting success.
  if [ -n "$(systemctl show "$SERVICE_NAME" --property=DropInPaths --value 2>/dev/null || true)" ]; then
    warn "$SERVICE_NAME has systemd drop-ins; add '--loop asyncio' to its uvicorn command by hand."
    return 0
  fi

  if [ "$(grep -c '^ExecStart=' "$fragment")" -ne 1 ]; then
    warn "$fragment has no single ExecStart line; add '--loop asyncio' to its uvicorn command by hand."
    return 0
  fi
  exec_line="$(grep '^ExecStart=' "$fragment")"
  case "$exec_line" in
    *uvicorn*) ;;
    *)
      warn "$fragment does not start uvicorn directly; add '--loop asyncio' to it by hand."
      return 0
      ;;
  esac
  case "$exec_line" in
    *\\)
      warn "$fragment continues its ExecStart onto another line; add '--loop asyncio' by hand."
      return 0
      ;;
  esac
  if [ ! -w "$fragment" ]; then
    warn "$fragment is not writable; add '--loop asyncio' to its uvicorn command by hand."
    return 0
  fi

  backup="$fragment.bak-$(date +%Y%m%d-%H%M%S)"
  cp -p "$fragment" "$backup" || {
    warn "Could not back up $fragment; leaving it alone."
    return 0
  }

  # Appended, not spliced: uvicorn accepts its options in any order after the
  # app path, and appending cannot disturb a value already on the line.
  if ! sed -i 's|^ExecStart=.*|& --loop asyncio|' "$fragment"; then
    warn "Failed to edit $fragment; restoring from $backup."
    cp -p "$backup" "$fragment" || true
    return 0
  fi

  log "Added the missing '--loop asyncio' flag to $fragment (backup at $backup)."
  log "Without it BamDude runs on uvloop, which can truncate Virtual Printer FTP uploads."
  systemctl daemon-reload || warn "systemctl daemon-reload failed; the new flag applies after the next reload."
}

check_python_version() {
  # Must run before create_backup, the service stop and `git reset --hard`.
  # The failure this prevents is not one the rollback path can undo: code that
  # cannot be imported leaves the service down, and by the time that is
  # discovered the old tree has already been replaced. 0.5.0 raised the floor
  # to 3.12 (the app imports enum.StrEnum, which is 3.11+), and a venv built on
  # an older interpreter does not move just because the system gained a newer
  # one — so the venv's own python is what gets checked.
  local py
  if [ -x "$VENV_PYTHON" ]; then
    py="$VENV_PYTHON"
  elif command -v python3 >/dev/null 2>&1; then
    py="$(command -v python3)"
    warn "No venv interpreter at $VENV_PYTHON — checking $py instead."
  else
    warn "No Python interpreter found to verify against; continuing."
    return 0
  fi

  local version major minor
  version="$("$py" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
  if [ -z "$version" ]; then
    warn "Could not determine the Python version of $py; continuing."
    return 0
  fi
  major="${version%%.*}"
  minor="${version#*.}"

  if [ "$major" -lt "$REQUIRED_PYTHON_MAJOR" ] ||
    { [ "$major" -eq "$REQUIRED_PYTHON_MAJOR" ] && [ "$minor" -lt "$REQUIRED_PYTHON_MINOR" ]; }; then
    cat >&2 <<EOF
[bamdude-update] ERROR: this installation runs Python $version, but BamDude
now requires ${REQUIRED_PYTHON_MAJOR}.${REQUIRED_PYTHON_MINOR} or newer.

Nothing has been changed. Your installation is untouched and still running.

Distributions older than Ubuntu 24.04 ship Python 3.10 or 3.11. Three ways
forward, easiest last:

  1. Upgrade the distribution, then rebuild the virtualenv on the new
     interpreter (the venv keeps the version it was created with):

       sudo systemctl stop ${SERVICE_NAME}
       sudo rm -rf ${INSTALL_DIR}/venv
       sudo -u ${INSTALL_OWNER:-bamdude} python3 -m venv ${INSTALL_DIR}/venv
       sudo -u ${INSTALL_OWNER:-bamdude} ${INSTALL_DIR}/venv/bin/pip install -r ${INSTALL_DIR}/requirements.txt
       sudo systemctl start ${SERVICE_NAME}

  2. Install a newer Python alongside the system one and rebuild the venv with
     it, pointing python3 at the new binary in step 1.

  3. Switch to the Docker image, which carries its own interpreter and is not
     affected by what the host has installed.
EOF
    exit 1
  fi

  log "Python $version detected (>= ${REQUIRED_PYTHON_MAJOR}.${REQUIRED_PYTHON_MINOR})"
}

cleanup_old_backups() {
  local -a backup_files
  local max_count="$1"

  [ "$max_count" -gt 0 ] || return 0

  mapfile -t backup_files < <(ls -1t "$BACKUP_DIR"/bamdude-data-*.tar.gz 2>/dev/null || true)
  if [ "${#backup_files[@]}" -le "$max_count" ]; then
    return 0
  fi

  for old_file in "${backup_files[@]:$max_count}"; do
    rm -f "$old_file"
  done

  log "Pruned old backups, kept newest $max_count file(s)"
}

on_error() {
  local exit_code="$1"

  if [ "$SERVICE_STOPPED" -eq 1 ]; then
    if [ "$CODE_UPDATED" -eq 1 ] && [ -n "$old_commit" ]; then
      warn "Update failed after code change, attempting rollback to $old_commit"
      as_owner git reset --hard "$old_commit" || warn "Rollback reset failed"
    fi

    warn "Update failed, attempting to restart service: $SERVICE_NAME"
    systemctl start "$SERVICE_NAME" || true
  fi

  exit "$exit_code"
}
trap 'on_error $?' ERR
trap cleanup_rollback_pin EXIT

# The part-render runtime (pinned Node.js, spec §6): an install made before it
# shipped gets it here, and a new pin in the manifest reaches every updated
# install -- the pin is how runtime security fixes travel. install.sh's own
# function does the work. Run in a subshell: sourcing install.sh brings its
# globals and `set -e`, which must not leak into this script.
refresh_render_runtime() {
  # shellcheck source=install.sh
  source "$INSTALL_DIR/install/install.sh"
  detect_os
  INSTALL_PATH="$INSTALL_DIR"
  SERVICE_USER="$(stat -c %U "$INSTALL_DIR")"
  provision_render_runtime
}

# The unit's cgroup, recorded BEFORE the stop whatever its state (spec stage C
# R4a, consilium C2-R1): a unit that is already failed or inactive may still
# have live descendants, so its group is checked like any other.
SERVICE_CGROUP=""
record_service_cgroup() {
  SERVICE_CGROUP="$(systemctl show "$SERVICE_NAME" -p ControlGroup --value 2>/dev/null || true)"
}

# 0 only on a PROOF that nothing of the service runs: a successful query of a
# loaded unit that is inactive or failed, a cgroup v2 hierarchy, and the
# recorded group either gone from that readable hierarchy or `populated 0`
# (the flag covers every descendant group). Unknown, unreadable, cgroup v1 or
# hybrid, or no group recorded: no proof. The unit's state alone never is one.
service_proven_stopped() {
  local load active events root="${CGROUP_ROOT:-/sys/fs/cgroup}"
  load="$(systemctl show "$SERVICE_NAME" -p LoadState --value 2>/dev/null)" || return 1
  active="$(systemctl show "$SERVICE_NAME" -p ActiveState --value 2>/dev/null)" || return 1
  [ "$load" = "loaded" ] || return 1
  [ "$active" = "inactive" ] || [ "$active" = "failed" ] || return 1
  [ "$(stat -fc %T "$root" 2>/dev/null || true)" = "cgroup2fs" ] || return 1
  [ -n "$SERVICE_CGROUP" ] || return 1
  if [ ! -e "$root$SERVICE_CGROUP" ]; then
    [ -r "$root/cgroup.controllers" ] || return 1  # the hierarchy itself is there and readable
    return 0
  fi
  events="$(cat "$root$SERVICE_CGROUP/cgroup.events" 2>/dev/null)" || return 1
  printf '%s\n' "$events" | grep -qx 'populated 0'
}

# The STEP preview component (spec stage C R4): only an install whose
# administrator enabled it gets the new pin. A subshell, like the render
# runtime: install.sh's globals stay out of here.
refresh_step_preview() {
  # shellcheck source=install.sh
  source "$INSTALL_DIR/install/install.sh"
  detect_os
  INSTALL_PATH="$INSTALL_DIR"
  SERVICE_USER="$(stat -L -c %U "$INSTALL_DIR")"
  refresh_enabled_step_preview
}

# The pin of the code this update replaces: a start that fails after the prune
# rolls the code back to it, and its STEP bundle must still be there then (Codex
# F1-R1). Kept as the old code's own manifest, readable by the owner the helper
# runs as; none when the old code had no STEP component. Read AS THE OWNER: the
# tree is theirs, and root must never follow a link they placed there (security
# review). The copy is theirs alone (mktemp's 0600) and goes on every way out.
STEP_PREVIEW_ROLLBACK_MANIFEST=""
remember_rollback_pin() {
  local manifest="$INSTALL_DIR/backend/app/data/step_runtime_manifest.json"
  [ -f "$manifest" ] || return 0
  STEP_PREVIEW_ROLLBACK_MANIFEST="$(mktemp)"
  if ! as_owner cat -- "$manifest" > "$STEP_PREVIEW_ROLLBACK_MANIFEST"; then
    die "Cannot read the STEP preview pin of the installed code as $INSTALL_OWNER. Nothing was changed."
  fi
  chown "$INSTALL_OWNER" "$STEP_PREVIEW_ROLLBACK_MANIFEST"
}
cleanup_rollback_pin() {
  [ -z "${STEP_PREVIEW_ROLLBACK_MANIFEST:-}" ] || rm -f "$STEP_PREVIEW_ROLLBACK_MANIFEST"
}

# The earlier pin's bundle, last before the start (R4a, shell review S2): only
# on the stop proven right after `systemctl stop` AND again now — and never the
# rollback target's (remember_rollback_pin).
STEP_STOP_PROVEN=0
prune_step_preview() {
  # shellcheck source=install.sh
  source "$INSTALL_DIR/install/install.sh"
  detect_os
  INSTALL_PATH="$INSTALL_DIR"
  SERVICE_USER="$(stat -L -c %U "$INSTALL_DIR")"
  step_preview_may_prune() { [ "$STEP_STOP_PROVEN" = 1 ] && service_proven_stopped; }
  prune_old_step_preview
}

# The pre-update backup is a file copy of the whole data directory (database --
# SQLite or the bundled PostgreSQL cluster -- archive, library, keys) plus .env,
# taken with the service stopped so the copy is consistent. It is decided
# before the stop (where the data is, whether it fits) and written after it.
# The regenerable worker cache (.cache) is left out. A database on a server of
# its own is not in the data directory: auto says so, require refuses.
BACKUP_PLANNED=0
BACKUP_DATA_DIR=""

# A value from the unit's Environment= (where install.sh writes DATA_DIR), else
# from the install's .env.
service_env_value() {
  local key="$1" env_line value="" item
  env_line="$(systemctl show "$SERVICE_NAME" -p Environment --value 2>/dev/null || true)"
  for item in $env_line; do
    case "$item" in
      "$key="*) value="${item#"$key="}" ;;
    esac
  done
  if [ -z "$value" ] && [ -f "$INSTALL_DIR/.env" ]; then
    value="$(grep -E "^${key}=" "$INSTALL_DIR/.env" 2>/dev/null | tail -1 || true)"
    value="${value#"$key="}"
    value="${value%\"}"; value="${value#\"}"
  fi
  printf '%s' "$value"
}

backup_refused() {
  if [ "$BACKUP_MODE" = "require" ]; then
    die "$1 Nothing was changed (BACKUP_MODE=require)."
  fi
  warn "$1 Continuing without a backup because BACKUP_MODE=auto."
}

plan_backup() {
  local database_url need_kb free_kb

  if [ "$BACKUP_MODE" = "skip" ]; then
    log "Skipping backup (BACKUP_MODE=skip)"
    return 0
  fi

  BACKUP_DATA_DIR="$(service_env_value DATA_DIR)"
  [ -n "$BACKUP_DATA_DIR" ] || BACKUP_DATA_DIR="$INSTALL_DIR/data"
  if [ ! -d "$BACKUP_DATA_DIR" ]; then
    backup_refused "Data directory not found: $BACKUP_DATA_DIR."
    return 0
  fi

  database_url="$(service_env_value DATABASE_URL)"
  case "$database_url" in
    ""|embedded|embedded://*) ;;
    *)
      if [ "$BACKUP_MODE" = "require" ]; then
        die "The database is on a PostgreSQL server of its own, outside the data directory. Back it up there (pg_dump), then run again with BACKUP_MODE=auto. Nothing was changed."
      fi
      warn "The database is on a PostgreSQL server of its own: the backup holds the data directory, not the database. Back the database up on its server."
      ;;
  esac

  mkdir -p "$BACKUP_DIR"
  chmod 700 "$BACKUP_DIR"
  need_kb="$(du -sk --exclude=.cache "$BACKUP_DATA_DIR" 2>/dev/null | awk '{print $1}')"
  free_kb="$(df -Pk "$BACKUP_DIR" 2>/dev/null | awk 'NR==2 {print $4}')"
  if [ -z "$need_kb" ] || [ -z "$free_kb" ]; then
    backup_refused "Cannot measure the data directory or the free space in $BACKUP_DIR."
    return 0
  fi
  if [ "$need_kb" -ge "$free_kb" ]; then
    backup_refused "Not enough space in $BACKUP_DIR for a copy of $BACKUP_DATA_DIR ($((need_kb / 1024)) MiB, $((free_kb / 1024)) MiB free); set BACKUP_DIR to a bigger disk."
    return 0
  fi

  BACKUP_PLANNED=1
}

# Called with the service stopped. A failure in require mode starts the
# service again before it stops: no code has changed yet.
create_backup() {
  local ts backup_file partial
  local -a env_member=() exclude=()

  [ "$BACKUP_PLANNED" = 1 ] || return 0

  ts="$(date +%Y%m%d-%H%M%S)"
  backup_file="$BACKUP_DIR/bamdude-data-$ts.tar.gz"
  partial="$backup_file.partial"
  [ -f "$INSTALL_DIR/.env" ] && env_member=(-C "$INSTALL_DIR" .env)
  case "$BACKUP_DIR/" in
    "$BACKUP_DATA_DIR"/*) exclude=(--exclude="./${BACKUP_DIR#"$BACKUP_DATA_DIR"/}") ;;
  esac

  log "Backing up $BACKUP_DATA_DIR to $backup_file"
  if (umask 077 && tar -czf "$partial" "${env_member[@]}" -C "$BACKUP_DATA_DIR" \
    --exclude=./.cache "${exclude[@]}" --transform='s,^\.$,data,;s,^\./,data/,' .); then
    mv "$partial" "$backup_file"
    log "Backup created. To restore it: stop the service, empty $BACKUP_DATA_DIR, then"
    log "  sudo tar -xzf $backup_file -C $BACKUP_DATA_DIR --strip-components=1 data"
    log "  sudo tar -xzf $backup_file -C $INSTALL_DIR .env"
    cleanup_old_backups "$BACKUP_KEEP_COUNT"
    return 0
  fi

  rm -f "$partial"
  if [ "$BACKUP_MODE" = "require" ]; then
    warn "Backup failed; starting $SERVICE_NAME again."
    systemctl start "$SERVICE_NAME" || true
    SERVICE_STOPPED=0
    die "Backup of $BACKUP_DATA_DIR failed (BACKUP_MODE=require). Nothing was changed."
  fi
  warn "Backup of $BACKUP_DATA_DIR failed. Continuing because BACKUP_MODE=auto."
}

[ "${EUID:-$(id -u)}" -eq 0 ] || die "Run as root (or with sudo)."

case "$BACKUP_MODE" in
  auto|require|skip) ;;
  *) die "Invalid BACKUP_MODE '$BACKUP_MODE' (expected: auto, require, skip)." ;;
esac

require_cmd git
require_cmd systemctl
require_cmd curl
require_cmd tar

[ -d "$INSTALL_DIR" ] || die "Install directory not found: $INSTALL_DIR"
cd "$INSTALL_DIR"
if [ ! -d .git ]; then
  cat >&2 <<EOF
ERROR: No git repository found in: $INSTALL_DIR

update.sh fetches new versions and resets to origin/<branch>, so it needs
BamDude to be a working git clone. Most commonly this path is hit when BamDude was installed
from a downloaded ZIP instead of via install.sh, so the .git directory is
missing.

Recovery steps:

  1. Stop BamDude and move the old tree aside (it keeps data/ and .env;
     a data directory set with --data-dir stays where it is):

       sudo systemctl stop ${SERVICE_NAME}
       sudo mv $INSTALL_DIR $INSTALL_DIR.old

  2. Re-install from the official installer, which does a real \`git clone\`
     into the same, now empty, path:

       curl -fsSL https://raw.githubusercontent.com/kainpl/bamdude/main/install/install.sh -o install.sh
       sudo bash install.sh --path $INSTALL_DIR

  3. Put your data and settings back:

       sudo systemctl stop ${SERVICE_NAME}
       sudo cp -a $INSTALL_DIR.old/data/. $INSTALL_DIR/data/
       sudo cp $INSTALL_DIR.old/.env $INSTALL_DIR/.env
       sudo chown -R ${INSTALL_OWNER:-bamdude}: $INSTALL_DIR/data $INSTALL_DIR/.env
       sudo systemctl start ${SERVICE_NAME}
EOF
  exit 1
fi

load_state="$(systemctl show "$SERVICE_NAME" --property=LoadState --value 2>/dev/null || true)"
if [ -z "$load_state" ] || [ "$load_state" = "not-found" ]; then
  die "Service not found: ${SERVICE_NAME}.service"
fi

# Before any git: who changes the files, and whether they can.
resolve_install_owner
check_owner_can_write
check_owner_can_build
remember_rollback_pin

if [ -z "$BRANCH" ]; then
  BRANCH="$(as_owner git rev-parse --abbrev-ref HEAD)"
  [ "$BRANCH" = "HEAD" ] && BRANCH="main"
fi

check_python_version

old_commit="$(as_owner git rev-parse --short HEAD || true)"

log "Fetching latest code from origin/$BRANCH"
as_owner git fetch --prune origin

remote_commit="$(as_owner git rev-parse --short "origin/$BRANCH" || true)"
log "Current commit: ${old_commit:-unknown}"
log "Remote commit: ${remote_commit:-unknown}"

if as_owner git diff --quiet HEAD "origin/$BRANCH"; then
  log "You are already running the latest version of BamDude."
  read -r -p "Do you want to run the update process anyway? [y/N]: " run_anyway
  case "${run_anyway:-}" in
    y|Y|yes|YES) ;;
    *) exit 0 ;;
  esac
else
  read -r -p "An update for BamDude is available. Install now? [y/N]: " install_now
  case "${install_now:-}" in
    y|Y|yes|YES) ;;
    *) exit 0 ;;
  esac
fi

if local_edits; then
  if [ "$FORCE" != "1" ]; then
    read -r -p "Local edits were detected in your installation. Updating now will overwrite those edits. Continue? [y/N]: " answer
    case "${answer:-}" in
      y|Y|yes|YES) ;;
      *) die "Update cancelled by user." ;;
    esac
  else
    warn "Proceeding without prompt because FORCE=1."
  fi
fi

ensure_owner_node

plan_backup

record_service_cgroup  # before the stop: what the prune of an old STEP component must prove empty
log "Stopping service: $SERVICE_NAME"
systemctl stop "$SERVICE_NAME"
SERVICE_STOPPED=1
if service_proven_stopped; then
  STEP_STOP_PROVEN=1  # the first of the two proofs an old STEP bundle needs before it goes
fi

create_backup

log "Updating code to origin/$BRANCH"
as_owner git reset --hard "origin/$BRANCH"
CODE_UPDATED=1

# requirements.lock holds the exact versions that were tested; requirements.txt, their bounds, is there for a
# checkout from before the lock.
if [ -x "$VENV_PIP" ] && [ -f requirements.lock ]; then
  log "Updating Python dependencies (requirements.lock)"
  as_owner "$VENV_PIP" install -r requirements.lock
elif [ -x "$VENV_PIP" ] && [ -f requirements.txt ]; then
  log "Updating Python dependencies (requirements.txt)"
  as_owner "$VENV_PIP" install -r requirements.txt
else
  warn "Skipping Python dependency update (venv pip or requirements file missing)."
fi

# Never fails the update: a missing runtime is a missing feature, reported on
# the System page, not a reason to roll the code back.
if [ -f "$INSTALL_DIR/install/install.sh" ] && [ -x "$VENV_PYTHON" ]; then
  log "Updating the part-render runtime"
  if ! (refresh_render_runtime); then
    warn "Render runtime update failed; part thumbnails will report it on the System page."
  fi
else
  warn "Skipping the render runtime (install/install.sh or the venv python missing)."
fi

# Never fails the update either: only an install whose administrator enabled
# the STEP preview component gets it, and its old bundle goes only on a proven stop.
if [ -f "$INSTALL_DIR/install/install.sh" ] && [ -x "$VENV_PYTHON" ]; then
  log "Updating the STEP preview component (if enabled)"
  if ! (refresh_step_preview); then
    warn "STEP preview update failed; run install/step-preview.sh status to see why."
  fi
fi

if [ -f "$FRONTEND_DIR/package.json" ]; then
  if [ "$FRONTEND_BUILD" = 1 ]; then
    log "Building frontend"
    (
      cd "$FRONTEND_DIR"
      as_owner npm ci
      as_owner npm run build
      if [ -f "$INSTALL_DIR/integrations/mcp-adapter/package.json" ]; then
        if (
          cd "$INSTALL_DIR/integrations/mcp-adapter" &&
          as_owner npm ci --ignore-scripts && as_owner npm run build
        ); then
          log "AI client packages built"
        else
          warn "AI client package build failed; unavailable packages will be disabled in Settings. Update will continue."
        fi
      fi
    )
  else
    warn "Skipping frontend build (npm not installed)."
  fi
else
  warn "Skipping frontend build (frontend/package.json not found)."
fi

# While the service is stopped, so the flag takes effect on this restart.
repair_loop_flag

# Last before the start: nothing that can still roll the code back comes after it.
if [ -f "$INSTALL_DIR/install/install.sh" ] && [ -x "$VENV_PYTHON" ]; then
  if ! (prune_step_preview); then
    warn "Old STEP preview components could not be checked; run install/step-preview.sh status to see why."
  fi
fi

log "Starting service: $SERVICE_NAME"
systemctl start "$SERVICE_NAME"
SERVICE_STOPPED=0
systemctl --no-pager --lines=8 status "$SERVICE_NAME"

new_commit="$(as_owner git rev-parse --short HEAD || true)"
log "Update complete: ${old_commit:-unknown} -> ${new_commit:-unknown}"
