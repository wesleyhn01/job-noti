"""Twice-daily schedules, request pacing, out-of-time deferral, and discovery caches."""
import unittest
from datetime import timedelta
from zoneinfo import ZoneInfo

from jobnoti import dates
from jobnoti.ats import make_fetchers
from jobnoti.config import DEFAULTS, Board, load_config
from jobnoti.http import BudgetExhausted, Http
from jobnoti.models import Fetcher, Job, Listing
from jobnoti.runner import Runner
from jobnoti.schedule import Scheduler, last_slot, parse_times
from jobnoti.state import State

from helpers import FakeHttp, fixture_json

ET = ZoneInfo("America/New_York")
# Fixed 9 AM / 5 PM schedule so these tests do not depend on the times chosen in config.yaml.
CFG = {**load_config("config.yaml", None), "schedules": {"twice_daily": {"times": ["09:00", "17:00"], "platforms": ["workday", "eightfold", "workable"]}}}
T = dates.to_datetime


class SlotTest(unittest.TestCase):
    times = parse_times(["09:00", "17:00"])

    def slot(self, now):
        return dates.iso(last_slot(T(now), self.times, ET))

    def test_winter_est(self):
        self.assertEqual(self.slot("2026-12-01T13:59:00Z"), "2026-11-30T22:00:00Z")  # 8:59 AM EST -> yesterday 5 PM
        self.assertEqual(self.slot("2026-12-01T14:00:00Z"), "2026-12-01T14:00:00Z")  # 9:00 AM EST
        self.assertEqual(self.slot("2026-12-01T22:30:00Z"), "2026-12-01T22:00:00Z")  # 5:30 PM EST

    def test_summer_edt(self):
        self.assertEqual(self.slot("2026-07-01T13:17:00Z"), "2026-07-01T13:00:00Z")  # 9:17 AM EDT
        self.assertEqual(self.slot("2026-07-01T12:17:00Z"), "2026-06-30T21:00:00Z")  # 8:17 AM EDT

    def test_dst_switch_days(self):
        self.assertEqual(self.slot("2026-03-08T13:30:00Z"), "2026-03-08T13:00:00Z")  # spring forward day, 9:30 EDT
        self.assertEqual(self.slot("2026-11-01T14:30:00Z"), "2026-11-01T14:00:00Z")  # fall back day, 9:30 EST


class DueTest(unittest.TestCase):
    def setUp(self):
        self.s = Scheduler(CFG)
        self.wd = Board("Capital One", "workday", "capitalone.wd12.myworkdayjobs.com")
        self.gh = Board("Discord", "greenhouse", "discord")

    def test_platform_schedules(self):
        for ats in ("workday", "eightfold", "workable"):
            self.assertEqual(self.s.schedule_of(Board("x", ats, "y")), "twice_daily")
        self.assertEqual(self.s.schedule_of(self.gh), "every_run")

    def test_hourly_runs_through_a_day(self):
        """Simulate the :17 hourly runs on a winter day: Workday is read at 9:17 and 17:17 only."""
        last, fetched_at = "2026-11-30T22:17:00Z", []  # last read at 5:17 PM the day before
        for hour_utc in range(0, 24):
            now = T(f"2026-12-01T{hour_utc:02d}:17:00Z")
            if self.s.is_due(self.wd, last, now):
                last = dates.iso(now)
                fetched_at.append(now.astimezone(ET).strftime("%H:%M"))
        self.assertEqual(fetched_at, ["09:17", "17:17"])

    def test_skipped_github_run_is_caught_up(self):
        last = "2026-11-30T22:17:00Z"  # read at 5:17 PM yesterday
        self.assertFalse(self.s.is_due(self.wd, last, T("2026-12-01T13:17:00Z")))  # 8:17 AM
        # the 9:17 run never happened; the 10:17 run picks the board up
        self.assertTrue(self.s.is_due(self.wd, last, T("2026-12-01T15:17:00Z")))

    def test_every_run_and_never_checked(self):
        self.assertTrue(self.s.is_due(self.gh, "2026-12-01T15:17:00Z", T("2026-12-01T15:18:00Z")))
        self.assertTrue(self.s.is_due(self.wd, None, T("2026-12-01T03:00:00Z")))  # new board: read now (seeding)

    def test_board_override(self):
        b = Board("Cisco", "workday", "cisco.wd5.myworkdayjobs.com", schedule="every_run")
        self.assertEqual(self.s.schedule_of(b), "every_run")
        b = Board("Acme", "greenhouse", "acme", schedule="twice_daily")
        self.assertEqual(self.s.schedule_of(b), "twice_daily")


