"""`check`: fetch every board once and report dead, empty and failing ones. Never touches state."""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

from .ats import make_fetchers
from .config import Board
from .filters import TitleFilter
from .http import Blocked, BoardGone, FetchError


def check_boards(cfg: dict, boards: list[Board], http, log=print, keep_titles: bool = False) -> list[dict]:
    fetchers = make_fetchers(http, cfg)
    titles = TitleFilter(cfg["categories"], cfg.get("title_exclude"))

    def one(b: Board) -> dict:
        t0 = time.monotonic()
        row = {"company": b.company, "board": b.key, "ats": b.ats, "status": "", "jobs": 0, "matching": 0, "detail": ""}
        f = fetchers.get(b.ats)
        try:
            if f is None:
                raise FetchError(f"no fetcher for platform '{b.ats}'")
            listing = f.list_jobs(b.board, cutoff_days=cfg["max_age_days"])
            row["jobs"] = len(listing.jobs)
            if keep_titles:
                row["titles"] = [[j.title, j.location or ""] for j in listing.jobs]
            row["matching"] = sum(1 for j in listing.jobs if titles.match(j.title))
            row["status"] = "ok" if listing.jobs else "empty"
            if not listing.complete:
                row["detail"] = "partial listing (stopped at age cutoff)"
        except BoardGone as e:
            row["status"], row["detail"] = "dead", str(e)
        except Blocked as e:
            row["status"], row["detail"] = "blocked", str(e)
        except FetchError as e:
            row["status"], row["detail"] = "error", str(e)
        except Exception as e:
            row["status"], row["detail"] = "error", f"{type(e).__name__}: {str(e)[:200]}"
        row["seconds"] = round(time.monotonic() - t0, 1)
        return row

    rows = []
    with ThreadPoolExecutor(max_workers=cfg["workers"]) as ex:
        futs = [ex.submit(one, b) for b in boards]
        for i, fut in enumerate(as_completed(futs), 1):
            rows.append(fut.result())
            if i % 50 == 0:
                log(f"  checked {i}/{len(boards)}")
    order = {b.key: i for i, b in enumerate(boards)}
    rows.sort(key=lambda r: order[r["board"]])
    return rows


def format_report(rows: list[dict]) -> str:
    by_status = Counter(r["status"] for r in rows)
    lines = [f"Checked {len(rows)} boards: " + ", ".join(f"{k} {v}" for k, v in sorted(by_status.items()))]
    per_ats = defaultdict(Counter)
    for r in rows:
        per_ats[r["ats"]][r["status"]] += 1
    lines.append("")
    lines.append(f"{'platform':16} {'boards':>6} {'ok':>5} {'empty':>5} {'dead':>5} {'error':>5} {'blocked':>7}")
    for ats, c in sorted(per_ats.items(), key=lambda kv: -sum(kv[1].values())):
        lines.append(f"{ats:16} {sum(c.values()):>6} {c['ok']:>5} {c['empty']:>5} {c['dead']:>5} {c['error']:>5} {c['blocked']:>7}")
    bad = [r for r in rows if r["status"] != "ok"]
    if bad:
        lines.append("")
        lines.append("Boards that need attention:")
        for r in bad:
            lines.append(f"  [{r['status']:7}] {r['board']:60} {r['company'][:30]:30} {r['detail'][:110]}")
    ok = [r for r in rows if r["status"] == "ok"]
    lines.append("")
    lines.append(f"Working boards: {len(ok)}, {sum(r['jobs'] for r in ok)} open postings, {sum(r['matching'] for r in ok)} with matching titles")
    return "\n".join(lines)
