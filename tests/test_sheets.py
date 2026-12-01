"""Jobs sheet delivery (SheetClient, SheetSink, runner with delivery: sheet) and grouped rating pings
(notify-ratings), against an in-memory fake of the Sheets API v4."""
import json
import re
import unittest
from urllib.parse import unquote

from jobnoti import dates
from jobnoti.config import Board, load_config
from jobnoti.notify import Notification, NotifyError
from jobnoti.ratings import notify_ratings, parse_notified, parse_scores
from jobnoti.sheets import (JOBS_HEADERS, JOBS_TAB, RESUMES_HEADERS, TABS, SheetClient, SheetSink, col_letter,
                            job_row)
from jobnoti.state import State

from helpers import make_response
import test_runner as tr
from test_runner import job

CFG = load_config("config.yaml", None)


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


class FakeSheetsSession:
    """Just enough of the Sheets API: tab list, addSheet, values get/append/batchUpdate. `fail` holds
    (status, body) responses served before the real ones."""

    def __init__(self, tabs=None):
        self.tabs: dict[str, list[list[str]]] = {k: [list(r) for r in v] for k, v in (tabs or {}).items()}
        self.calls: list[tuple[str, str, dict | None]] = []
        self.fail: list[tuple[int, dict]] = []
        self.fail_append: list[tuple[int, dict]] = []
        self.headers_seen: list[dict] = []

    def _range(self, rng):
        tab, _, a1 = unquote(rng).partition("!")
        if tab not in self.tabs:
            return None
        start, _, end = a1.partition(":")
        m1, m2 = re.fullmatch(r"([A-Z]*)(\d*)", start), re.fullmatch(r"([A-Z]*)(\d*)", end or start)
        c1 = _col_index(m1.group(1)) if m1.group(1) else 0
        c2 = _col_index(m2.group(1)) if m2.group(1) else 10_000
        r1 = int(m1.group(2)) - 1 if m1.group(2) else 0
        r2 = int(m2.group(2)) - 1 if m2.group(2) else 1_000_000
        return tab, r1, r2, c1, c2

    def request(self, method, url, params=None, json=None, timeout=None, headers=None):
        path = url.split("/spreadsheets/sheet123", 1)[1]
        self.calls.append((method, path, json))
        self.headers_seen.append(headers or {})
        if self.fail or (self.fail_append and path.endswith(":append")):
            status, body = (self.fail or self.fail_append).pop(0)
            return make_response(url, status, body)
        if path == "" and method == "GET":
            return make_response(url, 200, {"sheets": [{"properties": {"title": t}} for t in self.tabs]})
        if path == ":batchUpdate":
            for req in json["requests"]:
                self.tabs[req["addSheet"]["properties"]["title"]] = []
            return make_response(url, 200, {})
        if path == "/values:batchUpdate":
            for d in json["data"]:
                tab, r, _, c, _ = self._range(d["range"])
                for i, vals in enumerate(d["values"]):
                    self._set(tab, r + i, c, vals)
            return make_response(url, 200, {})
        m = re.fullmatch(r"/values/(.+?)(:append)?", path)
        rng = self._range(m.group(1))
        if rng is None:
            return make_response(url, 400, {"error": {"message": f"Unable to parse range: {m.group(1)}"}})
        tab, r1, r2, c1, c2 = rng
        if m.group(2):
            self.tabs[tab].extend([list(map(str, row)) for row in json["values"]])
            return make_response(url, 200, {})
        rows = [row[c1:c2 + 1] for row in self.tabs[tab][r1:r2 + 1]]
        rows = [[*r] for r in rows]
        while rows and not any(rows[-1]):
            rows.pop()
        for r in rows:
            while r and r[-1] == "":
                r.pop()
        return make_response(url, 200, {"values": rows} if rows else {})

    def _set(self, tab, r, c, vals):
        rows = self.tabs[tab]
        while len(rows) <= r:
            rows.append([])
        row = rows[r]
        while len(row) < c + len(vals):
            row.append("")
        row[c:c + len(vals)] = [str(v) for v in vals]


