"""config.yaml's title categories against a hand-labelled set of real titles (fixtures/titles_labelled.tsv)."""
import os
import unittest

from jobnoti.config import load_config
from jobnoti.filters import TitleFilter

HERE = os.path.dirname(__file__)


def labelled():
    with open(os.path.join(HERE, "fixtures", "titles_labelled.tsv"), encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            cats, title = line.split("\t", 1)
            yield title, set() if cats == "-" else set(cats.split(","))


def mismatches(cfg):
    tf = TitleFilter(cfg["categories"], cfg.get("title_exclude"))
    return [(t, sorted(want), sorted(got)) for t, want in labelled() if (got := set(tf.categories_of(t))) != want]


class LabelledTitlesTest(unittest.TestCase):
    def test_every_labelled_title(self):
        cfg = load_config(os.path.join(HERE, "..", "config.yaml"), None)
        bad = mismatches(cfg)
        total = sum(1 for _ in labelled())
        self.assertFalse(bad, f"{len(bad)} of {total} labelled titles mismatch (title: expected -> got):\n"
                         + "\n".join(f"  {t!r}: {w} -> {g}" for t, w, g in bad))

    def test_category_excludes_only_apply_to_their_category(self):
        tf = TitleFilter({"A": ["engineer", "!hardware"], "B": ["engineer"]}, [])
        self.assertEqual(tf.categories_of("Hardware Engineer"), ["B"])
        self.assertEqual(tf.categories_of("Software Engineer"), ["A", "B"])


if __name__ == "__main__":
    unittest.main()
