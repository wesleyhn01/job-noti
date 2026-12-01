"""SAP SuccessFactors Career Site Builder (RMK) sites. Board = site hostname (jobs.bokf.com).

Detail (only for matching postings whose feed item has no pubDate): the job page's
<meta itemprop="datePosted" content="Fri Nov 20 00:00:00 UTC 2026">.

GET https://{host}/sitemap.xml is a Google-Jobs RSS feed with every posting, full description included,
so a board is one request. Titles arrive as "Role (City, ST, CC, zip)". A plain sitemap instead of the
RSS feed means the host is not an RMK jobs site (gone); anything else (a maintenance page) is an error.
"""
from __future__ import annotations

import html
import re

from .. import dates
from ..http import BoardGone, FetchError
from ..models import Fetcher, Job, Listing


def _tag(item: str, name: str) -> str | None:
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", item, re.S)
    if not m:
        return None
    v = m.group(1).strip()
    if v.startswith("<![CDATA[") and v.endswith("]]>"):
        v = v[9:-3]
    return v.strip() or None


def parse_rss(xml_text: str) -> list[Job]:
    jobs, seen = [], set()
    for item in re.findall(r"<item>(.*?)</item>", xml_text, re.S):
        link = html.unescape(_tag(item, "link") or "")
        jid = _tag(item, "g:id") or (re.search(r"/(\d+)/?$", link).group(1) if re.search(r"/(\d+)/?$", link) else None)
        title = _tag(item, "title")
        if not jid or not title or not link or jid in seen:
            continue
        seen.add(jid)
        title = html.unescape(title)
        loc = _tag(item, "g:location")
        m = re.search(r"\(([^()]+)\)\s*$", title)
        if not loc and m:
            loc = m.group(1)
        desc = _tag(item, "description")
        jobs.append(Job(
            id=jid,
            title=re.sub(r"\s*\([^()]*\)\s*$", "", title).strip(),
            url=link,
            location=html.unescape(loc or ""),
            posted_at=dates.normalize(_tag(item, "pubDate")),
            description_html=html.unescape(desc) if desc else None,  # entity-escaped HTML inside CDATA
            # Some feeds (jobs.bokf.com) have no pubDate: the job page's datePosted meta has it.
            needs_detail=not _tag(item, "pubDate"),
        ))
    return jobs


class SuccessFactors(Fetcher):
    name = "successfactors"

    def list_jobs(self, board, cutoff_days=None, known=None):
        resp = self.http.get(f"https://{board.lower()}/sitemap.xml", headers={"Accept": "application/xml"})
        if resp.status_code in (404, 410):
            raise BoardGone(f"successfactors: sitemap.xml HTTP {resp.status_code}")
        head = resp.text[:2000]
        if "<rss" not in head:
            if "<urlset" in head or "<sitemapindex" in head:  # a real sitemap: the host is not an RMK jobs site
                raise BoardGone("successfactors: /sitemap.xml is not an RMK jobs feed")
            raise FetchError("successfactors: /sitemap.xml answered without the jobs feed (maintenance page?)")
        return Listing(parse_rss(resp.text))

    def detail(self, board, job):
        resp = self.http.get(job.url, headers={"Accept": "text/html"})
        if resp.status_code < 400:
            m = re.search(r'itemprop="datePosted"\s+content="([^"]+)"', resp.text)
            if m:
                job.posted_at = dates.normalize(m.group(1)) or job.posted_at
        return job
