"""Find job boards for companies that have none yet (`python -m jobnoti discover`).

For every company of data/companies_master.csv without a working board, in this order:

1. Existing candidate: a "companies.yaml entry" the CSV already holds (status "Needs verification" or
   "Possibly inactive") is read with its fetcher and kept when it lists postings (and, where the
   platform states the company's name, the name matches).
2. Website: the CSV's careers page, else the company's official website from Wikidata (P856).
3. Careers crawl: the home page, its careers/jobs links and the usual careers URLs (careers.<domain>,
   jobs.<domain>, /careers, ...), one more level of links from the career pages. Every page, redirect
   and iframe is scanned for the address patterns of ~30 applicant tracking systems.
4. Slug probes: the public APIs of Greenhouse, SmartRecruiters and Workable (which state the company
   name, so a hit is checked) and Lever/Ashby (exact long names only) for slugs made from the name.

Each candidate on a supported platform is then read with its fetcher: one that lists postings is
"verified". Candidates on platforms without a fetcher are counted, so the most common ones get one.
`--apply` writes verified boards into the CSV (status Confirmed) and regenerates companies.yaml.

Run it where the network is open (GitHub's runners: Run workflow -> discover). It only reads public
pages, a few per company, paced per host.
"""
from __future__ import annotations

import csv
import html as htmlmod
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlsplit

from . import dates
from .ats import FETCHERS
from .http import Blocked, BoardGone, FetchError, Http

CSV_PATH = "data/companies_master.csv"
LIVE = {"Live (jobs on Nov 29)", "Confirmed"}
SUFFIXES = re.compile(
    r"\b(inc|incorporated|corp|corporation|co|company|companies|llc|l\.l\.c|ltd|limited|plc|holdings?|group|"
    r"the|n\.?a|s\.?a|ag|nv|se|lp|l\.p|technologies|technology|systems|international|intl)\b\.?", re.I)

# (platform, pattern on a URL or page text, function(match) -> board id)
def _wd(m):
    site = m.group(4)
    host = f"{m.group(1).lower()}.{m.group(2).lower()}.myworkdayjobs.com"
    return f"{host}/{site}" if site and site.lower() not in ("wday", "en-us", "fr-fr", "de-de") else host


