# syntax=docker/dockerfile:1.7
# job-noti's runtime for a home server: Python with the dependencies, plus supercronic (cron for
# containers). The code and config are NOT in the image: compose.yaml mounts this repository at
# /app/repo (read-only), so a `git pull` takes effect at the next scheduled job without a build.
# Rebuild only when this file, requirements.txt or docker/*.sh change (`sh update.sh` does it for you).

# supercronic, pinned and checked by sha256 (https://github.com/aptible/supercronic/releases)
FROM scratch AS supercronic-amd64
ADD --checksum=sha256:e618162b8c48b42027460defcfebf68349011c99c65e263a9965623a035be48f \
    https://github.com/aptible/supercronic/releases/download/v0.2.52/supercronic-linux-amd64 /supercronic

FROM scratch AS supercronic-arm64
ADD --checksum=sha256:24b5a952bd025cb4d49f900b9c68e3d7c525e155296b08457cb9bc6514be2a1d \
    https://github.com/aptible/supercronic/releases/download/v0.2.52/supercronic-linux-arm64 /supercronic

ARG TARGETARCH=amd64
FROM supercronic-${TARGETARCH} AS supercronic

FROM python:3.12-slim

# TZ is the time zone docker/crontab is read in: keep it the same as `timezone` in config.yaml.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=America/New_York \
    HOME=/app \
    JOBNOTI_STATE=/app/state/state.json

# The python image already ships the time zone database; apt runs only if it ever stops doing so.
RUN { [ -f /usr/share/zoneinfo/America/New_York ] || { apt-get update \
        && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*; }; } \
 && useradd --system --uid 10001 --user-group --home-dir /app --no-create-home --shell /usr/sbin/nologin app

COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY --from=supercronic --chmod=0755 /supercronic /usr/local/bin/supercronic
COPY --chmod=0755 docker/entrypoint.sh docker/job.sh /app/docker/
RUN mkdir -p /app/state /app/repo && chown app:app /app/state

WORKDIR /app/repo
# Starts as root only to make the mounted state folder writable, then runs everything as `app`.
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["cron"]
