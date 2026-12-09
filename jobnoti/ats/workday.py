"""Workday (myworkdayjobs.com) career sites.

Board = tenant host (e.g. `capitalone.wd12.myworkdayjobs.com`), optionally `host/Site` to pin one site.
- Sites: robots.txt `Allow: /<site>/` and `Sitemap: .../<site>/siteMap.xml` lines (the host root answers
  406 to non-browsers, so robots.txt is the dependable index). Unknown tenants answer 404/422/500 there.
- Listing: POST /wday/cxs/{tenant}/{site}/jobs {"appliedFacets":{}, "limit":20, "offset":N, "searchText":""}.
  20 is the maximum page size. Listing dates are relative ("Posted 3 Days Ago").
- Detail: GET /wday/cxs/{tenant}/{site}{externalPath} -> jobPostingInfo (jobDescription HTML, startDate).

All tenants share one Cloudflare zone and rate limit per client IP, so the http layer caps the whole
`myworkdayjobs.com` group. Since 2026-11-16 Cloudflare also challenges many requests from GitHub-hosted
runners (noted by job-board-aggregator); a challenge is reported as Blocked, never as an empty board.
"""
from __future__ import annotations

import re
import threading

from .. import dates
from ..http import BoardGone, FetchError, PostingGone
from ..models import Fetcher, Job, Listing

PAGE = 20
MAX_PAGES = 500
NOT_SITES = {"refreshFacet", "events", "wday", "en-US"}


_REQ_ID = re.compile(r"_([A-Za-z0-9][A-Za-z0-9.-]{3,})$")


def workday_job_id(path: str) -> str:
    """Job id from an externalPath: the requisition number at its end ("/job/McLean-VA/Full-stack-
    Engineer-4_R1006647-1" -> "R1006647-1"), which stays the same when the posting's title or location
    is edited (the path then changes, and a path id would announce the posting again). A path without
    such an ending (4+ characters with a digit) is its own id."""
    m = _REQ_ID.search(path.rstrip("/"))
    if m and any(ch.isdigit() for ch in m.group(1)):
        return m.group(1)
    return path


def parse_robots(text: str) -> list[str]:
    allow, disallow = [], []
    for line in text.splitlines():
        m = re.match(r"^\s*(Allow|Disallow|Sitemap)\s*:\s*(\S+)", line, re.I)
        if not m:
            continue
        kind, val = m.group(1).lower(), m.group(2)
        if kind == "sitemap":
            sm = re.search(r"/([^/]+)/siteMap\.xml", val, re.I)
            site = sm.group(1) if sm else None
        else:
            sm = re.match(r"^/([^/]+)/?$", val)
            site = sm.group(1) if sm else None
        if not site or site in NOT_SITES:
            continue
        (disallow if kind == "disallow" else allow).append(site)
    uniq = lambda xs: list(dict.fromkeys(xs))  # noqa: E731
    # Public sites are the allowed/sitemapped ones; Disallow'd sites are private (e.g. RTX_Private_Posting).
    return uniq(allow) if allow else []


