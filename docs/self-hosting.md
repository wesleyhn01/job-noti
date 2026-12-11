# Self-hosting job-noti (Docker on a Debian LXC)

job-noti runs as one Docker container on the home server. Inside it, supercronic runs
[`docker/crontab`](../docker/crontab), and the state is a plain file in `./state/` next to `compose.yaml`.
The image holds only the runtime (Python, its packages, supercronic). The code and config are this
repository, mounted read-only, so a `git pull` takes effect at the next scheduled job without a build.
GitHub only hosts the code: the old scheduled workflow and its `state` branch are retired, and
[`job-alerts.yml`](../.github/workflows/job-alerts.yml) is now manual-only (preview, test-webhook,
check, setup-sheet).

Why the move: Workday's Cloudflare challenges GitHub's datacenter runners, but not a home connection.
Running from home also removes the Actions minute limit and GitHub's 10-40 minute schedule delays.

```
Proxmox host
└─ Debian LXC (nesting on)                      ← you reach it over Tailscale (SSH)
   └─ /opt/job-noti   (git clone; update with `sh update.sh`)
      ├─ .env                       secrets and JOBNOTI_DELIVERY (discord or sheet)
      ├─ secrets/google-service-account.json   (delivery: sheet only)
      ├─ state/state.json           what has been seen and sent (back this up)
      └─ container job-noti-jobnoti-1  (restart: unless-stopped; this folder mounted at /app/repo, read-only)
           supercronic, America/New_York:
             13:05 14:05 20:05 21:05   validate + run  → discord: a card per posting
                                                       → sheet: rows of the Jobs sheet (+ health alert)
             15:00 22:00               validate + notify-ratings → sheet: each person's digest
                                                                 (discord: does nothing)
With delivery: sheet, the Claude rating task (cloud, 2:13 PM / 9:13 PM) scores the sheet's new rows.
```

Commands below run as root in the LXC (prefix `sudo` otherwise).

## 1. Let the LXC run Docker (on the Proxmox host)

Docker inside an LXC needs nesting. An unprivileged container also needs keyctl. Run this on the
Proxmox host, with your container's id:

```bash
pct set <CTID> --features nesting=1,keyctl=1
pct reboot <CTID>
```

Or use the GUI: the container → **Options → Features → Nesting** (and **keyctl**), then reboot it.

Give the LXC at least **2 cores and 1 GB of RAM** (`pct set <CTID> --cores 2 --memory 1024`, or
**Resources** in the GUI). `compose.yaml` caps the container at 1.5 CPUs and 768 MB, and
`config.yaml` reads 6 boards at a time (`workers`) to match; a smaller LXC is maxed out during a run
(lower both, and `cpus` below the LXC's core count, or Docker refuses to start it).

## 2. Install Docker Engine (in the LXC)

These steps follow Docker's apt repository instructions for Debian:

```bash
apt-get update
apt-get install -y ca-certificates curl git
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
docker run --rm hello-world
```

If `hello-world` fails with an overlay or permission error, nesting (step 1) is not on, or the LXC
was not rebooted after you turned it on.

**Check the outbound IP.** Workday sees whatever address the LXC uses to reach the internet. If the
LXC uses a Tailscale exit node or a VPN, Workday sees that node's IP, not your home address. Reaching
the box *through* Tailscale (SSH) is fine. To see the outbound IP:

```bash
curl -s https://api.ipify.org; echo
```

## 3. Clone the repository (read-only deploy key)

```bash
ssh-keygen -t ed25519 -N "" -C "job-noti@$(hostname)" -f ~/.ssh/job-noti
cat ~/.ssh/job-noti.pub
```

Add that public key on GitHub: **repo → Settings → Deploy keys → Add deploy key**. Leave
*Allow write access* off. Then:

```bash
cat >> ~/.ssh/config <<'EOF'
Host github-job-noti
  HostName github.com
  User git
  IdentityFile ~/.ssh/job-noti
  IdentitiesOnly yes
EOF
git clone github-job-noti:wesleyhn01/job-noti.git /opt/job-noti
cd /opt/job-noti
```

## 4. Secrets

```bash
cp .env.example .env
chmod 600 .env
nano .env        # DISCORD_WEBHOOK_URL, DISCORD_USER_IDS, JOBNOTI_DELIVERY, optional ones
```

These are the values that were GitHub secrets and variables. GitHub never shows a secret again, so
take them from where you got them: the Discord webhook URL from the channel's Integrations page, and
the sheet id from the sheet's URL. Keep `.env` at mode 600 and owned by root: the repository is
mounted into the container, and this keeps the container's user from reading the file (it gets the
values as environment variables instead).

**Without a Google Sheet:** `JOBNOTI_DELIVERY=discord` (the default in `.env.example`) sends a card per
new posting straight to `DISCORD_WEBHOOK_URL`. It needs no `JOB_SHEET_ID` and no key file, and
`notify-ratings` then does nothing. To switch to the sheet later, set `JOBNOTI_DELIVERY=sheet`, add the
key below, then run `docker compose up -d` so the container picks up the change.

**The Google service account key** (delivery: sheet only) is the JSON key file that was pasted into the
`GOOGLE_SERVICE_ACCOUNT_JSON` secret. If you no longer have it, make a new one: Google Cloud
Console → IAM → Service accounts → the account → **Keys → Add key → JSON**. Then delete the old key.
Copy it over Tailscale from your PC:

