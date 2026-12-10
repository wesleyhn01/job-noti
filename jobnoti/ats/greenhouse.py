"""Greenhouse job board API.

Listing: GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs (title, location, first_published),
sent with If-None-Match so an unchanged board answers 304 with no body. The listing is fetched
without `content=true`: with descriptions it is 12-20x larger (35 MB vs 2.9 MB for SpaceX, every run).
Detail, only for new postings some profile wants: GET .../jobs/{id}?pay_transparency=true
(content = entity-escaped HTML, pay_input_ranges). 404 = board gone.
"""
from __future__ import annotations

import html
from urllib.parse import quote

from .. import dates
from ..extract import make_salary, salary_span
from ..http import FetchError, PostingGone
from ..models import UNCHANGED, Fetcher, Job, Listing


def gh_salary(ranges):
    """Every pay range of the posting (often one per region) as one span, lowest to highest."""
    found = []
    for r in ranges or []:
        try:
            lo = int(r.get("min_cents") or 0) / 100
            hi = int(r.get("max_cents") or 0) / 100
        except (TypeError, ValueError):
            continue
        # No unit field: "hour" in the range title, else inferred from the amount (<500 = hourly).
        s = make_salary(lo, hi, r.get("currency_type") or "USD", "hour" if "hour" in str(r.get("title", "")).lower() else None)
        if s:
            found.append(s)
    return salary_span(found) if found else None


class Greenhouse(Fetcher):
    name = "greenhouse"

    def list_jobs(self, board, cutoff_days=None, known=None):
        data = self.get_json_cached(f"https://boards-api.greenhouse.io/v1/boards/{quote(board, safe='')}/jobs", board)
        if data is UNCHANGED:
            return Listing([], unchanged=True)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise FetchError("greenhouse: unexpected response shape")
        jobs = [
            Job(
                id=str(j["id"]),
                title=(j.get("title") or "").strip(),
                url=j.get("absolute_url") or f"https://job-boards.greenhouse.io/{board}/jobs/{j['id']}",
                location=((j.get("location") or {}).get("name") or "").strip(),
                posted_at=dates.normalize(j.get("first_published") or j.get("updated_at")),
                needs_detail=True,
            )
            for j in data["jobs"]
        ]
        self.remember_etag(board)
        return Listing(jobs)

    def detail(self, board, job):
        resp = self.http.get(f"https://boards-api.greenhouse.io/v1/boards/{quote(board, safe='')}/jobs/{quote(job.id)}?pay_transparency=true")
        if resp.status_code in (404, 410):
            raise PostingGone(f"greenhouse: posting HTTP {resp.status_code}")
        d = resp.json()
        if d.get("content"):
            job.description_html = html.unescape(d["content"])
        job.salary = gh_salary(d.get("pay_input_ranges")) or job.salary
        job.posted_at = dates.normalize(d.get("first_published")) or job.posted_at
        return job
