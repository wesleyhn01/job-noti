# job-noti

Watches company job boards, finds **new** postings whose titles match your target roles
(Software, Cybersecurity, IT), and sends **one Discord message per posting** to a webhook.

```
**Software Engineer**                                   <- embed title, links to the posting
Capital One
Builds and maintains cloud-based payment APIs for the card platform.
Requirements: 3+ yrs · Python, AWS · BS in CS · Secret clearance
Salary: $120k–$150k/yr                                  <- omitted when unknown
Posted: Nov 28, 2026 9:14 AM ET · 2 days ago
McLean, VA · Software                                   <- embed footer (location · category)
@user1 @user2                                           <- message content, so they ping
```

- Summary and requirements are extracted from the description with plain regex (no AI): HTML is
  stripped, boilerplate sections (About us, Benefits, EEO, pay transparency) are skipped, the summary
  is the first meaningful sentence of the role description (≤200 chars), and the requirements line
  (≤150 chars) holds years of experience, up to 4 skills from `config.yaml`, degree, and clearance.
- Salary comes from structured fields first (Greenhouse `pay_input_ranges`, Lever `salaryRange`,
  Ashby `compensation`, JSON-LD `baseSalary`, Jibe salary fields), else from a regex on the description.
- Dates are shown in `America/New_York`. A source that gives only a date is shown without a time.

## Setup (GitHub Actions)

1. Push this repository to GitHub (the workflow runs from the default branch).
2. Create a Discord webhook: channel **Settings → Integrations → Webhooks → New Webhook → Copy URL**.
3. Get the Discord user ids to ping: **User Settings → Advanced → Developer Mode**, then right-click a
   user → **Copy User ID**.
4. In the GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**:
   - `DISCORD_WEBHOOK_URL`: the webhook URL
   - `DISCORD_USER_IDS`: comma-separated ids, e.g. `123456789012345678,234567890123456789`
     (overrides `mention_user_ids` in `config.yaml`; leave unset to use the config list)
5. **Settings → Actions → General → Workflow permissions**: *Read and write permissions* (the run
   pushes its state to the `state` branch).
6. **Actions → Job alerts → Run workflow** with `command: check` to test every board (report in the
   run summary and as an artifact), then once with `command: run`.

The first `run` **seeds** every board silently (records what is already open, sends nothing).
From the next hourly run on, only postings that appear afterwards are announced. A board added to
`companies.yaml` later is seeded on its first run the same way.

The workflow runs hourly at :17, never overlaps itself (`concurrency: job-alerts`), stops starting
new requests after 45 minutes, and keeps its state in `state.json` on the `state` branch as a single
commit that is replaced on each run. Without `DISCORD_WEBHOOK_URL` it skips with a warning and
leaves the state alone. Secrets are only read from the environment and never printed: error
messages never include the webhook URL, and `--dry-run` shows mentions as `@user1 @user2`.

## Polling schedule

| Boards | When they are read |
|---|---|
| Workday (430), Eightfold (22), Workable (6) | twice a day: the first run after **1:00 PM** and after **8:00 PM** Eastern (EST/EDT) |
| everything else (453 boards) | every hourly run |

These three platforms rate-limit or block clients that poll them often, so reading them twice a day
instead of 24 times cuts their traffic by about 90%. With the hourly cron at :17 they are normally read
at 1:17 PM and 8:17 PM. Each read reports **everything that appeared since the previous read**: new
postings are found by comparing the board's job ids with the ids already seen, not by a time window,
so the 1 PM read covers 8 PM–1 PM and the 8 PM read covers 1 PM–8 PM. The rule for when to read is
"not read since the latest 13:00 / 20:00", which means:

- a run GitHub delays or skips is caught up by the next one;
- a board the run ran out of time for (45-minute budget) is not marked read, so the next hourly run
  continues where it stopped;
- a board never read before is read straight away (to seed it).

**Why 1 PM and 8 PM.** Exact publish times from the boards whose platforms report one (Greenhouse,
Lever, Ashby, SmartRecruiters, Jibe: 4,940 title-matching postings from the last 60 days at 305
companies, Nov 2026) show postings going live mostly 10 AM–7 PM Eastern, peaking noon–4 PM (US West
Coast mornings and middays); only ~18% go live between 5 PM and 9 AM. Waiting time from going live
to the alert:

