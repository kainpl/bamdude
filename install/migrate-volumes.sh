#!/bin/bash
# BamDude — Docker volume migration from Bambuddy HE
# Run this ONCE before upgrading from Bambuddy HE to BamDude, from the folder
# that holds BamDude's docker-compose.yml.
#
# Docker Compose names a project's volumes "<project>_<volume>", the project
# being the folder name (or COMPOSE_PROJECT_NAME). The new volumes are created
# under those names, so `docker compose up -d` in this folder mounts them.
#
# Overrides:
#   COMPOSE_PROJECT_NAME   the Compose project (default: this folder's name)
#   OLD_DATA / OLD_LOGS    the Bambuddy HE volumes (default: bambuddy_he_data /
#                          bambuddy_he_logs, else the same names under this project)
#   NEW_DATA / NEW_LOGS    the target volumes; for a plain `docker run
#                          -v bamdude_data:/app/data` install set them to
#                          bamdude_data / bamdude_logs

set -e

# Compose normalises a project name to lower case letters, digits, '_' and '-'.
PROJECT="$(printf '%s' "${COMPOSE_PROJECT_NAME:-$(basename "$PWD")}" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')"
[ -n "$PROJECT" ] || { echo "Cannot tell the Compose project name; set COMPOSE_PROJECT_NAME." >&2; exit 1; }

if [ -z "${NEW_DATA:-}" ] && [ ! -f docker-compose.yml ] && [ ! -f compose.yaml ] && [ ! -f compose.yml ]; then
  echo "Run this from the folder that holds BamDude's docker-compose.yml," >&2
  echo "or set NEW_DATA / NEW_LOGS for a plain 'docker run' install." >&2
  exit 1
fi

volume_exists() { docker volume inspect "$1" &>/dev/null; }

if [ -z "${OLD_DATA:-}" ]; then
  if volume_exists bambuddy_he_data; then
    OLD_DATA=bambuddy_he_data
    OLD_LOGS="${OLD_LOGS:-bambuddy_he_logs}"
  else
    OLD_DATA="${PROJECT}_bambuddy_he_data"
    OLD_LOGS="${OLD_LOGS:-${PROJECT}_bambuddy_he_logs}"
  fi
fi
OLD_LOGS="${OLD_LOGS:-bambuddy_he_logs}"
NEW_DATA="${NEW_DATA:-${PROJECT}_bamdude_data}"
NEW_LOGS="${NEW_LOGS:-${PROJECT}_bamdude_logs}"

# Check old volumes exist
if ! volume_exists "$OLD_DATA"; then
  echo "No old Bambuddy HE volume found ($OLD_DATA) — nothing to migrate."
  echo "If your old volume has another name (see: docker volume ls), set OLD_DATA / OLD_LOGS."
  echo "If this is a fresh install, just run: docker compose up -d"
  exit 0
fi

# Check new volumes don't already exist
if volume_exists "$NEW_DATA"; then
  echo "The target volume $NEW_DATA already exists — migration may have been done already."
  echo "Remove it first if you want to re-migrate: docker volume rm $NEW_DATA $NEW_LOGS"
  exit 1
fi

echo "Migrating Docker volumes from Bambuddy HE to BamDude..."
echo "  $OLD_DATA -> $NEW_DATA"
echo "  $OLD_LOGS -> $NEW_LOGS"
echo ""

# Labelled as Compose's own, so `docker compose up` adopts them without the
# "volume already exists but was not created by Docker Compose" warning.
create_volume() {
  local name="$1" key="$2"
  if [ "$name" = "${PROJECT}_${key}" ]; then
    docker volume create \
      --label "com.docker.compose.project=$PROJECT" \
      --label "com.docker.compose.volume=$key" \
      "$name" >/dev/null
  else
    docker volume create "$name" >/dev/null
  fi
}

create_volume "$NEW_DATA" bamdude_data
create_volume "$NEW_LOGS" bamdude_logs

echo "Copying data (this may take a moment)..."
docker run --rm -v "$OLD_DATA":/from:ro -v "$NEW_DATA":/to alpine sh -c "cp -a /from/. /to/"
if volume_exists "$OLD_LOGS"; then
  docker run --rm -v "$OLD_LOGS":/from:ro -v "$NEW_LOGS":/to alpine sh -c "cp -a /from/. /to/"
fi

echo ""
echo "Migration complete! Start BamDude from this folder: docker compose up -d"
echo "Old volumes kept as backup. Remove when ready:"
echo "  docker volume rm $OLD_DATA $OLD_LOGS"
