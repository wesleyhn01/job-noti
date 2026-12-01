"""Jibe / iCIMS Attract career sites (join.atlassian.com, ...). Board = site hostname.

Listing: GET https://{host}/api/jobs?page=N&limit=100 (1-based pages), full description included.
A host that does not answer with a `jobs` array is reported as an error (not a Jibe site, or down).
"""
from __future__ import annotations

from urllib.parse import quote

from .. import dates
from ..extract import make_salary
from ..http import BoardGone, FetchError, json_of
from ..models import UNCHANGED, Fetcher, Job, Listing

PAGE = 100
MAX_PAGES = 200


class Jibe(Fetcher):
    name = "jibe"

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = board.lower()
        jobs: dict[str, Job] = {}
        total = None
        for page in range(1, MAX_PAGES + 1):
            url = f"https://{host}/api/jobs?page={page}&limit={PAGE}"
            if page == 1:
                data = self.get_json_cached(url, board)
                if data is UNCHANGED:
                    return Listing([], unchanged=True)
            else:
                resp = self.http.get(url, headers={"Accept": "application/json"})
                if resp.status_code in (404, 410):
                    raise BoardGone(f"jibe: /api/jobs HTTP {resp.status_code}")
                data = json_of(resp)
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                raise FetchError("jibe: /api/jobs has no jobs array (not a Jibe site, or down?)")
            total = int(data.get("totalCount") or 0)
            if page == 1:
                self.remember_etag(board, keep=len(data["jobs"]) < PAGE)
            for row in data["jobs"]:
                d = row.get("data") or {}
                jid = str(d.get("req_id") or d.get("slug") or "")
                if not jid or not d.get("title") or jid in jobs:
                    continue
                body = "\n".join(x for x in (d.get("description"), d.get("responsibilities"), d.get("qualifications")) if x)
                sal = make_salary(d.get("salary_min_value"), d.get("salary_max_value"), d.get("salary_currency") or "USD", d.get("salary_unit"))
                jobs[jid] = Job(
                    id=jid,
                    title=d["title"].strip(),
                    url=(d.get("meta_data") or {}).get("canonical_url") or f"https://{host}/jobs/{quote(str(d.get('slug') or jid))}",
                    location=d.get("full_location") or d.get("location_name") or d.get("city") or "",
                    posted_at=dates.normalize(d.get("posted_date") or d.get("create_date")),
                    description_html=body or None,
                    salary=sal,
                )
            if len(data["jobs"]) < PAGE or len(jobs) >= total:
                break
        return Listing(list(jobs.values()))
