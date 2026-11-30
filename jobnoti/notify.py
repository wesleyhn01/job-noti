"""Discord webhook notifications: one message with one embed per new posting."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

import requests

COLORS = {"Software": 0x3B82F6, "Cybersecurity": 0xDC2626, "IT": 0x16A34A}
WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+$")


class NotifyError(Exception):
    """Sending failed. The message never contains the webhook URL."""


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

    def embed(self) -> dict:
        lines = [self.company]
        if self.summary:
            lines.append(self.summary)
        if self.requirements:
            lines.append(f"**Requirements:** {self.requirements}")
        if self.salary:
            lines.append(f"**Salary:** {self.salary}")
        lines.append(f"**Posted:** {self.posted}")
        footer = " · ".join(x for x in (self.location[:180], self.category) if x)
        e = {"title": self.title[:256], "url": self.url, "description": "\n".join(lines)[:4096],
             "color": COLORS.get(self.category, 0x6B7280)}
        if footer:
            e["footer"] = {"text": footer}
        return e

    def render_text(self, n_mentions: int) -> str:
        """Plain-text preview for --dry-run (user ids are secrets: shown as @user1, @user2...)."""
        out = [f"**{self.title}**  <{self.url}>", self.company]
        if self.summary:
            out.append(self.summary)
        if self.requirements:
            out.append(f"Requirements: {self.requirements}")
        if self.salary:
            out.append(f"Salary: {self.salary}")
        out.append(f"Posted: {self.posted}")
        if self.location or self.category:
            out.append(f"[{' · '.join(x for x in (self.location, self.category) if x)}]")
        if n_mentions:
            out.append(" ".join(f"@user{i + 1}" for i in range(n_mentions)))
        return "\n".join(out)


def parse_user_ids(values) -> list[str]:
    if isinstance(values, str):
        values = values.split(",")
    ids = []
    for v in values or []:
        v = str(v).strip().strip("<@!>")
        if v.isdigit() and v not in ids:
            ids.append(v)
    return ids


class DiscordWebhook:
    def __init__(self, url: str, user_ids: list[str], session: requests.Session | None = None, sleep=time.sleep, max_tries: int = 6):
        if not WEBHOOK_RE.match(url or ""):
            raise NotifyError("DISCORD_WEBHOOK_URL is not a Discord webhook URL")
        self._url = url
        self.user_ids = user_ids
        self.session = session or requests.Session()
        self.sleep = sleep
        self.max_tries = max_tries
        self._next_ok = 0.0

    def payload(self, n: Notification) -> dict:
        return {
            "content": " ".join(f"<@{u}>" for u in self.user_ids),
            "embeds": [n.embed()],
            "allowed_mentions": {"parse": [], "users": self.user_ids[:100]},
        }

    def send(self, n: Notification) -> None:
        payload = self.payload(n)
        for attempt in range(self.max_tries):
            wait = self._next_ok - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            try:
                resp = self.session.post(self._url, params={"wait": "true"}, json=payload, timeout=30)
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
                raise NotifyError(f"Discord answered HTTP {resp.status_code}: {resp.text[:200]}")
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
