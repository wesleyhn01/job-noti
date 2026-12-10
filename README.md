# job-noti

Watches 911 company job boards, finds **new** postings, and sends a **Discord card per posting** to
your webhook, filtered by **profiles** (for example "software jobs in Virginia" and "any tech job
paying $115k+"). All profiles share one webhook; a posting that matches several is sent once.
Cards found together go out as **one message of up to 10** (one notification), within about a minute.

```
@you @friend  3 new jobs                                <- the matching profiles' mentions, once each
┃ Capital One                                           <- company
┃ Software Engineer                                     <- title, links to the posting
┃ Builds and maintains cloud-based payment APIs for the card platform.
┃ 💰 Salary          📍 Location        🏢 Workplace     <- "Not listed" / "Not stated" when absent
┃ $120k–$150k/yr     McLean, VA         Hybrid
┃ 🧰 Requirements                       🕒 Posted
┃ 3+ yrs · Python, AWS · BS in CS       Nov 28, 9:14 AM · 2 hours ago   <- reader's time zone, kept current
┃ 🌎 Also in: Plano, TX · New York, NY                  <- same role in other cities, linked
┃ via Workday · found Nov 28, 9:17 AM ET · Virginia SWE + Tech 115K+
┃ … (the other cards)
[Apply · Software Engineer] [Apply · Data Engineer] …   <- one button per card
```

The card's colour shows the pay: green $150k+, blue $115k+, amber below, grey when none is listed
(`salary_colors`; `color_by: category` colours by Software/Cybersecurity/IT/Data instead).
`alert_layout: lines`, `batch_alerts: false` and `apply_button: false` bring back the plain one-message-
per-posting format. If Discord refuses the buttons, the message is sent again without them.

**As configured now (`delivery: sheet`)** the postings go to a **Google Sheet** (the backup), a Claude
scheduled task scores each one against the resumes, and twice a day each person gets **one Discord
message** with every new job of the profiles they follow: their top 3 as full cards with Claude's
reason, the rest as a ranked list; see *Jobs sheet and resume ratings*. `delivery: discord` in `config.yaml`
brings back the cards above, sent as postings are found.

The summary and requirements come from the description by regex (no AI): boilerplate (About us,
Benefits, EEO) is skipped, the summary is the first sentence about the role, and the requirements
line holds years of experience, up to 4 skills, degree and clearance. Salary comes from the
platform's pay fields when it has them, else from the description.

## Quick start

> **Runs on a home server now** (Docker on a Debian LXC, so Workday does not block it): setup, releases
> and day-to-day commands are in [`docs/self-hosting.md`](docs/self-hosting.md). The secrets below go in
> the server's `.env` instead of GitHub, and the GitHub workflow is manual-only (preview, test-webhook,
> check, setup-sheet). The steps below are the original GitHub Actions setup.

1. **Discord webhook:** channel **Settings → Integrations → Webhooks → New Webhook → Copy URL**.
   Your user id: **User Settings → Advanced → Developer Mode**, then right-click yourself → **Copy User ID**.
2. **GitHub secrets** (repo **Settings → Secrets and variables → Actions**): `DISCORD_WEBHOOK_URL`, and
   `DISCORD_USER_IDS` (comma-separated ids to ping by default). Optional: `DISCORD_HEALTH_WEBHOOK_URL`, a
   second webhook (e.g. a status channel) for the daily health alert; without it that goes to the main one.
3. **Settings → Actions → General → Workflow permissions:** *Read and write* (state is saved to a `state` branch).
4. Edit **`profiles.yaml`** (below). In **Actions → Job alerts → Run workflow**, run `test-webhook`
   (one sample alert), then `preview` (what your profiles match right now, nothing sent).
5. Run `run` once. The first run **seeds** every board silently (records what is already open);
   from the next read on, only new postings are announced (or added to the sheet).
6. Check that run's log for Workday: if it says "skipped (platform blocking the runner)", Workday blocks
   GitHub's runners; *Running it for free* (below) has the free fix, and the other options.

## Jobs sheet and resume ratings

With `delivery: sheet` (the current setting), twice a day:

```
Home server     1:05 PM / 8:05 PM ET    read every board → append each new matching posting to the sheet
Claude task     2:13 PM / 9:13 PM ET    score each new row 0-100 against every resume → write the scores
Home server     3 PM / 10 PM ET         per person: ONE Discord message with ALL their new jobs, best first
                                        (+ Sundays: a weekly recap; + rows over 60 days old move to tab Archive)
```

More digests a day: `notify-ratings --due-only --state state/state.json` sends only when one of
`digest_times` (9 AM, noon, 3, 6 and 9 PM) has passed since the last digest, so it can run hourly
from `docker/crontab`.

Discord is where people look; the sheet is the backup and the place the scores live. Every posting
that passes `profiles.yaml` goes into the sheet, and every one reaches the people who follow its
profile on Discord, whatever its score: the score decides the order, not whether it is sent.

