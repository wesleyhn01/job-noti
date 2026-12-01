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
    def test_embed_layout(self):
        e = note().embed()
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
        e = note(sort_key=1796481240, posted_exact=True).embed()
        self.assertIn("**Posted:** <t:1796481240:f> · <t:1796481240:R>", e["description"])
        self.assertEqual(e["timestamp"], "2026-12-05T14:34:00+00:00")
        self.assertNotIn("timestamp", note().embed())  # a bare date: plain text, no timestamp
        self.assertIn("Posted: Nov 28", note(sort_key=1796481240, posted_exact=True).render_text({}))  # preview text

    def test_salary_line_omitted_when_missing(self):
        self.assertNotIn("Salary", note(salary=None).embed()["description"])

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
        self.assertEqual(s.posts[0][1], {"wait": "true"})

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
                DiscordWebhook(URL, session=s).send(note())
            self.assertEqual(cm.exception.permanent, permanent, status)
        s = FakeSession([make_response(URL, 503, "down")] * 6)
        with self.assertRaises(NotifyError) as cm:
            DiscordWebhook(URL, session=s, sleep=lambda x: None).send(note())
        self.assertFalse(cm.exception.permanent)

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
        n = note(also=[("Plano, TX", "https://x/2")])
        self.assertIn("**Also in:** [Plano, TX](https://x/2)", n.embed()["description"])


if __name__ == "__main__":
    unittest.main()
