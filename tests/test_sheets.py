"""Jobs sheet delivery (SheetClient, SheetSink, runner with delivery: sheet) and grouped rating pings
(notify-ratings), against an in-memory fake of the Sheets API v4."""
import json
import re
import unittest
from urllib.parse import unquote

from jobnoti import dates
from jobnoti.config import Board, load_config
from jobnoti.notify import Notification, NotifyError
from jobnoti.notify import embed_chars
from jobnoti.ratings import notify_ratings, parse_notified, parse_reasons, parse_scores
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
        self.formats: list[dict] = []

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
            return make_response(url, 200, {"sheets": [{"properties": {"title": t, "sheetId": 100 + i}}
                                                       for i, t in enumerate(self.tabs)]})
        if path == ":batchUpdate":
            for req in json["requests"]:
                if "repeatCell" in req:
                    self.formats.append(req["repeatCell"])
                    continue
                if "deleteDimension" in req:
                    rg = req["deleteDimension"]["range"]
                    tab = list(self.tabs)[rg["sheetId"] - 100]
                    del self.tabs[tab][rg["startIndex"]:rg["endIndex"]]
                    continue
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

    def test_key_file_path(self):
        """GOOGLE_SERVICE_ACCOUNT_FILE (a Docker secret) is read when the JSON variable is unset."""
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "key.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"private_key": "SECRET-KEY"}')
            with self.assertRaises(NotifyError) as e:  # read (then refused as a key), and never leaked
                SheetClient.from_env({"GOOGLE_SERVICE_ACCOUNT_FILE": path, "JOB_SHEET_ID": "x"})
            self.assertNotIn("cannot be read", str(e.exception))
            self.assertNotIn("SECRET", str(e.exception))
            with self.assertRaises(NotifyError) as e:  # compose always sets the path; no file = not configured
                SheetClient.from_env({"GOOGLE_SERVICE_ACCOUNT_FILE": os.path.join(d, "missing.json"), "JOB_SHEET_ID": "x"})
            self.assertIn("no key file", str(e.exception))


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
        s.tabs["Resumes"] = [["name", "discord_user_id", "resume_url", "active", "my notes"], ["Alex", "1", "u", "TRUE", "x"]]
        done = client(s).ensure_tabs(TABS)
        self.assertEqual(done, ["added column(s) profiles, preferences, discord_thread_id, summary, summary_updated to Resumes"])
        self.assertEqual(s.tabs["Resumes"][0][:5], ["name", "discord_user_id", "resume_url", "active", "my notes"])
        self.assertEqual(s.tabs["Resumes"][0][5:], ["profiles", "preferences", "discord_thread_id", "summary", "summary_updated"])
        self.assertEqual(s.tabs["Resumes"][1], ["Alex", "1", "u", "TRUE", "x"])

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
    def __init__(self, fail_at=None, refuse_buttons=False):
        self.messages = []
        self.fail_at = fail_at
        self.refuse_buttons = refuse_buttons
        self.buttons = True
        self.targets = []
        self.deleted_threads = set()

    def send_payload(self, body, thread_id=None, thread_name=None):
        if self.fail_at is not None and len(self.messages) == self.fail_at:
            self.fail_at = None
            raise NotifyError("HTTP 500")
        if self.refuse_buttons and body.get("components"):
            raise NotifyError("HTTP 400: bad components", permanent=True)
        if thread_id in self.deleted_threads:
            raise NotifyError("HTTP 404: Unknown Channel", code=10003)
        self.messages.append(body)
        self.targets.append(("new", thread_name) if thread_name else ("thread", thread_id) if thread_id else ("channel",))
        return {"id": "m1", "channel_id": f"70{len(self.messages)}" if thread_name else "500"}


NOW_S = "2026-12-01T20:00:00Z"