class WildcardTest(unittest.TestCase):
    def test_star_covers_every_platform_not_listed_elsewhere(self):
        cfg = {**CFG, "schedules": {"twice_daily": {"times": ["13:00", "20:00"], "platforms": ["*"], "quick_check": ["*"]},
                                    "hourly": {"times": ["00:00"], "platforms": ["lever"]}}}
        s = Scheduler(cfg)
        for ats in ("greenhouse", "workday", "ashby"):
            self.assertEqual(s.schedule_of(Board("x", ats, "y")), "twice_daily")
            self.assertTrue(s.wants_quick_check(Board("x", ats, "y")))
        self.assertEqual(s.schedule_of(Board("x", "lever", "y")), "hourly")
        self.assertEqual(s.schedule_of(Board("x", "ashby", "y", schedule="every_run")), "every_run")

    def test_github_hosted_crons_read_slow_twice_and_fast_every_run_all_year(self):
        """GitHub-hosted: the read cron fires at both UTC hours of each ET time. Slow platforms are read
        once per slot, fast ones on all 4 runs; no quick checks (minutes)."""
        import os
        import yaml
        with open(".github/workflows/job-alerts.yml", encoding="utf-8") as f:
            crons = [c["cron"] for c in yaml.safe_load(f)[True]["schedule"]]
        hosted = [c for c in crons if c.split()[1] != "*"][0]
        minute, hours = hosted.split()[:2]
        os.environ["JOBNOTI_RUNNER"] = "github-hosted"
        try:
            s = Scheduler(load_config("config.yaml", None))
            self.assertFalse(s.wants_quick_check(Board("x", "workday", "y")))
        finally:
            del os.environ["JOBNOTI_RUNNER"]
        self.assertTrue(Scheduler(load_config("config.yaml", None)).wants_quick_check(Board("x", "workday", "y")))
        for ats, expected in (("workday", ["13:17", "20:17"]), ("greenhouse", None)):
            b = Board("x", ats, "y")
            for day in ("2026-12-01", "2026-07-01"):
                last, read_at = f"{day}T03:00:00Z", []  # read the previous evening
                runs = sorted(T(f"{day}T{int(h):02d}:{minute}:00Z") + (timedelta(days=1) if int(h) < 12 else timedelta())
                              for h in hours.split(","))
                for now in runs:
                    if s.is_due(b, last, now):
                        last = dates.iso(now)
                        read_at.append(now.astimezone(ET).strftime("%H:%M"))
                self.assertEqual(read_at, expected or [r.astimezone(ET).strftime("%H:%M") for r in runs], f"{ats} {day}")

    def test_self_hosted_hourly_cron(self):
        import yaml
        with open(".github/workflows/job-alerts.yml", encoding="utf-8") as f:
            crons = [c["cron"] for c in yaml.safe_load(f)[True]["schedule"]]
        self.assertIn("17 * * * *", crons)


class ScriptedFetcher(Fetcher):
    def __init__(self, results):
        super().__init__(None)
        self.results, self.calls = results, []

    def list_jobs(self, board, cutoff_days=None, known=None):
        self.calls.append(board)
        r = self.results[board]
        if isinstance(r, Exception):
            raise r
        return Listing([Job(id=str(i), title="Software Engineer", url=f"https://x/{i}") for i in r])


