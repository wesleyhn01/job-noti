"""New-posting detection and delivery: seeding, diffing, errors, unchanged (304) listings, age cutoff,
profiles, dedupe, combined locations, ordering, send failures."""
import copy
import json
import time
from datetime import timedelta
import os
import tempfile
import unittest

from jobnoti import dates
from jobnoti.config import Board, load_config
from jobnoti.extract import make_salary
from jobnoti.http import BoardGone, FetchError, Http
from jobnoti.models import Fetcher, Job, Listing
from jobnoti.notify import NotifyError
from jobnoti.profiles import parse_profiles
from jobnoti.runner import Runner
from jobnoti.state import State

NOW = dates.to_datetime("2026-11-30T20:00:00Z")
# One default profile (every category), and every board read on every run whatever config.yaml schedules.
BASE = {**load_config("config.yaml", None), "schedules": {}}
DESC = "<h3>About the role</h3><p>You will build payment APIs for the card platform in Python on AWS.</p><h3>Requirements</h3><ul><li>3+ years of experience</li></ul>"


def job(i, title="Software Engineer", posted="2026-11-30T15:00:00Z", loc="McLean, VA", **kw):
    kw.setdefault("description_html", DESC)
    return Job(id=str(i), title=title, url=f"https://example.com/jobs/{i}", location=loc, posted_at=posted, **kw)


class FakeFetcher(Fetcher):
    """Serves a scripted listing per board; `detail` fills an exact date, description and pay."""

    name = "fake"

    def __init__(self):
        super().__init__(None)
        self.listings = {}
        self.detail_calls = []

    def list_jobs(self, board, cutoff_days=None, known=None):
        res = self.listings[board]
        if isinstance(res, Exception):
            raise res
        return Listing(copy.deepcopy(res)) if isinstance(res, list) else res

    def detail(self, board, j):
        self.detail_calls.append(j.id)
        j.posted_at = "2026-11-29"
        j.description_html = DESC
        j.salary = make_salary(120000, 150000)
        return j


