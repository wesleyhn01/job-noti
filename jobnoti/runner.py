"""One run: fetch the due boards, find new postings, match them against the profiles, notify.

Per posting, in order of cost:
1. listing:  id not seen before on this board, title in some category, listing date within max_age;
2. profiles (listing stage): some profile could want it (title, company, location/workplace if shown);
3. detail:   the posting page is fetched only now, and only on platforms whose listing lacks it;
4. profiles (final stage): salary, experience, clearance, and the profiles' rules for unknown values;
5. dedupe (same company + title + location within dedupe_days), then one message per role, oldest first.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from . import dates
from .ats import make_fetchers
from .config import Board, mentions_for
from .extract import Requirements, SkillMatcher, requirements, salary_from_text
from .filters import TitleFilter
from .http import BoardGone, BudgetExhausted, FetchError, Http
from .models import Job, Listing
from .notify import Notification, NotifyError
from .places import detect_workplace, split_places
from .profiles import Posting
from .schedule import Scheduler
from .state import State, dedupe_key, job_key
from .textutil import html_to_text, summarize


@dataclass
class Candidate:
    board: Board
    job: Job
    key: str
    first_seen: str


@dataclass
class RunReport:
    boards_ok: int = 0
    boards_unchanged: int = 0
    boards_seeded: int = 0
    boards_gone: list = field(default_factory=list)
    boards_error: list = field(default_factory=list)
    boards_suspect: list = field(default_factory=list)
    boards_skipped: int = 0
    boards_not_due: int = 0
    boards_deferred: list = field(default_factory=list)
    new_postings: int = 0
    details_fetched: int = 0
    notified: int = 0
    send_failed: int = 0
    skipped_old: int = 0
    skipped_dup: int = 0
    matched: Counter = field(default_factory=Counter)  # profile -> postings matched
    rejected: dict = field(default_factory=lambda: defaultdict(Counter))  # profile -> reason -> count


def make_http(cfg: dict) -> Http:
    return Http(per_host=cfg["per_host_concurrency"], host_groups=cfg.get("host_groups"), pacing=cfg.get("pacing"),
                timeout=cfg["request_timeout"])


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


class Runner:
    def __init__(self, cfg: dict, boards: list[Board], state: State, http: Http | None = None, log=print, now=None,
                 preview: bool = False):
        self.cfg = cfg
        self.boards = boards
        self.state = state
        self.preview = preview  # no saved state: every board counts as seeded, nothing cached
        self.http = http or make_http(cfg)
        self.fetchers = make_fetchers(self.http, cfg)
        for f in self.fetchers.values():
            f.cache = state.cache
            f.conditional = not preview
        self.scheduler = Scheduler(cfg)
        self.profiles = cfg["profiles"]
        self.log = log
        self.now = now or dates.utcnow()
        self.tz = ZoneInfo(cfg["timezone"])
        self.titles = TitleFilter(cfg["categories"], cfg.get("title_exclude"))
        self.skills = SkillMatcher(cfg.get("skills"))
        self.report = RunReport()

    # -- fetching ----------------------------------------------------------------------------------
    def _list(self, b: Board):
        fetcher = self.fetchers.get(b.ats)
        if fetcher is None:
            return b, FetchError(f"no fetcher for platform '{b.ats}'")
        seeded = self.state.is_seeded(b.key) and not self.preview
        known = set(self.state.seen.get(b.key, {})) if seeded else None
        try:
            return b, fetcher.list_jobs(b.board, cutoff_days=self.cfg["max_age_days"], known=known)
        except (BoardGone, FetchError) as e:
            return b, e
        except Exception as e:  # a fetcher bug must not stop the other boards
            return b, FetchError(f"{type(e).__name__}: {str(e)[:200]}")

    def _detail(self, c: Candidate) -> Candidate:
        if c.job.needs_detail:
            self.report.details_fetched += 1
            try:
                self.fetchers[c.board.ats].detail(c.board.board, c.job)
            except Exception as e:  # keep the listing data; the alert still goes out
                self.log(f"  detail failed for {c.key}: {type(e).__name__}: {str(e)[:150]}")
        return c

    # -- main --------------------------------------------------------------------------------------
    def run(self, dry_run: bool = False, notifier=None, limit: int | None = None, ignore_schedule: bool = False) -> list[Notification]:
        budget = float(self.cfg.get("run_budget_minutes") or 0)
        if budget:
            self.http.deadline = time.monotonic() + budget * 60
        todo = []
        for b in self.boards:
            last = self.state.boards.get(b.key, {}).get("last_checked")
            if self.state.should_skip_gone(b.key, self.now, self.cfg["gone_after_runs"], self.cfg["gone_recheck_days"]):
                self.report.boards_skipped += 1
            elif not (ignore_schedule or self.preview) and not self.scheduler.is_due(b, last, self.now):
                self.report.boards_not_due += 1
            else:
                todo.append(b)
        # Least recently checked first: if the time budget runs out, the boards left over rotate.
        todo.sort(key=lambda b: self.state.boards.get(b.key, {}).get("last_checked") or "")
        self.log(f"Fetching {len(todo)} boards ({self.report.boards_not_due} not due on their schedule, "
                 f"{self.report.boards_skipped} skipped as gone)...")
        candidates: list[Candidate] = []
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.cfg["workers"]) as ex:
            futures = [ex.submit(self._list, b) for b in todo]
            for i, fut in enumerate(as_completed(futures), 1):
                b, res = fut.result()
                candidates.extend(self._apply_listing(b, res))
                if i % 100 == 0:
                    self.log(f"  {i}/{len(todo)} boards done ({time.monotonic() - started:.0f}s, {self.http.stats['requests']} requests)")
        self.log(f"Listings done in {time.monotonic() - started:.0f}s ({self.http.stats['requests']} requests): "
                 f"{len(candidates)} new postings some profile may want")

        with ThreadPoolExecutor(max_workers=self.cfg["workers"]) as ex:
            enriched = list(ex.map(self._detail, candidates))

        batch_keys: set[str] = set()
        notes = [(c, n) for c in enriched if (n := self._finalize(c, batch_keys))]
        groups = self._group(notes)
        groups.sort(key=lambda g: g[1].sort_key)
        if limit is not None:
            groups = groups[-limit:] if limit else []
        sent: list[Notification] = []
        for members, n in groups:
            if dry_run:
                sent.append(n)
                continue
            try:
                notifier.send(n)
            except NotifyError as e:
                self.report.send_failed += 1
                self.log(f"  send failed for {members[0].key}: {e}")
                for c in members:  # not marked seen: retried on the next run
                    self.state.seen_ids(c.board.key).pop(c.job.id, None)
                continue
            sent.append(n)
            for c in members:
                self.state.mark_notified(dedupe_key(c.board.company, c.job.title, c.job.location), self.now)
                self.state.record_job(c.key, self.now, status="notified", notified_at=dates.iso(dates.utcnow()))
        self.report.notified = len(sent)
        self.state.prune(self.now, dedupe_days=self.cfg["dedupe_days"])
        return sent

    # -- per board ---------------------------------------------------------------------------------
    def _apply_listing(self, b: Board, res) -> list[Candidate]:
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
        prev = int(st.boards.get(b.key, {}).get("last_count") or 0)
        if listing.unchanged:  # HTTP 304: same listing as last time, nothing new
            st.refresh_seen(b.key, self.now)
            st.record_ok(b.key, prev, self.now)
            self.report.boards_unchanged += 1
            return []
        jobs = [j for j in listing.jobs if j.id and j.title]
        # A sudden empty listing is treated as a failed read, never as every job closing.
        if not jobs and prev >= 3:
            st.record_ok(b.key, prev, self.now, status="suspect", note=f"empty listing (had {prev})")
            self.report.boards_suspect.append((b, f"empty listing, previously {prev}"))
            return []
        if not st.is_seeded(b.key) and not self.preview:
            st.mark_seen(b.key, (j.id for j in jobs), self.now, full=listing.complete)
            st.board(b.key)["seeded_at"] = dates.iso(self.now)
            st.record_ok(b.key, len(jobs), self.now)
            self.report.boards_seeded += 1
            return []
        seen = st.seen_ids(b.key)
        new = [j for j in jobs if j.id not in seen]
        shrunk = prev >= 20 and len(jobs) < 0.3 * prev and listing.complete
        st.mark_seen(b.key, (j.id for j in jobs), self.now, full=listing.complete and not shrunk)
        if listing.complete and not shrunk:
            st.prune_seen(b.key, self.now, self.cfg["seen_retention_days"])
        if shrunk:
            self.report.boards_suspect.append((b, f"listing shrank from {prev} to {len(jobs)}"))
        st.record_ok(b.key, len(jobs) if listing.complete and not shrunk else max(prev, len(jobs)), self.now)
        self.report.boards_ok += 1
        self.report.new_postings += len(new)

        out = []
        for j in new:
            cats = self.titles.categories_of(j.title)
            if not cats:
                continue
            j.workplace = j.workplace or detect_workplace(j.title, j.location)
            wanted = self._match(b, j, cats, final=False)
            if not wanted:
                continue
            key = job_key(b.key, j.id)
            age = dates.age_days(j.posted_at, self.now)
            if age is not None and age > self.cfg["max_age_days"] + 1:  # listing dates can be coarse: a day of slack
                self.report.skipped_old += 1
                continue
            rec = st.record_job(key, self.now, title=j.title, company=b.company, location=j.location, url=j.url)
            out.append(Candidate(b, j, key, rec["first_seen"]))
        return out

    def _match(self, b: Board, j: Job, cats: list[str], final: bool, salary=None, reqs=None) -> list:
        post = Posting(company=b.company, sector=b.sector, subsector=b.subsector, title=j.title, categories=set(cats),
                       places=split_places(j.location), workplace=j.workplace, salary=salary, reqs=reqs, final=final)
        matched = []
        for p in self.profiles:
            reason = p.reject(post)
            if reason is None:
                matched.append(p)
            elif final or reason != "title":  # title misses are the bulk of every listing: not worth counting
                self.report.rejected[p.name][reason] += 1
        return matched

    # -- per posting -------------------------------------------------------------------------------
    def _finalize(self, c: Candidate, batch_keys: set[str]) -> Notification | None:
        j, st = c.job, self.state
        cats = self.titles.categories_of(j.title)  # the detail page can carry a better title (iCIMS)
        if not cats:
            st.record_job(c.key, self.now, status="title_mismatch", title=j.title)
            return None
        text = html_to_text(j.description_html)
        j.workplace = j.workplace or detect_workplace(j.title, j.location, text)
        salary = j.salary or salary_from_text(text)
        reqs = requirements(j.description_html, self.skills, self.cfg["max_skills"]) if j.description_html else Requirements()
        matched = self._match(c.board, j, cats, final=True, salary=salary, reqs=reqs)
        st.record_job(c.key, self.now, posted_at=j.posted_at, title=j.title, location=j.location, url=j.url,
                      profiles=[p.name for p in matched])
        if not matched:
            st.record_job(c.key, self.now, status="filtered")
            return None
        if not j.posted_at and self.preview:
            return None  # preview without saved state: "first seen now" would be meaningless
        posted = j.posted_at or c.first_seen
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
        for p in matched:
            self.report.matched[p.name] += 1
        return Notification(
            title=j.title,
            url=j.url,
            company=c.board.company,
            summary=summarize(j.description_html, c.board.company, self.cfg["summary_max_chars"]),
            requirements=reqs.line(self.cfg["requirements_max_chars"]),
            salary=salary.text() if salary else None,
            posted=dates.format_posted(posted, self.now, self.tz, self.cfg["timezone_label"]),
            location=j.location,
            category=cats[0],
            sort_key=dates.to_datetime(posted).timestamp(),
            workplace=j.workplace,
            profiles=[p.name for p in matched],
            mentions=mentions_for(matched, self.cfg["mention_user_ids"]),
        )

    def _group(self, notes):
        """One message per role: the same company + title in several locations is combined."""
        if not self.cfg.get("combine_locations", True):
            return [([c], n) for c, n in notes]
        groups: dict[tuple, list] = {}
        for c, n in notes:
            groups.setdefault((c.board.company.lower(), _norm(n.title)), []).append((c, n))
        out = []
        for items in groups.values():
            items.sort(key=lambda cn: cn[1].sort_key)
            n = items[0][1]
            for _, other in items[1:]:
                n.also.append((other.location, other.url))
                n.profiles += [p for p in other.profiles if p not in n.profiles]
                n.mentions += [m for m in other.mentions if m not in n.mentions]
            out.append(([c for c, _ in items], n))
        return out
