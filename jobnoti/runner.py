"""One run: fetch the due boards, find new postings, match them against the profiles, notify.

Per posting, in order of cost:
1. listing:  id not seen before on this board, title in some category, listing date within max_age;
2. profiles (listing stage): some profile could want it (title, company, location/workplace if shown);
3. detail:   the posting page is fetched only now, and only on platforms whose listing lacks it; a
             failed fetch is queued in the state (`pending`) and retried on the next runs, up to
             detail_retries, before the posting is matched on its listing data alone;
4. profiles (final stage): salary, experience, clearance, and the profiles' rules for unknown values;
5. dedupe (same company + title + location within dedupe_days), then one message per role, oldest first.
   Messages that failed on earlier runs (`outbox`) go first; a failed send is queued there, never lost.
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
    posted: str | None = None  # the time the alert shows (posted date, else first seen), set when matched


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
    detail_queued: int = 0  # detail fetch failed: retried next run
    posting_errors: int = 0  # postings skipped because processing them raised (a bug or odd data)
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

    def _detail(self, c: Candidate) -> tuple[Candidate, Exception | None]:
        """Fetch the posting's detail page when the listing lacks it. Returns the error, if any: the
        caller decides between retrying on a later run and alerting from the listing data."""
        if not c.job.needs_detail:
            return c, None
        self.report.details_fetched += 1
        try:
            self.fetchers[c.board.ats].detail(c.board.board, c.job)
        except Exception as e:
            self.log(f"  detail failed for {c.key}: {type(e).__name__}: {str(e)[:150]}")
            return c, e
        return c, None

    def _pending_candidates(self) -> list[Candidate]:
        """Postings whose detail fetch failed on an earlier run, for boards in this run's selection."""
        boards = {b.key: b for b in self.boards}
        out = []
        for key, e in list(self.state.pending.items()):
            b = boards.get(e.get("board"))
            if b is None or b.ats not in self.fetchers:
                continue  # board paused or not selected (--only): kept for a later run
            rec = self.state.jobs.get(key) or {}
            try:
                out.append(Candidate(b, Job.from_dict(e["job"]), key, rec.get("first_seen") or e.get("queued_at")))
            except Exception as err:  # unreadable entry: drop it rather than fail every run
                self.state.pending.pop(key, None)
                self._posting_error(key, "queued detail retry", err)
        return out

    def _settle_detail(self, c: Candidate, err: Exception | None) -> bool:
        """True when the candidate goes on to matching; False when it waits for another detail attempt."""
        st = self.state
        if err is None:
            st.pending.pop(c.key, None)
            return True
        prev = st.pending.get(c.key) or {}
        # Running out of time is not the posting's fault: it does not use up an attempt.
        attempts = int(prev.get("attempts") or 0) + (0 if isinstance(err, BudgetExhausted) else 1)
        if attempts < int(self.cfg.get("detail_retries") or 0):
            st.pending[c.key] = {"board": c.board.key, "job": c.job.to_dict(), "attempts": attempts,
                                 "queued_at": prev.get("queued_at") or dates.iso(self.now), "error": str(err)[:200]}
            st.record_job(c.key, self.now, status="detail_retry")
            self.report.detail_queued += 1
            return False
        st.pending.pop(c.key, None)
        self.log(f"  {c.key}: detail failed {attempts} time(s); matching on the listing data alone")
        return True

    # -- main --------------------------------------------------------------------------------------
    def run(self, dry_run: bool = False, notifier=None, limit: int | None = None, ignore_schedule: bool = False) -> list[Notification]:
        budget = float(self.cfg.get("run_budget_minutes") or 0)
        if budget:
            self.http.deadline = time.monotonic() + budget * 60
        todo = []
        for b in self.boards:
            last = self.state.boards.get(b.key, {}).get("last_checked")
            if self.state.should_skip_gone(b.key, self.now, self.cfg["gone_after_runs"], self.cfg["gone_recheck_days"],
                                           self.cfg["gone_after_hours"]):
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
                try:
                    candidates.extend(self._apply_listing(b, res))
                except Exception as e:  # a bug on one board's listing: report it, keep going with the rest
                    msg = f"internal error: {type(e).__name__}: {str(e)[:200]}"
                    self.state.record_error(b.key, "error", msg, self.now)
                    self.report.boards_error.append((b, msg))
                if i % 100 == 0:
                    self.log(f"  {i}/{len(todo)} boards done ({time.monotonic() - started:.0f}s, {self.http.stats['requests']} requests)")
        self.log(f"Listings done in {time.monotonic() - started:.0f}s ({self.http.stats['requests']} requests): "
                 f"{len(candidates)} new postings some profile may want")

        if not self.preview:
            retry = [c for c in self._pending_candidates() if c.key not in {x.key for x in candidates}]
            if retry:
                self.log(f"Retrying {len(retry)} detail page(s) that failed on earlier runs")
            candidates = retry + candidates
        with ThreadPoolExecutor(max_workers=self.cfg["workers"]) as ex:
            results = list(ex.map(self._detail, candidates))
        enriched = [c for c, err in results if self._settle_detail(c, err)]

        batch_keys: set[str] = self.state.outbox_dkeys()  # queued messages count as sent for dedupe
        notes = [(c, n) for c in enriched if (n := self._safe_finalize(c, batch_keys))]
        groups = self._group(notes)
        groups.sort(key=lambda g: g[1].sort_key)
        if limit is not None:
            groups = groups[-limit:] if limit else []
        if dry_run:
            self.report.notified = len(groups)
            return [n for _, n in groups]
        sent = self._send_all(notifier, groups)
        self.report.notified = len(sent)
        self.state.prune(self.now, dedupe_days=self.cfg["dedupe_days"], queue_days=self.cfg["max_age_days"] + 1)
        return sent

    # -- sending -----------------------------------------------------------------------------------
    MAX_CONSECUTIVE_SEND_FAILURES = 3  # Discord looks down: queue the rest instead of waiting on each

    def _send_all(self, notifier, groups) -> list[Notification]:
        """Send the queued messages of earlier runs first, then this run's. A message that fails is kept
        in the state's outbox and retried on later runs, whatever its board's listing does next."""
        st, sent = self.state, []
        items = []  # (outbox key, note, members [{key, dkey}], posted, previous attempts)
        for key, e in sorted(st.outbox.items(), key=lambda kv: kv[1]["note"].get("sort_key") or 0):
            age = dates.age_days(e.get("posted"), self.now)
            if age is not None and age > self.cfg["max_age_days"]:
                self._drop_queued(key, e["members"], "too old to send")
                continue
            try:
                note = Notification.from_dict(e["note"])
                if e.get("posted"):  # "3 hours ago" was right when it was queued, not now
                    note.posted = dates.format_posted(e["posted"], self.now, self.tz, self.cfg["timezone_label"])
                members = list(e["members"])
            except Exception as err:  # unreadable entry: drop it rather than fail every run
                st.outbox.pop(key, None)
                self._posting_error(key, "queued message", err)
                continue
            items.append((key, note, members, e.get("posted"), int(e.get("attempts") or 0)))
        if items:
            self.log(f"Resending {len(items)} message(s) that failed on earlier runs")
        for members, n in groups:
            m = [{"key": c.key, "dkey": dedupe_key(c.board.company, c.job.title, c.job.location)} for c in members]
            items.append((members[0].key, n, m, members[0].posted, 0))

        failures_in_a_row = 0
        for key, n, members, posted, attempts in items:
            if failures_in_a_row >= self.MAX_CONSECUTIVE_SEND_FAILURES:
                self._queue(key, n, members, posted, attempts)  # not tried: no attempt used
                continue
            try:
                notifier.send(n)
            except NotifyError as e:
                failures_in_a_row += 1
                self.report.send_failed += 1
                self.log(f"  send failed for {key}: {e}")
                if e.permanent or attempts + 1 >= int(self.cfg.get("send_retries") or 1):
                    self._drop_queued(key, members, f"giving up after {attempts + 1} attempt(s): {e}")
                else:
                    self._queue(key, n, members, posted, attempts + 1)
                continue
            failures_in_a_row = 0
            st.outbox.pop(key, None)
            sent.append(n)
            for m in members:
                st.mark_notified(m["dkey"], self.now)
                st.record_job(m["key"], self.now, status="notified", notified_at=dates.iso(dates.utcnow()))
        if failures_in_a_row >= self.MAX_CONSECUTIVE_SEND_FAILURES:
            self.log(f"  {self.MAX_CONSECUTIVE_SEND_FAILURES} sends failed in a row: the rest is queued for the next run")
        return sent

    def _queue(self, key, n: Notification, members, posted, attempts: int) -> None:
        prev = self.state.outbox.get(key) or {}
        self.state.outbox[key] = {"note": n.to_dict(), "posted": posted, "members": members, "attempts": attempts,
                                  "queued_at": prev.get("queued_at") or dates.iso(self.now)}
        for m in members:
            self.state.record_job(m["key"], self.now, status="send_retry")

    def _drop_queued(self, key, members, why: str) -> None:
        self.state.outbox.pop(key, None)
        self.log(f"  dropped message for {key}: {why}")
        for m in members:
            self.state.record_job(m["key"], self.now, status="send_failed")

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
            try:
                c = self._screen(b, j)
            except Exception as e:  # one odd posting must not stop the run (nor every later run)
                self._posting_error(job_key(b.key, j.id), "listing", e)
                continue
            if c:
                out.append(c)
        return out

    def _screen(self, b: Board, j: Job) -> Candidate | None:
        """Listing-stage checks for one new posting: a Candidate if some profile may want it."""
        cats = self.titles.categories_of(j.title)
        if not cats:
            return None
        j.workplace = j.workplace or detect_workplace(j.title, j.location)
        if not self._match(b, j, cats, final=False):
            return None
        key = job_key(b.key, j.id)
        age = dates.age_days(j.posted_at, self.now)
        if age is not None and age > self.cfg["max_age_days"] + 1:  # listing dates can be coarse: a day of slack
            self.report.skipped_old += 1
            return None
        rec = self.state.record_job(key, self.now, title=j.title, company=b.company, location=j.location, url=j.url)
        return Candidate(b, j, key, rec["first_seen"])

    def _posting_error(self, key: str, stage: str, e: Exception) -> None:
        self.report.posting_errors += 1
        self.log(f"  {key}: skipped, {stage} failed with {type(e).__name__}: {str(e)[:150]}")
        self.state.record_job(key, self.now, status="error", error=f"{stage}: {type(e).__name__}: {str(e)[:200]}")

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
    def _safe_finalize(self, c: Candidate, batch_keys: set[str]) -> Notification | None:
        try:
            return self._finalize(c, batch_keys)
        except Exception as e:
            self._posting_error(c.key, "matching", e)
            return None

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
        posted = c.posted = j.posted_at or c.first_seen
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
            posted_exact=not dates.DATE_ONLY.match(dates.display_value(posted, self.tz)),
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
