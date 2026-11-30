"""Salary and requirements extracted from a job description by regex (no AI)."""
from __future__ import annotations

import re

from .textutil import content_blocks, html_blocks, qualification_text

# --- salary formatting -------------------------------------------------------------------------

CURRENCY_SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$", "INR": "₹", "JPY": "¥", "NZD": "NZ$", "SGD": "S$"}
SYMBOL_CURRENCY = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}
UNIT_SUFFIX = {"hour": "/hr", "day": "/day", "week": "/wk", "month": "/mo", "year": "/yr"}


def normalize_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    u = unit.lower()
    for key, words in (
        ("hour", ("hour", "hr", "hourly", "wage")),
        ("day", ("day", "daily")),
        ("week", ("week", "wk")),
        ("month", ("month", "mo")),
        ("year", ("year", "yr", "annual", "annum", "salary")),
    ):
        if any(w in u for w in words):
            return key
    return None


def _amount(v: float, unit: str) -> str:
    if unit == "year" or v >= 10_000:
        k = v / 1000
        return f"{k:.0f}k" if abs(k - round(k)) < 0.05 else f"{k:.1f}k"
    if abs(v - round(v)) < 0.005:
        return f"{v:,.0f}"
    return f"{v:,.2f}"


def format_salary(lo: float | None, hi: float | None, currency: str | None = "USD", unit: str | None = None) -> str | None:
    """(120000, 150000, 'USD', 'year') -> '$120k–$150k/yr'."""
    vals = [float(v) for v in (lo, hi) if v not in (None, "", 0, "0")]
    if not vals:
        return None
    lo_v, hi_v = min(vals), max(vals)
    unit = normalize_unit(unit) or ("hour" if hi_v < 500 else "year")
    cur = (currency or "USD").upper()
    sym = CURRENCY_SYMBOL.get(cur)
    fmt = (lambda a: f"{sym}{a}") if sym else (lambda a: f"{cur} {a}")
    text = fmt(_amount(lo_v, unit)) if lo_v == hi_v else f"{fmt(_amount(lo_v, unit))}–{fmt(_amount(hi_v, unit))}"
    return text + UNIT_SUFFIX.get(unit, "")


# --- salary from text --------------------------------------------------------------------------

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_CUR_PRE = r"(?P<@cur>US\$|CA\$|C\$|A\$|\$|€|£|USD\s?|CAD\s?|EUR\s?|GBP\s?)"
_AMT = _CUR_PRE + r"?\s?(?P<@num>" + _NUM + r")\s?(?P<@k>[kK](?![a-z]))?"
_SEP = r"\s?(?:-|–|—|to|and)\s?"
_UNIT = (
    r"(?:\s?(?:USD|CAD|EUR|GBP))?\s?(?P<unit>/\s?(?:hr|hour|yr|year|annum|month|mo)\b|per\s(?:hour|year|annum|month)\b"
    r"|an\shour\b|a\syear\b|hourly\b|annually\b|annual\b)?"
)
_RANGE_RE = re.compile(_AMT.replace("@", "a") + _SEP + _AMT.replace("@", "b") + _UNIT, re.I)
_SINGLE_RE = re.compile(_CUR_PRE.replace("@", "a") + r"\s?(?P<anum>" + _NUM + r")\s?(?P<ak>[kK](?![a-z]))?" + _UNIT, re.I)
PAY_CONTEXT = re.compile(r"salary|pay|compensation|wage|rate|range|base|earn|ote|annual|hourly|per hour|USD", re.I)
NOT_PAY = re.compile(r"million|billion|\bm\b|\bbn\b|revenue|funding|raised|valuation|assets|budget|AUM|sales of|bonus pool", re.I)


def _to_float(num: str, k: str | None) -> float:
    v = float(num.replace(",", ""))
    return v * 1000 if k else v


def _cur_code(raw: str | None, default: str = "USD") -> str:
    if not raw:
        return default
    r = raw.strip().upper()
    if r in ("$", "US$", "USD"):
        return "USD"
    if r in ("CA$", "C$", "CAD"):
        return "CAD"
    if r == "A$":
        return "AUD"
    return SYMBOL_CURRENCY.get(r, r if r.isalpha() else default)


