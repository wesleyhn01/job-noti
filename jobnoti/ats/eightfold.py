"""Eightfold AI career sites. Board = subdomain (`netflix` -> netflix.eightfold.ai).

- Domain: the careers page embeds `domain=<company domain>`; it may redirect to a custom host
  (netflix.eightfold.ai/careers -> explore.jobs.netflix.net/careers), which is followed.
- Listing (PCS): GET /api/apply/v2/jobs?domain=D&start=N&num=10 (page size is capped at 10).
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
        resp = self.http.get(f"https://{board}.eightfold.ai/careers", headers={"Accept": "text/html"})
        if resp.status_code in (404, 410):
            raise BoardGone("eightfold: /careers HTTP 404")
        for rx in _DOMAIN_RES:
            m = rx.search(resp.text)
            if m:
                self.cache[key] = {"domain": m.group(1), "at": dates.iso(dates.utcnow())}
                return m.group(1)
        raise FetchError("eightfold: company domain not found on the careers page (set eightfold_domains in config.yaml)")

    def list_jobs(self, board, cutoff_days=None, known=None):
        base = f"https://{board}.eightfold.ai"
        domain = self._domain(board)
        q = f"domain={quote(domain)}"
        jobs: dict[str, Job] = {}
        resp = self.http.get(f"{base}/api/apply/v2/jobs?{q}&start=0&num={PAGE}", ok_statuses=(403,))
        data = json_of(resp)
        if isinstance(data, dict) and isinstance(data.get("positions"), list):
            count = int(data.get("count") or 0)
            self._add_v2(base, data["positions"], jobs)
            for start in range(PAGE, min(count, PAGE * MAX_PAGES), PAGE):
                d = json_of(self.http.get(f"{base}/api/apply/v2/jobs?{q}&start={start}&num={PAGE}"))
                pos = (d or {}).get("positions") or []
                if not pos:
                    break
                self._add_v2(base, pos, jobs)
            return Listing(list(jobs.values()))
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
                location=p.get("location") or "; ".join(p.get("locations") or []),
                posted_at=dates.normalize(p.get("t_create")),
                description_html=p.get("job_description") or None,
                needs_detail=not p.get("job_description"),
                workplace=normalize_workplace(p.get("work_location_option")),
                extra={"pcsx": False},
            )

    def detail(self, board, job):
        base = f"https://{board}.eightfold.ai"
        q = f"domain={quote(self._domain(board))}"
        path = f"/api/pcsx/jobs/{quote(job.id)}" if job.extra.get("pcsx") else f"/api/apply/v2/jobs/{quote(job.id)}"
        resp = self.http.get(f"{base}{path}?{q}")
        if resp.status_code >= 400:
            return job
        d = json_of(resp)
        p = d.get("data", d) if isinstance(d, dict) else {}
        job.description_html = p.get("job_description") or p.get("description") or job.description_html
        job.posted_at = dates.normalize(p.get("t_create") or p.get("postedTs")) or job.posted_at
        return job
