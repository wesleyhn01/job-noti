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
from ..http import BoardGone, FetchError, PostingGone, json_of
from ..models import UNCHANGED, Fetcher, Job, Listing

PAGE = 100
MAX_PAGES = 100


def sr_location(loc: dict | None) -> str:
    if not loc:
        return ""
    if loc.get("fullLocation"):
        s = ", ".join(x.strip() for x in loc["fullLocation"].split(",") if x.strip())
    else:
        s = ", ".join(p for p in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if p)
    return s


def sr_workplace(loc: dict | None) -> str | None:
    if not loc:
        return None
    if loc.get("remote"):
        return "remote"
    if loc.get("hybrid"):
        return "hybrid"
    return "onsite" if "remote" in loc and "hybrid" in loc else None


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

    def list_jobs(self, board, cutoff_days=None, known=None):
        base = f"https://api.smartrecruiters.com/v1/companies/{quote(board, safe='')}/postings"
        # Sorted newest first (releasedDate, checked on 10,000 postings): an unchanged first page means
        # nothing new, and paging stops at a page of postings already seen or older than the cutoff.
        posts, total, complete = [], None, True
        now = dates.utcnow()
        for page in range(MAX_PAGES):
            url = f"{base}?limit={PAGE}&offset={page * PAGE}"
            data = self.get_json_cached(url, board) if page == 0 else self.http.get_json(url)
            if data is UNCHANGED:
                return Listing([], unchanged=True)
            if not isinstance(data, dict) or not isinstance(data.get("content"), list):
                raise FetchError("smartrecruiters: unexpected response shape")
            total = data.get("totalFound", 0)
            posts.extend(data["content"])
            if page == 0:
                self.remember_etag(board, keep=total > 0)
            if len(data["content"]) < PAGE or len(posts) >= total:
                break
            if known is not None and all(str(p["id"]) in known for p in data["content"]):
                complete = False
                break
            if cutoff_days is not None and all((dates.age_days(dates.normalize(p.get("releasedDate")), now) or 0) > cutoff_days + 1
                                               for p in data["content"]):
                complete = False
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
                    workplace=sr_workplace(p.get("location")),
                    posted_at=dates.normalize(p.get("releasedDate")),
                    needs_detail=True,
                    extra={"company": company},
                )
            )
        return Listing(jobs, complete=complete)

    def detail(self, board, job):
        company = job.extra.get("company") or board
        resp = self.http.get(f"https://api.smartrecruiters.com/v1/companies/{quote(company, safe='')}/postings/{quote(job.id, safe='')}")
        if resp.status_code in (404, 410):
            raise PostingGone(f"smartrecruiters: posting HTTP {resp.status_code}")
        d = json_of(resp)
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
        return job
