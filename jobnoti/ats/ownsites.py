"""Big employers with their own careers sites, plus Radancy (TalentBrew) sites, which many large
employers use (jobs.dell.com, lockheedmartinjobs.com, ...).

These sites are not reachable from every network; `check --only` on a GitHub runner verifies them.
Each fetcher raises FetchError on an answer it does not understand, so a site redesign shows up in the
health report instead of as an empty board.
"""
from __future__ import annotations

import html as htmlmod
import json
import re
from urllib.parse import quote, urlencode

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing
from .common import apply_jsonld, find_job_posting

UA_HTML = {"Accept": "text/html,application/xhtml+xml", "User-Agent": "Mozilla/5.0 (compatible; job-noti)"}


def _stop(jobs_page: list[Job], known, cutoff_days) -> bool:
    """A newest-first page that holds only seen or too-old postings: the rest is older still."""
    if not jobs_page:
        return True
    if known is not None and all(j.id in known for j in jobs_page):
        return True
    if cutoff_days is not None:
        now = dates.utcnow()
        ages = [dates.age_days(j.posted_at, now) for j in jobs_page]
        if all(a is not None and a > cutoff_days + 1 for a in ages):
            return True
    return False


class Amazon(Fetcher):
    """amazon.jobs. Board = "amazon" (US postings) or a search.json query string to narrow it
    ("normalized_country_code[]=USA&business_category[]=amazon-web-services").
    GET /en/search.json?sort=recent&offset=N&result_limit=100 - newest first, descriptions included."""

    name = "amazon"
    PAGE = 100
    MAX_PAGES = 200

    def list_jobs(self, board, cutoff_days=None, known=None):
        query = "normalized_country_code[]=USA" if board in ("", "amazon") else board
        jobs: dict[str, Job] = {}
        complete = True
        for page in range(self.MAX_PAGES):
            url = f"https://www.amazon.jobs/en/search.json?{query}&sort=recent&result_limit={self.PAGE}&offset={page * self.PAGE}"
            data = json_of(self.http.get(url, headers={"Accept": "application/json"}))
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                raise FetchError(f"amazon: unexpected answer ({str(data)[:80]})")
            batch = []
            for j in data["jobs"]:
                jid = str(j.get("id_icims") or j.get("id") or "")
                if not jid:
                    continue
                desc = "".join(
                    f"<h3>{h}</h3>{j[k]}" if h else (j.get(k) or "")
                    for h, k in (("", "description"), ("Basic qualifications", "basic_qualifications"),
                                 ("Preferred qualifications", "preferred_qualifications"))
                    if j.get(k)
                )
                job = Job(
                    id=jid, title=(j.get("title") or "").strip(),
                    url="https://www.amazon.jobs" + (j.get("job_path") or f"/en/jobs/{jid}"),
                    location=j.get("normalized_location") or j.get("location") or "",
                    posted_at=dates.normalize(j.get("posted_date")),
                    description_html=desc or None,
                    extra={"company": j.get("company_name") or ""},
                )
                batch.append(job)
                jobs.setdefault(jid, job)
            hits = int(data.get("hits") or 0)
            if len(data["jobs"]) < self.PAGE or (page + 1) * self.PAGE >= hits:
                break
            if _stop(batch, known, cutoff_days):
                complete = False
                break
        return Listing(list(jobs.values()), complete=complete)


