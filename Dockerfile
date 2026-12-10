# syntax=docker/dockerfile:1.7
# job-noti for a home server: the program plus supercronic (cron for containers) running docker/crontab.
# Build and run with `docker compose up -d --build` (docs/self-hosting.md).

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

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --user-group --home-dir /app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --from=supercronic --chmod=0755 /supercronic /usr/local/bin/supercronic
COPY jobnoti/ jobnoti/
COPY config.yaml profiles.yaml companies.yaml ./
COPY --chmod=0755 docker/ docker/
RUN mkdir -p state && chown app:app state

# Starts as root only to make the mounted state folder writable, then runs everything as `app`.
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["cron"]