class Workday(Fetcher):
    name = "workday"

    SITES_TTL_DAYS = 7

    def __init__(self, http, cfg=None):
        super().__init__(http, cfg)
        self._deep_lock = threading.Lock()
        self._deep_left = int(self.cfg.get("workday_deep_reads_per_run", 100) or 0)

    def _sites(self, host: str, refresh: bool = False) -> tuple[list[str], bool]:
        """Career sites from robots.txt, cached in state for a week (saves one request per tenant).
        Returns (sites, from_cache)."""
        key = f"workday-sites:{host}"
        hit = self.cache.get(key)
        if hit and not refresh:
            age = dates.age_days(hit.get("at"), dates.utcnow())
            if age is not None and age < self.SITES_TTL_DAYS and hit.get("sites"):
                return list(hit["sites"]), True
        sites = self._discover(host)
        self.cache[key] = {"sites": sites, "at": dates.iso(dates.utcnow())}
        return sites, False

    def _discover(self, host: str) -> list[str]:
        resp = self.http.get(f"https://{host}/robots.txt", ok_statuses=(500, 422))
        if resp.status_code in (404, 410, 422, 500):
            raise BoardGone(f"workday: robots.txt HTTP {resp.status_code} (unknown tenant)")
        sites = parse_robots(resp.text)
        if not sites:
            raise FetchError("workday: no public career site in robots.txt")
        return sites

    def _page(self, host: str, tenant: str, site: str, offset: int) -> dict | None:
        resp = self.http.post(
            f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
            json={"appliedFacets": {}, "limit": PAGE, "offset": offset, "searchText": ""},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            ok_statuses=(400,),
        )
        if resp.status_code in (400, 404, 410):
            return None
        try:
            data = resp.json()
        except ValueError:
            raise FetchError(f"workday {site}: non-JSON listing") from None
        if not isinstance(data.get("jobPostings"), list):
            raise FetchError(f"workday {site}: unexpected listing shape")
        return data

    supports_quick = True  # list_jobs(quick=True): the first page of each site only
    DEEP_READ_HOURS = 24  # at least this often, a read ignores the stop at seen postings

    def list_jobs(self, board, cutoff_days=None, known=None, quick=False):
        host, _, pinned = board.partition("/")
        host = host.lower()
        tenant = host.split(".")[0]
        if pinned:
            sites, cached = [pinned], False
        else:
            sites, cached = self._sites(host)
        # Workday's order is only roughly newest-first, so a posting listed behind a page of seen ones
        # could be missed by every read that stops there: once a day a full read goes down to the age
        # cutoff instead.
        deep_key = f"workday-deep:{host}"
        deep = not quick and known is not None and (
            (dates.age_days((self.cache.get(deep_key) or {}).get("at"), dates.utcnow()) or 1e9) * 24 >= self.DEEP_READ_HOURS)
        if deep:  # capped per run, so the deep reads of 400+ tenants spread over several runs
            with self._deep_lock:
                deep = self._deep_left > 0
                self._deep_left -= deep
        args = (host, tenant, sites, cutoff_days, None if deep else known, quick)
        try:
            listing = self._list_sites(*args)
        except FetchError as e:
            if not cached or "no career site answered" not in str(e):
                raise
            # A cached site list went stale (site renamed): rediscover once.
            sites, _ = self._sites(host, refresh=True)
            listing = self._list_sites(host, tenant, sites, *args[3:])
        if deep:
            self.cache[deep_key] = {"at": dates.iso(dates.utcnow())}
        return listing

    def _list_sites(self, host, tenant, sites, cutoff_days, known=None, quick=False):
        # Early stop: Workday lists roughly newest-first but not strictly, so paging stops after a margin
        # of consecutive pages that are all older than the cutoff, or (on later reads) at a page of
        # postings all seen already (workday_known_stop_pages). A quick check reads the first page only.
        stop_after = int(self.cfg.get("workday_early_stop_pages") or 0)
        known_stop = int(self.cfg.get("workday_known_stop_pages", 1) or 0)
        jobs: dict[str, Job] = {}
        complete, found_site = True, False
        for site in sites:
            first = self._page(host, tenant, site, 0)
            if first is None:
                continue
            found_site = True
            total = int(first.get("total") or 0)
            pages, old_streak, known_streak, offset = [first], 0, 0, PAGE
            while True:
                page = pages.pop()
                self._add(host, site, page["jobPostings"], jobs)
                if quick:
                    complete = False
                    break
                if stop_after and cutoff_days is not None:
                    ages = [dates.posted_days_ago(p.get("postedOn")) for p in page["jobPostings"]]
                    if ages and all(a is not None and a > cutoff_days + 1 for a in ages):
                        old_streak += 1
                    else:
                        old_streak = 0
                    if old_streak >= stop_after:
                        complete = False
                        break
                if known_stop and known is not None:
                    ids = [workday_job_id(p.get("externalPath") or "") for p in page["jobPostings"]]
                    known_streak = known_streak + 1 if ids and all(x in known for x in ids) else 0
                    if known_streak >= known_stop:
                        complete = False
                        break
                if offset >= total or not page["jobPostings"] or offset >= PAGE * MAX_PAGES:
                    break
                nxt = self._page(host, tenant, site, offset)
                if nxt is None:
                    break
                pages.append(nxt)
                offset += PAGE
        if not found_site:
            raise FetchError("workday: no career site answered the listing request")
        return Listing(list(jobs.values()), complete=complete)

    def migrate_id(self, old: str) -> str | None:
        """Ids saved before the switch to requisition ids were the whole externalPath."""
        if old.startswith("/"):
            new = workday_job_id(old)
            return new if new != old else None
        return None

    def _add(self, host, site, postings, out):
        today = dates.utcnow().date()
        for p in postings:
            path = p.get("externalPath")
            if not path:
                continue
            jid = workday_job_id(path)
            if jid in out:  # the same requisition on another career site of the tenant
                continue
            out[jid] = Job(
                id=jid,
                title=(p.get("title") or "").strip(),
                url=f"https://{host}/en-US/{site}{path}",
                location=p.get("locationsText") or "",
                posted_at=dates.relative_days(p.get("postedOn"), today),
                needs_detail=True,
                extra={"site": site, "path": path},
            )

    def detail(self, board, job):
        host = board.partition("/")[0].lower()
        tenant = host.split(".")[0]
        resp = self.http.get(f"https://{host}/wday/cxs/{tenant}/{job.extra['site']}{job.extra['path']}", headers={"Accept": "application/json"})
        if resp.status_code in (404, 410):
            raise PostingGone(f"workday: posting HTTP {resp.status_code}")
        info = (resp.json() or {}).get("jobPostingInfo") or {}
        job.description_html = info.get("jobDescription") or job.description_html
        job.posted_at = dates.normalize(info.get("startDate")) or job.posted_at
        locs = [info.get("location")] + list(info.get("additionalLocations") or [])
        locs = [l for l in locs if l]
        if locs:
            job.location = "; ".join(dict.fromkeys(locs))
        if info.get("externalUrl"):
            job.url = info["externalUrl"]
        return job
