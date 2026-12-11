#!/bin/sh
# Update the server to the latest pushed version:   sh update.sh
#
# The code and config are mounted from this folder, so most updates need nothing more than the pull:
# the next scheduled job runs the new code. The image is rebuilt only when what it holds changed
# (Dockerfile, requirements.txt, docker/entrypoint.sh, docker/job.sh), and the container is restarted
# only for those or for compose.yaml and docker/crontab. A run in progress is waited for first.
set -eu
cd "$(dirname "$0")"

old=$(git rev-parse HEAD)
git pull --ff-only
new=$(git rev-parse HEAD)
if [ "$old" = "$new" ]; then
    echo "Already up to date."
    exit 0
fi
changed=$(git diff --name-only "$old" "$new")
echo "$changed" | sed 's/^/  changed: /'

wait_for_run() {
    if [ -n "$(docker compose ps -q --status running jobnoti)" ]; then
        echo "Waiting for any run in progress to finish..."
        docker compose exec -T -u app jobnoti flock /app/state/.run.lock true || true
    fi
}

if echo "$changed" | grep -qxE 'Dockerfile|requirements\.txt|\.dockerignore|docker/entrypoint\.sh|docker/job\.sh'; then
    echo "The image changed: building."
    docker compose build
    wait_for_run
    docker compose up -d
elif echo "$changed" | grep -qxE 'compose\.yaml|docker/crontab'; then
    echo "The schedule or compose.yaml changed: restarting."
    wait_for_run
    docker compose up -d --force-recreate
else
    echo "Code/config only: no build or restart needed; the next scheduled job uses it."
fi

docker compose run --rm -T jobnoti validate
