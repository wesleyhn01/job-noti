"""Health alert: one Discord message, at most once a day and only when something is wrong.

Without it, a platform blocking the runner (Workday's Cloudflare) or a board that died weeks ago fails
silently: the run log says so, but nobody reads it. Reported:
- platforms where at least half of the boards read this run failed;
- boards failing (error, blocked, gone, suspicious empty listing) for `health_board_days` or more;
- alerts Discord kept refusing (3+ attempts).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta

from . import dates

FAILING = ("error", "blocked", "gone", "suspect")
MAX_LINES = 12


def _reason(message: str | None) -> str:
    """Error text without the URL tail, so the same failure on many boards reads as one reason."""
    m = (message or "unknown error").split(" for http")[0]
    return m[:90]


def problems(state, boards, now, cfg) -> list[str]:
    lines: list[str] = []
    stamp = dates.iso(now)
    read, failed, reasons = Counter(), Counter(), defaultdict(Counter)
    for b in boards:
        rec = state.boards.get(b.key) or {}
        if rec.get("last_checked") != stamp:
            continue  # not read in full this run
        read[b.ats] += 1
        if rec.get("status") in FAILING:
            failed[b.ats] += 1
            reasons[b.ats][_reason(rec.get("error"))] += 1
    outage = set()
    for ats, n in sorted(read.items(), key=lambda kv: -failed[kv[0]]):
        if n >= 3 and failed[ats] * 2 >= n:
            outage.add(ats)
            reason, _ = reasons[ats].most_common(1)[0]
            hint = ""
            if any(w in reason.lower() for w in ("challenge", "blocked")):
                hint = " — the runner's address is blocked; a self-hosted runner fixes it (README, Running it for free)"
            lines.append(f"**{ats}**: {failed[ats]} of {n} boards failed this run (most: {reason}){hint}")

    days = float(cfg.get("health_board_days") or 3)
    long_failing = []
    for b in boards:
        rec = state.boards.get(b.key) or {}
        since = dates.to_datetime(rec.get("failing_since"))
        if rec.get("status") in FAILING and since and now - since >= timedelta(days=days) and b.ats not in outage:
            long_failing.append((since, b, rec))
    long_failing.sort(key=lambda x: x[0])
    for since, b, rec in long_failing[:MAX_LINES]:
        lines.append(f"`{b.key}` ({b.company}): {rec.get('status')} for {(now - since).days} days: {_reason(rec.get('error'))}")
    if len(long_failing) > MAX_LINES:
        lines.append(f"... and {len(long_failing) - MAX_LINES} more boards failing for {days:g}+ days")

    stuck = [e for e in state.outbox.values() if int(e.get("attempts") or 0) >= 3]
    if stuck:
        where = "written to the jobs sheet" if cfg.get("delivery") == "sheet" else "sent to Discord"
        lines.append(f"{len(stuck)} alert(s) could not be {where} after 3+ tries (still retrying)")
    return lines


def due(state, now, cfg) -> bool:
    if not cfg.get("health_alert", True):
        return False
    last = dates.to_datetime(state.meta.get("health_sent"))
    return last is None or now - last >= timedelta(hours=float(cfg.get("health_alert_hours") or 24))


def payload(lines: list[str]) -> dict:
    body = "\n".join(f"• {ln}" for ln in lines)
    return {
        "content": "",
        "embeds": [{
            "title": "job-noti: something needs attention",
            "description": body[:4000],
            "color": 0x6B7280,
            "footer": {"text": "Sent at most once a day. `python -m jobnoti check` tests every board; "
                               "README, Known limitations, has the Workday runner fix."},
        }],
        "allowed_mentions": {"parse": []},
    }


def maybe_send(state, boards, now, cfg, webhook, log=print, extra=None) -> bool:
    """Send the health alert if it is due and there is something to report. Never raises.
    `extra`: a callable returning more lines (called only when the alert is due)."""
    if not due(state, now, cfg):
        return False
    lines = problems(state, boards, now, cfg)
    if extra:
        try:
            lines += [ln for ln in extra() if ln]
        except Exception as e:  # e.g. the sheet is unreachable: report the rest anyway
            log(f"Health alert: extra checks failed ({type(e).__name__})")
    if not lines:
        return False
    try:
        webhook.send_payload(payload(lines))
    except Exception as e:  # the health alert must never fail the run
        log(f"Health alert not sent: {type(e).__name__}: {str(e)[:150]}")
        return False
    state.meta["health_sent"] = dates.iso(now)
    log(f"Health alert sent ({len(lines)} item(s))")
    return True
