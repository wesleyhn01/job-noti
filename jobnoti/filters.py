"""Title and location filters from config.yaml."""
from __future__ import annotations

import re


def _compile(patterns) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns or []]


def norm_title(title: str) -> str:
    """Lower-cased title with separators flattened, so 'Full-Stack', 'full stack', 'Sr. SRE' all match."""
    t = (title or "").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", t).strip()


class TitleFilter:
    def __init__(self, categories: dict[str, list[str]], exclude: list[str] | None = None):
        self.categories = [(name, _compile(pats)) for name, pats in (categories or {}).items()]
        self.exclude = _compile(exclude)

    def match(self, title: str) -> str | None:
        """Name of the first matching category, or None (no match, or an exclude pattern hit)."""
        t = norm_title(title)
        if any(rx.search(t) for rx in self.exclude):
            return None
        for name, rxs in self.categories:
            if any(rx.search(t) for rx in rxs):
                return name
        return None


class LocationFilter:
    """include: when set, the location must match one pattern (an empty location passes, since many
    platforms omit it on the listing). exclude: a location matching any pattern is dropped, unless
    it also matches one of the include patterns (multi-location postings)."""

    def __init__(self, include: list[str] | None = None, exclude: list[str] | None = None, allow_empty: bool = True):
        self.include = _compile(include)
        self.exclude = _compile(exclude)
        self.allow_empty = allow_empty

    def ok(self, location: str | None) -> bool:
        loc = (location or "").strip()
        if not loc:
            return self.allow_empty
        inc = any(rx.search(loc) for rx in self.include)
        if self.include and not inc:
            return False
        if self.exclude and any(rx.search(loc) for rx in self.exclude) and not inc:
            return False
        return True