SIGNATURES: list[tuple[str, re.Pattern, object]] = [
    ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com(/[a-z]{2}-[A-Z]{2})?/([A-Za-z0-9_-]+)?", re.I), _wd),
    ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdaysite\.com/(recruiting)/[a-z0-9-]+/([A-Za-z0-9_-]+)", re.I),
     lambda m: f"{m.group(1).lower()}.{m.group(2).lower()}.myworkdayjobs.com/{m.group(4)}"),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([a-z0-9_-]+)", re.I),
     lambda m: m.group(1).lower()),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_app\?for=([a-z0-9_-]+)", re.I), lambda m: m.group(1).lower()),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([a-z0-9_.-]+)", re.I), lambda m: m.group(1).lower()),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I), lambda m: m.group(1)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I), lambda m: m.group(1)),
    ("workable", re.compile(r"apply\.workable\.com/([a-z0-9_-]+)", re.I), lambda m: m.group(1).lower()),
    ("icims", re.compile(r"\b([a-z0-9-]+)\.icims\.com", re.I), lambda m: m.group(1).lower()),
    ("eightfold", re.compile(r"\b([a-z0-9-]+)\.eightfold\.ai", re.I), lambda m: m.group(1).lower()),
    ("taleo", re.compile(r"\b([a-z0-9]+)\.taleo\.net", re.I), lambda m: m.group(1).lower()),
    ("oraclecloud", re.compile(r"\b([a-z0-9-]+\.fa(?:\.[a-z0-9]+)?\.oraclecloud\.com)/hcmUI/CandidateExperience", re.I),
     lambda m: m.group(1).lower()),
    ("dayforce", re.compile(r"jobs\.dayforcehcm\.com/(?:[a-z]{2}-[A-Z]{2}/)?([a-z0-9]+)/([A-Za-z0-9_-]+)", re.I),
     lambda m: f"{m.group(1).lower()}/{m.group(2)}"),
    ("bamboohr", re.compile(r"\b([a-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)", re.I), lambda m: m.group(1).lower()),
    ("recruitee", re.compile(r"\b([a-z0-9-]+)\.recruitee\.com", re.I), lambda m: m.group(1).lower()),
    ("breezy", re.compile(r"\b([a-z0-9-]+)\.breezy\.hr", re.I), lambda m: m.group(1).lower()),
    ("cornerstone", re.compile(r"\b([a-z0-9-]+)\.csod\.com", re.I), lambda m: m.group(1).lower()),
    ("comeet", re.compile(r"comeet\.com?/jobs/([a-z0-9_-]+)/([A-F0-9]{2}\.[A-F0-9]{3})", re.I),
     lambda m: f"{m.group(1)}/{m.group(2)}"),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/(?:careers/)?([a-z0-9_-]+)", re.I), lambda m: m.group(1).lower()),
    ("jazzhr", re.compile(r"\b([a-z0-9-]+)\.applytojob\.com", re.I), lambda m: m.group(1).lower()),
    ("paylocity", re.compile(r"recruiting\.paylocity\.com/recruiting/jobs/(?:All|List)/([0-9a-f-]{36})", re.I),
     lambda m: m.group(1).lower()),
    ("ultipro", re.compile(r"recruiting2?\.ultipro\.com/([A-Z0-9]+)/JobBoard/([0-9a-f-]{36})", re.I),
     lambda m: f"{m.group(1).upper()}/{m.group(2).lower()}"),
    ("adp", re.compile(r"workforcenow\.adp\.com/mascsr/default/mdf/recruitment/recruitment\.html\?cid=([0-9a-f-]{36})", re.I),
     lambda m: m.group(1).lower()),
    ("rippling", re.compile(r"ats\.rippling\.com/([a-z0-9_-]+)", re.I), lambda m: m.group(1).lower()),
    ("pinpoint", re.compile(r"\b([a-z0-9-]+)\.pinpointhq\.com", re.I), lambda m: m.group(1).lower()),
    ("teamtailor", re.compile(r"\b([a-z0-9-]+)\.teamtailor\.com", re.I), lambda m: m.group(1).lower()),
    ("avature", re.compile(r"\b([a-z0-9-]+\.avature\.net)(?:/([A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)?)/(?:SearchJobs|JobDetail))?", re.I),
     lambda m: m.group(1).lower() + (f"/{m.group(2)}" if m.group(2) else "")),
    ("brassring", re.compile(r"sjobs\.brassring\.com/TGnewUI/Search/Home/Home\?partnerid=(\d+)&(?:amp;)?siteid=(\d+)", re.I),
     lambda m: f"{m.group(1)}/{m.group(2)}"),
    ("governmentjobs", re.compile(r"governmentjobs\.com/careers/([a-z0-9_-]+)", re.I), lambda m: m.group(1).lower()),
    ("gem", re.compile(r"jobs\.gem\.com/([a-z0-9_-]+)", re.I), lambda m: m.group(1).lower()),
]
# Platforms recognised from the page itself; the board is the careers host.
HOST_MARKERS = [
    ("phenom", re.compile(r"cdn\.phenompeople\.com|phenomtrack|\"phenom", re.I)),
    ("jibe", re.compile(r"jibeapply\.com|jibecdn\.com|\bjibe\b[^<]{0,40}(?:search|careers)", re.I)),
    ("successfactors", re.compile(r"rmkcdn\.successfactors\.com|jobs2web\.com|j2w\.", re.I)),
    ("radancy", re.compile(r"tbcdn\.talentbrew\.com|talentbrew|/search-jobs/results", re.I)),
    ("avature", re.compile(r"avature\.net|avaturecdn|/SearchJobs\b|/JobDetail/", re.I)),
]
IGNORE_SLUGS = {"embed", "jobs", "job", "careers", "career", "search", "api", "static", "assets", "www", "apply",
                "home", "en", "us", "login", "signin", "privacy", "cdn", "images", "img", "js", "css"}