def client(session, **kw):
    return SheetClient("sheet123", session=session, token=lambda: "TOKEN", sleep=lambda s: None, **kw)


def note(i=1, **kw):
    base = dict(title=f"Software Engineer {i}", url=f"https://x.example/jobs/{i}", company="Acme", summary="s",
                requirements="3+ yrs · Python", salary="$120k–$150k/yr", posted="Nov 30", location="McLean, VA",
                category="Software", sort_key=0, workplace="hybrid", profiles=["Virginia SWE", "Tech 115K+"],
                job_key=f"fake/acme#{i}", description="Build APIs.", posted_iso="2026-11-30T15:00:00Z",
                found_iso="2026-11-30T20:00:00Z")
    base.update(kw)
    return Notification(**base)


class SheetSinkTest(unittest.TestCase):
    def test_creates_tab_with_headers_and_appends_rows(self):
        s = FakeSheetsSession()
        sink = SheetSink(client(s))
        sink.send_batch([note(1, also=[("Austin, TX", "https://x.example/jobs/1b")]), note(2, workplace=None)])
        rows = s.tabs[JOBS_TAB]
        self.assertEqual(rows[0], JOBS_HEADERS)
        self.assertEqual(rows[1], ["fake/acme#1", "2026-11-30T20:00:00Z", "2026-11-30T15:00:00Z", "Acme",
                                   "Software Engineer 1", "https://x.example/jobs/1", "McLean, VA · also in: Austin, TX",
                                   "Hybrid", "$120k–$150k/yr", "3+ yrs · Python", "Virginia SWE, Tech 115K+",
                                   "Software", "Build APIs."])
        self.assertEqual(rows[2][7], "")
        self.assertEqual(len(JOBS_HEADERS), 20)
        self.assertEqual(col_letter(JOBS_HEADERS.index("notified")), "T")
        self.assertEqual(col_letter(JOBS_HEADERS.index("rating_status")), "N")
        self.assertTrue(all(h.get("Authorization") == "Bearer TOKEN" for h in s.headers_seen))
        add = [c for c in s.calls if c[1] == ":batchUpdate"][0][2]
        self.assertEqual(add["requests"][0]["addSheet"]["properties"]["gridProperties"], {"frozenRowCount": 1})

    def test_existing_keys_never_appended_twice(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, job_row(note(1))]})
        sink = SheetSink(client(s))
        sink.send_batch([note(1), note(2), note(2)])
        sink.send_batch([note(2), note(3)])
        self.assertEqual([r[0] for r in s.tabs[JOBS_TAB][1:]], ["fake/acme#1", "fake/acme#2", "fake/acme#3"])

    def test_long_cells_are_cut_to_the_cell_limit(self):
        row = job_row(note(1, description="x" * 60000))
        self.assertEqual(len(row[12]), 50000)

    def test_429_and_5xx_are_retried(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS]})
        s.fail = [(429, {"error": {"message": "quota"}}), (503, {})]
        SheetSink(client(s)).send_batch([note(1)])
        self.assertEqual(len(s.tabs[JOBS_TAB]), 2)

    def test_400_is_permanent_403_is_not(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS]})
        s.fail = [(400, {"error": {"message": "bad request"}})]
        with self.assertRaises(NotifyError) as e:
            client(s).append("Jobs!A1", [["x"]])
        self.assertTrue(e.exception.permanent)
        s.fail = [(403, {"error": {"message": "The caller does not have permission"}})]
        with self.assertRaises(NotifyError) as e:
            client(s).append("Jobs!A1", [["x"]])
        self.assertFalse(e.exception.permanent)
        self.assertIn("share the sheet", str(e.exception))

    def test_bad_key_never_leaks(self):
        with self.assertRaises(NotifyError) as e:
            SheetClient.from_env({"GOOGLE_SERVICE_ACCOUNT_JSON": '{"private_key": "SECRET-KEY"}', "JOB_SHEET_ID": "x"})
        self.assertNotIn("SECRET", str(e.exception))
        with self.assertRaises(NotifyError):
            SheetClient.from_env({"GOOGLE_SERVICE_ACCOUNT_JSON": "not json", "JOB_SHEET_ID": "x"})
        with self.assertRaises(NotifyError):
            SheetClient.from_env({"JOB_SHEET_ID": "x"})

    def test_real_service_account_key_builds_credentials(self):
        """google-auth accepts a well-formed key (a throwaway RSA key generated here, never used)."""
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
        except ImportError:
            self.skipTest("cryptography not installed")
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        info = {"type": "service_account", "project_id": "p", "private_key_id": "1", "private_key": pem,
                "client_email": "job-noti@p.iam.gserviceaccount.com", "client_id": "1",
                "token_uri": "https://oauth2.googleapis.com/token"}
        c = SheetClient.from_env({"GOOGLE_SERVICE_ACCOUNT_JSON": json.dumps(info), "JOB_SHEET_ID": "sheet123"})
        self.assertEqual(c.email, "job-noti@p.iam.gserviceaccount.com")

    def test_ensure_tabs_leaves_existing_data_alone(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, ["k"]], "Resumes": []})
        done = client(s).ensure_tabs(TABS)
        self.assertEqual(done, ["created tab Settings", "wrote headers of Resumes", "wrote headers of Settings"])
        self.assertEqual(s.tabs["Resumes"], [RESUMES_HEADERS])
        self.assertEqual(s.tabs[JOBS_TAB], [JOBS_HEADERS, ["k"]])

    def test_old_outbox_entries_still_load(self):
        d = note(1).to_dict()
        for k in ("job_key", "description", "posted_iso", "found_iso", "match"):
            d.pop(k)
        self.assertEqual(Notification.from_dict(d).job_key, "")