| Read times (Eastern) | Average wait | Median | Alerted within 4 h |
|---|---|---|---|
| 9:17 AM + 5:17 PM | 6.2 h | 4.9 h | 40% |
| **1:17 PM + 8:17 PM** | **4.8–5.0 h** | **3.8–4.1 h** | **49–53%** |
| 2:17 PM + 9:17 PM (lowest average) | 4.7–5.0 h | 4.0–4.2 h | 48–50% |
| 12:17 PM + 6:17 PM (both in business hours) | 5.7–6.0 h | 3.8–4.0 h | 50–53% |

(Ranges: per posting, and with every company weighted equally.) Workday, Eightfold and Workable
themselves only publish a date, not a time, so their hours could not be measured; their companies
are assumed to post on the same working-day rhythm.

Change the times or platforms under `schedules` in `config.yaml`. One board can be moved with
`schedule: every_run` or `schedule: twice_daily` on its `companies.yaml` entry. To read everything
now, use **Run workflow** with *all_boards* ticked, or `run --all-boards` locally.

Further measures for those platforms:

- **Pacing:** a minimum gap between requests to each platform (`pacing`: Workday 0.5 s, Eightfold
  1.5 s, Workable 3 s), plus at most 2 / 1 / 1 requests in flight. The bot stays under their limits
  instead of hitting a 429 and backing off.
- **Discovery is cached in the state:** Workday career-site names (a robots.txt request per tenant,
  refreshed weekly or when a site stops answering) and Eightfold company domains. That saves
  ~430 requests per Workday poll.
- **Your own runner:** Workday's Cloudflare challenges most requests from GitHub's data-center IPs.
  If `check` on GitHub shows Workday boards as `blocked`, run the workflow on a machine you own,
  whose home or office IP is treated like a normal visitor's:
  1. **Settings → Actions → Runners → New self-hosted runner** and follow the commands on that page
     on the machine (Linux, macOS or Windows, with Python 3.12, or let `setup-python` install it).
     Run it as a service so it survives reboots (`sudo ./svc.sh install && sudo ./svc.sh start` on Linux).
  2. **Settings → Secrets and variables → Actions → Variables → New repository variable**:
     `RUNNER_LABEL` = `self-hosted`. The workflow then runs there; delete the variable to go back.

  A self-hosted runner on a **public** repository can be made to run code from other people's pull
  requests. Keep the repository private if you add one, or leave *Require approval for all outside
  collaborators* on (Settings → Actions → General).

## Running locally

```bash
python3.12 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

```bash
python -m jobnoti check                                  # test every board, report dead/empty/failing ones
```

```bash
python -m jobnoti run --dry-run                          # print notifications instead of sending; state not saved
```

```bash
python -m jobnoti run --dry-run --all-boards             # same, ignoring the twice-daily schedule
```

```bash
python -m jobnoti run --dry-run --no-seed --limit 3 --only 'greenhouse/*'   # preview with no saved state
```

```bash
DISCORD_WEBHOOK_URL=... DISCORD_USER_IDS=... python -m jobnoti run   # send for real, state in state/state.json
```

```bash
python -m jobnoti gen-companies                          # rebuild companies.yaml from data/companies_master.csv
```

`--only` takes comma-separated globs on `ats/board` or a platform name (`--only 'workday/*,lever'`).

## Configuration

- **`companies.yaml`**: the boards, grouped by Sector / Sub-sector, for hand editing. Each entry has a
  `company` (shown in alerts) and a `board` (`ats/board-id`); `enabled: false` pauses one. It was
  generated from `data/companies_master.csv` (rows whose `companies.yaml entry` is filled and whose
  Status is `Live (jobs on Nov 29)` or `Confirmed`: 911 boards). Regenerating overwrites hand edits.
- **`config.yaml`**: the three title-filter regex lists (`title_filters`: Software, Cybersecurity, IT),
  `title_exclude`, optional `location_include` / `location_exclude`, the skills list, `max_age_days`
  (14), `dedupe_days` (7), time zone, mention ids, and fetch limits.

## How new postings are found

- Every job is keyed `ats/board#job_id`. The state keeps, per board, every id seen in its listing
  (with the last date it was seen), and for each title-matching new posting a record with
  `first_seen` (written once), `posted_at`, and what happened to it (notified, old, duplicate...).
