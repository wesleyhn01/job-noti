"""Dayforce (Ceridian) career sites on jobs.dayforcehcm.com. Board = `ns` or `ns/site`.

Ported from open-jobs:
- GET  /api/geo/{ns}/sitecontext/{ns}/{site}/en-US   -> site info (404 = no such board)
- GET  /api/auth/csrf                                 -> csrf token + next-auth cookie (kept by the Session)
- POST /api/geo/{ns}/jobposting/search                -> {jobPostings, maxCount}; 25 per page.
Descriptions and postingStartTimestampUTC are in the listing.
"""
from __future__ import annotations

from urllib.parse import quote

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing

BASE = "https://jobs.dayforcehcm.com"
PAGE = 25
MAX_PAGES = 200


class Dayforce(Fetcher):
    name = "dayforce"

    def list_jobs(self, board, cutoff_days=None, known=None):
        ns, _, site = board.partition("/")
        site = site or "CANDIDATEPORTAL"
        nse, sitee = quote(ns, safe=""), quote(site, safe="")
        ctx = self.http.get_json(f"{BASE}/api/geo/{nse}/sitecontext/{nse}/{sitee}/en-US")
        board_code = (ctx or {}).get("jobBoardCode") or site
        csrf = self.http.get_json(f"{BASE}/api/auth/csrf")
        token = (csrf or {}).get("csrfToken")
        if not token:
            raise FetchError("dayforce: no csrf token")
        headers = {"Content-Type": "application/json", "Accept": "application/json", "X-CSRF-TOKEN": token}
        jobs: dict[str, Job] = {}
        start, total = 0, None
        for _ in range(MAX_PAGES):
            resp = self.http.post(f"{BASE}/api/geo/{nse}/jobposting/search", headers=headers,
                                  json={"clientNamespace": ns, "jobBoardCode": board_code, "cultureCode": "en-US", "paginationStart": start})
            if resp.status_code in (404, 410):
                raise BoardGone("dayforce: search 404")
            data = json_of(resp)
            posts = data.get("jobPostings")
            if not isinstance(posts, list):
                raise FetchError("dayforce: unexpected search response")
            total = int(data.get("maxCount") or len(posts))
            for p in posts:
                pid = str(p["jobPostingId"])
                locs = []
                for l in p.get("postingLocations") or []:
                    s = (l.get("formattedAddress") or "").strip() or ", ".join(x for x in (l.get("cityName"), l.get("stateCode"), l.get("isoCountryCode")) if x)
                    if s and s not in locs:
                        locs.append(s)
                jobs.setdefault(pid, Job(
                    id=pid, title=(p.get("jobTitle") or "").strip(),
                    url=f"{BASE}/en-US/{nse}/{sitee}/jobs/{pid}",
                    location="; ".join(locs),
                    workplace="remote" if p.get("hasVirtualLocation") else None,
                    posted_at=dates.normalize(p.get("postingStartTimestampUTC")),
                    description_html=p.get("jobDescription") or None,
                ))
            start += PAGE
            if not posts or start >= total:
                break
        return Listing(list(jobs.values()))