class RecordingSheetSink(SheetSink):
    def __init__(self, session):
        super().__init__(client(session), max_batch=100)
        self.batches = []

    def send_batch(self, notes):
        self.batches.append(len(notes))
        super().send_batch(notes)


class RunnerSheetTest(unittest.TestCase):
    """The runner with delivery: sheet: same buffering and outbox, 100 rows per write, sheet fields set."""

    run_once = tr.RunnerTest.run_once
    seed = tr.RunnerTest.seed

    def setUp(self):
        tr.RunnerTest.setUp(self)
        self.cfg = {**self.cfg, "delivery": "sheet"}

    def test_rows_go_in_one_append_with_sheet_fields(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1)] + [job(100 + i, f"Software Engineer {i}", loc=f"City {i}, VA")
                                                       for i in range(25)]
        s = FakeSheetsSession()
        sink = RecordingSheetSink(s)
        self.run_once(notifier=sink)
        self.assertEqual(sink.batches, [25])
        rows = {r[0]: r for r in s.tabs[JOBS_TAB][1:]}
        self.assertEqual(len(rows), 25)
        row = rows["fake/capone#100"]
        self.assertEqual(row[1], "2026-11-30T20:00:00Z")  # found
        self.assertEqual(row[2], "2026-11-30T15:00:00Z")  # posted
        self.assertEqual((row[3], row[4], row[6]), ("Capital One", "Software Engineer 0", "City 0, VA"))
        self.assertIn("You will build payment APIs", row[12])
        self.assertIn("3+ years of experience", row[12])
        self.assertEqual(self.state.outbox, {})
        self.assertEqual(self.state.jobs["fake/capone#100"]["status"], "notified")

    def test_permanent_sheet_error_drops_like_discord_and_403_is_retried(self):
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2)]
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS]})
        sink = SheetSink(client(s))
        s.fail_append = [(403, {"error": {"message": "no permission"}})]
        r, _, _ = self.run_once(notifier=sink)
        self.assertEqual(r.report.send_failed, 1)
        self.assertIn("fake/capone#2", self.state.outbox)  # kept for the next run
        self.run_once(notifier=SheetSink(client(s)))
        self.assertEqual(self.state.outbox, {})
        self.assertEqual([row[0] for row in s.tabs[JOBS_TAB][1:]], ["fake/capone#2"])

    def test_discord_delivery_keeps_the_queue_small(self):
        self.cfg["delivery"] = "discord"
        self.seed()
        self.fetcher.listings["capone"] = [job(1), job(2)]
        _, _, n = self.run_once()
        self.assertEqual((n.sent[0].job_key, n.sent[0].description), ("", ""))


