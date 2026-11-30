"""Helpers shared by fetchers: JSON-LD JobPosting extraction, location strings."""
from __future__ import annotations

import html as htmlmod
import json
import re

from .. import dates
from ..extract import format_salary

PLACEHOLDERS = {"unavailable", "n/a", "na", "null", "none", "-", "tbd"}
_LD_RE = re.compile(r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.S | re.I)


def _is_type(t, name: str) -> bool:
    return t == name or (isinstance(t, list) and name in t)


def find_job_posting(page_html: str) -> dict | None:
    """First schema.org JobPosting in any JSON-LD block (handles arrays and @graph)."""
    for m in _LD_RE.finditer(page_html or ""):
        raw = m.group(1).strip()
        try:
            data = json.loads(raw)
        except ValueError:
            try:
                data = json.loads(htmlmod.unescape(raw))
            except ValueError:
                continue
        stack = [data]
        while stack:
            o = stack.pop(0)
            if isinstance(o, list):
                stack.extend(o)
            elif isinstance(o, dict):
                if _is_type(o.get("@type"), "JobPosting"):
                    return o
                if "@graph" in o:
                    stack.append(o["@graph"])
    return None


def jsonld_salary(ld: dict) -> str | None:
    """schema.org baseSalary MonetaryAmount -> '$120k–$150k/yr'."""
    bs = ld.get("baseSalary") or ld.get("estimatedSalary")
    if isinstance(bs, list):
        bs = bs[0] if bs else None
    if not isinstance(bs, dict):
        return None
    cur = bs.get("currency") or "USD"
    val = bs.get("value")
    if isinstance(val, dict):
        lo, hi = val.get("minValue"), val.get("maxValue")
        if lo is None and hi is None:
            lo = hi = val.get("value")
        unit = val.get("unitText") or bs.get("unitText")
    else:
        lo = hi = val
        unit = bs.get("unitText")
    try:
        lo = float(lo) if lo not in (None, "") else None
        hi = float(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return format_salary(lo, hi, cur, unit)


def jsonld_location(ld: dict) -> str:
    locs = ld.get("jobLocation")
    if isinstance(locs, dict):
        locs = [locs]
    out = []
    for loc in locs or []:
        addr = (loc or {}).get("address") or {}
        if isinstance(addr, str):
            out.append(addr)
            continue
        parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
        parts = [p if isinstance(p, str) else (p or {}).get("name") for p in parts]
        s = ", ".join(p for p in parts if p and p.strip().lower() not in PLACEHOLDERS)
        if s and s not in out:
            out.append(s)
    if not out and str(ld.get("jobLocationType", "")).upper() == "TELECOMMUTE":
        return "Remote"
    return "; ".join(out)


def apply_jsonld(job, ld: dict | None):
    """Fill a Job from a JobPosting JSON-LD node (description, datePosted, baseSalary, location)."""
    if not ld:
        return job
    if ld.get("description"):
        job.description_html = htmlmod.unescape(ld["description"]) if "&lt;" in ld["description"] else ld["description"]
    if ld.get("datePosted") and not job.posted_at:
        job.posted_at = dates.normalize(ld["datePosted"])
    if not job.salary:
        job.salary = jsonld_salary(ld)
    if not job.location:
        job.location = jsonld_location(ld)
    if ld.get("title") and not job.title:
        job.title = ld["title"]
    return job


def join_locs(*locs) -> str:
    out = []
    for loc in locs:
        if isinstance(loc, (list, tuple)):
            for x in loc:
                if x and x not in out:
                    out.append(x)
        elif loc and loc not in out:
            out.append(loc)
    return "; ".join(out)