```
@Alex **Alex: 10 new jobs** · 4 strong matches (70+) · your top 3 first
┃ Capital One · Software Engineer                       <- top 3: full cards, each with an Apply button
┃ 🎯 Match  🥇 91/100 · 4 yrs Python/AWS match; hybrid McLean works   <- Claude's reason, for Alex
┃ 💰 Salary · 📍 Location · 🏢 Workplace · 🧰 Requirements · 🕒 Posted
┃ … 🥈 88/100 …, 🥉 75/100 …
┃ More new jobs for you                                  <- the other 7, ranked
┃ #4 72 ⭐ · Data Engineer — Acme · Reston, VA · Hybrid · $140k–$160k/yr   <- title links to the posting
┃ #5 69 · …
┃ #10 – · Help Desk Technician — …                        <- "–": not rated (see below)
``` The sheet has three tabs:

- **`Jobs`** (one row per posting, header row frozen). Actions writes A-M and T, the Claude task
  writes only N-S, so the two never overwrite each other:

  | | A job_key | B found_at | C posted | D company | E title | F url | G location | H workplace | I salary | J requirements | K profiles | L category | M description |
  |---|---|---|---|---|---|---|---|---|---|---|---|---|---|

  | | N rating_status | O best_resume | P best_score | Q all_scores | R why | S rated_at | T notified |
  |---|---|---|---|---|---|---|---|
  | example | `rated` | Skyler | 82 | `Skyler 82; Jordan 55` | one sentence | ISO time | `Skyler 2026-12-02T20:05:00Z` |

  `job_key` is unique (`ats/board#id`); a row is never added twice. N is blank for a new row, `rated`
  or `error` after the Claude task. The description (cut at 45,000 characters, `description_max_chars`)
  is there so the rating never needs to open job sites.
- **`Resumes`**: `name | discord_user_id | profiles | resume_url | active | preferences |
  discord_thread_id | summary | summary_updated`. You fill the first six: `profiles` = the
  `profiles.yaml` names this person follows, comma-separated (e.g. `Virginia SWE`), blank = all;
  `resume_url` a Google Doc or a PDF in your Drive; `active` TRUE/FALSE; `preferences` free text the
  scores respect ("no on-site; open to Austin; prefer security over IT support"). Actions writes
  `discord_thread_id` (forum mode, below); the Claude task writes `summary` and `summary_updated`.
  `setup-sheet` formats the two id columns as plain text: typed as a number, Google keeps ~15 digits
  and a Discord id is lost (a run that sees one says so and skips that person).
- **`Settings`** (optional): rows `name | value` that override `config.yaml` for the messages:
  `strong_match_score` (70), `top_matches` (3), `rating_wait_hours` (4), `notify_lookback_days` (3),
  `notify_list_max` (40).
- **`Archive`** (added when first needed): rows over `archive_after_days` (60) old, same columns as `Jobs`.
- **`Stats`** (added by the first run): one row per run: runner, job seconds, billed minutes, boards
  read and failing, new postings, rows added, jobs sent per person. `python -m jobnoti stats` (or
  **Run workflow → `stats`**) summarizes it: minutes this month and the projection, runs, finds, and
  each person's score spread. The daily health alert warns when GitHub-hosted minutes head past 90%
  of `actions_minutes_limit` (2,000).

**Resume summaries.** Each rating run first checks every active resume's modified time in Drive; a
new or changed resume is read once and condensed into `summary` (target roles, years and level,
skills, certifications, degree, clearance/authorization, location, highlights; ≤1,500 characters).
Scoring then works from the summary and `preferences`, which is faster, uses less of the Claude
plan, and keeps scores consistent from run to run. Edit a resume and the next run re-summarizes it;
clear a `summary` cell to force it.

**Messages** (`python -m jobnoti notify-ratings`). For each active person, every new row of a
profile they follow goes into **one** message that pings only them:

- the **top 3** by their score (`top_matches`) are full cards with a 🎯 Match field (medal, score,
  Claude's one-sentence reason for *them*) and an Apply button;
- **every other job** follows as a ranked list: rank, score (⭐ at `strong_match_score` or more),
  linked title, company, location, workplace, pay. Over `notify_list_max` (40) more: "… and N more in
  the jobs sheet";
- the headline counts the jobs, the strong matches and the unrated ones. What does not fit in one
  Discord message (10 cards / 6,000 characters) continues in further messages without a second ping.

The scores come from the rating task, which runs about 30 minutes before. A job it could not rate
(`error`), or has not rated `rating_wait_hours` (4) after it was found (the task did not run, say), is
still sent, with "–" as its score and counted as "not rated", so no job waits on the rating. A
person whose resume could not be scored sees the job unscored too. Only jobs found in the last
`notify_lookback_days` (3) are sent, so a person added later does not get the whole backlog.

**Where the messages go** (most private first):

1. `DISCORD_PERSON_WEBHOOKS` secret, JSON `{"Alex": "<webhook url>", …}`: each named person's digest
   goes to their own channel (make a private channel per person that only they and you can see,
   **Edit channel → Integrations → Webhooks → New webhook**). Truly private.
2. `discord_threads: true` in `config.yaml`, with `DISCORD_WEBHOOK_URL` a **forum** channel's webhook:
   each person gets one post, "Alex · new jobs", that every digest adds to (Discord follows it for
   them; the id is kept in `discord_thread_id`, and a deleted post is recreated). Tidy, but everyone
   who sees the forum can read every post. Status messages go to a "job-noti status" post.
3. Otherwise everything goes to the one channel, each message pinging only its person.

Discord webhooks cannot create private threads, hence option 1 for privacy.

After each message, `Name <time>` is added to column T of its rows, so a re-run never sends a job
to the same person twice; a failed send leaves T alone and the next notify run retries. A job of a
profile two people follow is in both messages, with each one's own score and reason.

### Setup (one time, ~20 minutes)

1. **Discord**: create (or regenerate) the channel webhook and save it as the GitHub secret
   `DISCORD_WEBHOOK_URL`. Each person's user id (**User Settings → Advanced → Developer Mode**, then
   right-click the user → **Copy User ID**) goes in the `Resumes` tab.