def _plausible(lo: float, hi: float, unit: str | None) -> bool:
    if hi < lo or hi > lo * 4:
        return False
    if unit == "hour" or (unit is None and hi < 500):
        return 7 <= lo <= 500 and hi <= 500
    if unit == "month":
        return 1_000 <= lo <= 50_000
    return 15_000 <= lo <= 2_000_000


def salary_from_text(text: str) -> str | None:
    """Find a pay range in free text ('$120,000 - $150,000', '$55/hr', 'USD 140K–180K')."""
    if not text:
        return None
    candidates: list[tuple[int, str]] = []
    for line in text.splitlines():
        for m in _RANGE_RE.finditer(line):
            if not (m.group("acur") or m.group("bcur")):
                continue
            ctx = line[max(0, m.start() - 80) : m.end() + 40]
            if NOT_PAY.search(line[m.end() : m.end() + 12]):
                continue
            lo, hi = _to_float(m.group("anum"), m.group("ak") or m.group("bk")), _to_float(m.group("bnum"), m.group("bk"))
            unit = normalize_unit(m.group("unit"))
            if not _plausible(lo, hi, unit):
                continue
            cur = _cur_code(m.group("acur") or m.group("bcur"))
            score = 2 if PAY_CONTEXT.search(ctx) else 1
            candidates.append((score, format_salary(lo, hi, cur, unit)))
        if not candidates:
            for m in _SINGLE_RE.finditer(line):
                unit = normalize_unit(m.group("unit"))
                if not unit:
                    continue  # a lone "$50" is not pay unless it says per hour/year
                v = _to_float(m.group("anum"), m.group("ak"))
                if NOT_PAY.search(line[m.end() : m.end() + 12]) or not _plausible(v, v, unit):
                    continue
                candidates.append((1, format_salary(v, v, _cur_code(m.group("acur")), unit)))
    if not candidates:
        return None
    candidates.sort(key=lambda c: -c[0])
    return candidates[0][1]


# --- requirements ------------------------------------------------------------------------------

WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15}
_N = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)"
YEARS_RE = re.compile(
    rf"(?:(?P<min>at least|minimum(?: of)?|min\.?|over|more than)\s+)?\(?{_N.replace('(', '(?P<a>', 1)}\)?\s*(?P<plus>\+|plus)?"
    rf"(?:\s*(?:-|–|—|to)\s*{_N.replace('(', '(?P<b>', 1)}\s*\+?)?\s*(?:\(\d+\)\s*)?(?P<more>or more\s+)?(?:full[- ]time\s+)?years?",
    re.I,
)
EXPERIENCE_NEAR = re.compile(r"experience|exp\b|working|professional|industry|background|track record", re.I)


def _num(s: str | None) -> int | None:
    if not s:
        return None
    s = s.lower()
    return int(s) if s.isdigit() else WORD_NUM.get(s)


def years_of_experience(text: str) -> str | None:
    for m in YEARS_RE.finditer(text):
        after = text[m.end() : m.end() + 70]
        before = text[max(0, m.start() - 40) : m.start()]
        if not (EXPERIENCE_NEAR.search(after) or re.search(r"experience", before, re.I)):
            continue
        if re.match(r"\s*(old|of age|ago|warranty|in business)", after, re.I):
            continue
        a, b = _num(m.group("a")), _num(m.group("b"))
        if a is None or a > 30 or a == 0:
            continue
        if b and b > a and b <= 40:
            return f"{a}–{b} yrs"
        return f"{a}+ yrs"
    return None


DEGREE_LEVELS = [
    ("PhD", re.compile(r"\b(ph\.?\s?d|doctorate|doctoral)\b", re.I)),
    ("MS", re.compile(r"\b(master['’]?s|masters|m\.s\.|m\.sc|msc|ms degree|ms in|mba|m\.eng|meng)\b", re.I)),
    ("BS", re.compile(r"\b(bachelor['’]?s|bachelors|b\.s\.|b\.a\.|bsc|b\.sc|bs degree|bs/ba|ba/bs|bs in|ba in|b\.eng|beng|undergraduate degree|4[- ]year degree|four[- ]year degree)\b", re.I)),
    ("Associate", re.compile(r"\bassociate['’]?s degree\b", re.I)),
]
FIELDS = [
    ("CS", r"computer science|\bcs\b|comp\.? sci"),
    ("CE", r"computer engineering"),
    ("EE", r"electrical engineering"),
    ("IT", r"information technology"),
    ("IS", r"information systems|\bmis\b"),
    ("Cybersecurity", r"cyber ?security|information security|\binfosec\b"),
    ("Math", r"mathematics|\bmath\b|statistics"),
    ("Data Science", r"data science"),
    ("Engineering", r"engineering"),
    ("STEM", r"\bstem\b"),
]


