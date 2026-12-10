"""Run state, kept as one JSON file (state/state.json, a mounted folder on the home server).

{
  "version": 1,
  "boards": {"greenhouse/discord": {seeded_at, status, last_ok, last_count, error, fail_streak, gone_streak, gone_since, last_checked}},
  "seen":   {"greenhouse/discord": {"<job id>": "<last seen date>"}},   # every listed id, for new-posting detection
  "jobs":   {"greenhouse/discord#<job id>": {first_seen, posted_at, title, company, location, url, category, status, notified_at}},
  "recent": {"<company|title|location>": "<notified at>"},              # 7-day duplicate window
  "cache":  {"workday-sites:<host>": {sites, at}, "eightfold-domain:<board>": {domain, at}},
  "outbox": {"<job key>": {note, posted, members: [{key, dkey}], attempts, queued_at}},  # sends to retry
  "pending": {"<job key>": {board, job, attempts, queued_at}}   # detail fetches to retry
}

`jobs` holds only title-matching postings found after a board was seeded. `first_seen` is written once.
Ids that stop appearing are kept for `seen_retention_days` (default 30) so a posting that blinks out
for a run (API glitch) is not announced again when it comes back; errors and suspicious empty
listings never touch `seen`.

`outbox` and `pending` keep work that failed for a passing reason, independently of the board's
listing (an unchanged listing, HTTP 304, would otherwise never bring it back): a Discord message
that could not be sent, and a matching posting whose detail page could not be fetched.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import timedelta

from . import dates

VERSION = 1


def job_key(board_key: str, job_id: str) -> str:
    return f"{board_key}#{job_id}"


def dedupe_key(company: str, title: str, location: str) -> str:
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()  # noqa: E731
    return f"{norm(company)}|{norm(title)}|{norm(location)}"


class State:
    def __init__(self, data: dict | None = None):
        data = data or {}
        self.boards: dict = data.get("boards", {})
        self.seen: dict = data.get("seen", {})
        self.jobs: dict = data.get("jobs", {})
        self.recent: dict = data.get("recent", {})
        self.cache: dict = data.get("cache", {})  # fetcher discovery results (Workday sites, Eightfold domains)
        self.outbox: dict = data.get("outbox", {})  # notifications whose send failed, retried first next run
        self.pending: dict = data.get("pending", {})  # candidates whose detail fetch failed, retried next run
        self.meta: dict = data.get("meta", {})  # e.g. when the last health alert was sent

    # -- io --------------------------------------------------------------------------------------
    @classmethod
    def load(cls, path: str) -> "State":
        if not path or not os.path.exists(path):
            return cls()
        with open(path, encoding="utf-8") as f:
            text = f.read().strip()
        return cls(json.loads(text) if text else {})

    def to_dict(self) -> dict:
        return {"version": VERSION, "updated_at": dates.iso(dates.utcnow()), "boards": self.boards,
                "seen": self.seen, "jobs": self.jobs, "recent": self.recent, "cache": self.cache,
                "outbox": self.outbox, "pending": self.pending, "meta": self.meta}

    def save(self, path: str) -> None:
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".state-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            # Keep sort_keys=True: checkpoints run while fetcher threads add keys to `cache`, and sorting
            # copies each dict's items in one step. Without it, a save during a run can fail with
            # "dictionary changed size during iteration".
            json.dump(self.to_dict(), f, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)

    # -- boards ----------------------------------------------------------------------------------
    def board(self, key: str) -> dict:
        return self.boards.setdefault(key, {})

    def is_seeded(self, key: str) -> bool:
        return bool(self.boards.get(key, {}).get("seeded_at"))

    def should_skip_gone(self, key: str, now, gone_after: int = 3, recheck_days: float = 1, gone_hours: float = 72) -> bool:
        """A board that has answered 'not found' for at least `gone_after` runs AND `gone_hours` hours is
        read only every `recheck_days`. Both are needed: with hourly runs, 3 runs is only a 3-hour outage."""
        b = self.boards.get(key) or {}
        if b.get("status") != "gone" or int(b.get("gone_streak") or 0) < gone_after:
            return False
        since = dates.to_datetime(b.get("gone_since"))
        if since is None or now - since < timedelta(hours=gone_hours):
            return False
        last = dates.to_datetime(b.get("last_checked"))
        return bool(last and now - last < timedelta(days=recheck_days))

    def last_read(self, key: str) -> str | None:
        """When the board counts as last read, for its schedule. A failed read (error, suspicious empty
        listing) does not count, so the board is retried on the next run instead of at the next slot; a
        blocked one does (retrying a site that blocks us every hour would only prolong the block)."""
        b = self.boards.get(key) or {}
        if b.get("status") in ("error", "suspect"):
            return b.get("last_ok")
        return b.get("last_checked")

    def record_error(self, key: str, status: str, message: str, now) -> None:
        b = self.board(key)
        b["status"] = status
        b["error"] = message[:300]
        b["last_checked"] = dates.iso(now)
        b.setdefault("failing_since", dates.iso(now))
        if status == "gone":
            b["gone_streak"] = int(b.get("gone_streak") or 0) + 1
            b.setdefault("gone_since", dates.iso(now))
        else:
            b["fail_streak"] = int(b.get("fail_streak") or 0) + 1

    def record_ok(self, key: str, count: int, now, status: str = "ok", note: str = "") -> None:
        b = self.board(key)
        b.update(status=status, last_checked=dates.iso(now), fail_streak=0, gone_streak=0)
        b.pop("gone_since", None)
        b["error"] = note or None
        if status == "ok":
            b["last_ok"] = dates.iso(now)
            b["last_count"] = count
            b.pop("failing_since", None)
            if count:
                b.pop("empty_since", None)
                b.pop("empty_reported", None)
            else:  # read fine, lists nothing: a wrong board id, or a company not hiring (health alert)
                b.setdefault("empty_since", dates.iso(now))
        else:  # read, but suspicious (e.g. a sudden empty listing)
            b.setdefault("failing_since", dates.iso(now))

    def record_matching(self, key: str, any_match: bool, now) -> None:
        """Whether the board's listing holds any title of a category (for the health alert's boards that
        never have a matching posting)."""
        b = self.board(key)
        if any_match:
            b.pop("no_match_since", None)
            b.pop("no_match_reported", None)
        else:
            b.setdefault("no_match_since", dates.iso(now))

    # -- seen ids --------------------------------------------------------------------------------
    def seen_ids(self, key: str) -> dict:
        return self.seen.setdefault(key, {})

    def mark_seen(self, key: str, ids, now, full: bool = False) -> None:
        """Record ids as seen today. `full`: these are the board's whole current listing."""
        today = now.date().isoformat()
        s = self.seen_ids(key)
        for i in ids:
            s[str(i)] = today
        if full:
            self.board(key)["listed_on"] = today

    def refresh_seen(self, key: str, now) -> None:
        """The listing answered 'not modified' (HTTP 304): the ids of the last full listing are still
        listed, so they count as seen today (otherwise they would age out of `seen`)."""
        b = self.board(key)
        last, today = b.get("listed_on"), now.date().isoformat()
        if not last or last == today:
            return
        s = self.seen_ids(key)
        for i, d in s.items():
            if d == last:
                s[i] = today
        b["listed_on"] = today

    def prune_seen(self, key: str, now, retention_days: int) -> int:
        cutoff = (now - timedelta(days=retention_days)).date().isoformat()
        s = self.seen.get(key) or {}
        old = [i for i, d in s.items() if d < cutoff]
        for i in old:
            del s[i]
        return len(old)

    # -- matched jobs ----------------------------------------------------------------------------
    def record_job(self, key: str, now, **fields) -> dict:
        rec = self.jobs.get(key)
        if rec is None:
            rec = self.jobs[key] = {"first_seen": dates.iso(now)}
        for k, v in fields.items():
            if k == "first_seen":
                continue  # written once
            if v is not None:
                rec[k] = v
        return rec

    def recently_notified(self, dkey: str, now, window_days: int) -> bool:
        at = dates.to_datetime(self.recent.get(dkey))
        return bool(at and now - at < timedelta(days=window_days))

    def mark_notified(self, dkey: str, now) -> None:
        self.recent[dkey] = dates.iso(now)

    def outbox_dkeys(self) -> set[str]:
        return {m["dkey"] for e in self.outbox.values() for m in e.get("members", [])}

    def prune(self, now, jobs_days: int = 60, dedupe_days: int = 7, queue_days: int | None = None) -> None:
        if queue_days is not None:  # queued work this old would be dropped as too old anyway
            for q in (self.outbox, self.pending):
                for k in [k for k, v in q.items() if (dates.age_days(v.get("queued_at"), now) or 0) > queue_days]:
                    del q[k]
        for k in [k for k, v in self.recent.items() if (dates.age_days(v, now) or 0) > dedupe_days]:
            del self.recent[k]
        for k in [k for k, v in self.jobs.items() if (dates.age_days(v.get("first_seen"), now) or 0) > jobs_days]:
            del self.jobs[k]
