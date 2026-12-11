"""Loading and validating config.yaml, profiles.yaml and companies.yaml."""
from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass

import yaml

from .profiles import ConfigError, Profile, parse_profiles, resolve_mentions
from .schedule import parse_times

DEFAULTS = {
    "timezone": "America/New_York",
    "timezone_label": "ET",
    "max_age_days": 14,
    "dedupe_days": 30,
    "seen_retention_days": 30,
    "detail_retries": 3,
    "send_retries": 24,
    "combine_locations": True,
    "summary_max_chars": 200,
    "requirements_max_chars": 150,
    "max_skills": 4,
    "mention_user_ids": [],
    "alert_layout": "fields",
    "batch_alerts": True,
    "batch_seconds": 60,
    "apply_button": True,
    "color_by": "salary",
    "salary_colors": [{"min": 150000, "color": "#22C55E"}, {"min": 115000, "color": "#3B82F6"}, {"min": 0, "color": "#F59E0B"}],
    "categories": {},
    "title_exclude": [],
    "skills": [],
    "schedules": {},
    "workers": 16,
    "platform_workers": {"workday": 2, "eightfold": 1, "workable": 1},
    "blocked_platform_limit": 5,
    "per_host_concurrency": 4,
    "host_groups": {"myworkdayjobs.com": 2, "eightfold.ai": 1, "workable.com": 1},
    "pacing": {"myworkdayjobs.com": 0.5, "eightfold.ai": 1.5, "workable.com": 3.0},
    "request_timeout": 30,
    "run_budget_minutes": 45,
    "checkpoint_seconds": 60,
    "health_alert": True,
    "health_board_days": 3,
    "health_alert_hours": 24,
    "health_empty_days": 7,
    "health_no_match_days": 30,
    "gone_after_runs": 3,
    "gone_after_hours": 72,
    "gone_recheck_days": 1,
    "workday_early_stop_pages": 3,
    "workday_known_stop_pages": 1,
    "workday_deep_reads_per_run": 100,
    "eightfold_domains": {},
    "delivery": "discord",
    "sheet_rows_per_append": 100,
    "description_max_chars": 45000,
    "discord_threads": False,
    "actions_minutes_limit": 2000,
    "digest_times": ["09:00", "12:00", "15:00", "18:00", "21:00"],
    "quick_check_on_github_hosted": False,
    "strong_match_score": 70,
    "top_matches": 3,
    "rating_wait_hours": 4,
    "notify_lookback_days": 3,
    "notify_list_max": 40,
    "rating_alert_hours": 12,
    "rating_backlog_alert": 200,
    "recap_day": "sun",
    "recap_time": "15:00",
    "recap_top": 5,
    "archive_after_days": 60,
}


WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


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


def _read_yaml(path: str, what: str):
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ConfigError(f"{what} ({path}) is not valid YAML: {e}") from None


