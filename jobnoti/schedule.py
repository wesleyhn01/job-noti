"""Per-platform polling schedules.

The workflow runs hourly. A board on a schedule (config.yaml `schedules`) is fetched only when it has
not been read since the latest scheduled time, e.g. 13:00 and 20:00 in `timezone`. So it is picked up
by the first run after each slot. This stays right across daylight-saving changes and when GitHub
delays or skips a run, and a board the run had no time for is still due on the next run.
"""
from __future__ import annotations

import os
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from . import dates

EVERY_RUN = "every_run"


def parse_times(times) -> list[dtime]:
    out = []
    for t in times or []:
        hh, _, mm = str(t).strip().partition(":")
        out.append(dtime(int(hh), int(mm or 0)))
    return sorted(out)


def last_slot(now: datetime, times: list[dtime], tz: ZoneInfo) -> datetime:
    """Most recent scheduled time at or before `now` (aware), as an aware datetime."""
    local = now.astimezone(tz)
    for days_back in range(0, 3):
        day = (local - timedelta(days=days_back)).date()
        for t in reversed(times):
            slot = datetime.combine(day, t, tzinfo=tz)
            if slot <= local:
                return slot
    raise ValueError("schedule has no times")


def on_github_hosted() -> bool:
    """The workflow sets JOBNOTI_RUNNER to `runner.environment` (github-hosted / self-hosted)."""
    return os.environ.get("JOBNOTI_RUNNER", "").strip().lower() == "github-hosted"


def next_slot(now: datetime, times: list[dtime], tz: ZoneInfo) -> datetime:
    """First scheduled time after `now` (aware)."""
    local = now.astimezone(tz)
    for days in range(0, 3):
        day = (local + timedelta(days=days)).date()
        for t in times:
            slot = datetime.combine(day, t, tzinfo=tz)
            if slot > local:
                return slot
    raise ValueError("schedule has no times")


class Scheduler:
    def __init__(self, cfg: dict):
        self.tz = ZoneInfo(cfg["timezone"])
        # Quick checks need a run every hour: free on your own machine, too many minutes on GitHub's.
        self.quick_enabled = bool(cfg.get("quick_check_on_github_hosted", False)) or not on_github_hosted()
        self.schedules: dict[str, list[dtime]] = {}
        self.by_platform: dict[str, str] = {}
        self.quick: dict[str, set[str]] = {}  # schedule -> platforms checked on page 1 between its times
        for name, spec in (cfg.get("schedules") or {}).items():
            self.schedules[name] = parse_times(spec.get("times"))
            for ats in spec.get("platforms") or []:
                self.by_platform[str(ats).lower()] = name
            self.quick[name] = {str(a).lower() for a in spec.get("quick_check") or []}

    def schedule_of(self, board) -> str:
        """Board-level `schedule:` in companies.yaml wins, then the platform's schedule, then a schedule
        listing `"*"` (every platform), else every run."""
        name = (getattr(board, "schedule", None) or self.by_platform.get(board.ats) or self.by_platform.get("*")
                or EVERY_RUN)
        return name if name in self.schedules else EVERY_RUN

    def wants_quick_check(self, board) -> bool:
        """Between its scheduled reads, the board gets a cheap first-page check on every run."""
        name = self.schedule_of(board)
        quick = self.quick.get(name, set())
        return self.quick_enabled and name != EVERY_RUN and (board.ats in quick or "*" in quick)

    EVERY_RUN_HOURS = 2  # the workflow runs hourly; one hour of slack for GitHub's delays

    def previous_read(self, board, now: datetime) -> datetime:
        """When a board on this schedule was last read before the read now due: the scheduled time
        before the latest one (a board read on every run: a couple of hours ago)."""
        name = self.schedule_of(board)
        if name == EVERY_RUN:
            return now - timedelta(hours=self.EVERY_RUN_HOURS)
        times = self.schedules[name]
        return last_slot(last_slot(now, times, self.tz) - timedelta(seconds=1), times, self.tz)

    def is_due(self, board, last_checked: str | None, now: datetime) -> bool:
        name = self.schedule_of(board)
        if name == EVERY_RUN or not last_checked:
            return True
        last = dates.to_datetime(last_checked)
        return last is None or last < last_slot(now, self.schedules[name], self.tz)
