"""Profiles: named filter sets (profiles.yaml). Every profile posts to the same Discord webhook; a
posting matching several profiles is sent once, naming all of them.

Filters are checked in two stages. Before a posting's detail page is fetched, only what the listing
shows is checked (title, company, location, workplace when known), so details are fetched only for
postings some profile could still want. After the detail, everything is checked, including salary,
years of experience and clearance, with the profile's rule for values the posting does not state.
"""
from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass, field

from .extract import SECURITY_CLEARANCES, Requirements, Salary
from .places import LocationTerm, Place


class ConfigError(Exception):
    pass


FIELDS = {
    "name", "enabled", "categories", "title_include", "title_exclude", "companies", "exclude_companies", "sectors",
    "locations", "exclude_locations", "unknown_location", "workplace", "unknown_workplace", "min_salary",
    "salary_basis", "unknown_salary", "max_years", "clearance", "mention",
    # the simple names (README, Profiles): titles, salary, states/location, workplace, experience
    "titles", "salary", "states", "location", "experience",
}
WORKPLACES = ("remote", "hybrid", "onsite")
WORKPLACE_WORDS = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite", "on site": "onsite",
                   "in-office": "onsite", "in office": "onsite", "office": "onsite", "inoffice": "onsite",
                   "in-person": "onsite", "in person": "onsite"}


@dataclass
class Posting:
    """What a profile looks at. `final` is False before the detail fetch (salary etc. not known yet)."""

    company: str
    sector: str
    subsector: str
    title: str
    categories: set
    places: list[Place]
    workplace: str | None
    salary: Salary | None = None
    reqs: Requirements | None = None
    final: bool = False
    level: str | None = None  # intern/junior/associate/mid/senior/staff/manager (levels.py); None = unknown


def _word_in(part: str, name: str) -> bool:
    """`part` appears in `name` as whole words: "capital" is in "capital one", "ge" is not in "edge"."""
    return re.search(rf"(?<!\w){re.escape(part)}(?!\w)", name) is not None


def _list(v) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def _money(v, where: str) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\$?\s*([\d,.]+)\s*([kK])?", str(v).strip())
    if not m:
        raise ConfigError(f"{where}: min_salary must be a number like 115000 or 115k, got {v!r}")
    return float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)


def _choice(v, options, default, where):
    if v is None:
        return default
    v = str(v).lower()
    if v not in options:
        raise ConfigError(f"{where}: must be one of {', '.join(options)}, got {v!r}")
    return v


def _regexes(values, where) -> list[re.Pattern]:
    out = []
    for v in _list(values):
        try:
            out.append(re.compile(str(v), re.I))
        except re.error as e:
            raise ConfigError(f"{where}: bad regex {v!r}: {e}") from None
    return out


