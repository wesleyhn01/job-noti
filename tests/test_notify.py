"""Discord payload format, mentions, 429 handling and webhook secrecy."""
import unittest

import requests

from jobnoti.config import load_config
from jobnoti.notify import DiscordWebhook, Notification, NotifyError, payload
from jobnoti.profiles import resolve_mentions

from helpers import make_response

URL = "https://discord.com/api/webhooks/123456789012345678/SECRET-token_abc"


def note(**kw):
    base = dict(title="Software Engineer", url="https://capitalone.wd12.myworkdayjobs.com/en-US/Capital_One/job/x", company="Capital One",
                summary="Builds and maintains cloud-based payment APIs for the card platform.",
                requirements="3+ yrs · Python, AWS · BS in CS · Secret clearance", salary="$120k–$150k/yr",
                posted="Nov 28, 2026 9:14 AM ET · 2 days ago", location="McLean, VA", category="Software", sort_key=0,
                workplace="hybrid", profiles=["Virginia SWE"], mentions=["111", "222"])
    base.update(kw)
    return Notification(**base)


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.posts = []

    def post(self, url, params=None, json=None, timeout=None):
        self.posts.append((url, params, json))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class NotifyTest(unittest.TestCase):
    def test_lines_layout(self):
        e = note(layout="lines").embed()
        self.assertEqual(e["title"], "Software Engineer")
        self.assertEqual(e["url"], "https://capitalone.wd12.myworkdayjobs.com/en-US/Capital_One/job/x")
        self.assertEqual(e["description"].split("\n"), [
            "Capital One",
            "Builds and maintains cloud-based payment APIs for the card platform.",
            "**Requirements:** 3+ yrs · Python, AWS · BS in CS · Secret clearance",
            "**Salary:** $120k–$150k/yr",
            "**Posted:** Nov 28, 2026 9:14 AM ET · 2 days ago",
        ])
        self.assertEqual(e["footer"]["text"], "McLean, VA · Hybrid · Virginia SWE")

    def test_exact_time_uses_discord_timestamps(self):
        e = note(sort_key=1796481240, posted_exact=True, layout="lines").embed()
        self.assertIn("**Posted:** <t:1796481240:f> · <t:1796481240:R>", e["description"])
        posted = {f["name"]: f["value"] for f in note(sort_key=1796481240, posted_exact=True).embed()["fields"]}["🕒 Posted"]
        self.assertEqual(posted, "<t:1796481240:f> · <t:1796481240:R>")
        self.assertEqual(e["timestamp"], "2026-12-05T14:34:00+00:00")
        self.assertNotIn("timestamp", note().embed())  # a bare date: plain text, no timestamp
        self.assertIn("Posted: Nov 28", note(sort_key=1796481240, posted_exact=True).render_text({}))  # preview text

    def test_salary_line_omitted_when_missing(self):
        self.assertNotIn("Salary", note(salary=None, layout="lines").embed()["description"])

    def test_payload_mentions_and_allowed_mentions(self):
        p = payload(note())
        self.assertEqual(p["content"], "<@111> <@222>")
        self.assertEqual(p["allowed_mentions"], {"parse": [], "users": ["111", "222"]})
        self.assertEqual(len(p["embeds"]), 1)

    def test_user_ids_env_overrides_config(self):
        import os
        os.environ["DISCORD_USER_IDS"] = "333, <@444>,not-an-id"
        try:
            self.assertEqual(load_config("config.yaml", None)["mention_user_ids"], ["333", "444"])
        finally:
            del os.environ["DISCORD_USER_IDS"]
        self.assertEqual(resolve_mentions([555, "555", "666"]), ["555", "666"])

    def test_429_retry_after(self):
        sleeps = []
        s = FakeSession([
            make_response(URL, 429, {"message": "You are being rate limited.", "retry_after": 1.5, "global": False}),
            make_response(URL, 200, {"id": "1"}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "2"}),
        ])
        hook = DiscordWebhook(URL, session=s, sleep=sleeps.append)
        hook.send(note())
        self.assertEqual(len(s.posts), 2)
        self.assertAlmostEqual(sleeps[0], 1.75)
        self.assertEqual(s.posts[0][1], {"wait": "true", "with_components": "true"})  # the Apply button

    def test_errors_never_contain_the_webhook_url(self):
        s = FakeSession([requests.ConnectionError(f"Max retries exceeded with url: {URL}")] * 6)
        hook = DiscordWebhook(URL, session=s, sleep=lambda x: None)
        with self.assertRaises(NotifyError) as cm:
            hook.send(note())
        self.assertNotIn("SECRET", str(cm.exception))
        self.assertNotIn("webhooks", str(cm.exception))
        s = FakeSession([make_response(URL, 404, {"message": "Unknown Webhook", "code": 10015})])
        with self.assertRaises(NotifyError) as cm:
            DiscordWebhook(URL, session=s).send(note())
        self.assertNotIn("SECRET", str(cm.exception))

    def test_permanent_only_when_discord_rejects_the_message(self):
        for status, permanent in ((400, True), (413, True), (404, False), (401, False)):
            s = FakeSession([make_response(URL, status, {"message": "x"})])
            with self.assertRaises(NotifyError) as cm:
                DiscordWebhook(URL, session=s, buttons=False).send(note())
            self.assertEqual(cm.exception.permanent, permanent, status)
        s = FakeSession([make_response(URL, 503, "down")] * 6)
        with self.assertRaises(NotifyError) as cm:
            DiscordWebhook(URL, session=s, sleep=lambda x: None).send(note())
        self.assertFalse(cm.exception.permanent)

    def test_no_immediate_resend_when_the_message_may_be_posted(self):
        """502/503 and a connection that never opened are retried at once; a 500/504 or an answer lost
        after sending is left to a later run (a webhook cannot check what was posted)."""
        ok = make_response(URL, 200, {"id": "1"})
        for first, resent in ((make_response(URL, 503, "down"), True),
                              (make_response(URL, 502, "bad gateway"), True),
                              (requests.ConnectTimeout("connect timeout"), True),
                              (requests.ConnectionError("NewConnectionError: Failed to resolve"), True),
                              (make_response(URL, 500, "oops"), False),
                              (make_response(URL, 504, "timeout"), False),
                              (requests.ReadTimeout("read timed out"), False),
                              (requests.ConnectionError("Connection aborted: RemoteDisconnected"), False)):
            s = FakeSession([first, ok])
            hook = DiscordWebhook(URL, session=s, sleep=lambda x: None, buttons=False)
            if resent:
                hook.send(note())
                self.assertEqual(len(s.posts), 2, repr(first))
            else:
                with self.assertRaises(NotifyError) as cm:
                    hook.send(note())
                self.assertEqual(len(s.posts), 1, repr(first))
                self.assertFalse(cm.exception.permanent)
                self.assertIn("may have been posted", str(cm.exception))

    def test_notification_roundtrips_through_json(self):
        import json
        n = note()
        n.also = [("Plano, TX", "https://example.com/2")]
        self.assertEqual(Notification.from_dict(json.loads(json.dumps(n.to_dict()))), n)

    def test_rejects_non_discord_url(self):
        with self.assertRaises(NotifyError) as cm:
            DiscordWebhook("https://example.com/hook?secret=1")
        self.assertNotIn("secret=1", str(cm.exception))

    def test_dry_run_text_hides_user_ids(self):
        text = note().render_text({"111": "@user1", "222": "@user2"})
        self.assertTrue(text.endswith("@user1 @user2"))
        self.assertNotIn("111", text)

    def test_also_in_line(self):
        n = note(also=[("Plano, TX", "https://x/2")], layout="lines")
        self.assertIn("**Also in:** [Plano, TX](https://x/2)", n.embed()["description"])
        fields = {f["name"]: f for f in note(also=[("Plano, TX", "https://x/2")]).embed()["fields"]}
        self.assertEqual((fields["🌎 Also in"]["value"], fields["🌎 Also in"]["inline"]), ("[Plano, TX](https://x/2)", False))

    def test_fields_layout(self):
        e = note(color=0x22C55E, source="Workday", found="Nov 30, 2:17 PM ET").embed()
        self.assertEqual((e["title"], e["author"], e["color"]), ("Software Engineer", {"name": "Capital One"}, 0x22C55E))
        self.assertEqual(e["description"], "Builds and maintains cloud-based payment APIs for the card platform.")
        self.assertEqual([(f["name"], f["value"], f["inline"]) for f in e["fields"]], [
            ("💰 Salary", "$120k–$150k/yr", True), ("📍 Location", "McLean, VA", True), ("🏢 Workplace", "Hybrid", True),
            ("🧰 Requirements", "3+ yrs · Python, AWS · BS in CS · Secret clearance", True),
            ("🕒 Posted", "Nov 28, 2026 9:14 AM ET · 2 days ago", True),
        ])
        self.assertEqual(e["footer"]["text"], "via Workday · found Nov 30, 2:17 PM ET · Virginia SWE")
        bare = {f["name"]: f["value"] for f in note(salary=None, workplace=None, location="", requirements="").embed()["fields"]}
        self.assertEqual((bare["💰 Salary"], bare["📍 Location"], bare["🏢 Workplace"]), ("Not listed", "Not listed", "Not stated"))
        self.assertNotIn("🧰 Requirements", bare)
        self.assertEqual(note(color=None, category="Cybersecurity").embed()["color"], 0xDC2626)  # no salary colour: category

    def test_batch_message(self):
        from jobnoti.notify import batch_payload
        a, b = note(), note(title="Data Engineer", url="https://x/2", mentions=["222", "333"])
        p = batch_payload([a, b])
        self.assertEqual(p["content"], "<@111> <@222> <@333> **2 new jobs**")
        self.assertEqual(p["allowed_mentions"], {"parse": [], "users": ["111", "222", "333"]})
        self.assertEqual(len(p["embeds"]), 2)
        self.assertEqual([c["label"] for c in p["components"][0]["components"]], ["Apply · Software Engineer", "Apply · Data Engineer"])
        self.assertEqual(p["components"][0]["components"][1], {"type": 2, "style": 5, "label": "Apply · Data Engineer", "url": "https://x/2"})
        self.assertNotIn("components", batch_payload([a], buttons=False))
        self.assertEqual(batch_payload([a])["content"], "<@111> <@222>")  # one card: no count
        long = batch_payload([note(title="x" * 120)])["components"][0]["components"][0]["label"]
        self.assertEqual(len(long), 80)

    def test_pack_respects_discord_limits(self):
        from jobnoti.notify import pack
        self.assertEqual([len(m) for m in pack([note() for _ in range(23)])], [10, 10, 3])
        big = [note(summary="y" * 2500) for _ in range(5)]  # ~2,700 characters each: 2 per message
        self.assertEqual([len(m) for m in pack(big)], [2, 2, 1])
        self.assertEqual([len(m) for m in pack([note() for _ in range(3)], max_embeds=1)], [1, 1, 1])

    def test_rejected_buttons_fall_back_without_losing_the_alert(self):
        s = FakeSession([make_response(URL, 400, {"message": "Invalid Form Body", "code": 50035}), make_response(URL, 200, {"id": "1"}),
                         make_response(URL, 200, {"id": "2"})])
        hook = DiscordWebhook(URL, session=s, sleep=lambda x: None)
        hook.send_batch([note()])
        self.assertIn("components", s.posts[0][2])
        self.assertNotIn("components", s.posts[1][2])  # sent again without the buttons
        hook.send_batch([note()])
        self.assertNotIn("components", s.posts[2][2])  # and they stay off


if __name__ == "__main__":
    unittest.main()