CAREER_LINK = re.compile(r"career|jobs?\b|join[- ]?us|work[- ]?(with|for)[- ]?us|opportunit|openings|vacanc", re.I)
DEEPER_LINK = re.compile(r"search|jobs|openings|positions|opportunit|apply|listing|all[- ]roles|current", re.I)
HREF = re.compile(r"""(?:href|src|action|data-url)\s*=\s*["']([^"'#>]+)["']""", re.I)
MAX_PAGES = 14


def normalize_name(name: str) -> str:
    s = re.sub(r"\(.*?\)", " ", name or "")
    s = s.replace("&", " and ")
    s = SUFFIXES.sub(" ", s)
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def slugs(name: str) -> list[str]:
    """Board names a company is likely to use: 'Navy Federal Credit Union' -> navyfederalcreditunion,
    navy-federal-credit-union, navyfederal, navy, nfcu."""
    words = normalize_name(name).split()
    if not words:
        return []
    raw = re.sub(r"[^a-z0-9]+", "", (name or "").lower())
    out = ["".join(words), "-".join(words), raw]
    if len(words) > 2:
        out += ["".join(words[:2]), "-".join(words[:2])]
    if len(words) > 1:
        out.append(words[0])
        if len(words) >= 3:
            out.append("".join(w[0] for w in words))
    return [s for s in dict.fromkeys(out) if len(s) >= 3]


def names_match(a: str, b: str) -> bool:
    """Loose company-name equality: 'Booz Allen Hamilton Inc.' ~ 'Booz Allen Hamilton'."""
    x, y = normalize_name(a), normalize_name(b)
    if not x or not y:
        return False
    if x == y or x.replace(" ", "") == y.replace(" ", ""):
        return True
    xs, ys = set(x.split()), set(y.split())
    small, big = (xs, ys) if len(xs) <= len(ys) else (ys, xs)
    # 'Booz Allen' ~ 'Booz Allen Hamilton', but 'Capital' is not 'Capital One'
    return len(small) >= 2 and small <= big and len(big) - len(small) <= 1


def find_boards(text: str) -> list[tuple[str, str]]:
    """Every (platform, board) whose address appears in `text` (HTML or a URL)."""
    out = []
    for ats, rx, build in SIGNATURES:
        for m in rx.finditer(text or ""):
            try:
                board = build(m)
            except (IndexError, AttributeError):
                continue
            if not board:
                continue
            first = board.split("/")[0].split(".")[0].lower()
            if ats not in ("workday", "oraclecloud", "avature") and first in IGNORE_SLUGS:
                continue
            if ats == "icims" and first in ("www", "cdn", "assets", "images", "careers"):
                continue
            out.append((ats, board))
    return list(dict.fromkeys(out))


def host_platforms(url: str, text: str) -> list[tuple[str, str]]:
    host = (urlsplit(url).hostname or "").lower()
    return [(ats, host) for ats, rx in HOST_MARKERS if host and rx.search(text or "")]


def links(base: str, text: str) -> list[str]:
    out = []
    for raw in HREF.findall(text or ""):
        href = htmlmod.unescape(raw.strip())
        if href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        out.append(urljoin(base, href))
    return list(dict.fromkeys(out))


def registrable(host: str) -> str:
    parts = (host or "").lower().split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov", "ac") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


