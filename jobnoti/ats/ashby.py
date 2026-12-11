"""Ashby posting API.

GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
One request per board, descriptions included. Pay: compensation.summaryComponents (Salary), falling
back to the scrapeable summary text. 404 = board gone.
"""
from __future__ import annotations

from urllib.parse import quote

from .. import dates
from ..extract import make_salary, salary_from_text
from ..places import normalize_workplace
from ..http import FetchError
from ..models import UNCHANGED, Fetcher, Job, Listing
from .common import join_locs

INTERVALS = {"1 YEAR": "year", "1 HOUR": "hour", "1 MONTH": "month", "1 WEEK": "week", "1 DAY": "day"}


def ashby_salary(comp):
    if not isinstance(comp, dict):
        return None
    comps = list(comp.get("summaryComponents") or [])
    for tier in comp.get("compensationTiers") or []:
        comps.extend(tier.get("components") or [])
    for c in comps:
        if c.get("compensationType") == "Salary" and (c.get("minValue") or c.get("maxValue")):
            return make_salary(c.get("minValue"), c.get("maxValue"), c.get("currencyCode") or "USD", INTERVALS.get(c.get("interval"), c.get("interval")))
    for key in ("scrapeableCompensationSalarySummary", "compensationTierSummary"):
        if comp.get(key):
            s = salary_from_text("salary " + comp[key])
            if s:
                return s
    return None


class Ashby(Fetcher):
    name = "ashby"

    def list_jobs(self, board, cutoff_days=None, known=None):
        url = f"https://api.ashbyhq.com/posting-api/job-board/{quote(board, safe='')}?includeCompensation=true"
        data = self.get_json_cached(url, board)
        if data is UNCHANGED:
            return Listing([], unchanged=True)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise FetchError("ashby: unexpected response shape")
        jobs = []
        for j in data["jobs"]:
            if j.get("isListed") is False:
                continue
            locs = [j.get("location")] + [s.get("location") for s in j.get("secondaryLocations") or []]
            loc = join_locs([x for x in locs if x])
            seen = known is not None and str(j.get("id")) in known  # only new postings need their description
            jobs.append(
                Job(
                    id=j["id"],
                    title=(j.get("title") or "").strip(),
                    url=j.get("jobUrl") or f"https://jobs.ashbyhq.com/{board}/{j['id']}",
                    location=loc,
                    posted_at=dates.normalize(j.get("publishedAt")),
                    description_html=None if seen else (j.get("descriptionHtml") or j.get("descriptionPlain")),
                    salary=ashby_salary(j.get("compensation")),
                    workplace=normalize_workplace(j.get("workplaceType")) or ("remote" if j.get("isRemote") else None),
                )
            )
        self.remember_etag(board)
        return Listing(jobs)