- A posting is new when its id is not in the board's seen set. It is announced if its title matches
  a category and no exclude pattern, its location passes the optional filter, it is at most 14 days
  old, and the same company + title + location was not announced in the last 7 days.
- `posted_at` comes from: Greenhouse `first_published`, Lever `createdAt`, Ashby `publishedAt`,
  SmartRecruiters `releasedDate`, Workable `published_on`, Workday detail `startDate`, JSON-LD
  `datePosted` (iCIMS, Breezy), Jibe `posted_date`, Phenom `postedDate`, Oracle `PostedDate`,
  Eightfold `t_create`, SuccessFactors `pubDate` or the job page's `datePosted`, else `first_seen`.
- Job details (description, exact date, pay) are fetched **only** for new postings whose title
  matches, and only on platforms whose listing lacks them.
- **An error is never read as jobs closing.** A failed fetch, a bot challenge, or a sudden empty
  listing leaves the board's seen ids untouched. Ids are forgotten only 30 days after they stopped
  appearing in a successful listing, so a posting that blinks out for a run is not announced twice.
- HTTP 404 on a board marks it *gone*; after 3 gone runs in a row it is retried weekly. `check`
  always tests it.
- If several postings are new at once they are sent oldest first, and Discord 429 responses are
  honoured (`retry_after`, plus the `X-RateLimit-*` bucket headers). A message that fails to send is
  retried on the next run.

## Fetching

Each board is one task in a thread pool; requests to the same host are capped at 4 in flight, with
lower caps and a minimum gap between requests for host groups that share one rate limit (all Workday
tenants, Eightfold, Workable). 429 and 5xx
are retried with `Retry-After` or exponential backoff; Cloudflare challenges are not retried.

| Platform | Boards | Listing endpoint | Details for matches |
|---|---:|---|---|
| greenhouse | 205 | `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true&pay_transparency=true` | not needed |
| ashby | 68 | `api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true` | not needed |
| lever | 21 | `api.lever.co/v0/postings/{slug}?mode=json` (paged by 100) | not needed |
| smartrecruiters | 23 | `api.smartrecruiters.com/v1/companies/{slug}/postings` | `/postings/{id}` |
| workable | 6 | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true` | not needed |
| workday | 430 | robots.txt → sites; `POST /wday/cxs/{tenant}/{site}/jobs` (20 per page) | `GET /wday/cxs/{tenant}/{site}{path}` |
| phenom | 38 | `POST https://{host}/widgets` (refineSearch) | job page JSON-LD |
| jibe | 35 | `https://{host}/api/jobs?page=N&limit=100` | not needed |
| eightfold | 22 | `{slug}.eightfold.ai/api/apply/v2/jobs?domain=…` (10 per page), PCSX fallback | `/api/apply/v2/jobs/{id}` |
| icims | 23 | `{portal}.icims.com/sitemap.xml` (search pages as fallback) | job page JSON-LD |
| successfactors | 19 | `https://{host}/sitemap.xml` (Google Jobs RSS) | job page `datePosted` if the feed has no date |
| taleo | 10 | `/careersection/rest/jobboard/searchjobs` | `jobdetail.ftl` state blob |
| dayforce | 4 | `jobs.dayforcehcm.com/api/geo/{ns}/jobposting/search` | not needed |
| comeet | 2 | `comeet.co/careers-api/2.0/company/{uid}/positions` | not needed |
| oraclecloud | 1 | `recruitingCEJobRequisitions` (newest first, stops at the age cutoff) | `recruitingCEJobRequisitionDetails` |
| bamboohr, recruitee, breezy, cornerstone | 1 each | ported from open-jobs | where needed |

