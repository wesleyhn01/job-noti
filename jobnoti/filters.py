"""Title categories from config.yaml (Software, Cybersecurity, IT, ...)."""
from __future__ import annotations

import re


def _compile(patterns) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns or []]


def norm_title(title: str) -> str:
    t = (title or "").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", t).strip()


def split_patterns(patterns) -> tuple[list[str], list[str]]:
    """A category's patterns: plain ones include a title, ones starting with "!" exclude it from that
    category only (config.yaml `title_exclude` excludes from every category)."""
    inc, exc = [], []
    for p in patterns or []:
        p = str(p)
        (exc if p.startswith("!") else inc).append(p[1:] if p.startswith("!") else p)
    return inc, exc


class TitleFilter:
    def __init__(self, categories: dict[str, list[str]], exclude: list[str] | None = None):
        self.categories = []
        for name, pats in (categories or {}).items():
            inc, exc = split_patterns(pats)
            self.categories.append((name, _compile(inc), _compile(exc)))
        self.exclude = _compile(exclude)

    def categories_of(self, title: str) -> list[str]:
        """Every category whose patterns match and whose own excludes do not, in config order ([] if
        none, or a global exclude hits)."""
        t = norm_title(title)
        if any(rx.search(t) for rx in self.exclude):
            return []
        return [name for name, inc, exc in self.categories
                if any(rx.search(t) for rx in inc) and not any(rx.search(t) for rx in exc)]

    def excluded(self, title: str) -> bool:
        t = norm_title(title)
        return any(rx.search(t) for rx in self.exclude)

    def match(self, title: str) -> str | None:
        cats = self.categories_of(title)
        return cats[0] if cats else None