class Discoverer:
    def __init__(self, http: Http, cfg: dict, log=print, crawl: bool = True, probe: bool = True):
        self.http, self.cfg, self.log = http, cfg, log
        self.crawl_on, self.probe_on = crawl, probe
        self.fetchers = {name: cls(http, cfg) for name, cls in FETCHERS.items()}
        self.lock = threading.Lock()

    # -- small helpers ---------------------------------------------------------------------------
    def _get(self, url: str, **kw):
        try:
            return self.http.get(url, headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
                                 timeout=20, ok_statuses=(401, 403, 406, 429, 500, 502, 503), **kw)
        except (FetchError, Blocked):
            return None
        except Exception:  # bad URL, decoding: one page never stops a company
            return None

    def _json(self, url: str):
        try:
            resp = self.http.get(url, timeout=20, ok_statuses=(400, 401, 403, 422, 429, 500))
        except (FetchError, Blocked):
            return None
        except Exception:
            return None
        if resp.status_code != 200:
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    # -- 2. website ------------------------------------------------------------------------------
    def website(self, name: str) -> str | None:
        q = re.sub(r"\(.*?\)", "", name).strip()
        data = self._json("https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language=en"
                          f"&type=item&limit=7&search={requests_quote(q)}")
        ids = [e.get("id") for e in (data or {}).get("search") or [] if e.get("id")]
        if not ids:
            return None
        ents = self._json("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims|labels"
                          f"&languages=en&ids={'|'.join(ids)}")
        best = None
        for qid in ids:
            e = ((ents or {}).get("entities") or {}).get(qid) or {}
            label = ((e.get("labels") or {}).get("en") or {}).get("value", "")
            sites = [c.get("mainsnak", {}).get("datavalue", {}).get("value") for c in (e.get("claims") or {}).get("P856", [])]
            sites = [s for s in sites if isinstance(s, str) and s.startswith("http")]
            if sites and names_match(label, name):
                return sites[0]
            if sites and best is None and normalize_name(label).split()[:1] == normalize_name(name).split()[:1]:
                best = sites[0]
        return best

    # -- 3. crawl --------------------------------------------------------------------------------
    def crawl(self, start_urls: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
        """Visit career pages; returns (platform, board) candidates and the pages visited."""
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        queue = [(u, 0) for u in start_urls if u]
        visited = []
        domains = {registrable(urlsplit(u).hostname or "") for u in start_urls if u}
        while queue and len(visited) < MAX_PAGES:
            url, depth = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            resp = self._get(url, allow_redirects=True)
            if resp is None:
                continue
            visited.append(resp.url)
            chain = " ".join([h.headers.get("location", "") for h in resp.history] + [resp.url, url])
            body = resp.text[:2_000_000] if "html" in resp.headers.get("content-type", "html") else ""
            found += find_boards(chain) + find_boards(body) + host_platforms(resp.url, body)
            if depth >= 2:
                continue
            for link in links(resp.url, body):
                host = (urlsplit(link).hostname or "").lower()
                if not host:
                    continue
                if find_boards(link):
                    found += find_boards(link)
                    continue
                same = registrable(host) in domains
                if not same:
                    continue
                path = urlsplit(link).path + " " + host
                if depth == 0 and CAREER_LINK.search(path):
                    queue.append((link, 1))
                elif depth == 1 and (CAREER_LINK.search(path) or DEEPER_LINK.search(path)):
                    queue.append((link, 2))
        return list(dict.fromkeys(found)), visited

    def start_urls(self, site: str) -> list[str]:
        parts = urlsplit(site if "://" in site else "https://" + site)
        host = (parts.hostname or "").lower()
        if not host:
            return []
        dom = registrable(host)
        base = f"https://{host}"
        urls = [site if "://" in site else base]
        if parts.path.strip("/"):
            urls.append(base)  # the CSV gave a careers page: its site's home too
        urls += [f"https://careers.{dom}/", f"https://jobs.{dom}/", f"https://www.{dom}/careers",
                 f"https://www.{dom}/careers/", f"https://www.{dom}/jobs", f"https://{dom}/careers"]
        return list(dict.fromkeys(urls))

    # -- 4. slug probes --------------------------------------------------------------------------
    def probe(self, name: str) -> list[tuple[str, str, str]]:
        """(platform, board, how) for slugs whose API answers with this company's name."""
        out = []
        cands = slugs(name)
        long_exact = {s for s in cands[:3] if len(s) >= 7}
        for s in cands:
            d = self._json(f"https://boards-api.greenhouse.io/v1/boards/{s}")
            if d and names_match(d.get("name", ""), name):
                out.append(("greenhouse", s, f"slug, name '{d.get('name')}'"))
                break
        for s in cands:
            d = self._json(f"https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=1")
            items = (d or {}).get("content") or []
            if items and names_match(((items[0].get("company") or {}).get("name") or ""), name):
                out.append(("smartrecruiters", s, "slug, name matches"))
                break
        for s in cands:
            d = self._json(f"https://apply.workable.com/api/v1/widget/accounts/{s}")
            if d and names_match(d.get("name", ""), name):
                out.append(("workable", s, f"slug, name '{d.get('name')}'"))
                break
        for s in long_exact:
            d = self._json(f"https://api.lever.co/v0/postings/{s}?limit=1&mode=json")
            if isinstance(d, list) and d:
                out.append(("lever", s, "exact long slug"))
                break
        for s in long_exact:
            d = self._json(f"https://api.ashbyhq.com/posting-api/job-board/{s}")
            if d and d.get("jobs"):
                out.append(("ashby", s, "exact long slug"))
                break
        return out

    # -- verification ----------------------------------------------------------------------------
    def verify(self, ats: str, board: str) -> dict:
        f = self.fetchers.get(ats)
        if not f:
            return {"verified": False, "reason": "no fetcher yet"}
        try:
            listing = f.list_jobs(board, cutoff_days=self.cfg.get("max_age_days"), known=None)
        except BoardGone as e:
            return {"verified": False, "reason": f"gone: {str(e)[:80]}"}
        except Blocked as e:
            return {"verified": False, "reason": f"blocked: {str(e)[:80]}"}
        except Exception as e:  # noqa: BLE001 - a broken candidate is just not verified
            return {"verified": False, "reason": f"{type(e).__name__}: {str(e)[:80]}"}
        n = len(listing.jobs)
        return {"verified": n > 0, "jobs": n, "sample": [j.title for j in listing.jobs[:3]],
                **({} if n else {"reason": "no postings"})}

    # -- one company -----------------------------------------------------------------------------
    def company(self, row: dict) -> dict:
        name = row["Company"].strip()
        res = {"company": name, "sector": row.get("Sector", ""), "sub_sector": row.get("Sub-sector", ""),
               "status": row.get("Status", ""), "candidates": [], "pages": [], "website": ""}
        cands: list[tuple[str, str, str]] = []
        entry = (row.get("companies.yaml entry") or "").strip()
        if entry and "/" in entry:
            ats, board = entry.split("/", 1)
            if ats != "dark":
                cands.append((ats, board, "csv candidate"))
        site = (row.get("Careers page") or "").strip()
        if not site or "greenhouse.io" in site or "lever.co" in site or "ashbyhq" in site:
            site = self.website(name) or site
        res["website"] = site
        if self.crawl_on and site:
            found, pages = self.crawl(self.start_urls(site))
            res["pages"] = pages[:6]
            cands += [(a, b, "careers site") for a, b in found]
        if self.probe_on and not any(a in FETCHERS for a, _, _ in cands):
            cands += self.probe(name)
        seen = set()
        for ats, board, how in cands:
            if (ats, board.lower()) in seen:
                continue
            seen.add((ats, board.lower()))
            c = {"ats": ats, "board": board, "how": how, **self.verify(ats, board)}
            if ats == "greenhouse" and c.get("verified") and how != "slug" and not how.startswith("slug"):
                d = self._json(f"https://boards-api.greenhouse.io/v1/boards/{board}")
                c["name"] = (d or {}).get("name", "")
                if how == "csv candidate" and c["name"] and not names_match(c["name"], name):
                    c["verified"], c["reason"] = False, f"board belongs to '{c['name']}'"
            res["candidates"].append(c)
        best = [c for c in res["candidates"] if c.get("verified")]
        best.sort(key=lambda c: (c["how"] == "csv candidate" and "slug" in (row.get("Notes") or "").lower(), -c.get("jobs", 0)))
        res["best"] = best[0] if best else None
        return res

    def run(self, rows: list[dict], workers: int = 12, deadline: float | None = None) -> list[dict]:
        out = []
        with ThreadPoolExecutor(workers) as pool:
            futs = {pool.submit(self.company, r): r for r in rows}
            for i, fut in enumerate(as_completed(futs), 1):
                r = futs[fut]
                try:
                    res = fut.result()
                except Exception as e:  # noqa: BLE001
                    res = {"company": r["Company"], "error": f"{type(e).__name__}: {e}"[:200], "candidates": [], "best": None}
                out.append(res)
                b = res.get("best")
                self.log(f"[{i}/{len(rows)}] {res['company']}: "
                         + (f"FOUND {b['ats']}/{b['board']} ({b.get('jobs')} jobs, {b['how']})" if b else
                            "none" + (f" (candidates: {', '.join(sorted({c['ats'] + ' ' + str(c.get('reason', '')) for c in res['candidates']}))})"
                                      if res["candidates"] else "")))
                if deadline and time.monotonic() > deadline:
                    self.log("Time budget reached: stopping (the rest can run in another shard)")
                    for f in futs:
                        f.cancel()
                    break
        return out


def requests_quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s)