Fetchers are ported from [open-jobs](https://github.com/elliottdehn/open-jobs) (`backend/src/ats/*.ts`)
and [job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator)
(`scripts/scraper.py`), taking the cheaper method where they differ: iCIMS lists from the sitemap
(one request instead of ~30 search pages) and takes title/date/description from the posting's
JSON-LD; Phenom detail uses JSON-LD instead of the `phApp.ddo` blob; Oracle pages newest-first and
stops at the age cutoff.

## Known limitations

- **Workday (430 boards) is the fragile part.** All tenants share one Cloudflare zone that rate-limits
  per client IP (HTTP 429 after a handful of quick requests) and, after sustained traffic, answers
  with a Cloudflare challenge. job-board-aggregator reports that since 2026-11-16 Workday challenges
  most requests from GitHub-hosted runners. Twice-daily polling and pacing reduce the traffic but do
  not change the runner's IP: if GitHub's runners stay blocked, use your own runner (see *Polling
  schedule*). Challenges are reported as `blocked`, never as closed jobs, and the board is tried again
  at the next 1 PM / 8 PM slot.
- **Workday paging stops early.** Its listing is newest-first but not strictly (a sample of Cisco's
  listing had 7 out-of-order steps in 440 postings), and reading every page is ~9,300 requests per
  poll. Each site stops after 3 consecutive pages whose postings are all older than 15 days
  (`workday_early_stop_pages`; 0 reads everything, about 80 minutes at the configured pacing, which
  the out-of-time carry-over spreads across two hourly runs). A new posting listed behind 60 older
  ones would be missed; this order was sampled, not proven.
- **Twice-daily platforms alert later:** a Workday, Eightfold or Workable posting can reach Discord up
  to ~7 hours (1 PM–8 PM) or ~17 hours (overnight) after it goes up; on average about 5 hours. All boards still use the same
  14-day age limit, so nothing is skipped for arriving late.
- **Eightfold** rate-limits hard (10 postings per request).
- **Workable** blocks an IP that requests too many unknown accounts ("Access is temporarily
  blocked", 429); reported as `blocked`, retried at the next slot.
- **Comeet** has no publish date (first seen is used), and needs the company uid: the two CSV
  companies' uids come from open-jobs' map; others need `comeet/<name>/<uid>`.
- **GitHub schedules** can start late or skip runs under load, and GitHub disables scheduled
  workflows in public repos after 60 days without repository activity (re-enable in the Actions tab).

## Tests

```bash
python -m unittest discover -s tests
```

Fetcher tests replay responses recorded from the live endpoints on 2026-11-30 (`tests/fixtures`),
through the real HTTP/retry layer. Other tests cover the title/location filters, date, salary,
requirements and summary parsing, new-posting detection (seeding, errors, empty listings, age,
dedupe, ordering, send failures), state, and the Discord payload and 429 handling.

## Verification notes (2026-11-30)

Checked live from a sandbox that could reach only 20 job-board hosts (the shared APIs plus one or two
boards per other platform), so 573 of the 911 boards could not be tested from there; run `check` in
GitHub Actions for the full picture.

- Worked live: Greenhouse, Lever, Ashby, SmartRecruiters (listing + detail), Jibe (Atlassian),
  Phenom (Chewy, listing + job-page JSON-LD), iCIMS (Peraton sitemap + JSON-LD), SuccessFactors
  (BOK Financial RSS + job-page date), Oracle Cloud (JPMorgan Chase), BambooHR (Munich Re), Comeet
  (Cyera), Dayforce (MUFG: the flow works, the board has 0 postings), Eightfold (Netflix v2 API with
  `domain=netflix.com`), Workday (Capital One, Cisco, RTX: robots.txt, listing, detail, until
  Cloudflare began challenging the sandbox IP).
- Not confirmed: Workable (the sandbox IP was blocked, so its test fixture is synthetic, built from
  the response shape in open-jobs), Taleo, Recruitee, Breezy and Cornerstone (no reachable board).
- `taleo/zionsbancorp` redirects to `zionsbancorp.referrals.selectminds.com`, which is not a Taleo
  career section: it will report an error until its entry is changed.
- `eightfold/netflix` redirects `/careers` to `explore.jobs.netflix.net`; the fetcher follows the
  redirect to find the company domain (or set `eightfold_domains: {netflix: netflix.com}`).
- Dead (404 / not found): `greenhouse/thoughtworks`, `greenhouse/allencontrolsystems`,
  `smartrecruiters/Sandisk`, `dayforce/avidxchange`.
- Empty (board answers, 0 postings): `greenhouse/eventbriteinc`, `smartrecruiters/Shopify`,
  `smartrecruiters/Cyberark1`, `smartrecruiters/biogen`, `lever/sophos`, `lever/shieldai`,
  `workable/terranorbital`, `dayforce/mufg`.
