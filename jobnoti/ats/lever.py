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

    def list_jobs(self, board, cutoff_days=None, known=None):
        # Lever lists postings in no particular order, so every page carries its own ETag: an unchanged
        # page (HTTP 304) holds only postings already seen and is skipped.
        posts: list[dict] = []
        changed, every_page_read = False, True
        for page in range(MAX_PAGES):
            url = f"https://api.lever.co/v0/postings/{quote(board, safe='')}?mode=json&skip={page * PAGE}&limit={PAGE}"
            part = f"p{page}"
            data = self.get_json_cached(url, board, part)
            if data is UNCHANGED:
                every_page_read = False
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
            posts.extend(data)
            self.remember_etag(board, part, count=len(data))
            if len(data) < PAGE:
                break
        if not changed:
            return Listing([], unchanged=True)
        jobs = []
        for p in posts:
            cats = p.get("categories") or {}
            locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
            jobs.append(
                Job(
                    id=p["id"],
                    title=(p.get("text") or "").strip(),
                    url=p.get("hostedUrl") or f"https://jobs.lever.co/{board}/{p['id']}",
                    location="; ".join(locs),
                    posted_at=dates.normalize(p.get("createdAt")),
                    description_html=lever_content(p),
                    salary=lever_salary(p.get("salaryRange")),
                    workplace=normalize_workplace(p.get("workplaceType")),
                )
            )
        return Listing(jobs, complete=every_page_read)
