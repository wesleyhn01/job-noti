#!/bin/sh
# Container entrypoint.
#   cron (default)          run the schedule in docker/crontab; job output goes to `docker compose logs`
#   <command> [args]        python -m jobnoti <command>: validate, preview, test-webhook, run, check, ...
#   python|sh|bash ...      run that instead (debugging, tests)
# The code, config and crontab come from the repository mounted at /app/repo (compose.yaml).
set -eu

if [ "$(id -u)" = 0 ]; then
    # The state folder is a bind mount from the host: make it the app user's, then drop root for good.
    mkdir -p /app/state
    chown -R app:app /app/state || echo "job-noti: could not chown /app/state; it must be writable by uid 10001" >&2
    exec setpriv --reuid=app --regid=app --init-groups -- "$0" "$@"
fi

if [ ! -f /app/repo/jobnoti/__main__.py ]; then
    echo "job-noti: no code at /app/repo. Mount the repository there (compose.yaml does: '.:/app/repo:ro')." >&2
    exit 64
fi

case "${1:-cron}" in
    cron)
        crontab=/app/repo/docker/crontab
        echo "job-noti: schedule in $TZ"
        grep -E '^[^#[:space:]]' "$crontab"
        exec supercronic -passthrough-logs "$crontab"
        ;;
    python|python3|sh|bash)
        exec "$@"
        ;;
    *)
        exec /app/docker/job.sh "$@"
        ;;
esac