class RunnerScheduleTest(unittest.TestCase):
    def make(self, boards, state, fetchers, now):
        r = Runner({**CFG, "run_budget_minutes": 0}, boards, state, http=Http(), log=lambda m: None, now=T(now))
        r.fetchers = fetchers
        return r

    def test_slow_platform_read_twice_a_day_fast_every_run(self):
        wd = ScriptedFetcher({"cap": [1]})
        gh = ScriptedFetcher({"discord": [1]})
        boards = [Board("Capital One", "workday", "cap"), Board("Discord", "greenhouse", "discord")]
        state = State()
        for hour in range(13, 24):  # 8:17 AM .. 6:17 PM EST
            r = self.make(boards, state, {"workday": wd, "greenhouse": gh}, f"2026-12-01T{hour:02d}:17:00Z")
            r.run(notifier=None, dry_run=True)
        self.assertEqual(len(gh.calls), 11)
        self.assertEqual(len(wd.calls), 3)  # 8:17 (never read: seeding), 9:17, 17:17

    def test_all_boards_ignores_schedule(self):
        wd = ScriptedFetcher({"cap": [1]})
        state = State({"boards": {"workday/cap": {"last_checked": "2026-12-01T14:17:00Z", "seeded_at": "x"}}})
        r = self.make([Board("Capital One", "workday", "cap")], state, {"workday": wd}, "2026-12-01T15:17:00Z")
        r.run(dry_run=True)
        self.assertEqual(wd.calls, [])
        r = self.make([Board("Capital One", "workday", "cap")], state, {"workday": wd}, "2026-12-01T15:17:00Z")
        r.run(dry_run=True, ignore_schedule=True)
        self.assertEqual(wd.calls, ["cap"])

    def test_failed_read_is_retried_next_run_but_blocked_waits_for_the_slot(self):
        s = Scheduler(CFG)
        b = Board("Cap", "workday", "cap")
        st = State({"boards": {"workday/cap": {"status": "error", "last_checked": "2026-12-01T18:17:00Z",
                                                "last_ok": "2026-12-01T01:17:00Z", "seeded_at": "x"}}})
        self.assertTrue(s.is_due(b, st.last_read("workday/cap"), T("2026-12-01T19:17:00Z")))  # 2 PM ET: retried
        st.boards["workday/cap"]["status"] = "blocked"
        self.assertFalse(s.is_due(b, st.last_read("workday/cap"), T("2026-12-01T19:17:00Z")))  # waits for 8 PM
        st.boards["workday/cap"]["status"] = "error"
        del st.boards["workday/cap"]["last_ok"]  # never read successfully: due every run
        self.assertTrue(s.is_due(b, st.last_read("workday/cap"), T("2026-12-01T19:17:00Z")))

    def test_out_of_time_board_stays_due(self):
        wd = ScriptedFetcher({"cap": BudgetExhausted("run time budget used up")})
        state = State({"boards": {"workday/cap": {"last_checked": "2026-11-30T22:17:00Z", "seeded_at": "x"}}})
        r = self.make([Board("Capital One", "workday", "cap")], state, {"workday": wd}, "2026-12-01T14:17:00Z")
        r.run(dry_run=True)
        self.assertEqual(len(r.report.boards_deferred), 1)
        self.assertEqual(state.boards["workday/cap"]["last_checked"], "2026-11-30T22:17:00Z")  # untouched
        self.assertNotIn("fail_streak", state.boards["workday/cap"])
        self.assertTrue(Scheduler(CFG).is_due(Board("x", "workday", "cap"), state.boards["workday/cap"]["last_checked"], T("2026-12-01T15:17:00Z")))


class GapCoverageTest(unittest.TestCase):
    """Each twice-daily read reports everything that appeared since the previous read, whatever its time."""

    def test_postings_between_reads_all_reported_at_next_read(self):
        listing = {"cap": [1]}

        class Growing(Fetcher):
            def __init__(self):
                super().__init__(None)
                self.calls = []

            def list_jobs(self, board, cutoff_days=None, known=None):
                self.calls.append(board)
                return Listing([Job(id=str(i), title=t, url=f"https://x/{i}", posted_at=p) for i, t, p in listing["cap"]])

        class Sink:
            def __init__(self):
                self.sent = []

            def send(self, n):
                self.sent.append(n)

        wd = Growing()
        boards = [Board("Capital One", "workday", "cap")]
        state = State()
        listing["cap"] = [(1, "Software Engineer", "2026-11-30")]
        sink = Sink()
        sent_at = {}
        # (UTC time a posting appears, title): 5:40 PM, 11 PM, 3 AM, 8:59 AM EST, then 9:30 AM (after the 9:17 read)
        arrivals = [("2026-11-30T22:40:00Z", "Data Engineer"), ("2026-12-01T04:00:00Z", "SOC Analyst"),
                    ("2026-12-01T08:00:00Z", "Network Engineer"), ("2026-12-01T13:59:00Z", "Site Reliability Engineer"),
                    ("2026-12-01T14:30:00Z", "Help Desk Technician")]
        runs = [f"2026-11-30T{h:02d}:17:00Z" for h in range(22, 24)] + [f"2026-12-01T{h:02d}:17:00Z" for h in range(0, 23)]
        for run_at in runs:
            for i, (t, title) in enumerate(arrivals):
                if T(t) <= T(run_at) and all(j[1] != title for j in listing["cap"]):
                    listing["cap"].append((10 + i, title, t))
            before = len(sink.sent)
            r = Runner({**CFG, "run_budget_minutes": 0}, boards, state, http=Http(), log=lambda m: None, now=T(run_at))
            r.fetchers = {"workday": wd}
            r.run(notifier=sink)
            for n in sink.sent[before:]:
                sent_at[n.title] = T(run_at).astimezone(ET).strftime("%m-%d %H:%M")
        self.assertEqual(sent_at, {
            "Data Engineer": "12-01 09:17", "SOC Analyst": "12-01 09:17", "Network Engineer": "12-01 09:17",
            "Site Reliability Engineer": "12-01 09:17", "Help Desk Technician": "12-01 17:17",
        })
        self.assertEqual(len(wd.calls), 3)  # 5:17 PM (seed), 9:17 AM, 5:17 PM


