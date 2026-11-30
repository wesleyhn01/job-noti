"""config.yaml + companies.yaml loading, with environment overrides for secrets."""
from __future__ import annotations

import os
from dataclasses import dataclass

import yaml

from .notify import parse_user_ids

DEFAULTS = {
    "timezone": "America/New_York",
    "timezone_label": "ET",
    "max_age_days": 14,
    "dedupe_days": 7,
    "seen_retention_days": 30,
    "workers": 16,
    "per_host_concurrency": 4,
    "host_groups": {"myworkdayjobs.com": 2, "eightfold.ai": 1, "workable.com": 1},
    "pacing": {"myworkdayjobs.com": 0.5, "eightfold.ai": 1.5, "workable.com": 3.0},
    "schedules": {},
    "request_timeout": 30,
    "run_budget_minutes": 45,
    "gone_after_runs": 3,
    "gone_recheck_days": 7,
    "summary_max_chars": 200,
    "requirements_max_chars": 150,
    "max_skills": 4,
    "workday_early_stop_pages": 3,
    "mention_user_ids": [],
    "title_filters": {},
    "title_exclude": [],
    "location_include": [],
    "location_exclude": [],
    "skills": [],
    "eightfold_domains": {},
}


@dataclass
class Board:
    company: str
    ats: str
    board: str
    sector: str = ""
    subsector: str = ""
    schedule: str | None = None  # name from config.yaml `schedules`, or "every_run"; None = platform default

    @property
    def key(self) -> str:
        return f"{self.ats}/{self.board}"


def load_config(path: str) -> dict:
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update(yaml.safe_load(f) or {})
    env_ids = os.environ.get("DISCORD_USER_IDS", "").strip()
    cfg["mention_user_ids"] = parse_user_ids(env_ids) if env_ids else parse_user_ids(cfg.get("mention_user_ids"))
    return cfg


def parse_entry(entry: str) -> tuple[str, str]:
    ats, sep, board = (entry or "").strip().partition("/")
    if not sep or not ats or not board:
        raise ValueError(f"bad board entry {entry!r} (expected ats/board-id)")
    return ats.lower(), board


def load_companies(path: str) -> list[Board]:
    """companies.yaml: {Sector: {Sub-sector: [{company, board, enabled?}]}} (a flat list also works)."""
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    out: list[Board] = []

    def add(items, sector="", subsector=""):
        for it in items or []:
            if not isinstance(it, dict) or it.get("enabled") is False:
                continue
            ats, board = parse_entry(it["board"])
            out.append(Board(company=str(it.get("company") or board), ats=ats, board=board, sector=sector,
                             subsector=subsector, schedule=it.get("schedule")))

    if isinstance(data, list):
        add(data)
    else:
        for sector, subs in data.items():
            if isinstance(subs, list):
                add(subs, sector)
                continue
            for subsector, items in (subs or {}).items():
                add(items, sector, subsector)
    seen, unique = set(), []
    for b in out:
        if b.key not in seen:
            seen.add(b.key)
            unique.append(b)
    return unique
