"""Workable widget API.

GET https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true
One request per account, descriptions included; published_on is a bare date. 404 = gone.
Note: Workable answers 429 "Access is temporarily blocked" to clients that request too many
unknown accounts; that is a FetchError (retry next run), never 'gone'.
"""
from __future__ import annotations

from urllib.parse import quote

from .. import dates
from ..http import FetchError
from ..models import UNCHANGED, Fetcher, Job, Listing


def _loc(l: dict) -> str:
    return ", ".join(p for p in (l.get("city"), l.get("region") or l.get("state"), l.get("country")) if p)


class Workable(Fetcher):
    name = "workable"

    def list_jobs(self, board, cutoff_days=None, known=None):
        url = f"https://apply.workable.com/api/v1/widget/accounts/{quote(board, safe='')}?details=true"
        data = self.get_json_cached(url, board)
        if data is UNCHANGED:
            return Listing([], unchanged=True)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise FetchError("workable: unexpected response shape")
        jobs = []
        for j in data["jobs"]:
            locs = [_loc(l) for l in j.get("locations") or [] if not l.get("hidden")]
            loc = "; ".join(x for x in locs if x) or _loc(j)
            jobs.append(
                Job(
                    id=j["shortcode"],
                    title=(j.get("title") or "").strip(),
                    url=j.get("url") or f"https://apply.workable.com/j/{j['shortcode']}",
                    location=loc,
                    posted_at=dates.normalize(j.get("published_on") or j.get("created_at")),
                    description_html=j.get("description"),
                    workplace="remote" if j.get("telecommuting") else None,
                )
            )
        self.remember_etag(board)
        return Listing(jobs)
