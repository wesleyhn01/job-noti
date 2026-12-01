# Plan: twice-daily jobs sheet, resume rating by Claude, grouped Discord pings

**Status (2026-12-01): built** (`jobnoti/sheets.py`, `jobnoti/ratings.py`, `docs/rating-prompt.md`,
workflow, README *Jobs sheet and resume ratings*). Left: the user's setup steps (§2) and creating the
Claude scheduled task once the sheet id exists. Kept below as the design record.
**Changed after review:** §1d now sends each person EVERY new job of the profiles they follow
(`Resumes.profiles`), top 3 by score as cards and the rest ranked, not only jobs scoring ≥ 70; the
rating task writes one reason per person (README, *Jobs sheet and resume ratings*).

## 0. Where things stand (read first)

- Repo `wesleyhn01/job-noti`, **private**. Default branch: `claude/zealous-gauss-jo5u8t`.
- Branch `claude/nice-knuth-whnalm` is one commit ahead of it and **not merged**:
  `1b6bf56` (per-platform "blocked runner" cutoff `blocked_platform_limit`, README section *Running it for
  free*). Build on that branch (or merge it first). This file is on that branch too.
- Python 3.12, deps `requests`, `PyYAML`. Tests: `python -m unittest discover -s tests` (164 pass).
  Also `python -m jobnoti validate` and `python -m jobnoti preview --only 'ashby/*' --limit 2`.
- Today it sends Discord cards directly: hourly workflow (`cron: "17 * * * *"`); Workday, Eightfold and
  Workable are read only at 1 PM / 8 PM ET (`config.yaml` `schedules.twice_daily`), with Workday
  first-page quick checks every hour in between (`quick_check: [workday]`).
- Secrets: `DISCORD_WEBHOOK_URL` is **not set yet** in GitHub (the only Actions run so far skipped). The
  webhook URL that was pasted into the previous chat should be regenerated in Discord first.
- GitHub Actions paths of the API (runs, dispatch) are blocked from Claude's cloud sandbox: the session
  cannot trigger a workflow or read logs; it can read and write the repo.

### Code map (only what this plan touches)

| File | Role |
|---|---|
| `jobnoti/runner.py` | One run. Per board as its listing arrives: detail fetch → `_finalize()` builds a `Notification` → `_send_items()` buffers it (written to `state.outbox` first) → `_flush()` packs ≤10 into one message → `_send_message()` calls `notifier.send_batch(notes)` (or `send(n)`). Failed sends stay in the outbox and are retried next run; a crash resends at most one message. |
| `jobnoti/notify.py` | `Notification` dataclass (`title url company summary requirements salary posted location category sort_key workplace posted_exact profiles mentions also layout color source found`, `to_dict/from_dict`), `batch_payload()`, `pack()`, `DiscordWebhook.send_batch/send_payload` (Apply buttons, fallback without them). |
| `jobnoti/state.py` | State JSON on the `state` branch: `boards, seen, jobs, recent, cache, outbox, pending, meta`. |
| `jobnoti/schedule.py` | `Scheduler`: per-platform schedules, `is_due`, `wants_quick_check`. |
| `jobnoti/config.py` | `DEFAULTS` (every config key must be listed there; unknown keys are errors) and validation. |
| `jobnoti/__main__.py` | CLI: `validate, preview, test-webhook, run [--dry-run --all-boards --only], check, gen-companies`. |
| `jobnoti/health.py` | Daily health alert to Discord (`send_payload`). |
| `.github/workflows/job-alerts.yml` | Schedule + manual commands; restores/saves `state/state.json` on the `state` branch. |
| `profiles.yaml` | Profiles "Virginia SWE" and "Tech 115K+": they decide which postings reach the sheet. |

Conventions: new settings go in `DEFAULTS` **and** `config.yaml` with a comment; README documents
behaviour; tests use `tests/helpers.py` (`FakeHttp`, recorded fixtures) and `tests/test_runner.py`
(`FakeFetcher`, `Sink`); never put secrets in files.