@dataclass
class Profile:
    name: str
    categories: set
    title_include: list = field(default_factory=list)
    title_exclude: list = field(default_factory=list)
    companies: list = field(default_factory=list)
    exclude_companies: list = field(default_factory=list)
    sectors: list = field(default_factory=list)
    locations: list = field(default_factory=list)
    exclude_locations: list = field(default_factory=list)
    unknown_location: str = "include"
    workplace: set = field(default_factory=lambda: set(WORKPLACES))
    unknown_workplace: str = "include"
    min_salary: float | None = None
    salary_basis: str = "mid"
    unknown_salary: str = "include"
    max_years: int | None = None
    experience: set | None = None  # levels wanted (levels.LEVELS); None = every level
    title_words: list = field(default_factory=list)  # `titles` entries that are not category names
    title_words_raw: list = field(default_factory=list)
    clearance: str = "any"
    mention: list | None = None  # None = the default mention list
    mention_env: list = field(default_factory=list)  # $NAME entries, for `validate`

    @classmethod
    def parse(cls, raw: dict, categories: list[str], index: int) -> "Profile":
        if not isinstance(raw, dict):
            raise ConfigError(f"profiles.yaml: profile #{index + 1} must be a mapping of settings")
        name = str(raw.get("name") or f"Profile {index + 1}")
        where = f"profiles.yaml, profile '{name}'"
        for key in raw:
            if key not in FIELDS:
                hint = difflib.get_close_matches(str(key), FIELDS, n=1)
                raise ConfigError(f"{where}: unknown setting '{key}'" + (f" (did you mean '{hint[0]}'?)" if hint else "")
                                  + f". Valid settings: {', '.join(sorted(FIELDS))}")
        # `titles`: category names (Software, IT, ...) and/or words a title must contain ("data engineer").
        by_lower = {c.lower(): c for c in categories}
        title_cats, title_words = [], []
        for t in _list(raw.get("titles")):
            (title_cats.append(by_lower[str(t).strip().lower()]) if str(t).strip().lower() in by_lower
             else title_words.append(str(t).strip()))
        for c in _list(raw.get("categories")):
            if c not in categories:
                raise ConfigError(f"{where}: unknown category '{c}'. Categories in config.yaml: {', '.join(categories)}")
            title_cats.append(c)
        if title_words and not title_cats:
            cats = []  # only the given words count
        else:
            cats = title_cats or list(categories)
        wp = []
        for w in _list(raw.get("workplace")):
            key = WORKPLACE_WORDS.get(str(w).strip().lower())
            if not key:
                raise ConfigError(f"{where}: workplace must be a list of remote, hybrid, in-office; got {w!r}")
            wp.append(key)
        wp = wp or list(WORKPLACES)
        if raw.get("min_salary") not in (None, "") and raw.get("salary") not in (None, ""):
            raise ConfigError(f"{where}: set salary or min_salary, not both")
        salary_raw = raw.get("salary") if raw.get("salary") not in (None, "") else raw.get("min_salary")
        locs = _list(raw.get("locations")) + _list(raw.get("states")) + _list(raw.get("location"))
        max_years = raw.get("max_years")
        if max_years is not None and not isinstance(max_years, int):
            raise ConfigError(f"{where}: max_years must be a whole number, got {max_years!r}")
        from .levels import parse_levels
        experience = parse_levels(_list(raw.get("experience")), f"{where}, experience") if raw.get("experience") else None
        mention = raw.get("mention")
        return cls(
            name=name,
            categories=set(cats),
            title_words=[re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.I) for w in title_words],
            title_words_raw=title_words,
            title_include=_regexes(raw.get("title_include"), f"{where}, title_include"),
            title_exclude=_regexes(raw.get("title_exclude"), f"{where}, title_exclude"),
            companies=[str(c).lower() for c in _list(raw.get("companies"))],
            exclude_companies=[str(c).lower() for c in _list(raw.get("exclude_companies"))],
            sectors=[str(c).lower() for c in _list(raw.get("sectors"))],
            locations=[LocationTerm(t) for t in locs],
            exclude_locations=[LocationTerm(t) for t in _list(raw.get("exclude_locations"))],
            unknown_location=_choice(raw.get("unknown_location"), ("include", "exclude"), "include", f"{where}, unknown_location"),
            workplace=set(wp),
            unknown_workplace=_choice(raw.get("unknown_workplace"), ("include", "exclude"), "include", f"{where}, unknown_workplace"),
            min_salary=_money(salary_raw, where) if salary_raw not in (None, "") else None,
            salary_basis=_choice(raw.get("salary_basis"), ("min", "mid", "max"), "mid", f"{where}, salary_basis"),
            unknown_salary=_choice(raw.get("unknown_salary"), ("include", "exclude"), "include", f"{where}, unknown_salary"),
            max_years=max_years,
            experience=experience,
            clearance=_choice(raw.get("clearance"), ("any", "exclude", "only"), "any", f"{where}, clearance"),
            mention=None if mention is None else resolve_mentions(mention),
            mention_env=[str(m)[1:] for m in _list(mention) if str(m).startswith("$")],
        )

    def describe(self, all_categories: list[str]) -> str:
        """Plain-English summary for `validate`."""
        cats = [c for c in all_categories if c in self.categories]
        words = self.title_words_raw
        parts = [(("all " if len(cats) == len(all_categories) else "") + "/".join(cats) if cats else "")
                 + (" or " if cats and words else "") + (" or ".join(f"'{w}'" for w in words)) + " titles"]
        if self.title_include:
            parts[-1] += " matching " + " or ".join(f"'{r.pattern}'" for r in self.title_include)
        if self.title_exclude:
            parts.append("not " + " or ".join(f"'{r.pattern}'" for r in self.title_exclude))
        if self.companies:
            parts.append("companies: " + ", ".join(self.companies))
        if self.sectors:
            parts.append("sectors: " + ", ".join(self.sectors))
        if self.exclude_companies:
            parts.append("except " + ", ".join(self.exclude_companies))
        if self.locations:
            parts.append("in " + " or ".join(t.raw for t in self.locations)
                         + ("" if self.unknown_location == "include" else " (unknown location excluded)"))
        if self.exclude_locations:
            parts.append("not in " + ", ".join(t.raw for t in self.exclude_locations))
        if self.workplace != set(WORKPLACES):
            parts.append("/".join(w for w in WORKPLACES if w in self.workplace)
                         + ("" if self.unknown_workplace == "include" else " (unknown excluded)"))
        if self.min_salary is not None:
            parts.append(f"pay ≥ ${self.min_salary / 1000:g}k/yr ({self.salary_basis} of range; "
                         f"no salary listed: {'kept' if self.unknown_salary == 'include' else 'skipped'})")
        if self.max_years is not None:
            parts.append(f"≤ {self.max_years} yrs experience required")
        if self.experience is not None:
            from .levels import LEVELS
            parts.append("level: " + "/".join(lv for lv in LEVELS if lv in self.experience) + " (unknown level kept)")
        if self.clearance != "any":
            parts.append({"exclude": "no security clearance required", "only": "security clearance required"}[self.clearance])
        if self.mention is not None:
            unset = [n for n in self.mention_env if not os.environ.get(n)]
            parts.append(f"pings {len(self.mention)} user(s)" + (f" ({', '.join('$' + n for n in unset)} not set here)" if unset else ""))
        return f"{self.name}: " + " · ".join(parts)

    # -- matching: None = match, otherwise the reason it does not ------------------------------------
    def title_ok(self, title: str, categories) -> bool:
        return bool(set(categories) & self.categories) or any(rx.search(title or "") for rx in self.title_words)

    def reject(self, p: Posting) -> str | None:
        if not self.title_ok(p.title, p.categories):
            return "title"
        if self.title_include and not any(rx.search(p.title) for rx in self.title_include):
            return "title"
        if any(rx.search(p.title) for rx in self.title_exclude):
            return "title"
        company = p.company.lower()
        if self.companies and not any(_word_in(c, company) for c in self.companies):
            return "company"
        if any(_word_in(c, company) for c in self.exclude_companies):
            return "company"
        if self.sectors and not any(s in (p.sector.lower(), p.subsector.lower()) for s in self.sectors):
            return "company"
        r = self._location(p)
        if r:
            return r
        if self.workplace != set(WORKPLACES):
            if p.workplace is None:
                if p.final and self.unknown_workplace == "exclude":
                    return "workplace"
            elif p.workplace not in self.workplace:
                return "workplace"
        if self.experience is not None and p.level is not None and p.level not in self.experience:
            return "experience"
        if not p.final:
            return None
        if self.min_salary is not None:
            if p.salary and p.salary.currency != "USD":
                return "salary"  # pay in another currency never reaches a USD minimum (no exchange rates guessed)
            annual = p.salary.annual_usd() if p.salary else None
            if annual is None:
                if self.unknown_salary == "exclude":
                    return "salary"
            else:
                lo, hi = annual
                value = {"min": lo, "max": hi, "mid": (lo + hi) / 2}[self.salary_basis]
                if value < self.min_salary:
                    return "salary"
        if self.max_years is not None and p.reqs and p.reqs.min_years is not None and p.reqs.min_years > self.max_years:
            return "experience"

        clr = p.reqs.clearance if p.reqs else None
        needs = clr in SECURITY_CLEARANCES
        if self.clearance == "exclude" and needs:
            return "clearance"
        if self.clearance == "only" and not needs:
            return "clearance"
        return None

    def _location(self, p: Posting) -> str | None:
        if not self.locations and not self.exclude_locations:
            return None
        if not p.places:
            if p.workplace == "remote" and any(t.kind in ("remote", "remote_us") for t in self.locations):
                return None
            return "location" if (p.final and self.unknown_location == "exclude") else None
        job_remote = p.workplace == "remote"
        places = [pl for pl in p.places if not any(t.matches(pl, False) for t in self.exclude_locations)]
        if not places:
            return "location"
        if self.locations and not any(t.matches(pl, job_remote) for pl in places for t in self.locations):
            return "location"
        return None


def resolve_mentions(values) -> list[str]:
    """User ids, or "$ENV_VAR" entries naming an environment variable with comma-separated ids
    (keeps ids out of a public repository)."""
    out = []
    for v in _list(values):
        v = str(v).strip()
        items = os.environ.get(v[1:], "").split(",") if v.startswith("$") else [v]
        for item in items:
            item = item.strip().strip("<@!>")
            if item.isdigit() and item not in out:
                out.append(item)
    return out


def parse_profiles(data, categories: list[str]) -> list[Profile]:
    raw = (data or {}).get("profiles") if isinstance(data, dict) else data
    if not raw:
        return [Profile(name="All jobs", categories=set(categories))]
    profiles = []
    for i, r in enumerate(raw):
        if isinstance(r, dict) and r.get("enabled") is False:
            continue
        profiles.append(Profile.parse(r, categories, i))
    names = [p.name for p in profiles]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise ConfigError(f"profiles.yaml: profile names must be unique: {', '.join(sorted(dupes))}")
    if not profiles:
        raise ConfigError("profiles.yaml: every profile is disabled")
    return profiles
