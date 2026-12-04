"""Run statistics: the Stats tab row, billed-minute estimates, the monthly projection and `stats` report."""
import os
import unittest
from unittest import mock

from jobnoti import dates, stats
from jobnoti.config import load_config
from jobnoti.sheets import JOBS_HEADERS, JOBS_TAB

from test_sheets import FakeSheetsSession, client, row

CFG = load_config("config.yaml", None)
T = dates.to_datetime


def stat_row(time, command="run", runner="github-hosted", job_seconds=600, billed=11, **kw):
    r = {"time": time, "command": command, "runner": runner, "seconds": job_seconds - 60, "job_seconds": job_seconds,
         "billed_minutes": billed, **kw}
    return [str(r.get(h, "")) for h in stats.STATS_HEADERS]


class RecordTest(unittest.TestCase):
    def test_row_written_with_billed_minutes(self):
        s = FakeSheetsSession()
        env = {"JOB_STARTED": "1000", "JOBNOTI_RUNNER": "github-hosted"}
        with mock.patch.dict(os.environ, env), mock.patch.object(stats.time, "time", return_value=1000 + 600):
            r = stats.record(client(s), "run", {"boards_read": 911, "new_postings": 42, "rows_added": 7}, log=lambda m: None)
        self.assertEqual((r["job_seconds"], r["billed_minutes"]), (615, 11))  # 600 s + 15 s after-steps, rounded up
        tab = s.tabs[stats.STATS_TAB]
        self.assertEqual(tab[0], stats.STATS_HEADERS)
        got = dict(zip(tab[0], tab[1]))
        self.assertEqual((got["command"], got["runner"], got["boards_read"], got["rows_added"]), ("run", "github-hosted", "911", "7"))

    def test_self_hosted_is_free_and_dicts_flatten(self):
        s = FakeSheetsSession()
        with mock.patch.dict(os.environ, {"JOB_STARTED": "1000", "JOBNOTI_RUNNER": "self-hosted"}), \
             mock.patch.object(stats.time, "time", return_value=1000 + 3000):
            r = stats.record(client(s), "notify-ratings", {"sent_per_person": {"Alex": 10, "Jordan": 3}}, log=lambda m: None)
        self.assertEqual(r["billed_minutes"], 0)
        got = dict(zip(*s.tabs[stats.STATS_TAB][:2]))
        self.assertEqual(got["sent_per_person"], "Alex 10; Jordan 3")

    def test_sheet_error_never_raises(self):
        s = FakeSheetsSession()
        s.fail = [(403, {"error": {"message": "no"}})]
        stats.record(client(s), "run", {}, log=lambda m: None)
        stats.record(None, "run", {}, log=lambda m: None)


class ReportTest(unittest.TestCase):
    def sheet(self):
        runs = [stats.STATS_HEADERS,
                stat_row("2026-11-28T18:20:00Z", billed=20),                       # last month: not counted
                stat_row("2026-12-01T18:20:00Z", billed=20, boards_read=911, new_postings=30, rows_added=5),
                stat_row("2026-12-02T01:20:00Z", billed=18, boards_read=905, new_postings=20, rows_added=3),
                stat_row("2026-12-02T15:17:00Z", runner="self-hosted", billed=0, boards_read=480),
                stat_row("2026-12-02T20:50:00Z", command="notify-ratings", billed=1, sent_per_person="Alex 6; Jordan 2")]
        jobs = [JOBS_HEADERS, row(1, "Alex 91; Jordan 40", found="2026-12-01T18:30:00Z"),
                row(2, "Alex 72", found="2026-12-01T18:30:00Z"), row(3, status="error", found="2026-12-02T01:30:00Z"),
                row(4, status="", scores="", found="2026-12-02T20:00:00Z")]
        return FakeSheetsSession({stats.STATS_TAB: runs, JOBS_TAB: jobs})

    def test_month_minutes_and_projection(self):
        s = self.sheet()
        used, projected = stats.month_minutes(stats._table(s.tabs[stats.STATS_TAB]), T("2026-12-03T00:00:00Z"))
        self.assertEqual(used, 39)
        self.assertAlmostEqual(projected, 39 / 2 * 31)

    def test_report_lines(self):
        lines = stats.report(client(self.sheet()), CFG, now=T("2026-12-03T00:00:00Z"))
        text = "\n".join(lines)
        self.assertIn("GitHub-hosted minutes this month: 39 used, ~604 projected of 2000", text)
        self.assertIn("run             on github-hosted    3 runs, avg  10.0 min, 58 billed min", text)
        self.assertIn("new postings 50; rows added to the sheet 8", text)
        self.assertIn("jobs sent on Discord: Alex 6, Jordan 2", text)
        self.assertIn("Jobs found in the last 7 days: 4 (2 rated, 1 error, 1 unrated)", text)
        self.assertIn("Alex: 2 scored, average 82; 85+ 1, 70-84 1, 40-69 0, 0-39 0", text)
        self.assertIn("Jordan: 1 scored, average 40; 85+ 0, 70-84 0, 40-69 1, 0-39 0", text)

    def test_minutes_warning_only_near_the_limit(self):
        s = self.sheet()
        self.assertIsNone(stats.minutes_warning(client(s), CFG, T("2026-12-03T00:00:00Z")))
        self.assertIn("on track for", stats.minutes_warning(client(s), {**CFG, "actions_minutes_limit": 600},
                                                           T("2026-12-03T00:00:00Z")))
        self.assertIsNone(stats.minutes_warning(client(s), {**CFG, "actions_minutes_limit": 0}, T("2026-12-03T00:00:00Z")))

    def test_no_stats_tab_yet(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS]})
        lines = stats.report(client(s), CFG, now=T("2026-12-03T00:00:00Z"))
        self.assertIn("0 used", lines[0])
        self.assertIn("No jobs found", lines[-1])


if __name__ == "__main__":
    unittest.main()