def row(i, scores="", status="rated", why="", notified="", profiles="Virginia SWE, Tech 115K+",
        found="2026-12-01T18:20:00Z", best=""):
    r = job_row(note(i, profiles=[x.strip() for x in profiles.split(",") if x.strip()], found_iso=found,
                     salary="$150k–$170k/yr", title=f"Job {i}"))
    return r + [status, best, "", scores, why, "2026-12-01T19:20:00Z" if status == "rated" else "", notified]


RESUMES = [RESUMES_HEADERS,
           ["Alex", "111111111111111111", "", "https://docs.google.com/d/a", "TRUE"],
           ["Jordan", "<@222222222222222222>", "Virginia SWE", "https://docs.google.com/d/b", "TRUE"],
           ["Old", "333333333333333333", "", "https://docs.google.com/d/c", "FALSE"]]


def titles(embed):
    return re.findall(r"\[(Job \d+)\]", embed.get("description", ""))


class NotifyRatingsTest(unittest.TestCase):
    def sheet(self, jobs, settings=None, resumes=RESUMES):
        tabs = {JOBS_TAB: [JOBS_HEADERS] + jobs, "Resumes": resumes}
        if settings is not None:
            tabs["Settings"] = settings
        return FakeSheetsSession(tabs)

    def run_it(self, s, hook=None, now=NOW_S):
        hook = hook or FakeWebhook()
        stats = notify_ratings(client(s), hook, CFG, now=dates.to_datetime(now), log=lambda m: None)
        return hook, stats

    def notified(self, s):
        return {r[0]: (r[19] if len(r) > 19 else "") for r in s.tabs[JOBS_TAB][1:]}

    def only_alex(self):
        return [RESUMES_HEADERS, RESUMES[1]]

    def test_parsing(self):
        self.assertEqual(parse_scores("Skyler 82; Jordan 55;Mary Ann 90/100; bad"),
                         {"skyler": 82, "jordan": 55, "mary ann": 90})
        self.assertEqual(parse_scores("Skyler: 82; Jordan - 55; Lee=7"), {"skyler": 82, "jordan": 55, "lee": 7})
        self.assertEqual(parse_notified("Skyler 2026-12-02T20:05:00Z; Mary Ann 2026-12-02T20:06Z"), {"skyler", "mary ann"})
        self.assertEqual(parse_reasons("Alex: Python fit: strong\nJordan: no clearance\nNote: x", {"alex", "jordan"}),
                         {"alex": "Python fit: strong", "jordan": "no clearance"})

    def test_every_job_sent_top_three_as_cards_rest_ranked(self):
        """Alex's example: 10 jobs, 4 at 70+; all 10 in one message, the best 3 as cards."""
        scores = [91, 45, 72, 30, 88, 69, 75, 50, 10, 60]
        s = self.sheet([row(i + 1, f"Alex {sc}", why=f"Alex: reason {i + 1}") for i, sc in enumerate(scores)],
                       resumes=self.only_alex())
        hook, stats = self.run_it(s)
        self.assertEqual(len(hook.messages), 1)
        m = hook.messages[0]
        self.assertEqual(m["content"], "<@111111111111111111> **Alex: 10 new jobs** · 4 strong matches (70+) · your top 3 first")
        self.assertEqual(m["allowed_mentions"], {"parse": [], "users": ["111111111111111111"]})
        cards, lst = m["embeds"][:3], m["embeds"][3]
        self.assertEqual([c["title"] for c in cards], ["Job 1", "Job 5", "Job 7"])  # 91, 88, 75
        match = [{f["name"]: f["value"] for f in c["fields"]}["🎯 Match"] for c in cards]
        self.assertEqual(match, ["🥇 91/100 · reason 1", "🥈 88/100 · reason 5", "🥉 75/100 · reason 7"])
        self.assertEqual(titles(lst), ["Job 3", "Job 6", "Job 10", "Job 8", "Job 2", "Job 4", "Job 9"])  # 72, 69, 60...
        first = lst["description"].splitlines()[0]
        self.assertTrue(first.startswith("`#4` **72** ⭐ · [Job 3](https://x.example/jobs/3) — Acme · McLean, VA · Hybrid"), first)
        self.assertEqual(len(m["embeds"]), 4)
        self.assertEqual([b["label"] for b in m["components"][0]["components"]],
                         ["Apply · Job 1", "Apply · Job 5", "Apply · Job 7"])
        self.assertEqual(stats, {"people": 1, "messages": 1, "jobs": 10, "failed": 0, "sent": {"Alex": 10}})
        self.assertTrue(all(v.startswith("Alex 2026-") for v in self.notified(s).values()))
        hook, stats = self.run_it(s)  # re-run: nothing twice
        self.assertEqual((hook.messages, stats["jobs"]), ([], 0))

    def test_people_get_only_their_profiles(self):
        s = self.sheet([row(1, "Alex 80; Jordan 60", profiles="Virginia SWE", why="Alex: a\nJordan: b"),
                        row(2, "Alex 70", profiles="Tech 115K+")])
        hook, _ = self.run_it(s)
        alex, jordan = hook.messages
        self.assertIn("Alex: 2 new jobs", alex["content"])
        self.assertIn("Jordan: 1 new job**", jordan["content"])
        self.assertEqual(jordan["allowed_mentions"]["users"], ["222222222222222222"])
        self.assertEqual([e["title"] for e in jordan["embeds"]], ["Job 1"])
        self.assertEqual({f["name"]: f["value"] for f in jordan["embeds"][0]["fields"]}["🎯 Match"], "🥇 60/100 · b")
        t = self.notified(s)
        self.assertRegex(t["fake/acme#1"], r"^Alex \S+; Jordan \S+$")
        self.assertRegex(t["fake/acme#2"], r"^Alex \S+$")

    def test_unrated_jobs_wait_then_go_unscored(self):
        s = self.sheet([row(1, "Alex 80"),
                        row(2, status="", scores="", found="2026-12-01T19:00:00Z"),   # 1 h old: wait for the rating
                        row(3, status="", scores="", found="2026-12-01T14:00:00Z"),   # 6 h old: send unscored
                        row(4, status="error", scores="", why="no description"),
                        row(5, "Jordan 90")], resumes=self.only_alex())               # Alex's resume not scored
        hook, _ = self.run_it(s)
        m = hook.messages[0]
        self.assertEqual(m["content"], "<@111111111111111111> **Alex: 4 new jobs** · 1 strong match (70+) · "
                                       "your top match first · 3 not rated")
        self.assertEqual(m["embeds"][0]["title"], "Job 1")
        self.assertEqual(sorted(titles(m["embeds"][1])), ["Job 3", "Job 4", "Job 5"])
        self.assertIn("`#2` – · [Job", m["embeds"][1]["description"])
        self.assertEqual(self.notified(s)["fake/acme#2"], "")
        hook, _ = self.run_it(s, now="2026-12-01T23:30:00Z")  # rated meanwhile? no: waited long enough
        self.assertEqual(titles(hook.messages[0]["embeds"][0]), ["Job 2"])

    def test_nothing_scored_still_sends_a_list(self):
        s = self.sheet([row(1, status="error"), row(2, status="error")], resumes=self.only_alex())
        hook, _ = self.run_it(s)
        m = hook.messages[0]
        self.assertEqual(m["content"], "<@111111111111111111> **Alex: 2 new jobs** · 0 strong matches (70+) · 2 not rated")
        self.assertEqual(len(m["embeds"]), 1)
        self.assertNotIn("components", m)

    def test_list_is_capped(self):
        s = self.sheet([row(i, f"Alex {i}") for i in range(1, 61)], resumes=self.only_alex())
        hook, stats = self.run_it(s)
        listed = [t for m in hook.messages for e in m["embeds"] for t in titles(e)]
        self.assertEqual(len(listed), 40)  # notify_list_max; plus the 3 cards
        self.assertIn("… and 17 more in the jobs sheet", hook.messages[-1]["embeds"][-1]["description"])
        self.assertTrue(all(self.notified(s).values()))  # all 60 counted as sent
        self.assertEqual(stats["jobs"], 60)

    def test_large_digest_splits_and_pings_once(self):
        s = self.sheet([row(i, f"Alex {i % 100}") for i in range(1, 151)], resumes=self.only_alex(),
                       settings=[["setting", "value"], ["notify_list_max", "500"]])
        hook, stats = self.run_it(s)
        self.assertGreater(len(hook.messages), 1)
        self.assertEqual(hook.messages[0]["allowed_mentions"]["users"], ["111111111111111111"])
        for m in hook.messages[1:]:
            self.assertEqual(m["allowed_mentions"]["users"], [])
            self.assertNotIn("<@", m["content"])
        for m in hook.messages:
            self.assertLessEqual(len(m["embeds"]), 10)
            self.assertLessEqual(sum(embed_chars(e) for e in m["embeds"]), 6000)
            self.assertTrue(all(len(e.get("description", "")) <= 4096 for e in m["embeds"]))
        listed = [t for m in hook.messages for e in m["embeds"] for t in titles(e)]
        self.assertEqual(len(listed), 147)
        self.assertEqual(len({t for t in listed}), 147)
        self.assertIn("continued (2/", hook.messages[1]["content"])
        self.assertTrue(all(self.notified(s).values()))
        self.assertEqual(stats["jobs"], 150)

    def test_failed_message_is_retried_next_run(self):
        s = self.sheet([row(i, f"Alex {i % 100}") for i in range(1, 151)], resumes=self.only_alex(),
                       settings=[["setting", "value"], ["notify_list_max", "500"]])
        hook, stats = self.run_it(s, FakeWebhook(fail_at=1))
        self.assertEqual((len(hook.messages), stats["failed"]), (1, 1))
        left = [k for k, v in self.notified(s).items() if not v]
        self.assertTrue(left)
        hook, _ = self.run_it(s)
        self.assertIn("<@111111111111111111>", hook.messages[0]["content"])  # a new digest, pinged again
        self.assertIn(f"Alex: {len(left)} new jobs", hook.messages[0]["content"])
        self.assertTrue(all(self.notified(s).values()))

    def test_buttons_refused_resend_without(self):
        s = self.sheet([row(1, "Alex 80")], resumes=self.only_alex())
        hook, stats = self.run_it(s, FakeWebhook(refuse_buttons=True))
        self.assertEqual((len(hook.messages), stats["failed"]), (1, 0))
        self.assertNotIn("components", hook.messages[0])

    def test_settings_tab_and_lookback(self):
        s = self.sheet([row(1, "Alex 62"), row(2, "Alex 61"), row(3, "Alex 99", found="2026-11-25T18:00:00Z")],
                       settings=[["setting", "value"], ["strong_match_score", "60"], ["top_matches", "1"]],
                       resumes=self.only_alex())
        hook, _ = self.run_it(s)
        m = hook.messages[0]
        self.assertEqual(m["content"], "<@111111111111111111> **Alex: 2 new jobs** · 2 strong matches (60+) · your top match first")
        self.assertEqual(m["embeds"][0]["title"], "Job 1")
        self.assertEqual(titles(m["embeds"][1]), ["Job 2"])
        self.assertEqual(self.notified(s)["fake/acme#3"], "")  # found 6 days ago: not sent

    def test_inactive_and_people_without_jobs_get_nothing(self):
        s = self.sheet([row(1, "Alex 50", profiles="Tech 115K+")], resumes=[RESUMES_HEADERS, RESUMES[2], RESUMES[3]])
        hook, stats = self.run_it(s)
        self.assertEqual((hook.messages, stats["people"]), ([], 0))


