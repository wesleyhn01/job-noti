"""Eightfold AI career sites. Board = subdomain (`netflix` -> netflix.eightfold.ai) or a full host
(`apply.careers.microsoft.com`) for sites served on the company's own domain.

- Domain: the careers page embeds `domain=<company domain>`; it may redirect to a custom host
  (netflix.eightfold.ai/careers -> explore.jobs.netflix.net/careers), which is followed.
- Listing (PCS): GET /api/apply/v2/jobs?domain=D&start=N&num=10 (page size is capped at 10).
  Paging stops early (at a page of seen or too-old postings) only on boards proven to list newest
  first: once a week a probe checks the default order, then `sort_by=timestamp`, on the first page
  (at least 5 postings, t_create never increasing); every later page re-checks the order, and a break
  turns the early stop off. Unproven boards are read in full, as before.
  Newer PCSX sites answer {"message": "PCSX is not enabled..."} on v2 the other way round; both are tried.
- Detail: GET /api/apply/v2/jobs/{id}?domain=D (job_description HTML), or /api/pcsx/jobs/{id}.
Eightfold rate-limits per client IP hard (HTTP 429 after a few quick requests); the http layer caps
the `eightfold.ai` group and backs off.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing
from ..places import normalize_workplace

PAGE = 10
MAX_PAGES = 300

_DOMAIN_RES = [
    re.compile(r"[?&]domain=([a-z0-9.-]+\.[a-z]{2,})", re.I),
    re.compile(r"&#34;domain&#34;:\s*&#34;([^&]+)&#34;"),
    re.compile(r'"domain":\s*"([a-z0-9.-]+\.[a-z]{2,})"', re.I),
]


def _desc(positions, after=None, strict_sample: bool = False) -> bool:
    """t_create never increases along the page (and does not exceed `after`, the previous page's last).
    strict_sample: also require 5+ postings with at least two distinct times, so a probe proves an order."""
    if not positions:
        return not strict_sample
    ts = [p.get("t_create") for p in positions]
    if any(not isinstance(t, (int, float)) for t in ts):
        return False
    if strict_sample and (len(ts) < 5 or len(set(ts)) < 2):
        return False
    if after is not None and ts[0] > after:
        return False
    return all(a >= b for a, b in zip(ts, ts[1:]))


def _base(board: str) -> str:
    return f"https://{board}" if "." in board else f"https://{board}.eightfold.ai"


class Eightfold(Fetcher):
    name = "eightfold"

    def _domain(self, board: str) -> str:
        """Company domain: config override, else cached in state, else scraped from the careers page."""
        override = (self.cfg.get("eightfold_domains") or {}).get(board)
        if override:
            return override
        key = f"eightfold-domain:{board}"
        hit = self.cache.get(key)
        if hit and hit.get("domain"):
            return hit["domain"]
        resp = self.http.get(f"{_base(board)}/careers", headers={"Accept": "text/html"})
        if resp.status_code in (404, 410):
            raise BoardGone("eightfold: /careers HTTP 404")
        for rx in _DOMAIN_RES:
            m = rx.search(resp.text)
            if m:
                self.cache[key] = {"domain": m.group(1), "at": dates.iso(dates.utcnow())}
                return m.group(1)
        raise FetchError("eightfold: company domain not found on the careers page (set eightfold_domains in config.yaml)")

    SORT_PARAMS = ("", "&sort_by=timestamp")  # tried in order by the weekly probe
    ORDER_TTL_DAYS = 7

    def _v2(self, base, q, start, sort=""):
        return json_of(self.http.get(f"{base}/api/apply/v2/jobs?{q}&start={start}&num={PAGE}{sort}", ok_statuses=(403, 400)))

    def _newest_first(self, base, q, board, first):
        """The sort parameter under which this board lists newest first ("" = the default order), or None.
        Returns (sort, first page data under that sort)."""
        key = f"eightfold-order:{board}"
        hit = self.cache.get(key)
        if hit and (dates.age_days(hit.get("at"), dates.utcnow()) or 1e9) < self.ORDER_TTL_DAYS:
            sort = hit.get("sort")
            if sort:
                first = self._v2(base, q, 0, sort)
            return sort, first
        found, data = None, first
        for sort in self.SORT_PARAMS:
            d = first if sort == "" else self._v2(base, q, 0, sort)
            if _desc((d or {}).get("positions") if isinstance(d, dict) else None, strict_sample=True):
                found, data = sort, d
                break
        self.cache[key] = {"sort": found, "at": dates.iso(dates.utcnow())}
        return found, data

    def list_jobs(self, board, cutoff_days=None, known=None):
        base = _base(board)
        domain = self._domain(board)
        q = f"domain={quote(domain)}"
        jobs: dict[str, Job] = {}
        data = self._v2(base, q, 0)
        if isinstance(data, dict) and isinstance(data.get("positions"), list):
            sort, data = self._newest_first(base, q, board, data)
            if not (isinstance(data, dict) and isinstance(data.get("positions"), list)):
                sort, data = None, self._v2(base, q, 0)
            count = int(data.get("count") or 0)
            now, complete, prev_last = dates.utcnow(), True, None
            pos = data["positions"]
            start = 0
            while True:
                self._add_v2(base, pos, jobs)
                ts = [p.get("t_create") for p in pos]
                if sort is not None and not _desc(pos, after=prev_last):
                    # The order broke: stop trusting it (re-probed next week) and read everything.
                    sort = None
                    self.cache[f"eightfold-order:{board}"] = {"sort": None, "at": dates.iso(now)}
                if sort is not None and pos:
                    prev_last = ts[-1]
                    if known is not None and all(str(p["id"]) in known for p in pos):
                        complete = False
                        break
                    ages = [dates.age_days(dates.normalize(t), now) for t in ts]
                    if cutoff_days is not None and all(a is not None and a > cutoff_days + 1 for a in ages):
                        complete = False
                        break
                start += PAGE
                if not pos or start >= min(count, PAGE * MAX_PAGES):
                    break
                d = self._v2(base, q, start, sort or "")
                if not isinstance(d, dict) or not isinstance(d.get("positions"), list):
                    # A partial listing must not pass for a complete one (ids missing from it would age out).
                    raise FetchError(f"eightfold: unexpected answer for page start={start}")
                pos = d["positions"]
                if not pos:
                    break
            return Listing(list(jobs.values()), complete=complete)
        # PCSX sites
        start, count = 0, None
        while count is None or start < min(count, PAGE * MAX_PAGES):
            d = json_of(self.http.get(f"{base}/api/pcsx/search?{q}&query=&location=&start={start}"))
            body = (d or {}).get("data") if isinstance(d, dict) else None
            if not isinstance(body, dict) or not isinstance(body.get("positions"), list):
                raise FetchError(f"eightfold: neither v2 nor pcsx listing answered ({str(d)[:80]})")
            count = int(body.get("count") or 0)
            if not body["positions"]:
                break
            for p in body["positions"]:
                pid = str(p["id"])
                url = p.get("positionUrl") or f"/careers/job/{pid}"
                jobs.setdefault(pid, Job(
                    id=pid, title=(p.get("name") or "").strip(),
                    url=url if url.startswith("http") else base + url,
                    location="; ".join(p.get("locations") or []),
                    posted_at=dates.normalize(p.get("postedTs") or p.get("creationTs")),
                    needs_detail=True, extra={"pcsx": True},
                ))
            start += PAGE
        return Listing(list(jobs.values()))

    def _add_v2(self, base, positions, out):
        for p in positions:
            pid = str(p["id"])
            if pid in out:
                continue
            out[pid] = Job(
                id=pid,
                title=(p.get("name") or "").strip(),
                url=p.get("canonicalPositionUrl") or f"{base}/careers/job/{pid}",
                # `locations` holds every place; `location` only the first (a posting in Los Gatos and New
                # York would fail a New York profile).
                location="; ".join(dict.fromkeys(x for x in (p.get("locations") or []) if x)) or p.get("location") or "",
                posted_at=dates.normalize(p.get("t_create")),
                description_html=p.get("job_description") or None,
                needs_detail=not p.get("job_description"),
                workplace=normalize_workplace(p.get("work_location_option")),
                extra={"pcsx": False},
            )

    def detail(self, board, job):
        base = _base(board)
        q = f"domain={quote(self._domain(board))}"
        path = f"/api/pcsx/jobs/{quote(job.id)}" if job.extra.get("pcsx") else f"/api/apply/v2/jobs/{quote(job.id)}"
        resp = self.http.get(f"{base}{path}?{q}")
        if resp.status_code >= 400:
            self.check_gone(board, resp.status_code)
            return job
        self.detail_answered(board)
        d = json_of(resp)
        p = d.get("data", d) if isinstance(d, dict) else {}
        job.description_html = p.get("job_description") or p.get("description") or job.description_html
        job.posted_at = dates.normalize(p.get("t_create") or p.get("postedTs")) or job.posted_at
        return job