# -- CSV ------------------------------------------------------------------------------------------
def load_rows(path: str = CSV_PATH) -> tuple[list[str], list[dict]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def missing_rows(rows: list[dict]) -> list[dict]:
    """Companies with no live board in companies.yaml (one row per company name)."""
    live = {r["Company"].strip() for r in rows if (r.get("companies.yaml entry") or "").strip()
            and r.get("Status", "").strip() in LIVE}
    out, seen = [], set()
    for r in rows:
        n = r["Company"].strip()
        if n in live or n in seen:
            continue
        seen.add(n)
        out.append(r)
    return out


def shard(rows: list[dict], spec: str | None) -> list[dict]:
    if not spec:
        return rows
    k, _, n = spec.partition("/")
    k, n = int(k), int(n)
    return [r for i, r in enumerate(rows) if i % n == k - 1]


def summarize(results: list[dict]) -> list[str]:
    found = [r for r in results if r.get("best")]
    unsupported = Counter()
    for r in results:
        if r.get("best"):
            continue
        for c in r.get("candidates") or []:
            if c.get("reason") == "no fetcher yet":
                unsupported[c["ats"]] += 1
    lines = [f"Companies checked: {len(results)}; boards found and verified: {len(found)}",
             "By platform: " + ", ".join(f"{k} {v}" for k, v in Counter(r['best']['ats'] for r in found).most_common()),
             "Unsupported platforms seen (companies): " + ", ".join(f"{k} {v}" for k, v in unsupported.most_common()),
             f"No candidate at all: {sum(1 for r in results if not r.get('candidates'))}"]
    return lines


def apply(results: list[dict], path: str = CSV_PATH, log=print) -> int:
    """Write verified boards into the CSV (Status Confirmed). Returns the number of companies updated."""
    fields, rows = load_rows(path)
    best = {r["company"]: r["best"] for r in results if r.get("best")}
    today = dates.utcnow().strftime("%Y-%m-%d")
    n = 0
    done = set()
    for row in rows:
        name = row["Company"].strip()
        b = best.get(name)
        if not b or name in done:
            continue
        done.add(name)
        row["ATS"], row["Board ID"] = b["ats"], b["board"]
        row["companies.yaml entry"] = f"{b['ats']}/{b['board']}"
        row["Status"] = "Confirmed"
        row["Script support"] = "Yes"
        row["Notes"] = (f"Found by discover {today} ({b['how']}; {b.get('jobs')} postings). " + (row.get("Notes") or "")).strip()[:500]
        n += 1
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    log(f"Updated {n} companies in {path}")
    return n


def save(results: list[dict], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1)