# -- notify-ratings ------------------------------------------------------------------------------
class FakeWebhook:
    def __init__(self, fail_at=None):
        self.messages = []
        self.fail_at = fail_at

    def send_batch(self, notes, content=None, mentions=None):
        if self.fail_at is not None and len(self.messages) == self.fail_at:
            self.fail_at = None
            raise NotifyError("HTTP 500")
        self.messages.append({"notes": notes, "content": content, "mentions": mentions})


def rated(i, scores, status="rated", best="", why="", notified=""):
    row = job_row(note(i, salary="$150k–$170k/yr"))
    return row + [status, best, "", scores, why, "2026-12-01T19:20:00Z", notified]


RESUMES = [RESUMES_HEADERS, ["Skyler", "111111111111111111", "https://docs.google.com/d/a", "TRUE"],
           ["Jordan", "<@222222222222222222>", "https://docs.google.com/d/b", "TRUE"],
           ["Old", "333333333333333333", "https://docs.google.com/d/c", "FALSE"]]


class NotifyRatingsTest(unittest.TestCase):
    def sheet(self, jobs, settings=None):
        tabs = {JOBS_TAB: [JOBS_HEADERS] + jobs, "Resumes": RESUMES}
        if settings is not None:
            tabs["Settings"] = settings
        return FakeSheetsSession(tabs)

    def run_it(self, s, hook=None, now="2026-12-01T20:00:00Z"):
        hook = hook or FakeWebhook()
        stats = notify_ratings(client(s), hook, CFG, now=dates.to_datetime(now), log=lambda m: None)
        return hook, stats

    def test_parsing(self):
        self.assertEqual(parse_scores("Skyler 82; Jordan 55;Mary Ann 90/100; bad"),
                         {"skyler": 82, "jordan": 55, "mary ann": 90})
        self.assertEqual(parse_scores("Skyler: 82; Jordan - 55; Lee=7"), {"skyler": 82, "jordan": 55, "lee": 7})
        self.assertEqual(parse_notified("Skyler 2026-12-02T20:05:00Z; Mary Ann 2026-12-02T20:06Z"), {"skyler", "mary ann"})

    def test_one_message_per_person_highest_first_only_their_ping(self):
        s = self.sheet([rated(1, "Skyler 72; Jordan 30", best="Skyler", why="Python + AWS match."),
                        rated(2, "Skyler 91; Jordan 75", best="Skyler", why="Strong fit."),
                        rated(3, "Skyler 40; Jordan 20"),
                        rated(4, "Skyler 99; Jordan 99; Old 99", status="")])  # not rated yet
        hook, stats = self.run_it(s)
        self.assertEqual(len(hook.messages), 2)
        sky, jor = hook.messages
        self.assertEqual(sky["content"], "<@111111111111111111> **Skyler: 2 new jobs match your resume**")
        self.assertEqual(sky["mentions"], ["111111111111111111"])
        self.assertEqual([n.title for n in sky["notes"]], ["Software Engineer 2", "Software Engineer 1"])
        self.assertEqual(sky["notes"][0].match, "Skyler · 91/100 · Strong fit.")
        fields = {f["name"]: f["value"] for f in sky["notes"][0].embed()["fields"]}
        self.assertEqual(fields["🎯 Match"], "Skyler · 91/100 · Strong fit.")
        self.assertEqual(fields["🏢 Workplace"], "Hybrid")
        self.assertEqual(jor["content"], "<@222222222222222222> **Jordan: 1 new job matches your resume**")
        self.assertEqual(jor["notes"][0].match, "Jordan · 75/100")  # the why is about the best resume only
        self.assertEqual(stats, {"people": 2, "messages": 2, "jobs": 3, "failed": 0})
        t = {r[0]: r[19] if len(r) > 19 else "" for r in s.tabs[JOBS_TAB][1:]}
        self.assertRegex(t["fake/acme#2"], r"^Skyler \d{4}-\d\d-\d\dT[\d:]+Z; Jordan \d{4}-")
        self.assertRegex(t["fake/acme#1"], r"^Skyler \S+$")
        self.assertEqual((t["fake/acme#3"], t["fake/acme#4"]), ("", ""))

    def test_no_double_ping_on_rerun(self):
        s = self.sheet([rated(1, "Skyler 80; Jordan 80", notified="Jordan 2026-12-01T19:47:00Z")])
        hook, _ = self.run_it(s)
        self.assertEqual([m["content"].split()[1] for m in hook.messages], ["**Skyler:"])
        hook, stats = self.run_it(s)
        self.assertEqual(hook.messages, [])
        self.assertEqual(stats["people"], 0)

    def test_more_than_ten_jobs_split_with_a_single_ping(self):
        s = self.sheet([rated(i, f"Skyler {70 + i}; Jordan 10") for i in range(1, 24)])
        hook, stats = self.run_it(s)
        self.assertEqual([len(m["notes"]) for m in hook.messages], [10, 10, 3])
        self.assertEqual(hook.messages[0]["mentions"], ["111111111111111111"])
        self.assertEqual(hook.messages[0]["content"], "<@111111111111111111> **Skyler: 23 new jobs match your resume**")
        self.assertEqual([m["mentions"] for m in hook.messages[1:]], [[], []])
        self.assertNotIn("<@", hook.messages[1]["content"])
        self.assertEqual(hook.messages[1]["content"], "**Skyler: more matches (2/3)**")
        self.assertEqual(stats["jobs"], 23)

    def test_failed_send_leaves_rows_for_next_run(self):
        s = self.sheet([rated(i, f"Skyler {70 + i}") for i in range(1, 13)])
        hook, stats = self.run_it(s, FakeWebhook(fail_at=1))  # first 10 go, the last 2 fail
        self.assertEqual(stats["failed"], 1)
        marked = [r for r in s.tabs[JOBS_TAB][1:] if len(r) > 19 and r[19]]
        self.assertEqual(len(marked), 10)
        hook, stats = self.run_it(s)
        self.assertEqual([len(m["notes"]) for m in hook.messages], [2])
        self.assertIn("2 new jobs", hook.messages[0]["content"])

    def test_threshold_from_settings_tab_and_people_without_matches(self):
        s = self.sheet([rated(1, "Skyler 62; Jordan 59")], settings=[["setting", "value"], ["ping_threshold", "60"]])
        hook, _ = self.run_it(s)
        self.assertEqual([m["mentions"] for m in hook.messages], [["111111111111111111"]])
        s = self.sheet([rated(1, "Skyler 69; Jordan 69")])  # no Settings tab: config's 70
        hook, stats = self.run_it(s)
        self.assertEqual((hook.messages, stats["people"]), ([], 0))

    def test_inactive_and_unknown_names_are_ignored(self):
        s = self.sheet([rated(1, "Old 95; Stranger 99")])
        hook, _ = self.run_it(s)
        self.assertEqual(hook.messages, [])


class DiscordPayloadOverrideTest(unittest.TestCase):
    def test_content_and_mentions_override(self):
        from jobnoti.notify import batch_payload
        body = batch_payload([note(1, mentions=["999"])], content="hi", mentions=["111"])
        self.assertEqual((body["content"], body["allowed_mentions"]), ("hi", {"parse": [], "users": ["111"]}))
        body = batch_payload([note(1, mentions=["999"])], content="x", mentions=[])
        self.assertEqual(body["allowed_mentions"], {"parse": [], "users": []})


if __name__ == "__main__":
    unittest.main()
