"""Comeet career pages. Board = company name as in comeet.com/jobs/<name>/<uid>.

Comeet has no lookup by name: the company uid (e.g. "17.008") must be known. Uids for the CSV's
Comeet companies come from open-jobs' offline map (src/comeet-uids.json); others can be given as
`comeet/<name>/<uid>` in companies.yaml.
- GET https://www.comeet.com/jobs/{name}/{uid} -> page embeds "company_uid" and an API "token".
- GET https://www.comeet.co/careers-api/2.0/company/{uid}/positions?token=T&details=true
"""
from __future__ import annotations

import re
from urllib.parse import quote

from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing

KNOWN_UIDS = {"claroty": ("Claroty", "F2.004"), "cyera": ("cyera", "17.008")}


class Comeet(Fetcher):
    name = "comeet"

    def list_jobs(self, board, cutoff_days=None):
        name, _, uid = board.partition("/")
        if not uid:
            known = KNOWN_UIDS.get(name.lower())
            if not known:
                raise FetchError("comeet: company uid unknown; use comeet/<name>/<uid> in companies.yaml")
            name, uid = known
        page_url = f"https://www.comeet.com/jobs/{quote(name, safe='')}/{uid}"
        resp = self.http.get(page_url, headers={"Accept": "text/html"}, allow_redirects=False)
        if resp.status_code in (404, 410) or 300 <= resp.status_code < 400:
            raise BoardGone(f"comeet: careers page HTTP {resp.status_code}")
        cuid = re.search(r'"company_uid":\s*"([^"]+)"', resp.text)
        token = re.search(r'"token":\s*"([0-9A-Fa-f]+)"', resp.text)
        if not cuid or not token:
            raise FetchError("comeet: company_uid/token not found on the careers page")
        data = json_of(self.http.get(f"https://www.comeet.co/careers-api/2.0/company/{cuid.group(1)}/positions?token={token.group(1)}&details=true"))
        if not isinstance(data, list):
            raise FetchError("comeet: unexpected positions response")
        jobs = []
        for p in data:
            body = "\n".join(f"<h3>{d.get('name', '')}</h3>\n{d['value']}" for d in p.get("details") or [] if d.get("value"))
            loc = (p.get("location") or {}).get("name") or ""
            if (p.get("workplace_type") or "").lower() == "remote" and "remote" not in loc.lower():
                loc = f"{loc} (Remote)" if loc else "Remote"
            jobs.append(Job(
                id=p["uid"], title=(p.get("name") or "").strip(),
                url=p.get("url_active_page") or p.get("url_comeet_hosted_page") or f"{page_url}/{p['uid']}",
                location=loc,
                posted_at=None,  # Comeet exposes only time_updated, not a publish date: first_seen is used
                description_html=body or None,
            ))
        return Listing(jobs)
