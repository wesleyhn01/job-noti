"""Discord webhook notifications: one embed ("card") per new posting; cards found together are sent as
one message of up to 10 (Discord's limits: 10 embeds and 6,000 characters per message), with an Apply
button per card under it."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

COLORS = {"Software": 0x3B82F6, "Cybersecurity": 0xDC2626, "IT": 0x16A34A, "Data": 0x8B5CF6}
GREY = 0x6B7280
PLATFORM_NAMES = {
    "greenhouse": "Greenhouse", "ashby": "Ashby", "lever": "Lever", "smartrecruiters": "SmartRecruiters",
    "workable": "Workable", "workday": "Workday", "phenom": "Phenom", "jibe": "Jibe", "eightfold": "Eightfold",
    "icims": "iCIMS", "successfactors": "SuccessFactors", "taleo": "Taleo", "dayforce": "Dayforce",
    "comeet": "Comeet", "oraclecloud": "Oracle Cloud", "bamboohr": "BambooHR", "recruitee": "Recruitee",
    "breezy": "Breezy", "cornerstone": "Cornerstone",
}
MAX_EMBEDS = 10           # per message (Discord)
MAX_MESSAGE_CHARS = 5800  # Discord allows 6,000 characters over all embeds of a message; kept under it
MAX_BUTTONS = 25          # 5 action rows of 5
WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+$")
WORKPLACE_LABEL = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}


class NotifyError(Exception):
    """Sending failed. The message never contains the webhook URL. `permanent`: Discord rejected this
    message itself (HTTP 4xx other than 429), so sending it again cannot succeed."""

    def __init__(self, message: str, permanent: bool = False, code: int | None = None):
        super().__init__(message)
        self.permanent = permanent
        self.code = code  # Discord's JSON error code, e.g. 10003 Unknown Channel (a deleted thread)


def _never_sent(e: requests.RequestException) -> bool:
    """True when the request certainly did not reach Discord (no connection was opened)."""
    if isinstance(e, (requests.ConnectTimeout, requests.exceptions.ProxyError, requests.exceptions.SSLError)):
        return True
    text = repr(e)
    return isinstance(e, requests.ConnectionError) and any(
        k in text for k in ("NewConnectionError", "NameResolutionError", "Failed to resolve", "Connection refused"))


UNKNOWN_CHANNEL = 10003
FORUM_NEEDS_THREAD = 220001


@dataclass
class Notification:
    title: str
    url: str
    company: str
    summary: str
    requirements: str
    salary: str | None
    posted: str
    location: str
    category: str
    sort_key: float  # posting time, epoch seconds
    workplace: str | None = None
    # sort_key is an exact time (not a bare date): Discord then shows it in each reader's time zone,
    # with a relative "x hours ago" that stays current instead of the text frozen at send time.
    posted_exact: bool = False
    profiles: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    also: list[tuple[str, str]] = field(default_factory=list)  # (location, url) of the same role elsewhere
    layout: str = "fields"     # "fields": labelled boxes; "lines": every detail on its own line
    color: int | None = None   # card colour (by salary when set), else by category
    source: str = ""           # platform the posting came from, e.g. "Workday"
    found: str = ""            # when job-noti found it, e.g. "Nov 30, 2:17 PM ET"
    # For the jobs sheet (delivery: sheet); empty for Discord delivery, so the queued state stays small.
    job_key: str = ""          # state key "ats/board#id": the sheet's unique row id
    description: str = ""      # plain-text description
    posted_iso: str = ""       # posted time (ISO) or date, as the platform gave it
    found_iso: str = ""        # when job-noti first saw it (ISO UTC)
    match: str = ""            # rating pings: "Skyler · 82/100 · why"

    def footer(self) -> str:
        if self.layout == "lines":
            parts = [self.location[:160], WORKPLACE_LABEL.get(self.workplace or "", ""), " + ".join(self.profiles)]
        else:
            parts = [f"via {self.source}" if self.source else "", f"found {self.found}" if self.found else "",
                     " + ".join(self.profiles)]
        return " · ".join(p for p in parts if p)

    def embed(self) -> dict:
        e = self._fields_embed() if self.layout != "lines" else self._lines_embed()
        if self.footer():
            e["footer"] = {"text": self.footer()[:2048]}
        if self.posted_exact and self.sort_key > 0:
            e["timestamp"] = datetime.fromtimestamp(self.sort_key, timezone.utc).isoformat()
        return e

    def _also_links(self, limit: int) -> str:
        links = [f"[{loc or 'link'}]({url})" for loc, url in self.also[:8]]
        text, more = "", len(self.also)
        for i, ln in enumerate(links):
            nxt = (text + " · " if text else "") + ln
            if len(nxt) + 12 > limit:
                break
            text, more = nxt, len(self.also) - i - 1
        return text + (f" +{more} more" if more else "")

    def _fields_embed(self) -> dict:
        def f(name, value, inline=True):
            return {"name": name, "value": (value or "—")[:1024], "inline": inline}
        fields = [f("🎯 Match", self.match, inline=False)] if self.match else []
        fields += [
            f("💰 Salary", self.salary or "Not listed"),
            f("📍 Location", self.location[:300] or "Not listed"),
            f("🏢 Workplace", WORKPLACE_LABEL.get(self.workplace or "", "Not stated")),
        ]
        if self.requirements:
            fields.append(f("🧰 Requirements", self.requirements))
        fields.append(f("🕒 Posted", self.posted_markup()))
        if self.also:
            fields.append(f("🌎 Also in", self._also_links(1000), inline=False))
        e = {"title": self.title[:256], "url": self.url, "author": {"name": self.company[:256]},
             "color": self.color if self.color is not None else COLORS.get(self.category, GREY), "fields": fields}
        if self.summary:
            e["description"] = self.summary[:4096]
        return e

    def _lines_embed(self) -> dict:
        lines = [self.company]
        if self.match:
            lines.append(f"**Match:** {self.match}")
        if self.summary:
            lines.append(self.summary)
        if self.requirements:
            lines.append(f"**Requirements:** {self.requirements}")
        if self.salary:
            lines.append(f"**Salary:** {self.salary}")
        lines.append(f"**Posted:** {self.posted_markup()}")
        if self.also:
            links = [f"[{loc or 'link'}]({url})" for loc, url in self.also[:8]]
            more = f" +{len(self.also) - 8} more" if len(self.also) > 8 else ""
            lines.append(f"**Also in:** {' · '.join(links)}{more}")
        return {"title": self.title[:256], "url": self.url, "description": "\n".join(lines)[:4096],
                "color": self.color if self.color is not None else COLORS.get(self.category, GREY)}

    def posted_markup(self) -> str:
        """Discord timestamp markup for an exact time; the plain text for a bare date (a date sent as
        midnight UTC would show as the previous evening in US time zones)."""
        if self.posted_exact and self.sort_key > 0:
            ts = int(self.sort_key)
            return f"<t:{ts}:f> · <t:{ts}:R>"
        return self.posted

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["also"] = [list(x) for x in self.also]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Notification":
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        d["also"] = [tuple(x) for x in d.get("also") or []]
        return cls(**d)

    def render_text(self, alias: dict[str, str]) -> str:
        """Plain-text preview. User ids are shown as @user1, @user2... (`alias` maps id -> label)."""
        out = [f"**{self.title}**  <{self.url}>", self.company]
        if self.summary:
            out.append(self.summary)
        if self.requirements:
            out.append(f"Requirements: {self.requirements}")
        if self.salary:
            out.append(f"Salary: {self.salary}")
        if self.layout != "lines":
            out.append(" · ".join(x for x in (self.location, WORKPLACE_LABEL.get(self.workplace or "", "")) if x))
        out.append(f"Posted: {self.posted}")
        if self.also:
            out.append("Also in: " + " · ".join(loc or url for loc, url in self.also))
        out.append(f"[{self.footer()}]")
        if self.mentions:
            out.append(" ".join(alias.get(m, "@user") for m in self.mentions))
        return "\n".join(out)


def embed_chars(e: dict) -> int:
    """Characters Discord counts toward the 6,000 per message: title, description, author, footer, fields."""
    n = len(e.get("title", "")) + len(e.get("description", "")) + len((e.get("author") or {}).get("name", ""))
    n += len((e.get("footer") or {}).get("text", ""))
    return n + sum(len(f["name"]) + len(f["value"]) for f in e.get("fields", []))


def pack(notes: list[Notification], max_embeds: int = MAX_EMBEDS,
         max_chars: int | None = MAX_MESSAGE_CHARS) -> list[list[Notification]]:
    """Split notifications into messages within Discord's per-message limits, keeping their order.
    max_chars None: count only (the jobs sheet has no per-message character limit)."""
    out, cur, size = [], [], 0
    for n in notes:
        c = embed_chars(n.embed()) if max_chars else 0
        if cur and (len(cur) >= max_embeds or (max_chars and size + c > max_chars)):
            out.append(cur)
            cur, size = [], 0
        cur.append(n)
        size += c
    if cur:
        out.append(cur)
    return out


def _button(n: Notification) -> dict | None:
    if not re.match(r"^https?://", n.url or "") or len(n.url) > 512:
        return None
    label = f"Apply · {n.title}"
    return {"type": 2, "style": 5, "label": label if len(label) <= 80 else label[:79] + "…", "url": n.url}


def batch_payload(notes: list[Notification], buttons: bool = True, content: str | None = None,
                  mentions: list[str] | None = None) -> dict:
    """One message: the cards, the mentions of every card (once each), an Apply button per card.
    `content` and `mentions` replace the default text and the users pinged (rating pings)."""
    if mentions is None:
        mentions = []
        for n in notes:
            mentions += [m for m in n.mentions if m not in mentions]
    if content is None:
        content = " ".join(f"<@{u}>" for u in mentions)
        if len(notes) > 1:
            content = (content + " " if content else "") + f"**{len(notes)} new jobs**"
    body = {"content": content, "embeds": [n.embed() for n in notes], "allowed_mentions": {"parse": [], "users": mentions[:100]}}
    if buttons:
        btns = [b for n in notes if (b := _button(n))][:MAX_BUTTONS]
        if btns:
            body["components"] = [{"type": 1, "components": btns[i:i + 5]} for i in range(0, len(btns), 5)]
    return body


def payload(n: Notification) -> dict:
    """A single card without buttons (previews, and the format of the `lines` layout's era)."""
    return batch_payload([n], buttons=False)


class DiscordWebhook:
    def __init__(self, url: str, session: requests.Session | None = None, sleep=time.sleep, max_tries: int = 6,
                 buttons: bool = True, default_thread: str | None = None, default_thread_id: str | None = None):
        if not WEBHOOK_RE.match(url or ""):
            raise NotifyError("DISCORD_WEBHOOK_URL is not a Discord webhook URL")
        self._url = url
        self.session = session or requests.Session()
        self.sleep = sleep
        self.max_tries = max_tries
        self._next_ok = 0.0
        # Link buttons need ?with_components=true on webhooks no application owns. If Discord still
        # refuses them, the message goes again without, and buttons stay off for this run.
        self.buttons = buttons
        # A forum channel's webhook needs a thread for every message: messages sent without one go to
        # the thread `default_thread` (opened on first use; its id is then in default_thread_id).
        self.default_thread = default_thread
        self.default_thread_id = default_thread_id

    def send(self, n: Notification) -> None:
        self.send_batch([n])

    def send_batch(self, notes: list[Notification], content: str | None = None,
                   mentions: list[str] | None = None) -> None:
        """Send up to 10 cards as one message (see pack())."""
        body = batch_payload(notes, buttons=self.buttons, content=content, mentions=mentions)
        try:
            self.send_payload(body)
        except NotifyError as e:
            if not (e.permanent and body.get("components")):
                raise
            self.buttons = False  # Discord refused the buttons: never lose an alert over them
            self.send_payload(batch_payload(notes, buttons=False, content=content, mentions=mentions))

    def send_payload(self, body: dict, thread_id: str | None = None, thread_name: str | None = None) -> dict:
        """Post one message; returns Discord's message object. `thread_id` posts into that thread;
        `thread_name` opens a new post (thread) in a forum channel; the returned `channel_id` is its id."""
        if not thread_id and not thread_name and self.default_thread:
            if self.default_thread_id:
                try:
                    return self.send_payload(body, thread_id=self.default_thread_id)
                except NotifyError as e:
                    if e.code != UNKNOWN_CHANNEL:
                        raise
                    self.default_thread_id = None  # deleted: open a new one
            msg = self.send_payload(body, thread_name=self.default_thread)
            self.default_thread_id = str(msg.get("channel_id") or "") or None
            return msg
        if thread_name:
            body = {**body, "thread_name": thread_name[:100]}
        for attempt in range(self.max_tries):
            wait = self._next_ok - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            try:
                params = {"wait": "true", **({"with_components": "true"} if body.get("components") else {}),
                          **({"thread_id": str(thread_id)} if thread_id else {})}
                resp = self.session.post(self._url, params=params, json=body, timeout=30)
            except requests.RequestException as e:
                # str(e) can contain the URL: report only the exception type.
                if not _never_sent(e):
                    # The request reached Discord and the answer was lost: the message may be posted, and
                    # a webhook cannot look that up. Sending it again here could post it twice; the caller
                    # retries it on a later run instead (at most one repeat).
                    raise NotifyError(f"Discord request failed after sending ({type(e).__name__}); "
                                      "it may have been posted") from None
                if attempt + 1 >= self.max_tries:
                    raise NotifyError(f"Discord request failed ({type(e).__name__})") from None
                self.sleep(2 ** attempt)
                continue
            self._respect_bucket(resp)
            if resp.status_code == 429:
                self.sleep(self._retry_after(resp))
                continue
            if resp.status_code in (502, 503):
                # Discord's edge could not reach its API: nothing was posted, so retry now.
                self.sleep(2 ** attempt)
                continue
            if resp.status_code >= 500:
                # 500/504: the message may have been posted before the error (see above).
                raise NotifyError(f"Discord answered HTTP {resp.status_code}; the message may have been posted")
            if resp.status_code >= 400:
                # 401/403/404 mean the webhook itself is broken, not this message: retry those later.
                permanent = resp.status_code not in (401, 403, 404)
                code = _discord_code(resp)
                hint = (" (this webhook is on a forum channel: set discord_threads: true in config.yaml)"
                        if code == FORUM_NEEDS_THREAD else "")
                raise NotifyError(f"Discord answered HTTP {resp.status_code}: {resp.text[:200]}{hint}",
                                  permanent=permanent, code=code)
            try:
                return resp.json() if resp.content else {}
            except ValueError:
                return {}
        raise NotifyError("Discord kept rate-limiting or failing; giving up on this message")

    def _respect_bucket(self, resp) -> None:
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            try:
                self._next_ok = time.monotonic() + float(resp.headers.get("X-RateLimit-Reset-After", "1"))
            except ValueError:
                self._next_ok = time.monotonic() + 1

    @staticmethod
    def _retry_after(resp) -> float:
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("retry_after") is not None:
                return float(body["retry_after"]) + 0.25
        except ValueError:
            pass
        try:
            return float(resp.headers.get("Retry-After", "2")) + 0.25
        except ValueError:
            return 2.0


def _discord_code(resp) -> int | None:
    try:
        code = resp.json().get("code")
        return int(code) if code is not None else None
    except (ValueError, AttributeError, TypeError):
        return None
