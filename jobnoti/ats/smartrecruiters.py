"""SmartRecruiters public postings API.

Listing: GET https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=N
(no descriptions). Detail: GET .../postings/{id} -> jobAd.sections (HTML) and releasedDate.
The listing answers 200 with totalFound=0 for unknown companies, so an empty board is checked
against the careers page (a redirect to the SmartRecruiters home page means the company is gone).
"""
from __future__ import annotations

import re
from urllib.parse import quote

from .. import dates
from ..extract import format_salary
from ..http import BoardGone, FetchError
from ..models import Fetcher, Job, Listing

PAGE = 100
MAX_PAGES = 100


def sr_location(loc: dict | None) -> str:
    if not loc:
        return ""
    if loc.get("fullLocation"):
        s = ", ".join(x.strip() for x in loc["fullLocation"].split(",") if x.strip())
    else:
        s = ", ".join(p for p in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if p)
    if loc.get("remote"):
        s = f"{s} (Remote)" if s else "Remote"
    return s


class SmartRecruiters(Fetcher):
    name = "smartrecruiters"

    def _exists(self, board: str) -> bool:
        resp = self.http.get(f"https://careers.smartrecruiters.com/{quote(board, safe='')}", allow_redirects=False)
        if resp.status_code in (404, 410):
            return False
        loc = resp.headers.get("location", "")
        if 300 <= resp.status_code < 400 and re.match(r"^https?://(jobs|careers|www)\.smartrecruiters\.com/?$", loc):
            return False
        return True

    def list_jobs(self, board, cutoff_days=None):
        base = f"https://api.smartrecruiters.com/v1/companies/{quote(board, safe='')}/postings"
        posts, total = [], None
        for page in range(MAX_PAGES):
            data = self.http.get_json(f"{base}?limit={PAGE}&offset={page * PAGE}")
            if not isinstance(data, dict) or not isinstance(data.get("content"), list):
                raise FetchError("smartrecruiters: unexpected response shape")
            total = data.get("totalFound", 0)
            posts.extend(data["content"])
            if len(data["content"]) < PAGE or len(posts) >= total:
                break
        if total == 0 and not self._exists(board):
            raise BoardGone("smartrecruiters: company not found")
        seen, jobs = set(), []
        for p in posts:
            pid = str(p["id"])
            if pid in seen:
                continue
            seen.add(pid)
            company = (p.get("company") or {}).get("identifier") or board
            jobs.append(
                Job(
                    id=pid,
                    title=(p.get("name") or "").strip(),
                    url=f"https://jobs.smartrecruiters.com/{company}/{pid}",
                    location=sr_location(p.get("location")),
                    posted_at=dates.normalize(p.get("releasedDate")),
                    needs_detail=True,
                    extra={"company": company},
                )
            )
        return Listing(jobs)

    def detail(self, board, job):
        company = job.extra.get("company") or board
        d = self.http.get_json(f"https://api.smartrecruiters.com/v1/companies/{quote(company, safe='')}/postings/{quote(job.id, safe='')}")
        sections = ((d.get("jobAd") or {}).get("sections") or {})
        parts = []
        for key in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"):
            s = sections.get(key) or {}
            if s.get("text"):
                parts.append(f"<h3>{s.get('title') or ''}</h3>\n{s['text']}")
        job.description_html = "\n".join(parts) or job.description_html
        job.posted_at = dates.normalize(d.get("releasedDate")) or job.posted_at
        if d.get("postingUrl"):
            job.url = d["postingUrl"]
        comp = d.get("compensation") or {}
        if comp.get("min") or comp.get("max"):
            job.salary = format_salary(comp.get("min"), comp.get("max"), comp.get("currency") or "USD", comp.get("period") or comp.get("unit"))
        return job
