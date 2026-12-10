"""Run statistics: one row per run in the sheet's `Stats` tab, and `python -m jobnoti stats`.

GitHub bills a GitHub-hosted job by its duration rounded up to the minute; self-hosted runners are
free. The workflow's first step records the job's start (JOB_STARTED) and the runner type
(JOBNOTI_RUNNER), so each row holds the job time so far plus an estimate for the steps after this one
(saving the state), and the minutes it bills. The numbers are estimates: Settings -> Billing has the
real figure (about 1-2 minutes a month of difference per hundred runs).
"""
from __future__ import annotations

import calendar
import math
import os
import time
from collections import Counter, defaultdict
from datetime import timedelta

from . import dates
from .notify import NotifyError
from .ratings import parse_scores
from .sheets import JOBS_TAB, SheetClient

STATS_TAB = "Stats"
STATS_HEADERS = ["time", "command", "runner", "seconds", "job_seconds", "billed_minutes", "boards_read",
                 "boards_failing", "new_postings", "rows_added", "people", "jobs_sent", "messages", "failures",
                 "sent_per_person"]
PROCESS_STARTED = time.time()
AFTER_STEPS_SECONDS = 15  # saving the state and job teardown, after the program ends
BUCKETS = [(85, "85+"), (70, "70-84"), (40, "40-69"), (0, "0-39")]


def runner_kind() -> str:
    return os.environ.get("JOBNOTI_RUNNER", "").strip().lower() or "local"


def timing(now: float | None = None) -> dict:
    now = now or time.time()
    seconds = now - PROCESS_STARTED
    try:
        job = now - float(os.environ["JOB_STARTED"]) + AFTER_STEPS_SECONDS
    except (KeyError, ValueError):
        job = seconds
    billed = math.ceil(job / 60) if runner_kind() == "github-hosted" else 0
    return {"seconds": round(seconds), "job_seconds": round(job), "billed_minutes": billed}


def record(client: SheetClient | None, command: str, values: dict, log=print) -> dict:
    """Append this run's row to the Stats tab (created when missing). Never raises: stats must not fail a run."""
    row = {"time": dates.iso(dates.utcnow()), "command": command, "runner": runner_kind(), **timing(), **values}
    log(f"Stats: {row['job_seconds']} s job time, {row['billed_minutes']} billed minute(s) ({row['runner']})")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(f"\n**{command}**: " + " · ".join(f"{k} {v}" for k, v in row.items() if v not in ("", None)) + "\n")
        except OSError:
            pass
    if client is None:
        return row
    try:
        client.ensure_tabs({STATS_TAB: STATS_HEADERS})
        client.append(f"{STATS_TAB}!A1", [[_cell(row.get(h, "")) for h in STATS_HEADERS]])
    except NotifyError as e:
        log(f"Stats not written to the sheet: {e}")
    return row


def last_run(client: SheetClient, command: str):
    """Time of the latest Stats row of `command`, or None (also when there is no Stats tab yet)."""
    try:
        rows = _table(client.get_values(f"{STATS_TAB}!A1:Z"))
    except NotifyError:
        return None
    times = [dates.to_datetime(r.get("time")) for r in rows if r.get("command") == command]
    return max((t for t in times if t), default=None)


def _cell(v):
    if isinstance(v, dict):
        return "; ".join(f"{k} {n}" for k, n in v.items())
    return v


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _table(values: list[list[str]]) -> list[dict[str, str]]:
    if not values:
        return []
    headers = [str(h).strip().lower() for h in values[0]]
    return [{h: (r[i] if i < len(r) else "") for i, h in enumerate(headers)} for r in values[1:]]


def month_minutes(rows: list[dict], now) -> tuple[float, float]:
    """(billed GitHub-hosted minutes this calendar month, projection for the whole month)."""
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    used = sum(_num(r.get("billed_minutes")) for r in rows if (dates.to_datetime(r.get("time")) or start) >= start
               and dates.to_datetime(r.get("time")))
    days = calendar.monthrange(now.year, now.month)[1]
    elapsed = max((now - start).total_seconds() / 86400, 1.0)  # at least a day, so day 1 does not explode
    return used, used / elapsed * days


