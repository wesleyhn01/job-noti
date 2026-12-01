"""iCIMS hosted career portals. Board = portal subdomain (e.g. `careers-peraton` -> careers-peraton.icims.com).

Listing: GET https://{sub}.icims.com/sitemap.xml - every open posting in one request (job-board-aggregator's
method). Titles come from the URL slug, which is lossy ('Software Engineer II'); the exact title,
location, date and description come from the posting's JSON-LD, fetched only for matching postings.
Fallback when a portal has no sitemap: the paged search page (`/jobs/search?ss=1&in_iframe=1&pr=N`,
open-jobs' card parser).
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from urllib.parse import unquote

from ..http import BoardGone, FetchError
from ..models import Fetcher, Job, Listing
from .common import apply_jsonld, find_job_posting

SM_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
JOB_URL = re.compile(r"/jobs/(\d+)/([^/]+)/job")
MAX_SEARCH_PAGES = 200


# Slugs are lowercase: these words are put back in capitals so case-sensitive category patterns
# (config.yaml's `\bIT\b`) still match. The exact title replaces this after the detail fetch.
ACRONYMS = {
    "it", "qa", "sre", "soc", "noc", "aws", "gcp", "sql", "ui", "ux", "api", "ml", "ai", "dba", "etl", "iam",
    "grc", "isso", "issm", "sdet", "ciso", "hr", "vp", "ii", "iii", "iv", "sr", "jr", "us", "usa", "ts", "sci",
}


def title_from_slug(slug: str) -> str:
    t = re.sub(r"\s+", " ", unquote(slug).replace("-", " ")).strip()
    cap = lambda w: re.sub(r"[A-Za-z]", lambda m: m.group().upper(), w, count=1)  # noqa: E731  "(marc)" -> "(Marc)"
    return " ".join(w.upper() if w.lower() in ACRONYMS else cap(w) for w in t.split(" "))


def parse_sitemap(xml_text: str) -> list[Job]:
    root = ET.fromstring(xml_text)
    jobs = {}
    for url in root.iter(f"{SM_NS}url"):
        loc = (url.findtext(f"{SM_NS}loc") or "").strip()
        m = JOB_URL.search(loc)
        if not m or m.group(1) in jobs:
            continue
        jobs[m.group(1)] = Job(id=m.group(1), title=title_from_slug(m.group(2)), url=loc, needs_detail=True)
    return list(jobs.values())


def parse_cards(page_html: str) -> list[Job]:
    out = []
    for card in re.findall(r'<li class="iCIMS_JobCardItem">(.*?)</li>', page_html, re.S):
        a = re.search(r'<a href="([^"]+)"[^>]*class="iCIMS_Anchor"[^>]*>(.*?)</a>', card, re.S)
        if not a:
            continue
        url = html.unescape(a.group(1))
        url = re.sub(r"([?&])in_iframe=1(&|$)", r"\1", url).rstrip("?&")
        h = re.search(r"<h3[^>]*>(.*?)</h3>", a.group(2), re.S)
        title = html.unescape(re.sub(r"<[^>]+>", " ", h.group(1) if h else a.group(2)))
        m = re.search(r"/jobs/(\d+)/", url)
        loc = re.search(r'<div class="col-xs-6 header left">(.*?)</div>', card, re.S)
        location = ""
        if loc:
            location = html.unescape(re.sub(r"<span class=\"sr-only field-label\">[^<]*</span>|<[^>]+>", " ", loc.group(1)))
        out.append(Job(id=m.group(1) if m else url, title=re.sub(r"\s+", " ", title).strip(), url=url,
                       location=re.sub(r"\s+", " ", location).strip(), needs_detail=True))
    return out


class Icims(Fetcher):
    name = "icims"

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = f"{board.lower()}.icims.com"
        resp = self.http.get(f"https://{host}/sitemap.xml", headers={"Accept": "application/xml"}, allow_redirects=False)
        if resp.status_code == 200 and "<urlset" in resp.text[:500]:
            try:
                return Listing(parse_sitemap(resp.text))
            except ET.ParseError:
                pass
        return self._search(host)

    def _search(self, host: str) -> Listing:
        jobs: dict[str, Job] = {}
        total_pages = 1
        pr = 0
        while pr < min(total_pages, MAX_SEARCH_PAGES):
            resp = self.http.get(f"https://{host}/jobs/search?ss=1&in_iframe=1&pr={pr}", headers={"Accept": "text/html"}, allow_redirects=False)
            if resp.status_code in (404, 410):
                raise BoardGone(f"icims: search HTTP {resp.status_code}")
            if 300 <= resp.status_code < 400:
                target = resp.headers.get("location", "")
                if "/jobs/login" in target:
                    raise FetchError("icims: portal requires login")
                raise FetchError(f"icims: portal redirects to {target[:80]}")
            if pr == 0:
                m = re.search(r"Page\s+\d+\s+of\s+(\d+)", resp.text)
                total_pages = int(m.group(1)) if m else 1
            for j in parse_cards(resp.text):
                jobs.setdefault(j.id, j)
            pr += 1
        return Listing(list(jobs.values()))

    def detail(self, board, job):
        sep = "&" if "?" in job.url else "?"
        resp = self.http.get(f"{job.url}{sep}in_iframe=1", headers={"Accept": "text/html"})
        if resp.status_code >= 400:
            return job
        ld = find_job_posting(resp.text)
        if ld:
            if ld.get("title"):
                job.title = ld["title"].strip()
            job.location = ""
            apply_jsonld(job, ld)
        return job
