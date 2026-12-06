#!/bin/bash
# Backs up the app's MongoDB database (mongodump, gzip archive) and the projects folder into backups/<date_time>/.
# The mongodb container must be running. The login comes from the container's own environment.
#
# Usage: ./backup_mongo_docker.sh [--env-file FILE] [--out DIR] [--no-projects]
#   --env-file FILE  env file the stack was started with (default: .env)
#   --out DIR        folder for the backups (default: backups)
#   --no-projects    only the database, not DigitalTwinWebsite/code/projects
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Git Bash on Windows would rewrite the container paths (/tmp/...) into Windows paths; host paths for docker cp are
# converted by host_path instead. Both do nothing on Linux.
export MSYS_NO_PATHCONV=1
host_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s\n' "$1"; fi; }

ENV_FILE=".env"
OUT_ROOT="backups"
WITH_PROJECTS=1
while [ $# -gt 0 ]; do
    case "$1" in
        --env-file) ENV_FILE="$2"; shift 2 ;;
        --out) OUT_ROOT="$2"; shift 2 ;;
        --no-projects) WITH_PROJECTS=0; shift ;;
        -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if docker compose version >/dev/null 2>&1; then
    COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE=(docker-compose)
else
    echo "Error: Neither 'docker compose' nor 'docker-compose' was found." >&2
    exit 1
fi
[ -f "$ENV_FILE" ] && COMPOSE+=(--env-file "$ENV_FILE")

if ! "${COMPOSE[@]}" ps --services --filter "status=running" 2>/dev/null | grep -qx "mongodb"; then
    echo "Error: the 'mongodb' container is not running. Start the stack first." >&2
    exit 1
fi
# docker cp, not compose cp: docker-compose v1 has no cp command
CONTAINER_ID="$("${COMPOSE[@]}" ps -q mongodb)"

DEST="$OUT_ROOT/$(date +%F_%H%M%S)"
mkdir -p "$DEST"
TMP_IN_CONTAINER="/tmp/mongo-backup-$$.archive.gz"
# Removes the dump in the container, and the backup folder if a failure left it empty
cleanup() {
    "${COMPOSE[@]}" exec -T mongodb rm -f "$TMP_IN_CONTAINER" </dev/null >/dev/null 2>&1 || true
    rmdir "$DEST" 2>/dev/null || true
}
trap cleanup EXIT

echo "Dumping the database..."
"${COMPOSE[@]}" exec -T mongodb sh -c 'mongodump --quiet -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" \
    --authenticationDatabase admin --db "$MONGO_INITDB_DATABASE" --gzip --archive="$1"' sh "$TMP_IN_CONTAINER" </dev/null
docker cp "$CONTAINER_ID:$TMP_IN_CONTAINER" "$(host_path "$DEST/mongo.archive.gz")" >/dev/null

if [ "$WITH_PROJECTS" -eq 1 ]; then
    echo "Packing DigitalTwinWebsite/code/projects..."
    # Through stdout: GNU tar would take a "C:/..." file name (Git Bash) for a remote host
    tar -czf - -C DigitalTwinWebsite/code projects > "$DEST/projects.tar.gz"
fi

echo "Backup written to $DEST:"
ls -lh "$DEST"
