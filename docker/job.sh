#!/bin/sh
# Runs one job-noti command:  job.sh [--scheduled] <command> [args...]
#
# `run` holds a lock on the state folder, so a run started by hand never overlaps the scheduled one
# (both would write state.json). With --scheduled (docker/crontab) the config is validated first and,
# when HEALTHCHECK_URL is set (a dead-man's switch such as healthchecks.io), the result is pinged:
# the URL on success, URL/fail on failure. A box that is off or a container that is stopped then
# shows up as missing pings, which the program's own Discord health alert cannot report.
set -u

scheduled=false
if [ "${1:-}" = "--scheduled" ]; then
    scheduled=true
    shift
fi
cmd="${1:?usage: job.sh [--scheduled] <command> [args...]}"

if [ "$cmd" = "run" ]; then
    exec 9>/app/state/.run.lock
    if ! flock -n 9; then
        echo "job-noti: another run is in progress (it holds /app/state/.run.lock); not starting this one." >&2
        exit 75
    fi
fi

if ! $scheduled; then
    exec python -m jobnoti "$@"
fi

ping() {
    [ -n "${HEALTHCHECK_URL:-}" ] || return 0
    python -c 'import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=15).read()' "$1" \
        || echo "job-noti: health ping failed" >&2
}

echo "=== job-noti $cmd: $(date '+%Y-%m-%d %H:%M %Z') ==="
if ! out=$(python -m jobnoti validate 2>&1); then
    echo "$out"
    echo "job-noti: config.yaml / profiles.yaml / companies.yaml failed validation; $cmd not started." >&2
    ping "${HEALTHCHECK_URL:-}/fail"
    exit 1
fi

python -m jobnoti "$@"
status=$?
echo "=== job-noti $cmd: exit $status, $(date '+%H:%M %Z') ==="
if [ "$status" -eq 0 ]; then
    ping "${HEALTHCHECK_URL:-}"
else
    ping "${HEALTHCHECK_URL:-}/fail"
fi
exit "$status"
