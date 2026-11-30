"""Generate companies.yaml from companies_master.csv, grouped by Sector / Sub-sector."""
from __future__ import annotations

import csv
from collections import OrderedDict

import yaml

STATUSES = {"Live (jobs on Nov 29)", "Confirmed"}


def _scalar(v: str) -> str:
    return yaml.safe_dump(v, default_style=None, allow_unicode=True, width=1000).rstrip("\n").removesuffix("\n...").removesuffix("...").rstrip()


def rows_from_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    return [r for r in rows if (r.get("companies.yaml entry") or "").strip() and (r.get("Status") or "").strip() in STATUSES]


def generate(csv_path: str) -> str:
    rows = rows_from_csv(csv_path)
    tree: "OrderedDict[str, OrderedDict[str, list]]" = OrderedDict()
    seen = set()
    for r in rows:
        entry = r["companies.yaml entry"].strip()
        if entry in seen:
            continue
        seen.add(entry)
        tree.setdefault(r["Sector"].strip() or "Other", OrderedDict()).setdefault(r["Sub-sector"].strip() or "Other", []).append(r)
    out = [
        "# Boards to watch, grouped by Sector / Sub-sector. Edit by hand.",
        "# Generated from data/companies_master.csv by `python -m jobnoti gen-companies` (rows whose",
        '# "companies.yaml entry" is filled and Status is "Live (jobs on Nov 29)" or "Confirmed").',
        "#",
        "# Each entry: company (shown in alerts) and board (ats/board-id). Add `enabled: false` to pause one.",
        f"# {len(seen)} boards.",
        "",
    ]
    for sector, subs in tree.items():
        out.append(f"{_scalar(sector)}:")
        for sub, items in subs.items():
            out.append(f"  {_scalar(sub)}:")
            for r in items:
                out.append(f"    - company: {_scalar(r['Company'].strip())}")
                out.append(f"      board: {_scalar(r['companies.yaml entry'].strip())}")
        out.append("")
    return "\n".join(out)
