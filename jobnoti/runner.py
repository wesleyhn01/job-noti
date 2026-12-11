"""One run: fetch the due boards, find new postings, match them against the profiles, notify.

Per posting, in order of cost:
1. listing:  id not seen before on this board, title in some category, listing date within max_age;
2. profiles (listing stage): some profile could want it (title, company, location/workplace if shown);
3. detail:   the posting page is fetched only now, and only on platforms whose listing lacks it; a
             failed fetch is queued in the state (`pending`) and retried on the next runs, up to
             detail_retries, before the posting is matched on its listing data alone;
4. profiles (final stage): salary, experience, clearance, and the profiles' rules for unknown values;
5. dedupe (same company + title + location within dedupe_days), then one message per role, oldest first
   within the board. Messages that failed on earlier runs (`outbox`) go first; a failed send is queued
   there, never lost.

Steps 3-5 run per board as soon as its listing arrives, so alerts go out while other boards are still
being read. Boards on a twice-daily schedule can get a quick first-page check on the runs in between.
"""
from __future__ import annotations

import re
from datetime import timedelta
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from . import dates
from .ats import make_fetchers
from .config import Board, mentions_for
from .extract import Requirements, SkillMatcher, requirements, salary_from_text
from .filters import TitleFilter
from .levels import level_of
from .http import Blocked, BoardGone, BudgetExhausted, FetchError, Http, PostingGone
from .models import Fetcher, Job, Listing, drop_seen_descriptions
from .notify import MAX_EMBEDS, MAX_MESSAGE_CHARS, PLATFORM_NAMES, Notification, NotifyError, pack
from .places import detect_workplace, split_places
from .profiles import Posting
from .schedule import Scheduler
from .state import State, dedupe_key, job_key
from .textutil import html_to_text, summarize


class QuickSkipped(Exception):
    """A quick check not made: its platform blocked an earlier one this run."""


class PlatformSkipped(Exception):
    """A board not read: its platform blocked several boards in a row this run (e.g. Workday's
    Cloudflare challenging the runner). Nothing is recorded, so the board stays due."""


