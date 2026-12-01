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

The summary and requirements come from the description by regex (no AI): boilerplate (About us,
Benefits, EEO) is skipped, the summary is the first sentence about the role, and the requirements
line holds years of experience, up to 4 skills, degree and clearance. Salary comes from the
platform's pay fields when it has them, else from the description.

## Quick start

1. **Discord webhook:** channel **Settings → Integrations → Webhooks → New Webhook → Copy URL**.
   Your user id: **User Settings → Advanced → Developer Mode**, then right-click yourself → **Copy User ID**.
2. **GitHub secrets** (repo **Settings → Secrets and variables → Actions**): `DISCORD_WEBHOOK_URL`, and
   `DISCORD_USER_IDS` (comma-separated ids to ping by default). Optional: `DISCORD_HEALTH_WEBHOOK_URL`, a
   second webhook (e.g. a status channel) for the daily health alert; without it that goes to the main one.
3. **Settings → Actions → General → Workflow permissions:** *Read and write* (state is saved to a `state` branch).
4. Edit **`profiles.yaml`** (below). In **Actions → Job alerts → Run workflow**, run `test-webhook`
   (one sample alert), then `preview` (what your profiles match right now, nothing sent).
5. Run `run` once. The first run **seeds** every board silently (records what is already open);
   from the next hourly run on, only new postings are announced.
6. Check that run's log for Workday: if it says "skipped (platform blocking the runner)", Workday blocks
   GitHub's runners; *Running it for free* (below) has the free fix, and the other options.

## Profiles (`profiles.yaml`)

```yaml
profiles:
  - name: Virginia SWE
    categories: [Software]
    title_include: ['software (engineer|developer|development)', '\b(back[- ]?end|front[- ]?end|full[- ]?stack)\b']
    locations: [VA]

  - name: Tech 115K+
    categories: [Software, Cybersecurity, IT]
    min_salary: 115k
    unknown_salary: exclude

  - name: Remote entry-level, no clearance        # more examples
    locations: [Remote US]
    workplace: [remote]
    max_years: 2
    clearance: exclude
    title_exclude: ['senior|staff|principal|lead|manager|director']
    mention: ['$DISCORD_USER_IDS_FRIEND']
```

