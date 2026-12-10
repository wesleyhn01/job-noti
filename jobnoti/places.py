"""Locations and workplace type (remote / hybrid / onsite), for profile filters.

A posting's location text is split into places ("McLean, VA; US Remote" -> two places). Each place is
read for US state, whether it is in the US, and whether it says remote/hybrid. Formats seen in the
data: "McLean, VA", "Tulsa, OK, US, 74101", "US-VA-Reston", "Virginia, United States", "Remote (U.S.)",
"Toronto, ON, CA", "Chennai, TN, IN", "2 Locations" (Workday listing: unknown until the detail).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .gazetteer import AMBIGUOUS_ABROAD, US_CITIES, US_COUNTIES, WORLD_CITIES

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico",
}
NAME_TO_CODE = {v.lower(): k for k, v in STATES.items()}
# Longest names first so "West Virginia" wins over "Virginia".
_NAME_RE = re.compile(r"\b(" + "|".join(sorted((re.escape(n) for n in NAME_TO_CODE), key=len, reverse=True)) + r")\b", re.I)
US_WORDS = re.compile(r"(?<!\w)(united states( of america)?|u\.s\.a?\.?|usa|us)(?!\w)", re.I)
# Major US metros written without a state ("San Francisco Bay Area", "NYC").
METROS = {
    "san francisco": "CA", "bay area": "CA", "silicon valley": "CA", "los angeles": "CA", "san diego": "CA",
    "san jose": "CA", "palo alto": "CA", "mountain view": "CA", "sunnyvale": "CA", "menlo park": "CA",
    "nyc": "NY", "new york city": "NY", "manhattan": "NY", "brooklyn": "NY", "seattle": "WA", "bellevue": "WA",
    "redmond": "WA", "austin": "TX", "dallas": "TX", "houston": "TX", "boston": "MA", "cambridge, ma": "MA",
    "chicago": "IL", "denver": "CO", "boulder": "CO", "atlanta": "GA", "miami": "FL", "philadelphia": "PA",
    "pittsburgh": "PA", "phoenix": "AZ", "salt lake city": "UT", "portland, or": "OR", "minneapolis": "MN",
    "detroit": "MI", "raleigh": "NC", "durham": "NC", "charlotte": "NC", "nashville": "TN", "baltimore": "MD",
    "bethesda": "MD", "columbia, md": "MD", "reston": "VA", "herndon": "VA", "mclean": "VA", "tysons": "VA",
    "chantilly": "VA", "arlington, va": "VA", "alexandria, va": "VA", "northern virginia": "VA",
    "washington dc": "DC", "washington d.c.": "DC", "dc metro": "DC", "dmv": "DC",
}
_METRO_RE = re.compile(r"(?<!\w)(" + "|".join(sorted((re.escape(m) for m in METROS), key=len, reverse=True)) + r")(?!\w)", re.I)
NON_US = {
    "canada", "india", "united kingdom", "uk", "england", "scotland", "ireland", "germany", "france", "spain",
    "italy", "netherlands", "poland", "portugal", "israel", "australia", "new zealand", "singapore", "japan",
    "china", "brazil", "mexico", "argentina", "colombia", "costa rica", "philippines", "south africa", "sweden",
    "denmark", "norway", "finland", "switzerland", "austria", "belgium", "czech republic", "czechia", "romania",
    "hungary", "greece", "turkey", "united arab emirates", "uae", "saudi arabia", "korea", "south korea",
    "taiwan", "hong kong", "malaysia", "thailand", "vietnam", "indonesia", "chile", "peru", "egypt", "nigeria",
    "kenya", "ukraine", "serbia", "bulgaria", "estonia", "lithuania", "latvia", "luxembourg", "emea", "apac",
    "latam", "europe", "asia",
    # The country Georgia, told from the US state by its cities (a bare "Georgia" stays the state).
    "tbilisi", "batumi", "kutaisi", "rustavi", "sakartvelo",
}
# Two-letter country codes that appear as the last part of "City, Region, CC".
NON_US_CODES = {"CA", "IN", "GB", "UK", "DE", "FR", "IE", "NL", "ES", "IT", "PL", "PT", "IL", "AU", "NZ", "SG", "JP",
                "CN", "BR", "MX", "AR", "CO", "CR", "PH", "ZA", "SE", "DK", "NO", "FI", "CH", "AT", "BE", "CZ", "RO",
                "HU", "GR", "TR", "AE", "SA", "KR", "TW", "HK", "MY", "TH", "VN", "ID", "CL", "PE", "EG", "UA"}
CA_PROVINCES = {"ON", "BC", "QC", "AB", "MB", "NS", "NB", "NL", "PE", "SK", "YT", "NT", "NU"}
REMOTE_RE = re.compile(r"\b(remote|work from home|wfh|anywhere|telecommut\w*|virtual)\b", re.I)
HYBRID_RE = re.compile(r"\bhybrid\b", re.I)
UNKNOWN_RE = re.compile(r"^\s*(\d+\s+locations?|multiple locations?|various( locations?)?|not specified|n/?a|tbd|)\s*$", re.I)
SPLIT_RE = re.compile(r"\s*(?:;|\||\n|\bor\b(?=\s+[A-Z]))\s*")


@dataclass
class Place:
    text: str
    states: set = field(default_factory=set)
    us: bool | None = None  # True / False / unknown
    remote: bool = False
    hybrid: bool = False
    _ambiguous: bool = False  # a city name shared with a well-known city abroad


def parse_place(text: str) -> Place:
    t = text.strip()
    p = Place(t, remote=bool(REMOTE_RE.search(t)), hybrid=bool(HYBRID_RE.search(t)))
    low = t.lower()
    parts = [x.strip() for x in re.split(r",", t) if x.strip() and not re.fullmatch(r"[\d -]{3,}", x.strip())]
    last = parts[-1] if parts else ""
    # The US format "City, ST" (optionally "..., US"/"USA") wins over a country name inside the city
    # ("Mexico, MO", "Peru, IN"). A state code that is also a country code (IN India, CO Colombia, ...)
    # after a short region code is that country instead ("Chennai, TN, IN"), not after a county
    # ("Indianapolis, Marion, IN").
    core = parts[:-1] if len(parts) >= 3 and US_WORDS.fullmatch(last) else parts
    st = core[-1] if core else ""
    us_style = (len(core) >= 2 and st in STATES and st == st.upper()
                and (st not in NON_US_CODES or len(core) == 2 or not re.fullmatch(r"[A-Z]{2,3}", core[-2])))
    # Country from the last part ("..., CA" after a province, "..., IN" after "TN", "Germany")
    no_state_names = _NAME_RE.sub(" ", low)  # "New Mexico" is not Mexico
    if us_style:
        pass
    elif any(re.search(rf"\b{re.escape(c)}\b", no_state_names) for c in NON_US):
        p.us = False
    elif len(parts) >= 3 and last.upper() in NON_US_CODES:
        p.us = False
    elif len(parts) >= 2 and last.upper() == "CA" and parts[-2].upper() in CA_PROVINCES:
        p.us = False
    if p.us is not False:
        # "US-VA-Reston", "USA - Virginia - McLean"
        m = re.match(r"^\s*USA?\s*-\s*([A-Z]{2})\b", t)
        if m and m.group(1) in STATES:
            p.states.add(m.group(1))
        for part in parts:
            for tok in re.split(r"[\s/()-]+", part):
                if tok in STATES and tok == tok.upper() and len(parts) >= 2 and part != parts[0]:
                    p.states.add(tok)  # "McLean, VA": the code is not the first part
        scrubbed = re.sub(r"kansas city", lambda m: "", t, flags=re.I)  # MO or KS: only an explicit state says which
        for m in _NAME_RE.finditer(scrubbed):
            name = m.group(1).lower()
            if name == "washington" and re.search(r"washington,?\s*(d\.?c\.?|district)", t, re.I):
                p.states.add("DC")
            elif name == "washington" and _clean(t) == "washington":
                p.states.update({"DC", "WA"})  # bare "Washington": the city or the state
            else:
                p.states.add(NAME_TO_CODE[name])
        if not p.states and not (len(parts) >= 2 and p.us is False):
            for m in _METRO_RE.finditer(t):
                p.states.add(METROS[m.group(1).lower()])
        if re.search(r"\bwashington,?\s*d\.?c\.?(?!\w)", t, re.I):
            p.states.add("DC")
            p.states.discard("WA")
        # "Richmond VA", "VA-Springfield", "Springfield-VA": a code not set off by a comma
        if not p.states:
            m = (re.match(r"^\s*([A-Z]{2})\s*[-–]\s*[A-Za-z]", t) or re.search(r"[A-Za-z.]\s*[-–]\s*([A-Z]{2})\s*$", t)
                 or re.search(r"[a-z.]\s+([A-Z]{2})\s*(?:\d{5})?\s*$", parts[0] if len(parts) == 1 else ""))
            if m and _abroad_name(t[:m.start(1)] + t[m.end(1):]):
                p.us = False  # "Bengaluru IN"
            elif m and m.group(1) in STATES:
                p.states.add(m.group(1))
        if not p.states:
            _gazetteer(p, parts)
        if p.us is None and ((p.states and not p._ambiguous) or US_WORDS.search(t)):
            p.us = True
    return p


_NOISE_RE = re.compile(r"\([^)]*\)|\b(remote|hybrid|on[- ]?site|in[- ]office|office|hq|headquarters|campus|metro(politan)?"
                       r"|area|greater|region|downtown|virtual|work from home|wfh|flexible|location|based)\b|[-–/|:]", re.I)


def _clean(name: str) -> str:
    return re.sub(r"\s+", " ", _NOISE_RE.sub(" ", name)).strip(" .").lower()


def _abroad_name(text: str) -> bool:
    n = _clean(text)
    return n in WORLD_CITIES and n not in US_CITIES


def _gazetteer(p: Place, parts: list[str]) -> None:
    """A place with no state: look its city or county up ("Arlington", "Fairfax County", "Bengaluru")."""
    names = [_clean(parts[0])] if parts else []
    if len(parts) >= 2:
        names.append(_clean(", ".join(parts[:2])))  # "Cambridge, UK"
    for n in names:
        if not n:
            continue
        county = re.fullmatch(r"(.+?) county", n)
        if county and county.group(1) in US_COUNTIES:
            p.states.update(US_COUNTIES[county.group(1)])
            p.us = p.us if p.us is not None else True
            return
        if n in US_CITIES and n not in WORLD_CITIES:
            p.states.update(US_CITIES[n])
            if n in AMBIGUOUS_ABROAD and p.us is None and not US_WORDS.search(p.text):
                p.us = None  # "Vienna": VA for a VA profile, but not proof of a US job
                p._ambiguous = True
            return
        if n in WORLD_CITIES:
            if p.us is None:
                p.us = False
            return


def split_places(location: str | None) -> list[Place]:
    if not location or UNKNOWN_RE.match(location):
        return []
    return [parse_place(x) for x in SPLIT_RE.split(location) if x and x.strip() and not UNKNOWN_RE.match(x)]


# --- matching terms from profiles ----------------------------------------------------------------

class LocationTerm:
    """One entry of a profile's `locations` / `exclude_locations`:
    a state ("VA" or "Virginia"), "US", "Remote", "Remote US", "/regex/", or any other text
    (a city, a country) matched as whole words."""

    def __init__(self, raw: str):
        self.raw = str(raw).strip()
        low = self.raw.lower()
        self.kind, self.value = "text", None
        if self.raw.upper() in STATES and len(self.raw) == 2:
            self.kind, self.value = "state", self.raw.upper()
        elif low in NAME_TO_CODE:
            self.kind, self.value = "state", NAME_TO_CODE[low]
        elif low in ("us", "usa", "united states", "u.s."):
            self.kind = "us"
        elif low in ("remote", "remote anywhere"):
            self.kind = "remote"
        elif low in ("remote us", "remote usa", "remote (us)", "us remote"):
            self.kind = "remote_us"
        elif len(self.raw) > 2 and self.raw.startswith("/") and self.raw.endswith("/"):
            self.kind, self.value = "regex", re.compile(self.raw[1:-1], re.I)
        else:
            self.value = re.compile(rf"(?<!\w){re.escape(self.raw)}(?!\w)", re.I)

    def matches(self, place: Place, job_remote: bool) -> bool:
        if self.kind == "state":
            return self.value in place.states
        if self.kind == "us":
            return place.us is True
        if self.kind == "remote":
            return place.remote or job_remote
        if self.kind == "remote_us":
            return (place.remote or job_remote) and place.us is not False
        return bool(self.value.search(place.text))


# --- workplace type -------------------------------------------------------------------------------

WORKPLACE_ALIASES = {
    "remote": "remote", "fully remote": "remote", "remote_local": "remote", "telecommute": "remote", "virtual": "remote",
    "hybrid": "hybrid", "flexible": "hybrid",
    "onsite": "onsite", "on-site": "onsite", "on site": "onsite", "in office": "onsite", "in-office": "onsite",
    "office": "onsite", "in person": "onsite", "in-person": "onsite",
}
TITLE_REMOTE = re.compile(r"[(\[\-–,/|]\s*remote\b|\bremote\s*[)\]\-–,/|]|\bremote$|^remote\b(?!\s+sensing)", re.I)
TITLE_HYBRID = re.compile(r"[(\[\-–,/|]\s*hybrid\b|\bhybrid\s*[)\]\-–,/|]|\bhybrid$", re.I)
DESC_REMOTE = re.compile(r"\b(this|the) (role|position|job|opportunity) is (a )?(fully |100% )?remote\b|\bfully remote (role|position)\b|\b100% remote\b", re.I)
DESC_HYBRID = re.compile(r"\b(this|the) (role|position|job) is (a )?hybrid\b|\bhybrid (work )?(schedule|model|role|position|arrangement)\b"
                         r"|\b\d\s*(days?|x) (per|a|each) week (in|at|on)[- ](the )?(office|site)\b", re.I)
DESC_ONSITE = re.compile(r"\b(this|the) (role|position|job) is (a |an )?(fully |100% )?(on[- ]?site|in[- ](office|person))\b"
                         r"|\b(must|required to) (work|be|report) (on[- ]?site|in[- ](the )?office)\b|\b5 days (per|a) week (in|on|at)[- ](the )?(office|site)\b", re.I)


def normalize_workplace(value) -> str | None:
    if value is None or value == "":
        return None
    v = str(value).strip().lower().replace("_", " ")
    if v in WORKPLACE_ALIASES:
        return WORKPLACE_ALIASES[v]
    for key in ("remote", "hybrid"):
        if key in v:
            return key
    if "site" in v or "office" in v:
        return "onsite"
    return None


def detect_workplace(title: str, location: str | None, description_text: str = "") -> str | None:
    """Workplace from the text when the platform gave none: location and title first, then the
    description's explicit phrases ("this role is hybrid", "3 days a week in the office")."""
    places = split_places(location)
    if any(p.hybrid for p in places) or TITLE_HYBRID.search(title or ""):
        return "hybrid"
    if any(p.remote for p in places) or TITLE_REMOTE.search(title or ""):
        return "remote"
    if description_text:
        for wp, rx in (("hybrid", DESC_HYBRID), ("remote", DESC_REMOTE), ("onsite", DESC_ONSITE)):
            if rx.search(description_text):
                return wp
    return None