class Sink:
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
        self.boards = [Board("Capital One", "fake", "capone", "Financial Services"), Board("Acme", "fake", "acme", "Technology")]
        self.state = State()
        self.cfg = {**BASE, "run_budget_minutes": 0}

    def run_once(self, notifier=None, now=NOW, profiles=None, **kw):
        cfg = dict(self.cfg)
        if profiles is not None:
            cfg["profiles"] = parse_profiles({"profiles": profiles}, list(cfg["categories"]))
        r = Runner(cfg, self.boards, self.state, http=Http(), log=lambda m: None, now=now, preview=kw.pop("preview", False))
        r.fetchers = {"fake": self.fetcher}
        notifier = notifier or Sink()
        sent = r.run(notifier=notifier, **kw)
        return r, sent, notifier

    def seed(self, capone=None, acme=None):
        self.fetcher.listings = {"capone": capone or [job(1)], "acme": acme or [job(9)]}
        self.run_once()

    def test_first_run_seeds_silently(self):
        self.fetcher.listings = {"capone": [job(1), job(2)], "acme": [job(3)]}
        r, sent, n = self.run_once()
        self.assertEqual(n.sent, [])
        self.assertEqual(r.report.boards_seeded, 2)
        self.assertEqual(set(self.state.seen["fake/capone"]), {"1", "2"})
        # Even postings from the last hour: a fresh setup has no previous read to catch up on
        self.state = State()
        self.fetcher.listings = {"capone": [job(1, posted="2026-11-30T19:30:00Z")], "acme": [job(3)]}
        r, sent, n = self.run_once()
        self.assertEqual(n.sent, [])

    def test_board_added_later_announces_postings_since_the_previous_read(self):
        self.seed()  # an established setup
        self.boards.append(Board("NewCo", "fake", "newco", "Technology"))
        self.fetcher.listings["newco"] = [
            job(20, "Data Engineer", posted="2026-11-30T19:00:00Z"),      # 1 hour ago: sent
            job(21, "Cloud Engineer", posted="2026-11-30T15:00:00Z"),     # 5 hours ago, before the previous read
            job(22, "Security Engineer", posted="2026-11-30"),            # a bare date cannot tell: silent
            job(23, "Account Executive", posted="2026-11-30T19:30:00Z"),  # new, but no profile wants it
        ]
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])
        self.assertEqual(r.report.boards_seeded, 1)
        self.assertEqual(set(self.state.seen["fake/newco"]), {"20", "21", "22", "23"})
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T21:00:00Z"))
        self.assertEqual(n.sent, [])  # not again

    def test_board_added_later_on_a_schedule(self):
        self.seed()
        self.cfg["schedules"] = {"twice": {"times": ["13:00", "20:00"], "platforms": ["*"]}}
        self.boards.append(Board("NewCo", "fake", "newco", "Technology"))
        # NOW = 3 PM ET; the read before the 1 PM slot was 8 PM ET yesterday (01:00Z)
        self.fetcher.listings["newco"] = [job(30, "Data Engineer", posted="2026-11-30T15:00:00Z"),
                                          job(31, "Cloud Engineer", posted="2026-11-30T00:30:00Z")]
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])

    def test_new_matching_posting_is_sent_once(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Security Engineer"), job(4, "Account Executive")]
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Security Engineer"])
        note = n.sent[0]
        self.assertEqual((note.company, note.category, note.profiles), ("Capital One", "Cybersecurity", ["All jobs"]))
        self.assertEqual(note.posted, "Nov 30, 2026 10:00 AM ET · 5 hours ago")
        self.assertEqual(note.summary, "You will build payment APIs for the card platform in Python on AWS.")
        self.assertEqual(note.requirements, "3+ yrs · Python, AWS")
        rec = self.state.jobs["fake/capone#2"]
        self.assertEqual((rec["status"], rec["posted_at"], rec["profiles"]), ("notified", "2026-11-30T15:00:00Z", ["All jobs"]))
        first_seen = rec["first_seen"]
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T21:00:00Z"))
        self.assertEqual(n.sent, [])
        self.assertEqual(self.state.jobs["fake/capone#2"]["first_seen"], first_seen)

    def test_errors_and_empty_listings_never_close_jobs(self):
        self.seed(capone=[job(1), job(2), job(3)])
        before = dict(self.state.seen["fake/capone"])
        for failure in (FetchError("HTTP 503"), BoardGone("HTTP 404"), []):
            self.fetcher.listings["capone"] = failure
            self.run_once()
            self.assertEqual(self.state.seen["fake/capone"], before)
        self.assertEqual(self.state.boards["fake/capone"]["status"], "suspect")
        self.fetcher.listings["capone"] = [job(1), job(2), job(3)]
        r, sent, n = self.run_once()
        self.assertEqual(n.sent, [])

    def test_unchanged_listing_keeps_ids_fresh(self):
        self.seed(capone=[job(1), job(2)])
        self.fetcher.listings["capone"] = Listing([], unchanged=True)
        later = dates.to_datetime("2026-12-20T20:00:00Z")
        r, sent, n = self.run_once(now=later)
        self.assertEqual(r.report.boards_unchanged, 1)
        self.assertEqual(self.state.seen["fake/capone"], {"1": "2026-12-20", "2": "2026-12-20"})
        # 40 days on, still unchanged: nothing aged out, so nothing is announced again later
        self.run_once(now=dates.to_datetime("2027-01-09T20:00:00Z"))
        self.fetcher.listings["capone"] = [job(1), job(2)]
        r, sent, n = self.run_once(now=dates.to_datetime("2027-01-10T20:00:00Z"))
        self.assertEqual(n.sent, [])

    def test_partial_listings_forget_ids_after_a_longer_window(self):
        old = "2026-11-25T15:00:00Z"
        self.seed(capone=[job(1, posted=old), job(2, posted=old)])
        partial = lambda: Listing([job(1, posted=old)], complete=False)  # noqa: E731  stopped early: 2 not read
        self.fetcher.listings["capone"] = partial()
        self.run_once(now=dates.to_datetime("2026-12-31T20:00:00Z"))  # 31 days: past retention, not past 45
        self.assertEqual(set(self.state.seen["fake/capone"]), {"1", "2"})
        self.fetcher.listings["capone"] = partial()
        later = dates.to_datetime("2027-01-15T20:00:00Z")  # 46 days after 2 was last seen
        self.run_once(now=later)
        self.assertEqual(set(self.state.seen["fake/capone"]), {"1"})
        # If it shows up again it is "new", but far too old to send
        self.fetcher.listings["capone"] = Listing([job(1, posted=old), job(2, posted=old)], complete=False)
        r, sent, n = self.run_once(now=later + timedelta(hours=1))
        self.assertEqual(n.sent, [])

    def test_blocked_listing_is_recorded_as_blocked(self):
        from jobnoti.http import Blocked
        self.seed()
        self.fetcher.listings["capone"] = Blocked("Cloudflare challenge (HTTP 403)")
        self.fetcher.listings["acme"] = FetchError("HTTP 503")
        self.run_once()
        self.assertEqual(self.state.boards["fake/capone"]["status"], "blocked")
        self.assertEqual(self.state.boards["fake/acme"]["status"], "error")

    def test_ids_on_unchanged_pages_stay_seen_and_gone_ones_age_out(self):
        self.seed(capone=[job(1), job(2), job(3)])
        # Lever-style: page with 1 changed (now 1 and 4), page with 2 unchanged, 3 gone from the board
        self.fetcher.listings["capone"] = Listing([job(1), job(4, "SRE", posted="2026-12-20T15:00:00Z")], still_listed=["2"])
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-20T20:00:00Z"))
        self.assertEqual([x.title for x in n.sent], ["SRE"])
        seen = self.state.seen["fake/capone"]
        self.assertEqual((seen["2"], seen["3"]), ("2026-12-20", "2026-11-30"))  # 2 refreshed, 3 not
        self.fetcher.listings["capone"] = Listing([job(1), job(4, "SRE")], still_listed=["2"])
        self.run_once(now=dates.to_datetime("2027-01-05T20:00:00Z"))  # 36 days after 3 was last listed
        self.assertEqual(set(self.state.seen["fake/capone"]), {"1", "2", "4"})

    def test_platform_blocking_the_runner_is_skipped_after_five(self):
        from jobnoti.http import Blocked

        class Blocking(FakeFetcher):
            name = "wd"
            calls = 0
            def list_jobs(self, board, cutoff_days=None, known=None):
                Blocking.calls += 1
                raise Blocked("Cloudflare challenge (HTTP 403)")
        wd = Blocking()
        self.boards = [Board(f"Co {i}", "wd", f"t{i}") for i in range(12)] + self.boards
        self.cfg.update(platform_workers={"wd": 1})  # one at a time, as Workday's own lane would
        self.seed()  # seeds the two fake boards; the wd boards fail
        r = Runner(dict(self.cfg), self.boards, self.state, http=Http(), log=lambda m: None, now=NOW)
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        r.fetchers = {"fake": self.fetcher, "wd": wd}
        Blocking.calls = 0
        sink = Sink()
        r.run(notifier=sink)
        self.assertEqual(Blocking.calls, 5)  # then the other 7 are skipped without a request
        self.assertEqual(r.report.boards_platform_skipped, 7)
        self.assertEqual([n.title for n in sink.sent], ["Data Engineer"])  # other platforms carry on
        skipped = [b for b in self.boards if b.ats == "wd" and self.state.boards[b.key]["status"] != "blocked"]
        self.assertEqual(len(skipped), 7)  # nothing recorded for them: still due next run
        self.assertTrue(all(self.state.last_read(b.key) is None for b in skipped))

    def test_gone_boards_back_off(self):
        self.fetcher.listings = {"capone": BoardGone("HTTP 404"), "acme": [job(9)]}
        hour = lambda h: NOW + timedelta(hours=h)  # noqa: E731
        for h in range(4):  # a 4-hour outage: 4 misses in a row, but too short to give up on the board
            r, sent, n = self.run_once(now=hour(h))
            self.assertEqual(r.report.boards_skipped, 0)
        self.run_once(now=hour(72))  # still 404 three days on: now gone
        r, sent, n = self.run_once(now=hour(73))
        self.assertEqual(r.report.boards_skipped, 1)
        r, sent, n = self.run_once(now=hour(97))  # rechecked daily
        self.assertEqual(r.report.boards_skipped, 0)

    def test_board_that_answers_again_is_not_gone(self):
        self.fetcher.listings = {"capone": BoardGone("HTTP 404"), "acme": [job(9)]}
        self.run_once()
        self.fetcher.listings["capone"] = [job(1)]
        self.run_once(now=NOW + timedelta(hours=1))
        self.assertNotIn("gone_since", self.state.boards["fake/capone"])
        self.fetcher.listings["capone"] = BoardGone("HTTP 404")
        for h in (2, 3, 4, 74):
            self.run_once(now=NOW + timedelta(hours=h))
        self.assertEqual(self.state.boards["fake/capone"]["gone_since"], "2026-11-30T22:00:00Z")  # the new streak

    def test_old_postings_skipped_and_fallback_to_first_seen(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, posted="2026-11-10T12:00:00Z"), job(3, posted=None)]
        r, sent, n = self.run_once()
        self.assertEqual([x.url for x in n.sent], ["https://example.com/jobs/3"])
        self.assertEqual(r.report.skipped_old, 1)
        self.assertEqual(n.sent[0].posted, "Nov 30, 2026 3:00 PM ET · 1 minute ago")  # no date: first seen (now)

    def test_details_only_when_some_profile_may_want_it(self):
        self.seed(capone=[job(1, needs_detail=True)])
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True),
                                           job(3, "Account Executive", needs_detail=True),
                                           job(4, "Data Engineer", loc="Austin, TX", needs_detail=True)]
        r, sent, n = self.run_once(profiles=[{"name": "VA", "locations": ["VA"]}])
        self.assertEqual(self.fetcher.detail_calls, ["2"])  # 3: title, 4: location, rejected from the listing
        self.assertEqual(n.sent[0].posted, "Nov 29, 2026 · 1 day ago")  # detail gave a bare date
        self.assertEqual(n.sent[0].salary, "$120k–$150k/yr")

    def test_profiles_share_one_message(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Senior Software Engineer", description_html=DESC + "<p>$130,000 - $160,000 per year</p>"),
                                           job(3, "Data Engineer", loc="Austin, TX", description_html=DESC + "<p>Salary: $90,000 - $100,000</p>"),
                                           job(4, "IT Support Specialist", loc="Reston, VA", description_html=DESC + "<p>$25/hr</p>")]
        os.environ["P2_IDS"] = "222"
        try:
            r, sent, n = self.run_once(profiles=[
                {"name": "Virginia SWE", "categories": ["Software"], "title_include": ["software (engineer|developer)"], "locations": ["VA"], "mention": ["111"]},
                {"name": "Tech 115K+", "min_salary": "115k", "unknown_salary": "exclude", "mention": ["$P2_IDS"]},
            ])
        finally:
            del os.environ["P2_IDS"]
        self.assertEqual([(x.title, x.profiles, x.mentions) for x in n.sent],
                         [("Senior Software Engineer", ["Virginia SWE", "Tech 115K+"], ["111", "222"])])
        self.assertEqual(r.report.matched["Tech 115K+"], 1)
        self.assertEqual(r.report.rejected["Tech 115K+"]["salary"], 2)  # $90-100k, and $25/hr = $52k
        # Data Engineer and IT Support miss Virginia SWE's title rule at the listing stage, where title misses
        # (the bulk of every listing) are not counted; they are not counted again at the final stage either.
        self.assertEqual(r.report.rejected["Virginia SWE"]["title"], 0)

    def test_each_rejection_counted_once(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, loc="Austin, TX", description_html=DESC + "<p>$130,000 - $150,000</p>")]
        r, sent, n = self.run_once(profiles=[{"name": "VA", "locations": ["VA"]}, {"name": "Pay", "min_salary": "115k"}])
        self.assertEqual([x.profiles for x in n.sent], [["Pay"]])
        self.assertEqual(dict(r.report.rejected["VA"]), {"location": 1})  # was 2: listing stage + final stage

    def test_same_role_in_several_cities_is_one_message(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer", loc="New York, NY", posted="2026-11-30T16:00:00Z"),
                                           job(3, "Data Engineer", loc="Plano, TX", posted="2026-11-30T15:00:00Z"),
                                           job(4, "Data Engineer", loc="McLean, VA", posted="2026-11-30T17:00:00Z")]
        r, sent, n = self.run_once()
        self.assertEqual(len(n.sent), 1)
        m = n.sent[0]
        self.assertEqual(m.location, "Plano, TX")  # the earliest is the main one
        self.assertEqual(m.also, [("New York, NY", "https://example.com/jobs/2"), ("McLean, VA", "https://example.com/jobs/4")])
        self.assertIn("[New York, NY](https://example.com/jobs/2)", {f["name"]: f["value"] for f in m.embed()["fields"]}["🌎 Also in"])
        self.assertTrue(all(self.state.jobs[f"fake/capone#{i}"]["status"] == "notified" for i in (2, 3, 4)))
        self.cfg["combine_locations"] = False
        self.fetcher.listings["acme"] = [job(9), job(10, "SRE", loc="A, NY"), job(11, "SRE", loc="B, NY")]
        r, sent, n = self.run_once()
        self.assertEqual(len(n.sent), 2)

    def test_duplicate_company_title_location_within_30_days(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2), job(3)]  # 2 and 3: same title + location
        r, sent, n = self.run_once()
        self.assertEqual((len(n.sent), r.report.skipped_dup), (1, 1))
        self.fetcher.listings["capone"] = [job(1), job(2), job(3), job(4)]  # reposted 2 days later
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-02T20:00:00Z"))
        self.assertEqual(n.sent, [])
        self.fetcher.listings["capone"] = [job(1), job(2), job(3), job(4), job(5, posted="2026-12-20T15:00:00Z")]
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-20T20:00:00Z"))  # reposted 3 weeks later
        self.assertEqual(n.sent, [])
        self.fetcher.listings["capone"] = [job(1), job(2), job(3), job(4), job(5), job(6, posted="2027-01-01T15:00:00Z")]
        r, sent, n = self.run_once(now=dates.to_datetime("2027-01-01T20:00:00Z"))  # 32 days on: a new opening
        self.assertEqual(len(n.sent), 1)

    def test_sent_in_posting_date_order(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer", posted="2026-11-30T18:00:00Z"),
                                           job(3, "Network Engineer", posted="2026-11-28T09:00:00Z")]
        self.fetcher.listings["acme"] = [job(9), job(10, "SOC Analyst", posted="2026-11-29")]
        r, sent, n = self.run_once()
        titles = [x.title for x in n.sent]
        self.assertEqual(sorted(titles), ["Data Engineer", "Network Engineer", "SOC Analyst"])
        # Each board is sent as soon as it is read: oldest first within the board, boards in any order.
        self.assertLess(titles.index("Network Engineer"), titles.index("Data Engineer"))

    def test_failed_send_is_retried_next_run(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        r, sent, n = self.run_once(Sink(fail_titles={"Data Engineer"}))
        self.assertEqual(r.report.send_failed, 1)
        r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])

    def reload_state(self):
        """Round-trip the state through its JSON file, as between two workflow runs."""
        with tempfile.TemporaryDirectory() as d:
            self.state.save(os.path.join(d, "state.json"))
            self.state = State.load(os.path.join(d, "state.json"))

    def test_failed_send_survives_an_unchanged_listing(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        self.run_once(Sink(fail_titles={"Data Engineer"}))
        self.assertIn("fake/capone#2", self.state.outbox)
        self.assertIn("2", self.state.seen["fake/capone"])  # stays seen: the outbox owns the retry
        self.reload_state()
        self.fetcher.listings["capone"] = Listing([], unchanged=True)  # HTTP 304 on the next run
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T21:00:00Z"))
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])
        self.assertEqual(n.sent[0].posted, "Nov 30, 2026 10:00 AM ET · 6 hours ago")  # re-rendered, not stale
        self.assertEqual(self.state.outbox, {})
        self.assertEqual(self.state.jobs["fake/capone#2"]["status"], "notified")
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T22:00:00Z"))
        self.assertEqual(n.sent, [])

    def test_queued_message_blocks_a_duplicate_repost(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        self.run_once(Sink(fail_titles={"Data Engineer"}))
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer"), job(3, "Data Engineer")]  # reposted
        r, sent, n = self.run_once()
        self.assertEqual([x.url for x in n.sent], ["https://example.com/jobs/2"])
        self.assertEqual(r.report.skipped_dup, 1)

    def test_send_retries_stop(self):
        self.seed()
        self.cfg["send_retries"] = 2
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        down = Sink(fail_titles={"Data Engineer"})
        self.run_once(down)
        self.assertEqual(self.state.outbox["fake/capone#2"]["attempts"], 1)
        self.run_once(down)
        self.assertEqual(self.state.outbox, {})
        self.assertEqual(self.state.jobs["fake/capone#2"]["status"], "send_failed")

    def test_message_discord_rejects_is_not_retried(self):
        class Rejecting(Sink):
            def send(self, n):
                raise NotifyError("Discord answered HTTP 400", permanent=True)
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        self.run_once(Rejecting())
        self.assertEqual(self.state.outbox, {})
        self.assertEqual(self.state.jobs["fake/capone#2"]["status"], "send_failed")

    def test_queued_message_dropped_when_too_old(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        self.run_once(Sink(fail_titles={"Data Engineer"}))
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-16T20:00:00Z"))
        self.assertEqual(n.sent, [])
        self.assertEqual(self.state.outbox, {})

    def test_discord_down_queues_the_rest_untried(self):
        class Down(Sink):
            calls = 0
            def send(self, n):
                Down.calls += 1
                raise NotifyError("HTTP 503")
        self.seed()
        self.fetcher.listings["capone"] = [job(1)] + [job(i, t) for i, t in
                                                      enumerate(["Data Engineer", "SRE", "Network Engineer", "SOC Analyst", "QA Engineer"], 2)]
        self.run_once(Down())
        self.assertEqual(Down.calls, 3)
        self.assertEqual(len(self.state.outbox), 5)
        self.assertEqual(sorted(e["attempts"] for e in self.state.outbox.values()), [0, 0, 1, 1, 1])
        r, sent, n = self.run_once()
        self.assertEqual(len(n.sent), 5)

    def failing_detail(self, error):
        def detail(board, j):
            self.fetcher.detail_calls.append(j.id)
            raise error
        return detail

    def test_failed_detail_is_retried_not_filtered(self):
        profiles = [{"name": "pay", "min_salary": "100k", "unknown_salary": "exclude"}]
        self.seed(capone=[job(1, needs_detail=True)])
        working = self.fetcher.detail
        self.fetcher.detail = self.failing_detail(FetchError("ReadTimeout"))
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True, description_html=None)]
        r, sent, n = self.run_once(profiles=profiles)
        self.assertEqual(n.sent, [])
        self.assertEqual(r.report.detail_queued, 1)
        self.assertEqual(self.state.jobs["fake/capone#2"]["status"], "detail_retry")
        self.reload_state()
        self.fetcher.detail = working
        self.fetcher.listings["capone"] = Listing([], unchanged=True)
        r, sent, n = self.run_once(profiles=profiles, now=dates.to_datetime("2026-11-30T21:00:00Z"))
        self.assertEqual([(x.title, x.salary) for x in n.sent], [("Software Engineer", "$120k–$150k/yr")])
        self.assertEqual(self.state.pending, {})

    def test_detail_gives_up_after_retries_and_uses_listing(self):
        self.seed(capone=[job(1, needs_detail=True)])
        self.fetcher.detail = self.failing_detail(FetchError("HTTP 503"))
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True)]
        for _ in range(2):
            r, sent, n = self.run_once()
            self.assertEqual(n.sent, [])
        r, sent, n = self.run_once()  # third failure: alert from the listing data
        self.assertEqual([x.title for x in n.sent], ["Software Engineer"])
        self.assertEqual(self.fetcher.detail_calls, ["2", "2", "2"])
        self.assertEqual(self.state.pending, {})

    def test_tracks_boards_that_list_nothing_or_nothing_matching(self):
        self.fetcher.listings = {"capone": [job(1)], "acme": [job(9, title="Pastry Chef")]}
        self.run_once()
        acme, capone = self.state.boards["fake/acme"], self.state.boards["fake/capone"]
        self.assertEqual(acme["no_match_since"], dates.iso(NOW))
        self.assertNotIn("no_match_since", capone)
        later = NOW + timedelta(days=1)
        self.fetcher.listings = {"capone": [], "acme": [job(9, title="Pastry Chef"), job(10)]}
        self.run_once(now=later)
        self.assertNotIn("no_match_since", acme)  # a matching title appeared
        self.assertEqual(capone["empty_since"], dates.iso(later))  # had 1: an empty listing is not "suspect" below 3
        # A partial listing without a match proves nothing; with one, it clears the flag
        self.fetcher.listings = {"capone": [job(1)], "acme": Listing([job(11, title="Baker")], complete=False)}
        self.run_once(now=later + timedelta(days=1))
        self.assertNotIn("no_match_since", acme)
        self.assertNotIn("empty_since", capone)

    def test_posting_closed_since_listed_is_dropped_not_sent(self):
        from jobnoti.http import PostingGone
        self.seed(capone=[job(1, needs_detail=True)])
        self.fetcher.detail = self.failing_detail(PostingGone("workday: posting HTTP 404"))
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True)]
        r, sent, n = self.run_once()
        self.assertEqual(n.sent, [])
        self.assertEqual(r.report.closed, 1)
        self.assertEqual(r.report.detail_queued, 0)  # not retried: a closed posting does not come back
        self.assertEqual(self.state.pending, {})
        self.assertEqual(self.state.jobs["fake/capone#2"]["status"], "closed")
        r, sent, n = self.run_once()  # still listed (stale listing): already seen, never sent
        self.assertEqual(n.sent, [])
        self.assertEqual(self.fetcher.detail_calls, ["2"])

    def test_running_out_of_time_does_not_use_a_detail_attempt(self):
        from jobnoti.http import BudgetExhausted
        self.seed(capone=[job(1, needs_detail=True)])
        working = self.fetcher.detail
        self.fetcher.detail = self.failing_detail(BudgetExhausted("run time budget used up"))
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True)]
        for _ in range(4):
            self.run_once()
        self.assertEqual(self.state.pending["fake/capone#2"]["attempts"], 0)
        self.fetcher.detail = working
        r, sent, n = self.run_once()
        self.assertEqual([x.salary for x in n.sent], ["$120k–$150k/yr"])

    def test_exact_and_date_only_posting_times(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer"), job(3, "SRE", posted="2026-11-29")]
        r, sent, n = self.run_once()
        by = {x.title: x for x in n.sent}
        self.assertTrue(by["Data Engineer"].posted_exact)
        self.assertFalse(by["SRE"].posted_exact)

    def test_one_bad_posting_does_not_stop_the_run(self):
        from unittest import mock
        import jobnoti.runner as runner_mod
        real_summarize, real_detect = runner_mod.summarize, runner_mod.detect_workplace

        def summarize(html, company, limit):
            if html and "BOOM" in html:
                raise ValueError("odd description")
            return real_summarize(html, company, limit)

        def detect(title, location, text=""):
            if location == "BOOM":
                raise KeyError("odd location")
            return real_detect(title, location, text)

        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer", description_html="<p>BOOM</p>"),
                                           job(3, "SRE", loc="BOOM"), job(4, "Network Engineer")]
        with mock.patch.object(runner_mod, "summarize", summarize), mock.patch.object(runner_mod, "detect_workplace", detect):
            r, sent, n = self.run_once()
        self.assertEqual([x.title for x in n.sent], ["Network Engineer"])
        self.assertEqual(r.report.posting_errors, 2)
        self.assertEqual(self.state.jobs["fake/capone#2"]["status"], "error")

    def test_unreadable_queue_entries_are_dropped(self):
        self.seed()
        self.state.outbox["fake/capone#7"] = {"note": {"bogus": 1}, "members": []}
        self.state.pending["fake/capone#8"] = {"board": "fake/capone", "job": {"no": "id"}}
        r, sent, n = self.run_once()
        self.assertEqual((self.state.outbox, self.state.pending), ({}, {}))
        self.assertEqual(r.report.posting_errors, 2)

    def test_slow_platform_does_not_hold_up_the_others(self):
        """Throttled platforms have their own lane, and each board's alerts go out as soon as it is read."""
        import threading
        release = threading.Event()
        events = []

        class Slow(FakeFetcher):
            name = "slow"
            def list_jobs(self, board, cutoff_days=None, known=None):
                events.append(f"slow {board} started")
                release.wait(5)  # held until the fast board's alert has gone out
                return super().list_jobs(board, cutoff_days, known)

        class Signal(Sink):
            def send(self, n):
                events.append(f"sent {n.title}")
                super().send(n)
                release.set()

        slow = Slow()
        slow.listings = {f"s{i}": [job(i)] for i in range(4)}
        self.boards = [Board(f"Slow {i}", "slow", f"s{i}") for i in range(4)] + self.boards
        # A 0.2 s batch window: the alert must still go out while the slow lane is blocked, which needs the
        # run to wake on the window's timer, not only when a task finishes.
        self.cfg.update(workers=1, platform_workers={"slow": 1}, batch_seconds=0.2)
        for b in self.boards:  # seeded, and the slow boards were read longest ago (so come first)
            self.state.board(b.key).update(seeded_at="2026-11-01T00:00:00Z",
                                           last_checked="2026-11-01T00:00:00Z" if b.ats == "slow" else "2026-11-30T19:00:00Z")
        for key, ids in {"slow/s0": ["0"], "slow/s1": ["1"], "slow/s2": ["2"], "slow/s3": ["3"], "fake/capone": ["1"], "fake/acme": ["9"]}.items():
            self.state.mark_seen(key, ids, NOW)
        self.fetcher.listings = {"capone": [job(1), job(2, "Data Engineer")], "acme": [job(9)]}
        r = Runner(dict(self.cfg), self.boards, self.state, http=Http(), log=lambda m: None, now=NOW)
        r.fetchers = {"fake": self.fetcher, "slow": slow}
        sent = r.run(notifier=Signal())
        self.assertEqual([n.title for n in sent], ["Data Engineer"])
        self.assertLess(events.index("sent Data Engineer"), events.index("slow s1 started"))  # before slow lane finished
        self.assertTrue(release.is_set())

    def quick_setup(self):
        self.cfg["schedules"] = {"twice_daily": {"times": ["13:00", "20:00"], "platforms": ["fake"], "quick_check": ["fake"]}}
        self.fetcher.supports_quick = True
        self.fetcher.quick_calls = []
        real = self.fetcher.list_jobs

        def list_jobs(board, cutoff_days=None, known=None, quick=False):
            if quick:
                self.fetcher.quick_calls.append(board)
            return real(board, cutoff_days, known)
        self.fetcher.list_jobs = list_jobs
        self.seed()  # 20:00 UTC = 3 PM ET: read on the 1 PM slot

    def test_quick_check_between_scheduled_reads(self):
        self.quick_setup()
        last_checked = self.state.boards["fake/capone"]["last_checked"]
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer")]
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T21:00:00Z"))  # 4 PM ET: not due
        self.assertEqual(sorted(self.fetcher.quick_calls), ["acme", "capone"])
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])
        self.assertEqual((r.report.boards_not_due, r.report.boards_quick), (2, 2))
        self.assertEqual(self.state.boards["fake/capone"]["last_checked"], last_checked)  # still due at 8 PM
        self.assertEqual(self.state.boards["fake/capone"]["last_quick"], "2026-11-30T21:00:00Z")
        self.fetcher.quick_calls.clear()
        r, sent, n = self.run_once(now=dates.to_datetime("2026-12-01T01:30:00Z"))  # 8:30 PM ET: the full read
        self.assertEqual((self.fetcher.quick_calls, r.report.boards_ok), ([], 2))
        self.assertEqual(n.sent, [])  # nothing announced twice

    def test_blocked_quick_checks_stop_and_never_mark_the_board(self):
        from jobnoti.http import Blocked
        self.quick_setup()
        self.fetcher.listings["capone"] = Blocked("Cloudflare challenge")
        self.fetcher.listings["acme"] = Blocked("Cloudflare challenge")
        r, sent, n = self.run_once(now=dates.to_datetime("2026-11-30T21:00:00Z"))
        self.assertEqual(len(self.fetcher.quick_calls), 1)  # the second check is skipped
        self.assertEqual(r.report.quick_errors, 1)
        self.assertEqual({b["status"] for b in self.state.boards.values()}, {"ok"})
        self.assertEqual(r.report.boards_error, [])

    class Killed(BaseException):
        """The job being killed (timeout, crash): nothing in the runner may catch it."""

    def run_with_checkpoints(self, notifier, now=NOW):
        snapshots = []
        cfg = {**self.cfg, "checkpoint_seconds": 0}
        r = Runner(cfg, self.boards, self.state, http=Http(), log=lambda m: None, now=now,
                   checkpoint=lambda: snapshots.append(json.dumps(self.state.to_dict())))
        r.fetchers = {"fake": self.fetcher}
        try:
            r.run(notifier=notifier)
        except self.Killed:
            pass
        return snapshots

    def test_killed_during_detail_fetch_resumes_from_checkpoint(self):
        self.seed(capone=[job(1, needs_detail=True)])
        working = self.fetcher.detail

        def dies(board, j):
            raise self.Killed()
        self.fetcher.detail = dies
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, "Data Engineer", needs_detail=True)]
        snapshots = self.run_with_checkpoints(Sink())
        self.assertTrue(snapshots)
        self.state = State(json.loads(snapshots[-1]))  # what the workflow saves after the kill
        self.assertIn("2", self.state.seen["fake/capone"])  # seen, but kept as pending: not lost
        self.assertIn("fake/capone#2", self.state.pending)
        self.fetcher.detail = working
        r, sent, n = self.run_once(now=NOW + timedelta(hours=1))
        self.assertEqual([x.title for x in n.sent], ["Data Engineer"])
        self.assertEqual(self.state.pending, {})

    def test_killed_between_sends_resumes_without_resending(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer", posted="2026-11-30T12:00:00Z"),
                                           job(3, "SRE", posted="2026-11-30T13:00:00Z"),
                                           job(4, "Network Engineer", posted="2026-11-30T14:00:00Z")]
        test = self

        class DiesOnSecond(Sink):
            def send(self, n):
                if len(self.sent) == 1:
                    raise test.Killed()
                super().send(n)
        first = DiesOnSecond()
        snapshots = self.run_with_checkpoints(first)
        self.assertEqual([x.title for x in first.sent], ["Data Engineer"])
        self.state = State(json.loads(snapshots[-1]))
        self.assertEqual(sorted(e["note"]["title"] for e in self.state.outbox.values()), ["Network Engineer", "SRE"])
        r, sent, n = self.run_once(now=NOW + timedelta(hours=1))
        self.assertEqual([x.title for x in n.sent], ["SRE", "Network Engineer"])  # Data Engineer not sent again

    def test_out_of_time_postings_wait_without_a_request(self):
        self.seed(capone=[job(1, needs_detail=True)])
        self.fetcher.listings["capone"] = [job(1, needs_detail=True), job(2, needs_detail=True), job(3, "SRE")]
        cfg = dict(self.cfg)
        r = Runner(cfg, self.boards, self.state, http=Http(), log=lambda m: None, now=NOW)
        r.fetchers = {"fake": self.fetcher}
        real_list = r._list

        def list_then_expire(b, quick=False):
            res = real_list(b, quick)
            r.http.deadline = time.monotonic() - 1  # time runs out once the listings are in
            return res
        r._list = list_then_expire
        sink = Sink()
        r.run(notifier=sink)
        self.assertEqual(self.fetcher.detail_calls, [])
        self.assertEqual([x.title for x in sink.sent], ["SRE"])  # needed no detail page
        self.assertEqual(self.state.pending["fake/capone#2"]["attempts"], 0)

    def test_saved_workday_paths_migrate_without_announcing_again(self):
        from jobnoti.ats.workday import Workday

        class FakeWorkday(FakeFetcher):
            migrate_id = Workday.migrate_id
        wd = FakeWorkday()
        old1, old2 = "/job/McLean-VA/Software-Engineer_R100001-1", "/job/Reston-VA/Data-Engineer_R100002-1"
        self.boards = [Board("Capital One", "workday", "cap")]
        self.state.mark_seen("workday/cap", [old1, old2], NOW)
        self.state.board("workday/cap").update(seeded_at="2026-11-01T00:00:00Z", status="ok")
        self.state.record_job(f"workday/cap#{old2}", NOW, title="Data Engineer")
        first_seen = self.state.jobs[f"workday/cap#{old2}"]["first_seen"]
        # the title of R100001 was edited since: a path id would have made it new
        wd.listings = {"cap": [job("R100001-1", "Senior Software Engineer"), job("R100002-1", "Data Engineer"),
                               job("R100003-1", "SRE")]}
        r = Runner(dict(self.cfg), self.boards, self.state, http=Http(), log=lambda m: None, now=NOW)
        r.fetchers = {"workday": wd}
        sink = Sink()
        r.run(notifier=sink)
        self.assertEqual([x.title for x in sink.sent], ["SRE"])
        self.assertEqual(set(self.state.seen["workday/cap"]), {"R100001-1", "R100002-1", "R100003-1"})
        self.assertEqual(self.state.jobs["workday/cap#R100002-1"]["first_seen"], first_seen)

    class BatchSink:
        """A notifier that, like DiscordWebhook, sends several cards as one message."""
        def __init__(self, reject_titles=(), down=False):
            self.messages, self.reject, self.down = [], set(reject_titles), down

        def send_batch(self, notes):
            if self.down:
                raise NotifyError("HTTP 503")
            if any(n.title in self.reject for n in notes):
                raise NotifyError("HTTP 400 Invalid Form Body", permanent=True)
            self.messages.append([n.title for n in notes])

        def send(self, n):
            self.send_batch([n])

    def test_alerts_found_together_go_out_as_one_message(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer"), job(3, "SRE", loc="Plano, TX")]
        self.fetcher.listings["acme"] = [job(9), job(10, "SOC Analyst")]
        sink = self.BatchSink()
        self.run_once(sink)  # the run ends within batch_seconds: one flush at the end
        self.assertEqual(len(sink.messages), 1)
        self.assertEqual(sorted(sink.messages[0]), ["Data Engineer", "SOC Analyst", "SRE"])
        self.assertEqual(self.state.outbox, {})

    def test_more_than_ten_cards_split_and_batching_can_be_turned_off(self):
        self.seed()
        titles = [f"Software Engineer {i}" for i in range(12)]
        self.fetcher.listings["capone"] = [job(1)] + [job(i + 100, t, loc=f"City {i}, VA") for i, t in enumerate(titles)]
        sink = self.BatchSink()
        self.run_once(sink)
        self.assertEqual([len(m) for m in sink.messages], [10, 2])
        # batching off: one message per card
        self.state, self.cfg["batch_alerts"] = State(), False
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer"), job(3, "SRE")]
        sink = self.BatchSink()
        self.run_once(sink)
        self.assertEqual([len(m) for m in sink.messages], [1, 1])

    def test_rejected_batch_is_retried_card_by_card(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer"), job(3, "SRE"), job(4, "Network Engineer")]
        sink = self.BatchSink(reject_titles={"SRE"})
        r, sent, n = self.run_once(sink)
        self.assertEqual(sorted(t for m in sink.messages for t in m), ["Data Engineer", "Network Engineer"])
        self.assertEqual(self.state.jobs["fake/capone#3"]["status"], "send_failed")  # only the bad card is dropped
        self.assertEqual(self.state.outbox, {})

    def test_failed_batch_is_queued_and_resent_together(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2, "Data Engineer"), job(3, "SRE")]
        self.run_once(self.BatchSink(down=True))
        self.assertEqual(len(self.state.outbox), 2)
        sink = self.BatchSink()
        self.run_once(sink, now=NOW + timedelta(hours=1))
        self.assertEqual([sorted(m) for m in sink.messages], [["Data Engineer", "SRE"]])

    def test_card_colour_source_and_found_time(self):
        self.seed()
        self.fetcher.listings["capone"] = [
            job(1), job(2, "Data Engineer", description_html=DESC + "<p>Salary: $160,000 - $180,000</p>"),
            job(3, "SRE", description_html=DESC + "<p>Salary: $120,000 - $130,000</p>"),
            job(4, "Network Engineer", description_html=DESC + "<p>$40/hr</p>"),
            job(5, "QA Engineer")]
        r, sent, n = self.run_once()
        by = {x.title: x for x in n.sent}
        self.assertEqual({t: hex(x.color) for t, x in by.items()},
                         {"Data Engineer": "0x22c55e", "SRE": "0x3b82f6", "Network Engineer": "0xf59e0b", "QA Engineer": "0x6b7280"})
        self.assertEqual((by["SRE"].source, by["SRE"].found, by["SRE"].layout), ("Fake", "Nov 30, 3:00 PM ET", "fields"))
        self.cfg["color_by"] = "category"
        self.fetcher.listings["capone"] = [job(1), job(2), job(3), job(4), job(5), job(6, "SOC Analyst")]
        r, sent, n = self.run_once(now=NOW + timedelta(hours=1))
        self.assertIsNone(n.sent[0].color)

    def test_preview_without_state(self):
        self.fetcher.listings = {"capone": [job(1), job(2, "Data Engineer", posted="2026-11-29T10:00:00Z"), job(3, posted=None)],
                                 "acme": [job(9, "Accountant")]}
        r, sent, n = self.run_once(dry_run=True, preview=True, limit=1)
        self.assertEqual([x.title for x in sent], ["Software Engineer"])  # the most recent; undated job 3 left out
        self.assertEqual(n.sent, [])


class StateTest(unittest.TestCase):
    def test_roundtrip_and_prune(self):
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