| Setting | What it does |
|---|---|
| `name` | shown in the alert footer (required, unique) |
| `categories` | title categories from `config.yaml`: `Software`, `Cybersecurity`, `IT`, `Data` (data/ML/research scientists, data analysts, analytics, BI) (default: all) |
| `title_include` / `title_exclude` | regexes; the title must match one / must match none |
| `companies` / `exclude_companies` | company names; whole words of the name are enough (`capital` matches Capital One, `ge` does not match Edgewater) |
| `sectors` | sector or sub-sector names from `companies.yaml` (e.g. `Financial Services`) |
| `locations` | any of: a state (`VA`, `Virginia`), `US`, `Remote` (remote anywhere), `Remote US`, a city or country (`Arlington, VA`, `Austin`, `Canada`), or `/regex/` |
| `exclude_locations` | same kinds; drops those locations (a posting with no location left is dropped) |
| `workplace` | any of `remote`, `hybrid`, `onsite` |
| `min_salary` | yearly USD, `115000` or `115k`; hourly pay counts ×2080, monthly ×12 |
| `salary_basis` | which part of a range must reach `min_salary`: `mid` (default: $100k–$130k counts as $115k), `min`, `max` |
| `max_years` | skip postings asking for more years of experience |
| `clearance` | `exclude`: skip jobs needing Secret / Top Secret / TS-SCI / polygraph; `only`: just those (Public Trust is not counted) |
| `unknown_location` / `unknown_workplace` / `unknown_salary` | `include` (default) or `exclude` a posting that does not state it |
| `mention` | who this profile pings: user ids, or `$NAME` of an env var / secret holding ids (add `NAME: ${{ secrets.NAME }}` to the workflow's Run step) |
| `enabled` | `false` pauses the profile |

How matching works:

- **Locations:** "McLean, VA", "US-VA-Reston", "Tulsa, OK, US, 74101", "Arlington, Virginia" and
  major metros ("San Francisco Bay Area", "NYC") are all understood; "Toronto, ON, CA" is Canada,
  not California. A posting with several locations matches if any of them does.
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
| `python -m jobnoti check` | test every board, report dead/empty/blocked ones |
| `python -m jobnoti gen-companies` | rebuild `companies.yaml` from the CSV (overwrites hand edits) |

All of them except `gen-companies` can be started from **Actions → Job alerts → Run workflow**.
Locally: `pip install -r requirements.txt` (Python 3.12), and set `DISCORD_WEBHOOK_URL` for `run`.

## How it works

**New postings.** Each job is keyed `ats/board#job_id` (on Workday the requisition number, e.g.
`R1006647-1`, so editing a posting's title or city does not announce it again; ids saved in the older
path format are converted on the next run). The state remembers every id seen per board;
an id not seen before is new. The first read of a board seeds it silently. A new posting is sent if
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

**Schedule.** The workflow runs hourly at :17 (one run at a time). Workday (430 boards), Eightfold
(22) and Workable (6) rate-limit or block frequent clients, so they are read twice a day: the first run
after **1 PM** and after **8 PM** Eastern. Each read reports everything since the previous read, a
skipped or out-of-time run is caught up by the next one, and the times are in `config.yaml`
`schedules`. They were chosen from 4,940 exact publish times (305 companies, last 60 days): postings
go live mostly 10 AM–7 PM Eastern, peaking noon–4 PM, and 1 PM + 8 PM gives an average wait of about
5 hours versus 6.2 for 9 AM + 5 PM. (Those three platforms publish only dates, so their own hours
could not be measured.)

Between those two reads, every hourly run also gives each Workday board a **quick check**: the first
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

Fetchers are ported from [open-jobs](https://github.com/elliottdehn/open-jobs) and
[job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator), taking the cheaper
method where they differ.

## Running it for free

Everything here costs nothing. What decides the setup is Workday: its Cloudflare may block GitHub's
runners (job-board-aggregator reports challenges for most of their requests since 2026-11-16), and
whether it does for you shows on the first real run.

**1. Public repository + GitHub-hosted runners: the default, nothing to set up.** Public repositories
get unlimited free Actions minutes, so the hourly runs with Workday quick checks cost nothing. If
Workday blocks the runner, the run notices: after 5 Workday boards in a row answer with a bot
challenge, its other boards are skipped for that run (`blocked_platform_limit`), so a block costs
about 5 requests per run instead of 430, and every other platform carries on as usual. The run log
then says "skipped (platform blocking the runner)", `check` lists the boards as `blocked`, and the
daily health alert says so. Then switch to option 2. Trade-off: `profiles.yaml` and the `state`
branch (which companies and postings you follow) are public; the webhook URL and user ids are not,
they are secrets.

**2. Self-hosted runner: free, and the fix when Workday blocks GitHub.** The same workflow runs on a
computer of yours that stays on (a desktop, an old laptop, a Raspberry Pi), from your home address,
which Workday does not block, and its minutes are free on public and private repositories alike.

1. **Settings → Actions → Runners → New self-hosted runner**, pick the machine's OS and run the
   commands shown there; then install it as a service so it survives reboots (Linux/macOS:
   `sudo ./svc.sh install && sudo ./svc.sh start`).
2. Make Python 3.12 available on it (`actions/setup-python` installs it on most Linux/macOS/Windows
   machines; otherwise install it yourself).
3. Add the repository variable **Settings → Secrets and variables → Actions → Variables**
   `RUNNER_LABEL` = `self-hosted`. Delete the variable to go back to GitHub's runners.

While the machine is off, runs wait for it (and are dropped after a day); the next run catches up,
since each read reports everything since the previous one. The workflow only runs on its schedule
and when you start it, never on pull requests, so strangers cannot run code on your machine through
it; on a public repository still keep *Settings → Actions → General* requiring approval before fork
pull request workflows run for outside contributors (the strictest option), or make the repository private.

**3. Private repository + GitHub-hosted runners.** Keeps your profiles private, but the Free plan
includes 2,000 Actions minutes a month (each job rounded up to the minute; check your plan).
Estimated use as configured: an hourly run is ~1 minute of setup, ~1-2 minutes for the ~480
non-Workday boards and ~4 minutes of Workday quick checks, and the 1 PM / 8 PM runs take ~10-20
minutes: roughly **4,000-5,000 minutes a month**, over the limit. To fit: remove `workday` from
`quick_check` in `config.yaml` and run every 2 hours (`cron: "17 */2 * * *"` in the workflow), about
1,500-2,000 minutes; Workday then alerts only twice a day. Workday blocking applies as in option 1.
**Settings → Billing** shows the real figure. (Private + option 2 has no minute limit.)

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

- **Workday may block GitHub's runners**: see *Running it for free*. Blocked boards are reported as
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
- **Actions minutes on a private repository**: about 4,000-5,000 a month as configured, over the
  Free plan's 2,000; see *Running it for free*, option 3.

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
