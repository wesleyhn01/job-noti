"""Per-person Discord digests from the jobs sheet (`python -m jobnoti notify-ratings`).

Each person in the `Resumes` tab follows some profiles (column `profiles`; blank = all). Every new
`Jobs` row matching one of their profiles goes into THEIR message, whatever its score:

- the top `top_matches` (3) jobs by their resume score are full cards with Claude's reason;
- every other job follows as a compact ranked list (score, title link, company, location, pay);
- the message pings only that person, once; more than fits in one message continues without a ping.

The Claude rating task scores the rows first. A row it could not rate (`error`), or has not rated
`rating_wait_hours` after it was found, is still sent, marked "not rated", so a job never waits on
the rating. After each message, "Name <time>" is appended to the row's `notified` column, so a re-run
never sends a job to the same person twice; a failed send leaves it alone and the next run retries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from zoneinfo import ZoneInfo

from . import dates
from .notify import (MAX_EMBEDS, MAX_MESSAGE_CHARS, UNKNOWN_CHANNEL, Notification, NotifyError, _button,
                     embed_chars)
from .sheets import JOBS_TAB, RESUMES_TAB, SheetClient, col_letter, now_iso, settings

SCORE_RE = re.compile(r"^(.+?)\s*[:=–-]?\s+(\d{1,3})(?:\s*/\s*100)?$|^(.+?)\s*[:=]\s*(\d{1,3})(?:\s*/\s*100)?$")
NOTIFIED_RE = re.compile(r"^(.*\S)\s+\d{4}-\d\d-\d\dT\S*$")
WORKPLACE_KEYS = {"Remote": "remote", "Hybrid": "hybrid", "On-site": "onsite"}
MEDALS = ["🥇", "🥈", "🥉"]
LIST_CHARS = 3500  # per list embed (Discord allows 4,096 in a description)
GREY = 0x6B7280
# Settings-tab names that override config.yaml for this command.
SETTING_KEYS = ("strong_match_score", "top_matches", "rating_wait_hours", "notify_lookback_days", "notify_list_max")


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("true", "yes", "y", "1", "x", "✓", "active")


def _names(text: str) -> set[str]:
    return {p.strip().lower() for p in re.split(r"[,;\n]", text or "") if p.strip()}


def parse_scores(text: str) -> dict[str, int]:
    """'Skyler 82; Jordan 55' -> {'skyler': 82, 'jordan': 55} (names compared case-insensitively)."""
    out = {}
    for part in re.split(r"[;\n]", text or ""):
        m = SCORE_RE.match(part.strip())
        if m:
            name, score = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            out[name.strip().lower()] = min(100, int(score))
    return out


def parse_reasons(text: str, names: set[str]) -> dict[str, str]:
    """The `why` column, one line per scored resume: 'Skyler: strong Python/AWS match'. Only lines
    starting with a known name count (a reason may itself contain a colon)."""
    out = {}
    for line in (text or "").splitlines():
        name, sep, reason = line.partition(":")
        if sep and name.strip().lower() in names and reason.strip():
            out[name.strip().lower()] = reason.strip()
    return out


def parse_notified_times(text: str) -> dict[str, object]:
    """'Skyler 2026-12-02T20:05:00Z; …' -> {'skyler': datetime} (the latest stamp per name)."""
    out = {}
    for part in (text or "").split(";"):
        name, _, stamp = part.strip().rpartition(" ")
        dt = dates.to_datetime(stamp)
        if name and dt and (name.lower() not in out or dt > out[name.lower()]):
            out[name.strip().lower()] = dt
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
    profiles: set[str] = field(default_factory=set)  # lower-case profile names; empty = every profile
    row_number: int = 0    # in the Resumes tab
    thread_id: str = ""    # their forum thread (discord_threads: true), saved in the Resumes tab

    @property
    def key(self) -> str:
        return self.name.lower()

    def follows(self, row_profiles: set[str]) -> bool:
        return not self.profiles or bool(self.profiles & row_profiles)


@dataclass
class Row:
    number: int            # sheet row number (1 = headers)
    cells: dict[str, str]
    notified: str          # current text of the notified column
    names_notified: set[str] = field(default_factory=set)

    def get(self, key: str) -> str:
        return (self.cells.get(key) or "").strip()

    @property
    def status(self) -> str:
        return self.get("rating_status").lower()

    @property
    def profiles(self) -> set[str]:
        return _names(self.get("profiles"))


@dataclass
class Pick:
    """One job in one person's digest."""
    row: Row
    score: int | None      # None: not rated (yet, or the rating failed)
    reason: str = ""

    def rank_key(self):
        dt = dates.to_datetime(self.row.get("posted")) or dates.to_datetime(self.row.get("found_at"))
        return (self.score is None, -(self.score or 0), -(dt.timestamp() if dt else 0), self.row.number)


