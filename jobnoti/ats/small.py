"""Platforms with one or two boards in the CSV: BambooHR, Recruitee, Breezy, Cornerstone."""
from __future__ import annotations

import json
import re

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing
from .common import apply_jsonld, find_job_posting


def _loc(*parts) -> str:
    return ", ".join(p for p in parts if p)


class BambooHR(Fetcher):
    """GET https://{sub}.bamboohr.com/careers/list; detail /careers/{id}/detail (description, datePosted).
    An unknown subdomain redirects to the marketing site: gone."""

    name = "bamboohr"

    def list_jobs(self, board, cutoff_days=None, known=None):
        base = f"https://{board.lower()}.bamboohr.com"
        resp = self.http.get(f"{base}/careers/list", headers={"Accept": "application/json"}, allow_redirects=False)
        if resp.status_code in (404, 410) or 300 <= resp.status_code < 400:
            raise BoardGone(f"bamboohr: HTTP {resp.status_code}")
        data = json_of(resp)
        if not isinstance(data.get("result"), list):
            raise FetchError("bamboohr: unexpected response shape")
        jobs = []
        for j in data["result"]:
            loc = j.get("location") or {}
            jobs.append(Job(id=str(j["id"]), title=(j.get("jobOpeningName") or "").strip(), url=f"{base}/careers/{j['id']}",
                            location=_loc(loc.get("city"), loc.get("state")), needs_detail=True,
                            workplace="remote" if j.get("isRemote") else None))
        return Listing(jobs)

    def detail(self, board, job):
        resp = self.http.get(f"https://{board.lower()}.bamboohr.com/careers/{job.id}/detail", headers={"Accept": "application/json"}, allow_redirects=False)
        if resp.status_code != 200:
            return job
        d = (json_of(resp).get("result") or {}).get("jobOpening") or {}
        job.description_html = d.get("description") or job.description_html
        job.posted_at = dates.normalize(d.get("datePosted")) or job.posted_at
        loc = d.get("location") or {}
        job.location = _loc(loc.get("city"), loc.get("state"), loc.get("addressCountry")) or job.location
        return job


class Recruitee(Fetcher):
    """GET https://{sub}.recruitee.com/api/offers/ - all published offers with descriptions."""

    name = "recruitee"

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = board if "." in board else f"{board}.recruitee.com"
        data = self.http.get_json(f"https://{host}/api/offers/")
        if not isinstance(data.get("offers"), list):
            raise FetchError("recruitee: unexpected response shape")
        jobs = []
        for o in data["offers"]:
            loc = o.get("location") or _loc(o.get("city"), o.get("country"))
            jobs.append(Job(
                id=str(o["id"]), title=(o.get("title") or "").strip(),
                url=o.get("careers_url") or f"https://{host}/o/{o.get('slug') or o['id']}",
                location=loc or "", posted_at=dates.normalize(o.get("published_at") or o.get("created_at")),
                description_html="\n".join(x for x in (o.get("description"), o.get("requirements")) if x) or None,
                workplace="remote" if o.get("remote") else None,
            ))
        return Listing(jobs)


class Breezy(Fetcher):
    """GET https://{sub}.breezy.hr/json (no descriptions); detail = position page JSON-LD."""

    name = "breezy"

    def list_jobs(self, board, cutoff_days=None, known=None):
        resp = self.http.get(f"https://{board.lower()}.breezy.hr/json", headers={"Accept": "application/json"})
        if resp.status_code in (404, 410):
            raise BoardGone("breezy: portal not found")
        data = json_of(resp)
        if not isinstance(data, list):
            raise FetchError("breezy: unexpected response shape")
        jobs = []
        for j in data:
            locs = [l.get("name") for l in j.get("locations") or [] if l.get("name")]
            loc = "; ".join(locs) or (j.get("location") or {}).get("name") or ""
            jobs.append(Job(id=str(j["id"]), title=(j.get("name") or "").strip(), url=j.get("url"), location=loc,
                            posted_at=dates.normalize(j.get("published_date")), needs_detail=True))
        return Listing(jobs)

    def detail(self, board, job):
        resp = self.http.get(job.url, headers={"Accept": "text/html"})
        if resp.status_code < 400:
            apply_jsonld(job, find_job_posting(resp.text))
        return job


class Cornerstone(Fetcher):
    """Cornerstone OnDemand ({corp}.csod.com), ported from open-jobs:
    1. GET /ats/careersite/search.aspx -> 302 to /ux/ats/careersite/{siteId}/home
    2. GET that page -> `csod.context={...}` with a JWT token and the regional cloud API base
    3. POST {cloud}rec-job-search/external/jobs (Bearer token), 50 per page, full description included."""

    name = "cornerstone"
    PAGE = 50

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = f"https://{board.lower()}.csod.com"
        disc = self.http.get(f"{host}/ats/careersite/search.aspx", allow_redirects=False)
        m = re.search(r"/careersite/(\d+)/home", disc.headers.get("location", ""))
        if not m:
            # A redirect elsewhere (a login page) or a 404 means there is no public site; any other answer
            # (a maintenance page with HTTP 200, a 5xx) is temporary: the board is kept and retried.
            st = disc.status_code
            if st in (404, 410) or 300 <= st < 400:
                raise BoardGone(f"cornerstone: no public career site (HTTP {st}: SSO-gated or inactive)")
            raise FetchError(f"cornerstone: career site answered HTTP {st} without its redirect (maintenance?)")
        site_id = m.group(1)
        shell = self.http.get(f"{host}/ux/ats/careersite/{site_id}/home", headers={"Accept": "text/html"})
        cm = re.search(r"csod\.context=(\{.*?\})\s*;?\s*</script>", shell.text, re.S)
        if not cm:
            raise FetchError("cornerstone: csod.context not found")
        ctx = json.loads(cm.group(1))
        cloud, token = (ctx.get("endpoints") or {}).get("cloud"), ctx.get("token")
        if not cloud or not token:
            raise FetchError("cornerstone: missing API base or token")
        jobs: dict[str, Job] = {}
        total, page = None, 1
        while total is None or (len(jobs) < total and page <= 200):
            body = {"careerSiteId": int(site_id), "careerSitePageId": int(site_id), "pageNumber": page, "pageSize": self.PAGE,
                    "cultureId": ctx.get("cultureID") or 1, "cultureName": ctx.get("cultureName") or "en-US", "searchText": "",
                    "states": [], "countryCodes": [], "cities": [], "placeID": "", "radius": None, "postingsWithinDays": None,
                    "customFieldCheckboxKeys": [], "customFieldDropdowns": [], "customFieldRadios": []}
            data = json_of(self.http.post(f"{cloud}rec-job-search/external/jobs", json=body,
                                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Origin": host}))
            d = (data or {}).get("data") or {}
            reqs = d.get("requisitions") or []
            total = int(d.get("totalCount") or 0)
            if not reqs:
                break
            for r in reqs:
                rid = str(r.get("requisitionId"))
                locs = [_loc(l.get("city"), l.get("state"), l.get("country")) for l in r.get("locations") or []]
                jobs.setdefault(rid, Job(
                    id=rid, title=(r.get("displayJobTitle") or "").strip(),
                    url=f"{host}/ux/ats/careersite/{site_id}/home/requisition/{rid}",
                    location="; ".join(l for l in locs if l), posted_at=dates.normalize(r.get("postingEffectiveDate")),
                    description_html=r.get("externalDescription"),
                ))
            page += 1
        return Listing(list(jobs.values()))
