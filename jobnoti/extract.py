"""Salary and requirements extracted from a job description by regex (no AI).

Both are kept as structured values (so profiles can filter on them) and rendered for the alert:
Salary(120000, 150000, "USD", "year").text() -> "$120k–$150k/yr"
Requirements(...).line() -> "3+ yrs · Python, AWS · BS in CS · Secret clearance"
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .textutil import content_blocks, drop_preferred, html_blocks, qualification_text

# --- salary ------------------------------------------------------------------------------------

CURRENCY_SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$", "INR": "₹", "JPY": "¥", "NZD": "NZ$", "SGD": "S$"}
SYMBOL_CURRENCY = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}
UNIT_SUFFIX = {"hour": "/hr", "day": "/day", "week": "/wk", "month": "/mo", "year": "/yr"}
PER_YEAR = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1}


def normalize_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    u = str(unit).lower()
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


@dataclass(frozen=True)
class Salary:
    lo: float
    hi: float
    currency: str = "USD"
    unit: str = "year"

    def text(self) -> str:
        sym = CURRENCY_SYMBOL.get(self.currency)
        fmt = (lambda a: f"{sym}{a}") if sym else (lambda a: f"{self.currency} {a}")  # noqa: E731
        lo, hi = fmt(_amount(self.lo, self.unit)), fmt(_amount(self.hi, self.unit))
        return (lo if self.lo == self.hi else f"{lo}–{hi}") + UNIT_SUFFIX.get(self.unit, "")

    def annual_usd(self) -> tuple[float, float] | None:
        """(low, high) per year in USD; None for other currencies (no exchange rates are guessed)."""
        if self.currency != "USD":
            return None
        k = PER_YEAR.get(self.unit, 1)
        return self.lo * k, self.hi * k


def make_salary(lo, hi, currency: str | None = "USD", unit: str | None = None) -> Salary | None:
    """Build a Salary from raw numbers; zero/empty bounds are ignored, the unit is inferred when absent."""
    vals = []
    for v in (lo, hi):
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f > 0:
            vals.append(f)
    if not vals:
        return None
    lo_v, hi_v = min(vals), max(vals)
    unit = normalize_unit(unit) or ("hour" if hi_v < 500 else "year")
    return Salary(lo_v, hi_v, (currency or "USD").upper(), unit)


_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_CUR_PRE = r"(?P<@cur>USD\s?\$|US\s?\$|CAD\s?\$|AUD\s?\$|AU\$|NZ\$|CA\$|C\$|A\$|\$|€|£|USD\s?|CAD\s?|AUD\s?|EUR\s?|GBP\s?)"
_AMT = _CUR_PRE + r"?\s?(?P<@num>" + _NUM + r")\s?(?P<@k>[kK](?![a-z]))?"
_SEP = r"\s?(?:-|–|—|to|and)\s?"
_UNIT = (
    r"(?:\s?(?P<tcur>USD|CAD|AUD|EUR|GBP)\b)?\s?(?P<unit>/\s?(?:hr|hour|yr|year|annum|month|mo)\b|per\s(?:hour|year|annum|month)\b"
    r"|an\shour\b|a\syear\b|a\smonth\b|hourly\b|monthly\b|annually\b|annual\b)?"
)
_RANGE_RE = re.compile(_AMT.replace("@", "a") + _SEP + _AMT.replace("@", "b") + _UNIT, re.I)
_SINGLE_RE = re.compile(_CUR_PRE.replace("@", "a") + r"\s?(?P<anum>" + _NUM + r")\s?(?P<ak>[kK](?![a-z]))?" + _UNIT, re.I)
PAY_CONTEXT = re.compile(r"salary|pay|compensation|wage|rate|range|base|earn|ote|annual|hourly|per hour|USD", re.I)
# Words that name the figure right after them as pay: lets a range without a currency sign
# ("Salary: 145k-175k") or a lone figure without a unit ("Annual Salary: $140,000.00") count.
PAY_LABEL = re.compile(r"\b(salary|pay|compensation|wage|base|hiring range|pay range|salary range)\b[^.$\d]{0,30}$", re.I)
NOT_PAY = re.compile(r"million|billion|\bm\b|\bbn\b|revenue|funding|raised|valuation|assets|budget|AUM|sales of|bonus|stipend|allowance", re.I)
# A figure introduced as something other than base pay ("sign-on bonus of $10,000 annually").
NOT_PAY_BEFORE = re.compile(r"(bonus|sign[- ]?on|signing|relocation|stipend|allowance|reimburse\w*|tuition|401\(?k\)?)\W[^$\d]{0,25}$", re.I)


def _to_float(num: str, k: str | None) -> float:
    v = float(num.replace(",", ""))
    return v * 1000 if k else v


def _cur_code(raw: str | None, default: str = "USD") -> str:
    if not raw:
        return default
    r = re.sub(r"\s+", "", raw).upper()
    if r in ("$", "US$", "USD", "USD$"):
        return "USD"
    if r in ("CA$", "C$", "CAD", "CAD$"):
        return "CAD"
    if r in ("A$", "AU$", "AUD", "AUD$"):
        return "AUD"
    if r == "NZ$":
        return "NZD"
    return SYMBOL_CURRENCY.get(r, r if r.isalpha() else default)


def _plausible(lo: float, hi: float, unit: str | None) -> bool:
    if hi < lo or hi > lo * 4:
        return False
    if unit == "hour" or (unit is None and hi < 500):
        return 7 <= lo <= 500 and hi <= 500
    if unit == "month":
        return 1_000 <= lo <= 50_000
    return 15_000 <= lo <= 2_000_000


def _not_pay(line: str, m: re.Match) -> bool:
    return bool(NOT_PAY.search(line[m.end() : m.end() + 12]) or NOT_PAY_BEFORE.search(line[max(0, m.start() - 40) : m.start()]))


def salary_from_text(text: str) -> Salary | None:
    """Find the pay in free text ('$120,000 - $150,000', '$55/hr', 'USD 140K–180K', 'USD $120,400.00 -
    USD $180,600.00/Yr.', '95,000-140,000 USD'). Several ranges of the best kind (one per region, say)
    become one span from the lowest to the highest, so a profile's minimum is not judged on one region."""
    if not text:
        return None
    candidates: list[tuple[int, Salary]] = []
    for line in text.splitlines():
        for m in _RANGE_RE.finditer(line):
            cur = m.group("acur") or m.group("bcur") or m.group("tcur")
            if m.group("tcur") and cur.strip() == "$":
                cur = m.group("tcur")  # "$100,000 - $120,000 CAD": the code after the range names the dollar
            labelled = bool(PAY_LABEL.search(line[max(0, m.start() - 60) : m.start()]))
            if not cur and not labelled:
                continue
            if _not_pay(line, m):
                continue
            lo, hi = _to_float(m.group("anum"), m.group("ak") or m.group("bk")), _to_float(m.group("bnum"), m.group("bk"))
            unit = normalize_unit(m.group("unit"))
            if not cur and (unit == "hour" or (unit is None and hi < 500)):
                continue  # "Pay: 3-5" with no sign or yearly figure is too likely something else
            if not _plausible(lo, hi, unit):
                continue
            ctx = line[max(0, m.start() - 80) : m.end() + 40]
            candidates.append((2 if PAY_CONTEXT.search(ctx) else 1, make_salary(lo, hi, _cur_code(cur), unit)))
        if not candidates:
            for m in _SINGLE_RE.finditer(line):
                unit = normalize_unit(m.group("unit"))
                v = _to_float(m.group("anum"), m.group("ak"))
                if not unit:
                    # A lone "$50" is not pay unless it says per hour/year, or is labelled as pay with a
                    # yearly-size figure ("Annual Salary: $140,000.00", "compensation: $150k").
                    if v < 15_000 or not PAY_LABEL.search(line[max(0, m.start() - 60) : m.start()]):
                        continue
                if _not_pay(line, m) or not _plausible(v, v, unit):
                    continue
                cur = m.group("acur") if not m.group("tcur") or (m.group("acur") or "").strip() != "$" else m.group("tcur")
                candidates.append((1, make_salary(v, v, _cur_code(cur or m.group("tcur")), unit)))
    if not candidates:
        return None
    return salary_span([s for score, s in candidates if score == max(c[0] for c in candidates)])


def salary_span(salaries: list[Salary]) -> Salary:
    """One salary covering every given one in the first one's currency and unit, unless the result
    would be implausible (then the first alone)."""
    first = salaries[0]
    same = [s for s in salaries if s.currency == first.currency and s.unit == first.unit]
    lo, hi = min(s.lo for s in same), max(s.hi for s in same)
    if not _plausible(lo, hi, first.unit):
        return first
    return Salary(lo, hi, first.currency, first.unit)


# --- requirements ------------------------------------------------------------------------------

WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15}
_N = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)"
YEARS_RE = re.compile(
    rf"(?:(?P<min>at least|minimum(?: of)?|min\.?|over|more than)\s+)?\(?{_N.replace('(', '(?P<a>', 1)}\)?\s*(?P<plus>\+|plus)?"
    rf"(?:\s*(?:-|–|—|to)\s*{_N.replace('(', '(?P<b>', 1)}\s*\+?)?\s*(?:\(\d+\)\s*)?(?P<more>or more\s+)?(?:full[- ]time\s+)?(?:years?|yrs?)\b",
    re.I,
)
EXPERIENCE_NEAR = re.compile(r"experience|exp\b|working|professional|industry|background|track record", re.I)
# A sentence saying the years are wanted, not required ("5+ years preferred", "ideally 3 years").
PREFERRED_NEAR = re.compile(r"\bprefer|nice[- ]to[- ]have|\bbonus\b|\bideal(ly)?\b|\bdesir(ed|able)\b|\b(is )?a plus\b", re.I)
_SENTENCE_END = re.compile(r"[.;\n](?:\s|$)")


