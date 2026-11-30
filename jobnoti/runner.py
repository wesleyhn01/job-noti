"""One run: fetch every board, find new title-matching postings, enrich them, notify in posting order."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from . import dates
from .ats import make_fetchers
from .config import Board
from .extract import SkillMatcher, requirements_line, salary_from_text
from .filters import LocationFilter, TitleFilter
from .http import BoardGone, BudgetExhausted, FetchError, Http
from .models import Job, Listing
from .notify import Notification, NotifyError
from .schedule import Scheduler
from .state import State, dedupe_key, job_key
from .textutil import html_to_text, summarize


@dataclass
class Candidate:
    board: Board
    job: Job
    category: str
    key: str
    first_seen: str


@dataclass
class RunReport:
    boards_ok: int = 0
    boards_seeded: int = 0
    boards_gone: list = field(default_factory=list)
    boards_error: list = field(default_factory=list)
    boards_suspect: list = field(default_factory=list)
    boards_skipped: int = 0
    boards_not_due: int = 0
    boards_deferred: list = field(default_factory=list)
    new_matching: int = 0
    notified: int = 0
    send_failed: int = 0
    skipped_old: int = 0
    skipped_dup: int = 0
    skipped_location: int = 0


def make_http(cfg: dict) -> Http:
    return Http(per_host=cfg["per_host_concurrency"], host_groups=cfg.get("host_groups"), pacing=cfg.get("pacing"),
                timeout=cfg["request_timeout"])


class Runner:
    def __init__(self, cfg: dict, boards: list[Board], state: State, http: Http | None = None, log=print, now=None):
        self.cfg = cfg
        self.boards = boards
        self.state = state
        self.http = http or make_http(cfg)
        self.fetchers = make_fetchers(self.http, cfg)
        for f in self.fetchers.values():
            f.cache = state.cache
        self.scheduler = Scheduler(cfg)
        self.log = log
        self.now = now or dates.utcnow()
        self.tz = ZoneInfo(cfg["timezone"])
        self.titles = TitleFilter(cfg["title_filters"], cfg.get("title_exclude"))
        self.locations = LocationFilter(cfg.get("location_include"), cfg.get("location_exclude"))
        self.skills = SkillMatcher(cfg.get("skills"))
        self.report = RunReport()

    # -- fetching ----------------------------------------------------------------------------------
    def _list(self, b: Board):
        fetcher = self.fetchers.get(b.ats)
        if fetcher is None:
            return b, FetchError(f"no fetcher for platform '{b.ats}'")
        try:
            return b, fetcher.list_jobs(b.board, cutoff_days=self.cfg["max_age_days"])
        except (BoardGone, FetchError) as e:
            return b, e
        except Exception as e:  # a fetcher bug must not stop the other boards
            return b, FetchError(f"{type(e).__name__}: {str(e)[:200]}")

    def _detail(self, c: Candidate) -> Candidate:
        if c.job.needs_detail:
            try:
                self.fetchers[c.board.ats].detail(c.board.board, c.job)
            except Exception as e:  # keep the listing data; the alert still goes out
                self.log(f"  detail failed for {c.key}: {type(e).__name__}: {str(e)[:150]}")
        return c

    # -- main --------------------------------------------------------------------------------------
    def run(self, dry_run: bool = False, notifier=None, no_seed: bool = False, limit: int | None = None,
            ignore_schedule: bool = False) -> list[Notification]:
        self.no_seed = no_seed
        budget = float(self.cfg.get("run_budget_minutes") or 0)
        if budget:
            self.http.deadline = time.monotonic() + budget * 60
        todo = []
        for b in self.boards:
            if self.state.should_skip_gone(b.key, self.now, self.cfg["gone_after_runs"], self.cfg["gone_recheck_days"]):
                self.report.boards_skipped += 1
            elif not ignore_schedule and not self.scheduler.is_due(b, self.state.boards.get(b.key, {}).get("last_checked"), self.now):
                self.report.boards_not_due += 1
            else:
                todo.append(b)
        # Least recently checked first: if the time budget runs out, the boards left over rotate
        # from run to run instead of the same ones never being fetched.
        todo.sort(key=lambda b: self.state.boards.get(b.key, {}).get("last_checked") or "")
        self.log(f"Fetching {len(todo)} boards ({self.report.boards_not_due} not due on their schedule, "
                 f"{self.report.boards_skipped} skipped as gone)...")
        candidates: list[Candidate] = []
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.cfg["workers"]) as ex:
            futures = [ex.submit(self._list, b) for b in todo]
            for i, fut in enumerate(as_completed(futures), 1):
                b, res = fut.result()
                candidates.extend(self._apply_listing(b, res, no_seed))
                if i % 100 == 0:
                    self.log(f"  {i}/{len(todo)} boards done ({time.monotonic() - started:.0f}s, {self.http.stats['requests']} requests)")
        self.report.new_matching = len(candidates)
        self.log(f"Listings done in {time.monotonic() - started:.0f}s: {len(candidates)} new matching postings to check")

        with ThreadPoolExecutor(max_workers=self.cfg["workers"]) as ex:
            enriched = list(ex.map(self._detail, candidates))

        notes: list[tuple[Candidate, Notification]] = []
        batch_keys: set[str] = set()
        for c in enriched:
            n = self._finalize(c, batch_keys)
            if n:
                notes.append((c, n))
        notes.sort(key=lambda cn: cn[1].sort_key)
        if limit is not None:
            notes = notes[-limit:] if limit else []
        sent: list[Notification] = []
        for c, n in notes:
            if dry_run:
                sent.append(n)
                continue
            try:
                notifier.send(n)
            except NotifyError as e:
                self.report.send_failed += 1
                self.log(f"  send failed for {c.key}: {e}")
                # Not marked seen: it is retried on the next run.
                self.state.seen_ids(c.board.key).pop(c.job.id, None)
                continue
            sent.append(n)
            self.state.mark_notified(dedupe_key(c.board.company, c.job.title, c.job.location), self.now)
            self.state.record_job(c.key, self.now, status="notified", notified_at=dates.iso(dates.utcnow()))
        self.report.notified = len(sent)
        self.state.prune(self.now, dedupe_days=self.cfg["dedupe_days"])
        return sent

    # -- per board ---------------------------------------------------------------------------------
    def _apply_listing(self, b: Board, res, no_seed: bool) -> list[Candidate]:
        st = self.state
        if isinstance(res, BudgetExhausted):
            # Out of time, not a board problem: nothing recorded, so it is still due next run.
            self.report.boards_deferred.append(b)
            return []
        if isinstance(res, BoardGone):
            st.record_error(b.key, "gone", str(res), self.now)
            self.report.boards_gone.append((b, str(res)))
            return []
        if isinstance(res, Exception):
            st.record_error(b.key, "error", str(res), self.now)
            self.report.boards_error.append((b, str(res)))
            return []
        listing: Listing = res
        jobs = [j for j in listing.jobs if j.id and j.title]
        prev = int(st.boards.get(b.key, {}).get("last_count") or 0)
        # A sudden empty listing is treated as a failed read, never as every job closing.
        if not jobs and prev >= 3:
            st.record_ok(b.key, prev, self.now, status="suspect", note=f"empty listing (had {prev})")
            self.report.boards_suspect.append((b, f"empty listing, previously {prev}"))
            return []
        if not st.is_seeded(b.key) and not no_seed:
            st.mark_seen(b.key, (j.id for j in jobs), self.now)
            st.board(b.key)["seeded_at"] = dates.iso(self.now)
            st.record_ok(b.key, len(jobs), self.now)
            self.report.boards_seeded += 1
            return []
        seen = st.seen_ids(b.key)
        new = [j for j in jobs if j.id not in seen]
        known = [j.id for j in jobs if j.id in seen]
        st.mark_seen(b.key, known, self.now)
        shrunk = prev >= 20 and len(jobs) < 0.3 * prev and listing.complete
        if listing.complete and not shrunk:
            st.prune_seen(b.key, self.now, self.cfg["seen_retention_days"])
        if shrunk:
            self.report.boards_suspect.append((b, f"listing shrank from {prev} to {len(jobs)}"))
        st.record_ok(b.key, len(jobs) if not shrunk else prev, self.now, note=listing.note)
        self.report.boards_ok += 1

        out = []
        max_age = self.cfg["max_age_days"]
        for j in new:
            category = self.titles.match(j.title)
            if not category:
                st.mark_seen(b.key, [j.id], self.now)
                continue
            key = job_key(b.key, j.id)
            if j.location and not self.locations.ok(j.location):
                st.mark_seen(b.key, [j.id], self.now)
                self.report.skipped_location += 1
                continue
            age = dates.age_days(j.posted_at, self.now)
            if age is not None and age > max_age + 1:  # listing dates can be coarse: one day of slack
                st.mark_seen(b.key, [j.id], self.now)
                st.record_job(key, self.now, title=j.title, company=b.company, url=j.url, posted_at=j.posted_at, status="old")
                self.report.skipped_old += 1
                continue
            # Seen now; un-marked again if the Discord send fails so the next run retries it.
            st.mark_seen(b.key, [j.id], self.now)
            rec = st.record_job(key, self.now, title=j.title, company=b.company, location=j.location, url=j.url, category=category)
            out.append(Candidate(b, j, category, key, rec["first_seen"]))
        return out

    # -- per posting -------------------------------------------------------------------------------
    def _finalize(self, c: Candidate, batch_keys: set[str]) -> Notification | None:
        j, st = c.job, self.state
        category = self.titles.match(j.title)  # the detail page can carry a better title (iCIMS)
        if not category:
            st.record_job(c.key, self.now, status="title_mismatch", title=j.title)
            return None
        if not self.locations.ok(j.location):
            st.record_job(c.key, self.now, status="location", location=j.location)
            self.report.skipped_location += 1
            return None
        if not j.posted_at and getattr(self, "no_seed", False):
            return None  # preview without saved state: "first seen now" would be meaningless
        posted = j.posted_at or c.first_seen
        st.record_job(c.key, self.now, posted_at=j.posted_at, title=j.title, location=j.location, url=j.url)
        age = dates.age_days(posted, self.now)
        if age is not None and age > self.cfg["max_age_days"]:
            st.record_job(c.key, self.now, status="old")
            self.report.skipped_old += 1
            return None
        dkey = dedupe_key(c.board.company, j.title, j.location)
        if dkey in batch_keys or st.recently_notified(dkey, self.now, self.cfg["dedupe_days"]):
            st.record_job(c.key, self.now, status="duplicate")
            self.report.skipped_dup += 1
            return None
        batch_keys.add(dkey)
        text = html_to_text(j.description_html)
        return Notification(
            title=j.title,
            url=j.url,
            company=c.board.company,
            summary=summarize(j.description_html, c.board.company, self.cfg["summary_max_chars"]),
            requirements=requirements_line(j.description_html, self.skills, self.cfg["requirements_max_chars"], self.cfg["max_skills"]),
            salary=j.salary or salary_from_text(text),
            posted=dates.format_posted(posted, self.now, self.tz, self.cfg["timezone_label"]),
            location=j.location,
            category=category,
            sort_key=dates.to_datetime(posted).timestamp(),
        )
