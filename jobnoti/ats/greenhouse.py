"""Greenhouse job board API.

GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true&pay_transparency=true
One request per board; content is entity-escaped HTML; pay ranges come in `pay_input_ranges`.
404 = board gone.
"""
from __future__ import annotations

import html
from urllib.parse import quote

from .. import dates
from ..extract import format_salary
from ..http import FetchError
from ..models import Fetcher, Job, Listing


def gh_salary(ranges) -> str | None:
    for r in ranges or []:
        try:
            lo = int(r.get("min_cents") or 0) / 100
            hi = int(r.get("max_cents") or 0) / 100
        except (TypeError, ValueError):
            continue
        # No unit field: "hour" in the range title, else inferred from the amount (<500 = hourly).
        unit = "hour" if "hour" in str(r.get("title", "")).lower() else None
        s = format_salary(lo, hi, r.get("currency_type") or "USD", unit)
        if s:
            return s
    return None


class Greenhouse(Fetcher):
    name = "greenhouse"

    def list_jobs(self, board, cutoff_days=None):
        url = f"https://boards-api.greenhouse.io/v1/boards/{quote(board, safe='')}/jobs?content=true&pay_transparency=true"
        data = self.http.get_json(url)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise FetchError("greenhouse: unexpected response shape")
        jobs = []
        for j in data["jobs"]:
            content = j.get("content")
            jobs.append(
                Job(
                    id=str(j["id"]),
                    title=(j.get("title") or "").strip(),
                    url=j.get("absolute_url") or f"https://job-boards.greenhouse.io/{board}/jobs/{j['id']}",
                    location=((j.get("location") or {}).get("name") or "").strip(),
                    posted_at=dates.normalize(j.get("first_published") or j.get("updated_at")),
                    description_html=html.unescape(content) if content else None,
                    salary=gh_salary(j.get("pay_input_ranges")),
                )
            )
        return Listing(jobs)