def _num(s: str | None) -> int | None:
    if not s:
        return None
    s = s.lower()
    return int(s) if s.isdigit() else WORD_NUM.get(s)


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the sentence around text[start:end] ('.', ';' or a line break end one)."""
    s = 0
    for m in _SENTENCE_END.finditer(text, 0, start):
        s = m.end()
    m = _SENTENCE_END.search(text, end)
    return s, (m.start() if m else len(text))


def years_required(text: str) -> tuple[int, int | None] | None:
    """Years of experience required: (N, M or None) from 'N+ years' / 'N-M years'.
    Years in a sentence that calls them preferred are skipped. The first required figure wins, except
    that alternatives in one sentence ('4 years, or a Master's and 2 years') count as their lowest."""
    found = []  # (sentence start, match start, match end, (a, b))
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
        s, e = _sentence(text, m.start(), m.end())
        if PREFERRED_NEAR.search(text[s:e]):
            continue
        found.append((s, m.start(), m.end(), (a, b) if b and a < b <= 40 else (a, None)))
    if not found:
        return None
    first = found[0]
    best = first[3]
    for s, start, _, yrs in found[1:]:
        if s == first[0] and re.search(r"\bor\b", text[first[2] : start], re.I) and yrs[0] < best[0]:
            best = yrs
    return best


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
    levels = sorted((m.start(), name) for name, rx in DEGREE_LEVELS if (m := rx.search(text)))
    if not levels:
        return None
    order = ["Associate", "BS", "MS", "PhD"]
    names = sorted({n for _, n in levels}, key=order.index)
    if "BS" in names and "Associate" in names:
        names.remove("Associate")
    label = names[0] if len(names) == 1 else "/".join(names[:2])
    window = text[levels[0][0] : levels[0][0] + 160]
    for short, rx in FIELDS:
        if re.search(rx, window, re.I):
            return f"{label} in {short}"
    return label


CLEARANCES = [
    ("TS/SCI w/ Poly", re.compile(r"\bTS\s?/\s?SCI\b[^.\n]{0,60}\b(poly|polygraph)\b|\b(full[- ]scope|ci|counterintelligence)[- ]poly", re.I)),
    ("TS/SCI", re.compile(r"\bTS\s?[/-]\s?SCI\b|top secret\s?/\s?sci|top secret[^.\n]{0,20}\bSCI\b", re.I)),
    ("Top Secret", re.compile(r"\btop[- ]secret\b", re.I)),
    ("Secret clearance", re.compile(r"\b(active|current|interim|dod|existing)\s+secret\b|\bsecret\b[^.\n]{0,25}\bclearance|clearance[^.\n]{0,30}\bsecret\b", re.I)),
    ("Public Trust", re.compile(r"\bpublic trust\b", re.I)),
    ("Polygraph", re.compile(r"\bpolygraph\b", re.I)),
]
# Public Trust is a suitability check, not a security clearance: `clearance: exclude` keeps those jobs.
SECURITY_CLEARANCES = {"TS/SCI w/ Poly", "TS/SCI", "Top Secret", "Secret clearance", "Polygraph"}


def clearance(text: str) -> str | None:
    for name, rx in CLEARANCES:
        if rx.search(text):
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


@dataclass
class Requirements:
    years: tuple[int, int | None] | None = None
    degree: str | None = None
    skills: list[str] = field(default_factory=list)
    clearance: str | None = None

    @property
    def min_years(self) -> int | None:
        return self.years[0] if self.years else None

    def line(self, max_len: int = 150) -> str:
        yrs = None
        if self.years:
            a, b = self.years
            yrs = f"{a}–{b} yrs" if b else f"{a}+ yrs"
        for n in range(len(self.skills), -1, -1):
            parts = [p for p in (yrs, ", ".join(self.skills[:n]) if n else None, self.degree, self.clearance) if p]
            line = " · ".join(parts)
            if len(line) <= max_len:
                return line
        return line[: max_len - 1].rstrip() + "…"


def requirements(description_html: str | None, skills: SkillMatcher, max_skills: int = 4) -> Requirements:
    blocks = content_blocks(html_blocks(description_html))
    full = "\n".join(b.text for b in blocks)
    quals = qualification_text(blocks)
    primary = quals or full
    # Years come from the required part only: "Preferred: 7+ years" must not fail a max_years profile.
    required = drop_preferred(blocks)
    req_quals = qualification_text(required)
    req_full = "\n".join(b.text for b in required)
    return Requirements(
        years=years_required(req_quals or req_full) or (years_required(req_full) if req_quals else None),
        degree=degree(primary) or (degree(full) if quals else None),
        skills=skills.find(full, max_skills),
        clearance=clearance(full),
    )