def _table(values: list[list[str]]) -> tuple[list[str], list[dict[str, str]]]:
    if not values:
        return [], []
    headers = [str(h).strip().lower() for h in values[0]]
    rows = [{h: (r[i] if i < len(r) else "") for i, h in enumerate(headers) if h} for r in values[1:]]
    return headers, rows


def read_people(client: SheetClient, known_profiles: list[str] | None = None, log=print,
                headers_out: list | None = None) -> list[Person]:
    headers, rows = _table(client.get_values(f"{RESUMES_TAB}!A1:Z"))
    if headers_out is not None:
        headers_out[:] = headers
    known = {p.lower() for p in known_profiles or []}
    people = []
    for number, r in enumerate(rows, start=2):
        name = (r.get("name") or "").strip()
        raw_uid = str(r.get("discord_user_id") or "").strip()
        uid = re.sub(r"\D", "", raw_uid)
        if not name or ("active" in r and str(r.get("active")).strip() and not _truthy(r.get("active"))):
            continue
        if not uid:
            log(f"  Resumes: {name} has no discord_user_id: not notified")
            continue
        if not 17 <= len(uid) <= 20 or re.search(r"[eE][+-]?\d|[.,]", raw_uid):
            # Typed into the sheet as a number, Google keeps ~15 digits (1.23457E+17): the ID is lost.
            log(f"  Resumes: {name}'s discord_user_id {raw_uid!r} is not a whole Discord ID (17-20 digits). "
                "Format column B as Plain text (Format -> Number -> Plain text; setup-sheet does this) "
                "and paste the ID again: not notified")
            continue
        profiles = _names(r.get("profiles", ""))
        unknown = profiles - known if known else set()
        if unknown:
            log(f"  Resumes: {name} follows unknown profile(s) {', '.join(sorted(unknown))} "
                f"(profiles.yaml has: {', '.join(known_profiles)})")
        thread = re.sub(r"\D", "", r.get("discord_thread_id") or "")
        people.append(Person(name, uid, profiles, number, thread))
    return people


def header_column(client: SheetClient, tab: str, headers: list[str], name: str) -> str:
    """Column letter of header `name` in `tab`, adding it after the last header when missing."""
    if name in headers:
        return col_letter(headers.index(name))
    while headers and not headers[-1]:
        headers.pop()
    col = col_letter(len(headers))
    client.update([{"range": f"{tab}!{col}1", "values": [[name]]}])
    headers.append(name)
    return col


def read_rows(client: SheetClient) -> tuple[str, list[Row]]:
    """Every `Jobs` row, and the column letter of `notified`."""
    headers, rows = _table(client.get_values(f"{JOBS_TAB}!A1:T"))
    if "notified" not in headers or "all_scores" not in headers:
        raise NotifyError(f"tab {JOBS_TAB} has no notified/all_scores header (run `python -m jobnoti setup-sheet`)")
    col = col_letter(headers.index("notified"))
    return col, [Row(i, r, r.get("notified", ""), parse_notified(r.get("notified", ""))) for i, r in enumerate(rows, start=2)]


def options(client: SheetClient, cfg: dict, log=print) -> dict[str, float]:
    """config.yaml values, overridden by same-named rows of the sheet's Settings tab."""
    out = {k: float(cfg[k]) for k in SETTING_KEYS}
    for k, v in settings(client).items():
        if k in out and v:
            try:
                out[k] = float(v)
            except ValueError:
                log(f"  Settings: {k} {v!r} is not a number; using {out[k]:g}")
    return out


def picks_for(person: Person, rows: list[Row], opts: dict, now, people_names: set[str]) -> list[Pick]:
    """This person's new jobs, best first: every row of a profile they follow that is rated, failed to
    rate, or has waited rating_wait_hours, found within notify_lookback_days, not sent to them yet."""
    wait = timedelta(hours=opts["rating_wait_hours"])
    lookback = timedelta(days=opts["notify_lookback_days"])
    out = []
    for r in rows:
        if not r.get("job_key") or person.key in r.names_notified or not person.follows(r.profiles):
            continue
        found = dates.to_datetime(r.get("found_at"))
        if found and now - found > lookback:
            continue
        if r.status == "rated":
            score = parse_scores(r.get("all_scores")).get(person.key)  # None: their resume was not scored
            reasons = parse_reasons(r.get("why"), people_names)
            reason = reasons.get(person.key) or (r.get("why") if not reasons and r.get("best_resume").lower() == person.key else "")
            out.append(Pick(r, score, reason))
        elif r.status == "error" or (found is None or now - found >= wait):
            out.append(Pick(r, None))
        # else: waiting for the rating task
    return sorted(out, key=Pick.rank_key)


