"""Oracle Taleo Enterprise career sections. Board = subdomain (`textron` -> textron.taleo.net).

Ported from open-jobs:
- Career section + portal: GET /careersection/jobsearch.ftl?lang=en follows a redirect to the default
  section (/careersection/{cs}/...) whose HTML carries `portal=<n>`.
- Listing: POST /careersection/rest/jobboard/searchjobs?lang=en&portal=N {"pageNo": n}.
- Detail: GET /careersection/{cs}/jobdetail.ftl?job={contestNo}; the page state is a URL-encoded,
  `!|!`-delimited blob in the hidden input `initialHistory`, rich-text fields prefixed `!*!`.
A subdomain that redirects off taleo.net (e.g. to a SelectMinds referral site) is reported as an error.
"""
from __future__ import annotations

import html
import re
from urllib.parse import quote, unquote, urlsplit

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing

CLOSED_PAGE = re.compile(r"no longer (available|accepting applications|posted|open)|has been (closed|filled|removed)", re.I)

MAX_PAGES = 200


def _lenient_unquote(s: str) -> str:
    try:
        return unquote(s, errors="strict")
    except UnicodeDecodeError:
        return unquote(s)


class Taleo(Fetcher):
    name = "taleo"

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = f"https://{board.lower()}.taleo.net"
        resp = self.http.get(f"{host}/careersection/jobsearch.ftl?lang=en", headers={"Accept": "text/html"})
        if resp.status_code in (404, 410):
            raise BoardGone(f"taleo: HTTP {resp.status_code}")
        final = urlsplit(resp.url)
        if not (final.hostname or "").endswith("taleo.net"):  # hostname: "x.taleo.net:443" counts
            raise FetchError(f"taleo: redirects off Taleo to {final.netloc}")
        cs = re.search(r"/careersection/([^/?#]+)/", resp.url)
        portal = re.search(r"portal=(\d+)", resp.text)
        if not cs or not portal:
            raise FetchError("taleo: career section/portal not found (SSO or unsupported layout)")
        cs = cs.group(1)
        search = f"{host}/careersection/rest/jobboard/searchjobs?lang=en&portal={portal.group(1)}"
        headers = {"Content-Type": "application/json", "Accept": "application/json", "tz": "GMT+00:00", "tzname": "UTC"}
        jobs: dict[str, Job] = {}
        page_no, total_pages = 1, 1
        while page_no <= min(total_pages, MAX_PAGES):
            data = json_of(self.http.post(search, json={"pageNo": page_no}, headers=headers))
            if data.get("careerSectionUnAvailable") or not data.get("pagingData"):
                raise FetchError(f"taleo: career section {cs} unavailable")
            pd = data["pagingData"]
            total_pages = -(-int(pd.get("totalCount") or 0) // max(1, int(pd.get("pageSize") or 1)))
            for req in data.get("requisitionList") or []:
                jid = str(req.get("contestNo") or req.get("jobId"))
                cols = req.get("column") or []
                link = req.get("linkedColumn") or 0
                title = cols[link] if link < len(cols) else (cols[0] if cols else "")
                loc_idx = req.get("locationsColumns") or []
                loc = ""
                if loc_idx and loc_idx[0] < len(cols):
                    loc = re.sub(r'[\[\]"]', "", cols[loc_idx[0]]).replace(",", ", ").replace("  ", " ")
                posted = None
                for i, c in enumerate(cols):
                    if i != link and i not in loc_idx and re.search(r"\d{4}", c or ""):
                        posted = dates.normalize(c)
                        if posted:
                            break
                jobs.setdefault(jid, Job(
                    id=jid, title=html.unescape(title).strip(),
                    url=f"{host}/careersection/{cs}/jobdetail.ftl?job={quote(str(req.get('contestNo') or jid))}&lang=en",
                    location=loc, posted_at=posted, needs_detail=True,
                ))
            page_no += 1
        return Listing(list(jobs.values()))

    def detail(self, board, job):
        resp = self.http.get(job.url, headers={"Accept": "text/html"})
        if resp.status_code >= 400:
            self.check_gone(board, resp.status_code)
            return job
        m = re.search(r'id="initialHistory"\s+value="([^"]*)"', resp.text)
        if not m:
            # Taleo answers a closed posting with HTTP 200 and a "no longer available" page.
            if CLOSED_PAGE.search(resp.text):
                self.check_gone(board, 410, "(no longer available)")
            return job
        self.detail_answered(board)
        parts = [p.replace("\\", "") for p in _lenient_unquote(html.unescape(m.group(1))).split("!|!")]
        rich = []
        for p in parts:
            if p.startswith("!*!") and p[3:].strip() and p[3:].strip() not in rich:
                rich.append(p[3:].strip())
        if rich:
            job.description_html = "\n".join(rich)
        return job
