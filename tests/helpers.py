"""Test helpers: a fake HTTP session that serves recorded fixtures, so the real Http retry logic runs."""
from __future__ import annotations

import json
import os
import re

import requests
from requests.structures import CaseInsensitiveDict

from jobnoti.http import Http

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def fixture_json(name: str):
    return json.loads(fixture(name))


def make_response(url: str, status: int = 200, body="", headers: dict | None = None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    if not isinstance(body, (str, bytes)):
        body = json.dumps(body)
        headers = {"content-type": "application/json", **(headers or {})}
    r._content = body.encode("utf-8") if isinstance(body, str) else body
    r.headers = CaseInsensitiveDict(headers or {})
    r.url = url
    r.encoding = "utf-8"
    return r


class FakeSession:
    """Routes: (METHOD, url regex, spec) where spec is a body, a (status, body[, headers]) tuple, an
    exception, or a list of those served in order. Wrap a JSON-array body in a tuple."""

    def __init__(self, routes):
        self.routes = [(m, re.compile(p), r if isinstance(r, list) else [r]) for m, p, r in routes]
        self.calls: list[tuple[str, str]] = []
        self.sent_headers: list[dict] = []
        self.headers = {}

    def request(self, method, url, **kw):
        self.calls.append((method, url))
        self.sent_headers.append(dict(kw.get("headers") or {}))
        for m, rx, responses in self.routes:
            if m == method and rx.search(url):
                spec = responses.pop(0) if len(responses) > 1 else responses[0]
                if isinstance(spec, Exception):
                    raise spec
                status, body, headers = (tuple(spec) + (None,))[:3] if isinstance(spec, tuple) else (200, spec, None)
                return make_response(url, status, body, headers)
        return make_response(url, 404, "no route")


class FakeHttp(Http):
    def __init__(self, routes, **kw):
        super().__init__(sleep=lambda s: None, **kw)
        self.fake = FakeSession(routes)

    @property
    def session(self):
        return self.fake