```bash
# on your PC
scp key.json root@<lxc-tailscale-name>:/opt/job-noti/secrets/google-service-account.json
```

Then, in the LXC, make the folder and the key readable only by the container's user (uid 10001):

```bash
chown -R 10001:10001 /opt/job-noti/secrets
chmod 700 /opt/job-noti/secrets
chmod 600 /opt/job-noti/secrets/google-service-account.json
```

## 5. Bring the state over from GitHub

This keeps every board's seen postings and the retry queues, so the first home run does not start
over. Do it after GitHub's last scheduled run, that is, once the commit that retires the schedule has
been pushed:

```bash
cd /opt/job-noti
mkdir -p state
git fetch origin state && git show FETCH_HEAD:state.json > state/state.json
ls -l state/state.json
```

Without a `state` branch, the first run seeds every board silently: it records what is already open
and announces nothing.

## 6. Build, test, start

The image is built once. After that, a rebuild is needed only when the `Dockerfile`, `requirements.txt`
or `docker/*.sh` change, and `sh update.sh` notices when they do.

```bash
cd /opt/job-noti
docker compose build
docker compose run --rm jobnoti validate                     # config files OK
docker compose run --rm jobnoti test-webhook                 # one sample card in Discord
docker compose run --rm jobnoti preview --only 'workday/a*' --limit 3   # Workday reachable from home?
docker compose up -d
docker compose logs -f                                       # Ctrl+C stops following, not the container
```

In the `preview` output, Workday boards should list jobs. "Cloudflare challenge" or "blocked" means
this IP is challenged too (see the outbound-IP check in step 2).

To read everything right away instead of waiting for the next slot:

```bash
docker compose run --rm jobnoti run --all-boards
```

## Releases (updating)

You edit and push from your PC. Then, on the server:

```bash
cd /opt/job-noti && sh update.sh
```

[`update.sh`](../update.sh) pulls, then looks at which files changed:

| Changed | What happens |
|---|---|
| Code, `profiles.yaml`, `config.yaml`, `companies.yaml` (almost every update) | Nothing more: the next scheduled job runs the new code |
| `docker/crontab`, `compose.yaml` | The container is restarted (seconds) |
| `Dockerfile`, `requirements.txt`, `docker/*.sh` | The image is rebuilt, then the container restarted |

Before a restart it waits for a run in progress to finish. At the end it runs `validate`. `state/`
is always kept.

To roll back:

```bash
git log --oneline -5
git checkout <good-sha> && docker compose up -d --build
```

The next scheduled job uses the checked-out code. Afterwards, `git switch -` returns to the branch,
and `sh update.sh` works again.

**If a build is slow** (the first one took about 20 minutes here), check Docker's storage driver:

```bash
docker info --format '{{.Driver}}'
```

`overlay2` is normal. `vfs` means Docker could not use overlayfs inside the LXC, which happens on
ZFS-backed containers before ZFS 2.2 (Proxmox 8.1 and later have 2.2). It then copies the whole
filesystem for every layer: slow, and heavy on disk. Once the image is built this barely matters,
since updates rarely build.

## Running it

| What | Command (in `/opt/job-noti`) |
|---|---|
| Follow the jobs | `docker compose logs -f --tail 200` |
| Is it up, what's scheduled | `docker compose ps` · `docker compose logs \| head` |
| Any command by hand | `docker compose run --rm jobnoti <validate\|preview\|test-webhook\|check\|setup-sheet\|notify-ratings>` |
| Which delivery is on | `docker compose run --rm jobnoti validate` (the "Delivery:" line) |
| A read by hand | `docker compose run --rm jobnoti run` (refused while the scheduled one runs; both write state) |
| Board report | `docker compose run --rm jobnoti check --report /app/state/check-report.txt`, then read `state/check-report.txt` |
| Stop / start | `docker compose stop` · `docker compose up -d` |
| Shell in the image | `docker compose run --rm jobnoti sh` |

**Schedule.** It lives in [`docker/crontab`](../docker/crontab), in Eastern time (`TZ` in the
Dockerfile; keep it equal to `timezone` in `config.yaml`). The slots that decide what is due are in
`config.yaml` `schedules`. For hourly Workday checks, use `5 * * * *` for the `run` line,
`quick_check: [workday]`, and `twice_daily.platforms: [workday, eightfold, workable]` (README,
*Schedule*).

**Backups.** `state/state.json` is the only thing that is not in git or the sheet. Back it up with
Proxmox's backup of the container, or copy it:

```bash
cp state/state.json state/state.$(date +%F).json
```

Losing it is not a disaster. The next run reseeds silently, but anything still queued for retry is
lost.

**Monitoring.** The daily Discord health alert reports failing boards and platforms, but only while
the container runs. Set `HEALTHCHECK_URL` in `.env` to cover a dead box or a stopped container. With
a free [healthchecks.io](https://healthchecks.io) check (period 1 day, grace about 2 hours), you are
told when the pings stop. After each scheduled job the container pings the URL, or `URL/fail` on
failure.

**After a week of good runs**, delete the old `state` branch on GitHub, and the
`RUNNER_LABEL` variable and the `GOOGLE_SERVICE_ACCOUNT_JSON` secret if nothing else uses them.