def card(p: Pick, rank: int, cfg: dict, now) -> Notification:
    row, tz = p.row, ZoneInfo(cfg["timezone"])
    posted = row.get("posted")
    dt = dates.to_datetime(posted) if posted else None
    score = f"{p.score}/100" if p.score is not None else "not rated"
    return Notification(
        title=row.get("title") or "(untitled)",
        url=row.get("url"),
        company=row.get("company"),
        summary="",
        requirements=row.get("requirements"),
        salary=row.get("salary") or None,
        posted=dates.format_posted(posted, now, tz, cfg["timezone_label"]) if dt else (posted or "—"),
        location=row.get("location").split(" · also in: ")[0],
        category=row.get("category"),
        sort_key=dt.timestamp() if dt else 0,
        posted_exact=bool(dt) and not dates.DATE_ONLY.match(dates.display_value(posted, tz)),
        workplace=WORKPLACE_KEYS.get(row.get("workplace")),
        layout="fields",
        color=_score_color(p.score),
        found=dates.format_short(row.get("found_at"), tz, cfg["timezone_label"]) if row.get("found_at") else "",
        profiles=[x.strip() for x in row.get("profiles").split(",") if x.strip()],
        match=" · ".join(x for x in (f"{MEDALS[rank] if rank < 3 else f'#{rank + 1}'} {score}", p.reason) if x),
    )


def _score_color(score: int | None) -> int:
    if score is None:
        return GREY
    return 0x22C55E if score >= 85 else 0x3B82F6 if score >= 70 else 0xF59E0B