@dataclass
class Candidate:
    board: Board
    job: Job
    key: str
    first_seen: str
    posted: str | None = None  # the time the alert shows (posted date, else first seen), set when matched
    # Profiles that wanted it at the listing stage; the others' rejections were counted there already.
    # None (a retry queued by an older version): count every profile.
    wanted: list[str] | None = None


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
    boards_platform_skipped: int = 0  # not read: their platform was blocking the runner this run
    boards_quick: int = 0  # first-page checks between scheduled reads
    quick_errors: int = 0
    new_postings: int = 0
    details_fetched: int = 0
    notified: int = 0
    send_failed: int = 0
    detail_queued: int = 0  # detail fetch failed: retried next run
    closed: int = 0  # the posting's page answered 404/410: closed since the listing, not sent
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
                 preview: bool = False, checkpoint=None):
        self.cfg = cfg
        # Called to save the state during the run (every checkpoint_seconds, and soon after alerts go
        # out), so a run killed by a timeout or a crash neither resends what it sent nor loses what it found.
        self.checkpoint = checkpoint
        self._last_checkpoint = time.monotonic()
        self._sent_at_checkpoint = 0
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
    def _list(self, b: Board, quick: bool = False):
        fetcher = self.fetchers.get(b.ats)
        if fetcher is None:
            return b, FetchError(f"no fetcher for platform '{b.ats}'")
        if b.ats in self._platform_off:
            return b, QuickSkipped() if quick else PlatformSkipped()
        if quick and b.ats in self._quick_off:
            return b, QuickSkipped()
        seeded = self.state.is_seeded(b.key) and not self.preview
        known = set(self.state.seen.get(b.key, {})) if seeded else None
        try:
            kw = {"quick": True} if quick else {}
            res = fetcher.list_jobs(b.board, cutoff_days=self.cfg["max_age_days"], known=known, **kw)
            if known and isinstance(res, Listing):
                drop_seen_descriptions(res, known)
            if not quick:
                with self._blocked_lock:
                    self._blocked_in_a_row[b.ats] = 0
            return b, res
        except Blocked as e:
            if not quick:
                self._note_blocked(b)  # here, in the lane's worker, so the lane's next board already sees it
            return b, e
        except (BoardGone, FetchError) as e:
            return b, e
        except Exception as e:  # a fetcher bug must not stop the other boards
            return b, FetchError(f"{type(e).__name__}: {str(e)[:200]}")

    def _detail(self, c: Candidate) -> tuple[Candidate, Exception | None]:
        """Fetch the posting's detail page when the listing lacks it. Returns the error, if any: the
        caller decides between retrying on a later run and alerting from the listing data."""
        if not c.job.needs_detail:
            return c, None
        try:
            self.fetchers[c.board.ats].detail(c.board.board, c.job)
        except PostingGone as e:
            self.log(f"  {c.key}: closed ({e}), not sent")
            return c, e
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
                out.append(Candidate(b, Job.from_dict(e["job"]), key, rec.get("first_seen") or e.get("queued_at"),
                                     wanted=e.get("wanted")))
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
        if isinstance(err, PostingGone):  # closed since the listing: never sent, never retried
            st.pending.pop(c.key, None)
            st.record_job(c.key, self.now, status="closed")
            self.report.closed += 1
            return False
        prev = st.pending.get(c.key) or {}
        # Running out of time is not the posting's fault: it does not use up an attempt.
        attempts = int(prev.get("attempts") or 0) + (0 if isinstance(err, BudgetExhausted) else 1)
        if attempts < int(self.cfg.get("detail_retries") or 0):
            st.pending[c.key] = {"board": c.board.key, "job": c.job.to_dict(), "attempts": attempts, "wanted": c.wanted,
                                 "queued_at": prev.get("queued_at") or dates.iso(self.now), "error": str(err)[:200]}
            st.record_job(c.key, self.now, status="detail_retry")
            self.report.detail_queued += 1
            return False
        st.pending.pop(c.key, None)
        self.log(f"  {c.key}: detail failed {attempts} time(s); matching on the listing data alone")
        return True

    # -- main --------------------------------------------------------------------------------------
    def _plan(self, ignore_schedule: bool) -> tuple[list[Board], list[Board]]:
        """Boards to read in full this run, and boards that only get a quick first-page check."""
        todo, quick = [], []
        for b in self.boards:
            last = self.state.last_read(b.key)
            if self.state.should_skip_gone(b.key, self.now, self.cfg["gone_after_runs"], self.cfg["gone_recheck_days"],
                                           self.cfg["gone_after_hours"]):
                self.report.boards_skipped += 1
            elif ignore_schedule or self.preview or self.scheduler.is_due(b, last, self.now):
                todo.append(b)
            else:
                self.report.boards_not_due += 1
                fetcher = self.fetchers.get(b.ats)
                if (self.scheduler.wants_quick_check(b) and getattr(fetcher, "supports_quick", False)
                        and self.state.is_seeded(b.key) and self.state.boards.get(b.key, {}).get("status") == "ok"):
                    quick.append(b)
        # Least recently checked first: if the time budget runs out, the boards left over rotate.
        todo.sort(key=lambda b: self.state.boards.get(b.key, {}).get("last_checked") or "")
        quick.sort(key=lambda b: self.state.boards.get(b.key, {}).get("last_quick") or "")
        return todo, quick

    def _migrate_ids(self) -> None:
        """Re-key job ids saved in an older format (Workday paths -> requisition numbers), so a change of
        id scheme never announces every posting of a board again."""
        st, moved = self.state, 0
        for b in self.boards:
            f = self.fetchers.get(b.ats)
            seen = st.seen.get(b.key)
            if f is None or not seen or type(f).migrate_id is Fetcher.migrate_id:
                continue
            renames = {old: new for old in seen if (new := f.migrate_id(old))}
            if not renames:
                continue
            for old, new in renames.items():
                day = seen.pop(old)
                seen[new] = max(day, seen.get(new, day))
                for q in (st.jobs, st.pending):
                    ok, nk = job_key(b.key, old), job_key(b.key, new)
                    if ok in q:
                        q.setdefault(nk, q.pop(ok))
                if job_key(b.key, new) in st.pending:
                    st.pending[job_key(b.key, new)]["job"]["id"] = new
            moved += len(renames)
        if moved:
            self.log(f"Migrated {moved} saved job id(s) to the current id format")

    def _lane(self, b: Board) -> str:
        return b.ats if b.ats in self._lane_sizes else "*"

    def run(self, dry_run: bool = False, notifier=None, limit: int | None = None, ignore_schedule: bool = False) -> list[Notification]:
        """Each board is handled as soon as its listing arrives: new postings get their detail pages in
        the board's lane, then are matched and sent while other boards are still being read. Platforms
        that rate-limit hard (config `platform_workers`) have lanes of their own, so they never hold up
        the rest."""
        budget = float(self.cfg.get("run_budget_minutes") or 0)
        if budget:
            self.http.deadline = time.monotonic() + budget * 60
        if not self.preview:
            self._migrate_ids()
        # A board added to a running setup has its first read announce what it would have, had it been on
        # the list (see _apply_listing). The very first run of a fresh state seeds everything silently.
        self._established = any(self.state.is_seeded(b) for b in self.state.boards)
        todo, quick = self._plan(ignore_schedule)
        self.log(f"Fetching {len(todo)} boards ({self.report.boards_not_due} not due on their schedule"
                 + (f", {len(quick)} of them get a quick first-page check" if quick else "")
                 + f", {self.report.boards_skipped} skipped as gone)...")
        self._dry_run, self._notifier = dry_run, notifier
        self._sent: list[Notification] = []
        self._collected: list = []  # dry run / preview: (members, note), sorted and limited at the end
        self._send_failures_in_a_row = 0
        self._quick_off: set[str] = set()  # platforms whose quick checks are blocked this run
        self._platform_off: set[str] = set()  # platforms that blocked blocked_platform_limit boards in a row
        self._blocked_in_a_row: Counter = Counter()
        self._blocked_lock = threading.Lock()
        self._buffer: list = []  # alerts waiting to go out together (batch_seconds), each already in the outbox
        self._buffer_since = 0.0
        if not dry_run:
            self._send_items(self._outbox_items())  # earlier failures first
            self._flush(force=True)
        self._batch_keys: set[str] = self.state.outbox_dkeys()  # still queued: counts as sent for dedupe

        self._lane_sizes = {str(k).lower(): max(1, int(v)) for k, v in (self.cfg.get("platform_workers") or {}).items()}
        lanes: dict[str, ThreadPoolExecutor] = {}

        def submit(b: Board, fn, *args):
            lane = self._lane(b)
            if lane not in lanes:
                lanes[lane] = ThreadPoolExecutor(max_workers=self._lane_sizes.get(lane, self.cfg["workers"]),
                                                 thread_name_prefix=f"lane-{lane}")
            return lanes[lane].submit(fn, *args)

        futures: dict = {}  # future -> ("list", board, quick) | ("detail", batch)
        for b in todo:
            futures[submit(b, self._list, b)] = ("list", b, False)
        for b in quick:  # after the full reads of the same lane (each lane runs in submission order)
            futures[submit(b, self._list, b, True)] = ("list", b, True)
        if not self.preview:
            by_board: dict[str, list[Candidate]] = defaultdict(list)
            for c in self._pending_candidates():
                by_board[c.board.key].append(c)
            if by_board:
                self.log(f"Retrying {sum(map(len, by_board.values()))} detail page(s) that failed on earlier runs")
            for cands in by_board.values():
                self._submit_details(cands, submit, futures)

        started, lists_done, n_lists = time.monotonic(), 0, len(todo) + len(quick)
        try:
            while futures:
                done, _ = wait(list(futures), timeout=self._flush_wait(), return_when=FIRST_COMPLETED)
                self._flush()
                for fut in done:
                    task = futures.pop(fut)
                    if task[0] == "list":
                        _, b, is_quick = task
                        lists_done += 1
                        try:
                            cands = self._apply_listing(b, fut.result()[1], quick=is_quick)
                        except Exception as e:  # a bug on one board's listing: report it, keep going
                            msg = f"internal error: {type(e).__name__}: {str(e)[:200]}"
                            self.state.record_error(b.key, "error", msg, self.now)
                            self.report.boards_error.append((b, msg))
                            cands = []
                        if cands:
                            self._submit_details(cands, submit, futures)
                        if lists_done % 100 == 0:
                            self.log(f"  {lists_done}/{n_lists} boards read ({time.monotonic() - started:.0f}s, "
                                     f"{self.http.stats['requests']} requests, {len(self._sent)} sent)")
                    else:
                        batch = task[1]
                        batch["results"].append(fut.result())
                        if len(batch["results"]) == batch["size"]:  # the board's last detail page is in
                            self._deliver(batch["results"])
                    self._maybe_checkpoint()
        finally:
            for ex in lanes.values():
                ex.shutdown(wait=False, cancel_futures=True)
        if not dry_run:
            self._flush(force=True)
        self.log(f"Done in {time.monotonic() - started:.0f}s ({self.http.stats['requests']} requests)")

        if dry_run:
            groups = sorted(self._collected, key=lambda g: g[1].sort_key)
            if limit is not None:
                groups = groups[-limit:] if limit else []
            self.report.notified = len(groups)
            return [n for _, n in groups]
        self.report.notified = len(self._sent)
        self.state.prune(self.now, dedupe_days=self.cfg["dedupe_days"], queue_days=self.cfg["max_age_days"] + 1)
        return self._sent

    def _submit_details(self, cands: list[Candidate], submit, futures: dict) -> None:
        """One task per posting (details of one board run in parallel within its lane), delivered together.
        Each posting is registered in the state's `pending` queue until it is matched, so a checkpoint
        taken meanwhile never holds a posting that is seen but neither alerted nor queued."""
        if not self.preview and not self._dry_run:
            for c in cands:
                self.state.pending.setdefault(c.key, {"board": c.board.key, "job": c.job.to_dict(), "attempts": 0,
                                                      "queued_at": dates.iso(self.now), "wanted": c.wanted})
        if self.http.deadline is not None and time.monotonic() > self.http.deadline:
            # Out of time: no new detail requests; those postings wait in `pending` for the next run.
            self._deliver([(c, BudgetExhausted("run time budget used up") if c.job.needs_detail else None) for c in cands])
            return
        batch = {"size": len(cands), "results": []}
        for c in cands:
            futures[submit(c.board, self._detail, c)] = ("detail", batch)

    CHECKPOINT_AFTER_SEND_SECONDS = 10

    def _maybe_checkpoint(self) -> None:
        if not self.checkpoint or self._dry_run:
            return
        since = time.monotonic() - self._last_checkpoint
        sent_since = len(self._sent) > self._sent_at_checkpoint
        every = float(self.cfg.get("checkpoint_seconds", 60))
        if since >= every or (sent_since and since >= min(every, self.CHECKPOINT_AFTER_SEND_SECONDS)):
            self.checkpoint()
            self._last_checkpoint, self._sent_at_checkpoint = time.monotonic(), len(self._sent)

    def _deliver(self, results: list[tuple[Candidate, Exception | None]]) -> None:
        """Match one board's enriched postings and send them (or collect them, in a dry run), oldest first."""
        for c, err in results:
            if c.job.needs_detail and not isinstance(err, BudgetExhausted):
                self.report.details_fetched += 1
        enriched = [c for c, err in results if self._settle_detail(c, err)]
        notes = [(c, n) for c in enriched if (n := self._safe_finalize(c, self._batch_keys))]
        groups = sorted(self._group(notes), key=lambda g: g[1].sort_key)
        if self._dry_run:
            self._collected.extend(groups)
            return
        items = []
        for members, n in groups:
            m = [{"key": c.key, "dkey": dedupe_key(c.board.company, c.job.title, c.job.location)} for c in members]
            items.append((members[0].key, n, m, members[0].posted, 0))
        self._send_items(items)
        self._flush()

    # -- sending -----------------------------------------------------------------------------------
    MAX_CONSECUTIVE_SEND_FAILURES = 3  # Discord looks down: queue the rest instead of waiting on each

    def _outbox_items(self) -> list:
        """Messages queued by earlier runs, oldest posting first; entries too old or unreadable are dropped."""
        st, items = self.state, []
        for key, e in sorted(st.outbox.items(), key=lambda kv: (kv[1].get("note") or {}).get("sort_key") or 0):
            age = dates.age_days(e.get("posted"), self.now)
            if age is not None and age > self.cfg["max_age_days"]:
                self._drop_queued(key, e.get("members") or [], "too old to send")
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
        return items

    def _send_items(self, items) -> None:
        """Queue (outbox key, note, members [{key, dkey}], posted, previous attempts) items for sending.
        Each is written to the outbox first and removed once Discord took it, so a checkpoint taken at
        any point holds every unsent alert (a crash resends at most the message in flight)."""
        for key, n, members, posted, attempts in items:
            self._queue(key, n, members, posted, attempts, status="sending")
        if items and not self._buffer:
            self._buffer_since = time.monotonic()
        self._buffer.extend(items)

    def _batch_seconds(self) -> float:
        return float(self.cfg.get("batch_seconds") or 0) if self.cfg.get("batch_alerts", True) else 0.0

    def _flush_wait(self) -> float | None:
        """How long the run may wait for the next finished task before the buffer is due."""
        if not self._buffer:
            return None
        return max(0.0, self._buffer_since + self._batch_seconds() - time.monotonic())

    def _flush(self, force: bool = False) -> None:
        """Send the buffered alerts once there are 10 (a full message), they have waited batch_seconds,
        or the run ends; alerts found together go out as one message of up to 10 cards."""
        if not self._buffer:
            return
        max_batch = int(getattr(self._notifier, "max_batch", MAX_EMBEDS))  # the jobs sheet takes 100 rows at once
        full = len(self._buffer) >= max_batch
        if not (force or full or time.monotonic() - self._buffer_since >= self._batch_seconds()):
            return
        items, self._buffer = self._buffer, []
        batching = bool(self.cfg.get("batch_alerts", True)) and hasattr(self._notifier, "send_batch")
        groups = pack([n for _, n, *_ in items], max_embeds=max_batch if batching else 1,
                      max_chars=getattr(self._notifier, "max_chars", MAX_MESSAGE_CHARS))
        i = 0
        for g in groups:
            self._send_message(items[i:i + len(g)])
            i += len(g)

    def _send_message(self, group) -> None:
        """One Discord message holding `group`'s cards. A message Discord rejects outright is sent again
        card by card, so only a card that is itself bad is dropped."""
        if self._send_failures_in_a_row >= self.MAX_CONSECUTIVE_SEND_FAILURES:
            for key, n, members, posted, attempts in group:
                self._queue(key, n, members, posted, attempts)  # not tried: no attempt used
            return
        try:
            if len(group) == 1 or not hasattr(self._notifier, "send_batch"):
                if len(group) > 1:
                    for item in group:
                        self._send_message([item])
                    return
                if hasattr(self._notifier, "send_batch"):
                    self._notifier.send_batch([group[0][1]])
                else:
                    self._notifier.send(group[0][1])
            else:
                self._notifier.send_batch([n for _, n, *_ in group])
        except NotifyError as e:
            if e.permanent and len(group) > 1:
                for item in group:
                    self._send_message([item])
                return
            self._send_failures_in_a_row += 1
            self.log(f"  send failed for {', '.join(k for k, *_ in group)}: {e}")
            for key, n, members, posted, attempts in group:
                self.report.send_failed += 1
                if e.permanent or attempts + 1 >= int(self.cfg.get("send_retries") or 1):
                    self._drop_queued(key, members, f"giving up after {attempts + 1} attempt(s): {e}")
                else:
                    self._queue(key, n, members, posted, attempts + 1)
            if self._send_failures_in_a_row == self.MAX_CONSECUTIVE_SEND_FAILURES:
                self.log(f"  {self.MAX_CONSECUTIVE_SEND_FAILURES} sends failed in a row: the rest of this run is queued")
            return
        self._send_failures_in_a_row = 0
        st = self.state
        for key, n, members, posted, attempts in group:
            st.outbox.pop(key, None)
            self._sent.append(n)
            for m in members:
                st.mark_notified(m["dkey"], self.now)
                st.record_job(m["key"], self.now, status="notified", notified_at=dates.iso(dates.utcnow()))
        self._maybe_checkpoint()

    def _queue(self, key, n: Notification, members, posted, attempts: int, status: str = "send_retry") -> None:
        prev = self.state.outbox.get(key) or {}
        self.state.outbox[key] = {"note": n.to_dict(), "posted": posted, "members": members, "attempts": attempts,
                                  "queued_at": prev.get("queued_at") or dates.iso(self.now)}
        for m in members:
            self.state.record_job(m["key"], self.now, status=status)

    def _drop_queued(self, key, members, why: str) -> None:
        self.state.outbox.pop(key, None)
        self.log(f"  dropped message for {key}: {why}")
        for m in members:
            self.state.record_job(m["key"], self.now, status="send_failed")

    # -- per board ---------------------------------------------------------------------------------
    def _apply_listing(self, b: Board, res, quick: bool = False) -> list[Candidate]:
        if quick:
            return self._apply_quick(b, res)
        st = self.state
        if isinstance(res, BudgetExhausted):
            # Out of time, not a board problem: nothing recorded, so it is still due next run.
            self.report.boards_deferred.append(b)
            return []
        if isinstance(res, BoardGone):
            st.record_error(b.key, "gone", str(res), self.now)
            self.report.boards_gone.append((b, str(res)))
            return []
        if isinstance(res, PlatformSkipped):
            self.report.boards_platform_skipped += 1
            return []
        if isinstance(res, Exception):
            st.record_error(b.key, "blocked" if isinstance(res, Blocked) else "error", str(res), self.now)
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
        still = list(listing.still_listed)
        listed = len(jobs) + len(still)
        # A sudden empty listing is treated as a failed read, never as every job closing.
        if not listed and prev >= 3:
            st.record_ok(b.key, prev, self.now, status="suspect", note=f"empty listing (had {prev})")
            self.report.boards_suspect.append((b, f"empty listing, previously {prev}"))
            return []
        # Any title of a category? A partial read (stopped early, or pages unchanged since last time) can
        # show one but cannot prove there is none.
        any_match = any(self.titles.categories_of(j.title) for j in jobs)
        if any_match or (listed and listing.complete and not still):
            st.record_matching(b.key, any_match, self.now)
        if not st.is_seeded(b.key) and not self.preview:
            st.mark_seen(b.key, [j.id for j in jobs] + still, self.now, full=listing.complete)
            st.board(b.key)["seeded_at"] = dates.iso(self.now)
            st.record_ok(b.key, listed, self.now)
            self.report.boards_seeded += 1
            return self._screen_all(b, self._posted_since_previous_read(b, jobs)) if self._established else []
        seen = st.seen_ids(b.key)
        new = [j for j in jobs if j.id not in seen]
        shrunk = prev >= 20 and listed < 0.3 * prev and listing.complete
        st.mark_seen(b.key, [j.id for j in jobs] + still, self.now, full=listing.complete and not shrunk)
        if listing.complete and not shrunk:
            st.prune_seen(b.key, self.now, self.cfg["seen_retention_days"])
        elif not shrunk:
            # A partial read (stopped at seen or too-old postings) cannot tell which ids left the board, so
            # without this the ids of such boards were never forgotten (Workday, SmartRecruiters,
            # Eightfold, Oracle). An id unseen this long can only come back as a posting older than
            # max_age_days, which the age check drops before any detail is fetched.
            st.prune_seen(b.key, self.now, self.cfg["seen_retention_days"] + self.cfg["max_age_days"] + 1)
        if shrunk:
            self.report.boards_suspect.append((b, f"listing shrank from {prev} to {listed}"))
        st.record_ok(b.key, listed if listing.complete and not shrunk else max(prev, listed), self.now)
        self.report.boards_ok += 1
        self.report.new_postings += len(new)

        return self._screen_all(b, new)

    def _posted_since_previous_read(self, b: Board, jobs: list[Job]) -> list[Job]:
        """On a new board's first read, the postings it would have announced had it been watched already:
        those with an exact posting time after the previous scheduled read. A bare date ("Posted 3 Days
        Ago", "2026-11-28") cannot tell, so those stay seeded silently."""
        since = self.scheduler.previous_read(b, self.now)
        out = []
        for j in jobs:
            if not j.posted_at or dates.DATE_ONLY.match(j.posted_at):
                continue
            t = dates.to_datetime(j.posted_at)
            if t and since < t <= self.now + timedelta(minutes=5):
                out.append(j)
        if out:
            self.log(f"  {b.key}: new board, {len(out)} posting(s) since the previous scheduled read")
        return out

    def _note_blocked(self, b: Board) -> None:
        """After blocked_platform_limit boards of one platform in a row answer with a bot challenge, the
        runner's address is blocked, not those boards: skip the rest of the platform this run instead of
        sending each a request that cannot succeed (and that may prolong the block)."""
        limit = int(self.cfg.get("blocked_platform_limit") or 0)
        with self._blocked_lock:
            self._blocked_in_a_row[b.ats] += 1
            trip = limit and self._blocked_in_a_row[b.ats] >= limit and b.ats not in self._platform_off
            if trip:
                self._platform_off.add(b.ats)
        if trip:
            self.log(f"  {b.ats}: {limit} boards in a row blocked the runner: its other boards are skipped this run "
                     "(see README, Running it for free)")

    def _apply_quick(self, b: Board, res) -> list[Candidate]:
        """A first-page check between scheduled reads: new ids on it are announced now. It never counts
        as the board's scheduled read (last_checked is untouched) and its errors never mark the board."""
        st = self.state
        if isinstance(res, Exception):
            if isinstance(res, Blocked) and b.ats not in self._quick_off:
                self._quick_off.add(b.ats)  # blocked: no more quick checks on this platform this run
                self.log(f"  quick checks of {b.ats} stopped for this run: {str(res)[:120]}")
            if not isinstance(res, QuickSkipped):
                self.report.quick_errors += 1
            return []
        jobs = [j for j in res.jobs if j.id and j.title]
        seen = st.seen_ids(b.key)
        new = [j for j in jobs if j.id not in seen]
        st.mark_seen(b.key, (j.id for j in jobs), self.now, full=False)
        st.board(b.key)["last_quick"] = dates.iso(self.now)
        self.report.boards_quick += 1
        self.report.new_postings += len(new)
        return self._screen_all(b, new)

    def _screen_all(self, b: Board, new: list[Job]) -> list[Candidate]:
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
        if not cats and not self._title_words(j.title):
            return None
        j.workplace = j.workplace or detect_workplace(j.title, j.location)
        wanted = self._match(b, j, cats, final=False)
        if not wanted:
            return None
        key = job_key(b.key, j.id)
        age = dates.age_days(j.posted_at, self.now)
        if age is not None and age > self.cfg["max_age_days"] + 1:  # listing dates can be coarse: a day of slack
            self.report.skipped_old += 1
            return None
        rec = self.state.record_job(key, self.now, title=j.title, company=b.company, location=j.location, url=j.url)
        return Candidate(b, j, key, rec["first_seen"], wanted=[p.name for p in wanted])

    def _title_words(self, title: str) -> bool:
        """A profile's own title words (profiles.yaml `titles`) match a title outside every category.
        The global config.yaml title_exclude still applies."""
        if not any(p.title_words for p in self.profiles):
            return False
        if self.titles.excluded(title):
            return False
        return any(rx.search(title or "") for p in self.profiles for rx in p.title_words)

    def _posting_error(self, key: str, stage: str, e: Exception) -> None:
        self.report.posting_errors += 1
        self.log(f"  {key}: skipped, {stage} failed with {type(e).__name__}: {str(e)[:150]}")
        self.state.record_job(key, self.now, status="error", error=f"{stage}: {type(e).__name__}: {str(e)[:200]}")

    def _match(self, b: Board, j: Job, cats: list[str], final: bool, salary=None, reqs=None, wanted=None) -> list:
        """Profiles that want the posting. Each rejection is counted once per posting (for `preview`'s
        "filtered out by"): at the listing stage, or at the final stage for profiles that passed it."""
        post = Posting(company=b.company, sector=b.sector, subsector=b.subsector, title=j.title, categories=set(cats),
                       places=split_places(j.location), workplace=j.workplace, salary=salary, reqs=reqs, final=final,
                       level=level_of(j.title, reqs.min_years if reqs else None))
        matched = []
        for p in self.profiles:
            reason = p.reject(post)
            if reason is None:
                matched.append(p)
            elif final and wanted is not None and p.name not in wanted:
                continue  # already counted when the listing was checked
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
        if not cats and not self._title_words(j.title):
            st.record_job(c.key, self.now, status="title_mismatch", title=j.title)
            return None
        text = html_to_text(j.description_html)
        j.workplace = j.workplace or detect_workplace(j.title, j.location, text)
        salary = j.salary or salary_from_text(text)
        reqs = requirements(j.description_html, self.skills, self.cfg["max_skills"]) if j.description_html else Requirements()
        matched = self._match(c.board, j, cats, final=True, salary=salary, reqs=reqs, wanted=c.wanted)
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
            layout=self.cfg.get("alert_layout") or "fields",
            color=self._salary_color(salary) if self.cfg.get("color_by", "salary") == "salary" else None,
            source=PLATFORM_NAMES.get(c.board.ats, c.board.ats.title()),
            found=dates.format_short(c.first_seen, self.tz, self.cfg["timezone_label"]),
            workplace=j.workplace,
            profiles=[p.name for p in matched],
            mentions=mentions_for(matched, self.cfg["mention_user_ids"]),
            **(self._sheet_fields(c, text, posted) if self.cfg.get("delivery") == "sheet" else {}),
        )

    def _sheet_fields(self, c: Candidate, text: str, posted: str) -> dict:
        """Extra columns of the jobs sheet: unique key, full plain-text description, ISO times."""
        limit = int(self.cfg.get("description_max_chars") or 45000)
        return {"job_key": c.key, "description": text if len(text) <= limit else text[:limit - 1] + "…",
                "posted_iso": posted or "", "found_iso": c.first_seen or ""}

    def _salary_color(self, salary) -> int:
        """Card colour from yearly USD pay (mid of the range): the first salary_colors step it reaches;
        grey when the posting lists no pay, or pay in another currency."""
        annual = salary.annual_usd() if salary else None
        if annual is None:
            return 0x6B7280
        mid = (annual[0] + annual[1]) / 2
        for step in self.cfg.get("salary_colors") or []:
            if mid >= float(step["min"]):
                return int(step["color"])
        return 0x6B7280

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
