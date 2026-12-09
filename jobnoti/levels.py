"""Experience level of a posting: intern, junior, associate, mid, senior, staff or manager.

From the title first ("Senior Software Engineer", "Software Engineer II", "Associate Developer",
"Summer 2027 Intern"); a title without a level word is placed by the years of experience the
description asks for (2+ years -> associate, 5+ -> senior, ...). None when neither says: profiles
then let the posting through (an unknown never filters anything out).
"""
from __future__ import annotations

import re

LEVELS = ["intern", "junior", "associate", "mid", "senior", "staff", "manager"]
# Profile shortcuts: "above" (or "mid+") = mid and everything over it, "senior+" etc.
ALIASES = {
    "internship": "intern", "co-op": "intern", "coop": "intern",
    "entry": "junior", "entry-level": "junior", "entry level": "junior", "new grad": "junior", "jr": "junior",
    "graduate": "junior", "early career": "junior",
    "mid-level": "mid", "mid level": "mid", "intermediate": "mid",
    "sr": "senior", "lead": "senior",
    "principal": "staff", "staff+": "staff",
    "director": "manager", "management": "manager", "leadership": "manager",
}

_ROLE = r"(?:engineer|developer|programmer|analyst|administrator|admin|specialist|technician|scientist|architect|consultant|associate|designer|tester|sdet)"
TITLE_RULES: list[tuple[str, re.Pattern]] = [
    ("intern", re.compile(r"\b(intern|interns|internship|co-?op|apprentice(ship)?|summer (analyst|associate|engineer))\b", re.I)),
    ("manager", re.compile(r"\b(manager|director|head of|vice president|vp|chief|cto|ciso|cio|managing director|"
                           r"associate director|associate partner|managing partner)\b", re.I)),
    ("staff", re.compile(r"\b(staff|principal|distinguished|fellow|senior principal)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|lead|expert|specialist (iii|iv|3|4))\b|" + _ROLE + r"\s*(iii|iv|v|3|4|5)\b"
                          r"|\blevel (3|4|5|iii|iv)\b", re.I)),
    ("mid", re.compile(r"\b(mid[- ]?level|intermediate)\b|" + _ROLE + r"\s*(ii|2)\b|\blevel (2|ii)\b", re.I)),
    ("associate", re.compile(r"\bassociate\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr\.?|entry[- ]level|new grad(uate)?|graduate|early[- ]career|university grad|"
                          r"campus|recent grad(uate)?|trainee|rotational)\b|" + _ROLE + r"\s*(i|1)\b(?![\w-])"
                          r"|\blevel (1|i)\b(?![\w-])", re.I)),
]


def from_title(title: str) -> str | None:
    t = re.sub(r"\s+", " ", title or "")
    t = re.sub(r"\bmember of (the )?technical staff\b|\bstaff (accountant|nurse|auditor)\b", " ", t, flags=re.I)
    for level, rx in TITLE_RULES:
        if rx.search(t):
            return level
    return None


def from_years(min_years: int | None) -> str | None:
    if min_years is None:
        return None
    if min_years <= 1:
        return "junior"
    if min_years <= 2:
        return "associate"
    if min_years <= 4:
        return "mid"
    if min_years <= 7:
        return "senior"
    return "staff"


def level_of(title: str, min_years: int | None = None) -> str | None:
    return from_title(title) or from_years(min_years)


def parse_levels(values, where: str) -> set[str]:
    """Profile `experience` entries -> a set of levels. 'above' / 'mid+' = mid and over; 'senior+' etc."""
    from .profiles import ConfigError
    out: set[str] = set()
    for raw in values:
        v = str(raw).strip().lower()
        plus = v.endswith("+") or v in ("above", "anything above", "and above")
        base = v.rstrip("+").strip()
        if v in ("above", "anything above", "and above"):
            base = "mid"
        base = ALIASES.get(base, base)
        if base not in LEVELS:
            raise ConfigError(f"{where}: experience must be among {', '.join(LEVELS)} (or 'above', 'senior+'), got {raw!r}")
        out |= set(LEVELS[LEVELS.index(base):]) if plus else {base}
    return out