def thread_cell(s, person_row=1):
    headers = s.tabs["Resumes"][0]
    r = s.tabs["Resumes"][person_row]
    i = headers.index("discord_thread_id")
    return r[i] if i < len(r) else ""


class ThreadsTest(unittest.TestCase):
    """discord_threads: each person's own forum post; DISCORD_PERSON_WEBHOOKS: their own channel."""

    def run_it(self, s, hook, cfg=None, person_hooks=None):
        cfg = {**CFG, "discord_threads": True, **(cfg or {})}
        return notify_ratings(client(s), hook, cfg, now=dates.to_datetime(NOW_S), log=lambda m: None,
                              person_hooks=person_hooks)

    def test_thread_opened_once_and_reused(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, row(1, "Alex 80")], "Resumes": [RESUMES_HEADERS, RESUMES[1]]})
        hook = FakeWebhook()
        self.run_it(s, hook)
        self.assertEqual(hook.targets, [("new", "Alex · new jobs")])
        self.assertEqual(thread_cell(s), "701")                            # thread id saved
        s.tabs[JOBS_TAB].append(row(2, "Alex 70"))
        self.run_it(s, hook)
        self.assertEqual(hook.targets[-1], ("thread", "701"))
        self.assertIn("<@111111111111111111>", hook.messages[-1]["content"])  # still pinged in the thread

    def test_deleted_thread_is_reopened(self):
        alex = list(RESUMES[1]) + [""] * (len(RESUMES_HEADERS) - len(RESUMES[1]))
        alex[RESUMES_HEADERS.index("discord_thread_id")] = "555"
        resumes = [RESUMES_HEADERS, alex]
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, row(1, "Alex 80")], "Resumes": resumes})
        hook = FakeWebhook()
        hook.deleted_threads.add("555")
        stats = self.run_it(s, hook)
        self.assertEqual((stats["failed"], hook.targets), (0, [("new", "Alex · new jobs")]))
        self.assertEqual(thread_cell(s), "701")

    def test_own_webhook_wins_and_never_opens_a_thread(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, row(1, "Alex 80; Jordan 75", profiles="Virginia SWE")],
                               "Resumes": RESUMES})
        main, alex = FakeWebhook(), FakeWebhook()
        self.run_it(s, main, person_hooks={"alex": alex})
        self.assertEqual(alex.targets, [("channel",)])
        self.assertEqual(main.targets, [("new", "Jordan · new jobs")])

    def test_header_added_to_an_older_resumes_tab(self):
        old = ["name", "discord_user_id", "profiles", "resume_url", "active"]
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, row(1, "Alex 80")], "Resumes": [old, RESUMES[1]]})
        self.run_it(s, FakeWebhook())
        self.assertEqual(s.tabs["Resumes"][0], old + ["discord_thread_id"])
        self.assertEqual(s.tabs["Resumes"][1][5], "701")

    def test_shared_channel_when_off(self):
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, row(1, "Alex 80")], "Resumes": [RESUMES_HEADERS, RESUMES[1]]})
        hook = FakeWebhook()
        self.run_it(s, hook, cfg={"discord_threads": False})
        self.assertEqual(hook.targets, [("channel",)])
        self.assertEqual(s.tabs["Resumes"][0], RESUMES_HEADERS)


