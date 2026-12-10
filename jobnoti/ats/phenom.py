"""Phenom People career sites (careers.chewy.com, ...). Board = site hostname.

Listing: POST https://{host}/widgets with ddoKey "refineSearch", paged by from/size (100).
The listing has only a teaser; the job page (https://{host}/us/en/job/{jobSeqNo}) carries a schema.org
JobPosting JSON-LD block with the full description and datePosted, used for matching postings only.
A site without the refineSearch widget is reported as an error (it may have left Phenom, or be down).
"""
from __future__ import annotations

import json
from urllib.parse import quote

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing
from .common import apply_jsonld, find_job_posting

PAGE = 100
MAX = 10_000


def widget_body(offset: int, size: int) -> str:
    return json.dumps({
        "lang": "en_us", "deviceType": "desktop", "country": "us", "pageName": "search-results",
        "ddoKey": "refineSearch", "sortBy": "", "subsearch": "", "from": offset, "jobs": True, "counts": True,
        "all_fields": [], "size": size, "clearAll": False, "jdsource": "facets", "isSliderEnable": False,
        "pageId": "page1", "siteType": "external", "keywords": "", "global": True,
        "selected_fields": {}, "locationData": {},
    })


def phenom_location(p: dict) -> str:
    """Every place of a posting: `multi_location` lists them all when there are several, while
    `cityStateCountry` names only the first (a posting in Austin and McLean would fail a VA profile)."""
    multi = [x for x in p.get("multi_location") or [] if isinstance(x, str) and x.strip()]
    if len(multi) > 1:
        return "; ".join(dict.fromkeys(x.strip() for x in multi))
    return p.get("cityStateCountry") or p.get("location") or (multi[0] if multi else "")


class Phenom(Fetcher):
    name = "phenom"

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = board.lower()
        jobs: dict[str, Job] = {}
        total, offset = None, 0
        while offset < MAX and (total is None or offset < total):
            resp = self.http.post(
                f"https://{host}/widgets", data=widget_body(offset, PAGE),
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if resp.status_code in (404, 410):
                raise BoardGone(f"phenom: /widgets HTTP {resp.status_code}")
            data = json_of(resp)
            rs = (data or {}).get("refineSearch") if isinstance(data, dict) else None
            if not rs or not isinstance(rs.get("data"), dict):
                # A throttle or maintenance answer looks the same as a site that left Phenom: an error,
                # retried next run, never 'gone' (a real 404 above is).
                raise FetchError("phenom: no refineSearch widget in the answer (not a Phenom site?)")
            total = int(rs.get("totalHits") or 0)
            page = rs["data"].get("jobs") or []
            for p in page:
                jid = p.get("jobSeqNo") or p.get("reqId") or p.get("jobId")
                if not jid or not p.get("title") or jid in jobs:
                    continue
                jobs[jid] = Job(
                    id=jid,
                    title=p["title"].strip(),
                    url=f"https://{host}/us/en/job/{quote(str(p.get('jobId') or jid))}",
                    location=phenom_location(p),
                    posted_at=dates.normalize(p.get("postedDate") or p.get("dateCreated")),
                    description_html=p.get("descriptionTeaser"),
                    needs_detail=True,
                    extra={"seq": p.get("jobSeqNo")},
                )
            if len(page) < PAGE:
                break
            offset += PAGE
        return Listing(list(jobs.values()), complete=total is not None and total <= MAX)

    def detail(self, board, job):
        resp = self.http.get(job.url, headers={"Accept": "text/html"})
        if resp.status_code in (404, 410) and job.extra.get("seq"):
            resp = self.http.get(f"https://{board.lower()}/us/en/job/{quote(job.extra['seq'])}", headers={"Accept": "text/html"})
        if resp.status_code >= 400:
            self.check_gone(board, resp.status_code)
            return job
        self.detail_answered(board)
        ld = find_job_posting(resp.text)
        if ld:
            # The listing's postedDate is kept: on Phenom pages JSON-LD datePosted can be the render date.
            job.description_html = None
            apply_jsonld(job, ld)
        return job