## 1. What to build

Flow, twice a day:

```
GitHub Actions  ~1 PM / ~8 PM ET   read all boards → append every new matching posting to the sheet
Claude task     ~2:13 / ~9:13 PM   rate each new row against every resume → write scores to the sheet
GitHub Actions  ~3 PM / ~10 PM ET  per person: one Discord message with all their jobs scoring ≥ threshold
```

### 1a. Everything twice a day (fits the 2,000 free private minutes)

- `config.yaml`: put **all** platforms on `twice_daily` (add support for `platforms: ["*"]` in
  `Scheduler`, test it), keep `times: ["13:00", "20:00"]`, set `quick_check: []`.
- Workflow `schedule`: GitHub cron is UTC and ET moves with daylight saving, so fire at both candidate
  hours: `cron: "17 17,18,0,1 * * *"` (13:17/14:17 and 20:17/21:17 ET in winter; one hour earlier in
  summer). The run that is not due finds nothing to read (the scheduler skips it) but still bills ~1
  minute. Keep `workflow_dispatch`.
- Estimated minutes: 2 real runs × ~15-25 min (Workday ~430 boards at 0.5 s pacing + capped deep reads
  `workday_deep_reads_per_run: 100`) + 2 idle runs + 4 notify runs (§1d) ≈ **45-55 min/day ≈
  1,400-1,650/month**. If it runs close to 2,000, set `workday_deep_reads_per_run: 50` first.
- If Workday's Cloudflare blocks GitHub's runners (unknown until the first run with the secret set), the
  existing cutoff skips it after 5 blocked boards and the health alert says so; then Workday needs a
  self-hosted runner (README *Running it for free*, option 2).

### 1b. Sheet output (replaces direct Discord alerts for postings)