class ForumWebhookTest(unittest.TestCase):
    """The real DiscordWebhook against a fake Discord: thread params, status thread, deleted thread."""

    URL = "https://discord.com/api/webhooks/123456789012345678/SECRET-token_abc"

    class Session:
        def __init__(self):
            self.posts, self.deleted, self.n = [], set(), 0

        def post(self, url, params=None, json=None, timeout=None):
            self.posts.append((params, json))
            tid = (params or {}).get("thread_id")
            if tid in self.deleted:
                return make_response(url, 404, {"message": "Unknown Channel", "code": 10003})
            if not tid and "thread_name" not in json:
                return make_response(url, 400, {"message": "Webhooks posted to forum channels must have a thread_name or thread_id", "code": 220001})
            self.n += 1
            return make_response(url, 200, {"id": f"m{self.n}", "channel_id": tid or f"90{self.n}"})

    def test_status_thread(self):
        from jobnoti.notify import DiscordWebhook
        sess = self.Session()
        hook = DiscordWebhook(self.URL, session=sess, sleep=lambda s: None, default_thread="job-noti status")
        hook.send_payload({"content": "a"})
        self.assertEqual((sess.posts[0][1]["thread_name"], hook.default_thread_id), ("job-noti status", "901"))
        hook.send_payload({"content": "b"})
        self.assertEqual(sess.posts[1][0]["thread_id"], "901")
        sess.deleted.add("901")
        hook.send_payload({"content": "c"})
        self.assertEqual(hook.default_thread_id, "903")

    def test_forum_without_threads_explains(self):
        from jobnoti.notify import DiscordWebhook
        hook = DiscordWebhook(self.URL, session=self.Session(), sleep=lambda s: None)
        with self.assertRaises(NotifyError) as e:
            hook.send_payload({"content": "a"})
        self.assertIn("discord_threads: true", str(e.exception))
        self.assertNotIn("SECRET", str(e.exception))