class Apple(Fetcher):
    """jobs.apple.com. Board = "apple" (US) or a postLocation id ("postLocation-CANC").
    GET /api/v1/CSRFToken (token in the x-apple-csrf-token header), then POST /api/v1/search, newest
    first. Detail: GET /api/v1/jobDetails/{positionId} (description, minimum/preferred qualifications)."""

    name = "apple"
    MAX_PAGES = 150
    API = "https://jobs.apple.com/api/v1"

    def _token(self) -> str:
        resp = self.http.get(f"{self.API}/CSRFToken", headers={"Accept": "application/json"})
        tok = resp.headers.get("x-apple-csrf-token")
        if not tok:
            raise FetchError(f"apple: no CSRF token (HTTP {resp.status_code})")
        return tok

    def list_jobs(self, board, cutoff_days=None, known=None):
        loc = "postLocation-USA" if board in ("", "apple") else board
        headers = {"x-apple-csrf-token": self._token(), "Content-Type": "application/json", "Accept": "application/json"}
        jobs: dict[str, Job] = {}
        complete = True
        for page in range(1, self.MAX_PAGES + 1):
            body = {"query": "", "filters": {"locations": [loc]}, "page": page, "locale": "en-us", "sort": "newest", "format": {
                "longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}
            data = json_of(self.http.post(f"{self.API}/search", headers=headers, data=json.dumps(body)))
            res = data.get("res", data) if isinstance(data, dict) else None
            rows = (res or {}).get("searchResults") if isinstance(res, dict) else None
            if not isinstance(rows, list):
                raise FetchError(f"apple: unexpected answer ({str(data)[:80]})")
            batch = []
            for r in rows:
                pid = str(r.get("positionId") or r.get("id") or "")
                if not pid:
                    continue
                slug = r.get("transformedPostingTitle") or ""
                where = "; ".join(l.get("name") or "" for l in r.get("locations") or [] if isinstance(l, dict))
                if loc == "postLocation-USA" and where:
                    where = "; ".join(f"{w}, USA" for w in where.split("; "))  # names are bare ("Cupertino", store names)
                job = Job(
                    id=pid, title=(r.get("postingTitle") or "").strip(),
                    url=f"https://jobs.apple.com/en-us/details/{pid}/{slug}",
                    location=where, posted_at=dates.normalize(r.get("postDateInGMT") or r.get("postingDate")),
                    description_html=r.get("jobSummary") or None, needs_detail=True,
                    workplace="remote" if r.get("homeOffice") else None,
                )
                batch.append(job)
                jobs.setdefault(pid, job)
            total = int((res or {}).get("totalRecords") or 0)
            if not rows or len(jobs) >= total:
                break
            if _stop(batch, known, cutoff_days):
                complete = False
                break
        return Listing(list(jobs.values()), complete=complete)

    def detail(self, board, job):
        resp = self.http.get(f"{self.API}/jobDetails/{quote(job.id)}", headers={"Accept": "application/json"})
        if resp.status_code != 200:
            return job
        d = json_of(resp)
        d = d.get("res", d) if isinstance(d, dict) else {}
        parts = [(h, d.get(k)) for h, k in (("", "jobSummary"), ("Description", "description"),
                                             ("Minimum qualifications", "minimumQualifications"),
                                             ("Preferred qualifications", "preferredQualifications"),
                                             ("Pay and benefits", "postingPostLocationData"))]
        text = "".join(f"<h3>{h}</h3><p>{v}</p>" if h else f"<p>{v}</p>" for h, v in parts if isinstance(v, str) and v)
        job.description_html = text or job.description_html
        return job


class Google(Fetcher):
    """google.com/about/careers. Board = "google" (US) or a location ("Canada").
    The results page embeds its data in AF_initDataCallback({key: 'ds:1', ... data: [...]}); each entry
    is [id, title, url, [responsibilities], [qualifications], ..., [[location, ...]], ..., [created_s, ns]].
    20 per page, newest first with sort_by=date. Detail: the same data on the job page (full text)."""

    name = "google"
    MAX_PAGES = 150
    BASE = "https://www.google.com/about/careers/applications"
    _DS = re.compile(r"AF_initDataCallback\(\{key:\s*'ds:1'.*?data:(\[.*?\]), sideChannel", re.S)

    @staticmethod
    def _entries(page_html: str):
        m = Google._DS.search(page_html or "")
        if not m:
            return None
        try:
            data = json.loads(m.group(1))
        except ValueError:
            return None
        return data[0] if isinstance(data, list) and data and isinstance(data[0], list) else []

    @staticmethod
    def _job(e) -> Job | None:
        if not (isinstance(e, list) and len(e) > 2 and isinstance(e[0], str) and isinstance(e[1], str)):
            return None
        locs, posted, texts = [], None, []
        for x in e[3:]:
            if isinstance(x, list) and x and all(isinstance(y, list) and y and isinstance(y[0], str) for y in x):
                if not locs and any("," in y[0] or len(y) > 2 for y in x):
                    locs = [y[0] for y in x]
            elif isinstance(x, list) and len(x) == 2 and isinstance(x[0], str) and "<" in x[1 if isinstance(x[1], str) else 0]:
                texts.append(x[1] if isinstance(x[1], str) else x[0])
            elif isinstance(x, list) and len(x) == 2 and all(isinstance(y, int) for y in x) and x[0] > 1_000_000_000 and not posted:
                posted = dates.normalize(x[0])
        url = e[2] if isinstance(e[2], str) and e[2].startswith("http") else None
        slug = re.sub(r"[^a-z0-9]+", "-", e[1].lower()).strip("-")
        return Job(id=e[0], title=e[1].strip(), url=url or f"{Google.BASE}/jobs/results/{e[0]}-{slug}",
                   location="; ".join(locs), posted_at=posted, description_html="".join(texts) or None,
                   needs_detail=not texts)

    def list_jobs(self, board, cutoff_days=None, known=None):
        where = "United States" if board in ("", "google") else board
        jobs: dict[str, Job] = {}
        complete = True
        for page in range(1, self.MAX_PAGES + 1):
            url = f"{self.BASE}/jobs/results?{urlencode({'location': where, 'sort_by': 'date', 'page': page})}"
            entries = self._entries(self.http.get(url, headers=UA_HTML).text)
            if entries is None:
                raise FetchError("google: no ds:1 data on the results page (page layout changed)")
            batch = [j for j in (self._job(e) for e in entries) if j]
            for j in batch:
                jobs.setdefault(j.id, j)
            if len(entries) < 20:
                break
            if _stop(batch, known, cutoff_days):
                complete = False
                break
        return Listing(list(jobs.values()), complete=complete)

    def detail(self, board, job):
        resp = self.http.get(job.url, headers=UA_HTML)
        if resp.status_code != 200:
            return job
        ld = find_job_posting(resp.text)
        if ld:
            return apply_jsonld(job, ld)
        full = next((self._job(e) for e in (self._entries(resp.text) or []) if isinstance(e, list) and e and e[0] == job.id), None)
        if full and full.description_html:
            job.description_html = full.description_html
        return job


class Radancy(Fetcher):
    """Radancy / TalentBrew career sites (jobs.dell.com, www.lockheedmartinjobs.com). Board = host.
    GET /search-jobs/results?...&CurrentPage=N&RecordsPerPage=100 answers JSON whose "results" is the
    result list HTML (<a data-job-id href="/job/...">, <h2> title, .job-location, .job-date-posted).
    Detail: the job page's JSON-LD JobPosting."""

    name = "radancy"
    PAGE = 100
    MAX_PAGES = 80
    _A = re.compile(r'<a\b[^>]*href="(/job/[^"]+)"[^>]*data-job-id="(\d+)"[^>]*>(.*?)</a>'
                    r'|<a\b[^>]*data-job-id="(\d+)"[^>]*href="(/job/[^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
    _TOTAL = re.compile(r'data-total-pages="(\d+)"', re.I)

    @staticmethod
    def _text(fragment: str, cls: str) -> str:
        m = re.search(rf'class="[^"]*\b{cls}\b[^"]*"[^>]*>(.*?)</', fragment, re.S | re.I)
        return htmlmod.unescape(re.sub(r"<[^>]+>|\s+", " ", m.group(1))).strip() if m else ""

    def list_jobs(self, board, cutoff_days=None, known=None):
        base = f"https://{board}"
        jobs: dict[str, Job] = {}
        pages = 1
        page = 1
        while page <= min(pages, self.MAX_PAGES):
            q = urlencode({
                "ActiveFacetID": 0, "CurrentPage": page, "RecordsPerPage": self.PAGE, "Distance": 50, "RadiusUnitType": 0,
                "Keywords": "", "Location": "", "ShowRadius": "False", "IsPagination": "True" if page > 1 else "False",
                "FacetType": 0, "SearchResultsModuleName": "Search Results", "SearchFiltersModuleName": "Search Filters",
                "SortCriteria": 0, "SortDirection": 0, "SearchType": 5,
            })
            resp = self.http.get(f"{base}/search-jobs/results?{q}", headers={"Accept": "application/json",
                                                                         "X-Requested-With": "XMLHttpRequest"})
            if resp.status_code in (404, 410):
                raise BoardGone(f"radancy: HTTP {resp.status_code}")
            data = json_of(resp)
            frag = data.get("results") if isinstance(data, dict) else None
            if not isinstance(frag, str):
                raise FetchError(f"radancy: unexpected answer ({str(data)[:80]})")
            t = self._TOTAL.search(frag)
            pages = int(t.group(1)) if t else pages
            found = 0
            for m in self._A.finditer(frag):
                href, jid, inner = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(4), m.group(6))
                found += 1
                h = re.search(r"<h[23][^>]*>(.*?)</h[23]>", inner, re.S)
                title = htmlmod.unescape(re.sub(r"<[^>]+>|\s+", " ", h.group(1) if h else inner)).strip()
                where = self._text(inner, "job-location")
                if where and title.endswith(where):  # some sites put the location inside the <h2>
                    title = title[: -len(where)].strip(" -–|")
                posted = self._text(inner, "job-date-posted")
                jobs.setdefault(jid, Job(id=jid, title=title, url=base + href, location=where,
                                         posted_at=dates.normalize(posted) if posted else None, needs_detail=True))
            if not found:
                break
            page += 1
        if not jobs and page == 1:
            raise FetchError("radancy: no job links in the results (layout changed?)")
        return Listing(list(jobs.values()))

    def detail(self, board, job):
        resp = self.http.get(job.url, headers=UA_HTML)
        if resp.status_code != 200:
            return job
        return apply_jsonld(job, find_job_posting(resp.text))


class USAJobs(Fetcher):
    """USAJOBS (federal jobs: DoD, VA, DHS, NASA, IRS, ...). Board = a search query string for
    data.usajobs.gov/api/search, e.g. "Organization=VA&JobCategoryCode=2210" (2210 = IT management,
    1550 = computer science, 0854 = computer engineering). Needs a free API key from
    developer.usajobs.gov: set USAJOBS_API_KEY and USAJOBS_EMAIL (the e-mail the key was issued to)."""

    name = "usajobs"
    PAGE = 500
    MAX_PAGES = 20
    UNITS = {"PA": "year", "PH": "hour", "PD": "day", "PW": "week", "BW": "week", "PM": "month"}

    def list_jobs(self, board, cutoff_days=None, known=None):
        import os

        from ..extract import make_salary
        key, email = os.environ.get("USAJOBS_API_KEY"), os.environ.get("USAJOBS_EMAIL")
        if not key or not email:
            # No key yet: an empty, incomplete listing (nothing ages out); the README says how to add one.
            return Listing([], complete=False)
        headers = {"Authorization-Key": key, "User-Agent": email, "Host": "data.usajobs.gov"}
        jobs: dict[str, Job] = {}
        for page in range(1, self.MAX_PAGES + 1):
            q = f"{board}&ResultsPerPage={self.PAGE}&Page={page}&SortField=opendate&SortDirection=desc"
            data = json_of(self.http.get(f"https://data.usajobs.gov/api/search?{q}", headers=headers))
            res = (data or {}).get("SearchResult") if isinstance(data, dict) else None
            items = (res or {}).get("SearchResultItems") if isinstance(res, dict) else None
            if not isinstance(items, list):
                raise FetchError(f"usajobs: unexpected answer ({str(data)[:80]})")
            for it in items:
                d = it.get("MatchedObjectDescriptor") or {}
                jid = str(d.get("PositionID") or it.get("MatchedObjectId") or "")
                if not jid:
                    continue
                pay = (d.get("PositionRemuneration") or [{}])[0]
                det = ((d.get("UserArea") or {}).get("Details") or {})
                duties = det.get("MajorDuties") or []
                desc = "".join(f"<p>{x}</p>" for x in [det.get("JobSummary"), *duties, d.get("QualificationSummary")] if isinstance(x, str) and x)
                jobs.setdefault(jid, Job(
                    id=jid, title=(d.get("PositionTitle") or "").strip(),
                    url=d.get("PositionURI") or f"https://www.usajobs.gov/job/{it.get('MatchedObjectId')}",
                    location=d.get("PositionLocationDisplay") or "",
                    posted_at=dates.normalize(d.get("PublicationStartDate")),
                    description_html=desc or None,
                    salary=make_salary(pay.get("MinimumRange"), pay.get("MaximumRange"), "USD",
                                       self.UNITS.get(pay.get("RateIntervalCode"))),
                    workplace="remote" if det.get("RemoteIndicator") else None,
                    extra={"company": d.get("OrganizationName") or ""},
                ))
            total = int(((res or {}).get("SearchResultCountAll")) or 0)
            if not items or page * self.PAGE >= total:
                break
        return Listing(list(jobs.values()))


class Avature(Fetcher):
    """Avature career sites (MetLife, Delta, Goldman Sachs, Epic, Synopsys, ...). Board = host, or host/portal
    when the portal is not one of the usual ones ("metlife.avature.net/en_US/careers").
    Listing: GET /{portal}/SearchJobs?jobRecordsPerPage=50&jobOffset=N (HTML; job links end in
    /JobDetail/<slug>/<id>). Detail: the job page (JSON-LD when present, else its text)."""

    name = "avature"
    PAGE = 50
    MAX_PAGES = 80
    PORTALS = ("careers", "en_US/careers", "en_US/External", "External", "jobs", "en_US/jobs", "Careers")
    _LINK = re.compile(r'<a\b[^>]*href="([^"]*/JobDetail/[^"/]*/(\d+))"[^>]*>(.*?)</a>', re.S | re.I)

    def _portal(self, board: str) -> tuple[str, str]:
        host, _, portal = board.partition("/")
        if portal:
            return host, portal
        hit = self.cache.get(f"avature-portal:{host}")
        if hit:
            return host, hit["portal"]
        # The portal path from the site's own links ("/en_US/careers/SearchJobs", "/MetLifeCareers/SearchJobs")
        tried = []
        for start in (f"https://{host}/", f"https://{host}/careers"):
            try:
                page = self.http.get(start, headers=UA_HTML, ok_statuses=(403,))
            except FetchError:
                continue
            for m in re.finditer(r'(?:https?://[^/"\']+)?/([A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)?)/(?:SearchJobs|JobDetail)\b', page.text):
                if m.group(1) not in tried:
                    tried.append(m.group(1))
        for p in tried + [p for p in self.PORTALS if p not in tried]:
            resp = self.http.get(f"https://{host}/{p}/SearchJobs?jobRecordsPerPage=10", headers=UA_HTML, ok_statuses=(403,))
            if resp.status_code == 200 and "/JobDetail/" in resp.text:
                self.cache[f"avature-portal:{host}"] = {"portal": p, "at": dates.iso(dates.utcnow())}
                return host, p
        raise BoardGone(f"avature: no job search found on {host} (set the portal: avature/{host}/<portal>)")

    def list_jobs(self, board, cutoff_days=None, known=None):
        host, portal = self._portal(board)
        jobs: dict[str, Job] = {}
        for page in range(self.MAX_PAGES):
            url = f"https://{host}/{portal}/SearchJobs?jobRecordsPerPage={self.PAGE}&jobOffset={page * self.PAGE}"
            text = self.http.get(url, headers=UA_HTML).text
            new = 0
            for href, jid, inner in self._LINK.findall(text):
                title = htmlmod.unescape(re.sub(r"<[^>]+>|\s+", " ", inner)).strip()
                if not title or jid in jobs:
                    if jid in jobs and not jobs[jid].title and title:
                        jobs[jid].title = title
                    continue
                link = htmlmod.unescape(href)
                jobs[jid] = Job(id=jid, title=title, url=link if link.startswith("http") else f"https://{host}{link}",
                                location="", needs_detail=True)
                new += 1
            if new < self.PAGE // 2:  # last page (or a page repeating the previous one)
                break
        if not jobs:
            raise FetchError(f"avature: no job links on https://{host}/{portal}/SearchJobs")
        return Listing(list(jobs.values()))

    _FIELD = re.compile(r'(?is)<(?:span|div|dt|label|h\d)[^>]*>\s*(Location|Locations|City|Work Location|Job Location|'
                        r'Date posted|Posting Date|Posted)\s*:?\s*</(?:span|div|dt|label|h\d)>\s*<(?:span|div|dd|p)[^>]*>(.*?)</')

    def detail(self, board, job):
        resp = self.http.get(job.url, headers=UA_HTML)
        if resp.status_code != 200:
            return job
        ld = find_job_posting(resp.text)
        if ld:
            return apply_jsonld(job, ld)
        for label, value in self._FIELD.findall(resp.text):
            v = htmlmod.unescape(re.sub(r"<[^>]+>|\s+", " ", value)).strip()
            if label.lower().startswith(("loc", "city", "work", "job")) and v and not job.location:
                job.location = v
            elif v and not job.posted_at:
                job.posted_at = dates.normalize(v)
        m = re.search(r'(?is)<(?:div|section)[^>]*class="[^"]*(?:article__content|job-description|description)[^"]*"[^>]*>(.*?)</(?:div|section)>\s*</', resp.text)
        job.description_html = m.group(1) if m else job.description_html
        return job