- New setting `delivery: discord | sheet` (default `discord`, set `sheet`). With `sheet`, the runner's
  notifier is a new `SheetSink` with `send_batch(notes)` that appends rows. Reusing the notifier slot
  keeps buffering, outbox retries and crash safety unchanged. Raise `MAX_EMBEDS`-style packing to e.g.
  100 rows per append for the sheet (`pack(..., max_embeds=...)` already takes the limit; the 6,000
  character check is Discord's, skip it for the sheet).
- New module `jobnoti/sheets.py`: Google Sheets API v4 with a service account.
  - Auth: add `google-auth>=2,<3` to `requirements.txt`;
    `google.oauth2.service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/spreadsheets"])`,
    `creds.refresh(google.auth.transport.requests.Request())`, then `Authorization: Bearer <token>`.
  - Append: `POST https://sheets.googleapis.com/v4/spreadsheets/{id}/values/Jobs!A1:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`
    body `{"values": [[...], ...]}`.
  - Read/update for §1d: `GET .../values/Jobs!A2:T`, `POST .../values:batchUpdate`
    (`{"valueInputOption": "RAW", "data": [{"range": "Jobs!T5", "values": [["..."]]}]}`).
  - Errors → `NotifyError` (4xx other than 429 = `permanent`, as `DiscordWebhook` does) so the outbox
    logic applies. Never log the key.
  - Inputs: secret `GOOGLE_SERVICE_ACCOUNT_JSON` (whole key file), repository **variable** `JOB_SHEET_ID`
    (between `/d/` and `/edit` in the sheet URL). Pass both in the workflow's Run step env.
- `Notification` gains (default-valued, so old outbox entries still load): `job_key` (state key
  `ats/board#id`, unique), `description` (plain text via `textutil.html_to_text`, cut to 45,000
  characters; a cell holds 50,000), `posted_iso`, `found_iso`. Set them in `Runner._finalize()`.
- Sheet layout, tab **`Jobs`**, row 1 = headers (create them if the tab is empty), frozen:

  | Col | Header | Written by |
  |---|---|---|
  | A | job_key | Actions (unique id; never re-appended: the runner never sends a key twice) |
  | B | found_at (ISO UTC) | Actions |
  | C | posted (ISO or date) | Actions |
  | D | company | Actions |
  | E | title | Actions |
  | F | url | Actions |
  | G | location (+ "also in" cities) | Actions |
  | H | workplace | Actions |
  | I | salary | Actions |
  | J | requirements | Actions |
  | K | profiles | Actions |
  | L | category | Actions |
  | M | description | Actions |
  | N | rating_status (blank = new, `rated`, `error`) | Claude |
  | O | best_resume (name) | Claude |
  | P | best_score (0-100) | Claude |
  | Q | all_scores (e.g. `Skyler 82; Jordan 55`) | Claude |
  | R | why (≤ 200 chars, for the best resume) | Claude |
  | S | rated_at (ISO UTC) | Claude |
  | T | notified (e.g. `Skyler 2026-12-02T20:05Z; Jordan …`) | Actions (§1d) |

  Every posting that passes the profiles goes into the sheet, whatever its rating (user's requirement).
  Actions only appends rows and writes column T; Claude only writes N-S. That split avoids write races.
- Tab **`Resumes`** (filled by the user): `name | discord_user_id | resume_url | active` (resume_url = a
  Google Doc or PDF in Drive the Claude task can open; `active` = TRUE/FALSE).
- Tab **`Settings`** (optional): `ping_threshold` (default **70**).
- Keep direct Discord delivery working (`delivery: discord`) and its tests; add tests for `SheetSink`
  with a fake session (row shape, batching, 429 retry, 400 permanent → dropped like Discord).

### 1c. Claude scheduled task (rating)

Create with the cloud scheduled-task tool (`create_trigger`, `create_new_session_on_fire: true`,
connectors `["Google Sheets", "Google Drive"]`, which must be connected first in claude.ai
**Settings → Connectors**), schedule `CRON_TZ=America/New_York 13 14,21 * * *` (about an hour after the
reads; GitHub often starts scheduled runs 10-40 minutes late). Standalone prompt, in substance:

> Open the Google Sheet `<JOB_SHEET_ID>`. Read tab `Resumes` (active rows) and open each resume. In tab
> `Jobs`, take rows whose `rating_status` (column N) is blank, oldest first, at most 150. For each, score
> every resume 0-100 for how well the candidate fits the job: required skills and stack, years of
> experience required vs held, degree, clearance, seniority, location/workplace compatibility; a hard
> blocker (e.g. required clearance or citizenship the resume lacks, or far more years required) caps
> the score at 40. Write to that row only: N=`rated`, O=best resume name, P=its score, Q=every resume
> `Name score` joined by `; `, R=one sentence (≤200 chars) on why the best resume fits or not,
> S=current UTC time. Write in batches of ≤25 rows. If a row cannot be rated, set N=`error` and R=the
> reason. Do not change any other column or row, and do not send any message.

Store the prompt in the repo as `docs/rating-prompt.md` so it is versioned; paste it into the task.

### 1d. Grouped Discord pings (requirements 2 and 3)

- New CLI command `python -m jobnoti notify-ratings` and workflow option `notify-ratings`; scheduled at
  `cron: "47 19,20,2,3 * * *"` (≈3 PM / 10 PM ET, both DST cases; the idle one finds nothing).
- Reads `Resumes` and `Jobs`; takes rows with N=`rated` and parses Q. For each resume (person) with
  score ≥ `ping_threshold` on a row not yet listed for that person in T: group **all** of that
  person's jobs from this batch into **one** message:
  - content `<@discord_user_id> **Skyler: 4 new jobs match your resume**`, mentioning only that person
    (`allowed_mentions.users=[id]`);
  - one card per job (reuse `Notification`/`embed()`; add a field `🎯 Match` = `Skyler · 82/100 · <why>`),
    highest score first, Apply buttons as today;
  - more than 10 jobs → further messages of ≤10 cards without a second ping.
  - A job above threshold for two people appears in both people's messages.
- After a person's message is sent, append `Name <ISO time>` to column T of those rows (batchUpdate), so
  a re-run never pings twice. A failed send leaves T unchanged → retried next notify run.
- Jobs below threshold stay in the sheet only (requirement 3: every picked-up job is in the sheet with
  its scores per resume).
- Tests: grouping per person, threshold, >10 split with a single ping, T marking, no double ping,
  people without matches get nothing.

### 1e. Docs and setup to finish

- README: new section for this flow (setup steps below), update *Running it for free* and the minutes
  estimate, `config.yaml` comments.
- Health alert keeps going to `DISCORD_WEBHOOK_URL` (or `DISCORD_HEALTH_WEBHOOK_URL`).

## 2. Setup the user does (put in README)

1. **Discord**: regenerate the webhook; GitHub secret `DISCORD_WEBHOOK_URL`. Each person's Discord user id
   (User Settings → Advanced → Developer Mode; right-click user → Copy User ID) goes in `Resumes`.
2. **Google Sheet**: create it with tabs `Jobs`, `Resumes`, `Settings`; copy its id.
3. **Service account** (free): console.cloud.google.com → new project → *APIs & Services → Enable APIs* →
   Google Sheets API → *IAM & Admin → Service accounts → Create* → *Keys → Add key → JSON* (downloads a
   file). Share the sheet with the account's e-mail as **Editor**.
4. **GitHub**: secret `GOOGLE_SERVICE_ACCOUNT_JSON` = the whole JSON file; variable `JOB_SHEET_ID`;
   *Settings → Actions → General → Workflow permissions*: **Read and write**.
5. **Resumes**: upload to Drive, fill `Resumes` (the user will send them later).
6. **Claude**: connect Google Sheets and Google Drive in claude.ai *Settings → Connectors*; create the
   scheduled task (§1c).
7. **First runs**: Actions → *Job alerts* → Run workflow: `test-webhook`, then `run` (seeds silently:
   the first read only records what is already posted; the sheet fills from the next read on).

## 3. Things to know before building it

- **Latency**: a posting reaches you up to ~12 h + ~2 h after it goes up (twice-daily reads, then rating,
  then the notify run), instead of within the hour. The trade buys free private minutes and one grouped
  ping per person.
- **Cost**: Actions minutes ≈ 1,400-1,650 of 2,000 a month (estimate; *Settings → Billing* shows the real
  figure). The Claude task runs on the user's Claude plan: no API bill, but it counts toward the plan's
  usage limits; twice a day with tens of rows per run should be modest (not measured).
- **Google service account**: free, one-time, ~10 minutes; the key is a secret (GitHub secret only).
- **Who sends Discord**: GitHub Actions, because the webhook already lives in GitHub secrets. A scheduled
  Claude session could post itself, but the URL would sit in plain text in its environment settings.
- **LLM ratings vary**: scores are not fully repeatable; the `rating_status` and `notified` columns make
  each row rated once and each person pinged once per job. A fixed rubric in the prompt keeps scores
  comparable across runs.
- **Descriptions**: stored in the sheet (cut at 45,000 characters) so Claude never needs to open job
  sites, which is slower and some block.
- **Workday**: may block GitHub's runners (unknown until the first real run); cheap when it does, but then
  Workday jobs only come back with a self-hosted runner.
- **GitHub schedule delays**: scheduled runs often start 10-40 minutes late (more at busy hours), hence
  the hour of slack before rating and notify.
- **Sheet size**: a Google Sheet holds 10 million cells; 20 columns × ~100 rows/day lasts years. Archive
  old rows yearly if it gets slow.
- **Privacy**: resumes and the sheet are readable by the service account (sheet only) and by Claude via
  the user's connectors; the repo is private.
- **Things to verify while building** (not checked in the previous session): that scheduled tasks can
  use the Google connectors in this account; the exact `google-auth` calls against the installed
  version; Discord's `allowed_mentions` with one user per message.