class DueOnlyDigestTest(unittest.TestCase):
    """notify-ratings --due-only (hourly runs on your own machine): at the first run after each digest time."""

    def test_digest_slots(self):
        import tempfile
        from unittest import mock
        import jobnoti.__main__ as cli
        s = FakeSheetsSession({JOBS_TAB: [JOBS_HEADERS, row(1, "Alex 80")], "Resumes": [RESUMES_HEADERS, RESUMES[1]]})
        hook = FakeWebhook()
        hook.default_thread_id = None
        state_path = tempfile.mktemp(suffix=".json")

        def at(t):
            with mock.patch.object(cli.SheetClient, "from_env", return_value=client(s)), \
                 mock.patch.object(cli, "_webhook", return_value=hook), \
                 mock.patch.object(cli.dates, "utcnow", return_value=dates.to_datetime(t)):
                return cli.main(["notify-ratings", "--due-only", "--state", state_path])

        self.assertEqual(at("2026-12-01T14:17:00Z"), 0)    # 9:17 AM ET: first digest
        self.assertEqual(len(hook.messages), 1)
        s.tabs[JOBS_TAB].append(row(2, "Alex 75"))
        at("2026-12-01T15:17:00Z")                          # 10:17: not due
        at("2026-12-01T16:17:00Z")                          # 11:17: not due
        self.assertEqual(len(hook.messages), 1)
        at("2026-12-01T17:17:00Z")                          # 12:17: the noon digest
        self.assertEqual(len(hook.messages), 2)
        self.assertIn("Job 2", json.dumps(hook.messages[1]))
        s.tabs[JOBS_TAB].append(row(3, "Alex 75"))
        hook.fail_at = len(hook.messages)                    # 3 PM digest fails...
        self.assertEqual(at("2026-12-01T20:17:00Z"), 1)
        at("2026-12-01T21:17:00Z")                          # ...and is retried at 4:17
        self.assertEqual(len(hook.messages), 3)
        at("2026-12-02T03:17:00Z")                          # 10:17 PM: after the 9 PM digest, nothing new
        at("2026-12-02T07:17:00Z")                          # 2:17 AM: nothing due overnight
        self.assertEqual(len(hook.messages), 3)


