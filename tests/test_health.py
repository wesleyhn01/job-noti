"""Health alert: what is reported, how often, and that it never breaks a run."""
import unittest
from datetime import timedelta

from jobnoti import dates, health
from jobnoti.config import Board
from jobnoti.state import State

NOW = dates.to_datetime("2026-12-01T18:17:00Z")
CFG = {"health_alert": True, "health_board_days": 3, "health_alert_hours": 24}


class Hook:
    def __init__(self, fail=False):
        self.bodies, self.fail = [], fail

    def send_payload(self, body):
        if self.fail:
            raise RuntimeError("Discord down")
        self.bodies.append(body)


def workday(n):
    return [Board(f"Co {i}", "workday", f"t{i}.wd1.myworkdayjobs.com") for i in range(n)]


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.state = State()

    def test_healthy_sends_nothing(self):
        boards = workday(4)
        for b in boards:
            self.state.record_ok(b.key, 10, NOW)
        self.assertEqual(health.problems(self.state, boards, NOW, CFG), [])
        hook = Hook()
        self.assertFalse(health.maybe_send(self.state, boards, NOW, CFG, hook, log=lambda m: None))
        self.assertEqual(hook.bodies, [])

    def test_platform_outage_is_one_line(self):
        boards = workday(4)
        for b in boards[:3]:
            self.state.record_error(b.key, "blocked", f"Cloudflare challenge (HTTP 403) for https://{b.board}/wday/cxs/x", NOW)
        self.state.record_ok(boards[3].key, 5, NOW)
        lines = health.problems(self.state, boards, NOW, CFG)
        self.assertEqual(lines, ["**workday**: 3 of 4 boards failed this run (most: Cloudflare challenge (HTTP 403))"
                                 " — the runner's address is blocked; a self-hosted runner fixes it (README, Running it for free)"])

    def test_boards_failing_for_days(self):
        boards = [Board("Acme", "greenhouse", "acme"), Board("Beta", "greenhouse", "beta")]
        self.state.record_error("greenhouse/acme", "gone", "HTTP 404 for https://boards-api.greenhouse.io/x", NOW - timedelta(days=4))
        self.state.record_error("greenhouse/acme", "gone", "HTTP 404 for https://boards-api.greenhouse.io/x", NOW)
        self.state.record_error("greenhouse/beta", "error", "HTTP 503", NOW - timedelta(days=1))  # too recent
        self.state.record_ok("greenhouse/beta", 3, NOW - timedelta(hours=1))
        lines = health.problems(self.state, boards, NOW, CFG)
        self.assertEqual(lines, ["`greenhouse/acme` (Acme): gone for 4 days: HTTP 404"])
        self.assertNotIn("failing_since", self.state.boards["greenhouse/beta"])  # a good read clears it

    def test_stuck_messages(self):
        self.state.outbox["x#1"] = {"attempts": 3}
        self.state.outbox["x#2"] = {"attempts": 1}
        self.assertEqual(health.problems(self.state, [], NOW, CFG),
                         ["1 alert(s) could not be sent to Discord after 3+ tries (still retrying)"])

    def test_at_most_once_a_day_and_never_breaks_the_run(self):
        boards = [Board("Acme", "greenhouse", "acme")]
        self.state.record_error("greenhouse/acme", "error", "HTTP 500", NOW - timedelta(days=5))
        self.assertFalse(health.maybe_send(self.state, boards, NOW, CFG, Hook(fail=True), log=lambda m: None))
        self.assertNotIn("health_sent", self.state.meta)  # failed: tried again next run
        hook = Hook()
        self.assertTrue(health.maybe_send(self.state, boards, NOW, CFG, hook, log=lambda m: None))
        body = hook.bodies[0]
        self.assertEqual(body["allowed_mentions"], {"parse": []})
        self.assertIn("greenhouse/acme", body["embeds"][0]["description"])
        self.assertFalse(health.maybe_send(self.state, boards, NOW + timedelta(hours=23), CFG, hook, log=lambda m: None))
        self.assertTrue(health.maybe_send(self.state, boards, NOW + timedelta(hours=24), CFG, hook, log=lambda m: None))
        self.assertFalse(health.maybe_send(self.state, boards, NOW + timedelta(days=9), {**CFG, "health_alert": False}, hook))


if __name__ == "__main__":
    unittest.main()
