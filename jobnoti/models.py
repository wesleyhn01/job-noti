from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .extract import Salary
from .http import BoardGone, PostingGone, json_of


@dataclass
class Job:
    """One posting, normalized across platforms."""

    id: str
    title: str
    url: str
    location: str = ""
    # ISO 8601 timestamp ("2026-11-28T14:14:00Z") or a bare date ("2026-11-28") when the source only
    # gives a date. None when unknown (first_seen is used instead).
    posted_at: str | None = None
    description_html: str | None = None
    salary: Salary | None = None  # structured pay from the platform, when it provides one
    workplace: str | None = None  # "remote" / "hybrid" / "onsite" from a platform field; else detected from text
    # Listing came without a full description / exact date / pay: fetch the posting once if it matches.
    needs_detail: bool = False
    # Platform-specific values the detail fetch needs (paths, ids). JSON-safe: stored in state while a
    # failed detail fetch waits for its retry.
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if v not in (None, "", {}, False) and k != "salary"}
        if self.salary:
            s = self.salary
            d["salary"] = [s.lo, s.hi, s.currency, s.unit]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        d = dict(d)
        sal = d.pop("salary", None)
        job = cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
        if sal:
            job.salary = Salary(float(sal[0]), float(sal[1]), sal[2], sal[3])
        return job


@dataclass
class Listing:
    jobs: list[Job]
    # False when the fetcher stopped early on purpose (e.g. Workday past the age cutoff) or when the
    # platform caps the listing: absent ids then say nothing about the job being closed.
    complete: bool = True
    # The server said the listing has not changed since the last run (HTTP 304): nothing to diff.
    unchanged: bool = False
    # Ids known to be still listed without being in `jobs` (e.g. Lever pages that answered 304): they
    # count as seen today and as part of a complete listing, but are never new postings.
    still_listed: list[str] = field(default_factory=list)


def drop_seen_descriptions(listing: Listing, known) -> None:
    """Forget the descriptions a listing carried for postings already seen: only new postings are
    matched and sent, and on boards like Lever and Ashby every posting's full text comes with the
    listing (tens of MB on a big board, held while the board is processed)."""
    for j in listing.jobs:
        if j.description_html and j.id in known:
            j.description_html = None


UNCHANGED = object()


class Fetcher:
    """Base class. Subclasses implement list_jobs, and detail when listings lack descriptions."""

    name = ""

    def __init__(self, http, cfg: dict | None = None):
        self.http = http
        self.cfg = cfg or {}
        # Discovery results and ETags kept between runs (Workday sites, Eightfold domains, listing
        # ETags). The runner points this at the saved state; `check` and `preview` start empty.
        self.cache: dict = {}
        self.conditional = False  # send If-None-Match with stored ETags (set by the runner)
        self._pending: dict = {}  # board -> ETag seen this run, kept once the listing proves complete
        self._detail_ok: set = set()  # boards whose posting pages (URLs this fetcher builds) answered this run

    def list_jobs(self, board: str, cutoff_days: int | None = None, known: set | None = None) -> Listing:  # pragma: no cover
        """All current postings of a board. `known`: ids already seen on this board (None on a first
        read); fetchers whose listing is sorted newest-first stop paging once they reach those."""
        raise NotImplementedError

    def migrate_id(self, old: str) -> str | None:
        """New id for a job id saved in an older format (None: unchanged). See Workday."""
        return None

    def detail(self, board: str, job: Job) -> Job:
        """Fill description/posted_at/salary for one job. Default: nothing to add."""
        return job

    # -- closed postings ----------------------------------------------------------------------------
    def detail_answered(self, board: str) -> None:
        """A posting page of this board answered: the way this fetcher builds those URLs works there."""
        self._detail_ok.add(board)

    def check_gone(self, board: str, status: int, what: str = "") -> None:
        """For fetchers that build a posting's URL themselves: a 404/410 means the posting was closed
        only once another posting of the same board answered at a URL built the same way this run.
        Before that it could be a wrong URL pattern, so the posting is kept (sent without details)."""
        if status in (404, 410) and board in self._detail_ok:
            raise PostingGone(f"{self.name}: posting HTTP {status}{' ' + what if what else ''}")

    # -- conditional GET ----------------------------------------------------------------------------
    def get_json_cached(self, url: str, board: str, part: str = ""):
        """GET with If-None-Match (when conditional). Returns UNCHANGED on HTTP 304, else the JSON.
        `part` names one page of a paged listing; call remember_etag() to keep the new ETag."""
        key = f"etag:{self.name}/{board}" + (f"#{part}" if part else "")
        hit = self.cache.get(key) if self.conditional else None
        headers = {"If-None-Match": hit["etag"]} if hit and hit.get("url") == url else {}
        resp = self.http.get(url, headers=headers, ok_statuses=(304,))
        if resp.status_code == 304:
            return UNCHANGED
        if resp.status_code in (404, 410):
            self.cache.pop(key, None)
            raise BoardGone(f"HTTP {resp.status_code} for {url.split('?')[0]}")
        self._pending[(board, part)] = (key, url, resp.headers.get("ETag"))
        return json_of(resp)

    def remember_etag(self, board: str, part: str = "", keep: bool = True, count: int | None = None,
                      ids: list[str] | None = None) -> None:
        """Store the ETag of the last get_json_cached(board, part); keep=False drops it instead. `ids`:
        the page's job ids, so a later 304 for the page still says which postings it lists."""
        key, url, etag = self._pending.pop((board, part), (None, None, None))
        if not key:
            return
        if etag and keep:
            self.cache[key] = {"etag": etag, "url": url, **({"count": count} if count is not None else {}),
                               **({"ids": ids} if ids is not None else {})}
        else:
            self.cache.pop(key, None)

    def cached_count(self, board: str, part: str) -> int | None:
        return (self.cache.get(f"etag:{self.name}/{board}#{part}") or {}).get("count")

    def cached_ids(self, board: str, part: str) -> list[str] | None:
        return (self.cache.get(f"etag:{self.name}/{board}#{part}") or {}).get("ids")