class DiscordPayloadOverrideTest(unittest.TestCase):
    def test_content_and_mentions_override(self):
        from jobnoti.notify import batch_payload
        body = batch_payload([note(1, mentions=["999"])], content="hi", mentions=["111"])
        self.assertEqual((body["content"], body["allowed_mentions"]), ("hi", {"parse": [], "users": ["111"]}))
        body = batch_payload([note(1, mentions=["999"])], content="x", mentions=[])
        self.assertEqual(body["allowed_mentions"], {"parse": [], "users": []})


if __name__ == "__main__":
    unittest.main()


class DiscordIdTest(unittest.TestCase):
    def people(self, uid):
        from jobnoti.ratings import read_people
        s = FakeSheetsSession({"Resumes": [RESUMES_HEADERS, ["Alex", uid, "", "", "TRUE"]]})
        logs = []
        return read_people(client(s), log=logs.append), logs

    def test_whole_id_kept(self):
        people, _ = self.people("123456789012345678")
        self.assertEqual(people[0].user_id, "123456789012345678")

    def test_mangled_ids_rejected(self):
        for bad in ("1.23457E+17", "123456789012345000.0", "12345", "1,234,567,890,123,456,780"):
            people, logs = self.people(bad)
            self.assertEqual(people, [], bad)
            self.assertIn("Plain text", logs[-1])

    def test_setup_formats_id_columns_as_text(self):
        s = FakeSheetsSession({"Resumes": [RESUMES_HEADERS]})
        done = client(s).text_columns("Resumes", ["discord_user_id", "discord_thread_id"])
        self.assertEqual(done, ["discord_user_id", "discord_thread_id"])
        cols = [(f["range"]["sheetId"], f["range"]["startColumnIndex"], f["range"]["startRowIndex"]) for f in s.formats]
        self.assertEqual(cols, [(100, 1, 1), (100, 6, 1)])
        self.assertEqual(s.formats[0]["cell"]["userEnteredFormat"]["numberFormat"]["type"], "TEXT")


