"""Title categories from config.yaml (Software, Cybersecurity, IT, ...)."""
from __future__ import annotations

import re


def _compile(patterns) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns or []]


def norm_title(title: str) -> str:
    t = (title or "").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", t).strip()


class TitleFilter:
    def __init__(self, categories: dict[str, list[str]], exclude: list[str] | None = None):
        self.categories = [(name, _compile(pats)) for name, pats in (categories or {}).items()]
        self.exclude = _compile(exclude)

    def categories_of(self, title: str) -> list[str]:
        """Every category whose patterns match, in config order ([] if none, or an exclude hits)."""
        t = norm_title(title)
        if any(rx.search(t) for rx in self.exclude):
            return []
        return [name for name, rxs in self.categories if any(rx.search(t) for rx in rxs)]

    def match(self, title: str) -> str | None:
        cats = self.categories_of(title)
        return cats[0] if cats else None
