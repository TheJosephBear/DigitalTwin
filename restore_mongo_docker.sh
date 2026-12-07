#!/bin/bash
# Restores a backup made by backup_mongo_docker: the database always, the projects folder with --projects.
# Each collection in the backup replaces the current one (mongorestore --drop). The mongodb container must be running.
#
# Usage: ./restore_mongo_docker.sh <backup folder or mongo.archive.gz> [--env-file FILE] [--projects] [--yes]
#   --env-file FILE  env file the stack was started with (default: .env)
#   --projects       also unpack projects.tar.gz over DigitalTwinWebsite/code/projects (same-named files are replaced,
#                    files that aren't in the backup are kept)
#   --yes            don't ask for confirmation
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Git Bash on Windows would rewrite the container paths (/tmp/...) into Windows paths; host paths for docker cp are
# converted by host_path instead. Both do nothing on Linux.
export MSYS_NO_PATHCONV=1
host_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s\n' "$1"; fi; }

SOURCE=""
ENV_FILE=".env"
WITH_PROJECTS=0
ASSUME_YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --env-file) ENV_FILE="$2"; shift 2 ;;
        --projects) WITH_PROJECTS=1; shift ;;
        --yes) ASSUME_YES=1; shift ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        -*) echo "Unknown option: $1" >&2; exit 1 ;;
        *) SOURCE="$1"; shift ;;
    esac
done

if [ -z "$SOURCE" ]; then
    echo "Usage: $0 <backup folder or mongo.archive.gz> [--env-file FILE] [--projects] [--yes]" >&2
    exit 1
fi
if [ -d "$SOURCE" ]; then
    BACKUP_DIR="$SOURCE"
    ARCHIVE="$SOURCE/mongo.archive.gz"
else
    BACKUP_DIR="$(dirname "$SOURCE")"
    ARCHIVE="$SOURCE"
fi
[ -f "$ARCHIVE" ] || { echo "Error: $ARCHIVE not found." >&2; exit 1; }
PROJECTS_TAR="$BACKUP_DIR/projects.tar.gz"
if [ "$WITH_PROJECTS" -eq 1 ] && [ ! -f "$PROJECTS_TAR" ]; then
    echo "Error: --projects given, but $PROJECTS_TAR not found." >&2
    exit 1
fi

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

TMP_IN_CONTAINER="/tmp/mongo-restore-$$.archive.gz"
cleanup() { "${COMPOSE[@]}" exec -T mongodb rm -f "$TMP_IN_CONTAINER" </dev/null >/dev/null 2>&1 || true; }
trap cleanup EXIT
# docker cp, not compose cp: docker-compose v1 has no cp command
docker cp "$(host_path "$ARCHIVE")" "$("${COMPOSE[@]}" ps -q mongodb):$TMP_IN_CONTAINER" >/dev/null

RESTORE='mongorestore -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --gzip --archive="$1"'

echo "Checking the archive..."
"${COMPOSE[@]}" exec -T mongodb sh -c "$RESTORE --dryRun --quiet" sh "$TMP_IN_CONTAINER" </dev/null

if [ "$ASSUME_YES" -ne 1 ]; then
    echo "This replaces every collection in the backup ($ARCHIVE) with the backup's copy."
    [ "$WITH_PROJECTS" -eq 1 ] && echo "It also unpacks $PROJECTS_TAR over DigitalTwinWebsite/code/projects."
    read -r -p "Type 'yes' to continue: " answer
    [ "$answer" = "yes" ] || { echo "Cancelled."; exit 1; }
fi

echo "Restoring the database..."
"${COMPOSE[@]}" exec -T mongodb sh -c "$RESTORE --drop" sh "$TMP_IN_CONTAINER" </dev/null

if [ "$WITH_PROJECTS" -eq 1 ]; then
    echo "Unpacking the projects folder..."
    # Through stdin: GNU tar would take a "C:/..." file name (Git Bash) for a remote host
    # Flask must own what is unpacked here (APP_UID in the env file); a root shell in its container can hand it over
    CHOWN_HINT="${COMPOSE[*]} exec --user root flask chown -R app:app /app/code/projects"
    if ! tar -xzf - -C DigitalTwinWebsite/code < "$PROJECTS_TAR"; then
        echo "Error: unpacking failed. If it was 'Permission denied', the folder belongs to another user: run" >&2
        echo "  $CHOWN_HINT" >&2
        echo "or unpack as the user Flask runs as (APP_UID in $ENV_FILE)." >&2
        exit 1
    fi
    if [ "$(id -u)" -eq 0 ]; then
        echo "Unpacked as root: run '$CHOWN_HINT' so Flask can write it."
    fi
fi

echo "Restore finished."
