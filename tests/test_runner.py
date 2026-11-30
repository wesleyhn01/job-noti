"""New-posting detection: seeding, diffing, errors, empty listings, age cutoff, dedupe, ordering."""
import copy
import unittest

from jobnoti import dates
from jobnoti.config import Board, load_config
from jobnoti.http import BoardGone, FetchError
from jobnoti.models import Fetcher, Job, Listing
from jobnoti.notify import NotifyError
from jobnoti.runner import Runner
from jobnoti.state import State

NOW = dates.to_datetime("2026-11-30T20:00:00Z")
CFG = load_config("config.yaml")
DESC = "<h3>About the role</h3><p>You will build payment APIs for the card platform in Python on AWS.</p><h3>Requirements</h3><ul><li>3+ years of experience</li></ul>"


def job(i, title="Software Engineer", posted="2026-11-30T15:00:00Z", loc="McLean, VA", **kw):
    return Job(id=str(i), title=title, url=f"https://example.com/jobs/{i}", location=loc, posted_at=posted, description_html=DESC, **kw)


class FakeFetcher(Fetcher):
    """Serves a scripted listing per board; `detail` fills an exact date and description."""

    name = "fake"

    def __init__(self):
        super().__init__(None)
        self.listings = {}
        self.detail_calls = []

    def list_jobs(self, board, cutoff_days=None):
        res = self.listings[board]
        if isinstance(res, Exception):
            raise res
        return Listing(copy.deepcopy(res)) if isinstance(res, list) else res

    def detail(self, board, j):
        self.detail_calls.append(j.id)
        j.posted_at = "2026-11-29"
        j.description_html = DESC
        return j