class DiscordOnlyTest(unittest.TestCase):
    """Running without a Google Sheet: JOBNOTI_DELIVERY=discord, an optional key file, notify-ratings skipping."""

    def setUp(self):
        import os
        from unittest import mock
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for k in ("JOBNOTI_DELIVERY", "JOB_SHEET_ID", "GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_SERVICE_ACCOUNT_FILE"):
            os.environ.pop(k, None)
        self.addCleanup(self.env.stop)

    def test_env_overrides_delivery(self):
        import os
        from jobnoti.profiles import ConfigError
        self.assertEqual(load_config("config.yaml", "profiles.yaml")["delivery"], "sheet")  # as committed
        os.environ["JOBNOTI_DELIVERY"] = " Discord "
        cfg = load_config("config.yaml", "profiles.yaml")
        self.assertEqual(cfg["delivery"], "discord")
        os.environ["JOBNOTI_DELIVERY"] = "email"
        with self.assertRaises(ConfigError) as e:
            load_config("config.yaml", "profiles.yaml")
        self.assertIn("JOBNOTI_DELIVERY must be discord or sheet", str(e.exception))

    def test_sheet_configured(self):
        import os
        import tempfile
        from jobnoti.sheets import sheet_configured
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "key.json")
            env = {"JOB_SHEET_ID": "x", "GOOGLE_SERVICE_ACCOUNT_FILE": path}
            self.assertFalse(sheet_configured(env))           # path set, no file: what compose gives without a key
            open(path, "w").close()
            self.assertTrue(sheet_configured(env))
            self.assertFalse(sheet_configured({**env, "JOB_SHEET_ID": ""}))
            self.assertTrue(sheet_configured({"JOB_SHEET_ID": "x", "GOOGLE_SERVICE_ACCOUNT_JSON": "{}"}))

    def test_notify_ratings_skips_without_the_sheet(self):
        import os
        from unittest import mock
        import jobnoti.__main__ as cli
        os.environ["JOBNOTI_DELIVERY"] = "discord"
        with mock.patch.object(cli.SheetClient, "from_env", side_effect=AssertionError("sheet used")):
            self.assertEqual(cli.main(["notify-ratings"]), 0)

    def test_run_without_sheet_explains_the_switch(self):
        import io
        import tempfile
        from contextlib import redirect_stdout
        import jobnoti.__main__ as cli
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["run", "--state", tempfile.mktemp(suffix=".json")])
        self.assertEqual(code, 2)
        self.assertIn("JOBNOTI_DELIVERY=discord", out.getvalue())
