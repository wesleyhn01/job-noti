"""Digest dry run, weekly recap, rating-task watchdog, archive."""
import unittest

from test_sheets import (CFG, NOW_S, RESUMES, FakeSheetsSession, FakeWebhook, client, note, row)

from jobnoti import dates
from jobnoti.ratings import notify_ratings, rating_health, recap_due, send_recaps
from jobnoti.sheets import ARCHIVE_TAB, JOBS_HEADERS, JOBS_TAB, RESUMES_HEADERS, SheetSink, archive_old_rows

ALEX = [RESUMES_HEADERS, RESUMES[1]]
dt = dates.to_datetime


def sheet(jobs, resumes=ALEX, **more):
    return FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS] + jobs, "Resumes": resumes, **more})


class DryRunTest(unittest.TestCase):
    def test_prints_and_writes_nothing(self):
        s = sheet([row(1, "Alex 91", why="Alex: great"), row(2, "Alex 40")])
        before = [list(r) for r in s.tabs[JOBS_TAB]]
        hook, logs = FakeWebhook(), []
        cfg = {**CFG, "discord_threads": True}
        r = notify_ratings(client(s), hook, cfg, now=dt(NOW_S), log=logs.append, dry_run=True)
        self.assertEqual(hook.messages, [])
        self.assertEqual(s.tabs[JOBS_TAB], before)
        self.assertFalse([c for c in s.calls if c[0] == "POST"])
        self.assertEqual((r["people"], r["jobs"]), (1, 2))
        text = "\n".join(logs)
        self.assertIn("to Alex (thread 'Alex · new jobs')", text)
        self.assertIn("🥇 91/100 · great", text)


class RecapTest(unittest.TestCase):
    cfg = {**CFG, "recap_day": "sun", "recap_time": "15:00", "recap_top": 2}

    def test_due(self):
        sun_4pm = dt("2026-12-06T21:00:00Z")  # Sunday 4 PM ET
        self.assertTrue(recap_due(sun_4pm, self.cfg, None))
        self.assertTrue(recap_due(sun_4pm, self.cfg, dt("2026-11-29T20:30:00Z")))   # last week's
        self.assertFalse(recap_due(sun_4pm, self.cfg, dt("2026-12-06T20:50:00Z")))  # already sent
        self.assertFalse(recap_due(dt("2026-12-06T19:00:00Z"), self.cfg, None))     # 2 PM: not yet
        self.assertTrue(recap_due(dt("2026-12-07T03:00:00Z"), self.cfg, None))      # 10 PM Sunday
        self.assertFalse(recap_due(dt("2026-12-08T20:00:00Z"), self.cfg, None))     # Tuesday: missed
        self.assertFalse(recap_due(sun_4pm, {**self.cfg, "recap_day": ""}, None))

    def test_best_of_week(self):
        stamp = "Alex 2026-12-05T20:00:00Z"
        s = sheet([row(1, "Alex 91", notified=stamp), row(2, "Alex 72", notified=stamp),
                   row(3, "Alex 95", notified="Alex 2026-11-20T20:00:00Z"),  # older than a week
                   row(4, "Alex 80"),                                        # not sent yet
                   row(5, "", status="error", notified=stamp)])
        hook = FakeWebhook()
        r = send_recaps(client(s), hook, self.cfg, now=dt("2026-12-06T21:00:00Z"), log=lambda m: None)
        self.assertEqual(r, {"people": 1, "failed": 0})
        m = hook.messages[0]
        self.assertEqual(m["content"], "<@111111111111111111> **Alex: your week in jobs**")
        e = m["embeds"][0]
        self.assertEqual(e["title"], "Your best 2 of the week")
        self.assertIn("[Job 1]", e["description"].splitlines()[0])
        self.assertIn("[Job 2]", e["description"].splitlines()[1])
        self.assertEqual(e["fields"][0]["value"],
                         "**3** jobs sent · **2** strong matches (70+) · from **1** companies · average score **82**")


