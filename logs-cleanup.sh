#!/bin/sh
# The "logs" service of docker-compose.yml runs this as root. It hands the log folders in ./logs to the users that
# write them, then deletes log files older than LOG_RETENTION_DAYS days, once an hour (README, "Logs").
set -eu

DAYS="${LOG_RETENTION_DAYS:-30}"
case "$DAYS" in
    ''|*[!0-9]*|0) echo "LOG_RETENTION_DAYS must be a whole number of days, at least 1 (is '$DAYS')" >&2; exit 1 ;;
esac

mkdir -p /logs/flask /logs/nginx
# Flask runs as APP_UID:APP_GID, nginx's workers as the image's nginx user (101:101)
chown "${APP_UID:-1000}:${APP_GID:-1000}" /logs/flask
chown 101:101 /logs/nginx
# Lets the other services start (healthcheck in docker-compose.yml)
touch /tmp/ready
echo "Log folders ready; deleting log files older than $DAYS days every hour"

trap 'exit 0' TERM INT
while true; do
    # -mtime +N: last written more than N+1 days ago. A day file is last written at the end of its day.
    find /logs/flask /logs/nginx -type f -name '*.log' -mtime +"$((DAYS - 1))" -print -delete
    sleep 3600 &
    wait $!
done