def minutes_warning(client: SheetClient, cfg: dict, now) -> str | None:
    """Health-alert line when GitHub-hosted minutes are on track to pass 90% of the monthly limit."""
    limit = float(cfg.get("actions_minutes_limit") or 0)
    if not limit:
        return None
    used, projected = month_minutes(_table(client.get_values(f"{STATS_TAB}!A1:Z")), now)
    if projected < 0.9 * limit:
        return None
    return (f"GitHub Actions minutes: {used:.0f} used this month, on track for ~{projected:.0f} of "
            f"{limit:.0f}. A self-hosted runner (README, Running it for free) makes them free.")


def report(client: SheetClient, cfg: dict, now=None, days: int = 7) -> list[str]:
    """Plain-text lines: minutes this month, runs and finds over the last `days`, ratings and scores."""
    now = now or dates.utcnow()
    since = now - timedelta(days=days)
    try:
        runs = _table(client.get_values(f"{STATS_TAB}!A1:Z"))
    except NotifyError:
        runs = []  # no Stats tab yet
    recent = [r for r in runs if (dates.to_datetime(r.get("time")) or since) > since]
    out = []
    used, projected = month_minutes(runs, now)
    limit = float(cfg.get("actions_minutes_limit") or 2000)
    out.append(f"GitHub-hosted minutes this month: {used:.0f} used, ~{projected:.0f} projected of {limit:.0f}"
               + ("  ⚠ over 90%" if projected >= 0.9 * limit else ""))

    out.append(f"Last {days} days:")
    by_runner = Counter((r.get("runner") or "?", r.get("command") or "?") for r in recent)
    for (runner, command), n in sorted(by_runner.items()):
        secs = [_num(r.get("job_seconds")) for r in recent if r.get("runner") == runner and r.get("command") == command]
        billed = sum(_num(r.get("billed_minutes")) for r in recent if r.get("runner") == runner and r.get("command") == command)
        out.append(f"  {command:15} on {runner:13} {n:4} runs, avg {sum(secs) / len(secs) / 60:5.1f} min, "
                   f"{billed:.0f} billed min")
    reads = [r for r in recent if r.get("command") == "run"]
    if reads:
        out.append(f"  boards read per run: avg {sum(_num(r.get('boards_read')) for r in reads) / len(reads):.0f}; "
                   f"new postings {sum(_num(r.get('new_postings')) for r in reads):.0f}; "
                   f"rows added to the sheet {sum(_num(r.get('rows_added')) for r in reads):.0f}")
    per_person: Counter = Counter()
    for r in recent:
        if r.get("command") == "notify-ratings":
            for part in (r.get("sent_per_person") or "").split(";"):
                name, _, n = part.strip().rpartition(" ")
                if name:
                    per_person[name] += int(_num(n))
    if per_person:
        out.append("  jobs sent on Discord: " + ", ".join(f"{k} {v}" for k, v in per_person.most_common()))

    jobs = _table(client.get_values(f"{JOBS_TAB}!A1:T"))
    jrecent = [j for j in jobs if (dates.to_datetime(j.get("found_at")) or since) > since]
    if jrecent:
        status = Counter((j.get("rating_status") or "").strip().lower() or "unrated" for j in jrecent)
        out.append(f"Jobs found in the last {days} days: {len(jrecent)} ({', '.join(f'{v} {k}' for k, v in status.most_common())})")
        scores: dict[str, list[int]] = defaultdict(list)
        for j in jrecent:
            for name, sc in parse_scores(j.get("all_scores", "")).items():
                scores[name].append(sc)
        for name, sc in sorted(scores.items()):
            buckets = Counter(next(label for lo, label in BUCKETS if s >= lo) for s in sc)
            out.append(f"  {name.title()}: {len(sc)} scored, average {sum(sc) / len(sc):.0f}; "
                       + ", ".join(f"{label} {buckets[label]}" for _, label in BUCKETS))
        companies = Counter(j.get("company") for j in jrecent).most_common(5)
        out.append("  most jobs from: " + ", ".join(f"{c} {n}" for c, n in companies))
    else:
        out.append(f"No jobs found in the last {days} days.")
    return out