def load_config(path: str = "config.yaml", profiles_path: str | None = "profiles.yaml") -> dict:
    """config.yaml merged over the defaults, validated, with the parsed profiles under cfg['profiles']."""
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        data = _read_yaml(path, "config.yaml") or {}
        for key in data:
            if key not in DEFAULTS:
                hint = difflib.get_close_matches(str(key), DEFAULTS, n=1)
                raise ConfigError(f"config.yaml: unknown setting '{key}'" + (f" (did you mean '{hint[0]}'?)" if hint else ""))
        cfg.update(data)
    # JOBNOTI_DELIVERY (e.g. in the server's .env) overrides `delivery` without a commit: discord sends
    # the cards straight to the webhook and needs no Google Sheet.
    env_delivery = os.environ.get("JOBNOTI_DELIVERY", "").strip().lower()
    if env_delivery:
        cfg["delivery"] = env_delivery
        cfg["delivery_from_env"] = True
    if not cfg["categories"]:
        raise ConfigError("config.yaml: `categories` is empty: define at least one title category")
    for name, pats in cfg["categories"].items():
        for pat in pats or []:
            try:
                re.compile(str(pat)[1:] if str(pat).startswith("!") else pat, re.I)
            except re.error as e:
                raise ConfigError(f"config.yaml: category '{name}' has a bad regex {pat!r}: {e}") from None
    for pat in cfg["title_exclude"] or []:
        try:
            re.compile(pat, re.I)
        except re.error as e:
            raise ConfigError(f"config.yaml: title_exclude has a bad regex {pat!r}: {e}") from None
    for name, spec in (cfg["schedules"] or {}).items():
        try:
            parse_times(spec.get("times"))
        except (ValueError, AttributeError):
            raise ConfigError(f"config.yaml: schedule '{name}' needs times like [\"13:00\", \"20:00\"]") from None
    if cfg["alert_layout"] not in ("fields", "lines"):
        raise ConfigError(f"config.yaml: alert_layout must be fields or lines, got {cfg['alert_layout']!r}")
    try:
        if not parse_times(cfg["digest_times"]):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ConfigError('config.yaml: digest_times needs times like ["09:00", "15:00"]') from None
    if cfg["delivery"] not in ("discord", "sheet"):
        where = "JOBNOTI_DELIVERY" if cfg.get("delivery_from_env") else "config.yaml: delivery"
        raise ConfigError(f"{where} must be discord or sheet, got {cfg['delivery']!r}")
    for key in ("strong_match_score", "top_matches", "rating_wait_hours", "notify_lookback_days", "notify_list_max"):
        try:
            if float(cfg[key]) < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ConfigError(f"config.yaml: {key} must be a number of 0 or more, got {cfg[key]!r}") from None
    for key in ("rating_alert_hours", "rating_backlog_alert", "recap_top", "archive_after_days"):
        try:
            if float(cfg[key]) < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ConfigError(f"config.yaml: {key} must be a number of 0 or more, got {cfg[key]!r}") from None
    day = str(cfg["recap_day"] or "").strip().lower()[:3]
    if day and day not in WEEKDAYS:
        raise ConfigError(f"config.yaml: recap_day must be a weekday (e.g. sun) or blank, got {cfg['recap_day']!r}")
    try:
        parse_times([cfg["recap_time"]])
    except (ValueError, TypeError, AttributeError):
        raise ConfigError(f'config.yaml: recap_time needs a time like "15:00", got {cfg["recap_time"]!r}') from None
    if cfg["color_by"] not in ("salary", "category"):
        raise ConfigError(f"config.yaml: color_by must be salary or category, got {cfg['color_by']!r}")
    steps = []
    for step in cfg["salary_colors"] or []:
        try:
            color = step["color"]
            color = int(str(color).lstrip("#"), 16) if isinstance(color, str) else int(color)
            steps.append({"min": _salary_value(step["min"]), "color": color})
        except (KeyError, TypeError, ValueError):
            raise ConfigError("config.yaml: salary_colors entries look like {min: 150k, color: '#22C55E'}") from None
    cfg["salary_colors"] = sorted(steps, key=lambda s: -s["min"])
    env_ids = os.environ.get("DISCORD_USER_IDS", "").strip()
    cfg["mention_user_ids"] = resolve_mentions(env_ids.split(",") if env_ids else cfg.get("mention_user_ids"))
    profiles_data = _read_yaml(profiles_path, "profiles.yaml") if profiles_path and os.path.exists(profiles_path) else None
    cfg["profiles"] = parse_profiles(profiles_data, list(cfg["categories"]))
    return cfg


def _salary_value(v) -> float:
    m = re.fullmatch(r"\$?\s*([\d,.]+)\s*([kK])?", str(v).strip())
    if not m:
        raise ValueError(v)
    return float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)


def mentions_for(profiles: list[Profile], default: list[str]) -> list[str]:
    out: list[str] = []
    for p in profiles:
        for uid in (default if p.mention is None else p.mention):
            if uid not in out:
                out.append(uid)
    return out


def parse_entry(entry: str) -> tuple[str, str]:
    ats, sep, board = (entry or "").strip().partition("/")
    if not sep or not ats or not board:
        raise ConfigError(f"companies.yaml: bad board entry {entry!r} (expected ats/board-id, e.g. greenhouse/discord)")
    return ats.lower(), board


def load_companies(path: str = "companies.yaml") -> list[Board]:
    """companies.yaml: {Sector: {Sub-sector: [{company, board, enabled?, schedule?}]}} (a flat list also works)."""
    data = _read_yaml(path, "companies.yaml") or {}
    out: list[Board] = []

    def add(items, sector="", subsector=""):
        for it in items or []:
            if not isinstance(it, dict) or "board" not in it:
                raise ConfigError(f"companies.yaml: each entry needs `company` and `board`, got {it!r}")
            if it.get("enabled") is False:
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
