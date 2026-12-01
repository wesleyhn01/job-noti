"""Date parsing and display ("Nov 28, 2026 9:14 AM ET · 2 days ago")."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_epoch(v) -> str | None:
    """Epoch seconds or milliseconds -> ISO UTC."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if n > 1e11:
        n /= 1000
    return iso(datetime.fromtimestamp(n, timezone.utc))


def normalize(value) -> str | None:
    """Any timestamp/date a platform sends -> ISO UTC timestamp, or 'YYYY-MM-DD' when there is no time.
    Exactly midnight UTC is how many platforms encode a bare date, so it becomes a bare date too."""
    out = _normalize(value)
    if out and out.endswith("T00:00:00Z"):
        return out[:10]
    return out


def _normalize(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return from_epoch(value)
    s = str(value).strip()
    if not s:
        return None
    if s.isdigit():
        return from_epoch(s)
    if DATE_ONLY.match(s):
        return s
    m = re.match(r"^(\d{4}-\d{2}-\d{2})T00:00:00(?:\.0+)?(?:Z|[+-]00:?00)?$", s)
    if m:  # midnight UTC is how several platforms encode a bare date
        return m.group(1)
    t = s.replace(" UTC", "Z").replace("Z", "+00:00")
    t = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", t)  # +0000 -> +00:00
    t = re.sub(r"^(\d{4}-\d{2}-\d{2}) (\d)", r"\1T\2", t)
    try:
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return iso(dt)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)  # RFC 2822 (RSS pubDate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return iso(dt)
    except (TypeError, ValueError):
        pass
    m = re.match(r"^\w{3} (\w{3}) (\d{1,2}) 00:00:00 UTC (\d{4})$", s)  # SuccessFactors "Fri Nov 20 00:00:00 UTC 2026"
    if m:
        return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y").date().isoformat()
    for fmt in ("%m/%d/%Y", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%Y/%m/%d", "%a %b %d %H:%M:%S UTC %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def relative_days(text: str | None, today: date | None = None) -> str | None:
    """Workday listing text ('Posted Today', 'Posted 3 Days Ago', 'Posted 30+ Days Ago') -> 'YYYY-MM-DD'."""
    days = posted_days_ago(text)
    if days is None:
        return None
    today = today or utcnow().date()
    return (today - timedelta(days=days)).isoformat()


def posted_days_ago(text: str | None) -> int | None:
    """'Posted Today' -> 0, 'Posted Yesterday' -> 1, 'Posted 3 Days Ago' -> 3, '30+ Days Ago' -> 31."""
    if not text:
        return None
    t = text.lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\s*(\+)?\s*days?", t)
    if m:
        return int(m.group(1)) + (1 if m.group(2) else 0)
    return None


def to_datetime(value: str | None) -> datetime | None:
    """ISO timestamp or bare date (taken as midnight UTC) -> aware datetime."""
    if not value:
        return None
    if DATE_ONLY.match(value):
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def age_days(value: str | None, now: datetime) -> float | None:
    dt = to_datetime(value)
    if dt is None:
        return None
    return (now - dt).total_seconds() / 86400


def _plural(n: int, unit: str) -> str:
    return f"{n} {unit}{'' if n == 1 else 's'} ago"


def time_since(value: str, now: datetime, tz: ZoneInfo) -> str:
    if DATE_ONLY.match(value):
        days = (now.astimezone(tz).date() - date.fromisoformat(value)).days
        if days <= 0:
            return "today"
        return _plural(days, "day")
    dt = to_datetime(value)
    secs = max(0, (now - dt).total_seconds())
    if secs < 3600:
        return _plural(max(1, int(secs // 60)), "minute")
    if secs < 86400:
        return _plural(int(secs // 3600), "hour")
    return _plural(int(secs // 86400), "day")


def display_value(value: str, tz: ZoneInfo) -> str:
    """A timestamp at exactly local midnight (e.g. iCIMS '2026-11-20T05:00:00Z' for ET) is a date in disguise."""
    if DATE_ONLY.match(value):
        return value
    local = to_datetime(value).astimezone(tz)
    if (local.hour, local.minute, local.second) == (0, 0, 0):
        return local.date().isoformat()
    return value


def format_short(value: str | None, tz: ZoneInfo, label: str) -> str:
    """'Nov 30, 2:17 PM ET' (local time, no year): when job-noti found a posting."""
    dt = to_datetime(value)
    if dt is None:
        return ""
    local = dt.astimezone(tz)
    return f"{local.strftime('%b')} {local.day}, {local.hour % 12 or 12}:{local.strftime('%M')} {local.strftime('%p')} {label}"


def format_posted(value: str, now: datetime, tz: ZoneInfo, label: str) -> str:
    """'Nov 28, 2026 9:14 AM ET · 2 days ago' (or 'Nov 28, 2026 · 2 days ago' for a bare date)."""
    value = display_value(value, tz)
    if DATE_ONLY.match(value):
        d = date.fromisoformat(value)
        shown = f"{d.strftime('%b')} {d.day}, {d.year}"
    else:
        local = to_datetime(value).astimezone(tz)
        hour = local.hour % 12 or 12
        shown = f"{local.strftime('%b')} {local.day}, {local.year} {hour}:{local.strftime('%M')} {local.strftime('%p')} {label}"
    return f"{shown} · {time_since(value, now, tz)}"
