"""Discord webhook notifications: one message with one embed per new posting."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

COLORS = {"Software": 0x3B82F6, "Cybersecurity": 0xDC2626, "IT": 0x16A34A}
WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+$")
WORKPLACE_LABEL = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}


class NotifyError(Exception):
    """Sending failed. The message never contains the webhook URL. `permanent`: Discord rejected this
    message itself (HTTP 4xx other than 429), so sending it again cannot succeed."""

    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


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

    def footer(self) -> str:
        parts = [self.location[:160], WORKPLACE_LABEL.get(self.workplace or "", ""), " + ".join(self.profiles)]
        return " · ".join(p for p in parts if p)

    def embed(self) -> dict:
        lines = [self.company]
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
        e = {"title": self.title[:256], "url": self.url, "description": "\n".join(lines)[:4096],
             "color": COLORS.get(self.category, 0x6B7280)}
        if self.footer():
            e["footer"] = {"text": self.footer()[:2048]}
        if self.posted_exact and self.sort_key > 0:
            e["timestamp"] = datetime.fromtimestamp(self.sort_key, timezone.utc).isoformat()
        return e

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
        out.append(f"Posted: {self.posted}")
        if self.also:
            out.append("Also in: " + " · ".join(loc or url for loc, url in self.also))
        out.append(f"[{self.footer()}]")
        if self.mentions:
            out.append(" ".join(alias.get(m, "@user") for m in self.mentions))
        return "\n".join(out)


def payload(n: Notification) -> dict:
    return {
        "content": " ".join(f"<@{u}>" for u in n.mentions),
        "embeds": [n.embed()],
        "allowed_mentions": {"parse": [], "users": n.mentions[:100]},
    }


class DiscordWebhook:
    def __init__(self, url: str, session: requests.Session | None = None, sleep=time.sleep, max_tries: int = 6):
        if not WEBHOOK_RE.match(url or ""):
            raise NotifyError("DISCORD_WEBHOOK_URL is not a Discord webhook URL")
        self._url = url
        self.session = session or requests.Session()
        self.sleep = sleep
        self.max_tries = max_tries
        self._next_ok = 0.0

    def send(self, n: Notification) -> None:
        self.send_payload(payload(n))

    def send_payload(self, body: dict) -> None:
        for attempt in range(self.max_tries):
            wait = self._next_ok - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            try:
                resp = self.session.post(self._url, params={"wait": "true"}, json=body, timeout=30)
            except requests.RequestException as e:
                # str(e) can contain the URL: report only the exception type.
                if attempt + 1 >= self.max_tries:
                    raise NotifyError(f"Discord request failed ({type(e).__name__})") from None
                self.sleep(2 ** attempt)
                continue
            self._respect_bucket(resp)
            if resp.status_code == 429:
                self.sleep(self._retry_after(resp))
                continue
            if resp.status_code >= 500:
                self.sleep(2 ** attempt)
                continue
            if resp.status_code >= 400:
                # 401/403/404 mean the webhook itself is broken, not this message: retry those later.
                permanent = resp.status_code not in (401, 403, 404)
                raise NotifyError(f"Discord answered HTTP {resp.status_code}: {resp.text[:200]}", permanent=permanent)
            return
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
