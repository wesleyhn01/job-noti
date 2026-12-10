"""Shared HTTP client for every fetcher.

- One requests.Session per worker thread (connection reuse without sharing a Session across threads).
- At most `per_host` requests in flight per host, and optional lower limits for host groups whose
  hosts share one rate limit (all Workday tenants sit behind the same Cloudflare zone, so
  `myworkdayjobs.com` is one group).
- Retries 429 and 5xx with Retry-After or exponential backoff with jitter.
- Cloudflare bot challenges are reported as `Blocked` straight away: retrying returns the same page.
"""
from __future__ import annotations

import random
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import requests

DEFAULT_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) job-noti/1.0"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class FetchError(Exception):
    """A board could not be read this run (network, HTTP error, unexpected shape). Never means 'closed'."""


class Blocked(FetchError):
    """The site answered with a bot challenge or an IP block."""


class BudgetExhausted(FetchError):
    """The run's time budget ran out before this board was read: it stays due for the next run."""


class BoardGone(Exception):
    """The board does not exist any more (HTTP 404/410 on the listing, or the platform's own 'no such board')."""


class PostingGone(Exception):
    """One posting's own page answered 404/410: it was closed after the listing was read. It is dropped,
    never sent (a board read is unaffected)."""


class HttpStatusError(FetchError):
    def __init__(self, status: int, url: str):
        super().__init__(f"HTTP {status} for {_short(url)}")
        self.status = status


def _short(url: str) -> str:
    """URL without query string, for log lines."""
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


def is_cloudflare_challenge(resp: requests.Response) -> bool:
    if resp.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    if resp.status_code in (403, 429, 503) and "text/html" in resp.headers.get("content-type", ""):
        head = resp.text[:4000]
        return "Just a moment..." in head or "cf-chl" in head or "challenge-platform" in head
    return False


class Http:
    def __init__(
        self,
        per_host: int = 4,
        host_groups: dict[str, int] | None = None,
        pacing: dict[str, float] | None = None,
        timeout: float = 30.0,
        retries: int = 4,
        max_backoff: float = 60.0,
        user_agent: str = DEFAULT_UA,
        sleep=time.sleep,
    ):
        self.per_host = max(1, int(per_host))
        self.host_groups = {k.lower(): max(1, int(v)) for k, v in (host_groups or {}).items()}
        # Minimum seconds between request starts per host group (staying under a site's rate limit
        # avoids 429s and the IP blocks that follow them).
        self.pacing = {k.lower(): float(v) for k, v in (pacing or {}).items() if float(v) > 0}
        self._next_start: dict[str, float] = {}
        self.timeout = timeout
        self.retries = retries
        self.max_backoff = max_backoff
        self.user_agent = user_agent
        self._sleep = sleep
        self._local = threading.local()
        self._lock = threading.Lock()
        self._sems: dict[str, threading.BoundedSemaphore] = {}
        self.stats = {"requests": 0, "retries": 0}
        self.deadline: float | None = None  # time.monotonic() value after which no new request starts

    # -- concurrency -------------------------------------------------------------------------
    def _sem(self, key: str, limit: int) -> threading.BoundedSemaphore:
        with self._lock:
            s = self._sems.get(key)
            if s is None:
                s = self._sems[key] = threading.BoundedSemaphore(limit)
            return s

    @contextmanager
    def _slot(self, host: str):
        sems = [self._sem("host:" + host, self.per_host)]
        for suffix, limit in self.host_groups.items():
            if host == suffix or host.endswith("." + suffix):
                sems.insert(0, self._sem("group:" + suffix, min(limit, self.per_host)))
        for s in sems:
            s.acquire()
        try:
            self._pace(host)
            yield
        finally:
            for s in reversed(sems):
                s.release()

    def _pace(self, host: str) -> None:
        for suffix, gap in self.pacing.items():
            if host == suffix or host.endswith("." + suffix):
                with self._lock:
                    now = time.monotonic()
                    start = max(now, self._next_start.get(suffix, 0.0))
                    self._next_start[suffix] = start + gap
                if start > now:
                    self._sleep(start - now)

    @property
    def session(self) -> requests.Session:
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            adapter = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=self.per_host)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            s.headers["User-Agent"] = self.user_agent
            self._local.session = s
        return s

    # -- requests ----------------------------------------------------------------------------
    def request(self, method: str, url: str, *, ok_statuses=(), **kw) -> requests.Response:
        """Send with retries. Returns the response for 2xx/3xx, for 404/410 and for `ok_statuses`;
        raises Blocked on a bot challenge and HttpStatusError on any other final status."""
        host = (urlsplit(url).hostname or "").lower()
        kw.setdefault("timeout", self.timeout)
        headers = {"Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
        headers.update(kw.pop("headers", None) or {})
        attempt = 0
        while True:
            if self.deadline is not None and time.monotonic() > self.deadline:
                raise BudgetExhausted("run time budget used up")
            try:
                with self._slot(host):
                    self.stats["requests"] += 1
                    resp = self.session.request(method, url, headers=headers, **kw)
            except requests.exceptions.ProxyError:
                # An egress proxy refusing the host is a policy decision; retrying cannot help.
                raise FetchError(f"ProxyError (host refused by the network proxy) for {_short(url)}") from None
            except requests.RequestException as e:
                if attempt >= self.retries:
                    raise FetchError(f"{type(e).__name__} for {_short(url)}") from None
                self._backoff(attempt, None)
                attempt += 1
                continue
            if resp.status_code in RETRY_STATUSES and resp.status_code not in ok_statuses:
                if is_cloudflare_challenge(resp):
                    raise Blocked(f"Cloudflare challenge (HTTP {resp.status_code}) for {_short(url)}")
                if resp.status_code == 429 and "temporarily blocked" in resp.text[:500].lower():
                    raise Blocked(f"IP temporarily blocked by the site (HTTP 429) for {_short(url)}")
                if attempt >= self.retries:
                    raise HttpStatusError(resp.status_code, url)
                self._backoff(attempt, resp.headers.get("Retry-After"))
                attempt += 1
                continue
            if resp.status_code == 403 and is_cloudflare_challenge(resp):
                raise Blocked(f"Cloudflare challenge (HTTP 403) for {_short(url)}")
            if resp.status_code < 400 or resp.status_code in (404, 410) or resp.status_code in ok_statuses:
                return resp
            raise HttpStatusError(resp.status_code, url)

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        self.stats["retries"] += 1
        delay = None
        if retry_after:
            try:
                delay = float(retry_after)
            except ValueError:
                delay = None
        if delay is None or delay <= 0:
            delay = 2.0 * (2**attempt)
        delay = min(delay, self.max_backoff) + random.uniform(0, 0.75)
        self._sleep(delay)

    def get(self, url: str, **kw) -> requests.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> requests.Response:
        return self.request("POST", url, **kw)

    def get_json(self, url: str, **kw):
        """GET and decode JSON; 404/410 raise BoardGone."""
        resp = self.get(url, **kw)
        if resp.status_code in (404, 410):
            raise BoardGone(f"HTTP {resp.status_code} for {_short(url)}")
        return json_of(resp)


def json_of(resp: requests.Response):
    try:
        return resp.json()
    except ValueError:
        ctype = resp.headers.get("content-type", "?")
        raise FetchError(f"non-JSON response ({ctype}) from {_short(resp.url)}") from None