class PacingTest(unittest.TestCase):
    def test_requests_to_a_group_are_spaced(self):
        sleeps = []
        http = FakeHttp([("GET", r"myworkdayjobs", "ok"), ("GET", r"greenhouse", "ok")], pacing={"myworkdayjobs.com": 0.5})
        http._sleep = sleeps.append
        for _ in range(3):
            http.get("https://a.wd1.myworkdayjobs.com/robots.txt")
        http.get("https://boards-api.greenhouse.io/v1/boards/x/jobs")  # other hosts are not paced
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(0.4 < s <= 1.0 for s in sleeps), sleeps)


class CacheTest(unittest.TestCase):
    def test_workday_sites_cached_and_refreshed_when_stale(self):
        robots = "User-agent: *\nAllow: /Capital_One/"
        http = FakeHttp([
            ("GET", r"robots\.txt", robots),
            ("POST", r"/Old_Site/jobs$", (404, "not found")),
            ("POST", r"/Capital_One/jobs$", fixture_json("workday_capone_page0.json")),
        ])
        wd = make_fetchers(http, DEFAULTS)["workday"]
        cache = {}
        wd.cache = cache
        wd.list_jobs("capitalone.wd12.myworkdayjobs.com", 14)
        self.assertEqual(cache["workday-sites:capitalone.wd12.myworkdayjobs.com"]["sites"], ["Capital_One"])
        wd.list_jobs("capitalone.wd12.myworkdayjobs.com", 14)
        self.assertEqual(sum("robots.txt" in u for _, u in http.fake.calls), 1)  # second run: cached
        cache["workday-sites:capitalone.wd12.myworkdayjobs.com"]["sites"] = ["Old_Site"]  # site renamed
        self.assertEqual(len(wd.list_jobs("capitalone.wd12.myworkdayjobs.com", 14).jobs), 3)
        self.assertEqual(sum("robots.txt" in u for _, u in http.fake.calls), 2)  # rediscovered once

    def test_eightfold_domain_cached(self):
        http = FakeHttp([
            ("GET", r"/careers$", '<script>var u="/api/apply/v2/jobs?domain=netflix.com&num=10"</script>'),
            ("GET", r"api/apply/v2/jobs\?domain=netflix\.com", fixture_json("eightfold_netflix_v2.json")),
        ])
        ef = make_fetchers(http, DEFAULTS)["eightfold"]
        ef.cache = {}
        ef.list_jobs("netflix")
        ef.list_jobs("netflix")
        self.assertEqual(sum(u.endswith("/careers") for _, u in http.fake.calls), 1)
        self.assertEqual(ef.cache["eightfold-domain:netflix"]["domain"], "netflix.com")

    def test_state_keeps_cache(self):
        import os
        import tempfile
        s = State()
        s.cache["workday-sites:x"] = {"sites": ["A"], "at": "2026-12-01T00:00:00Z"}
        with tempfile.TemporaryDirectory() as d:
            s.save(os.path.join(d, "s.json"))
            self.assertEqual(State.load(os.path.join(d, "s.json")).cache, s.cache)


if __name__ == "__main__":
    unittest.main()
