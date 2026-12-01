"""Grouped Discord pings from the jobs sheet's resume ratings (`python -m jobnoti notify-ratings`).

The Claude rating task scores every new `Jobs` row against every active resume (columns N-S). This
command then sends, per person, ONE message pinging only them with all their jobs scoring at least
`ping_threshold` that they were not pinged about yet (more than 10 jobs: further messages of up to 10
cards, without a second ping). After each message it appends "Name <time>" to the `notified` column of
those rows, so a re-run never pings twice; a failed send leaves the column alone and the next run
retries. Jobs below the threshold stay in the sheet only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from . import dates
from .notify import MAX_EMBEDS, Notification, NotifyError, pack
from .sheets import JOBS_TAB, RESUMES_TAB, SheetClient, col_letter, now_iso, settings

SCORE_RE = re.compile(r"^(.+?)\s*[:=–-]?\s+(\d{1,3})(?:\s*/\s*100)?$|^(.+?)\s*[:=]\s*(\d{1,3})(?:\s*/\s*100)?$")
NOTIFIED_RE = re.compile(r"^(.*\S)\s+\d{4}-\d\d-\d\dT\S*$")
WORKPLACE_KEYS = {"Remote": "remote", "Hybrid": "hybrid", "On-site": "onsite"}


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("true", "yes", "y", "1", "x", "✓", "active")


def parse_scores(text: str) -> dict[str, int]:
    """'Skyler 82; Jordan 55' -> {'skyler': 82, 'jordan': 55} (names compared case-insensitively)."""
    out = {}
    for part in re.split(r"[;\n]", text or ""):
        m = SCORE_RE.match(part.strip())
        if m:
            name, score = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            out[name.strip().lower()] = min(100, int(score))
    return out


def parse_notified(text: str) -> set[str]:
    """'Skyler 2026-12-02T20:05:00Z; Jordan 2026-12-02T20:06:00Z' -> {'skyler', 'jordan'}."""
    out = set()
    for part in (text or "").split(";"):
        part = part.strip()
        if part:
            m = NOTIFIED_RE.match(part)
            out.add((m.group(1) if m else part).strip().lower())
    return out


@dataclass
class Person:
    name: str
    user_id: str


@dataclass
class Row:
    number: int            # sheet row number (1 = headers)
    cells: dict[str, str]
    scores: dict[str, int]
    notified: str          # current text of the notified column
    names_notified: set[str] = field(default_factory=set)

    def get(self, key: str) -> str:
        return (self.cells.get(key) or "").strip()


def _table(values: list[list[str]]) -> tuple[list[str], list[dict[str, str]]]:
    if not values:
        return [], []
    headers = [str(h).strip().lower() for h in values[0]]
    rows = [{h: (r[i] if i < len(r) else "") for i, h in enumerate(headers) if h} for r in values[1:]]
    return headers, rows


def read_people(client: SheetClient, log=print) -> list[Person]:
    _, rows = _table(client.get_values(f"{RESUMES_TAB}!A1:Z"))
    people = []
    for r in rows:
        name = (r.get("name") or "").strip()
        uid = re.sub(r"\D", "", r.get("discord_user_id") or "")
        if not name or ("active" in r and str(r.get("active")).strip() and not _truthy(r.get("active"))):
            continue
        if not uid:
            log(f"  Resumes: {name} has no discord_user_id: not pinged")
            continue
        people.append(Person(name, uid))
    return people


def read_rated_rows(client: SheetClient) -> tuple[str, list[Row]]:
    """Rows rated by the Claude task, and the column letter of `notified`."""
    headers, rows = _table(client.get_values(f"{JOBS_TAB}!A1:T"))
    if "notified" not in headers or "all_scores" not in headers:
        raise NotifyError(f"tab {JOBS_TAB} has no notified/all_scores header (run `python -m jobnoti setup-sheet`)")
    col = col_letter(headers.index("notified"))
    out = []
    for i, r in enumerate(rows, start=2):
        if (r.get("rating_status") or "").strip().lower() != "rated":
            continue
        out.append(Row(i, r, parse_scores(r.get("all_scores", "")), r.get("notified", ""),
                       parse_notified(r.get("notified", ""))))
    return col, out


def _score_color(score: int) -> int:
    return 0x22C55E if score >= 85 else 0x3B82F6 if score >= 70 else 0xF59E0B


def row_note(row: Row, person: Person, score: int, cfg: dict, now) -> Notification:
    tz = ZoneInfo(cfg["timezone"])
    posted = row.get("posted")
    dt = dates.to_datetime(posted) if posted else None
    why = row.get("why") if row.get("best_resume").lower() == person.name.lower() else ""
    location = row.get("location")
    return Notification(
        title=row.get("title") or "(untitled)",
        url=row.get("url"),
        company=row.get("company"),
        summary="",
        requirements=row.get("requirements"),
        salary=row.get("salary") or None,
        posted=dates.format_posted(posted, now, tz, cfg["timezone_label"]) if dt else (posted or "—"),
        location=location.split(" · also in: ")[0],
        category=row.get("category"),
        sort_key=dt.timestamp() if dt else 0,
        posted_exact=bool(dt) and not dates.DATE_ONLY.match(dates.display_value(posted, tz)),
        workplace=WORKPLACE_KEYS.get(row.get("workplace")),
        layout=cfg.get("alert_layout") or "fields",
        color=_score_color(score),
        found=dates.format_short(row.get("found_at"), tz, cfg["timezone_label"]) if row.get("found_at") else "",
        match=" · ".join(x for x in (person.name, f"{score}/100", why) if x),
    )


def threshold(client: SheetClient, cfg: dict, log=print) -> int:
    value = settings(client).get("ping_threshold")
    try:
        return int(float(value)) if value else int(cfg.get("ping_threshold", 70))
    except ValueError:
        log(f"  Settings: ping_threshold {value!r} is not a number; using {cfg.get('ping_threshold', 70)}")
        return int(cfg.get("ping_threshold", 70))


def notify_ratings(client: SheetClient, webhook, cfg: dict, now=None, log=print) -> dict:
    """Send the grouped pings. Returns counts: people, messages, jobs, failed."""
    now = now or dates.utcnow()
    limit = threshold(client, cfg, log)
    people = read_people(client, log)
    col, rows = read_rated_rows(client)
    stats = {"people": 0, "messages": 0, "jobs": 0, "failed": 0}
    log(f"{len(rows)} rated row(s), {len(people)} active resume(s), ping threshold {limit}")
    for person in people:
        key = person.name.lower()
        mine = [(r, r.scores[key]) for r in rows
                if key in r.scores and r.scores[key] >= limit and key not in r.names_notified]
        if not mine:
            continue
        mine.sort(key=lambda rs: (-rs[1], -rs[0].number))
        notes = [row_note(r, person, s, cfg, now) for r, s in mine]
        by_note = {id(n): r for n, (r, _) in zip(notes, mine)}
        groups = pack(notes, max_embeds=MAX_EMBEDS)
        total = len(notes)
        stats["people"] += 1
        for i, group in enumerate(groups):
            if i == 0:
                head = f"**{person.name}: {total} new job{'s' if total != 1 else ''} match{'es' if total == 1 else ''} your resume**"
                content, mentions = f"<@{person.user_id}> {head}", [person.user_id]
            else:
                content, mentions = f"**{person.name}: more matches ({i + 1}/{len(groups)})**", []
            try:
                webhook.send_batch(group, content=content, mentions=mentions)
            except NotifyError as e:
                stats["failed"] += 1
                log(f"  {person.name}: send failed ({e}); their remaining jobs are retried next run")
                break
            stats["messages"] += 1
            stats["jobs"] += len(group)
            stamp = now_iso()
            data = []
            for n in group:
                r = by_note[id(n)]
                r.notified = (r.notified + "; " if r.notified.strip() else "") + f"{person.name} {stamp}"
                r.names_notified.add(key)
                data.append({"range": f"{JOBS_TAB}!{col}{r.number}", "values": [[r.notified]]})
            try:
                client.update(data)
            except NotifyError as e:
                stats["failed"] += 1
                log(f"  {person.name}: pinged, but marking the rows failed ({e}): they may be pinged again")
                break
        log(f"  {person.name}: {total} job(s) at or above {limit}")
    return stats