2. **Google Sheet**: create an empty sheet in Google Sheets. Its id is the part of the URL between
   `/d/` and `/edit`.
3. **Google service account** (free): [console.cloud.google.com](https://console.cloud.google.com) →
   create a project → **APIs & Services → Enable APIs and services** → *Google Sheets API* → Enable →
   **IAM & Admin → Service accounts → Create service account** (no roles needed) → open it → **Keys →
   Add key → Create new key → JSON** (a file downloads). Share the sheet with the account's e-mail
   (`…@….iam.gserviceaccount.com`) as **Editor**. The key file is a password: keep it only in GitHub
   secrets, delete the download afterwards.
4. **GitHub** (**Settings → Secrets and variables → Actions**): secret `GOOGLE_SERVICE_ACCOUNT_JSON` =
   the whole content of the JSON file; on the **Variables** tab, variable `JOB_SHEET_ID` = the sheet id.
   **Settings → Actions → General → Workflow permissions**: *Read and write*.
5. **Actions → Job alerts → Run workflow → `setup-sheet`**: creates the `Jobs`, `Resumes` and
   `Settings` tabs with their headers (it never touches a tab that already has data).
6. **Resumes**: upload them to your Google Drive and fill the `Resumes` tab, with the profiles each
   person follows (names from `profiles.yaml`; `python -m jobnoti validate` lists them).
7. **Claude**: in claude.ai **Settings → Connectors**, connect *Google Sheets* and *Google Drive*. Then
   create the scheduled task with the prompt in [`docs/rating-prompt.md`](docs/rating-prompt.md)
   (sheet id filled in), new session per run, those two connectors, schedule 2:13 PM and 9:13 PM
   Eastern (`CRON_TZ=America/New_York 13 14,21 * * *`; that file has the self-hosted schedule too). Claude can create it for you from a session
   in this repository: ask it to "create the rating scheduled task from docs/rating-prompt.md".
8. **First runs**: `test-webhook` (checks Discord), then `run` (seeds silently: the first read only
   records what is already posted; the sheet fills from the next read on). `notify-dry-run` prints
   what each person would get, sending nothing; `notify-ratings` can be started by hand any time; it
   never sends anyone a job twice.

### Things to know

- **Latency**: a posting reaches you up to ~12 h after it goes up plus ~2 h for rating and the
  notify run (twice-daily reads). A self-hosted runner brings it to the next digest, ~3 h.
- **Cost**: Actions ≈ 1,400-1,650 of the 2,000 free private minutes a month (the `Stats` tab tracks
  the real figure). The Claude task runs on your Claude plan: no API bill, but it counts toward the
  plan's usage limits (twice a day; resume summaries and 20-row chunks keep each run small).
- **Rating backlog**: each rating run takes up to 200 unrated rows, oldest first, in chunks of 20
  (progress is saved after each chunk); the rest wait for the next run. Rows still unrated after
  `rating_wait_hours` go out unscored rather than wait.
- **Watchdog**: the daily health alert says when jobs found over 12 h ago (`rating_alert_hours`) are
  still unrated (the task stopped, lost its connectors or hit the plan's limits), when more than
  200 rows wait (`rating_backlog_alert`), and which active people have no resume summary.
- **Weekly recap**: the first notify run after Sunday 3 PM ET (`recap_day`, `recap_time`) sends each
  person their best 5 jobs of the week (`recap_top`) with the counts: jobs sent, strong matches,
  companies, average score. `recap` (Run workflow) sends one now; `recap_day: ""` turns it off.
- **Archive**: notify runs move rows found over 60 days ago (`archive_after_days`; 0 = never) to tab
  `Archive`, copying before deleting, and never within 45 minutes of the rating task's last write
  (the task also finds rows by `job_key`, so moved rows cannot get the wrong scores). An archived
  posting is never added again.
- **Scores vary a little**: an LLM's scores are not exactly repeatable. The fixed rubric in the prompt
  keeps them comparable; `rating_status` and `notified` make each row rated once and each job sent
  once per person. To re-rate a row, clear its N cell (before the notify run, or it goes out unscored
  once it has waited `rating_wait_hours`).
- **Volume**: everyone gets every job of their profiles, so a broad profile ("Tech 115K+") can mean
  dozens of jobs per message. The ranking keeps the best on top; narrow the profiles in
  `profiles.yaml`, or lower `notify_list_max`, if it gets too long.
- **Two notify runs per slot** (GitHub's runners): each slot fires at both UTC hours (daylight
  saving). The first sends what is rated; the second sends only rows rated or found since (usually
  nothing). On a self-hosted runner each digest time is sent once (`digest_done` in the state).
- **GitHub schedule delays**: scheduled runs often start 10-40 minutes late, hence the hour of slack
  before the rating and the notify run. Each cron fires at both possible UTC hours (daylight saving);
  the one that is not due finds nothing to do.
- **Discord** still gets the daily health alert (`DISCORD_HEALTH_WEBHOOK_URL`, else the main webhook).
- **Size**: a sheet holds 10 million cells; 20 columns × ~100 rows a day lasts years, and the archive
  keeps the `Jobs` tab to about two months.
- **Privacy**: the sheet is readable by the service account, and the sheet and resumes by Claude
  through your connectors. Keep the repository private.

## Profiles (`profiles.yaml`)

Five settings, all optional. **A setting you leave out lets everything through**: no `salary` means a
$60k and a $160k job both pass (as long as the rest fits). A job that does not state something (no
pay listed, no location, no level in the title) also passes that setting, so nothing is lost for
missing data.

```yaml
profiles:
  - name: Virginia SWE
    titles: [Software]
    location: [VA]

  - name: Tech 115K+
    titles: [Software, Cybersecurity, IT]
    salary: 115k
    location: [US, Remote US]

  - name: Entry-level DMV, hybrid or remote      # more examples
    titles: [Software, "salesforce administrator"]
    location: [VA, DC, MD]
    workplace: [hybrid, remote]
    experience: [intern, junior, associate]
```

| Setting | What it does |
|---|---|
| `name` | shown in the alert footer (required, unique) |
| `titles` | title categories from `config.yaml` (`Software`, `Cybersecurity`, `IT`, `Data`) and/or words a title must contain (`"salesforce administrator"`) |
| `salary` | yearly USD minimum, `115000` or `115k`; hourly pay counts ×2080, monthly ×12. Jobs with no pay listed are still reported |
| `location` | states (`VA` or `Virginia`), cities (`Arlington, VA`, `Austin`), `US`, `Remote` (anywhere), `Remote US`, countries (`Canada`), or `/regex/` |
| `workplace` | any of `remote`, `hybrid`, `in-office` (or `onsite`) |
| `experience` | levels from the title (and years asked, when the title has none): `intern`, `junior` (entry, new grad, I), `associate`, `mid` (II), `senior` (Sr, III, lead), `staff` (principal), `manager` (director, VP). `above` = mid and over, `senior+` = senior and over |

Advanced settings (rarely needed): `title_include` / `title_exclude` (regexes), `companies` /
`exclude_companies` (whole words of the name: `capital` matches Capital One), `sectors` (from
`companies.yaml`), `exclude_locations`, `max_years`, `clearance` (`exclude` skips Secret / TS / TS-SCI /
polygraph jobs, `only` keeps just those), `salary_basis` (`mid` default: $100k–$130k counts as $115k;
`min`, `max`), `unknown_salary` / `unknown_location` / `unknown_workplace` (`include` default, or
`exclude`), `mention` (Discord user ids or `$SECRET_NAME`), `enabled: false`. The older names
(`categories`, `locations`, `min_salary`) still work.

How matching works:

- **Locations:** "McLean, VA", "Richmond VA", "VA-Springfield", "US-VA-Reston", "Tulsa, OK, US, 74101",
  "Arlington, Virginia", bare cities and counties ("Reston", "Fairfax County", ~1,000 US cities in
  `jobnoti/gazetteer.py`) and metros ("San Francisco Bay Area", "NYC") are all understood; "Toronto,
  ON, CA" is Canada, not California, and "Bengaluru" or "London" alone is abroad. A name shared by
  several states ("Arlington", "Springfield", bare "Washington" = DC or WA) matches each of them. A
  posting with several locations matches if any of them does.
- **Workplace** comes from the platform when it has a field for it (Ashby, Lever, SmartRecruiters,
  Eightfold, Comeet, Workable, Dayforce, JSON-LD), else from the location/title ("Remote (U.S.)",
  "(Hybrid)"), else from explicit description phrases ("this role is hybrid", "3 days a week in the office").
- **Salary, experience and clearance** are known only after the posting's description is read, so they
  are checked last. Roughly half of postings show no pay: `unknown_salary` decides whether to keep them.
- `python -m jobnoti validate` checks the files (typos get a "did you mean ...?") and describes each
  profile in plain English. `preview` ends with, per profile, how many postings matched and what
  filtered the rest (title, location, salary...), which shows which setting to loosen.

`config.yaml` holds the less-changed settings: the title categories (add your own; a pattern starting
with `!` excludes titles from that category only, and `tests/fixtures/titles_labelled.tsv`, ~300
hand-labelled real titles, is checked against them by the tests),
global title excludes, the skills list for the requirements line, schedules, and fetch limits.
`companies.yaml` lists the boards by Sector / Sub-sector (`enabled: false` pauses one); it was
generated from `data/companies_master.csv` by `python -m jobnoti gen-companies`.

## Commands

| Command | |
|---|---|
| `python -m jobnoti validate` | check the config files, describe each profile |
| `python -m jobnoti preview [--profile NAME] [--limit 5] [--only 'greenhouse/*']` | most recent matches right now; no state, nothing sent |
| `python -m jobnoti test-webhook` | send one sample alert |
| `python -m jobnoti run` | fetch the due boards, send new matches, save state (`state/state.json`) |
| `python -m jobnoti run --dry-run` | the same without sending or saving |
| `python -m jobnoti run --all-boards` | ignore the twice-daily schedule for one run |
| `python -m jobnoti setup-sheet` | create the jobs sheet's tabs and headers (needs `GOOGLE_SERVICE_ACCOUNT_JSON`, `JOB_SHEET_ID`) |
| `python -m jobnoti notify-ratings [--due-only --state state/state.json]` | send each person one Discord message with their new jobs, top 3 scores as cards (`--due-only`: only when a `digest_times` slot has passed since the last digest) |
| `python -m jobnoti notify-ratings --dry-run` | print what each person would get; nothing sent or written |
| `python -m jobnoti recap [--dry-run]` | send each person their weekly recap now (it also goes out by itself, `recap_day`) |
| `python -m jobnoti stats [--days 7] [--markdown]` | minutes this month, runs, finds, scores per person, from the `Stats` and `Jobs` tabs |
| `python -m jobnoti check` | test every board, report dead/empty/blocked ones |
| `python -m jobnoti check --companies data/candidates.yaml` | test boards from another file (candidate own-site boards) |
| `python -m jobnoti discover [--shard 1/2] [--only 'Name,Name']` | find job boards for CSV companies that have none: verifies CSV leads, looks the website up on Wikidata, crawls its careers pages for ~30 ATS signatures, probes Greenhouse/Lever/Ashby/SmartRecruiters/Workable slugs, and test-reads every candidate; writes `discover.json` |
| `python -m jobnoti discover-apply discover.json [...]` | write the verified boards into the CSV (Status `Confirmed`) and regenerate `companies.yaml` |
| `python -m jobnoti gen-companies` | rebuild `companies.yaml` from the CSV (overwrites hand edits) |

All of them except `gen-companies` and `discover-apply` can be started from **Actions → Job alerts →
Run workflow** (extra flags go in the `args` box; `check` and `discover` upload their reports as an
artifact). Most careers sites are only reachable from an open network, so run `discover` there.
Locally: `pip install -r requirements.txt` (Python 3.12), and set `DISCORD_WEBHOOK_URL` for `run`
(`delivery: discord`) or `GOOGLE_SERVICE_ACCOUNT_JSON` and `JOB_SHEET_ID` (`delivery: sheet`).

## How it works

**New postings.** Each job is keyed `ats/board#job_id` (on Workday the requisition number, e.g.
`R1006647-1`, so editing a posting's title or city does not announce it again; ids saved in the older
path format are converted on the next run). The state remembers every id seen per board;
an id not seen before is new. The first read of a board seeds it silently, except that a board added
to a running setup still announces postings with an exact posted time after the previous scheduled read
(what it would have sent had it been on the list; a bare date like "Posted 3 Days Ago" stays silent). A new posting is sent if
some profile matches, it is at most 14 days old (`max_age_days`, by its posted date, else when first
seen), and the same company + title + location was not sent in the last 30 days (`dedupe_days`; reposts
of the same job under a new id usually come back within 2-4 weeks).
Several new postings are sent oldest first, as messages of up to 10 cards (after at most
`batch_seconds`, 60), honouring Discord's 429 `retry_after`; a message Discord rejects outright is sent
again card by card, so only a bad card is dropped. A message that fails is kept in the state's outbox and resent first on the next runs (up to `send_retries` runs,
until it is older than `max_age_days`, or at once dropped if Discord rejects the message itself);
after 3 failures in a row the rest of the run is queued without trying. A matching posting whose
detail page fails to load is retried on the next runs (`detail_retries`, default 3; running out of
time does not count) before it is matched on its listing data alone, so a timeout never filters it
out for good. `posted_at` and `first_seen` (written once) are kept per matched posting.

**Errors never close jobs.** A failed fetch, a bot challenge or a sudden empty listing leaves the
board's ids untouched; ids are forgotten 30 days after they stop appearing in a successful listing,
so a posting that blinks out is not announced twice. A board answering 404 for at least 3 runs and
72 hours (`gone_after_runs`, `gone_after_hours`) is then read once a day; an unexpected answer (a
maintenance page, a changed response) is an error, retried next run, never "gone". A board whose
scheduled read failed is retried on the next run rather than at its next scheduled time, except when
the site blocked the runner (`blocked`), which waits for the next scheduled time. A posting that
breaks the matching code is logged and skipped; the rest of the run carries on.

**Crash-safe.** The state is saved during the run (every `checkpoint_seconds`, and about 10 s after
alerts go out), so a run killed by the job timeout or a crash resumes where the last save was: a
message is written to the outbox before it is sent and removed once Discord takes it, and a posting
whose detail page is being fetched stays in the retry queue until it is matched. At most the one
message in flight when the run died can be sent twice. Once the run's time budget is used up, no new
detail page is requested; those postings wait for the next run.

**Health alert.** At most once a day, and only when something is wrong, one message (pinging nobody)
lists platforms where most boards failed this run (e.g. Workday blocking the runner), boards failing
for 3+ days (`health_board_days`), and alerts Discord kept refusing. `health_alert: false` turns it off.

**Schedule.** As configured now, **every** board is read twice a day, the first run after **1 PM** and
after **8 PM** Eastern (`platforms: ["*"]`), and the workflow fires only around those times (one run at
a time), to fit a private repository's free minutes (*Running it for free*, option 3). Earlier setup,
for a public repository: the workflow ran hourly at :17 and only Workday (430 boards), Eightfold (22)
and Workable (6), which rate-limit or block frequent clients, were on the twice-daily schedule. Each read reports everything since the previous read, a
skipped or out-of-time run is caught up by the next one, and the times are in `config.yaml`
`schedules`. They were chosen from 4,940 exact publish times (305 companies, last 60 days): postings
go live mostly 10 AM–7 PM Eastern, peaking noon–4 PM, and 1 PM + 8 PM gives an average wait of about
5 hours versus 6.2 for 9 AM + 5 PM. (Those three platforms publish only dates, so their own hours
could not be measured.)

With hourly runs and `quick_check: [workday]` (off now: there is no run in between), every hourly run
between those two reads also gives each Workday board a **quick check**: the first
page (20 newest postings) of each career site, about one request per board. New postings on it are
announced within about an hour instead of up to 17. A quick check never counts as the scheduled read
and never marks a board; if Workday blocks one, the rest are skipped for that run (`quick_check` under
`schedules` in `config.yaml`; remove `workday` from it to turn this off).

**Speed.** Measured on the 315 Greenhouse/Ashby/Lever/SmartRecruiters boards: the first run reads
197 MB; every later hourly run about **6 MB in under a minute**, because:

- each board is handled as soon as its listing arrives: its new postings' detail pages are fetched,
  matched and sent while other boards are still being read, so an alert does not wait for the run;
- platforms that rate-limit hard (Workday, Eightfold, Workable: `platform_workers`) are read in lanes
  of their own, so their pacing never holds up the other platforms' boards;

- listings are requested with their ETag and unchanged boards answer `304 Not Modified` (no body);
  Lever, which lists in no fixed order, keeps an ETag per page and skips unchanged pages;
- Greenhouse is listed without descriptions (35 MB → 2.9 MB for SpaceX alone) and only matching
  postings' pages are fetched;
- platforms that list newest-first (SmartRecruiters, Oracle, Workday, and Eightfold boards proven to
  list newest first by a weekly probe) stop paging at a page of postings already seen;
- details (description, exact date, pay) are fetched only for new postings some profile could still
  want after checking title, company, location and workplace;
- requests are paced per platform (Workday 0.5 s, Eightfold 1.5 s, Workable 3 s apart), Workday site
  names and Eightfold domains are cached, and at most 4 requests per host run in parallel.

## Platforms

| Platform | Boards | Listing | Details for matches |
|---|---:|---|---|
| greenhouse | 205 | `boards-api.greenhouse.io/v1/boards/{slug}/jobs` (ETag) | `/jobs/{id}?pay_transparency=true` |
| ashby | 68 | `api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true` (ETag) | not needed |
| lever | 21 | `api.lever.co/v0/postings/{slug}?mode=json`, 100 per page (ETag per page) | not needed |
| smartrecruiters | 23 | `api.smartrecruiters.com/v1/companies/{slug}/postings` (newest first, ETag) | `/postings/{id}` |
| workable | 6 | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true` (ETag) | not needed |
| workday | 430 | robots.txt → sites; `POST /wday/cxs/{tenant}/{site}/jobs`, 20 per page | `/wday/cxs/{tenant}/{site}{path}` |
| phenom | 38 | `POST https://{host}/widgets` (refineSearch) | job page JSON-LD |
| jibe | 35 | `https://{host}/api/jobs?page=N&limit=100` | not needed |
| eightfold | 22 | `{slug}.eightfold.ai/api/apply/v2/jobs?domain=…`, 10 per page | `/api/apply/v2/jobs/{id}` |
| icims | 23 | `{portal}.icims.com/sitemap.xml` (one request) | job page JSON-LD |
| successfactors | 19 | `https://{host}/sitemap.xml` (Google Jobs RSS) | job page `datePosted` if the feed has none |
| taleo | 10 | `/careersection/rest/jobboard/searchjobs` | `jobdetail.ftl` |
| dayforce, comeet, oraclecloud, bamboohr, recruitee, breezy, cornerstone | 1–4 each | ported from open-jobs | where needed |
| amazon | 1 | `amazon.jobs/en/search.json?sort=recent`, 100 per page, newest first | not needed |
| apple | 1 | `jobs.apple.com/api/v1/search` (CSRF token first), newest first | `/api/v1/jobDetails/{id}` |
| google | 1 | careers results page data (`ds:1`), `sort_by=date` | job page |
| radancy (TalentBrew) | own hosts | `https://{host}/search-jobs/results`, 100 per page | job page JSON-LD |
| avature | own hosts | `https://{host}/{portal}/SearchJobs`, 50 per page (portal found from the site's links) | job page |
| usajobs | 9 agencies | `data.usajobs.gov/api/search` (needs a free key: `USAJOBS_API_KEY` + `USAJOBS_EMAIL` secrets; without one these boards read as empty) | not needed |

Fetchers are ported from [open-jobs](https://github.com/elliottdehn/open-jobs) and
[job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator), taking the cheaper
method where they differ.

## Running it for free

**Current setup: option 4, in Docker on a home server** ([`docs/self-hosting.md`](docs/self-hosting.md)).
The options below are kept for reference.

Everything here costs nothing. What decides the setup is Workday: its Cloudflare may block GitHub's
runners (job-board-aggregator reports challenges for most of their requests since 2026-11-16), and
whether it does for you shows on the first real run.

**Current setup (December 2026): GitHub's runners, and Workday blocks them.** The workflow runs on
GitHub-hosted runners for now. A `check` on a GitHub runner on Dec 9, 2026 confirmed what
job-board-aggregator reported: Workday's Cloudflare answered **394 of the 430 Workday boards** with a
bot challenge (HTTP 429), among them Capital One, Booz Allen, Leidos, CACI, Northrop, RTX, GDIT, Cisco
and Nvidia. Every other platform read normally (475 boards, ~170,000 postings). The run copes (after 5
blocked boards in a row the rest of Workday is skipped for that run, so it costs almost nothing), but
**Workday jobs only arrive once the runs move to a machine at home** with option 2. A Mac left on
24/7 works the same as a home-lab server: Settings → Actions → Runners → New self-hosted runner →
macOS, add the label `job-noti`, `./svc.sh install && ./svc.sh start`, Python 3.10+ (python.org or
Homebrew), and in System Settings → Energy turn on "Prevent automatic sleeping"; then set the
`RUNNER_LABEL` variable to `job-noti`. Nothing else changes.

**1. Public repository + GitHub-hosted runners.** Public repositories get unlimited free Actions
minutes, so hourly runs cost nothing: set `RUNNER_LABEL` = `ubuntu-latest` (the hourly cron then
runs on GitHub's runners) and `quick_check_on_github_hosted: true` for hourly Workday first pages. If
Workday blocks the runner, the run notices: after 5 Workday boards in a row answer with a bot
challenge, its other boards are skipped for that run (`blocked_platform_limit`), so a block costs
about 5 requests per run instead of 430, and every other platform carries on as usual. The run log
then says "skipped (platform blocking the runner)", `check` lists the boards as `blocked`, and the
daily health alert says so. Then switch to option 2. Trade-off: `profiles.yaml` and the `state`
branch (which companies and postings you follow) are public; the webhook URL and user ids are not,
they are secrets.

**2. Self-hosted runner (e.g. a home lab): free, unlimited, and the fix when Workday blocks GitHub.**
The same workflow runs on a machine of yours that stays on (a home-lab server, a mini PC, a Raspberry
Pi), from your home address (which Workday does not block), every hour, with no minute limit.

1. **Settings → Actions → Runners → New self-hosted runner**: pick Linux, run the commands shown
   there on the machine, and when `config.sh` asks for labels add `job-noti`. Install it as a service
   so it survives reboots: `sudo ./svc.sh install && sudo ./svc.sh start`.
2. Python 3.10+ with venv on the machine (Debian/Ubuntu: `sudo apt install python3 python3-venv`).
   The workflow keeps a virtualenv in `~/.job-noti`, rebuilt only when `requirements.txt` changes.
3. **Settings → Secrets and variables → Actions → Variables**: `RUNNER_LABEL` = `job-noti`. From the
   next hour the hourly cron runs there and the GitHub-hosted crons are skipped (costing nothing);
   delete the variable to go back to GitHub's runners.
4. Move the Claude rating task to the self-hosted schedule in `docs/rating-prompt.md`.

Hourly runs read the fast platforms (Greenhouse, Lever, Ashby, …) every hour, Workday's first pages
every hour, every Workday/Eightfold/Workable board in full at 1 PM and 8 PM, and send the digests at
`digest_times`.

While the machine is off, runs wait for it (and are dropped after a day); the next run catches up,
since each read reports everything since the previous one. The workflow only runs on its schedule
and when you start it, never on pull requests, so strangers cannot run code on your machine through
it; on a public repository still keep *Settings → Actions → General* requiring approval before fork
pull request workflows run for outside contributors (the strictest option), or make the repository private.

**3. Private repository + GitHub-hosted runners: the default without `RUNNER_LABEL`.** Keeps your
profiles private; the Free plan includes 2,000 Actions minutes a month (each job rounded up to the
minute; check your plan). So the workflow reads only around 1 PM and 8 PM Eastern (every board is
due then: the fast platforms because they are read each run, Workday/Eightfold/Workable by
`schedules.twice_daily`; no quick checks, `quick_check_on_github_hosted: false`):

| Job | Runs a day | Minutes each | Per day |
|---|---|---|---|
| Read every board (Workday ~430 boards at 0.5 s pacing, plus up to 100 deep reads) | 2 | ~15-25 | 30-50 |
| The same cron at the other UTC hour (daylight saving), not due: nothing to read | 2 | ~1 | 2 |
| `notify-ratings` (both UTC hours of ~3 PM and ~10 PM) | 4 | ~1 | 4 |

About **45-55 minutes a day, ~1,400-1,650 a month** (estimate; **Settings → Billing** shows the real
figure). If it runs close to 2,000, set `workday_deep_reads_per_run: 50` first. A read that runs out
of time (`run_budget_minutes`) leaves the rest due for the next read. If Workday blocks
GitHub's runners, the cutoff of option 1 applies (cheap), but Workday jobs then only come back with
option 2. Hourly reads on GitHub's runners (`RUNNER_LABEL` = `ubuntu-latest`) would
cost about 4,000-5,000 minutes a month. (Private + option 2 has no minute limit.)

**4. No GitHub Actions: a scheduled job on your own machine.** The program runs anywhere with Python
3.12; the state then stays in `state/state.json` on that machine instead of the `state` branch.

```bash
pip install -r requirements.txt
```

Put the secrets in a file only you can read (`chmod 600 ~/.job-noti.env`), with lines like
`export DISCORD_WEBHOOK_URL=...`, then add an hourly entry with `crontab -e`:

```
17 * * * * cd ~/job-noti && . ~/.job-noti.env && python3 -m jobnoti run >> ~/job-noti.log 2>&1
```

Pull the repository now and then for updates. On Windows, Task Scheduler does the same.

## Known limitations

- **Workday blocks GitHub's runners** (394 of 430 boards on Dec 9, 2026): see *Running it for free*. Blocked boards are reported as
  `blocked`, never as closed jobs.
- **Workday paging stops early:** after 3 consecutive pages (60 postings) all older than 15 days, or
  1 page all already seen (`workday_known_stop_pages`). Its order is newest-first but not strictly (7
  out-of-order steps in 440 sampled Cisco postings), so each tenant also gets a deep read down to the
  age cutoff about every 2 days (`workday_deep_reads_per_run`); `workday_early_stop_pages: 0` reads everything.
- Eightfold and Workable alert up to ~7 h (daytime) or ~17 h (overnight) after a posting goes up;
  Workday about an hour, through its quick checks, unless they are blocked.
- **Phenom** ignores sort requests and lists in no date order, so its boards are read in full each
  run (a few requests each).
- **Comeet** has no publish date (first seen is used) and needs the company uid (`comeet/<name>/<uid>`);
  the CSV's two Comeet companies' uids come from open-jobs.
- Non-USD pay is shown but never passes `min_salary` (no exchange rates are guessed).
- GitHub may delay scheduled runs, and disables schedules in public repos after 60 days without
  repository activity (re-enable in the Actions tab).
- **Actions minutes on a private repository**: ~1,400-1,650 a month on GitHub's runners as
  configured (the `Stats` tab and `stats` command track it); none on a self-hosted runner.

## Tests

```bash
python -m unittest discover -s tests
```

Fetcher tests replay responses recorded from the live endpoints (`tests/fixtures`) through the real
HTTP layer; the others cover profiles, locations, workplace, dates, salary, requirements, summaries,
new-posting detection, ETag/304 handling, schedules, state, and the Discord payload.

## Verification notes (2026-11-30)

Checked live from a sandbox that could reach the shared APIs plus a few boards per other platform
(338 of 911 boards): 318 worked. Not confirmed live: Workable (the sandbox IP was blocked; its test
fixture is synthetic, shaped after open-jobs), Taleo, Recruitee, Breezy, Cornerstone. Findings:
dead `greenhouse/thoughtworks`, `greenhouse/allencontrolsystems`, `smartrecruiters/Sandisk`,
`dayforce/avidxchange`; empty `greenhouse/eventbriteinc`, `smartrecruiters/Shopify`,
`smartrecruiters/Cyberark1`, `smartrecruiters/biogen`, `lever/sophos`, `lever/shieldai`,
`workable/terranorbital`, `dayforce/mufg`; `taleo/zionsbancorp` redirects to a SelectMinds site
(not Taleo); `eightfold/netflix` redirects to explore.jobs.netflix.net (followed to find its domain).
Run `check` in GitHub Actions for the full picture.