def _short(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def list_line(p: Pick, rank: int, strong: float) -> str:
    row = p.row
    score = "–" if p.score is None else f"**{p.score}**" + (" ⭐" if p.score >= strong else "")
    title = _short(row.get("title"), 90).replace("[", "(").replace("]", ")")
    url = row.get("url").replace(")", "%29").replace(" ", "%20")
    link = f"[{title}]({url})" if url.startswith("http") else title
    where = row.get("location").split(" · also in: ")[0]
    extra = " · ".join(x for x in (_short(row.get("company"), 40), _short(where, 40), row.get("workplace"),
                                   _short(row.get("salary"), 30)) if x)
    return f"`#{rank + 1}` {score} · {link} — {extra}"


@dataclass
class Message:
    content: str
    mentions: list[str]
    embeds: list[dict]
    buttons: list[dict]
    rows: list[Row]


def build_messages(person: Person, picks: list[Pick], opts: dict, cfg: dict, now) -> list[Message]:
    """The digest as Discord messages: ping + headline, top cards, then the ranked list."""
    top_n = int(opts["top_matches"])
    strong = opts["strong_match_score"]
    scored = [p for p in picks if p.score is not None]
    top = scored[:top_n]
    top_ids = {id(p) for p in top}
    rest = [p for p in picks if id(p) not in top_ids]
    cap = int(opts["notify_list_max"])
    shown, hidden = rest[:cap], rest[cap:]

    # (embed, rows it covers, button)
    blocks: list[tuple[dict, list[Row], dict | None]] = []
    for i, p in enumerate(top):
        n = card(p, i, cfg, now)
        blocks.append((n.embed(), [p.row], _button(n)))
    lines, line_rows = [], []

    def flush_list():
        if lines:
            title = "More new jobs for you" if not any(b[0].get("_list") for b in blocks) else "More new jobs (continued)"
            e = {"title": title, "description": "\n".join(lines), "color": GREY, "_list": True}
            blocks.append((e, list(line_rows), None))
            lines.clear()
            line_rows.clear()

    for i, p in enumerate(shown, start=len(top)):
        ln = list_line(p, i, strong)
        if lines and sum(len(x) + 1 for x in lines) + len(ln) > LIST_CHARS:
            flush_list()
        lines.append(ln)
        line_rows.append(p.row)
    if hidden:
        lines.append(f"… and {len(hidden)} more in the jobs sheet")
        line_rows.extend(p.row for p in hidden)
    flush_list()
    if blocks and blocks[-1][0].get("_list"):
        blocks[-1][0]["footer"] = {"text": f"Scores: Claude, against {person.name}'s resume · ⭐ {strong:g}+ · "
                                           "every job is also in the jobs sheet"}

    n_strong = sum(1 for p in scored if p.score >= strong)
    unrated = len(picks) - len(scored)
    head = f"**{person.name}: {len(picks)} new job{'s' if len(picks) != 1 else ''}**"
    bits = [f"{n_strong} strong match{'es' if n_strong != 1 else ''} ({strong:g}+)"]
    if top:
        bits.append(f"your top {len(top)} first" if len(top) > 1 else "your top match first")
    if unrated:
        bits.append(f"{unrated} not rated")

    messages: list[Message] = []
    cur: list = []
    size = 0
    for b in blocks:
        c = embed_chars(b[0])
        if cur and (len(cur) >= MAX_EMBEDS or size + c > MAX_MESSAGE_CHARS):
            messages.append(cur)
            cur, size = [], 0
        cur.append(b)
        size += c
    if cur:
        messages.append(cur)
    out = []
    for i, group in enumerate(messages):
        if i == 0:
            content, mentions = f"<@{person.user_id}> {head} · " + " · ".join(bits), [person.user_id]
        else:
            content, mentions = f"**{person.name}: new jobs, continued ({i + 1}/{len(messages)})**", []
        embeds = [{k: v for k, v in e.items() if k != "_list"} for e, _, _ in group]
        rows = [r for _, rs, _ in group for r in rs]
        out.append(Message(content, mentions, embeds, [btn for _, _, btn in group if btn], rows))
    return out


def payload(m: Message, buttons: bool = True) -> dict:
    body = {"content": m.content, "embeds": m.embeds, "allowed_mentions": {"parse": [], "users": m.mentions}}
    if buttons and m.buttons:
        body["components"] = [{"type": 1, "components": m.buttons[i:i + 5]} for i in range(0, len(m.buttons), 5)]
    return body


def send(webhook, m: Message, thread_id: str | None = None, thread_name: str | None = None) -> dict:
    """Send one message; if Discord refuses the Apply buttons, again without them."""
    body = payload(m, buttons=getattr(webhook, "buttons", True))
    try:
        return webhook.send_payload(body, thread_id=thread_id, thread_name=thread_name) or {}
    except NotifyError as e:
        if not (e.permanent and body.get("components")) or e.code == UNKNOWN_CHANNEL:
            raise
        webhook.buttons = False
        return webhook.send_payload(payload(m, buttons=False), thread_id=thread_id, thread_name=thread_name) or {}


class Destination:
    """Where one person's digest goes: their own webhook (a private channel), else their forum thread
    on the main webhook (discord_threads: true; created on first use, its id saved in the Resumes tab),
    else the main webhook's channel."""

    def __init__(self, person: Person, webhook, threads: bool, client: SheetClient, thread_col, log=print):
        self.person, self.webhook, self.threads, self.client = person, webhook, threads, client
        self.thread_col, self.log = thread_col, log

    def send(self, m: Message, retry: bool = True) -> None:
        p = self.person
        thread_id = p.thread_id if self.threads and p.thread_id else None
        thread_name = f"{p.name} · new jobs" if self.threads and not thread_id else None
        try:
            resp = send(self.webhook, m, thread_id, thread_name)
        except NotifyError as e:
            if thread_id and e.code == UNKNOWN_CHANNEL and retry:
                self.log(f"  {p.name}: their thread is gone; opening a new one")
                p.thread_id = ""
                return self.send(m, retry=False)
            raise
        if thread_name:
            p.thread_id = str(resp.get("channel_id") or "")
            if p.thread_id and self.thread_col:
                try:
                    self.client.update([{"range": f"{RESUMES_TAB}!{self.thread_col}{p.row_number}",
                                         "values": [[p.thread_id]]}])
                except NotifyError as e:
                    self.log(f"  {p.name}: thread opened, but saving its id failed ({e}): next run opens another")


def render(m: Message) -> str:
    """A message as plain text (dry runs)."""
    out = [m.content]
    for e in m.embeds:
        out.append(f"  ┃ {e.get('title', '')}" + (f" — {e['author']['name']}" if e.get("author") else ""))
        for f in e.get("fields") or []:
            if f["name"][:1] in ("🎯", "📊"):
                out.append(f"  ┃   {f['value']}")
        for line in (e.get("description") or "").splitlines():
            out.append(f"  ┃   {line}")
    return "\n".join(out)


def notify_ratings(client: SheetClient, webhook, cfg: dict, now=None, log=print, person_hooks: dict | None = None,
                   dry_run: bool = False) -> dict:
    """Send each person their digest. Returns counts: people, messages, jobs, failed, sent (per person).
    dry_run: print the messages instead; nothing is sent or written to the sheet."""
    now = now or dates.utcnow()
    opts = options(client, cfg, log)
    headers: list[str] = []
    people = read_people(client, [p.name for p in cfg.get("profiles") or []], log, headers_out=headers)
    threads = bool(cfg.get("discord_threads"))
    thread_col = header_column(client, RESUMES_TAB, headers, "discord_thread_id") \
        if threads and people and not dry_run else None
    col, rows = read_rows(client)
    names = {p.key for p in people}
    stats = {"people": 0, "messages": 0, "jobs": 0, "failed": 0, "sent": {}}
    log(f"{len(rows)} row(s) in the sheet, {len(people)} active person(s); strong match {opts['strong_match_score']:g}+, "
        f"top {int(opts['top_matches'])} as cards")
    for person in people:
        picks = picks_for(person, rows, opts, now, names)
        if not picks:
            log(f"  {person.name}: nothing new")
            continue
        own = (person_hooks or {}).get(person.key)
        dest = Destination(person, own or webhook, threads and not own, client, thread_col, log)
        stats["people"] += 1
        msgs = build_messages(person, picks, opts, cfg, now)
        sent_jobs = 0
        for m in msgs:
            if dry_run:
                where = "own channel" if own else f"thread '{person.name} · new jobs'" if dest.threads else "channel"
                log(f"\n----- to {person.name} ({where}) -----\n{render(m)}")
                stats["messages"] += 1
                sent_jobs += len(m.rows)
                continue
            try:
                dest.send(m)
            except NotifyError as e:
                stats["failed"] += 1
                log(f"  {person.name}: send failed ({e}); their remaining jobs are retried next run")
                break
            stats["messages"] += 1
            sent_jobs += len(m.rows)
            stamp = now_iso()
            data = []
            for r in m.rows:
                r.notified = (r.notified + "; " if r.notified.strip() else "") + f"{person.name} {stamp}"
                r.names_notified.add(person.key)
                data.append({"range": f"{JOBS_TAB}!{col}{r.number}", "values": [[r.notified]]})
            try:
                client.update(data)
            except NotifyError as e:
                stats["failed"] += 1
                log(f"  {person.name}: sent, but marking the rows failed ({e}): they may be sent again")
                break
        stats["jobs"] += sent_jobs
        stats["sent"][person.name] = sent_jobs
        where = "own channel" if own else "thread" if dest.threads else "channel"
        log(f"  {person.name}: {sent_jobs} of {len(picks)} job(s) {'would be ' if dry_run else ''}sent in "
            f"{len(msgs)} message(s) ({where})")
    return stats


# -- weekly recap -----------------------------------------------------------------------------------
def recap_due(now, cfg: dict, last_sent) -> bool:
    """True from recap_day at recap_time (Eastern) until a recap is sent, at most once in 6 days."""
    day = str(cfg.get("recap_day") or "").strip().lower()[:3]
    if not day:
        return False
    from .config import WEEKDAYS
    tz = ZoneInfo(cfg["timezone"])
    local = now.astimezone(tz)
    hh, mm = (int(x) for x in str(cfg.get("recap_time") or "15:00").split(":"))
    back = (local.weekday() - WEEKDAYS.index(day)) % 7
    slot = (local - timedelta(days=back)).replace(hour=hh, minute=mm, second=0, microsecond=0)
    if slot > local:
        slot -= timedelta(days=7)
    if local - slot > timedelta(days=1):  # missed by more than a day: wait for next week
        return False
    return last_sent is None or now - last_sent > timedelta(days=6)


def recap_messages(person: Person, rows: list[Row], opts: dict, cfg: dict, now, days: int = 7) -> Message | None:
    """One message: what this person was sent in the last `days`, their best `recap_top` jobs, counts."""
    since = now - timedelta(days=days)
    picks = []
    for r in rows:
        sent = parse_notified_times(r.notified).get(person.key)
        if sent and sent >= since:
            picks.append(Pick(r, parse_scores(r.get("all_scores")).get(person.key)))
    if not picks:
        return None
    picks.sort(key=Pick.rank_key)
    strong = opts["strong_match_score"]
    scored = [p.score for p in picks if p.score is not None]
    best = [p for p in picks if p.score is not None][:int(cfg.get("recap_top") or 5)]
    companies = len({p.row.get("company") for p in picks})
    lines = [list_line(p, i, strong) for i, p in enumerate(best)] or ["No scored jobs this week."]
    stats = [f"**{len(picks)}** jobs sent", f"**{sum(1 for s in scored if s >= strong)}** strong matches ({strong:g}+)",
             f"from **{companies}** companies"]
    if scored:
        stats.append(f"average score **{sum(scored) / len(scored):.0f}**")
    embed = {"title": f"Your best {len(best)} of the week" if best else "This week",
             "description": "\n".join(lines)[:4000], "color": 0x3B82F6,
             "fields": [{"name": "📊 Week", "value": " · ".join(stats), "inline": False}],
             "footer": {"text": f"Last {days} days · every job is in the jobs sheet"}}
    return Message(f"<@{person.user_id}> **{person.name}: your week in jobs**", [person.user_id], [embed], [], [])


def send_recaps(client: SheetClient, webhook, cfg: dict, now=None, log=print, person_hooks: dict | None = None,
                dry_run: bool = False) -> dict:
    now = now or dates.utcnow()
    opts = options(client, cfg, log)
    people = read_people(client, [p.name for p in cfg.get("profiles") or []], log)
    _, rows = read_rows(client)
    threads = bool(cfg.get("discord_threads"))
    out = {"people": 0, "failed": 0}
    for person in people:
        m = recap_messages(person, rows, opts, cfg, now)
        if not m:
            log(f"  {person.name}: no jobs sent this week, no recap")
            continue
        if dry_run:
            log(f"\n----- recap to {person.name} -----\n{render(m)}")
            out["people"] += 1
            continue
        own = (person_hooks or {}).get(person.key)
        try:
            Destination(person, own or webhook, threads and not own, client, None, log).send(m)
            out["people"] += 1
        except NotifyError as e:
            out["failed"] += 1
            log(f"  {person.name}: recap not sent ({e})")
    return out


# -- rating task watchdog ----------------------------------------------------------------------------
def rating_health(client: SheetClient, cfg: dict, now) -> list[str]:
    """Health-alert lines when the Claude rating task looks stopped or behind, or a resume has no summary."""
    tz, label = ZoneInfo(cfg["timezone"]), cfg["timezone_label"]
    _, rows = read_rows(client)
    unrated = [r for r in rows if r.get("job_key") and not r.status]
    stale_after = timedelta(hours=float(cfg.get("rating_alert_hours") or 12))
    stale = [r for r in unrated if (dates.to_datetime(r.get("found_at")) or now) <= now - stale_after]
    rated = [dt for dt in (dates.to_datetime(r.get("rated_at")) for r in rows) if dt]
    last = max(rated) if rated else None
    last_txt = f"last rating {dates.format_short(dates.iso(last), tz, label)}" if last else "no row rated yet"
    out = []
    if stale:
        oldest = min(dates.to_datetime(r.get("found_at")) for r in stale)
        out.append(f"Claude rating task: {len(stale)} job(s) found over {stale_after.total_seconds() / 3600:g} h ago "
                   f"are still unrated (oldest {dates.format_short(dates.iso(oldest), tz, label)}; {last_txt}). "
                   "Check the scheduled task in claude.ai: it may have stopped, lost its Google connectors, "
                   "or hit the plan's usage limits. Unrated jobs are still sent, without scores.")
    backlog = float(cfg.get("rating_backlog_alert") or 0)
    if backlog and len(unrated) > backlog and not stale:
        out.append(f"Claude rating task: {len(unrated)} rows wait to be rated ({last_txt}); it rates up to 200 a run, "
                   "so some may go out unscored. Narrow broad profiles if this keeps happening.")
    if rated:
        headers, res = _table(client.get_values(f"{RESUMES_TAB}!A1:Z"))
        if "summary" in headers:
            missing = [r.get("name") for r in res if r.get("name") and r.get("discord_user_id")
                       and (not str(r.get("active", "")).strip() or _truthy(r.get("active")))
                       and not (r.get("summary") or "").strip()]
            if missing:
                out.append(f"Resumes without a summary: {', '.join(missing)}. If the rating task ran since they "
                           "were added, it could not open the resume (check resume_url, and that the file is in "
                           "your Drive); until then their jobs go out unscored.")
    return out