class RecordingNotifier:
    def __init__(self, fail_titles=()):
        self.sent = []
        self.fail_titles = set(fail_titles)

    def send(self, n):
        if n.title in self.fail_titles:
            raise NotifyError("HTTP 500")
        self.sent.append(n)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.fetcher = FakeFetcher()
        self.boards = [Board("Capital One", "fake", "capone"), Board("Acme", "fake", "acme")]
        self.state = State()

    def run_once(self, notifier=None, now=NOW, **kw):
        r = Runner({**CFG, "run_budget_minutes": 0}, self.boards, self.state, http=object(), log=lambda m: None, now=now)
        r.fetchers = {"fake": self.fetcher}
        notifier = notifier or RecordingNotifier()
        sent = r.run(notifier=notifier, **kw)
        return r, sent, notifier

    def test_first_run_seeds_silently(self):
        self.fetcher.listings = {"capone": [job(1), job(2)], "acme": [job(3)]}
        r, sent, n = self.run_once()
        self.assertEqual(sent, [])
        self.assertEqual(r.report.boards_seeded, 2)
        self.assertTrue(self.state.is_seeded("fake/capone"))
        self.assertEqual(set(self.state.seen["fake/capone"]), {"1", "2"})

    def test_new_matching_posting_is_sent_once(self):
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(3)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1), job(2, "Security Engineer"), job(4, "Account Executive")]
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Security Engineer"])
        note = n.sent[0]
        self.assertEqual(note.company, "Capital One")
        self.assertEqual(note.category, "Cybersecurity")
        self.assertEqual(note.posted, "Nov 30, 2026 10:00 AM ET · 5 hours ago")
        self.assertEqual(note.summary, "You will build payment APIs for the card platform in Python on AWS.")
        self.assertEqual(note.requirements, "3+ yrs · Python, AWS")
        rec = self.state.jobs["fake/capone#2"]
        self.assertEqual(rec["status"], "notified")
        self.assertEqual(rec["posted_at"], "2026-11-30T15:00:00Z")
        first_seen = rec["first_seen"]
        # same listing again: nothing new, first_seen unchanged
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T21:00:00Z"))
        self.assertEqual(n.sent, [])
        self.assertEqual(self.state.jobs["fake/capone#2"]["first_seen"], first_seen)

    def test_errors_and_empty_listings_never_close_jobs(self):
        self.fetcher.listings = {"capone": [job(1), job(2), job(3)], "acme": [job(9)]}
        self.run_once()
        before = dict(self.state.seen["fake/capone"])
        for failure in (FetchError("HTTP 503"), BoardGone("HTTP 404"), []):
            self.fetcher.listings["capone"] = failure
            r, sent, n = self.run_once()
            self.assertEqual(self.state.seen["fake/capone"], before)
        self.assertEqual(self.state.boards["fake/capone"]["status"], "suspect")
        # board comes back: the old jobs are not announced again
        self.fetcher.listings["capone"] = [job(1), job(2), job(3)]
        r, sent, n = self.run_once()
        self.assertEqual(n.sent, [])

    def test_gone_boards_back_off(self):
        self.fetcher.listings = {"capone": BoardGone("HTTP 404"), "acme": [job(9)]}
        for _ in range(3):
            self.run_once()
        r, sent, n = self.run_once()
        self.assertEqual(r.report.boards_skipped, 1)
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-08T20:00:00Z"))  # weekly recheck
        self.assertEqual(r.report.boards_skipped, 0)

    def test_old_postings_skipped_and_fallback_to_first_seen(self):
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1), job(2, posted="2026-11-10T12:00:00Z"), job(3, posted=None)]
        r, sent, n = self.run_once()
        self.assertEqual([x.url for x in n.sent], ["https://example.com/jobs/3"])
        self.assertEqual(r.report.skipped_old, 1)
        self.assertEqual(n.sent[0].posted, "Nov 30, 2026 3:00 PM ET · 1 minute ago")  # no date: first_seen (now)

    def test_details_only_for_new_matching_postings(self):
        self.fetcher.listings = {"capone": [job(1, needs_detail=True)], "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True),
                                           job(3, "Account Executive", needs_detail=True)]
        r, sent, n = self.run_once()
        self.assertEqual(self.fetcher.detail_calls, ["2"])
        self.assertEqual(n.sent[0].posted, "Nov 29, 2026 · 1 day ago")  # detail gave a bare date

    def test_duplicate_company_title_location_within_7_days(self):
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1), job(2), job(3)]  # 2 and 3: same title + location
        r, sent, n = self.run_once()
        self.assertEqual(len(n.sent), 1)
        self.assertEqual(r.report.skipped_dup, 1)
        self.fetcher.listings["capone"] = [job(1), job(2), job(3), job(4)]  # reposted 2 days later
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-02T20:00:00Z"))
        self.assertEqual(n.sent, [])
        self.fetcher.listings["capone"] = [job(1), job(2), job(3), job(4), job(5, posted="2026-12-09T15:00:00Z")]
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-09T20:00:00Z"))  # 9 days later: new again
        self.assertEqual(len(n.sent), 1)

    def test_sent_in_posting_date_order(self):
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer", posted="2026-11-30T18:00:00Z"),
                                           job(3, "Network Engineer", posted="2026-11-28T09:00:00Z")]
        self.fetcher.listings["acme"] = [job(9), job(10, "SOC Analyst", posted="2026-11-29")]
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Network Engineer", "SOC Analyst", "Data Engineer"])

    def test_failed_send_is_retried_next_run(self):
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        r, sent, n = self.run_once(RecordingNotifier(fail_titles={"Data Engineer"}))
        self.assertEqual(r.report.send_failed, 1)
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])

    def test_location_filter(self):
        cfg_state = self.state
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1), job(2, loc="Bangalore, India"), job(3, "Data Engineer")]
        r = Runner({**CFG, "run_budget_minutes": 0, "location_exclude": ["India"]}, self.boards, cfg_state, http=object(), log=lambda m: None, now=NOW)
        r.fetchers = {"fake": self.fetcher}
        n = RecordingNotifier()
        r.run(notifier=n)
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])

    def test_dry_run_preview_without_seed(self):
        self.fetcher.listings = {"capone": [job(1), job(2, "Data Engineer", posted="2026-11-29T10:00:00Z")], "acme": [job(9, "Accountant")]}
        r, sent, n = self.run_once(dry_run=True, no_seed=True, limit=1)
        self.assertEqual([x.title for x in sent], ["Software Engineer"])  # most recent one
        self.assertEqual(n.sent, [])


class StateTest(unittest.TestCase):
    def test_roundtrip_and_prune(self):
        import os
        import tempfile
        s = State()
        s.mark_seen("greenhouse/x", ["1", "2"], dates.to_datetime("2026-10-01T00:00:00Z"))
        s.mark_seen("greenhouse/x", ["2"], NOW)
        self.assertEqual(s.prune_seen("greenhouse/x", NOW, 30), 1)
        s.record_job("greenhouse/x#2", NOW, title="SWE", first_seen="ignored")
        s.record_job("greenhouse/x#2", dates.to_datetime("2026-12-01T00:00:00Z"), status="notified")
        self.assertEqual(s.jobs["greenhouse/x#2"]["first_seen"], "2026-11-30T20:00:00Z")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "state.json")
            s.save(p)
            t = State.load(p)
        self.assertEqual(t.seen, {"greenhouse/x": {"2": "2026-11-30"}})
        self.assertEqual(t.jobs["greenhouse/x#2"]["status"], "notified")
        self.assertEqual(State.load("/nonexistent/state.json").seen, {})


if __name__ == "__main__":
    unittest.main()
