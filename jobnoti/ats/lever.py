"""Lever postings API.

GET https://api.lever.co/v0/postings/{slug}?mode=json&skip=N&limit=100, If-None-Match per page.
The description is split over description/lists/additional; stitch it back. `salaryRange` is
structured pay. 404 or {"ok":false,"error":"Document not found"} = board gone.
"""
from __future__ import annotations

from urllib.parse import quote

from .. import dates
from ..extract import make_salary
from ..places import normalize_workplace
from ..http import BoardGone, FetchError
from ..models import UNCHANGED, Fetcher, Job, Listing

PAGE = 100
MAX_PAGES = 100


def lever_content(p: dict) -> str:
    parts = [p.get("description") or (p.get("opening") or "") + (p.get("descriptionBody") or "")]
    for lst in p.get("lists") or []:
        parts.append(f"<h3>{lst.get('text', '')}</h3><ul>{lst.get('content', '')}</ul>")
    if p.get("additional"):
        parts.append(p["additional"])
    return "\n".join(x for x in parts if x)


def lever_salary(sr):
    if not isinstance(sr, dict):
        return None
    return make_salary(sr.get("min"), sr.get("max"), sr.get("currency") or "USD", sr.get("interval"))


class Lever(Fetcher):
    name = "lever"

    @staticmethod
    def _job(board: str, p: dict, known) -> Job:
        seen = known is not None and str(p.get("id")) in known  # only new postings need their description
        cats = p.get("categories") or {}
        locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        return Job(
            id=p["id"],
            title=(p.get("text") or "").strip(),
            url=p.get("hostedUrl") or f"https://jobs.lever.co/{board}/{p['id']}",
            location="; ".join(locs),
            posted_at=dates.normalize(p.get("createdAt")),
            description_html=None if seen else lever_content(p),
            salary=lever_salary(p.get("salaryRange")),
            workplace=normalize_workplace(p.get("workplaceType")),
        )

    def list_jobs(self, board, cutoff_days=None, known=None):
        # Lever lists postings in no particular order, so every page carries its own ETag: an unchanged
        # page (HTTP 304) holds only postings already seen and is skipped.
        jobs: list[Job] = []
        still: list[str] = []  # ids on unchanged pages (remembered with each page's ETag)
        changed, every_page_known = False, True
        for page in range(MAX_PAGES):
            url = f"https://api.lever.co/v0/postings/{quote(board, safe='')}?mode=json&skip={page * PAGE}&limit={PAGE}"
            part = f"p{page}"
            data = self.get_json_cached(url, board, part)
            if data is UNCHANGED:
                ids = self.cached_ids(board, part)
                if ids is None:  # ETag saved by an older version, without the page's ids
                    every_page_known = False
                else:
                    still.extend(ids)
                if (self.cached_count(board, part) or 0) < PAGE:
                    break
                continue
            if isinstance(data, dict):
                if "not found" in str(data.get("error", "")).lower():
                    raise BoardGone("lever: document not found")
                raise FetchError(f"lever: unexpected response {str(data)[:120]}")
            if not isinstance(data, list):
                raise FetchError("lever: unexpected response shape")
            changed = True
            # Each page becomes Jobs at once (its raw postings, descriptions and all, are not kept).
            jobs.extend(self._job(board, p, known) for p in data)
            self.remember_etag(board, part, count=len(data), ids=[str(p["id"]) for p in data if p.get("id")])
            if len(data) < PAGE:
                break
        if not changed:
            return Listing([], unchanged=True)
        # Complete when every page was read or is unchanged with its ids known: ids missing from it have
        # really left the board, so `seen` can forget them in time (it grew without end otherwise).
        return Listing(jobs, complete=every_page_known, still_listed=[i for i in still if i not in {j.id for j in jobs}])
