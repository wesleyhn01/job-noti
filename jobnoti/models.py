from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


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
    # Structured pay, already formatted ("$120k–$150k/yr"), when the platform provides one.
    salary: str | None = None
    # Listing came without a full description / exact date / pay: fetch the posting once if it matches.
    needs_detail: bool = False
    # Platform-specific values the detail fetch needs (paths, ids). Never stored in state.
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Listing:
    jobs: list[Job]
    # False when the fetcher stopped early on purpose (e.g. Workday past the age cutoff) or when the
    # platform caps the listing: absent ids then say nothing about the job being closed.
    complete: bool = True
    note: str = ""


class Fetcher:
    """Base class. Subclasses implement list_jobs, and detail when listings lack descriptions."""

    name = ""

    def __init__(self, http, cfg: dict | None = None):
        self.http = http
        self.cfg = cfg or {}
        # Discovery results that rarely change (Workday sites, Eightfold domains). The runner points
        # this at the saved state so they survive between runs; `check` starts empty.
        self.cache: dict = {}

    def list_jobs(self, board: str, cutoff_days: int | None = None) -> Listing:  # pragma: no cover
        raise NotImplementedError

    def detail(self, board: str, job: Job) -> Job:
        """Fill description/posted_at/salary for one job. Default: nothing to add."""
        return job