class WatchdogTest(unittest.TestCase):
    def test_stale_rows(self):
        s = sheet([row(1, "Alex 50"), row(2, status="", found="2026-12-01T10:00:00Z")])
        lines = rating_health(client(s), CFG, dt("2026-12-02T10:00:00Z"))
        self.assertEqual(len(lines), 2)  # and Alex has no resume summary
        self.assertIn("1 job(s) found over 12 h ago are still unrated", lines[0])
        self.assertIn("last rating Dec 1", lines[0])

    def test_fresh_rows_and_backlog(self):
        jobs = [row(i, status="", found="2026-12-02T09:00:00Z") for i in range(1, 6)]
        now = dt("2026-12-02T10:00:00Z")
        self.assertEqual(rating_health(client(sheet(jobs)), CFG, now), [])
        lines = rating_health(client(sheet(jobs)), {**CFG, "rating_backlog_alert": 3}, now)
        self.assertIn("5 rows wait to be rated", lines[0])

    def test_missing_summary(self):
        res = [RESUMES_HEADERS, ["Alex", "111111111111111111", "", "u", "TRUE", "", "", "summary", "t"],
               ["Jordan", "222222222222222222", "", "u", "TRUE"], ["Old", "333333333333333333", "", "u", "FALSE"]]
        lines = rating_health(client(sheet([row(1, "Alex 50")], resumes=res)), CFG, dt("2026-12-01T20:00:00Z"))
        self.assertEqual(len(lines), 1)
        self.assertIn("Resumes without a summary: Jordan.", lines[0])


class ArchiveTest(unittest.TestCase):
    NOW = dt("2027-02-15T12:00:00Z")

    def jobs(self):
        return [row(1, "Alex 50", found="2026-12-01T10:00:00Z"),               # old, rated: moves
                row(2, "", status="", found="2026-12-12T10:00:00Z"),           # old, unrated: waits a week more
                row(3, "", status="", found="2026-12-01T10:00:00Z"),           # unrated a week past the cutoff: moves
                row(4, "Alex 60", found="2027-02-10T10:00:00Z")]               # recent: stays

    def test_moves_old_rows(self):
        s = sheet(self.jobs())
        n = archive_old_rows(client(s), 60, self.NOW, log=lambda m: None)
        self.assertEqual(n, 2)
        self.assertEqual([r[4] for r in s.tabs[JOBS_TAB][1:]], ["Job 2", "Job 4"])
        self.assertEqual([r[4] for r in s.tabs[ARCHIVE_TAB][1:]], ["Job 1", "Job 3"])
        self.assertEqual(s.tabs[ARCHIVE_TAB][0], JOBS_HEADERS)
        self.assertEqual(archive_old_rows(client(s), 60, self.NOW, log=lambda m: None), 0)

    def test_waits_while_rating_task_writes(self):
        s = sheet(self.jobs())
        s.tabs[JOBS_TAB][4][18] = "2027-02-15T11:40:00Z"  # rated 20 minutes ago
        self.assertEqual(archive_old_rows(client(s), 60, self.NOW, log=lambda m: None), 0)
        self.assertEqual(len(s.tabs[JOBS_TAB]), 5)

    def test_off(self):
        s = sheet(self.jobs())
        self.assertEqual(archive_old_rows(client(s), 0, self.NOW, log=lambda m: None), 0)

    def test_archived_posting_not_added_again(self):
        s = sheet(self.jobs())
        archive_old_rows(client(s), 60, self.NOW, log=lambda m: None)
        sink = SheetSink(client(s))
        sink.send_batch([note(1), note(9)])
        self.assertEqual([r[0] for r in s.tabs[JOBS_TAB][1:]], ["fake/acme#2", "fake/acme#4", "fake/acme#9"])


if __name__ == "__main__":
    unittest.main()