def degree(text: str) -> str | None:
    levels = []
    first_pos = None
    for name, rx in DEGREE_LEVELS:
        m = rx.search(text)
        if m:
            levels.append((m.start(), name))
    if not levels:
        return None
    levels.sort()
    first_pos = levels[0][0]
    names = [n for _, n in levels]
    order = ["Associate", "BS", "MS", "PhD"]
    names = sorted(set(names), key=order.index)
    if "BS" in names and "Associate" in names:
        names.remove("Associate")
    label = names[0] if len(names) == 1 else "/".join(names[:2])
    window = text[first_pos : first_pos + 160]
    for short, rx in FIELDS:
        if re.search(rx, window, re.I):
            return f"{label} in {short}"
    return label


CLEARANCES = [
    ("TS/SCI w/ Poly", re.compile(r"\bTS\s?/\s?SCI\b[^.\n]{0,60}\b(poly|polygraph)\b|\b(full[- ]scope|ci|counterintelligence)[- ]poly", re.I)),
    ("TS/SCI", re.compile(r"\bTS\s?[/-]\s?SCI\b|top secret\s?/\s?sci|top secret[^.\n]{0,20}\bSCI\b", re.I)),
    ("Top Secret", re.compile(r"\btop[- ]secret\b", re.I)),
    ("Secret", re.compile(r"\b(active|current|interim|dod|existing)\s+secret\b|\bsecret\b[^.\n]{0,25}\bclearance|clearance[^.\n]{0,30}\bsecret\b", re.I)),
    ("Public Trust", re.compile(r"\bpublic trust\b", re.I)),
    ("Polygraph", re.compile(r"\bpolygraph\b", re.I)),
]


def clearance(text: str) -> str | None:
    for name, rx in CLEARANCES:
        if rx.search(text):
            if name == "Secret":
                return "Secret clearance"
            if name == "Polygraph":
                return "Polygraph"
            return name
    return None


class SkillMatcher:
    """Skills from config.yaml: plain strings match case-insensitively on word boundaries; a
    {name, pattern} entry uses its own regex (e.g. case-sensitive 'Go')."""

    def __init__(self, skills: list):
        self.items: list[tuple[str, re.Pattern]] = []
        for s in skills or []:
            if isinstance(s, dict):
                name = s["name"]
                flags = 0 if s.get("case_sensitive") else re.I
                rx = re.compile(s.get("pattern") or rf"(?<![\w+#.]){re.escape(name)}(?![\w+#])", flags)
            else:
                name = str(s)
                rx = re.compile(rf"(?<![\w+#.]){re.escape(name)}(?![\w+#])", re.I)
            self.items.append((name, rx))

    def find(self, text: str, limit: int = 4) -> list[str]:
        hits = []
        for name, rx in self.items:
            ms = list(rx.finditer(text))
            if ms:
                hits.append((-len(ms), ms[0].start(), name))
        hits.sort()
        return [h[2] for h in hits[:limit]]


def requirements_line(description_html: str | None, skills: SkillMatcher, max_len: int = 150, max_skills: int = 4) -> str:
    blocks = content_blocks(html_blocks(description_html))
    full = "\n".join(b.text for b in blocks)
    quals = qualification_text(blocks)
    primary = quals or full
    yoe = years_of_experience(primary) or (years_of_experience(full) if quals else None)
    deg = degree(primary) or (degree(full) if quals else None)
    skill_list = skills.find(full, max_skills)
    clr = clearance(full)

    def build(n_skills: int) -> str:
        parts = [p for p in (yoe, ", ".join(skill_list[:n_skills]) if n_skills else None, deg, clr) if p]
        return " · ".join(parts)

    for n in range(len(skill_list), -1, -1):
        line = build(n)
        if len(line) <= max_len:
            return line
    return line[: max_len - 1].rstrip() + "…"


def salary_for(job, description_text: str) -> str | None:
    return job.salary or salary_from_text(description_text)
